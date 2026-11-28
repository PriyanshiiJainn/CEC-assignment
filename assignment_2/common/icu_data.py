"""
Synthetic ICU bedside-monitor data.

IMPORTANT: every value produced here is SYNTHETIC. No real patient data is used
anywhere in this project. The rest of the system nevertheless treats these
records exactly like protected health information (PHI):

* direct identifiers (MRN, name) and the bed number never leave the Edge node,
* data sent to the Cloud is pseudonymised, minimised and encrypted,
* identifiers and raw signals are never written to logs.

Each simulated patient produces, for one analysis window:

* numeric vital signs at 1 Hz  - heart rate, SpO2, systolic/diastolic blood
  pressure, respiratory rate, temperature (with realistic sensor artefacts:
  drop-outs and non-physiological spikes),
* a single-lead ECG waveform at 250 Hz in microvolts (with baseline wander,
  noise, occasional ectopic beats and a motion-artefact burst).

Generation is deterministic for a given (seed, patient index), so every
offloading strategy is evaluated on exactly the same input data.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

ECG_FS = 250  # Hz - typical bedside monitor ECG sampling rate

# Clinical profiles giving the simulated ICU a realistic case mix.
#   lf / hf  : relative amplitude of low-/high-frequency heart-rate modulation
#   ectopic  : probability that a beat is followed by a premature (ectopic) beat
#   desat    : per-second probability that an SpO2 desaturation episode starts
PROFILES = {
    "stable":      dict(hr=72,  spo2=97.5, sbp=124, dbp=78, resp=15, temp=36.8,
                        on_o2=False, acvpu="A", lf=0.035, hf=0.030, ectopic=0.002, desat=0.0),
    "septic":      dict(hr=127, spo2=93.0, sbp=86,  dbp=48, resp=25, temp=39.3,
                        on_o2=True,  acvpu="C", lf=0.008, hf=0.006, ectopic=0.008, desat=0.002),
    "hypoxic":     dict(hr=101, spo2=91.0, sbp=132, dbp=84, resp=27, temp=37.3,
                        on_o2=True,  acvpu="A", lf=0.020, hf=0.015, ectopic=0.004, desat=0.006),
    "tachycardic": dict(hr=118, spo2=95.5, sbp=108, dbp=66, resp=22, temp=38.3,
                        on_o2=False, acvpu="A", lf=0.015, hf=0.010, ectopic=0.006, desat=0.0),
    "bradycardic": dict(hr=47,  spo2=96.5, sbp=102, dbp=60, resp=12, temp=36.3,
                        on_o2=False, acvpu="A", lf=0.040, hf=0.035, ectopic=0.004, desat=0.0),
}
CASE_MIX = ("stable", "septic", "hypoxic", "tachycardic",
            "stable", "bradycardic", "stable", "hypoxic")

# Values a faulty / disconnected sensor typically reports.
_SPURIOUS = {"hr": (0, 300), "spo2": (0, 0), "sbp": (0, 300),
             "dbp": (0, 250), "resp": (0, 80), "temp": (25.0, 45.0)}


@dataclass
class PatientRecord:
    """One bed's monitor data for one analysis window (lives on the Edge only)."""
    mrn: str            # direct identifier (PHI)   - never leaves the Edge
    name: str           # direct identifier (PHI)   - never leaves the Edge
    bed: str            # location (quasi-identifier) - never leaves the Edge
    profile: str        # simulation ground truth   - never leaves the Edge
    on_o2: bool         # supplemental oxygen (needed for NEWS2)
    acvpu: str          # consciousness level A/C/V/P/U (needed for NEWS2)
    vitals: dict        # {"hr": [...], "spo2": [...], ...} at 1 Hz, None = drop-out
    ecg_uv: list        # ECG samples in microvolts at ECG_FS
    true_beats: list = field(default_factory=list)  # ground truth R positions (tests only)

    @property
    def ecg_samples(self) -> int:
        return len(self.ecg_uv)


