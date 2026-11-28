"""
Unit + integration tests (stdlib unittest, no Docker needed).

    python -m unittest discover -s tests -v        (run from the assignment_2 folder)

The integration tests wire the real Edge and Cloud Flask apps together
in-process, so the full encrypted protocol is exercised end-to-end.
"""
import json
import os
import secrets
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from common import tasks  # noqa: E402
from common.icu_data import CASE_MIX, ECG_FS, generate_patient  # noqa: E402
from common.security import Pseudonymizer, SecureChannel, SecurityError, audit  # noqa: E402


class TestTasks(unittest.TestCase):
    def test_r_peak_detection_accuracy(self):
        tol = int(0.05 * ECG_FS)
        for i, profile in enumerate(CASE_MIX[:6]):
            p = generate_patient(i, 120, seed=11)
            found = tasks.detect_r_peaks(p.ecg_uv, ECG_FS)
            tp = sum(1 for t in p.true_beats if any(abs(t - f) <= tol for f in found))
            sens, ppv = tp / len(p.true_beats), tp / max(len(found), 1)
            self.assertGreater(sens, 0.95, f"{profile}: sensitivity {sens:.3f}")
            self.assertGreater(ppv, 0.95, f"{profile}: PPV {ppv:.3f}")

    def test_heart_rate_and_hrv(self):
        p = generate_patient(0, 300, seed=3)            # stable, ~72 bpm
        res, _ = tasks.analyze_ecg({"pid": "P-0", "ecg": {"fs": ECG_FS, "uv": p.ecg_uv}})
        self.assertAlmostEqual(res["ecg"]["hr_mean_bpm"], 72, delta=4)
        self.assertEqual(res["hrv"]["status"], "ok")
        self.assertGreater(res["hrv"]["sdnn_ms"], 5)
        self.assertGreater(res["hrv"]["hf_ms2"], 0)

    def test_news2_reference_case(self):
        c = {"resp": [22] * 60, "spo2": [93] * 60, "sbp": [105] * 60, "hr": [115] * 60, "temp": [38.5] * 60}
        out = tasks.news2_scores(c, on_o2=True, acvpu="A")
        self.assertEqual(out["current_score"], 2 + 2 + 2 + 1 + 2 + 0 + 1)
        self.assertEqual(out["current_risk"], "high")
        self.assertEqual(tasks._news2_pulse(40), 3)
        self.assertEqual(tasks._news2_temp(36.0), 1)
        self.assertEqual(tasks.news2_risk(3, True), "low-medium")

    def test_cleaning_interpolates_short_gaps_only(self):
        v = {k: [None] * 30 for k in tasks.VITAL_RANGES}
        v["hr"] = [80, None, None, 86] + [80] * 10 + [None] * 8 + [80] * 6 + [300, 80]
        cleaned, q = tasks.clean_vitals(v)
        self.assertEqual(cleaned["hr"][1:3], [82.0, 84.0])
        self.assertTrue(all(x is None for x in cleaned["hr"][14:22]))   # 8 s gap > 5 s
        self.assertEqual(cleaned["hr"][29], 80)
        self.assertEqual(cleaned["hr"][28], 80.0)                       # spike removed + bridged
        self.assertGreater(q["hr"]["missing_pct"], 0)

    def test_alarm_persistence(self):
        base = {k: [None] * 60 for k in ("hr", "sbp", "map", "resp", "temp")}
        short = dict(base, spo2=[97] * 10 + [85] * 9 + [97] * 41)
        long = dict(base, spo2=[97] * 10 + [85] * 12 + [97] * 38)
        self.assertFalse([a for a in tasks.detect_alarms(short) if a["code"] == "SPO2_LOW"])
        alarms = [a for a in tasks.detect_alarms(long) if a["code"] == "SPO2_LOW"]
        self.assertEqual(len(alarms), 1)
        self.assertEqual((alarms[0]["start_s"], alarms[0]["duration_s"]), (10, 12))

    def test_welch_finds_respiratory_peak(self):
        fs = 4.0
        sig = [20 * __import__("math").sin(2 * 3.14159265 * 0.25 * i / fs) for i in range(1024)]
        freqs, psd = tasks._welch_psd(sig, fs)
        self.assertAlmostEqual(freqs[psd.index(max(psd))], 0.25, delta=0.02)

    def test_digest_is_order_independent(self):
        self.assertEqual(tasks.results_digest({"a": 1.0, "b": [1, 2]}),
                         tasks.results_digest({"b": [1, 2], "a": 1.0000000001}))


