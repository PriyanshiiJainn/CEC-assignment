#!/usr/bin/env python3
"""
Performance evaluation of Local / Full / Partial offloading (run on the VM).

Prerequisite: the containers are running (docker compose up -d).

    python3 scripts/run_experiments.py            # full suite   (~15-25 min on a VM)
    python3 scripts/run_experiments.py --quick    # smoke test   (~3-5 min)

Experiments
    E1 strategies : 8 patients, 5-min window, WAN       -> local / full / partial / auto
    E2 scaling    : 1..32 patients, WAN                 -> local / full / partial
    E3 network    : LAN / WAN / 4G, 8 patients          -> local / full / partial / auto
    E4 split      : partial with a forced Edge share    -> 0 %, 25 %, 50 %, 75 %, 100 %
    E5 resources  : sustained load per strategy while sampling `docker stats`

Strategies are interleaved inside every repetition (round-robin) so slow drift
of the VM affects all strategies equally. Outputs go to results/:
    runs.csv, docker_stats.csv, summary.json, sample_<strategy>.json
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
import subprocess
import sys
import threading
import time
from collections import defaultdict
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "results"
FIELDS = [
    "experiment", "rep", "strategy", "executed", "patients", "window_s", "network", "edge_share",
    "cloud_ecg_patients", "execution_time_s", "response_time_s", "alarm_latency_s", "client_rtt_s",
    "edge_compute_s", "cloud_compute_s", "privacy_prep_s", "seal_s", "open_s", "emulated_network_s",
    "wire_s", "cloud_server_s", "merge_s", "bytes_up", "bytes_down", "plain_bytes_up",
    "est_local_s", "est_full_s", "est_partial_s", "fallback", "results_digest", "timestamp",
]


class DockerStatsSampler(threading.Thread):
    """Samples `docker stats` for both containers in the background."""

    def __init__(self, containers=("icu-edge", "icu-cloud")):
        super().__init__(daemon=True)
        self.containers = list(containers)
        self.label = "idle"
        self.rows = []
        self._stop = threading.Event()
        self.available = True

    def run(self):
        while not self._stop.is_set():
            try:
                out = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{json .}}",
                                      *self.containers], capture_output=True, text=True, timeout=30)
            except (OSError, subprocess.TimeoutExpired) as exc:
                print(f"[stats] docker stats unavailable: {exc}", file=sys.stderr)
                self.available = False
                return
            if out.returncode != 0:
                print(f"[stats] docker stats failed: {out.stderr.strip()}", file=sys.stderr)
                self.available = False
                return
            ts, label = time.time(), self.label
            for line in out.stdout.splitlines():
                try:
                    s = json.loads(line)
                except ValueError:
                    continue
                self.rows.append({
                    "timestamp": round(ts, 3), "phase": label, "container": s.get("Name"),
                    "cpu_pct": float(s.get("CPUPerc", "0%").rstrip("%") or 0),
                    "mem_usage": s.get("MemUsage", "").split("/")[0].strip(),
                    "mem_pct": float(s.get("MemPerc", "0%").rstrip("%") or 0),
                    "net_io": s.get("NetIO", ""),
                })

    def stop(self):
        self._stop.set()


class Runner:
    def __init__(self, base_url: str, token: str):
        self.base = base_url.rstrip("/")
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Bearer {token}"
        self.rows = []
        self.samples = {}

    def run(self, experiment, rep, strategy, patients, window_s, network, edge_share=None,
            record=True):
        body = {"strategy": strategy, "patients": patients, "window_s": window_s,
                "network": network, "seed": 42}
        if edge_share is not None:
            body["edge_share"] = edge_share
        t0 = time.perf_counter()
        r = self.session.post(self.base + "/api/v1/run", json=body, timeout=900)
        rtt = time.perf_counter() - t0
        r.raise_for_status()
        out = r.json()
        if not record:
            return out
        m = out["metrics"]
        est = (out.get("decision") or {}).get("estimates_s") or {}
        row = {
            "experiment": experiment, "rep": rep, "strategy": strategy,
            "executed": out["strategy_executed"], "patients": patients, "window_s": window_s,
            "network": network, "edge_share": "" if edge_share is None else edge_share,
            "cloud_ecg_patients": out["split"]["cloud_ecg_patients"],
            "client_rtt_s": rtt, "fallback": out["fallback"] or "",
            "results_digest": out["results_digest"], "timestamp": time.time(),
            "est_local_s": est.get("local", ""), "est_full_s": est.get("full", ""),
            "est_partial_s": est.get("partial", ""),
        }
        for f in FIELDS:
            if f not in row:
                row[f] = m.get(f, 0)
        self.rows.append(row)
        if experiment == "E1" and strategy not in self.samples:
            self.samples[strategy] = out
        print(f"  {experiment} rep{rep} {strategy:<7}->{out['strategy_executed']:<7} n={patients:<2} "
              f"{network:<11} exec={m['execution_time_s']:.3f}s resp={m['response_time_s']:.3f}s "
              f"alarm={m['alarm_latency_s']:.3f}s cloudECG={out['split']['cloud_ecg_patients']}")
        return out


def summarise(rows):
    groups = defaultdict(list)
    for r in rows:
        groups[(r["experiment"], r["strategy"], r["patients"], r["network"], str(r["edge_share"]))].append(r)
    summary = []
    for (exp, strat, n, net, share), rs in sorted(groups.items(), key=lambda kv: str(kv[0])):
        entry = {"experiment": exp, "strategy": strat, "patients": n, "network": net,
                 "edge_share": share, "runs": len(rs),
                 "executed": sorted({r["executed"] for r in rs})}
        for metric in ("execution_time_s", "response_time_s", "alarm_latency_s", "client_rtt_s",
                       "bytes_up"):
            vals = [float(r[metric]) for r in rs]
            entry[metric] = {"mean": statistics.mean(vals), "median": statistics.median(vals),
                             "sd": statistics.stdev(vals) if len(vals) > 1 else 0.0,
                             "min": min(vals), "max": max(vals)}
        summary.append(entry)
    digests = defaultdict(set)
    for r in rows:
        digests[(r["patients"], r["window_s"])].add(r["results_digest"])
    consistent = all(len(d) == 1 for d in digests.values())
    return summary, consistent


def main():
    global OUT
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://127.0.0.1:5000")
    ap.add_argument("--token-file", default=str(ROOT / "secrets" / "edge_api_token"))
    ap.add_argument("--quick", action="store_true", help="fewer repetitions / sizes")
    ap.add_argument("--reps", type=int, default=None, help="repetitions per configuration")
    ap.add_argument("--window", type=int, default=300, help="analysis window in seconds")
    ap.add_argument("--load-seconds", type=int, default=None, help="duration of each E5 load phase")
    ap.add_argument("--only", default="E1,E2,E3,E4,E5", help="comma-separated experiments to run")
    ap.add_argument("--out", default=str(OUT), help="output folder (default: results/)")
    args = ap.parse_args()
    OUT = Path(args.out)

    token = Path(args.token_file).read_text().strip()
    reps = args.reps or (2 if args.quick else 5)
    load_s = args.load_seconds or (15 if args.quick else 40)
    sizes = [1, 4, 8, 16] if args.quick else [1, 2, 4, 8, 16, 32]
    only = set(args.only.split(","))
    W = args.window
    OUT.mkdir(exist_ok=True)

    runner = Runner(args.url, token)
    for _ in range(60):                                   # wait until the edge is up
        try:
            if requests.get(args.url + "/health", timeout=2).ok:
                break
        except requests.RequestException:
            pass
        time.sleep(2)
    status = runner.session.get(args.url + "/api/v1/status", timeout=10).json()
    if not status.get("cloud"):
        sys.exit("Cloud node is not reachable from the edge - check `docker compose ps`.")
    print(f"Edge OK, cloud workers={status['cloud'].get('workers')}, "
          f"cloud calibrated={status['cloud'].get('calibrated')}")

    sampler = DockerStatsSampler()
    sampler.start()
    started = time.time()

    def warm(patients, network="wan"):
        for s in ("local", "full", "partial"):        # builds the data window + calibrates
            runner.run("warmup", 0, s, patients, W, network, record=False)

    if "E1" in only:
        print("\nE1 - strategy comparison (8 patients, WAN)")
        sampler.label = "E1"
        warm(8)
        for rep in range(1, 2 * reps + 1):
            for s in ("local", "full", "partial", "auto"):
                runner.run("E1", rep, s, 8, W, "wan")

    if "E2" in only:
        print("\nE2 - scaling with the number of patients (WAN)")
        sampler.label = "E2"
        for n in sizes:
            warm(n)
            for rep in range(1, reps + 1):
                for s in ("local", "full", "partial"):
                    runner.run("E2", rep, s, n, W, "wan")

    if "E3" in only:
        print("\nE3 - network conditions (8 patients)")
        sampler.label = "E3"
        warm(8)
        for net in ("lan", "wan", "constrained"):
            for rep in range(1, reps + 1):
                for s in ("local", "full", "partial", "auto"):
                    runner.run("E3", rep, s, 8, W, net)

    if "E4" in only:
        print("\nE4 - partial offloading split sweep (8 patients, WAN)")
        sampler.label = "E4"
        warm(8)
        for rep in range(1, reps + 1):
            for share in (0.0, 0.25, 0.5, 0.75, 1.0):
                runner.run("E4", rep, "partial", 8, W, "wan", edge_share=share)
            runner.run("E4", rep, "auto", 8, W, "wan")

    if "E5" in only and sampler.available:
        print(f"\nE5 - sustained load, {load_s}s per strategy (docker stats)")
        warm(8)
        for s in ("idle", "local", "full", "partial"):
            sampler.label = f"E5-{s}"
            end = time.time() + load_s
            if s == "idle":
                time.sleep(load_s)
                continue
            rep = 0
            while time.time() < end:
                rep += 1
                runner.run("E5", rep, s, 8, W, "wan")

    sampler.label = "done"
    sampler.stop()

    with open(OUT / "runs.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(runner.rows)
    with open(OUT / "docker_stats.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["timestamp", "phase", "container", "cpu_pct",
                                           "mem_usage", "mem_pct", "net_io"])
        w.writeheader()
        w.writerows(sampler.rows)
    for strategy, out in runner.samples.items():
        (OUT / f"sample_{strategy}.json").write_text(json.dumps(out, indent=2))

    summary, consistent = summarise(runner.rows)
    (OUT / "summary.json").write_text(json.dumps(
        {"consistency_check_passed": consistent, "window_s": W, "reps": reps,
         "duration_s": round(time.time() - started, 1), "edge_status": status,
         "groups": summary}, indent=2, default=str))

    print("\nE1 summary (mean +- sd, seconds)")
    print(f"{'strategy':<9}{'execution':>18}{'response':>18}{'alarm latency':>18}")
    for e in summary:
        if e["experiment"] == "E1":
            f = lambda k: f"{e[k]['mean']:.3f} +- {e[k]['sd']:.3f}"  # noqa: E731
            print(f"{e['strategy']:<9}{f('execution_time_s'):>18}{f('response_time_s'):>18}"
                  f"{f('alarm_latency_s'):>18}")
    print(f"\nConsistency check (all strategies -> identical clinical results): "
          f"{'PASSED' if consistent else 'FAILED'}")
    print(f"Results written to {OUT}. Next: python3 scripts/plot_results.py")


if __name__ == "__main__":
    main()
