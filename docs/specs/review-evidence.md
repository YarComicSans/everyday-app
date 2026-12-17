# Stage 4 — Evidence review

Status: design approved (17abbad); implemented, validated with a live review and accepted 2026-12-11.
Development branch: `feat/verification-skill`. Baseline: Stage 3 complete for simulator scope (`12c7d58`).

## Purpose

Turn verification evidence into a requirement-by-requirement verdict against the feature specification. A verification run proves the objectives it selected. It does not prove the spec: the Sleep Timer run verified expiry only, and Rule 6 alone bundles pause, fade, saved position and volume restore. Stage 4 makes that gap explicit, with evidence for every claim of success and a reason for every claim left unverified. Its output is the machine-readable input to Stage 5, report generation.

## Decisions (user, 2026-12-11)

1. Statuses: `passed`, `failed`, `blocked`, `inconclusive`, `partial`, `not_verified`. `not_verified` always carries a reason.
2. Evidence: explicitly named verify-feature runs only (results, events, screenshots). No unit-test output, and Stage 4 runs nothing.
3. Reviewer: a separate agent that did not drive the verification runs reviews from files only.
4. Gaps: recorded, with a proposed follow-up verification. Never executed without approval.

## Inputs

- The spec path, for example `docs/specs/sleep-timer.md`.
- One or more explicit run IDs under `.development/runs/`. Never "the latest".
- Optionally, confirmed scope decisions: the same kind of JSON context as Stage 3.2 planning, such as "the audio fade is a declared simulator limitation".

Every cited run must come from the same application build: the build run ID recorded in its Stage 2 simulator result. Mixing builds is rejected, because evidence from different code cannot be combined into one verdict.

## Workflow

1. **Index (script).** `review.py init` creates the review folder and `evidence-index.json`. It lists the requested platforms, the spec hash and the build. For every run it lists each objective with its status, expected behavior, assertion method and note, and each piece of evidence with a stable ID, path, sha256 and timing, for example `r1:android:paused-after-deadline:assertion` or `r1:ios:paused-after-deadline:screenshot:ab633acb`. The index is the reviewer's map: it reads the index and opens screenshots only when needed, instead of crawling run folders.
2. **Review (separate agent).** A fresh subagent receives the spec, the index, the optional scope context and the contract, and nothing from the verifying session. It breaks the spec into checkable claims (below), assigns each claim a status per platform, cites evidence IDs or a `not_verified` reason, and writes `claims.json`. It may open screenshots and read event lines, but it judges only what the evidence shows.
3. **Validate and roll up (script).** `review.py finalize` validates `claims.json` against the index. It then computes every requirement's per-platform and overall status from its claims and writes `review.json`. The agent never sets roll-up statuses itself.
4. **Gaps.** For each claim that is not `passed`, the reviewer may add a follow-up proposal: an objective sketch in Stage 3.2 plan terms, plus the capability it needs. Proposals are recorded only; running them is a separate, approved verify-feature task.

## Claims

A requirement is one spec item: a User flow step, a Rule, or a Verification bullet. A **claim** is one independently observable behavior within it. Compound requirements must be split, for example Rule 6: `6a` pauses at the deadline, `6b` volume fades over the last ~10 s, `6c` Resume Position saved, `6d` volume returns to normal. Each claim has:

- `id` (for example `rule-6a`), `requirement` (for example `Rule 6`), and `sourceRef` (a heading or a short excerpt of at most 200 characters);
- `text`: the behavior in one sentence;
- `platforms`: the platforms it applies to, for example only `android` for the screen-off check;
- per platform:
  - `status`: `passed`, `failed`, `blocked`, `inconclusive` or `not_verified`. `partial` is roll-up only.
  - `evidence`: index IDs. At least one is required for `passed`, `failed` and `inconclusive`.
  - `reason`: required for anything other than `passed`. For `not_verified` it starts with one of `out_of_scope` (the selected flow did not exercise it), `unsupported_capability` (for example audio), `physical_device`, or `declared_limitation` (accepted in the scope context).
  - `note`: what the evidence shows, in the reviewer's words, at most 500 characters.
