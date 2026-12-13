# build-runner reference (v1)

Specification: `docs/specs/prepare-build.md`. Implementation: `scripts/build_runner.py`. Tests: `python3 -m unittest discover -s scripts/tests`.

## Invocation

```
python3 scripts/build_runner.py --project <root> --platform android|ios|all|a,b
    [--profile NAME] [--check] [--run-id ID] [--update-validation] [--quiet]
```

- `--check`: validates config, prerequisites, command resolvability and compatibility. Builds nothing and takes no lock. `passed` here means the checks passed.
- `--run-id`: must match `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` and must not already exist.
- `--update-validation`: after a platform passes with consistent provenance, writes its baseline into `config.json` under `validation.<platform>.<profile>`. A failed or inconsistent platform never overwrites an earlier baseline. The update is skipped if `config.json` changed during the run.
- Progress goes to stderr; events go to `execution.jsonl`. Stdout carries one JSON summary line: `runId`, `status`, `exitCode`, `result` path, and per-platform statuses.

## Exit codes and statuses

| Exit | Overall status |
| --- | --- |
| 0 | `passed`: every requested platform passed |
| 1 | `partial` (some passed), or `failed` |
| 2 | `blocked`: invalid input or config, missing prerequisite, lock conflict |
| 3 | `rediscovery_required`: config missing, platform not configured, or infrastructure incompatible |
| 130 | `interrupted` |

When no platform passed, the precedence is interrupted > rediscovery_required > blocked > failed. A failed shared preparation step makes the run `failed`, and dependent platforms are `blocked`. Platform statuses are `passed`, `failed`, `blocked`, `rediscovery_required` and `interrupted`. Every requested platform gets a result, even one blocked before compilation.

Failure categories: `configuration_missing`, `invalid_configuration`, `invalid_input`, `platform_not_configured`, `lock_conflict`, `missing_prerequisite`, `incompatible_infrastructure`, `shared_preparation_failed`, `command_failed`, `command_timeout`, `expected_output_missing`, `artifact_missing`, `artifact_ambiguous`, `artifact_invalid`, `artifact_stale`, `internal_error`, `interrupted`.

## Run directory (`.development/runs/<run-id>/`, Git-ignored)

- `build-result.json`: `schemaVersion`, `runId`, `projectRoot`, `mode`, timestamps, `durationMs`, `status`, `exitCode`, `requestedPlatforms`, `source` (git branch, revision, dirty flag), `configuration`, shared `prerequisites`, per-platform `compatibility`, `scheduling` (mode, parallelism, reason, probes), `sharedPreparation`, `platforms`, `trackedChanges`, `validationUpdates`, `limitations`.
- Each platform result: `status`, `profile`, `prerequisites`, `commands` (exit code, `durationMs`, log path, and a bounded `logTail` on failure), `artifacts` (selection, validation `evidence`, `preservedPath`), `applicationId`, `runtime`, `provenance` (config fingerprint, inputs changed during the run, revision, dirty flag, `cleanRevisionBuild`), `logs`, `failureCategory`, `message`.
- `execution.jsonl`: append-only events, each with `schemaVersion`, `runId`, `timestamp`, `type` and optional `platform`, `step`, `status`, `durationMs`, `message`. Event types: `run_started`, `config_missing`, `config_invalid`, `lock_conflict`, `prerequisite`, `compatibility`, `scheduling`, `step_started`, `step_heartbeat` (every 60 s), `step_finished`, `artifact_validated`, `platform_started`, `platform_finished`, `tracked_changes`, `validation_updated`, `run_finished`.
- `logs/<scope>.<step>.log` holds merged stdout and stderr. Values of environment variables whose names look sensitive (TOKEN, SECRET, PASSWORD, KEY, CREDENTIAL, AUTH) are redacted. Anything else the build prints is kept verbatim.
- `artifacts/<platform>/<artifact-id>/` holds copies of validated artifacts, checked by hash after copying.

## Config (`.development/build/config.json`, schemaVersion 1)

Every field is validated with the stdlib before any command runs. Unknown fields, duplicate IDs, unsafe paths (absolute paths or `..` escapes in project-relative fields) and unsupported schema versions are rejected.

