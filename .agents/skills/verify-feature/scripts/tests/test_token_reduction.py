"""Operator token reduction: compact observations and single-turn text completion. Offline only."""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from types import SimpleNamespace
import test_plans
import verify


class RunnerFixture(test_plans.PlanFixture):
    # Only the fixture is reused, so test_plans' own tests are not collected again here.
    def setUp(self):
        super().setUp()
        self.args = SimpleNamespace(run_id="synthetic-run", tool="missing-tool-test",
                                    simulator_result=self.root / "simulator-result.json",
                                    no_notify=True, no_open_report=True)

    def make_run(self, candidate=None):
        _, stored = self.save(candidate)
        with patch.object(verify, "ROOT", self.root):
            return verify.Run(self.args, stored, {})


SNAPSHOT = "\n".join(f'@e{i} [button] "Item {i}"' for i in range(1, 11))


class CompactObservationTests(unittest.TestCase):
    def test_first_snapshot_is_shown_in_full(self):
        self.assertEqual(verify.compact_observation(None, "snapshot", SNAPSHOT), SNAPSHOT)

    def test_small_change_shows_only_changed_lines(self):
        before = SNAPSHOT.splitlines()
        after = SNAPSHOT.replace('@e3 [button] "Item 3"', '@e3 [button] "Item 3 selected"')
        text = verify.compact_observation(before, "snapshot", after)
        self.assertIn("9 unchanged lines omitted", text)
        self.assertIn('+ @e3 [button] "Item 3 selected"', text)
        self.assertIn('- @e3 [button] "Item 3"', text)
        self.assertNotIn("Item 7", text)

    def test_identical_snapshot(self):
        text = verify.compact_observation(SNAPSHOT.splitlines(), "snapshot", SNAPSHOT)
        self.assertEqual(text, "[snapshot: identical to the previous snapshot (10 lines)]")

    def test_renumbered_refs_fall_back_to_full_snapshot(self):
        renumbered = "\n".join(f'@e{i + 20} [button] "Item {i}"' for i in range(1, 11))
        self.assertEqual(verify.compact_observation(SNAPSHOT.splitlines(), "snapshot", renumbered), renumbered)

    def test_long_output_is_capped_with_a_pointer(self):
        text = verify.compact_observation(None, "press", "x" * 4000)
        self.assertTrue(text.startswith("x" * verify.COMPACT_OTHER_CHARS))
        self.assertIn("2500 more characters omitted here; the full text is in events.jsonl", text)


class CompactOutputRunnerTests(RunnerFixture):
    def test_events_keep_full_text_while_operator_sees_changes(self):
        self.args.compact_output = True
        run = self.make_run()
        run.claimed = {"ios": {"udid": "U"}}
        after = SNAPSHOT.replace('"Item 3"', '"Item 3 selected"')
        outputs = iter([(0, SNAPSHOT), (0, after)])
        printed = []
        with patch.object(verify, "command", side_effect=lambda *a, **k: next(outputs)), \
             patch("builtins.print", side_effect=lambda *a, **k: printed.append(a[0])):
            run.observe("ios", "save", 1, ["snapshot", "-i"], verify.time.monotonic() + 30)
            run.observe("ios", "save", 1, ["snapshot", "-i"], verify.time.monotonic() + 30)
        events = [json.loads(line) for line in run.events.read_text().splitlines()]
        self.assertEqual([e["observation"] for e in events if e["status"] == "observation"], [SNAPSHOT, after])
        self.assertIn(SNAPSHOT, printed)
        self.assertTrue(any("9 unchanged lines omitted" in p for p in printed))
        self.assertFalse(any(p == after for p in printed))

    def test_without_flag_operator_sees_full_text(self):
        run = self.make_run()
        run.claimed = {"ios": {"udid": "U"}}
        printed = []
        with patch.object(verify, "command", return_value=(0, SNAPSHOT)), \
             patch("builtins.print", side_effect=lambda *a, **k: printed.append(a[0])):
            run.observe("ios", "save", 1, ["snapshot"], verify.time.monotonic() + 30)
            run.observe("ios", "save", 1, ["snapshot"], verify.time.monotonic() + 30)
        self.assertEqual(printed.count(SNAPSHOT), 2)


