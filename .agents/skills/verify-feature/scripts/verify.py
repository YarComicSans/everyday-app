#!/usr/bin/env python3
"""Bounded, read-only-to-source functional verification via Agent Device."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid

from report import render, open_report
from plan import validate as validate_plan, context_bytes

ROOT = Path(__file__).resolve().parents[4]
RUNNER = ROOT / ".agents/skills/prepare-simulator/scripts/simulator_runner.py"
ALLOWED = {"snapshot", "press", "click", "fill", "type", "scroll", "back", "wait", "get", "is", "screenshot"}
MAX_ACTIONS = 10  # device commands per objective
MAX_TIMING_ACTIONS = 10  # mark / wait-until per objective; waiting itself is bounded by the hold budget
MAX_PROTOCOL_ERRORS = 5  # per objective; malformed input does not consume UI attempts
COMMAND_SECONDS = 25
OBJECTIVE_SECONDS = 75  # cumulative automation time, excluding operator input
OPERATOR_SECONDS = 90  # maximum idle time for any one response
FLOW_SECONDS = 420  # cumulative automation time per platform
FLOW_WALL_SECONDS = 600  # hard safety ceiling, including operator time
HOLD_SECONDS = 420  # per platform: deliberate real-time waits, separate from automation time
MAX_WAIT_OFFSET = 600  # seconds after a mark that wait-until may target
TIMING = {"mark", "wait-until"}  # runner-handled pseudo-commands, never sent to the tool
MARK_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
# --compact-output: what the operator sees per observation. events.jsonl keeps the full text.
COMPACT_SNAPSHOT_CHARS = 3000
COMPACT_OTHER_CHARS = 1500
COMPACT_DIFF_RATIO = 0.6  # print only changed lines when at most this share of lines changed


def compact_observation(previous, command_name, output):
    """Operator-facing excerpt: snapshot changes against the previous snapshot, then a cap.

    Lines are compared exactly, element refs included: an unchanged line keeps a valid ref,
    and renumbered refs make every line differ, which falls back to the full snapshot.
    """
    text = output
    if command_name == "snapshot" and previous:
        current = output.splitlines()
        before, after = set(previous), set(current)
        added = [line for line in current if line not in before]
        removed = [line for line in previous if line not in after]
        if current and len(added) + len(removed) <= COMPACT_DIFF_RATIO * len(current):
            unchanged = len(current) - len(added)
            text = (f"[snapshot: changes since the previous snapshot; {unchanged} unchanged lines omitted, "
                    "their refs are still valid]\n" + "\n".join(["+ " + line for line in added]
                                                                + ["- " + line for line in removed]))
            if not added and not removed:
                text = f"[snapshot: identical to the previous snapshot ({unchanged} lines)]"
    limit = COMPACT_SNAPSHOT_CHARS if command_name == "snapshot" else COMPACT_OTHER_CHARS
    if len(text) > limit:
        text = text[:limit] + f"\n[{len(text) - limit} more characters omitted here; the full text is in events.jsonl]"
    return text


class Stop(Exception):
    pass


def interrupt(_signum, _frame):
    raise Stop("interrupted")


def command(argv, timeout=COMMAND_SECONDS, env=None):
    """No shell, bounded process group; detached descendants cannot hold pipes."""
    with tempfile.TemporaryFile() as out:
        proc = subprocess.Popen(argv, stdout=out, stderr=subprocess.STDOUT,
                                start_new_session=True, cwd=ROOT, env=env)
        try:
            proc.wait(timeout=max(0.1, timeout))
        except (subprocess.TimeoutExpired, Stop):
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=2)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()
            raise
        out.seek(0)
        data = out.read(256 * 1024).decode("utf-8", errors="replace")
        return proc.returncode, data


def query(argv, timeout=COMMAND_SECONDS):
    rc, output = command(argv, timeout)
    if rc:
        raise RuntimeError(output[-1000:] or f"exit {rc}: {argv[0]}")
    return json.loads(output)


def stage2(*args):
    return [sys.executable, str(RUNNER), *args]


def read_input(seconds):
    with selectors.DefaultSelector() as selector:
        selector.register(sys.stdin, selectors.EVENT_READ)
        if not selector.select(max(0, seconds)):
            raise TimeoutError("operator response deadline")
        line = sys.stdin.readline()
    if not line:
        raise Stop("operator disconnected")
    return json.loads(line)


def valid_action(action):
    if not isinstance(action, list) or not action or not all(isinstance(x, str) for x in action):
        return False
    if action[0] == "mark":
        return len(action) == 2 and bool(MARK_NAME.fullmatch(action[1]))
    if action[0] == "wait-until":
        return (len(action) == 3 and bool(MARK_NAME.fullmatch(action[1]))
                and action[2].isdigit() and 0 <= int(action[2]) <= MAX_WAIT_OFFSET)
    if action[0] not in ALLOWED or len(action) > 12:
        return False
    # All targeting and state directory options belong to the supervisor.
    forbidden = {"--session", "--platform", "--serial", "--udid", "--device",
                 "--target", "--state-dir", "--daemon-base-url", "--config", "--shutdown"}
    if any(x.split("=", 1)[0] in forbidden for x in action[1:]):
        return False
    # Screenshot paths are always generated by the supervisor.
    return action[0] != "screenshot" or action == ["screenshot"]


def observed_mismatch(expected):
    """Say exactly what a visual assertion's observed list must be; vague errors cost the operator retries."""
    return ("visual assertion must explicitly confirm every expected state: \"observed\" must be exactly "
            + json.dumps(expected, ensure_ascii=False)
            + " (this objective's expectText, same order, nothing added); describe anything else in \"note\"")


