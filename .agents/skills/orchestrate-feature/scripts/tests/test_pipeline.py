"""Synthetic Stage 6 integration tests; no devices, agents, or production artifacts."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pipeline as pl


class PipelineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "repo"
        self.root.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Synthetic test")
        self.git("config", "user.email", "test@example.invalid")
        (self.root / ".gitignore").write_text(
            ".development/runs/\n.development/verification/plans/\n.development/decisions/\n__pycache__/\n")
        (self.root / "docs").mkdir()
        self.spec = "docs/timer.md"
        (self.root / self.spec).write_text("# Timer\n\n## Solution\n\nTimer pauses.\n\n## Rules\n\n1. Audio fades.\n")
        for skill in ("verify-feature", "review-evidence", "generate-report"):
            shutil.copytree(pl.ROOT / ".agents/skills" / skill, self.root / ".agents/skills" / skill,
                            ignore=shutil.ignore_patterns("__pycache__", "tests"))
        self.git("add", ".")
        self.git("commit", "-qm", "Synthetic baseline")
        self.commit = self.git("rev-parse", "HEAD")
        self.p = pl.Pipeline(self.root, "synthetic")
        self.owner = None

    def git(self, *args, root=None):
        return pl.git(root or self.root, *args)

    def init(self, commit=True, **kwargs):
        r = self.p.initialize(self.spec, ("android", "ios"), self.commit if commit else None, **kwargs)
        self.owner = r["owner"]
        return r

    def next(self):
        return self.p.next(self.owner, no_open=True)

    def record(self, d, data=None, tokens=0):
        if data is not None:
            pl.save(d["result"], data)
        return self.p.record(self.owner, d["step"], d["ticket"], d["result"], tokens, no_open=True)

    def build_data(self, d):
        return {"schemaVersion": 1, "runId": d["runId"], "projectRoot": str(self.p.workspace),
                "mode": "build", "finishedAt": "synthetic", "status": "passed",
                "requestedPlatforms": ["android", "ios"],
                "source": {"revision": self.p.state["commit"], "dirty": False},
                "platforms": {p: {"status": "passed", "provenance": {
                    "consistent": True, "revision": self.p.state["commit"], "cleanRevisionBuild": True},
                    "artifacts": [{"status": "passed", "id": p, "type": "ios-app" if p == "ios" else "android-apk",
                                   "preservedPath": f"artifacts/{p}",
                                   "evidence": {"manifestSha256" if p == "ios" else "sha256": ("a" if p == "ios" else "b") * 64}}]}
                    for p in ("android", "ios")}}

    def build(self):
        d = self.next()
        self.assertEqual(d["step"], "build")
        self.record(d, self.build_data(d))
        return d

    def plan(self):
        d = self.next()
        self.assertEqual(d["phase"], "plan")
        candidate = self.p.folder / "candidate.json"
        pl.save(candidate, {"schemaVersion": 2, "id": "timer", "spec": self.spec, "purpose": "Timer pauses",
                            "selectionReason": "Shortest representative flow",
                            "requiredCapabilities": ["interactive_ui"],
                            "objectives": [{"id": "paused", "instruction": "Set timer", "expectedBehavior": "Pause",
                                            "sourceRef": "Solution"}], "limitations": []})
        argv = self.p.script("verify-feature", "plan.py", "save", "--spec", self.spec, "--platform", "all",
                             "--candidate", str(candidate))
        out = json.loads(pl.command(argv, self.p.workspace))
        self.record(d, {"schemaVersion": 1, "status": "complete", "plan": out["path"],
                        "context": None, "tool": sys.executable})
        return d

    def simulator(self):
        d = self.next()
        self.assertEqual(d["step"], "simulator")
        build = self.p.output("build")
        data = {"schemaVersion": 1, "kind": "simulator-result", "mode": "prepare", "runId": d["runId"],
                "projectRoot": str(self.p.workspace), "finishedAt": "synthetic", "status": "passed",
                "requestedPlatforms": ["android", "ios"], "input": {"buildResult": str(build),
                    "buildResultSha256": pl.sha(build), "buildRunId": pl.read(build)["runId"]},
                "platforms": {p: {"status": "passed", "session": {"sessionId": "session-" + p, "state": "ready"},
                    "artifact": {"id": p, "type": "ios-app" if p == "ios" else "android-apk",
                        "preservedPath": f"artifacts/{p}", "buildRunId": pl.read(build)["runId"],
                        "manifestSha256" if p == "ios" else "sha256": ("a" if p == "ios" else "b") * 64,
                        "provenance": {"revision": self.p.state["commit"]}}} for p in ("android", "ios")}}
        self.record(d, data)
        return d

    def verification(self, status="passed"):
        d = self.next()
        self.assertEqual(d["step"], "verify")
        path = Path(d["result"]).parent
        plan = pl.read(d["scenario"])
        pl.save(path / "verification-plan.json", plan)
        events = [{"status": "observation", "platform": p, "objective": "paused", "attempt": 1,
                   "command": "snapshot", "exitCode": 0, "observation": "Pause observed"} for p in ("android", "ios")]
        (path / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
        data = {"schemaVersion": 1, "scenario": "timer", "simulatorResult": d["simulatorResult"],
                "status": status, "plan": {k: plan[k] for k in ("purpose", "spec", "limitations", "provenance")},
                "platforms": {p: {"status": status, "objectives": [{"id": "paused", "status": status,
                    "attempts": 1, "expectedBehavior": "Pause"}]} for p in ("android", "ios")},
                "cleanup": {}}
        self.record(d, data)
        return d

    def released_sessions(self):
        return [{"sessionId": session, "runId": run_id, "projectRoot": str(self.root),
                 "platform": session.rsplit("-", 1)[-1], "state": "released", "deviceKey": session}
                for session, run_id in self.p.expected_sessions().items()]

    def cleanup(self):
        d = self.next()
        self.assertEqual(d["step"], "cleanup")
        # No actual devices or host registry are touched in synthetic tests.
        with patch.object(self.p, "registry", side_effect=[self.released_sessions(), []]), \
             patch.object(self.p, "device_shutdown", return_value=True), \
             patch.object(self.p, "quit_simulator_app", return_value="quit confirmed"):
            self.p.run(self.owner, d["step"], d["ticket"], no_open=True)
        self.record(d)
        return d

    def review(self):
        d = self.next()
        self.assertEqual(d["step"], "review")
        pl.command(d["initCommand"], self.p.workspace)
        folder = Path(d["result"]).parent
        # Deliberately synthetic claims, not an actual independent AI review.
        claims = {"schemaVersion": 1, "reviewer": {"independent": True, "isolation": "synthetic fixture only"},
                  "claims": [{"id": "solution", "requirement": "Solution", "sourceRef": "Solution",
                              "text": "Timer pauses", "platforms": ["android", "ios"],
                              "results": {p: {"status": "passed", "evidence": [f"r1:{p}:paused"],
                                              "note": "Synthetic result"} for p in ("android", "ios")}},
                             {"id": "rule-1", "requirement": "Rules 1", "sourceRef": "Rules 1",
                              "text": "Audio fades", "platforms": ["android", "ios"],
                              "results": {p: {"status": "not_verified", "evidence": [],
                                              "reason": "physical_device: no audio capture"} for p in ("android", "ios")}}]}
        pl.save(folder / "claims.json", claims)
        pl.command(d["finalizeCommand"], self.p.workspace)
        self.record(d)
        return d

    def decisions(self):
        d = self.next()
        self.assertEqual(d["step"], "decisions")
        self.p.run(self.owner, d["step"], d["ticket"], no_open=True)
        self.record(d)
        return d

    def report(self):
        d = self.next()
        self.assertEqual(d["step"], "report")
        args = ["--root", str(self.p.workspace), "--review-id", d["reviewId"], "--output", d["output"],
                "--decisions", d["decisions"]]
        for script in ("prepare_report.py", "render_report.py"):
            pl.command(self.p.script("generate-report", script, *args,
                                     *(["--fallback"] if script == "render_report.py" else [])), self.p.workspace)
        self.record(d)
        return d

    def test_end_to_end_existing_commit_with_real_review_and_report_scripts(self):
        self.init()
        self.build()
        self.plan()
        self.simulator()
        self.verification()
        self.cleanup()
        self.review()
        entry = {"claimId": "rule-1", "platform": "android", "disposition": "accepted", "owner": "none",
                 "note": "Synthetic decision", "source": "Synthetic fixture", "date": "2026-12-12"}
        ledger = self.root / ".development/decisions/timer.json"
        pl.save(ledger, {"schemaVersion": 1, "decisions": [entry, dict(entry, claimId="solution"),
                                                         dict(entry, claimId="absent")]})
        before = pl.sha(ledger)
        d = self.decisions()
        self.assertEqual(pl.read(d["result"])["decisions"], [entry])
        self.assertEqual(pl.sha(ledger), before)
        self.assertEqual([x["reason"] for x in self.p.state["decisionCarryForward"]["unmatched"]],
                         ["passed", "no matching claim/platform"])
        self.report()
        end = self.next()
        self.assertEqual(end["status"], "finished")
        self.assertEqual(self.p.state["attention"]["manual"], 1)
        text = Path(end["report"]).read_text()
        self.assertIn("Open feature report", text)
        self.assertIn(self.commit, text)
        self.assertIn("Synthetic decision", text)
        self.assertNotIn("implement", self.p.state["steps"])

    def test_commit_is_required_and_implementation_is_out_of_scope(self):
        with self.assertRaisesRegex(pl.Invalid, "implementation is out of scope"):
            self.p.initialize(self.spec, ("android", "ios"), None)
        self.assertNotIn("implement", pl.STEPS)

    def test_existing_commit_in_another_worktree(self):
        workspace = self.base / "feature"
        self.git("worktree", "add", "-qb", "feat/timer", str(workspace))
        (workspace / "new.txt").write_text("existing feature work")
        self.git("add", "new.txt", root=workspace)
        self.git("commit", "-qm", "Existing feature", root=workspace)
        commit = self.git("rev-parse", "HEAD", root=workspace)
        r = self.p.initialize(self.spec, ("android", "ios"), commit, workspace=workspace)
        self.owner = r["owner"]
        build = self.next()
        self.assertEqual(build["step"], "build")
        self.assertEqual(build["root"], str(workspace))
        self.assertEqual(build["commit"], commit)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.commit)
        self.assertIn(str(workspace), build["command"])

    def test_owner_ticket_and_path_validation(self):
        self.init()
        with self.assertRaisesRegex(pl.Invalid, "wrong pipeline owner"):
            self.p.next("wrong", no_open=True)
        d = self.next()
        pl.save(d["result"], self.build_data(d))
        with self.assertRaisesRegex(pl.Invalid, "stale step ticket"):
            self.p.record(self.owner, "build", "wrong", d["result"], no_open=True)
        other = self.p.folder / "other.json"
        pl.save(other, self.build_data(d))
        with self.assertRaisesRegex(pl.Invalid, "issued output"):
            self.p.record(self.owner, "build", d["ticket"], other, no_open=True)
        self.assertEqual(self.p.step("build")["status"], "running")
        self.record(d)

    def test_lock_refuses_concurrent_mutation(self):
        self.init()
        with self.p.lock():
            with self.assertRaisesRegex(pl.Invalid, "locked"):
                with pl.Pipeline(self.root, self.p.ident).lock():
                    self.fail("second mutation lock acquired")

    def test_changed_input_prevents_advancing(self):
        self.init()
        d = self.build()
        Path(d["result"]).write_text("{}")
        result = self.next()
        self.assertEqual(result["status"], "stopped")
        self.assertIn("changed input", self.p.state["stop"]["reason"])

    def test_dirty_workspace_stops_with_report(self):
        self.init()
        (self.root / "dirty.txt").write_text("untracked user work")
        end = self.next()
        self.assertEqual(end["status"], "stopped")
        self.assertIn("dirty workspace", self.p.state["stop"]["reason"])
        self.assertTrue((self.p.folder / "pipeline-report.html").exists())

    def test_modified_tracked_path_keeps_porcelain_columns(self):
        self.init()
        (self.root / ".gitignore").write_text((self.root / ".gitignore").read_text() + "# change\n")
        result = self.next()
        self.assertEqual(result["status"], "stopped")
        self.assertIn("dirty workspace: .gitignore;", self.p.state["stop"]["reason"])

    def test_supervised_runner_forwards_live_events(self):
        self.init()
        d = self.next()
        code = "import pathlib,json; p=pathlib.Path(" + repr(d["events"]) + "); p.parent.mkdir(parents=True); p.write_text(json.dumps({'status':'running','message':'synthetic runner'})+'\\n')"
        d["command"] = [sys.executable, "-c", code]
        result = self.p.run(self.owner, "build", d["ticket"], no_open=True)
        self.assertEqual(result["exitCode"], 0)
        logs = [json.loads(line) for line in (self.p.folder / "events.jsonl").read_text().splitlines()]
        self.assertTrue(any(e.get("message") == "synthetic runner" for e in logs))

    def test_invalid_build_revision_leaves_step_unrecorded(self):
        self.init()
        d = self.next()
        data = self.build_data(d)
        data["source"]["revision"] = "wrong"
        with self.assertRaisesRegex(pl.Invalid, "selected commit"):
            self.record(d, data)
        self.assertEqual(self.p.step("build")["status"], "running")

    def test_wrong_simulator_artifact_hash_rejected(self):
        self.init()
        self.build()
        self.plan()
        with patch.object(self.p, "record", wraps=self.p.record) as record:
            d = self.simulator()
        # A separate pipeline would be needed for another record; validate the same stage's contract directly.
        data = pl.read(d["result"])
        data["platforms"]["ios"]["artifact"]["manifestSha256"] = "c" * 64
        with self.assertRaisesRegex(pl.Invalid, "artifact hash"):
            self.p.validate("simulator", Path(d["result"]), data, d)

    def test_explicit_step_token_budget_preserves_global_limit(self):
        self.init(tokens=200000, step_tokens={"verify": 130000})
        self.assertEqual(self.p.state["budgets"]["tokens"], 200000)
        self.assertEqual(self.p.step("verify")["tokensBudget"], 130000)
        self.assertEqual(self.p.step("review")["tokensBudget"], 30000)
        self.assertEqual(self.p.step("report")["tokensBudget"], 40000)

    def test_token_budget_stops_without_retry(self):
        self.init(tokens=1)
        d = self.next()
        result = self.record(d, self.build_data(d), tokens=2)
        self.assertEqual(result["status"], "stopped")
        self.assertIn("token budget", self.p.state["stop"]["reason"])

    def test_rediscovery_once_then_stops(self):
        self.init()
        d = self.next()
        def failed(desc):
            return {"schemaVersion": 1, "runId": desc["runId"], "projectRoot": str(self.root),
                    "status": "rediscovery_required", "platforms": {}}
        self.assertEqual(self.record(d, failed(d))["status"], "rediscovery_required")
        discovery = self.next()
        self.assertEqual(discovery["phase"], "rediscovery")
        validation = self.root / ".development/runs" / (discovery["runId"] + "-validate") / "build-result.json"
        pl.save(validation, {"schemaVersion": 1, "runId": validation.parent.name,
                             "projectRoot": str(self.root), "status": "passed"})
        self.record(discovery, {"schemaVersion": 1, "status": "complete",
                                "validationResults": [str(validation)], "changedFiles": []})
        retry = self.next()
        self.assertNotEqual(retry["runId"], d["runId"])
        self.assertEqual(self.record(retry, failed(retry))["status"], "stopped")

    def test_resume_preserves_build_and_reprepares_released_sessions(self):
        self.init()
        build = self.build()
        self.plan()
        sim = self.simulator()
        self.next()
        with patch.object(self.p, "registry", side_effect=[self.released_sessions(), []]), \
             patch.object(self.p, "device_shutdown", return_value=True), \
             patch.object(self.p, "quit_simulator_app", return_value="quit confirmed"):
            self.p.stop(self.owner, "synthetic interrupt", interrupted=True, no_open=True)
        old_owner = self.owner
        self.owner = self.p.resume()["owner"]
        self.assertNotEqual(old_owner, self.owner)
        with self.assertRaisesRegex(pl.Invalid, "wrong pipeline owner"):
            self.p.next(old_owner, no_open=True)
        d = self.next()
        self.assertEqual(d["step"], "simulator")
        self.assertNotEqual(d["runId"], sim["runId"])
        self.assertEqual(self.p.output("build"), Path(build["result"]))

    def test_resume_active_requires_explicit_takeover(self):
        self.init()
        self.next()
        with self.assertRaisesRegex(pl.Invalid, "active owner"):
            self.p.resume()
        result = self.p.resume(takeover=True)
        self.assertEqual(result["status"], "running")
        self.assertEqual(self.p.step("build")["status"], "pending")

    def test_cleanup_never_touches_unrelated_sessions(self):
        self.init()
        self.build()
        self.plan()
        sim = self.next()
        sessions = [{"sessionId": "other", "state": "ready", "platform": "android",
                     "projectRoot": str(self.root), "runId": "other", "deviceKey": "other"},
                    {"sessionId": "ours", "state": "released", "platform": "android",
                     "projectRoot": str(self.root), "runId": sim["runId"], "deviceKey": "ours"}]
        with patch.object(self.p, "registry", return_value=sessions[:1]) as registry:
            registry.side_effect = [sessions, sessions[:1]]
            with patch.object(self.p, "device_shutdown", return_value=True) as shutdown:
                result = self.p.cleanup()
        self.assertEqual(result["status"], "passed")
        self.assertEqual([r["sessionId"] for r in result["sessions"]], ["ours"])
        shutdown.assert_called_once_with(sessions[1])

    def test_cleanup_does_not_claim_missing_registry_entry(self):
        self.init()
        self.build()
        self.plan()
        self.simulator()
        with patch.object(self.p, "registry", return_value=[]):
            result = self.p.cleanup()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(set(result["missingRegistrySessions"]), {"session-ios", "session-android"})

    def test_forward_complete_lines_only(self):
        self.init()
        d = self.next()
        events = Path(d["events"])
        events.parent.mkdir(parents=True)
        events.write_text('{"status":"running","message":"first"}\n{"status":')
        offset = self.p.forward(d, 0)
        self.assertGreater(offset, 0)
        with events.open("a") as f:
            f.write('"passed","message":"second"}\n')
        self.p.forward(d, offset)
        logs = [json.loads(line) for line in (self.p.folder / "events.jsonl").read_text().splitlines()]
        self.assertEqual([e["message"] for e in logs if e.get("sourceRun")], ["first", "second"])

    def test_watch_final_report_read_only(self):
        self.init()
        self.p.stop(self.owner, "synthetic stop <unsafe>", no_open=True)
        before = pl.sha(self.p.path)
        out = subprocess.check_output(self.p.cli("watch", "--pipeline-id", self.p.ident), text=True)
        self.assertIn("stopped:", out)
        self.assertIn("pipeline-report.html", out)
        self.assertEqual(pl.sha(self.p.path), before)
        self.assertIn("&lt;unsafe&gt;", (self.p.folder / "pipeline-report.html").read_text())


if __name__ == "__main__":
    unittest.main()
