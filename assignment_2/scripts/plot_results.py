#!/usr/bin/env python3
"""
Turn results/*.csv into report figures (results/figures/*.png) and Markdown
tables (results/tables.md).   Usage:  python3 scripts/plot_results.py
"""
from __future__ import annotations

import csv
import json
import statistics
from collections import defaultdict
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "results"
FIG = RES / "figures"

# fixed colour per strategy (identity never changes between figures)
COLORS = {"local": "#257de0", "full": "#f47230", "partial": "#00b894", "auto": "#f2a600"}
LABELS = {"local": "Local (no offloading)", "full": "Full offloading",
          "partial": "Partial offloading", "auto": "Auto (decision engine)"}
TEXT, TEXT2, GRID = "#191919", "#666666", "#e6e6e6"
LANES = {"edge": "edge compute", "edge-io": "edge I/O thread", "network": "network",
         "cloud": "cloud"}
NETS = {"lan": "LAN\n2 ms, 1 Gbit/s", "wan": "WAN\n30 ms, 100 Mbit/s",
        "constrained": "4G/LTE\n80 ms, 10 Mbit/s"}

plt.rcParams.update({
    "font.size": 10, "axes.edgecolor": "#bdbdbd", "axes.labelcolor": TEXT2,
    "xtick.color": TEXT2, "ytick.color": TEXT2, "text.color": TEXT,
    "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True,
    "grid.color": GRID, "grid.linewidth": 0.8, "axes.axisbelow": True,
    "axes.titleweight": "bold", "axes.titlesize": 11, "figure.dpi": 150,
    "savefig.bbox": "tight", "legend.frameon": False,
})


def load_runs():
    with open(RES / "runs.csv", newline="") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        for k, v in r.items():
            try:
                r[k] = float(v) if k not in ("results_digest",) else v
            except (TypeError, ValueError):
                pass
    return rows


def fmt_s(v):
    return f"{v * 1000:.0f} ms" if v < 0.1 else f"{v:.2f} s"


def agg(rows, metric):
    vals = [r[metric] for r in rows]
    return (statistics.mean(vals), statistics.stdev(vals) if len(vals) > 1 else 0.0) if vals else (0, 0)


def pick(rows, **kw):
    return [r for r in rows if all(r[k] == v for k, v in kw.items())]


def save(fig, name):
    FIG.mkdir(parents=True, exist_ok=True)
    fig.savefig(FIG / name)
    plt.close(fig)
    print(f"  wrote results/figures/{name}")


# ------------------------------------------------------------------ figures
def fig_strategies(rows):
    e1 = pick(rows, experiment="E1")
    if not e1:
        return
    strategies = [s for s in ("local", "full", "partial", "auto") if pick(e1, strategy=s)]
    panels = (("execution_time_s", "Task execution time"),
              ("response_time_s", "End-to-end response time"),
              ("alarm_latency_s", "Time until alarms are available"))
    fig, axes = plt.subplots(1, 3, figsize=(12, 3.8), sharey=True)
    for ax, (metric, title) in zip(axes, panels):
        for i, s in enumerate(strategies):
            m, sd = agg(pick(e1, strategy=s), metric)
            ax.bar(i, m, width=0.62, color=COLORS[s], edgecolor="white", linewidth=1.5,
                   yerr=sd, error_kw={"ecolor": TEXT2, "capsize": 3, "lw": 1})
            ax.text(i, m + sd, fmt_s(m), ha="center", va="bottom", fontsize=9, color=TEXT)
        ax.set_xticks(range(len(strategies)), [s.capitalize() for s in strategies])
        ax.set_title(title, loc="left")
        ax.grid(axis="x", visible=False)
    axes[0].set_ylabel("seconds (mean ± sd)")
    n, w = int(e1[0]["patients"]), int(e1[0]["window_s"])
    fig.suptitle(f"E1 - Offloading strategies, {n} ICU patients, {w}-s window, WAN link",
                 x=0.01, ha="left", fontsize=12, fontweight="bold")
    fig.tight_layout()
    save(fig, "fig1_strategies.png")


