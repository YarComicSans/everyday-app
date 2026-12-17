# Stage 6 — Orchestration (`orchestrate-feature`)

Status: all three slices approved by the user and implemented 2026-12-12; synthetic validation passed; live end-to-end acceptance and separate implementation review deferred by the user. See [development-framework.md](development-framework.md).

## Purpose

Run the whole framework unattended from an approved feature spec to an opened report. The developer starts one run and reads the report at the end to see what they have to handle themselves. Stage 6 connects the existing stages through their explicit file contracts. It adds no verification, review or report logic of its own, and it never changes a stage's result.

## Decisions (user, 2026-12-12)

1. **Driver:** an orchestrator skill plus a fixed stdlib script. The agent runs the loop; the script owns the run state. No headless agent launcher, so the framework stays tool-agnostic (Claude and ChatGPT/Desktop Commander runs have both been accepted).
2. **Defect repair:** none automatic. Failed claims go to the report as decisions for the developer.
3. **Decisions carry-forward:** earlier user decisions are re-bound to a new review by claim ID (and platform, which the decisions contract requires).
4. **Scope:** no grilling and no code review in the pipeline. Grilling stays a human step before it; the pipeline's input is an approved spec.

## Components

### `scripts/pipeline.py` (Python stdlib only, no model calls)

Owns `.development/runs/<pipeline-id>/pipeline.json`: spec path and hash, platforms, every step's status, inputs, outputs, hashes, timings and stop reason.

- `init --spec SPEC --platform PLATFORMS [--pipeline-id ID] [--from-commit SHA]` creates the run. `--from-commit` skips implementation (used by slice 6.1).
- `next --pipeline-id ID --owner OWNER` prints the next step as JSON: step name, the exact command or skill call, and its inputs filled from earlier outputs. It never guesses "the latest" artifact.
- `record --pipeline-id ID --owner OWNER --step STEP --ticket TICKET --result FILE` checks the step's output before advancing: files exist, schema and hashes match, all verify runs come from the same build, decisions are bound to the current review hash. A failed check leaves the step unrecorded.
- `status` and `resume` report progress and continue from the first step that has not passed. A passed step with unchanged inputs is skipped.
- A lock prevents two orchestrators on one pipeline ID. Execution events go to the same event format `progress.py` reads.

### `orchestrate-feature` skill

The agent loops `next` → do the step → `record`. AI steps (implement, verify, review, report author, report reviewer) go to fresh subagents with compact handoffs, never the chat history. Roles stay separate: the implementer never reviews its own evidence, and the review and report reviewers are independent as their stages already require.

## Steps

| # | Step | Input → output | Bounded recovery |
| --- | --- | --- | --- |
| 1 | implement-feature | spec → branch, commit SHA, status, edge-case handoff | None. Status other than complete stops the pipeline. |
| 2 | build_runner | commit → `build-result.json` | `rediscovery_required`: prepare-build discovery once, then one retry. |
| 3 | simulator_runner | build result → `simulator-result.json` | Same as step 2. `install_signature_conflict` stops for a human; never uninstall. |
| 4 | verify-feature | spec, sessions, handoff → run IDs | The existing two-attempt rule per objective. |
| 5 | cleanup | sessions → released, shut down, Simulator.app quit | Always runs after steps 3–4, including after failures and interrupts. |
| 6 | review-evidence | spec, exact run IDs → `review.json` | None. |
| 7 | decisions carry-forward | ledger, `review.json` → `decisions.json` | Deterministic, part of `pipeline.py`. |
| 8 | generate-report | review, decisions → validated HTML, opened | The existing single repair, then fallback. |

Notes:
- Build from the implementation commit and record its SHA, so the report can name the verified commit.
- Platforms run in the order and parallelism their configs allow (sequential for Everyday App).
- The edge-case handoff from step 1 is a supplement to the spec, never a replacement for it as the oracle.

## Decisions carry-forward

