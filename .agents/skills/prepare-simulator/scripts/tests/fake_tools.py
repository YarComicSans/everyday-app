"""Stateful stand-ins for adb, emulator and xcrun used by test_simulator_runner.py.

Invoked as `python3 fake_tools.py <adb|emulator|xcrun> args...` through small wrapper scripts. All
state, including every received argv, lives in the JSON file named by FAKE_SIM_STATE.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import signal
import sys
import time
from pathlib import Path

STATE = Path(os.environ["FAKE_SIM_STATE"])
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


@contextlib.contextmanager
def state():
    with open(STATE.with_suffix(".lock"), "a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        data = json.loads(STATE.read_text())
        yield data
        tmp = STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        os.replace(tmp, STATE)


def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S") + f".{time.time_ns() % 1000000:06d}"


def adb(args: list[str]) -> int:
    with state() as s:
        if args == ["version"]:
            print("Android Debug Bridge version 1.0.41\nVersion " + s.get("adb_version", "37.0.1"))
            return 0
        if args == ["start-server"]:
            return 0
        if args == ["devices"]:
            if s.get("devices_fail_after_kill") and not s["running"]:
                print("adb server unavailable", file=sys.stderr)
                return 1
            print("List of devices attached")
            for serial, dev in s["running"].items():
                print(f"{serial}\t{dev['state']}")
            for serial in s.get("physical", []):
                print(f"{serial}\tdevice")
            return 0
        if args[:1] != ["-s"]:
            print("fake adb: untargeted device command", file=sys.stderr)
            s.setdefault("untargeted", []).append(args)
            return 1
        serial, rest = args[1], args[2:]
        if serial in s.get("physical", []):
            s.setdefault("physical_touched", []).append(rest)
            return 0
        dev = s["running"].get(serial)
        if dev is None:
            print(f"error: device '{serial}' not found", file=sys.stderr)
            return 1
        if rest == ["get-state"]:
            print(dev["state"])
            return 0
        if rest == ["emu", "avd", "name"]:
            print(dev["avd"] + "\r\nOK")
            return 0
        if rest == ["emu", "kill"]:
            pid = dev.get("pid")
            del s["running"][serial]
            if pid:
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGTERM)
            print("OK: killing emulator, bye bye")
            return 0
        if dev["state"] != "device":
            print("error: device offline", file=sys.stderr)
            return 1
        pkg = s["package"]
        installed = s["installed"].get(pkg)
        if rest[:2] == ["shell", "getprop"]:
            props = {"sys.boot_completed": "1", "ro.build.version.sdk": s.get("sdk", "36"),
                     "ro.build.version.release": "16", "ro.product.cpu.abilist": s.get("abilist", "arm64-v8a"),
                     "ro.kernel.qemu": "1", "ro.boot.qemu": "1", "ro.product.model": "sdk_gphone64_arm64"}
            print(props.get(rest[2], ""))
            return 0
        if rest == ["shell", "pm", "path", "android"]:
            print("package:/system/framework/framework-res.apk")
            return 0
        if rest[:3] == ["shell", "pm", "path"]:
            if installed:
                print("package:" + installed["path"])
                return 0
            return 1
        if rest[:3] == ["shell", "dumpsys", "package"]:
            if installed:
                print(f"    versionCode=1 minSdk=24 targetSdk=36\n    versionName=1.0\n"
                      f"    firstInstallTime={installed['first']}\n    lastUpdateTime={installed['last']}")
            return 0
        if rest[:2] == ["install", "-r"]:
            if s.get("install_fail") == "signature":
                print("Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE: Existing package signatures do not match]")
                return 1
            if s.get("install_fail") == "downgrade":
                print("Failure [INSTALL_FAILED_VERSION_DOWNGRADE]")
                return 1
            if s.get("install_fail"):
                print("Failure [INSTALL_FAILED_INSUFFICIENT_STORAGE]")
                return 1
            digest = hashlib.sha256(Path(rest[2]).read_bytes()).hexdigest()
            stamp = now()
            first = installed["first"] if installed else stamp
            s["installed"][pkg] = {"first": first, "last": stamp, "path": f"/data/app/~~x/{pkg}-1/base.apk",
                                   "sha": s.get("installed_sha_override") or digest}
            s["app_running"] = False
            print("Performing Streamed Install\nSuccess")
            return 0
        if rest[:2] == ["shell", "sha256sum"]:
            print(f"{installed['sha']}  {rest[2]}")
            return 0
        if rest[:4] == ["shell", "cmd", "package", "resolve-activity"]:
            print(f"priority=0 preferredOrder=0 match=0x108000\n{pkg}/.MainActivity")
            return 0
        if rest[:3] == ["shell", "am", "start"]:
            if s.get("launch_fail"):
                print("Error: Activity class {x} does not exist.")
                return 0
            hang = bool(s.get("launch_hang"))
            if not hang:
                s["app_running"] = not s.get("app_crashes")
                print(f"Stopping: {pkg}\nStarting: Intent\nStatus: ok\nLaunchState: COLD\nActivity: {rest[-1]}\n"
                      "TotalTime: 100\nComplete")
                return 0
        elif rest[:2] == ["shell", "pidof"]:
            if s.get("app_running"):
                print("4321")
                return 0
            return 1
        elif rest == ["shell", "dumpsys", "activity", "activities"]:
            if s.get("app_running"):
                print(f"  topResumedActivity=ActivityRecord{{1a2b u0 {pkg}/.MainActivity t7}}")
            return 0
        elif rest == ["exec-out", "screencap", "-p"]:
            sys.stdout.buffer.write(PNG)
            return 0
        else:
            s.setdefault("unexpected", []).append(args)
            return 1
    time.sleep(600)  # only reached for launch_hang
    return 0


def emulator(args: list[str]) -> int:
    with state() as s:
        if args == ["-version"]:
            print("Android emulator version " + s.get("emulator_version", "36.0.0.0") + " (fake)")
            return 0
        if args == ["-list-avds"]:
            print("\n".join(s["avds"]))
            return 0
        if args[:1] == ["-avd"]:
            if s.get("emulator_exit"):
                print("FATAL | fake emulator refuses to start")
                return 1
            port = args[args.index("-port") + 1]
            s["running"][f"emulator-{port}"] = {"avd": args[1], "state": "offline" if s.get("boot_never") else "device",
                                                "pid": os.getpid()}
            s.setdefault("emulator_pids", []).append(os.getpid())
            s.setdefault("emulator_args", []).append(args)
        else:
            return 2
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    time.sleep(600)
    return 0


def xcrun(args: list[str]) -> int:
    hang = False
    with state() as s:
        dev = s["sim"]
        if args == ["xcodebuild", "-version"]:
            print("Xcode " + s.get("xcode_version", "26.4") + "\nBuild version 17E192")
            return 0
        if args[0] != "simctl":
            return 2
        rest = args[1:]
        if rest == ["list", "devices", "--json"]:
            if s.get("sim_query_fail"):
                print("simctl unavailable", file=sys.stderr)
                return 1
            entries = {} if s.get("sim_missing") else {dev["runtime"]: [{
                "udid": dev["udid"], "name": "Test Phone", "state": dev["state"], "isAvailable": True,
                "deviceTypeIdentifier": "com.apple.CoreSimulator.SimDeviceType.Test",
                "dataPath": f"{dev['set']}/{dev['udid']}/data"}]}
            print(json.dumps({"devices": entries}))
            return 0
        if rest == ["list", "runtimes", "--json"]:
            print(json.dumps({"runtimes": [{"identifier": dev["runtime"], "version": dev["version"],
                                            "buildversion": s.get("runtime_build", "23E1"), "isAvailable": True,
                                            "supportedArchitectures": ["arm64", "x86_64"]}]}))
            return 0
        udid_args = [a for a in rest if a.upper() == dev["udid"]]
        if not udid_args and rest[0] not in ("list",):
            s.setdefault("untargeted", []).append(args)
            print("Invalid device", file=sys.stderr)
            return 1
        verb = rest[0]
        if verb == "boot":
            if dev["state"] == "Booted":
                print("Unable to boot device in current state: Booted", file=sys.stderr)
                return 149
            dev["state"] = "Booted"
            return 0
        if verb == "bootstatus":
            hang = bool(s.get("ios_boot_hang"))
            if not hang:
                return 0
        elif verb == "install":
            if s.get("ios_install_fail"):
                print("An error was encountered processing the command", file=sys.stderr)
                return 1
            dev["app"] = rest[2]
            # Like CoreSimulator: a reinstall renames (moves) the existing data container directory.
            # ios_reinstall_wipes simulates a data reset by creating a fresh directory instead.
            fresh = STATE.parent / f"sim-data-{time.time_ns()}"
            if dev.get("data") and Path(dev["data"]).exists() and not s.get("ios_reinstall_wipes"):
                os.rename(dev["data"], fresh)
            else:
                fresh.mkdir()
            dev["data"] = str(fresh)
            dev["running"] = False
            return 0
        elif verb == "get_app_container":
            if not dev.get("app"):
                print("No such file or directory", file=sys.stderr)
                return 2
            print(dev["app"] if rest[3] == "app" else dev["data"])
            return 0
        elif verb == "launch":
            if s.get("ios_launch_fail"):
                print("An error was encountered processing the command (code=4)", file=sys.stderr)
                return 4
            dev["running"] = not s.get("app_crashes")
            print(f"{rest[-1]}: 5555")
            return 0
        elif verb == "spawn":
            print("PID\tStatus\tLabel")
            if dev.get("running"):
                print(f"5555\t0\tUIKitApplication:{s['package']}[ab12][rb-legacy]")
            return 0
        elif verb == "io":
            Path(rest[-1]).write_bytes(PNG)
            return 0
        elif verb == "shutdown":
            dev["state"] = "Shutdown"
            return 0
        else:
            s.setdefault("unexpected", []).append(args)
            return 1
    if hang:
        time.sleep(600)
    return 0


if __name__ == "__main__":
    tool = sys.argv[1]
    with state() as recorded:
        recorded.setdefault("calls", []).append([tool, *sys.argv[2:]])
    sys.exit({"adb": adb, "emulator": emulator, "xcrun": xcrun}[tool](sys.argv[2:]))