PHASE_CAT = [("decrypt+compute", "Cloud compute", COLORS["full"]),
             ("pseudonymise", "Privacy / security", "#6a4ce2"),
             ("encrypt", "Privacy / security", "#6a4ce2"),
             ("decrypt+verify", "Privacy / security", "#6a4ce2"),
             ("uplink", "Network transfer", "#9e9e9e"),
             ("downlink", "Network transfer", "#9e9e9e"),
             ("T1-T3", "Edge compute: vitals + alarms", "#0f4a96"),
             ("T4-T5", "Edge compute: ECG analytics", COLORS["local"]),
             ("merge", "Merge / decision", "#ee7fac"),
             ("decision", "Merge / decision", "#ee7fac")]


def _phase_style(phase):
    for key, label, color in PHASE_CAT:
        if key in phase:
            return label, color
    return "Other", "#bdbdbd"


def fig_timeline():
    samples = {s: RES / f"sample_{s}.json" for s in ("local", "full", "partial")}
    samples = {s: json.loads(p.read_text()) for s, p in samples.items() if p.exists()}
    if not samples:
        return
    lanes = []
    for s, out in samples.items():
        for lane in ("edge", "edge-io", "network", "cloud"):
            if any(ev["lane"] == lane for ev in out["timeline"]):
                lanes.append((s, lane))
    fig, ax = plt.subplots(figsize=(12, 0.55 * len(lanes) + 1.6))
    seen = {}
    for y, (s, lane) in enumerate(reversed(lanes)):
        for ev in samples[s]["timeline"]:
            if ev["lane"] != lane:
                continue
            label, color = _phase_style(ev["phase"])
            width = max(ev["end_s"] - ev["start_s"], 0.002)
            ax.barh(y, width, left=ev["start_s"], height=0.62, color=color,
                    edgecolor="white", linewidth=1.0)
            seen.setdefault(label, color)
    ax.set_yticks(range(len(lanes)),
                  [f"{s.capitalize()} · {LANES[lane]}" for s, lane in reversed(lanes)])
    for s, out in samples.items():
        ys = [i for i, (ls, _) in enumerate(reversed(lanes)) if ls == s]
        t = out["metrics"]["response_time_s"]
        ax.text(t, max(ys) + 0.38, f" response {t:.2f}s", fontsize=8, color=TEXT2, va="bottom")
    ax.set_xlabel("time since the task was submitted (s)")
    ax.grid(axis="y", visible=False)
    ax.legend([plt.Rectangle((0, 0), 1, 1, color=c) for c in seen.values()], list(seen),
              loc="upper center", bbox_to_anchor=(0.5, -0.18), ncol=3, fontsize=9)
    ax.set_title("How each strategy executes - one representative run (E1)", loc="left")
    save(fig, "fig2_timeline.png")


def _line_panel(ax, rows, xkey, metric, strategies, xlabel):
    for s in strategies:
        rs = pick(rows, strategy=s)
        xs = sorted({r[xkey] for r in rs})
        means = [agg(pick(rs, **{xkey: x}), metric)[0] for x in xs]
        sds = [agg(pick(rs, **{xkey: x}), metric)[1] for x in xs]
        ax.plot(xs, means, color=COLORS[s], lw=2, marker="o", ms=5, label=LABELS[s])
        ax.fill_between(xs, [m - d for m, d in zip(means, sds)], [m + d for m, d in zip(means, sds)],
                        color=COLORS[s], alpha=0.12, lw=0)
        if xs:
            ax.annotate(s.capitalize(), (xs[-1], means[-1]), xytext=(6, 0),
                        textcoords="offset points", va="center", fontsize=9, color=TEXT)
    ax.set_xlabel(xlabel)


def fig_scaling(rows):
    e2 = pick(rows, experiment="E2")
    if not e2:
        return
    strategies = [s for s in ("local", "full", "partial") if pick(e2, strategy=s)]
    fig, axes = plt.subplots(1, 2, figsize=(12, 4))
    for ax, (metric, title) in zip(axes, (("execution_time_s", "Task execution time"),
                                          ("response_time_s", "End-to-end response time"))):
        _line_panel(ax, e2, "patients", metric, strategies, "number of ICU patients (beds)")
        ax.set_title(title, loc="left")
        ax.set_ylabel("seconds (mean, band = ±1 sd)")
        xs = sorted({int(r["patients"]) for r in e2})
        ax.set_xticks(xs)
    axes[1].legend(loc="upper left", fontsize=9)
    fig.suptitle("E2 - Scaling with ward size (WAN link)", x=0.01, ha="left",
                 fontsize=12, fontweight="bold")
    fig.tight_layout()
    save(fig, "fig3_scaling.png")


