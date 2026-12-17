"""Run trusted local project checks on disposable exact Git snapshots.

No installs or package lifecycle hooks. This is workspace isolation, not an OS
security sandbox. Explicit opt-in is required by the calling workflow.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tarfile
import tempfile
import time
from collections import Counter

TOOLS = {
    "eslint": ["node_modules/eslint/bin/eslint.js", ".", "--format", "json", "--no-cache"],
    "typecheck": ["node_modules/typescript/bin/tsc", "--noEmit", "--pretty", "false", "--incremental", "false"],
    "jest": ["node_modules/jest/bin/jest.js", "--runInBand", "--ci", "--no-cache", "--json", "--outputFile", ".native-jest.json"],
}
FIXTURES = "src/sections/bus/services/gspns/__fixtures__"
TIMEOUT = 180
MAX_LOG = 16 * 1024 * 1024


def digest(data):
    return hashlib.sha256(data).hexdigest()


def git(root, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1", GIT_OPTIONAL_LOCKS="0", GIT_ALLOW_PROTOCOL="")
    return subprocess.check_output(["git", "-C", str(root), *args], env=env, timeout=60)


def record(path, run):
    data = path.read_bytes()
    return {"path": str(path.relative_to(run)), "sha256": digest(data), "bytes": len(data)}


def safe_copy_tree(source, target):
    # APFS clone avoids copying the installed dependency tree's actual blocks.
    # Elsewhere copy independently; never link to the live repository.
    if shutil.which("cp") and os.uname().sysname == "Darwin":
        subprocess.run(["/bin/cp", "-cR", str(source), str(target)], check=True, timeout=180)
    else:
        shutil.copytree(source, target, symlinks=True)


def execute(command, cwd, env, log_dir, key, run, timeout=TIMEOUT, input_path=None):
    stdout, stderr = log_dir / (key + ".stdout"), log_dir / (key + ".stderr")
    start = time.monotonic()
    status, code = "finished", None
    with stdout.open("xb") as out, stderr.open("xb") as err, open(input_path or os.devnull, "rb") as inp:
        try:
            proc = subprocess.Popen(command, cwd=cwd, env=env, stdin=inp, stdout=out, stderr=err, start_new_session=True)
            deadline = start + timeout
            while proc.poll() is None:
                if time.monotonic() >= deadline or max(stdout.stat().st_size, stderr.stat().st_size) > MAX_LOG:
                    status = "timeout" if time.monotonic() >= deadline else "log-limit"
                    os.killpg(proc.pid, signal.SIGKILL)
                    break
                time.sleep(.1)
            code = proc.wait()
        except OSError as exc:
            err.write(str(exc).encode())
            status = "unavailable"
    return {"command": command, "execution": status, "exit_code": code,
            "seconds": round(time.monotonic() - start, 3),
            "stdout": record(stdout, run), "stderr": record(stderr, run)}


def normalize_path(value, workspace):
    try:
        return str(Path(value).relative_to(workspace)) if Path(value).is_absolute() else value
    except ValueError:
        return value


def parse_lint(data, workspace):
    rows = json.loads(data)
    if not isinstance(rows, list):
        raise ValueError("ESLint did not return an array")
    return [{"file": normalize_path(row["filePath"], workspace), "line": m.get("line"),
             "column": m.get("column"), "rule": m.get("ruleId") or "parser",
             "severity": m["severity"], "message": m["message"]}
            for row in rows for m in row["messages"]]


def parse_tsc(data, workspace):
    rows = []
    for line in data.splitlines():
        match = re.match(r"^(?:(.+)\((\d+),(\d+)\): )?error TS(\d+): (.*)$", line)
        if match:
            file, ln, col, code, message = match.groups()
            rows.append({"file": normalize_path(file, workspace) if file else None,
                         "line": int(ln) if ln else None, "column": int(col) if col else None,
                         "rule": "TS" + code, "severity": 2, "message": message})
        elif rows and line.startswith((" ", "\t")):
            rows[-1]["message"] += "\n" + line
    return rows


def parse_jest(data, workspace):
    obj = json.loads(data)
    if not isinstance(obj.get("testResults"), list):
        raise ValueError("Jest report is missing testResults")
    rows = []
    for suite in obj["testResults"]:
        file = normalize_path(suite["name"], workspace)
        assertions = suite.get("assertionResults", [])
        if suite.get("status") == "failed" and not any(a["status"] == "failed" for a in assertions):
            rows.append({"file": file, "rule": "suite", "severity": 2,
                         "message": "Suite failed before or outside assertions",
                         "detail": suite.get("message", "")[:8000]})
        for a in assertions:
            if a["status"] == "failed":
                rows.append({"file": file, "rule": "test", "severity": 2, "message": a["fullName"],
                             "detail": "\n".join(a.get("failureMessages", []))[:8000]})
    counts = {k: obj.get(k) for k in ("numTotalTests", "numPassedTests", "numFailedTests", "numPendingTests",
                                     "numTotalTestSuites", "numFailedTestSuites")}
    return rows, counts


def tool_result(key, execution, workspace, run, log_dir):
    item = dict(execution, diagnostics=[], status="blocked")
    if item["execution"] != "finished":
        return item
    code = item["exit_code"]
    try:
        text = (run / item["stdout"]["path"]).read_text(errors="replace")
        if key == "eslint":
            if code not in (0, 1):
                return item
            item["diagnostics"] = parse_lint(text, workspace)
        elif key == "typecheck":
            item["diagnostics"] = parse_tsc(text, workspace)
            if code not in (0, 1, 2) or (code != 0 and not item["diagnostics"]):
                return item
        else:
            result = workspace / ".native-jest.json"
            if not result.is_file() or result.is_symlink() or result.stat().st_size > MAX_LOG or code not in (0, 1):
                return item
            target = log_dir / "jest.json"
            shutil.copyfile(result, target)
            item["structured"] = record(target, run)
            item["diagnostics"], item["tests"] = parse_jest(target.read_text(), workspace)
            if not item["tests"]["numTotalTests"]:
                return item
        item["status"] = "failed" if code else "passed"
        if key == "eslint" and code == 0 and item["diagnostics"]:
            item["status"] = "warnings"
        if code and not item["diagnostics"]:
            item["status"] = "blocked"
    except (ValueError, KeyError, TypeError, OSError) as exc:
        item["parse_error"] = str(exc)
    return item


def compare(base, head, renames):
    if any(x["status"] == "blocked" for x in (base, head)):
        return {"status": "unavailable", "new": [], "preexisting": [], "resolved": []}
    def key(d, old=False):
        file = renames.get(d["file"], d["file"]) if old else d["file"]
        return (file, d["rule"], d["severity"], d["message"])
    remaining = Counter(key(d, True) for d in base["diagnostics"])
    new, existing = [], []
    for d in head["diagnostics"]:
        k = key(d)
        if remaining[k]:
            existing.append(d)
            remaining[k] -= 1
        else:
            new.append(d)
    resolved = []
    for d in base["diagnostics"]:
        k = key(d, True)
        if remaining[k]:
            resolved.append(d)
            remaining[k] -= 1
    return {"status": "compared", "new": new, "preexisting": existing, "resolved": resolved}


def snapshot(root, revision, workspace):
    workspace.mkdir()
    with tempfile.TemporaryFile() as archive:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1", GIT_ALLOW_PROTOCOL="")
        subprocess.run(["git", "-C", str(root), "archive", "--format=tar", revision],
                       stdout=archive, env=env, check=True, timeout=60)
        archive.seek(0)
        with tarfile.open(fileobj=archive) as tar:
            tar.extractall(workspace, filter="data")
    # Git archive may apply export-ignore or export-subst. Do not accept an
    # incomplete or modified snapshot as a native result for an exact revision.
    algorithm = "sha1" if len(revision) == 40 else "sha256"
    for entry in git(root, "ls-tree", "-r", "-z", revision).split(b"\0"):
        if not entry:
            continue
        meta, name = entry.split(b"\t", 1)
        mode, kind, oid = meta.decode().split()
        if kind == "commit":
            raise ValueError("Native review does not materialize submodules")
        if mode not in ("100644", "100755"):
            continue
        file = workspace / os.fsdecode(name)
        if not file.is_file() or file.is_symlink():
            raise ValueError(f"Git archive omitted regular file: {os.fsdecode(name)}")
        data = file.read_bytes()
        actual = hashlib.new(algorithm, f"blob {len(data)}\0".encode() + data).hexdigest()
        if actual != oid:
            raise ValueError(f"Git archive altered regular file: {os.fsdecode(name)}")


def run_native(root, base, head, run, renames=None):
    root, run = Path(root), Path(run)
    results = {"version": 1, "base": base, "head": head, "sides": {}, "comparison": {},
               "scope": "Full repository checks; native results are separate from static rules.",
               "isolation": "Disposable Git snapshots with a private copy of installed dependencies; trusted code execution, not a security sandbox.",
               "limitations": ["Installed dependency contents are reused, not reinstalled or individually audited.",
                               "No package lifecycle hooks; Section and Expo type generation are explicitly executed.",
                               "No fixture fetch; available local fixtures are copied and hashed."]}
    lock = root / "package-lock.json"
    package = root / "package.json"
    deps = root / "node_modules"
    expected = {name: digest((root / name).read_bytes()) for name in ("package.json", "package-lock.json")}
    # Reject locally incompatible dependency manifests rather than silently
    # testing a different dependency graph.
    results["dependency_manifests"] = expected
    if (deps / ".package-lock.json").is_file():
        results["installed_lock_sha256"] = digest((deps / ".package-lock.json").read_bytes())
    results["node"] = subprocess.check_output(["node", "--version"], text=True).strip()
    results["fixtures"] = []
    source = root / FIXTURES
    if source.is_dir():
        for p in sorted(source.rglob("*")):
            if p.is_file() and not p.is_symlink():
                results["fixtures"].append({"path": str(p.relative_to(source)), "sha256": digest(p.read_bytes())})
    native_dir = run / "native"
    native_dir.mkdir()
    with tempfile.TemporaryDirectory(prefix="standards-native-", dir=run) as tmp:
        temp = Path(tmp)
        private_deps = temp / "dependencies"
        require_deps = any(all(digest(git(root, "show", f"{rev}:{name}")) == h for name, h in expected.items())
                           for rev in (base, head))
        if require_deps:
            if not deps.is_dir():
                results["limitations"].append("Installed node_modules unavailable.")
            else:
                safe_copy_tree(deps, private_deps)
        for side, revision in (("base", base), ("head", head)):
            logs = native_dir / side
            logs.mkdir()
            entry = {"revision": revision, "tools": {}}
            results["sides"][side] = entry
            if any(digest(git(root, "show", f"{revision}:{name}")) != h for name, h in expected.items()) or not private_deps.is_dir():
                entry["reason"] = "Pinned dependency manifests differ from the installed checkout or dependencies are unavailable."
                entry["tools"] = {k: {"status": "blocked", "diagnostics": [], "reason": entry["reason"]} for k in TOOLS}
                continue
            work = temp / side
            entry["workspace"] = str(work)
            snapshot(root, revision, work)
            # One private dependency copy shared sequentially, never the live node_modules.
            (work / "node_modules").symlink_to(private_deps, target_is_directory=True)
            if source.is_dir() and not (work / FIXTURES).exists():
                (work / FIXTURES).parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(source, work / FIXTURES, symlinks=False)
            home = temp / (side + "-home")
            home.mkdir()
            env = {"PATH": os.environ["PATH"], "HOME": str(home), "TMPDIR": str(home),
                   "CI": "1", "EXPO_OFFLINE": "1", "EXPO_NO_TELEMETRY": "1",
                   "npm_config_offline": "true", "NO_COLOR": "1", "LANG": "en_US.UTF-8"}
            gen = execute(["node", "scripts/sections/cli.js", "generate"], work, env, logs, "generate", run, 60)
            entry["generation"] = gen
            if gen["exit_code"] != 0 or gen["execution"] != "finished":
                entry["tools"] = {k: {"status": "blocked", "diagnostics": [], "reason": "Section generation failed"} for k in TOOLS}
                continue
            # Copy a fixed helper into the disposable checkout so module resolution
            # uses this snapshot's private dependency tree.
            helper = work / ".standards-generate-types.cjs"
            shutil.copyfile(Path(__file__).with_name("generate_types.cjs"), helper)
            types = execute(["node", helper.name], work, env, logs, "types", run, 30)
            entry["type_generation"] = types
            helper.unlink()
            entry["generated_types"] = {
                name: digest((work / name).read_bytes())
                for name in ("expo-env.d.ts", ".expo/types/router.d.ts")
                if (work / name).is_file()
            }
            for key, args in TOOLS.items():
                if key == "typecheck" and (types["execution"] != "finished" or types["exit_code"] != 0):
                    entry["tools"][key] = {"status": "blocked", "diagnostics": [], "reason": "Expo type generation failed"}
                    continue
                print(f"Native {side}: {key}", flush=True)
                execution = execute(["node", *args], work, env, logs, key, run)
                entry["tools"][key] = tool_result(key, execution, work, run, logs)
                print(f"  {entry['tools'][key]['status']} ({execution['seconds']}s)", flush=True)
    for key in TOOLS:
        results["comparison"][key] = compare(results["sides"]["base"]["tools"][key],
                                              results["sides"]["head"]["tools"][key], renames or {})
    return results
