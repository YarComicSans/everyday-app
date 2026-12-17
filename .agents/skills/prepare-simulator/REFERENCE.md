# simulator-runner reference (v1)

Specification: `docs/specs/prepare-simulator.md`. Implementation: `scripts/simulator_runner.py` (Python 3.10+ stdlib, macOS/Linux, local POSIX filesystem). Tests: `python3 -m unittest discover -s scripts/tests`. They use stateful fake `adb`/`emulator`/`xcrun` tools and never touch real devices.

## Invocation

```
python3 scripts/simulator_runner.py prepare --project <root> --build-result <path> --platform android|ios|all|a,b
    [--profile NAME] [--artifact ID] [--avd NAME] [--udid UDID] [--check] [--run-id ID] [--update-validation] [--quiet]
python3 scripts/simulator_runner.py list [--all]
python3 scripts/simulator_runner.py status  --session ID
python3 scripts/simulator_runner.py release --session ID [--shutdown]
python3 scripts/simulator_runner.py recover --session ID [--confirm] [--shutdown]
```

Omitting the subcommand means `prepare`.

- `--build-result` is required. It must be a Stage 1 `build-result.json` with schemaVersion 1, `mode: build` and a finish time. Its `runId` must match its directory and its `projectRoot` must match `--project`. The latest build is never inferred. Requested simulator platform IDs must exactly match the keys in the build result (normally `android` and `ios`); a custom ID requires a matching build platform.
- `--artifact` selects among several passed installable artifacts of one platform.
- `--avd` / `--udid` override the configured device for exactly one requested platform. Compatibility becomes `override`, and no baseline is written.
- `--check` does everything up to reservation: config, artifact verification, tools and identities, device inventory, iOS runtime compatibility, an actual HTTP readiness probe for any required dev server, and registry conflicts. Android runtime ABI/API checks that require a booted device are deferred until preparation. It boots, installs and reserves nothing; it only runs `adb start-server`. `passed` here means the checks passed.
- `--run-id` must match `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` and must not already exist.
- `--update-validation` writes `validation.<platform>.<profile>` for passed, non-override platforms. The read/compare/atomic-write operation is serialized by the host registry lock. The write is skipped if `config.json` changed during the run or the lock cannot be acquired.
- Progress goes to stderr. Stdout carries one JSON summary line: `runId`, `status`, `exitCode`, `result`, per-platform statuses and active `sessions`.

## Exit codes and statuses

| Exit | prepare | status | release / recover |
| --- | --- | --- | --- |
| 0 | `passed` | present-ready and registry `ready` | done |
| 1 | `partial` or `failed` | not ready now | failed native operation |
| 2 | `blocked` | unknown session / refused | refused / blocked |
| 3 | `rediscovery_required` | — | — |
| 130 | `interrupted` | — | — |

Precedence when no platform passed: interrupted > rediscovery_required > blocked > failed. Platform statuses: `passed` (ready session; check mode: checks passed), `failed`, `blocked`, `rediscovery_required`, `interrupted`. A passed platform is a ready virtual-device session, not feature verification.

Failure categories:
- Input and configuration: `configuration_missing`, `invalid_configuration`, `invalid_input`, `platform_not_configured`.
- Artifact: `artifact_missing`, `artifact_ambiguous`, `artifact_invalid` (hash or manifest mismatch, path escape, non-simulator binary), `provenance_inconsistent`.
- Environment: `missing_prerequisite`, `incompatible_infrastructure`, `device_missing`, `device_unavailable`, `device_ambiguous`, `device_incompatible`, `device_mismatch`, `device_query_failed`, `ownership_conflict`, `runtime_service_unavailable`.
- Execution: `setup_hook_failed`, `boot_failed`, `boot_timeout`, `install_failed`, `install_signature_conflict`, `install_version_downgrade`, `data_preservation_failed`, `shutdown_failed`, `launch_failed`, `readiness_failed`, `command_timeout`, `interrupted`, `internal_error`.

## Artifact contract

The runner uses only the preserved copy inside the build run. `preservedPath` must be run-relative and resolve inside the run directory. It also checks:

