"""
Cloud Node - Flask REST API.

Receives encrypted, pseudonymised computational tasks from the Edge node,
executes them on a pool of worker processes (the Cloud has more CPU cores than
the Edge) and returns encrypted results.

Endpoints
    GET  /health         liveness + capacity information (no patient data)
    POST /api/v1/tasks   AES-256-GCM sealed task  ->  sealed result
"""
from __future__ import annotations

import logging
import multiprocessing
import os
import threading
from concurrent.futures import ProcessPoolExecutor
from time import perf_counter

from flask import Flask, jsonify, request

from common.icu_data import generate_patient
from common.security import PSEUDONYM_RE, SecureChannel, SecurityError, audit, load_key
from common.tasks import process_patient

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("cloud")

MAX_PATIENTS_PER_TASK = 64
# Data minimisation is enforced here too: the Cloud rejects any record that
# carries a field it does not need (e.g. MRN, name, bed) or a raw identifier.
ALLOWED_FIELDS = {
    "full": {"pid", "on_o2", "acvpu", "vitals", "ecg"},
    "ecg": {"pid", "ecg"},
}
PARTS = {"full": ("vitals", "ecg"), "ecg": ("ecg",)}


class ComputeEngine:
    """Process pool sized to the Cloud's CPU allocation + self-calibration."""

    def __init__(self, workers: int):
        self.workers = max(1, workers)
        ctx = multiprocessing.get_context("spawn")
        self.pool = ProcessPoolExecutor(max_workers=self.workers, mp_context=ctx)
        self.ecg_rate_per_worker = None          # ECG samples / s / worker
        threading.Thread(target=self._calibrate, daemon=True).start()

    def _calibrate(self):
        probe = generate_patient(0, 60, seed=7)
        rec = {"pid": "P-calibration0000", "ecg": {"fs": 250, "uv": probe.ecg_uv}}
        self.run([rec] * self.workers, ("ecg",))          # warm up every worker
        t0 = perf_counter()
        _, timing = self.run([rec] * self.workers, ("ecg",))
        wall = perf_counter() - t0
        self.ecg_rate_per_worker = len(probe.ecg_uv) / max(wall, 1e-6)
        audit(log, "cloud.calibrated", workers=self.workers,
              ecg_rate_sps_per_worker=round(self.ecg_rate_per_worker))

    def run(self, records: list, parts: tuple):
        t0 = perf_counter()
        futures = [self.pool.submit(process_patient, rec, parts) for rec in records]
        out = [f.result() for f in futures]
        return out, {"compute_s": perf_counter() - t0,
                     "per_patient_s": [round(sum(t.values()), 6) for _, _, t in out]}


def _validate_task(task: dict):
    if not isinstance(task, dict):
        raise ValueError("task must be an object")
    mode = task.get("mode")
    if mode not in ALLOWED_FIELDS:
        raise ValueError("unknown task mode")
    patients = task.get("patients")
    if not isinstance(patients, list) or not 1 <= len(patients) <= MAX_PATIENTS_PER_TASK:
        raise ValueError("invalid patient list")
    for rec in patients:
        if not isinstance(rec, dict) or set(rec) - ALLOWED_FIELDS[mode]:
            raise PermissionError("record contains fields the cloud is not allowed to receive")
        if not isinstance(rec.get("pid"), str) or not PSEUDONYM_RE.match(rec["pid"]):
            raise PermissionError("record is not pseudonymised")
        ecg = rec.get("ecg")
        if not isinstance(ecg, dict) or ecg.get("fs") != 250 or not isinstance(ecg.get("uv"), list):
            raise ValueError("invalid ECG block")
    return mode, patients


def create_app() -> Flask:
    app = Flask("cloud")
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024 * 1024
    channel = SecureChannel(load_key("edge_cloud_key"), sender="cloud")
    engine = ComputeEngine(int(os.environ.get("CLOUD_WORKERS") or os.cpu_count() or 1))

    @app.after_request
    def _security_headers(resp):
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    @app.get("/health")
    def health():
        return jsonify(status="ok", node="cloud", workers=engine.workers,
                       calibrated=engine.ecg_rate_per_worker is not None,
                       ecg_rate_sps_per_worker=engine.ecg_rate_per_worker)

    @app.post("/api/v1/tasks")
    def tasks():
        t0 = perf_counter()
        envelope = request.get_json(silent=True)
        try:
            task = channel.open(envelope, expected_purpose="task.request")
        except SecurityError as exc:
            audit(log, "cloud.task.rejected", reason=str(exc), remote=request.remote_addr)
            return jsonify(error="unauthorized"), 401
        try:
            mode, patients = _validate_task(task)
        except PermissionError as exc:
            audit(log, "cloud.task.rejected", reason=str(exc))
            return jsonify(error="forbidden"), 403
        except ValueError as exc:
            audit(log, "cloud.task.invalid", reason=str(exc))
            return jsonify(error="invalid task"), 422
        t_decrypt = perf_counter() - t0

        outputs, timing = engine.run(patients, PARTS[mode])
        results = [{"pid": pid, **res} for pid, res, _ in outputs]
        stage_totals: dict[str, float] = {}
        for _, _, t in outputs:
            for k, v in t.items():
                stage_totals[k] = stage_totals.get(k, 0.0) + v

        reply = {"task_id": task.get("task_id"), "mode": mode, "results": results,
                 "timing": {"decrypt_s": t_decrypt, "compute_s": timing["compute_s"],
                            "per_patient_s": timing["per_patient_s"],
                            "stage_totals_s": stage_totals, "workers": engine.workers}}
        sealed, _ = channel.seal(reply, purpose="task.result", reply_to=envelope["msg_id"])
        resp = jsonify(sealed)
        resp.headers["X-Server-Time-S"] = f"{perf_counter() - t0:.6f}"
        audit(log, "cloud.task.done", task_id=task.get("task_id"), mode=mode,
              n_records=len(patients), compute_s=round(timing["compute_s"], 4),
              workers=engine.workers)
        return resp

    return app