class SingleTurnCompletionTests(RunnerFixture):
    def test_actions_and_text_assertion_in_one_request(self):
        run = self.make_run()
        calls = []
        def observe(platform, objective, attempt, action, deadline):
            calls.append(action)
            run.flow_spent += .1
            return 0, "Example item"
        with patch.object(run, "observe", side_effect=observe), \
             patch.object(verify, "read_input", side_effect=[
                {"commands": [["press", "label=\"Favorites\""]], "completeIfText": True}]) as read:
            result = run.objective("ios", run.scenario["objectives"][1], verify.time.monotonic() + 30)
        self.assertEqual((result["status"], result["attempts"]), ("passed", 1))
        self.assertEqual(read.call_count, 1)
        self.assertEqual(result["assertion"]["method"], "structured_text")
        self.assertTrue(result["assertion"]["singleTurn"])
        self.assertEqual(result["assertion"]["observed"], ["Example item"])
        self.assertEqual(calls, [["press", "label=\"Favorites\""], ["wait", "text", "Example item", "5000"]])

    def test_missing_text_keeps_the_same_attempt(self):
        run = self.make_run()
        waits = iter([(1, "wait timed out"), (0, "Example item")])
        calls = []
        def observe(platform, objective, attempt, action, deadline):
            calls.append((attempt, action[0]))
            run.flow_spent += .1
            return next(waits) if action[0] == "wait" else (0, "Favorites screen")
        with patch.object(run, "observe", side_effect=observe), \
             patch.object(verify, "read_input", side_effect=[
                {"commands": [["press", "x"]], "completeIfText": True},
                {"commands": [["snapshot"]]},
                {"complete": True, "observation": "Example item is listed in Favorites."}]):
            result = run.objective("ios", run.scenario["objectives"][1], verify.time.monotonic() + 30)
        self.assertEqual((result["status"], result["attempts"], result["protocolErrors"]), ("passed", 1, 0))
        self.assertNotIn("singleTurn", result["assertion"])
        self.assertEqual(calls, [(1, "press"), (1, "wait"), (1, "snapshot"), (1, "wait")])
        pending = [json.loads(l) for l in run.events.read_text().splitlines()]
        self.assertTrue(any(e["status"] == "text_pending" for e in pending))

    def test_invalid_single_turn_requests_are_protocol_errors(self):
        run = self.make_run()
        visual = dict(run.scenario["objectives"][1], requireVisual=True)
        cases = [
            (run.scenario["objectives"][0], {"commands": [["press", "x"]], "completeIfText": True}),  # no expectText
            (visual, {"commands": [["press", "x"]], "completeIfText": True}),
            (run.scenario["objectives"][1], {"completeIfText": True, "complete": True}),
            (run.scenario["objectives"][1], {"completeIfText": True, "observation": "guess"}),
            (run.scenario["objectives"][1], {"completeIfText": "yes"}),
        ]
        for objective, request in cases:
            with self.subTest(request=request), self.assertRaises(ValueError):
                verify.validate_request(request, objective, True, verify.MAX_ACTIONS, False)

    def test_single_turn_counts_waits_as_actions(self):
        objective = copy.deepcopy(self.candidate["objectives"][1])
        many = [["press", "x"]] * verify.MAX_ACTIONS
        with self.assertRaisesRegex(ValueError, "excessive"):
            verify.validate_request({"commands": many, "completeIfText": True}, objective, True,
                                    verify.MAX_ACTIONS, False)