# --------------------------------------------------------------------------- ECG
_P = (-0.200, 0.12, 0.025)    # (centre offset s, amplitude mV, width s)
_Q = (-0.035, -0.10, 0.010)
_R = (0.000, 1.10, 0.011)
_S = (0.035, -0.22, 0.011)
_T_OFF, _T_AMP, _T_W = 0.26, 0.30, 0.055


def _template(fs: int, rr_s: float, ectopic: bool = False):
    """Sampled PQRST complex built from Gaussian waves (start offset, samples)."""
    t_off = _T_OFF * math.sqrt(rr_s)          # QT shortens at high heart rate
    if ectopic:                               # wide QRS, no P wave, inverted T
        waves = ((-0.04, -0.15, 0.02), (0.0, 1.30, 0.025),
                 (0.06, -0.35, 0.02), (t_off + 0.03, -0.30, 0.07))
    else:
        waves = (_P, _Q, _R, _S, (t_off, _T_AMP, _T_W))
    start = int(round(-0.25 * fs))
    stop = int(round((t_off + 0.03 + 3 * 0.07) * fs))
    samples = [sum(a * math.exp(-((k / fs - mu) ** 2) / (2 * w * w)) for mu, a, w in waves)
               for k in range(start, stop + 1)]
    return start, samples


def _simulate_beats(rng: random.Random, prof: dict, window_s: float):
    """Beat times with LF (Mayer wave) + HF (respiratory) modulation and ectopics."""
    base_rr = 60.0 / prof["hr"]
    f_resp = prof["resp"] / 60.0
    ph_lf, ph_hf = rng.uniform(0, 2 * math.pi), rng.uniform(0, 2 * math.pi)
    beats = []
    t = rng.uniform(0.2, 0.8)
    while t < window_s:
        rr = base_rr * (1.0
                        + prof["lf"] * math.sin(2 * math.pi * 0.10 * t + ph_lf)
                        + prof["hf"] * math.sin(2 * math.pi * f_resp * t + ph_hf)
                        + rng.gauss(0.0, 0.008))
        beats.append((t, False))
        if rng.random() < prof["ectopic"]:
            beats.append((t + 0.62 * rr, True))   # premature beat
            t += 2.0 * rr                          # compensatory pause
        else:
            t += rr
    return [(bt, ect) for bt, ect in beats if bt < window_s], base_rr


def _simulate_ecg(rng: random.Random, beats, base_rr: float, window_s: float, fs: int):
    n = int(window_s * fs)
    bw_w = 2 * math.pi * rng.uniform(0.12, 0.33) / fs   # baseline wander
    bw_ph = rng.uniform(0, 2 * math.pi)
    bw_a = rng.uniform(0.05, 0.15)
    gauss = rng.gauss
    sig = [bw_a * math.sin(bw_w * i + bw_ph) + gauss(0.0, 0.02) for i in range(n)]

    normal = _template(fs, base_rr)
    ectopic = _template(fs, base_rr, ectopic=True)
    truth = []
    for bt, is_ect in beats:
        b = int(round(bt * fs))
        truth.append(b)
        start, tpl = ectopic if is_ect else normal
        amp = rng.uniform(0.92, 1.08)
        for j, v in enumerate(tpl):
            k = b + start + j
            if 0 <= k < n:
                sig[k] += amp * v

    if rng.random() < 0.5 and n > 10 * fs:              # motion artefact burst
        a0 = rng.randrange(5 * fs, n - 3 * fs)
        for k in range(a0, min(n, a0 + int(rng.uniform(1.0, 2.5) * fs))):
            sig[k] += gauss(0.0, 0.35)

    return [int(round(v * 1000.0)) for v in sig], truth


