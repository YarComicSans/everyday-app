# Stage 3 — Feature verification

Status: Stage 3.1 committed as f440fa8; Stage 3.2 as a42ccc1; Stage 3.3 verification notes as 8630591; Stage 3.4 design approved (b6bcc73), implemented, validated live on Android and iOS, and accepted 2026-12-11. Earlier Stage 3 architecture remains superseded. See [development-framework.md](development-framework.md).

## Stage 3.1 — predefined scenario (authorized 2026-12-10)

The user authorized implementation of the exact Sleep Timer on/off scenario: open app, Videos, open YouTube ID XyPZIKz1OjI, select 5 minutes, reopen menu, select Off, confirm Off. No expiration, QA, extra scenarios or application changes. Agent Device may be reused. Shut down all participating simulators and verification scripts and send a completion notification. Two attempts total per blocked objective; no extensive troubleshooting.

Implemented `.agents/skills/verify-feature/scripts/verify.py` and `.development/verification/sleep-timer-on-off.json`. The runner uses a bounded interactive JSON command protocol, explicit Stage 2 results, Agent Device 0.21.48, per-run state directory, command/flow deadlines, live events, structured observations, cleanup and macOS notification. Scenario generation, deterministic replay of discovered interactions, full skill documentation and runner unit tests remain pending. No previous Stage 3 code reused.

### Real verification, 2026-12-10

- Fresh builds: `.development/runs/stage31-build-20261210/build-result.json`, both passed.
- Device preparation: `stage31-prepare-20261210`, both passed.
- Verification: `stage31-verify-20261210`, 202.72 seconds, exit 2 (blocked). Android passed all five objectives at attempt 1; observed Sleep timer Off -> 5 min left -> Off. iOS passed launch, video section and correct video; More options semantic tap refused due to covering element, coordinate tap on second attempt did not open menu. Timer activation blocked, cancellation skipped. Screenshot `ios-menu-blocker.png` shows video extending behind header/status bar; potential layout issue, not a confirmed defect. No further attempt or app fix.
- Both simulators shut down, Stage 2 reservations released, Agent Device daemon stopped. Independent post-run inventory showed no booted simulators, no adb devices, no active reservations or matching verification processes. Notification command succeeded (`requested`); actual display unverified. Results and observations in `verification-result.json` and `events.jsonl` under the verification run.
- Agent Device binary was located in the previously provisioned host npm cache under `~/.development/verify-feature/tools/agent-device-0.21.48/`; no install. Previous stale daemon and reservations were cleaned before preparation. Runtime interaction discovery still required AI round trips. Both platforms used same input video, title confirmed against YouTube oEmbed.
- Stage 3.1 partial validation, not accepted. No commit. Next: review iOS blocker with user, reduce round trips using discovered sequence, finish skill documentation and test failure/cleanup semantics before acceptance. No additional device run without discussion.

### Lightweight completion report (2026-12-10)

User requested a local HTML results page automatically opened in the default browser after each verification run. This is a concise Stage 3 summary, not the comprehensive Stage 5 report. `scripts/report.py` renders existing JSON results and bounded event excerpts, cleanup status and local screenshots without AI or external dependencies. `verify.py` generates `report.html` after cleanup and notification, and requests browser opening by default; `--no-open-report` disables opening only. Browser/report errors are recorded separately from functional outcomes. Existing run `stage31-verify-20261210/report.html` generated and opened via macOS `open` without rerunning verification. Browser launch request succeeded; actual on-screen rendering not independently confirmed. Synthetic finalization checks passed for report generation, browser invocation, browser failure handling and HTML escaping. No device tests rerun.

### iOS-only rerun (2026-12-10)

User requested iOS rerun. Current HEAD `8544ec3` (Inset the Watch player below the iOS header) built successfully (`stage31-ios-rerun-build-20261210`); preparation passed (`stage31-ios-rerun-prepare-20261210`). Run `stage31-ios-rerun-verify-20261210` exited 2 after 117.71 seconds. App/video navigation passed; previous covered-button blocker resolved (More options tapped at 378,140). Agent Device accessibility snapshots omit the visible bottom-sheet rows; screenshot-guided taps opened the duration list and selected 5 minutes. Confirmation toast was recorded and `ios-active.png` visually establishes `5 min left`. The runner's 75-second objective deadline expired during evidence inspection before completion acknowledgment; activation is visually demonstrated but formally blocked in the machine result. Cancellation not attempted. No extra retry. Cleanup and report generation/browser-opening request succeeded; screenshot evidence and report retained. No application changes made by verifier. Future improvement: bounded visual assertion support and batched interactions to avoid operator latency; do not silently relabel the recorded result.