- APK: sha256 equals `evidence.sha256`, the file is a valid ZIP, the `lib/<abi>/` set equals `evidence.abis`, and the applicationId checks agree.
- `.app`: the Stage 1 v1 directory manifest equals `evidence.manifestSha256` (path, size, sha256 per file; symlinks by target) and the file count matches. The `Info.plist` bundle ID must match, and every Mach-O slice must be `ios-simulator`.
- Provenance: the platform `provenance.consistent` must be true, its revision must equal the run's `source.revision`, and the applicationIds must agree.

Dirty and `cleanRevisionBuild` values are copied into the result unchanged. A platform that did not pass in the build result is `blocked` / `artifact_missing`. The other platforms continue.

## Devices and readiness

**Android (`android-emulator`)**

- Selector: an exact AVD name. The device key is `android-avd:<canonical AVD home>/<name>`. The AVD home comes from `ANDROID_AVD_HOME`, then `ANDROID_USER_HOME/avd`, then `ANDROID_SDK_HOME/.android/avd`, then `~/.android/avd`.
- Selection: only `emulator-*` serials whose `adb emu avd name` matches are considered. Other serials (physical or network devices) are counted and never targeted. Every device command uses `adb -s <serial>`. Two matching serials is `device_ambiguous`.
- Boot when not running: `emulator -avd <name> -port <first free even port ≥5554> [emulatorArgs]`, started detached in its own session with output in `logs/<platform>.emulator.log`. The selected port is recorded in the active reservation under the host registry lock before the emulator is spawned. Other cooperating preparations exclude those pending ports, even before adb sees them. External tools are not coordinated. The emulator survives the runner. Data-affecting and runner-managed arguments (`-wipe-data`, `-initdata`, `-data`, `-snapshot`, `-read-only`, `-port`, …) are rejected by config validation.
- Wait, with polling bounded by `bootSeconds`: `get-state` reports `device`, then `sys.boot_completed=1`, then `pm path android` responds. Then confirm the AVD name and a qemu build, read API and ABI list, and check them against `constraints` and the APK ABIs.
- Install: `adb install -r` (replace and keep data). `INSTALL_FAILED_UPDATE_INCOMPATIBLE` becomes `blocked` / `install_signature_conflict` with the installed signer recorded. A version downgrade is `blocked` / `install_version_downgrade`; no automatic `-d` retry. The runner never uninstalls.
- Verify the install: package path, on-device `sha256sum base.apk` equal to the artifact, and `firstInstallTime` unchanged when the app was already installed (`dataPreservation.preserved`).
- Launch: resolve the launcher activity, then `am start -S -W -n <component>`. This force-stops and relaunches the app; it does not reset data.
- Readiness, after `observeSeconds`: `pidof` returns a PID, and `dumpsys activity activities` shows a resumed activity for the package. Both are mandatory.

**iOS (`ios-simulator`)**

- Selector: an exact UDID. The device key is `ios-simulator:<device set>/<UDID>`, with the device set derived from the device's `dataPath`. Only the default device set is supported.
- Before boot: the runtime is available, its version is at least the app's `MinimumOSVersion` and the profile `minOSVersion`, and an app architecture is supported by the runtime, matches the host and is allowed by the profile.
- Boot: `simctl boot` only when the simulator is shut down, then `simctl bootstatus` bounded by `bootSeconds`, then confirm state `Booted`. Boot is headless; Simulator.app is not opened.
- Install: `simctl install`. The installed bundle ID and executable sha256 must match the artifact. CoreSimulator may rename the data container on reinstall, so preservation compares the container directory's filesystem device, inode and birthtime, not its path.
- Launch: `simctl launch --terminate-running-process`. The launch PID is parsed from its output.
- Readiness: after `observeSeconds`, `simctl spawn <udid> launchctl list` lists `UIKitApplication:<bundle>` with the launch PID. Foreground state has no supported public query, so it is reported `unavailable` and listed as a limitation.

**Both platforms**

- A PNG screenshot is captured into `screenshots/<platform>-ready.png` as raw evidence only.
- If a mandatory check fails, the platform fails. A false data-preservation indicator on an existing installation fails with `data_preservation_failed` before launch; this indicates a failed preservation check, not proof that every file was lost. A first install has no prior data to compare.
- No semantic UI checks are performed.

## Ownership registry (`~/.development/simulator/`, override with `SIMULATOR_RUNNER_HOME`)

