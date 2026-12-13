# Stage 2 — Simulator preparation

Status: detailed design approved by user on 2026-12-09; implementation authorized.
Parent: [development-framework.md](development-framework.md).
Branch: feat/verification-skill.

## Purpose

Convert explicitly selected, structurally validated application artifacts into ready local virtual-device sessions. Discover and persist project-specific configuration once, then execute without AI. Stage 2 is independently callable; it does not build the app or verify feature behavior.

## Proposed components

- prepare-simulator skill: inspect project instructions, available virtual devices, existing setup workflows and runtime requirements; choose compatible device profiles; validate and persist the procedure.
- simulator_runner.py: Python 3.10+ standard library, native ADB/emulator and xcrun simctl adapters, no AI or dependency on another skill. Prefer existing project setup scripts where safe and suitable.
- Project knowledge: .development/simulator/config.json, discovery.md and optional scripts/.
- Execution evidence: .development/runs/<unique-run-id>/simulator-result.json, execution.jsonl, logs/, optional readiness screenshots. Raw agent trace capture follows Stage 1's debugging policy; no analysis or statistics aggregation during execution.

## Proposed invocation

    python3 <framework>/simulator_runner.py --project . --build-result <path> --platform all
    python3 <framework>/simulator_runner.py --project . --build-result <path> --platform android --check
    python3 <framework>/simulator_runner.py --project . --build-result <path> --platform ios --profile default

Require explicit build result selection. Optional explicit artifact ID or standalone artifact descriptor may be supported after agreement; do not infer the latest build from directory names. A partial Stage 1 result may supply its individually passed platforms. Verify the preserved artifact's hash and compatibility, reject missing or inconsistent provenance by default, and record its original source revision and dirty state. Do not silently use mutable native build outputs instead.

## Proposed device and lifecycle contract

- Discover installed devices and runtimes without booting; select exact compatible AVD name or simulator UDID, with feature-specific overrides. Missing device or ambiguity is an actionable blocker. No physical devices in v1.
- Default: use a designated verification device; reuse it if already booted and available, otherwise boot it. No erase, uninstall, app-data clear or new device creation by default. Preserve user data and explicitly request approval for destructive reset or new SDK/runtime/tool installation.
- Android: resolve AVD to actual emulator serial, wait for ADB online and OS boot completion with a bounded deadline, check ABI and API requirements, install APK with data preservation where compatible, resolve launcher activity, launch and verify process and foreground evidence.
- iOS: select a concrete simulator UDID with compatible OS/architecture, use simctl boot/bootstatus, install the simulator .app, launch by bundle ID, verify supported process/readiness evidence. Do not equate a successful launch command with UI correctness; capture readiness limitations where foreground evidence is unavailable.
- Explicitly target every native command. Never default to a connected physical Android device or an arbitrary booted simulator.
- Use per-device exclusive ownership across preparation and downstream verification. Persistent session record and explicit release/cleanup interface are proposed; ownership must not disappear merely because the preparation CLI exits. Do not reclaim active sessions automatically. Design stale-session recovery and lock coordination before implementation.
- On success leave devices and application running, with identifiers and ownership handle for Stage 3. On failure retain evidence; only clean up resources owned by this run according to documented policy. Do not shut down previously running user devices by default.
- Support runtime services through declared project configuration when needed; record service identity, readiness, and ownership. Current Everyday App release artifacts need no Metro server. Agree whether generic dev-server management belongs in v1 or is a deferred extension.
- Concurrency: independent devices may boot/prepare in parallel only if explicitly safe and host resources sufficient; unknown safety means sequential. Preserve independent platform results.

## Proposed result contract

Versioned JSON records input build run ID/path, artifact identity/hash, source provenance, selected device identity, runtime OS/API/architecture, initial boot state, boot/install/launch evidence, readiness checks, app ID, process identity where available, runtime service ownership, session ID and lifecycle/cleanup state, timings, failure categories, logs and limitations. Distinguish ready session from feature-test success. Use run-relative evidence paths. Existing build-runner exit codes 0/1/2/3/130 and status vocabulary are proposed for consistency; check mode success means prerequisites passed only. Preserve per-platform outcomes on partial failures.

## Proposed acceptance criteria

- Use the current merged Sleep Timer artifacts without building again.
- Discover and save a compatible Android and iOS profile; demonstrate actual boot, install, launch and bounded readiness checks on each.
- Repeat without AI, reusing booted devices safely and preserving app data.
- Demonstrate independent platform requests, invalid/missing artifact rejection, incompatible runtime/ABI, missing tool/device, ownership conflicts, launch failure and bounded interruption/timeout using focused synthetic tests where real fault injection would be destructive.
- Demonstrate handoff and explicit release without erasing or shutting down unrelated devices.
- Capture raw evidence, validate result schema and report limitations. No feature-level assertions or physical-device claims.
- Run existing project lint/typecheck and focused standard-library tests. Obtain user acceptance before Stage 3.

## Current read-only discovery (2026-12-09)

- Current branch feat/verification-skill, merged feature commit 2f1282d; latest repeat build sleep-timer-repeat-20261209-160521 passed both platforms (32.525 s).
- Both application IDs com.everydayapp; Android APK includes arm64-v8a, armeabi-v7a, x86 and x86_64; iOS app is arm64 simulator, minimum iOS 16.4. Both embed JS; no dev server required.
- ADB, Android emulator executable and xcrun are installed. AVD everyday_api36 exists. ADB reports no attached devices. iOS simulator inventory contains 16.1, 26.0 and 26.4 runtimes, all shutdown; 16.1 is incompatible with the current artifact minimum. Proposed default: everyday_api36 and standard iPhone 17 Pro on iOS 26.4 (UDID 860EAD8D-59F2-415F-B2BD-2A4E4D48E6A1). Device choice not approved or tested.
- agent-device and maestro were not found on PATH. Stage 2 does not require UI automation tools; Stage 3 tool choice remains open.
- No simulator boot, app installation, device creation or implementation was performed.

