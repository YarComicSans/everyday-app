import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import verify
import report


class Clock:
    now = 100.0
    def __call__(self):
        return self.now


class ObjectiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.r = verify.Run.__new__(verify.Run)
        self.r.path = Path(self.tmp.name)
        self.r.events = self.r.path / "events.jsonl"
        self.r.flow_spent = 0
        self.r.evidence = {}
        self.r.mutation_generation = 0
        self.r.claimed = {"ios": {"udid": "test-udid"}}
        self.clock = Clock()
        self.obj = {"id": "timer", "instruction": "Confirm state",
                    "expectText": ["Sleep timer", "5 min left"], "allowVisual": True}

    def observe(self, platform, objective, attempt, action, deadline):
        self.assertGreater(deadline, self.clock.now)
        self.clock.now += 1
        self.r.flow_spent += 1
        return 0, "observed"

    def run_objective(self, requests, observe=None):
        def read(seconds):
            self.assertGreater(seconds, 0)
            self.clock.now += 40
            return next(requests)
        with patch.object(verify.time, "monotonic", self.clock), \
             patch.object(verify, "read_input", side_effect=read), \
             patch.object(self.r, "observe", side_effect=observe or self.observe):
            return self.r.objective("ios", self.obj, 700)

    def evidence(self, attempt=1, generation=0):
        path = self.r.path / "screen.png"
        path.write_bytes(b"\x89PNG\r\n\x1a\nexample")
        self.r.evidence["test"] = {"platform": "ios", "objective": "timer",
            "attempt": attempt, "generation": generation, "path": "screen.png",
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        return {"evidenceId": "test", "observed": self.obj["expectText"],
                "note": "Summary row shows the active timer."}

    def test_operator_time_not_charged(self):
        outcome = self.run_objective(iter([
            {"commands": [["snapshot"]]}, {"complete": True}]))
        self.assertEqual(outcome["status"], "passed")
        self.assertEqual(outcome["automationSeconds"], 3)
        self.assertGreater(self.clock.now - 100, 75)

    def test_visual_skips_text_wait(self):
        visual = self.evidence()
        calls = []
        def observe(*args):
            calls.append(args[3])
            return self.observe(*args)
        outcome = self.run_objective(iter([
            {"commands": [["screenshot"]]}, {"complete": True, "visual": visual}]), observe)
        self.assertEqual(outcome["status"], "passed")
        self.assertEqual(outcome["assertion"]["method"], "visual_agent")
        self.assertEqual(calls, [["screenshot"]])

    def test_reject_stale_or_wrong_attempt(self):
        visual = self.evidence()
        self.r.mutation_generation = 1
        with self.assertRaises(ValueError):
            self.r.visual_assertion("ios", self.obj, 1, visual)
        self.r.mutation_generation = 0
        with self.assertRaises(ValueError):
            self.r.visual_assertion("ios", self.obj, 2, visual)

    def test_reject_changed_file(self):
        visual = self.evidence()
        (self.r.path / "screen.png").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.r.visual_assertion("ios", self.obj, 1, visual)

    def test_reject_incomplete_or_disabled_visual(self):
        visual = self.evidence()
        with self.assertRaises(ValueError):
            self.r.visual_assertion("ios", self.obj, 1, dict(visual, observed=["5 min left"]))
        with self.assertRaises(ValueError):
            self.r.visual_assertion("ios", dict(self.obj, allowVisual=False), 1, visual)

    def test_two_attempts(self):
        outcome = self.run_objective(iter([
            {"commands": [["press", "x"]]}, {"commands": [["press", "x"]]}]),
            lambda *args: (1, "failed"))
        self.assertEqual((outcome["status"], outcome["attempts"]), ("blocked", 2))

    def test_idle_timeout_stops(self):
        with patch.object(verify, "read_input", side_effect=TimeoutError("operator response deadline")):
            outcome = self.r.objective("ios", self.obj, verify.time.monotonic()+600)
        self.assertEqual(outcome["attempts"], 1)
        self.assertIn("operator", outcome["reason"])

    def test_capture_path_and_target(self):
        def fake_command(argv, timeout):
            self.assertEqual(argv[:5], ["xcrun", "simctl", "io", "test-udid", "screenshot"])
            Path(argv[-1]).write_bytes(b"\x89PNG\r\n\x1a\nexample")
            return 0, ""
        with patch.object(verify, "command", side_effect=fake_command):
            rc, path = self.r.capture("ios", "timer", 1, verify.time.monotonic()+25)
        self.assertEqual(rc, 0)
        self.assertTrue(Path(path).is_relative_to(self.r.path))
        self.assertEqual(len(self.r.evidence), 1)
        self.assertFalse(verify.valid_action(["screenshot", "/tmp/elsewhere.png"]))

    def test_report_displays_assertion(self):
        visual = self.evidence()
        assertion = self.r.visual_assertion("ios", self.obj, 1, visual)
        result = {"scenario": "timer", "status": "passed", "platforms": {
            "ios": {"status": "passed", "objectives": [{"id": "timer", "status": "passed",
                "attempts": 1, "assertion": assertion}]}}, "cleanup": {}}
        (self.r.path / "verification-result.json").write_text(json.dumps(result))
        html = report.render(self.r.path).read_text()
        self.assertIn("Visual agent", html)
        self.assertIn("Assertion screenshot", html)
        self.assertIn("Summary row shows", html)


if __name__ == "__main__":
    unittest.main()
