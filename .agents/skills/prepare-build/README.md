# Prepare Build — usage guide

## What it does

Prepare Build establishes and executes a repeatable local mobile application build procedure. It has two independently usable components:

- `prepare-build`: an AI skill that discovers the project's build infrastructure, reuses existing workflows, fills gaps only where needed, and validates and saves the resulting procedure.
- `build_runner.py`: a deterministic Python runner that executes the saved procedure without AI calls.

The skill is framework-independent: it describes project-specific commands rather than implementing Gradle, Xcode, Expo or other build systems itself. Everyday App is the first validated project. Stage 1 ends with structurally validated application artifacts; it does not install, launch or test the application on a device.

## Requirements

- Python 3.10+ (standard library only), macOS or Linux with a local POSIX filesystem.
- The project's existing dependencies and relevant platform build tools. iOS builds require macOS and Xcode.
- An AI coding agent supporting the skill for initial discovery or rediscovery. No agent is needed for normal repeat builds.
- A trusted project configuration: the runner executes commands declared in it.

The runner reports missing tools and does not install them automatically. Run commands from the repository you intend to build. It builds the current working tree, not necessarily the last committed revision; dirty state is recorded.

## Quick start — Everyday App

Open Terminal:

```bash
cd ~/Downloads/everyday-app
```

Ensure the branch contains this skill and its saved configuration. The current development branch is `feat/verification-skill`.

### First-time discovery, or changed infrastructure

In Claude Code, opened from the project root:

```text
/prepare-build Discover, validate and save the build procedure for Android and iOS.
```

The skill inspects existing project instructions, scripts, native configuration, dependencies and toolchain; chooses a suitable local build mode; creates or updates project knowledge; checks prerequisites; validates with a real build; and repeats the procedure to establish deterministic reuse. It reports successful artifact paths and any blockers. Missing tools, new dependencies and material infrastructure changes require approval.

On another project, make this skill directory available to your coding agent, then invoke the skill in that project's root. The Everyday App configuration is not a universal template to execute unchanged in another project.

### Routine builds — no AI required

```bash
python3 .agents/skills/prepare-build/scripts/build_runner.py --project . --platform all
```

Build only Android:

```bash
python3 .agents/skills/prepare-build/scripts/build_runner.py --project . --platform android
```

Build only iOS:

```bash
python3 .agents/skills/prepare-build/scripts/build_runner.py --project . --platform ios
```

Check infrastructure without building:

```bash
python3 .agents/skills/prepare-build/scripts/build_runner.py --project . --platform all --check
```

Use a recognizable, unique run ID:

```bash
python3 .agents/skills/prepare-build/scripts/build_runner.py --project . --platform all --run-id my-build-001
```

Do not reuse an existing run ID. If none is given, a unique ID is generated.

Optional flags:

| Flag | Purpose |
| --- | --- |
| `--project PATH` | Project root (defaults to current directory) |
| `--platform android\|ios\|all` | Required target selection; comma-separated configured IDs are also supported |
| `--profile NAME` | Select a discovered build profile; otherwise use the configured default |
| `--check` | Check configuration, tools and compatibility; produce no app artifacts |
| `--run-id ID` | Select a unique run directory name |
| `--quiet` | Suppress terminal progress; structured events still recorded |
| `--update-validation` | Save successful, consistent validation baselines; intended for discovery or approved compatible revalidation |

Do not use `--update-validation` to bypass rediscovery. If the effective procedure or recorded toolchain changes, invoke the skill to review the affected profile and validate it anew.

## What happens during execution

1. Load and validate the saved configuration.
2. Record the current source revision and working-tree state.
3. Check prerequisites and compare infrastructure with its validated baseline.
4. Acquire a project build lock for build mode.
5. Run shared preparation and platform-specific build commands, respecting dependencies.
6. Choose sequential or parallel execution based on project safety and host resources.
7. Structurally validate the produced artifacts and preserve hash-checked copies.
8. Record outcomes, logs, runtime requirements, provenance and any unexpected tracked-file changes.

The lock is OS-owned; the persistent lock file is not evidence of an active run. Do not delete it. Stop a run with Ctrl-C. The runner uses existing native build caches, not its own completed-artifact cache.

For Everyday App, Android reuses `npm run build:android`; iOS uses existing section generation and a Release simulator-targeted Xcode build. Both embed the JS bundle and require no development server. Builds run sequentially because they share generated routes and Metro infrastructure.

## Persistent project knowledge

```text
.development/build/
  config.json       Executable build configuration and validation baselines
  discovery.md      Discovery decisions, evidence and limitations
  scripts/          Optional wrappers, only if existing commands are insufficient
```

Version-control this knowledge so future runs do not repeat discovery. Do not include secrets. The skill and runner source are currently versioned with the project; eventual extraction into a reusable framework repository is a separate task.

## Execution output