```jsonc
{
  "schemaVersion": 1,
  "watchFiles": ["package.json", "plugins/**/*", {"path": "scripts/build.js", "onChange": "rediscover", "reason": "..."}],
  "prerequisites": [ /* shared prerequisite objects */ ],
  "preparation": [ /* shared commands, run once before any platform */ ],
  "platforms": {
    "<id>": {
      "watchFiles": [], "prerequisites": [], "preparation": [], "build": [ /* ≥1 */ ],
      "artifacts": [ /* ≥1 */ ], "runtime": {"devServerRequired": false, "...": "..."},
      "profiles": {"<name>": {"preparation|build|artifacts|runtime": "overrides"}}, "defaultProfile": "<name>"
    }
  },
  "execution": {"concurrentPlatforms": false, "concurrencyReason": "...", "maxParallelPlatforms": 0,
                "resources": {"minAvailableMemoryMBPerPlatform": 4096, "minFreeDiskMB": 10240, "minIdleCpusPerPlatform": 2}},
  "validation": {"<id>": {"<profile>": {"fingerprint": "...", "procedureHash": "...", "inputs": {}, "toolchain": {}, "runId": "...", "validatedAt": "..."}}}
}
```

**Command**: `id`, `command` (an argv array run without a shell), `workingDirectory` (project-relative, default `.`), `timeoutSeconds` (default 1800), `environment` (non-secret literal values), `requiredEnvironment` (names only; values are never printed), `expectedOutputs` (project-relative paths that must exist after the command succeeds), and `description`. A timeout or interrupt terminates only the process group the runner started.

**Prerequisite** (`id`, `type`, optional `message`, optional `identity` command whose bounded output becomes part of the toolchain fingerprint):
- `executable` `{name}`: found on PATH
- `path` `{path, kind: file|directory|any}`: project-relative, absolute or `~/`
- `environment` `{name}`: set and non-empty
- `command` `{command, workingDirectory?, timeoutSeconds?}`: exits 0
- `anyOf` `{checks: [...]}`: at least one check passes

**Artifact**: `id`, `type` (`android-apk` | `ios-simulator-app` | `file` | `directory`), exactly one of `path` or `glob` (a glob must match exactly one entry), plus:
- `applicationId`: required for app types.
- `requiredAbis` (APK) and `requiredArchs` (app).
- `requiredEntries`: ZIP entries for an APK; bundle-relative paths for an app or directory.
- `sameContentAs`: the build system's own output. Hashes must match.
- `metadataFile`: a Gradle `output-metadata.json`; its `applicationId` must match.
- `requireFreshOutput`: for workflows that always rewrite the artifact.

APK checks: valid ZIP, required entries present, ABIs under `lib/<abi>/`. App checks: `Info.plist` bundle ID, simulator platform, and Mach-O slices (arch and `LC_BUILD_VERSION` platform must be ios-simulator).

## Compatibility

The fingerprint is sha256 over: watched input hashes (sorted; a missing file hashes to null; a glob also hashes its match list), the effective procedure (schema, shared and platform prerequisites, preparation, watch list, profile), and the toolchain identities. A watched config.json is hashed canonically without its validation records, including when matched by a glob or watched parent directory. Possible states, compared with `validation.<platform>.<profile>`:

- `unvalidated`: no baseline. The procedure runs as a candidate.
- `unchanged`: the procedure runs.
- `changed_compatible`: only revalidatable watched inputs changed. Prerequisites and command resolvability are rechecked, then the procedure runs. A failure is reported with a note that the cause may be the app or obsolete infrastructure.
- `rediscovery_required`: a recorded toolchain identity or effective procedure changed, a watched file with `onChange: "rediscover"` changed, a watched file that existed at validation is gone, or (after a change) a command's executable or working directory can no longer be resolved. Nothing is built.

Provenance: an artifact is accepted only after every command succeeds. A successful incremental no-op build is accepted (the result records `changedDuringRun: false`) unless `requireFreshOutput` is set. If watched inputs or the Git revision change during a run, the result records `consistent: false`, and no baseline is written.

## Scheduling

Runs are sequential unless `execution.concurrentPlatforms` is true, more than one platform is runnable, and host probes show enough resources. The probes are CPU count minus 1-minute load, available memory (`vm_stat` on macOS, `/proc/meminfo` on Linux), macOS memory-pressure level, and free disk. A missing probe, memory pressure, or a threshold below its minimum forces sequential execution. Shared preparation always finishes before platform work starts. A `.build-runner.lock` in the runs directory prevents two runners from building the same project at once. The persistent lock file uses a nonblocking POSIX flock on a local filesystem (macOS/Linux). Kernel ownership, not JSON metadata, determines whether a run is active; stale metadata from any host does not block an unlocked file. Never unlink the lock file while runners may use it.

Unexpected exceptions finalize the run as failed (exit 1), or interrupted (130) for cancellation. Independent platform exceptions do not block other platforms. If the output filesystem itself is unwritable, final persistence may fail; the process still reports the failure. Repeated SIGINT/SIGTERM requests are idempotent. Command output is drained without waiting for background descendants to close inherited pipes. Invalid, nonpositive or nonfinite BUILD_RUNNER_HEARTBEAT_SECONDS values fall back to 60 seconds.
