"""Offline tests for review.py using synthetic verification runs; no devices or agents."""
import contextlib
import copy
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import review as rv

SPEC = """# Timer

## Problem

Ignored section.

## Solution

Set a timer; playback pauses when it runs out.

## User flow

1. Open the menu.
   - nested detail is part of item 1
2. Pick a duration.

## Rules

1. It pauses at the deadline.
2. The volume fades before pausing.

## Verification

- On a device, screen off: it still pauses.
"""


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "docs").mkdir()
        (self.root / "docs/timer.md").write_text(SPEC)
        self.make_run("run-a", build="build-1")
        self.make_run("run-b", build="build-1", objective_status="blocked")

    def make_run(self, run_id, build="build-1", objective_status="passed", platforms=("android", "ios")):
        folder = self.root / rv.RUNS / run_id
        (folder / "evidence").mkdir(parents=True)
        sim = folder.parent / f"{run_id}-prepare" / "simulator-result.json"
        sim.parent.mkdir(parents=True)
        sim.write_text(json.dumps({"kind": "simulator-result", "platforms": {
            # Real Stage 2 shapes: iOS records a manifest digest, Android the APK digest.
            p: {"artifact": {"buildRunId": build,
                             ("manifestSha256" if p == "ios" else "sha256"): sha(f"{build}-{p}".encode()),
                             "provenance": {"revision": "abc1234"}}} for p in platforms}}))
        result = {"status": "passed", "scenario": "timer", "simulatorResult": str(sim),
                  "plan": {"purpose": "pause", "spec": "docs/timer.md", "limitations": []}, "platforms": {}}
        events = []
        for p in platforms:
            shot = folder / "evidence" / f"{p}-paused-x.png"
            shot.write_bytes(b"\x89PNG" + p.encode())
            result["platforms"][p] = {"status": "passed", "objectives": [
                {"id": "open-app", "status": "passed", "attempts": 1},
                {"id": "paused", "status": objective_status, "attempts": 1,
                 "expectedBehavior": "Paused after the deadline.",
                 "assertion": {"method": "visual_agent", "evidence": f"evidence/{p}-paused-x.png",
                               "sha256": sha(shot.read_bytes()), "observed": [], "note": "Play shown"},
                 "timing": {"timer-set": 320.0}}]}
            events.append({"status": "observation", "platform": p, "objective": "paused", "attempt": 1,
                           "command": "snapshot", "exitCode": 0, "observation": "seekbar 11:31 Play",
                           "sinceMarks": {"timer-set": 327.0}})
            events.append({"status": "evidence", "platform": p, "objective": "paused", "id": "x",
                           "path": f"evidence/{p}-paused-x.png", "sha256": sha(shot.read_bytes())})
        (folder / "verification-result.json").write_text(json.dumps(result))
        (folder / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))

    def init(self, runs=("run-a",), review_id="rev-1", **kw):
        return rv.init(self.root, "docs/timer.md", list(runs), review_id, **kw)

    def index(self, review_id="rev-1"):
        return json.loads((self.root / rv.RUNS / review_id / "evidence-index.json").read_text())

    def claims(self, overrides=None):
        def passed(p):
            return {"status": "passed", "evidence": [f"r1:{p}:paused:assertion"], "note": "Play shown at 11:31"}
        doc = {"schemaVersion": 1, "reviewer": {"independent": True, "isolation": "fresh subagent, files only"},
               "claims": [
                   {"id": "solution", "requirement": "Solution", "sourceRef": "Solution", "text": "Pauses at end.",
                    "platforms": ["android", "ios"], "results": {"android": passed("android"), "ios": passed("ios")}},
                   {"id": "flow-1", "requirement": "User flow 1", "sourceRef": "User flow 1", "text": "Menu opens.",
                    "platforms": ["android", "ios"], "results": {p: {"status": "not_verified", "evidence": [],
                    "reason": "out_of_scope: not in the selected flow"} for p in ("android", "ios")}},
                   {"id": "flow-2", "requirement": "User flow 2", "sourceRef": "User flow 2", "text": "Pick a duration.",
                    "platforms": ["android", "ios"], "results": {"android": passed("android"), "ios": passed("ios")}},
                   {"id": "rule-1", "requirement": "Rules 1", "sourceRef": "Rule 1", "text": "Pauses at deadline.",
                    "platforms": ["android", "ios"], "results": {"android": passed("android"), "ios": passed("ios")}},
                   {"id": "rule-2", "requirement": "Rules 2", "sourceRef": "Rule 2", "text": "Volume fades.",
                    "platforms": ["android", "ios"], "results": {p: {"status": "not_verified", "evidence": [],
                    "reason": "declared_limitation: no audio capture"} for p in ("android", "ios")},
                    "followUp": {"objective": "Record audio level over the last 10 s", "capability": "audio_measurement"}},
                   {"id": "verification-1", "requirement": "Verification 1", "sourceRef": "Verification",
                    "text": "Pauses with screen off on a device.", "platforms": ["android"],
                    "results": {"android": {"status": "not_verified", "evidence": [],
                                            "reason": "physical_device: simulators only"}}},
               ]}
        if overrides:
            overrides(doc)
        path = self.root / rv.RUNS / "rev-1" / "claims.json"
        path.write_text(json.dumps(doc))
        return doc

    def errors(self, mutate):
        self.init()
        self.claims(mutate)
        result = rv.finalize(self.root, "rev-1")
        self.assertEqual(result["status"], "invalid")
        return "\n".join(result["errors"])