- `followUp` (optional): a proposed objective and the capability it needs.

Status meanings:

- `passed`: the cited evidence shows the behavior.
- `failed`: the evidence shows the opposite behavior. This is an application defect claim, so it must cite the contrary observation.
- `blocked`: verification was attempted, but the automation could not establish the state.
- `inconclusive`: evidence exists but cannot decide the claim, for example timing resolution coarser than the claim needs.
- `not_verified`: no relevant evidence, with the reason category.

## Roll-up (deterministic)

Per requirement and platform, over its claims:

1. Any `failed` makes it `failed`.
2. Otherwise, if all claims are `passed`, it is `passed`.
3. Otherwise, if at least one claim is `passed`, it is `partial`.
4. Otherwise (no claim passed), the first that applies of `blocked`, `inconclusive`, `not_verified`.

Overall, per requirement across its platforms, the same order applies. `passed` requires every applicable platform to pass. The review also reports counts per status, and the fraction of claims passed per platform. No single "feature passed" flag exists unless every requirement passed.

## Validation (`review.py finalize`)

- **Shape:** schema conformance, unique claim IDs, known statuses and reason categories, size limits.
- **Coverage:** every requirement heading in the spec's Solution, User flow, Rules and Verification sections has at least one claim. A requirement deliberately excluded needs an explicit `not_verified` claim. Nothing is silently dropped.
- **Evidence integrity:** every cited ID exists in the index, and every file still matches its sha256. Evidence for platform X comes from platform X.
- **Consistency:**
  - `passed` cites at least one evidence item from an objective that passed;
  - `failed` and `inconclusive` cite evidence;
  - `not_verified` cites none and has a reason category;
  - claims for platforms outside the run's requested platforms are `not_verified` with a reason.
- **Freshness:** the spec hash, the build and the run results match the index. If they changed after `init`, `finalize` refuses and asks for re-indexing.
- **Reviewer declaration:** `claims.json` records `reviewer.independent: true` and a short description of how the reviewer was isolated. The script cannot verify isolation; the skill procedure enforces it and the report states it.

The script checks structure, integrity and consistency. Whether a screenshot really shows "Play" is the reviewer's judgment, recorded in `note`.

## Storage and contract

```text
.development/runs/<review-id>/      # Git-ignored, like other runs
  review-input.json                 # spec path and sha256, run IDs, scope context sha256, build
  evidence-index.json               # produced by init
  claims.json                       # written by the reviewer
  review.json                       # produced by finalize: claims, roll-ups, counts, follow-ups
```

`review.json` has `schemaVersion: 1` and is the Stage 5 input contract. Evidence is referenced in place by run-relative path and sha256, never copied. The skill is `.agents/skills/review-evidence/`: SKILL.md, REFERENCE.md, `review.schema.json`, `scripts/review.py` (standard library), tests, and a `.claude/skills` symlink. JSON goes to stdout; exit codes are 0 for success, 2 for invalid and 3 for refused as stale.

## Acceptance

- **Offline tests:** index building from synthetic runs; mixed-build rejection; coverage gaps; every consistency rule; roll-up for all status combinations; stale-input refusal; follow-ups recorded but never executed.
- **Existing tests:** the Stage 1–3 tests still pass.
- **Live review:** one live review of the Sleep Timer spec, run by a separate reviewer agent against two runs on the same build (`stage32-combined-build-20261210`): `stage34-expiry-verify-20261210` (expiry) and `stage33-notes-verify2-20261210` (activation and cancellation). Expected shape:
  - Rule 6 is `partial` on both platforms: 6a passed; 6b the fade is a declared limitation; 6c and 6d are not verified.
  - Rule 3 is `partial`: picking Off ends it (passed); restart on re-pick is out of scope.
  - Rules 5 and 7 are `not_verified`, out of scope.
  - The Android screen-off Verification bullet is `not_verified`, physical device.
  - Follow-ups are proposed for the coverable gaps.