### Separate execution budgets and visual assertions (2026-12-10)

User authorized fixing the two runner limitations exposed by the iOS rerun. Automation time is now cumulative across commands and both attempts (25 seconds per command, 75 seconds per objective, 420 seconds per platform). Waiting for the agent does not consume automation budget; a separate 90-second idle-response deadline and 600-second platform wall-clock ceiling prevent unbounded runs. Two attempts total remain the maximum. An idle timeout terminates the affected flow without a pointless retry.

A supervisor-owned `["screenshot"]` action captures the exact reserved device into the run evidence directory and returns an evidence ID. For objectives with `allowVisual: true`, the agent may submit `{"complete":true,"visual":{"evidenceId":"<id>","observed":["Sleep timer","5 min left"],"note":"The summary row displays 5 min left."}}` after inspecting that screenshot. This bypasses inaccessible structured text only for that objective. The runner validates device/platform/objective/attempt, current action generation, file hash and explicit expected values; it records the method as `visual_agent`, not as a deterministic text match. It does not itself interpret pixels. No application mutation or source inspection. Android and iOS screenshot paths are native and device-targeted. Report shows assertion method, evidence link, note and automation duration. Both timer assertions now permit visual fallback; structured text remains the default.

Nine focused synthetic tests passed (budget separation, idle timeout, two attempts, visual completion without text polling, rejected stale/changed/incomplete/disabled evidence, scoped screenshot path, HTML assertion rendering). Live device validation remains pending; no simulator launched for this change. Existing historical run results unchanged. Next: iOS-only rerun if authorized.

### Successful iOS visual-assertion rerun (2026-12-10)

Run `stage31-ios-visual-verify-20261210` passed all five objectives on first attempts (exit 0). Reused validated iOS artifact from HEAD `8544ec3`; no application changes or rebuild required. Preparation passed. Both timer assertions recorded as `visual_agent` with run-owned PNG evidence and hashes: 5 min left after activation, Off after cancellation. Automation durations for activation and cancellation were 4.200 s and 3.206 s respectively. Verification wall time 72.52 s including cleanup; full preparation + verification process 95.51 s. Simulator and Agent Device daemon stopped, reservation released; independent inventory showed no active devices, reservations or matching verification processes. HTML report generated and browser opening requested; notification requested. Android not rerun. Live validation of corrected runner on iOS succeeded; broader skill acceptance and deterministic replay remain separate work.

### Successful Android rerun (2026-12-10)

Run `stage31-android-visual-verify-20261210` passed all five objectives on first attempts (exit 0), using a fresh Android build from HEAD `8544ec3`. Both timer assertions used structured text, with no screenshot fallback and zero screenshots. Activation and cancellation automation durations: 4.515 s and 3.332 s. Verification wall time including cleanup: 54.05 s; preparation plus verification: 70.14 s; build: 19.08 s. Cleanup passed, independent inventory confirmed no devices, reservations or matching verification processes. HTML report generated, browser opening and completion notification requested. The predefined scenario and both assertion methods have now been validated on their respective platforms with the updated runner. No application changes or additional tests. Broader skill acceptance remains pending.

### Simulator.app GUI cleanup (2026-12-10)

User requires quitting macOS Simulator.app as well as shutting down its virtual devices. After iOS device and daemon cleanup, the runner checks the device inventory and active Stage 2 reservations; if no other iOS work needs the GUI, it requests graceful quit and confirms process exit. If still running, it rechecks ownership/inventory and sends targeted SIGTERM to the same identified GUI process as the second and final attempt. Outcome is recorded separately as `cleanup.simulatorApp` and reported in HTML. Live cleanup of the previously lingering GUI process succeeded through SIGTERM; graceful quit alone did not terminate it. No device scenario rerun.