def device_actions(commands):
    """Commands that touch the device; mark and wait-until are runner-side timing."""
    return sum(1 for action in commands if action[0] not in TIMING)


def validate_request(request, objective, generated, remaining_actions, observed,
                     remaining_timing=MAX_TIMING_ACTIONS):
    """Reject protocol mistakes before any device command or assertion wait."""
    if not isinstance(request, dict):
        raise ValueError("request must be a JSON object")
    if request.keys() - {"commands", "complete", "completeIfText", "stop", "visual", "observation"}:
        raise ValueError("unknown request fields")
    for flag in ("stop", "complete", "completeIfText"):
        if flag in request and type(request[flag]) is not bool:
            raise ValueError(f"{flag} must be a boolean")
    commands = request.get("commands", [])
    if not isinstance(commands, list) or not all(valid_action(action) for action in commands):
        raise ValueError("invalid or excessive commands")
    if device_actions(commands) > remaining_actions:
        raise ValueError(f"invalid or excessive commands: {remaining_actions} device actions remain for this objective")
    if len(commands) - device_actions(commands) > remaining_timing:
        raise ValueError(f"invalid or excessive commands: {remaining_timing} timing commands remain for this objective")
    complete = request.get("complete", False)
    if request.get("stop"):
        if commands or complete or request.get("completeIfText") or "visual" in request or "observation" in request:
            raise ValueError("stop must be a standalone request")
        return commands
    if request.get("completeIfText"):
        # Single-turn completion: the runner's own text waits are the assertion.
        expected = objective.get("expectText") or []
        if complete or "visual" in request or "observation" in request:
            raise ValueError("completeIfText replaces complete, visual and observation")
        if not expected:
            raise ValueError("completeIfText requires an objective with expectText")
        if objective.get("requireVisual"):
            raise ValueError("objective requires a screenshot-backed visual assertion")
        if device_actions(commands) + len(expected) > remaining_actions:
            raise ValueError(f"invalid or excessive commands: {remaining_actions} device actions remain for this objective")
        return commands
    if generated and complete and commands:
        raise ValueError("inspect generated-plan observations before submitting completion")
    if not commands and not complete:
        raise ValueError("empty request")
    if ("visual" in request or "observation" in request) and not complete:
        raise ValueError("assertion fields require completion")
    if complete and not observed and not commands:
        raise ValueError("no successful observation in this attempt")
    if complete and objective.get("requireVisual") and "visual" not in request:
        raise ValueError("objective requires a screenshot-backed visual assertion; request [\"screenshot\"], inspect it, then submit visual")
    if "visual" in request:
        if commands:
            raise ValueError("inspect screenshot before submitting visual completion")
        visual = request["visual"]
        if not objective.get("allowVisual", False):
            raise ValueError("visual assertions not enabled for this objective")
        if not isinstance(visual, dict) or set(visual) != {"evidenceId", "observed", "note"}:
            raise ValueError("visual assertion requires evidenceId, observed and note")
        if not isinstance(visual["evidenceId"], str) or not visual["evidenceId"].strip():
            raise ValueError("visual assertion requires an evidence ID")
        if visual["observed"] != objective.get("expectText", []):
            raise ValueError(observed_mismatch(objective.get("expectText", [])))
        note = visual["note"]
        if not isinstance(note, str) or not note.strip() or len(note) > 500:
            raise ValueError("visual assertion needs a concise observation")
        if "observation" in request:
            raise ValueError("use either visual assertion or observation note")
    elif generated and complete:
        note = request.get("observation")
        if not isinstance(note, str) or not note.strip() or len(note) > 500:
            raise ValueError("generated plan completion requires an actual observation note")
    return commands


def rejected_before_dispatch(rc, output):
    """The tool refused the arguments themselves; nothing reached the device.

    Keyed on the tool's INVALID_ARGS code, not on "Not dispatched" wording, which
    also accompanies genuine device-side failures such as a timed-out wait.
    """
    return rc != 0 and "Error (INVALID_ARGS)" in output


def remaining(deadline, cap=COMMAND_SECONDS):
    seconds = min(deadline - time.monotonic(), cap)
    if seconds <= 0:
        raise TimeoutError("execution deadline")
    return seconds


