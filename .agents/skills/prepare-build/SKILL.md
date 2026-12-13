---
name: prepare-build
description: Discover, validate and persist a project's local mobile build procedure (Android emulator APK, iOS simulator .app), then rebuild deterministically with the stdlib build runner. Use when asked to prepare, build or rebuild an app for emulators/simulators, or when the build runner reports rediscovery_required.
---

# prepare-build

Two parts with one contract:

- **You** (this skill) do *discovery*: find the project's existing build workflow and write it down as `.development/build/config.json` plus `discovery.md`.
- **The runner** (`scripts/build_runner.py`, Python stdlib, no model calls) does *execution*: prerequisites, compatibility fingerprint, commands, structural artifact validation, results.

Config schema, result format, exit codes and statuses: [REFERENCE.md](REFERENCE.md). Read it before writing or editing a config.

Scope ends at a structurally validated artifact. Booting simulators, installing and launching belong to the next stage; build commands target generic simulator destinations and never deploy.

## Fast path: config exists

1. Run `python3 <skill>/scripts/build_runner.py --project <root> --platform <android|ios|all>`; with no explicit request, use `all`.
2. Read the JSON summary on stdout, then `build-result.json` at the printed path for any platform that did not pass.
3. Act on each platform status:
   - `passed`: report the preserved artifact path, applicationId and run directory.
   - `failed` with `command_failed`/`command_timeout`: read the step's `logTail` (open the full log only if the tail is insufficient). Classify it as an application error (report it, leave the app source alone) or a build-adapter error (go to discovery step 5).
   - `failed` with an `artifact_*` category: the procedure or artifact descriptor is wrong; go to discovery step 5.
   - `blocked` / `missing_prerequisite`: report the missing tool and the config `message`; install only after the user approves.
   - `rediscovery_required`: run discovery for that platform, starting from the recorded `compatibility` findings.

Done when every requested platform is `passed`, or each non-passing platform has a reported cause and next action.

## Discovery

1. **Read** `AGENTS.md`/`CLAUDE.md`, any existing `.development/build/` files, README, ADRs and `package.json` (or the ecosystem's equivalent) scripts.
2. **Inventory** the existing build infrastructure: scripts and their pre/post hooks, CI workflows, native project dirs (`android/`, `ios/`, workspaces, schemes, Gradle variants), lockfiles, dependency sandboxes (Pods), SDK/tool locations, and code generation the build depends on. Read app source only where the build depends on it.
3. **Choose the procedure**, reusing in this order: an existing complete script, then a composition of existing commands, then a minimal wrapper in `.development/build/scripts/` for a genuinely missing step. Choose a simulator-compatible mode that embeds the JS bundle or otherwise records the dev-server need in `runtime`. Leave existing workflows unchanged.
4. **Write the candidate config**: watch files (with `onChange: "rediscover"` on files that *define* the procedure), prerequisites with `identity` commands for toolchain versions, ordered commands with realistic timeouts, artifact descriptors with the strongest available provenance checks (`sameContentAs`, `metadataFile`, ABIs/archs, required entries). Set `execution.concurrentPlatforms: true` only when you have established that the platforms share no mutable inputs, generated files, caches or dependency directories; otherwise set it to false and give a `concurrencyReason`.
5. **Validate**: After rediscovery of a changed toolchain or procedure, explicitly review the affected profile, retain prior validation evidence in its run directory, and remove only that profile’s obsolete baseline from the candidate configuration before validating it anew. Do not bypass rediscovery with --update-validation.  `--check` first, then a real build with `--update-validation`. On failure, diagnose from the bounded `logTail`, correct only the config or wrapper, and rerun. Escalate to the user, without acting, for: new tools or dependencies, manifest/lockfile changes, credentials, regenerating native projects, or architecture changes.
6. **Repeat** the build once more without `--update-validation` and confirm `compatibility.state` is `unchanged` and the artifact validates again. A platform counts as validated only after a passed real run that recorded a baseline under `validation`.
7. **Record** in `discovery.md`: sources inspected, reuse decisions with reasons, the chosen mode, concurrency reasoning, run IDs and results, and every limitation or unvalidated platform. Keep partial validation visible.

Done when each requested platform is validated (step 6), or is reported as blocked with its cause, and `discovery.md` matches the config.

## Debugging and raw execution evidence

When the user requests debugging, measurement or performance evaluation, execute the normal workflow and preserve the raw evidence for later analysis. Do not calculate statistics, score performance, generate analysis reports or invoke another AI agent for analysis during this run.

- Retain every associated runner invocation, including checks, failed attempts, retries and final validation. Use distinct run IDs and keep the original `build-result.json`, `execution.jsonl` and per-step logs under `.development/runs/<run-id>/`.
- For AI-assisted execution, use the host agent's native machine-readable execution trace when available (for Claude Code, stream-json). The caller must start trace capture before invoking the skill and retain it until the agent exits, including its final usage record. Keep the unmodified trace in a separate Git-ignored `.development/runs/skill-<execution-id>/agent-execution.jsonl` directory. Do not attempt to read unrelated session histories or fabricate unavailable telemetry. If capture is unavailable, report that limitation.
- Associate runner invocations with the skill execution by using unique IDs prefixed with the execution ID, e.g. `<execution-id>-01-check`, `<execution-id>-02-build`, `<execution-id>-03-repeat`. Use an ID short enough to fit the runner's 64-character limit. Standalone runner invocations already produce raw evidence without any AI session or extra capture.
- Preserve actual timestamps, tool calls, permission denials, errors, retries and provider-reported usage when the native trace exposes them. Do not replace original data with estimates or summaries. Record observed cache conditions only when known; do not clear native caches solely to measure performance.
- Keep evidence local: raw agent traces and build logs may contain secrets or sensitive project content. Do not commit, upload or share them automatically. On authorized artifact cleanup, keep historical results and logs and record which preserved artifacts were removed.

At completion, report the ordinary build outcome and the locations of the raw evidence (including associated run IDs), plus any unavailable evidence. Leave interpretation to a separate, later review. Debugging must not alter build commands, permissions, prerequisites or acceptance criteria.

## Guardrails

- The config is executable project code. Run only configs from the user's own reviewed branch.
- The runner never switches branches, commits or reverts. It reports tracked files changed during a run in `trackedChanges`; surface them to the user.
- Run artifacts and logs stay under Git-ignored `.development/runs/`. Logs may contain secrets the runner could not recognise; keep them local.