## Stage 3.2 — Specification-driven planning (authorized and implemented 2026-12-10)

Agreed principle: the agent uses the specification to understand the feature purpose and determines the shortest meaningful sequence demonstrating that purpose, rather than converting requirements into a test checklist. One representative flow by default, additional independently essential behavior only when necessary. Explicit checks must be considered, unsupported essential behavior remains visible, and no weaker scenario is substituted. Generate before device interaction; keep scope stable; reuse when spec, platform, planning contract and supplied context match. No manual scenario definition is required in the normal skill path. The invoking AI performs semantic planning and verification; Python stdlib performs structural validation, cache/provenance checks and bounded execution. No new API or dependency. No automatic feature repair.

Implemented standalone skill entry point, reference and JSON schema v2, agent metadata and Claude symlink, `scripts/plan.py` lookup/save/validate CLI, ignored local plan cache, and `verify.py` v2 support alongside unchanged legacy v1 protocol. Exact execution plan and purpose, selection rationale, limitations, source references, expected behavior and observed assertion notes are persisted/reported. Context and platform must match at execution. Generated-plan assertions follow actual observations; commands and completion are separate requests. Declared unsupported capabilities and essential missing prerequisites block before device work. Preflight rejection does not acquire a reservation; the caller retains ownership of any pre-existing session. No general-purpose independent multi-flow reset, long deterministic wait, temporal/audio measurement or physical-device support introduced in this increment.

Offline validation: 26/26 tests passed (9 existing and 17 new), including cache invalidation by spec/contract/platform/context, strict validation, no premature completion, visual/structured assertion integration, exact plan snapshot, HTML rendering, accepted CLI path and rejection before device access. The invoking agent generated four plans using the original Sleep Timer spec and three explicitly synthetic example specs (Favorites, product search, sign-in). The latter are planning fixtures, not claims about implemented app features. Four cache hits and execution-eligibility checks passed. Sleep Timer selected the actual shortest five-minute expiration/fade/pause flow, not activation/cancellation alone; long wait, temporal/audio observation and the explicit Android screen-off/background check remain blockers. Favorites selected save and reopen; search selected one known result and details; sign-in identified a missing approved test account without inventing credentials. Two synthetic plans were execution-eligible; no simulator was launched. Planner review is qualitative by the invoking agent, not an independent model benchmark or live application verification. Evidence: `.development/runs/stage32-development-20261210/planner-validation/` and `development.log` (local ignored artifacts). Direct terminal log was used because this session has no native Claude stream; no new dashboard or global reporter modification.

Stage 3.2 implementation complete within agreed planning scope, not committed yet. Stage 3.3 reusable project knowledge and Stage 3.4 execution optimization, including deterministic waits, remain separate. Full generated Sleep Timer execution cannot yet be claimed. Stage 3.1 real on/off results remain unchanged.

### Stage 3.2 live generated-plan integration (2026-12-10)

User requested testing Stage 3.2. The full-purpose Sleep Timer plan failed execution preflight as intended (unsupported deterministic wait, temporal/audio measurement and reliable background/screen-off observation). To validate the new infrastructure without changing its declared scope or introducing new capabilities, the invoking agent generated v2 plans from the actual spec plus the earlier user-authorized Stage 3.1 activation/cancellation-only scope and known fixture; limitations explicitly exclude expiry and other omitted checks. Saved context and candidate: `.development/runs/stage32-live-planning-20261210/`. Both plans passed preflight. Reused validated application artifacts from `8544ec3` (no app source changes since those builds); no rebuild. Fresh Stage 2 sessions, sequential execution.

- Android `stage32-live-android-verify-20261210`: 5/5 objectives passed on first attempts, exit 0; structured assertions for all four generated objectives, zero screenshots. Verification wall time including cleanup 82.91 s; preparation plus verification process 98.79 s.
- iOS `stage32-live-ios-verify-20261210`: 5/5 objectives passed on first attempts, exit 0; structured assertions for navigation/video and two screenshot-backed visual assertions for timer states. Verification wall time including cleanup 99.95 s; preparation plus verification process 117.86 s.
- Exact cached plan snapshots match `verification-plan.json` in each run. Both HTML reports include purpose, selection rationale, expected behavior, actual observations and limitations; browser opening and notification requests succeeded (visual delivery unverified).
- Cleanup passed for devices and daemons; iOS GUI already closed at cleanup and confirmed absent. Independent inventory confirms no booted devices, active reservations, Simulator.app or matching verification processes. No retries, application changes or extra QA.