- Ledger: `.development/decisions/<feature-slug>.json`, entries in the generate-report decisions format without `reviewSha256`, keyed by claim ID and platform. Only the user adds entries; the orchestrator never writes a decision.
- Step 7 copies every entry whose claim ID and platform exist in the new review, binds the file to the review hash, and lists entries that matched nothing in `pipeline.json`. Results without a decision follow the report's normal routing ("Decisions needed" for failed results).
- Known risk of matching by ID only: if a claim's wording changes under the same ID, the old decision still applies. The report's independent reviewer sees the decision source and can flag a mismatch as an advisory.

## Budgets and stopping

- Each step has a time and token budget; the run has a total cap. Exceeding a budget stops the pipeline with the reason recorded; no automatic retry.
- A stopped run still ends with the pipeline report and the browser opening (below). The stop reason and the `resume` command are at the top.

## What the developer sees (user decision, 2026-12-12)

### Pipeline report, every run

Every run ends with `pipeline.py report`, which writes `.development/runs/<pipeline-id>/pipeline-report.html` and opens it in the default browser, whether the run finished, stopped or was interrupted. It is the single page that opens; the developer reaches the Stage 5 to-do list through its link. Decided 2026-12-12 so the accepted Stage 5 renderer and its byte-for-byte validation stay unchanged. Fixed stdlib renderer, no model, no network, built only from `pipeline.json`.

1. **Outcome:** finished, stopped or interrupted; the commit verified; for a stop, the step, the reason and the next action (for example "uninstall the differently signed app, then `pipeline.py resume --pipeline-id ID`").
2. **Feature report:** when step 8 produced it, a prominent link to the Stage 5 report and its "Your attention" counts. The Stage 5 report itself is unchanged, so its byte-for-byte validation still holds.
3. **How the run went:** one row per step with status, duration, tokens (where measurable), recoveries used (rediscovery, retries, protocol errors), and links to that step's own outputs: build result, simulator result, verify-feature completion report, `review.json`, `decisions.json`. Carried and unmatched decisions are listed.
4. **Cleanup:** reservations released, simulators shut down, Simulator.app quit, or what was left running and why.

### Live terminal status

- Every step writes events to `.development/runs/<pipeline-id>/events.jsonl`: `pipeline.py` for step start, end and checks; the runners forward their existing events (build, simulator, verify.py) with the step name added; AI steps report start and end through `next` and `record`.
- `pipeline.py watch --pipeline-id ID` follows that file and prints one compact line per change: step, state, elapsed time, and the runner's current activity (for example `4/8 verify  ios  objective 3/5  attempt 1  02:41`). It ends with the final outcome and the report path. No percentages are invented.
- `init` prints the `watch` command. With `--open-terminal` it opens a Terminal window running it (macOS, `osascript`), so the developer sees progress without starting anything. The default is off, because the orchestrating agent may already run inside a terminal.
- `watch` is read-only: closing it never affects the run.

## Slices

1. **6.1:** `pipeline.py` (including `report` and `watch`) and steps 2–8 from an existing commit (`--from-commit`). Validate end to end on Sleep Timer.
2. **6.2:** add implement-feature in front. Validate on a small new spec.
3. **6.3:** recovery paths (rediscovery, interrupted run plus `resume`, guaranteed cleanup) and decisions carry-forward.

All three slices were explicitly approved by the user before implementation. Live acceptance tests and the separate Stage 6 review are deferred, not removed from the acceptance criteria.

## Acceptance criteria (complete Stage 6)

- One unattended run from an approved spec to an opened, validated report, with no human input.
- The pipeline report opens after every run, including stopped and interrupted ones, and names the stop reason and next action.
- `watch` shows each step's progress live and ends with the outcome.
- A run killed mid-step finishes with `resume`, reusing passed steps.
- After every run, including stopped ones, no reservation is held and simulators are shut down.
- Carried decisions appear in the report under their recorded disposition.
- Per-step and total tokens and times are recorded.
- Synthetic stdlib tests cover the state machine, `record` checks, resume, locking and carry-forward.

