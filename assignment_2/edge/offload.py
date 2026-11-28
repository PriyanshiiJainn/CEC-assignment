"""
Computational offloading engine of the Edge node.

Strategies
    local    No offloading - every task (T1-T5) runs inside the Edge container.
    full     Full offloading - the complete task (vitals + ECG of every patient)
             is pseudonymised, encrypted and executed by the Cloud container.
    partial  Partial offloading - the task is divided:
               * T1-T3 (cleaning, NEWS2, alarms, statistics) always stay on the
                 Edge: they are light, latency-critical and keep raw vital signs
                 on-premise;
               * the heavy T4-T5 ECG analytics are split per patient - the Edge
                 analyses some ECGs while the Cloud analyses the others in
                 parallel. The split is chosen by the cost model (or forced via
                 `edge_share` for experiments).
    auto     The decision engine estimates the response time of each strategy
             (WHEN/WHY to offload) and runs the best one.

Network emulation
    All containers run on one VM, so the real Edge->Cloud link is a virtual
    bridge (~0 ms). To study realistic deployments, the Edge adds the delay of a
    chosen network profile (RTT/2 + bytes / bandwidth, per direction) to every
    transfer. The profile "none" disables the emulation.
"""
from __future__ import annotations

import json
import logging
import math
import secrets
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from time import perf_counter

import requests

from common.icu_data import ECG_FS, generate_patient
from common.security import SecureChannel, SecurityError, audit
from common.tasks import analyze_ecg, analyze_vitals, results_digest

log = logging.getLogger("edge")
STRATEGIES = ("local", "full", "partial", "auto")


# ================================================================ network
@dataclass(frozen=True)
class NetworkProfile:
    name: str
    description: str
    rtt_ms: float
    bandwidth_mbps: float

    def one_way_s(self, nbytes: int) -> float:
        delay = self.rtt_ms / 2000.0
        if self.bandwidth_mbps > 0:
            delay += nbytes * 8 / (self.bandwidth_mbps * 1e6)
        return delay


NETWORK_PROFILES = {
    "none": NetworkProfile("none", "Docker bridge only (no emulation)", 0.0, 0.0),
    "lan": NetworkProfile("lan", "Hospital LAN to on-premise server room", 2.0, 1000.0),
    "wan": NetworkProfile("wan", "Fibre WAN to a regional cloud data centre", 30.0, 100.0),
    "constrained": NetworkProfile("constrained", "4G/LTE backup uplink", 80.0, 10.0),
}


# ================================================================ cloud client
class CloudError(Exception):
    pass


def _http_post(url: str, body: bytes, timeout_s: float):
    r = requests.post(url, data=body, timeout=(3.05, timeout_s),
                      headers={"Content-Type": "application/json"})
    return r.status_code, r.headers, r.content


def _http_get(url: str, timeout_s: float):
    r = requests.get(url, timeout=timeout_s)
    return r.status_code, r.headers, r.content