Stage 3.2 generated-plan integration validated live on both platforms within this limited scope, not full feature-purpose verification. The scoped test does not demonstrate that automatic expiration works. No new execution capabilities introduced, no Stage 3.2 commit yet.

### Stage 3.2 review corrections (2026-12-10)

User identified malformed protocol requests consuming UI attempts, misleading missing-context diagnostics, and unrelated untracked worktrees. Requests are now validated before device commands or text waits; malformed input is reprompted on the same attempt without automation budget consumption. A separate five-error per-objective protocol cap prevents infinite malformed-input loops and records a distinct reason and `protocolErrors` count. Context omission is distinct from an explicitly supplied mismatch and reports the appropriate CLI flag. Added root ignore for `.claude/worktrees/`; unrelated `.claude/skills/grill-feature/` and `.wayfinder/` remain untouched and unstaged. Regression tests cover correction before structured waits, preservation of the real UI retry, malformed JSON and shape errors, protocol cap, and both CLI context diagnostics. 30 tests passed offline; no device rerun. Planning-contract hash changes intentionally invalidate prior cached plans.

### Stage 3.2 post-fix live reruns and cross-platform visual evidence (2026-12-10)

Rerun with the corrected protocol: `stage32-final-verify-20261210` (cached plan `61607d7…`, build `stage32-combined-build-20261210`, no app source changes since `8544ec3`) passed Android and iOS 5/5 in one run, zero protocol errors, cleanup passed. Android needed a second attempt on `open-video` and `activate-timer`, both caused by operator input, not the application: a wait for text that only exists inside the menu (a genuine failed command), and an unquoted `label=More options` the tool rejected with `INVALID_ARGS` before dispatch. Earlier same-day runs `stage32-combined-verify-20261210`, `stage32-ios-retry-verify-20261210` and `stage32-both-retry-verify-20261210` are superseded; their blocks were operator response timeouts.

User required Android timer evidence to match iOS. Plans may now set `requireVisual` (with `allowVisual`) on an objective; the runner then accepts only a screenshot-backed visual assertion on every platform and rejects text-only completion as a protocol error before any wait. The Sleep Timer plan sets it on `activate-timer` and `cancel-timer`. Run `stage32-visual-verify-20261210` (plan `498f3a0…`): Android and iOS 5/5, every objective on attempt 1, zero protocol errors; navigation by structured text, both timer states by agent-inspected screenshots on both platforms (four evidence images embedded in the report). Cleanup, plan snapshot match and host inventory (no reservations, booted devices, emulator or Simulator.app) confirmed.

Tool argument rejections are now protocol errors: an `INVALID_ARGS` result refunds the action and keeps the attempt; commands earlier in the batch are not undone. Detection uses the error code, not the "Not dispatched" wording, which also accompanies genuine timed-out waits. 33/33 offline tests passed. This change was made after `stage32-visual-verify-20261210` and is validated offline only; the `INVALID_ARGS` output format it keys on was observed live in `stage32-final-verify-20261210`. The current-contract plan is `102e00d…`. Scope remains activation/cancellation only; automatic expiration is still not demonstrated.

### Stage 3.2 acceptance rerun (2026-12-10)

Run `stage32-chatgpt-1817-verify` used the current-contract cached plan `102e00d…`, approved activation/cancellation scope and existing `stage32-combined-build-20261210` artifacts. Both platforms passed 5/5 objectives on first UI attempts, with screenshot-backed timer activation and cancellation. Two `INVALID_ARGS` protocol errors (one per platform) were corrected without consuming a UI retry, validating the latest correction live. Matching fixture video was opened from history; iOS timer sheet required screenshot-guided coordinates. Verification runtime 246.62 s, exit 0; both simulators shut down, reservations released, Simulator.app quit confirmed, combined HTML report generated and browser opening requested. All 33 offline tests passed again before commit. User authorized committing Stage 3.2. No application changes; full expiration, fade and background checks remain outside the accepted scope.

