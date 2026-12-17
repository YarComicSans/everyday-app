---
name: orchestrate-feature
description: Run Stages 1–5 of the development framework (build, simulator, verify, cleanup, review, decisions, report) on an existing implementation commit of an approved feature specification, ending with a validated, opened pipeline report. Use fresh role-specific agents and the deterministic pipeline driver; never repair product defects or invent results.
argument-hint: "<spec> --from-commit SHA [--platform all|android|ios]"
disable-model-invocation: true
---

# Orchestrate feature — Stage 6

Use an explicitly approved specification and an existing implementation commit. Implementation, grilling, code review, automatic defect repair, dependency installation, physical-device testing, app uninstallation and release decisions are not part of this pipeline.

## Start and observe

The skill is the single agent entry point. When invoked, execute the loop below
rather than returning commands for the developer to run manually. The normal
pipeline preserves all five existing stages:

| Framework stage | Driver step(s) |
| --- | --- |
| 1. Build preparation | build |
| 2. Simulator preparation | simulator (after verification plan preflight) |
| 3. Feature verification | verify, cleanup |
| 4. Evidence review | review |
| 5. Report generation | decisions, report |

Run from the repository root. The pipeline always starts from an explicitly
selected, existing implementation commit; implementing the feature is out of
scope (user decision 2026-12-12):

```sh
python3 -B .agents/skills/orchestrate-feature/scripts/pipeline.py init \
  --spec docs/specs/FEATURE.md --platform all --from-commit SHA --open-terminal
```

Default to both platforms when the user did not restrict them. Keep the
requested scope; acceptance tests of the orchestration skill itself and code
review of the framework are separate tasks, not extra pipeline steps.

The selected checkout must already be at the implementation commit. If needed,
pass `--workspace /absolute/path/to/another/worktree` with `--from-commit`;
the driver does not switch, stash, reset or create worktrees. A clean checkout
with the required existing build environment is the default. Rediscovery may
change only the named stage's configuration; the report discloses this when
applicable. Keep using the original orchestrator script and its issued
`--project` path even when a stage runs in a different worktree.

Keep the returned pipeline ID and owner token in private task state. Use the returned watcher command in a terminal if not opened automatically. The watcher is read-only. The driver's JSON state is authoritative; never edit it by hand.

## Agent loop

1. Run `pipeline.py advance --pipeline-id ID --owner OWNER`. This drains deterministic stages automatically, records their results and returns only at a real AI handoff or terminal outcome. If the returned status is agent_required, immediately delegate the handoff; do not end the turn or wait for user approval. Read the handoff descriptor. Read its JSON, including the exact output path, run ID, ticket, remaining budgets and commands. Never substitute the latest run. When a descriptor contains `runCommand`, execute its argv exactly for deterministic steps and the interactive verifier. It runs the existing runner under an elapsed-time bound and forwards events. Preserve stdin/stdout for the verifier; the verifier's fresh agent drives its JSON-line protocol. Do not run a second worker for the same ticket.
2. For an AI handoff use a fresh agent in the host's native delegation mechanism, with only the indicated skill, descriptor, explicit files and remaining budget. No headless launcher by default, chat history, nested orchestration or unbounded retry. For an explicitly authorized local-runtime bridge, use the optional adapter below instead of native delegation. Give the agent the skill's own instructions, including independent roles. If the host cannot delegate independently, stop rather than claim independence. The Stage 5 deterministic fallback is permitted by its own contract.
3. Record the exact result using `pipeline.py record --pipeline-id ID --owner OWNER --step STEP --ticket TICKET --result FILE [--tokens N] --advance`. This automatically runs subsequent deterministic stages until the next AI handoff. Include actual host-reported usage as cache-weighted tokens (input, cache writes and output in full, cache reads at 10%; image tokens count as input); omit when unavailable, never estimate. For deterministic subprocess-only steps report zero model tokens only if no model work was used. A rejected record is not a new attempt; correct a demonstrably malformed handoff or stop. Do not edit authoritative runner outputs or review verdicts to get past validation.
4. Continue every returned agent_required handoff immediately until finished or stopped/interrupted. Never report a completed intermediate stage as the end of the task. The driver writes and opens the pipeline report; Stage 3 and Stage 5 must not open their own reports. If an agent or tool fails to return a usable output, invoke `stop --pipeline-id ID --owner OWNER --reason REASON` (add `--interrupted` for an interruption). Never leave a run silently active. If an active runner is interrupted, signal the supervised driver process; it terminates its child and performs cleanup. A hard-killed process must be recovered with explicit resume.

Use `status --pipeline-id ID` for state. `report --pipeline-id ID` regenerates/opens the pipeline report. For headless synthetic checks only, `--no-open` suppresses opening. Use `resume --pipeline-id ID` for a stopped or interrupted run; if the old driver died while state still says running, use `--takeover` only after confirming the previous agent has stopped. Resume rotates the owner, checks saved inputs, retains completed stages and re-prepares released simulator sessions when necessary. It never uninstalls an app or modifies product source.

## Context boundaries