## Open items

- Whether to add a second automation tool for capabilities Agent Device lacks (unchanged from the framework spec).


## Implementation checkpoint — 2026-12-12

- Driver and skill: `.agents/skills/orchestrate-feature/`; discovery symlink in `.claude/skills/`. No changes to Stage 1–5 scripts or app source.
- Slice 6.1: persistent state, explicit stage descriptors/tickets and artifact validation, supervised subprocess execution, read-only watcher and pipeline HTML. Slice 6.2: branch/commit/spec-bound implementation handoff, optional explicit worktree. Slice 6.3: bounded rediscovery, ownership/locking, interruption/resume, scoped cleanup and decision carry-forward. Verification planning is preflighted before simulator preparation using Stage 3's existing plan contract.
- A passed pipeline step means its stage completed with a valid artifact; a blocked verification or failed evidence claim is not a passed feature. Decisions targeting now-passed claims are listed as unmatched to satisfy the existing Stage 5 contract.
- Implementation choices: require a clean selected commit checkout by default; permit only hashed stage-owned config changes from recorded rediscovery. Do not switch, reset, stash, uninstall or bootstrap native projects. Preserve uncommitted user files. Default per-step time/token limits are in `pipeline.py`; hard AI-token enforcement depends on the host. A hard kill requires explicit recovery; GUI cleanup must leave unrelated work alone.
- Validation: 18 Stage 6 synthetic tests (including existing Stage 4/5 scripts with synthetic evidence), 166 existing Python tests, application lint and TypeScript check passed. The real `stage6-sleep-preflight` run opened/requested the Terminal watcher and stopped at the dirty-workspace build gate; resume repeated that gate without mutating user files. Pipeline report generated and browser opening requested. No real build/device verification or fresh independent agent review completed; small-new-feature acceptance and hard-kill device recovery remain unvalidated.
- No commit of Stage 6 changes; acceptance pending.

## Normal entry point — Stages 1–5

Invoke the `orchestrate-feature` skill with the approved feature spec, requested
platforms and an explicit existing implementation commit. For example, in
Claude Code:

```text
/orchestrate-feature docs/specs/sleep-timer.md --platform all --from-commit HEAD
```

Use HEAD only when it is the intended implementation checkout. The skill owns
the loop from Stage 1 build preparation through Stage 5 report generation.
Simulator preparation, verification, evidence review and feature reporting
remain wired into the normal workflow. The optional implementation-first
entry point omits the commit argument. Do not confuse a separate review of
Stage 6 itself with Stage 4 evidence review during a normal feature run.

User decision 2026-12-12: defer live device acceptance and the separate
implementation review/report for Stage 6. Do not perform those checks now;
retain their pending status rather than claiming completion of live acceptance.

## Optional host compatibility adapter

The GPT-controlled host cannot launch independent native subagents. The
driver's automatic `advance` command runs deterministic steps until an AI
handoff, and `record --advance` resumes it. The optional
`local_agent_bridge.py` provides a foreground orchestration loop for an
explicitly authorized external local runtime. The existing driver and
native-delegation path remain provider-neutral and unchanged. This is an
opt-in extension to the original no-headless-launcher design, not an automatic
provider switch. Only Claude Code is currently detected locally; no Codex
runtime or GPT subagent mechanism was detected. Separate fresh worker
sessions preserve role boundaries; provider/tool permissions are not bypassed.
Provider costs and actual returned token usage are tracked where available,
not guaranteed in-flight. No live provider run is claimed until explicitly
authorized and observed.

### Claude bridge corrective checkpoint (2026-12-12)

- The first authorized live worker failed at planning: tool permission denials,
  85,069 measured tokens against a 15,000-token budget, and a worker log colliding
  with the planning handoff. The stopped run remains intact; do not retry it
  automatically.