def fig_network(rows):
    e3 = pick(rows, experiment="E3")
    if not e3:
        return
    nets = [n for n in NETS if pick(e3, network=n)]
    strategies = [s for s in ("local", "full", "partial", "auto") if pick(e3, strategy=s)]
    width = 0.8 / len(strategies)
    fig, ax = plt.subplots(figsize=(11, 4))
    for j, s in enumerate(strategies):
        for i, net in enumerate(nets):
            m, sd = agg(pick(e3, strategy=s, network=net), "response_time_s")
            x = i + (j - (len(strategies) - 1) / 2) * width
            ax.bar(x, m, width=width, color=COLORS[s], edgecolor="white", linewidth=1.5,
                   yerr=sd, error_kw={"ecolor": TEXT2, "capsize": 2, "lw": 0.8},
                   label=LABELS[s] if i == 0 else None)
            ax.text(x, m + sd, fmt_s(m).replace(" ", ""), ha="center", va="bottom", fontsize=7.5, color=TEXT)
    ax.set_xticks(range(len(nets)), [NETS[n] for n in nets])
    ax.set_ylabel("end-to-end response time (s)")
    ax.grid(axis="x", visible=False)
    ax.legend(ncol=4, loc="upper left", fontsize=9)
    ax.set_title("E3 - Effect of the Edge-Cloud network (8 patients)", loc="left")
    save(fig, "fig4_network.png")


def fig_split(rows):
    e4 = pick(rows, experiment="E4")
    part = pick(e4, strategy="partial")
    if not part:
        return
    shares = sorted({r["edge_share"] for r in part})
    fig, ax = plt.subplots(figsize=(8, 4))
    for metric, ls, label in (("response_time_s", "-", "End-to-end response"),
                              ("execution_time_s", "--", "Task execution")):
        means = [agg(pick(part, edge_share=s), metric)[0] for s in shares]
        ax.plot([100 * s for s in shares], means, ls, color=COLORS["partial"], lw=2, marker="o",
                ms=6, label=label)
    auto = pick(e4, strategy="auto")
    if auto:
        m, _ = agg(auto, "response_time_s")
        k = statistics.mode([int(r["cloud_ecg_patients"]) for r in auto])
        n = int(auto[0]["patients"])
        ax.axhline(m, color=COLORS["auto"], lw=2, ls=":")
        ax.text(100, m, f" auto: {n - k}/{n} ECGs at edge\n {m:.2f}s", va="center",
                fontsize=9, color=TEXT)
    ax.set_xlabel("share of ECG analytics executed on the Edge (%)\n"
                  "0 % = all ECG work offloaded · 100 % = all ECG work local")
    ax.set_ylabel("seconds (mean)")
    ax.set_xticks([100 * s for s in shares])
    ax.legend(loc="upper left", fontsize=9)
    ax.set_title("E4 - Choosing the partial-offloading split (8 patients, WAN)", loc="left")
    save(fig, "fig5_split.png")


def fig_resources():
    path = RES / "docker_stats.csv"
    if not path.exists():
        return
    with open(path, newline="") as fh:
        rows = [r for r in csv.DictReader(fh) if r["phase"].startswith("E5-")]
    if not rows:
        return
    phases = [p for p in ("E5-idle", "E5-local", "E5-full", "E5-partial") if any(r["phase"] == p for r in rows)]
    containers = (("icu-edge", "Edge container", COLORS["local"]),
                  ("icu-cloud", "Cloud container", COLORS["full"]))
    fig, axes = plt.subplots(1, 2, figsize=(12, 3.8))
    for ax, (metric, title, unit) in zip(axes, (("cpu_pct", "Average CPU usage", "% of one CPU core"),
                                                ("mem_pct", "Average memory usage", "% of container limit"))):
        for j, (name, label, color) in enumerate(containers):
            for i, ph in enumerate(phases):
                vals = [float(r[metric]) for r in rows if r["phase"] == ph and r["container"] == name]
                m = statistics.mean(vals) if vals else 0
                x = i + (j - 0.5) * 0.38
                ax.bar(x, m, width=0.38, color=color, edgecolor="white", linewidth=1.5,
                       label=label if i == 0 else None)
                ax.text(x, m, f"{m:.0f}", ha="center", va="bottom", fontsize=8, color=TEXT)
        ax.set_xticks(range(len(phases)), [p[3:].capitalize() for p in phases])
        ax.set_ylabel(unit)
        ax.set_title(title, loc="left")
        ax.grid(axis="x", visible=False)
    axes[0].legend(loc="upper left", fontsize=9)
    fig.suptitle("E5 - Container resource usage under sustained load (docker stats)",
                 x=0.01, ha="left", fontsize=12, fontweight="bold")
    fig.tight_layout()
    save(fig, "fig6_resources.png")