- **Changes:** no application changes and no device use.

## Out of scope

- Report formatting and authoring (Stage 5).
- Running tests or verifications.
- Defect triage or repair.
- Reviewing unit-test output (excluded by decision 2).
- Multi-feature or regression reviews.

## Implementation and live review (2026-12-11)

Implemented as `.agents/skills/review-evidence/`:

- SKILL.md, REFERENCE.md (including the reviewer brief), and `review.schema.json`;
- `scripts/review.py`, with `init` and `finalize [--dry-run]`;
- 16 offline tests, and a `.claude/skills` symlink.

Decisions taken during implementation:

- **Build identity:** taken from the Stage 2 artifact, using the iOS manifest digest or the Android APK digest. The first live `init` exposed this difference, and the test fixture now mirrors both shapes.
- **Subheadings:** items under subheadings inside a covered section are deliberately included as requirements. Over-including is safer than letting a spec item escape review.

Live review `stage4-sleep-timer-review-20261211`:

- **Inputs:** the Sleep Timer spec, runs `stage34-expiry-verify-20261210` and `stage33-notes-verify2-20261210` (both on build `stage32-combined-build-20261210`), and the Stage 3.4 planning context.
- **Index:** 17 requirements and 147 evidence items.
- **Reviewer:** a fresh subagent with no session context, working on a read-only copy of the inputs. It wrote 50 claims, and the dry-run was valid on the first finalize.
- **Finalize:** run against the original files; freshness verified.

Results:

- Requirements: 3 passed (User flow 1–3), 8 partial (Solution, User flow 4, Rules 1, 2, 3, 4, 6, 9), 5 not_verified (Rules 5, 7, 8, Verification 1, 2), and 1 failed (Verification 3, on iOS). `featurePassed` is false.
- Claims: Android 22 passed, 2 inconclusive, 26 not_verified. iOS 24 passed, 1 failed, 23 not_verified.
- 28 follow-ups proposed, none run.
- The expected shape from the design was confirmed: Rule 6 and Rule 3 partial; Rules 5 and 7 not verified; Android screen-off not verified (physical device).

Findings:

1. **Probable application defect (Verification 3, iOS).** In the simulator screenshot `r1:ios:paused-after-deadline:assertion`, with native controls shown, the ⋮ button sits on top of the native mute/Volume button in the top-right of the inline player. The scope context had treated control overlap as a physical-device check, but the simulator evidence shows the opposite, so the reviewer marked it `failed` and asked for confirmation on a device. Defect repair policy is still an open framework decision; no fix was attempted. **User decision 2026-12-11:** keep the app as is; the overlap stays a known, recorded finding and the requirement stays `failed`.
2. **Index limitation.** Observation text is cut at 1,500 characters, and agent-device's own `--settle` diffs are also truncated. As a result, the Android toast (User flow 4) is `inconclusive`. **Applied 2026-12-11:** the index excerpt now uses the runner's 6,000-character cap. A rebuilt index (`stage4-sleep-timer-review2-20261211`) has no excerpt at the cap; the longest is 2,153 characters. The Android activate-timer diff still ends with agent-device's own "… changed lines truncated", so the toast was never captured and the claim stays `inconclusive`. No re-review was run because the evidence did not change. Remaining candidate (verify-feature, needs a new Android run): capture an explicit snapshot or text wait right after toast-producing actions.
3. **Reviewer judgment calls recorded in claims:**
   - The iOS toast passed from accessibility text alone.
   - The wall-clock part of Rule 2 passed only for uninterrupted playback.
   - Rule 9's rounding boundaries (4:01, under a minute) were not verified.
   - The iOS simulator's Volume control reads 0% throughout, so volume claims rely on the declared limitation.
