"""Offline contract and integration tests; no simulator or external model required."""
import copy
import json
import io
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import plan
import report
import verify


class PlanFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.spec = self.root / "feature.md"
        self.spec.write_text("# Favorites\n## Solution\nSave an item and see it in Favorites.\n")
        self.candidate = {
            "schemaVersion": 2, "id": "save-item", "spec": "feature.md",
            "purpose": "Retrieve a previously saved item",
            "selectionReason": "One save and retrieval demonstrates the purpose.",
            "objectives": [
                {"id": "save", "instruction": "Save one existing item.",
                 "expectedBehavior": "The item is saved.", "sourceRef": "Solution"},
                {"id": "retrieve", "instruction": "Open Favorites and locate the same item.",
                 "expectedBehavior": "The saved item appears.", "sourceRef": "Solution",
                 "expectText": ["Example item"], "allowVisual": True}],
            "limitations": [], "requiredCapabilities": ["interactive_ui", "structured_text", "visual_assertion"]}
        self.context = b"{}"

    def save(self, candidate=None, platform="ios", context=None, replace=False):
        return plan.save(self.root, "feature.md", platform,
                         self.context if context is None else context,
                         self.candidate if candidate is None else candidate, replace)

class PlanTests(PlanFixture):
    def test_save_lookup_and_execution_validation(self):
        self.assertIsNone(plan.lookup(self.root, "feature.md", "ios", self.context))
        path, stored = self.save()
        self.assertEqual(plan.lookup(self.root, "feature.md", "ios", self.context), (path, stored))
        self.assertEqual(plan.validate(stored, self.root, execution=True, platform="ios", context=self.context), stored)
        self.assertEqual(plan.execution_blockers(stored), [])
        self.assertTrue(path.is_relative_to(self.root / ".development/verification/plans"))

    def test_spec_change_invalidates(self):
        _, stored = self.save()
        self.spec.write_text("Changed feature behavior")
        self.assertIsNone(plan.lookup(self.root, "feature.md", "ios", self.context))
        with self.assertRaisesRegex(ValueError, "specification changed"):
            plan.validate(stored, self.root, execution=True)

    def test_contract_change_invalidates(self):
        _, stored = self.save()
        with patch.object(plan, "contract_hash", return_value="a"*64):
            self.assertIsNone(plan.lookup(self.root, "feature.md", "ios", self.context))
            with self.assertRaisesRegex(ValueError, "contract changed"):
                plan.validate(stored, self.root, execution=True)

    def test_platform_and_context_binding(self):
        context = b'{"scope":"one"}'
        _, stored = self.save(context=context)
        self.assertIsNone(plan.lookup(self.root, "feature.md", "android", context))
        self.assertIsNone(plan.lookup(self.root, "feature.md", "ios", b"{}"))
        with self.assertRaisesRegex(ValueError, "target platform"):
            plan.validate(stored, self.root, execution=True, platform="android", context=context)
        with self.assertRaisesRegex(ValueError, "context changed"):
            plan.validate(stored, self.root, execution=True, context=b"{}")
        with self.assertRaisesRegex(ValueError, "requires the original"):
            plan.validate(stored, self.root, execution=True)
        plan.validate(stored, self.root, execution=True, context=context)

    def test_validate_cli_missing_vs_wrong_vs_matching_context(self):
        path, _ = self.save(context=b'{"scope":"one"}')
        wrong = self.root/"wrong.json"
        wrong.write_text("{}")
        correct = self.root/"correct.json"
        correct.write_text('{"scope":"one"}')
        empty_path, _ = self.save()
        # validate has a default root captured at definition; use explicit root in the CLI wrapper.
        original = plan.validate
        def validate_local(value, **kwargs):
            return original(value, root=self.root, **kwargs)
        for target, extra, expected, code in (
                (path, [], "pass --context PATH", 2),
                (path, ["--context",str(wrong)],"planning context changed; regenerate plan",2),
                (path, ["--context",str(correct)],'"status": "valid"',0),
                (empty_path, [], '"status": "valid"',0)):
            with self.subTest(target=target,extra=extra), patch.object(plan,"validate",side_effect=validate_local), \
                 patch.object(sys,"argv",["plan.py","validate","--plan",str(target),"--execution","--platform","ios",*extra]), \
                 patch.object(sys,"stderr",new_callable=io.StringIO) as stderr, \
                 patch.object(sys,"stdout",new_callable=io.StringIO) as stdout:
                self.assertEqual(plan.main(),code)
                self.assertIn(expected,stderr.getvalue() if code else stdout.getvalue())
                if not extra:
                    self.assertNotIn("regenerate plan",stderr.getvalue())

    def test_context_canonicalization(self):
        a, b = self.root/"a.json", self.root/"b.json"
        a.write_text('{"b": 1, "a": "x"}')
        b.write_text('{"a":"x","b":1}')
        self.assertEqual(plan.context_bytes(a), plan.context_bytes(b))

    def test_duplicate_cache_protects_existing_plan(self):
        path, original = self.save()
        candidate = dict(self.candidate, purpose="Modified purpose")
        with self.assertRaisesRegex(ValueError, "cached plan exists"):
            self.save(candidate)
        self.assertEqual(json.loads(path.read_text()), original)
        self.assertEqual(self.save(candidate, replace=True)[1]["purpose"], "Modified purpose")

    def test_reject_bad_shapes(self):
        variants = [
            [],
            dict(self.candidate, id="../bad"),
            dict(self.candidate, objectives=[]),
            dict(self.candidate, objectives=[self.candidate["objectives"][0]]*2),
            dict(self.candidate, objectives=[dict(self.candidate["objectives"][0], id="open-app")]),
            dict(self.candidate, objectives=[dict(self.candidate["objectives"][0], expectedBehavior=" ")]),
            dict(self.candidate, requiredCapabilities=["interactive_ui"]),
            dict(self.candidate, requiredCapabilities=["interactive_ui", "invented"]),
            dict(self.candidate, objectives=[dict(self.candidate["objectives"][0], command=["sh"])]),
            dict(self.candidate, limitations=[{"behavior": "x", "reason": "y", "essential": "false"}]),
        ]
        for bad in variants:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.save(bad)

    def test_reject_spec_outside_root_and_forged_provenance(self):
        for spec in ("/etc/passwd", "../outside.md"):
            with self.assertRaises(ValueError):
                plan.validate(dict(self.candidate, spec=spec), self.root)
        with self.assertRaisesRegex(ValueError, "assigned by the validator"):
            self.save(dict(self.candidate, provenance={}))

    def test_unsupported_capabilities_visible_and_not_executable(self):
        candidate = copy.deepcopy(self.candidate)
        candidate["requiredCapabilities"].append("audio_measurement")
        candidate["limitations"] = [{"behavior": "Expiration", "reason": "Audio capture unavailable", "essential": True}]
        _, stored = self.save(candidate)
        self.assertEqual(len(plan.execution_blockers(stored)), 2)
        with self.assertRaisesRegex(ValueError, "execution blocked"):
            plan.validate(stored, self.root, execution=True)
        with self.assertRaisesRegex(ValueError, "save plan"):
            plan.validate(self.candidate, self.root, execution=True)

    def test_nonessential_limitation_allowed(self):
        candidate = dict(self.candidate, limitations=[{"behavior": "Physical device", "reason": "Not requested", "essential": False}])
        _, stored = self.save(candidate)
        plan.validate(stored, self.root, execution=True)


