---
name: implement-feature
description: Autonomously implement an agreed feature from a specification file on an isolated feature branch. Discover repository tooling, manage context and subagents, verify essential behavior and deliver a local commit without routine user intervention.
argument-hint: "<spec-file>"
disable-model-invocation: true
---

# Implement feature

Implement the supplied specification, not merely a plan. Own the work from discovery through local commit. This skill is self-contained: use normal agent, Git, filesystem, documentation and execution tools; do not invoke other skills or require tickets.

## 1. Authority and autonomy

The spec defines intended behavior; repository instructions define development constraints. Read both. Preserve scope and existing behavior.

Proceed automatically on routine implementation decisions, task decomposition, agent selection, test selection, debugging, refactoring within the feature, and verification. Do not ask for approval of plans, test seams or ordinary reversible decisions.

Ask the user only when a decision is necessary about:
- Conflicting requirements, including a material conflict between the spec and documented constraints.
- Adding or replacing a dependency (including development or native dependencies).
- Changing architecture or established module boundaries, public contracts, persistence models or infrastructure beyond the agreed design.
- Material user-visible behavior not determined by the spec or established conventions.

Present the relevant evidence, options, recommendation and consequences in one concise question. Group related decisions. Continue independent work where safe; do not assume an answer. Record the answer in the task state. If required access, tooling or execution is blocked, attempt safe alternatives, then report the concrete blocker rather than inventing results or silently broadening authorization.

## 2. Initialize and isolate

- Resolve and read the entire spec (absolute or relative path). Identify repo root, applicable instructions, conventions and relevant ADRs; inspect Git status, branches, remotes and recent history.
- Derive the feature slug from the spec. Discover branch naming rules from documented policy, then established branch names; default to feat/<kebab-case-slug> if none exist.
- Every new feature must have a dedicated branch, never develop directly on the default branch. Resume an existing branch only if demonstrably associated with this spec. Avoid collisions; never overwrite or reset a branch.
- Choose the appropriate base from repository policy and available Git state (normally the current default-branch upstream after a safe fetch); record its SHA. Do not merge, rebase, stash, discard or commit unrelated changes.
- Prefer an isolated Git worktree if the user's working tree is dirty or switching would interfere with their work. If the spec or essential inputs are untracked, make a read-only reference or copy into the isolated workspace as appropriate; never silently drop relevant inputs. If the intended base cannot be established safely, report the blocker.
- Record baseline failures when needed to distinguish feature regressions from existing problems. Do not push, open PRs, deploy, or merge to the default branch unless explicitly requested.

## 3. Discover the project, not a presumed stack

Build a compact project profile using repository instructions, CI workflows, manifests, lockfiles, build configuration, existing source and tests:
- Languages, runtimes, framework versions, modules and entry points.
- Package manager, build system, formatting/linting, type/static analysis, test runners and relevant commands.
- Architecture, domain vocabulary, existing abstractions and test style.
- Platform-specific behavior, environment requirements and available verification tools.

Repository-defined commands take priority over generic defaults. Use installed versions and matching official documentation or local API definitions when uncertain. Never guess APIs, commands, paths, dependency versions or test outcomes. Install only already-declared dependencies when needed, following repository conventions; new dependencies require approval. For polyglot repos discover tooling per affected module. If no relevant check exists, use the smallest feasible direct verification without introducing tooling.

### Establish the coding baseline

- Discover existing coding standards in repository instructions, style guides, formatter/linter configuration, editor configuration, CI and module-specific documentation. Read representative maintained source and tests in the affected modules, including comparable features and public interfaces.
- Explicit documented rules and enforced tooling take precedence over inferred conventions. Infer missing conventions from recurring, coherent patterns in representative code, not isolated legacy examples, generated files or accidental inconsistencies.
- Capture a concise coding baseline covering relevant naming, formatting, module/file organization, interfaces, error handling, state and resource ownership, dependency direction, testing style and documentation. Cite source paths or configuration for inferred rules. Distinguish established rules from newly selected defaults.
- If no adequate written baseline exists, create a concise repository-level CODING_STANDARDS.md (or extend the existing equivalent in its conventional location without duplicating rules). For mixed-language repositories, separate shared principles from language/module-specific conventions. Commit the baseline with the feature so future agents can reuse it.
- For a greenfield repository or genuinely new codebase without representative source, establish the initial coding baseline and minimal project structure yourself before implementing. Use idiomatic conventions for the agreed language/framework, clear module responsibilities, simple interfaces, consistent naming, predictable error handling, and proportionate testing. Follow official ecosystem guidance and available tooling. The first implementation must demonstrate the baseline in practice.
- Establishing a missing baseline or initial code organization is an autonomous responsibility, not an approval checkpoint. The existing approval rules still apply to unresolved technology choices, new dependencies, material architectural decisions and changes to established architecture. Do not impose a new style on unrelated existing code, add tooling dependencies without approval, or codify preferences unsupported by evidence as existing rules.
- Give every implementation worker the baseline path and relevant module-specific rules; use the same baseline during review. Update it only when a durable convention is established, not for every feature-specific decision.

## 4. Plan and manage context