- Python now executes the fixed planning/review/report scripts; compact workers
  return JSON rather than driving those scripts with shell tools. The device
  worker uses a private MCP transport restricted to the issued verifier and
  exact screenshot evidence. No global permission changes or budget increases.
- Worker files are isolated by run and role, with exclusive creation. Returned
  token and cost telemetry is preserved even for failed workers.
- Validation: 30/30 orchestration/bridge unit tests passed. Separate real Claude
  planning-only smoke passed in 7,401 tokens and saved an executable, validated
  plan; real Claude synthetic MCP exchange passed with no permission denials
  (8,163 tokens). No device run or complete pipeline acceptance in this fix.
  Live multi-objective verification token use still needs measurement.

### Context boundary requirement

Every AI stage/role starts with a fresh conversation window. Discard the
completed worker context after exit; keep validated results, explicit
provenance, budget accounting and evidence on disk. The next role receives
only its contract and required artifact data, not preceding conversations.
Local Claude workers use unique session UUIDs, no session persistence and
process-scoped auto-memory disablement. Existing project instructions and
permissions are unchanged. Log worker context start/closure and verify
session identity when reported. Deterministic stages require no model
context. The pipeline's token totals remain cumulative; stage isolation
does not address within-stage context growth by itself.

### Per-platform context isolation

Android and iOS verification use distinct fresh local worker sessions against
one unchanged supervised verification run. The bridge-owned broker holds the
runner streams across the transition, scopes observation and screenshot access
to the current platform, revokes the preceding capability, and advances only
at the runner's actual next-platform start. The existing plan, runner timeouts,
result and cleanup contract remain intact. The next platform receives the
remaining token/time allowance; no budget reset occurs. Returned worker usage
is recorded after the supervisor releases the pipeline lock. An early worker
exit or exhausted budget stops execution. Synthetic two-platform, single-platform,
access-isolation and budget tests passed; real device acceptance is pending.

## Token reduction (2026-12-12)

Measured problem: in live run `stage6-sleep-live-1212` the verify worker used 315,800 tokens in 17 turns against a 30,000 budget and finished 4 of 7 objectives on Android. Of that, 285,902 were cache reads and about 2,900 output: each turn re-read a context that grew to about 27k. Exchanges could carry up to 24,000 characters of observations. Cost was $0.33. Standalone Stage 3 was never token-measured (see verify-feature.md), so the pipeline exposed the cost rather than adding it.

User decision: implement items 5, 4, 3 and 2 of the proposed list; replay of known flows (item 1) and a cheaper verification model (item 6) are not part of this change.

- **5. Accounting and budgets.** Tokens are cache-weighted: input, cache writes and output in full, cache reads at 10%. On that basis the run above is 58,489. Raw counts stay in worker logs and events. A default verify budget becomes objectives × platforms × 8,000 when the plan is accepted; explicit budgets are kept. The figure is provisional.
- **4. Compact observations.** `verify.py --compact-output` (passed by the pipeline) shows repeated snapshots as changed lines only and caps excerpts (3,000 / 1,500 characters). Exact line comparison keeps omitted refs valid; renumbered refs fall back to the full snapshot. `events.jsonl` and Stage 4 are unchanged. The transport cap per exchange drops from 24,000 to 10,000 characters.
- **3. Single-turn text objectives.** New request `{"commands":[...],"completeIfText":true}`: the runner's own text waits are the assertion (`structured_text`, `singleTurn: true`). If text is missing, the same attempt continues; nothing fails. Two-attempt and action limits unchanged (waits count as actions).
- **2. Fresh worker per objective.** The bridge's context boundary now applies at every new objective, not only at the platform switch. One runner throughout; the new worker gets a state handoff from runner output (finished objectives, last snapshot) and only the remaining budget.