Finish each stage before starting the next. Validate and persist its result,
then discard the worker's conversation context. Start a fresh independent
session for each new AI handoff (including planning, verification, evidence
review, report author and semantic reviewer). Do not continue, resume, fork
or compact a previous worker's chat into the next worker. The orchestrator
retains only control state: pipeline ID, owner, issued descriptor, budgets
and authoritative result references. Handoff data comes from the named
validated files, never the previous agent's reasoning, transcript, raw
logs or an unrestricted summary. Keep original artifacts on disk for audit
and recovery; context reset is not artifact deletion or token-budget reset.
In the native-agent host, use separate isolated agents for the same rule;
if independent delegation is unavailable use the authorized local bridge
or stop. Do not compact an active device-verification session mid-command.

## Handoffs

- **Build:** run the issued runCommand. Preserve all artifacts. A valid rediscovery_required result permits one discovery handoff using prepare-build, then one retry; no automatic repair. If discovery needs permission not already granted, stop. Name every discovery runner invocation with the issued run ID as a prefix (e.g. RUN-check, RUN-validate, RUN-repeat). Return schemaVersion 1, status complete, exact validationResults paths and changedFiles (project-relative paths within the stage config directory). Do not overwrite previous results.
- **Verification plan (before simulator preparation):** use the verify-feature skill's planning contract and explicit specification. Reuse only a valid cached plan; otherwise save via plan.py. Validate execution capability before devices are prepared. Consult project notes for the exact Agent Device executable if not on PATH. Return schemaVersion 1, status complete, plan path, context path or null, and executable (name on PATH or absolute path). If no valid executable plan is available, return status blocked with reason. The driver validates it independently.
- **Simulator:** execute the issued runCommand. Never uninstall differently signed applications. If rediscovery is required, use prepare-simulator with the exact recorded build and the discovery prefix, return its validationResults and changedFiles; the driver cleans up discovery reservations before the one retry. No other automatic retries.
- **Verify:** a fresh verifier receives only the spec, saved plan/context, exact simulator result and applicable notes. Start the issued runCommand (already includes the plan, tool, exact sessions and no-open flags). Drive the runner's bounded JSON protocol. Existing two-attempt objective rule applies; never turn an automation blocker into an app defect. A completed blocked verification is still reviewable evidence, not a passed feature. Do not run additional checks outside the plan.
- **Cleanup:** run the issued internal runCommand; it checks only the pipeline's reservations, verifies shutdown and reports limitations. Do not claim release from an unverified result. Never affect unrelated simulator work. Driver cleanup also runs on stops when applicable.
- **Review:** use the issued initCommand and exact verification run ID(s); a fresh independent reviewer receives the Stage 4 reviewer brief. Use the issued finalizeCommand after valid claims. Do not adjust statuses. The driver checks the finalized artifact and evidence binding.
- **Decisions:** run the issued internal runCommand. The read-only user ledger is .development/decisions/FEATURE.json, schemaVersion 1 and decisions array in the Stage 5 format (without reviewSha256). Never write or infer decisions. Exact claim/platform matches are carried except passed claims, which Stage 5 forbids. Unmatched entries remain in the pipeline report.
- **Report:** invoke generate-report with exact review ID, decisions and output directory, using distinct author and independent semantic reviewer; no opening by Stage 5. Use its existing bounded repair/fallback contract and fixed validator. Record report.json only after successful mechanical validation and independent semantic approval (or deterministic fallback). Do not alter Stage 5 output HTML.

## Budgets and limits

The driver issues per-step and total elapsed-time/token budgets; supervised runner commands are time-bounded. The host agent must enforce the AI step budget and report actual measured tokens where available. No hard model-token enforcement is claimed when the host has no telemetry or cancellation. Stop on exhaustion rather than retry. Cleanup has priority over a budget stop. An abrupt process/host death cannot itself run a finalizer; resume is the recovery entry point. If a reservation is no longer safely owned, or an existing external device cannot be shut down under Stage 2 rules, report the limitation and require a human rather than touching unrelated work.

Deliver the actual pipeline report path, recorded outcome, commit, stage statuses, cleanup, measured usage and unresolved limitations. Do not automatically commit orchestration changes or trigger follow-up verification.

## Optional local-runtime bridge (GPT-controlled host)

Use only with explicit user approval for the named external model runtime.
The normal native-agent path above is unchanged. The model-free driver does
not acquire credentials, invoke a model API or choose a provider. When the
host has no independent agents, a separate foreground adapter may control
the same driver and launch fresh local worker sessions. No model provider
is automatically selected. Current adapter: an already installed, authenticated
Claude Code CLI (uses that runtime/account, not ChatGPT tokens). It honors
existing permissions in noninteractive mode; never bypass them or install a
runtime. Do not silently fall back to another provider.

For a new run, first use the normal init command above, then:

```sh
python3 -B .agents/skills/orchestrate-feature/scripts/local_agent_bridge.py \
  --pipeline-id ID --provider claude
```