## Decisions for discussion

1. Existing dedicated devices versus creating fresh verification devices.
2. Data-preserving default versus optional explicitly authorized clean-state preparation.
3. Explicit build-result input, optional independent artifact descriptor.
4. Persistent exclusive session ownership and explicit release policy; default leave-running handoff.
5. Native tool adapters only for v1 versus additional UI automation dependency.
6. Runtime service management in v1 versus deferral for builds that require it.
7. Readiness evidence boundary, concurrency policy and acceptance criteria.

Implementation requires explicit approval of the detailed design.


## Detailed technical contract — proposed for approval

### Ownership and lifecycle
Use a per-user, host-wide registry outside project run directories (proposed ~/.development/simulator/sessions/). Stable keys are Android AVD identity scoped to its canonical AVD home, and iOS simulator UDID scoped to its device set. Use a persistent POSIX flock file to serialize registry updates; publish reservation records atomically. Never unlink a lock in use. Reservation survives the preparation process and is not inferred from its PID. Cooperating processes must check the registry before manipulating devices; native tools outside the framework are not prevented from doing so. Store session ID, project root, run ID, exact device identity, current state and original boot state. Use opaque unique session IDs, not a guessed device name, for release. No automatic expiry or reclaim based on age/PID. Explicit recovery of an abandoned reservation requires operator authorization and inspection of any in-flight operations. Keep operation locks held while a lifecycle mutation is in flight; do not recover a device under an active operation lock. Record recovery and release events.

CLI subcommands: prepare, list, status, release, recover. Prepare accepts --project, --build-result, --platform, --profile, --run-id, --check and explicit device overrides. Check is read-only with respect to devices and reservations. Status checks actual current state and distinguishes historical readiness from present readiness. Release relinquishes ownership without shutting down by default. Optional shutdown only for a device started by the session; confirm any other shutdown separately. On failed or interrupted preparation, retain logs, release reservation only after owned operations cease and state is safe; if state cannot be established retain a recovery-required reservation. Do not erase, uninstall or clear app data automatically. Explicit clean-state operations should initially be deferred rather than silently changing data.

### Artifact contract
Require explicit Stage 1 result path, schemaVersion 1, build mode, individually passed platform and uniquely selected passed installable artifact (optional artifact ID for ambiguity). Validate resolved paths remain inside the selected run, reject missing or tampered artifact, verify Stage 1 hash/manifest algorithm, consistent provenance and app identity. Use preserved copies only. Report dirty provenance without treating it as a clean revision. No automatic rebuild. For v1 support independent invocation without requiring an AI skill or another runner process; standalone arbitrary artifacts require a future explicit descriptor contract.

### Readiness
Use bounded monotonic deadlines and individually bounded native commands. Proposed defaults: boot 300 s, install 180 s, launch 60 s, post-launch observation 5 s; configurable per profile. Android: resolve exact emulator serial to AVD, require online state, sys.boot_completed=1 and responding package manager; verify ABI/API compatibility where metadata is available; install preserving data, resolve launcher activity, launch and observe target process and foreground activity. iOS: exact UDID, compatible runtime and simulator architecture, bootstatus success, install success and installed application identity, launch PID plus supported process-liveness evidence after observation. Do not require private or undocumented foreground APIs; disclose unavailable foreground confirmation. Capture initial screenshot as raw evidence; screenshot success alone does not prove app readiness. If mandatory readiness checks fail or cannot be established, return failed/blocked rather than ready. No semantic UI checks. Existing app may be relaunched but not reset. Capture bounded diagnostics on failure.

### Runtime and configuration
Keep native adapters universal, with project profiles in .development/simulator/config.json and discovery notes. Profiles declare exact device selector, supported OS/ABI constraints, timeout overrides, optional existing setup hooks and runtime requirements. Default to existing compatible devices; missing or ambiguous selectors block. Native adapters are Python stdlib wrappers around adb/emulator/simctl, no new dependency. For v1 self-contained builds are supported; if devServerRequired is true, require a declared already-running service and explicit readiness probe, otherwise block. Automatic service launching and lifecycle supervision are deferred. Use validated configuration and compatibility fingerprints of relevant tool identities, device profiles, runtime availability and hooks. Normal artifact changes do not force rediscovery; changed toolchain/procedure or unavailable saved device can return rediscovery_required. Persist validation only after real successful preparation and repeat.

### Scheduling and evidence
Sequential by default; adaptive parallel preparation only when project explicitly declares safety and host resource checks pass. Different devices get independent results and reservations; no shared dev-server assumptions. Results and raw execution events follow Stage 1 conventions. Keep screenshot/log evidence local, capture tool outcomes and timestamps, no analysis during execution. Session registry is live ownership state; simulator-result.json is historical evidence and must not be silently rewritten to imply current readiness. Status/release/recovery operations record separate lifecycle events. Stage 3 must validate reservation and current readiness before use.

### Remaining approval
User approved the detailed technical contract on 2026-12-09. Implement Stage 2 and validate on existing designated virtual devices only. No new dependency, destructive reset, physical-device action or subsequent-stage work is authorized.
