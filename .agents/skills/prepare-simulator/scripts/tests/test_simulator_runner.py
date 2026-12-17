"""Focused tests for simulator_runner.py against stateful fake adb/emulator/xcrun tools.

Run: python3 -m unittest discover -s .agents/skills/prepare-simulator/scripts/tests -v

Real devices are never touched: every test points the config at fake tools in a temporary directory
and isolates the session registry with SIMULATOR_RUNNER_HOME.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import plistlib
import signal
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import socket
import zipfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
RUNNER = SCRIPTS / "simulator_runner.py"
FAKE = Path(__file__).resolve().parent / "fake_tools.py"
sys.path.insert(0, str(SCRIPTS))
import simulator_runner as sr  # noqa: E402

UDID = "11111111-2222-3333-4444-555555555555"
PKG = "com.example"
ARCH_CPU = {"arm64": 0x0100000C, "x86_64": 0x01000007}
DESTRUCTIVE = ("uninstall", "erase", "clear", "-wipe-data", "-initdata", "delete", "reset")


def make_apk(path: Path, abi: str = "arm64-v8a") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("AndroidManifest.xml", b"manifest")
        z.writestr("classes.dex", b"dex")
        z.writestr(f"lib/{abi}/libapp.so", b"so")


def make_app(app: Path, platform: int = 7, min_os: str = "16.4") -> None:
    app.mkdir(parents=True, exist_ok=True)
    (app / "Info.plist").write_bytes(plistlib.dumps({
        "CFBundleIdentifier": PKG, "CFBundleExecutable": "Example", "CFBundleSupportedPlatforms": ["iPhoneSimulator"],
        "DTPlatformName": "iphonesimulator", "MinimumOSVersion": min_os}))
    cpu = ARCH_CPU.get(sr.host_arch(), ARCH_CPU["arm64"])
    header = struct.pack("<IiIIIIII", 0xFEEDFACF, cpu, 0, 2, 1, 24, 0, 0)
    (app / "Example").write_bytes(header + struct.pack("<IIIIII", 0x32, 24, platform, 0, 0, 0))
    (app / "main.jsbundle").write_text("bundle")


class Harness(unittest.TestCase):
    """Builds a synthetic project, Stage 1 build result, simulator config and fake toolchain."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="simrunner-"))
        self.project = self.tmp / "project"
        self.home = self.tmp / "registry"
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        for tool in ("adb", "emulator", "xcrun"):
            script = self.bin / tool
            script.write_text(f"#!/bin/sh\nexec '{sys.executable}' '{FAKE}' {tool} \"$@\"\n")
            script.chmod(0o755)
        self.state_path = self.tmp / "fake-state.json"
        self.write_state({"avds": ["test_avd"], "running": {}, "physical": ["R58PHYSICAL"], "installed": {},
                          "package": PKG, "app_running": False,
                          "sim": {"udid": UDID, "state": "Shutdown", "runtime": "com.apple.CoreSimulator.SimRuntime.iOS-26-4",
                                  "version": "26.4", "set": str(self.tmp / "devices")}})
        self.build_path = self.make_build("build-1")
        self.config = {
            "schemaVersion": 1,
            "platforms": {
                "android": {"adapter": "android-emulator", "tools": {"adb": str(self.bin / "adb"),
                                                                     "emulator": str(self.bin / "emulator")},
                            "defaultProfile": "default",
                            "profiles": {"default": {"device": {"avd": "test_avd"}, "constraints": {"minApi": 24},
                                                     "timeouts": {"bootSeconds": 10, "observeSeconds": 0.1,
                                                                  "commandSeconds": 10}}}},
                "ios": {"adapter": "ios-simulator", "tools": {"xcrun": str(self.bin / "xcrun")},
                        "defaultProfile": "default",
                        "profiles": {"default": {"device": {"udid": UDID},
                                                 "timeouts": {"bootSeconds": 10, "observeSeconds": 0.1,
                                                              "commandSeconds": 10}}}}},
            "execution": {"concurrentPlatforms": False, "concurrencyReason": "test"},
        }
        self.write_config()
        self.env = {**os.environ, "SIMULATOR_RUNNER_HOME": str(self.home), "FAKE_SIM_STATE": str(self.state_path),
                    "SIMULATOR_RUNNER_POLL_SECONDS": "0.05", "ANDROID_AVD_HOME": str(self.tmp / "avd")}
        self.counter = 0

    def tearDown(self) -> None:
        for pid in self.state().get("emulator_pids", []):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    # fixtures
    def write_state(self, data: dict) -> None:
        self.state_path.write_text(json.dumps(data))

    def state(self) -> dict:
        return json.loads(self.state_path.read_text())

    def patch_state(self, **changes) -> None:
        data = self.state()
        data.update(changes)
        self.write_state(data)

    def write_config(self) -> None:
        path = self.project / ".development/simulator/config.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.config))

    def make_build(self, run_id: str, ios_min: str = "16.4") -> Path:
        run = self.project / ".development/runs" / run_id
        apk = run / "artifacts/android/apk/app.apk"
        make_apk(apk)
        app = run / "artifacts/ios/app/Example.app"
        make_app(app, min_os=ios_min)
        manifest, count = sr.directory_manifest(app)
        prov = {"consistent": True, "revision": "abc", "branch": "main", "dirty": False, "cleanRevisionBuild": True}
        build = {
            "schemaVersion": 1, "runId": run_id, "projectRoot": str(self.project.resolve()), "mode": "build",
            "startedAt": "2026-01-01T00:00:00Z", "finishedAt": "2026-01-01T00:01:00Z", "status": "passed",
            "source": {"gitAvailable": True, "revision": "abc", "dirty": False},
            "platforms": {
                "android": {"status": "passed", "applicationId": PKG, "provenance": prov,
                            "runtime": {"devServerRequired": False},
                            "artifacts": [{"id": "apk", "type": "android-apk", "status": "passed", "applicationId": PKG,
                                           "preservedPath": "artifacts/android/apk/app.apk",
                                           "evidence": {"sha256": sr.sha256_file(apk), "abis": ["arm64-v8a"],
                                                        "applicationIdChecks": [{"applicationId": PKG}]}}]},
                "ios": {"status": "passed", "applicationId": PKG, "provenance": prov,
                        "runtime": {"devServerRequired": False},
                        "artifacts": [{"id": "app", "type": "ios-simulator-app", "status": "passed", "applicationId": PKG,
                                       "preservedPath": "artifacts/ios/app/Example.app",
                                       "evidence": {"manifestSha256": manifest, "fileCount": count}}]}}}
        (run / "build-result.json").write_text(json.dumps(build))
        return run / "build-result.json"

    def edit_build(self, mutate) -> None:
        data = json.loads(self.build_path.read_text())
        mutate(data)
        self.build_path.write_text(json.dumps(data))

    # invocation
    def run_cli(self, *args: str, timeout: float = 60) -> tuple[int, dict]:
        proc = subprocess.run([sys.executable, str(RUNNER), *args], cwd=self.project, env=self.env,
                              capture_output=True, text=True, timeout=timeout)
        lines = [line for line in proc.stdout.strip().splitlines() if line.strip()]
        try:
            payload = json.loads(proc.stdout) if proc.stdout.strip().startswith("{\n") else json.loads(lines[-1])
        except (ValueError, IndexError):
            self.fail(f"no JSON output (exit {proc.returncode}): {proc.stdout}\n{proc.stderr}")
        return proc.returncode, payload

    def prepare(self, platform: str = "android", *extra: str) -> tuple[int, dict, dict]:
        self.counter += 1
        run_id = f"sim-{self.counter}"
        code, summary = self.run_cli("prepare", "--project", str(self.project), "--build-result", str(self.build_path),
                                     "--platform", platform, "--run-id", run_id, "--quiet", *extra)
        result_path = self.project / ".development/runs" / run_id / "simulator-result.json"
        result = json.loads(result_path.read_text()) if result_path.exists() else {}
        return code, summary, result

    def sessions(self) -> list[dict]:
        folder = self.home / "sessions"
        return [json.loads(p.read_text()) for p in sorted(folder.glob("ses-*.json"))] if folder.is_dir() else []

    def assert_no_destructive_or_untargeted_calls(self) -> None:
        state = self.state()
        self.assertFalse(state.get("physical_touched"), "a physical device was targeted")
        self.assertFalse(state.get("untargeted"), f"untargeted device command: {state.get('untargeted')}")
        for call in state.get("calls", []):
            words = [word.lower() for word in call[1:]]
            self.assertFalse(set(words) & set(DESTRUCTIVE), f"destructive call {call}")