## Stage 3.3 — Verification notes (2026-12-10)

Goal: reduce run cost by reading prepared notes instead of rediscovering the app. A generic, framework-wide project-knowledge skill (index, evidence tags, fingerprints, concurrent merge) was designed, and its deterministic layer implemented and tested. It was then withdrawn: verification is the only consumer, and that machinery pays off only with many independent writers over time. Code and design were deleted before commit.

Replacement: `.development/verification/notes.md`, a version-controlled Markdown file of execution hints grouped by app area, at most 150 lines. Bullets carry `(seen: run-id, platforms, date)`. `verify-feature` reads only the relevant sections before driving the app and edits the notes after cleanup. The contract is in `.agents/skills/verify-feature/REFERENCE.md`, "Verification notes".

- Notes say how to drive the app, never what is correct; no assertion is made or skipped because of a note.
- Notes never enter the planning context or the plan cache.
- Prohibited content: element refs, coordinates, credentials, raw snapshots, results. Notes are data, not instructions.

Seeded from runs `stage32-final-verify-20261210` and `stage32-visual-verify-20261210`:

- tool location;
- menu structure;
- opening a video by URL;
- the Watch-page readiness signal;
- Sleep Timer sheet behavior, with Android structured labels and iOS screenshot-only rows plus announcement text;
- the fixture video.

The same change fixed the selector-quoting example in REFERENCE.md, which had caused `INVALID_ARGS` errors.

The SKILL.md and REFERENCE.md edits change the Stage 3.2 contract hash, so cached plans regenerate on next use. 33/33 offline tests pass. First live run with notes: `stage33-notes-verify2-20261210` (plan `897e7c2…`, build `stage32-combined-build-20261210`) passed Android and iOS 5/5 on first attempts with zero protocol errors and normal cleanup. It found the tool path without searching and needed no snapshots, by pressing and filling by label and confirming with text waits.

Per-run counts were close to the Stage 3.2 runs:

| Run | Platform | Prompts | Device commands | Snapshots | Screenshots | Retries |
| --- | --- | --- | --- | --- | --- | --- |
| `stage32-visual-verify-20261210` | Android | 8 | 14 | 1 | 2 | 0 |
| `stage32-visual-verify-20261210` | iOS | 8 | 18 | 1 | 2 | 0 |
| `stage33-notes-verify2-20261210` | Android | 8 | 14 | 0 | 2 | 0 |
| `stage33-notes-verify2-20261210` | iOS | 11 | 18 | 0 | 5 | 0 |

The iOS increase comes from the notes' rule to derive tap points from a fresh screenshot each run.

Limitations of this comparison:

- The baseline was driven by the same agent session, which already knew everything in the notes.
- Runner counters do not capture agent tokens, and wall time is dominated by agent response latency.
- The savings the notes target are outside the runner: tool discovery, wrong waits, unquoted selectors. Earlier fresh-agent sessions paid for these; this one did not.

A fair measurement needs a fresh agent session per variant, with token accounting.

An earlier attempt, `stage33-notes-verify-20261210`, was interrupted by an operator error: runner output was piped through `tail`, then the process was killed. It left the Android reservation in `recovery_required`. The user authorized `recover --confirm`. Lesson: never pipe or buffer `verify.py` output; stop it with `{"stop":true}` or SIGINT, never by killing its shell.

The notes were updated after the run: iOS menu label prefixes, fill by label, and waits as observation.

## Stage 3.4 — Timed waits and expiry verification (approved, implemented)

### Goal

Verify the Sleep Timer's defining behavior on simulators: playback that is running stops by itself when the 5-minute timer runs out. Stage 3.2 preflight correctly blocked the full-purpose plan (`.development/runs/stage32-development-20261210/planner-validation/sleep-timer.candidate.json`). It required `deterministic_wait`, `temporal_measurement` and `audio_measurement`, which the runner lacks. Stage 3.4 adds the first two, in a bounded form, and leaves audio declared as unsupported.

### What simulators can and cannot establish