Tests: 42 orchestration tests (5 new) and 52 verify-feature tests (11 new) pass; Stage 1, 2, 4 and 5 suites unchanged and passing. No live run yet: the effect on a full Sleep Timer run is not measured, and the 90 s operator timeout at each objective boundary is untested on devices.

### Live measurement `sleep-tokens-1212` (2026-12-12)

Sleep Timer from HEAD `2a10e11`, both platforms, Claude bridge, $6 cost cap. Build 43 s and simulator 34 s passed; the plan worker used 7,903 tokens. The verify budget was sized to 112,000 (7 objectives x 2 platforms x 8,000). Verification stopped when `verify-ios-2` exceeded the remaining budget. Runner cleanup passed: both simulators shut down and released, Simulator.app closed, no reservations left.

| Worker | Cache-weighted | Cache writes | Cache reads | Output | Cost |
| --- | --- | --- | --- | --- | --- |
| verify-android-1 (open-watch, 2 attempts) | 23,642 | 15,372 | 72,382 | 1,017 | $0.158 |
| verify-android-2 (sheet-off) | 20,041 | 14,599 | 48,483 | 583 | $0.138 |
| verify-android-3 (options-list) | 19,872 | 14,502 | 47,682 | 591 | $0.137 |
| verify-android-4 (set-5-min, stopped) | 24,060 | 15,333 | 77,667 | 946 | $0.157 |
| verify-ios-1 (open-watch) | 23,619 | 16,191 | 64,896 | 926 | $0.161 |
| verify-ios-2 (sheet-off) | 21,003 | 15,483 | 50,263 | 483 | $0.144 |

Findings:
- Per objective, about 22,000 cache-weighted tokens and $0.15. The single-worker run before these changes cost about 14,600 and $0.08 per objective. The fresh worker per objective (item 2) made verification more expensive: every worker writes its whole prompt to the cache again (about 6,000 tokens of contract, plan and notes, plus system and tools) and its screenshot.
- Item 3 did not apply: the generated plan sets `requireVisual` on six of seven objectives.
- Item 4 kept each worker's context at roughly 10,000–15,000 tokens; its separate effect is not isolated.
- The objective handoff worked five times within the 90 s operator timeout.
- Android `set-5-min` stopped on the known toast-capture gap (toast not captured before the wait timed out); the worker stopped instead of re-tapping, which would restart the timer. Not a token issue.
- The stop was recorded as "verify interrupted" instead of the budget reason: the broker terminates the runner before the bridge records its stop.
- 8,000 per objective is too low for this design.

### Shared system prompt and live run `sleep-syscache-1212` (2026-12-12)

Change: the contract, a slimmed plan (objective fields only) and the platform's notes move into the worker's system prompt, built once per platform and identical for its workers; the per-worker message carries only the task and the state handoff. A budget or boundary stop in the bridge now leaves `stop-request.json` for the driver, so `pipeline.json` records the real reason instead of "verify interrupted". 45 orchestration tests pass.

Live run: same cached plan and commit, verify budget set explicitly to 200,000 for measurement, $6 cap. Verification completed: 10 objective workers, 169,531 cache-weighted tokens, $1.09; runner cleanup passed. Android stopped at `set-5-min` (known toast gap again); iOS passed five objectives and stopped at `expiry-pauses` (bug below).

| Worker | Cache-weighted | Cache writes | Cache reads | Output | Cost |
| --- | --- | --- | --- | --- | --- |
| verify-android-1 | 14,680 | 10,965 | 29,784 | 728 | $0.108 |
| verify-android-2 | 13,292 | 7,671 | 50,738 | 537 | $0.082 |
| verify-android-3 | 12,657 | 7,241 | 48,522 | 553 | $0.079 |
| verify-android-4 | 19,757 | 10,737 | 78,157 | 1,190 | $0.125 |
| verify-ios-1 | 21,673 | 14,977 | 58,295 | 854 | $0.149 |
| verify-ios-2 | 13,786 | 8,199 | 51,090 | 468 | $0.085 |
| verify-ios-3 | 21,913 | 12,726 | 84,298 | 743 | $0.134 |
| verify-ios-4 | 21,532 | 12,357 | 83,351 | 825 | $0.132 |
| verify-ios-5 | 13,993 | 8,301 | 51,288 | 553 | $0.088 |
| verify-ios-6 | 16,248 | 8,547 | 65,429 | 1,146 | $0.104 |