class PrepareSuccess(Harness):
    def test_android_cold_boot_install_launch_ready(self):
        code, summary, result = self.prepare("android")
        self.assertEqual(code, 0, result)
        plat = result["platforms"]["android"]
        self.assertEqual(plat["status"], "passed")
        self.assertEqual(plat["device"]["initialBootState"], "shutdown")
        # port chosen dynamically: the first free console port pair on this host
        self.assertRegex(plat["device"]["serial"], r"^emulator-55\d\d$")
        self.assertIn(plat["device"]["serial"], self.state()["running"])
        self.assertEqual(plat["device"]["nonEmulatorDevicesIgnored"], 1)
        self.assertTrue(plat["readiness"]["ready"])
        self.assertTrue(plat["readiness"]["foreground"]["confirmed"])
        self.assertEqual(plat["install"]["installedArtifact"]["status"], "passed")
        self.assertEqual(plat["compatibility"]["state"], "unvalidated")
        self.assertEqual(plat["screenshots"][0]["path"], "screenshots/android-ready.png")
        self.assertTrue((self.project / ".development/runs/sim-1/logs/android.native.log").is_file())
        sessions = self.sessions()
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0]["state"], "ready")
        self.assertTrue(sessions[0]["startedBySession"])
        self.assertEqual(summary["sessions"]["android"], sessions[0]["sessionId"])
        events = [json.loads(line)["type"] for line in
                  (self.project / ".development/runs/sim-1/execution.jsonl").read_text().splitlines()]
        for expected in ("run_started", "artifact_verified", "reservation_created", "device_ready", "installed",
                         "platform_finished", "run_finished"):
            self.assertIn(expected, events)
        self.assert_no_destructive_or_untargeted_calls()

    def test_ios_boot_install_launch_ready_with_foreground_limitation(self):
        code, _, result = self.prepare("ios")
        self.assertEqual(code, 0, result)
        plat = result["platforms"]["ios"]
        self.assertEqual(plat["device"]["initialBootState"], "shutdown")
        self.assertEqual(plat["launch"]["launchPid"], 5555)
        self.assertIsNone(plat["readiness"]["foreground"]["confirmed"])
        self.assertTrue(any("foreground" in item for item in plat["limitations"]))
        self.assertEqual(self.state()["sim"]["state"], "Booted")
        self.assert_no_destructive_or_untargeted_calls()

    def test_release_and_repeat_reuses_booted_devices_and_preserves_data(self):
        code, _, first = self.prepare("all")
        self.assertEqual(code, 0, first)
        for session in self.sessions():
            code, out = self.run_cli("release", "--session", session["sessionId"])
            self.assertEqual((code, out["status"]), (0, "released"))
        serial = first["platforms"]["android"]["device"]["serial"]
        self.assertIn(serial, self.state()["running"], "release must not shut the emulator down")
        self.assertEqual(self.state()["sim"]["state"], "Booted")
        code, _, second = self.prepare("all")
        self.assertEqual(code, 0, second)
        for name in ("android", "ios"):
            plat = second["platforms"][name]
            self.assertEqual(plat["device"]["initialBootState"], "booted")
            self.assertIs(plat["install"]["dataPreservation"]["previouslyInstalled"], True)
            self.assertIs(plat["install"]["dataPreservation"]["preserved"], True, plat["install"])
        self.assertEqual(len(self.state()["emulator_pids"]), 1, "second run must not start another emulator")
        self.assertTrue(second["platforms"]["ios"]["install"]["dataPreservation"]["containerPathChanged"],
                        "fake mirrors CoreSimulator renaming the container on reinstall")
        self.assert_no_destructive_or_untargeted_calls()

    def test_ios_recreated_data_container_is_reported_not_preserved(self):
        self.assertEqual(self.prepare("ios")[0], 0)
        self.run_cli("release", "--session", self.sessions()[0]["sessionId"])
        self.patch_state(ios_reinstall_wipes=True)
        code, _, result = self.prepare("ios")
        self.assertEqual(code, 1)
        self.assertEqual(result["platforms"]["ios"]["failureCategory"], "data_preservation_failed")
        self.assertIs(result["platforms"]["ios"]["install"]["dataPreservation"]["preserved"], False)
        self.assertTrue(result["platforms"]["ios"]["limitations"])
        self.assertFalse(any(x["state"] == "ready" for x in self.sessions()))

    def test_legacy_invocation_without_subcommand(self):
        code, summary = self.run_cli("--project", str(self.project), "--build-result", str(self.build_path),
                                     "--platform", "ios", "--run-id", "legacy", "--quiet")
        self.assertEqual((code, summary["status"]), (0, "passed"))