class Requirements(unittest.TestCase):
    def test_sections_items_and_nesting(self):
        reqs = rv.requirements(SPEC)
        self.assertEqual([r["id"] for r in reqs],
                         ["Solution", "User flow 1", "User flow 2", "Rules 1", "Rules 2", "Verification 1"])
        self.assertEqual(reqs[1]["excerpt"], "Open the menu.")

    def test_subsections_are_included_and_sibling_headings_end_sections(self):
        # Over-including is deliberate: a dropped spec item would escape review silently.
        text = ("## Rules\n\n1. A\n\n### Grouped rules\n\n- B\n\n## Out of scope\n\n- not covered\n"
                "\n## Verification\n\n- C\n")
        self.assertEqual([r["id"] for r in rv.requirements(text)], ["Rules 1", "Rules 2", "Verification 1"])


class Index(Fixture):
    def test_index_lists_objectives_assertions_screenshots_and_events(self):
        result = self.init(runs=("run-a", "run-b"))
        self.assertEqual((result["status"], result["platforms"]), ("indexed", ["android", "ios"]))
        builds = self.index()["input"]["build"]
        self.assertEqual(sorted(builds), ["android", "ios"])
        self.assertTrue(all(len(b["artifactSha256"]) == 64 for b in builds.values()))
        ids = {i["id"] for i in self.index()["items"]}
        for expected in ("r1:android:paused", "r1:android:paused:assertion", "r1:ios:paused:screenshot:x",
                         "r2:ios:paused", "r1:android:paused:event:1"):
            self.assertIn(expected, ids)
        event = next(i for i in self.index()["items"] if i["id"] == "r1:android:paused:event:1")
        self.assertEqual((event["text"], event["sinceMarks"]), ("seekbar 11:31 Play", {"timer-set": 327.0}))

    def test_mixed_builds_rejected(self):
        self.make_run("run-c", build="build-2")
        with self.assertRaisesRegex(rv.Invalid, "different builds"):
            self.init(runs=("run-a", "run-c"))
        self.assertFalse((self.root / rv.RUNS / "rev-1").exists())

    def test_changed_evidence_rejected_at_init(self):
        (self.root / rv.RUNS / "run-a/evidence/ios-paused-x.png").write_bytes(b"tampered")
        with self.assertRaisesRegex(rv.Invalid, "changed since the run"):
            self.init()

    def test_inputs_must_be_explicit_and_valid(self):
        for runs, message in (([], "one or more"), (["run-a", "run-a"], "distinct"), (["../x"], "invalid run")):
            with self.subTest(runs=runs), self.assertRaisesRegex(rv.Invalid, message):
                rv.init(self.root, "docs/timer.md", runs, "rev-x")
        with self.assertRaisesRegex(rv.Invalid, "project-relative"):
            rv.init(self.root, "/etc/passwd", ["run-a"], "rev-x")
        self.init()
        with self.assertRaisesRegex(rv.Invalid, "already exists"):
            self.init()

    def test_platform_filter(self):
        self.assertEqual(self.init(platforms=["ios"])["platforms"], ["ios"])
        self.assertTrue(all(i["platform"] == "ios" for i in self.index()["items"]))


