#!/usr/bin/env python3
"""simulator-runner: deterministic virtual-device preparation for validated build artifacts.

Python standard library only (3.10+). Makes no model calls and imports no other skill or runner.
Consumes an explicitly selected Stage 1 build-result.json, verifies the preserved artifact, reserves
an exact local Android emulator (AVD) or iOS simulator (UDID) in a per-user host-wide registry,
boots it if needed, installs the artifact preserving app data, launches it and records bounded
readiness evidence in <project>/.development/runs/<run-id>/simulator-result.json.

    python3 simulator_runner.py prepare --project <root> --build-result <path> --platform android|ios|all
                                        [--profile NAME] [--artifact ID] [--avd NAME] [--udid UDID]
                                        [--check] [--run-id ID] [--update-validation] [--quiet]
    python3 simulator_runner.py list [--all]
    python3 simulator_runner.py status --session ID
    python3 simulator_runner.py release --session ID [--shutdown]
    python3 simulator_runner.py recover --session ID [--confirm] [--shutdown]

Omitting the subcommand means `prepare`. Exit codes: 0 passed; 1 failed or partial; 2 invalid input,
blocked or refused; 3 rediscovery required; 130 interrupted. A passed platform means a ready device
session, not feature verification. See ../REFERENCE.md for the full contract.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import datetime as dt
import fcntl
import getpass
import hashlib
import json
import math
import os
import platform as host_platform
import plistlib
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
CONFIG_RELATIVE = Path(".development/simulator/config.json")
RUNS_RELATIVE = Path(".development/runs")
RESULT_NAME = "simulator-result.json"
HOME_ENV = "SIMULATOR_RUNNER_HOME"
DEFAULT_HOME = "~/.development/simulator"

EXIT_PASSED, EXIT_FAILED, EXIT_INVALID, EXIT_REDISCOVER, EXIT_INTERRUPTED = 0, 1, 2, 3, 130
EXIT_BY_STATUS = {"passed": 0, "partial": 1, "failed": 1, "blocked": 2, "rediscovery_required": 3, "interrupted": 130}

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
PLATFORM_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
SESSION_RE = re.compile(r"^ses-[0-9a-f]{32}$")
AVD_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
UDID_RE = re.compile(r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$")
VERSION_RE = re.compile(r"^\d+(\.\d+){0,2}$")

ADAPTER_ARTIFACT = {"android-emulator": "android-apk", "ios-simulator": "ios-simulator-app"}
ADAPTER_TOOLS = {"android-emulator": ("adb", "emulator"), "ios-simulator": ("xcrun",)}
DEFAULT_TIMEOUTS = {"bootSeconds": 300, "installSeconds": 180, "launchSeconds": 60, "observeSeconds": 5,
                    "commandSeconds": 30}
ACTIVE_STATES = ("preparing", "ready", "recovery_required")
# Emulator arguments that would reset, replace or redirect user data, or that the runner manages itself.
FORBIDDEN_EMULATOR_ARGS = ("-wipe-data", "-initdata", "-data", "-sdcard", "-cache", "-snapshot", "-import-snapshot",
                           "-read-only", "-port", "-ports", "-avd", "-sysdir", "-system", "-vendor")
EMULATOR_PORTS = range(5554, 5684, 2)
MAX_CAPTURE = 8 * 1024 * 1024
LOG_TAIL_CHARS = 2000
TERMINATE_GRACE_SECONDS = 5
REGISTRY_LOCK_TIMEOUT = 30.0


def poll_seconds() -> float:
    try:
        value = float(os.environ.get("SIMULATOR_RUNNER_POLL_SECONDS", "2"))
        if math.isfinite(value) and value > 0:
            return value
    except ValueError:
        pass
    return 2.0


# --------------------------------------------------------------------------- utilities


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def directory_manifest(path: Path) -> tuple[str, int]:
    """Stage 1 v1 tree manifest: sorted relative path, kind, size and content hash (symlinks by target)."""
    lines, count = [], 0
    for current, dirs, files in os.walk(path, followlinks=False):
        dirs.sort()
        base = Path(current)
        for name in sorted(files + [d for d in dirs if (base / d).is_symlink()]):
            entry = base / name
            rel = entry.relative_to(path).as_posix()
            if entry.is_symlink():
                lines.append(f"L\t{rel}\t{os.readlink(entry)}")
            else:
                lines.append(f"F\t{rel}\t{entry.stat().st_size}\t{sha256_file(entry)}")
            count += 1
    return sha256_text("\n".join(lines)), count


def atomic_write_json(path: Path, data: Any) -> None:
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def version_tuple(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", str(value))[:3]) or (0,)


def tail(text: str, chars: int = LOG_TAIL_CHARS) -> str:
    return text.strip()[-chars:]


def first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return ""


def is_within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def is_safe_relative(value: Any) -> bool:
    if not isinstance(value, str) or not value or "\x00" in value or value.startswith(("/", "~")):
        return False
    normalized = os.path.normpath(value)
    return normalized != ".." and not normalized.startswith("../")


def format_seconds(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 60}m{seconds % 60:02d}s" if seconds >= 60 else f"{seconds}s"


def pid_alive(pid: int | None) -> bool | None:
    if not isinstance(pid, int) or pid <= 0:
        return None
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None


CPU_TYPES = {0x0100000C: "arm64", 0x01000007: "x86_64", 12: "arm", 7: "i386"}
MACHO_PLATFORMS = {1: "macos", 2: "ios", 3: "tvos", 4: "watchos", 6: "maccatalyst", 7: "ios-simulator",
                   8: "tvos-simulator", 9: "watchos-simulator", 11: "visionos", 12: "visionos-simulator"}


def macho_slices(path: Path) -> list[dict]:
    """Architectures and LC_BUILD_VERSION platforms of a (possibly universal) Mach-O executable."""
    data = path.read_bytes()

    def thin(offset: int) -> dict:
        magic = struct.unpack_from("<I", data, offset)[0]
        if magic not in (0xFEEDFACF, 0xFEEDFACE):
            raise ValueError("not a little-endian Mach-O image")
        cputype, _, _, ncmds = struct.unpack_from("<iIII", data, offset + 4)
        cursor = offset + (32 if magic == 0xFEEDFACF else 28)
        found = None
        for _ in range(ncmds):
            cmd, size = struct.unpack_from("<II", data, cursor)
            if cmd == 0x32:
                found = MACHO_PLATFORMS.get(struct.unpack_from("<I", data, cursor + 8)[0], "unknown")
            cursor += size
        return {"arch": CPU_TYPES.get(cputype & 0xFFFFFFFF, hex(cputype & 0xFFFFFFFF)), "platform": found}

    magic_be = struct.unpack_from(">I", data, 0)[0]
    if magic_be in (0xCAFEBABE, 0xCAFEBABF):
        count, wide = struct.unpack_from(">I", data, 4)[0], magic_be == 0xCAFEBABF
        slices = []
        for i in range(count):
            fmt, size = (">iIQQI", 32) if wide else (">iIIII", 20)
            slices.append(thin(struct.unpack_from(fmt, data, 8 + i * size)[2]))
        return slices
    return [thin(0)]


def host_arch() -> str:
    machine = host_platform.machine().lower()
    return {"aarch64": "arm64", "amd64": "x86_64"}.get(machine, machine)


class PlatformFailure(Exception):
    """Ends one platform. unsafe=True means device state cannot be established as safe."""

    def __init__(self, status: str, category: str, message: str, unsafe: bool = False) -> None:
        super().__init__(message)
        self.status, self.category, self.message, self.unsafe = status, category, message, unsafe


class Refused(Exception):
    pass


# --------------------------------------------------------------------------- run context and native commands


class RunContext:
    def __init__(self, root: Path, run_id: str, run_dir: Path, quiet: bool) -> None:
        self.root, self.run_id, self.run_dir, self.quiet = root, run_id, run_dir, quiet
        self.logs_dir = run_dir / "logs"
        self.screens_dir = run_dir / "screenshots"
        self.events_path = run_dir / "execution.jsonl"
        self.interrupted = threading.Event()
        self._lock = threading.Lock()

    def emit(self, event_type: str, message: str | None = None, **fields: Any) -> None:
        record = {"schemaVersion": SCHEMA_VERSION, "runId": self.run_id, "timestamp": utc_now(), "type": event_type}
        record.update({k: v for k, v in fields.items() if v is not None})
        if message:
            record["message"] = message
        with self._lock:
            with open(self.events_path, "a", encoding="utf-8") as handle:
                handle.write(canonical(record) + "\n")
            if message and not self.quiet:
                scope = fields.get("platform") or "run"
                print(f"{time.strftime('%H:%M:%S')} [{scope}] {message}", file=sys.stderr, flush=True)

    def rel(self, path: Path) -> str:
        return path.relative_to(self.run_dir).as_posix()


class Outcome:
    def __init__(self, status: str, exit_code: int | None, stdout: str, stderr: str, duration_ms: int) -> None:
        self.status, self.exit_code, self.stdout, self.stderr, self.duration_ms = \
            status, exit_code, stdout, stderr, duration_ms

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    @property
    def combined(self) -> str:
        return (self.stdout + ("\n" + self.stderr if self.stderr.strip() else "")).strip()


def terminate_group(proc: subprocess.Popen) -> None:
    """Terminate only the process group the runner created for a bounded native command."""
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        proc.terminate()
    try:
        proc.wait(TERMINATE_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
        proc.wait()


class Native:
    """Bounded native tool invocations. Output goes to temporary files, never pipes, so daemons that
    inherit stdio (adb server, simulator services) cannot hold the runner past its deadline."""

    def __init__(self, platform: str, log_path: Path | None, interrupted: threading.Event | None,
                 default_timeout: float = DEFAULT_TIMEOUTS["commandSeconds"]) -> None:
        self.platform, self.log_path, self.default_timeout = platform, log_path, default_timeout
        self.interrupted = interrupted or threading.Event()
        self.steps: list[dict] = []
        self.calls: list[list[str]] = []

    def run(self, argv: list[str], step: str, timeout: float | None = None, deadline: float | None = None,
            record: bool = False, stdout_path: Path | None = None, env: dict | None = None,
            cwd: Path | None = None) -> Outcome:
        limit = self.default_timeout if timeout is None else timeout
        if deadline is not None:
            limit = max(0.5, min(limit, deadline - time.monotonic()))
        self.calls.append(list(argv))
        start = time.monotonic()
        if self.interrupted.is_set():
            return self._finish(argv, step, Outcome("interrupted", None, "", "not started; interrupted", 0), record)
        status = None
        with contextlib.ExitStack() as stack:
            out = stack.enter_context(open(stdout_path, "wb") if stdout_path else tempfile.TemporaryFile())
            err = stack.enter_context(tempfile.TemporaryFile())
            try:
                proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=env, cwd=cwd,
                                        start_new_session=True)
            except OSError as exc:
                return self._finish(argv, step, Outcome("missing", None, "", f"could not start: {exc}", 0), record)
            try:
                while True:
                    try:
                        proc.wait(timeout=0.2)
                        break
                    except subprocess.TimeoutExpired:
                        if self.interrupted.is_set():
                            status = "interrupted"
                            break
                        if time.monotonic() - start > limit:
                            status = "timeout"
                            break
            finally:
                if proc.poll() is None:
                    terminate_group(proc)
            out.flush()
            stdout = ""
            if not stdout_path:
                out.seek(0)
                stdout = out.read(MAX_CAPTURE).decode("utf-8", "replace")
            err.seek(0)
            stderr = err.read(MAX_CAPTURE).decode("utf-8", "replace")
        if status is None:
            status = "ok" if proc.returncode == 0 else "failed"
        if status == "timeout":
            stderr += f"\n[simulator-runner] timed out after {limit:.1f}s; process group terminated"
        outcome = Outcome(status, proc.returncode, stdout, stderr, int((time.monotonic() - start) * 1000))
        return self._finish(argv, step, outcome, record, stdout_path)

    def _finish(self, argv: list[str], step: str, outcome: Outcome, record: bool,
                stdout_path: Path | None = None) -> Outcome:
        if self.log_path is not None:
            with open(self.log_path, "a", encoding="utf-8") as log:
                log.write(f"\n=== {utc_now()} [{step}] $ {' '.join(argv)}\n")
                log.write(f"--- status={outcome.status} exit={outcome.exit_code} durationMs={outcome.duration_ms}\n")
                if stdout_path:
                    log.write(f"(stdout written to {stdout_path.name})\n")
                elif outcome.stdout:
                    log.write(outcome.stdout if outcome.stdout.endswith("\n") else outcome.stdout + "\n")
                if outcome.stderr.strip():
                    log.write("--- stderr\n" + outcome.stderr.rstrip("\n") + "\n")
        if record:
            entry = {"id": step, "command": argv, "status": outcome.status, "exitCode": outcome.exit_code,
                     "durationMs": outcome.duration_ms}
            if outcome.status != "ok":
                entry["outputTail"] = tail(outcome.combined)
            self.steps.append(entry)
        return outcome

    def sleep(self, seconds: float) -> bool:
        """Interruptible sleep; False if interrupted."""
        return not self.interrupted.wait(max(0.0, seconds))


def require(outcome: Outcome, category: str, message: str, unsafe: bool = False) -> Outcome:
    if outcome.status == "interrupted":
        raise PlatformFailure("interrupted", "interrupted", f"{message}: interrupted", unsafe)
    if outcome.status == "timeout":
        raise PlatformFailure("failed", "command_timeout" if category != "boot_timeout" else category,
                              f"{message}: timed out ({tail(outcome.combined, 300)})", unsafe)
    if outcome.status == "missing":
        raise PlatformFailure("blocked", "missing_prerequisite", f"{message}: {outcome.stderr}")
    if not outcome.ok:
        raise PlatformFailure("failed", category, f"{message}: exit {outcome.exit_code}: {tail(outcome.combined, 600)}",
                              unsafe)
    return outcome


# --------------------------------------------------------------------------- registry


class RegistryBusy(Exception):
    pass


class Registry:
    """Per-user host-wide session registry. registry.lock serialises updates; locks/<key>.lock is held
    for the duration of a lifecycle mutation. Lock files are never unlinked."""

    def __init__(self, home: Path | None = None) -> None:
        self.home = home or Path(os.path.expanduser(os.environ.get(HOME_ENV) or DEFAULT_HOME))
        self.sessions = self.home / "sessions"
        self.locks = self.home / "locks"
        self.lock_path = self.home / "registry.lock"
        self.events_path = self.home / "lifecycle.jsonl"

    def ensure(self) -> None:
        for path in (self.home, self.sessions, self.locks):
            path.mkdir(parents=True, exist_ok=True, mode=0o700)

    @contextlib.contextmanager
    def locked(self, exclusive: bool = True):
        self.ensure()
        handle = open(self.lock_path, "a+", encoding="utf-8")
        mode = (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB
        deadline = time.monotonic() + REGISTRY_LOCK_TIMEOUT
        try:
            while True:
                try:
                    fcntl.flock(handle.fileno(), mode)
                    break
                except BlockingIOError:
                    if time.monotonic() > deadline:
                        raise RegistryBusy(f"registry lock {self.lock_path} busy for {REGISTRY_LOCK_TIMEOUT:.0f}s")
                    time.sleep(0.05)
            yield self
        finally:
            handle.close()

    def records(self) -> list[dict]:
        if not self.sessions.is_dir():
            return []
        found = []
        for path in sorted(self.sessions.glob("ses-*.json")):
            try:
                found.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError) as exc:
                found.append({"sessionId": path.stem, "state": "unreadable", "error": str(exc)})
        return found

    def get(self, session_id: str) -> dict | None:
        if not SESSION_RE.match(session_id or ""):
            return None
        path = self.sessions / f"{session_id}.json"
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def save(self, record: dict) -> None:
        self.ensure()
        record["updatedAt"] = utc_now()
        atomic_write_json(self.sessions / f"{record['sessionId']}.json", record)

    def active_for(self, key: str) -> list[dict]:
        return [r for r in self.records() if r.get("deviceKey") == key and r.get("state") in ACTIVE_STATES]

    def op_lock_path(self, key: str) -> Path:
        return self.locks / f"{sha256_text(key)[:32]}.lock"

    def try_op_lock(self, key: str, holder: dict) -> Any:
        self.ensure()
        handle = open(self.op_lock_path(key), "a+", encoding="utf-8")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            return None
        handle.seek(0)
        handle.truncate()
        json.dump({**holder, "deviceKey": key, "pid": os.getpid(), "host": socket.gethostname(), "since": utc_now()},
                  handle)
        handle.flush()
        return handle

    def op_lock_holder(self, key: str) -> dict | None:
        """None if no process holds the operation lock, otherwise the recorded holder metadata."""
        path = self.op_lock_path(key)
        if not path.exists():
            return None
        handle = open(path, "a+", encoding="utf-8")
        try:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
                return None
            except BlockingIOError:
                handle.seek(0)
                try:
                    return json.load(handle)
                except ValueError:
                    return {"detail": "held; metadata unreadable"}
        finally:
            handle.close()

    def event(self, event_type: str, record: dict, **detail: Any) -> None:
        self.ensure()
        entry = {"schemaVersion": SCHEMA_VERSION, "timestamp": utc_now(), "type": event_type,
                 "sessionId": record.get("sessionId"), "deviceKey": record.get("deviceKey"),
                 "state": record.get("state"), "pid": os.getpid(), "host": socket.gethostname()}
        entry.update({k: v for k, v in detail.items() if v is not None})
        with open(self.events_path, "a", encoding="utf-8") as handle:
            handle.write(canonical(entry) + "\n")


def history(record: dict, event: str, **detail: Any) -> None:
    record.setdefault("history", []).append({"at": utc_now(), "event": event,
                                             **{k: v for k, v in detail.items() if v is not None}})


# --------------------------------------------------------------------------- configuration


def validate_config(cfg: Any) -> list[str]:
    errors: list[str] = []

    def unknown(obj: dict, allowed: set, where: str) -> None:
        errors.extend(f"{where}: unknown field {key!r}" for key in obj if key not in allowed)

    def number(value: Any, where: str, minimum: float = 0, maximum: float = 3600, integer: bool = False) -> None:
        valid = not isinstance(value, bool) and isinstance(value, int if integer else (int, float)) \
            and math.isfinite(value) and minimum < value <= maximum
        if not valid:
            errors.append(f"{where}: must be a {'integer' if integer else 'number'} in ({minimum}, {maximum}]")

    def strings(value: Any, where: str) -> None:
        if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
            errors.append(f"{where}: must be a list of non-empty strings")

    if not isinstance(cfg, dict):
        return ["config must be a JSON object"]
    unknown(cfg, {"schemaVersion", "description", "platforms", "execution", "validation"}, "config")
    if cfg.get("schemaVersion") != SCHEMA_VERSION:
        errors.append(f"schemaVersion must be {SCHEMA_VERSION}")
    platforms = cfg.get("platforms")
    if not isinstance(platforms, dict) or not platforms:
        return errors + ["platforms must be a non-empty object"]
    for pid, pcfg in platforms.items():
        where = f"platforms.{pid}"
        if not PLATFORM_RE.match(pid):
            errors.append(f"{where}: invalid platform id")
        if not isinstance(pcfg, dict):
            errors.append(f"{where}: must be an object")
            continue
        unknown(pcfg, {"adapter", "description", "tools", "defaultProfile", "profiles"}, where)
        adapter = pcfg.get("adapter")
        if adapter not in ADAPTER_ARTIFACT:
            errors.append(f"{where}.adapter: must be one of {sorted(ADAPTER_ARTIFACT)}")
            continue
        tools = pcfg.get("tools", {})
        if not isinstance(tools, dict):
            errors.append(f"{where}.tools: must be an object")
        else:
            unknown(tools, set(ADAPTER_TOOLS[adapter]), f"{where}.tools")
            errors.extend(f"{where}.tools.{k}: must be a non-empty string" for k, v in tools.items()
                          if not isinstance(v, str) or not v)
        profiles = pcfg.get("profiles")
        if not isinstance(profiles, dict) or not profiles:
            errors.append(f"{where}.profiles: must be a non-empty object")
            continue
        if pcfg.get("defaultProfile") not in profiles:
            errors.append(f"{where}.defaultProfile: must name a profile")
        for name, prof in profiles.items():
            pw = f"{where}.profiles.{name}"
            if not ID_RE.match(name):
                errors.append(f"{pw}: invalid profile name")
            if not isinstance(prof, dict):
                errors.append(f"{pw}: must be an object")
                continue
            unknown(prof, {"description", "device", "constraints", "timeouts", "emulatorArgs", "setupHooks",
                           "runtime", "screenshot"}, pw)
            device = prof.get("device")
            if adapter == "android-emulator":
                if not isinstance(device, dict) or set(device) != {"avd"} or not AVD_RE.match(str(device.get("avd"))):
                    errors.append(f"{pw}.device: must be {{\"avd\": <exact AVD name>}}")
            elif not isinstance(device, dict) or set(device) != {"udid"} or not UDID_RE.match(str(device.get("udid"))):
                errors.append(f"{pw}.device: must be {{\"udid\": <exact simulator UDID>}}")
            constraints = prof.get("constraints", {})
            if not isinstance(constraints, dict):
                errors.append(f"{pw}.constraints: must be an object")
            elif adapter == "android-emulator":
                unknown(constraints, {"minApi", "abis"}, f"{pw}.constraints")
                if "minApi" in constraints:
                    number(constraints["minApi"], f"{pw}.constraints.minApi", 0, 1000, integer=True)
                if "abis" in constraints:
                    strings(constraints["abis"], f"{pw}.constraints.abis")
            else:
                unknown(constraints, {"minOSVersion", "archs"}, f"{pw}.constraints")
                if "minOSVersion" in constraints and not VERSION_RE.match(str(constraints["minOSVersion"])):
                    errors.append(f"{pw}.constraints.minOSVersion: must look like 17.0")
                if "archs" in constraints:
                    strings(constraints["archs"], f"{pw}.constraints.archs")
            timeouts = prof.get("timeouts", {})
            if not isinstance(timeouts, dict):
                errors.append(f"{pw}.timeouts: must be an object")
            else:
                unknown(timeouts, set(DEFAULT_TIMEOUTS), f"{pw}.timeouts")
                for key, value in timeouts.items():
                    if key in DEFAULT_TIMEOUTS:
                        number(value, f"{pw}.timeouts.{key}", 0, 3600)
            if "emulatorArgs" in prof:
                if adapter != "android-emulator":
                    errors.append(f"{pw}.emulatorArgs: only valid for android-emulator")
                else:
                    strings(prof["emulatorArgs"], f"{pw}.emulatorArgs")
                    for arg in prof["emulatorArgs"] if isinstance(prof["emulatorArgs"], list) else []:
                        if isinstance(arg, str) and arg.split("=", 1)[0] in FORBIDDEN_EMULATOR_ARGS:
                            errors.append(f"{pw}.emulatorArgs: {arg!r} is not allowed (data reset/redirect or "
                                          "runner-managed)")
            hooks = prof.get("setupHooks", [])
            if not isinstance(hooks, list):
                errors.append(f"{pw}.setupHooks: must be a list")
            else:
                seen = set()
                for i, hook in enumerate(hooks):
                    hw = f"{pw}.setupHooks[{i}]"
                    if not isinstance(hook, dict):
                        errors.append(f"{hw}: must be an object")
                        continue
                    unknown(hook, {"id", "command", "timeoutSeconds", "workingDirectory", "description"}, hw)
                    if not ID_RE.match(str(hook.get("id"))) or hook.get("id") in seen:
                        errors.append(f"{hw}.id: missing, invalid or duplicate")
                    seen.add(hook.get("id"))
                    strings(hook.get("command"), f"{hw}.command")
                    if not hook.get("command"):
                        errors.append(f"{hw}.command: must not be empty")
                    if "timeoutSeconds" in hook:
                        number(hook["timeoutSeconds"], f"{hw}.timeoutSeconds")
                    if "workingDirectory" in hook and not is_safe_relative(hook["workingDirectory"]):
                        errors.append(f"{hw}.workingDirectory: must be project-relative")
            runtime = prof.get("runtime", {})
            if not isinstance(runtime, dict):
                errors.append(f"{pw}.runtime: must be an object")
            else:
                unknown(runtime, {"devServerRequired", "service", "notes"}, f"{pw}.runtime")
                if not isinstance(runtime.get("devServerRequired", False), bool):
                    errors.append(f"{pw}.runtime.devServerRequired: must be boolean")
                service = runtime.get("service")
                if runtime.get("devServerRequired") and not isinstance(service, dict):
                    errors.append(f"{pw}.runtime.service: required when devServerRequired is true")
                if isinstance(service, dict):
                    unknown(service, {"id", "readinessUrl", "expectBodyContains", "timeoutSeconds"},
                            f"{pw}.runtime.service")
                    if not ID_RE.match(str(service.get("id"))):
                        errors.append(f"{pw}.runtime.service.id: invalid")
                    if not re.match(r"^https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(/|$)",
                                    str(service.get("readinessUrl"))):
                        errors.append(f"{pw}.runtime.service.readinessUrl: must be a local http(s) URL")
                    if "timeoutSeconds" in service:
                        number(service["timeoutSeconds"], f"{pw}.runtime.service.timeoutSeconds", 0, 60)
            if not isinstance(prof.get("screenshot", True), bool):
                errors.append(f"{pw}.screenshot: must be boolean")
    execution = cfg.get("execution", {})
    if not isinstance(execution, dict):
        errors.append("execution: must be an object")
    else:
        unknown(execution, {"concurrentPlatforms", "concurrencyReason", "minAvailableMemoryMBPerPlatform",
                            "minIdleCpusPerPlatform"}, "execution")
        if not isinstance(execution.get("concurrentPlatforms", False), bool):
            errors.append("execution.concurrentPlatforms: must be boolean")
        for key in ("minAvailableMemoryMBPerPlatform", "minIdleCpusPerPlatform"):
            if key in execution:
                number(execution[key], f"execution.{key}", 0, 1_000_000)
    if not isinstance(cfg.get("validation", {}), dict):
        errors.append("validation: must be an object")
    return errors


def config_without_validation(raw: bytes) -> str:
    data = json.loads(raw)
    data.pop("validation", None)
    return canonical(data)


# --------------------------------------------------------------------------- build-result / artifact contract


def load_build_result(path: Path, root: Path) -> tuple[dict | None, str | None]:
    if not path.is_file():
        return None, f"build result {path} does not exist"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"build result {path} is not readable JSON: {exc}"
    if not isinstance(data, dict) or data.get("schemaVersion") != 1:
        return None, "build result schemaVersion must be 1"
    if data.get("mode") != "build":
        return None, f"build result mode is {data.get('mode')!r}; only real builds (mode 'build') provide artifacts"
    if not data.get("finishedAt") or data.get("status") in (None, "running"):
        return None, "build result is incomplete (no finishedAt or status running)"
    if not isinstance(data.get("platforms"), dict):
        return None, "build result has no platforms object"
    if data.get("runId") != path.parent.name:
        return None, f"build result runId {data.get('runId')!r} does not match its directory {path.parent.name!r}"
    recorded_root = data.get("projectRoot")
    if recorded_root and Path(recorded_root).resolve() != root:
        return None, f"build result belongs to project {recorded_root}, not {root}"
    return data, None


def select_artifact(build: dict, build_path: Path, platform: str, artifact_type: str,
                    artifact_id: str | None) -> dict:
    """Verify and describe the preserved installable artifact of one passed Stage 1 platform."""
    pres = build["platforms"].get(platform)
    if not isinstance(pres, dict):
        raise PlatformFailure("blocked", "artifact_missing", f"build result has no {platform} platform")
    if pres.get("status") != "passed":
        raise PlatformFailure("blocked", "artifact_missing",
                              f"{platform} did not pass in the build result (status {pres.get('status')!r})")
    candidates = [a for a in pres.get("artifacts", []) if isinstance(a, dict) and a.get("status") == "passed"
                  and a.get("type") == artifact_type]
    if artifact_id:
        candidates = [a for a in candidates if a.get("id") == artifact_id]
    if not candidates:
        raise PlatformFailure("blocked", "artifact_missing",
                              f"no passed {artifact_type} artifact{' ' + repr(artifact_id) if artifact_id else ''} "
                              f"for {platform} in the build result")
    if len(candidates) > 1:
        raise PlatformFailure("blocked", "artifact_ambiguous",
                              f"{len(candidates)} passed {artifact_type} artifacts; select one with --artifact "
                              f"({', '.join(str(a.get('id')) for a in candidates)})")
    art = candidates[0]
    provenance = pres.get("provenance") or {}
    source = build.get("source") or {}
    if provenance.get("consistent") is not True:
        raise PlatformFailure("blocked", "provenance_inconsistent",
                              f"{platform} build provenance is not consistent (inputs changed during the build)")
    if source.get("gitAvailable") and provenance.get("revision") != source.get("revision"):
        raise PlatformFailure("blocked", "provenance_inconsistent",
                              f"{platform} provenance revision {provenance.get('revision')!r} differs from run "
                              f"revision {source.get('revision')!r}")
    app_id = art.get("applicationId")
    if not app_id or (pres.get("applicationId") and pres["applicationId"] != app_id):
        raise PlatformFailure("blocked", "provenance_inconsistent",
                              f"artifact applicationId {app_id!r} disagrees with platform {pres.get('applicationId')!r}")
    preserved = art.get("preservedPath")
    run_dir = build_path.parent.resolve()
    if not is_safe_relative(preserved):
        raise PlatformFailure("blocked", "artifact_invalid", f"preservedPath {preserved!r} is not run-relative")
    path = (build_path.parent / preserved)
    resolved = path.resolve()
    if not is_within(resolved, run_dir) or resolved == run_dir:
        raise PlatformFailure("blocked", "artifact_invalid", f"preservedPath {preserved!r} escapes the build run")
    if not resolved.exists():
        raise PlatformFailure("blocked", "artifact_missing", f"preserved artifact {resolved} is missing")
    evidence = art.get("evidence") or {}
    info: dict[str, Any] = {"id": art.get("id"), "type": artifact_type, "path": str(resolved),
                            "preservedPath": preserved, "applicationId": app_id, "buildRunId": build.get("runId"),
                            "provenance": {"revision": provenance.get("revision"), "branch": provenance.get("branch"),
                                           "dirty": provenance.get("dirty"),
                                           "cleanRevisionBuild": provenance.get("cleanRevisionBuild"),
                                           "consistent": True, "configFingerprint": provenance.get("configFingerprint")}}
    if artifact_type == "android-apk":
        expected = evidence.get("sha256")
        if not expected or not resolved.is_file():
            raise PlatformFailure("blocked", "artifact_invalid", "APK record lacks sha256 or the APK is not a file")
        actual = sha256_file(resolved)
        if actual != expected:
            raise PlatformFailure("blocked", "artifact_invalid",
                                  f"APK sha256 {actual[:12]}… does not match build result {expected[:12]}… (tampered?)")
        try:
            with zipfile.ZipFile(resolved) as apk:
                names = apk.namelist()
        except (OSError, zipfile.BadZipFile) as exc:
            raise PlatformFailure("blocked", "artifact_invalid", f"APK is not a valid ZIP: {exc}")
        abis = sorted({n.split("/")[1] for n in names if n.startswith("lib/") and n.count("/") >= 2})
        if evidence.get("abis") is not None and abis != sorted(evidence["abis"]):
            raise PlatformFailure("blocked", "artifact_invalid", f"APK ABIs {abis} differ from build evidence")
        checks = [c.get("applicationId") for c in evidence.get("applicationIdChecks", []) if c.get("applicationId")]
        if any(c != app_id for c in checks):
            raise PlatformFailure("blocked", "provenance_inconsistent", f"applicationId checks {checks} != {app_id}")
        info.update(sha256=actual, sizeBytes=resolved.stat().st_size, abis=abis)
    else:
        expected = evidence.get("manifestSha256")
        if not expected or not resolved.is_dir():
            raise PlatformFailure("blocked", "artifact_invalid", ".app record lacks manifestSha256 or is not a bundle")
        actual, count = directory_manifest(resolved)
        if actual != expected or (evidence.get("fileCount") is not None and count != evidence["fileCount"]):
            raise PlatformFailure("blocked", "artifact_invalid",
                                  f".app manifest {actual[:12]}… ({count} files) does not match build result "
                                  f"{expected[:12]}… ({evidence.get('fileCount')} files) (tampered?)")
        try:
            plist = plistlib.loads((resolved / "Info.plist").read_bytes())
        except (OSError, plistlib.InvalidFileException, ValueError) as exc:
            raise PlatformFailure("blocked", "artifact_invalid", f"cannot read Info.plist: {exc}")
        if plist.get("CFBundleIdentifier") != app_id:
            raise PlatformFailure("blocked", "provenance_inconsistent",
                                  f"CFBundleIdentifier {plist.get('CFBundleIdentifier')!r} != {app_id!r}")
        executable = resolved / str(plist.get("CFBundleExecutable"))
        try:
            slices = macho_slices(executable)
        except (OSError, ValueError, struct.error) as exc:
            raise PlatformFailure("blocked", "artifact_invalid", f"cannot parse app executable: {exc}")
        if any(s["platform"] != "ios-simulator" for s in slices):
            raise PlatformFailure("blocked", "artifact_invalid", f"executable is not simulator-only: {slices}")
        info.update(manifestSha256=actual, fileCount=count, minimumOSVersion=plist.get("MinimumOSVersion"),
                    archs=sorted({s["arch"] for s in slices}), executable=executable.name,
                    executableSha256=sha256_file(executable))
    return info


# --------------------------------------------------------------------------- tool resolution


def sdk_roots() -> list[Path]:
    roots = [os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT")]
    candidates = [Path(r).expanduser() for r in roots if r]
    candidates += [Path("~/Library/Android/sdk").expanduser(), Path("~/Android/Sdk").expanduser()]
    return candidates


def resolve_tool(spec: str | None, defaults: list[str]) -> tuple[str | None, str]:
    """Resolve a configured tool (absolute, ~/ path, or PATH name) or the first usable default."""
    for candidate in ([spec] if spec else defaults):
        if "/" in candidate:
            path = Path(os.path.expanduser(candidate))
            if path.is_file() and os.access(path, os.X_OK):
                return str(path), f"{'configured' if spec else 'default'} path {path}"
        else:
            found = shutil.which(candidate)
            if found:
                return found, f"{'configured' if spec else 'default'} PATH name {candidate}"
    return None, (f"configured tool {spec!r} not found or not executable" if spec
                  else f"none of {defaults} found")


# --------------------------------------------------------------------------- adapters


class Adapter:
    kind = ""
    artifact_type = ""

    def __init__(self, platform: str, pcfg: dict, profile: dict, native: Native, ctx: RunContext | None,
                 override: str | None = None) -> None:
        self.platform, self.pcfg, self.profile, self.native, self.ctx = platform, pcfg, profile, native, ctx
        self.override = override
        self.timeouts = {**DEFAULT_TIMEOUTS, **profile.get("timeouts", {})}
        native.default_timeout = self.timeouts["commandSeconds"]
        self.tools: dict[str, str] = {}
        self.inflight: str | None = None
        self.limitations: list[str] = []
        self.evidence: dict[str, Any] = {}

    def emit(self, event: str, message: str, **fields: Any) -> None:
        if self.ctx:
            self.ctx.emit(event, message, platform=self.platform, **fields)

    def mutation(self, name: str, argv: list[str], step: str, timeout: float, category: str, label: str) -> Outcome:
        """Run a device-mutating command. A command that ran to completion (even unsuccessfully) leaves no
        operation in flight; a timeout or interrupt leaves the device state unknown (unsafe)."""
        self.inflight = name
        out = self.native.run(argv, step, timeout=timeout, record=True)
        if out.status not in ("timeout", "interrupted"):
            self.inflight = None
        return require(out, category, label, unsafe=self.inflight is not None)


class AndroidAdapter(Adapter):
    kind = "android-emulator"
    artifact_type = "android-apk"

    @property
    def avd(self) -> str:
        return self.override or self.profile["device"]["avd"]

    def adb(self, serial: str, *args: str) -> list[str]:
        return [self.tools["adb"], "-s", serial, *args]

    def resolve_tools(self) -> dict:
        cfg, found = self.pcfg.get("tools", {}), {}
        sdk = sdk_roots()
        specs = {"adb": ["adb"] + [str(r / "platform-tools" / "adb") for r in sdk],
                 "emulator": [str(r / "emulator" / "emulator") for r in sdk] + ["emulator"]}
        for name, defaults in specs.items():
            path, detail = resolve_tool(cfg.get(name), defaults)
            found[name] = {"path": path, "detail": detail}
            if not path:
                raise PlatformFailure("blocked", "missing_prerequisite", f"{name}: {detail}")
            self.tools[name] = path
        return found

    def identities(self) -> dict:
        adb = require(self.native.run([self.tools["adb"], "version"], "adb-version", record=True),
                      "missing_prerequisite", "adb version")
        emu = require(self.native.run([self.tools["emulator"], "-version"], "emulator-version", record=True),
                      "missing_prerequisite", "emulator -version")
        return {"adb": "\n".join(adb.stdout.strip().splitlines()[:2]), "emulator": first_line(emu.stdout)}

    @staticmethod
    def avd_home() -> Path:
        if os.environ.get("ANDROID_AVD_HOME"):
            return Path(os.environ["ANDROID_AVD_HOME"]).expanduser().resolve()
        if os.environ.get("ANDROID_USER_HOME"):
            return (Path(os.environ["ANDROID_USER_HOME"]).expanduser() / "avd").resolve()
        if os.environ.get("ANDROID_SDK_HOME"):
            return (Path(os.environ["ANDROID_SDK_HOME"]).expanduser() / ".android" / "avd").resolve()
        return (Path.home() / ".android" / "avd").resolve()

    def static_identity(self) -> dict:
        """Best-effort AVD config facts; post-boot getprop checks are authoritative."""
        home = self.avd_home()
        identity: dict[str, Any] = {"avd": self.avd, "avdHome": str(home)}
        try:
            ini = (home / f"{self.avd}.ini").read_text(encoding="utf-8", errors="replace")
            path_line = re.search(r"^path=(.+)$", ini, re.M)
            avd_dir = Path(path_line.group(1).strip()) if path_line else home / f"{self.avd}.avd"
            config = (avd_dir / "config.ini").read_text(encoding="utf-8", errors="replace")
            values = {k.strip(): v.strip() for k, v in (line.split("=", 1) for line in config.splitlines() if "=" in line)}
            for key in ("abi.type", "image.sysdir.1", "target", "tag.id", "hw.device.name"):
                identity[key] = values.get(key) or None
            identity["configReadable"] = True
        except OSError:
            identity["configReadable"] = False
        return identity

    def device_key(self) -> str:
        return f"android-avd:{self.avd_home()}/{self.avd}"

    def list_serials(self) -> list[tuple[str, str]]:
        out = require(self.native.run([self.tools["adb"], "devices"], "adb-devices"), "device_query_failed",
                      "adb devices")
        serials = []
        for line in out.stdout.splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2:
                serials.append((parts[0], parts[1]))
        return serials

    def emulator_avd_name(self, serial: str) -> str | None:
        out = self.native.run(self.adb(serial, "emu", "avd", "name"), "emu-avd-name", timeout=10)
        return first_line(out.stdout) if out.ok and first_line(out.stdout) else None

    def select(self) -> dict:
        require(self.native.run([self.tools["adb"], "start-server"], "adb-start-server", record=True),
                "missing_prerequisite", "adb start-server")
        listed = require(self.native.run([self.tools["emulator"], "-list-avds"], "list-avds", record=True),
                         "missing_prerequisite", "emulator -list-avds")
        avds = [line.strip() for line in listed.stdout.splitlines() if AVD_RE.match(line.strip())]
        if self.avd not in avds:
            raise PlatformFailure("blocked" if self.override else "rediscovery_required", "device_missing",
                                  f"AVD {self.avd!r} not found (available: {', '.join(avds) or 'none'})")
        serials = self.list_serials()
        matches, others = [], 0
        for serial, state in serials:
            if not serial.startswith("emulator-"):
                others += 1  # physical or network devices are never targeted
                continue
            if self.emulator_avd_name(serial) == self.avd:
                matches.append((serial, state))
        if len(matches) > 1:
            raise PlatformFailure("blocked", "device_ambiguous",
                                  f"AVD {self.avd!r} is running as several emulators: {[m[0] for m in matches]}")
        selection = {"type": "android-avd", "avd": self.avd, "avdHome": str(self.avd_home()), "key": self.device_key(),
                     "nonEmulatorDevicesIgnored": others, "serial": None, "initialBootState": "shutdown"}
        if matches:
            serial, state = matches[0]
            selection.update(serial=serial, initialBootState="booted" if state == "device" else f"adb-{state}")
        return selection

    def choose_port(self) -> int:
        used = {int(s.split("-", 1)[1]) for s, _ in self.list_serials()
                if s.startswith("emulator-") and s.split("-", 1)[1].isdigit()}
        # Called under registry.locked(): include reservations not yet visible to adb.
        for record in Registry().records():
            serial = record.get("serial") or ""
            if record.get("state") in ACTIVE_STATES and re.fullmatch(r"emulator-\d+", serial):
                used.add(int(serial.split("-", 1)[1]))
        for port in EMULATOR_PORTS:
            if port in used or port + 1 in used:
                continue
            free = True
            for p in (port, port + 1):
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                    try:
                        sock.bind(("127.0.0.1", p))
                    except OSError:
                        free = False
            if free:
                return port
        raise PlatformFailure("blocked", "device_unavailable", "no free emulator console port pair in 5554-5682")

    def boot(self, selection: dict, session: dict, save) -> dict:
        deadline = time.monotonic() + self.timeouts["bootSeconds"]
        start = time.monotonic()
        proc = None
        serial = selection.get("serial")
        if serial is None:
            registry = Registry()
            with registry.locked():
                port = self.choose_port()
                serial = f"emulator-{port}"
                session["serial"] = serial
                registry.save(session)
            argv = [self.tools["emulator"], "-avd", self.avd, "-port", str(port), *self.profile.get("emulatorArgs", [])]
            log_path = self.ctx.logs_dir / f"{self.platform}.emulator.log"
            self.inflight = "boot"
            self.native.calls.append(argv)
            with open(log_path, "ab") as log:
                proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                        start_new_session=True, cwd=self.ctx.run_dir)
            session.update(serial=serial, emulatorPid=proc.pid, startedBySession=True)
            history(session, "emulator_started", serial=serial, pid=proc.pid)
            save()
            self.native.steps.append({"id": "emulator-start", "command": argv, "status": "ok", "pid": proc.pid,
                                      "log": self.ctx.rel(log_path), "detached": True})
            self.emit("step_finished", f"emulator started detached (pid {proc.pid}, {serial})", step="emulator-start",
                      status="ok")
        else:
            self.inflight = "boot" if selection["initialBootState"] != "booted" else None
        phases, attempts = {}, 0
        phase = "adb-online"
        while True:
            attempts += 1
            if proc is not None and proc.poll() is not None:
                log_tail = ""
                try:
                    log_tail = tail((self.ctx.logs_dir / f"{self.platform}.emulator.log").read_text(errors="replace"))
                except OSError:
                    pass
                self.inflight = None  # the emulator we started is gone; nothing in flight
                raise PlatformFailure("failed", "boot_failed",
                                      f"emulator exited with status {proc.returncode} before boot completed: {log_tail}")
            if phase == "adb-online":
                out = self.native.run(self.adb(serial, "get-state"), "wait-adb", deadline=deadline)
                if out.ok and out.stdout.strip() == "device":
                    phases[phase] = int((time.monotonic() - start) * 1000)
                    phase = "boot-completed"
                    continue
            elif phase == "boot-completed":
                out = self.native.run(self.adb(serial, "shell", "getprop", "sys.boot_completed"), "wait-boot",
                                      deadline=deadline)
                if out.ok and out.stdout.strip() == "1":
                    phases[phase] = int((time.monotonic() - start) * 1000)
                    phase = "package-manager"
                    continue
            else:
                out = self.native.run(self.adb(serial, "shell", "pm", "path", "android"), "wait-pm", deadline=deadline)
                if out.ok and "package:" in out.stdout:
                    phases[phase] = int((time.monotonic() - start) * 1000)
                    break
            if out.status == "interrupted" or self.native.interrupted.is_set():
                raise PlatformFailure("interrupted", "interrupted", f"interrupted while waiting for {phase}",
                                      unsafe=self.inflight is not None)
            if time.monotonic() >= deadline:
                raise PlatformFailure("failed", "boot_timeout",
                                      f"{serial} not ready within {self.timeouts['bootSeconds']}s (stuck at {phase})",
                                      unsafe=self.inflight is not None)
            if not self.native.sleep(min(poll_seconds(), max(0.0, deadline - time.monotonic()))):
                raise PlatformFailure("interrupted", "interrupted", f"interrupted while waiting for {phase}",
                                      unsafe=self.inflight is not None)
        self.inflight = None
        duration = int((time.monotonic() - start) * 1000)
        self.native.steps.append({"id": "wait-ready", "status": "ok", "attempts": attempts, "durationMs": duration,
                                  "phasesMs": phases})
        name = self.emulator_avd_name(serial)
        if name != self.avd:
            raise PlatformFailure("failed", "device_mismatch", f"{serial} reports AVD {name!r}, expected {self.avd!r}",
                                  unsafe=True)
        props = {}
        for prop in ("ro.build.version.sdk", "ro.build.version.release", "ro.product.cpu.abilist", "ro.kernel.qemu",
                     "ro.boot.qemu", "ro.product.model"):
            out = self.native.run(self.adb(serial, "shell", "getprop", prop), "getprop")
            props[prop] = out.stdout.strip() if out.ok else None
        if "1" not in (props["ro.kernel.qemu"], props["ro.boot.qemu"]):
            raise PlatformFailure("blocked", "device_incompatible", f"{serial} does not report an emulator (qemu) build")
        return {"serial": serial, "durationMs": duration, "properties": props,
                "api": int(props["ro.build.version.sdk"]) if (props["ro.build.version.sdk"] or "").isdigit() else None,
                "abis": [a for a in (props["ro.product.cpu.abilist"] or "").split(",") if a]}

    def check_runtime(self, runtime: dict, artifact: dict) -> dict:
        constraints = self.profile.get("constraints", {})
        problems = []
        if runtime["api"] is None:
            problems.append("device API level unavailable")
        elif constraints.get("minApi") and runtime["api"] < constraints["minApi"]:
            problems.append(f"API {runtime['api']} < required {constraints['minApi']}")
        usable = [a for a in runtime["abis"] if not artifact.get("abis") or a in artifact["abis"]]
        if constraints.get("abis"):
            usable = [a for a in usable if a in constraints["abis"]]
        if not usable:
            problems.append(f"device ABIs {runtime['abis']} incompatible with APK {artifact.get('abis')} "
                            f"/ profile {constraints.get('abis')}")
        if problems:
            raise PlatformFailure("blocked", "device_incompatible", "; ".join(problems))
        return {"api": runtime["api"], "abis": runtime["abis"], "selectedAbi": usable[0], "status": "passed"}

    def package_state(self, serial: str, app_id: str) -> dict:
        out = self.native.run(self.adb(serial, "shell", "pm", "path", app_id), "pm-path")
        paths = [line.split(":", 1)[1].strip() for line in out.stdout.splitlines() if line.startswith("package:")]
        state: dict[str, Any] = {"installed": bool(out.ok and paths), "paths": paths}
        if state["installed"]:
            dump = self.native.run(self.adb(serial, "shell", "dumpsys", "package", app_id), "dumpsys-package")
            for key in ("firstInstallTime", "lastUpdateTime", "versionCode", "versionName"):
                match = re.search(rf"\b{key}=(\S+(?: \S+)?)", dump.stdout)
                if match:
                    value = match.group(1)
                    state[key] = value.split(" minSdk")[0] if key == "versionCode" else value.strip()
            for key, pattern in (("minSdk", r"\bminSdk=(\d+)"), ("signatures", r"signatures:\[([^\]]*)\]")):
                match = re.search(pattern, dump.stdout)
                if match:
                    state[key] = match.group(1)
        return state

    def install(self, serial: str, artifact: dict) -> dict:
        app_id = artifact["applicationId"]
        before = self.package_state(serial, app_id)
        self.evidence["packageBeforeInstall"] = before
        self.inflight = "install"
        out = self.native.run(self.adb(serial, "install", "-r", artifact["path"]), "install",
                              timeout=self.timeouts["installSeconds"], record=True)
        if out.status not in ("timeout", "interrupted"):
            self.inflight = None
        if "INSTALL_FAILED_UPDATE_INCOMPATIBLE" in out.combined:
            raise PlatformFailure(
                "blocked", "install_signature_conflict",
                f"{app_id} is already installed on {serial} with a different signing certificate (installed signer "
                f"{before.get('signatures')}, first installed {before.get('firstInstallTime')}). Replacing it requires "
                "uninstalling it, which deletes its app data; the runner never does that. Needs user authorization to "
                "uninstall manually, or a different designated AVD.")
        if "INSTALL_FAILED_VERSION_DOWNGRADE" in out.combined:
            raise PlatformFailure("blocked", "install_version_downgrade",
                                  f"{app_id} has a newer installed version; automatic downgrade is not authorized. "
                                  "Use a compatible build or explicitly resolve the version conflict.")
        require(out, "install_failed", "adb install -r (no uninstall attempted)", unsafe=self.inflight is not None)
        if "Success" not in out.stdout:
            raise PlatformFailure("failed", "install_failed",
                                  f"adb install did not report Success (no uninstall attempted): {tail(out.combined, 600)}")
        after = self.package_state(serial, app_id)
        base = next((p for p in after["paths"] if p.endswith("/base.apk")), after["paths"][0] if after["paths"] else None)
        identity: dict[str, Any] = {"installedPath": base, "status": "unavailable"}
        if base:
            digest = self.native.run(self.adb(serial, "shell", "sha256sum", base), "installed-sha256")
            value = digest.stdout.split()[0] if digest.ok and digest.stdout.split() else None
            if value and re.fullmatch(r"[0-9a-f]{64}", value):
                identity.update(sha256=value, status="passed" if value == artifact["sha256"] else "failed")
        if identity["status"] == "failed":
            raise PlatformFailure("failed", "install_failed", f"installed APK sha256 {identity['sha256'][:12]}… differs "
                                  f"from artifact {artifact['sha256'][:12]}…")
        if identity["status"] == "unavailable":
            self.limitations.append("Installed APK hash could not be read from the device; installation verified by "
                                    "adb Success and package path only.")
        if not after["installed"]:
            raise PlatformFailure("failed", "install_failed", f"{app_id} not installed after adb Success")
        preserved = None
        if before["installed"]:
            preserved = before.get("firstInstallTime") is not None and \
                before.get("firstInstallTime") == after.get("firstInstallTime")
        return {"before": before, "after": after, "installedArtifact": identity,
                "dataPreservation": {"previouslyInstalled": before["installed"], "preserved": preserved,
                                     "method": "install -r (replace, keep data); firstInstallTime compared",
                                     "destructiveActions": []}}

    def launch(self, serial: str, app_id: str) -> dict:
        resolved = self.native.run(self.adb(serial, "shell", "cmd", "package", "resolve-activity", "--brief", "-a",
                                            "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER",
                                            app_id), "resolve-launcher", record=True)
        components = [line.strip() for line in resolved.stdout.splitlines() if "/" in line and " " not in line.strip()]
        if not resolved.ok or not components:
            raise PlatformFailure("failed", "launch_failed",
                                  f"no launcher activity resolved for {app_id}: {tail(resolved.combined, 300)}")
        component = components[-1]
        out = self.mutation("launch", self.adb(serial, "shell", "am", "start", "-S", "-W", "-n", component), "launch",
                            self.timeouts["launchSeconds"], "launch_failed", "am start")
        if re.search(r"^(Error|Exception)", out.stdout, re.M) or "Status: ok" not in out.stdout:
            raise PlatformFailure("failed", "launch_failed", f"am start did not report Status: ok: {tail(out.combined, 600)}")
        fields = dict(re.findall(r"^(LaunchState|Activity|TotalTime|WaitTime): (.+)$", out.stdout, re.M))
        return {"component": component, "launchOutput": fields}

    def observe(self, serial: str, app_id: str) -> dict:
        pid_out = self.native.run(self.adb(serial, "shell", "pidof", app_id), "pidof", record=True)
        pids = [int(p) for p in pid_out.stdout.split() if p.isdigit()]
        activities = self.native.run(self.adb(serial, "shell", "dumpsys", "activity", "activities"), "dumpsys-activity")
        resumed = [line.strip() for line in activities.stdout.splitlines()
                   if "ResumedActivity" in line and f" {app_id}/" in line]
        checks = [{"id": "process-alive", "status": "passed" if pids else "failed", "detail": {"pids": pids}},
                  {"id": "foreground-activity", "status": "passed" if resumed else "failed",
                   "detail": {"resumedLines": resumed[:3]}}]
        return {"processIds": pids, "foreground": {"confirmed": bool(resumed), "method": "dumpsys activity activities",
                                                   "evidence": resumed[:3]}, "checks": checks}

    def screenshot(self, serial: str, path: Path) -> dict:
        out = self.native.run(self.adb(serial, "exec-out", "screencap", "-p"), "screenshot", stdout_path=path,
                              record=True)
        valid = out.ok and path.is_file() and path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
        return {"status": "captured" if valid else "unavailable"}

    # lifecycle (from a registry record, no project config needed)
    def present(self, record: dict) -> dict:
        serial = record.get("serial")
        if not serial:
            return {"ready": False, "checks": [{"id": "serial-known", "status": "failed"}]}
        state = self.native.run(self.adb(serial, "get-state"), "get-state")
        online = state.ok and state.stdout.strip() == "device"
        checks = [{"id": "adb-online", "status": "passed" if online else "failed",
                   "detail": state.stdout.strip() or tail(state.stderr, 200)}]
        if online:
            name = self.emulator_avd_name(serial)
            checks.append({"id": "avd-identity", "status": "passed" if name == self.avd else "failed", "detail": name})
            booted = self.native.run(self.adb(serial, "shell", "getprop", "sys.boot_completed"), "getprop")
            checks.append({"id": "boot-completed", "status": "passed" if booted.stdout.strip() == "1" else "failed"})
            app = record.get("applicationId")
            if app:
                checks.extend(self.observe(serial, app)["checks"])
        return {"ready": all(c["status"] == "passed" for c in checks), "checks": checks}

    def shutdown(self, record: dict) -> dict:
        serial = record["serial"]
        name = self.emulator_avd_name(serial)
        if name != self.avd:
            raise Refused(f"{serial} reports AVD {name!r}, not {self.avd!r}; not shutting it down")
        out = self.native.run(self.adb(serial, "emu", "kill"), "emu-kill", record=True)
        require(out, "shutdown_failed", "adb emu kill", unsafe=True)
        deadline = time.monotonic() + 60
        gone = False
        while time.monotonic() < deadline:
            if serial not in [s for s, _ in self.list_serials()]:
                gone = True
                break
            self.native.sleep(1)
        if not gone:
            raise PlatformFailure("failed", "shutdown_failed", "emulator disappearance not confirmed", unsafe=True)
        return {"command": "adb emu kill", "status": out.status, "deviceGone": gone}


class IOSAdapter(Adapter):
    kind = "ios-simulator"
    artifact_type = "ios-simulator-app"

    @property
    def udid(self) -> str:
        return (self.override or self.profile["device"]["udid"]).upper()

    def simctl(self, *args: str) -> list[str]:
        return [self.tools["xcrun"], "simctl", *args]

    def resolve_tools(self) -> dict:
        path, detail = resolve_tool(self.pcfg.get("tools", {}).get("xcrun"), ["xcrun"])
        if not path:
            raise PlatformFailure("blocked", "missing_prerequisite", f"xcrun: {detail}")
        self.tools["xcrun"] = path
        return {"xcrun": {"path": path, "detail": detail}}

    def identities(self) -> dict:
        out = require(self.native.run([self.tools["xcrun"], "xcodebuild", "-version"], "xcode-version", record=True),
                      "missing_prerequisite", "xcodebuild -version")
        return {"xcode": "\n".join(out.stdout.strip().splitlines()[:2])}

    def device_record(self) -> tuple[dict | None, str | None]:
        out = require(self.native.run(self.simctl("list", "devices", "--json"), "list-devices"), "device_query_failed",
                      "simctl list devices")
        try:
            devices = json.loads(out.stdout).get("devices", {})
        except ValueError as exc:
            raise PlatformFailure("failed", "device_query_failed", f"simctl device JSON unreadable: {exc}")
        for runtime_id, entries in devices.items():
            for entry in entries:
                if str(entry.get("udid", "")).upper() == self.udid:
                    return entry, runtime_id
        return None, None

    def runtimes(self) -> dict:
        out = require(self.native.run(self.simctl("list", "runtimes", "--json"), "list-runtimes"),
                      "device_query_failed", "simctl list runtimes")
        try:
            return {r.get("identifier"): r for r in json.loads(out.stdout).get("runtimes", [])}
        except ValueError as exc:
            raise PlatformFailure("failed", "device_query_failed", f"simctl runtime JSON unreadable: {exc}")

    def select(self) -> dict:
        entry, runtime_id = self.device_record()
        if entry is None:
            raise PlatformFailure("blocked" if self.override else "rediscovery_required", "device_missing",
                                  f"simulator UDID {self.udid} not found in the default device set")
        if not entry.get("isAvailable", False):
            raise PlatformFailure("blocked" if self.override else "rediscovery_required", "device_unavailable",
                                  f"simulator {self.udid} is unavailable: {entry.get('availabilityError')}")
        runtime = self.runtimes().get(runtime_id) or {}
        data_path = entry.get("dataPath")
        device_set = str(Path(data_path).parent.parent) if data_path else \
            str(Path("~/Library/Developer/CoreSimulator/Devices").expanduser())
        state = {"Booted": "booted", "Shutdown": "shutdown", "Booting": "booting",
                 "Shutting Down": "shutting_down"}.get(entry.get("state"), str(entry.get("state")).lower())
        return {"type": "ios-simulator", "udid": self.udid, "name": entry.get("name"), "deviceSet": device_set,
                "key": f"ios-simulator:{device_set}/{self.udid}", "deviceType": entry.get("deviceTypeIdentifier"),
                "runtime": {"identifier": runtime_id, "version": runtime.get("version"),
                            "buildVersion": runtime.get("buildversion"), "isAvailable": runtime.get("isAvailable"),
                            "supportedArchitectures": runtime.get("supportedArchitectures")},
                "initialBootState": state}

    def static_identity_from(self, selection: dict) -> dict:
        return {"udid": self.udid, "deviceSet": selection["deviceSet"], "deviceType": selection["deviceType"],
                "runtime": selection["runtime"]["identifier"], "runtimeBuild": selection["runtime"]["buildVersion"]}

    def check_runtime(self, selection: dict, artifact: dict) -> dict:
        runtime, constraints, problems = selection["runtime"], self.profile.get("constraints", {}), []
        if runtime.get("isAvailable") is False:
            problems.append(f"runtime {runtime.get('identifier')} unavailable")
        version = runtime.get("version")
        for label, minimum in (("app MinimumOSVersion", artifact.get("minimumOSVersion")),
                               ("profile minOSVersion", constraints.get("minOSVersion"))):
            if minimum and (not version or version_tuple(version) < version_tuple(minimum)):
                problems.append(f"runtime iOS {version} < {label} {minimum}")
        supported = runtime.get("supportedArchitectures") or []
        usable = [a for a in artifact.get("archs", []) if (not supported or a in supported) and a == host_arch()]
        if constraints.get("archs"):
            usable = [a for a in usable if a in constraints["archs"]]
        if not usable:
            problems.append(f"app archs {artifact.get('archs')} not runnable on host {host_arch()} / runtime "
                            f"{supported} / profile {constraints.get('archs')}")
        if problems:
            raise PlatformFailure("blocked", "device_incompatible", "; ".join(problems))
        return {"osVersion": version, "arch": usable[0], "hostArch": host_arch(), "status": "passed"}

    def boot(self, selection: dict, session: dict, save) -> dict:
        deadline = time.monotonic() + self.timeouts["bootSeconds"]
        start = time.monotonic()
        state = selection["initialBootState"]
        if state == "shutting_down":
            while time.monotonic() < deadline:
                entry, _ = self.device_record()
                if entry and entry.get("state") == "Shutdown":
                    state = "shutdown"
                    break
                if not self.native.sleep(poll_seconds()):
                    raise PlatformFailure("interrupted", "interrupted", "interrupted waiting for shutdown to finish")
        if state == "shutdown":
            self.inflight = "boot"
            session.update(startedBySession=True)
            history(session, "simulator_boot_requested", udid=self.udid)
            save()
            out = self.native.run(self.simctl("boot", self.udid), "boot", timeout=min(120.0, self.timeouts["bootSeconds"]),
                                  deadline=deadline, record=True)
            if not out.ok and "current state: Booted" not in out.combined:
                require(out, "boot_failed", "simctl boot", unsafe=True)
        elif state != "booted":
            self.inflight = "boot"
        out = self.native.run(self.simctl("bootstatus", self.udid), "bootstatus", timeout=self.timeouts["bootSeconds"],
                              deadline=deadline, record=True)
        if out.status == "timeout":
            raise PlatformFailure("failed", "boot_timeout", f"bootstatus did not finish within "
                                  f"{self.timeouts['bootSeconds']}s", unsafe=self.inflight is not None)
        require(out, "boot_failed", "simctl bootstatus", unsafe=self.inflight is not None)
        entry, _ = self.device_record()
        if not entry or entry.get("state") != "Booted":
            raise PlatformFailure("failed", "boot_failed", f"device state after bootstatus: "
                                  f"{entry.get('state') if entry else 'missing'}", unsafe=True)
        self.inflight = None
        return {"udid": self.udid, "durationMs": int((time.monotonic() - start) * 1000), "state": "Booted"}

    def container(self, app_id: str, kind: str) -> dict:
        out = self.native.run(self.simctl("get_app_container", self.udid, app_id, kind), f"container-{kind}")
        path = first_line(out.stdout) if out.ok else None
        info: dict[str, Any] = {"path": path}
        if path:
            try:
                st = os.stat(path)
                info.update(device=st.st_dev, inode=st.st_ino, birthtime=getattr(st, "st_birthtime", None))
            except OSError:
                pass
        return info

    def install(self, serial: str, artifact: dict) -> dict:
        app_id = artifact["applicationId"]
        data_before = self.container(app_id, "data")
        self.mutation("install", self.simctl("install", self.udid, artifact["path"]), "install",
                      self.timeouts["installSeconds"], "install_failed", "simctl install")
        app =self.container(app_id, "app")
        identity: dict[str, Any] = {"installedPath": app.get("path"), "status": "failed"}
        if app.get("path"):
            installed = Path(app["path"])
            try:
                plist = plistlib.loads((installed / "Info.plist").read_bytes())
                identity["bundleIdentifier"] = plist.get("CFBundleIdentifier")
                identity["executableSha256"] = sha256_file(installed / str(plist.get("CFBundleExecutable")))
                identity["status"] = "passed" if (plist.get("CFBundleIdentifier") == app_id and
                                                  identity["executableSha256"] == artifact["executableSha256"]) \
                    else "failed"
            except (OSError, plistlib.InvalidFileException, ValueError) as exc:
                identity["error"] = str(exc)
        if identity["status"] != "passed":
            raise PlatformFailure("failed", "install_failed", f"installed app identity not verified: {identity}")
        data_after = self.container(app_id, "data")
        preserved = None
        if data_before.get("path"):
            # CoreSimulator may rename the container directory on reinstall; a rename keeps the same
            # directory object, while a wiped or recreated container gets a new inode and birthtime.
            identity_keys = ("device", "inode", "birthtime")
            preserved = data_before.get("inode") is not None and \
                all(data_before.get(k) == data_after.get(k) for k in identity_keys)
        return {"before": {"installed": bool(data_before.get("path")), "dataContainer": data_before},
                "after": {"installed": True, "dataContainer": data_after}, "installedArtifact": identity,
                "dataPreservation": {"previouslyInstalled": bool(data_before.get("path")), "preserved": preserved,
                                     "containerPathChanged": bool(data_before.get("path")) and
                                     data_before.get("path") != data_after.get("path"),
                                     "method": "simctl install over existing app; data container directory identity "
                                               "(filesystem device, inode, birthtime) compared",
                                     "destructiveActions": []}}

    def launch(self, serial: str, app_id: str) -> dict:
        out = self.mutation("launch", self.simctl("launch", "--terminate-running-process", self.udid, app_id),
                            "launch", self.timeouts["launchSeconds"], "launch_failed", "simctl launch")
        match = re.search(r":\s*(\d+)\s*$", out.stdout.strip())
        if not match:
            raise PlatformFailure("failed", "launch_failed", f"simctl launch printed no PID: {tail(out.combined, 300)}")
        return {"launchPid": int(match.group(1))}

    def app_processes(self, app_id: str) -> tuple[list[int], bool, str]:
        out = self.native.run(self.simctl("spawn", self.udid, "launchctl", "list"), "launchctl-list")
        pids, listed = [], False
        for line in out.stdout.splitlines():
            parts = line.split("\t") if "\t" in line else line.split()
            if len(parts) >= 3 and parts[2].startswith(f"UIKitApplication:{app_id}["):
                listed = True
                if parts[0].strip().isdigit():
                    pids.append(int(parts[0]))
        return pids, listed, out.status

    def observe(self, serial: str, app_id: str, launch_pid: int | None = None) -> dict:
        pids, listed, status = self.app_processes(app_id)
        alive = bool(pids) and (launch_pid is None or launch_pid in pids)
        host = pid_alive(launch_pid) if launch_pid else None
        checks = [{"id": "process-alive", "status": "passed" if alive else "failed",
                   "detail": {"launchctlPids": pids, "launchctlListed": listed, "launchctlStatus": status,
                              "launchPid": launch_pid, "hostPidAlive": host}},
                  {"id": "foreground-activity", "status": "unavailable",
                   "detail": "simctl exposes no supported foreground-app query"}]
        return {"processIds": pids, "foreground": {"confirmed": None, "method": "unavailable via public simctl"},
                "checks": checks}

    def screenshot(self, serial: str, path: Path) -> dict:
        out = self.native.run(self.simctl("io", self.udid, "screenshot", "--type=png", str(path)), "screenshot",
                              record=True)
        valid = out.ok and path.is_file() and path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
        return {"status": "captured" if valid else "unavailable"}

    def present(self, record: dict) -> dict:
        entry, _ = self.device_record()
        booted = bool(entry) and entry.get("state") == "Booted"
        checks = [{"id": "simulator-booted", "status": "passed" if booted else "failed",
                   "detail": entry.get("state") if entry else "missing"}]
        if booted and record.get("applicationId"):
            observed = self.observe("", record["applicationId"])
            checks.append(observed["checks"][0])
            checks.append({"id": "launch-pid-still-running",
                           "status": "passed" if record.get("launchPid") in observed["processIds"] else "info",
                           "detail": {"launchPid": record.get("launchPid"), "current": observed["processIds"]}})
        return {"ready": all(c["status"] in ("passed", "info") for c in checks), "checks": checks}

    def shutdown(self, record: dict) -> dict:
        out = self.native.run(self.simctl("shutdown", self.udid), "shutdown", timeout=120, record=True)
        require(out, "shutdown_failed", "simctl shutdown", unsafe=True)
        deadline = time.monotonic() + 60
        while True:
            entry, _ = self.device_record()
            if entry and entry.get("state") == "Shutdown":
                break
            if time.monotonic() >= deadline:
                raise PlatformFailure("failed", "shutdown_failed", "simulator shutdown not confirmed", unsafe=True)
            self.native.sleep(1)
        return {"command": "simctl shutdown", "status": out.status, "output": tail(out.combined, 300)}


ADAPTERS = {"android-emulator": AndroidAdapter, "ios-simulator": IOSAdapter}


# --------------------------------------------------------------------------- compatibility and scheduling


def procedure_hash(platform: str, pcfg: dict, profile_name: str, profile: dict) -> str:
    return sha256_text(canonical({"schemaVersion": SCHEMA_VERSION, "platform": platform, "adapter": pcfg["adapter"],
                                  "tools": pcfg.get("tools", {}), "profile": profile_name, "procedure": profile}))


def compatibility_components(components: dict) -> dict:
    """Compare major tool versions, retaining unknown formats exactly and device identity."""
    result = dict(components)
    tools = {}
    for name, value in (components.get("toolchain") or {}).items():
        patterns = {"adb": r"(?m)^Version (\d+)(?:\.\d+)+",
                    "emulator": r"Android emulator version (\d+)(?:\.\d+)+",
                    "xcode": r"(?m)^Xcode (\d+)(?:\.\d+)+"}
        match = re.search(patterns.get(name, r"(?!)"), value) if isinstance(value, str) else None
        tools[name] = {"major": int(match.group(1))} if match else value
    result["toolchain"] = tools
    device = dict(components.get("device") or {})
    # The exact runtime identifier remains part of the identity. A build-only
    # change of that same runtime is rechecked, not treated as a new device.
    if device.get("runtime") and device.get("runtimeBuild"):
        device["runtimeBuild"] = "known"
    result["device"] = device
    return result


def evaluate_compatibility(baseline: dict | None, components: dict, override: bool) -> dict:
    fp = sha256_text(canonical(components))
    if override:
        return {"state": "override", "proceed": True, "fingerprint": fp,
                "note": "explicit device override; saved validation does not apply and is not updated"}
    if not baseline:
        return {"state": "unvalidated", "proceed": True, "fingerprint": fp}
    if baseline.get("fingerprint") == fp:
        return {"state": "unchanged", "proceed": True, "fingerprint": fp, "validatedRunId": baseline.get("runId")}
    old = baseline.get("components") or {}
    changed = sorted(k for k in set(old) | set(components) if canonical(old.get(k)) != canonical(components.get(k)))
    if old and changed and compatibility_components(old) == compatibility_components(components):
        return {"state": "changed_compatible", "proceed": True, "fingerprint": fp, "changed": changed,
                "validatedRunId": baseline.get("runId"),
                "note": "routine tool/runtime build update; current prerequisites and readiness are rechecked"}
    return {"state": "rediscovery_required", "proceed": False, "fingerprint": fp, "changed": changed,
            "validatedRunId": baseline.get("runId")}


def available_memory_mb() -> float | None:
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=10).stdout
            page = int(re.search(r"page size of (\d+)", out).group(1))
            pages = sum(int(re.search(rf"{k}:\s+(\d+)", out).group(1)) for k in ("Pages free", "Pages inactive"))
            return pages * page / 1048576
        with open("/proc/meminfo", encoding="utf-8") as handle:
            return int(re.search(r"MemAvailable:\s+(\d+)", handle.read()).group(1)) / 1024
    except (OSError, AttributeError, ValueError, subprocess.SubprocessError):
        return None


def decide_schedule(names: list[str], execution: dict) -> dict:
    if len(names) < 2:
        return {"mode": "sequential", "parallelism": 1, "reason": "single runnable platform"}
    if not execution.get("concurrentPlatforms"):
        return {"mode": "sequential", "parallelism": 1, "reason": "configuration does not declare concurrent "
                f"preparation safe ({execution.get('concurrencyReason', 'no reason recorded')})"}
    cpus = os.cpu_count() or 1
    try:
        idle = cpus - os.getloadavg()[0]
    except OSError:
        idle = None
    memory = available_memory_mb()
    probes = {"cpuCount": cpus, "idleCpus": idle, "availableMemoryMB": memory}
    need_cpu = execution.get("minIdleCpusPerPlatform", 2) * len(names)
    need_mem = execution.get("minAvailableMemoryMBPerPlatform", 4096) * len(names)
    if idle is None or memory is None:
        return {"mode": "sequential", "parallelism": 1, "reason": "host resource probe unavailable", "probes": probes}
    if idle < need_cpu or memory < need_mem:
        return {"mode": "sequential", "parallelism": 1, "probes": probes,
                "reason": f"insufficient host resources (idle CPUs {idle:.1f}/{need_cpu}, memory {memory:.0f}/{need_mem} MB)"}
    return {"mode": "parallel", "parallelism": len(names), "reason": "declared safe and resources sufficient",
            "probes": probes}


# --------------------------------------------------------------------------- prepare


def aggregate(statuses: list[str]) -> str:
    if "interrupted" in statuses:
        return "interrupted"
    if statuses and all(s == "passed" for s in statuses):
        return "passed"
    if "passed" in statuses:
        return "partial"
    for status in ("rediscovery_required", "blocked", "failed"):
        if status in statuses:
            return status
    return "failed"


def check_service(service: dict) -> dict:
    record = {"id": service["id"], "readinessUrl": service["readinessUrl"], "owned": False, "managedByRunner": False}
    try:
        with urllib.request.urlopen(service["readinessUrl"], timeout=service.get("timeoutSeconds", 5)) as response:
            body = response.read(65536).decode("utf-8", "replace")
            ok = response.status == 200 and service.get("expectBodyContains", "") in body
            record.update(ready=ok, httpStatus=response.status)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        record.update(ready=False, error=str(exc))
    return record


def prepare_platform(ctx: RunContext, plan: dict, registry: Registry, args: argparse.Namespace) -> dict:
    res, adapter = plan["result"], plan["adapter"]
    platform, artifact = plan["platform"], plan["artifact"]
    started = time.monotonic()
    session: dict | None = None
    op_lock = None
    ctx.emit("platform_started", f"{platform}: preparing ({'check' if args.check else 'prepare'})",
             platform=platform, status="running")
    try:
        res["tools"] = adapter.resolve_tools()
        identities = adapter.identities()
        res["tools"]["identities"] = identities
        selection = adapter.select()
        static = adapter.static_identity() if isinstance(adapter, AndroidAdapter) \
            else adapter.static_identity_from(selection)
        res["device"] = {**selection, "staticIdentity": static}
        components = {"procedure": plan["procedureHash"], "toolchain": identities, "device": static}
        res["compatibility"] = evaluate_compatibility(plan["baseline"], components, bool(adapter.override))
        plan["components"] = components
        ctx.emit("compatibility", f"{platform}: compatibility {res['compatibility']['state']}", platform=platform,
                 status=res["compatibility"]["state"])
        if not res["compatibility"]["proceed"]:
            raise PlatformFailure("rediscovery_required", "incompatible_infrastructure",
                                  f"validated simulator procedure changed: {', '.join(res['compatibility']['changed'])}")
        if isinstance(adapter, IOSAdapter):
            res["runtimeCompatibility"] = adapter.check_runtime(selection, artifact)
        runtime_cfg = plan["profile"].get("runtime", {})
        build_runtime = plan.get("buildRuntime") or {}
        needs_service = bool(runtime_cfg.get("devServerRequired") or build_runtime.get("devServerRequired"))
        if needs_service and not runtime_cfg.get("service"):
            raise PlatformFailure("blocked", "runtime_service_unavailable",
                                  "the build requires a dev server but the profile declares no service readiness probe")
        if needs_service:
            service = check_service(runtime_cfg["service"])
            res["runtimeServices"] = [{**service, "phase": "preflight"}]
            if not service["ready"]:
                raise PlatformFailure("blocked", "runtime_service_unavailable",
                                      f"declared service {service['id']} is not ready: {service}")
        with registry.locked(exclusive=False):
            conflicts = registry.active_for(selection["key"])
        if conflicts:
            holder = conflicts[0]
            raise PlatformFailure("blocked", "ownership_conflict",
                                  f"device reserved by session {holder.get('sessionId')} ({holder.get('state')}, project "
                                  f"{holder.get('projectRoot')}, run {holder.get('runId')}); release it explicitly")
        if args.check:
            res.update(status="passed", message="checks passed; no device, app or reservation was changed")
            return res

        # reserve
        with registry.locked():
            conflicts = registry.active_for(selection["key"])
            if conflicts:
                holder = conflicts[0]
                raise PlatformFailure("blocked", "ownership_conflict",
                                      f"device reserved by session {holder.get('sessionId')} ({holder.get('state')})")
            session_id = f"ses-{uuid.uuid4().hex}"
            op_lock = registry.try_op_lock(selection["key"], {"sessionId": session_id, "runId": ctx.run_id})
            if op_lock is None:
                raise PlatformFailure("blocked", "ownership_conflict",
                                      f"a lifecycle operation is in progress on {selection['key']}: "
                                      f"{registry.op_lock_holder(selection['key'])}")
            now = utc_now()
            session = {"schemaVersion": SCHEMA_VERSION, "sessionId": session_id, "state": "preparing",
                       "platform": platform, "adapter": adapter.kind, "deviceKey": selection["key"],
                       "device": {k: v for k, v in selection.items() if k not in ("key",)},
                       "avd": selection.get("avd"), "udid": selection.get("udid"), "serial": selection.get("serial"),
                       "originalBootState": selection["initialBootState"], "startedBySession": False,
                       "projectRoot": str(ctx.root), "runId": ctx.run_id, "result": str(ctx.run_dir / RESULT_NAME),
                       "applicationId": artifact["applicationId"], "tools": dict(adapter.tools),
                       "timeouts": adapter.timeouts,
                       "owner": {"pid": os.getpid(), "host": socket.gethostname(), "user": getpass.getuser()},
                       "createdAt": now, "history": []}
            history(session, "reserved", runId=ctx.run_id)
            registry.save(session)
            registry.event("reservation_created", session, runId=ctx.run_id)
        res["session"] = {"sessionId": session["sessionId"], "registry": str(registry.home)}
        ctx.emit("reservation_created", f"{platform}: reserved {selection['key']} as {session['sessionId']}",
                 platform=platform, status="preparing")

        def save() -> None:
            with registry.locked():
                registry.save(session)

        timings: dict[str, int] = {}
        t = time.monotonic()
        boot = adapter.boot(selection, session, save)
        timings["bootMs"] = int((time.monotonic() - t) * 1000)
        res["boot"] = boot
        serial = boot.get("serial", "")
        if isinstance(adapter, AndroidAdapter):
            session["serial"] = serial
            res["device"]["serial"] = serial
            res["runtimeCompatibility"] = adapter.check_runtime(boot, artifact)
        save()
        ctx.emit("device_ready", f"{platform}: device booted and responsive in {format_seconds(timings['bootMs'] / 1000)}",
                 platform=platform, status="ok", durationMs=timings["bootMs"])

        hooks = []
        for hook in plan["profile"].get("setupHooks", []):
            env = {**os.environ, "SIMULATOR_PLATFORM": platform, "SIMULATOR_SESSION_ID": session["sessionId"],
                   "SIMULATOR_DEVICE_SERIAL": serial, "SIMULATOR_DEVICE_UDID": selection.get("udid") or ""}
            out = adapter.native.run(hook["command"], f"hook-{hook['id']}", timeout=hook.get("timeoutSeconds", 300),
                                     record=True, env=env, cwd=ctx.root / hook.get("workingDirectory", "."))
            hooks.append({"id": hook["id"], "status": out.status, "exitCode": out.exit_code})
            require(out, "setup_hook_failed", f"setup hook {hook['id']}", unsafe=out.status in ("timeout", "interrupted"))
        res["setupHooks"] = hooks

        services = list(res.get("runtimeServices", []))
        if needs_service:
            services.append({**check_service(runtime_cfg["service"]), "phase": "before_install"})
            if not services[-1]["ready"]:
                res["runtimeServices"] = services
                raise PlatformFailure("blocked", "runtime_service_unavailable",
                                      f"declared service {services[-1]['id']} is not ready: {services[-1]}")
        res["runtimeServices"] = services

        t = time.monotonic()
        res["install"] = adapter.install(serial, artifact)
        timings["installMs"] = int((time.monotonic() - t) * 1000)
        ctx.emit("installed", f"{platform}: installed {artifact['applicationId']} (data preserved: "
                 f"{res['install']['dataPreservation']['preserved']})", platform=platform, status="ok",
                 durationMs=timings["installMs"])

        if res["install"]["dataPreservation"]["preserved"] is False:
            adapter.limitations.append("Existing application data preservation could not be established after installation; "
                                       "the runner did not request a reset or uninstall.")
            raise PlatformFailure("failed", "data_preservation_failed",
                                  "existing application data preservation check failed; refusing ready handoff")
        t = time.monotonic()
        res["launch"] = adapter.launch(serial, artifact["applicationId"])
        timings["launchMs"] = int((time.monotonic() - t) * 1000)
        session["launchPid"] = res["launch"].get("launchPid")
        observe_s = adapter.timeouts["observeSeconds"]
        if not adapter.native.sleep(observe_s):
            raise PlatformFailure("interrupted", "interrupted", "interrupted during post-launch observation")
        observed = adapter.observe(serial, artifact["applicationId"], session.get("launchPid")) \
            if isinstance(adapter, IOSAdapter) else adapter.observe(serial, artifact["applicationId"])
        checks = [{"id": "device-booted", "status": "passed"}, {"id": "runtime-compatible", "status": "passed"},
                  {"id": "installed-artifact-identity", "status": res["install"]["installedArtifact"]["status"]},
                  {"id": "launch-command", "status": "passed"}] + observed["checks"]
        res["readiness"] = {"observedAfterSeconds": observe_s, "checks": checks, "processIds": observed["processIds"],
                            "foreground": observed["foreground"]}
        if plan["profile"].get("screenshot", True):
            shot = ctx.screens_dir / f"{platform}-ready.png"
            ctx.screens_dir.mkdir(exist_ok=True)
            captured = adapter.screenshot(serial, shot)
            res["screenshots"] = [{"path": ctx.rel(shot), "status": captured["status"],
                                   "note": "raw evidence only; not a readiness or UI assertion"}] \
                if captured["status"] == "captured" else [{"status": "unavailable"}]
        mandatory_failed = [c["id"] for c in checks if c["status"] == "failed"]
        if mandatory_failed:
            raise PlatformFailure("failed", "readiness_failed", f"readiness checks failed: {', '.join(mandatory_failed)}")
        if isinstance(adapter, IOSAdapter):
            adapter.limitations.append("iOS foreground state is not confirmed: no supported public simctl query; "
                                       "readiness rests on launch PID and launchctl process liveness.")
        res["readiness"]["ready"] = True
        res["timings"] = timings
        with registry.locked():
            session.update(state="ready", readyAt=utc_now())
            history(session, "ready", runId=ctx.run_id)
            registry.save(session)
            registry.event("session_ready", session, runId=ctx.run_id)
        res["session"].update(state="ready", startedBySession=session.get("startedBySession"),
                              originalBootState=session["originalBootState"])
        res.update(status="passed", message="device session ready for handoff; no feature verification performed")
        return res
    except (PlatformFailure, Exception) as exc:  # noqa: BLE001 - any failure must settle the reservation
        failure = exc if isinstance(exc, PlatformFailure) else PlatformFailure(
            "interrupted" if ctx.interrupted.is_set() else "failed",
            "interrupted" if ctx.interrupted.is_set() else "internal_error", f"{type(exc).__name__}: {exc}", unsafe=True)
        res.update(status=failure.status, failureCategory=failure.category, message=failure.message)
        if session is not None:
            unsafe = failure.unsafe or adapter.inflight is not None
            try:
                with registry.locked():
                    if unsafe:
                        session.update(state="recovery_required", failure={"category": failure.category,
                                                                           "message": failure.message,
                                                                           "inflight": adapter.inflight})
                        history(session, "recovery_required", runId=ctx.run_id, category=failure.category)
                        registry.save(session)
                        registry.event("recovery_required", session, runId=ctx.run_id, category=failure.category)
                    else:
                        session.update(state="released", releasedAt=utc_now(), releaseReason="preparation_failed",
                                       failure={"category": failure.category, "message": failure.message})
                        history(session, "released", runId=ctx.run_id, reason="preparation_failed")
                        registry.save(session)
                        registry.event("session_released", session, runId=ctx.run_id, reason="preparation_failed")
            except (RegistryBusy, OSError) as exc:
                # This operation still owns the per-device lock. The record is
                # atomically published; no other lifecycle writer can mutate it.
                session.update(state="recovery_required", failure={"category": failure.category,
                               "message": failure.message, "settlementError": str(exc)})
                history(session, "recovery_required", runId=ctx.run_id, category=failure.category)
                try:
                    registry.save(session)
                    registry.event("recovery_required", session, runId=ctx.run_id, category=failure.category)
                except OSError as persist_error:
                    adapter.limitations.append(f"Could not persist reservation settlement: {persist_error}; "
                                               "inspect the registry and recover explicitly.")
                    session["state"] = "unknown"
                adapter.limitations.append(f"Registry settlement needed recovery: {exc}")
            res.setdefault("session", {"sessionId": session["sessionId"], "registry": str(registry.home)})
            res["session"].update(state=session["state"], startedBySession=session.get("startedBySession"),
                                  originalBootState=session["originalBootState"],
                                  note="device left running; no shutdown, erase or uninstall on failure")
        return res
    finally:
        if op_lock is not None:
            op_lock.close()
        res["steps"] = adapter.native.steps
        res["limitations"] = adapter.limitations
        if adapter.evidence:
            res["evidence"] = adapter.evidence
        res["durationMs"] = int((time.monotonic() - started) * 1000)
        ctx.emit("platform_finished", f"{platform}: {res.get('status')}"
                 + (f" ({res.get('failureCategory')}: {res.get('message')})" if res.get("failureCategory") else ""),
                 platform=platform, status=res.get("status"), durationMs=res["durationMs"])


def prepare(args: argparse.Namespace) -> int:
    root = Path(args.project).resolve()
    if not root.is_dir():
        return fail_early(f"project root {root} is not a directory")
    if args.run_id is not None and not ID_RE.match(args.run_id):
        return fail_early(f"unsafe run id {args.run_id!r}; must match {ID_RE.pattern}")
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_id = args.run_id or f"{stamp}-sim-{uuid.uuid4().hex[:6]}"
    runs_dir = root / RUNS_RELATIVE
    runs_dir.mkdir(parents=True, exist_ok=True)
    run_dir = runs_dir / run_id
    try:
        run_dir.mkdir()
    except FileExistsError:
        return fail_early(f"run id {run_id!r} already exists at {run_dir}; choose another")
    ctx = RunContext(root, run_id, run_dir, args.quiet)
    ctx.logs_dir.mkdir()

    def on_signal(_signum: int, _frame: Any) -> None:
        ctx.interrupted.set()

    previous = {sig: signal.signal(sig, on_signal) for sig in (signal.SIGINT, signal.SIGTERM)}
    started = time.monotonic()
    result: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION, "kind": "simulator-result", "runId": run_id, "projectRoot": str(root),
        "mode": "check" if args.check else "prepare", "startedAt": utc_now(), "finishedAt": None, "status": "running",
        "meaning": "passed = ready virtual-device session (or, in check mode, prerequisites passed); not feature "
                   "verification",
        "requestedPlatforms": [], "profile": args.profile, "input": {"buildResult": args.build_result},
        "configuration": {"path": CONFIG_RELATIVE.as_posix()}, "registry": str(Registry().home),
        "scheduling": None, "platforms": {}, "validationUpdates": [],
        "limitations": ["Virtual-device evidence only; no physical-device or feature-level claims.",
                        "Logs and screenshots are raw local evidence and may contain sensitive data; keep them local.",
                        "simulator-result.json is historical; use `status --session` for present readiness."]}
    result_path = run_dir / RESULT_NAME
    atomic_write_json(result_path, result)
    ctx.emit("run_started", f"run {run_id} started ({result['mode']}); results in {run_dir}", status="running")

    def finish(status: str) -> int:
        if ctx.interrupted.is_set():
            status = "interrupted"
        for name in result["requestedPlatforms"]:
            entry = result["platforms"].setdefault(name, {})
            if entry.get("status") in (None, "running"):
                entry.update(status="interrupted" if status == "interrupted" else "blocked",
                             failureCategory="interrupted" if status == "interrupted" else "internal_error",
                             message="execution ended before this platform completed")
        result.update(status=status, exitCode=EXIT_BY_STATUS[status], finishedAt=utc_now(),
                      durationMs=int((time.monotonic() - started) * 1000))
        atomic_write_json(result_path, result)
        ctx.emit("run_finished", f"run finished: {status} (exit {result['exitCode']}); {result_path}", status=status,
                 durationMs=result["durationMs"])
        summary = {"runId": run_id, "status": status, "exitCode": result["exitCode"], "result": str(result_path),
                   "platforms": {p: r.get("status") for p, r in result["platforms"].items()},
                   "sessions": {p: (r.get("session") or {}).get("sessionId") for p, r in result["platforms"].items()
                                if (r.get("session") or {}).get("state") in ACTIVE_STATES}}
        print(json.dumps(summary))
        return result["exitCode"]

    try:
        return run_prepare(ctx, args, result, finish)
    except (Exception, KeyboardInterrupt) as exc:  # noqa: BLE001 - finalize any unexpected failure
        result.update(failureCategory="interrupted" if isinstance(exc, KeyboardInterrupt) else "internal_error",
                      message=f"{type(exc).__name__}: {exc}")
        return finish("interrupted" if isinstance(exc, KeyboardInterrupt) or ctx.interrupted.is_set() else "failed")
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def run_prepare(ctx: RunContext, args: argparse.Namespace, result: dict, finish) -> int:
    root = ctx.root
    requested = [p.strip() for p in args.platform.split(",") if p.strip()]

    def block_all(status: str, category: str, message: str, names: list[str]) -> int:
        for name in names:
            result["platforms"][name] = {"status": status, "failureCategory": category, "message": message}
        ctx.emit("input_rejected" if status == "blocked" else "config_missing", message, status=status)
        return finish(status)

    config_path = root / CONFIG_RELATIVE
    if not config_path.is_file():
        names = [p for p in requested if p != "all"]
        result["requestedPlatforms"] = names
        result["configuration"].update(valid=False, errors=[f"{CONFIG_RELATIVE} not found"])
        return block_all("rediscovery_required", "configuration_missing",
                         f"{CONFIG_RELATIVE} not found; run the prepare-simulator skill to discover device profiles",
                         names)
    raw_config = config_path.read_bytes()
    try:
        cfg = json.loads(raw_config)
        errors = validate_config(cfg)
    except ValueError as exc:
        cfg, errors = None, [f"config.json is not valid JSON: {exc}"]
    names = sorted(cfg["platforms"]) if cfg and not errors and "all" in requested else [p for p in requested
                                                                                        if p != "all"]
    result["requestedPlatforms"] = names
    if errors:
        result["configuration"].update(valid=False, errors=errors)
        return block_all("blocked", "invalid_configuration", "configuration is invalid; see configuration.errors",
                         names)
    result["configuration"].update(valid=True, sha256=hashlib.sha256(raw_config).hexdigest())
    if not names:
        result["configuration"]["errors"] = ["no platforms requested"]
        return finish("blocked")
    for flag, adapter_kind in (("avd", "android-emulator"), ("udid", "ios-simulator")):
        value = getattr(args, flag)
        if value is None:
            continue
        targets = [n for n in names if n in cfg["platforms"] and cfg["platforms"][n]["adapter"] == adapter_kind]
        pattern = AVD_RE if flag == "avd" else UDID_RE
        if len(targets) != 1 or not pattern.match(value):
            return block_all("blocked", "invalid_input", f"--{flag} must be valid and apply to exactly one requested "
                             f"{adapter_kind} platform", names)

    # explicit build result
    build_path = Path(args.build_result).expanduser()
    build_path = (Path.cwd() / build_path) if not build_path.is_absolute() else build_path
    build_path = Path(os.path.abspath(build_path))
    build, error = load_build_result(build_path, root)
    if error:
        result["input"]["error"] = error
        return block_all("blocked", "invalid_input", error, names)
    result["input"].update(buildResult=str(build_path), buildRunId=build.get("runId"),
                           buildResultSha256=sha256_file(build_path), buildStatus=build.get("status"),
                           source=build.get("source"))
    ctx.emit("input_validated", f"build result {build.get('runId')} accepted ({build.get('status')})", status="ok")

    registry = Registry()
    plans = []
    for name in names:
        pres: dict[str, Any] = {"status": "running", "profile": None}
        result["platforms"][name] = pres
        pcfg = cfg["platforms"].get(name)
        if pcfg is None:
            pres.update(status="rediscovery_required", failureCategory="platform_not_configured",
                        message=f"platform {name!r} is not configured in {CONFIG_RELATIVE}")
            continue
        profile_name = args.profile or pcfg["defaultProfile"]
        profile = pcfg["profiles"].get(profile_name)
        pres["profile"] = profile_name
        if profile is None:
            pres.update(status="blocked", failureCategory="invalid_input", message=f"unknown profile {profile_name!r}")
            continue
        adapter_cls = ADAPTERS[pcfg["adapter"]]
        try:
            artifact = select_artifact(build, build_path, name, adapter_cls.artifact_type, args.artifact)
        except PlatformFailure as failure:
            pres.update(status=failure.status, failureCategory=failure.category, message=failure.message)
            ctx.emit("artifact_rejected", f"{name}: {failure.message}", platform=name, status=failure.status)
            continue
        pres["artifact"] = artifact
        ctx.emit("artifact_verified", f"{name}: artifact {artifact['id']} verified against build run "
                 f"{artifact['buildRunId']}", platform=name, status="ok")
        override = args.avd if pcfg["adapter"] == "android-emulator" else args.udid
        native = Native(name, ctx.logs_dir / f"{name}.native.log", ctx.interrupted)
        adapter = adapter_cls(name, pcfg, profile, native, ctx, override)
        baseline = ((cfg.get("validation") or {}).get(name) or {}).get(profile_name)
        plans.append({"platform": name, "result": pres, "adapter": adapter, "artifact": artifact, "profile": profile,
                      "profileName": profile_name, "baseline": baseline,
                      "procedureHash": procedure_hash(name, pcfg, profile_name, profile),
                      "buildRuntime": (build["platforms"].get(name) or {}).get("runtime")})

    schedule = decide_schedule([p["platform"] for p in plans], cfg.get("execution", {}))
    result["scheduling"] = schedule
    if schedule["mode"] == "parallel":
        with concurrent.futures.ThreadPoolExecutor(max_workers=schedule["parallelism"]) as pool:
            for future in [pool.submit(prepare_platform, ctx, plan, registry, args) for plan in plans]:
                future.result()
    else:
        for plan in plans:
            prepare_platform(ctx, plan, registry, args)

    if args.update_validation and not args.check:
        update_validation(ctx, config_path, raw_config, plans, result)
    return finish(aggregate([r.get("status") for r in result["platforms"].values()]))


def update_validation(ctx: RunContext, config_path: Path, raw_config: bytes, plans: list[dict], result: dict) -> None:
    eligible = [p for p in plans if p["result"].get("status") == "passed" and not p["adapter"].override
                and p.get("components")]
    if not eligible:
        return
    try:
        with Registry().locked():
            current = config_path.read_bytes()
            if current != raw_config:
                result["validationUpdates"].append({"status": "skipped", "reason": "config.json changed during the run"})
                return
            cfg = json.loads(current)
            updates = []
            for plan in eligible:
                comp = plan["result"]["compatibility"]
                cfg.setdefault("validation", {}).setdefault(plan["platform"], {})[plan["profileName"]] = {
                    "fingerprint": comp["fingerprint"], "components": plan["components"], "runId": ctx.run_id,
                    "validatedAt": utc_now()}
                updates.append({"platform": plan["platform"], "profile": plan["profileName"],
                                "fingerprint": comp["fingerprint"], "status": "written"})
            atomic_write_json(config_path, cfg)
        result["validationUpdates"].extend(updates)
        for update in updates:
            ctx.emit("validation_updated", f"{update['platform']}: validation baseline recorded",
                     platform=update["platform"], status="ok")
    except (RegistryBusy, OSError, ValueError) as exc:
        result["validationUpdates"].append({"status": "skipped", "reason": str(exc)})


# --------------------------------------------------------------------------- lifecycle subcommands


def lifecycle_adapter(record: dict) -> Adapter:
    kind = record.get("adapter")
    if kind not in ADAPTERS:
        raise Refused(f"session {record.get('sessionId')} has unknown adapter {kind!r}")
    profile = {"device": {"avd": record.get("avd")} if kind == "android-emulator" else {"udid": record.get("udid")},
               "timeouts": record.get("timeouts", {})}
    adapter = ADAPTERS[kind](record.get("platform", kind), {"adapter": kind}, profile,
                             Native(record.get("platform", kind), None, None), None)
    adapter.tools = dict(record.get("tools") or {})
    return adapter


def print_json(data: Any) -> None:
    print(json.dumps(data, indent=2))


def cmd_list(args: argparse.Namespace) -> int:
    registry = Registry()
    with registry.locked(exclusive=False):
        records = registry.records()
    if not args.all:
        records = [r for r in records if r.get("state") in ACTIVE_STATES]
    print_json({"registry": str(registry.home), "sessions": [
        {k: r.get(k) for k in ("sessionId", "state", "platform", "deviceKey", "serial", "udid", "projectRoot", "runId",
                               "originalBootState", "startedBySession", "applicationId", "createdAt", "updatedAt")}
        for r in records]})
    return 0


def load_session(registry: Registry, session_id: str) -> dict:
    record = registry.get(session_id)
    if record is None:
        raise Refused(f"unknown session {session_id!r} in {registry.sessions}")
    return record


def present_report(record: dict) -> dict:
    try:
        return lifecycle_adapter(record).present(record)
    except PlatformFailure as exc:
        return {"ready": False, "checks": [{"id": "device-query", "status": "failed",
                                             "detail": exc.message}],
                "failureCategory": exc.category, "message": exc.message}


def cmd_status(args: argparse.Namespace) -> int:
    registry = Registry()
    try:
        with registry.locked(exclusive=False):
            record = load_session(registry, args.session)
        holder = registry.op_lock_holder(record["deviceKey"])
        report: dict[str, Any] = {"sessionId": record["sessionId"], "registryState": record.get("state"),
                                  "deviceKey": record.get("deviceKey"), "checkedAt": utc_now(),
                                  "historical": {"readyAt": record.get("readyAt"), "runId": record.get("runId"),
                                                 "result": record.get("result")},
                                  "operationInProgress": holder}
        if record.get("state") in ("preparing", "recovery_required") and holder is None:
            report["note"] = "no process holds the operation lock; the reservation may be abandoned (see recover)"
        present = present_report(record) if record.get("state") in ACTIVE_STATES and \
            holder is None else {"ready": False, "checks": [], "note": "not checked (inactive or operation in progress)"}
        report["present"] = present
        registry.event("status_checked", record, presentReady=present["ready"])
        print_json(report)
        return 0 if present["ready"] and record.get("state") == "ready" else 1
    except (Refused, RegistryBusy) as exc:
        print_json({"status": "refused", "message": str(exc)})
        return EXIT_INVALID
    except OSError as exc:
        print_json({"status": "failed", "failureCategory": "internal_error", "message": str(exc),
                    "sessionId": args.session, "note": "registry or evidence persistence may be incomplete"})
        return EXIT_FAILED


def end_session(args: argparse.Namespace, recover: bool) -> int:
    registry = Registry()
    try:
        with registry.locked():
            record = load_session(registry, args.session)
            if record.get("state") not in ACTIVE_STATES:
                raise Refused(f"session {record['sessionId']} is already {record.get('state')}")
            if not recover and record.get("state") != "ready":
                raise Refused(f"session is {record.get('state')}; release only applies to ready sessions. "
                              "Inspect it with status and use recover --confirm after authorization.")
            if recover and not args.confirm:
                holder = registry.op_lock_holder(record["deviceKey"])
            else:
                holder = None
            op_lock = None if recover and not args.confirm else registry.try_op_lock(record["deviceKey"], {"sessionId": record["sessionId"],
                                                                 "operation": "recover" if recover else "release"})
            if op_lock is None and not (recover and not args.confirm):
                raise Refused(f"a lifecycle operation is in flight on {record['deviceKey']}: "
                              f"{registry.op_lock_holder(record['deviceKey'])}; not touching it")
        try:
            if recover and not args.confirm:
                inspection = {"sessionId": record["sessionId"], "state": record.get("state"),
                              "owner": record.get("owner"), "ownerPidAlive": pid_alive((record.get("owner") or {})
                                                                                       .get("pid")),
                              "failure": record.get("failure"), "operationInProgress": holder,
                              "present": present_report(record) if holder is None else
                              {"ready": False, "checks": [], "note": "operation in progress; not checked"}}
                print_json({"status": "refused", "message": "recovery requires operator authorization: rerun with "
                            "--confirm after inspecting this report", "inspection": inspection})
                return EXIT_INVALID
            shutdown = None
            if args.shutdown:
                if not record.get("startedBySession"):
                    raise Refused("device was already running before this session; the runner does not shut it "
                                  "down. Shut it down manually if intended.")
                # Preserve the original state for a pre-mutation refusal, including
                # recovery_required when the caller is recovering an existing reservation.
                previous_state = record["state"]
                had_failure = "failure" in record
                previous_failure = record.get("failure")
                # Persist uncertainty before issuing a mutating shutdown command.
                # A crash or failed post-shutdown probe must not leave a ready reservation.
                with registry.locked():
                    record.update(state="recovery_required", failure={"category": "shutdown_pending",
                                                                       "message": "shutdown not yet confirmed"})
                    registry.save(record)
                    registry.event("recovery_required", record, category="shutdown_pending")
                try:
                    shutdown = lifecycle_adapter(record).shutdown(record)
                except Refused as exc:
                    # Adapter refusals occur before any shutdown command is sent.
                    # Restore the original reservation, not an unconditional ready state.
                    record["state"] = previous_state
                    if had_failure:
                        record["failure"] = previous_failure
                    else:
                        record.pop("failure", None)
                    history(record, "shutdown_refused", message=str(exc))
                    try:
                        with registry.locked():
                            registry.save(record)
                            registry.event("shutdown_refused", record, message=str(exc))
                    except RegistryBusy:
                        # Still holding the exclusive per-device operation lock.
                        registry.save(record)
                        registry.event("shutdown_refused", record, message=str(exc))
                    raise
                except PlatformFailure as exc:
                    failure = {"category": exc.category, "message": str(exc)}
                    # The operation lock is still held; update only this reservation.
                    record.update(state="recovery_required", failure=failure)
                    history(record, "shutdown_failed", **failure)
                    try:
                        with registry.locked():
                            registry.save(record)
                            registry.event("recovery_required", record, **failure)
                    except RegistryBusy:
                        registry.save(record)
                        registry.event("recovery_required", record, **failure)
                    raise
            with registry.locked():
                record = load_session(registry, args.session)
                state = "recovered" if recover else "released"
                record.update(state=state, releasedAt=utc_now(), releaseReason="operator_recovery" if recover
                              else "explicit_release", shutdown=shutdown)
                if (record.get("failure") or {}).get("category") == "shutdown_pending":
                    record.pop("failure", None)
                history(record, state, shutdown=bool(shutdown))
                registry.save(record)
                registry.event("session_recovered" if recover else "session_released", record, shutdown=shutdown)
            print_json({"status": state, "sessionId": record["sessionId"], "deviceKey": record["deviceKey"],
                        "shutdown": shutdown or "not requested; device left running"})
            return 0
        finally:
            if op_lock is not None:
                op_lock.close()
    except PlatformFailure as exc:
        print_json({"status": exc.status, "failureCategory": exc.category, "message": exc.message,
                    "sessionId": args.session, "note": "inspect session state before recovery"})
        return EXIT_BY_STATUS.get(exc.status, EXIT_FAILED)
    except (Refused, RegistryBusy) as exc:
        print_json({"status": "refused", "message": str(exc)})
        return EXIT_INVALID
    except OSError as exc:
        print_json({"status": "failed", "failureCategory": "internal_error", "message": str(exc),
                    "sessionId": args.session, "note": "registry or evidence persistence may be incomplete"})
        return EXIT_FAILED


# --------------------------------------------------------------------------- CLI


def fail_early(message: str) -> int:
    print(json.dumps({"status": "blocked", "failureCategory": "invalid_input", "message": message}))
    print(f"simulator-runner: {message}", file=sys.stderr)
    return EXIT_INVALID


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Deterministic simulator/emulator preparation runner.")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare", help="verify artifact, reserve, boot, install, launch")
    p.add_argument("--project", default=".")
    p.add_argument("--build-result", required=True, help="explicit Stage 1 build-result.json path")
    p.add_argument("--platform", required=True, help="platform id, comma-separated list, or 'all'")
    p.add_argument("--profile")
    p.add_argument("--artifact", help="artifact id when the build result has several installable artifacts")
    p.add_argument("--avd", help="explicit Android AVD override")
    p.add_argument("--udid", help="explicit iOS simulator UDID override")
    p.add_argument("--check", action="store_true", help="read-only checks; no device, app or reservation changes")
    p.add_argument("--run-id")
    p.add_argument("--update-validation", action="store_true")
    p.add_argument("--quiet", action="store_true")
    ls = sub.add_parser("list", help="list sessions in the host registry")
    ls.add_argument("--all", action="store_true", help="include released/recovered sessions")
    st = sub.add_parser("status", help="check present readiness of a session")
    st.add_argument("--session", required=True)
    rl = sub.add_parser("release", help="relinquish a ready session (device left running by default)")
    rl.add_argument("--session", required=True)
    rl.add_argument("--shutdown", action="store_true", help="also shut down, only if this session booted the device")
    rc = sub.add_parser("recover", help="operator-authorized recovery of an abandoned reservation")
    rc.add_argument("--session", required=True)
    rc.add_argument("--confirm", action="store_true")
    rc.add_argument("--shutdown", action="store_true")
    if argv and argv[0].startswith("-") and argv[0] not in ("-h", "--help"):
        argv = ["prepare", *argv]
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.command == "prepare":
        return prepare(args)
    if args.command == "list":
        return cmd_list(args)
    if args.command == "status":
        return cmd_status(args)
    return end_session(args, recover=args.command == "recover")


if __name__ == "__main__":
    sys.exit(main())