- `sessions/ses-<32 hex>.json`: one record per reservation. It holds the session ID, state, device key and identity, serial or UDID, original boot state, `startedBySession`, emulator PID, project root, run ID, result path, app ID, tool paths, timeouts, owner (pid, host, user), timestamps, failure and `history`.
- `registry.lock`: a POSIX `flock` that serializes every read-modify-write, with a bounded 30 s wait.
- `locks/<sha256(key)[:32]>.lock`: the per-device operation lock, held exclusively for the whole preparation mutation and for release or recover. Lock files are never unlinked. Kernel ownership, not file contents, decides whether a lock is held.
- `lifecycle.jsonl`: events `reservation_created`, `session_ready`, `session_released`, `recovery_required`, `status_checked`, `session_recovered`.

Active states are `preparing`, `ready` and `recovery_required`. Any active record for a device key blocks a new prepare (`ownership_conflict`). Nothing expires on age or PID. A reservation survives the runner's exit.

| Outcome of prepare | Session state |
| --- | --- |
| Ready | `ready` (kept for handoff) |
| Failure after every command the runner started has finished (e.g. install rejected, readiness failed, emulator exited) | `released` with reason `preparation_failed`; the device is left running |
| Timeout or interrupt during boot, install or launch, a device mismatch, or an unexpected exception | `recovery_required`; the reservation is kept |

Lifecycle commands:

- `release` applies only to `ready` sessions. It refuses while the operation lock is held. `--shutdown` is allowed only when `startedBySession` is true; it runs `adb emu kill` or `simctl shutdown`. Without it the device keeps running.
- `recover` without `--confirm` prints an inspection report (owner PID liveness, failure, present state) and exits 2. With `--confirm` it marks the session `recovered`. Inspection reports the actual operation lock holder and skips device queries while a mutation is in progress. Confirmed recovery always refuses while the operation lock is held.
- `status` never changes the session state. Native query failures are reported as present-not-ready with a diagnostic, not a traceback. Before a requested shutdown the reservation is persisted as recovery-required; if shutdown or confirmation fails it remains reserved for explicit recovery. A refusal before any shutdown command is sent restores the original reservation state and failure evidence, including an existing recovery-required state if applicable. If the global lock times out during preparation settlement, the operation-lock owner attempts an atomic recovery-required record; if persistence fails, the result reports uncertainty.

Cooperating processes see the registry. Native tools used outside the runner are not prevented from touching a reserved device.

## Run directory (`.development/runs/<run-id>/`, Git-ignored)

- `simulator-result.json` (`kind: simulator-result`, schemaVersion 1) contains `runId`, `projectRoot`, `mode`, timestamps, `durationMs`, `status`, `exitCode`, `requestedPlatforms`, `input` (build result path, its sha256, build run ID and status, source), `configuration`, `registry`, `scheduling`, `platforms`, `validationUpdates` and `limitations`.
- Each platform contains `status`, `profile`, `artifact` (id, path, hash or manifest, ABIs or archs, provenance), `tools` (paths and identities), `device` (selector, key, initial boot state, serial or UDID, static identity), `compatibility`, `runtimeCompatibility`, `session`, `boot`, `setupHooks`, `runtimeServices`, `install` (before and after, installed artifact identity, `dataPreservation`), `launch`, `readiness` (checks, process IDs, foreground), `screenshots`, `timings`, `steps` (native commands with exit code and duration, and `outputTail` when not ok), `evidence`, `limitations`, `failureCategory` and `message`.
- `execution.jsonl` holds append-only events: `run_started`, `input_validated`/`input_rejected`, `artifact_verified`/`artifact_rejected`, `platform_started`, `compatibility`, `reservation_created`, `step_finished`, `device_ready`, `installed`, `platform_finished`, `validation_updated`, `run_finished`.
- `logs/<platform>.native.log` has every native command with its status, exit code, duration and full output. `logs/<platform>.emulator.log` has the detached emulator output, which keeps growing after the run.

The result file is historical. It is never rewritten to reflect later state; use `status`.

## Config (`.development/simulator/config.json`, schemaVersion 1)