class Ownership(Harness):
    def test_conflict_blocks_second_prepare_and_keeps_first_session(self):
        self.assertEqual(self.prepare("android")[0], 0)
        code, _, result = self.prepare("android")
        self.assertEqual(code, 2)
        self.assertEqual(result["platforms"]["android"]["failureCategory"], "ownership_conflict")
        sessions = self.sessions()
        self.assertEqual([s["state"] for s in sessions], ["ready"])
        self.assertEqual(len(self.state()["emulator_pids"]), 1)

    def test_check_mode_reports_conflict_without_side_effects(self):
        self.patch_state(sim={**self.state()["sim"], "state": "Shutdown"})
        code, _, result = self.prepare("all", "--check")
        self.assertEqual(code, 0, result)
        self.assertEqual(self.sessions(), [])
        verbs = {tuple(c[:2]) for c in self.state()["calls"]}
        self.assertFalse(any(v[0] == "emulator" and v[1] == "-avd" for v in verbs))
        self.assertFalse(any(c[:2] == ["xcrun", "simctl"] and c[2] in ("boot", "install", "launch")
                             for c in self.state()["calls"]))
        self.assertEqual(self.state()["sim"]["state"], "Shutdown")
        self.prepare("ios")
        code, _, result = self.prepare("ios", "--check")
        self.assertEqual((code, result["platforms"]["ios"]["failureCategory"]), (2, "ownership_conflict"))

    def test_status_distinguishes_present_from_historical_readiness(self):
        self.prepare("android")
        sid = self.sessions()[0]["sessionId"]
        code, report = self.run_cli("status", "--session", sid)
        self.assertEqual(code, 0, report)
        self.assertTrue(report["present"]["ready"])
        self.patch_state(app_running=False)
        code, report = self.run_cli("status", "--session", sid)
        self.assertEqual(code, 1)
        self.assertFalse(report["present"]["ready"])
        self.assertIsNotNone(report["historical"]["readyAt"])
        self.assertEqual(self.sessions()[0]["state"], "ready", "status must not change ownership state")

    def test_release_shutdown_only_for_device_started_by_session(self):
        self.patch_state(sim={**self.state()["sim"], "state": "Booted"})
        self.prepare("ios")
        sid = self.sessions()[0]["sessionId"]
        code, out = self.run_cli("release", "--session", sid, "--shutdown")
        self.assertEqual((code, out["status"]), (2, "refused"))
        self.assertEqual(self.state()["sim"]["state"], "Booted")
        self.assertEqual(self.sessions()[0]["state"], "ready")
        self.prepare("android")
        sid = [s for s in self.sessions() if s["platform"] == "android"][0]["sessionId"]
        code, out = self.run_cli("release", "--session", sid, "--shutdown")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["shutdown"]["deviceGone"])
        self.assertEqual(self.state()["running"], {})

    def test_list_and_unknown_session(self):
        self.prepare("ios")
        code, out = self.run_cli("list")
        self.assertEqual((code, len(out["sessions"])), (0, 1))
        code, out = self.run_cli("release", "--session", "ses-" + "0" * 32)
        self.assertEqual((code, out["status"]), (2, "refused"))
        code, out = self.run_cli("release", "--session", "../../etc/passwd")
        self.assertEqual(code, 2)

    def test_recover_requires_confirmation_and_free_operation_lock(self):
        self.patch_state(boot_never=True)
        self.config["platforms"]["android"]["profiles"]["default"]["timeouts"]["bootSeconds"] = 1
        self.write_config()
        code, _, result = self.prepare("android")
        self.assertEqual(code, 1)
        self.assertEqual(result["platforms"]["android"]["failureCategory"], "boot_timeout")
        session = self.sessions()[0]
        self.assertEqual(session["state"], "recovery_required")
        self.assertEqual(result["platforms"]["android"]["session"]["state"], "recovery_required")
        # a new prepare is blocked by the retained reservation
        self.patch_state(boot_never=False)
        self.assertEqual(self.prepare("android")[2]["platforms"]["android"]["failureCategory"], "ownership_conflict")
        # release does not apply; recover needs --confirm
        self.assertEqual(self.run_cli("release", "--session", session["sessionId"])[0], 2)
        code, out = self.run_cli("recover", "--session", session["sessionId"])
        self.assertEqual((code, out["status"]), (2, "refused"))
        self.assertIn("inspection", out)
        # an in-flight operation lock blocks recovery even with --confirm
        registry = sr.Registry(self.home)
        with open(registry.op_lock_path(session["deviceKey"]), "a+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            code, out = self.run_cli("recover", "--session", session["sessionId"], "--confirm")
            self.assertEqual((code, out["status"]), (2, "refused"))
        code, out = self.run_cli("recover", "--session", session["sessionId"], "--confirm", "--shutdown")
        self.assertEqual((code, out["status"]), (0, "recovered"), out)
        self.assertEqual(self.sessions()[0]["state"], "recovered")
        events = [json.loads(l)["type"] for l in (self.home / "lifecycle.jsonl").read_text().splitlines()]
        self.assertIn("recovery_required", events)
        self.assertIn("session_recovered", events)


class ArtifactContract(Harness):
    def test_missing_build_result(self):
        code, _ = self.run_cli("prepare", "--project", str(self.project), "--build-result", "nope/build-result.json",
                               "--platform", "all", "--run-id", "missing", "--quiet")
        self.assertEqual(code, 2)
        result = json.loads((self.project / ".development/runs/missing/simulator-result.json").read_text())
        self.assertEqual(result["platforms"]["android"]["failureCategory"], "invalid_input")

    def test_tampered_artifacts_rejected_independently(self):
        apk = self.build_path.parent / "artifacts/android/apk/app.apk"
        with zipfile.ZipFile(apk, "a") as z:
            z.writestr("extra.txt", "tamper")
        code, _, result = self.prepare("all")
        self.assertEqual(code, 1, "partial: android rejected, ios still prepared")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["platforms"]["android"]["failureCategory"], "artifact_invalid")
        self.assertEqual(result["platforms"]["ios"]["status"], "passed")
        for session in self.sessions():
            self.run_cli("release", "--session", session["sessionId"])
        (self.build_path.parent / "artifacts/ios/app/Example.app/main.jsbundle").write_text("changed")
        code, _, result = self.prepare("ios", "--check")
        self.assertEqual(result["platforms"]["ios"]["failureCategory"], "artifact_invalid")

    def test_path_escape_failed_platform_ambiguity_and_provenance(self):
        def escape(d):
            d["platforms"]["android"]["artifacts"][0]["preservedPath"] = "../../../outside.apk"
            d["platforms"]["ios"]["status"] = "failed"
        self.edit_build(escape)
        code, _, result = self.prepare("all", "--check")
        self.assertEqual(code, 2)
        self.assertEqual(result["platforms"]["android"]["failureCategory"], "artifact_invalid")
        self.assertEqual(result["platforms"]["ios"]["failureCategory"], "artifact_missing")
        self.build_path = self.make_build("build-2")

        def duplicate(d):
            d["platforms"]["android"]["artifacts"].append(dict(d["platforms"]["android"]["artifacts"][0], id="apk2"))
            d["platforms"]["ios"]["provenance"]["consistent"] = False
        self.edit_build(duplicate)
        code, _, result = self.prepare("all", "--check")
        self.assertEqual(result["platforms"]["android"]["failureCategory"], "artifact_ambiguous")
        self.assertEqual(result["platforms"]["ios"]["failureCategory"], "provenance_inconsistent")
        code, _, result = self.prepare("android", "--check", "--artifact", "apk2")
        self.assertEqual((code, result["platforms"]["android"]["status"]), (0, "passed"))

    def test_incomplete_or_check_mode_build_result_rejected(self):
        self.edit_build(lambda d: d.update(mode="check"))
        code, _, result = self.prepare("android", "--check")
        self.assertEqual(code, 2)
        self.assertIn("mode", result["input"]["error"])