# ------------------------------------------------------------------------ vitals
def _simulate_vitals(rng: random.Random, prof: dict, beats, window_s: float) -> dict:
    n = int(window_s)
    gauss = rng.gauss
    times = [bt for bt, _ in beats]

    hr, j = [], 0
    for s in range(n):                      # monitor HR = mean of last 8 RR intervals
        while j < len(times) and times[j] <= s + 1:
            j += 1
        recent = times[max(0, j - 9):j]
        if len(recent) >= 2:
            hr.append(int(round(60.0 * (len(recent) - 1) / (recent[-1] - recent[0]) + gauss(0, 0.7))))
        else:
            hr.append(int(round(prof["hr"] + gauss(0, 0.7))))

    spo2, ep_left, ep_len, depth = [], 0, 1, 0.0
    ph = rng.uniform(0, 2 * math.pi)
    for s in range(n):
        if ep_left == 0 and rng.random() < prof["desat"]:
            ep_len = ep_left = rng.randint(15, 45)
            depth = rng.uniform(3.0, 8.0)
        dip = 0.0
        if ep_left:
            dip = depth * math.sin(math.pi * (ep_len - ep_left) / ep_len)
            ep_left -= 1
        v = prof["spo2"] + 0.5 * math.sin(2 * math.pi * s / 97 + ph) + gauss(0, 0.35) - dip
        spo2.append(min(100, int(round(v))))

    sbp, dbp, drift = [], [], 0.0
    for _ in range(n):
        drift = max(-6.0, min(6.0, drift + gauss(0, 0.3)))
        sbp.append(int(round(prof["sbp"] + drift + gauss(0, 1.5))))
        dbp.append(int(round(prof["dbp"] + 0.5 * drift + gauss(0, 1.2))))

    resp = [int(round(prof["resp"] + math.sin(2 * math.pi * s / 180) + gauss(0, 0.8))) for s in range(n)]
    ph_t = rng.uniform(0, 2 * math.pi)
    temp = [round(prof["temp"] + 0.1 * math.sin(2 * math.pi * s / 1800 + ph_t) + gauss(0, 0.02), 1)
            for s in range(n)]

    vitals = {"hr": hr, "spo2": spo2, "sbp": sbp, "dbp": dbp, "resp": resp, "temp": temp}

    for name, series in vitals.items():     # sensor artefacts
        s = 0
        while s < n:
            r = rng.random()
            if r < 0.003:                                   # drop-out (lead/probe off)
                length = rng.randint(1, 8)
                for k in range(s, min(n, s + length)):
                    series[k] = None
                s += length
                continue
            if r < 0.0045:                                  # spurious reading
                series[s] = rng.choice(_SPURIOUS[name])
            s += 1

    if rng.random() < 0.25 and n > 60:                      # long SpO2 probe-off
        a0 = rng.randrange(10, n - 30)
        for k in range(a0, a0 + rng.randint(12, 20)):
            spo2[k] = None
    return vitals


# -------------------------------------------------------------------------- ward
def generate_patient(index: int, window_s: float, seed: int = 42, fs: int = ECG_FS) -> PatientRecord:
    rng = random.Random(f"icu-ward:{seed}:{index}")
    profile = CASE_MIX[index % len(CASE_MIX)]
    prof = PROFILES[profile]
    beats, base_rr = _simulate_beats(rng, prof, window_s)
    ecg, truth = _simulate_ecg(rng, beats, base_rr, window_s, fs)
    vitals = _simulate_vitals(rng, prof, beats, window_s)
    return PatientRecord(
        mrn=f"SYN-{seed % 1000:03d}-{index:03d}-{rng.randint(1000, 9999)}",
        name=f"Synthetic Patient {index + 1:02d}",
        bed=f"ICU-B{index + 1:02d}",
        profile=profile,
        on_o2=prof["on_o2"],
        acvpu=prof["acvpu"],
        vitals=vitals,
        ecg_uv=ecg,
        true_beats=truth,
    )


def generate_ward(n_patients: int, window_s: float, seed: int = 42, fs: int = ECG_FS) -> list:
    """Simulate `n_patients` ICU beds for one analysis window of `window_s` seconds."""
    return [generate_patient(i, window_s, seed, fs) for i in range(n_patients)]
