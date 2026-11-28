"""
ICU computational tasks (data monitoring, numerical computation, data analysis).

No prediction / machine learning is used - every task is a deterministic,
rule-based or numerical algorithm used in real bedside monitoring.

    T1  Signal-quality check & cleaning of 1 Hz vital signs        (light)
    T2  NEWS2 early-warning score + persistent threshold alarms   (light, latency critical)
    T3  Descriptive statistics & trends of every vital sign       (light)
    T4  ECG R-peak detection (Pan-Tompkins) + RR artefact removal (HEAVY, 250 Hz waveform)
    T5  Heart-rate-variability analysis (time + frequency domain) (medium)

T1-T3 form the "vitals" part, T4-T5 the "ecg" part. The partial-offloading
strategy keeps the vitals part (and therefore every clinical alarm) on the Edge
and splits the heavy ecg part between Edge and Cloud.

The algorithms are written in pure Python on purpose: the Edge and Cloud
containers run the identical code, so any difference in execution time comes
only from the resources each node has - which is what offloading is about.
"""
from __future__ import annotations

import cmath
import hashlib
import json
import math
from time import perf_counter

# ============================================================ T1 cleaning
VITAL_RANGES = {            # physiologically plausible ranges
    "hr": (20, 250), "spo2": (50, 100), "sbp": (40, 260),
    "dbp": (20, 180), "resp": (3, 60), "temp": (30.0, 43.0),
}
MAX_INTERPOLATION_GAP_S = 5     # gaps up to 5 s are bridged by linear interpolation


def clean_vitals(vitals: dict, max_gap_s: int = MAX_INTERPOLATION_GAP_S):
    """Reject implausible samples, bridge short gaps, report signal quality."""
    cleaned, quality = {}, {}
    for name, (lo, hi) in VITAL_RANGES.items():
        raw = vitals.get(name) or []
        n = len(raw)
        vals = [v if (v is not None and lo <= v <= hi) else None for v in raw]
        n_valid = sum(v is not None for v in vals)
        interpolated = 0
        i = 0
        while i < n:
            if vals[i] is not None:
                i += 1
                continue
            j = i
            while j < n and vals[j] is None:
                j += 1
            gap = j - i
            if i > 0 and j < n and gap <= max_gap_s:
                a, b = vals[i - 1], vals[j]
                for k in range(i, j):
                    vals[k] = a + (b - a) * (k - i + 1) / (gap + 1)
                interpolated += gap
            i = j
        cleaned[name] = vals
        quality[name] = {
            "valid_pct": _pct(n_valid, n),
            "interpolated_pct": _pct(interpolated, n),
            "missing_pct": _pct(n - n_valid - interpolated, n),
        }
    cleaned["map"] = [(s + 2.0 * d) / 3.0 if s is not None and d is not None else None
                      for s, d in zip(cleaned["sbp"], cleaned["dbp"])]
    return cleaned, quality


def _pct(part, whole):
    return round(100.0 * part / whole, 2) if whole else 0.0


# ======================================================= T2 NEWS2 + alarms
def _news2_resp(v):
    v = round(v)
    return 3 if v <= 8 else 1 if v <= 11 else 0 if v <= 20 else 2 if v <= 24 else 3


def _news2_spo2(v):                         # SpO2 scale 1
    v = round(v)
    return 3 if v <= 91 else 2 if v <= 93 else 1 if v <= 95 else 0


def _news2_sbp(v):
    v = round(v)
    return 3 if v <= 90 else 2 if v <= 100 else 1 if v <= 110 else 0 if v <= 219 else 3


def _news2_pulse(v):
    v = round(v)
    return 3 if v <= 40 else 1 if v <= 50 else 0 if v <= 90 else 1 if v <= 110 else 2 if v <= 130 else 3


def _news2_temp(v):
    v = round(v, 1)
    return 3 if v <= 35.0 else 1 if v <= 36.0 else 0 if v <= 38.0 else 1 if v <= 39.0 else 2


def news2_risk(total: int, any_red: bool) -> str:
    if total >= 7:
        return "high"
    if total >= 5:
        return "medium"
    return "low-medium" if any_red else "low"


