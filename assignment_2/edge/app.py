"""
Edge Node - Flask REST API (ICU gateway next to the bedside monitors).

The Edge node collects the monitor data of the ward, decides where each
computational task runs and returns the merged clinical results to the ICU
dashboard. Patient identities never leave this node.

Endpoints (all /api/* endpoints require  "Authorization: Bearer <token>")
    GET  /health              liveness (no data)
    GET  /api/v1/status       configuration, calibration, cloud reachability
    GET  /api/v1/decision     dry-run of the decision engine (when/why offload)
    POST /api/v1/run          run one analysis window with a chosen strategy
"""
from __future__ import annotations

import logging
import os
import threading
from collections import OrderedDict
from time import perf_counter

from flask import Flask, jsonify, request

from common.icu_data import generate_ward
from common.security import Pseudonymizer, SecureChannel, audit, load_key, load_text_secret, tokens_equal
from edge.offload import NETWORK_PROFILES, STRATEGIES, CloudClient, CostModel, Orchestrator

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("edge")

LIMITS = {"patients": (1, 32), "window_s": (30, 600), "seed": (0, 2**31 - 1)}


class WardFeed:
    """Simulated bedside-monitor feed: one buffered analysis window per request.
    Windows are cached so every strategy is measured on identical data."""

    def __init__(self, capacity: int = 3):
        self._cache: OrderedDict = OrderedDict()
        self._capacity = capacity
        self._lock = threading.Lock()

    def window(self, patients: int, window_s: int, seed: int):
        key = (patients, window_s, seed)
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key], 0.0, True
        t0 = perf_counter()
        ward = generate_ward(patients, window_s, seed)
        elapsed = perf_counter() - t0
        with self._lock:
            self._cache[key] = ward
            while len(self._cache) > self._capacity:
                self._cache.popitem(last=False)
        return ward, elapsed, False


def _int_param(src: dict, name: str, default: int) -> int:
    value = src.get(name, default)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        value = int(value)
    lo, hi = LIMITS[name]
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise ValueError(f"'{name}' must be an integer in [{lo}, {hi}]")
    return value


def _parse(src: dict):
    if not isinstance(src, dict):
        raise ValueError("JSON object expected")
    strategy = src.get("strategy", "auto")
    if strategy not in STRATEGIES:
        raise ValueError(f"'strategy' must be one of {list(STRATEGIES)}")
    network = src.get("network", "wan")
    if network not in NETWORK_PROFILES:
        raise ValueError(f"'network' must be one of {list(NETWORK_PROFILES)}")
    edge_share = src.get("edge_share")
    if edge_share is not None:
        if strategy != "partial":
            raise ValueError("'edge_share' is only valid with strategy 'partial'")
        try:
            edge_share = float(edge_share)
        except (TypeError, ValueError):
            raise ValueError("'edge_share' must be a number in [0, 1]") from None
        if not 0.0 <= edge_share <= 1.0:
            raise ValueError("'edge_share' must be a number in [0, 1]")
    return {"strategy": strategy, "network": NETWORK_PROFILES[network], "edge_share": edge_share,
            "patients": _int_param(src, "patients", 8), "window_s": _int_param(src, "window_s", 300),
            "seed": _int_param(src, "seed", 42)}


def create_app(post=None, get=None, calibrate: bool = True) -> Flask:
    app = Flask("edge")
    app.config["MAX_CONTENT_LENGTH"] = 16 * 1024          # client requests are tiny

    channel = SecureChannel(load_key("edge_cloud_key"), sender="edge")
    pseudonymizer = Pseudonymizer(load_key("pseudonym_key"))
    api_token = load_text_secret("edge_api_token")
    kwargs = {k: v for k, v in (("post", post), ("get", get)) if v is not None}
    client = CloudClient(os.environ.get("CLOUD_URL", "http://cloud:6000"), channel, **kwargs)
    cost_model = CostModel()
    orchestrator = Orchestrator(client, pseudonymizer, cost_model)
    feed = WardFeed()
    run_lock = threading.Lock()          # one analysis at a time -> clean measurements
    if calibrate:
        threading.Thread(target=cost_model.calibrate_edge, daemon=True).start()

    @app.before_request
    def _authenticate():
        if request.path.startswith("/api/"):
            header = request.headers.get("Authorization", "")
            token = header[7:] if header.startswith("Bearer ") else ""
            if not token or not tokens_equal(token, api_token):
                audit(log, "edge.auth.denied", path=request.path, remote=request.remote_addr)
                return jsonify(error="unauthorized"), 401
        return None

    @app.after_request
    def _security_headers(resp):
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    @app.errorhandler(Exception)
    def _unhandled(exc):                 # never leak stack traces / data to clients
        if hasattr(exc, "code") and hasattr(exc, "description"):
            return jsonify(error=exc.description), exc.code
        audit(log, "edge.error", error=type(exc).__name__)
        return jsonify(error="internal error"), 500

    @app.get("/health")
    def health():
        return jsonify(status="ok", node="edge")

    @app.get("/api/v1/status")
    def status():
        return jsonify(node="edge", cloud_url=client.base_url, cloud=client.health(max_age_s=0),
                       strategies=list(STRATEGIES),
                       network_profiles={k: vars(v) for k, v in NETWORK_PROFILES.items()},
                       cost_model={k: v for k, v in vars(cost_model).items() if not k.startswith("_")})

    @app.get("/api/v1/decision")
    def decision():
        try:
            p = _parse(dict(request.args.items(), strategy="auto"))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        return jsonify(cost_model.decide(p["patients"], p["window_s"], p["network"], client.health()))

    @app.post("/api/v1/run")
    def run():
        try:
            p = _parse(request.get_json(silent=True))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        with run_lock:
            ward, acquisition_s, cached = feed.window(p["patients"], p["window_s"], p["seed"])
            out = orchestrator.run(ward, p["strategy"], p["network"], p["window_s"], p["edge_share"])
        out["workload"] = {"patients": p["patients"], "window_s": p["window_s"], "seed": p["seed"],
                           "ecg_samples_total": sum(r.ecg_samples for r in ward),
                           "acquisition_s": acquisition_s, "acquisition_cached": cached}
        return jsonify(out)

    return app