# ------------------------------------------------------------------ tables
def tables(rows):
    lines = []

    def table(title, header, body):
        lines.extend([f"### {title}", "", "| " + " | ".join(header) + " |",
                      "|" + "---|" * len(header)])
        lines.extend("| " + " | ".join(str(c) for c in row) + " |" for row in body)
        lines.append("")

    def ms(rs, metric):
        m, sd = agg(rs, metric)
        return f"{m:.3f} ± {sd:.3f}"

    e1 = pick(rows, experiment="E1")
    if e1:
        body = []
        for s in ("local", "full", "partial", "auto"):
            rs = pick(e1, strategy=s)
            if rs:
                body.append([LABELS[s], ms(rs, "execution_time_s"), ms(rs, "response_time_s"),
                             ms(rs, "alarm_latency_s"), f"{agg(rs, 'bytes_up')[0] / 1e6:.2f}",
                             f"{statistics.mean(r['cloud_ecg_patients'] for r in rs):.1f}",
                             ", ".join(sorted({r['executed'] for r in rs}))])
        table(f"E1 - Strategy comparison ({int(e1[0]['patients'])} patients, "
              f"{int(e1[0]['window_s'])}-s window, WAN)",
              ["Strategy", "Execution time (s)", "Response time (s)", "Alarm latency (s)",
               "Data sent to cloud (MB)", "ECGs in cloud", "Executed as"], body)
    e2 = pick(rows, experiment="E2")
    if e2:
        sizes = sorted({int(r["patients"]) for r in e2})
        body = []
        for n in sizes:
            row = [n]
            for s in ("local", "full", "partial"):
                rs = pick(e2, strategy=s, patients=float(n))
                row.append(f"{agg(rs, 'execution_time_s')[0]:.3f} / {agg(rs, 'response_time_s')[0]:.3f}")
            body.append(row)
        table("E2 - Scaling (execution / response time in s, WAN)",
              ["Patients", "Local", "Full", "Partial"], body)
    e3 = pick(rows, experiment="E3")
    if e3:
        body = []
        for net in NETS:
            row = [NETS[net].replace("\n", " ")]
            for s in ("local", "full", "partial", "auto"):
                row.append(f"{agg(pick(e3, strategy=s, network=net), 'response_time_s')[0]:.3f}")
            autos = pick(e3, strategy="auto", network=net)
            row.append(", ".join(sorted({r["executed"] for r in autos})))
            body.append(row)
        table("E3 - Response time (s) per network", ["Network", "Local", "Full", "Partial", "Auto",
                                                     "Auto chose"], body)
    e4 = pick(rows, experiment="E4", strategy="partial")
    if e4:
        body = []
        for share in sorted({r["edge_share"] for r in e4}):
            rs = pick(e4, edge_share=share)
            body.append([f"{100 * share:.0f} %", int(rs[0]["cloud_ecg_patients"]),
                         ms(rs, "execution_time_s"), ms(rs, "response_time_s")])
        table("E4 - Partial offloading split", ["ECG share on edge", "ECGs in cloud",
                                                "Execution (s)", "Response (s)"], body)
    summary = RES / "summary.json"
    if summary.exists():
        ok = json.loads(summary.read_text()).get("consistency_check_passed")
        lines.append(f"**Consistency check** - all strategies produced identical clinical results: "
                     f"**{'PASSED' if ok else 'FAILED'}**")
    (RES / "tables.md").write_text("\n".join(lines) + "\n")
    print("  wrote results/tables.md")


def main():
    global RES, FIG
    import argparse
    ap = argparse.ArgumentParser(description="Plot experiment results")
    ap.add_argument("--results", default=str(RES), help="results folder (default: results/)")
    RES = Path(ap.parse_args().results)
    FIG = RES / "figures"
    rows = load_runs()
    fig_strategies(rows)
    fig_timeline()
    fig_scaling(rows)
    fig_network(rows)
    fig_split(rows)
    fig_resources()
    tables(rows)


if __name__ == "__main__":
    main()