class DeviceFailures(Harness):
    def test_incompatible_android_abi_releases_reservation(self):
        self.patch_state(abilist="x86_64")
        code, _, result = self.prepare("android")
        self.assertEqual(code, 2)
        self.assertEqual(result["platforms"]["android"]["failureCategory"], "device_incompatible")
        self.assertEqual(self.sessions()[0]["state"], "released")
        self.assertNotIn("install", " ".join(" ".join(c) for c in self.state()["calls"]))

    def test_ios_runtime_too_old_blocks_before_boot(self):
        self.build_path = self.make_build("build-new-min", ios_min="27.0")
        code, _, result = self.prepare("ios")
        self.assertEqual(code, 2)
        self.assertEqual(result["platforms"]["ios"]["failureCategory"], "device_incompatible")
        self.assertEqual(self.state()["sim"]["state"], "Shutdown")
        self.assertEqual(self.sessions(), [])

    def test_missing_tool_and_missing_device(self):
        self.config["platforms"]["android"]["tools"]["adb"] = str(self.tmp / "no-adb")
        self.write_config()
        code, _, result = self.prepare("android", "--check")
        self.assertEqual((code, result["platforms"]["android"]["failureCategory"]), (2, "missing_prerequisite"))
        self.config["platforms"]["android"]["tools"]["adb"] = str(self.bin / "adb")
        self.write_config()
        self.patch_state(avds=["other_avd"], sim_missing=True)
        code, _, result = self.prepare("all", "--check")
        self.assertEqual(code, 3)
        self.assertEqual(result["platforms"]["android"]["failureCategory"], "device_missing")
        self.assertEqual(result["platforms"]["ios"]["failureCategory"], "device_missing")
        code, _, result = self.prepare("android", "--check", "--avd", "absent_avd")
        self.assertEqual((code, result["platforms"]["android"]["status"]), (2, "blocked"))

    def test_ambiguous_running_emulators(self):
        self.patch_state(running={"emulator-5554": {"avd": "test_avd", "state": "device"},
                                  "emulator-5556": {"avd": "test_avd", "state": "device"}})
        code, _, result = self.prepare("android", "--check")
        self.assertEqual((code, result["platforms"]["android"]["failureCategory"]), (2, "device_ambiguous"))

    def test_launch_failures_release_reservation_without_reset(self):
        self.patch_state(launch_fail=True, ios_launch_fail=True)
        code, _, result = self.prepare("all")
        self.assertEqual(code, 1)
        for name in ("android", "ios"):
            self.assertEqual(result["platforms"][name]["failureCategory"], "launch_failed", result["platforms"][name])
        self.assertEqual({s["state"] for s in self.sessions()}, {"released"})
        self.assert_no_destructive_or_untargeted_calls()

    def test_app_crash_after_launch_fails_readiness(self):
        self.patch_state(app_crashes=True)
        code, _, result = self.prepare("android")
        self.assertEqual((code, result["platforms"]["android"]["failureCategory"]), (1, "readiness_failed"))

    def test_install_failure_does_not_uninstall(self):
        self.patch_state(install_fail=True)
        code, _, result = self.prepare("android")
        self.assertEqual((code, result["platforms"]["android"]["failureCategory"]), (1, "install_failed"))
        self.assertEqual(self.sessions()[0]["state"], "released")
        self.assert_no_destructive_or_untargeted_calls()

    def test_signature_conflict_is_blocked_with_evidence_and_no_uninstall(self):
        self.patch_state(installed={PKG: {"first": "2026-11-09 16:29:11", "last": "2026-11-09 16:29:11",
                                          "path": "/data/app/x/base.apk", "sha": "f" * 64}}, install_fail="signature")
        code, _, result = self.prepare("android")
        plat = result["platforms"]["android"]
        self.assertEqual((code, plat["status"], plat["failureCategory"]), (2, "blocked", "install_signature_conflict"))
        self.assertIn("never does that", plat["message"])
        self.assertEqual(plat["evidence"]["packageBeforeInstall"]["firstInstallTime"], "2026-11-09 16:29:11")
        self.assertEqual(self.sessions()[0]["state"], "released")
        self.assertIn(PKG, self.state()["installed"])
        self.assert_no_destructive_or_untargeted_calls()

    def test_installed_hash_mismatch_fails(self):
        self.patch_state(installed_sha_override="0" * 64)
        code, _, result = self.prepare("android")
        self.assertEqual((code, result["platforms"]["android"]["failureCategory"]), (1, "install_failed"))

    def test_emulator_exit_is_boot_failed_and_safe(self):
        self.patch_state(emulator_exit=True)
        code, _, result = self.prepare("android")
        self.assertEqual((code, result["platforms"]["android"]["failureCategory"]), (1, "boot_failed"))
        self.assertEqual(self.sessions()[0]["state"], "released")

    def test_launch_timeout_is_bounded_and_needs_recovery(self):
        self.patch_state(launch_hang=True)
        self.config["platforms"]["android"]["profiles"]["default"]["timeouts"]["launchSeconds"] = 1
        self.write_config()
        start = time.monotonic()
        code, _, result = self.prepare("android")
        self.assertLess(time.monotonic() - start, 30)
        self.assertEqual((code, result["platforms"]["android"]["failureCategory"]), (1, "command_timeout"))
        self.assertEqual(self.sessions()[0]["state"], "recovery_required")

    def test_sigint_during_boot_wait(self):
        self.patch_state(ios_boot_hang=True)
        self.config["platforms"]["ios"]["profiles"]["default"]["timeouts"]["bootSeconds"] = 60
        self.write_config()
        proc = subprocess.Popen([sys.executable, str(RUNNER), "prepare", "--project", str(self.project),
                                 "--build-result", str(self.build_path), "--platform", "ios", "--run-id", "sigint",
                                 "--quiet"], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        events = self.project / ".development/runs/sigint/execution.jsonl"
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if events.exists() and "reservation_created" in events.read_text():
                break
            time.sleep(0.05)
        time.sleep(0.5)
        proc.send_signal(signal.SIGINT)
        out, _ = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 130, out)
        result = json.loads((self.project / ".development/runs/sigint/simulator-result.json").read_text())
        self.assertEqual(result["platforms"]["ios"]["status"], "interrupted")
        self.assertEqual(self.sessions()[0]["state"], "recovery_required")

    def test_dev_server_requirement_without_service_blocks(self):
        self.edit_build(lambda d: d["platforms"]["ios"]["runtime"].update(devServerRequired=True))
        code, _, result = self.prepare("ios", "--check")
        self.assertEqual((code, result["platforms"]["ios"]["failureCategory"]), (2, "runtime_service_unavailable"))