class RunnerIntegrationTests(PlanFixture):
    def setUp(self):
        super().setUp()
        self.args = SimpleNamespace(run_id="synthetic-run", tool="missing-tool-test",
                                    simulator_result=self.root/"simulator-result.json",
                                    no_notify=True, no_open_report=True)

    def make_run(self, candidate=None):
        _, stored = self.save(candidate)
        with patch.object(verify, "ROOT", self.root):
            return verify.Run(self.args, stored, {})

    def test_generated_plan_end_to_end_mocked(self):
        candidate = copy.deepcopy(self.candidate)
        candidate["limitations"] = [{"behavior":"Out of scope permutation","reason":"Equivalent inputs excluded","essential":False}]
        run = self.make_run(candidate)
        requests = [
            {"commands":[["snapshot","-i"]]},
            {"complete":True,"observation":"Item has a saved indicator."},
            {"commands":[["snapshot","-i"]]},
            {"complete":True,"observation":"The same Example item is visible in Favorites."},
        ]
        calls = []
        def observed(platform, objective, attempt, action, deadline):
            calls.append(action)
            run.flow_spent += .1
            return 0, "Example item"
        with patch.object(run,"claim"), patch.object(run,"open_app",return_value={"id":"open-app","status":"passed","attempts":1}), \
             patch.object(run,"observe",side_effect=observed), patch.object(verify,"read_input",side_effect=requests):
            run.execute("ios", {}, {})
        self.assertEqual(run.finish(), 0)
        actual = json.loads((run.path/"verification-result.json").read_text())
        self.assertEqual(actual["status"], "passed")
        self.assertEqual(actual["plan"]["purpose"], self.candidate["purpose"])
        self.assertEqual(json.loads((run.path/"verification-plan.json").read_text()), run.scenario)
        objective = actual["platforms"]["ios"]["objectives"][-1]
        self.assertEqual(objective["assertion"]["method"], "structured_text")
        self.assertEqual(objective["sourceRef"], "Solution")
        self.assertIn(["wait","text","Example item","5000"], calls)
        html = (run.path/"report.html").read_text()
        for value in ("Selected verification scope", self.candidate["purpose"], "Equivalent inputs excluded",
                      "The same Example item", "Exact execution plan", "The saved item appears."):
            self.assertIn(value, html)

    def test_generated_completion_requires_observation_before_wait(self):
        run = self.make_run()
        objective = run.scenario["objectives"][1]
        calls = []
        def observe(platform, objective, attempt, action, deadline):
            calls.append((attempt, action))
            run.flow_spent += 1
            return 0, "Example item"
        def corrected():
            # Invalid completions must not execute assertion waits.
            yield {"commands":[["snapshot"]]}
            yield {"complete":True}
            yield {"complete":True,"observation":" "}
            self.assertEqual(calls, [(1, ["snapshot"])])
            self.assertEqual(run.flow_spent, 1)
            yield {"complete":True,"observation":"The matching item is in Favorites."}
        with patch.object(run,"observe",side_effect=observe), \
             patch.object(verify,"read_input",side_effect=corrected()):
            result = run.objective("ios", objective, verify.time.monotonic()+30)
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["attempts"], 1)
        self.assertEqual(result["protocolErrors"], 2)
        self.assertEqual(result["automationSeconds"], 2)
        self.assertEqual(calls, [(1, ["snapshot"]), (1, ["wait","text","Example item","5000"])])

    def test_generated_no_preemptive_confirmation(self):
        run = self.make_run()
        with patch.object(run,"observe",return_value=(0,"saved")) as observe, \
             patch.object(verify,"read_input",side_effect=[
                {"commands":[["press","x"]],"complete":True,"observation":"not yet observed"},
                {"commands":[["snapshot"]]},
                {"complete":True,"observation":"Saved indicator is visible."}]):
            result=run.objective("ios",run.scenario["objectives"][0],verify.time.monotonic()+30)
        self.assertEqual((result["status"], result["attempts"], result["protocolErrors"]), ("passed", 1, 1))
        self.assertEqual(observe.call_count, 1)
        self.assertEqual(observe.call_args.args[3], ["snapshot"])

    def test_format_error_does_not_steal_real_retry(self):
        run = self.make_run()
        calls = []
        def observe(platform, objective, attempt, action, deadline):
            calls.append((attempt, action))
            run.flow_spent += 1
            return (1,"UI hiccup") if attempt == 1 else (0,"Saved")
        with patch.object(run,"observe",side_effect=observe), \
             patch.object(verify,"read_input",side_effect=[
                {"commands":[["press","x"]],"complete":True},
                {"commands":[["press","x"]]},
                {"commands":[["snapshot"]]},
                {"complete":True,"observation":"Saved indicator is visible."}]):
            result=run.objective("ios",run.scenario["objectives"][0],verify.time.monotonic()+30)
        self.assertEqual((result["status"],result["attempts"],result["protocolErrors"]),("passed",2,1))
        self.assertEqual(calls,[(1,["press","x"]),(2,["snapshot"])])
        self.assertEqual(result["automationSeconds"],2)

    def test_protocol_limit_is_separate_from_ui_attempts(self):
        run = self.make_run()
        with patch.object(run,"observe") as observe, \
             patch.object(verify,"read_input",return_value={"commands":"invalid"}) as read:
            result=run.objective("ios",run.scenario["objectives"][0],verify.time.monotonic()+30)
        self.assertEqual(result["status"],"blocked")
        self.assertEqual(result["attempts"],0)
        self.assertEqual(result["protocolErrors"],verify.MAX_PROTOCOL_ERRORS)
        self.assertEqual(result["automationSeconds"],0)
        self.assertIn("operator protocol error limit",result["reason"])
        self.assertEqual(read.call_count,verify.MAX_PROTOCOL_ERRORS)
        observe.assert_not_called()

    def test_malformed_json_and_request_shapes_reprompt(self):
        run = self.make_run()
        with patch.object(run,"observe",return_value=(0,"Saved")) as observe, \
             patch.object(verify,"read_input",side_effect=[
                json.JSONDecodeError("bad JSON","{",1), [],
                {"commands":[["snapshot"]],"complete":"true"},
                {"commands":[["snapshot"]],"unexpected":1},
                {"commands":[["snapshot"]]},
                {"complete":True,"observation":"Saved indicator is visible."}]):
            result=run.objective("ios",run.scenario["objectives"][0],verify.time.monotonic()+30)
        self.assertEqual((result["status"],result["attempts"],result["protocolErrors"]),("passed",1,4))
        observe.assert_called_once()

    def test_generated_visual_confirmation(self):
        run = self.make_run()
        objective = run.scenario["objectives"][1]
        screenshot = run.path/"evidence.png"
        screenshot.write_bytes(b"sample image")
        run.evidence["fixture"] = {"path":"evidence.png","platform":"ios","objective":"retrieve",
            "attempt":1,"generation":0,"sha256":plan.digest(screenshot.read_bytes())}
        with patch.object(run,"observe",return_value=(0,"screenshot path")), \
             patch.object(verify,"read_input",side_effect=[
                {"commands":[["screenshot"]]},
                {"complete":True,"visual":{"evidenceId":"fixture","observed":["Example item"],"note":"Saved item is visible."}}]):
            result=run.objective("ios",objective,verify.time.monotonic()+30)
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["assertion"]["method"], "visual_agent")

    def test_require_visual_validation(self):
        bad = copy.deepcopy(self.candidate)
        bad["objectives"][0]["requireVisual"] = True
        with self.assertRaisesRegex(ValueError, "requireVisual requires allowVisual"):
            self.save(bad)
        bad["objectives"][0]["requireVisual"] = "yes"
        bad["objectives"][0]["allowVisual"] = True
        with self.assertRaisesRegex(ValueError, "requireVisual must be boolean"):
            self.save(bad)
        good = copy.deepcopy(self.candidate)
        good["objectives"][1]["requireVisual"] = True
        _, saved = self.save(good)
        self.assertTrue(saved["objectives"][1]["requireVisual"])

    def test_require_visual_rejects_text_only_completion_without_waits(self):
        run = self.make_run()
        objective = dict(run.scenario["objectives"][1], requireVisual=True)
        screenshot = run.path/"evidence.png"
        screenshot.write_bytes(b"sample image")
        calls = []
        def observe(platform, obj, attempt, action, deadline):
            calls.append(action)
            if action == ["screenshot"]:
                run.evidence["shot"] = {"path":"evidence.png","platform":"android","objective":"retrieve",
                    "attempt":attempt,"generation":run.mutation_generation,
                    "sha256":plan.digest(screenshot.read_bytes())}
            return 0, "Example item"
        with patch.object(run,"observe",side_effect=observe), \
             patch.object(verify,"read_input",side_effect=[
                {"commands":[["snapshot"]]},
                {"complete":True,"observation":"Example item text is present."},
                {"commands":[["screenshot"]]},
                {"complete":True,"visual":{"evidenceId":"shot","observed":["Example item"],"note":"Saved item is visible."}}]):
            result = run.objective("android", objective, verify.time.monotonic()+30)
        self.assertEqual((result["status"], result["attempts"], result["protocolErrors"]), ("passed", 1, 1))
        self.assertEqual(result["assertion"]["method"], "visual_agent")
        self.assertEqual(calls, [["snapshot"], ["screenshot"]])

    def test_tool_argument_rejection_is_protocol_error(self):
        run = self.make_run()
        responses = {"bad": (1, 'Error (INVALID_ARGS): Target "label=More options" is not a @ref'),
                     "timeout": (1, "Error (COMMAND_FAILED): wait timed out for text: X. Not dispatched."),
                     "ok": (0, "Saved")}
        calls = []
        def observe(platform, objective, attempt, action, deadline):
            calls.append((attempt, action[1]))
            run.flow_spent += .1
            return responses[action[1]]
        with patch.object(run,"observe",side_effect=observe), \
             patch.object(verify,"read_input",side_effect=[
                {"commands":[["press","ok"],["press","bad"],["press","ok"]]},
                {"commands":[["press","timeout"]]},
                {"commands":[["press","ok"]]},
                {"complete":True,"observation":"Saved indicator is visible."}]):
            result = run.objective("ios", run.scenario["objectives"][0], verify.time.monotonic()+30)
        # INVALID_ARGS keeps attempt 1 and stops the batch; a timed-out wait still costs it.
        self.assertEqual((result["status"], result["attempts"], result["protocolErrors"]), ("passed", 2, 1))
        self.assertEqual(calls, [(1,"ok"), (1,"bad"), (1,"timeout"), (2,"ok")])

    def test_timed_waits_are_supported_capabilities(self):
        candidate = copy.deepcopy(self.candidate)
        candidate["requiredCapabilities"] += ["deterministic_wait", "temporal_measurement"]
        _, stored = self.save(candidate)
        self.assertEqual(plan.execution_blockers(stored), [])

    def test_timing_actions_validate(self):
        self.assertTrue(verify.valid_action(["mark", "timer-set"]))
        self.assertTrue(verify.valid_action(["wait-until", "timer-set", "320"]))
        for bad in (["mark"], ["mark", "Timer Set"], ["mark", "a", "b"],
                    ["wait-until", "timer-set"], ["wait-until", "timer-set", "-5"],
                    ["wait-until", "timer-set", "601"], ["wait-until", "timer-set", "3.5"]):
            self.assertFalse(verify.valid_action(bad), bad)

    def timed_run(self):
        run = self.make_run()
        clock = {"now": 1000.0}
        def sleep(seconds):
            clock["now"] += seconds
        def observe(platform, objective, attempt, action, deadline):
            clock["now"] += 1
            return 0, "Saved"
        return run, clock, sleep, observe

    def test_wait_until_sleeps_to_target_outside_automation_budget(self):
        run, clock, sleep, observe = self.timed_run()
        objective = run.scenario["objectives"][0]
        with patch.object(verify.time, "monotonic", side_effect=lambda: clock["now"]), \
             patch.object(verify.time, "sleep", side_effect=sleep) as slept, \
             patch.object(run, "observe", side_effect=observe), \
             patch.object(verify, "read_input", side_effect=[
                {"commands": [["snapshot"], ["mark", "timer-set"], ["wait-until", "timer-set", "320"], ["snapshot"]]},
                {"complete": True, "observation": "Saved after the wait."}]):
            result = run.objective("ios", objective, clock["now"] + 600)
        self.assertEqual(result["status"], "passed")
        slept.assert_called_once_with(320.0)
        self.assertEqual(run.hold_spent, 320.0)
        self.assertEqual(run.flow_spent, 0)  # observe mock does not charge; holds never do
        self.assertEqual(result["timing"], {"timer-set": 321.0})
        holds = [json.loads(l) for l in run.events.read_text().splitlines() if '"hold"' in l]
        self.assertEqual((holds[0]["waitedSeconds"], holds[0]["latenessSeconds"]), (320.0, 0.0))
        self.assertEqual(holds[0]["sinceMarks"], {"timer-set": 320.0})

    def test_late_wait_until_returns_immediately_and_records_lateness(self):
        run, clock, sleep, observe = self.timed_run()
        run.marks["timer-set"] = clock["now"] - 400
        with patch.object(verify.time, "monotonic", side_effect=lambda: clock["now"]), \
             patch.object(verify.time, "sleep", side_effect=sleep) as slept:
            rc, output = run.timing_action("ios", "x", 1, ["wait-until", "timer-set", "320"])
        self.assertEqual((rc, output), (0, ""))
        slept.assert_not_called()
        hold = [json.loads(l) for l in run.events.read_text().splitlines() if '"hold"' in l][0]
        self.assertEqual(hold["latenessSeconds"], 80.0)

    def test_timing_mistakes_are_protocol_errors(self):
        run, clock, sleep, observe = self.timed_run()
        objective = run.scenario["objectives"][0]
        run.marks["existing"] = clock["now"]
        with patch.object(verify.time, "monotonic", side_effect=lambda: clock["now"]), \
             patch.object(verify.time, "sleep", side_effect=sleep) as slept, \
             patch.object(run, "observe", side_effect=observe) as device, \
             patch.object(verify, "read_input", side_effect=[
                {"commands": [["wait-until", "missing", "10"]]},
                {"commands": [["mark", "existing"]]},
                {"commands": [["mark", "long"], ["wait-until", "long", "500"]]},
                {"commands": [["snapshot"]]},
                {"complete": True, "observation": "Saved."}]):
            result = run.objective("ios", objective, clock["now"] + 600)
        self.assertEqual((result["status"], result["attempts"], result["protocolErrors"]), ("passed", 1, 3))
        slept.assert_not_called()
        self.assertEqual(device.call_count, 1)
        self.assertNotIn("long", run.marks)

    def test_hold_extends_wall_ceiling(self):
        run, clock, sleep, observe = self.timed_run()
        objective = run.scenario["objectives"][0]
        wall = clock["now"] + 100  # less than the hold: would expire without the extension
        with patch.object(verify.time, "monotonic", side_effect=lambda: clock["now"]), \
             patch.object(verify.time, "sleep", side_effect=sleep), \
             patch.object(run, "observe", side_effect=observe), \
             patch.object(verify, "read_input", side_effect=[
                {"commands": [["mark", "t"], ["wait-until", "t", "300"], ["snapshot"]]},
                {"complete": True, "observation": "Still fine after the wait."}]):
            result = run.objective("ios", objective, wall)
        self.assertEqual(result["status"], "passed")

    def test_wait_invalidates_earlier_screenshots(self):
        run, clock, sleep, observe = self.timed_run()
        run.marks["t"] = clock["now"]
        before = run.mutation_generation
        with patch.object(verify.time, "monotonic", side_effect=lambda: clock["now"]), \
             patch.object(verify.time, "sleep", side_effect=sleep):
            run.timing_action("ios", "x", 1, ["wait-until", "t", "5"])
        self.assertEqual(run.mutation_generation, before + 1)

    def test_timing_in_result_and_report(self):
        run, clock, sleep, observe = self.timed_run()
        with patch.object(verify.time, "monotonic", side_effect=lambda: clock["now"]), \
             patch.object(verify.time, "sleep", side_effect=sleep), \
             patch.object(run, "claim"), \
             patch.object(run, "open_app", return_value={"id": "open-app", "status": "passed", "attempts": 1}), \
             patch.object(run, "observe", side_effect=observe), \
             patch.object(verify, "read_input", side_effect=[
                {"commands": [["snapshot"], ["mark", "timer-set"]]},
                {"complete": True, "observation": "Saved indicator visible."},
                {"commands": [["wait-until", "timer-set", "60"], ["snapshot"]]},
                {"complete": True, "observation": "Item in Favorites after the wait."}]):
            run.execute("ios", {}, {})
        self.assertEqual(run.finish(), 0)
        actual = json.loads((run.path / "verification-result.json").read_text())
        platform = actual["platforms"]["ios"]
        self.assertEqual((platform["holdSeconds"], platform["marks"]), (60.0, ["timer-set"]))
        # mark, 60 s hold, snapshot (+1 s), then the objective's text assertion wait (+1 s)
        self.assertEqual(platform["objectives"][-1]["timing"], {"timer-set": 62.0})
        html = (run.path / "report.html").read_text()
        self.assertIn("Timing: timer-set +62.0 s", html)
        self.assertIn("Deliberate waits: 60.0 s", html)
        self.assertIsNone(run.marks)  # cleanup events after the platform carry no stale timing

    def test_main_accepts_context_bound_plan(self):
        context_path = self.root/"context.json"
        context_path.write_text('{"fixture":"Example item"}')
        path, stored = self.save(context=plan.context_bytes(context_path))
        simulator = self.root/"simulator-result.json"
        simulator.write_text(json.dumps({"kind":"simulator-result","schemaVersion":1,
            "projectRoot":str(self.root),"platforms":{"ios":{"status":"passed"}}}))
        def fake_execute(run, platform, item, registry):
            run.result["platforms"][platform] = {"status":"passed","objectives":[]}
        argv = ["verify.py","--scenario",str(path),"--plan-context",str(context_path),
                "--simulator-result",str(simulator),"--platform","ios",
                "--run-id","main-integration","--no-notify","--no-open-report"]
        with patch.object(verify,"ROOT",self.root), patch.object(verify,"query",return_value={"sessions":[]}), \
             patch.object(verify.Run,"execute",autospec=True,side_effect=fake_execute) as execute, \
             patch.object(verify.signal,"signal"), patch.object(sys,"argv",argv):
            self.assertEqual(verify.main(),0)
        execute.assert_called_once()
        folder = self.root/".development/runs/main-integration"
        self.assertEqual(json.loads((folder/"verification-plan.json").read_text()),stored)
        self.assertTrue((folder/"report.html").is_file())

    def test_main_rejects_missing_or_wrong_context_before_device_work(self):
        path, _ = self.save(context=b'{"scope":"one"}')
        wrong = self.root/"wrong.json"
        wrong.write_text("{}")
        for extra, expected in (([], "pass --plan-context PATH"),
                                (["--plan-context",str(wrong)],"planning context changed; regenerate plan")):
            with self.subTest(extra=extra), patch.object(verify,"ROOT",self.root), \
                 patch.object(verify,"Run") as runner, patch.object(verify,"query") as query, \
                 patch.object(sys,"argv",["verify.py","--scenario",str(path),"--simulator-result","nonexistent.json","--platform","ios",*extra]), \
                 patch.object(sys,"stderr",new_callable=io.StringIO) as stderr:
                with self.assertRaises(SystemExit) as exc:
                    verify.main()
                self.assertEqual(exc.exception.code,2)
                self.assertIn(expected,stderr.getvalue())
                if not extra:
                    self.assertNotIn("regenerate plan",stderr.getvalue())
                runner.assert_not_called()
                query.assert_not_called()

    def test_unsupported_plan_refused_before_device_work(self):
        candidate=copy.deepcopy(self.candidate)
        candidate["requiredCapabilities"].append("audio_measurement")
        path, _=self.save(candidate)
        with patch.object(verify,"ROOT",self.root), patch.object(verify,"Run") as runner, \
             patch.object(verify,"query") as query, \
             patch.object(sys,"argv",["verify.py","--scenario",str(path),"--simulator-result","nonexistent.json","--platform","ios"]), \
             patch.object(sys,"stderr"):
            with self.assertRaises(SystemExit) as exc:
                verify.main()
        self.assertEqual(exc.exception.code,2)
        runner.assert_not_called()
        query.assert_not_called()


if __name__ == "__main__":
    unittest.main()
