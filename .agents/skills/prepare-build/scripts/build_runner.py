#!/usr/bin/env python3
"""build-runner: deterministic executor for validated prepare-build configurations.

Python standard library only (3.10+). Makes no model calls and depends on no other skill.
Reads <project>/.development/build/config.json, runs the declared procedure, validates
artifacts structurally and writes <project>/.development/runs/<run-id>/build-result.json.

    python3 build_runner.py --project <root> --platform android|ios|all|a,b [--profile NAME]
                            [--check] [--run-id ID] [--update-validation]

Exit codes: 0 all requested platforms passed; 1 failed or partial; 2 invalid input or
configuration, or blocked (missing prerequisite, lock conflict); 3 rediscovery required;
130 interrupted. When no platform passed, precedence is interrupted > rediscovery_required >
blocked > failed. See SKILL.md for the full contract.
"""
from __future__ import annotations

import argparse
import collections
import concurrent.futures
import datetime as dt
import hashlib
import json
import math
import fcntl
import selectors
import os
import plistlib
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
CONFIG_RELATIVE = Path(".development/build/config.json")
RUNS_RELATIVE = Path(".development/runs")
LOCK_NAME = ".build-runner.lock"

EXIT_PASSED, EXIT_FAILED, EXIT_INVALID, EXIT_REDISCOVER, EXIT_INTERRUPTED = 0, 1, 2, 3, 130
EXIT_BY_STATUS = {
    "passed": EXIT_PASSED,
    "partial": EXIT_FAILED,
    "failed": EXIT_FAILED,
    "blocked": EXIT_INVALID,
    "rediscovery_required": EXIT_REDISCOVER,
    "interrupted": EXIT_INTERRUPTED,
}

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
PLATFORM_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SENSITIVE_NAME_RE = re.compile(r"TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|PRIVATE_?KEY|CREDENTIAL|AUTH", re.I)
GLOB_CHARS = set("*?[")

ARTIFACT_TYPES = ("android-apk", "ios-simulator-app", "file", "directory")
PREREQ_TYPES = ("executable", "path", "environment", "command", "anyOf")

# Conservative scheduling defaults; projects may override in execution.resources.
DEFAULT_RESOURCES = {
    "minAvailableMemoryMBPerPlatform": 4096,
    "minFreeDiskMB": 10240,
    "minIdleCpusPerPlatform": 2,
}
DEFAULT_TIMEOUT_SECONDS = 1800
PREREQ_COMMAND_TIMEOUT = 60
def heartbeat_seconds() -> float:
    try:
        value = float(os.environ.get("BUILD_RUNNER_HEARTBEAT_SECONDS", "60"))
        if math.isfinite(value) and value > 0:
            return value
    except ValueError:
        pass
    return 60.0


HEARTBEAT_SECONDS = heartbeat_seconds()
TERMINATE_GRACE_SECONDS = 10
LOG_TAIL_LINES = 40
LOG_TAIL_CHARS = 4000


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
    """Deterministic hash of a directory tree (relative path, kind, size, content hash)."""
    lines = []
    count = 0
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


def content_hash(path: Path) -> str | None:
    if path.is_symlink() and not path.exists():
        return "broken-symlink"
    if path.is_file():
        return sha256_file(path)
    if path.is_dir():
        return "dir:" + directory_manifest(path)[0]
    return None


def is_safe_relative(value: Any) -> bool:
    if not isinstance(value, str) or not value or "\x00" in value:
        return False
    if value.startswith(("/", "~")) or re.match(r"^[A-Za-z]:", value):
        return False
    normalized = os.path.normpath(value)
    return normalized != ".." and not normalized.startswith("../")


def resolve_declared_path(root: Path, value: str) -> Path:
    """Project-relative path, or an explicitly declared absolute / home-relative external path."""
    if value.startswith("~/"):
        return Path(os.path.expanduser(value))
    if value.startswith("/"):
        return Path(value)
    return root / value


def has_glob(value: str) -> bool:
    return any(char in value for char in GLOB_CHARS)


def bounded(text: str, lines: int = 3, chars: int = 300) -> str:
    kept = "\n".join(text.strip().splitlines()[:lines])
    return kept[:chars]


def atomic_write_json(path: Path, data: Any) -> None:
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def format_seconds(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 60}m{seconds % 60:02d}s" if seconds >= 60 else f"{seconds}s"


# --------------------------------------------------------------------------- config validation


class Validator:
    def __init__(self) -> None:
        self.errors: list[str] = []

    def error(self, where: str, message: str) -> None:
        self.errors.append(f"{where}: {message}")

    def keys(self, where: str, obj: Any, allowed: set[str], required: set[str] = frozenset()) -> bool:
        if not isinstance(obj, dict):
            self.error(where, "must be an object")
            return False
        for key in sorted(set(obj) - allowed):
            self.error(where, f"unknown field '{key}'")
        for key in sorted(required - set(obj)):
            self.error(where, f"missing required field '{key}'")
        return True

    def rel_path(self, where: str, value: Any) -> None:
        if not is_safe_relative(value):
            self.error(where, f"must be a project-relative path without '..' escape, got {value!r}")

    def string_list(self, where: str, value: Any, nonempty: bool = False) -> bool:
        if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
            self.error(where, "must be an array of nonempty strings")
            return False
        if nonempty and not value:
            self.error(where, "must not be empty")
            return False
        return True

    def env_names(self, where: str, value: Any) -> None:
        if self.string_list(where, value):
            for name in value:
                if not ENV_NAME_RE.match(name):
                    self.error(where, f"invalid environment variable name {name!r}")

    def watch_files(self, where: str, value: Any) -> None:
        if not isinstance(value, list):
            self.error(where, "must be an array")
            return
        for i, entry in enumerate(value):
            at = f"{where}[{i}]"
            if isinstance(entry, str):
                self.rel_path(at, entry)
            elif self.keys(at, entry, {"path", "onChange", "reason"}, {"path"}):
                self.rel_path(f"{at}.path", entry.get("path"))
                if entry.get("onChange", "revalidate") not in ("revalidate", "rediscover"):
                    self.error(f"{at}.onChange", "must be 'revalidate' or 'rediscover'")

    def command(self, where: str, cmd: Any, ids: set[str]) -> None:
        allowed = {"id", "description", "command", "workingDirectory", "timeoutSeconds", "environment",
                   "requiredEnvironment", "expectedOutputs"}
        if not self.keys(where, cmd, allowed, {"id", "command"}):
            return
        self.unique_id(where, cmd.get("id"), ids)
        command = cmd.get("command")
        if not isinstance(command, list) or not command or not all(isinstance(a, str) for a in command) or not command[0]:
            self.error(f"{where}.command", "must be a nonempty array of strings (no implicit shell)")
        if "workingDirectory" in cmd:
            self.rel_path(f"{where}.workingDirectory", cmd["workingDirectory"])
        timeout = cmd.get("timeoutSeconds", DEFAULT_TIMEOUT_SECONDS)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            self.error(f"{where}.timeoutSeconds", "must be a positive number")
        env = cmd.get("environment", {})
        if not isinstance(env, dict) or not all(ENV_NAME_RE.match(str(k)) and isinstance(v, str) for k, v in env.items()):
            self.error(f"{where}.environment", "must map valid variable names to string values")
        if "requiredEnvironment" in cmd:
            self.env_names(f"{where}.requiredEnvironment", cmd["requiredEnvironment"])
        if "expectedOutputs" in cmd and self.string_list(f"{where}.expectedOutputs", cmd["expectedOutputs"]):
            for j, out in enumerate(cmd["expectedOutputs"]):
                self.rel_path(f"{where}.expectedOutputs[{j}]", out)

    def unique_id(self, where: str, value: Any, ids: set[str]) -> None:
        if not isinstance(value, str) or not ID_RE.match(value):
            self.error(f"{where}.id", f"must match {ID_RE.pattern}")
        elif value in ids:
            self.error(f"{where}.id", f"duplicate id '{value}'")
        else:
            ids.add(value)

    def prerequisite(self, where: str, pre: Any, ids: set[str] | None) -> None:
        common = {"id", "type", "description", "message", "identity"}
        if not isinstance(pre, dict):
            self.error(where, "must be an object")
            return
        kind = pre.get("type")
        extra = {
            "executable": {"name"},
            "path": {"path", "kind"},
            "environment": {"name"},
            "command": {"command", "workingDirectory", "timeoutSeconds"},
            "anyOf": {"checks"},
        }.get(kind)
        if extra is None:
            self.error(f"{where}.type", f"must be one of {', '.join(PREREQ_TYPES)}")
            return
        required = {"type"} | ({"id"} if ids is not None else set())
        required |= {"executable": {"name"}, "path": {"path"}, "environment": {"name"},
                     "command": {"command"}, "anyOf": {"checks"}}[kind]
        if not self.keys(where, pre, common | extra, required):
            return
        if ids is not None:
            self.unique_id(where, pre.get("id"), ids)
        if kind == "executable" and (not isinstance(pre.get("name"), str) or not pre["name"]):
            self.error(f"{where}.name", "must be a nonempty string")
        if kind == "environment" and not ENV_NAME_RE.match(str(pre.get("name", ""))):
            self.error(f"{where}.name", "must be a valid environment variable name")
        if kind == "path":
            value = pre.get("path")
            if not isinstance(value, str) or not (is_safe_relative(value) or value.startswith(("/", "~/"))):
                self.error(f"{where}.path", "must be project-relative, absolute or '~/'-relative")
            if pre.get("kind", "any") not in ("file", "directory", "any"):
                self.error(f"{where}.kind", "must be file, directory or any")
        if kind == "command":
            self.string_list(f"{where}.command", pre.get("command"), nonempty=True)
            if "workingDirectory" in pre:
                self.rel_path(f"{where}.workingDirectory", pre["workingDirectory"])
        if kind == "anyOf":
            checks = pre.get("checks")
            if not isinstance(checks, list) or not checks:
                self.error(f"{where}.checks", "must be a nonempty array")
            else:
                for i, check in enumerate(checks):
                    self.prerequisite(f"{where}.checks[{i}]", check, None)
        if "identity" in pre:
            self.string_list(f"{where}.identity", pre["identity"], nonempty=True)

    def artifact(self, where: str, art: Any, ids: set[str]) -> None:
        allowed = {"id", "type", "description", "path", "glob", "applicationId", "requiredAbis", "requiredArchs",
                   "requiredEntries", "sameContentAs", "metadataFile", "requireFreshOutput"}
        if not self.keys(where, art, allowed, {"id", "type"}):
            return
        self.unique_id(where, art.get("id"), ids)
        if art.get("type") not in ARTIFACT_TYPES:
            self.error(f"{where}.type", f"must be one of {', '.join(ARTIFACT_TYPES)}")
        if ("path" in art) == ("glob" in art):
            self.error(where, "exactly one of 'path' or 'glob' is required")
        for key in ("path", "glob", "sameContentAs", "metadataFile"):
            if key in art:
                self.rel_path(f"{where}.{key}", art[key])
        if art.get("type") in ("android-apk", "ios-simulator-app") and not isinstance(art.get("applicationId"), str):
            self.error(f"{where}.applicationId", "is required for application artifacts")
        for key in ("requiredAbis", "requiredArchs", "requiredEntries"):
            if key in art:
                self.string_list(f"{where}.{key}", art[key])
        if "requireFreshOutput" in art and not isinstance(art["requireFreshOutput"], bool):
            self.error(f"{where}.requireFreshOutput", "must be a boolean")

    def procedure(self, where: str, proc: dict, command_ids: set[str], partial: bool) -> None:
        for key in ("preparation", "build"):
            if key in proc:
                if not isinstance(proc[key], list):
                    self.error(f"{where}.{key}", "must be an array")
                    continue
                for i, cmd in enumerate(proc[key]):
                    self.command(f"{where}.{key}[{i}]", cmd, command_ids)
        if not partial:
            if not proc.get("build"):
                self.error(f"{where}.build", "must declare at least one build command")
            if not proc.get("artifacts"):
                self.error(f"{where}.artifacts", "must declare at least one expected artifact")
            if "runtime" not in proc:
                self.error(f"{where}.runtime", "is required")
        if "artifacts" in proc:
            if not isinstance(proc["artifacts"], list):
                self.error(f"{where}.artifacts", "must be an array")
            else:
                art_ids: set[str] = set()
                for i, art in enumerate(proc["artifacts"]):
                    self.artifact(f"{where}.artifacts[{i}]", art, art_ids)
        if "runtime" in proc:
            runtime = proc["runtime"]
            if not isinstance(runtime, dict) or not isinstance(runtime.get("devServerRequired"), bool):
                self.error(f"{where}.runtime", "must be an object with boolean 'devServerRequired'")