Findings:
- On the six objectives both runs covered, verification fell from 132,237 to 95,845 tokens (-28%) and from $0.90 to $0.63 (-30%). Across all ten objectives: about 17,000 tokens and $0.11 per objective. The single-worker run before today's changes was about 14,600 and $0.08 per objective, so per-objective workers are still somewhat more expensive than one long session.
- Cache writes per worker fell from about 15,000 to 7,000–15,000; what remains is mostly screenshots and observations, plus the first worker's system prompt per platform.
- Bug (Stage 3.4, pre-existing): `check_timing` measured every `wait-until` in a batch from the current time, so two waits in one request were double-charged against the 420 s hold budget. iOS `expiry-pauses` asked for +270 s and +320 s from a mark 27 s old (293 s in total) and was rejected as needing 288 s with 182 s left. Fixed: waits in a batch are measured from the end of the previous one, and a mark set in the same batch anchors later waits. Two tests added; 54 verify-feature tests pass.
- Evidence review stopped on its default 30,000 budget: one single-turn worker, 26,490-token prompt (spec, contract and a 50 KB index for 12 objectives) and 7,121 output tokens, 33,613 in total ($0.35). The default was set before measurement and does not scale with the index.

### Measure-only mode and first complete live run `sleep-measure2-1212` (2026-12-12)

Changes:
- `pipeline.py init --measure-only`: token budgets are recorded but never enforced (the driver and the bridge both skip token checks; elapsed-time limits stay). Each worker's raw usage, turn count and objective are stored, and the pipeline report gains a "Model usage by worker" table.
- Bug fixed (bridge, Stage 5 fallback): when the editorial report failed after rendering, the fallback was rendered into the same folder, and `render_report.py` refused to overwrite `report.html`, so the run stopped. The failed attempt is now moved to `editorial-attempt/` first. Found by this run (the first live run to reach Stage 5 through the bridge): the semantic packet exceeded Stage 5's 24 KiB cap.
- `.development/verification/notes.md` joined the hash-pinned framework allowlist of the build gate (it holds execution hints and does not enter the build). An Android toast hint was added from run evidence.
- Tests: 49 orchestration, 54 verify-feature.

Run: Sleep Timer from HEAD `2a10e11`, both platforms, cached plan, no budgets, no cost cap. Stopped once at the fallback bug, resumed after the fix, finished. Editorial report passed independent semantic review (no fallback). Feature report: 3 decisions, 2 manual checks.

| Stage | Cache-weighted tokens | Share | Cost | Time |
| --- | --- | --- | --- | --- |
| 1 Build | 0 | 0% | – | 32 s |
| 2 Simulator (plan from cache) | 0 | 0% | – | 34 s |
| 3 Verify, 8 objective workers | 147,018 | 65% | $0.92 | 203 s |
| 4 Evidence review, 1 worker | 53,616 | 24% | $0.49 | 70 s |
| 5 Report: failed attempt (bug) | 10,214 | 5% | $0.10 | 11 s |
| 5 Report: author + semantic reviewer | 14,218 | 6% | $0.13 | 23 s |
| Total | 225,066 | | $1.65 | |

Verify workers: open-watch 14,596 (Android) / 15,649 (iOS); sheet-off 13,102 / 13,683; options-list 14,772 / 21,101; set-5-min 19,069 / 35,046 (iOS: 10 turns before stopping). Evidence reviewer: 5 turns, 39,145 cache writes, 8,353 output. Report author on the resume read its prompt from the cache written by the failed attempt (9,021 read, 0 written), confirming that identical prompts are shared across sessions.