class Finalize(Fixture):
    def test_valid_review_rolls_up(self):
        self.init()
        self.claims()
        result = rv.finalize(self.root, "rev-1")
        self.assertEqual(result["status"], "finalized")
        self.assertFalse(result["featurePassed"])
        review = json.loads((self.root / rv.RUNS / "rev-1/review.json").read_text())
        overall = {r["id"]: r["overall"] for r in review["requirements"]}
        self.assertEqual(overall, {"Solution": "passed", "User flow 1": "not_verified", "User flow 2": "passed",
                                   "Rules 1": "passed", "Rules 2": "not_verified", "Verification 1": "not_verified"})
        self.assertEqual(review["followUps"], [{"claim": "rule-2", "objective": "Record audio level over the last 10 s",
                                                "capability": "audio_measurement"}])
        self.assertEqual(review["counts"]["claims"]["ios"]["passed"], 3)
        self.assertEqual(review["counts"]["claims"]["android"]["passedFraction"], 0.5)

    def test_dry_run_writes_nothing(self):
        self.init()
        self.claims()
        self.assertEqual(rv.finalize(self.root, "rev-1", dry_run=True)["status"], "valid")
        self.assertFalse((self.root / rv.RUNS / "rev-1/review.json").exists())

    def test_coverage_requires_every_requirement(self):
        message = self.errors(lambda d: d["claims"].pop(1))
        self.assertIn("'User flow 1' has no claim", message)

    def test_consistency_rules(self):
        cases = {
            "passed must cite evidence": lambda d: d["claims"][0]["results"]["ios"].update(evidence=[]),
            "unknown evidence id": lambda d: d["claims"][0]["results"]["ios"].update(evidence=["r9:ios:x"]),
            "comes from android": lambda d: d["claims"][0]["results"]["ios"].update(evidence=["r1:android:paused"]),
            "not_verified cites no evidence": lambda d: d["claims"][1]["results"]["ios"].update(evidence=["r1:ios:paused"]),
            "must start with one of": lambda d: d["claims"][1]["results"]["ios"].update(reason="not tested"),
            "failed needs a reason": lambda d: d["claims"][0]["results"]["ios"].update(status="failed"),
            "passed takes no reason": lambda d: d["claims"][0]["results"]["ios"].update(reason="x"),
            "status must be one of": lambda d: d["claims"][0]["results"]["ios"].update(status="partial"),
            "independent: true": lambda d: d.update(reviewer={"independent": False, "isolation": "x"}),
            "unknown requirement": lambda d: d["claims"][0].update(requirement="Rule 99"),
            "exactly one entry per listed platform": lambda d: d["claims"][0]["results"].pop("ios"),
            "followUp only for claims not passed": lambda d: d["claims"][0].update(
                followUp={"objective": "x", "capability": "y"}),
        }
        for message, mutate in cases.items():
            with self.subTest(message=message):
                folder = self.root / rv.RUNS / "rev-1"
                if folder.exists():
                    for f in folder.iterdir():
                        f.unlink()
                    folder.rmdir()
                self.assertIn(message, self.errors(mutate))

    def test_passed_needs_a_passed_objective(self):
        self.init(runs=("run-b",))
        def mutate(d):
            for c in d["claims"]:
                for r in c["results"].values():
                    if r["status"] == "passed":
                        r["evidence"] = [e.replace("r1:", "r1:") for e in r["evidence"]]
        self.claims(mutate)
        result = rv.finalize(self.root, "rev-1")
        self.assertIn("objective that passed", "\n".join(result["errors"]))

    def test_platform_without_run_must_be_not_verified(self):
        self.init(platforms=["ios"])
        self.claims()
        errors = "\n".join(rv.finalize(self.root, "rev-1")["errors"])
        self.assertIn("no run covered android", errors)

    def test_stale_inputs_refused(self):
        self.init()
        self.claims()
        (self.root / "docs/timer.md").write_text(SPEC + "\nchanged\n")
        with self.assertRaisesRegex(rv.Stale, "spec changed"):
            rv.finalize(self.root, "rev-1")
        (self.root / "docs/timer.md").write_text(SPEC)
        (self.root / rv.RUNS / "run-a/evidence/android-paused-x.png").write_bytes(b"other")
        with self.assertRaisesRegex(rv.Stale, "evidence file changed"):
            rv.finalize(self.root, "rev-1")


class RollUp(unittest.TestCase):
    def test_all_orderings(self):
        cases = [
            (["passed", "passed"], "passed"),
            (["passed", "failed"], "failed"),
            (["blocked", "failed"], "failed"),
            (["passed", "not_verified"], "partial"),
            (["passed", "blocked"], "partial"),
            (["passed", "inconclusive"], "partial"),
            (["partial", "passed"], "partial"),
            (["blocked", "inconclusive", "not_verified"], "blocked"),
            (["inconclusive", "not_verified"], "inconclusive"),
            (["not_verified"], "not_verified"),
            ([], "not_verified"),
        ]
        for statuses, expected in cases:
            with self.subTest(statuses=statuses):
                self.assertEqual(rv.roll_up(statuses), expected)


class Cli(Fixture):
    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = rv.main(["--project", str(self.root), *args])
        return code, json.loads(out.getvalue() or err.getvalue())

    def test_exit_codes(self):
        code, out = self.run_main("init", "--spec", "docs/timer.md", "--run", "run-a", "--review-id", "rev-1")
        self.assertEqual((code, out["status"]), (0, "indexed"))
        self.claims(lambda d: d["claims"].pop())
        code, out = self.run_main("finalize", "--review-id", "rev-1")
        self.assertEqual((code, out["status"]), (2, "invalid"))
        self.claims()
        code, out = self.run_main("finalize", "--review-id", "rev-1")
        self.assertEqual((code, out["status"]), (0, "finalized"))
        (self.root / "docs/timer.md").write_text("changed")
        code, out = self.run_main("finalize", "--review-id", "rev-1")
        self.assertEqual((code, out["status"]), (3, "stale"))


if __name__ == "__main__":
    unittest.main()