def validate_config(cfg: Any) -> list[str]:
    v = Validator()
    allowed = {"schemaVersion", "description", "watchFiles", "prerequisites", "preparation", "platforms",
               "execution", "validation"}
    if not v.keys("config", cfg, allowed, {"schemaVersion", "platforms"}):
        return v.errors
    if cfg.get("schemaVersion") != SCHEMA_VERSION:
        v.error("schemaVersion", f"unsupported value {cfg.get('schemaVersion')!r}; this runner supports {SCHEMA_VERSION}")
        return v.errors
    v.watch_files("watchFiles", cfg.get("watchFiles", []))
    shared_prereq_ids: set[str] = set()
    for i, pre in enumerate(cfg.get("prerequisites", []) if isinstance(cfg.get("prerequisites", []), list) else [None]):
        v.prerequisite(f"prerequisites[{i}]", pre, shared_prereq_ids)
    shared_cmd_ids: set[str] = set()
    preparation = cfg.get("preparation", [])
    if not isinstance(preparation, list):
        v.error("preparation", "must be an array")
    else:
        for i, cmd in enumerate(preparation):
            v.command(f"preparation[{i}]", cmd, shared_cmd_ids)
    platforms = cfg.get("platforms")
    if not isinstance(platforms, dict) or not platforms:
        v.error("platforms", "must be a nonempty object")
        platforms = {}
    platform_keys = {"description", "watchFiles", "prerequisites", "preparation", "build", "artifacts", "runtime",
                     "profiles", "defaultProfile"}
    for name, pcfg in platforms.items():
        where = f"platforms.{name}"
        if not PLATFORM_RE.match(name):
            v.error(where, f"platform id must match {PLATFORM_RE.pattern}")
        if not v.keys(where, pcfg, platform_keys):
            continue
        v.watch_files(f"{where}.watchFiles", pcfg.get("watchFiles", []))
        prereq_ids = set(shared_prereq_ids)
        for i, pre in enumerate(pcfg.get("prerequisites", [])):
            v.prerequisite(f"{where}.prerequisites[{i}]", pre, prereq_ids)
        v.procedure(where, pcfg, set(shared_cmd_ids), partial=False)
        profiles = pcfg.get("profiles", {})
        if not isinstance(profiles, dict):
            v.error(f"{where}.profiles", "must be an object")
            profiles = {}
        for pname, prof in profiles.items():
            pwhere = f"{where}.profiles.{pname}"
            if not ID_RE.match(pname):
                v.error(pwhere, "invalid profile name")
            if v.keys(pwhere, prof, {"description", "preparation", "build", "artifacts", "runtime"}):
                merged = {**pcfg, **prof}
                v.procedure(pwhere, merged, set(shared_cmd_ids), partial=False)
        default = pcfg.get("defaultProfile")
        if default is not None and default != "default" and default not in profiles:
            v.error(f"{where}.defaultProfile", f"unknown profile '{default}'")
    execution = cfg.get("execution", {})
    if v.keys("execution", execution, {"concurrentPlatforms", "concurrencyReason", "maxParallelPlatforms", "resources"}):
        if not isinstance(execution.get("concurrentPlatforms", False), bool):
            v.error("execution.concurrentPlatforms", "must be a boolean")
        resources = execution.get("resources", {})
        if v.keys("execution.resources", resources, set(DEFAULT_RESOURCES)):
            for key, value in resources.items():
                if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                    v.error(f"execution.resources.{key}", "must be a nonnegative number")
        mpp = execution.get("maxParallelPlatforms", 0)
        if isinstance(mpp, bool) or not isinstance(mpp, int) or mpp < 0:
            v.error("execution.maxParallelPlatforms", "must be a nonnegative integer")
    validation = cfg.get("validation", {})
    if not isinstance(validation, dict):
        v.error("validation", "must be an object")
    else:
        for name, by_profile in validation.items():
            if name not in platforms:
                v.error(f"validation.{name}", "refers to an unknown platform")
            if not isinstance(by_profile, dict):
                v.error(f"validation.{name}", "must map profile names to validation records")
                continue
            for pname, record in by_profile.items():
                v.keys(f"validation.{name}.{pname}", record,
                       {"fingerprint", "procedureHash", "inputs", "toolchain", "runId", "validatedAt", "applicationId",
                        "artifacts"},
                       {"fingerprint", "procedureHash", "inputs", "toolchain", "runId", "validatedAt"})
    return v.errors


def effective_profile(pcfg: dict, requested: str | None) -> tuple[str, dict] | tuple[str, None]:
    name = requested or pcfg.get("defaultProfile") or "default"
    profiles = pcfg.get("profiles", {})
    base = {k: pcfg[k] for k in ("preparation", "build", "artifacts", "runtime") if k in pcfg}
    base.setdefault("preparation", [])
    if name in profiles:
        merged = {**base, **{k: v for k, v in profiles[name].items() if k != "description"}}
        return name, merged
    if name == "default":
        return name, base
    return name, None


# --------------------------------------------------------------------------- run context


