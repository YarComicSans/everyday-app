# Stage 1 — Build preparation

Status: approved; Stage 1 implementation authorized on 2026-12-09.
Date: 2026-12-09. Branch: feat/verification-skill.
Parent specification: [development-framework.md](development-framework.md).

## 1. Goal and scope

Establish reusable, validated build procedures for local mobile applications independent of application language/framework. First prove the workflow on Everyday App for Android emulators and iOS simulators. Build discovery and deterministic execution are independently invocable. Existing project workflows take precedence over new scripts.

In scope: discovery, configuration, prerequisites, asset preparation, local builds, artifact validation, runtime requirements, compatibility checks, resource-aware scheduling, progress and structured results.
Out of scope: simulator boot/install/launch, feature testing, physical devices, cloud builds, publishing, signing for distribution, custom artifact caching, orchestration of other skills, source-code repairs.

## 2. Confirmed decisions

- Project knowledge resides in .development/build/.
- Configuration with optional custom scripts; reuse existing methods before generating new ones.
- Select build modes during discovery, based on existing infrastructure and local verification needs.
- Adaptive parallelism based on resources and project concurrency safety.
- Check compatibility after infrastructure changes; escalate only when needed.
- Runner uses Python standard library only.
- Use existing native build caches; no custom completed-artifact cache.
- Missing development tools are reported; request approval before installation.
- Execution results are stored in Git-ignored .development/runs/.
- Independent platforms continue after a platform-specific failure.
- Runner reports rediscovery needed; never invokes AI itself.

The user approved the detailed design and the four final review points on 2026-12-09:
- Universal framework source should eventually have its own version-controlled repository, with project configuration in the application repository. For this stage, develop in the existing everyday-app repository, keeping universal code portable.
- Preserve validated artifacts in the run directory.
- Allow deterministic updates of the validated compatibility fingerprint following successful safe revalidation.
- End Stage 1 at build and structural artifact validation; actual install/launch belongs to Stage 2.

Implementation was explicitly authorized on 2026-12-09. Subsequent stages still require separate approval.

## 3. Components and interfaces

### prepare-build (AI skill)

Inputs: project root, requested platform(s), optional build profile and existing configuration. Default target selection: supported local mobile platforms; explicit requests take precedence.
Responsibilities:
1. Read project instructions and existing saved knowledge.
2. Discover documented and executable build workflows, CI, manifests, lockfiles, native configurations and local prerequisites. Inspect source only when needed to understand build infrastructure.
3. Prefer existing complete scripts; compose existing commands if needed; create minimal custom wrappers only for missing automation. Do not replace existing workflows simply for uniformity.
4. Choose a simulator-compatible build mode, identify artifacts, application IDs, required runtime services, shared preparation, and platform concurrency safety.
5. Write a candidate configuration and discovery notes; invoke the runner to validate it. Mark each platform validated only after successful execution and artifact checks.
6. Diagnose configuration failures using bounded log excerpts. Correct only the build adapter within approved scope; report application failures rather than repair them. Escalate unresolved conflicts, missing tools, new dependencies, credentials and architecture changes.
7. Persist validated knowledge and explicit limitations. Partial platform validation must remain visible.

Outputs: config.json, discovery.md, optional scripts, validation run references and platform-specific validation status.

### build-runner (Python CLI)

Proposed invocation:
    python3 <framework>/build_runner.py --project <root> --platform android
    python3 <framework>/build_runner.py --project <root> --platform ios
    python3 <framework>/build_runner.py --project <root> --platform all

Optional --profile selects a discovered named profile; --check validates without running build commands; --run-id provides a unique caller-selected ID (collision rejected).
No model calls. No dependency on any other skill. Exit status and result JSON are the integration interface. Missing or incompatible config returns an actionable result rather than guessing commands. Python 3.10+ is a proposed baseline; check the host before implementation.

## 4. Persistent files

    .development/
      build/
        config.json
        discovery.md
        scripts/               # optional, only when necessary
      runs/                    # ignored by Git
        <run-id>/
          build-result.json
          execution.jsonl
          logs/
          artifacts/

Version-control reusable configuration, notes and necessary scripts; do not commit logs, generated artifacts or secret values. Framework source location/versioning remains an open framework-level decision; do not assume the global skill installation is tracked. No separate application worktree/project is required. Use the existing everyday-app directory and current dedicated branch; preserve unrelated edits.

## 5. Configuration contract (proposed v1)

JSON, schemaVersion=1. Reject unsupported versions, invalid required fields, duplicate IDs, unsafe run IDs and malformed paths before executing any command. Use stdlib validation; do not introduce a JSON-schema runtime dependency.