Maintain a concise task-state record outside the tracked source tree (for example in an agent scratch directory accessible to the orchestrator and workers). Treat it as the handoff source of truth. Include:
- Spec path and stable reference or snapshot; repo/worktree, branch and base SHA.
- Project profile, coding baseline path and applicable module rules, and exact verification commands.
- Requirement IDs or spec headings, task dependencies, status and evidence.
- Relevant file paths and symbols, decisions with sources, known failures, remaining tasks and next action.

Plan only necessary implementation slices in dependency order. Include edge cases and lifecycle/error paths required by the spec. Prefer vertical slices that exercise meaningful behavior. Do not create tickets, large design documents or speculative abstractions.

Own the context budget:
- Read narrowly after initial discovery; use search, file ranges and pointers rather than loading whole directories or repeated logs. Keep tool outputs bounded; retain exact error excerpts and references, not verbose transcripts.
- If context usage is measurable, target a handoff or compaction around 60–70% of usable context and leave headroom for tools and reasoning. Do not treat that threshold as an exact measurement when metrics are unavailable.
- Checkpoint after each meaningful slice and before delegation, compaction, context reset or major phase transition. On context pressure, repeated mistakes, lost constraints or excessive unrelated detail, stop expanding the current context and use a fresh worker or supported compaction/reset. If unavailable, reduce scope of reads and resume from the record.
- After any reset, re-read the spec, task state, relevant instructions, Git state and current diff before changing code. Verify important claims against their original source. Do not rely on a summary alone.
- Never invent token counts or claim a context reset that did not occur. If the platform offers no token telemetry, use qualitative signals and task boundaries instead.

## 5. Execute and delegate

The orchestrator owns task assignment, integration, requirements, context budget and final verification. Use subagents only when likely to improve elapsed time or reduce context risk. Small or tightly coupled changes should remain single-agent.

- Parallelize independent investigation, implementation slices or review when beneficial. Keep dependent work sequential. Bound concurrency according to available resources, task independence and coordination cost.
- Give each worker a narrow brief: objective, spec/decision pointers, relevant paths, owned files or interface, base SHA, constraints, expected checks, and reporting format. Prefer fresh context and minimal duplication.
- For concurrent writers, isolate each in its own worktree/branch using repository naming rules, with the correct feature base. Assign disjoint ownership or stable interfaces; never allow uncontrolled overlapping edits.
- Workers report changed files/commits, exact checks/results, evidence, unresolved issues and decisions needed. A worker does not independently change the spec, add dependencies, or make reserved decisions.
- Review worker changes, integrate in dependency order, resolve conflicts against actual requirements, and run affected checks. Never assume worker claims are verified merely because they report success.
- If delegation or worktrees are unavailable, implement serially on the feature branch. Clean up only temporary worktrees and branches created by this run after successful integration; preserve unmerged work.

## 6. Implement and test proportionately

- Follow repository conventions, reuse existing interfaces/components and implement the smallest coherent change that meets the spec.
- Test meaningful behavior through stable/public interfaces. Prioritize explicit verification requirements, complex business logic, regressions, boundaries and failure paths with real risk. Avoid duplicate coverage, trivial wiring tests, snapshots without value, and tests of private implementation details.
- Use a failing test first where it is useful for risky logic or a reproducible bug; otherwise implement and verify directly. No mandatory universal TDD, coverage targets or test-seam approval.
- Reuse existing test infrastructure. Do not introduce a new framework or dependency to test a feature without approval. For simple UI or configuration changes, a targeted build, smoke check or manual observation may be more appropriate.
- Run focused checks during implementation; inspect actual failures, fix root causes and retry only with a reason. Do not weaken checks, disable assertions, hide errors, or make unrelated cleanup changes.
- Verify language/framework specifics against the project profile, not fixed assumptions.

## 7. Verify, review and repair

- Compare the complete feature diff with the spec and base SHA. Maintain lightweight requirement-to-evidence traceability; group trivial requirements instead of producing bureaucracy.
- Run explicit spec verification and repository-required checks. Select additional checks proportionately to changed modules and regression risk; run the full suite when mandated or warranted by broad impact, shared code or uncertainty.
- Review for missing requirements, scope creep, regressions, error handling, lifecycle/concurrency bugs, security/data integrity issues and the established coding baseline (documented, enforced and inferred conventions). For substantial changes, use a fresh independent reviewer if available. For small changes, a deliberate self-review is sufficient.
- Fix actionable findings automatically and rerun affected checks. Re-review material corrections. Distinguish pre-existing failures with evidence.
- Never equate compiling, a mock or an emulator with a real device check when the spec requires actual device behavior. Attempt required verification when possible; explicitly identify inaccessible environments and remaining manual checks.
- Stop repeating identical failed attempts. Investigate the cause, change strategy or report a blocker.

## 8. Deliver

Commit only verified feature-related changes to the dedicated branch, following repository commit conventions. Include associated tests and documentation where needed. If verification is blocked but implementation is coherent, commit only if safe and label verification pending. Never commit unrelated user changes, secrets or temporary task-state records.

Report concisely:
- Branch, base and commit(s).
- Implemented behavior and material deviations or decisions.
- Checks actually run and outcomes, including relevant pre-existing failures.
- Unverified requirements, blockers and next actions.
- Status: complete and verified / implemented, verification pending / incomplete.

Do not claim success if required behavior is absent or required verification is outstanding. Do not wait for user approval at routine stages; execute the full workflow in the current run within available permissions.
