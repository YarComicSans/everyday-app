# Development framework — specification and progress

Status: Stages 1–5 implemented, accepted and committed. Stage 6 orchestration (Stages 1–5 on an existing commit; implementation out of scope) committed as `81d3249` and `8b88ff6`; accepted by the user on 2026-12-13 on acceptance run `stage6-accept3-1212`.
Last updated: 2026-12-13.
Development branch: `feat/verification-skill`, based on `feat/implementation-skill` at `67ddb9a`.

## Purpose

Build a modular, language- and framework-independent development toolkit. Initially target mobile applications on locally installed Android emulators and iOS simulators; use Everyday App as the first integration project. Skills perform reasoning, scripts perform deterministic operations. Both must be usable independently and eventually composable through an orchestration process.

## Agreed principles

- Develop components individually; combine them only after their independent operation has been validated.
- Each skill and script has explicit inputs, outputs, failure semantics and a standalone invocation interface. No dependency on conversation history.
- Reuse existing project workflows, commands, scripts and configurations before generating anything. Do not replace functioning infrastructure merely to standardize it.
- Discover unfamiliar project infrastructure with AI once; validate and persist the procedure, then execute it deterministically on subsequent runs when compatible. Reintroduce AI for changes or failures requiring reasoning.
- Keep project-specific knowledge separate from universal infrastructure. Do not hardcode a language or framework into the universal runner.
- Avoid unnecessary model calls, repetitive tool-output reads, excessive testing and speculative abstractions. Manage context and subagents autonomously, using compact persistent handoffs and bounded evidence inspection.
- Keep live progress reporting outside the model where possible, using local execution events rather than invented completion percentages.
- Develop on a dedicated branch. Preserve unrelated changes. Commit completed components separately.
- Before implementing each component, discuss approaches, agree on expected behavior and acceptance criteria, and obtain explicit user approval. Complete and verify the current component and obtain acceptance before moving to the next.
- Do not start implementation merely because a proposal is documented. This file records decisions and work status, not blanket authorization.

## Components and agreed scope

### 1. Build preparation

AI discovery identifies the established build procedure, prerequisites, configuration, build variants, asset preparation and artifact locations. Reuse existing scripts and commands directly where possible; wrap only missing steps. If no usable procedure exists, generate one and validate it.

Persist the validated project-specific build procedure so a standalone deterministic runner can prepare and build without AI discovery on subsequent compatible runs. Distinguish application compilation failures from infrastructure failures; do not arbitrarily modify the build system.

Provisional component names: `prepare-build` (skill) and `build-runner` (script).

Confirmed design decisions (2026-12-09):
- Store project-specific build knowledge in `.development/build/`.
- Represent build procedures with configuration and optional custom scripts; reuse existing project workflows rather than duplicating them.
- Select the appropriate build configuration during project discovery.
- Use adaptive parallelism based on available resources.
- Check compatibility after infrastructure changes and escalate to AI only when necessary.

Additional confirmed decisions (2026-12-09):
- Runner uses Python standard library only.
- Use existing native build caches only; no custom completed-artifact cache.
- Report missing development tools and request approval before installation.
- Store execution results in Git-ignored `.development/runs/`.
- Continue independent platforms after platform-specific build failures.
- Runner reports rediscovery required; skill or orchestrator handles escalation.

Detailed Stage 1 design: [prepare-build.md](prepare-build.md). Approved 2026-12-09; implementation explicitly authorized. Subsequent stage approvals are recorded separately.

### 2. Simulator preparation

Use the same discover/validate/persist/reuse approach for project-specific setup. The AI identifies required platforms, device profiles and project-specific readiness requirements. Universal scripts discover and boot local virtual devices, install and launch the app and return ready sessions. Reuse existing setup procedures where available.

Initial scope: local Android emulators and iOS simulators. Feature-specific device requests may supplement the saved defaults. Do not erase existing user data by default. Distinguish virtual-device results from physical-device verification.

Device interface, configuration, lifecycle, concurrency and readiness contracts are defined in the detailed design. Detailed design: [prepare-simulator.md](prepare-simulator.md). Approved 2026-12-09.

### 3. Feature verification

Stage 3.1 has been validated on both platforms. The current goal is targeted specification-driven black-box verification of the primary functional flow, not comprehensive coverage by default. Use the original spec and confirmed user decisions as the source of expected behavior, not the implemented code. Development-discovered edge cases may be supplied as a compact handoff. Source inspection for diagnosis is a proposed exception, not a finalized policy.

The agent manages subagents when useful, with exclusive simulator ownership and compact handoffs. Use deterministic tools for device actions, waiting and collection where possible. Do not treat passing unit tests as proof of UI or device behavior.

Stage 3.3 adds `.development/verification/notes.md`: execution hints read before driving the app and updated after runs, to cut rediscovery cost. The predefined scenario runner, assertion methods, bounded execution and cleanup are validated. Automatic scenario selection is implemented and validated offline and with a scoped live plan in Stage 3.2; generated plans requiring unsupported execution capabilities are blocked before device preparation. See [verify-feature.md](verify-feature.md).

### 4. Evidence preparation and requirement review

AI prepares structured outcomes, screenshots, logs and other supporting evidence according to an agreed versioned contract understood by the report consumer. Review each requirement against actual observations and identify missing or inconclusive evidence. One passed assertion does not establish a compound requirement. The agent may delegate review to subagents and request additional tests.

Agree on folder structure, file naming, status vocabulary, evidence references and schema before implementation. Proposed statuses: passed, failed, blocked, skipped, inconclusive. Report unsupported checks honestly.

### 5. Report generation

Generate a report from prepared and reviewed results. Deterministic processing should validate data, calculate metrics and assemble evidence; AI report authorship may be useful for readability, explanation and wider skill reuse (similar in concept to a humanizer skill). Exact division of responsibilities and format remain open. Proposed default: HTML report plus machine-readable JSON. Report authors must not silently change recorded outcomes.

### 6. Orchestration

Develop only after individual components are proven. Orchestrate independently callable skills and scripts using persistent contracts rather than conversational state. Support sequential stages, resumption, appropriate parallelism and bounded recovery loops. Keep implementation and verification roles distinct; no automatic defect repair (decided 2026-12-12).