class SequentialWaitTests(RunnerFixture):
    def test_two_waits_in_one_batch_count_their_total_not_their_sum(self):
        # Seen live (sleep-syscache-1212): +270 then +320 from a mark set 27 s earlier needs 293 s,
        # which fits 420 s; the old check charged 243 + 293 and rejected it.
        run = self.make_run()
        clock = [1000.0]
        run.marks = {"timer-set": clock[0] - 27}
        with patch.object(verify.time, "monotonic", lambda: clock[0]):
            run.check_timing([["wait-until", "timer-set", "270"], ["snapshot"], ["wait-until", "timer-set", "320"]])
            run.hold_spent = 150  # 270 s left: the first wait (243 s) fits, the second (50 s more) does not
            with self.assertRaisesRegex(ValueError, "needs 50s but only 27s"):
                run.check_timing([["wait-until", "timer-set", "270"], ["wait-until", "timer-set", "320"]])

    def test_mark_in_the_same_batch_anchors_later_waits(self):
        run = self.make_run()
        with patch.object(verify.time, "monotonic", lambda: 500.0):
            run.check_timing([["mark", "start"], ["wait-until", "start", "400"]])
            with self.assertRaisesRegex(ValueError, "needs 430s"):
                run.check_timing([["mark", "late"], ["wait-until", "late", "430"]])


class ActionCapTests(RunnerFixture):
    def test_timing_commands_do_not_use_device_actions(self):
        objective = self.candidate["objectives"][0]
        device = [["snapshot"]] * verify.MAX_ACTIONS
        timing = [["mark", "t"], ["wait-until", "t", "1"]]
        self.assertEqual(verify.validate_request({"commands": device + timing}, objective, False,
                                                 verify.MAX_ACTIONS, False), device + timing)
        with self.assertRaisesRegex(ValueError, "10 device actions remain"):
            verify.validate_request({"commands": device + [["snapshot"]]}, objective, False, verify.MAX_ACTIONS, False)
        with self.assertRaisesRegex(ValueError, "1 timing commands remain"):
            verify.validate_request({"commands": timing}, objective, False, verify.MAX_ACTIONS, False, 1)

    def test_expiry_sampling_fits_after_waits(self):
        # Seen live (sleep-chatgpt-1212): close, screenshot, 3 waits, tap, 3 snapshots, screenshot used
        # the old 10-action cap, so the final reveal tap and snapshot were refused.
        run = self.make_run()
        run.marks = {"timer-set": verify.time.monotonic()}
        calls = []
        def observe(platform, objective, attempt, action, deadline):
            calls.append(action[0])
            run.flow_spent += .1
            return 0, "Play button visible"
        requests = [
            {"commands": [["press", "label=\"Close\""], ["screenshot"]]},
            {"commands": [["wait-until", "timer-set", "0"], ["press", "x"], ["snapshot"]]},
            {"commands": [["wait-until", "timer-set", "0"], ["snapshot"], ["wait-until", "timer-set", "0"],
                          ["snapshot"], ["screenshot"]]},
            {"commands": [["press", "x"], ["snapshot"]]},
            {"complete": True, "observation": "After expiry the controls show Play: playback is paused."},
        ]
        with patch.object(run, "observe", side_effect=observe), \
             patch.object(verify, "read_input", side_effect=requests):
            result = run.objective("ios", run.scenario["objectives"][0], verify.time.monotonic() + 30)
        self.assertEqual((result["status"], result["protocolErrors"]), ("passed", 0))
        self.assertEqual(len(calls), 9)  # device commands only; the three waits are runner-side


class VisualAssertionMessageTests(RunnerFixture):
    def test_mismatch_names_the_exact_observed_list(self):
        # Seen live (stage6-accept-1212): five rejections with no hint ended the iOS flow.
        objective = dict(self.candidate["objectives"][1], expectText=["5 min left"], requireVisual=True)
        request = {"complete": True, "visual": {"evidenceId": "e1", "observed": ["Sleep timer", "5 min left"],
                                                 "note": "Row shows the countdown."}}
        with self.assertRaises(ValueError) as caught:
            verify.validate_request(request, objective, True, verify.MAX_ACTIONS, True)
        self.assertIn('"observed" must be exactly ["5 min left"]', str(caught.exception))
        self.assertIn("explicitly confirm every expected state", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