class TestSecurity(unittest.TestCase):
    def setUp(self):
        key = secrets.token_bytes(32)
        self.edge, self.cloud = SecureChannel(key, "edge"), SecureChannel(key, "cloud")

    def test_roundtrip_and_reply_binding(self):
        env, sizes = self.edge.seal({"x": [1, 2, 3]}, "task.request")
        self.assertNotIn("[1,2,3]", json.dumps(env))
        self.assertEqual(self.cloud.open(env, "task.request"), {"x": [1, 2, 3]})
        reply, _ = self.cloud.seal({"ok": True}, "task.result", reply_to=env["msg_id"])
        self.assertEqual(self.edge.open(reply, "task.result", reply_to=env["msg_id"]), {"ok": True})
        other, _ = self.cloud.seal({"ok": True}, "task.result", reply_to="0" * 32)
        with self.assertRaises(SecurityError):
            self.edge.open(other, "task.result", reply_to=env["msg_id"])

    def test_tampering_is_detected(self):
        env, _ = self.edge.seal({"x": 1}, "task.request")
        ct = bytearray(__import__("base64").b64decode(env["ct"]))
        ct[0] ^= 1
        with self.assertRaises(SecurityError):
            self.cloud.open(dict(env, ct=__import__("base64").b64encode(bytes(ct)).decode()), "task.request")
        with self.assertRaises(SecurityError):                    # header is authenticated too
            self.cloud.open(dict(env, ts=env["ts"] + 1), "task.request")

    def test_replay_wrong_key_stale_and_reflection(self):
        env, _ = self.edge.seal({"x": 1}, "task.request")
        self.cloud.open(env, "task.request")
        with self.assertRaises(SecurityError):
            self.cloud.open(env, "task.request")                  # replay
        with self.assertRaises(SecurityError):
            SecureChannel(secrets.token_bytes(32), "cloud").open(env, "task.request")
        with self.assertRaises(SecurityError):
            self.edge.open(self.edge.seal({}, "task.request")[0], "task.request")  # reflected
        stale, _ = self.edge.seal({"x": 1}, "task.request")
        stale["ts"] = int(time.time()) - 3600
        with self.assertRaises(SecurityError):
            self.cloud.open(stale, "task.request")

    def test_pseudonyms_and_phi_safe_logging(self):
        p = Pseudonymizer(secrets.token_bytes(32))
        self.assertEqual(p.pseudonym("SYN-1"), p.pseudonym("SYN-1"))
        self.assertNotEqual(p.pseudonym("SYN-1"), Pseudonymizer(secrets.token_bytes(32)).pseudonym("SYN-1"))
        self.assertRegex(p.pseudonym("SYN-1"), r"^P-[0-9a-f]{16}$")
        with self.assertRaises(ValueError):
            audit(__import__("logging").getLogger("t"), "x", mrn="SYN-1")