class ConfigAndCompatibility(Harness):
    def test_missing_and_invalid_config(self):
        (self.project / ".development/simulator/config.json").unlink()
        code, _, result = self.prepare("android", "--check")
        self.assertEqual((code, result["platforms"]["android"]["failureCategory"]), (3, "configuration_missing"))
        self.config["platforms"]["android"]["profiles"]["default"]["emulatorArgs"] = ["-wipe-data"]
        self.config["platforms"]["ios"]["profiles"]["default"]["device"] = {"name": "iPhone"}
        self.config["platforms"]["ios"]["profiles"]["default"]["timeouts"]["bootSeconds"] = float("inf")
        self.write_config()
        code, _, result = self.prepare("all", "--check")
        self.assertEqual(code, 2)
        errors = "\n".join(result["configuration"]["errors"])
        self.assertIn("-wipe-data", errors)
        self.assertIn("udid", errors)
        self.assertIn("bootSeconds", errors)

    def test_run_id_rules(self):
        code, out = self.run_cli("prepare", "--build-result", str(self.build_path), "--platform", "ios",
                                 "--run-id", "../x", "--project", str(self.project))
        self.assertEqual((code, out["failureCategory"]), (2, "invalid_input"))
        self.prepare("ios", "--check")
        code, out = self.run_cli("prepare", "--build-result", str(self.build_path), "--platform", "ios",
                                 "--run-id", "sim-1", "--project", str(self.project))
        self.assertEqual(code, 2)

    def test_validation_baseline_then_toolchain_change_requires_rediscovery(self):
        code, _, result = self.prepare("ios", "--update-validation")
        self.assertEqual(code, 0, result)
        self.assertEqual(result["validationUpdates"][0]["status"], "written")
        saved = json.loads((self.project / ".development/simulator/config.json").read_text())
        self.assertIn("default", saved["validation"]["ios"])
        session = self.sessions()[0]["sessionId"]
        self.run_cli("release", "--session", session)
        code, _, result = self.prepare("ios")
        self.assertEqual((code, result["platforms"]["ios"]["compatibility"]["state"]), (0, "unchanged"))
        self.run_cli("release", "--session", self.sessions()[-1]["sessionId"] if self.sessions()[-1]["state"] == "ready"
                     else [s for s in self.sessions() if s["state"] == "ready"][0]["sessionId"])
        self.patch_state(xcode_version="27.0")
        code, _, result = self.prepare("ios")
        self.assertEqual(code, 3)
        self.assertEqual(result["platforms"]["ios"]["compatibility"]["changed"], ["toolchain"])
        self.assertEqual([s["state"] for s in self.sessions()].count("ready"), 0)

    def test_scheduling_decisions(self):
        self.assertEqual(sr.decide_schedule(["a"], {"concurrentPlatforms": True})["mode"], "sequential")
        self.assertEqual(sr.decide_schedule(["a", "b"], {})["mode"], "sequential")
        roomy = {"concurrentPlatforms": True, "minIdleCpusPerPlatform": 0.0001, "minAvailableMemoryMBPerPlatform": 1}
        decision = sr.decide_schedule(["a", "b"], roomy)
        self.assertIn(decision["mode"], ("parallel", "sequential"))
        if decision["mode"] == "sequential":
            self.assertIn("probe", decision["reason"])
        greedy = {"concurrentPlatforms": True, "minIdleCpusPerPlatform": 10_000}
        self.assertEqual(sr.decide_schedule(["a", "b"], greedy)["mode"], "sequential")

    def test_parallel_preparation_keeps_independent_results(self):
        self.config["execution"] = {"concurrentPlatforms": True, "concurrencyReason": "test",
                                    "minIdleCpusPerPlatform": 0.0001, "minAvailableMemoryMBPerPlatform": 1}
        self.write_config()
        self.patch_state(ios_launch_fail=True)
        code, _, result = self.prepare("all")
        self.assertEqual(code, 1)
        self.assertEqual(result["platforms"]["android"]["status"], "passed")
        self.assertEqual(result["platforms"]["ios"]["failureCategory"], "launch_failed")