By kind: cache writes 142,104 (63%), cache reads 638,223 raw = 63,822 weighted (28%), output 19,024 (8%). 58 model turns in total.

Coverage: both platforms stopped at `set-5-min`, so 4 of 7 objectives per platform ran and expiry was not reached. Android: the toast was not captured (screenshots take about 4 s each on Android, too slow for the toast). iOS: the toast was captured at +0.2 s, but later actions made that screenshot stale and no single screenshot showed the toast and playback together; the worker stopped rather than claim a pass. In the previous run iOS passed this objective, so its outcome varies. The objective's compound expectation (toast and continued playback in one screenshot) is the problem, not tokens. A complete run would add about three objectives per platform (estimated +90,000 tokens).

### Implementation removed from the pipeline (user decision, 2026-12-12)

The orchestration covers build, simulator, verify, cleanup, review, decisions and report only. Implementing a feature is out of scope: `--from-commit` is required, the `implement` step and its result contract are gone from the driver, and the bridge no longer passes implementation edge cases to planning. `--workspace` stays, for a commit checked out in another worktree. The `implement-feature` skill itself is unchanged and remains usable on its own. Older `pipeline.json` files that still list an `implement` step can be read; the driver ignores that entry. Tests: 50 orchestration tests pass. This supersedes slice 6.2 above.

### ChatGPT-hosted run `sleep-chatgpt-1212` and two fixes (2026-12-12)

ChatGPT with Desktop Commander started the pipeline and the bridge (workers remain Claude sessions; no GPT runtime is installed) from commit `81d3249`, measure-only. It stopped at evidence review: the reviewer gave a follow-up to claim `flow-3`, which passed on both platforms, and `review.py finalize --dry-run` rejected the claims. The bridge had no way to hand validator errors back, although Stage 4 expects the reviewer to re-validate until valid.

Fixes:
- Bridge: when the validator rejects the claims, a fresh reviewer gets the same material plus its rejected claims and the errors, for one correction round; still invalid stops the run. Claims stay the reviewer's judgement.
- verify-feature: `mark` and `wait-until` no longer count toward the 10 device actions per objective; an objective allows up to 10 timing commands of its own, and the hold budget still bounds waiting. Found in this run: iOS `expiry-pauses` used all 10 actions (3 of them waits) and its final reveal tap and snapshot were refused, so expiry could not be confirmed.
- Tests: 52 orchestration, 56 verify-feature.

Resumed after the fixes: review re-ran, its claims were rejected again (many notes outside 1–500 characters), the correction round fixed them, and the run finished. The Stage 5 editorial packet exceeded 24 KiB again, so the deterministic fallback report was delivered (fallback fix confirmed live). Review: feature not passed; requirements 2 passed, 5 partial, 2 blocked, 8 not verified. Report: 2 decisions, 2 manual checks.

| Step | Cache-weighted tokens | Cost |
| --- | --- | --- |
| Verify, 10 objectives (iOS `expiry-pauses` 29,613, 10 turns) | 182,053 | $1.15 |
| Review attempt 1 (rejected, stopped) | 53,342 | $0.50 |
| Review attempt 2: reviewer 52,516 + correction 45,094 | 97,610 | $0.93 |
| Report author (then deterministic fallback) | 10,340 | $0.10 |
| Total | 343,345 | $2.68 |

Findings: evidence review is now the second-largest cost and the least reliable step: both reviewers in this run produced invalid claims on the first pass. The correction round re-sends the full review material (about 38,000 tokens of cache writes) even for format-only errors. Two of the three Stage 5 attempts so far exceeded the 24 KiB semantic-packet cap.

### Readable Stage 5 report by default (2026-12-12)