Top-level fields:
- schemaVersion: integer.
- watchFiles: project-relative paths or documented glob patterns for build infrastructure, including referenced scripts and relevant dependency/configuration files.
- prerequisites: shared checks.
- preparation: ordered shared commands.
- platforms: map of supported platform IDs (android, ios initially) to platform configuration.
- execution: scheduling policy, including whether concurrent platform execution is explicitly safe.
- validation: per-platform last validated infrastructure fingerprint, relevant toolchain identity and run reference; candidate/unvalidated profiles must not be represented as established.

Each platform contains prerequisites, ordered preparation and build commands, expected artifact descriptors, runtime metadata, and optional named profiles where needed. A single default profile is sufficient in v1; avoid generating unused alternatives.

Each command:
- id: unique identifier.
- command: nonempty array of executable and arguments, invoked without implicit shell evaluation.
- workingDirectory: project-relative directory, default ".".
- timeoutSeconds: positive timeout, configurable for long native builds.
- environment: explicitly configured non-secret values.
- requiredEnvironment: names only; check availability, not print values.
- optional expected outputs: files/directories that must exist after successful operation.

Complex shell flows should reference existing scripts or minimal explicit wrappers. A wrapper may invoke a shell deliberately; configuration is executable project code, not inert untrusted data. Do not execute unreviewed configuration from untrusted branches or sources. Support project-relative paths and explicitly declared external SDK/tool locations without unrestricted implicit interpolation.

Prerequisites use simple executable/path/environment checks and optional bounded version-check commands. Missing tools are not automatically installed. Existing declared dependency-install steps are permitted when part of the approved workflow; do not change manifests or lockfiles to make a build pass.

Artifact descriptors identify expected type (Android APK, iOS simulator .app), source path or unambiguous selection rule, application ID, and any applicable platform-specific validation command. Runtime metadata records whether a development server is required, its known command/port and other prerequisites; Stage 1 does not start or manage runtime services except as strictly required by an existing build workflow. Build-only operations must not deliberately boot or deploy to simulators.

## 6. Execution semantics

1. Resolve project root and configuration; create a unique run directory and initial manifest.
2. Record actual Git branch/revision, dirty state and relevant input fingerprints. A dirty build must never be described as a clean revision artifact.
3. Validate requested platforms, configuration, compatibility and prerequisites. Shared failures block dependent platforms; platform-specific failures block only that platform.
4. Execute shared preparation once, then platform preparation/build in declared order. Stop dependent steps after a failure.
5. Select sequential or concurrent platform execution using section 7.
6. Capture command exit code, monotonic duration, logs and expected-output checks. Handle timeout/interruption, terminate only owned subprocess groups where supported, and preserve partial evidence.
7. Validate and collect fresh artifacts; record runtime requirements. Write final result even for ordinary failures. Never claim a build succeeded from exit code alone.
8. Do not switch branches, commit, push, merge, reset, remove unrelated files or silently modify tracked application source. Compare tracked changes before/after and report unexpected changes; do not automatically revert them.

Use unique run IDs and prevent concurrent runners from mutating the same project build workspace (proposed project lock). A lock conflict is a reported blocker; do not delete a live lock. Existing native caches may be reused by their owning tools.

## 7. Adaptive parallelism

Discovery must explicitly establish that platform procedures do not conflict over mutable generated inputs, dependency directories or other resources. Unknown safety means sequential execution.

Runner checks CPU availability, memory pressure/available memory and disk space using supported local host probes. Do not infer adequate resources from CPU count alone. If probes are unavailable or thresholds are uncertain, run sequentially. Record scheduling choice and reason. Resource thresholds are conservative implementation parameters to be documented and validated, not universal requirements. Shared preparation completes before parallel platform work begins.

## 8. Compatibility and caching

Fingerprint the declared infrastructure inputs deterministically (sorted paths and content hashes, including missing-file state), the effective procedure and relevant toolchain identity. Do not confuse this fingerprint with an application artifact cache key. Normal source edits require building but not automatically rediscovery.

When fingerprints differ, recheck prerequisites, paths, supported commands and relevant configuration constraints. Attempt the existing procedure only when compatibility is reasonably established and side effects remain within scope; otherwise return rediscovery_required. A compiler error alone is not proof of obsolete infrastructure. Record changed inputs and reason for escalation. Successful revalidation updates the baseline through the discovery workflow or an explicitly documented deterministic validation update; failed validation must not overwrite a previously validated baseline.