class RunContext:
    def __init__(self, root: Path, run_id: str, run_dir: Path, quiet: bool) -> None:
        self.root = root
        self.run_id = run_id
        self.run_dir = run_dir
        self.logs_dir = run_dir / "logs"
        self.artifacts_dir = run_dir / "artifacts"
        self.quiet = quiet
        self.interrupted = threading.Event()
        self._events_lock = threading.Lock()
        self._procs_lock = threading.Lock()
        self._procs: set[subprocess.Popen] = set()
        self.events_path = run_dir / "execution.jsonl"
        self.secrets = collect_secret_values(os.environ)

    def emit(self, event_type: str, message: str | None = None, **fields: Any) -> None:
        record = {"schemaVersion": SCHEMA_VERSION, "runId": self.run_id, "timestamp": utc_now(), "type": event_type}
        record.update({k: v for k, v in fields.items() if v is not None})
        if message:
            record["message"] = message
        with self._events_lock:
            with open(self.events_path, "a", encoding="utf-8") as handle:
                handle.write(canonical(record) + "\n")
            if message and not self.quiet:
                scope = fields.get("platform") or "run"
                print(f"{time.strftime('%H:%M:%S')} [{scope}] {message}", file=sys.stderr, flush=True)

    def register(self, proc: subprocess.Popen) -> None:
        with self._procs_lock:
            self._procs.add(proc)

    def unregister(self, proc: subprocess.Popen) -> None:
        with self._procs_lock:
            self._procs.discard(proc)

    def terminate_all(self) -> None:
        with self._procs_lock:
            procs = list(self._procs)
        for proc in procs:
            terminate_group(proc, wait=False)

    def rel(self, path: Path) -> str:
        return path.relative_to(self.run_dir).as_posix()


def collect_secret_values(env: dict[str, str]) -> list[tuple[str, str]]:
    return sorted(((name, value) for name, value in env.items()
                   if SENSITIVE_NAME_RE.search(name) and len(value) >= 6), key=lambda item: -len(item[1]))


def redact(text: str, secrets: list[tuple[str, str]]) -> str:
    for name, value in secrets:
        if value in text:
            text = text.replace(value, f"[REDACTED:{name}]")
    return text


def terminate_group(proc: subprocess.Popen, wait: bool = True) -> None:
    """Terminate only the process group this runner created for the command."""
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, AttributeError):
        proc.terminate()
    if not wait:
        return
    try:
        proc.wait(TERMINATE_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, AttributeError):
            proc.kill()
        proc.wait()


# --------------------------------------------------------------------------- git / source state