```jsonc
{
  "schemaVersion": 1,
  "platforms": {
    "<id>": {
      "adapter": "android-emulator" | "ios-simulator",
      "tools": {"adb": "...", "emulator": "..."} | {"xcrun": "..."},   // optional: absolute, ~/ or PATH name
      "defaultProfile": "default",
      "profiles": {"<name>": {
        "device": {"avd": "<exact AVD>"} | {"udid": "<exact UDID>"},
        "constraints": {"minApi": 24, "abis": ["arm64-v8a"]} | {"minOSVersion": "16.4", "archs": ["arm64"]},
        "timeouts": {"bootSeconds": 300, "installSeconds": 180, "launchSeconds": 60, "observeSeconds": 5, "commandSeconds": 30},
        "emulatorArgs": [],                     // android only; data-affecting args rejected
        "setupHooks": [{"id": "...", "command": ["argv"], "timeoutSeconds": 300, "workingDirectory": "."}],
        "runtime": {"devServerRequired": false, "service": {"id": "metro", "readinessUrl": "http://127.0.0.1:8081/status",
                    "expectBodyContains": "packager-status:running", "timeoutSeconds": 5}},
        "screenshot": true
      }}
    }
  },
  "execution": {"concurrentPlatforms": false, "concurrencyReason": "...", "minIdleCpusPerPlatform": 2,
                "minAvailableMemoryMBPerPlatform": 4096},
  "validation": {"<id>": {"<profile>": {"fingerprint": "...", "components": {}, "runId": "...", "validatedAt": "..."}}}
}
```

Unknown fields are rejected.

- **Default tool resolution.** adb: PATH, then `<sdk>/platform-tools/adb`. emulator: `<sdk>/emulator/emulator`, then PATH. The SDK roots tried are `ANDROID_HOME`, `ANDROID_SDK_ROOT`, `~/Library/Android/sdk` and `~/Android/Sdk`. xcrun: PATH.
- **Setup hooks** run after boot and before install, with `SIMULATOR_PLATFORM`, `SIMULATOR_SESSION_ID`, `SIMULATOR_DEVICE_SERIAL` and `SIMULATOR_DEVICE_UDID` set.
- **Runtime services** are probe-only. A required service must already be running and answer its local HTTP probe before reservation (including check mode), and again before installation; it is recorded with `owned: false`. The runner never starts or supervises services.

## Compatibility

The fingerprint is sha256 over three components:

- `procedure`: platform id, adapter, tools config, profile name and profile.
- `toolchain`: the `adb version` and `emulator -version` first lines, or `xcodebuild -version`.
- `device`: for Android, the AVD name, AVD home and best-effort `config.ini` facts; for iOS, the UDID, device set, device type, runtime identifier and runtime build.

The states are `unvalidated`, `unchanged`, `changed_compatible`, `override` and `rediscovery_required`. The stored fingerprint and components retain full version evidence. If only recognized tool minor/patch versions or the build of the same iOS runtime identifier change, compare normalized major versions and exact remaining device/procedure identity; report `changed_compatible` and recheck prerequisites/readiness. Unrecognized version formats are compared exactly. Major tool versions, exact runtime identifiers and device/procedure identity changes still require rediscovery. An explicit successful `--update-validation` can refresh a compatible baseline. For a true rediscovery, review the changes and remove only the affected stale baseline before candidate validation. In `rediscovery_required` the changed components are listed and nothing is reserved or booted. A changed artifact does not change the fingerprint. A missing or unavailable configured device is `rediscovery_required` / `device_missing`; for an explicit override it is `blocked`.

## Scheduling

Platforms run sequentially unless the config declares `concurrentPlatforms: true`, more than one platform is runnable, and the host probes show enough capacity. The probes are idle CPUs (CPU count minus 1-minute load) and available memory (`vm_stat` or `/proc/meminfo`). A missing probe forces sequential execution. Each platform has its own result, session and log either way.

## Interruption and bounds

- Every native command runs in its own process group. Its output goes to temporary files, not pipes, so the adb server or simulator daemons cannot hold the runner.
- Each command has a timeout. A timeout or interrupt terminates only that process group (SIGTERM, then SIGKILL after 5 s).
- SIGINT and SIGTERM finish the run as `interrupted` (exit 130) with a final result and settle the reservation according to the table above.
- The detached emulator is never killed by an interrupt. It is recorded in the session.