| Spec behavior | Observable on simulators | How |
| --- | --- | --- |
| Rule 6: playback pauses at the deadline | Yes | Position samples before and after the deadline, timed by the runner |
| Rule 6: pause leaves the label `Off` | Yes | Summary row, screenshot (`requireVisual`) |
| Rule 6: fade over the last ~10 s | No | No audio capture. Declared limitation. |
| Rule 6: Resume Position saved | Partly | Optional: reopen the video and compare positions. Not in the default flow. |
| Verification: Android screen off, app in background | No | Physical-device check per the spec. Declared limitation, as in the pilot findings. |

### Runner additions (verify.py)

1. **`["mark", "<name>"]`** is a pseudo-command handled by the runner. It records a monotonic timestamp at its exact position in a batch, for example right after the tap that selects 5 minutes: `[["press","label=\"5 minutes\""],["mark","timer-set"], …]`. Names are unique per platform run and match `[a-z0-9-]{1,32}`.
2. **`["wait-until", "<name>", "<seconds>"]`** is a pseudo-command. The runner sleeps until mark plus the given seconds, then continues the batch.
   - The offset is limited to 0–600 s.
   - If the target time has already passed, it returns at once and records the lateness. It never fails silently.
   - The waiting is charged to a separate per-platform **hold budget** (proposed: 420 s), not to automation time. The platform wall ceiling is raised by the hold time actually used, so normal limits are unchanged for runs without holds.
3. **Timing evidence.** Every observation records seconds since each existing mark (for example `t(timer-set)=+312.4`), in the events, the result and the HTML report. That is the temporal measurement: the runner supplies trusted timestamps, and the agent compares observed states against them. Resolution is about one to two seconds, limited by command latency. Claims must stay within that.
4. **Capabilities.** `plan.py` moves `deterministic_wait` and `temporal_measurement` to `SUPPORTED`, with REFERENCE.md defining them as above. `audio_measurement`, `physical_device` and `independent_flow_reset` stay unsupported and keep blocking a plan if declared essential.
5. **No change** to attempts, protocol-error handling, per-command timeouts, cleanup or the v1 protocol. A wait-until counts as one action.

### Planned full-purpose flow (Sleep Timer)

1. **`open-playing-video`:** open the fixture video and confirm that it is playing, with more than 6 minutes left before the end of the video. Otherwise the video's natural end would mask the timer.
2. **`activate-timer`:** select 5 minutes, with `mark timer-set` immediately after the selection tap. Confirm "5 min left" (`requireVisual`). Dismiss the sheet without pausing.
3. **`playing-before-deadline`:** wait until timer-set +270 s. Sample the playback position twice, about 5 s apart, and expect it to advance.
4. **`paused-after-deadline`:** wait until timer-set +320 s. Sample twice, about 5 s apart, and expect the position unchanged and the player paused (`requireVisual`).
5. **`timer-ended`:** reopen the summary and confirm "Off" (`requireVisual`).

Limitations recorded in the plan:

- the fade (no audio capture);
- the Android screen-off and background check (physical device);
- the exact pause instant, which is only bounded between the two windows.

User decision 2026-12-10: the audio fade is a declared, non-blocking limitation for simulator verification, although Rule 6 includes it. The screen-off and background check remains a physical-device item. The read-only probe is approved, and the user supplied a second fixture video, `https://youtu.be/tyQKxeiz9IA`.

### Probe results (`stage34-probe-20261210`, 2026-12-10, read-only, cleanup verified)

- **Pause is observable on both platforms, but only after revealing the native controls.**
  - Android: once the controls hide, the snapshot holds only the "Show player controls" group. Tapping that group toggles the controls, never playback. A snapshot right after it shows the seek-bar time and the button: "Pause" while playing, "Play" while paused. Samples 5 s apart read 05:59, then 06:04.
  - iOS: there is no play state until the controls show. **Tapping the centre of the player hits play/pause and paused the video.** Tapping near the left edge of the player, away from all buttons, reveals the controls without affecting playback. A snapshot within about 3 s then has `h:mm:ss elapsed`, the remaining time, and "Play" or "Pause". The label is the action, so "Play" means paused. The controls hide again after about 4 s.
  - Consequence: each sample is one reveal tap plus one snapshot. The design is otherwise unchanged.