def news2_scores(cleaned: dict, on_o2: bool, acvpu: str) -> dict:
    """National Early Warning Score 2 (RCP, 2017) computed per 1-minute epoch."""
    n = len(cleaned["hr"])
    epochs = []
    for m in range(0, n // 60):
        sl = slice(m * 60, (m + 1) * 60)
        med = {k: _median([v for v in cleaned[k][sl] if v is not None])
               for k in ("resp", "spo2", "sbp", "hr", "temp")}
        if any(v is None for v in med.values()):
            epochs.append({"minute": m, "score": None, "risk": "incomplete"})
            continue
        parts = [_news2_resp(med["resp"]), _news2_spo2(med["spo2"]), 2 if on_o2 else 0,
                 _news2_sbp(med["sbp"]), _news2_pulse(med["hr"]),
                 0 if acvpu == "A" else 3, _news2_temp(med["temp"])]
        total = sum(parts)
        epochs.append({"minute": m, "score": total, "risk": news2_risk(total, 3 in parts)})
    complete = [e for e in epochs if e["score"] is not None]
    latest = complete[-1] if complete else None
    return {
        "epochs": epochs,
        "current_score": latest["score"] if latest else None,
        "current_risk": latest["risk"] if latest else "incomplete",
        "max_score": max((e["score"] for e in complete), default=None),
    }


#  (code, signal, operator, threshold, must persist for N seconds, priority)
ALARM_RULES = (
    ("SPO2_LOW", "spo2", "<", 90, 10, "high"),
    ("HR_LOW", "hr", "<", 40, 10, "high"),
    ("HR_HIGH", "hr", ">", 130, 10, "medium"),
    ("SBP_LOW", "sbp", "<", 90, 15, "high"),
    ("MAP_LOW", "map", "<", 65, 15, "high"),
    ("RESP_HIGH", "resp", ">", 30, 15, "medium"),
    ("TEMP_HIGH", "temp", ">", 39.0, 60, "low"),
)
SIGNAL_LOSS_S = 10              # technical alarm when a sensor is lost this long


def detect_alarms(cleaned: dict) -> list:
    """Threshold alarms that must persist (debounce) + technical signal-loss alarms."""
    events = []
    for code, sig, op, thr, persist, prio in ALARM_RULES:
        series = cleaned[sig]
        start, extreme = None, None
        for i, v in enumerate(series + [None]):
            hit = v is not None and (v < thr if op == "<" else v > thr)
            if hit:
                if start is None:
                    start, extreme = i, v
                else:
                    extreme = min(extreme, v) if op == "<" else max(extreme, v)
            else:
                if start is not None and i - start >= persist:
                    events.append({"code": code, "priority": prio, "start_s": start,
                                   "duration_s": i - start, "extreme": round(extreme, 1)})
                start = None
    for sig in ("hr", "spo2"):
        series = cleaned[sig]
        start = None
        for i, v in enumerate(series + [0]):
            if v is None:
                start = i if start is None else start
            else:
                if start is not None and i - start >= SIGNAL_LOSS_S:
                    events.append({"code": f"SIGNAL_LOSS_{sig.upper()}", "priority": "technical",
                                   "start_s": start, "duration_s": i - start, "extreme": None})
                start = None
    events.sort(key=lambda e: (e["start_s"], e["code"]))
    return events


# ======================================================= T3 statistics
TARGET_RANGES = {"hr": (60, 100), "spo2": (94, 100), "map": (65, 110)}


def vital_statistics(cleaned: dict) -> dict:
    out = {}
    for name in ("hr", "spo2", "sbp", "dbp", "map", "resp", "temp"):
        pts = [(i, v) for i, v in enumerate(cleaned[name]) if v is not None]
        if len(pts) < 2:
            out[name] = None
            continue
        vals = sorted(v for _, v in pts)
        n = len(vals)
        mean = sum(vals) / n
        sd = math.sqrt(sum((v - mean) ** 2 for v in vals) / (n - 1))
        # least-squares trend in units per hour
        tx = [i / 3600.0 for i, _ in pts]
        mx = sum(tx) / n
        sxx = sum((x - mx) ** 2 for x in tx)
        sxy = sum((x - mx) * (v - mean) for x, (_, v) in zip(tx, pts))
        stats = {
            "n": n, "mean": round(mean, 3), "sd": round(sd, 3),
            "min": round(vals[0], 3), "p05": round(_percentile(vals, 0.05), 3),
            "median": round(_percentile(vals, 0.5), 3), "p95": round(_percentile(vals, 0.95), 3),
            "max": round(vals[-1], 3), "trend_per_hour": round(sxy / sxx, 3) if sxx else 0.0,
        }
        if name in TARGET_RANGES:
            lo, hi = TARGET_RANGES[name]
            stats["time_in_target_pct"] = _pct(sum(lo <= v <= hi for v in vals), n)
        out[name] = stats
    return out


def _percentile(sorted_vals, q):
    pos = (len(sorted_vals) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def _median(vals):
    if not vals:
        return None
    return _percentile(sorted(vals), 0.5)


# ======================================================= T4 ECG R-peaks
def _biquad_coeffs(kind: str, fc: float, fs: float, q: float = 0.7071):
    """2nd-order Butterworth section (RBJ audio-EQ cookbook, bilinear transform)."""
    w0 = 2 * math.pi * fc / fs
    alpha = math.sin(w0) / (2 * q)
    cw = math.cos(w0)
    if kind == "low":
        b0, b1, b2 = (1 - cw) / 2, 1 - cw, (1 - cw) / 2
    else:
        b0, b1, b2 = (1 + cw) / 2, -(1 + cw), (1 + cw) / 2
    a0, a1, a2 = 1 + alpha, -2 * cw, 1 - alpha
    return b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0


def _biquad(x, coeffs):
    b0, b1, b2, a1, a2 = coeffs
    y = [0.0] * len(x)
    x1 = x2 = y1 = y2 = 0.0
    for i, xi in enumerate(x):
        yi = b0 * xi + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
        x2, x1, y2, y1 = x1, xi, y1, yi
        y[i] = yi
    return y


def detect_r_peaks(ecg_uv: list, fs: int) -> list:
    """Pan-Tompkins QRS detector: band-pass 5-15 Hz, derivative, squaring,
    150 ms moving-window integration, adaptive thresholds with search-back."""
    n = len(ecg_uv)
    if n < 2 * fs:
        return []
    x = [v * 0.001 for v in ecg_uv]                                   # uV -> mV
    bp = _biquad(_biquad(x, _biquad_coeffs("high", 5.0, fs)), _biquad_coeffs("low", 15.0, fs))

    k = fs / 8.0
    sq = [0.0] * n
    for i in range(4, n):
        d = (2 * bp[i] + bp[i - 1] - bp[i - 3] - 2 * bp[i - 4]) * k
        sq[i] = d * d

    w = int(0.150 * fs)
    mwi = [0.0] * n
    acc = 0.0
    for i in range(n):
        acc += sq[i]
        if i >= w:
            acc -= sq[i - w]
        mwi[i] = acc / w

    cand = [i for i in range(1, n - 1) if mwi[i] > mwi[i - 1] and mwi[i] >= mwi[i + 1]]
    init = mwi[:2 * fs]
    spki, npki = 0.25 * max(init), 0.5 * sum(init) / len(init)
    thr = npki + 0.25 * (spki - npki)
    refractory = int(0.200 * fs)
    peaks, rr = [], []

    for ci, i in enumerate(cand):
        v = mwi[i]
        if peaks and i - peaks[-1] < refractory:
            if v > mwi[peaks[-1]]:
                peaks[-1] = i
            continue
        if v > thr:
            if peaks and len(rr) >= 4:                 # search back for a missed beat
                rr_avg = sum(rr[-8:]) / len(rr[-8:])
                if i - peaks[-1] > 1.66 * rr_avg:
                    best = None
                    for cj in reversed(cand[:ci]):
                        if cj <= peaks[-1] + refractory:
                            break
                        if cj < i - refractory and mwi[cj] > 0.5 * thr and (best is None or mwi[cj] > mwi[best]):
                            best = cj
                    if best is not None:
                        rr.append(best - peaks[-1])
                        peaks.append(best)
                        spki = 0.25 * mwi[best] + 0.75 * spki
            if peaks:
                rr.append(i - peaks[-1])
            peaks.append(i)
            spki = 0.125 * v + 0.875 * spki
        else:
            npki = 0.125 * v + 0.875 * npki
        thr = npki + 0.25 * (spki - npki)

    # integration output lags the QRS: locate the actual R wave in the ECG
    r_peaks = []
    half = int(0.040 * fs)
    for p in peaks:
        lo = max(0, p - w - half)
        seg_max = max(range(lo, p + 1), key=bp.__getitem__)
        lo2, hi2 = max(0, seg_max - half), min(n - 1, seg_max + half)
        r = max(range(lo2, hi2 + 1), key=x.__getitem__)
        if not r_peaks or r - r_peaks[-1] >= refractory:
            r_peaks.append(r)
    return r_peaks


def clean_rr(r_peaks: list, fs: int):
    """RR intervals (ms) -> NN intervals: drop implausible values and ectopic /
    artefact beats deviating >20 % from the local median."""
    rr = [(r_peaks[k] - r_peaks[k - 1]) * 1000.0 / fs for k in range(1, len(r_peaks))]
    nn = []                               # (index, time of beat in s, NN ms)
    for k, v in enumerate(rr):
        if not 300.0 <= v <= 2000.0:
            continue
        med = _median(rr[max(0, k - 5):k + 6])
        if abs(v - med) > 0.2 * med:
            continue
        nn.append((k, r_peaks[k + 1] / fs, v))
    return rr, nn


# ======================================================= T5 HRV
RESAMPLE_HZ = 4.0
LF_BAND, HF_BAND = (0.04, 0.15), (0.15, 0.40)


def _fft(x):
    n = len(x)
    if n == 1:
        return x
    even, odd = _fft(x[0::2]), _fft(x[1::2])
    tw = [cmath.exp(-2j * math.pi * k / n) * odd[k] for k in range(n // 2)]
    return [even[k] + tw[k] for k in range(n // 2)] + [even[k] - tw[k] for k in range(n // 2)]


def _welch_psd(sig, fs, nperseg=256):
    """Welch periodogram: Hann window, 50 % overlap, one-sided PSD."""
    while nperseg > len(sig):
        nperseg //= 2
    win = [0.5 - 0.5 * math.cos(2 * math.pi * i / nperseg) for i in range(nperseg)]
    scale = fs * sum(w * w for w in win)
    step = nperseg // 2
    acc = [0.0] * (nperseg // 2 + 1)
    segs = 0
    for s in range(0, len(sig) - nperseg + 1, step):
        spec = _fft([complex(sig[s + i] * win[i], 0.0) for i in range(nperseg)])
        for k in range(len(acc)):
            p = (spec[k].real ** 2 + spec[k].imag ** 2) / scale
            acc[k] += p if k in (0, nperseg // 2) else 2 * p
        segs += 1
    freqs = [k * fs / nperseg for k in range(len(acc))]
    return freqs, [a / max(segs, 1) for a in acc]


def hrv_analysis(nn: list) -> dict:
    if len(nn) < 30:
        return {"status": "insufficient_data", "nn_count": len(nn)}
    vals = [v for _, _, v in nn]
    n = len(vals)
    mean_nn = sum(vals) / n
    sdnn = math.sqrt(sum((v - mean_nn) ** 2 for v in vals) / (n - 1))
    diffs = [nn[i][2] - nn[i - 1][2] for i in range(1, n) if nn[i][0] == nn[i - 1][0] + 1]
    rmssd = math.sqrt(sum(d * d for d in diffs) / len(diffs)) if diffs else 0.0
    pnn50 = _pct(sum(abs(d) > 50 for d in diffs), len(diffs))
    mean_d = sum(diffs) / len(diffs) if diffs else 0.0
    var_d = sum((d - mean_d) ** 2 for d in diffs) / max(len(diffs) - 1, 1)
    sd1 = math.sqrt(var_d / 2.0)
    sd2 = math.sqrt(max(0.0, 2 * sdnn ** 2 - sd1 ** 2))

    # tachogram resampled at 4 Hz (linear interpolation), linearly detrended
    t = [tt for _, tt, _ in nn]
    grid, res, j = [], [], 0
    g = t[0]
    while g <= t[-1]:
        while t[j + 1] < g:
            j += 1
        f = (g - t[j]) / (t[j + 1] - t[j]) if t[j + 1] > t[j] else 0.0
        grid.append(g)
        res.append(vals[j] + (vals[j + 1] - vals[j]) * f)
        g += 1.0 / RESAMPLE_HZ
    m = len(res)
    gx = sum(grid) / m
    ry = sum(res) / m
    sxx = sum((x - gx) ** 2 for x in grid)
    slope = sum((x - gx) * (y - ry) for x, y in zip(grid, res)) / sxx if sxx else 0.0
    detr = [y - (ry + slope * (x - gx)) for x, y in zip(grid, res)]
    freqs, psd = _welch_psd(detr, RESAMPLE_HZ)
    df = freqs[1] - freqs[0]
    lf = sum(p for f, p in zip(freqs, psd) if LF_BAND[0] <= f < LF_BAND[1]) * df
    hf = sum(p for f, p in zip(freqs, psd) if HF_BAND[0] <= f < HF_BAND[1]) * df
    return {
        "status": "ok", "nn_count": n,
        "mean_nn_ms": round(mean_nn, 3), "sdnn_ms": round(sdnn, 3),
        "rmssd_ms": round(rmssd, 3), "pnn50_pct": pnn50,
        "sd1_ms": round(sd1, 3), "sd2_ms": round(sd2, 3),
        "lf_ms2": round(lf, 3), "hf_ms2": round(hf, 3),
        "lf_hf_ratio": round(lf / hf, 3) if hf > 0 else None,
        "lf_nu": round(100 * lf / (lf + hf), 2) if lf + hf > 0 else None,
    }


# ======================================================= task bundles
def analyze_vitals(rec: dict):
    """T1 + T2 + T3 for one (pseudonymised) patient record."""
    t0 = perf_counter()
    cleaned, quality = clean_vitals(rec["vitals"])
    t1 = perf_counter()
    news2 = news2_scores(cleaned, rec["on_o2"], rec["acvpu"])
    alarms = detect_alarms(cleaned)
    t2 = perf_counter()
    stats = vital_statistics(cleaned)
    t3 = perf_counter()
    result = {"signal_quality": quality, "news2": news2, "alarms": alarms, "statistics": stats}
    return result, {"t1_clean_s": t1 - t0, "t2_alarms_s": t2 - t1, "t3_stats_s": t3 - t2}


def analyze_ecg(rec: dict):
    """T4 + T5 for one (pseudonymised) patient record."""
    fs, uv = rec["ecg"]["fs"], rec["ecg"]["uv"]
    t0 = perf_counter()
    r_peaks = detect_r_peaks(uv, fs)
    rr, nn = clean_rr(r_peaks, fs)
    t1 = perf_counter()
    hrv = hrv_analysis(nn)
    t2 = perf_counter()
    inst = [60000.0 / v for _, _, v in nn]
    result = {
        "ecg": {
            "duration_s": round(len(uv) / fs, 2),
            "beats_detected": len(r_peaks),
            "rr_rejected_pct": _pct(len(rr) - len(nn), len(rr)),
            "hr_mean_bpm": round(60000.0 * len(nn) / sum(v for _, _, v in nn), 2) if nn else None,
            "hr_min_bpm": round(min(inst), 2) if inst else None,
            "hr_max_bpm": round(max(inst), 2) if inst else None,
        },
        "hrv": hrv,
    }
    return result, {"t4_rpeak_s": t1 - t0, "t5_hrv_s": t2 - t1}


def process_patient(rec: dict, parts: tuple):
    """Entry point used by worker processes: run the requested task bundles."""
    result, timing = {}, {}
    if "vitals" in parts:
        result["vitals"], tv = analyze_vitals(rec)
        timing.update(tv)
    if "ecg" in parts:
        result["ecg"], te = analyze_ecg(rec)
        timing.update(te)
    return rec["pid"], result, timing


# ======================================================= verification
def _round_floats(obj, nd=6):
    if isinstance(obj, float):
        return round(obj, nd)
    if isinstance(obj, dict):
        return {k: _round_floats(v, nd) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_round_floats(v, nd) for v in obj]
    return obj


def results_digest(results: dict) -> str:
    """SHA-256 over the canonical clinical results. Identical digests prove that
    Local, Full and Partial offloading computed exactly the same answer."""
    canon = json.dumps(_round_floats(results), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode()).hexdigest()
