#!/usr/bin/env python3
"""
Step-by-step demonstration for the report screenshots (run on the VM).

    python3 scripts/demo.py                 # strategies + decision engine + security
    python3 scripts/demo.py --outage        # also: stop the cloud and show fail-safe fallback

Sections
    1. Containers and networks
    2. WHEN / WHY: decision engine for different networks and ward sizes
    3. HOW: Local, Full and Partial offloading on the same data window
    4. Task transfer seen from the containers (docker logs)
    5. Security checks (missing token, cloud not reachable from the host)
    6. (optional) Cloud outage -> automatic fallback to the Edge
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
BAR = "=" * 78


def section(title):
    print(f"\n{BAR}\n{title}\n{BAR}")


def sh(cmd):
    print(f"$ {' '.join(cmd)}")
    out = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT)
    print((out.stdout or out.stderr).rstrip())


def show_run(out):
    m, sp, pr = out["metrics"], out["split"], out["privacy"]
    print(f"  strategy requested/executed : {out['strategy_requested']} -> {out['strategy_executed']}"
          + (f"   FALLBACK: {out['fallback']}" if out["fallback"] else ""))
    print(f"  where tasks ran             : vitals+alarms on {sp['vitals_on']}, "
          f"ECG analytics edge={sp['edge_ecg_patients']} / cloud={sp['cloud_ecg_patients']} patients")
    print(f"  task execution time         : {m['execution_time_s']:.3f} s "
          f"(edge compute {m['edge_compute_s']:.3f} s, cloud compute {m['cloud_compute_s']:.3f} s)")
    print(f"  end-to-end response time    : {m['response_time_s']:.3f} s")
    print(f"  alarms available after      : {m['alarm_latency_s']:.3f} s")
    if m.get("bytes_up"):
        print(f"  transfer edge->cloud        : {m['plain_bytes_up'] / 1e6:.2f} MB JSON -> "
              f"{m['bytes_up'] / 1e6:.2f} MB compressed+encrypted, cloud->edge {m['bytes_down'] / 1e3:.1f} kB")
        print(f"  overheads                   : encrypt {m['seal_s']:.3f} s, decrypt {m['open_s']:.3f} s, "
              f"network {m['emulated_network_s'] + m['wire_s']:.3f} s")
    print(f"  privacy                     : identifiers sent={pr['identifiers_sent_to_cloud']}, "
          f"records sent={pr['records_sent_to_cloud']}, fields={pr['fields_sent_to_cloud']}")
    print(f"  results digest              : {out['results_digest'][:16]}...")


def ward_table(out):
    print(f"  {'bed':<8}{'NEWS2':>6} {'risk':<11}{'HR':>7}{'SpO2':>7}{'MAP':>7}{'SDNN':>7}{'RMSSD':>7}"
          f"  {'ECG on':<6} alarms")
    for r in out["ward"]:
        f = lambda v, nd=1: "-" if v is None else f"{v:.{nd}f}"  # noqa: E731
        print(f"  {r['bed']:<8}{f(r['news2'], 0):>6} {r['news2_risk']:<11}{f(r['hr_mean_bpm']):>7}"
              f"{f(r['spo2_mean']):>7}{f(r['map_mean']):>7}{f(r['sdnn_ms']):>7}{f(r['rmssd_ms']):>7}"
              f"  {r['ecg_analysed_on']:<6} {', '.join(r['alarms']) or '-'}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://127.0.0.1:5000")
    ap.add_argument("--token-file", default=str(ROOT / "secrets" / "edge_api_token"))
    ap.add_argument("--patients", type=int, default=8)
    ap.add_argument("--network", default="wan")
    ap.add_argument("--outage", action="store_true", help="stop the cloud container to show fallback")
    args = ap.parse_args()
    s = requests.Session()
    s.headers["Authorization"] = "Bearer " + Path(args.token_file).read_text().strip()

    def run(strategy, **kw):
        body = {"strategy": strategy, "patients": args.patients, "window_s": 300,
                "network": args.network, "seed": 42, **kw}
        r = s.post(args.url + "/api/v1/run", json=body, timeout=900)
        r.raise_for_status()
        return r.json()

    section("1. Containers and networks")
    sh(["docker", "compose", "ps"])
    sh(["docker", "network", "ls", "--filter", "name=icu-offloading"])
    status = s.get(args.url + "/api/v1/status", timeout=10).json()
    print(f"\nEdge -> Cloud health: {status['cloud']}")

    section("2. WHEN / WHY to offload - decision engine (dry run, nothing is executed)")
    run("local")                                   # buffers the data window + calibration
    for n, net in ((1, "wan"), (args.patients, "lan"), (args.patients, "wan"),
                   (args.patients, "constrained"), (32, "wan")):
        d = s.get(args.url + "/api/v1/decision", params={"patients": n, "network": net,
                                                          "window_s": 300}, timeout=30).json()
        print(f"\n[{n} patient(s), network={net}] -> {d['strategy'].upper()}  estimates(s)={d['estimates_s']}")
        for reason in d["reasons"]:
            print(f"   - {reason}")

    section(f"3. HOW - the three strategies on the same {args.patients}-patient window ({args.network})")
    results = {}
    for strategy in ("local", "full", "partial", "auto"):
        print(f"\n--- {strategy.upper()} ---")
        results[strategy] = run(strategy)
        show_run(results[strategy])
    print("\nICU dashboard (re-identified by bed on the Edge only), from the PARTIAL run:")
    ward_table(results["partial"])
    same = len({r["results_digest"] for r in results.values()}) == 1
    print(f"\nAll strategies produced identical clinical results: {'YES' if same else 'NO'}")

    section("4. Task transfer seen from inside the containers")
    sh(["docker", "logs", "--tail", "6", "icu-edge"])
    sh(["docker", "logs", "--tail", "6", "icu-cloud"])

    section("5. Security checks")
    r = requests.post(args.url + "/api/v1/run", json={"strategy": "local"}, timeout=10)
    print(f"Request without API token          -> HTTP {r.status_code} {r.text.strip()}")
    try:
        requests.get("http://127.0.0.1:6000/health", timeout=2)
        print("Cloud reachable from host           -> YES (unexpected!)")
    except requests.RequestException:
        print("Cloud reachable from host           -> NO (internal backhaul network only)")
    sh(["docker", "exec", "icu-cloud", "ls", "/run/secrets"])
    sh(["docker", "exec", "icu-edge", "id"])

    if args.outage:
        section("6. Cloud outage -> fail-safe fallback")
        sh(["docker", "stop", "icu-cloud"])
        time.sleep(1)
        for strategy in ("full", "auto"):
            print(f"\n--- {strategy.upper()} while the cloud is down ---")
            show_run(run(strategy))
        sh(["docker", "start", "icu-cloud"])
        print("Cloud restarted. (Give it ~10 s to become healthy.)")


if __name__ == "__main__":
    try:
        main()
    except requests.RequestException as exc:
        sys.exit(f"Could not reach the edge API: {exc}\nIs the stack running? docker compose up -d")