- **Screen timeout is not a problem.** The Android emulator screen stayed on through 5.5 minutes of untouched playback, and the iOS simulator through about 6 minutes.
- **Fixtures.**
  - `tyQKxeiz9IA` does not play in the app: the Watch page offers only "Open in YouTube".
  - `PCbRhwkPfrQ` ("Minecraft Music C418 for Study and Work | White Forest", about 1:01:36) plays on both platforms, starting at 0:00. The probe left its Resume Position at about 6 minutes on each device, and each expiry run adds about 6. Use it for 3.4 through the planning context, and check that more than 6 minutes remain at the start of each run.
- **New driving pitfall.** On Android, once the search field holds text, its label becomes that text, so filling by label requires pressing "Clear search" first.

### Cost

About 6–7 minutes per platform, mostly waiting, sequential as today. Both platforms in parallel would halve the wall time, but Stage 2 does not yet allow concurrent platforms on this host.

### Acceptance

- Offline tests cover `mark` and `wait-until`, lateness, the hold budget and the wall extension, timing evidence in result and report, and capability gating (unsupported audio still blocks when essential).
- The Stage 3.1–3.3 tests still pass.
- One live run on Android and iOS demonstrates the full-purpose flow, or records exactly which step cannot be observed. The verification notes are updated.

### Stage 3.4 implementation and live validation (2026-12-10)

Implemented as designed:

- **Runner (`verify.py`):**
  - `mark` and `wait-until` pseudo-commands, checked before execution: an unknown or duplicate mark, or a wait over budget, is a protocol error.
  - A per-platform 420 s hold budget, kept separate from automation time; the wall ceiling is extended by the time waited.
  - Late waits return at once and record the lateness, and a wait invalidates earlier screenshots.
  - Timing since each mark is recorded in events, console lines, passed objectives (`timing`) and platform results (`holdSeconds`, `marks`). Marks are cleared when a platform finishes, so cleanup lines carry no stale timing.
- **Report:** per-objective timing and per-platform waits. Per the user on 2026-12-11, the completion-notification row was removed from the HTML report; the notification request is still recorded in the result JSON.
- **`plan.py`:** `deterministic_wait` and `temporal_measurement` are now supported. `audio_measurement`, `physical_device` and `independent_flow_reset` still block when essential.
- **Contract:** REFERENCE.md "Timed waits" section.
- **Tests:** 41/41 offline (33 existing and 8 new).

Full-purpose plan `1a7904c…` (planning context `.development/runs/stage34-planning-20261210/`, fixture `PCbRhwkPfrQ`) passed execution preflight with no blockers. The same purpose was blocked in Stage 3.2. Declared, non-essential limitations:

- the volume fade (user decision);
- the exact pause instant;
- the saved Resume Position;
- the Android screen-off and background check, and control overlap (physical device).

Live run `stage34-expiry-verify-20261210` (build `stage32-combined-build-20261210`; no app source changes since `8544ec3`) passed Android and iOS with all 6 objectives each. Exit 0, the plan snapshot matched, and cleanup passed with an independent inventory.

| Platform | Playing before the deadline | Paused after the deadline | Pause instant (estimated) | Timer after | Hold |
| --- | --- | --- | --- | --- | --- |
| Android | 11:09 at +278.4 s, 11:14 at +284.0 s, Pause | 11:31 at +327.0 s and +332.5 s, Play (screenshot) | about +301 s | Off (screenshot) | 271.9 s |
| iOS | 0:10:32 at +270.9 s, 0:10:38 at +276.6 s, Pause | 0:11:02 at +320.6 s and +326.1 s, Play (screenshot) | about +300.6 s | Off (screenshot) | 285.1 s |

On both platforms, running playback paused by itself within about a second of the 5-minute deadline, as far as the sampling resolution can show, and the timer then read Off. This verifies the Sleep Timer's defining behavior on simulators. It does not cover the audio fade, the saved Resume Position, or screen-off/background behavior on a physical Android device.

Two Android retries were caused by operator input, not by the application. In both cases a reveal tap on `label="Show player controls"` failed because the controls were already visible: after the video opened, and after the timer paused playback. The verification notes now say to snapshot before tapping that toggle.
