---
name: prepare-simulator
description: Discover, validate and persist a project's local virtual-device profiles (Android emulator AVD, iOS simulator UDID), then deterministically install and launch a Stage 1 build artifact on a reserved, ready device with the stdlib simulator runner. Use when asked to prepare, boot, install or launch an app on an emulator/simulator from a build result, to hand a ready device to verification, to release or inspect a device reservation, or when the simulator runner reports rediscovery_required.
---

# prepare-simulator

Two parts with one contract:

- **You** (this skill) do *discovery*: choose exact, existing, compatible devices and write them down as `.development/simulator/config.json` plus `discovery.md`.
- **The runner** (`scripts/simulator_runner.py`, Python stdlib, no model calls) does *execution*: artifact verification, host-wide device reservation, boot, install, launch, bounded readiness evidence, explicit release.

Config schema, result format, registry, exit codes and statuses: [REFERENCE.md](REFERENCE.md). Read it before writing or editing a config.

Scope starts at an explicitly selected Stage 1 `build-result.json` and ends at a ready, reserved device session. It never builds, never verifies feature behaviour, and never targets physical devices.

## Fast path: config exists

1. Get an explicit build result path from the user or the caller. Never pick "the latest" run directory yourself.
2. Run `python3 <skill>/scripts/simulator_runner.py prepare --project <root> --build-result <path> --platform <android|ios|all>`. Default to `all` when nothing more specific was requested.
3. Read the stdout JSON summary. Open `simulator-result.json` only for platforms that did not pass.
4. Act on each platform status:
   - `passed`: report the session ID, device (serial/UDID), app ID, run directory and any `limitations`. The session stays reserved and running for the next stage.
   - `blocked` / `ownership_conflict`: report the holding session. Never release or recover another session unless the user asks.
   - `blocked` / `install_signature_conflict`: the device already has this app ID under another signing key. Report it with the evidence. Uninstalling deletes app data, so it needs explicit user authorization, and the runner never does it.
   - `blocked` / `install_version_downgrade`: a newer version is installed. Report the conflict; do not downgrade or uninstall automatically.
   - `blocked` / `artifact_*`, `provenance_inconsistent`, `invalid_input`: the build result is unusable. Report it. Do not rebuild unless asked.
   - `blocked` / `missing_prerequisite`, `device_incompatible`, `runtime_service_unavailable`: report the cause. Installing tools, runtimes or images needs user approval.
   - `failed`: read `steps[].outputTail` and `logs/<platform>.native.log`. If `session.state` is `recovery_required`, tell the user and do not recover it yourself.
   - `rediscovery_required`: run discovery for that platform, starting from `compatibility.changed`.

Done when every requested platform has a ready session ID, or a reported cause and next action for each that does not.

## Lifecycle

- `status --session ID` checks *present* readiness. The result file is historical. Run it before handing a session to another stage.
- `release --session ID` gives up ownership and leaves the device running. Add `--shutdown` only when the user wants it. The runner refuses `--shutdown` for a device it did not boot.
- `recover --session ID` only inspects. Add `--confirm` only after the user has authorized recovery of that reservation.
- `list [--all]` shows reservations host-wide.

## Discovery

1. **Read** `AGENTS.md`/`CLAUDE.md`, any existing `.development/simulator/` files, the Stage 1 config and a recent build result (artifact types, ABIs/archs, `MinimumOSVersion`, `runtime.devServerRequired`), plus any existing project device/setup scripts.
2. **Inventory read-only**: `emulator -list-avds`, `adb devices`, `xcrun simctl list devices --json` and `runtimes --json`. Do not boot, create, erase or install anything here.
3. **Choose exact devices**: an existing AVD name and an existing simulator UDID, compatible with the artifact (ABI/API, OS version, host architecture). Prefer a device the user has designated. If several are equally plausible, ask. Creating a new AVD or simulator, or downloading a system image or runtime, needs user approval.
4. **Write the candidate config**: exact `device`, `constraints`, `timeouts`, `runtime`, and `setupHooks` only where an existing project script must run after boot. Set `execution.concurrentPlatforms: true` only with evidence that concurrent boots are safe on this host. Otherwise leave it false and give a `concurrencyReason`.
5. **Validate**: for `rediscovery_required`, review the changed infrastructure, retain the previous run evidence, and remove only the stale `validation.<platform>.<profile>` entry from the reviewed candidate config before running `--check`. Never remove an unrelated baseline or bypass an unresolved incompatibility. Then run a real `prepare` (candidate, `unvalidated`), inspect its result, and `release` the session. Routine `changed_compatible` updates do not require AI rediscovery; recheck normally and optionally save a successful baseline with `--update-validation`.
6. **Repeat** with `--update-validation`. This reuses the booted device and must report `dataPreservation.preserved: true` where the app was already installed. The baseline is written only for passed platforms; a failed preservation check is a platform failure, not a ready session. A further run should report `compatibility.state: unchanged`.
7. **Record** in `discovery.md`: sources, device choices and reasons, concurrency reasoning, run IDs, session IDs, blockers and limitations. Keep unvalidated platforms visible.

## Debugging and raw execution evidence

When the user asks for debugging, measurement or performance evaluation, run the normal workflow and keep the raw evidence. Do not compute statistics, aggregate performance or analyse during the run.

- Use distinct run IDs prefixed with the execution ID, for example `<execution-id>-01-check`, `-02-prepare`, `-03-repeat`. Keep each run's `simulator-result.json`, `execution.jsonl`, `logs/` and `screenshots/`.
- Lifecycle commands (`status`, `release`, `recover`) record events in the host registry's `lifecycle.jsonl`. Keep their stdout if the user wants it captured.
- The host agent's native trace (for Claude Code, stream-json) must be captured by the caller into `.development/runs/skill-<execution-id>/agent-execution.jsonl`. If capture is unavailable, say so. Never read unrelated session histories or invent telemetry.
- Evidence stays local. Logs and screenshots may show app content.

## Guardrails

- Never erase a simulator, wipe an AVD, uninstall an app, clear app data or create devices without explicit user authorization. The runner has no option for any of these.
- Target only the configured exact device. Never run bare `adb` device commands or act on an arbitrary booted simulator.
- Do not release, recover or shut down sessions you did not create in this task unless the user asks.
- The config can run project setup hooks. Run only configs from the user's own reviewed branch.