class CloudClient:
    """Sends sealed tasks to the Cloud node (transport is injectable for tests)."""

    def __init__(self, base_url: str, channel: SecureChannel, post=_http_post, get=_http_get,
                 timeout_s: float = 600.0):
        self.base_url = base_url.rstrip("/")
        self.channel = channel
        self._post, self._get = post, get
        self.timeout_s = timeout_s
        self._health, self._health_at = None, 0.0
        self._lock = threading.Lock()

    def health(self, max_age_s: float = 10.0):
        with self._lock:
            if time.monotonic() - self._health_at < max_age_s:
                return self._health
        try:
            status, _, content = self._get(self.base_url + "/health", 2.0)
            info = json.loads(content) if status == 200 else None
        except (requests.RequestException, ValueError):
            info = None
        with self._lock:
            self._health, self._health_at = info, time.monotonic()
        return info

    def submit(self, task: dict, profile: NetworkProfile):
        stamps = {"seal_start": perf_counter()}
        envelope, sizes = self.channel.seal(task, purpose="task.request")
        body = json.dumps(envelope, separators=(",", ":")).encode()
        stamps["seal_end"] = perf_counter()

        up_delay = profile.one_way_s(len(body))
        time.sleep(up_delay)                                   # emulated uplink
        stamps["http_start"] = perf_counter()
        status, headers, content = self._post(self.base_url + "/api/v1/tasks", body, self.timeout_s)
        stamps["http_end"] = perf_counter()
        if status != 200:
            raise CloudError(f"cloud answered HTTP {status}")
        server_s = float(headers.get("X-Server-Time-S", "0") or 0)

        down_delay = profile.one_way_s(len(content))
        time.sleep(down_delay)                                 # emulated downlink
        stamps["open_start"] = perf_counter()
        reply = self.channel.open(json.loads(content), expected_purpose="task.result",
                                  reply_to=envelope["msg_id"])
        stamps["open_end"] = perf_counter()

        http_s = stamps["http_end"] - stamps["http_start"]
        metrics = {
            "seal_s": stamps["seal_end"] - stamps["seal_start"],
            "open_s": stamps["open_end"] - stamps["open_start"],
            "emulated_network_s": up_delay + down_delay,
            "uplink_emulated_s": up_delay, "downlink_emulated_s": down_delay,
            "wire_s": max(0.0, http_s - server_s),
            "cloud_server_s": server_s,
            "bytes_up": len(body), "bytes_down": len(content),
            "plain_bytes_up": sizes["plain_bytes"], "compressed_bytes_up": sizes["compressed_bytes"],
            "stamps": stamps,
        }
        return reply, metrics


OFFLOAD_ERRORS = (CloudError, SecurityError, requests.RequestException, ValueError, KeyError)