def git(root: Path, *args: str) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(["git", *args], cwd=root, capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None


def source_state(root: Path) -> dict:
    inside = git(root, "rev-parse", "--is-inside-work-tree")
    if inside is None or inside.returncode != 0:
        return {"gitAvailable": False}
    revision = git(root, "rev-parse", "HEAD")
    branch = git(root, "rev-parse", "--abbrev-ref", "HEAD")
    status = git(root, "status", "--porcelain=v1")
    lines = status.stdout.decode("utf-8", "replace").splitlines() if status and status.returncode == 0 else []
    return {
        "gitAvailable": True,
        "revision": revision.stdout.decode().strip() if revision and revision.returncode == 0 else None,
        "branch": branch.stdout.decode().strip() if branch and branch.returncode == 0 else None,
        "dirty": bool(lines),
        "changedPathCount": len(lines),
    }


def tracked_snapshot(root: Path) -> dict[str, str] | None:
    """Tracked files differing from HEAD, keyed by path, valued by working-tree content hash."""
    result = git(root, "status", "--porcelain=v1", "-z", "--untracked-files=no")
    if result is None or result.returncode != 0:
        return None
    toplevel = git(root, "rev-parse", "--show-toplevel")
    top = Path(toplevel.stdout.decode().strip()) if toplevel and toplevel.returncode == 0 else root
    snapshot: dict[str, str] = {}
    entries = result.stdout.decode("utf-8", "replace").split("\x00")
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        code, path = entry[:2], entry[3:]
        if code[0] in "RC":
            i += 1  # skip rename source
        target = top / path
        snapshot[path] = f"{code}:{content_hash(target) or 'missing'}"
    return snapshot


# --------------------------------------------------------------------------- prerequisites and fingerprints


def run_probe(command: list[str], cwd: Path, timeout: float = PREREQ_COMMAND_TIMEOUT) -> tuple[int | None, str]:
    try:
        proc = subprocess.run(command, cwd=cwd, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return None, f"executable not found: {command[0]}"
    except subprocess.TimeoutExpired:
        return None, f"timed out after {timeout}s"
    except OSError as exc:
        return None, str(exc)
    output = (proc.stdout + proc.stderr).decode("utf-8", "replace")
    return proc.returncode, output


def check_prerequisite(root: Path, pre: dict, secrets: list) -> dict:
    kind = pre["type"]
    result: dict[str, Any] = {"id": pre.get("id"), "type": kind}
    ok, detail = False, ""
    if kind == "executable":
        found = shutil.which(pre["name"])
        ok, detail = bool(found), found or f"'{pre['name']}' not found on PATH"
    elif kind == "path":
        target = resolve_declared_path(root, pre["path"])
        want = pre.get("kind", "any")
        ok = target.is_file() if want == "file" else target.is_dir() if want == "directory" else target.exists()
        detail = f"{pre['path']} {'exists' if ok else f'missing (expected {want})'}"
    elif kind == "environment":
        ok = bool(os.environ.get(pre["name"]))
        detail = f"{pre['name']} is {'set' if ok else 'not set'}"  # never print the value
    elif kind == "command":
        cwd = root / pre.get("workingDirectory", ".")
        code, output = run_probe(pre["command"], cwd, pre.get("timeoutSeconds", PREREQ_COMMAND_TIMEOUT))
        ok = code == 0
        detail = f"exit {code}" if code is not None else output
        if not ok and output:
            detail += ": " + bounded(redact(output, secrets))
    elif kind == "anyOf":
        children = [check_prerequisite(root, check, secrets) for check in pre["checks"]]
        ok = any(child["status"] == "passed" for child in children)
        detail = "; ".join(child["detail"] for child in children)
    result.update({"status": "passed" if ok else "failed", "detail": detail})
    if not ok and pre.get("message"):
        result["message"] = pre["message"]
    if ok and pre.get("identity"):
        code, output = run_probe(pre["identity"], root)
        result["identity"] = bounded(redact(output, secrets)) if code == 0 else f"unavailable ({bounded(output, 1)})"
    return result


def watch_entries(entries: list) -> list[tuple[str, str]]:
    return [(e, "revalidate") if isinstance(e, str) else (e["path"], e.get("onChange", "revalidate")) for e in entries]


def watched_hash(root: Path, path: Path) -> str | None:
    config_path = root / CONFIG_RELATIVE
    if path.resolve() == config_path.resolve() and path.is_file():
        cfg = json.loads(path.read_text())
        return sha256_text(canonical({k: v for k, v in cfg.items() if k != "validation"}))
    if path.is_dir() and not path.is_symlink() and config_path.resolve().is_relative_to(path.resolve()):
        entries = []
        for current, dirs, files in os.walk(path, followlinks=False):
            dirs[:] = sorted(d for d in dirs if (Path(current) / d).resolve() != (root / RUNS_RELATIVE).resolve())
            for name in sorted(files):
                file = Path(current) / name
                entries.append((file.relative_to(path).as_posix(), watched_hash(root, file)))
        return "dir:" + sha256_text(canonical(entries))
    return content_hash(path)


def compute_inputs(root: Path, entries: list) -> tuple[dict[str, str | None], dict[str, str]]:
    """Content hashes of declared infrastructure inputs; missing files hash to None."""
    inputs: dict[str, str | None] = {}
    policy: dict[str, str] = {}
    for pattern, on_change in watch_entries(entries):
        if has_glob(pattern):
            matches = sorted(p.relative_to(root).as_posix() for p in root.glob(pattern) if p.is_file())
            key = f"glob:{pattern}"
            inputs[key] = sha256_text("\n".join(matches))
            policy[key] = on_change
            for rel in matches:
                inputs[rel] = watched_hash(root, root / rel)
                policy[rel] = on_change
        else:
            inputs[pattern] = watched_hash(root, root / pattern)
            policy[pattern] = on_change
    return dict(sorted(inputs.items())), policy


def procedure_hash(cfg: dict, platform: str, profile_name: str, procedure: dict) -> str:
    pcfg = cfg["platforms"][platform]
    return sha256_text(canonical({
        "schemaVersion": cfg["schemaVersion"],
        "sharedPrerequisites": cfg.get("prerequisites", []),
        "sharedPreparation": cfg.get("preparation", []),
        "watchFiles": [cfg.get("watchFiles", []), pcfg.get("watchFiles", [])],
        "platformPrerequisites": pcfg.get("prerequisites", []),
        "profile": profile_name,
        "procedure": procedure,
    }))


def fingerprint(inputs: dict, proc_hash: str, toolchain: dict) -> str:
    return sha256_text(canonical({"inputs": inputs, "procedureHash": proc_hash, "toolchain": toolchain}))


def evaluate_compatibility(baseline: dict | None, current: dict, policy: dict[str, str]) -> dict:
    """Compare current infrastructure with the validated baseline (pure; unit-tested)."""
    if baseline is None:
        return {"state": "unvalidated", "proceed": True,
                "reason": "no validated baseline for this platform/profile; running as a candidate procedure"}
    if baseline.get("fingerprint") == current["fingerprint"]:
        return {"state": "unchanged", "proceed": True, "validatedRunId": baseline.get("runId")}
    old_inputs, new_inputs = baseline.get("inputs", {}), current["inputs"]
    changed = sorted(k for k in set(old_inputs) | set(new_inputs) if old_inputs.get(k, "absent") != new_inputs.get(k, "absent"))
    reasons = []
    for key in changed:
        if policy.get(key) == "rediscover":
            reasons.append(f"{key} changed and is declared onChange=rediscover")
        elif old_inputs.get(key) is not None and new_inputs.get(key) is None and key in new_inputs:
            reasons.append(f"{key} was present at validation and is now missing")
    toolchain_changes = sorted(k for k in set(baseline.get("toolchain", {})) | set(current["toolchain"])
                               if baseline.get("toolchain", {}).get(k) != current["toolchain"].get(k))
    finding = {
        "validatedRunId": baseline.get("runId"),
        "changedInputs": changed,
        "toolchainChanges": toolchain_changes,
        "procedureChanged": baseline.get("procedureHash") != current["procedureHash"],
    }
    if toolchain_changes:
        reasons.append("toolchain identity changed: " + ", ".join(toolchain_changes))
    if finding["procedureChanged"]:
        reasons.append("effective build procedure changed")
    if reasons:
        finding.update({"state": "rediscovery_required", "proceed": False, "reason": "; ".join(reasons)})
    else:
        finding.update({"state": "changed_compatible", "proceed": True,
                        "reason": "infrastructure changed; prerequisites, paths and commands rechecked, "
                                  "attempting the validated procedure"})
    return finding


def check_commands_resolvable(root: Path, commands: list[dict]) -> list[str]:
    """Executables and working directories referenced by the procedure must be resolvable."""
    problems = []
    produced: set[str] = set()
    for cmd in commands:
        workdir_rel = cmd.get("workingDirectory", ".")
        workdir = root / workdir_rel
        exe = cmd["command"][0]
        if not workdir.is_dir():
            if not any(Path(os.path.normpath(workdir_rel)).is_relative_to(Path(os.path.normpath(p))) for p in produced):
                problems.append(f"{cmd['id']}: working directory '{workdir_rel}' does not exist")
            produced.update(cmd.get("expectedOutputs", []))
            continue
        if "/" in exe:
            target = Path(exe) if exe.startswith("/") else workdir / exe
            produced_rel = os.path.normpath(os.path.join(workdir_rel, exe))
            if not target.exists() and produced_rel not in {os.path.normpath(p) for p in produced}:
                problems.append(f"{cmd['id']}: executable '{exe}' not found relative to '{workdir_rel}'")
        elif shutil.which(exe, path=cmd.get("environment", {}).get("PATH", os.environ.get("PATH"))) is None:
            problems.append(f"{cmd['id']}: executable '{exe}' not found on PATH")

        produced.update(cmd.get("expectedOutputs", []))
    return problems


# --------------------------------------------------------------------------- scheduling


def probe_resources(root: Path) -> dict:
    probes: dict[str, Any] = {"errors": []}
    probes["cpuCount"] = os.cpu_count()
    try:
        probes["loadAverage1m"] = round(os.getloadavg()[0], 2)
    except (OSError, AttributeError):
        probes["errors"].append("load average unavailable")
    try:
        probes["freeDiskMB"] = shutil.disk_usage(root).free // (1024 * 1024)
    except OSError as exc:
        probes["errors"].append(f"disk probe failed: {exc}")
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=10).stdout
            page = int(re.search(r"page size of (\d+) bytes", out).group(1))
            pages = {m.group(1): int(m.group(2)) for m in re.finditer(r"^Pages (\w[\w ]*?):\s+(\d+)\.", out, re.M)}
            avail = sum(pages.get(k, 0) for k in ("free", "inactive", "speculative", "purgeable"))
            probes["availableMemoryMB"] = avail * page // (1024 * 1024)
            level = subprocess.run(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"], capture_output=True,
                                   text=True, timeout=10).stdout.strip()
            if level.isdigit():
                probes["memoryPressureLevel"] = int(level)  # 1 normal, 2 warning, 4 critical
        elif Path("/proc/meminfo").exists():
            text = Path("/proc/meminfo").read_text()
            probes["availableMemoryMB"] = int(re.search(r"MemAvailable:\s+(\d+) kB", text).group(1)) // 1024
        else:
            probes["errors"].append("no supported memory probe on this host")
    except (OSError, AttributeError, ValueError, subprocess.TimeoutExpired) as exc:
        probes["errors"].append(f"memory probe failed: {exc}")
    return probes


def decide_schedule(platforms: list[str], execution: dict, probes: dict | None) -> dict:
    """Pure scheduling decision; unknown safety or uncertain resources mean sequential."""
    def sequential(reason: str) -> dict:
        return {"mode": "sequential", "parallelism": 1, "reason": reason, "probes": probes}

    if len(platforms) <= 1:
        return sequential("single platform requested")
    if not execution.get("concurrentPlatforms", False):
        why = execution.get("concurrencyReason")
        return sequential("configuration does not declare concurrent platform execution safe"
                          + (f" ({why})" if why else ""))
    if probes is None:
        return sequential("resource probes not run")
    limits = {**DEFAULT_RESOURCES, **execution.get("resources", {})}
    needed = ("cpuCount", "loadAverage1m", "freeDiskMB", "availableMemoryMB")
    missing = [key for key in needed if probes.get(key) is None]
    if missing:
        return sequential(f"resource probes unavailable: {', '.join(missing)}")
    if probes.get("memoryPressureLevel", 1) > 1:
        return sequential(f"host reports memory pressure level {probes['memoryPressureLevel']}")
    if probes["freeDiskMB"] < limits["minFreeDiskMB"]:
        return sequential(f"free disk {probes['freeDiskMB']} MB below {limits['minFreeDiskMB']} MB")
    by_memory = int(probes["availableMemoryMB"] // max(limits["minAvailableMemoryMBPerPlatform"], 1))
    idle = probes["cpuCount"] - probes["loadAverage1m"]
    by_cpu = int(idle // max(limits["minIdleCpusPerPlatform"], 1))
    cap = execution.get("maxParallelPlatforms") or len(platforms)
    parallelism = min(len(platforms), by_memory, by_cpu, cap)
    if parallelism < 2:
        return sequential(f"insufficient resources for concurrency (memory allows {by_memory}, idle CPUs allow {by_cpu})")
    return {"mode": "concurrent", "parallelism": parallelism, "probes": probes,
            "reason": f"concurrency declared safe; memory allows {by_memory}, idle CPUs allow {by_cpu}, cap {cap}"}


# --------------------------------------------------------------------------- command execution


def run_command(ctx: RunContext, scope: str, platform: str | None, cmd: dict) -> dict:
    step = cmd["id"]
    log_path = ctx.logs_dir / f"{scope}.{step}.log"
    outcome: dict[str, Any] = {"id": step, "command": cmd["command"], "workingDirectory": cmd.get("workingDirectory", "."),
                               "log": ctx.rel(log_path)}
    missing_env = [name for name in cmd.get("requiredEnvironment", []) if not os.environ.get(name)]
    if missing_env:
        outcome.update({"status": "blocked", "failureCategory": "missing_prerequisite",
                        "message": f"required environment variable(s) not set: {', '.join(missing_env)}"})
        ctx.emit("step_finished", f"{step}: blocked, missing environment {', '.join(missing_env)}",
                 platform=platform, step=step, status="blocked")
        return outcome
    if ctx.interrupted.is_set():
        outcome.update({"status": "interrupted", "message": "not started; run interrupted"})
        return outcome
    env = os.environ.copy()
    env.update(cmd.get("environment", {}))
    timeout = cmd.get("timeoutSeconds", DEFAULT_TIMEOUT_SECONDS)
    secrets = ctx.secrets + collect_secret_values(cmd.get("environment", {}))
    tail: collections.deque[str] = collections.deque(maxlen=LOG_TAIL_LINES)
    ctx.emit("step_started", f"{step}: started ({' '.join(cmd['command'])}); log {ctx.rel(log_path)}",
             platform=platform, step=step, status="running")
    start = time.monotonic()
    log_handle = open(log_path, "w", encoding="utf-8")
    try:
        proc = subprocess.Popen(cmd["command"], cwd=ctx.root / cmd.get("workingDirectory", "."), env=env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                start_new_session=True)
    except OSError as exc:
        log_handle.write(f"failed to start: {exc}\n")
        log_handle.close()
        outcome.update({"status": "failed", "failureCategory": "missing_prerequisite", "durationMs": 0,
                        "message": f"could not start '{cmd['command'][0]}': {exc}"})
        ctx.emit("step_finished", f"{step}: failed to start", platform=platform, step=step, status="failed")
        return outcome
    ctx.register(proc)

    pending = bytearray()
    def log_line(raw: bytes) -> None:
        line = redact(raw.decode("utf-8", "replace"), secrets)
        log_handle.write(line)
        log_handle.flush()
        tail.append(line.rstrip("\n")[:500])

    status, next_beat = None, start + HEARTBEAT_SECONDS
    stream = proc.stdout
    try:
        os.set_blocking(stream.fileno(), False)
        with selectors.DefaultSelector() as selector:
            selector.register(stream, selectors.EVENT_READ)
            def drain(wait: float) -> None:
                for key, _ in selector.select(wait):
                    # Limit each drain so a chatty child cannot starve timeout checks.
                    for _ in range(64):
                        try:
                            data = os.read(key.fd, 65536)
                        except BlockingIOError:
                            break
                        if not data:
                            selector.unregister(stream)
                            break
                        pending.extend(data)
                        while (end := pending.find(b"\n")) >= 0:
                            log_line(bytes(pending[:end + 1]))
                            del pending[:end + 1]
            while proc.poll() is None:
                now = time.monotonic()
                if ctx.interrupted.is_set():
                    status = "interrupted"
                    break
                if now - start > timeout:
                    status = "timeout"
                    break
                if now >= next_beat:
                    last = tail[-1][:160] if tail else ""
                    ctx.emit("step_heartbeat", f"{step}: running {format_seconds(now - start)}; last log line: {last}",
                             platform=platform, step=step, status="running", durationMs=int((now - start) * 1000))
                    next_beat = now + HEARTBEAT_SECONDS
                if selector.get_map():
                    drain(0.2)
                else:
                    time.sleep(0.2)
            if status is None and ctx.interrupted.is_set():
                status = "interrupted"
            if status is not None:
                terminate_group(proc)
            # Drain currently available output, not EOF: daemons may inherit the pipe.
            if selector.get_map():
                drain(0)
            if pending:
                log_line(bytes(pending))
    finally:
        if proc.poll() is None:
            terminate_group(proc)
        stream.close()
        ctx.unregister(proc)
        log_handle.close()
    duration = int((time.monotonic() - start) * 1000)
    outcome.update({"exitCode": proc.returncode, "durationMs": duration})
    if status == "timeout":
        outcome.update({"status": "failed", "failureCategory": "command_timeout",
                        "message": f"timed out after {timeout}s; process group terminated"})
    elif status == "interrupted":
        outcome.update({"status": "interrupted", "message": "interrupted; process group terminated"})
    elif proc.returncode != 0:
        outcome.update({"status": "failed", "failureCategory": "command_failed",
                        "message": f"exited with status {proc.returncode}"})
    else:
        missing = [out for out in cmd.get("expectedOutputs", []) if not (ctx.root / out).exists()]
        if missing:
            outcome.update({"status": "failed", "failureCategory": "expected_output_missing",
                            "message": f"succeeded but expected output(s) missing: {', '.join(missing)}"})
        else:
            outcome["status"] = "passed"
    if outcome["status"] != "passed":
        outcome["logTail"] = "\n".join(tail)[-LOG_TAIL_CHARS:]
    ctx.emit("step_finished", f"{step}: {outcome['status']} in {format_seconds(duration / 1000)}"
             + (f" ({outcome['message']})" if outcome.get("message") else ""),
             platform=platform, step=step, status=outcome["status"], durationMs=duration)
    return outcome


# --------------------------------------------------------------------------- artifact validation


CPU_TYPES = {0x0100000C: "arm64", 0x01000007: "x86_64", 12: "arm", 7: "i386"}
MACHO_PLATFORMS = {1: "macos", 2: "ios", 3: "tvos", 4: "watchos", 6: "maccatalyst", 7: "ios-simulator",
                   8: "tvos-simulator", 9: "watchos-simulator", 11: "visionos", 12: "visionos-simulator"}
LC_BUILD_VERSION, LC_VERSION_MIN_IPHONEOS = 0x32, 0x25


def macho_slices(path: Path) -> list[dict]:
    """Architectures and build platforms of a (possibly universal) Mach-O executable."""
    data = path.read_bytes()

    def thin(offset: int) -> dict:
        magic = struct.unpack_from("<I", data, offset)[0]
        if magic not in (0xFEEDFACF, 0xFEEDFACE):
            raise ValueError("not a little-endian Mach-O image")
        cputype, _, _, ncmds = struct.unpack_from("<iIII", data, offset + 4)
        cursor = offset + (32 if magic == 0xFEEDFACF else 28)
        platform = None
        for _ in range(ncmds):
            cmd, size = struct.unpack_from("<II", data, cursor)
            if cmd == LC_BUILD_VERSION:
                platform = MACHO_PLATFORMS.get(struct.unpack_from("<I", data, cursor + 8)[0], "unknown")
            elif cmd == LC_VERSION_MIN_IPHONEOS and platform is None:
                platform = "ios-or-legacy-simulator"
            cursor += size
        return {"arch": CPU_TYPES.get(cputype & 0xFFFFFFFF, hex(cputype & 0xFFFFFFFF)), "platform": platform}

    magic_be = struct.unpack_from(">I", data, 0)[0]
    if magic_be in (0xCAFEBABE, 0xCAFEBABF):
        count = struct.unpack_from(">I", data, 4)[0]
        slices, wide = [], magic_be == 0xCAFEBABF
        for i in range(count):
            if wide:
                _, _, offset, _, _ = struct.unpack_from(">iIQQI", data, 8 + i * 32)
            else:
                _, _, offset, _, _ = struct.unpack_from(">iIIII", data, 8 + i * 20)
            slices.append(thin(offset))
        return slices
    return [thin(0)]


def validate_android_apk(path: Path, art: dict, root: Path) -> tuple[list[str], dict]:
    problems, evidence = [], {}
    if not path.is_file() or not zipfile.is_zipfile(path):
        return [f"{path.name} is not a ZIP/APK file"], evidence
    with zipfile.ZipFile(path) as apk:
        names = set(apk.namelist())
        bad = apk.testzip()
    if bad:
        problems.append(f"corrupt entry in APK: {bad}")
    required = art.get("requiredEntries", ["AndroidManifest.xml", "classes.dex"])
    missing = [entry for entry in required if entry not in names]
    if missing:
        problems.append(f"missing APK entries: {', '.join(missing)}")
    abis = sorted({name.split("/")[1] for name in names if name.startswith("lib/") and name.count("/") >= 2})
    evidence["abis"] = abis
    wanted = art.get("requiredAbis", [])
    if abis and wanted and not set(wanted) <= set(abis):
        problems.append(f"APK lacks required ABI(s) {sorted(set(wanted) - set(abis))}; has {abis}")
    elif not abis:
        evidence["abiNote"] = "no native libraries; ABI-neutral"
    evidence["applicationIdChecks"] = []
    if art.get("metadataFile"):
        meta_path = root / art["metadataFile"]
        try:
            meta = json.loads(meta_path.read_text())
            found = meta.get("applicationId")
            evidence["applicationIdChecks"].append({"method": "build-system metadata", "file": art["metadataFile"],
                                                    "applicationId": found, "variant": meta.get("variantName")})
            if found != art["applicationId"]:
                problems.append(f"metadata applicationId {found!r} != expected {art['applicationId']!r}")
        except (OSError, ValueError) as exc:
            problems.append(f"cannot read build metadata {art['metadataFile']}: {exc}")
    if not evidence["applicationIdChecks"]:
        evidence["applicationIdChecks"].append({"method": "declared only (no metadata configured)"})
    return problems, evidence


def validate_ios_app(path: Path, art: dict) -> tuple[list[str], dict]:
    problems, evidence = [], {}
    if not path.is_dir() or path.suffix != ".app":
        return [f"{path.name} is not an .app bundle directory"], evidence
    try:
        info = plistlib.loads((path / "Info.plist").read_bytes())
    except (OSError, plistlib.InvalidFileException, ValueError) as exc:
        return [f"cannot read Info.plist: {exc}"], evidence
    bundle_id = info.get("CFBundleIdentifier")
    evidence.update({"bundleIdentifier": bundle_id, "supportedPlatforms": info.get("CFBundleSupportedPlatforms"),
                     "dtPlatformName": info.get("DTPlatformName"), "minimumOSVersion": info.get("MinimumOSVersion")})
    if bundle_id != art["applicationId"]:
        problems.append(f"CFBundleIdentifier {bundle_id!r} != expected {art['applicationId']!r}")
    if "iPhoneSimulator" not in (info.get("CFBundleSupportedPlatforms") or []) and info.get("DTPlatformName") != "iphonesimulator":
        problems.append("bundle is not built for the iOS simulator (CFBundleSupportedPlatforms/DTPlatformName)")
    executable = info.get("CFBundleExecutable")
    if not executable or not (path / executable).is_file():
        problems.append(f"bundle executable {executable!r} missing")
    else:
        try:
            slices = macho_slices(path / executable)
            evidence["executableSlices"] = slices
            if any(s["platform"] not in ("ios-simulator", "ios-or-legacy-simulator") for s in slices):
                problems.append(f"executable has non-simulator slices: {slices}")
            wanted = set(art.get("requiredArchs", []))
            if wanted and not wanted <= {s["arch"] for s in slices}:
                problems.append(f"executable lacks required arch(s) {sorted(wanted)}")
        except (OSError, ValueError, struct.error) as exc:
            problems.append(f"cannot parse executable Mach-O header: {exc}")
    return problems, evidence


def resolve_artifact(root: Path, art: dict) -> tuple[list[Path], str]:
    if "path" in art:
        target = root / art["path"]
        return ([target] if target.exists() else []), art["path"]
    return sorted(root.glob(art["glob"])), art["glob"]


def snapshot_artifacts(root: Path, artifacts: list[dict]) -> dict[str, dict[str, str | None]]:
    return {art["id"]: {p.relative_to(root).as_posix(): content_hash(p) for p in resolve_artifact(root, art)[0]}
            for art in artifacts}


def collect_artifact(ctx: RunContext, platform: str, art: dict, before: dict[str, str | None]) -> dict:
    matches, rule = resolve_artifact(ctx.root, art)
    result: dict[str, Any] = {"id": art["id"], "type": art["type"], "selection": rule}
    if not matches:
        return {**result, "status": "failed", "failureCategory": "artifact_missing",
                "message": f"expected artifact not found: {rule}"}
    if len(matches) > 1:
        return {**result, "status": "failed", "failureCategory": "artifact_ambiguous",
                "message": f"{len(matches)} files match {rule}; selection must be unambiguous",
                "matches": [m.relative_to(ctx.root).as_posix() for m in matches]}
    source = matches[0]
    rel = source.relative_to(ctx.root).as_posix()
    result["sourcePath"] = rel
    problems: list[str] = []
    if art["type"] == "android-apk":
        problems, evidence = validate_android_apk(source, art, ctx.root)
    elif art["type"] == "ios-simulator-app":
        problems, evidence = validate_ios_app(source, art)
    elif art["type"] == "file":
        evidence = {}
        if not source.is_file():
            problems.append("expected a file")
    else:
        evidence = {}
        if not source.is_dir():
            problems.append("expected a directory")
    if source.is_dir():
        missing = [e for e in art.get("requiredEntries", []) if not (source / e).exists()]
        if missing and art["type"] != "android-apk":
            problems.append(f"missing bundle entries: {', '.join(missing)}")
    digest = content_hash(source)
    if source.is_dir():
        evidence["manifestSha256"], evidence["fileCount"] = directory_manifest(source)
    else:
        evidence["sha256"], evidence["sizeBytes"] = digest, source.stat().st_size
    previous = before.get(rel)
    evidence["existedBeforeRun"] = rel in before
    evidence["changedDuringRun"] = previous != digest
    if art.get("requireFreshOutput") and not evidence["changedDuringRun"]:
        return {**result, "status": "failed", "failureCategory": "artifact_stale", "evidence": evidence,
                "message": "artifact content identical to pre-run state but this workflow must rewrite it"}
    if art.get("sameContentAs"):
        native = ctx.root / art["sameContentAs"]
        same = native.exists() and content_hash(native) == digest
        evidence["sameContentAs"] = {"path": art["sameContentAs"], "matches": same}
        if not same:
            problems.append(f"content differs from build-system output {art['sameContentAs']}")
    result["evidence"] = evidence
    if problems:
        return {**result, "status": "failed", "failureCategory": "artifact_invalid", "message": "; ".join(problems)}
    # Preserve the validated artifact in the run directory with integrity metadata.
    dest = ctx.artifacts_dir / platform / art["id"] / source.name
    dest.parent.mkdir(parents=True, exist_ok=True)
    if source.is_dir():
        shutil.copytree(source, dest, symlinks=True)
    else:
        shutil.copy2(source, dest)
    copied = content_hash(dest)
    if copied != digest:
        return {**result, "status": "failed", "failureCategory": "artifact_invalid",
                "message": "preserved copy does not match the source artifact"}
    result.update({"status": "passed", "preservedPath": ctx.rel(dest), "applicationId": art.get("applicationId")})
    ctx.emit("artifact_validated", f"artifact {art['id']}: valid {art['type']} preserved at {ctx.rel(dest)}",
             platform=platform, step=art["id"], status="passed")
    return result


# --------------------------------------------------------------------------- platform execution


def run_platform(ctx: RunContext, cfg: dict, plan: dict) -> dict:
    try:
        return _run_platform(ctx, cfg, plan)
    except Exception as exc:
        result = plan["result"]
        result.update(status="failed", failureCategory="internal_error",
                      message=redact(f"{type(exc).__name__}: {exc}", ctx.secrets))
        ctx.emit("platform_finished", result["message"], platform=plan["platform"], status="failed")
        return result


def _run_platform(ctx: RunContext, cfg: dict, plan: dict) -> dict:
    platform = plan["platform"]
    result = plan["result"]
    procedure = plan["procedure"]
    start = time.monotonic()
    ctx.emit("platform_started", f"platform {platform} ({plan['profile']}) started", platform=platform,
             status="running")
    before = snapshot_artifacts(ctx.root, procedure["artifacts"])
    commands = result.setdefault("commands", [])
    for cmd in procedure.get("preparation", []) + procedure["build"]:
        outcome = run_command(ctx, platform, platform, cmd)
        commands.append(outcome)
        if outcome["status"] != "passed":
            result.update({"status": "interrupted" if outcome["status"] == "interrupted" else outcome["status"],
                           "failureCategory": outcome.get("failureCategory", "interrupted"),
                           "message": f"step '{cmd['id']}' {outcome['status']}: {outcome.get('message', '')}".strip()})
            if plan["compatibility"]["state"] == "changed_compatible" and outcome["status"] == "failed":
                result["message"] += ("; infrastructure changed since validation, so this failure may be an "
                                      "application error or obsolete infrastructure; inspect the log, "
                                      "rerun prepare-build if the procedure is obsolete")
            break
    else:
        artifacts = result.setdefault("artifacts", [])
        for art in procedure["artifacts"]:
            artifacts.append(collect_artifact(ctx, platform, art, before.get(art["id"], {})))
        failed = [a for a in artifacts if a["status"] != "passed"]
        if failed:
            result.update({"status": "failed", "failureCategory": failed[0]["failureCategory"],
                           "message": "; ".join(f"{a['id']}: {a['message']}" for a in failed)})
        else:
            result["status"] = "passed"
            ids = [a.get("applicationId") for a in artifacts if a.get("applicationId")]
            result["applicationId"] = ids[0] if len(set(ids)) == 1 else ids or None
    end_inputs, _ = compute_inputs(ctx.root, plan["watch"])
    changed = sorted(k for k in set(end_inputs) | set(plan["inputs"]) if end_inputs.get(k) != plan["inputs"].get(k))
    result["provenance"] = {
        "configFingerprint": plan["fingerprint"],
        "inputsChangedDuringRun": changed,
        "consistent": not changed,
    }
    result["durationMs"] = int((time.monotonic() - start) * 1000)
    result["logs"] = [c["log"] for c in commands if "log" in c]
    ctx.emit("platform_finished", f"platform {platform}: {result['status']} in {format_seconds(result['durationMs'] / 1000)}",
             platform=platform, status=result["status"], durationMs=result["durationMs"])
    return result


def aggregate(statuses: list[str], shared_failed: bool) -> str:
    if "interrupted" in statuses:
        return "interrupted"
    if statuses and all(s == "passed" for s in statuses):
        return "passed"
    if "passed" in statuses:
        return "partial"
    if shared_failed:
        return "failed"
    for status in ("rediscovery_required", "blocked", "failed"):
        if status in statuses:
            return status
    return "failed"


# --------------------------------------------------------------------------- lock


def acquire_lock(runs_dir: Path, run_id: str) -> tuple[Any, str | None]:
    lock = runs_dir / LOCK_NAME
    handle = open(lock, "a+", encoding="utf-8")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.seek(0)
        try:
            holder = json.load(handle)
            detail = f" (run {holder.get('runId')}, pid {holder.get('pid')} on {holder.get('host')})"
        except (ValueError, OSError):
            detail = ""
        handle.close()
        return None, "another build runner holds the project lock" + detail
    try:
        handle.seek(0)
        handle.truncate()
        json.dump({"pid": os.getpid(), "host": socket.gethostname(), "runId": run_id,
                   "startedAt": utc_now()}, handle)
        handle.flush()
    except BaseException:
        handle.close()
        raise
    return handle, None


# --------------------------------------------------------------------------- main flow


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Deterministic build runner for prepare-build configurations.")
    parser.add_argument("--project", default=".", help="project root (default: current directory)")
    parser.add_argument("--platform", required=True, help="platform id, comma-separated list, or 'all'")
    parser.add_argument("--profile", help="named profile (default: platform defaultProfile)")
    parser.add_argument("--check", action="store_true", help="validate config, prerequisites and compatibility only")
    parser.add_argument("--run-id", help="unique run id (default: generated)")
    parser.add_argument("--update-validation", action="store_true",
                        help="record the validated fingerprint for platforms that pass with consistent provenance")
    parser.add_argument("--quiet", action="store_true", help="suppress terminal progress (events still recorded)")
    return parser.parse_args(argv)


def fail_early(message: str) -> int:
    print(json.dumps({"status": "blocked", "failureCategory": "invalid_input", "message": message}))
    print(f"build-runner: {message}", file=sys.stderr)
    return EXIT_INVALID


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    root = Path(args.project).resolve()
    if not root.is_dir():
        return fail_early(f"project root {root} is not a directory")
    if args.run_id is not None and not ID_RE.match(args.run_id):
        return fail_early(f"unsafe run id {args.run_id!r}; must match {ID_RE.pattern}")
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_id = args.run_id or f"{stamp}-{args.platform.replace(',', '-')[:20]}-{uuid.uuid4().hex[:6]}"
    if not ID_RE.match(run_id):
        run_id = f"{stamp}-{uuid.uuid4().hex[:6]}"
    runs_dir = root / RUNS_RELATIVE
    runs_dir.mkdir(parents=True, exist_ok=True)
    run_dir = runs_dir / run_id
    try:
        run_dir.mkdir()
    except FileExistsError:
        return fail_early(f"run id {run_id!r} already exists at {run_dir}; choose another")
    ctx = RunContext(root, run_id, run_dir, args.quiet)
    ctx.logs_dir.mkdir()
    ctx.artifacts_dir.mkdir()

    def on_signal(signum: int, _frame: Any) -> None:
        # Idempotent; no locks or blocking work in a signal handler.
        ctx.interrupted.set()

    previous_handlers = {sig: signal.signal(sig, on_signal) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        try:
            return execute(ctx, args)
        except (Exception, KeyboardInterrupt) as exc:
            # Covers failures before execute's normal finalizer is established.
            status = "interrupted" if isinstance(exc, KeyboardInterrupt) or ctx.interrupted.is_set() else "failed"
            path = ctx.run_dir / "build-result.json"
            try:
                data = json.loads(path.read_text()) if path.exists() else {}
            except (OSError, ValueError):
                data = {}
            data.update(schemaVersion=SCHEMA_VERSION, runId=ctx.run_id, status=status,
                        exitCode=EXIT_BY_STATUS[status], finishedAt=utc_now(),
                        failureCategory="internal_error" if status == "failed" else "interrupted",
                        message=redact(f"{type(exc).__name__}: {exc}", ctx.secrets))
            try:
                atomic_write_json(path, data)
            except OSError as write_error:
                print(f"cannot persist final result: {write_error}", file=sys.stderr)
            print(json.dumps({"runId": ctx.run_id, "status": status, "exitCode": EXIT_BY_STATUS[status],
                              "result": str(path), "message": data["message"]}))
            return EXIT_BY_STATUS[status]
    finally:
        for sig, handler in previous_handlers.items():
            signal.signal(sig, handler)


def execute(ctx: RunContext, args: argparse.Namespace) -> int:
    root, started_mono = ctx.root, time.monotonic()
    config_path = root / CONFIG_RELATIVE
    result: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION, "runId": ctx.run_id, "projectRoot": str(root),
        "configPath": CONFIG_RELATIVE.as_posix(), "mode": "check" if args.check else "build",
        "startedAt": utc_now(), "finishedAt": None, "status": "running",
        "requestedPlatforms": [], "profile": args.profile, "source": source_state(root),
        "configuration": {}, "prerequisites": [], "compatibility": {}, "scheduling": None,
        "sharedPreparation": {"status": "not_run", "commands": []}, "platforms": {},
        "trackedChanges": None, "validationUpdates": [], "limitations": [
            "Structural artifact validation does not prove installation or launch (Stage 2).",
            "Build logs are stored verbatim apart from redaction of known sensitive environment values; "
            "arbitrary build output may still contain secrets. Keep run directories local.",
        ],
    }
    result_path = ctx.run_dir / "build-result.json"
    atomic_write_json(result_path, result)
    ctx.emit("run_started", f"run {ctx.run_id} started ({result['mode']}); results in {ctx.run_dir}",
             status="running")

    def finish(status: str) -> int:
        if ctx.interrupted.is_set():
            status = "interrupted"
        for name in result["requestedPlatforms"]:
            platform = result["platforms"].setdefault(name, {"commands": [], "artifacts": [], "logs": []})
            if platform.get("status") in (None, "running"):
                platform.update(status="interrupted" if status == "interrupted" else "blocked",
                                failureCategory="interrupted" if status == "interrupted" else "internal_error",
                                message="execution ended before this platform completed")
        if result["sharedPreparation"]["status"] == "running":
            result["sharedPreparation"]["status"] = "interrupted" if status == "interrupted" else "failed"
        result["status"] = status
        result["exitCode"] = EXIT_BY_STATUS[status]
        result["finishedAt"] = utc_now()
        result["durationMs"] = int((time.monotonic() - started_mono) * 1000)
        atomic_write_json(result_path, result)
        try:
            ctx.emit("run_finished", f"run finished: {status} (exit {result['exitCode']}); {result_path}",
                     status=status, durationMs=result["durationMs"])
        except OSError as exc:
            print(f"cannot append final event: {exc}", file=sys.stderr)
        summary = {"runId": ctx.run_id, "status": status, "exitCode": result["exitCode"],
                   "result": str(result_path),
                   "platforms": {p: r.get("status") for p, r in result["platforms"].items()}}
        print(json.dumps(summary))
        return result["exitCode"]

    requested_arg = [p.strip() for p in args.platform.split(",") if p.strip()]

    def all_platforms(status: str, category: str, message: str, names: list[str]) -> None:
        for name in names:
            result["platforms"][name] = {"status": status, "profile": args.profile, "failureCategory": category,
                                         "message": message, "commands": [], "artifacts": [], "logs": []}

    # 1. configuration
    if not config_path.is_file():
        names = requested_arg if "all" not in requested_arg else []
        result["requestedPlatforms"] = names
        message = (f"{CONFIG_RELATIVE} not found; run the prepare-build skill to discover and validate the "
                   "project build procedure")
        result["configuration"] = {"valid": False, "errors": [message]}
        all_platforms("rediscovery_required", "configuration_missing", message, names)
        ctx.emit("config_missing", message, status="rediscovery_required")
        return finish("rediscovery_required")
    raw_config = config_path.read_bytes()
    try:
        cfg = json.loads(raw_config)
        errors = validate_config(cfg)
    except ValueError as exc:
        cfg, errors = None, [f"config.json is not valid JSON: {exc}"]
    names = sorted(cfg["platforms"]) if cfg and not errors and "all" in requested_arg else \
        [p for p in requested_arg if p != "all"]
    result["requestedPlatforms"] = names
    if errors:
        result["configuration"] = {"valid": False, "errors": errors}
        all_platforms("blocked", "invalid_configuration", "configuration is invalid; see configuration.errors", names)
        ctx.emit("config_invalid", f"configuration invalid ({len(errors)} error(s)): {errors[0]}", status="blocked")
        return finish("blocked")
    result["configuration"] = {"valid": True, "sha256": hashlib.sha256(raw_config).hexdigest()}
    if not names:
        result["configuration"]["errors"] = ["no platforms requested"]
        ctx.emit("invalid_input", "no platforms requested", status="blocked")
        return finish("blocked")

    # 2. lock (build mode only; --check does not mutate the build workspace)
    lock_path = None
    if not args.check:
        lock_path, lock_error = acquire_lock(root / RUNS_RELATIVE, ctx.run_id)
        if lock_error:
            all_platforms("blocked", "lock_conflict", lock_error, names)
            ctx.emit("lock_conflict", lock_error, status="blocked")
            return finish("blocked")
    try:
        try:
            return run_requested(ctx, args, cfg, names, raw_config, result, finish)
        except (Exception, KeyboardInterrupt) as exc:
            status = "interrupted" if isinstance(exc, KeyboardInterrupt) or ctx.interrupted.is_set() else "failed"
            result["failureCategory"] = "interrupted" if status == "interrupted" else "internal_error"
            result["message"] = redact(f"{type(exc).__name__}: {exc}", ctx.secrets)
            return finish(status)
    finally:
        if lock_path is not None:
            lock_path.close()


def run_requested(ctx: RunContext, args, cfg: dict, names: list[str], raw_config: bytes, result: dict, finish) -> int:
    root = ctx.root
    tracked_before = tracked_snapshot(root)
    if tracked_before is None:
        result["limitations"].append("Git unavailable: tracked-file side effects were not checked.")
    elif result["source"].get("dirty"):
        result["limitations"].append("Working tree was dirty at start: artifacts are working-tree builds, "
                                     "not clean-revision builds.")

    # 3. shared prerequisites (toolchain identity feeds every platform fingerprint)
    shared_prereqs = [check_prerequisite(root, pre, ctx.secrets) for pre in cfg.get("prerequisites", [])]
    result["prerequisites"] = shared_prereqs
    for pre in shared_prereqs:
        ctx.emit("prerequisite", f"prerequisite {pre['id']}: {pre['status']} ({pre['detail']})", step=pre["id"],
                 status=pre["status"])
    shared_ok = all(p["status"] == "passed" for p in shared_prereqs)
    shared_toolchain = {p["id"]: p["identity"] for p in shared_prereqs if "identity" in p}

    plans: list[dict] = []
    for name in names:
        pres: dict[str, Any] = {"status": None, "commands": [], "artifacts": [], "logs": []}
        result["platforms"][name] = pres
        pcfg = cfg["platforms"].get(name)
        if pcfg is None:
            pres.update({"status": "rediscovery_required", "failureCategory": "platform_not_configured",
                         "message": f"platform '{name}' is not configured; run prepare-build discovery for it"})
            continue
        profile_name, procedure = effective_profile(pcfg, args.profile)
        pres["profile"] = profile_name
        pres["runtime"] = (procedure or {}).get("runtime")
        if procedure is None:
            pres.update({"status": "blocked", "failureCategory": "invalid_input",
                         "message": f"unknown profile '{profile_name}' for platform '{name}'"})
            continue
        if not shared_ok:
            failed = [p["id"] for p in shared_prereqs if p["status"] != "passed"]
            pres.update({"status": "blocked", "failureCategory": "missing_prerequisite",
                         "message": f"shared prerequisite(s) failed: {', '.join(failed)}; install or fix only "
                                    "with user approval"})
            continue
        prereqs = [check_prerequisite(root, pre, ctx.secrets) for pre in pcfg.get("prerequisites", [])]
        pres["prerequisites"] = prereqs
        for pre in prereqs:
            ctx.emit("prerequisite", f"prerequisite {pre['id']}: {pre['status']} ({pre['detail']})", platform=name,
                     step=pre["id"], status=pre["status"])
        watch = cfg.get("watchFiles", []) + pcfg.get("watchFiles", [])
        inputs, policy = compute_inputs(root, watch)
        toolchain = {**shared_toolchain, **{p["id"]: p["identity"] for p in prereqs if "identity" in p}}
        proc_hash = procedure_hash(cfg, name, profile_name, procedure)
        fp = fingerprint(inputs, proc_hash, toolchain)
        baseline = cfg.get("validation", {}).get(name, {}).get(profile_name)
        compat = evaluate_compatibility(baseline, {"fingerprint": fp, "inputs": inputs, "procedureHash": proc_hash,
                                                   "toolchain": toolchain}, policy)
        compat["fingerprint"] = fp
        result["compatibility"][name] = compat
        ctx.emit("compatibility", f"compatibility: {compat['state']}"
                 + (f" ({len(compat.get('changedInputs', []))} input(s) changed)" if "changedInputs" in compat else ""),
                 platform=name, status=compat["state"])
        failed_prereqs = [p for p in prereqs if p["status"] != "passed"]
        if failed_prereqs:
            hints = "; ".join(p.get("message", p["detail"]) for p in failed_prereqs)
            pres.update({"status": "blocked", "failureCategory": "missing_prerequisite",
                         "message": f"prerequisite(s) failed: {', '.join(p['id'] for p in failed_prereqs)}. {hints}"})
            continue
        if not compat["proceed"]:
            pres.update({"status": "rediscovery_required", "failureCategory": "incompatible_infrastructure",
                         "message": compat["reason"]})
            continue
        problems = check_commands_resolvable(root, cfg.get("preparation", []) + procedure["preparation"] + procedure["build"])
        if problems:
            if compat["state"] == "changed_compatible":
                pres.update({"status": "rediscovery_required", "failureCategory": "incompatible_infrastructure",
                             "message": "infrastructure changed and procedure is no longer resolvable: " + "; ".join(problems)})
            else:
                pres.update({"status": "blocked", "failureCategory": "missing_prerequisite",
                             "message": "; ".join(problems)})
            continue
        plans.append({"platform": name, "profile": profile_name, "procedure": procedure, "result": pres,
                      "compatibility": compat, "fingerprint": fp, "inputs": inputs, "watch": watch,
                      "procedureHash": proc_hash, "toolchain": toolchain})

    runnable = [plan["platform"] for plan in plans]
    if args.check:
        for plan in plans:
            plan["result"].update({"status": "passed", "checkOnly": True,
                                   "message": "checks passed; nothing was built"})
        result["scheduling"] = decide_schedule(runnable, cfg.get("execution", {}), None)
        return finish(aggregate([r["status"] for r in result["platforms"].values()], False))

    # 4. scheduling
    probes = probe_resources(root) if len(runnable) > 1 and cfg.get("execution", {}).get("concurrentPlatforms") else None
    schedule = decide_schedule(runnable, cfg.get("execution", {}), probes)
    result["scheduling"] = schedule
    ctx.emit("scheduling", f"scheduling: {schedule['mode']} x{schedule['parallelism']} ({schedule['reason']})",
             status=schedule["mode"])

    # 5. shared preparation, once, before any platform work
    shared_failed = False
    if plans and cfg.get("preparation"):
        shared = result["sharedPreparation"]
        shared["status"] = "running"
        for cmd in cfg["preparation"]:
            outcome = run_command(ctx, "shared", None, cmd)
            shared["commands"].append(outcome)
            if outcome["status"] != "passed":
                shared["status"] = outcome["status"]
                shared_failed = outcome["status"] != "interrupted"
                for plan in plans:
                    plan["result"].update({
                        "status": "interrupted" if outcome["status"] == "interrupted" else "blocked",
                        "failureCategory": "shared_preparation_failed",
                        "message": f"shared preparation step '{cmd['id']}' {outcome['status']}; see {outcome['log']}"})
                plans = []
                break
        else:
            shared["status"] = "passed"

    # 6. platforms
    if schedule["mode"] == "concurrent" and len(plans) > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=schedule["parallelism"]) as pool:
            list(pool.map(lambda plan: run_platform(ctx, cfg, plan), plans))
    else:
        for plan in plans:
            if ctx.interrupted.is_set():
                plan["result"].update({"status": "interrupted", "message": "not started; run interrupted"})
                continue
            run_platform(ctx, cfg, plan)

    # 7. side effects and provenance
    end_source = source_state(root)
    if result["source"].get("revision") and end_source.get("revision") != result["source"]["revision"]:
        result["source"]["revisionChangedDuringRun"] = end_source.get("revision")
        for plan in plans:
            plan["result"].setdefault("provenance", {})["consistent"] = False
    tracked_after = tracked_snapshot(root)
    if tracked_before is not None and tracked_after is not None:
        unexpected = sorted(p for p in set(tracked_before) | set(tracked_after)
                            if tracked_before.get(p) != tracked_after.get(p))
        result["trackedChanges"] = {"dirtyTrackedAtStart": len(tracked_before), "changedDuringRun": unexpected}
        if unexpected:
            ctx.emit("tracked_changes", f"tracked files changed during run (not reverted): {', '.join(unexpected)}",
                     status="warning")
    for plan in plans:
        provenance = plan["result"].get("provenance", {})
        provenance.update({"revision": result["source"].get("revision"), "branch": result["source"].get("branch"),
                           "dirty": result["source"].get("dirty"),
                           "cleanRevisionBuild": bool(result["source"].get("gitAvailable") and not result["source"].get("dirty")
                                                      and provenance.get("consistent"))})

    # 8. deterministic validation baseline update
    if args.update_validation:
        update_validation(ctx, cfg, plans, raw_config, result)
    statuses = [r["status"] for r in result["platforms"].values()]
    return finish(aggregate(statuses, shared_failed))


def update_validation(ctx: RunContext, cfg: dict, plans: list[dict], raw_config: bytes, result: dict) -> None:
    config_path = ctx.root / CONFIG_RELATIVE
    if config_path.read_bytes() != raw_config:
        result["limitations"].append("config.json changed during the run; validation baseline not updated.")
        return
    changed = False
    for plan in plans:
        pres = plan["result"]
        if pres["status"] != "passed" or not pres.get("provenance", {}).get("consistent"):
            result["validationUpdates"].append({"platform": plan["platform"], "updated": False,
                                                "reason": "platform did not pass with consistent provenance"})
            continue
        cfg.setdefault("validation", {}).setdefault(plan["platform"], {})[plan["profile"]] = {
            "fingerprint": plan["fingerprint"], "procedureHash": plan["procedureHash"], "inputs": plan["inputs"],
            "toolchain": plan["toolchain"], "runId": ctx.run_id, "validatedAt": utc_now(),
            "applicationId": pres.get("applicationId"),
            "artifacts": [{"id": a["id"], "type": a["type"], "sourcePath": a.get("sourcePath")}
                          for a in pres.get("artifacts", [])],
        }
        result["validationUpdates"].append({"platform": plan["platform"], "profile": plan["profile"], "updated": True,
                                            "fingerprint": plan["fingerprint"]})
        changed = True
    if changed:
        atomic_write_json(config_path, cfg)
        ctx.emit("validation_updated", "validation baseline updated in config.json for: "
                 + ", ".join(u["platform"] for u in result["validationUpdates"] if u["updated"]), status="passed")


if __name__ == "__main__":
    sys.exit(main())