Use native build/dependency caches normally; no runner-level reuse of completed APK/.app files in place of executing the build.

## 9. Artifact and provenance requirements

Require expected artifact existence, correct type, unambiguous selection and platform compatibility checks using already available project/toolchain mechanisms. For Android verify an APK suitable for requested emulator architecture/configuration; for iOS verify a simulator-targeted .app and relevant bundle metadata. Structural validation does not prove installation or launch; actual deployment belongs to Stage 2.

Avoid accepting a stale artifact left from an unsuccessful command. Use declared output paths, successful command results and build-system-supported provenance/freshness checks; do not require modification timestamps to change on a valid incremental no-op build. If provenance cannot be established, report inconclusive/invalid artifact rather than claiming success. Copy or otherwise preserve validated artifacts in the run directory with integrity metadata; if a project cannot safely export an artifact, report the limitation explicitly.

Record source revision, dirty state, configuration fingerprint, platform/profile, artifact hash or directory manifest hash, application ID, runtime needs and validation evidence. If relevant inputs change during a run, record the inconsistency and do not claim clean provenance.

## 10. Results and progress contracts (proposed v1)

build-result.json: schemaVersion, runId, projectRoot, source revision/branch/dirty state, start/end timestamps, overall status, requested platforms, scheduling decision, compatibility findings, shared preparation results, per-platform results, limitations.
Per-platform result: status, profile, command outcomes, durationMs, artifact descriptors and validation evidence, applicationId, runtime metadata, log paths, failure category and actionable message when applicable.
Use run-relative evidence paths wherever possible. A platform result exists even if blocked before compilation.

Platform statuses: passed, failed, blocked, rediscovery_required, interrupted.
Overall status: passed (all requested platforms passed), partial (at least one passed and another did not), failed, blocked, rediscovery_required, interrupted. Preserve per-platform statuses even when aggregate is partial.
Proposed exit codes: 0 all passed; 1 failed/partial; 2 invalid input/configuration or blocked prerequisite; 3 rediscovery required; 130 user interruption. Document precedence for mixed outcomes. --check success means checks passed, not application built.

execution.jsonl: append-only structured events with schemaVersion, runId, timestamp, event type, platform/step ID where applicable, status/message and measured duration where known. Emit start/end/failure and scheduling events. Stream readable terminal progress with real step states; no fabricated percentages or model calls. Logs remain inspectable by path. Avoid leaking credentials; do not print environment values, redact known sensitive values where practical and document that arbitrary build output may contain secrets. Keep results local.

## 11. Validation and acceptance criteria

User approved this detailed design on 2026-12-09. After implementation demonstrate:
- Discover Everyday App's existing build process and document reuse decisions. Avoid unnecessary changes to existing workflows.
- Persist a validated configuration for both local Android and iOS targets, or explicitly report a blocked platform.
- Produce and structurally validate emulator-compatible APK and simulator-compatible .app artifacts using the existing project infrastructure.
- Repeat both build procedures through the standalone runner with no AI infrastructure discovery. Report actual evidence; a blocked platform is not acceptance completion.
- Demonstrate independent platform requests and that a platform-specific failure does not prevent the other from executing.
- Demonstrate missing prerequisites, invalid config, command failure/timeout, missing/ambiguous artifacts and incompatible infrastructure produce honest actionable results.
- Demonstrate unchanged infrastructure reuse and changed-infrastructure compatibility handling.
- Demonstrate scheduling decisions for safe/unsafe parallelism and constrained resources with focused tests; do not force costly parallel native builds simply to prove a scheduling branch.
- Validate result/event format, artifact provenance, local progress and Git-ignore policy. Preserve unrelated edits and report tracked side effects.
- Use small synthetic alternative command configurations to test runner independence from Expo/RN. Do not claim actual Kotlin/Swift project validation unless performed.
- Use proportionate automated tests (stdlib unittest or equivalent existing project checks); do not introduce dependencies for testing.
- Provide run paths, measured results, checks, failures/limitations and implementation commit(s) for user review. Proceed to Stage 2 only after Stage 1 is accepted.

## 12. Review questions and boundaries

The eleven design choices and detailed design in sections 2–11 are approved. Implementation may resolve minor implementation details within these boundaries; record deviations and limitations. Framework extraction is deferred. No new tools/dependencies, project architecture changes, unspecified material behavior or conflicting requirements may be resolved without user approval. The skill may autonomously manage context/subagents after implementation is approved; keep the implementation narrow and avoid premature orchestration.

Current checkpoint: Stage 1 implementation authorized. No tool installation or subsequent-stage implementation authorized.
