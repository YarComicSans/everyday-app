"""Focused tests for build_runner.py using small synthetic (non-Expo) projects.

Run: python3 -m unittest discover -s .agents/skills/prepare-build/scripts/tests -v
"""
from __future__ import annotations

import json
import fcntl
from unittest.mock import patch
import os
import signal
import struct
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
RUNNER = SCRIPTS / "build_runner.py"
sys.path.insert(0, str(SCRIPTS))
import build_runner as br  # noqa: E402

PY = sys.executable

MAKE_APK = textwrap.dedent("""
    import json, sys, zipfile, pathlib
    out, abi = sys.argv[1], sys.argv[2]
    pathlib.Path(out).parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("AndroidManifest.xml", b"manifest")
        z.writestr("classes.dex", b"dex")
        z.writestr("assets/index.android.bundle", "bundle")
        z.writestr(f"lib/{abi}/libapp.so", b"so")
    pathlib.Path(out).with_name("output-metadata.json").write_text(json.dumps({"applicationId": "com.example", "variantName": "release"}))
""")

MAKE_APP = textwrap.dedent("""
    import plistlib, struct, sys, pathlib
    app, platform = pathlib.Path(sys.argv[1]), int(sys.argv[2])
    app.mkdir(parents=True, exist_ok=True)
    plat = "iPhoneSimulator" if platform == 7 else "iPhoneOS"
    (app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "com.example", "CFBundleExecutable": "Example",
        "CFBundleSupportedPlatforms": [plat], "DTPlatformName": plat.lower()}))
    header = struct.pack("<IiIIIIII", 0xFEEDFACF, 0x0100000C, 0, 2, 1, 24, 0, 0)
    (app / "Example").write_bytes(header + struct.pack("<IIIIII", 0x32, 24, platform, 0, 0, 0))
    (app / "main.jsbundle").write_text("bundle")
""")


def cmd(cid: str, code: str, **extra) -> dict:
    return {"id": cid, "command": [PY, "-c", code], "timeoutSeconds": 30, **extra}


def write_cmd(cid: str, path: str, content: str = "x") -> dict:
    return cmd(cid, f"import pathlib;p=pathlib.Path({path!r});p.parent.mkdir(parents=True,exist_ok=True);p.write_text({content!r})")


def file_platform(out: str, **overrides) -> dict:
    platform = {
        "build": [write_cmd("build", out)],
        "artifacts": [{"id": "out", "type": "file", "path": out}],
        "runtime": {"devServerRequired": False},
    }
    platform.update(overrides)
    return platform


def base_config(**platforms) -> dict:
    return {
        "schemaVersion": 1,
        "watchFiles": ["infra.txt", {"path": "procedure.txt", "onChange": "rediscover"}],
        "prerequisites": [{"id": "python", "type": "executable", "name": Path(PY).name}],
        "preparation": [],
        "platforms": platforms or {"android": file_platform("out/android.bin"), "ios": file_platform("out/ios.bin")},
        "execution": {"concurrentPlatforms": False, "concurrencyReason": "synthetic test default"},
    }


class RunnerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "infra.txt").write_text("v1")
        (self.root / "procedure.txt").write_text("v1")
        (self.root / "tools").mkdir()
        (self.root / "tools/make_apk.py").write_text(MAKE_APK)
        (self.root / "tools/make_app.py").write_text(MAKE_APP)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write_config(self, cfg) -> None:
        path = self.root / ".development/build/config.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(cfg if isinstance(cfg, str) else json.dumps(cfg, indent=2))

    def config(self) -> dict:
        return json.loads((self.root / ".development/build/config.json").read_text())

    def run_runner(self, *args: str, env: dict | None = None) -> tuple[int, dict | None, dict]:
        proc = subprocess.run([PY, str(RUNNER), "--project", str(self.root), "--quiet", *args],
                              capture_output=True, text=True, timeout=120, env={**os.environ, **(env or {})})
        summary = json.loads(proc.stdout.strip().splitlines()[-1])
        result = json.loads(Path(summary["result"]).read_text()) if "result" in summary else None
        return proc.returncode, result, summary

    def events(self, result: dict) -> list[dict]:
        path = self.root / ".development/runs" / result["runId"] / "execution.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()]