Detailed design: [orchestrate.md](orchestrate.md). All three slices approved and implemented on 2026-12-12. Live acceptance and separate review deferred; the full Stages 1–5 workflow remains the normal orchestration path.

## Progress ledger

| Stage | Status | Evidence / next action |
| --- | --- | --- |
| Existing implementation skill | Prototype tested; version-controlled | Source of truth: `.agents/skills/implement-feature/SKILL.md` in this repo (copied 2026-12-10, identical). The global `~/.agents/skills/implement-feature/` copy and its `~/.claude/skills/` symlink remain the runtime install until the framework moves to its own repository; sync global from the repo after changes. No project `.claude/skills` link, to avoid a duplicate skill. |
| Project-local skill cleanup | Committed | `feat/implementation-skill` / `67ddb9a`. |
| Execution reporter | Prototype tested; version-controlled | `.agents/skills/implement-feature/scripts/progress.py` in this repo (identical to the global copy); replay, follow, snapshot for Claude JSONL. Not automatically launched. |
| Sleep Timer pilot | Implemented; verification pending | `feat/sleep-timer` / `6a827e9`, 290 tests passed, lint and typecheck passed. Device behavior not yet verified. |
| Framework design | Agreed at high level | This document; detailed stage designs pending. |
| 1. Build preparation | Accepted and committed | [Spec](prepare-build.md); implementation commit `25d3b51`. |
| 2. Simulator preparation | Accepted and committed | [Approved design](prepare-simulator.md); both platforms validated, review fixes applied. [Implementation record](#stage-2-implementation-record). |
| 3. Feature verification | 3.1 `f440fa8`; 3.2 `a42ccc1`; 3.3 `8630591`; 3.4 design `b6bcc73`, implemented, live-validated and accepted | [Spec](verify-feature.md). Sleep Timer expiry verified on Android and iOS simulators (pause within about 1 s of the deadline, timer Off). Not covered: audio fade, Resume Position, physical-device screen-off. |
| 4. Evidence review | Design `17abbad`; implemented, live-validated, accepted 2026-12-11 | [Spec](review-evidence.md). Sleep Timer review: 3 passed, 8 partial, 5 not verified, 1 failed (iOS ⋮ overlaps native mute control; kept as a known finding by user decision). |
| 5. Report generation | Implemented, acceptance-tested, accepted 2026-12-11 | [Spec](generate-report.md); skill `.agents/skills/generate-report/`. Hybrid: fixed scripts render and validate all statuses; a small AI brief is checked by an independent reviewer. Acceptance run on the Sleep Timer review: about 26k tokens, review passed. |
| 6. Orchestration | Accepted 2026-12-13; committed `81d3249`, `8b88ff6` | [Spec](orchestrate.md). Driver `pipeline.py` and optional Claude bridge. Full Sleep Timer plan verified on Android and iOS in one unattended run (expiry included), review valid first pass, readable Stage 5 report approved first pass; 347,526 cache-weighted tokens, $2.42, 17 min. Tests: 56 orchestration, 57 verify-feature. |

## Stage 1 implementation record

Implemented 2026-12-09 on `feat/verification-skill` (base `315a4b5`).

Files:
- Skill: `.agents/skills/prepare-build/SKILL.md`, with the runner contract in `REFERENCE.md`, `agents/openai.yaml`, and a Claude symlink at `.claude/skills/prepare-build`.
- Runner: `.agents/skills/prepare-build/scripts/build_runner.py` (Python stdlib only, 3.10+ syntax, run on 3.14.7).
- Tests: `.agents/skills/prepare-build/scripts/tests/test_build_runner.py` (stdlib `unittest`).
- Project knowledge: `.development/build/config.json` (validated baselines for android and ios, profile `default`) and `.development/build/discovery.md`.
- `.gitignore` ignores `/.development/runs/` and `__pycache__/`.

Discovery outcome:
- Android reuses `npm run build:android` unchanged: release APK signed with the debug keystore, JS bundle embedded, artifact `dist/android/everyday-app-bus-video.apk`.
- iOS reuses the `preios` section generation, then runs `xcodebuild` (Release, `iphonesimulator` SDK, generic simulator destination, `ARCHS=arm64`, DerivedData `ios/build/DerivedData`) on the existing workspace. No simulator is booted or deployed to.
- No wrappers, dependencies or tool installs. Platforms run sequentially; the reasons are in `discovery.md`.

Evidence (run IDs under the Git-ignored `.development/runs/`):

| Run | Result | Measurements |
| --- | --- | --- |
| `20261209T085652Z-all-551e6d` | `--check` passed for both platforms | — |
| `stage1-validate-1` | Passed, exit 0, `--update-validation` wrote both baselines | android 36.7 s, ios 95.8 s (fresh DerivedData), total 132.8 s, compatibility `unvalidated` |
| `stage1-repeat-1` | Passed, deterministic repeat, no AI | android 18.2 s, ios 20.2 s, compatibility `unchanged` |
| `stage1-android-only` | Passed, independent single-platform request | 17.3 s |
| `stage1-ios-only` | Passed, independent single-platform request | 15.1 s |
| `stage1-lock-holder` + `stage1-lock-contender` | Live lock reported; second runner `blocked`/`lock_conflict`, exit 2 | Holder passed |

- APK structural checks: sha256 `b6d8baa4c529…` identical across all five builds. Hash-equal to Gradle `app-release.apk`. applicationId `com.everydayapp` from Gradle `output-metadata.json`. ABIs arm64-v8a, armeabi-v7a, x86, x86_64. Embedded `assets/index.android.bundle`.
- .app structural checks: `CFBundleIdentifier` `com.everydayapp`, `CFBundleSupportedPlatforms` iPhoneSimulator, executable arm64 with `LC_BUILD_VERSION` platform ios-simulator, `main.jsbundle` present, MinimumOSVersion 16.4. 198 files.
- Artifact preservation: every validated artifact was copied into the run directory and hash-verified.
- Tracked side effects: no tracked files changed during any run (`trackedChanges.changedDuringRun` empty). Builds were from a dirty tree, so `cleanRevisionBuild: false`.
- Tests: 28 passed (about 15 s). Two consecutive passes after the final runner change; the SIGINT test's first failure (a race in classifying the interrupt) was fixed before them. They cover:
  - invalid, missing and unsupported configs
  - unsafe and colliding run IDs
  - unconfigured platforms
  - success result and event format
  - independent requests and platform-failure isolation
  - timeouts with process-group kill
  - missing prerequisites, executables and environment
  - shared preparation run once, and its failure
  - `--check`, secret redaction, live and stale locks
  - SIGINT, which produces exit 130 with a final result
  - valid and invalid APK and simulator .app, wrong ABI, device-platform binary
  - missing, ambiguous and stale artifacts, incremental no-op builds
  - baseline reuse, changed-compatible and rediscovery-required states, no baseline overwrite after a failed revalidation, a removed executable after a change
  - scheduling branches (unsafe, safe, low memory, high load, memory pressure, missing probe, low disk, cap) plus real host probes
  - tracked-change detection in a Git repository
  - Git-ignore of runs
- Project checks: `npm run lint` (expo lint) passed. `npx tsc --noEmit` passed.

Limitations and deviations:
- The real-project demonstrations of platform-failure isolation, changed infrastructure, missing prerequisites, timeouts and invalid configs use synthetic configs only. Inducing them on Everyday App would have meant editing tracked or native files. One real-config attempt (hiding `java`/`xcodebuild` from PATH in `--check`) was denied by session permissions.
- The concurrent scheduling branch is exercised only by tests. Everyday App is configured sequential because concurrency safety is unproven.
- The iOS executable differed between the first build (fresh DerivedData) and the second; every later build was byte-identical. The cause was not investigated.
- The applicationId inside the APK's binary manifest is not decoded; it is verified through Gradle metadata plus hash equality.
- Structural validation does not prove installation or launch (Stage 2).
- The Android SDK contents, AVDs and simulator runtimes were not enumerated: session permissions block listing outside the project, and enumeration is not needed for Stage 1.
- Synthetic tests use Python commands rather than a real Kotlin/Swift project. No claim is made about validating real non-Expo projects.

### Post-review validation and handoff (2026-12-09)

- Addressed eight review findings: exception finalization, inherited output pipes, artifact name collisions, lock ownership, self-referencing fingerprints, path component checks, toolchain/procedure rediscovery, and invalid heartbeat values.
- The revised suite passed 35/35 tests. Both platforms passed `stage1-review-build-1` and the subsequent standalone warm-cache build `stage1-fresh-20261209-154737` (approximately 33.6 s total, unchanged compatibility).
- User confirmed that the APK from the latter run installed and worked on their physical Android device. This is user-reported smoke-test evidence, not automated runtime or Sleep Timer verification. iOS runtime remains unverified.
- Added developer usage instructions in the skill README and raw evidence capture instructions in SKILL.md. The AI trace-capture invocation has not been tested end to end.
- Earlier run directories were explicitly removed at the user's request; the historical measurements above are retained as recorded observations, not currently available raw evidence. The latest run directory was retained.
- User authorized committing Stage 1 and merging `feat/sleep-timer` into `feat/verification-skill` as the pilot for later verification. Stage 2 implementation is not authorized by this decision.

Commits: Stage 1 implementation is recorded in the commit containing this entry; see Git history. The earlier agent's Git permission blocker is superseded by the user's explicit commit authorization.

## Stage 2 implementation record

Implemented 2026-12-09 on `feat/verification-skill` (base `a7b9f62`). Implementation was initially uncommitted pending review; user subsequently authorized the Stage 2 commit. Stage 1 and the app source are unchanged.

Files (all new):
- Skill: `.agents/skills/prepare-simulator/` contains `SKILL.md`, `REFERENCE.md` (runner contract), `README.md` (developer usage) and `agents/openai.yaml`.
- Runner: `scripts/simulator_runner.py` (Python stdlib, 3.10+ syntax, run on 3.14.7). It is independent of Stage 1 code; it reimplements Stage 1's v1 directory-manifest algorithm to verify `.app` artifacts.
- Tests: `scripts/tests/test_simulator_runner.py` and `scripts/tests/fake_tools.py`. The fakes are stateful `adb`/`emulator`/`xcrun` stand-ins that record every argv. Tests use an isolated registry via `SIMULATOR_RUNNER_HOME`.
- Project knowledge: `.development/simulator/config.json` (profiles plus Android and iOS validation baselines) and `discovery.md`.
- The Claude symlink `.claude/skills/prepare-simulator` was created after the agent exited; its original attempt was refused by session permissions.

Implemented contract:
- Subcommands `prepare` (the default), `list`, `status`, `release` and `recover`.
- The build result is passed explicitly and the latest is never guessed.
- Artifact checks: the preserved copy is re-hashed (APK sha256; `.app` manifest and file count), its path must stay inside the build run, and provenance and app IDs must be consistent.
- Exact AVD or UDID targeting. Non-emulator adb serials are ignored and every adb command carries `-s`.
- A per-user host-wide registry `~/.development/simulator/`, with a registry flock, a per-device operation flock, atomic session records and `lifecycle.jsonl`. Reservations do not expire.
- Bounded native commands; output goes to temp files, not pipes, so daemons cannot hold the runner.
- Data-preserving installs, launch, process readiness (plus foreground on Android) and a raw screenshot.
- `released` vs `recovery_required` settlement on failure, compatibility fingerprints and `--update-validation`.
- Data-affecting emulator arguments are rejected. There is no erase, uninstall, data clear or device creation anywhere.

Real-device evidence. The input was `sleep-timer-repeat-20261209-160521/build-result.json`; the devices were `everyday_api36` and iPhone 17 Pro iOS 26.4 `860EAD8D-59F2-415F-B2BD-2A4E4D48E6A1`. Run IDs are under the Git-ignored `.development/runs/`.

| Run / command | Result |
| --- | --- |
| `stage2-implementation-01-check` | Passed both platforms (exit 0). No boot, install or reservation. |
| `stage2-implementation-02-prepare` | Partial (exit 1, 54.2 s). Android cold-booted the AVD as `emulator-5554` (API 36, arm64-v8a, 18.4 s), then the install was rejected: `INSTALL_FAILED_UPDATE_INCOMPATIBLE`. Reservation `ses-6377db33…` released; the emulator was left running and nothing was uninstalled. iOS cold boot 22.5 s, install 4.8 s, launch 0.4 s; launchctl and host PID alive after 5 s; ready as `ses-9ac6c51d…`. |
| `stage2-implementation-03-conflict` | iOS `blocked` / `ownership_conflict`, naming `ses-9ac6c51d…` (exit 2). |
| `status` / `release` `ses-9ac6c51d…` | Present-ready (exit 0); released without shutdown. |
| `stage2-implementation-04-repeat-ios` (`--update-validation`) | Passed (7.6 s). Reused the booted simulator and wrote the iOS baseline. It reported `preserved: false` because of a runner bug; see the limitations. |
| `stage2-implementation-05-repeat-android` | Reused the running emulator (`booted`). `blocked` / `install_signature_conflict` (exit 2). |
| `stage2-implementation-06-final` | Partial (exit 1). iOS: compatibility `unchanged`, simulator reused (boot check 0.25 s, install 1.0 s, launch 0.2 s), `dataPreservation.preserved: true`, ready. Android: `install_signature_conflict` again. |
| `status ses-271b4254bba442a49ae087930006dc9a` | Present-ready: Booted, launch PID 54039 alive. |

Left running at handoff:
- iOS simulator `860EAD8D-…` (Booted) with Everyday App running, **reserved as `ses-271b4254bba442a49ae087930006dc9a`** (state `ready`). The simulator was originally booted by an earlier, already released session, so `startedBySession: false` here and `release --shutdown` will refuse; shut it down manually if wanted.
- Android emulator `emulator-5554` (AVD `everyday_api36`), started by run `02` and left running. **It is not reserved**: every Android session was released after the safe install rejection.

Android blocker: the AVD already has `com.everydayapp` installed (signer `270b4994`, installed 2026-11-09 16:29:11 via shell, versionCode 1, minSdk 26). Its signing key differs from Stage 1's debug-keystore release APK. Only an uninstall resolves this, and it deletes that app's data; that requires user authorization. As a result, Android install, launch, readiness and data-preserving repeat on a real device are unvalidated, and there is no Android validation baseline. Real-device Android evidence covers inventory, cold boot, the boot and readiness polling, API/ABI checks, reuse of a running emulator, and safe failure handling. The runner now reports this case as `blocked` / `install_signature_conflict` with the installed signer recorded (added after run `02`).

Tests: 33 passed (about 45–55 s), covering:
- Android and iOS success from shutdown; release-and-repeat reusing booted devices with data preserved; a container rename treated as preserved, and a recreated container reported as not preserved.
- The no-subcommand invocation.
- Ownership: conflict, read-only check mode, status present vs historical, release `--shutdown` refused for devices not started by the session, list and unknown session.
- Recovery: requires `--confirm` and a free operation lock.
- Artifacts: missing build result, tampered APK and `.app` (with independent platform results), path escape, a failed build platform, ambiguity resolved by `--artifact`, inconsistent provenance, a check-mode build result.
- Devices: incompatible ABI, iOS runtime too old (blocked before boot), missing tool or device, ambiguous emulators.
- Failures: launch failure, crash after launch, install failure, signature conflict without uninstall, installed-hash mismatch, emulator exit, bounded launch timeout (`recovery_required`), SIGINT during boot (exit 130, `recovery_required`), dev server required without a declared service.
- Configuration: missing or invalid config (`-wipe-data`, bad UDID, non-finite timeout), run-ID rules, baseline written then a toolchain change requiring rediscovery.
- Scheduling decisions and parallel execution with independent results.
- Every test asserts no physical-device, untargeted or destructive command (uninstall, erase, clear, wipe, reset).

Project checks: the Stage 1 suite still passes. `npm run lint` passed. `npx tsc --noEmit` passed.

Limitations and deviations:
- **iOS foreground.** Foreground state is not confirmed (no supported public simctl query). Readiness rests on the launch PID plus launchctl liveness. Screenshots are raw evidence only.
- **iOS data preservation.** The first implementation compared the data-container path. CoreSimulator renames the container on reinstall (same inode and birthtime), so run `04` reported a false `preserved: false`. The runner now compares filesystem device, inode and birthtime, and run `06` confirms preservation. The `04` result is retained unchanged.
- **Android data-preservation evidence** uses unchanged `firstInstallTime` as a proxy, not a complete comparison of application data; real repeat preparation now passed, including process and foreground checks.
- **Synthetic-only failure modes.** Interruption, timeouts, recovery, incompatible devices, tampered artifacts and launch failures were exercised only with fake tools. Real fault injection would be destructive.
- **Headless iOS boot.** The runner does not open Simulator.app. It was opened manually at the user’s request without restarting the app. Custom simulator device sets are unsupported in v1.
- **Concurrency.** Platforms run sequentially for Everyday App; the parallel path is tested only with fakes.
- **Registry scope.** The registry coordinates cooperating runners only. Native tools used directly are not prevented from touching reserved devices.
- **Emulator log.** The detached emulator keeps appending to `logs/android.emulator.log` in run `02`.
- **No Metro or dev-server management.** Services are probe-only; automatic launch is deferred, as designed.
- **Permissions.** Read access outside the project was refused to the agent's own shell, so device inventory was done through the runner and the tools. The initial skill symlink attempt was denied; it was created during follow-up.
- **No performance aggregation.** The timings above are single observations from the raw results. The raw agent trace is captured externally by the user (`.development/runs/skill-stage2-implementation-20261209/`, which was not modified).

### Follow-up validation (2026-12-09, 22:54 local)

The user manually uninstalled the old differently signed Android app, removing the blocker without a runner-initiated destructive action.

| Run | Result |
| --- | --- |
| `stage2-android-validated-20261209-225352` | Passed, exit 0, 7.586 s; reused emulator, installed and launched APK, confirmed foreground and process, captured screenshot, saved Android baseline. |
| status / release | Session `ses-53ca28826de94250be099bb5738a9d77` confirmed currently ready and released without shutdown. |
| `stage2-android-repeat-20261209-225408` | Passed, exit 0, 7.786 s; compatibility unchanged, reused booted emulator, data-preservation indicator true, foreground and process confirmed, screenshot captured. |

Current handoff: Android reservation `ses-eb08e4d45fe143ab94a36a0df061fef3`, emulator-5554; iOS reservation `ses-271b4254bba442a49ae087930006dc9a`, iPhone 17 Pro iOS 26.4, independently checked present-ready at 22:54. Simulator.app opened at user request. Both use the same explicit Sleep Timer build result. Both validation baselines exist. No feature assertions have been performed. Stage 2 was uncommitted at this historical checkpoint.

### Review corrections and acceptance

User reviewed the implementation and authorized committing Stage 2 and moving to Stage 3 design. Corrections: documented removal of the affected stale baseline before rediscovery; compatible minor/patch tool updates and same-runtime build updates; structured lifecycle failures; failed data preservation blocks readiness; early and check-mode service probes; registry-coordinated emulator port reservations; recovery record fallback under settlement lock contention; serialized validation writes; explicit downgrade blocker; actual operation holder in recovery inspection; exact platform-ID contract. Pre-mutation shutdown refusals restore the original reservation state and failure evidence; genuine shutdown failures retain recovery-required state.

The first expanded suite passed 43 tests. Four shutdown-focused tests subsequently passed including two new refusal regressions. Final acceptance checks passed: 45 Stage 2 tests, 35 Stage 1 tests, npm run lint and npx tsc --noEmit (exit 0). Real device installation/repeat evidence predates these review corrections; synthetic regression tests cover the changed behavior. iOS reservation was observed released during review, Android present-ready; historical readiness is not current ownership. No new device mutation was necessary for the review.

## Pilot findings to carry forward

- Sleep Timer implementation run created `CODING_STANDARDS.md`, used 46,852 output tokens and reported 13 permission denials; improve execution permissions and context efficiency without bypassing safety boundaries.
- `yarn.lock` was unexpectedly rewritten and left uncommitted in the Sleep Timer worktree. Do not treat incidental generated changes as feature changes.
- The implementation agent chose no expiration toast despite ambiguity; reserved user-visible decisions should be escalated rather than silently assumed.
- Local environment inspection found Android SDK, ADB, AVD `everyday_api36`, and Xcode. No connected Android hardware was detected. Agent Device and Maestro were not found in PATH at inspection time. Recheck availability when needed.
- Physical Sleep Timer verification still requires background screen-off expiration, pause timing, actual fade evidence and native control overlap inspection. Simulator testing cannot establish all physical hardware behavior.

## Deferred verification gaps

Recorded 2026-12-11 from review `stage4-sleep-timer-review-20261211` (`.development/runs/`, Git-ignored). These 26 Sleep Timer claims are `not_verified` on one or both platforms. That status means they were not checked, not that they failed. The user deferred them; address them in a later pass. Claim IDs refer to that review's `review.json`.

**A. Checkable on simulators with the current runner (15 claims).** Plan through verify-feature, then run a fresh review.

- Interaction only, one run per platform:
  - Set 10, 15, 30 minutes and 1 hour; check toast text and "60 min left" (`sol-e`, `uf4-d`, `rule-9c`). Checks start only: a 10-minute or longer expiry exceeds the 420 s hold budget.
  - The timer ends when a Related Video or Up Next opens, when leaving the Watch page, and when leaving and returning (`rule-4b`, `rule-4c`, `rule-1b`).
  - Replay keeps the timer running (`rule-5a`); the Resume Position is saved at the automatic pause (`rule-6e`).
- Timed, several 5-minute runs per platform (about 30–40 min of device time in total):
  - Expiry while paused: no toast, label returns to Off, Play works normally (`rule-7a`, `rule-7b`, `rule-7c`).
  - Pausing and resuming or re-picking a duration does not shift the end time (`rule-2b`, `rule-3b`). Buffering cannot be forced, so that part stays open.
  - Pausing during the fade (`rule-8b`); label boundaries "5 min left" at 4:01 and "1 min left" under a minute (`rule-9b`).
  - A re-pick followed by a full expiry can exceed the 420 s per-platform hold budget; split it across runs or decide whether to raise the budget.

**B. Needs a framework design change (3 claims).** Unit-test coverage of label rounding, the fade curve and per-update outcomes (`ver-1a`, `ver-1b`, `ver-1c`). Stage 4 deliberately reviews verification runs only. Counting unit tests requires a new evidence type, such as test results tied to the same commit.

**C. Not checkable with current tools (8 claims).**

- Audio fade and volume restore (`sol-c`, `rule-6a`, `rule-6f`, `rule-8a`). These need audio capture; the fade is a declared non-blocking limitation for simulator verification (user decision 2026-12-10).
- Physical device: pauses from notification controls, headphones or a call (`rule-2c`); Android screen-off and background expiry and fade (`ver-2a`, `ver-2b`); Android control overlap (`ver-3a`). No hardware is connected.

**Related findings, not counted above:**

- The Android confirmation toasts (`uf4-b`, `uf4-c`) are `inconclusive`. agent-device truncates the post-pick diff, so the toast was never captured. Fix in verify-feature: take an explicit snapshot or text wait right after toast-producing actions.
- On iOS, ⋮ overlaps the native mute button (`ver-3a`, `failed`). The user decided on 2026-12-11 to keep it as a known finding.

## Open architecture decisions

- ~~Source repository/location and version control for the global framework itself.~~ Decided 2026-12-10: all framework skills and scripts live in this repository for now; moving them to a separate framework repository is a later task, after implementation, review, grilling and verification stages are all complete.
- Project-specific build and simulator configuration location and schema.
- Shared contracts and how components are invoked from CLI and orchestrators.
- ~~Device automation tool choice.~~ Decided 2026-12-10: Agent Device (`agent-device` 0.21.48, provisioned under `~/.development/verify-feature/tools/agent-device-0.21.48/`, not on PATH; pass `--tool`). Stages 3.1–3.2 are built and validated on it. Observed capabilities: structured snapshots, press by ref, label or point, fill, type, text waits, screenshots via platform tools; Android exposes player menus to snapshots, iOS bottom-sheet rows are absent from snapshots and need screenshot-guided interaction. Not supported by the current runner: deterministic long waits, temporal or audio measurement, physical devices. Remaining open: whether to add a second tool for capabilities Agent Device lacks.
- Whether verified flows become durable UI regression tests, and under what conditions.
- Defect repair and release acceptance policy. Decided 2026-12-12 for the pipeline: no automatic repair; failed claims go to the report as decisions. Release acceptance remains open.
- ~~Report format and optional AI authoring.~~ Decided 2026-12-11: HTML report opened automatically, starting with the developer's to-do list; fixed scripts own statuses; an optional AI brief is checked by an independent reviewer. See [generate-report.md](generate-report.md).

## How to resume after losing chat context

1. Read this specification and the latest Git history on `feat/verification-skill`.
2. Find the first stage not accepted in the progress ledger. Read its approved detailed spec, if present.
3. Check actual branch/worktree state and recorded evidence; do not assume a listed proposal was implemented.
4. Continue the current design discussion or approved work only. Ask for explicit approval before beginning any new implementation stage.
5. Update this ledger after each material decision, approval, implementation, verification and commit. Record blockers, deviations, relevant file paths and commit IDs. Keep proposed decisions distinct from approved ones.

## Decision log

- 2026-12-08 — Agreed: separate skills and scripts; independent invocation; combine later using orchestration.
- 2026-12-08 — Agreed: first-run AI discovery and validated persistent deterministic procedures for build and simulator preparation; reuse existing flows first.
- 2026-12-08 — Agreed: feature verification uses spec-driven AI exploration and corner cases, not implementation-derived expectations; evidence preparation includes requirements review and may use subagents.
- 2026-12-08 — Agreed: proceed stage by stage, in a separate branch, with discussion and explicit approval before implementation.
- 2026-12-08 — Documentation checkpoint: record the design and progress so work can resume without chat history. No verification component implementation authorized at this checkpoint.
- 2026-12-09 — Agreed: build storage `.development/build/`; configuration with optional scripts; build mode chosen during discovery; resource-aware parallelism; compatibility checks before AI escalation. Continue design, do not implement yet.
- 2026-12-09 — Agreed: Python stdlib runner, native caches only, approval for missing tool installation, Git-ignored runs, independent platform failure handling, and explicit rediscovery result without AI invocation. Detailed Stage 1 specification drafted for review; no implementation authorization.
- 2026-12-09 — User approved detailed Stage 1 design and final review points, then explicitly authorized implementation. Work exclusively on Stage 1; preserve artifacts, allow safe deterministic fingerprint updates, keep install/launch out of scope, defer framework repository extraction.
- 2026-12-09 — Stage 1 implemented: stdlib runner, tests, skill, and Everyday App config validated for both platforms with real builds. Awaiting user acceptance; Stage 2 not started.

- 2026-12-09 — User confirmed Android installation and basic operation of the latest pre-Sleep-Timer APK, and authorized committing Stage 1 and merging the Sleep Timer branch for subsequent verification.

- 2026-12-09 — Stage 1 committed as `25d3b51`; Sleep Timer merged as `2f1282d`. Post-merge and repeat builds passed both platforms. User requested Stage 2 work; read-only discovery and draft design started, no implementation authorization.

- 2026-12-09 — User agreed with Stage 2 high-level architecture and defaults. Detailed ownership, lifecycle, artifact and readiness contract proposed for review; implementation not started.

- 2026-12-09 — User approved Stage 2 detailed technical design; implement and validate Stage 2 only.

- 2026-12-09 — Stage 2 implemented and validated on real devices. iOS passed, including a data-preserving repeat and an `unchanged` baseline. Android was blocked at install by an existing differently signed `com.everydayapp`; the runner did not uninstall, and resolving it needs user authorization. Final iOS session `ses-271b4254bba442a49ae087930006dc9a` left running. Not committed; Stage 3 not started.

- 2026-12-09 — User removed the incompatible emulator app; Android preparation and deterministic repeat passed, baseline saved. Both local virtual devices ready and reserved. Awaiting Stage 2 review; no Stage 3 implementation.

- User accepted Stage 2 review corrections and authorized its implementation commit, followed by Stage 3 design discussion only.


- 2026-12-11 — Stage 4 accepted and committed (`687f16f`); the iOS ⋮ overlap is kept as a known finding. Deferred verification gaps recorded. Stage 5: three report variants were compared, and the user set the goal that the report shows what the developer must handle manually. A ChatGPT-drafted `generate-report` skill was reviewed in four rounds, accepted after a full AI acceptance run, and committed.

- 2026-12-12 — Stage 6 decisions (user): orchestrator skill plus a stdlib pipeline script (no headless agent launcher); no automatic defect repair; earlier decisions carried to new reviews by claim ID and platform; no grilling or code review in the pipeline. Design proposed in orchestrate.md; implementation not approved.

- 2026-12-12 — Stage 6 visibility (user): every run, including stopped ones, ends with a pipeline report opened in the browser that links the Stage 5 report when it exists; a live terminal status (`pipeline.py watch`) follows the steps as the skill and scripts progress. The pipeline report is the single page that opens, linking to the unchanged Stage 5 report (user agreed). See orchestrate.md.

- 2026-12-12 — Stage 6 token reduction (user: items 5, 4, 3, 2): cache-weighted token accounting and per-objective verify budgets; `verify.py --compact-output`; single-turn `completeIfText` completion; a fresh bridge worker per objective. Offline tests pass; live measurement pending. Replay of known flows not started. See orchestrate.md.

- 2026-12-12 — Live run `sleep-tokens-1212`: about 22,000 cache-weighted tokens and $0.15 per objective with a fresh worker per objective, against about 14,600 and $0.08 before; repeated prompt cache writes dominate. Stopped on the verify budget after 6 objectives; cleanup passed. See orchestrate.md.

- 2026-12-12 — Shared per-platform system prompt for verify workers; live run `sleep-syscache-1212`: -28% tokens and -30% cost against the previous run on the same objectives, about 17,000 tokens and $0.11 per objective. Fixed a Stage 3.4 `check_timing` bug that double-charged sequential waits in one batch. Evidence review exceeded its 30,000 default. See orchestrate.md.

- 2026-12-12 — Measure-only mode added; first complete live Stage 1–5 run `sleep-measure2-1212`: 225,066 cache-weighted tokens, $1.65 (verify 65%, review 24%, report 11%). Fixed a bridge bug that stopped every Stage 5 fallback. Both platforms stopped at `set-5-min` (compound toast-and-playback expectation), so expiry was not reached. See orchestrate.md.

- 2026-12-12 — User decision: implementation is out of the orchestration scope. The pipeline runs build, simulator, verify, cleanup, review, decisions and report on an existing commit (`--from-commit` required); slice 6.2 is withdrawn. `implement-feature` stays a separate skill. See orchestrate.md.

- 2026-12-12 — ChatGPT-hosted run `sleep-chatgpt-1212` finished after two fixes: a one-round correction for invalid review claims, and timing commands no longer counting toward the 10 device actions per objective. 343,345 cache-weighted tokens, $2.68; Stage 5 delivered the deterministic fallback. See orchestrate.md.

- 2026-12-12 — User requirement: Stage 5 produces the human-readable report. The bridge now limits the author's citations, uses Stage 5's one targeted repair and recheck (packet size or reviewer issues) before any fallback. Readable report for `sleep-chatgpt-1212` produced and approved (22,590 tokens). See orchestrate.md.

- 2026-12-13 — Stage 6 acceptance blockers addressed: planning rule for transient feedback (toast checked by text in its own objective), validator rules stated to the evidence reviewer, exact expected list in visual-assertion errors, time budgets measured from the latest resume, fixture note for long expiry runs. Acceptance candidate `stage6-accept3-1212` passed Stages 1–5 unattended with the full plan on both platforms. Acceptance is the user's decision. See orchestrate.md.

- 2026-12-13 — User accepted Stage 6 on acceptance run `stage6-accept3-1212` (commits `81d3249`, `8b88ff6`). Open for later: resume after a hard kill on devices and live carry-forward of a real decision are covered only by synthetic tests.

## Stage 3 restart (2026-12-10)

User requested a complete Stage 3 reset and a new conversation. Stage 1 (25d3b51) and Stage 2 (a914084) remain accepted; all uncommitted Stage 3 changes, including Stage 3-specific modifications to the Stage 2 runner and tests, were archived and removed from active implementation. The old design commit 24c1693 remains in Git history for recoverability, but is superseded and is not authorization to continue. No new implementation or testing until explicit approval of a new design.

Carry forward user constraints, not the previous architecture: quick main-flow functional verification, not exhaustive testing or merely smoke testing; minimum sufficient evidence; shortest representative real duration; at most two attempts total per blocked objective, then stop the affected flow; avoid wasting tokens on troubleshooting, retries, full traces and excessive screenshots; brief results. Keep stages independent, language/framework agnostic, preserve original spec as oracle, and use deterministic tooling where practical. The user reported manually opening videos on iOS works despite previous automation failures; do not assume application defects from automation alone. Agent Device standard Android snapshot helper and iOS XCTest host were previously authorized and provisioned on designated virtual devices; fresh design should decide whether to reuse them. No physical-device use or app changes without authorization.

Historical raw runs, installed tools and simulator reservations are preserved, not reset or erased. Verify present readiness and ownership before any new device work. The abandoned implementation and latest docs are archived at .development/runs/stage3-reset-archive-20261210-120210 (Git ignored). Do not read the old implementation by default; consult specific evidence only if helpful and explicitly relevant. Stage 4 and later remain pending.

### Stage 3.1 implementation / verification checkpoint (2026-12-10)

User explicitly authorized the predefined Sleep Timer on/off scenario only. Minimal interactive runner and scenario implemented; no prior Stage 3 architecture reused. Fresh builds and simulator preparation passed both platforms. Real run `stage31-verify-20261210`: Android passed, iOS blocked at More options after two attempts (possible header overlap); both simulators and automation daemon shut down, reservations released, completion notification requested. Stage 3.1 remains partial and unaccepted; no application fixes, further testing, or commit. See [verify-feature.md](verify-feature.md) for details and next steps. Stage 3.2/3.3 and later stages not authorized.

- 2026-12-10 — Stage 3 completion UX: user requested automatic local HTML results and browser opening after verification/cleanup. Implemented deterministic lightweight summary (`report.html`) and generated it for the existing run without retesting. Detailed Stage 5 report scope unchanged. See [verify-feature.md](verify-feature.md#lightweight-completion-report-2026-12-10).

- 2026-12-10 — iOS-only rerun on HEAD `8544ec3`: prior header overlap blocker resolved; timer activation visually confirmed, but runner deadline expired during evidence inspection before formal completion; cancellation skipped. Cleanup and automatic HTML report completed. See `stage31-ios-rerun-verify-20261210` and detailed Stage 3 spec. Stage 3 remains partially validated.

- 2026-12-10 — User authorized runner corrections following iOS rerun: separate automation/agent deadlines, bounded screenshot-based agent assertions with evidence provenance, and assertion method in HTML. Nine synthetic tests passed; live rerun pending. See detailed Stage 3 spec. No application changes.

- 2026-12-10 — iOS visual-assertion rerun `stage31-ios-visual-verify-20261210` passed all five objectives on attempt 1. Separate deadlines and visual assertion fallback validated in a real run. Cleanup and automatic HTML report succeeded. See Stage 3 spec for details. Android not rerun; broader Stage 3 acceptance remains pending.

- 2026-12-10 — Android rerun `stage31-android-visual-verify-20261210` passed all five objectives at attempt 1 with structured assertions and zero screenshots. Updated runner now validated for the predefined scenario on both platforms. Cleanup and HTML reporting passed; broader Stage 3 acceptance remains pending.

- 2026-12-10 — Stage 3 cleanup extended to quit Simulator.app after iOS verification, when no unrelated iOS work is active. Live GUI cleanup confirmed; no device rerun.

- 2026-12-10 — Stage 3.1 committed as `f440fa8`. User authorized Stage 3.2 using the spec to understand purpose and select the shortest meaningful flow. Planning layer, cache, validation, standalone entry point, runner and report integration implemented. 26 offline tests and four agent-generated planning examples validated; generated Sleep Timer correctly requires expiration, with unsupported long wait/temporal/audio/background observations reported before device work. No live device rerun, no app changes, no commit of Stage 3.2 yet. See [verify-feature.md](verify-feature.md#stage-32--specification-driven-planning-authorized-and-implemented-2026-12-10).

- 2026-12-10 — Stage 3.2 live integration passed Android and iOS (5/5 each, first attempts) with agent-generated v2 plans from actual Sleep Timer spec plus previously authorized activation/cancellation-only scope. Full-purpose expiry plan correctly blocked at preflight. Exact plan snapshots, HTML report scope and cleanup verified; no app changes or rebuild. Stage 3.2 awaits acceptance; full-purpose execution capabilities remain pending.

- 2026-12-10 — Stage 3.2 review corrections: separate malformed-request recovery from actual UI retries and automation budget, explicit missing-context flag diagnostics, ignore agent worktrees, stage only intended files. 30 offline tests passed. No application or device changes.

- 2026-12-10 — Stage 3.2 post-fix validation: `stage32-final-verify-20261210` passed both platforms 5/5 with the corrected protocol (two Android retries from operator input). User required Android timer evidence to match iOS: added `requireVisual` plan field enforced by the runner; `stage32-visual-verify-20261210` passed both platforms 5/5, all first attempts, zero protocol errors, timer states screenshot-verified on both. Tool `INVALID_ARGS` rejections now count as protocol errors, not attempts (offline-validated, 33 tests). No application changes; Stage 3.2 awaits acceptance and commit. See [verify-feature.md](verify-feature.md#stage-32-post-fix-live-reruns-and-cross-platform-visual-evidence-2026-12-10).

- 2026-12-10 — Stage 3.2 acceptance: ChatGPT/Desktop Commander run `stage32-chatgpt-1817-verify` passed Android and iOS 5/5 each on first UI attempts; two tool argument protocol errors recovered without retries. Both timer states visually confirmed on both platforms; simulators shut down, reservations released, Simulator.app quit confirmed, combined HTML report generated and browser opening requested. Verification runtime 246.62 s, exit 0. All 33 offline tests passed again. User authorized Stage 3.2 commit; full expiry execution and later stages remain pending.

- 2026-12-10 — Agreed after Stage 3.2: finish Stage 3 narrowly before Stages 4–6. Replace the generic Stage 3.3 knowledge skill with a small verification notes file; Stage 3.4 limited to deterministic waits for the full Sleep Timer expiry flow; replay optimization deferred until measured. Settle only risky open decisions now; evidence contract, report format, defect policy and regression-test policy wait for the stages that need them.
- 2026-12-10 — Decided: framework lives in this repository for now (separate repository after all stages, including implementation, review and grilling). `implement-feature` skill and `progress.py` reporter copied into `.agents/skills/implement-feature/`. Agent Device recorded as the automation tool.
- 2026-12-10 — Stage 3.3 implemented as verification notes (`.development/verification/notes.md` plus the verify-feature read/update contract), replacing the withdrawn generic knowledge skill. Seeded from Stage 3.2 runs; offline tests pass; first live run with notes pending.
- 2026-12-10 — Stage 3.3 committed as `8630591`. Stage 3.4 design (runner `mark`/`wait-until`, hold budget, timing evidence; full-purpose Sleep Timer flow) proposed in verify-feature.md; awaiting approval and a read-only probe of iOS pause observability, Android screen timeout and fixture remaining time.
- 2026-12-10 — User approved: audio fade is a declared non-blocking limitation for simulator verification; read-only probe approved. Probe `stage34-probe-20261210`: pause observable on both platforms after a controls-reveal tap (iOS centre tap pauses, so tap the edge); no screen timeout in 5–6 min; fixture `PCbRhwkPfrQ` plays, `tyQKxeiz9IA` does not. Cleanup verified. Stage 3.4 implementation awaits approval of the updated design.
- 2026-12-10 — Stage 3.4 implemented (runner mark/wait-until, hold budget, timing evidence, capabilities) with 41 offline tests. Live run `stage34-expiry-verify-20261210` passed the full-purpose Sleep Timer plan on Android and iOS; cleanup verified. Awaiting acceptance and commit. Stage 3 is then complete for simulator scope; physical-device checks remain open.
- 2026-12-11 — User accepted Stage 3.4 after removing the completion-notification row from the HTML report. Stage 3 complete for simulator scope; physical-device checks (screen-off/background, control overlap, audio fade) remain open.
- 2026-12-11 — Stage 4 decisions (user): six statuses (passed, failed, blocked, inconclusive, partial, not_verified with a reason); evidence from named verification runs only; a separate reviewer agent; gaps recorded with proposed follow-ups, never run without approval. Design proposed in review-evidence.md.
- 2026-12-11 — Stage 4 implemented (`review-evidence` skill, 16 tests). Live review `stage4-sleep-timer-review-20261211` by an independent subagent: 50 claims; Verification 3 failed on iOS (⋮ drawn over the native mute button in the inline player), a probable app defect awaiting user decision; the Android toast is inconclusive because of excerpt truncation. Awaiting acceptance.

- 2026-12-12 — User approved all Stage 6 slices. Driver, orchestration skill and synthetic tests implemented; 18 new and 166 existing Python tests, lint and typecheck passed. Sleep Timer live preflight stopped at the dirty-workspace gate, watcher and pipeline report exercised. Real end-to-end acceptance and new-feature agent integration remain pending. No app changes or commit. See orchestrate.md.

- 2026-12-12 — User deferred live device acceptance and separate implementation review/report for Stage 6. Complete Stages 1–5 as one invocable workflow from an existing implementation commit; retain optional implementation-first entry and all original stage contracts. No new device run or separate review launched.