class Run:
    marks = None  # name -> monotonic time for the current platform; set per platform
    hold_spent = 0.0

    def __init__(self, args, scenario, source):
        self.args, self.scenario, self.source = args, scenario, source
        self.path = ROOT / ".development/runs" / args.run_id
        self.path.mkdir(parents=True, exist_ok=False)
        self.env = dict(os.environ, AGENT_DEVICE_HOME=str(self.path / "agent-device"))
        self.tool = shutil.which(args.tool)
        self.result = {"schemaVersion": 1, "scenario": scenario["id"],
                       "simulatorResult": str(args.simulator_result.resolve()),
                       "platforms": {}, "cleanup": {}, "notification": "not_attempted"}
        if scenario.get("schemaVersion") == 2:
            (self.path / "verification-plan.json").write_text(json.dumps(scenario, indent=2, ensure_ascii=False) + "\n")
            self.result["plan"] = {"path": "verification-plan.json", "purpose": scenario["purpose"],
                                   "selectionReason": scenario["selectionReason"],
                                   "spec": scenario["spec"], "limitations": scenario["limitations"],
                                   "provenance": scenario["provenance"]}
        self.claimed = {}
        self.opened = set()
        self.tool_started = False
        self.events = self.path / "events.jsonl"
        self.flow_spent = 0.0
        self.evidence = {}
        self.mutation_generation = 0
        self.marks = {}
        self.hold_spent = 0.0
        self.last_snapshot = {}  # platform -> lines of the latest successful snapshot

    def since_marks(self, now=None):
        now = time.monotonic() if now is None else now
        return {name: round(now - at, 1) for name, at in (self.marks or {}).items()}

    def check_timing(self, commands):
        """Reject timing mistakes before anything runs: they are protocol errors."""
        names = set(self.marks or {})
        hold = HOLD_SECONDS - self.hold_spent
        # Waits in one batch run one after another: measure each from the end of the previous one.
        clock = time.monotonic()
        anchors = dict(self.marks or {})
        for action in commands:
            if action[0] == "mark":
                if action[1] in names:
                    raise ValueError(f"mark {action[1]!r} already exists on this platform")
                names.add(action[1])
                anchors[action[1]] = clock
            elif action[0] == "wait-until":
                if action[1] not in names:
                    raise ValueError(f"wait-until references unknown mark {action[1]!r}")
                target = anchors[action[1]] + int(action[2])
                needed = max(0.0, target - clock)
                if needed > hold:
                    raise ValueError(f"wait-until needs {needed:.0f}s but only {hold:.0f}s of hold budget remain")
                hold -= needed
                clock = max(clock, target)

    def timing_action(self, platform, objective, attempt, action):
        """Execute mark or wait-until. Returns (0, "") because neither is an observation."""
        if action[0] == "mark":
            if self.marks is None:
                self.marks = {}
            self.marks[action[1]] = time.monotonic()
            self.event("mark", f"{platform}: {objective}: mark {action[1]}", platform=platform,
                       objective=objective, attempt=attempt, mark=action[1])
            return 0, ""
        name, offset = action[1], int(action[2])
        target = self.marks[name] + offset
        started = time.monotonic()
        delay = target - started
        if delay > HOLD_SECONDS - self.hold_spent:
            raise TimeoutError("hold budget exhausted")
        if delay > 0:
            time.sleep(delay)  # SIGINT/SIGTERM raise Stop through the signal handler
        waited = time.monotonic() - started
        self.hold_spent += waited
        self.mutation_generation += 1  # time passed: earlier screenshots no longer show current state
        lateness = round(max(0.0, -delay), 1)
        self.event("hold", f"{platform}: {objective}: wait-until {name} +{offset}s "
                   + (f"(waited {waited:.1f}s)" if delay > 0 else f"(already {lateness}s late)"),
                   platform=platform, objective=objective, attempt=attempt, mark=name,
                   offset=offset, waitedSeconds=round(waited, 1), latenessSeconds=lateness)
        return 0, ""

    def event(self, status, message, **fields):
        entry = {"time": time.time(), "status": status, "message": message, **fields}
        marks = self.since_marks() if getattr(self, "marks", None) else {}
        if marks:
            entry["sinceMarks"] = marks
            message += " (" + ", ".join(f"{k} {v:+.1f}s" for k, v in marks.items()) + ")"
        with self.events.open("a") as f:
            f.write(json.dumps(entry) + "\n")
        print(f"[{status.upper()}] {message}", flush=True)

    def observe(self, platform, objective, attempt, action, deadline):
        if action == ["screenshot"]:
            return self.capture(platform, objective, attempt, deadline)
        self.tool_started = True
        self.mutation_generation += 1
        started = time.monotonic()
        try:
            rc, output = command([self.tool, *action, *self.scope(platform)],
                                 remaining(deadline), self.env)
        finally:
            self.flow_spent += time.monotonic() - started
        # Keep only bounded observations, not full execution traces.
        observation = output[:6000]
        self.event("observation", f"{platform}: {objective}: {action[0]} (exit {rc})",
                   platform=platform, objective=objective, attempt=attempt,
                   command=action[0], exitCode=rc, observation=observation)
        if observation:
            shown = observation
            if getattr(self.args, "compact_output", False):
                previous = self.last_snapshot.get(platform) if action[0] == "snapshot" and rc == 0 else None
                shown = compact_observation(previous, action[0], observation)
            print(shown, flush=True)
        if action[0] == "snapshot" and rc == 0 and observation:
            self.last_snapshot[platform] = observation.splitlines()
        return rc, observation

    def capture(self, platform, objective, attempt, deadline):
        """Capture only the exact reserved virtual device, with a run-owned filename."""
        item = self.claimed[platform]
        folder = self.path / "evidence"
        folder.mkdir(exist_ok=True)
        ident = uuid.uuid4().hex[:12]
        path = folder / f"{platform}-{objective}-{ident}.png"
        started = time.monotonic()
        try:
            if platform == "ios":
                rc, output = command(["xcrun", "simctl", "io", item["udid"],
                                      "screenshot", str(path)], remaining(deadline))
            else:
                # Native PNG bytes must not go through the text command helper.
                with path.open("wb") as out:
                    proc = subprocess.Popen(["adb", "-s", item["serial"], "exec-out",
                                             "screencap", "-p"], stdout=out,
                                            stderr=subprocess.DEVNULL, start_new_session=True)
                    try:
                        rc = proc.wait(timeout=remaining(deadline))
                    except (subprocess.TimeoutExpired, Stop, TimeoutError):
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        proc.wait()
                        raise
                output = ""
        finally:
            self.flow_spent += time.monotonic() - started
        if rc or not path.is_file():
            return 1, output or "screenshot unavailable"
        with path.open("rb") as stream:
            if stream.read(8) != b"\x89PNG\r\n\x1a\n":
                path.unlink()
                return 1, "invalid screenshot"
        record = {"id": ident, "path": path.relative_to(self.path).as_posix(),
                  "platform": platform, "objective": objective, "attempt": attempt,
                  "generation": self.mutation_generation,
                  "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        self.evidence[ident] = record
        self.event("evidence", f"{platform}: {objective}: screenshot {ident}",
                   **record)
        print(f"Screenshot {ident}: {path}", flush=True)
        return 0, str(path)

    def validate_visual_evidence(self, platform, objective, attempt, request):
        """Validate evidence provenance and assertion shape without recording a pass."""
        if not objective.get("allowVisual", False):
            raise ValueError("visual assertions not enabled for this objective")
        if not isinstance(request, dict):
            raise ValueError("visual assertion must be an object")
        evidence_id = request.get("evidenceId")
        if not isinstance(evidence_id, str):
            raise ValueError("visual assertion requires an evidence ID")
        record = self.evidence.get(evidence_id)
        if (not record or record["platform"] != platform or
                record["objective"] != objective["id"] or record["attempt"] != attempt or
                record["generation"] != self.mutation_generation):
            raise ValueError("visual assertion requires current evidence from this attempt")
        path = self.path / record["path"]
        if hashlib.sha256(path.read_bytes()).hexdigest() != record["sha256"]:
            raise ValueError("screenshot evidence changed")
        expected = objective.get("expectText", [])
        observed = request.get("observed")
        if observed != expected:
            raise ValueError(observed_mismatch(expected))
        note = request.get("note")
        if not isinstance(note, str) or not note.strip() or len(note) > 500:
            raise ValueError("visual assertion needs a concise observation")
        return {"method": "visual_agent", "evidence": record["path"],
                "sha256": record["sha256"], "observed": observed, "note": note}

    def visual_assertion(self, platform, objective, attempt, request):
        """Record an explicit agent interpretation, not a machine text match."""
        assertion = self.validate_visual_evidence(platform, objective, attempt, request)
        self.event("assertion", f"{platform}: {objective['id']}: visual assertion",
                   platform=platform, objective=objective["id"], attempt=attempt,
                   assertion=assertion)
        return assertion

    def scope(self, platform):
        item = self.claimed[platform]
        selector = "--serial" if platform == "android" else "--udid"
        identity = item["serial"] if platform == "android" else item["udid"]
        return ["--platform", platform, selector, identity,
                "--session", f"vf-{self.args.run_id[-12:]}-{platform}",
                "--state-dir", str(self.path / "agent-device")]

    def claim(self, platform, item, registry):
        session = item["session"]["sessionId"]
        current = next((s for s in registry["sessions"] if s["sessionId"] == session), None)
        if (not current or current["state"] != "ready" or
            current["projectRoot"] != str(ROOT) or current["platform"] != platform or
            current["deviceKey"] != item["device"]["key"] or
            current["runId"] != self.source["runId"] or
            current["applicationId"] != item["artifact"]["applicationId"]):
            raise RuntimeError("explicit Stage 2 reservation does not match")
        if platform == "android" and (not re.fullmatch(r"emulator-\d+", current["serial"] or "")
                                      or current["serial"] != item["device"]["serial"]):
            raise RuntimeError("not the specified virtual Android device")
        if platform == "ios" and (current["udid"] != item["device"]["udid"] or
                                  not re.fullmatch(r"[0-9a-fA-F-]{36}", current["udid"] or "")):
            raise RuntimeError("not the specified iOS simulator")
        self.claimed[platform] = current
        status = query(stage2("status", "--session", session))
        if status.get("operationInProgress"):
            self.claimed.pop(platform)
            raise RuntimeError("another operation owns this device")
        if not status["present"]["ready"]:
            raise RuntimeError("Stage 2 session is not presently ready")
        if not self.tool:
            raise RuntimeError("agent-device executable missing; installation approval required")
        return current

    def open_app(self, platform, deadline):
        for attempt in (1, 2):
            self.opened.add(platform)
            try:
                rc, _ = self.observe(platform, "open-app", attempt,
                                     ["open", self.claimed[platform]["applicationId"], "--foreground"],
                                     min(deadline, time.monotonic() + FLOW_SECONDS-self.flow_spent))
                if rc == 0:
                    return {"id": "open-app", "status": "passed", "attempts": attempt}
            except (subprocess.TimeoutExpired, TimeoutError):
                self.event("blocked", f"{platform}: open-app timed out")
            if attempt == 1:
                self.event("retry", f"{platform}: retrying open-app once")
        return {"id": "open-app", "status": "blocked", "attempts": 2}

    def objective(self, platform, objective, flow_deadline):
        ident = objective["id"]
        generated = getattr(self, "scenario", {}).get("schemaVersion") == 2
        baseline = self.flow_spent
        protocol_errors = 0
        attempts_used = 0
        reason = "objective could not be established within limits"

        def wall():
            # Deliberate holds extend the wall ceiling; normal runs keep the old limit.
            return flow_deadline + self.hold_spent

        def automation_deadline():
            budget = min(OBJECTIVE_SECONDS - (self.flow_spent - baseline),
                         FLOW_SECONDS - self.flow_spent)
            if budget <= 0:
                raise TimeoutError("automation execution budget exhausted")
            return min(wall(), time.monotonic() + budget)

        for attempt in (1, 2):
            actions = 0
            timing = 0
            observed = False
            while True:
                self.event("input", f"{platform}: {ident} attempt {attempt}: {objective['instruction']}",
                           expected=objective.get("expectText"), remainingActions=MAX_ACTIONS-actions,
                           automationSecondsRemaining=round(max(0, OBJECTIVE_SECONDS-(self.flow_spent-baseline)), 1),
                           operatorTimeoutSeconds=OPERATOR_SECONDS,
                           allowVisual=objective.get("allowVisual", False),
                           expectedBehavior=objective.get("expectedBehavior"), sourceRef=objective.get("sourceRef"))
                if generated:
                    print("Expected behavior: " + objective["expectedBehavior"], flush=True)
                try:
                    # Waiting for an operator never spends automation budget.
                    try:
                        request = read_input(remaining(wall(), OPERATOR_SECONDS))
                        if time.monotonic() >= wall():
                            raise TimeoutError("platform wall-clock deadline")
                        commands = validate_request(request, objective, generated, MAX_ACTIONS-actions, observed,
                                                    MAX_TIMING_ACTIONS-timing)
                        # A stale or malformed evidence reference is a correctable protocol
                        # error too. Check before any commands and without recording a pass.
                        if "visual" in request:
                            self.validate_visual_evidence(platform, objective, attempt, request["visual"])
                        self.check_timing(commands)
                    except ValueError as exc:
                        protocol_errors += 1
                        self.event("protocol_error", f"{platform}: {ident}: {exc}; correct request",
                                   platform=platform, objective=ident, attempt=attempt,
                                   protocolErrors=protocol_errors)
                        if protocol_errors >= MAX_PROTOCOL_ERRORS:
                            return {"id": ident, "status": "blocked", "attempts": attempts_used,
                                    "reason": "operator protocol error limit: " + str(exc)[:400],
                                    "protocolErrors": protocol_errors,
                                    "automationSeconds": round(self.flow_spent-baseline, 3)}
                        continue
                    if request.get("stop"):
                        return {"id": ident, "status": "blocked", "attempts": attempt,
                                "reason": "operator stopped objective",
                                "protocolErrors": protocol_errors}
                    attempts_used = attempt
                    failed = False
                    rejected = None
                    for action in commands:
                        if action[0] in TIMING:
                            timing += 1
                            rc, output = self.timing_action(platform, ident, attempt, action)
                        else:
                            actions += 1
                            rc, output = self.observe(platform, ident, attempt, action, automation_deadline())
                        observed |= rc == 0 and bool(output.strip())
                        if rejected_before_dispatch(rc, output):
                            # A malformed tool argument is an operator mistake, not a UI
                            # failure: refund the action and keep the same attempt.
                            actions -= 1
                            rejected = f"{action[0]} arguments rejected by tool before dispatch"
                            break
                        if rc:
                            reason = f"{action[0]} failed (exit {rc})"
                            failed = True
                            break
                    if rejected:
                        protocol_errors += 1
                        self.event("protocol_error", f"{platform}: {ident}: {rejected}; correct request",
                                   platform=platform, objective=ident, attempt=attempt,
                                   protocolErrors=protocol_errors)
                        if protocol_errors >= MAX_PROTOCOL_ERRORS:
                            return {"id": ident, "status": "blocked", "attempts": attempts_used,
                                    "reason": "operator protocol error limit: " + rejected,
                                    "protocolErrors": protocol_errors,
                                    "automationSeconds": round(self.flow_spent-baseline, 3)}
                        continue
                    if failed:
                        break
                    if request.get("completeIfText"):
                        expected_values = objective["expectText"]
                        missing = None
                        for expected in expected_values:
                            actions += 1
                            rc, _ = self.observe(platform, ident, attempt,
                                                 ["wait", "text", expected, "5000"], automation_deadline())
                            if rc:
                                missing = expected
                                break
                        if missing is None:
                            assertion = {"method": "structured_text", "observed": expected_values,
                                         "singleTurn": True,
                                         "note": "Runner-confirmed: every expected text appeared after this "
                                                 "request's actions (single-turn completion)."}
                            self.event("passed", f"{platform}: {ident}", assertion=assertion)
                            return {"id": ident, "status": "passed", "attempts": attempt,
                                    "expected": expected_values, "assertion": assertion,
                                    "automationSeconds": round(self.flow_spent-baseline, 3),
                                    "protocolErrors": protocol_errors,
                                    **({"timing": self.since_marks()} if self.marks else {})}
                        # Not yet satisfied is not a failure: the same attempt continues.
                        self.event("text_pending", f"{platform}: {ident}: expected text not present yet: "
                                   f"{missing}; inspect and continue", platform=platform, objective=ident,
                                   attempt=attempt)
                        continue
                    if request.get("complete"):
                        if not observed:
                            raise ValueError("no successful observation in this attempt")
                        if "visual" in request:
                            assertion = self.visual_assertion(platform, objective, attempt, request["visual"])
                        else:
                            expected_values = objective.get("expectText", [])
                            for expected in expected_values:
                                rc, _ = self.observe(platform, ident, attempt,
                                                     ["wait", "text", expected, "5000"], automation_deadline())
                                if rc:
                                    reason = f"text assertion unavailable: {expected}"
                                    failed = True
                                    break
                            assertion = {"method": "structured_text" if expected_values else "agent_observation",
                                         "observed": expected_values}
                            if generated:
                                assertion["note"] = request["observation"]
                        if not failed:
                            self.event("passed", f"{platform}: {ident}", assertion=assertion)
                            return {"id": ident, "status": "passed", "attempts": attempt,
                                    "expected": objective.get("expectText", []),
                                    "assertion": assertion,
                                    "automationSeconds": round(self.flow_spent-baseline, 3),
                                    "protocolErrors": protocol_errors,
                                    **({"timing": self.since_marks()} if self.marks else {})}
                        break
                except (ValueError, TypeError, AttributeError, TimeoutError, subprocess.TimeoutExpired, OSError) as exc:
                    reason = str(exc)[:500]
                    self.event("blocked", f"{platform}: {ident}: {reason}")
                    if isinstance(exc, TimeoutError) and ("operator response" in reason or
                            "platform wall-clock" in reason or time.monotonic() >= wall()):
                        return {"id": ident, "status": "blocked",
                                "attempts": attempts_used if protocol_errors else attempt,
                                "reason": reason, "protocolErrors": protocol_errors,
                                "automationSeconds": round(self.flow_spent-baseline, 3)}
                    break
            if (attempt == 1 and time.monotonic() < wall() and
                    self.flow_spent-baseline < OBJECTIVE_SECONDS and self.flow_spent < FLOW_SECONDS):
                self.event("retry", f"{platform}: {ident}: one attempt remains")
            else:
                return {"id": ident, "status": "blocked", "attempts": attempt, "reason": reason,
                        "automationSeconds": round(self.flow_spent-baseline, 3),
                        "protocolErrors": protocol_errors}
        raise AssertionError("unreachable")

    def execute(self, platform, item, registry):
        result = self.result["platforms"][platform] = {"status": "blocked", "objectives": []}
        try:
            self.claim(platform, item, registry)
            self.flow_spent = 0.0
            self.marks, self.hold_spent = {}, 0.0
            deadline = time.monotonic() + FLOW_WALL_SECONDS
            self.event("start", f"{platform}: verification")
            first = self.open_app(platform, deadline)
            result["objectives"].append(first)
            if first["status"] != "passed":
                return
            for objective in self.scenario["objectives"]:
                entry = self.objective(platform, objective, deadline)
                if self.scenario.get("schemaVersion") == 2:
                    entry.update(expectedBehavior=objective["expectedBehavior"], sourceRef=objective["sourceRef"])
                result["objectives"].append(entry)
                if entry["status"] != "passed":
                    return
            result["status"] = "passed"
        except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired, TimeoutError) as exc:
            result["reason"] = str(exc)[:1000]
            self.event("blocked", f"{platform}: {result['reason']}")
        finally:
            if self.marks or self.hold_spent:
                result["holdSeconds"] = round(self.hold_spent, 1)
                result["marks"] = sorted(self.marks or {})
            self.marks = None  # marks belong to this platform; later events carry no timing
            completed = {x["id"] for x in result["objectives"]}
            for ident in ["open-app", *[o["id"] for o in self.scenario["objectives"]]]:
                if ident not in completed:
                    entry = {"id": ident, "status": "skipped", "attempts": 0}
                    if self.scenario.get("schemaVersion") == 2 and ident != "open-app":
                        objective = next(o for o in self.scenario["objectives"] if o["id"] == ident)
                        entry.update(expectedBehavior=objective["expectedBehavior"], sourceRef=objective["sourceRef"])
                    result["objectives"].append(entry)

    def device_state(self, platform, item):
        if platform == "ios":
            data = query(["xcrun", "simctl", "list", "devices", "-j"])
            device = [d for group in data["devices"].values() for d in group if d["udid"] == item["udid"]]
            if len(device) != 1:
                raise RuntimeError("cannot identify exact iOS simulator")
            return device[0]["state"]
        rc, output = command(["adb", "devices"])
        if rc:
            raise RuntimeError("adb inventory unavailable")
        rows = [line.split() for line in output.splitlines() if line.startswith(item["serial"] + "\t")]
        if not rows:
            return "Shutdown"
        if rows[0][1] != "device":
            raise RuntimeError("Android emulator not queryable")
        rc, output = command(["adb", "-s", item["serial"], "emu", "avd", "name"])
        if rc or output.splitlines()[0].strip() != item["deviceKey"].rsplit("/", 1)[-1]:
            raise RuntimeError("Android serial now identifies a different emulator")
        return "Booted"

    def cleanup(self):
        for platform, item in self.claimed.items():
            record = self.result["cleanup"][platform] = {"status": "failed"}
            try:
                if platform in self.opened:
                    rc, output = command([self.tool, "close", *self.scope(platform)], env=self.env)
                    if rc:
                        record["automationCloseWarning"] = output[-500:]
                # Recheck ownership before touching the device; never affect other sessions.
                current = query(stage2("list"))
                if not any(s["sessionId"] == item["sessionId"] and s["state"] == "ready"
                           and s["deviceKey"] == item["deviceKey"] for s in current["sessions"]):
                    raise RuntimeError("reservation no longer belongs to this run")
                state = self.device_state(platform, item)
                if state == "Shutdown":
                    args = stage2("release", "--session", item["sessionId"])
                elif item["startedBySession"]:
                    args = stage2("release", "--session", item["sessionId"], "--shutdown")
                else:
                    # Explicit user policy: shut down even if already booted at handoff.
                    cmd = (["xcrun", "simctl", "shutdown", item["udid"]] if platform == "ios"
                           else ["adb", "-s", item["serial"], "emu", "kill"])
                    rc, output = command(cmd)
                    if rc:
                        raise RuntimeError(output[-500:])
                    if self.device_state(platform, item) != "Shutdown":
                        raise RuntimeError("shutdown not confirmed")
                    args = stage2("release", "--session", item["sessionId"])
                rc, output = command(args, timeout=60)
                if rc:
                    raise RuntimeError(output[-800:])
                if self.device_state(platform, item) != "Shutdown":
                    raise RuntimeError("shutdown not confirmed after release")
                record["status"] = "passed"
                self.event("cleanup", f"{platform}: simulator shut down; reservation released")
            except Exception as exc:
                record["reason"] = str(exc)[:1000]
                self.event("cleanup_failed", f"{platform}: {record['reason']}")
        if self.tool_started:
            try:
                rc, output = command([self.tool, "daemon", "stop", "--clean", "--state-dir", str(self.path / "agent-device")], env=self.env)
                self.result["cleanup"]["daemon"] = {"status": "passed" if rc == 0 else "failed"}
                if rc:
                    self.result["cleanup"]["daemon"]["reason"] = output[-500:]
            except Exception as exc:
                self.result["cleanup"]["daemon"] = {"status": "failed", "reason": str(exc)[:500]}

        if "ios" in self.claimed:
            self.quit_simulator_app()

    def quit_simulator_app(self):
        """Quit the shared macOS GUI only when no other iOS work needs it."""
        record = self.result["cleanup"]["simulatorApp"] = {"status": "failed"}
        try:
            if self.result["cleanup"].get("ios", {}).get("status") != "passed":
                raise RuntimeError("iOS device cleanup was not confirmed")
            registry = query(stage2("list"))
            devices = query(["xcrun", "simctl", "list", "devices", "-j"])
            if (any(s.get("platform") == "ios" for s in registry["sessions"]) or
                    any(d.get("state") != "Shutdown" for group in devices["devices"].values() for d in group)):
                record.update(status="passed", reason="GUI quit skipped: other iOS work may be active")
                self.event("cleanup", record["reason"])
                return
            def processes():
                rc, output = command(["ps", "-axo", "pid=,command="], timeout=5)
                if rc:
                    raise RuntimeError("Simulator.app process inventory unavailable")
                found = {}
                for line in output.splitlines():
                    fields = line.strip().split(None, 1)
                    if len(fields) == 2 and re.match(r"^/.*?/Simulator\.app/Contents/MacOS/Simulator(?:\s|$)", fields[1]):
                        found[int(fields[0])] = fields[1]
                return found
            initial = processes()
            if initial:
                rc, output = command(["osascript", "-e", 'tell application id "com.apple.iphonesimulator" to quit'], timeout=10)
                if rc:
                    self.event("cleanup", "Simulator.app graceful quit request failed; checking process")
                deadline = time.monotonic() + 5
                while processes() and time.monotonic() < deadline:
                    time.sleep(0.25)
                remaining_processes = processes()
                if remaining_processes:
                    # Second and final attempt: SIGTERM only to the same GUI process,
                    # after checking that no other simulator work has started.
                    registry = query(stage2("list"))
                    devices = query(["xcrun", "simctl", "list", "devices", "-j"])
                    if (any(s.get("platform") == "ios" for s in registry["sessions"]) or
                            any(d.get("state") != "Shutdown" for group in devices["devices"].values() for d in group)):
                        raise RuntimeError("other iOS work started during GUI cleanup")
                    for pid, identity in remaining_processes.items():
                        if initial.get(pid) != identity or processes().get(pid) != identity:
                            raise RuntimeError("Simulator.app process identity changed")
                        try:
                            os.kill(pid, signal.SIGTERM)
                        except ProcessLookupError:
                            pass
                    deadline = time.monotonic() + 5
                    while processes() and time.monotonic() < deadline:
                        time.sleep(0.25)
                    if processes():
                        raise RuntimeError("Simulator.app did not quit after two attempts")
                    record["method"] = "sigterm"
                else:
                    record["method"] = "graceful"
            else:
                record["method"] = "already_closed"
            record["status"] = "passed"
            self.event("cleanup", "Simulator.app quit confirmed")
        except Exception as exc:
            record["reason"] = str(exc)[:1000]
            self.event("cleanup_failed", f"Simulator.app: {record['reason']}")

    def finish(self):
        statuses = [p["status"] for p in self.result["platforms"].values()]
        cleanup_ok = all(c["status"] == "passed" for c in self.result["cleanup"].values())
        self.result["status"] = ("passed" if statuses and all(s == "passed" for s in statuses)
                                 and cleanup_ok else "blocked" if cleanup_ok else "cleanup_failed")
        path = self.path / "verification-result.json"
        path.write_text(json.dumps(self.result, indent=2) + "\n")
        summary = f"Verification {self.result['status']}. Results: {self.path.name}"
        self.event("finished", summary)
        if not self.args.no_notify and sys.platform == "darwin":
            script = 'display notification "' + summary + '" with title "Feature Verification" sound name "Glass"'
            try:
                rc, _ = command(["osascript", "-e", script], timeout=10)
                self.result["notification"] = "requested" if rc == 0 else "failed"
            except Exception:
                self.result["notification"] = "failed"
        path.write_text(json.dumps(self.result, indent=2) + "\n")
        # Reporting is deterministic and runs after device/process cleanup.
        self.result["report"] = {"generation": "failed", "browser": "not_attempted"}
        try:
            report_path = render(self.path)
            self.result["report"].update(generation="passed", path=report_path.name)
            self.event("report", f"HTML report generated: {report_path}")
            if not self.args.no_open_report:
                try:
                    open_report(report_path)
                    self.result["report"]["browser"] = "requested"
                    self.event("report", "Report browser opening requested")
                except Exception as exc:
                    self.result["report"].update(browser="failed", browserError=str(exc)[:500])
                    self.event("report_warning", f"Could not open report: {exc}")
        except Exception as exc:
            self.result["report"]["reason"] = str(exc)[:500]
            self.event("report_warning", f"Could not generate report: {exc}")
        path.write_text(json.dumps(self.result, indent=2) + "\n")
        return 0 if self.result["status"] == "passed" else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", type=Path, required=True)
    parser.add_argument("--plan-context", type=Path, help="same JSON planning context used to save a generated plan")
    parser.add_argument("--simulator-result", type=Path, required=True)
    parser.add_argument("--platform", choices=("android", "ios", "all"), default="all")
    parser.add_argument("--tool", default="agent-device")
    parser.add_argument("--run-id", default="verify-" + uuid.uuid4().hex[:12])
    parser.add_argument("--no-notify", action="store_true")
    parser.add_argument("--no-open-report", action="store_true", help="generate HTML without opening the browser")
    parser.add_argument("--compact-output", action="store_true",
                        help="print snapshot changes and capped excerpts to the operator; events.jsonl keeps full text")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", args.run_id):
        parser.error("invalid run ID")
    try:
        scenario = json.loads(args.scenario.read_text())
        if not isinstance(scenario, dict):
            raise ValueError("scenario must be an object")
        if scenario.get("schemaVersion") == 2:
            validate_plan(scenario, root=ROOT, execution=True, platform=args.platform,
                          context=context_bytes(args.plan_context) if args.plan_context is not None else None,
                          context_flag="--plan-context")
        elif (scenario.get("schemaVersion") != 1 or not scenario.get("objectives")
              or len({o["id"] for o in scenario["objectives"]}) != len(scenario["objectives"])
              or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", o["id"]) or o["id"] == "open-app" for o in scenario["objectives"])):
            raise ValueError("invalid scenario")
        source = json.loads(args.simulator_result.read_text())
        if source.get("kind") != "simulator-result" or source.get("schemaVersion") != 1 or source.get("projectRoot") != str(ROOT):
            raise ValueError("not a Stage 2 result for this project")
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        parser.error(str(exc))
    run = Run(args, scenario, source)
    signal.signal(signal.SIGINT, interrupt)
    signal.signal(signal.SIGTERM, interrupt)
    # Serialize Stage 3 runs for this project. Stage 2 reserves exact devices.
    lock_path = ROOT / ".development/runs/.verification.lock"
    with lock_path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            run.result["platforms"]["preflight"] = {"status": "blocked", "reason": "another verification is active"}
            return run.finish()
        try:
            registry = query(stage2("list"))
            for platform in (("android", "ios") if args.platform == "all" else (args.platform,)):
                item = source["platforms"].get(platform)
                if not item or item.get("status") != "passed":
                    run.result["platforms"][platform] = {"status": "blocked", "reason": "no ready Stage 2 result"}
                else:
                    run.execute(platform, item, registry)
        except (Stop, KeyboardInterrupt) as exc:
            run.result["interrupted"] = True
            run.event("blocked", str(exc))
        except Exception as exc:
            run.result["error"] = str(exc)[:1000]
            run.event("blocked", str(exc))
        finally:
            # Do not let a second ordinary interrupt skip mandatory cleanup.
            signal.signal(signal.SIGINT, signal.SIG_IGN)
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            run.cleanup()
        return run.finish()


if __name__ == "__main__":
    sys.exit(main())