class ConfigurationTests(RunnerTestCase):
    def test_missing_config_requires_rediscovery(self):
        code, result, _ = self.run_runner("--platform", "android")
        self.assertEqual(code, 3)
        self.assertEqual(result["status"], "rediscovery_required")
        self.assertEqual(result["platforms"]["android"]["failureCategory"], "configuration_missing")

    def test_invalid_config_is_rejected_before_any_command(self):
        cfg = base_config()
        marker = self.root / "ran.txt"
        cfg["platforms"]["android"]["build"] = [write_cmd("dup", str(marker)), write_cmd("dup", "x"),
                                                {"id": "empty", "command": []}]
        cfg["platforms"]["android"]["artifacts"][0]["path"] = "../escape"
        cfg["watchFiles"].append("/etc/passwd")
        self.write_config(cfg)
        code, result, _ = self.run_runner("--platform", "all")
        self.assertEqual(code, 2)
        self.assertEqual(result["status"], "blocked")
        errors = "\n".join(result["configuration"]["errors"])
        for fragment in ("duplicate id 'dup'", "nonempty array", "../escape", "/etc/passwd"):
            self.assertIn(fragment, errors)
        self.assertFalse(marker.exists())

    def test_unsupported_schema_and_malformed_json(self):
        self.write_config({"schemaVersion": 2, "platforms": {}})
        code, result, _ = self.run_runner("--platform", "android")
        self.assertEqual(code, 2)
        self.assertIn("unsupported", result["configuration"]["errors"][0])
        self.write_config("{not json")
        code, result, _ = self.run_runner("--platform", "android")
        self.assertEqual(code, 2)
        self.assertIn("not valid JSON", result["configuration"]["errors"][0])

    def test_unsafe_and_colliding_run_ids(self):
        self.write_config(base_config())
        code, _, summary = self.run_runner("--platform", "android", "--run-id", "../evil")
        self.assertEqual(code, 2)
        self.assertEqual(summary["failureCategory"], "invalid_input")
        code, _, _ = self.run_runner("--platform", "android", "--run-id", "fixed-id")
        self.assertEqual(code, 0)
        code, _, summary = self.run_runner("--platform", "android", "--run-id", "fixed-id")
        self.assertEqual(code, 2)
        self.assertIn("already exists", summary["message"])

    def test_unconfigured_platform_requires_rediscovery(self):
        self.write_config(base_config(android=file_platform("out/a.bin")))
        code, result, _ = self.run_runner("--platform", "ios")
        self.assertEqual(code, 3)
        self.assertEqual(result["platforms"]["ios"]["failureCategory"], "platform_not_configured")


