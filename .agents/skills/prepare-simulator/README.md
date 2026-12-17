# Prepare Simulator — usage guide

## What it does

Prepare Simulator turns a build produced by [Prepare Build](../prepare-build/README.md) into a running app on a local Android emulator or iOS simulator, and reserves that device for the next stage (feature verification). It has two independently usable parts:

- `prepare-simulator`: an AI skill that picks exact, existing, compatible devices for a project and saves them as configuration.
- `simulator_runner.py`: a deterministic Python runner that, without AI, verifies the build artifact, reserves the device, boots it if needed, installs the app keeping its data, launches it and records evidence.

It never builds, never tests features, never touches physical devices, and never erases, wipes, uninstalls or clears app data.

## Requirements

- Python 3.10+ (standard library only), macOS or Linux, local POSIX filesystem.
- Android: Android SDK emulator and adb, plus an existing AVD. iOS: Xcode with an installed simulator runtime and an existing simulator.
- A finished Stage 1 `build-result.json` whose platforms passed.
- An AI coding agent only for first-time discovery or rediscovery.

## Quick start — Everyday App

```bash
cd ~/Downloads/everyday-app
```

Prepare both platforms from a specific build. You always name the build result explicitly:

```bash
python3 .agents/skills/prepare-simulator/scripts/simulator_runner.py prepare --project . \
  --build-result .development/runs/<build-run-id>/build-result.json --platform all
```

One platform only:

```bash
python3 .agents/skills/prepare-simulator/scripts/simulator_runner.py prepare --project . \
  --build-result .development/runs/<build-run-id>/build-result.json --platform ios
```

Check everything without booting, installing or reserving:

```bash
python3 .agents/skills/prepare-simulator/scripts/simulator_runner.py prepare --project . \
  --build-result .development/runs/<build-run-id>/build-result.json --platform all --check
```

The last stdout line is a JSON summary. A ready platform reports its session ID under `sessions`.

| Flag | Purpose |
| --- | --- |
| `--build-result PATH` | Required Stage 1 result; the newest one is never guessed |
| `--platform android\|ios\|all` | Target selection; comma-separated IDs also work |
| `--profile NAME` | Named device profile; otherwise the configured default |
| `--artifact ID` | Choose an artifact when a build has several installable ones |
| `--avd NAME` / `--udid UDID` | One-off device override (not saved as validated) |
| `--check` | Read-only checks |
| `--run-id ID` | Unique run directory name |
| `--update-validation` | Save the compatibility baseline after a successful repeat |
| `--quiet` | No terminal progress (events still recorded) |

## Device sessions

A successful preparation leaves the device and app running and **reserved** in a per-user registry (`~/.development/simulator/`). The reservation stays in place after the command exits. A second preparation of the same device, from any project or terminal, is refused until you release it.

```bash
R=.agents/skills/prepare-simulator/scripts/simulator_runner.py
python3 $R list                       # active reservations (add --all for history)
python3 $R status  --session <id>     # is it still ready right now?
python3 $R release --session <id>     # give it up; device keeps running
python3 $R release --session <id> --shutdown   # also shut it down, only if this session booted it
python3 $R recover --session <id>     # inspect an abandoned/failed reservation
python3 $R recover --session <id> --confirm    # clear it after you've checked nothing is running
```

- A failed preparation releases its reservation if the device state is safe. If a boot, install or launch was cut off by a timeout or Ctrl-C, the reservation is kept as `recovery_required` for you to inspect.
- Reservations never expire automatically.
- The runner never shuts down a device that was already running before the session.
- Tools used outside the runner (Android Studio, `xcrun simctl`, `adb`) are not blocked by a reservation. The registry only coordinates cooperating runs.

## What happens during preparation

1. Validate the config and the build result. Re-hash the preserved artifact and check its provenance.
2. Resolve the tools and check compatibility with the validated baseline.
3. Find the exact AVD or UDID. Physical and other devices are ignored.
4. Reserve the device.
5. Boot it if it is not running, waiting with bounded deadlines.
6. Check the runtime: Android API/ABI, or iOS version and architecture.
7. Install the app over any existing copy, keeping data. Verify the installed bytes and that the data was kept.
8. Launch the app and wait a few seconds. Confirm its process (and, on Android, that it is in the foreground). Take a screenshot.
9. Mark the session ready and write `simulator-result.json`.

## Project knowledge and evidence

```text
.development/simulator/
  config.json      Device profiles and validation baselines (version-controlled)
  discovery.md     Device choices, evidence and limitations
.development/runs/<run-id>/      Git-ignored
  simulator-result.json, execution.jsonl, logs/, screenshots/
```

Logs and screenshots can show app content; keep them local. Full contract: [REFERENCE.md](REFERENCE.md).

## Troubleshooting

| Result | Meaning / action |
| --- | --- |
| `ownership_conflict` | Another session holds the device. `list`, then `release` it if it's yours and finished. |
| `install_version_downgrade` | A newer version is installed. Use a compatible build or explicitly resolve the conflict; the runner never automatically downgrades. |
| `data_preservation_failed` | Existing app data preservation could not be established; no ready session is returned. Inspect install evidence. |
| `install_signature_conflict` | The device already has this app ID signed with a different key. Removing the differently signed application permits a new install, but deletes its data; using another device or a matching signing key are alternatives. Do it yourself if acceptable (`adb -s <serial> uninstall <appId>`), or use another device. |
| `device_missing` / `rediscovery_required` | The configured device or toolchain changed. Run the skill again. |
| `device_incompatible` | Wrong ABI, API or iOS version, or architecture for this build. |
| `recovery_required` | An operation was cut off. Check `status`, then `recover --confirm`. |

## Tests

```bash
python3 -m unittest discover -s .agents/skills/prepare-simulator/scripts/tests -v
```

The tests use fake adb, emulator and xcrun tools and an isolated registry. They never touch real devices.

### Compatibility recovery

Platform IDs must match the corresponding build-result platform keys exactly. Recognized minor/patch tool updates and build-only updates to the same iOS runtime can proceed as `changed_compatible`. For `rediscovery_required`, invoke the skill to review the infrastructure and remove only the stale validation entry before checking and validating again. Required server probes run during `--check` and before reservation; the runner does not start servers.