Terminal progress is written to stderr; stdout contains a single JSON summary line for a normal run. For example (illustrative):

```json
{
  "runId": "my-build-001",
  "status": "passed",
  "exitCode": 0,
  "result": "/path/to/project/.development/runs/my-build-001/build-result.json",
  "platforms": {"android": "passed", "ios": "passed"}
}
```

Each run has its own Git-ignored output directory:

```text
.development/runs/<run-id>/
  build-result.json
  execution.jsonl
  logs/
    android.build-android.log
    ios.generate-sections.log
    ios.xcodebuild.log
  artifacts/
    android/apk/everyday-app-bus-video.apk
    ios/app/everydayapp.app
```

The example artifact and log names are specific to the current Everyday App configuration. Check-only runs do not produce application artifacts; failed runs may have incomplete outputs.

| Output | Meaning |
| --- | --- |
| build-result.json | Authoritative structured outcome, source revision, compatibility, command timings, artifact paths and hashes, runtime requirements, failures and limitations |
| execution.jsonl | Append-only progress events for live monitoring and future orchestration |
| logs/ | Per-step command output for diagnostics |
| artifacts/ | Validated, preserved application artifacts, separated by platform and artifact ID |

Use the `preservedPath` in each passed platform's artifact result, relative to its run directory, rather than guessing paths or using a potentially overwritten native build output. Logs can contain sensitive information despite redaction; keep run directories local.

### Inspect a run

```bash
python3 -m json.tool .development/runs/my-build-001/build-result.json
tail -f .development/runs/my-build-001/execution.jsonl
```

The live terminal progress is already available when invoking the runner directly; no model calls are needed. The default heartbeat interval is 60 seconds and can be set with `BUILD_RUNNER_HEARTBEAT_SECONDS` (invalid values fall back to 60).

## Debugging — collect raw evidence only

A normal standalone runner invocation already records raw build timings, events, logs, errors, compatibility and artifact validation. No additional collector is needed.

For an AI-assisted measurement, capture the agent's native trace from the beginning of its execution. Example from the Everyday App root, using Claude Code's noninteractive CLI (with your usual approved permission settings):

```bash
execution_id="debug-$(date -u +%Y%m%dT%H%M%SZ)-$$"
evidence_dir=".development/runs/skill-$execution_id"
mkdir -p "$evidence_dir"

claude -p --output-format stream-json --verbose \
  "/prepare-build Build both platforms. Collect raw execution evidence only. Use $execution_id as the prefix for all runner run IDs." \
  > "$evidence_dir/agent-execution.jsonl" \
  2> "$evidence_dir/agent-stderr.log"
```

The trace is produced by Claude Code, not by the build runner. Preserve its final usage event and all associated runner directories, including failed attempts. Do not grant additional permissions merely to collect telemetry. If using a different agent, use its native trace capture if available; missing measurements remain unavailable.

A later reviewer can inspect the original agent trace alongside the corresponding `build-result.json`, `execution.jsonl` and logs. No statistics aggregation or AI analysis is performed during execution. Raw traces can contain sensitive data: keep them local and Git-ignored.

## Result and exit codes

| Exit | Status | Next action |
| --- | --- | --- |
| 0 | passed | All requested builds passed structural validation, or all requested checks passed in check mode |
| 1 | failed / partial | Inspect failed platform and step logs; retain successful independent artifacts |
| 2 | blocked | Resolve invalid configuration, missing prerequisites or an active lock |
| 3 | rediscovery_required | Invoke prepare-build to review the changed or missing infrastructure |
| 130 | interrupted | Inspect partial results and rerun with a new run ID |

Inspect individual platform statuses even when the overall outcome is partial. A compilation error is not automatically a reason to rewrite the build procedure. Unexpected exceptions are reported as failures where the result filesystem permits writing. Forced termination or storage failure can prevent final result persistence; a lingering running status is not proof of a live process.

## What successful execution establishes

A passed build produces a structurally validated, preserved APK or iOS simulator .app for the requested platform, with recorded application identity, compatibility evidence, and source provenance. The artifact is ready to be handed to a separate simulator preparation component.

It does not establish that the app installs, launches, behaves correctly, meets feature requirements, or works on physical hardware. Those are later verification stages.

## Confirmed validation on Everyday App

The post-review runner passed 35 focused automated tests and both native builds in run `stage1-review-build-1` (Android approximately 19 s; iOS approximately 17 s). The earlier validation and deterministic repeat runs are recorded in the framework progress ledger. This evidence applies to the tested local environment and build configuration, not every mobile framework.

## Further reading

- [SKILL.md](SKILL.md): AI discovery instructions.
- [REFERENCE.md](REFERENCE.md): configuration schema and execution contract.
- [Stage 1 specification](../../../docs/specs/prepare-build.md).
- [Framework specification and progress](../../../docs/specs/development-framework.md).
