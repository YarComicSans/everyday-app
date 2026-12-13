#!/usr/bin/env python3
"""Persistent, model-free driver for the development framework."""
import argparse
import contextlib
import fcntl
import hashlib
import html
import json
import os
from pathlib import Path
import re
import signal
import importlib.util
import shlex
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[4]
# Implementation is out of scope (user decision 2026-12-12): runs start from an existing commit.
STEPS = ("build", "simulator", "verify", "cleanup", "review", "decisions", "report")
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}")
PLATFORMS = ("android", "ios")
DEFAULT_SECONDS = dict(zip(STEPS, (3600, 900, 1800, 300, 900, 60, 600)))
# Model tokens are cache-weighted: input, cache writes and output in full, cache reads at 10%.
DEFAULT_TOKENS = dict(zip(STEPS, (15000, 15000, 30000, 0, 30000, 0, 40000)))
# Once the plan is known, a default verify budget becomes objectives x platforms x this.
VERIFY_TOKENS_PER_OBJECTIVE = 8000


class Invalid(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise Invalid(message)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read(path):
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    require(isinstance(value, dict), f"expected JSON object: {path}")
    return value


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     delete=False) as handle:
        temp = Path(handle.name)
        json.dump(value, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def command(argv, cwd, timeout=60):
    proc = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    require(proc.returncode == 0, f"{argv[0]} failed ({proc.returncode}): {proc.stderr[-800:]}")
    return proc.stdout.strip()


def git(root, *args):
    return command(["git", "-C", str(root), *args], root)


def open_path(path):
    argv = (["open", str(path)] if sys.platform == "darwin" else
            ["xdg-open", str(path)])
    command(argv, path.parent, 20)


class Pipeline:
    def __init__(self, root, ident):
        require(ID.fullmatch(ident or ""), "invalid pipeline ID (maximum 40 characters)")
        self.root = Path(root).resolve()
        self.ident = ident
        self.runs = self.root / ".development/runs"
        self.folder = self.runs / ident
        self.path = self.folder / "pipeline.json"
        self.state = None

    @contextlib.contextmanager
    def lock(self):
        require(self.folder.is_dir(), "pipeline does not exist")
        with (self.folder / ".lock").open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Invalid("pipeline is locked by another operation")
            self.state = read(self.path)
            require(self.state.get("schemaVersion") == 1, "unsupported pipeline state")
            yield

    def persist(self):
        save(self.path, self.state)

    def event(self, step, status, message, **fields):
        value = {"time": time.time(), "type": "pipeline", "step": step,
                 "status": status, "message": message, **fields}
        data = (json.dumps(value, ensure_ascii=False) + "\n").encode()
        fd = os.open(self.folder / "events.jsonl", os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)

    @property
    def workspace(self):
        return Path((self.state or {}).get("workspace", str(self.root)))

    def file(self, value):
        path = (self.root / value).resolve()
        require(any(path.is_relative_to(base) for base in (self.root, self.workspace))
                and path.is_file(), f"missing or external file: {value}")
        return path

    def check_workspace(self, workspace, commit, branch=None):
        workspace = Path(workspace).resolve()
        require(git(workspace, "rev-parse", "--show-toplevel") == str(workspace),
                "workspace must be a repository root")
        common = lambda root: git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
        require(common(workspace) == common(self.root), "workspace is not a worktree of this repository")
        require(git(workspace, "rev-parse", "HEAD") == commit,
                "workspace HEAD is not the implementation commit; select its checkout without switching the user tree")
        if branch:
            require(git(workspace, "symbolic-ref", "--short", "HEAD") == branch,
                    "workspace is not on the reported feature branch")
        spec = workspace / self.state["spec"]["path"]
        require(spec.is_file() and sha(spec) == self.state["spec"]["sha256"],
                "workspace does not contain the approved specification")
        return workspace

    def ref(self, path):
        path = self.file(path)
        return {"path": str(path.relative_to(self.root)) if path.is_relative_to(self.root)
                else str(path), "sha256": sha(path)}

    def check_ref(self, ref):
        path = self.file(ref["path"])
        require(sha(path) == ref["sha256"], f"changed input: {ref['path']}")
        return path

    def initialize(self, spec, platforms, commit, seconds=None, tokens=None, workspace=None, step_tokens=None,
                   measure_only=False):
        spec = self.ref(spec)
        require(platforms and set(platforms) <= set(PLATFORMS), "unsupported platforms")
        require(commit, "an existing implementation commit is required (--from-commit); implementation is out of scope")
        commit = git(self.root, "rev-parse", "--verify", commit + "^{commit}")
        require(spec["path"] and not Path(spec["path"]).is_absolute(), "spec must be in the project")
        require(seconds is None or seconds > 0, "time budget must be positive")
        require(tokens is None or tokens > 0, "token budget must be positive")
        require(not (measure_only and (tokens or step_tokens)), "--measure-only does not take token budgets")
        limits = dict(DEFAULT_TOKENS)
        for name, limit in (step_tokens or {}).items():
            require(name in STEPS and type(limit) is int and limit >= 0, "invalid step token budget")
            require(DEFAULT_TOKENS[name] != 0 or limit == 0, "deterministic step cannot receive model tokens")
            limits[name] = limit
        owner = uuid.uuid4().hex
        self.state = {
            "schemaVersion": 1, "pipelineId": self.ident, "spec": spec,
            "platforms": list(platforms), "commit": commit, "status": "running",
            "workspace": str(self.root),
            "owner": owner, "startedAt": time.time(), "stop": None,
            "budgets": {"seconds": seconds or sum(DEFAULT_SECONDS.values()),
                        "tokens": tokens or sum(limits.values()), "tokensDefault": tokens is None,
                        "tokenBasis": "cache-weighted",
                        # Measure-only: record every worker's usage, never stop on tokens.
                        "enforceTokens": not measure_only},
            "steps": {name: {"status": "pending", "attempts": [], "outputs": [],
                             "secondsBudget": DEFAULT_SECONDS[name],
                             "tokensBudget": limits[name],
                             "tokensBudgetDefault": name not in (step_tokens or {})} for name in STEPS},
        }
        self.state["workspace"] = str(self.check_workspace(workspace or self.root, commit))
        # Permit only the orchestrator's own non-product files, pinned at initialization.
        # The underlying build runner still truthfully reports a dirty checkout.
        framework = {}
        if self.workspace == self.root:
            for line in self.dirty_paths():
                path = line[3:]
                # Framework skills and specs are not product source and do not enter the app build.
                if (path in ("docs/specs/development-framework.md", "docs/specs/orchestrate.md",
                             ".development/verification/notes.md")
                        or path.startswith((".agents/skills/", ".claude/skills/"))):
                    if line[:2] in (" M", "M ", "MM", "??"):
                        f = self.workspace / path
                        if f.is_symlink():
                            framework[path] = hashlib.sha256(os.readlink(f).encode()).hexdigest()
                        elif f.is_file():
                            framework[path] = sha(f)
        self.state["frameworkChanges"] = framework
        self.folder.mkdir(parents=True, exist_ok=False)
        self.persist()
        self.event(None, "running", "Pipeline initialized")
        return {"pipelineId": self.ident, "owner": owner,
                "watch": self.cli("watch", "--pipeline-id", self.ident)}

    def cli(self, *args):
        return [sys.executable, str(Path(__file__).resolve()), "--project", str(self.root), *args]

    def script(self, skill, name, *args):
        return [sys.executable, str(self.workspace / ".agents/skills" / skill / "scripts" / name), *args]

    def owner(self, owner):
        require(owner == self.state["owner"], "wrong pipeline owner; use the original owner or explicit resume")

    def step(self, name):
        return self.state["steps"][name]

    def output(self, name, index=0):
        return self.check_ref(self.step(name)["outputs"][index])

    def check_inputs(self, until):
        self.check_ref(self.state["spec"])
        self.check_workspace(self.workspace, self.state["commit"])
        if self.state.get("verificationPlan") and STEPS.index(until) >= STEPS.index("simulator"):
            for key in ("plan", "context"):
                ref = self.state["verificationPlan"].get(key)
                if ref:
                    self.check_ref(ref)
        for name in STEPS[:STEPS.index(until)]:
            if self.step(name)["status"] == "passed":
                for ref in self.step(name)["outputs"]:
                    self.check_ref(ref)

    def run_id(self, name, attempt):
        return f"{self.ident}-{name}-{attempt}"

    def descriptor(self, name, attempt):
        run_id = self.run_id(name, attempt)
        folder = self.workspace / ".development/runs" / run_id
        platform = "all" if len(self.state["platforms"]) == 2 else self.state["platforms"][0]
        spec = self.state["spec"]["path"]
        common = {"step": name, "runId": run_id, "platform": platform, "spec": spec,
                  "commit": self.state["commit"], "root": str(self.workspace)}
        if name == "build":
            common.update(command=self.script("prepare-build", "build_runner.py", "--project", str(self.workspace),
                          "--platform", platform, "--run-id", run_id),
                          result=str(folder / "build-result.json"), events=str(folder / "execution.jsonl"))
        elif name == "simulator":
            common.update(command=self.script("prepare-simulator", "simulator_runner.py", "prepare",
                          "--project", str(self.workspace), "--build-result", str(self.output("build")),
                          "--platform", platform, "--run-id", run_id),
                          result=str(folder / "simulator-result.json"), events=str(folder / "execution.jsonl"))
        elif name == "verify":
            plan = self.state["verificationPlan"]
            common.update(skill="verify-feature", simulatorResult=str(self.output("simulator")),
                          scenario=str(self.check_ref(plan["plan"])),
                          planContext=str(self.check_ref(plan["context"])) if plan.get("context") else None,
                          tool=plan.get("tool"),
                          result=str(folder / "verification-result.json"),
                          events=str(folder / "events.jsonl"),
                          commandTemplate=self.script("verify-feature", "verify.py", "--scenario", "PLAN",
                          "--simulator-result", str(self.output("simulator")), "--platform", platform,
                          "--run-id", run_id, "--no-notify", "--no-open-report", "--compact-output"))
        elif name == "cleanup":
            common.update(internal=True, result=str(self.folder / f"{run_id}.json"))
        elif name == "review":
            common.update(skill="review-evidence", verificationRunIds=[self.output("verify").parent.name],
                          result=str(folder / "review.json"),
                          initCommand=self.script("review-evidence", "review.py", "init", "--spec", spec,
                          "--run", self.output("verify").parent.name, "--review-id", run_id),
                          finalizeCommand=self.script("review-evidence", "review.py", "finalize",
                                                      "--review-id", run_id))
        elif name == "decisions":
            common.update(internal=True, result=str(self.folder / f"{run_id}.json"),
                          review=str(self.output("review")))
        elif name == "report":
            review_id = self.output("review").parent.name
            args = ["--root", str(self.workspace), "--review-id", review_id, "--output", str(folder),
                    "--decisions", str(self.output("decisions"))]
            common.update(skill="generate-report", reviewId=review_id, output=str(folder),
                          decisions=str(self.output("decisions")), result=str(folder / "report.json"),
                          validateCommand=self.script("generate-report", "validate_report.py", *args),
                          noOpen=True)
        return common

    def active(self):
        return next((n for n in STEPS if self.step(n)["status"] == "running"), None)

    def elapsed(self, name=None):
        steps = (name,) if name else STEPS
        return sum(max(0, (a.get("finishedAt") or time.time()) - a["startedAt"])
                   for n in steps for a in self.step(n)["attempts"])

    def budget_elapsed(self, name=None):
        """Elapsed time that counts against time budgets: only time since the latest resume,
        so a step stopped on its time budget can be resumed with a fresh allowance."""
        since = self.state.get("resumedAt", 0)
        steps = (name,) if name else STEPS
        return sum(max(0, (a.get("finishedAt") or time.time()) - max(a["startedAt"], since))
                   for n in steps for a in self.step(n)["attempts"])

    def spent_tokens(self, name=None):
        steps = (name,) if name else STEPS
        return sum(a.get("tokens") or 0 for n in steps for a in self.step(n)["attempts"])

    def budget_reason(self, name):
        step = self.step(name)
        if self.budget_elapsed(name) >= step["secondsBudget"]:
            return f"{name} elapsed-time budget exhausted"
        if self.budget_elapsed() >= self.state["budgets"]["seconds"]:
            return "total elapsed-time budget exhausted"
        if not self.enforce_tokens():
            return None
        if self.spent_tokens(name) > step["tokensBudget"]:
            return f"{name} token budget exceeded"
        if self.spent_tokens() > self.state["budgets"]["tokens"]:
            return "total token budget exceeded"
        return None

    def enforce_tokens(self):
        return self.state["budgets"].get("enforceTokens", True)

    def dirty_paths(self):
        # Porcelain status uses leading spaces as meaningful status columns.
        result = subprocess.run(["git", "-C", str(self.workspace), "status", "--porcelain=v1",
                                 "--untracked-files=all"], capture_output=True, text=True, timeout=30, check=True)
        return result.stdout.splitlines()

    def build_preflight(self):
        self.check_workspace(self.workspace, self.state["commit"])
        # A rediscovery may update only the explicitly owned configuration.
        # Never silently treat arbitrary dirty application code as a commit build.
        allowed = self.state.get("rediscoveryFiles", {}) | self.state.get("frameworkChanges", {})
        dirty = self.dirty_paths()
        for line in dirty:
            path = line[3:]
            require(line[:2] in (" M", "M ", "MM", "??") and path in allowed
                    and ((self.workspace / path).is_symlink() and path.startswith(".claude/skills/")
                         and hashlib.sha256(os.readlink(self.workspace / path).encode()).hexdigest() == allowed[path]
                         or (self.workspace / path).is_file() and sha(self.workspace / path) == allowed[path]),
                    f"dirty workspace: {path}; use a clean checkout of the implementation commit")
        return bool(dirty)

    def next(self, owner, no_open=False):
        self.owner(owner)
        if self.state["status"] != "running":
            return {"status": self.state["status"], "stop": self.state["stop"],
                    "report": self.state.get("pipelineReport", {}).get("path")}
        for name in STEPS:
            step = self.step(name)
            if step["status"] in ("passed", "skipped"):
                continue
            require(step["status"] in ("pending", "running"), f"unexpected step state: {name}")
            try:
                self.check_inputs(name)
                if reason := self.budget_reason(name):
                    self.stop(owner, reason, no_open=no_open)
                    return {"status": self.state["status"], "stop": self.state["stop"]}
                if step["status"] == "running":
                    return step["attempts"][-1]["descriptor"]
                if name == "build" and not step.get("discoveryPending"):
                    self.build_preflight()
                descriptor = self.descriptor(name, len(step["attempts"]) + 1)
            except (Invalid, OSError, KeyError, subprocess.SubprocessError) as exc:
                self.stop(owner, str(exc), step=name, no_open=no_open)
                return {"status": self.state["status"], "stop": self.state["stop"]}
            if name == "simulator" and not self.state.get("verificationPlan"):
                descriptor.pop("command", None)
                descriptor.pop("events", None)
                descriptor.update(phase="plan", skill="verify-feature",
                                  result=str(self.folder / (descriptor["runId"] + "-plan.json")),
                                  resultContract={"schemaVersion": 1, "status": "complete",
                                                  "plan": "validated plan path", "context": None,
                                                  "tool": "agent-device executable"})
            elif step.get("discoveryPending"):
                descriptor.pop("command", None)
                descriptor.pop("events", None)
                descriptor.update(phase="rediscovery", skill="prepare-build" if name == "build" else "prepare-simulator",
                                  previousResult=step["discoveryPending"],
                                  result=str(self.folder / (descriptor["runId"] + "-discovery.json")),
                                  resultContract={"schemaVersion": 1, "status": "complete",
                                                  "validationResults": [], "changedFiles": []})
                if name == "simulator":
                    descriptor["buildResult"] = str(self.output("build"))
            descriptor["ticket"] = uuid.uuid4().hex
            descriptor["secondsBudget"] = max(0, min(step["secondsBudget"] - self.budget_elapsed(name),
                                          self.state["budgets"]["seconds"] - self.budget_elapsed()))
            if self.enforce_tokens():
                descriptor["tokensBudget"] = max(0, min(step["tokensBudget"] - self.spent_tokens(name),
                                               self.state["budgets"]["tokens"] - self.spent_tokens()))
            else:
                descriptor["tokensBudget"] = None
                descriptor["measureOnly"] = True
            descriptor["runCommand"] = self.cli("run", "--pipeline-id", self.ident, "--owner", owner,
                                                "--step", name, "--ticket", descriptor["ticket"])
            step["attempts"].append({"descriptor": descriptor, "startedAt": time.time()})
            step["status"] = "running"
            self.persist()
            self.event(name, "running", f"{name} {descriptor.get('phase', 'execution')} started",
                       runId=descriptor["runId"])
            return descriptor
        self.state["status"] = "finished"
        self.state["finishedAt"] = time.time()
        self.persist()
        report = self.render(no_open)
        self.event(None, "finished", "Pipeline finished", report=report)
        return {"status": "finished", "report": report}

    def advance(self, owner, no_open=False):
        """Drain deterministic work; return only at a genuine AI handoff or terminal state."""
        self.owner(owner)
        while True:
            descriptor = self.next(owner, no_open)
            if self.state["status"] != "running":
                return descriptor
            name = descriptor["step"]
            attempt = self.step(name)["attempts"][-1]
            automatic = not descriptor.get("phase") and name in ("build", "simulator", "cleanup", "decisions")
            if not automatic:
                self.event(name, "handoff", "Agent action required; continue with the issued descriptor")
                return {"status": "agent_required", "handoff": descriptor}
            try:
                result = Path(descriptor["result"])
                if not result.is_file():
                    require(not attempt.get("executionStarted"),
                            "previous execution has no final result; recover before retrying")
                    self.run(owner, name, descriptor["ticket"], no_open=no_open)
                if self.state["status"] != "running":
                    return self.next(owner, no_open)
                require(result.is_file(), f"{name} produced no result")
                self.record(owner, name, descriptor["ticket"], str(result), no_open=no_open)
            except (Invalid, OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as exc:
                if self.state["status"] == "running":
                    self.stop(owner, str(exc), no_open=no_open)
                return self.next(owner, no_open)

    def attention(self, output):
        # Reuse Stage 5's canonical handoff classifier; do not independently route claims.
        script = self.workspace / ".agents/skills/generate-report/scripts/report_common.py"
        spec = importlib.util.spec_from_file_location("pipeline_report_common", script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        args = argparse.Namespace(root=self.workspace, review_id=self.output("review").parent.name,
                                  output=output, decisions=self.output("decisions"))
        _, _, review, _, claims, pairs, decisions = module.sources(args)
        groups = module.handoff(review, claims, pairs, decisions)
        return {key: len(module.handoff_actions(groups, key))
                for key in ("assigned_human", "decision", "manual")}

    def forward(self, descriptor, offset):
        if "events" not in descriptor:
            return offset
        path = Path(descriptor["events"])
        if not path.is_file():
            return offset
        with path.open("rb") as handle:
            handle.seek(offset)
            while line := handle.readline():
                if not line.endswith(b"\n"):
                    break
                try:
                    event = json.loads(line)
                except ValueError:
                    break
                offset = handle.tell()
                message = str(event.get("message", ""))[:400]
                self.event(descriptor["step"], event.get("status", event.get("type", "activity")),
                           message, sourceRun=descriptor["runId"],
                           platform=event.get("platform"), objective=event.get("objective"),
                           attempt=event.get("attempt"), sourceOffset=offset)
        return offset

    def process_identity(self, pid):
        try:
            return command(["ps", "-p", str(pid), "-o", "lstart=,command="], self.root, 5)
        except (Invalid, OSError, subprocess.SubprocessError):
            return None

    def terminate(self, process):
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=20)
        except ProcessLookupError:
            pass
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=10)

    def run(self, owner, name, ticket, scenario=None, context=None, no_open=False):
        self.owner(owner)
        step = self.step(name)
        require(self.state["status"] == "running" and step["status"] == "running", "step not running")
        attempt = step["attempts"][-1]
        descriptor = attempt["descriptor"]
        require(ticket == descriptor["ticket"], "stale step ticket")
        require(not attempt.get("executionStarted"), "this attempt already executed")
        require(not descriptor.get("phase"), "planning/rediscovery is a skill handoff")
        self.check_inputs(name)
        if name == "cleanup":
            data = self.cleanup()
            save(descriptor["result"], data)
            attempt["internalResultSha256"] = sha(descriptor["result"])
            self.persist()
            return data
        if name == "decisions":
            data = self.bind_decisions(descriptor["result"])
            attempt["internalResultSha256"] = sha(descriptor["result"])
            self.persist()
            return data
        argv = descriptor.get("command")
        if name == "verify":
            selected = Path(descriptor["scenario"])
            require(not scenario or self.file(scenario) == selected, "scenario differs from preflight")
            argv = [str(selected) if a == "PLAN" else a for a in descriptor["commandTemplate"]]
            if context:
                require(descriptor.get("planContext") and self.file(context) == Path(descriptor["planContext"]),
                        "context differs from preflight")
            if descriptor.get("planContext"):
                argv += ["--plan-context", descriptor["planContext"]]
            if descriptor.get("tool"):
                argv += ["--tool", descriptor["tool"]]
        require(argv, "AI step must be delegated to the named skill")
        if name == "build":
            attempt["dirtyBuild"] = self.build_preflight()
            attempt["dirtyPaths"] = self.dirty_paths()
        deadline = time.monotonic() + max(0, min(step["secondsBudget"] - self.budget_elapsed(name),
                                            self.state["budgets"]["seconds"] - self.budget_elapsed()))
        require(deadline > time.monotonic(), "execution budget exhausted")
        attempt["executionStarted"] = time.time()
        self.persist()
        process = subprocess.Popen(argv, cwd=self.workspace, start_new_session=True)
        attempt["process"] = {"pid": process.pid, "identity": self.process_identity(process.pid)}
        self.persist()
        offset = attempt.get("eventOffset", 0)
        previous_term = signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
        try:
            while process.poll() is None:
                offset = self.forward(descriptor, offset)
                if time.monotonic() >= deadline:
                    self.terminate(process)
                    self.stop(owner, f"{name} time budget exhausted", no_open=no_open)
                    return {"status": "stopped"}
                time.sleep(0.25)
        except (KeyboardInterrupt, SystemExit):
            self.terminate(process)
            requested = self.stop_request(descriptor)
            if requested:
                # The adapter ended the runner on purpose and stated why (e.g. a budget).
                self.stop(owner, requested, no_open=no_open)
                return {"status": "stopped"}
            self.stop(owner, f"{name} interrupted", interrupted=True, no_open=no_open)
            return {"status": "interrupted"}
        except Exception as exc:
            if process.poll() is None:
                self.terminate(process)
            self.stop(owner, f"{name} execution failed: {exc}", no_open=no_open)
            return {"status": "stopped"}
        finally:
            signal.signal(signal.SIGTERM, previous_term)
            try:
                offset = self.forward(descriptor, offset)
            except (OSError, ValueError) as exc:
                attempt["eventForwardingError"] = str(exc)
            attempt["eventOffset"] = offset
            attempt["processExitCode"] = process.poll()
            attempt.pop("process", None)
            self.persist()
        if name == "build":
            attempt["dirtyPathsAfter"] = self.dirty_paths()
            self.persist()
        return {"status": "executed", "exitCode": process.returncode, "result": descriptor["result"]}

    def bind_decisions(self, result):
        review = read(self.output("review"))
        slug = Path(self.state["spec"]["path"]).stem
        ledger = self.root / ".development/decisions" / (slug + ".json")
        entries = []
        if ledger.exists():
            source = read(ledger)
            require(source.get("schemaVersion") == 1 and "reviewSha256" not in source
                    and isinstance(source.get("decisions"), list), "invalid decision ledger")
            entries = source["decisions"]
        pairs = {(c["id"], platform): verdict["status"] for c in review["claims"]
                 for platform, verdict in c["results"].items()}
        carried, unmatched, seen = [], [], set()
        for entry in entries:
            key = entry["claimId"], entry["platform"]
            require(key not in seen, f"duplicate decision: {key}")
            seen.add(key)
            disposition, owner = entry["disposition"], entry["owner"]
            require((disposition in ("accepted", "deferred") and owner == "none")
                    or (disposition == "action_required" and owner in ("human", "automation"))
                    or (disposition == "automation_follow_up" and owner == "automation"),
                    f"invalid decision disposition: {key}")
            require(all(isinstance(entry.get(k), str) and entry[k].strip()
                        for k in ("note", "source", "date")), f"missing decision provenance: {key}")
            if key not in pairs or pairs[key] == "passed":
                unmatched.append({"decision": entry, "reason": "passed" if key in pairs else "no matching claim/platform"})
            else:
                carried.append(entry)
        data = {"schemaVersion": 1, "reviewSha256": sha(self.output("review")), "decisions": carried}
        save(result, data)
        self.state["decisionCarryForward"] = {"ledger": self.ref(ledger) if ledger.exists() else None,
                                             "carried": carried, "unmatched": unmatched}
        self.persist()
        return data

    def simulator_ids(self):
        return {a["descriptor"]["runId"] for a in self.step("simulator")["attempts"]
                if not a["descriptor"].get("phase")} | set(
                    self.state.get("discoverySimulatorRuns", []))

    def registry(self, all_sessions=False):
        argv = self.script("prepare-simulator", "simulator_runner.py", "list")
        if all_sessions:
            argv.append("--all")
        return json.loads(command(argv, self.workspace, 30))["sessions"]

    def owns_session(self, session):
        return session.get("projectRoot") == str(self.workspace) and session.get("runId") in self.simulator_ids()

    def expected_sessions(self):
        expected = {}
        for run_id in self.simulator_ids():
            path = self.workspace / ".development/runs" / run_id / "simulator-result.json"
            if not path.is_file():
                continue
            data = read(path)
            require(data.get("runId") == run_id and data.get("projectRoot") == str(self.workspace),
                    "cleanup found a foreign simulator result")
            for entry in data.get("platforms", {}).values():
                session = entry.get("session") or {}
                if session.get("sessionId"):
                    expected[session["sessionId"]] = run_id
        return expected

    def cleanup_daemons(self):
        results = []
        for attempt in self.step("verify")["attempts"]:
            descriptor = attempt["descriptor"]
            folder = Path(descriptor["result"]).parent
            state_dir = folder / "agent-device"
            if not state_dir.is_dir():
                continue
            result_file = folder / "verification-result.json"
            if result_file.exists() and read(result_file).get("cleanup", {}).get("daemon", {}).get("status") == "passed":
                results.append({"runId": descriptor["runId"], "status": "passed",
                                "note": "runner confirmed daemon shutdown"})
                continue
            try:
                executable = descriptor.get("tool") or "agent-device"
                command([executable, "daemon", "stop", "--clean", "--state-dir", str(state_dir)],
                        self.workspace, 30)
                results.append({"runId": descriptor["runId"], "status": "passed"})
            except (Invalid, OSError, subprocess.SubprocessError) as exc:
                results.append({"runId": descriptor["runId"], "status": "failed", "reason": str(exc)})
        return results

    def quit_simulator_app(self):
        def other_work():
            sessions = self.registry()
            devices = json.loads(command(["xcrun", "simctl", "list", "devices", "-j"], self.workspace))
            return any(s["platform"] == "ios" for s in sessions) or any(
                d["state"] != "Shutdown" for ds in devices["devices"].values() for d in ds)

        def processes():
            output = command(["ps", "-axo", "pid=,command="], self.workspace, 5)
            return {int(fields[0]): fields[1] for line in output.splitlines()
                    if len(fields := line.strip().split(None, 1)) == 2
                    and re.match(r"^/.*?/Simulator\.app/Contents/MacOS/Simulator(?:\s|$)", fields[1])}

        if other_work():
            return "left alone: other active iOS work"
        initial = processes()
        if not initial:
            return "already closed"
        command(["osascript", "-e", 'tell application id "com.apple.iphonesimulator" to quit'],
                self.workspace, 15)
        deadline = time.monotonic() + 5
        while processes() and time.monotonic() < deadline:
            time.sleep(0.25)
        remaining = processes()
        if remaining:
            require(not other_work(), "other iOS work started during GUI cleanup")
            for pid, identity in remaining.items():
                require(initial.get(pid) == identity and processes().get(pid) == identity,
                        "Simulator.app process identity changed")
                try:
                    os.kill(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            deadline = time.monotonic() + 5
            while processes() and time.monotonic() < deadline:
                time.sleep(0.25)
            require(not processes(), "Simulator.app did not quit after two attempts")
        return "quit confirmed"

    def cleanup(self):
        result = {"schemaVersion": 1, "status": "passed", "sessions": [],
                  "daemon": [], "simulatorApp": "not applicable"}
        if not self.simulator_ids():
            return result
        try:
            sessions = self.registry(True)
            expected = self.expected_sessions()
            observed = {s["sessionId"]: s["runId"] for s in sessions if self.owns_session(s)}
            missing = {session: run for session, run in expected.items() if observed.get(session) != run}
            if missing:
                result.update(status="failed", missingRegistrySessions=missing)
            active_states = {"preparing", "ready", "recovery_required"}
            result["daemon"] = self.cleanup_daemons()
            if any(d["status"] != "passed" for d in result["daemon"]):
                result["status"] = "failed"
            for item in sessions:
                if not self.owns_session(item):
                    continue
                record = {"sessionId": item["sessionId"], "platform": item["platform"]}
                result["sessions"].append(record)
                if item["state"] not in active_states:
                    # Verify the recorded device is no longer running, without touching a reused device.
                    if any(s["deviceKey"] == item["deviceKey"] and s["state"] in active_states
                           for s in sessions):
                        record.update(status="passed", note="reservation released; device reused by another session")
                    elif self.device_shutdown(item):
                        record.update(status="passed", note="reservation released; shutdown confirmed")
                    else:
                        record.update(status="failed", note="released device still running; not touching an unowned device")
                    continue
                try:
                    status = json.loads(command(self.script("prepare-simulator", "simulator_runner.py", "list"),
                                                self.workspace, 30))
                    current = [s for s in status["sessions"] if s["sessionId"] == item["sessionId"]
                               and self.owns_session(s) and s["deviceKey"] == item["deviceKey"]]
                    require(len(current) == 1, "reservation ownership changed")
                    if item["state"] != "ready":
                        # Stage 2 requires explicit operator authorization for abandoned reservations.
                        # Pipeline approval covers only its own sessions; confirm no operation is in flight.
                        proc = subprocess.run(self.script("prepare-simulator", "simulator_runner.py", "recover",
                                              "--session", item["sessionId"]), cwd=self.workspace,
                                              capture_output=True, text=True, timeout=30)
                        inspection = json.loads(proc.stdout)["inspection"]
                        require(not inspection.get("operationInProgress") and not inspection.get("ownerPidAlive"),
                                "reservation operation or owner still active")
                        argv = self.script("prepare-simulator", "simulator_runner.py", "recover",
                                           "--session", item["sessionId"], "--confirm")
                    else:
                        argv = self.script("prepare-simulator", "simulator_runner.py", "release",
                                           "--session", item["sessionId"])
                    if not self.device_shutdown(item):
                        if item.get("startedBySession"):
                            argv.append("--shutdown")
                        else:
                            # The accepted pipeline policy, like Stage 3, shuts down its
                            # participating virtual devices even if already booted.
                            # Never touch an unowned or in-flight reservation.
                            status_proc = subprocess.run(self.script("prepare-simulator", "simulator_runner.py",
                                                         "status", "--session", item["sessionId"]),
                                                         cwd=self.workspace, capture_output=True, text=True, timeout=30)
                            report = json.loads(status_proc.stdout)
                            require(report.get("sessionId") == item["sessionId"]
                                    and report.get("deviceKey") == item["deviceKey"]
                                    and report.get("registryState") == item["state"]
                                    and report.get("operationInProgress") is None,
                                    "prebooted reservation ownership or lifecycle state changed")
                            cmd = (["xcrun", "simctl", "shutdown", item["udid"]] if item["platform"] == "ios"
                                   else ["adb", "-s", item["serial"], "emu", "kill"])
                            command(cmd, self.workspace, 60)
                            deadline = time.monotonic() + 15
                            while not self.device_shutdown(item) and time.monotonic() < deadline:
                                time.sleep(0.5)
                            require(self.device_shutdown(item), "prebooted simulator shutdown not confirmed")
                    command(argv, self.workspace, 90)
                    require(self.device_shutdown(item), "shutdown not confirmed")
                    record.update(status="passed", note="reservation released and simulator shut down")
                except (Invalid, OSError, KeyError, subprocess.SubprocessError, ValueError) as exc:
                    record.update(status="failed", note=str(exc))
            remaining = [s["sessionId"] for s in self.registry() if self.owns_session(s)]
            result["remainingReservations"] = remaining
            if remaining or any(r["status"] != "passed" for r in result["sessions"]):
                result["status"] = "failed"
            if any(s["platform"] == "ios" and self.owns_session(s) for s in sessions):
                if sys.platform == "darwin":
                    result["simulatorApp"] = self.quit_simulator_app()
                else:
                    result["simulatorApp"] = "not applicable on this host"
        except (Invalid, OSError, KeyError, subprocess.SubprocessError, ValueError) as exc:
            result.update(status="failed", reason=str(exc))
        return result

    def device_shutdown(self, item):
        if item["platform"] == "ios":
            devices = json.loads(command(["xcrun", "simctl", "list", "devices", "-j"], self.workspace))
            matching = [d for group in devices["devices"].values() for d in group if d["udid"] == item["udid"]]
            require(len(matching) == 1, "cannot identify iOS simulator")
            return matching[0]["state"] == "Shutdown"
        serial = item.get("serial")
        require(serial and serial.startswith("emulator-"), "cannot identify Android virtual device")
        rows = command(["adb", "devices"], self.workspace).splitlines()
        matching = [row.split() for row in rows if row.startswith(serial + "\t")]
        if not matching:
            return True
        require(matching[0][1] == "device", "Android emulator is not queryable")
        avd = command(["adb", "-s", serial, "emu", "avd", "name"], self.workspace).splitlines()[0]
        require(avd == item["deviceKey"].rsplit("/", 1)[-1], "Android emulator identity changed")
        return False

    def validate(self, name, path, data, descriptor):
        require(path == Path(descriptor["result"]).resolve(), "result is not the issued output path")
        refs = [self.ref(path)]
        platforms = set(self.state["platforms"])
        if name == "build":
            require(data.get("schemaVersion") == 1 and data.get("mode") == "build" and
                    data.get("runId") == descriptor["runId"] and data.get("projectRoot") == str(self.workspace),
                    "invalid build identity")
            require(data.get("status") == "passed" and data.get("finishedAt"), "build did not finish successfully")
            require(set(data.get("requestedPlatforms", [])) == platforms, "requested build platform mismatch")
            source = data.get("source", {})
            attempt = self.step(name)["attempts"][-1]
            dirty = attempt.get("dirtyBuild", False)
            require(source.get("revision") == self.state["commit"] and source.get("dirty") is dirty
                    and not source.get("revisionChangedDuringRun"), "not a build of the selected commit")
            require(not (data.get("trackedChanges") or {}).get("changedDuringRun"),
                    "tracked files changed during build")
            if dirty:
                require(attempt.get("dirtyPaths") == attempt.get("dirtyPathsAfter") and self.build_preflight(),
                        "approved non-product files or rediscovery configuration changed during build")
            require(set(data["platforms"]) == platforms, "build platform mismatch")
            for entry in data["platforms"].values():
                require(entry.get("status") == "passed" and entry.get("provenance", {}).get("consistent") is True
                        and (dirty or entry.get("provenance", {}).get("cleanRevisionBuild") is True)
                        and entry.get("provenance", {}).get("revision") == self.state["commit"],
                        "platform build provenance is not clean")
                require(any(a.get("status") == "passed" and a.get("preservedPath")
                            and (a.get("evidence", {}).get("sha256") or a.get("evidence", {}).get("manifestSha256"))
                            for a in entry.get("artifacts", [])), "no validated build artifact")
            if not dirty:
                require(not self.build_preflight(), "workspace became dirty during build")
        elif name == "simulator":
            require(data.get("schemaVersion") == 1 and data.get("kind") == "simulator-result"
                    and data.get("mode") == "prepare" and data.get("runId") == descriptor["runId"]
                    and data.get("projectRoot") == str(self.workspace), "invalid simulator identity")
            require(data.get("status") == "passed" and data.get("finishedAt")
                    and set(data["platforms"]) == platforms and set(data.get("requestedPlatforms", [])) == platforms,
                    "simulator preparation incomplete")
            build = self.output("build")
            source = data["input"]
            require(Path(source["buildResult"]).resolve() == build and source["buildResultSha256"] == sha(build)
                    and source["buildRunId"] == read(build)["runId"], "simulator build binding mismatch")
            build_data = read(build)
            for platform, entry in data["platforms"].items():
                artifact = entry["artifact"]
                require(entry["status"] == "passed" and entry["session"]["sessionId"]
                        and entry["session"]["state"] == "ready"
                        and artifact["buildRunId"] == source["buildRunId"]
                        and artifact.get("provenance", {}).get("revision") == self.state["commit"],
                        "simulator session/artifact mismatch")
                digest_key = "manifestSha256" if platform == "ios" else "sha256"
                matches = [a for a in build_data["platforms"][platform]["artifacts"]
                           if a.get("status") == "passed" and a.get("id") == artifact["id"]
                           and a.get("type") == artifact["type"]
                           and a.get("preservedPath") == artifact["preservedPath"]
                           and a.get("evidence", {}).get(digest_key) == artifact.get(digest_key)
                           and artifact.get(digest_key)]
                require(len(matches) == 1, "simulator artifact hash does not match recorded build")
        elif name == "verify":
            require(data.get("schemaVersion") == 1 and data.get("status") in
                    ("passed", "blocked", "cleanup_failed"), "invalid verification result")
            require(Path(data["simulatorResult"]).resolve() == self.output("simulator"),
                    "verification simulator mismatch")
            require(set(data["platforms"]) == platforms, "verification platform mismatch")
            plan = data.get("plan", {})
            require(plan.get("spec") == self.state["spec"]["path"]
                    and plan.get("provenance", {}).get("specSha256") == self.state["spec"]["sha256"],
                    "verification spec mismatch")
            plan_file = read(path.parent / "verification-plan.json")
            require(plan_file.get("provenance") == plan["provenance"]
                    and plan_file == read(self.check_ref(self.state["verificationPlan"]["plan"])),
                    "verification plan mismatch")
            for filename in ("verification-plan.json", "events.jsonl"):
                refs.append(self.ref(path.parent / filename))
            if data.get("report", {}).get("generation") == "passed":
                refs.append(self.ref(path.parent / "report.html"))
        elif name == "cleanup":
            require(data.get("schemaVersion") == 1 and data.get("status") == "passed",
                    "cleanup not confirmed")
        elif name == "review":
            require(data.get("schemaVersion") == 1 and data.get("kind") == "evidence-review",
                    "invalid review schema")
            inputs = data["input"]
            require(inputs["spec"] == self.state["spec"]["path"]
                    and inputs["specSha256"] == self.state["spec"]["sha256"]
                    and inputs["runs"] == [self.output("verify").parent.name]
                    and set(inputs["platforms"]) == platforms, "review input mismatch")
            build_id = read(self.output("build"))["runId"]
            sim = read(self.output("simulator"))
            for platform in platforms:
                artifact = sim["platforms"][platform]["artifact"]
                require(inputs["build"][platform] == {"buildRunId": build_id,
                        "artifactSha256": artifact.get("manifestSha256") or artifact["sha256"]},
                        "review build mismatch")
            dry = json.loads(command([*descriptor["finalizeCommand"], "--dry-run"], self.workspace, 60))
            require(dry.get("status") == "valid" and dry.get("requirements") ==
                    {r["id"]: r["overall"] for r in data["requirements"]}, "review validation failed")
            require(read(path.parent / "claims.json")["claims"] == data["claims"],
                    "finalized claims differ from original claims")
            for filename, key in (("evidence-index.json", "indexSha256"), ("claims.json", "claimsSha256")):
                ref = self.ref(path.parent / filename)
                require(ref["sha256"] == data[key], "review source hash mismatch")
                refs.append(ref)
        elif name == "decisions":
            require(data.get("schemaVersion") == 1 and data.get("reviewSha256") == sha(self.output("review"))
                    and isinstance(data.get("decisions"), list), "decisions not bound to current review")
        elif name == "report":
            require(data.get("reviewSha256") == sha(self.output("review"))
                    and data.get("decisionsSha256") == sha(self.output("decisions")),
                    "report source hash mismatch")
            report = self.ref(path.parent / "report.html")
            require(report["sha256"] == data["reportSha256"], "report HTML hash mismatch")
            command(descriptor["validateCommand"], self.workspace, 120)
            if not data.get("fallback"):
                semantic = path.parent / "semantic-review.json"
                review = read(semantic)
                require(review.get("reportSha256") == report["sha256"]
                        and review.get("reviewerIndependent") is True and review.get("status") == "passed"
                        and review.get("issues") == []
                        and isinstance(review.get("advisories"), list)
                        and isinstance(review.get("limitations"), list),
                        "editorial report lacks independent semantic approval; use Stage 5 fallback")
                refs.append(self.ref(semantic))
            refs.insert(1, report)
            self.state["attention"] = self.attention(path.parent)
            self.state["featureReportFallback"] = bool(data.get("fallback"))
        return refs

    def plan_preflight(self, data, descriptor):
        require(data.get("schemaVersion") == 1 and data.get("status") == "complete",
                "verification planning did not complete")
        path = self.file(data["plan"])
        context = self.file(data["context"]) if data.get("context") else None
        plan = read(path)
        require(plan.get("spec") == self.state["spec"]["path"]
                and plan.get("provenance", {}).get("specSha256") == self.state["spec"]["sha256"],
                "verification plan does not match approved specification")
        argv = self.script("verify-feature", "plan.py", "validate", "--execution", "--plan",
                           str(path), "--platform", descriptor["platform"])
        if context:
            argv += ["--context", str(context)]
        command(argv, self.workspace, 30)
        import shutil
        tool = data.get("tool") or "agent-device"
        require(isinstance(tool, str) and shutil.which(tool), "Agent Device executable unavailable")
        refs = [self.ref(path)]
        if context:
            refs.append(self.ref(context))
        self.state["verificationPlan"] = {"plan": refs[0], "context": refs[1] if context else None,
                                          "tool": tool}
        self.size_verify_budget(plan)
        return refs

    def size_verify_budget(self, plan):
        """Replace a default verify budget with one sized to the plan (explicit budgets are kept)."""
        verify = self.step("verify")
        if not verify.get("tokensBudgetDefault") or not self.enforce_tokens():
            return
        objectives = len(plan.get("objectives") or [])
        platforms = len(self.state["platforms"])
        sized = max(1, objectives) * platforms * VERIFY_TOKENS_PER_OBJECTIVE
        if self.state["budgets"].get("tokensDefault"):
            self.state["budgets"]["tokens"] += sized - verify["tokensBudget"]
        verify["tokensBudget"] = sized
        verify["tokensBudgetBasis"] = (f"{objectives} objectives x {platforms} platforms x "
                                       f"{VERIFY_TOKENS_PER_OBJECTIVE} cache-weighted tokens")

    def discovery(self, name, data, descriptor):
        require(data.get("schemaVersion") == 1 and data.get("status") == "complete",
                "discovery did not complete")
        require(isinstance(data.get("validationResults"), list) and data["validationResults"],
                "discovery must provide explicit validation runs")
        config_prefix = ".development/build/" if name == "build" else ".development/simulator/"
        files = {}
        for path in data.get("changedFiles", []):
            require(isinstance(path, str) and path.startswith(config_prefix)
                    and ".." not in Path(path).parts, "rediscovery changed a file outside its configuration")
            files[path] = sha(self.file(self.workspace / path))
        refs = []
        for value in data["validationResults"]:
            path = self.file(value)
            doc = read(path)
            require(doc.get("schemaVersion") == 1 and doc.get("projectRoot") == str(self.workspace)
                    and doc.get("status") == "passed" and doc.get("runId") == path.parent.name
                    and path.parent.name.startswith(descriptor["runId"] + "-"),
                    "invalid rediscovery validation run")
            expected = "build-result.json" if name == "build" else "simulator-result.json"
            require(path.name == expected, "wrong rediscovery result kind")
            refs.append(self.ref(path))
            if name == "simulator":
                require(doc.get("input", {}).get("buildResultSha256") == sha(self.output("build")),
                        "discovery simulator run used a different build")
                self.state.setdefault("discoverySimulatorRuns", []).append(doc["runId"])
        self.state.setdefault("rediscoveryFiles", {}).update(files)
        self.step(name).pop("discoveryPending", None)
        if name == "simulator":
            cleanup = self.cleanup()
            self.state.setdefault("discoveryCleanup", []).append(cleanup)
            require(cleanup["status"] == "passed", "rediscovery simulator cleanup failed")
        return refs

    def record(self, owner, name, ticket, result, tokens=None, no_open=False):
        self.owner(owner)
        require(self.state["status"] == "running", "pipeline is not running")
        step = self.step(name)
        require(step["status"] == "running", "step is not running")
        attempt = step["attempts"][-1]
        descriptor = attempt["descriptor"]
        require(ticket == descriptor["ticket"], "stale step ticket")
        require(not attempt.get("process"), "runner is still active")
        require(tokens is None or type(tokens) is int and tokens >= 0, "invalid token usage")
        self.check_inputs(name)
        path = self.file(result)
        require(path == Path(descriptor["result"]).resolve(), "result is not the issued output path")
        data = read(path)
        attempt["tokens"] = tokens
        if reason := self.budget_reason(name):
            self.stop(owner, reason, no_open=no_open)
            return {"status": "stopped", "reason": reason}
        if descriptor.get("phase") == "plan":
            if data.get("status") != "complete":
                attempt.update(finishedAt=time.time(), status="blocked", outputs=[self.ref(path)])
                self.stop(owner, "verification preflight blocked: " + str(data.get("reason", "no valid plan")),
                          no_open=no_open)
                return {"status": "stopped"}
            refs = self.plan_preflight(data, descriptor)
            attempt.update(status="planned", finishedAt=time.time(), outputs=[self.ref(path), *refs])
            step["status"] = "pending"
            self.persist()
            self.event(name, "planned", "Verification plan validated before simulator preparation")
            return {"status": "planned"}
        if descriptor.get("phase") == "rediscovery":
            refs = self.discovery(name, data, descriptor)
            attempt.update(status="rediscovered", finishedAt=time.time(), outputs=[self.ref(path), *refs])
            step["status"] = "pending"
            self.persist()
            self.event(name, "rediscovered", "Discovery recorded; one retry permitted")
            return {"status": "rediscovered"}
        # A real stage failure is distinct from a malformed or misbound result.
        if name in ("build", "simulator", "cleanup") and data.get("status") != "passed":
            require(data.get("schemaVersion") == 1 and isinstance(data.get("status"), str)
                    and data["status"] not in ("running", "pending"), "invalid failure result")
            if name in ("build", "simulator"):
                require(data.get("runId") == descriptor["runId"]
                        and data.get("projectRoot") == str(self.workspace), "failure result identity mismatch")
            attempt.update(finishedAt=time.time(), status=data["status"], outputs=[self.ref(path)])
            categories = [p.get("failureCategory") or p.get("status") for p in data.get("platforms", {}).values()]
            rediscover = (name in ("build", "simulator") and
                          (data["status"] == "rediscovery_required" or "rediscovery_required" in categories)
                          and "install_signature_conflict" not in categories
                          and not step.get("rediscoveryUsed"))
            if rediscover:
                if name == "simulator":
                    cleanup = self.cleanup()
                    self.state.setdefault("discoveryCleanup", []).append(cleanup)
                    if cleanup["status"] != "passed":
                        self.stop(owner, "cleanup before simulator rediscovery failed", no_open=no_open)
                        return {"status": "stopped"}
                step.update(status="pending", rediscoveryUsed=True, discoveryPending=str(path))
                self.persist()
                self.event(name, "rediscovery_required", "One discovery handoff permitted")
                return {"status": "rediscovery_required"}
            reason = f"{name}: {data['status']}" + (f" ({', '.join(str(c) for c in categories)})" if categories else "")
            self.stop(owner, reason, no_open=no_open)
            return {"status": "stopped", "reason": reason}
        if name == "verify" and (data.get("interrupted") or data.get("error")
                                  or set(data.get("platforms", {})) != set(self.state["platforms"])):
            require(data.get("schemaVersion") == 1 and Path(data["simulatorResult"]).resolve() ==
                    self.output("simulator"), "verification failure identity mismatch")
            attempt.update(finishedAt=time.time(), status="blocked", outputs=[self.ref(path)])
            self.stop(owner, "verification did not complete all requested platforms",
                      interrupted=bool(data.get("interrupted")), no_open=no_open)
            return {"status": self.state["status"]}
        refs = self.validate(name, path, data, descriptor)
        if name == "decisions":
            require(attempt.get("internalResultSha256") == sha(path) and self.state.get("decisionCarryForward") is not None,
                    "decisions must be generated by the deterministic carry-forward step")
        if name == "cleanup":
            require(attempt.get("internalResultSha256") == sha(path), "cleanup must run through the driver")
        attempt.update(finishedAt=time.time(), tokens=tokens, status="passed", outputs=refs,
                       stageResultStatus=data.get("status", "finalized"))
        step.update(status="passed", outputs=refs)
        self.persist()
        self.event(name, "passed", f"{name} recorded")
        if name == "report":
            return {**self.next(owner, no_open=no_open), "step": name, "outputs": refs}
        return {"status": "recorded", "step": name, "outputs": refs}

    def stop_request(self, descriptor):
        """Reason an adapter recorded before ending this ticket's runner, if any (consumed once)."""
        path = self.folder / "stop-request.json"
        try:
            data = read(path)
        except (OSError, ValueError):
            return None
        if data.get("ticket") != descriptor.get("ticket") or not isinstance(data.get("reason"), str):
            return None
        path.unlink()
        return data["reason"][:500]

    def stop(self, owner, reason, interrupted=False, step=None, no_open=False):
        self.owner(owner)
        require(self.state["status"] == "running", "pipeline is not running")
        active = self.active() or step
        outcome = "interrupted" if interrupted else "stopped"
        if active:
            record = self.step(active)
            record["status"] = "interrupted" if interrupted else "failed"
            if record["attempts"]:
                attempt = record["attempts"][-1]
                attempt.setdefault("finishedAt", time.time())
                attempt.setdefault("status", outcome)
        next_action = "Resolve the recorded blocker, then resume."
        if "install_signature_conflict" in reason:
            next_action = "Manually resolve the differently signed app on the reserved virtual device; the pipeline will not uninstall it."
        elif "dirty workspace" in reason:
            next_action = "Use a clean checkout of the selected implementation commit. Preserve existing user changes."
        elif "budget" in reason:
            next_action = "Review the exhausted budget before starting another run; no automatic retry."
        self.state["stop"] = {"step": active, "reason": reason, "nextAction": next_action}
        # Cleanup is a safety action, not a retry. It has its own bounded commands.
        if self.simulator_ids() and self.step("cleanup")["status"] != "passed":
            cleanup = self.cleanup()
            path = self.folder / ("stop-cleanup-" + uuid.uuid4().hex[:8] + ".json")
            save(path, cleanup)
            self.state.setdefault("stopCleanup", []).append(self.ref(path))
            self.state["cleanupOnStop"] = cleanup
            self.event("cleanup", cleanup["status"], "Emergency cleanup completed")
        self.state["status"] = outcome
        self.state["finishedAt"] = time.time()
        self.persist()
        report = self.render(no_open)
        self.event(active, outcome, reason, report=report)
        return report

    def resume(self, takeover=False, no_open=False):
        require(self.state["status"] != "finished", "pipeline already finished")
        if self.state["status"] == "running":
            require(takeover, "active owner exists; use --takeover only after the former driver has stopped")
            active = self.active()
            if active:
                attempt = self.step(active)["attempts"][-1]
                process = attempt.get("process")
                if process:
                    identity = self.process_identity(process["pid"])
                    if identity and identity == process["identity"]:
                        require(os.getpgid(process["pid"]) == process["pid"],
                                "previous runner process group changed")
                        os.killpg(process["pid"], signal.SIGTERM)
                        deadline = time.monotonic() + 60
                        while self.process_identity(process["pid"]) == identity and time.monotonic() < deadline:
                            time.sleep(0.25)
                        require(self.process_identity(process["pid"]) != identity,
                                "previous runner is still alive after termination; resolve before resume")
                    elif not process["identity"]:
                        try:
                            os.kill(process["pid"], 0)
                        except ProcessLookupError:
                            pass
                        else:
                            raise Invalid("cannot establish prior runner identity; resolve before resume")
                attempt.pop("process", None)
            self.stop(self.state["owner"], "previous driver interrupted", interrupted=True, no_open=True)
        require(self.state["status"] in ("stopped", "interrupted"), "not resumable")
        if self.state.get("cleanupOnStop", {}).get("status") == "failed":
            cleanup = self.cleanup()
            self.state["cleanupOnStop"] = cleanup
            self.persist()
            require(cleanup["status"] == "passed", "outstanding cleanup must be resolved before resume")
        self.check_ref(self.state["spec"])
        for name in STEPS:
            record = self.step(name)
            if record["status"] == "passed":
                for ref in record["outputs"]:
                    self.check_ref(ref)
        # Simulator reservations are ephemeral. If verification did not complete,
        # a released simulator result cannot be reused; keep its history but prepare again.
        if self.step("simulator")["status"] == "passed" and self.step("verify")["status"] != "passed":
            for name in ("simulator", "verify", "cleanup"):
                record = self.step(name)
                record.update(status="pending", outputs=[])
                record.pop("discoveryPending", None)
            self.event("simulator", "invalidated", "Prepared sessions were released; fresh preparation required")
        for name in STEPS:
            record = self.step(name)
            if record["status"] in ("failed", "interrupted", "running"):
                record["status"] = "pending"
        self.state.setdefault("stops", []).append(self.state["stop"])
        self.state.update(status="running", stop=None, owner=uuid.uuid4().hex, resumedAt=time.time())
        self.state.pop("finishedAt", None)
        self.state.pop("pipelineReport", None)
        self.persist()
        self.event(None, "running", "Pipeline resumed with a new owner")
        return {"status": "running", "owner": self.state["owner"],
                "watch": self.cli("watch", "--pipeline-id", self.ident)}

    def usage_table(self, e):
        """One row per model worker: what it did and what it cost, from its own returned usage."""
        rows, total = [], {"turns": 0, "writes": 0, "reads": 0, "output": 0, "tokens": 0, "cost": 0.0}
        for name in STEPS:
            for attempt in self.step(name)["attempts"]:
                for w in attempt.get("workers", []):
                    u = w.get("usage") or {}
                    cells = {"turns": w.get("turns"), "writes": u.get("cache_creation_input_tokens"),
                             "reads": u.get("cache_read_input_tokens"), "output": u.get("output_tokens"),
                             "tokens": w.get("tokens"), "cost": w.get("costUsd")}
                    for k, v in cells.items():
                        if isinstance(v, (int, float)):
                            total[k] += v
                    cost = f"${cells['cost']:.3f}" if isinstance(cells["cost"], (int, float)) else "–"
                    rows.append("<tr>" + "".join(f"<td>{e(v)}</td>" for v in (
                        name, w["role"], w.get("objective") or "", cells["turns"] if cells["turns"] is not None else "–",
                        cells["writes"] if cells["writes"] is not None else "–",
                        cells["reads"] if cells["reads"] is not None else "–",
                        cells["output"] if cells["output"] is not None else "–",
                        cells["tokens"] if cells["tokens"] is not None else "not measured", cost)) + "</tr>")
        if not rows:
            return ""
        rows.append("<tr><th>Total</th><th></th><th></th>" + "".join(
            f"<th>{e(total[k])}</th>" for k in ("turns", "writes", "reads", "output", "tokens"))
            + f"<th>${total['cost']:.3f}</th></tr>")
        return ("<h2>Model usage by worker</h2><p>Each row is one fresh model session. Weighted tokens count input, "
                "cache writes and output in full and cache reads at 10%; raw counts are shown beside them.</p>"
                "<table><thead><tr><th>Step</th><th>Worker</th><th>Objective</th><th>Turns</th><th>Cache writes</th>"
                "<th>Cache reads</th><th>Output</th><th>Weighted</th><th>Cost</th></tr></thead><tbody>"
                + "".join(rows) + "</tbody></table>")

    def render(self, no_open=False):
        e = lambda value: html.escape(str(value))
        s = self.state
        rows = []
        for name in STEPS:
            step = self.step(name)
            attempts = step["attempts"]
            duration = sum(max(0, (a.get("finishedAt") or time.time()) - a["startedAt"]) for a in attempts)
            usage = [a.get("tokens") for a in attempts]
            tokens = str(sum(usage)) if usage and all(v is not None for v in usage) else "not measured"
            outputs = {r["path"]: r for a in attempts for r in a.get("outputs", [])}
            outputs.update({r["path"]: r for r in step["outputs"]})
            links = " ".join(f'<a href="{e(Path(self.root / r["path"]).as_uri())}">{e(Path(r["path"]).name)}</a>'
                             for r in outputs.values())
            verdict = attempts[-1].get("stageResultStatus") if attempts else None
            display_status = step["status"] + (f" (stage: {verdict})" if verdict and verdict != step["status"] else "")
            rows.append(f"<tr><td>{e(name)}</td><td>{e(display_status)}</td><td>{duration:.1f}s</td>"
                        f"<td>{tokens}</td><td>{len(attempts)}</td><td>{links}</td></tr>")
        stop = s.get("stop") or {}
        next_action = shlex.join(self.cli("resume", "--pipeline-id", self.ident))
        feature = ""
        if self.step("report")["status"] == "passed":
            target = self.output("report", 1)
            feature = f'<p><a href="{e(target.as_uri())}">Open feature report / Your attention</a></p>'
            if s.get("featureReportFallback"):
                feature += "<p>Deterministic Stage 5 fallback; no independent editorial approval claimed.</p>"
            counts = s.get("attention", {})
            feature += "<p>" + " · ".join(f"{e(k.replace('_', ' '))}: {e(v)}" for k, v in counts.items()) + "</p>"
        cleanup = self.step("cleanup")
        cleanup_detail = read(self.output("cleanup")) if cleanup["status"] == "passed" else s.get(
            "cleanupOnStop", cleanup["status"])
        carried = s.get("decisionCarryForward", {})
        measured = self.spent_tokens()
        accounting = f"Elapsed: {self.elapsed():.1f}s · measured tokens: {measured} (cache reads at 10%; unmeasured steps excluded)"
        if not self.enforce_tokens():
            accounting += " · token budgets not enforced (measure-only)"
        usage_section = self.usage_table(e)
        config_note = ("Build used rediscovered configuration; application commit unchanged; not a clean-tree build."
                       if s.get("rediscoveryFiles") else "")
        if s.get("frameworkChanges"):
            config_note += " Build checkout contains pinned orchestration/documentation changes; not a clean-tree build."
        path = self.folder / "pipeline-report.html"
        path.write_text(f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Pipeline {e(self.ident)}</title>
<style>body{{font:16px system-ui,sans-serif;max-width:1050px;margin:48px auto;padding:0 20px;color:#202933}}
table{{border-collapse:collapse;width:100%}}td,th{{padding:12px;border-bottom:1px solid #ddd;text-align:left}}
code,pre{{white-space:pre-wrap;overflow-wrap:anywhere}}a{{color:#1558a0}}h1{{margin-bottom:0}}</style>
<h1>Pipeline {e(s['status'])}</h1><p>{e(self.ident)} · {e(s['spec']['path'])}</p>
<p>Implementation commit: <code>{e(s['commit'] or 'not established')}</code></p>
<p>{e(stop.get('step') or '')} {e(stop.get('reason') or '')}</p>
<p>{e(accounting)}</p><p>{e(config_note)}</p>
{f'<p>{e(stop.get("nextAction", ""))}</p><p>Resume: <code>{e(next_action)}</code></p>' if stop else ''}{feature}
<h2>How the run went</h2><table><thead><tr><th>Step</th><th>Status</th><th>Time</th><th>Tokens (cache reads at 10%)</th>
<th>Attempts</th><th>Outputs</th></tr></thead><tbody>{''.join(rows)}</tbody></table>
{usage_section}
<h2>Decisions carry-forward</h2><pre>{e(json.dumps(carried, indent=2))}</pre>
<h2>Cleanup</h2><pre>{e(json.dumps(cleanup_detail, indent=2))}</pre></html>""", encoding="utf-8")
        self.state["pipelineReport"] = {"path": str(path), "sha256": sha(path), "outcome": s["status"]}
        self.persist()
        if not no_open:
            try:
                open_path(path)
                self.state["browser"] = "requested"
            except (Invalid, OSError, subprocess.SubprocessError) as exc:
                self.state["browser"] = f"failed: {exc}"
            self.persist()
        return str(path)


def watch(pipeline):
    path = pipeline.folder / "events.jsonl"
    offset = 0
    started = read(pipeline.path)["startedAt"]
    while True:
        if path.exists():
            with path.open("rb") as handle:
                handle.seek(offset)
                while line := handle.readline():
                    if not line.endswith(b"\n"):
                        break
                    offset = handle.tell()
                    event = json.loads(line)
                    step = event.get("step")
                    prefix = f"{STEPS.index(step)+1}/8 {step}" if step in STEPS else "pipeline"
                    message = " ".join(str(event.get("message", "")).split())[:250]
                    elapsed = max(0, event.get("time", time.time()) - started)
                    print(f"{prefix:20} {event.get('status', event.get('type', '')):18} "
                          f"{int(elapsed)//60:02d}:{int(elapsed)%60:02d} {message}", flush=True)
        state = read(pipeline.path)
        if state["status"] in ("finished", "stopped", "interrupted") and state.get("pipelineReport", {}).get("outcome") == state["status"]:
            print(f"{state['status']}: {pipeline.folder / 'pipeline-report.html'}", flush=True)
            return
        time.sleep(0.5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=ROOT)
    sub = parser.add_subparsers(dest="action", required=True)
    init = sub.add_parser("init")
    init.add_argument("--spec", required=True)
    init.add_argument("--platform", choices=("all", *PLATFORMS), required=True)
    init.add_argument("--pipeline-id", default="pipe-" + uuid.uuid4().hex[:12])
    init.add_argument("--from-commit", required=True, help="existing implementation commit to build and verify")
    init.add_argument("--workspace", type=Path)
    init.add_argument("--open-terminal", action="store_true")
    init.add_argument("--seconds", type=int)
    init.add_argument("--tokens", type=int)
    init.add_argument("--step-tokens", action="append", default=[], metavar="STEP=COUNT")
    init.add_argument("--measure-only", action="store_true",
                      help="record every worker's tokens and cost but never stop on token budgets")
    for name in ("next", "record", "status", "resume", "stop", "report", "watch", "run", "advance"):
        p = sub.add_parser(name)
        p.add_argument("--pipeline-id", required=True)
        if name in ("next", "record", "stop", "run", "advance"):
            p.add_argument("--owner", required=True)
        if name in ("record", "run"):
            p.add_argument("--step", required=True, choices=STEPS)
            p.add_argument("--ticket", required=True)
        if name == "record":
            p.add_argument("--result", required=True)
            p.add_argument("--tokens", type=int)
            p.add_argument("--advance", action="store_true")
        if name == "stop":
            p.add_argument("--reason", required=True)
            p.add_argument("--interrupted", action="store_true")
        if name in ("next", "record", "run", "stop", "report", "resume", "advance"):
            p.add_argument("--no-open", action="store_true")
        if name == "resume":
            p.add_argument("--takeover", action="store_true")
        if name == "run":
            p.add_argument("--scenario")
            p.add_argument("--context")
    args = parser.parse_args()
    try:
        p = Pipeline(args.project, args.pipeline_id)
        if args.action == "init":
            overrides = {}
            for entry in args.step_tokens:
                name, sep, value = entry.partition("=")
                require(sep and name in STEPS and name not in overrides, "invalid or duplicate --step-tokens")
                overrides[name] = int(value)
            result = p.initialize(args.spec, PLATFORMS if args.platform == "all" else (args.platform,),
                                  args.from_commit, args.seconds, args.tokens, args.workspace, overrides,
                                  args.measure_only)
            if args.open_terminal and sys.platform == "darwin":
                line = shlex.join(result["watch"])
                try:
                    command(["osascript", "-e", "tell application \"Terminal\" to do script " +
                             json.dumps(line)], p.root, 15)
                    result["terminal"] = "requested"
                except Invalid as exc:
                    result["terminal"] = str(exc)
        elif args.action == "watch":
            watch(p)
            return 0
        elif args.action == "status":
            result = {k: v for k, v in read(p.path).items() if k != "owner"}
        else:
            with p.lock():
                if args.action == "next":
                    result = p.next(args.owner, args.no_open)
                elif args.action == "advance":
                    result = p.advance(args.owner, args.no_open)
                elif args.action == "record":
                    result = p.record(args.owner, args.step, args.ticket, args.result, args.tokens, args.no_open)
                    if args.advance and p.state["status"] == "running":
                        result = p.advance(args.owner, args.no_open)
                elif args.action == "stop":
                    report = p.stop(args.owner, args.reason, args.interrupted, no_open=args.no_open)
                    result = {"status": p.state["status"], "report": report}
                elif args.action == "report":
                    result = {"report": p.render(args.no_open)}
                elif args.action == "resume":
                    result = p.resume(args.takeover, args.no_open)
                elif args.action == "run":
                    result = p.run(args.owner, args.step, args.ticket, args.scenario, args.context, args.no_open)
        print(json.dumps(result, indent=2))
        return 0
    except (Invalid, OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as exc:
        print(json.dumps({"status": "invalid", "reason": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