class ExecutionTests(RunnerTestCase):
    def test_success_result_events_logs_and_preserved_artifacts(self):
        self.write_config(base_config())
        code, result, summary = self.run_runner("--platform", "all")
        self.assertEqual(code, 0, result)
        self.assertEqual(summary["platforms"], {"android": "passed", "ios": "passed"})
        run_dir = self.root / ".development/runs" / result["runId"]
        android = result["platforms"]["android"]
        artifact = android["artifacts"][0]
        self.assertTrue((run_dir / artifact["preservedPath"]).is_file())
        self.assertEqual(len(artifact["evidence"]["sha256"]), 64)
        self.assertTrue((run_dir / android["logs"][0]).is_file())
        self.assertFalse(android["provenance"]["cleanRevisionBuild"])  # not a git repo
        self.assertEqual(result["scheduling"]["mode"], "sequential")
        for key in ("schemaVersion", "runId", "projectRoot", "source", "startedAt", "finishedAt", "status",
                    "requestedPlatforms", "scheduling", "compatibility", "sharedPreparation", "limitations"):
            self.assertIn(key, result)
        types = [e["type"] for e in self.events(result)]
        for expected in ("run_started", "scheduling", "step_started", "step_finished", "artifact_validated",
                         "platform_finished", "run_finished"):
            self.assertIn(expected, types)
        self.assertTrue(all(e["schemaVersion"] == 1 and e["runId"] == result["runId"] for e in self.events(result)))
        with (self.root / ".development/runs" / br.LOCK_NAME).open("r+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_independent_platform_request(self):
        self.write_config(base_config())
        code, result, _ = self.run_runner("--platform", "ios")
        self.assertEqual(code, 0)
        self.assertEqual(list(result["platforms"]), ["ios"])
        self.assertFalse((self.root / "out/android.bin").exists())

    def test_platform_failure_does_not_stop_other_platform(self):
        cfg = base_config()
        cfg["platforms"]["android"]["build"] = [cmd("build", "import sys;print('compile error');sys.exit(4)")]
        self.write_config(cfg)
        code, result, _ = self.run_runner("--platform", "all")
        self.assertEqual(code, 1)
        self.assertEqual(result["status"], "partial")
        android = result["platforms"]["android"]
        self.assertEqual((android["status"], android["failureCategory"]), ("failed", "command_failed"))
        self.assertIn("compile error", android["commands"][0]["logTail"])
        self.assertEqual(result["platforms"]["ios"]["status"], "passed")

    def test_timeout_terminates_process_group(self):
        cfg = base_config()
        cfg["platforms"]["android"]["build"] = [dict(cmd("build", "import time;time.sleep(60)"), timeoutSeconds=1)]
        self.write_config(cfg)
        started = time.monotonic()
        code, result, _ = self.run_runner("--platform", "android")
        self.assertLess(time.monotonic() - started, 30)
        self.assertEqual(code, 1)
        self.assertEqual(result["platforms"]["android"]["failureCategory"], "command_timeout")

    def test_missing_prerequisite_blocks_only_that_platform(self):
        cfg = base_config()
        cfg["platforms"]["android"]["prerequisites"] = [
            {"id": "sdk", "type": "executable", "name": "definitely-missing-tool-xyz",
             "message": "Install the SDK only with user approval."}]
        self.write_config(cfg)
        code, result, _ = self.run_runner("--platform", "all")
        self.assertEqual(code, 1)  # partial
        android = result["platforms"]["android"]
        self.assertEqual((android["status"], android["failureCategory"]), ("blocked", "missing_prerequisite"))
        self.assertIn("user approval", android["message"])
        self.assertEqual(result["platforms"]["ios"]["status"], "passed")
        code, result, _ = self.run_runner("--platform", "android")
        self.assertEqual(code, 2)

    def test_missing_executable_and_environment(self):
        cfg = base_config()
        cfg["platforms"]["android"]["build"] = [{"id": "build", "command": ["no-such-binary-xyz"]}]
        cfg["platforms"]["ios"]["build"][0]["requiredEnvironment"] = ["BUILD_RUNNER_TEST_UNSET_VAR"]
        self.write_config(cfg)
        code, result, _ = self.run_runner("--platform", "all")
        self.assertEqual(code, 2)
        self.assertIn("not found on PATH", result["platforms"]["android"]["message"])
        ios = result["platforms"]["ios"]
        self.assertEqual((ios["status"], ios["failureCategory"]), ("blocked", "missing_prerequisite"))
        self.assertNotIn("BUILD_RUNNER_TEST_UNSET_VAR=", json.dumps(result))

    def test_shared_preparation_runs_once_and_failure_blocks_dependents(self):
        cfg = base_config()
        cfg["preparation"] = [cmd("prep", "import pathlib;p=pathlib.Path('count');p.write_text(p.read_text()+'x' if p.exists() else 'x')")]
        self.write_config(cfg)
        code, result, _ = self.run_runner("--platform", "all")
        self.assertEqual(code, 0)
        self.assertEqual((self.root / "count").read_text(), "x")
        cfg["preparation"] = [cmd("prep", "raise SystemExit(1)")]
        self.write_config(cfg)
        code, result, _ = self.run_runner("--platform", "all")
        self.assertEqual(code, 1)
        self.assertEqual(result["status"], "failed")
        self.assertEqual({p["failureCategory"] for p in result["platforms"].values()}, {"shared_preparation_failed"})

    def test_check_mode_runs_no_build_commands(self):
        self.write_config(base_config())
        code, result, _ = self.run_runner("--platform", "all", "--check")
        self.assertEqual(code, 0)
        self.assertTrue(result["platforms"]["android"]["checkOnly"])
        self.assertFalse((self.root / "out").exists())

    def test_secret_values_are_redacted_from_logs(self):
        cfg = base_config()
        cfg["platforms"]["android"]["build"].insert(0, cmd("leak", "import os;print('value', os.environ['MY_API_TOKEN'])"))
        self.write_config(cfg)
        code, result, _ = self.run_runner("--platform", "android", env={"MY_API_TOKEN": "supersecret123"})
        self.assertEqual(code, 0)
        log = (self.root / ".development/runs" / result["runId"] / result["platforms"]["android"]["logs"][0]).read_text()
        self.assertIn("[REDACTED:MY_API_TOKEN]", log)
        self.assertNotIn("supersecret123", log)

    def test_live_lock_is_reported_and_preserved(self):
        self.write_config(base_config())
        lock = self.root / ".development/runs" / br.LOCK_NAME
        lock.parent.mkdir(parents=True)
        with lock.open("w+") as holder:
            fcntl.flock(holder.fileno(), fcntl.LOCK_EX)
            # Even empty metadata must not undermine kernel ownership.
            code, result, _ = self.run_runner("--platform", "android")
            self.assertEqual(code, 2)
            self.assertEqual(result["platforms"]["android"]["failureCategory"], "lock_conflict")
            self.assertTrue(lock.exists())
        lock.write_text(json.dumps({"pid": 1, "host": "different-host", "runId": "stale"}))
        code, result, _ = self.run_runner("--platform", "android")
        self.assertEqual(code, 0)  # unlocked metadata is not ownership

    def test_interrupt_writes_result_and_exits_130(self):
        cfg = base_config()
        cfg["platforms"]["android"]["build"] = [dict(cmd("build", "import time;print('working',flush=True);time.sleep(60)"))]
        self.write_config(cfg)
        proc = subprocess.Popen([PY, str(RUNNER), "--project", str(self.root), "--quiet", "--platform", "all"],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        log_dir = self.root / ".development/runs"
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not any(log_dir.glob("*/logs/android.build.log")):
            time.sleep(0.1)
        time.sleep(0.5)
        proc.send_signal(signal.SIGINT)
        proc.send_signal(signal.SIGINT)
        out, _ = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 130)
        result = json.loads(Path(json.loads(out.strip().splitlines()[-1])["result"]).read_text())
        self.assertEqual(result["status"], "interrupted")
        self.assertEqual(result["platforms"]["android"]["status"], "interrupted")
        self.assertEqual(result["platforms"]["ios"]["status"], "interrupted")


class ArtifactTests(RunnerTestCase):
    def apk_platform(self, abi: str, required: str = "arm64-v8a") -> dict:
        out = "build/app.apk"
        return {
            "build": [{"id": "build", "command": [PY, "tools/make_apk.py", out, abi], "timeoutSeconds": 30}],
            "artifacts": [{"id": "apk", "type": "android-apk", "path": out, "applicationId": "com.example",
                           "requiredAbis": [required], "metadataFile": "build/output-metadata.json",
                           "requiredEntries": ["AndroidManifest.xml", "classes.dex", "assets/index.android.bundle"]}],
            "runtime": {"devServerRequired": False},
        }

    def app_platform(self, platform_code: int) -> dict:
        out = "build/Example.app"
        return {
            "build": [{"id": "build", "command": [PY, "tools/make_app.py", out, str(platform_code)], "timeoutSeconds": 30}],
            "artifacts": [{"id": "app", "type": "ios-simulator-app", "path": out, "applicationId": "com.example",
                           "requiredArchs": ["arm64"], "requiredEntries": ["main.jsbundle"]}],
            "runtime": {"devServerRequired": False},
        }

    def test_valid_apk_and_simulator_app(self):
        self.write_config(base_config(android=self.apk_platform("arm64-v8a"), ios=self.app_platform(7)))
        code, result, _ = self.run_runner("--platform", "all")
        self.assertEqual(code, 0, json.dumps(result["platforms"], indent=1))
        apk = result["platforms"]["android"]["artifacts"][0]
        self.assertEqual(apk["evidence"]["abis"], ["arm64-v8a"])
        self.assertEqual(result["platforms"]["android"]["applicationId"], "com.example")
        app = result["platforms"]["ios"]["artifacts"][0]
        self.assertEqual(app["evidence"]["executableSlices"], [{"arch": "arm64", "platform": "ios-simulator"}])
        run_dir = self.root / ".development/runs" / result["runId"]
        self.assertTrue((run_dir / app["preservedPath"] / "Info.plist").is_file())

    def test_wrong_abi_and_device_app_are_invalid(self):
        self.write_config(base_config(android=self.apk_platform("x86_64"), ios=self.app_platform(2)))
        code, result, _ = self.run_runner("--platform", "all")
        self.assertEqual(code, 1)
        android, ios = result["platforms"]["android"], result["platforms"]["ios"]
        self.assertEqual(android["failureCategory"], "artifact_invalid")
        self.assertIn("ABI", android["message"])
        self.assertEqual(ios["failureCategory"], "artifact_invalid")
        self.assertIn("simulator", ios["message"])

    def test_missing_and_ambiguous_artifacts(self):
        cfg = base_config(
            android=file_platform("out/a.bin", artifacts=[{"id": "x", "type": "file", "path": "out/missing.bin"}]),
            ios=file_platform("out/b.bin", build=[write_cmd("one", "out/1.bin"), write_cmd("two", "out/2.bin")],
                              artifacts=[{"id": "x", "type": "file", "glob": "out/*.bin"}]))
        self.write_config(cfg)
        code, result, _ = self.run_runner("--platform", "all")
        self.assertEqual(code, 1)
        self.assertEqual(result["platforms"]["android"]["failureCategory"], "artifact_missing")
        self.assertEqual(result["platforms"]["ios"]["failureCategory"], "artifact_ambiguous")

    def test_stale_artifact_from_failed_command_is_never_accepted(self):
        (self.root / "out").mkdir()
        (self.root / "out/android.bin").write_text("old")
        cfg = base_config()
        cfg["platforms"]["android"]["build"] = [cmd("build", "raise SystemExit(2)")]
        self.write_config(cfg)
        code, result, _ = self.run_runner("--platform", "android")
        self.assertEqual(code, 1)
        self.assertEqual(result["platforms"]["android"]["artifacts"], [])

    def test_require_fresh_output_and_incremental_noop(self):
        cfg = base_config()
        cfg["platforms"]["android"]["artifacts"][0]["requireFreshOutput"] = True
        self.write_config(cfg)
        code, result, _ = self.run_runner("--platform", "android")
        self.assertEqual(code, 0)
        # Second run rewrites identical content: a fresh-output workflow must flag this as stale ...
        code, result, _ = self.run_runner("--platform", "android")
        self.assertEqual(result["platforms"]["android"]["failureCategory"], "artifact_stale")
        # ... while the default accepts a successful incremental no-op and records it.
        cfg["platforms"]["android"]["artifacts"][0].pop("requireFreshOutput")
        self.write_config(cfg)
        code, result, _ = self.run_runner("--platform", "android")
        self.assertEqual(code, 0)
        self.assertFalse(result["platforms"]["android"]["artifacts"][0]["evidence"]["changedDuringRun"])


class CompatibilityTests(RunnerTestCase):
    def test_baseline_reuse_change_and_rediscovery(self):
        self.write_config(base_config())
        code, result, _ = self.run_runner("--platform", "all")
        self.assertEqual(result["compatibility"]["android"]["state"], "unvalidated")
        self.assertNotIn("validation", self.config())  # no update without the flag
        code, result, _ = self.run_runner("--platform", "all", "--update-validation")
        self.assertEqual(code, 0)
        baseline = self.config()["validation"]["android"]["default"]
        self.assertEqual(baseline["runId"], result["runId"])

        code, result, _ = self.run_runner("--platform", "all")
        self.assertEqual(result["compatibility"]["android"]["state"], "unchanged")

        (self.root / "infra.txt").write_text("v2")
        code, result, _ = self.run_runner("--platform", "android")
        compat = result["compatibility"]["android"]
        self.assertEqual((code, compat["state"]), (0, "changed_compatible"))
        self.assertEqual(compat["changedInputs"], ["infra.txt"])

        (self.root / "procedure.txt").write_text("v2")
        code, result, _ = self.run_runner("--platform", "all")
        self.assertEqual(code, 3)
        self.assertEqual(result["platforms"]["android"]["failureCategory"], "incompatible_infrastructure")
        self.assertFalse((self.root / ".development/runs" / result["runId"] / "logs" / "android.build.log").exists())

    def test_failed_revalidation_keeps_previous_baseline(self):
        cfg = base_config()
        cfg["platforms"]["android"]["build"].insert(0, cmd("conditional", "import pathlib;raise SystemExit(int(pathlib.Path('infra.txt').read_text() != 'v1'))"))
        self.write_config(cfg)
        self.run_runner("--platform", "android", "--update-validation")
        before = self.config()["validation"]["android"]["default"]
        (self.root / "infra.txt").write_text("v2")
        code, result, _ = self.run_runner("--platform", "android", "--update-validation")
        self.assertEqual(code, 1)
        self.assertIn("infrastructure changed", result["platforms"]["android"]["message"])
        self.assertEqual(self.config()["validation"]["android"]["default"], before)
        self.assertFalse(result["validationUpdates"][0]["updated"])

    def test_removed_command_executable_after_change_requires_rediscovery(self):
        (self.root / "build.sh").write_text("#!/bin/sh\nmkdir -p out && echo x > out/android.bin\n")
        (self.root / "build.sh").chmod(0o755)
        cfg = base_config(android=file_platform("out/android.bin", build=[{"id": "build", "command": ["./build.sh"]}]))
        cfg["watchFiles"].append("build.sh")
        self.write_config(cfg)
        self.assertEqual(self.run_runner("--platform", "android", "--update-validation")[0], 0)
        (self.root / "build.sh").unlink()
        code, result, _ = self.run_runner("--platform", "android")
        self.assertEqual(code, 3)
        self.assertIn("build.sh", result["platforms"]["android"]["message"])

    def test_evaluate_compatibility_pure(self):
        current = {"fingerprint": "b", "inputs": {"a": "2"}, "procedureHash": "p", "toolchain": {"x": "1"}}
        baseline = {"fingerprint": "a", "inputs": {"a": "1"}, "procedureHash": "p", "toolchain": {"x": "0"}, "runId": "r"}
        finding = br.evaluate_compatibility(baseline, current, {"a": "revalidate"})
        self.assertEqual(finding["state"], "rediscovery_required")
        self.assertEqual(finding["toolchainChanges"], ["x"])
        current["toolchain"] = baseline["toolchain"]
        current["procedureHash"] = "different"
        self.assertEqual(br.evaluate_compatibility(baseline, current, {})["state"], "rediscovery_required")
        current["procedureHash"] = baseline["procedureHash"]
        self.assertEqual(br.evaluate_compatibility(baseline, current, {"a": "revalidate"})["state"], "changed_compatible")
        self.assertEqual(br.evaluate_compatibility(baseline, current, {"a": "rediscover"})["state"], "rediscovery_required")


class SchedulingTests(RunnerTestCase):
    GOOD = {"cpuCount": 12, "loadAverage1m": 1.0, "freeDiskMB": 100000, "availableMemoryMB": 32000,
            "memoryPressureLevel": 1, "errors": []}

    def test_decisions(self):
        safe = {"concurrentPlatforms": True}
        two = ["android", "ios"]
        self.assertEqual(br.decide_schedule(["android"], safe, self.GOOD)["mode"], "sequential")
        self.assertIn("does not declare", br.decide_schedule(two, {}, self.GOOD)["reason"])
        decision = br.decide_schedule(two, safe, self.GOOD)
        self.assertEqual((decision["mode"], decision["parallelism"]), ("concurrent", 2))
        low_memory = {**self.GOOD, "availableMemoryMB": 5000}
        self.assertEqual(br.decide_schedule(two, safe, low_memory)["mode"], "sequential")
        busy = {**self.GOOD, "loadAverage1m": 10.5}
        self.assertEqual(br.decide_schedule(two, safe, busy)["mode"], "sequential")
        pressure = {**self.GOOD, "memoryPressureLevel": 2}
        self.assertIn("pressure", br.decide_schedule(two, safe, pressure)["reason"])
        unknown = {**self.GOOD, "availableMemoryMB": None}
        self.assertIn("unavailable", br.decide_schedule(two, safe, unknown)["reason"])
        low_disk = {**self.GOOD, "freeDiskMB": 10}
        self.assertIn("disk", br.decide_schedule(two, safe, low_disk)["reason"])
        capped = br.decide_schedule(two, {**safe, "maxParallelPlatforms": 1}, self.GOOD)
        self.assertEqual(capped["mode"], "sequential")

    def test_real_probes_and_concurrent_synthetic_run(self):
        probes = br.probe_resources(self.root)
        self.assertIsNotNone(probes["freeDiskMB"])
        cfg = base_config()
        cfg["execution"] = {"concurrentPlatforms": True, "concurrencyReason": "independent outputs",
                            "resources": {"minAvailableMemoryMBPerPlatform": 0, "minFreeDiskMB": 0,
                                          "minIdleCpusPerPlatform": 0}}
        self.write_config(cfg)
        code, result, _ = self.run_runner("--platform", "all")
        self.assertEqual(code, 0)
        # Either branch is legitimate depending on host probes; the decision and reason must be recorded.
        self.assertIn(result["scheduling"]["mode"], ("concurrent", "sequential"))
        self.assertTrue(result["scheduling"]["reason"])


class GitSideEffectTests(RunnerTestCase):
    def test_tracked_change_detected_and_not_reverted(self):
        def git(*args):
            subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True)
        git("init", "-q")
        git("-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "init")
        (self.root / "tracked.txt").write_text("original")
        (self.root / ".gitignore").write_text("/.development/runs/\n/out/\n")
        git("add", "tracked.txt", ".gitignore")
        git("-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-q", "-m", "tracked")
        cfg = base_config()
        cfg["platforms"]["android"]["build"].insert(0, write_cmd("touch", "tracked.txt", "modified"))
        self.write_config(cfg)
        git("add", ".development/build/config.json", "infra.txt", "procedure.txt", "tools")
        git("-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-q", "-m", "config")
        code, result, _ = self.run_runner("--platform", "all")
        self.assertEqual(code, 0)
        self.assertFalse(result["source"]["dirty"])
        self.assertEqual(result["trackedChanges"]["changedDuringRun"], ["tracked.txt"])
        self.assertEqual((self.root / "tracked.txt").read_text(), "modified")
        ignored = subprocess.run(["git", "check-ignore", "-q", f".development/runs/{result['runId']}/build-result.json"],
                                 cwd=self.root)
        self.assertEqual(ignored.returncode, 0)





class ReviewRegressionTests(RunnerTestCase):
    def test_heartbeat_invalid_values(self):
        for value in ("oops", "0", "-1", "nan", "inf"):
            with patch.dict(os.environ, {"BUILD_RUNNER_HEARTBEAT_SECONDS": value}):
                self.assertEqual(br.heartbeat_seconds(), 60.0)
        self.write_config(base_config())
        self.assertEqual(self.run_runner("--platform", "android", "--check",
                                        env={"BUILD_RUNNER_HEARTBEAT_SECONDS": "oops"})[0], 0)

    def test_same_named_artifacts_preserved_independently(self):
        cfg = base_config(android=file_platform("a/output.bin",
            build=[write_cmd("one", "a/output.bin", "one"), write_cmd("two", "b/output.bin", "two")],
            artifacts=[{"id": "one", "type": "file", "path": "a/output.bin"},
                       {"id": "two", "type": "file", "path": "b/output.bin"}]))
        self.write_config(cfg)
        code, result, _ = self.run_runner("--platform", "android")
        self.assertEqual(code, 0)
        run = self.root / br.RUNS_RELATIVE / result["runId"]
        arts = result["platforms"]["android"]["artifacts"]
        self.assertNotEqual(arts[0]["preservedPath"], arts[1]["preservedPath"])
        self.assertEqual([(run / a["preservedPath"]).read_text() for a in arts], ["one", "two"])

    def test_config_watch_ignores_validation_rewrites(self):
        cfg = base_config()
        cfg["watchFiles"] += [".development/build/config.json", ".development/build/*.json", ".development/build"]
        self.write_config(cfg)
        self.assertEqual(self.run_runner("--platform", "android", "--update-validation")[0], 0)
        code, result, _ = self.run_runner("--platform", "android", "--update-validation")
        self.assertEqual(code, 0)
        self.assertEqual(result["compatibility"]["android"]["state"], "unchanged")

    def test_path_prefix_and_future_outputs_not_accepted(self):
        commands = [dict(write_cmd("prep", "app/out"), expectedOutputs=["app"]),
                    cmd("wrong", "pass", workingDirectory="application")]
        self.assertTrue(br.check_commands_resolvable(self.root, commands))
        commands[1]["workingDirectory"] = "app/sub"
        self.assertFalse(br.check_commands_resolvable(self.root, commands))
        self.assertTrue(br.check_commands_resolvable(self.root, list(reversed(commands))))

    def test_background_child_does_not_delay_step(self):
        cfg = base_config(android=file_platform("out/android.bin",
            preparation=[cmd("daemon", "import subprocess,sys;subprocess.Popen([sys.executable,'-c','import time;time.sleep(8)'],start_new_session=True);print('parent done',flush=True)")]))
        self.write_config(cfg)
        start = time.monotonic()
        code, result, _ = self.run_runner("--platform", "android")
        self.assertEqual(code, 0)
        self.assertLess(time.monotonic() - start, 6)
        run = self.root / br.RUNS_RELATIVE / result["runId"]
        self.assertIn("parent done", (run / "logs/android.daemon.log").read_text())

    def test_unexpected_exception_finalizes(self):
        self.write_config(base_config())
        with patch.object(br, "run_requested", side_effect=PermissionError("simulated")):
            code = br.main(["--project", str(self.root), "--platform", "all", "--quiet", "--run-id", "crash"])
        self.assertEqual(code, 1)
        result = json.loads((self.root / br.RUNS_RELATIVE / "crash/build-result.json").read_text())
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["failureCategory"], "internal_error")
        self.assertTrue(result["finishedAt"])

    def test_copy_error_does_not_block_independent_platform(self):
        self.write_config(base_config())
        original = br.shutil.copy2
        def copy(source, dest, *args, **kwargs):
            if "android" in str(dest):
                raise PermissionError("simulated copy failure")
            return original(source, dest, *args, **kwargs)
        with patch.object(br.shutil, "copy2", side_effect=copy):
            code = br.main(["--project", str(self.root), "--platform", "all", "--quiet", "--run-id", "copy"])
        self.assertEqual(code, 1)
        result = json.loads((self.root / br.RUNS_RELATIVE / "copy/build-result.json").read_text())
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["platforms"]["android"]["status"], "failed")
        self.assertEqual(result["platforms"]["ios"]["status"], "passed")

if __name__ == "__main__":
    unittest.main()