User requirement: Stage 5 must produce the human-readable report, not normally the deterministic fallback. Cause of the fallbacks: the semantic-review packet grows with the claim/platform pairs the brief cites (about 310 bytes each, on top of a fixed part of about 10.5 KB); briefs citing 51 and 58 pairs exceeded the 24 KiB cap, a brief citing 39 fit. The bridge also fell back on the first failure, skipping the one targeted repair and recheck that Stage 5's contract allows.

Bridge changes (Stage 5 scripts unchanged):
- The author is asked to write for the developer (what works, what is unconfirmed and why) and to cite at most 30 distinct pairs, one representative pair per platform for repeated facts.
- If the packet is still too large, the bridge measures it with Stage 5's own `semantic_packet` (cap lifted, nothing written), computes how many pairs fit, and asks the author once to cut to that number.
- If the independent reviewer reports issues, the author gets them for one repair, and a fresh reviewer rechecks.
- Only after that does the deterministic fallback apply. Each set-aside attempt is kept in its own `editorial-attempt[-N]/` folder.
- Tests: 54 orchestration.

Check: the same review and decisions as `sleep-chatgpt-1212`, rendered into the separate folder `sleep-chatgpt-1212-report-readable/` (that pipeline was already finished). The author cited 34 pairs, the packet was 22,641 bytes, and the independent reviewer passed it first time with 7 advisories: 22,590 tokens, $0.21, no repair needed.

## Acceptance candidate (2026-12-13)

Blockers addressed after the status review:
1. **Full-plan verification.** verify-feature planning rule: feedback that disappears by itself (toast, snackbar) gets its own objective with expectText and no requireVisual, checked by text in the same request as the action (`completeIfText`); persistent results go in a separate objective. Visual-assertion errors now name the exact `observed` list required. Verification notes: catch the Android toast by text; do not use `XyPZIKz1OjI` for expiry (its resume position leaves too little time), use `PCbRhwkPfrQ`.
2. **Reviewer reliability.** The evidence reviewer's prompt states `review.py`'s claim rules first, with the validator's own limits and reason prefixes.
3. **Resume after a time stop.** Time budgets now count only time since the latest resume (`resumedAt`); displayed times stay cumulative. Found when the Mac slept during a report step (`stage6-accept2-1212`), which ran past its 600 s budget and could not be resumed.
4. Tests: 56 orchestration, 57 verify-feature.

Runs:

| Run | Result | Tokens | Cost |
| --- | --- | --- | --- |
| `stage6-accept-1212` | Android full plan incl. expiry; iOS blocked at `label-counting` (unclear visual-assertion error, since fixed); review and readable report passed first time | 280,660 | $2.06 |
| `stage6-accept2-1212` | iOS full plan incl. expiry; Android stopped on a short fixture; report stopped after the Mac slept, finished on resume after the resume fix | 224,006 | $1.68 |
| `stage6-accept3-1212` | **Both platforms, all 7 objectives each, one run**; verification `passed`; cleanup passed; review valid first pass; readable Stage 5 report approved first pass, no repair | 347,526 | $2.42 |

`stage6-accept3-1212` stage breakdown: build 34 s, simulator 34 s (plan from cache), verify 274,623 tokens / 854 s, review 51,353 / 62 s, report 21,550 / 25 s. The toast passed by single-turn text check on both platforms; expiry was observed on both (paused within the sampled window after +300 s).

Feature result (Stage 4): not passed overall: 2 requirements passed, 7 partial, 8 not verified, 0 failed. The gaps are scope (rules the plan excludes: Off, re-pick, pause during countdown, leaving the page, expiry while paused, other labels), audio fade, unit tests and physical-device checks; the report lists 2 manual checks.

Against the acceptance criteria above: unattended spec-to-report run, cleanup and recorded usage are met; resume is shown after stops (not after a hard kill on devices); decision carry-forward ran with no ledger, so carrying a real decision was not exercised live (covered by synthetic tests).

**Accepted by the user on 2026-12-13** on `stage6-accept3-1212` (commits `81d3249`, `8b88ff6`).
