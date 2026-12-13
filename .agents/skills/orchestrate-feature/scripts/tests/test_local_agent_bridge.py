"""Offline adapter tests: no model calls, credentials, app builds or devices."""
import json
import hashlib
import subprocess
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import local_agent_bridge as bridge
import pipeline as pl
import worker_transport as wt


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.b = bridge.Bridge(self.root, "test-run", "fake-provider", True)
        self.b.p.folder.mkdir(parents=True)
        pl.save(self.b.p.path, {"owner": "owner", "status": "running"})

    def descriptor(self, step):
        return {"step": step, "ticket": step + "-ticket", "result": str(self.b.p.folder / (step + ".json"))}

    def test_driver_progress_and_result(self):
        self.assertEqual(bridge.parse_result('build completed\n{\n "status": "finished"\n}\n'),
                         {"status": "finished"})
        self.assertEqual(bridge.usage({"usage": {"input_tokens": 3, "cache_creation_input_tokens": 5,
                                                "cache_read_input_tokens": 70, "output_tokens": 2}}), 17)
        # Cache reads count one tenth, rounded up.
        self.assertEqual(bridge.usage({"usage": {"input_tokens": 0, "cache_read_input_tokens": 1,
                                                "output_tokens": 0}}), 1)
        self.assertIsNone(bridge.usage({}))

    def test_continuous_loop_advances_every_handoff(self):
        handoffs = [self.descriptor(x) for x in ("simulator", "verify", "review", "report")]
        pending = iter(handoffs)
        recorded = []
        def driver(action, *args):
            if action == "advance":
                d = next(pending, None)
                return {"status": "agent_required", "handoff": d} if d else {"status": "finished"}
            self.assertEqual(action, "record")
            recorded.append(args[args.index("--step") + 1])
            self.assertEqual(args[args.index("--tokens") + 1], "17")
            return {"status": "recorded"}
        def worker(d):
            pl.save(d["result"], {"synthetic": True})
            return 17
        with patch.object(self.b, "driver", side_effect=driver), patch.object(self.b, "handoff", side_effect=worker):
            self.assertEqual(self.b.run()["status"], "finished")
        self.assertEqual(recorded, ["simulator", "verify", "review", "report"])

    def test_missing_handoff_stops_instead_of_advancing(self):
        d = self.descriptor("verify")
        with patch.object(self.b, "driver", return_value={"status": "agent_required", "handoff": d}) as driver, \
             patch.object(self.b, "handoff", return_value=0), patch.object(self.b, "stop") as stop:
            with self.assertRaisesRegex(pl.Invalid, "did not produce"):
                self.b.run()
            stop.assert_called_once()
            self.assertEqual(driver.call_count, 1)

    def test_terminal_state_does_not_launch_worker(self):
        with patch.object(self.b, "driver", return_value={"status": "stopped"}), \
             patch.object(self.b, "handoff") as worker:
            self.assertEqual(self.b.run()["status"], "stopped")
            worker.assert_not_called()

    def test_report_author_and_reviewer_are_separate(self):
        d = self.descriptor("report")
        out = self.b.p.folder / "report"
        out.mkdir()
        (out / "report.html").write_text("synthetic")
        d.update(root=str(self.root), output=str(out), reviewId="review",
                 decisions="decisions.json", tokensBudget=40000, runId="report-1")
        pl.save(out / "author-packet.json", {"test": "author input"})
        pl.save(out / "semantic-packet.json", {"test": "semantic input"})
        roles = []
        def worker(desc, role, prompt, seconds, tokens):
            roles.append(role)
            if role == "report-reviewer":
                self.assertIn("semantic input", prompt)
                self.assertNotIn("author input", prompt)
                return 12, {"status": "passed", "reviewerIndependent": True,
                        "issues": [], "advisories": [], "limitations": [], "reportSha256": pl.sha(out/"report.html")}
            return 12, {"title": "synthetic", "outcome": {"text": "", "refs": []}, "sections": []}
        with patch.object(self.b, "call", return_value="{}"), patch.object(self.b, "json_worker", side_effect=worker):
            self.assertEqual(self.b.report(d, bridge.time.monotonic() + 600), 24)
        self.assertEqual(roles, ["report-author", "report-reviewer"])

    def review_descriptor(self):
        skill = self.root / ".agents/skills/review-evidence"
        skill.mkdir(parents=True, exist_ok=True)
        (skill / "REFERENCE.md").write_text("contract")
        (self.root / "spec.md").write_text("spec")
        review = self.root / ".development/runs/review-1"
        review.mkdir(parents=True)
        pl.save(review / "evidence-index.json", {"items": []})
        d = self.descriptor("review")
        d.update(root=str(self.root), result=str(review / "review.json"), skill="review-evidence",
                 spec="spec.md", secondsBudget=600, tokensBudget=None,
                 initCommand=["init"], finalizeCommand=["finalize"])
        return d, review

    def test_invalid_claims_get_one_correction_round(self):
        d, review = self.review_descriptor()
        dry_runs = []
        def call(argv, cwd=None, timeout=None):
            if argv[-1] == "--dry-run":
                dry_runs.append(pl.read(review / "claims.json"))
                if len(dry_runs) == 1:
                    raise pl.Invalid('command failed (2): {"errors": ["claim \'flow-3\': followUp only for claims '
                                     'not passed on every platform"]}')
            return "{}"
        prompts = []
        def worker(desc, role, prompt, seconds, tokens, transport):
            prompts.append((role, prompt))
            return 20, {"claims": [{"id": "flow-3", "fixed": role == "evidence-reviewer-fix"}]}
        with patch.object(self.b, "call", side_effect=call), patch.object(self.b, "json_worker", side_effect=worker), \
             patch.object(self.b, "claim_rules", return_value="RULES"):
            self.assertEqual(self.b.handoff(d), 40)
        self.assertEqual([r for r, _ in prompts], ["evidence-reviewer", "evidence-reviewer-fix"])
        self.assertIn("followUp only for claims not passed", prompts[1][1])
        self.assertIn('"fixed":false', prompts[1][1])  # the rejected claims are shown back
        self.assertTrue(prompts[1][1].startswith(prompts[0][1]))  # same material as the first reviewer
        self.assertEqual(dry_runs[-1]["claims"][0]["fixed"], True)

    def test_reviewer_is_told_the_validator_rules_first(self):
        real_root = Path(bridge.__file__).resolve().parents[4]
        rules = bridge.Bridge.claim_rules(real_root)
        for rule in ("note: 1-500 characters on EVERY result", "followUp", "never on a claim passed everywhere",
                     "out_of_scope:|unsupported_capability:|physical_device:|declared_limitation:",
                     "at least one item from an objective that passed"):
            self.assertIn(rule, rules)
        d, review = self.review_descriptor()
        prompts = []
        with patch.object(self.b, "call", return_value="{}"), \
             patch.object(self.b, "claim_rules", return_value="RULES-FIRST"), \
             patch.object(self.b, "json_worker", side_effect=lambda d, r, p, s, t, transport: prompts.append(p) or (5, {})):
            self.b.handoff(d)
        self.assertLess(prompts[0].index("RULES-FIRST"), prompts[0].index("CONTRACT:"))

    def test_claims_still_invalid_after_correction_stop(self):
        d, review = self.review_descriptor()
        def call(argv, cwd=None, timeout=None):
            if argv[-1] == "--dry-run":
                raise pl.Invalid("command failed (2): still invalid")
            return "{}"
        roles = []
        with patch.object(self.b, "call", side_effect=call), patch.object(self.b, "claim_rules", return_value="RULES"), \
             patch.object(self.b, "json_worker", side_effect=lambda d, r, p, s, t, transport: roles.append(r) or (5, {})):
            with self.assertRaisesRegex(pl.Invalid, "still invalid"):
                self.b.handoff(d)
        self.assertEqual(roles, ["evidence-reviewer", "evidence-reviewer-fix"])

    def test_fallback_sets_aside_the_editorial_attempt_instead_of_overwriting(self):
        d = self.descriptor("report")
        out = self.b.p.folder / "report"
        out.mkdir()
        d.update(root=str(self.root), output=str(out), reviewId="review",
                 decisions="decisions.json", tokensBudget=None, runId="report-1")
        pl.save(out / "author-packet.json", {"test": "author input"})
        calls = []
        def call(argv, cwd=None, timeout=None):
            name = Path(argv[2]).stem
            calls.append((name, "--fallback" in argv))
            if name == "render_report":
                self.assertFalse((out / "report.html").exists(), "renderer must never find an existing report")
                (out / "report.html").write_text("fallback" if "--fallback" in argv else "editorial")
                pl.save(out / "report.json", {"fallback": "--fallback" in argv})
            if name == "prepare_semantic_review":
                raise pl.Invalid("Semantic packet exceeds 24 KiB; simplify brief or use fallback")
            return "{}"
        with patch.object(self.b, "call", side_effect=call), \
             patch.object(self.b, "packet_size", return_value=(30000, 310, 10600, 60)), \
             patch.object(self.b, "json_worker", return_value=(12, {"title": "t", "outcome": {"text": "", "refs": []},
                                                                    "sections": []})):
            self.assertIsNone(self.b.report(d, bridge.time.monotonic() + 600))
        self.assertEqual((out / "report.html").read_text(), "fallback")
        # first editorial attempt, then the repaired one, both kept
        self.assertEqual((out / "editorial-attempt" / "report.html").read_text(), "editorial")
        self.assertEqual((out / "editorial-attempt-2" / "report.html").read_text(), "editorial")
        self.assertTrue((out / "editorial-attempt" / "brief.json").is_file())
        self.assertEqual(calls[-2:], [("render_report", True), ("validate_report", False)])

    def editorial_setup(self):
        d = self.descriptor("report")
        out = self.b.p.folder / "report"
        out.mkdir()
        d.update(root=str(self.root), output=str(out), reviewId="review",
                 decisions="decisions.json", tokensBudget=None, runId="report-1")
        pl.save(out / "author-packet.json", {"test": "author input"})
        return d, out

    def fake_scripts(self, out, oversize_first=False):
        calls = []
        def call(argv, cwd=None, timeout=None):
            name = Path(argv[2]).stem
            calls.append(name)
            if name == "render_report":
                self.assertFalse((out / "report.html").exists())
                brief = pl.read(out / "brief.json") if "--fallback" not in argv else {}
                (out / "report.html").write_text(json.dumps(brief))
                pl.save(out / "report.json", {"fallback": "--fallback" in argv})
            if name == "prepare_semantic_review":
                if oversize_first and calls.count("prepare_semantic_review") == 1:
                    raise pl.Invalid("Semantic packet exceeds 24 KiB; simplify brief or use fallback")
                pl.save(out / "semantic-packet.json", {"test": "semantic input"})
            return "{}"
        return call, calls

    def brief(self, refs):
        return {"title": "t", "outcome": {"text": "o", "refs": [[f"c{i}", "ios"] for i in range(refs)]},
                "sections": []}

    def approve(self, out):
        return {"status": "passed", "reviewerIndependent": True, "issues": [], "advisories": [],
                "limitations": [], "reportSha256": pl.sha(out / "report.html")}

    def test_oversized_brief_gets_one_repair_with_an_exact_limit(self):
        d, out = self.editorial_setup()
        call, calls = self.fake_scripts(out, oversize_first=True)
        prompts = []
        def worker(desc, role, prompt, seconds, tokens):
            prompts.append((role, prompt))
            if role.startswith("report-reviewer"):
                return 10, self.approve(out)
            return 10, self.brief(51 if role == "report-author" else 30)
        with patch.object(self.b, "call", side_effect=call), \
             patch.object(self.b, "packet_size", return_value=(26516, 310, 10682, 51)), \
             patch.object(self.b, "json_worker", side_effect=worker):
            self.assertEqual(self.b.report(d, bridge.time.monotonic() + 600), 30)
        self.assertEqual([r for r, _ in prompts], ["report-author", "report-author-repair", "report-reviewer"])
        self.assertIn("at most 30 distinct pairs in the whole brief", prompts[0][1])
        self.assertIn("26516 bytes", prompts[1][1])
        self.assertIn("cite at most 36 distinct pairs", prompts[1][1])
        self.assertNotIn("render_report --fallback", " ".join(calls))
        self.assertEqual(len(pl.read(out / "brief.json")["outcome"]["refs"]), 30)
        self.assertTrue((out / "editorial-attempt" / "brief.json").is_file())

    def test_reviewer_issues_get_one_repair_and_a_fresh_recheck(self):
        d, out = self.editorial_setup()
        call, calls = self.fake_scripts(out)
        roles = []
        def worker(desc, role, prompt, seconds, tokens):
            roles.append(role)
            if role == "report-reviewer":
                return 10, {**self.approve(out), "status": "failed", "issues": ["Overstates iOS expiry."]}
            if role == "report-reviewer-recheck":
                return 10, self.approve(out)
            if role == "report-author-repair":
                self.assertIn("Overstates iOS expiry.", prompt)
            return 10, self.brief(3)
        with patch.object(self.b, "call", side_effect=call), patch.object(self.b, "json_worker", side_effect=worker):
            self.assertEqual(self.b.report(d, bridge.time.monotonic() + 600), 40)
        self.assertEqual(roles, ["report-author", "report-reviewer", "report-author-repair", "report-reviewer-recheck"])
        self.assertEqual(calls.count("render_report"), 2)

    def test_budget_exhaustion_does_not_fallback(self):
        d = self.descriptor("report")
        d.update(root=str(self.root), output=str(self.b.p.folder), reviewId="review",
                 decisions="decisions.json", tokensBudget=40000, runId="report-1")
        pl.save(self.b.p.folder / "author-packet.json", {"test": "author input"})
        with patch.object(self.b, "call", return_value="{}") as call, \
             patch.object(self.b, "json_worker", side_effect=bridge.BudgetExceeded("budget exceeded")):
            with self.assertRaises(bridge.BudgetExceeded):
                self.b.report(d, bridge.time.monotonic() + 600)
            self.assertEqual(call.call_count, 1)

    def test_worker_log_separate_from_handoff_and_no_shell_grant(self):
        d = self.descriptor("simulator")
        d.update(runId="simulator-2", root=str(self.root))
        path = Path(d["result"])
        fake = {"usage": {"input_tokens": 6, "output_tokens": 7}, "result": '{"ok": true}'}
        class Proc:
            returncode = 0
            def communicate(self, prompt, timeout):
                self.prompt = prompt
        def popen(argv, **kwargs):
            self.assertEqual(argv[argv.index("--tools") + 1], "")
            self.assertEqual(argv[argv.index("--permission-mode") + 1], "dontAsk")
            self.assertNotIn("--dangerously-skip-permissions", argv)
            self.assertIn("--system-prompt", argv)
            kwargs["stdout"].write(json.dumps(fake))
            self.assertFalse(path.exists())
            return Proc()
        with patch.object(bridge.subprocess, "Popen", side_effect=popen):
            used, value = self.b.json_worker(d, "plan", "minimal", 20, 100)
        self.assertEqual((used, value), (13, {"ok": True}))
        self.assertTrue((self.b.worker_folder(d, "plan") / "response.json").is_file())
        self.assertFalse(path.exists())
        with self.assertRaises(FileExistsError):
            self.b.worker(d, "plan", "repeat", 20, 100)

    def test_context_is_fresh_for_every_stage_and_role(self):
        sessions, prompts, processes = [], [], []
        class Proc:
            returncode = 0
            def communicate(self, prompt, timeout):
                prompts.append(prompt)
        def popen(argv, **kwargs):
            self.assertIn("--no-session-persistence", argv)
            for flag in ("--continue", "--resume", "--fork-session"):
                self.assertNotIn(flag, argv)
            self.assertEqual(kwargs["env"]["CLAUDE_CODE_DISABLE_AUTO_MEMORY"], "1")
            session = argv[argv.index("--session-id") + 1]
            sessions.append(session)
            kwargs["stdout"].write(json.dumps({
                "session_id": session, "usage": {"input_tokens": 2, "output_tokens": 3},
                "result": '{"private":"previous worker output"}'}))
            proc = Proc()
            processes.append(proc)
            return proc
        with patch.object(bridge.subprocess, "Popen", side_effect=popen):
            for step, role in (("simulator", "plan"), ("verify", "verify"),
                               ("review", "evidence-reviewer"), ("report", "report-author"),
                               ("report", "report-reviewer")):
                d = self.descriptor(step)
                d.update(runId=step + "-1", root=str(self.root))
                self.assertEqual(self.b.worker(d, role, "input for " + role, 20, 100), 5)
        self.assertEqual(len(set(sessions)), 5)
        self.assertEqual(len(set(processes)), 5)
        self.assertTrue(all("previous worker output" not in p for p in prompts))
        self.assertNotIn("input for plan", prompts[1])
        self.assertNotIn("input for report-author", prompts[-1])
        events = [json.loads(line) for line in (self.b.p.folder / "events.jsonl").read_text().splitlines()]
        boundaries = [(e["status"], e["sessionId"]) for e in events
                      if e["status"] in ("worker_started", "context_closed")]
        self.assertEqual(boundaries, [(status, session) for session in sessions
                         for status in ("worker_started", "context_closed")])

    def test_worker_only_grants_exact_mcp_tools(self):
        d = self.descriptor("verify")
        d.update(runId="verify-2", root=str(self.root))
        fake = {"usage": {"input_tokens": 1, "output_tokens": 2}, "result": "done"}
        class Proc:
            returncode = 0
            def communicate(self, prompt, timeout):
                pass
        def popen(argv, **kwargs):
            self.assertEqual(argv[argv.index("--tools") + 1], "")
            self.assertEqual(argv[argv.index("--allowedTools")+1:],
                             ["mcp__pipeline__image", "mcp__pipeline__exchange"])
            self.assertIn("--strict-mcp-config", argv)
            kwargs["stdout"].write(json.dumps(fake))
            return Proc()
        cfg = {"mode": "verify", "root": str(self.root), "result": d["result"],
               "runCommand": ["not-executed"]}
        with patch.object(bridge.subprocess, "Popen", side_effect=popen):
            self.assertEqual(self.b.worker(d, "verify", "minimal", 20, 100, transport=cfg), 3)

    def test_token_accounting_includes_cached_input_on_failure(self):
        d = self.descriptor("simulator")
        d.update(runId="simulator-2", root=str(self.root))
        self.b.owner = "owner"
        state = pl.read(self.b.p.path)
        state["schemaVersion"] = 1
        state["steps"] = {"simulator": {"attempts": [{"descriptor": d}]}}
        pl.save(self.b.p.path, state)
        fake = {"usage": {"input_tokens": 2, "cache_read_input_tokens": 700, "output_tokens": 3},
                "result": "{}"}
        class Proc:
            returncode = 0
            def communicate(self, prompt, timeout):
                pass
        def popen(argv, **kwargs):
            kwargs["stdout"].write(json.dumps(fake))
            return Proc()
        with patch.object(bridge.subprocess, "Popen", side_effect=popen):
            with self.assertRaisesRegex(bridge.BudgetExceeded, "75 > 20"):
                self.b.worker(d, "plan", "minimal", 20, 20)
        attempt = pl.read(self.b.p.path)["steps"]["simulator"]["attempts"][0]
        self.assertEqual(attempt["tokens"], 75)
        self.assertEqual(attempt["workers"][0]["tokens"], 75)

    def test_transport_uses_only_issued_runner_and_evidence_ids(self):
        d = self.descriptor("verify")
        runner = self.root / "fake_runner.py"
        runner.write_text(
            'import json,sys\n'
            'print("[INPUT] synthetic objective", flush=True)\n'
            'print("Expected behavior: synthetic", flush=True)\n'
            'v=json.loads(sys.stdin.readline())\n'
            'print("observed",v["commands"][0][0],flush=True)\n'
        )
        transport = wt.Transport({"mode": "verify", "root": str(self.root),
                                  "result": d["result"], "runCommand": [sys.executable, str(runner)]})
        self.addCleanup(transport.close)
        self.assertEqual({t["name"] for t in transport.tools()}, {"exchange", "image"})
        with self.assertRaises(ValueError):
            transport.exchange({"commands": [["snapshot"]]})
        text = transport.exchange(None)[0]["text"]
        self.assertIn("Expected behavior: synthetic", text)
        text = transport.exchange({"commands": [["snapshot"]]})[0]["text"]
        self.assertIn("observed snapshot", text)
        self.assertIn("Verifier driver exit: 0", text)
        with self.assertRaises(KeyError):
            transport.image("/etc/passwd")

    def platform_descriptor(self, platform="all"):
        d = self.descriptor("verify")
        d.update(runId="verify-1", root=str(self.root), platform=platform,
                 tokensBudget=100, runCommand=[], scenario=str(self.root / "plan.json"))
        runner = self.root / "platform_runner.py"
        evidence = Path(d["result"]).parent / "evidence"
        evidence.mkdir(exist_ok=True)
        android = evidence / "android-test-a.png"
        android.write_bytes(b"android image")
        ios = evidence / "ios-test-b.png"
        ios.write_bytes(b"ios image")
        runner.write_text(
            'import json,sys\n'
            f'platforms = {(["android", "ios"] if platform=="all" else [platform])!r}\n'
            'for p in platforms:\n'
            ' print(f"[START] {p}: verification", flush=True)\n'
            ' print(f"[INPUT] {p}: objective attempt 1", flush=True)\n'
            ' print("Expected behavior: synthetic", flush=True)\n'
            ' assert json.loads(sys.stdin.readline())["commands"] == [["snapshot"]]\n'
            f' path = {{"android": {str(android)!r}, "ios": {str(ios)!r}}}[p]\n'
            ' print(f"Screenshot {p}-id: {path}", flush=True)\n'
            ' print(f"[INPUT] {p}: objective attempt 1", flush=True)\n'
            ' print("Expected behavior: synthetic", flush=True)\n'
            ' assert json.loads(sys.stdin.readline())["complete"] is True\n'
            ' print(f"[PASSED] {p}: objective", flush=True)\n'
            'print("[FINISHED] synthetic runner completed", flush=True)\n'
        )
        d["runCommand"] = [sys.executable, str(runner)]
        return d

    def drive_platform(self, proxy, platform):
        initial = proxy.call("exchange", {"request": None})[0]["text"]
        self.assertIn(f"[INPUT] {platform}:", initial)
        other = "ios" if platform == "android" else "android"
        self.assertNotIn(f"[INPUT] {other}:", initial)
        content = proxy.call("exchange", {"request": {"commands": [["snapshot"]]}})[0]["text"]
        self.assertIn(f"Screenshot {platform}-id:", content)
        self.assertEqual(proxy.call("image", {"id": platform + "-id"})[0]["mimeType"], "image/png")
        with self.assertRaises(ValueError):
            proxy.call("image", {"id": other + "-id"})
        return proxy.call("exchange", {"request": {"complete": True}})[0]["text"]

    def test_platform_broker_keeps_one_runner_and_rotates_capability(self):
        d = self.platform_descriptor()
        cfg = {"mode": "verify", "root": d["root"], "result": d["result"],
               "runCommand": d["runCommand"], "platform": "android", "splitPlatforms": True}
        with wt.Broker(cfg) as broker:
            android = wt.Proxy(broker.config())
            end = self.drive_platform(android, "android")
            self.assertIn("PLATFORM_CONTEXT_END: android", end)
            self.assertNotIn("[INPUT] ios:", end)
            pid = broker.transport.process.pid
            with self.assertRaises(ValueError):
                android.call("exchange", {"request": {"commands": [["snapshot"]]}})
            self.assertEqual(broker.transport.boundary, {"platform": "ios", "objective": None})
            broker.activate(broker.transport.boundary)
            with self.assertRaises(ValueError):
                android.call("exchange", {"request": None})
            ios = wt.Proxy(broker.config())
            end = self.drive_platform(ios, "ios")
            self.assertIn("Verifier driver exit: 0", end)
            self.assertEqual(broker.transport.process.pid, pid)
            self.assertTrue(broker.transport.finished)

    def test_platform_worker_budget_and_deferred_accounting(self):
        d = self.platform_descriptor()
        calls = []
        accounts = []
        def worker(desc, role, prompt, seconds, tokens, *, transport, deferred_accounts, system=None):
            platform = transport["platform"]
            self.assertEqual(role, f"verify-{platform}-1")
            self.assertEqual(accounts, [])  # state cannot be locked before the runner exits
            calls.append((platform, tokens))
            end = self.drive_platform(wt.Proxy(transport), platform)
            measured = 30 if platform == "android" else 40
            deferred_accounts.append((desc, role, measured, 0.0, Path("synthetic-log")))
            return measured
        with patch.object(self.b, "verification_prompt", return_value="synthetic"), \
             patch.object(self.b, "verification_system", return_value="SYSTEM"), \
             patch.object(self.b, "worker", side_effect=worker), \
             patch.object(self.b, "account", side_effect=lambda *entry: accounts.append(entry)):
            used = self.b.verify(d, bridge.time.monotonic() + 20)
        self.assertEqual(used, 70)
        self.assertEqual(calls, [("android", 100), ("ios", 70)])
        self.assertEqual([a[1] for a in accounts], ["verify-android-1", "verify-ios-1"])
        self.assertEqual([a[2] for a in accounts], [30, 40])

    def test_platform_budget_exhaustion_does_not_start_ios(self):
        d = self.platform_descriptor()
        calls, accounts = [], []
        def worker(desc, role, prompt, seconds, tokens, *, transport, deferred_accounts, system=None):
            calls.append(role)
            self.drive_platform(wt.Proxy(transport), "android")
            deferred_accounts.append((desc, role, 100, 0.0, Path("synthetic-log")))
            return 100
        with patch.object(self.b, "verification_prompt", return_value="synthetic"), \
             patch.object(self.b, "verification_system", return_value="SYSTEM"), \
             patch.object(self.b, "worker", side_effect=worker), \
             patch.object(self.b, "account", side_effect=lambda *entry: accounts.append(entry)):
            with self.assertRaisesRegex(bridge.BudgetExceeded, "at context boundary"):
                self.b.verify(d, bridge.time.monotonic() + 20)
        self.assertEqual(calls, ["verify-android-1"])
        self.assertEqual(accounts[0][2], 100)

    def test_single_platform_has_one_worker(self):
        d = self.platform_descriptor("ios")
        calls = []
        def worker(desc, role, prompt, seconds, tokens, *, transport, deferred_accounts, system=None):
            calls.append((role, tokens))
            self.assertIn("Verifier driver exit: 0", self.drive_platform(wt.Proxy(transport), "ios"))
            return 20
        with patch.object(self.b, "verification_prompt", return_value="synthetic"), \
             patch.object(self.b, "verification_system", return_value="SYSTEM"), \
             patch.object(self.b, "worker", side_effect=worker):
            self.assertEqual(self.b.verify(d, bridge.time.monotonic() + 20), 20)
        self.assertEqual(calls, [("verify-ios-1", 100)])

    def test_premature_worker_exit_blocks_instead_of_starting_ios(self):
        d = self.platform_descriptor()
        with patch.object(self.b, "verification_prompt", return_value="synthetic"), \
             patch.object(self.b, "verification_system", return_value="SYSTEM"), \
             patch.object(self.b, "worker", return_value=1) as worker:
            with self.assertRaisesRegex(pl.Invalid, "before reaching a context boundary"):
                self.b.verify(d, bridge.time.monotonic() + 20)
        self.assertEqual(worker.call_count, 1)

    def objective_descriptor(self):
        d = self.descriptor("verify")
        events = self.root / "events.jsonl"
        d.update(runId="verify-1", root=str(self.root), platform="android", tokensBudget=100,
                 scenario=str(self.root / "plan.json"), events=str(events))
        runner = self.root / "objective_runner.py"
        runner.write_text(
            'import json,sys\n'
            f'events = open({str(events)!r}, "a")\n'
            'def emit(status, message, **extra):\n'
            '    events.write(json.dumps({"status": status, "message": message, **extra}) + "\\n"); events.flush()\n'
            'print("[START] android: verification", flush=True)\n'
            'for ident in ("first", "second"):\n'
            '    emit("input", f"android: {ident} attempt 1: do {ident}")\n'
            '    print(f"[INPUT] android: {ident} attempt 1: do {ident}", flush=True)\n'
            '    print(f"Expected behavior: {ident} works", flush=True)\n'
            '    request = json.loads(sys.stdin.readline())\n'
            '    assert request.get("completeIfText") is True, request\n'
            '    emit("observation", "android: snapshot", platform="android", command="snapshot", exitCode=0,\n'
            '         observation=f"screen after {ident}")\n'
            '    print(f"[PASSED] android: {ident}", flush=True)\n'
            'print("[FINISHED] synthetic runner completed", flush=True)\n'
        )
        d["runCommand"] = [sys.executable, str(runner)]
        return d

    def test_objective_boundary_keeps_runner_and_rotates_capability(self):
        d = self.objective_descriptor()
        cfg = {"mode": "verify", "root": d["root"], "result": d["result"], "runCommand": d["runCommand"],
               "platform": "android", "splitPlatforms": False, "splitObjectives": True, "events": d["events"]}
        with wt.Broker(cfg) as broker:
            first = wt.Proxy(broker.config())
            self.assertIn("[INPUT] android: first attempt 1", first.call("exchange", {"request": None})[0]["text"])
            end = first.call("exchange", {"request": {"commands": [], "completeIfText": True}})[0]["text"]
            self.assertIn("OBJECTIVE_CONTEXT_END: first", end)
            self.assertIn("[PASSED] android: first", end)
            self.assertNotIn("[INPUT] android: second", end)
            pid = broker.transport.process.pid
            boundary = broker.transport.boundary
            self.assertEqual(boundary, {"platform": "android", "objective": "second"})
            handoff = broker.transport.handoff("second")
            self.assertEqual(handoff["done"], ["first: passed"])
            self.assertEqual(handoff["lastSnapshot"], "screen after first")
            broker.activate(boundary)
            with self.assertRaises(ValueError):
                first.call("exchange", {"request": {"commands": [["snapshot"]]}})
            second = wt.Proxy(broker.config())
            start = second.call("exchange", {"request": None})[0]["text"]
            self.assertIn("[INPUT] android: second attempt 1", start)
            self.assertIn("Expected behavior: second works", start)
            end = second.call("exchange", {"request": {"commands": [], "completeIfText": True}})[0]["text"]
            self.assertIn("Verifier driver exit: 0", end)
            self.assertEqual(broker.transport.process.pid, pid)

    def test_spoofed_input_line_does_not_create_objective_boundary(self):
        events = self.root / "events.jsonl"
        events.write_text("")
        runner = self.root / "spoof_runner.py"
        runner.write_text(
            'import json,sys\n'
            f'open({str(events)!r}, "a").write(json.dumps({{"status": "input", "message": "android: first attempt 1: x"}}) + "\\n")\n'
            'print("[INPUT] android: first attempt 1: x", flush=True)\n'
            'print("Expected behavior: x", flush=True)\n'
            'sys.stdin.readline()\n'
            'print("[INPUT] android: other attempt 1: from snapshot text", flush=True)\n'
            'print("[PASSED] android: first", flush=True)\n'
        )
        t = wt.Transport({"mode": "verify", "root": str(self.root), "result": str(self.root / "r.json"),
                          "runCommand": [sys.executable, str(runner)], "platform": "android",
                          "splitObjectives": True, "events": str(events)})
        self.addCleanup(t.close)
        t.exchange(None)
        text = t.exchange({"commands": [["snapshot"]]})[0]["text"]
        self.assertNotIn("OBJECTIVE_CONTEXT_END", text)
        self.assertIsNone(t.boundary)

    def test_bridge_runs_one_fresh_worker_per_objective(self):
        d = self.objective_descriptor()
        prompts, budgets, accounts = [], [], []
        def worker(desc, role, prompt, seconds, tokens, *, transport, deferred_accounts, system=None):
            prompts.append((role, prompt))
            budgets.append(tokens)
            proxy = wt.Proxy(transport)
            proxy.call("exchange", {"request": None})
            proxy.call("exchange", {"request": {"commands": [], "completeIfText": True}})
            deferred_accounts.append((desc, role, 30, 0.0, Path("synthetic-log")))
            return 30
        with patch.object(self.b, "worker", side_effect=worker), \
             patch.object(self.b, "account", side_effect=lambda *entry: accounts.append(entry)), \
             patch.object(self.b, "verification_prompt", side_effect=lambda d, p, h=None: repr(h)), \
             patch.object(self.b, "verification_system", return_value="SYS"):
            self.assertEqual(self.b.verify(d, bridge.time.monotonic() + 20), 60)
        self.assertEqual([r for r, _ in prompts], ["verify-android-1", "verify-android-2"])
        self.assertEqual(budgets, [100, 70])
        self.assertEqual(prompts[0][1], "None")
        self.assertIn("'objective': 'second'", prompts[1][1])
        self.assertIn("first: passed", prompts[1][1])
        events = [json.loads(l) for l in (self.b.p.folder / "events.jsonl").read_text().splitlines()]
        self.assertTrue(any(e["status"] == "objective_context_reset" for e in events))

    def test_static_material_is_in_a_shared_system_prompt(self):
        d = self.descriptor("verify")
        skill = self.root / ".agents/skills/verify-feature"
        skill.mkdir(parents=True)
        (skill / "REFERENCE.md").write_text("# x\n## Runner protocol\nPROTOCOL\n## Verification notes\nNOTES RULES\n"
                                            "## Protocol recovery\nRECOVERY\n")
        notes = self.root / ".development/verification/notes.md"
        notes.parent.mkdir(parents=True)
        notes.write_text("- shared hint\n- iOS: ios only\n- Android: android only\n")
        pl.save(self.root / "plan.json", {"id": "p", "purpose": "P", "selectionReason": "LONG REASON",
                                          "provenance": {"specSha256": "x"},
                                          "objectives": [{"id": "first", "instruction": "do", "sourceRef": "REF"}]})
        d.update(root=str(self.root), scenario=str(self.root / "plan.json"))
        system = self.b.verification_system(d, "android")
        self.assertTrue(system.startswith(bridge.SYSTEM))
        for present in ("PROTOCOL", "RECOVERY", '"id":"first"', "shared hint", "android only"):
            self.assertIn(present, system)
        for absent in ("NOTES RULES", "LONG REASON", "specSha256", "REF", "ios only"):
            self.assertNotIn(absent, system)
        self.assertEqual(system, self.b.verification_system(d, "android"))
        task = self.b.verification_prompt(d, "android", {"objective": "second", "done": ["first: passed"],
                                                         "lastSnapshot": "SNAP"})
        self.assertNotIn("PROTOCOL", task)
        for present in ("completeIfText", "Current objective: second", "first: passed", "SNAP"):
            self.assertIn(present, task)

    def test_workers_of_a_platform_share_the_system_prompt(self):
        d = self.objective_descriptor()
        systems = []
        def worker(desc, role, prompt, seconds, tokens, *, transport, deferred_accounts, system=None):
            systems.append(system)
            proxy = wt.Proxy(transport)
            proxy.call("exchange", {"request": None})
            proxy.call("exchange", {"request": {"commands": [], "completeIfText": True}})
            return 10
        calls = []
        with patch.object(self.b, "worker", side_effect=worker), \
             patch.object(self.b, "verification_system", side_effect=lambda d, p: calls.append(p) or "SYS-" + p):
            self.b.verify(d, bridge.time.monotonic() + 20)
        self.assertEqual(systems, ["SYS-android", "SYS-android"])
        self.assertEqual(calls, ["android"])  # built once per platform

    def test_system_prompt_reaches_the_cli(self):
        d = self.descriptor("verify")
        d.update(runId="verify-3", root=str(self.root))
        class Proc:
            returncode = 0
            def communicate(self, prompt, timeout):
                pass
        seen = []
        def popen(argv, **kwargs):
            seen.append(argv[argv.index("--system-prompt") + 1])
            kwargs["stdout"].write(json.dumps({"usage": {"input_tokens": 1, "output_tokens": 1}, "result": "x"}))
            return Proc()
        with patch.object(bridge.subprocess, "Popen", side_effect=popen):
            self.b.worker(d, "verify-android-1", "task", 20, 100, system="CUSTOM SYSTEM")
            self.b.worker(d, "plan", "task", 20, 100)
        self.assertEqual(seen, ["CUSTOM SYSTEM", bridge.SYSTEM])

    def test_budget_stop_leaves_its_reason_for_the_driver(self):
        d = self.objective_descriptor()
        def worker(desc, role, prompt, seconds, tokens, *, transport, deferred_accounts, system=None):
            proxy = wt.Proxy(transport)
            proxy.call("exchange", {"request": None})
            proxy.call("exchange", {"request": {"commands": [], "completeIfText": True}})
            return 100
        with patch.object(self.b, "worker", side_effect=worker), \
             patch.object(self.b, "verification_system", return_value="SYS"):
            with self.assertRaises(bridge.BudgetExceeded):
                self.b.verify(d, bridge.time.monotonic() + 20)
        request = pl.read(self.b.p.folder / "stop-request.json")
        self.assertEqual(request["ticket"], d["ticket"])
        self.assertIn("budget exhausted at context boundary", request["reason"])
        p = pl.Pipeline.__new__(pl.Pipeline)
        p.folder = self.b.p.folder
        self.assertIsNone(p.stop_request({"ticket": "other"}))
        self.assertIn("budget", p.stop_request({"ticket": d["ticket"]}))
        self.assertFalse((self.b.p.folder / "stop-request.json").exists())
        self.assertIsNone(p.stop_request({"ticket": d["ticket"]}))

    def test_default_verify_budget_is_sized_per_objective(self):
        p = pl.Pipeline.__new__(pl.Pipeline)
        p.state = {"platforms": ["android", "ios"], "budgets": {"tokens": 230000, "tokensDefault": True},
                   "steps": {"verify": {"tokensBudget": 30000, "tokensBudgetDefault": True}}}
        p.size_verify_budget({"objectives": [{}] * 7})
        self.assertEqual(p.state["steps"]["verify"]["tokensBudget"], 7 * 2 * pl.VERIFY_TOKENS_PER_OBJECTIVE)
        self.assertEqual(p.state["budgets"]["tokens"], 230000 - 30000 + 7 * 2 * pl.VERIFY_TOKENS_PER_OBJECTIVE)
        explicit = pl.Pipeline.__new__(pl.Pipeline)
        explicit.state = {"platforms": ["ios"], "budgets": {"tokens": 50000, "tokensDefault": False},
                          "steps": {"verify": {"tokensBudget": 12345, "tokensBudgetDefault": False}}}
        explicit.size_verify_budget({"objectives": [{}] * 7})
        self.assertEqual(explicit.state["steps"]["verify"]["tokensBudget"], 12345)
        self.assertEqual(explicit.state["budgets"]["tokens"], 50000)

    def test_measure_only_worker_records_but_never_stops_on_tokens(self):
        d = self.descriptor("review")
        d.update(runId="review-9", root=str(self.root))
        self.b.owner = "owner"
        state = pl.read(self.b.p.path)
        state["schemaVersion"] = 1
        state["steps"] = {"review": {"attempts": [{"descriptor": d}]}}
        pl.save(self.b.p.path, state)
        prompts = []
        class Proc:
            returncode = 0
            def communicate(self, prompt, timeout):
                prompts.append(prompt)
        def popen(argv, **kwargs):
            kwargs["stdout"].write(json.dumps({"num_turns": 3, "total_cost_usd": 0.5, "result": "{}",
                "usage": {"input_tokens": 5, "cache_creation_input_tokens": 90000,
                          "cache_read_input_tokens": 100000, "output_tokens": 7000}}))
            return Proc()
        with patch.object(bridge.subprocess, "Popen", side_effect=popen):
            self.assertEqual(self.b.worker(d, "evidence-reviewer", "task", 20, None), 5 + 90000 + 7000 + 10000)
        self.assertNotIn("Token budget", prompts[0])
        worker = pl.read(self.b.p.path)["steps"]["review"]["attempts"][0]["workers"][0]
        self.assertEqual((worker["turns"], worker["usage"]["cache_read_input_tokens"], worker["costUsd"]), (3, 100000, 0.5))

    def test_measure_only_objectives_continue_without_budget(self):
        d = self.objective_descriptor()
        d["tokensBudget"] = None
        accounts = []
        def worker(desc, role, prompt, seconds, tokens, *, transport, deferred_accounts, system=None):
            self.assertIsNone(tokens)
            proxy = wt.Proxy(transport)
            proxy.call("exchange", {"request": None})
            proxy.call("exchange", {"request": {"commands": [], "completeIfText": True}})
            deferred_accounts.append((desc, role, None, None, Path("log")))
            return None  # usage unknown must not stop a measure-only run
        with patch.object(self.b, "worker", side_effect=worker), \
             patch.object(self.b, "verification_system", return_value="SYS"), \
             patch.object(self.b, "account", side_effect=lambda *entry: accounts.append(entry)):
            self.assertIsNone(self.b.verify(d, bridge.time.monotonic() + 20))
        self.assertEqual([(a[1], a[5]["objective"]) for a in accounts],
                         [("verify-android-1", "first"), ("verify-android-2", "second")])

    def test_measure_only_pipeline_ignores_token_budgets_and_reports_usage(self):
        p = pl.Pipeline.__new__(pl.Pipeline)
        p.state = {"platforms": ["android"], "budgets": {"seconds": 9999, "tokens": 10, "enforceTokens": False,
                   "tokensDefault": True},
                   "steps": {n: {"status": "pending", "secondsBudget": 9999, "tokensBudget": 10,
                                 "tokensBudgetDefault": True, "attempts": []} for n in pl.STEPS}}
        p.state["steps"]["verify"]["attempts"] = [{"startedAt": 0, "finishedAt": 1, "tokens": 500, "workers": [
            {"role": "verify-android-1", "objective": "open-watch", "turns": 4, "tokens": 500, "costUsd": 0.1,
             "usage": {"cache_creation_input_tokens": 300, "cache_read_input_tokens": 1000, "output_tokens": 100}}]}]
        self.assertIsNone(p.budget_reason("verify"))
        p.size_verify_budget({"objectives": [{}] * 7})
        self.assertEqual(p.state["steps"]["verify"]["tokensBudget"], 10)
        table = p.usage_table(lambda v: str(v))
        for cell in ("verify-android-1", "open-watch", "<td>4</td>", "<td>300</td>", "<td>1000</td>", "$0.100"):
            self.assertIn(cell, table)
        p.state["budgets"]["enforceTokens"] = True
        self.assertEqual(p.budget_reason("verify"), "verify token budget exceeded")

    def test_resume_gives_a_time_stopped_step_a_fresh_allowance(self):
        # Seen live (stage6-accept2-1212): the Mac slept during the report step, the step ran past its
        # 600 s budget, and resume refused at once because earlier attempts were still counted.
        p = pl.Pipeline.__new__(pl.Pipeline)
        now = pl.time.time()
        p.state = {"budgets": {"seconds": 11760, "tokens": 1, "enforceTokens": False},
                   "steps": {n: {"secondsBudget": 600, "tokensBudget": 1, "attempts": []} for n in pl.STEPS}}
        p.state["steps"]["report"]["attempts"] = [{"startedAt": now - 1000, "finishedAt": now - 50}]
        self.assertEqual(p.budget_reason("report"), "report elapsed-time budget exhausted")
        p.state["resumedAt"] = now - 10
        self.assertIsNone(p.budget_reason("report"))
        self.assertGreater(p.elapsed("report"), 900)  # the report still shows the full history

    def test_review_image_is_hash_bound_and_read_only(self):
        image = self.root / "fixture.png"
        image.write_bytes(b"synthetic")
        index = self.root / "index.json"
        pl.save(index, {"items": [{"id": "r1:shot", "kind": "screenshot",
                                  "path": "fixture.png", "sha256": pl.sha(image)}]})
        t = wt.Transport({"mode": "review", "root": str(self.root), "index": str(index)})
        self.assertEqual([v["name"] for v in t.tools()], ["image"])
        self.assertEqual(t.image("r1:shot")[0]["mimeType"], "image/png")
        image.write_bytes(b"modified")
        with self.assertRaises(ValueError):
            t.image("r1:shot")
        with self.assertRaises(ValueError):
            t.exchange(None)

    def test_model_json_is_not_a_shell_command(self):
        self.assertEqual(bridge.model_object({"result": '```json\n{"x":1}\n```'}), {"x": 1})
        with self.assertRaises(pl.Invalid):
            bridge.model_object({"result": "echo hello"})


if __name__ == "__main__":
    unittest.main()