# ================================================================ cost model
class CostModel:
    """Estimates the response time of each strategy from calibrated rates.

    Rates are first measured with a micro-benchmark and then refined with an
    exponentially weighted moving average of what every real run observes.
    """
    ALPHA = 0.3
    MIN_GAIN = 0.10        # offload only if it is >= 10 % faster (privacy-first)
    TIE_MARGIN = 0.05      # prefer partial over full when within 5 %

    def __init__(self):
        self._lock = threading.Lock()
        self.edge_ecg_rate = 60_000.0          # ECG samples/s on the Edge
        self.edge_vitals_rate = 3_000.0        # patient-seconds of vitals/s on the Edge
        self.cloud_ecg_rate = None             # ECG samples/s per Cloud worker (observed)
        self.seal_rate = 2_000_000.0           # ECG samples serialised+encrypted /s
        self.wire_bytes_per_sample = 3.5       # JSON + zlib + base64 bytes per ECG sample
        self.cloud_overhead_s_per_mb = 0.02    # cloud decrypt/parse cost
        self.calibrated = False

    def _ewma(self, attr: str, value: float):
        if value and value > 0 and math.isfinite(value):
            with self._lock:
                setattr(self, attr, (1 - self.ALPHA) * getattr(self, attr) + self.ALPHA * value)

    def calibrate_edge(self):
        probe = generate_patient(0, 60, seed=7)
        rec = {"pid": "P-calibration0000", "on_o2": probe.on_o2, "acvpu": probe.acvpu,
               "vitals": probe.vitals, "ecg": {"fs": ECG_FS, "uv": probe.ecg_uv}}
        analyze_ecg(rec)                                       # warm-up
        # repeat so the measurement spans several CFS periods (100 ms) of the
        # container CPU quota - a single short burst would look unthrottled
        t0 = perf_counter()
        for _ in range(3):
            analyze_ecg(rec)
        ecg_s = (perf_counter() - t0) / 3
        t0 = perf_counter()
        analyze_vitals(rec)
        vit_s = perf_counter() - t0
        with self._lock:
            self.edge_ecg_rate = probe.ecg_samples / ecg_s
            self.edge_vitals_rate = 60 / max(vit_s, 1e-6)
            self.calibrated = True
        audit(log, "edge.calibrated", ecg_rate_sps=round(self.edge_ecg_rate),
              vitals_rate=round(self.edge_vitals_rate))

    # ---- observations from real runs
    def observe(self, samples_per_patient: int, comm: dict | None,
                cloud_timing: dict | None, n_edge_ecg: int, n_cloud_ecg: int, n_vitals_edge: int,
                window_s: float, edge_stage: dict):
        if n_edge_ecg and edge_stage.get("ecg_s"):
            self._ewma("edge_ecg_rate", n_edge_ecg * samples_per_patient / edge_stage["ecg_s"])
        if n_vitals_edge and edge_stage.get("vitals_s"):
            self._ewma("edge_vitals_rate", n_vitals_edge * window_s / edge_stage["vitals_s"])
        if comm and n_cloud_ecg:
            samples = n_cloud_ecg * samples_per_patient
            self._ewma("seal_rate", samples / max(comm["seal_s"], 1e-6))
            self._ewma("wire_bytes_per_sample", comm["bytes_up"] / samples)
            overhead = comm["cloud_server_s"] - (cloud_timing or {}).get("compute_s", 0.0)
            self._ewma("cloud_overhead_s_per_mb", overhead / (comm["bytes_up"] / 1e6))
        if cloud_timing and n_cloud_ecg:
            stage = cloud_timing.get("stage_totals_s", {})
            ecg_s = stage.get("t4_rpeak_s", 0.0) + stage.get("t5_hrv_s", 0.0)
            if ecg_s > 0:
                rate = n_cloud_ecg * samples_per_patient / ecg_s
                with self._lock:
                    self.cloud_ecg_rate = rate if self.cloud_ecg_rate is None else \
                        (1 - self.ALPHA) * self.cloud_ecg_rate + self.ALPHA * rate

    # ---- estimates
    def _cloud(self, health):
        workers = int(health.get("workers") or 1)
        rate = self.cloud_ecg_rate or health.get("ecg_rate_sps_per_worker") or self.edge_ecg_rate
        return workers, float(rate)

    def estimate(self, n: int, window_s: float, profile: NetworkProfile, health: dict) -> dict:
        S = int(window_s * ECG_FS)
        workers, r_c = self._cloud(health)
        r_e = self.edge_ecg_rate
        vit_pp = window_s / self.edge_vitals_rate                  # vitals s / patient (edge)
        down_pp = 2_500                                            # result bytes / patient

        def link(k_samples, extra_bytes, n_res):
            up = k_samples * self.wire_bytes_per_sample + extra_bytes
            seal = k_samples / self.seal_rate + extra_bytes / 50e6
            net = profile.one_way_s(int(up)) + profile.one_way_s(n_res * down_pp)
            return seal, net, up / 1e6 * self.cloud_overhead_s_per_mb

        def cloud_ecg(k):
            return math.ceil(k / workers) * S / r_c if k else 0.0

        local = n * vit_pp + n * S / r_e
        seal, net, ovh = link(n * S, n * window_s * 6 * 4, n)
        full = seal + net + ovh + math.ceil(n / workers) * (S / r_c + vit_pp * r_e / r_c)

        best_k, best_t, by_k = 0, local, {}
        for k in range(1, n + 1):
            seal_k, net_k, ovh_k = link(k * S, 0, k)
            edge_path = seal_k + n * vit_pp + (n - k) * S / r_e
            cloud_path = seal_k + net_k + ovh_k + cloud_ecg(k)
            t = max(edge_path, cloud_path)
            by_k[k] = round(t, 4)
            if t < best_t:
                best_k, best_t = k, t
        if best_k == 0:                       # partial must offload at least one ECG
            best_k = min(by_k, key=by_k.get)
            best_t = by_k[best_k]
        return {
            "local": local, "full": full, "partial": best_t, "partial_cloud_ecg": best_k,
            "partial_by_k": by_k,
            "inputs": {"ecg_samples_per_patient": S, "edge_ecg_rate_sps": round(r_e),
                       "cloud_ecg_rate_sps_per_worker": round(r_c), "cloud_workers": workers,
                       "edge_vitals_s_per_patient": round(vit_pp, 4),
                       "wire_bytes_per_sample": round(self.wire_bytes_per_sample, 3),
                       "est_bytes_full_mb": round(n * S * self.wire_bytes_per_sample / 1e6, 3),
                       "network": asdict(profile), "edge_calibrated": self.calibrated},
        }

    def decide(self, n: int, window_s: float, profile: NetworkProfile, health) -> dict:
        if not health:
            return {"strategy": "local", "cloud_ecg_patients": 0, "estimates_s": None,
                    "reasons": ["Cloud node is unreachable -> fail-safe: everything runs on the Edge, "
                                "alarms are never delayed by a network outage."]}
        est = self.estimate(n, window_s, profile, health)
        options = {"local": est["local"], "full": est["full"], "partial": est["partial"]}
        best = min(options, key=options.get)
        speedup = est["inputs"]["cloud_ecg_rate_sps_per_worker"] * est["inputs"]["cloud_workers"] \
            / est["inputs"]["edge_ecg_rate_sps"]
        reasons = [
            f"Edge alone needs ~{est['local']:.2f} s for {n} patient(s) x "
            f"{est['inputs']['ecg_samples_per_patient']:,} ECG samples.",
            f"Cloud has {est['inputs']['cloud_workers']} worker(s) - about {speedup:.1f}x the Edge's "
            f"ECG throughput.",
            f"Shipping every ECG over '{profile.name}' (RTT {profile.rtt_ms:g} ms, "
            f"{profile.bandwidth_mbps:g} Mbit/s) means ~{est['inputs']['est_bytes_full_mb']} MB encrypted.",
        ]
        if best == "full" and est["partial"] <= est["full"] * (1 + self.TIE_MARGIN):
            best = "partial"
            reasons.append("Partial is within 5 % of full -> keep vitals and alarms on the Edge.")
        gain = (est["local"] - options[best]) / est["local"] if est["local"] else 0.0
        if best != "local" and gain < self.MIN_GAIN:
            reasons.append(f"Offloading would save only {gain:.0%} (< {self.MIN_GAIN:.0%}) -> "
                           f"privacy-first: data stays on-premise.")
            best = "local"
        elif best != "local":
            reasons.append(f"'{best}' is estimated {gain:.0%} faster than local execution "
                           f"-> offload.")
        else:
            reasons.append("Network + encryption cost outweighs the Cloud's speed -> run locally.")
        if best == "partial":
            reasons.append(f"Split: vitals/alarms for all {n} patient(s) + "
                           f"{n - est['partial_cloud_ecg']} ECG(s) on the Edge, "
                           f"{est['partial_cloud_ecg']} ECG(s) in the Cloud (balanced finish time).")
        return {"strategy": best,
                "cloud_ecg_patients": est["partial_cloud_ecg"] if best == "partial" else
                (n if best == "full" else 0),
                "estimates_s": {k: round(v, 4) for k, v in options.items()},
                "partial_estimates_by_cloud_ecgs": est["partial_by_k"],
                "inputs": est["inputs"], "reasons": reasons}