class TestEndToEnd(unittest.TestCase):
    """Real Edge + Cloud Flask apps connected in-process."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        d = Path(cls.tmp.name)
        cls.token = secrets.token_urlsafe(32)
        (d / "edge_cloud_key").write_text(secrets.token_hex(32))
        (d / "pseudonym_key").write_text(secrets.token_hex(32))
        (d / "edge_api_token").write_text(cls.token)
        os.environ["SECRETS_DIR"] = str(d)
        os.environ["CLOUD_WORKERS"] = "2"
        from cloud.app import create_app as cloud_app
        from edge.app import create_app as edge_app

        cls.cloud = cloud_app().test_client()

        def post(url, body, timeout):
            r = cls.cloud.post("/api/v1/tasks", data=body, content_type="application/json")
            return r.status_code, r.headers, r.data

        def get(url, timeout):
            r = cls.cloud.get("/health")
            return r.status_code, r.headers, r.data

        cls.edge = edge_app(post=post, get=get, calibrate=False).test_client()
        cls.auth = {"Authorization": f"Bearer {cls.token}"}
        cls.edge_app_factory = staticmethod(edge_app)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _run(self, client=None, **body):
        body = {"patients": 3, "window_s": 60, "seed": 5, "network": "none", **body}
        r = (client or self.edge).post("/api/v1/run", json=body, headers=self.auth)
        self.assertEqual(r.status_code, 200, r.data)
        return r.get_json()

    def test_requires_token(self):
        self.assertEqual(self.edge.post("/api/v1/run", json={}).status_code, 401)
        bad = {"Authorization": "Bearer " + "x" * 43}
        self.assertEqual(self.edge.post("/api/v1/run", json={}, headers=bad).status_code, 401)
        self.assertEqual(self.edge.get("/health").status_code, 200)

    def test_input_validation(self):
        for body in ({"patients": 0}, {"patients": 99}, {"strategy": "magic"}, {"network": "5g"},
                     {"strategy": "full", "edge_share": 0.5}, {"patients": True}):
            r = self.edge.post("/api/v1/run", json=body, headers=self.auth)
            self.assertEqual(r.status_code, 400, body)

    def test_all_strategies_compute_identical_results(self):
        runs = {s: self._run(strategy=s) for s in ("local", "full", "partial", "auto")}
        digests = {s: r["results_digest"] for s, r in runs.items()}
        self.assertEqual(len(set(digests.values())), 1, digests)
        self.assertEqual(runs["local"]["privacy"]["records_sent_to_cloud"], 0)
        self.assertEqual(runs["full"]["split"]["cloud_ecg_patients"], 3)
        self.assertEqual(runs["full"]["split"]["vitals_on"], "cloud")
        self.assertEqual(runs["partial"]["split"]["vitals_on"], "edge")
        self.assertGreaterEqual(runs["partial"]["split"]["cloud_ecg_patients"], 1)
        self.assertIsNotNone(runs["auto"]["decision"]["reasons"])
        text = json.dumps(runs)
        self.assertNotIn("Synthetic Patient", text)             # names never leave the edge
        self.assertNotIn("SYN-", text)                          # nor MRNs
        for r in runs.values():
            m = r["metrics"]
            self.assertGreaterEqual(m["response_time_s"], m["execution_time_s"])

    def test_partial_split_is_respected(self):
        for share, cloud_n in ((0.0, 3), (1 / 3, 2), (1.0, 0)):
            r = self._run(strategy="partial", edge_share=share)
            self.assertEqual(r["split"]["cloud_ecg_patients"], cloud_n)

    def test_cloud_outage_falls_back_to_edge(self):
        import requests

        def down(*_a, **_k):
            raise requests.ConnectionError("cloud down")

        edge = self.edge_app_factory(post=down, get=down, calibrate=False).test_client()
        ref = self._run(strategy="local")["results_digest"]
        for s in ("full", "partial", "auto"):
            r = self._run(client=edge, strategy=s)
            self.assertEqual(r["results_digest"], ref)
            if s != "auto":
                self.assertIsNotNone(r["fallback"])
            else:
                self.assertEqual(r["strategy_executed"], "local")

    def test_cloud_rejects_identifiable_or_forged_tasks(self):
        from common.security import load_key
        ch = SecureChannel(load_key("edge_cloud_key"), "edge")
        p = generate_patient(0, 30, seed=1)
        ecg = {"fs": ECG_FS, "uv": p.ecg_uv}

        def send(task, envelope=None):
            env = envelope or ch.seal(task, "task.request")[0]
            return self.cloud.post("/api/v1/tasks", json=env).status_code

        self.assertEqual(send({"mode": "ecg", "patients": [{"pid": "P-0123456789abcdef", "ecg": ecg,
                                                             "mrn": p.mrn}]}), 403)
        self.assertEqual(send({"mode": "ecg", "patients": [{"pid": p.mrn, "ecg": ecg}]}), 403)
        forged = SecureChannel(secrets.token_bytes(32), "edge").seal({"mode": "ecg"}, "task.request")[0]
        self.assertEqual(send(None, forged), 401)
        env = ch.seal({"mode": "ecg", "patients": [{"pid": "P-0123456789abcdef", "ecg": ecg}]},
                      "task.request")[0]
        self.assertEqual(send(None, env), 200)
        self.assertEqual(send(None, env), 401)                  # replay


if __name__ == "__main__":
    unittest.main()