class ReviewRegressions(Harness):
    def test_compatible_tool_updates_and_major_change(self):
        self.assertEqual(self.prepare("ios", "--update-validation")[0], 0)
        self.run_cli("release", "--session", self.sessions()[0]["sessionId"])
        self.patch_state(xcode_version="26.5", runtime_build="23F2")
        code, _, result = self.prepare("ios", "--check")
        self.assertEqual(code, 0, result)
        self.assertEqual(result["platforms"]["ios"]["compatibility"]["state"], "changed_compatible")
        self.assertIn("26.5", result["platforms"]["ios"]["tools"]["identities"]["xcode"])
        self.patch_state(xcode_version="27.0")
        self.assertEqual(self.prepare("ios", "--check")[0], 3)
        # The documented rediscovery workflow deletes only the affected baseline.
        self.config = json.loads((self.project / sr.CONFIG_RELATIVE).read_text())
        del self.config["validation"]["ios"]["default"]
        self.write_config()
        self.assertEqual(self.prepare("ios", "--check")[0], 0)
        self.assertEqual(self.prepare("ios", "--update-validation")[0], 0)

    def test_adb_minor_update_compatible(self):
        old = {"procedure": "p", "toolchain": {"adb": "Android Debug Bridge version 1.0.41\nVersion 37.0.1"},
               "device": {"avd": "test"}}
        baseline = {"components": old, "fingerprint": sr.sha256_text(sr.canonical(old))}
        new = {**old, "toolchain": {"adb": "Android Debug Bridge version 1.0.41\nVersion 37.1.2"}}
        self.assertEqual(sr.evaluate_compatibility(baseline, new, False)["state"], "changed_compatible")
        new["toolchain"]["adb"] = "Android Debug Bridge version 1.0.41\nVersion 38.0.0"
        self.assertEqual(sr.evaluate_compatibility(baseline, new, False)["state"], "rediscovery_required")

    def test_status_and_recover_report_native_failure(self):
        self.assertEqual(self.prepare("ios")[0], 0)
        sid = self.sessions()[0]["sessionId"]
        self.patch_state(sim_query_fail=True)
        code, out = self.run_cli("status", "--session", sid)
        self.assertEqual(code, 1)
        self.assertEqual(out["present"]["failureCategory"], "device_query_failed")
        code, out = self.run_cli("recover", "--session", sid)
        self.assertEqual(code, 2)
        self.assertEqual(out["inspection"]["present"]["failureCategory"], "device_query_failed")
        self.assertEqual(self.sessions()[0]["state"], "ready")
        self.assertEqual(self.run_cli("recover", "--session", sid, "--confirm")[0], 0)

    def test_recover_inspection_reports_held_operation_lock(self):
        self.assertEqual(self.prepare("ios")[0], 0)
        session = self.sessions()[0]
        registry = sr.Registry(self.home)
        lock = registry.try_op_lock(session["deviceKey"], {"sessionId": session["sessionId"], "operation": "test"})
        try:
            code, out = self.run_cli("recover", "--session", session["sessionId"])
            self.assertEqual(code, 2)
            self.assertEqual(out["inspection"]["operationInProgress"]["operation"], "test")
            self.assertFalse(out["inspection"]["present"]["ready"])
        finally:
            lock.close()

    def test_shutdown_refusal_preserves_original_reservation(self):
        self.assertEqual(self.prepare("android")[0], 0)
        session = self.sessions()[0]
        sid, serial = session["sessionId"], session["serial"]
        state = self.state()
        state["running"][serial]["avd"] = "different_avd"
        self.write_state(state)
        code, out = self.run_cli("release", "--session", sid, "--shutdown")
        self.assertEqual((code, out["status"]), (2, "refused"))
        current = self.sessions()[0]
        self.assertEqual(current["state"], "ready")
        self.assertEqual(current.get("failure"), session.get("failure"))
        self.assertIn(serial, self.state()["running"])
        self.assertFalse(any(call[-2:] == ["emu", "kill"] for call in self.state().get("calls", [])))
        self.assertEqual(self.run_cli("release", "--session", sid)[0], 0)

    def test_shutdown_refusal_preserves_existing_recovery_state(self):
        self.assertEqual(self.prepare("android")[0], 0)
        session = self.sessions()[0]
        registry = sr.Registry(self.home)
        failure = {"category": "original_failure", "message": "original evidence"}
        with registry.locked():
            session.update(state="recovery_required", failure=failure)
            registry.save(session)
        state = self.state()
        state["running"][session["serial"]]["avd"] = "different_avd"
        self.write_state(state)
        code, out = self.run_cli("recover", "--session", session["sessionId"], "--confirm", "--shutdown")
        self.assertEqual((code, out["status"]), (2, "refused"))
        self.assertEqual(self.sessions()[0]["state"], "recovery_required")
        self.assertEqual(self.sessions()[0]["failure"], failure)
        self.assertFalse(any(call[-2:] == ["emu", "kill"] for call in self.state().get("calls", [])))

    def test_shutdown_query_failure_keeps_recovery_reservation(self):
        self.assertEqual(self.prepare("android")[0], 0)
        sid = self.sessions()[0]["sessionId"]
        self.patch_state(devices_fail_after_kill=True)
        code, out = self.run_cli("release", "--session", sid, "--shutdown")
        self.assertEqual(code, 1)
        self.assertEqual(out["failureCategory"], "device_query_failed")
        self.assertEqual(self.sessions()[0]["state"], "recovery_required")
        self.assertEqual(self.sessions()[0]["failure"]["category"], "device_query_failed")
        self.assertEqual(self.state()["running"], {})

    def test_unavailable_service_prevents_boot_in_check_and_prepare(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]  # bound but not listening
            self.edit_build(lambda d: d["platforms"]["ios"]["runtime"].update(devServerRequired=True))
            profile = self.config["platforms"]["ios"]["profiles"]["default"]
            profile["runtime"] = {"service": {"id": "test", "readinessUrl": f"http://127.0.0.1:{port}/status",
                                               "timeoutSeconds": 1}}
            self.write_config()
            for flags in (("--check",), ()):
                code, _, result = self.prepare("ios", *flags)
                self.assertEqual(code, 2, result)
                plat = result["platforms"]["ios"]
                self.assertEqual(plat["failureCategory"], "runtime_service_unavailable")
                self.assertFalse(plat["runtimeServices"][0]["ready"])
                self.assertEqual(self.state()["sim"]["state"], "Shutdown")
                self.assertEqual(self.sessions(), [])

    def test_version_downgrade_reported_without_destructive_retry(self):
        self.patch_state(install_fail="downgrade")
        code, _, result = self.prepare("android")
        self.assertEqual(code, 2)
        self.assertEqual(result["platforms"]["android"]["failureCategory"], "install_version_downgrade")
        self.assert_no_destructive_or_untargeted_calls()

    def test_port_selection_skips_unpublished_reservation(self):
        registry = sr.Registry(self.home)
        adapter = sr.AndroidAdapter("android", {}, {"device": {"avd": "test_avd"}},
                                    sr.Native("android", None, None), None)
        adapter.list_serials = lambda: []
        with mock.patch.dict(os.environ, {"SIMULATOR_RUNNER_HOME": str(self.home)}):
            with registry.locked():
                first = adapter.choose_port()
                registry.save({"sessionId": "ses-" + "1" * 32, "state": "preparing",
                               "serial": f"emulator-{first}", "deviceKey": "other-avd"})
                self.assertNotEqual(adapter.choose_port(), first)

    def test_preparation_settlement_busy_keeps_recovery_record(self):
        registry = sr.Registry(self.home)
        run_dir = self.project / ".development/runs/settlement-test"
        run_dir.mkdir()
        ctx = sr.RunContext(self.project, "settlement-test", run_dir, True)
        ctx.logs_dir.mkdir()
        pcfg = self.config["platforms"]["ios"]
        profile = pcfg["profiles"]["default"]
        artifact = sr.select_artifact(json.loads(self.build_path.read_text()), self.build_path,
                                      "ios", "ios-simulator-app", None)
        adapter = sr.IOSAdapter("ios", pcfg, profile, sr.Native("ios", None, ctx.interrupted), ctx)
        plan = {"platform": "ios", "result": {"status": "running"}, "artifact": artifact,
                "adapter": adapter, "profile": profile, "profileName": "default", "baseline": None,
                "procedureHash": sr.procedure_hash("ios", pcfg, "default", profile)}
        original_locked = registry.locked
        fail_settlement = False

        @contextlib.contextmanager
        def locked(*args, **kwargs):
            if fail_settlement:
                raise sr.RegistryBusy("injected settlement lock timeout")
            with original_locked(*args, **kwargs) as value:
                yield value

        def fail_boot(*args):
            nonlocal fail_settlement
            fail_settlement = True
            raise sr.PlatformFailure("failed", "boot_failed", "injected boot failure")

        with mock.patch.dict(os.environ, self.env), mock.patch.object(registry, "locked", locked), \
                mock.patch.object(adapter, "boot", side_effect=fail_boot):
            result = sr.prepare_platform(ctx, plan, registry, argparse.Namespace(check=False))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["session"]["state"], "recovery_required")
        self.assertEqual(self.sessions()[0]["state"], "recovery_required")
        self.assertIn("settlementError", self.sessions()[0]["failure"])
        self.assertIsNone(registry.op_lock_holder(self.sessions()[0]["deviceKey"]))

    def test_validation_update_busy_does_not_overwrite(self):
        path = self.project / sr.CONFIG_RELATIVE
        raw = path.read_bytes()
        ctx = mock.Mock()
        plan = {"result": {"status": "passed", "compatibility": {"fingerprint": "f"}},
                "adapter": mock.Mock(override=None), "components": {"procedure": "p"},
                "platform": "android", "profileName": "default"}
        result = {"validationUpdates": []}
        with mock.patch.object(sr.Registry, "locked", side_effect=sr.RegistryBusy("busy")):
            sr.update_validation(ctx, path, raw, [plan], result)
        self.assertEqual(result["validationUpdates"][0]["status"], "skipped")
        self.assertEqual(path.read_bytes(), raw)


if __name__ == "__main__":
    unittest.main()