# ================================================================ orchestrator
class Orchestrator:
    def __init__(self, client: CloudClient, pseudonymizer, cost_model: CostModel):
        self.client = client
        self.pseudo = pseudonymizer
        self.cost_model = cost_model

    def _minimise(self, p) -> dict:
        """Pseudonymised, minimised analysis view of a patient record."""
        return {"pid": self.pseudo.pseudonym(p.mrn), "on_o2": p.on_o2, "acvpu": p.acvpu,
                "vitals": p.vitals, "ecg": {"fs": ECG_FS, "uv": p.ecg_uv}}

    def run(self, ward: list, strategy: str, profile: NetworkProfile, window_s: float,
            edge_share: float | None = None) -> dict:
        task_id = secrets.token_hex(8)
        n, S = len(ward), ward[0].ecg_samples
        timeline = []
        t_submit = perf_counter()

        def mark(lane, phase, a, b):
            timeline.append({"lane": lane, "phase": phase,
                             "start_s": round(a - t_submit, 6), "end_s": round(b - t_submit, 6)})

        # ---- WHEN / WHY: choose the strategy and the split
        requested, decision = strategy, None
        k_cloud = 0
        if strategy == "auto":
            td = perf_counter()
            decision = self.cost_model.decide(n, window_s, profile, self.client.health())
            mark("edge", "decision", td, perf_counter())
            strategy, k_cloud = decision["strategy"], decision["cloud_ecg_patients"]
        elif strategy == "partial":
            if edge_share is None:
                health = self.client.health()
                k_cloud = self.cost_model.estimate(n, window_s, profile, health)["partial_cloud_ecg"] \
                    if health else n
            else:
                k_cloud = n - int(round(edge_share * n))
        elif strategy == "full":
            k_cloud = n

        # ---- privacy preparation (pseudonymise + minimise)
        tp = perf_counter()
        views = [self._minimise(p) for p in ward]
        beds = {v["pid"]: p.bed for v, p in zip(views, ward)}
        mark("edge", "pseudonymise", tp, perf_counter())
        privacy_prep_s = perf_counter() - tp

        vit, ecg, executed_on = {}, {}, {}
        edge_stage = defaultdict(float)
        comm, cloud_timing, fallback, alarm_ready = None, None, None, None

        def edge_vitals(vs):
            a = perf_counter()
            for v in vs:
                vit[v["pid"]], t = analyze_vitals(v)
                for key, val in t.items():
                    edge_stage[key] += val
            b = perf_counter()
            edge_stage["vitals_s"] += b - a
            mark("edge", "T1-T3 vitals/NEWS2/alarms", a, b)
            return b - a

        def edge_ecg(vs, label="T4-T5 ECG analytics"):
            if not vs:
                return 0.0
            a = perf_counter()
            for v in vs:
                ecg[v["pid"]], t = analyze_ecg(v)
                executed_on[v["pid"]] = "edge"
                for key, val in t.items():
                    edge_stage[key] += val
            b = perf_counter()
            edge_stage["ecg_s"] += b - a
            mark("edge", label, a, b)
            return b - a

        def absorb(reply, expected):
            got = set()
            for item in reply["results"]:
                pid = item["pid"]
                if pid not in expected:
                    raise SecurityError("cloud returned an unexpected record")
                if "vitals" in item:
                    vit[pid] = item["vitals"]
                if "ecg" in item:
                    ecg[pid] = item["ecg"]
                    executed_on[pid] = "cloud"
                got.add(pid)
            if got != expected:
                raise CloudError("cloud result is incomplete")

        def mark_comm(m):
            s = m["stamps"]
            cloud_start = s["http_start"] + m["wire_s"] / 2
            mark("edge-io", "serialise+encrypt", s["seal_start"], s["seal_end"])
            mark("network", "uplink", s["seal_end"], cloud_start)
            mark("cloud", "decrypt+compute+encrypt", cloud_start, cloud_start + m["cloud_server_s"])
            mark("network", "downlink", cloud_start + m["cloud_server_s"], s["open_start"])
            mark("edge-io", "decrypt+verify", s["open_start"], s["open_end"])

        edge_compute = 0.0
        if strategy == "local":
            edge_compute += edge_vitals(views)
            alarm_ready = perf_counter()
            edge_compute += edge_ecg(views)

        elif strategy == "full":
            task = {"task_id": task_id, "mode": "full", "patients": views}
            try:
                reply, comm = self.client.submit(task, profile)
                absorb(reply, set(beds))
                cloud_timing = reply["timing"]
                mark_comm(comm)
                alarm_ready = perf_counter()
            except OFFLOAD_ERRORS as exc:
                fallback = f"cloud unavailable ({type(exc).__name__}) - executed locally"
                edge_compute += edge_vitals(views)
                alarm_ready = perf_counter()
                edge_compute += edge_ecg(views, "T4-T5 ECG analytics (fallback)")

        elif strategy == "partial":
            cloud_views, edge_views = views[n - k_cloud:], views[:n - k_cloud]
            task = {"task_id": task_id, "mode": "ecg",
                    "patients": [{"pid": v["pid"], "ecg": v["ecg"]} for v in cloud_views]}
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(self.client.submit, task, profile) if cloud_views else None
                edge_compute += edge_vitals(views)          # alarms never wait for the cloud
                alarm_ready = perf_counter()
                edge_compute += edge_ecg(edge_views)
                if future is not None:
                    try:
                        reply, comm = future.result()
                        absorb(reply, {v["pid"] for v in cloud_views})
                        cloud_timing = reply["timing"]
                        mark_comm(comm)
                    except OFFLOAD_ERRORS as exc:
                        fallback = f"cloud unavailable ({type(exc).__name__}) - cloud share executed locally"
                        edge_compute += edge_ecg(cloud_views, "T4-T5 ECG analytics (fallback)")
        else:
            raise ValueError("unknown strategy")

        # ---- merge, verify, re-identify (bed) for the ICU dashboard
        tm = perf_counter()
        results = {pid: {"vitals": vit[pid], "ecg": ecg[pid]} for pid in beds}
        digest = results_digest(results)
        summary = _ward_summary(results, beds, executed_on)
        t_done = perf_counter()
        mark("edge", "merge+verify", tm, t_done)

        cloud_compute = cloud_timing["compute_s"] if cloud_timing else 0.0
        if fallback or strategy == "local":
            execution = edge_compute
        elif strategy == "full":
            execution = cloud_compute
        else:
            execution = max(edge_compute, cloud_compute)

        n_cloud_ecg = 0 if fallback else sum(1 for p in executed_on.values() if p == "cloud")
        self.cost_model.observe(S, comm, cloud_timing,
                                n_edge_ecg=n - n_cloud_ecg, n_cloud_ecg=n_cloud_ecg,
                                n_vitals_edge=0 if (strategy == "full" and not fallback) else n,
                                window_s=window_s, edge_stage=edge_stage)

        metrics = {
            "execution_time_s": execution,
            "response_time_s": t_done - t_submit,
            "alarm_latency_s": (alarm_ready or t_done) - t_submit,
            "edge_compute_s": edge_compute,
            "cloud_compute_s": cloud_compute,
            "privacy_prep_s": privacy_prep_s,
            "merge_s": t_done - tm,
            "edge_stage_s": dict(edge_stage),
            "cloud_stage_s": (cloud_timing or {}).get("stage_totals_s", {}),
            "cloud_workers": (cloud_timing or {}).get("workers", 0),
        }
        if comm:
            metrics.update({k: v for k, v in comm.items() if k != "stamps"})
        privacy = {
            "identifiers_sent_to_cloud": False,
            "pseudonymisation": "HMAC-SHA256 (key held only by the Edge)",
            "encryption": "AES-256-GCM, header authenticated, replay-protected",
            "fields_sent_to_cloud": (["pid", "on_o2", "acvpu", "vitals", "ecg"] if strategy == "full"
                                     else ["pid", "ecg"] if strategy == "partial" and k_cloud else []),
            "records_sent_to_cloud": 0 if fallback else (n if strategy == "full" else
                                                        k_cloud if strategy == "partial" else 0),
        }
        audit(log, "edge.run", task_id=task_id, requested=requested, executed=strategy,
              n_records=n, network=profile.name, cloud_ecg=n_cloud_ecg,
              response_s=round(metrics["response_time_s"], 4),
              execution_s=round(execution, 4), fallback=bool(fallback))
        return {
            "task_id": task_id,
            "strategy_requested": requested,
            "strategy_executed": strategy,
            "split": {"edge_ecg_patients": n - n_cloud_ecg, "cloud_ecg_patients": n_cloud_ecg,
                      "vitals_on": "cloud" if strategy == "full" and not fallback else "edge"},
            "fallback": fallback,
            "decision": decision,
            "network": asdict(profile),
            "metrics": metrics,
            "timeline": timeline,
            "privacy": privacy,
            "results_digest": digest,
            "ward": summary,
        }


def _ward_summary(results: dict, beds: dict, executed_on: dict) -> list:
    rows = []
    for pid, res in results.items():
        v, e = res["vitals"], res["ecg"]
        stats = v["statistics"]
        rows.append({
            "bed": beds[pid], "pid": pid,
            "news2": v["news2"]["current_score"], "news2_risk": v["news2"]["current_risk"],
            "alarms": sorted({a["code"] for a in v["alarms"]}),
            "hr_mean_bpm": e["ecg"]["hr_mean_bpm"],
            "spo2_mean": stats["spo2"]["mean"] if stats.get("spo2") else None,
            "map_mean": stats["map"]["mean"] if stats.get("map") else None,
            "sdnn_ms": e["hrv"].get("sdnn_ms"), "rmssd_ms": e["hrv"].get("rmssd_ms"),
            "lf_hf_ratio": e["hrv"].get("lf_hf_ratio"),
            "ecg_analysed_on": executed_on.get(pid, "edge"),
        })
    rows.sort(key=lambda r: r["bed"])
    return rows