For a stopped run, add `--resume`. Optional `--max-cost-usd` bounds the
reported cumulative provider cost; token budgets are checked against returned
telemetry (not a hard in-flight token cap). The bridge loops continuously in
the foreground and returns on completion or a recorded stop. It runs separate
fresh sessions for planning, verification, evidence review, report authoring
and report semantic review. No handoff is auto-approved or fabricated.
If the selected provider cannot perform an authorized command, stop and
preserve the completed artifacts. Stage 5 may use the existing deterministic
fallback for editorial failure, but not for exhausted budgets.

This is a GPT-initiated pipeline with external AI workers, not a GPT-only
execution mode. A GPT-only adapter requires an available independent GPT
runtime; do not claim one is installed or authenticated when it is not.

### Local worker isolation and accounting

For the normal Stage 1–5 path, Python runs the approved plan, review and report
commands. Planning, report authorship and semantic review receive compact data
and return JSON with no shell or file tools. The verification worker receives
only the private `pipeline` MCP exchange and screenshot tools. The independent
evidence reviewer receives the spec and index, and can inspect only indexed
screenshots by ID; it cannot execute the app. The transport invokes only the
issued verifier command and never accepts a shell command or arbitrary file path.
Use `dontAsk` and explicit session-scoped tool grants, never a permission bypass.
Optional discovery workers still obey the existing project
permissions and stop if a necessary command is denied.

Worker response logs, stderr and private transport configuration live below
`<pipeline>/workers/<run-id>/<role>/`, distinct from the stage's authoritative
handoff. Duplicate worker directories are rejected, not overwritten. Actual
returned token usage (including cached input) and cost are recorded before
checking permission denials or budget exhaustion. No budget was raised.
The compact planning-only live test used 7,401 tokens (previous failure: 85,069);
the separate synthetic MCP exchange test used 8,163 tokens and had no permission
denials. These are not live application verification or end-to-end acceptance.

### Explicit fresh sessions

Each local Claude worker receives a new UUID, runs in a separate foreground
process with `--no-session-persistence`, and has auto memory disabled for that
process only (`CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`). Existing project instructions
and permissions are retained. No `--continue`, `--resume` or `--fork-session`
is used. The watcher records session start and context closure; a new handoff
begins only after the previous worker returns. Python retains durable result
references and measured token totals across the boundary. The global budget
is cumulative. A fresh context window does not refund already consumed tokens
or by itself solve repeated cached-input consumption within a long stage.

### Platform context boundary (local Claude bridge)

For a two-platform verification, run one supervised Stage 3 verifier and use
two sequential fresh AI sessions: `verify-android`, then `verify-ios`. A private
bridge-owned broker holds the verifier's stdin/stdout across worker exits. The
Android worker returns when `PLATFORM_CONTEXT_END` is issued at the runner's
iOS start event; it cannot operate iOS or read its observations. The iOS worker
attaches with a newly scoped capability and receives only the iOS runner
observations, the saved plan and applicable notes. Never restart the runner,
reinstall the app, reset the plan, or merge separately authored results.
The iOS runner may initialize while the new worker starts; attach promptly
within the existing operator timeout. Screenshot IDs are scoped to the current
platform and prior capabilities are revoked. If a worker exits early, stop;
if no budget remains or returned usage is unknown, do not launch another
platform worker. The second worker receives the remaining Stage 3/global token
budget, not a renewed allowance. The original verification and cleanup result
remain authoritative. Single-platform verification uses just one session.
Native delegation should follow the same platform boundary using its own
independent workers and a preserved supervised runner.

### Objective context boundary and token accounting (2026-12-12)

The boundary above now also applies at every objective. When the runner
prompts for a new objective (attempt 1, confirmed against `events.jsonl`), the
transport holds that prompt, sends `OBJECTIVE_CONTEXT_END` and revokes the
worker's capability. The bridge starts a fresh worker (`verify-<platform>-<n>`)
that attaches to the held prompt. Its prompt puts the static contract, plan,
notes and context first, then a state handoff built only from runner output:
the current objective, the objectives finished on this platform and the last
snapshot (at most 3,000 characters). Retries of the same objective stay in one
worker. The runner waits up to 90 s for input, so the new worker must attach
within that time. Same rules as the platform boundary: one runner, no restarts,
remaining budget only, and stop if a worker exits early or its usage is unknown.

- The verifier runs with `--compact-output`, and the transport caps each
  exchange at 10,000 characters. Full observations stay in `events.jsonl`.
- Workers are told to use `completeIfText` for text objectives.
- Token counts are cache-weighted: input, cache writes and output in full,
  cache reads at 10%, as they are priced. Raw counts stay in each worker log
  and `worker_finished` event. Native hosts should report the same basis.
- `init --measure-only` records every worker's tokens, cost, turns and objective
  without enforcing token budgets; the pipeline report lists them per worker.
- A default verify budget is resized when the plan is accepted:
  objectives × platforms × `VERIFY_TOKENS_PER_OBJECTIVE` (8,000), and the
  total budget moves with it. Explicit `--tokens`/`--step-tokens` budgets are
  kept. The 8,000 figure is provisional until a full live run is measured.
