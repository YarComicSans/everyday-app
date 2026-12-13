---
name: review-evidence
description: Review a feature specification against named verify-feature runs and produce a requirement-by-requirement verdict (review.json) with evidence references, deterministic roll-ups and proposed follow-ups. Use after feature verification, before report generation. Not for running tests or fixing defects.
---

# review-evidence

Stage 4 of the development framework. It turns verification evidence into a per-requirement, per-platform verdict. A passing verification run proves its selected objectives, not the whole spec, and this skill makes the difference explicit. Contract details: [REFERENCE.md](REFERENCE.md).

## Inputs

- The spec path, relative to the project root.
- One or more explicit verify-feature run IDs, all from the same application build. Never pick "the latest" run yourself.
- Optional: a JSON scope context with confirmed decisions, such as declared limitations.

## Procedure

1. **Index.** Run `python3 .agents/skills/review-evidence/scripts/review.py init --spec SPEC --run RUN_ID [--run ...] --review-id REVIEW_ID [--context CONTEXT.json]`. It refuses runs from different builds and evidence changed since the runs, and writes `.development/runs/REVIEW_ID/evidence-index.json`.
2. **Review with a separate agent.** Start a fresh subagent that did not drive the verification runs and has none of that session's context. Give it only the prompt in REFERENCE.md, "Reviewer brief", with the paths filled in. It reads the spec, the index and the scope context, opens screenshots only when needed, writes `claims.json`, and runs `finalize --dry-run` until the claims are valid. Do not write or edit claims yourself if you drove the runs.
3. **Finalize.** Run `review.py finalize --review-id REVIEW_ID`. It validates the claims, computes requirement statuses and writes `review.json`. Exit 2 means invalid claims: return the errors to the reviewer. Exit 3 means inputs changed after indexing: start a new review.
4. **Report back.** Give each requirement's overall status, every claim that is not `passed` with its reason, and the proposed follow-ups. Follow-ups are proposals: never start a verification for them without the user's approval.

## Boundaries

Evidence comes from the named verify-feature runs only, and nothing is run. Statuses come from the reviewer's claims and the script's roll-up; never adjust them by hand. The script checks integrity and consistency, while whether evidence supports a claim is the reviewer's judgment, recorded in each note.
