# review-evidence — contract

Design and decisions: [docs/specs/review-evidence.md](../../../docs/specs/review-evidence.md).

## Files (`.development/runs/<review-id>/`, Git-ignored)

| File | Written by | Content |
| --- | --- | --- |
| `review-input.json` | `init` | Spec path and sha256, run IDs, platforms, build per platform, sections, scope context |
| `evidence-index.json` | `init` | Input, requirements to cover, runs, and evidence items with stable IDs |
| `claims.json` | reviewer | Claims and per-platform results (schema `$defs.claims`) |
| `review.json` | `finalize` | Claims, requirement roll-ups, counts, follow-ups; the Stage 5 input (`$defs.review`) |

## Requirements

`init` extracts the items to cover from the spec's Solution, User flow, Rules and Verification sections (change them with `--section`). It takes top-level numbered or bulleted items, including those under subheadings, as `"<Section> <n>"`, for example `Rules 6` or `Verification 2`. A section with no list items is one requirement named after the section. Every requirement needs at least one claim.

## Evidence items

Evidence IDs use the run alias (`r1`, `r2`, … in the order given), the platform and the objective:

- `r1:ios:paused-after-deadline`: the objective's status, attempts, expected behavior, assertion method and note, and timing.
- `r1:ios:paused-after-deadline:assertion`: the screenshot that backed a visual assertion.
- `r1:ios:paused-after-deadline:screenshot:<id>`: any screenshot taken during the objective.
- `r1:ios:paused-after-deadline:event:<line>`: an observation, hold or mark event, with up to 6000 characters of snapshot text (the runner's own cap) and the time since each mark.

Screenshots are referenced in place, by path and sha256.

## Claims

```json
{"schemaVersion": 1,
 "reviewer": {"independent": true, "isolation": "Fresh subagent; read only the spec, the index and screenshots."},
 "claims": [{
   "id": "rule-6a", "requirement": "Rules 6", "sourceRef": "Rule 6: the Video pauses as a manual pause would",
   "text": "Running playback pauses by itself when the timer runs out.",
   "platforms": ["android", "ios"],
   "results": {
     "android": {"status": "passed", "evidence": ["r1:android:paused-after-deadline:assertion"], "note": "..."},
     "ios": {"status": "not_verified", "evidence": [], "reason": "out_of_scope: ...", "note": "..."}},
   "followUp": {"objective": "...", "capability": "deterministic_wait"}}]}
```

- Split compound requirements into separately observable claims, for example `rule-6a`, `rule-6b`.
- Statuses: `passed` (evidence shows it), `failed` (evidence shows the opposite: an application defect claim), `blocked` (attempted, but automation could not establish it), `inconclusive` (evidence cannot decide it), `not_verified` (no relevant evidence).
- `passed` cites evidence and at least one item from an objective that passed. `failed` and `inconclusive` cite evidence and give a reason. `blocked` gives a reason. `not_verified` cites nothing, and its reason starts with `out_of_scope:`, `unsupported_capability:`, `physical_device:` or `declared_limitation:`.
- A claim for a platform no named run covered must be `not_verified`.
- A `followUp` is allowed only on claims not passed on every platform. It is recorded, never run.

## Roll-up

Per requirement and platform:

1. Any `failed` makes it `failed`.
2. Otherwise, all `passed` makes it `passed`.
3. Otherwise, any `passed` makes it `partial`.
4. Otherwise, the first that applies of `blocked`, `inconclusive`, `not_verified`.

The overall status of a requirement applies the same rule across its platforms. `featurePassed` is true only if every requirement's overall status is `passed`.

## Commands (from the project root)

```text
python3 .agents/skills/review-evidence/scripts/review.py init --spec SPEC --run RUN [--run RUN ...] --review-id ID [--context CTX.json] [--platform P ...] [--section NAME ...]
python3 .agents/skills/review-evidence/scripts/review.py finalize --review-id ID [--claims PATH] [--dry-run]
```

Exit codes: 0 success, 2 invalid (for `finalize`, `errors` lists every problem at once), 3 stale (the spec, a run result, its events or an evidence file changed after `init`).

## Reviewer brief

Give the separate reviewer exactly this, with the paths filled in:

> You are the independent evidence reviewer for a feature verification. You did not run the verification. Work only from these files:
>
> - spec `<SPEC>`;
> - evidence index `<REVIEW_DIR>/evidence-index.json`;
> - the screenshots it references, when needed;
> - the contract `.agents/skills/review-evidence/REFERENCE.md`.
>
> The index's `input.context`, if present, holds confirmed scope decisions; treat them as user decisions, not evidence. Break every requirement in the index into separately observable claims, and give each claim a status per platform. Cite evidence IDs for what the evidence actually shows. State plainly what the evidence does not show, and never infer success from a related objective. Record what you saw in `note`. Add a `followUp` for gaps a future verification could close. Write `<REVIEW_DIR>/claims.json` and run `review.py finalize --review-id <ID> --dry-run` until it is valid. Report the claim count and any judgment calls in a few lines. Do not edit any other file.
