# Stage 5 — Report generation (`generate-report`)

Status: implemented, validated with a full AI acceptance run and accepted 2026-12-11. Skill: `.agents/skills/generate-report/` (linked from `.claude/skills/generate-report`). See [development-framework.md](development-framework.md).

## Purpose

The pipeline is meant to run unattended: an agent implements a feature, Stage 3 verifies it, Stage 4 reviews the evidence, and Stage 5 builds the report. The developer then opens the report to find out what they have to handle themselves. The report is that developer's to-do list. It is not an audit document. Work that automation settled, or can still do, sits below the to-do list. Stage 4 decides the verdicts and Stage 5 only presents them; no status is ever recomputed or reworded.

## How the design was chosen (2026-12-11)

- **Agreed answers:** the report is for the developer; the output is one HTML report; screenshots are embedded as downscaled previews; the report opens automatically.
- **Comparison of three variants** on review `stage4-sleep-timer-review-20261211` (in `report-variants/` of that run, Git-ignored):
  - A, script only: complete but flat.
  - B, script plus a checked AI summary: readable, but its next steps contradicted a later user decision, because the author had no access to decisions made after the review.
  - C, entirely AI-written: the most readable and accurate on audit, but its accuracy rested on an after-the-fact check, and it cost about 129k tokens.

  The user chose the hybrid. Scripts render every status, and a small AI brief adds explanations that are checked independently.
- **Drafted outside this chat.** A ChatGPT draft (`generate-report-human` → `generate-report`) went through four review rounds. The fixes from those rounds were:
  - a fixed validator replaced per-run check code;
  - downscaled previews replaced full-size embedding;
  - a decisions input was added;
  - "Your attention" is filled by default from the review's own data;
  - a failed result always becomes a decision, never a device check;
  - a bounded packet was added for the reviewer;
  - synthetic tests were added.

## Pipeline

All scripts use only the Python standard library. `sips` makes previews on macOS; where it is unavailable, previews are left out.

1. `prepare_report.py --root . --review-id ID --output DIR [--decisions FILE] [--preview EVIDENCE_ID ...]`
   - Checks the inputs: schema, the index, claims and spec hashes, input equality, roll-ups, counts and evidence IDs.
   - Writes the author packet and at most 4 previews (1200 px, 350 KiB each), recording each preview's provenance.
2. The author agent writes `brief.json`: a title, a short outcome, and at most 6 text sections, each citing claim/platform pairs. The author writes no HTML.
3. `render_report.py [--fallback]` renders the report with the fixed renderer. `validate_report.py` re-renders and compares byte for byte, so any edit to the HTML is rejected. It also rebuilds every status, count, decision and follow-up record from the source data.
4. `prepare_semantic_review.py` writes a source-derived packet, capped at 24 KiB and bound to the report hash. A fresh, independent reviewer writes `semantic-review.json`, with issues, advisories and limitations kept separate. Only issues fail the report.
5. At most one targeted repair and one recheck are allowed; otherwise the scripts-only fallback is delivered with that limitation stated. The report opens in the default browser unless the caller asks for no browser.

Budget: 40k tokens in total (author 15k, reviewer 18k, repair 7k) and 10 minutes.

## Routing ("Your attention" first)

| Group | Rule, first match wins |
| --- | --- |
| Explicit decision | `decisions.json` entry: accepted, deferred, action_required (human or automation), automation_follow_up |
| Decisions needed | `failed` with no decision: fix or accept |
| Deferred | `declared_limitation` |
| Manual verification | `physical_device` reason, or a physical-device or audio-capture follow-up; listed as proposed checks, not deadlines |
| Automation follow-ups | follow-ups that need UI interaction, a timed wait or unit tests, plus `inconclusive` and `blocked` results |
| Decisions needed | `unsupported_capability` with no owner |
| Unassigned | anything else |

Routing decides where a result is shown. It never changes the result's verification status. `decisions.json` is tied to the exact `review.json` hash. Each decision applies to one claim/platform pair and must give a note, a source and a date.

## Acceptance run (2026-12-11)

Output: `report-variants/K-full-ai-acceptance/` in the Sleep Timer review run, with the iOS ⋮ decision (accepted) as `decisions.json`.

- **Validation:** mechanical validation passed. The report hash matches the one the reviewer approved.
- **Your attention:** four manual device checks: pauses from the notification, headphones or a call; Android screen-off expiry; Android fade; Android ⋮ overlap. The iOS overlap is listed under known or accepted findings. There are 18 automation follow-ups, the unit-test item is merged into one, and 4 limitations are deferred.
- **Cost:** author 9.2k tokens / 4 s; independent reviewer 16.8k tokens / 17 s. In total about 26k tokens and about $0.005, using Haiku 5.5 for both.
- **Review:** passed with no issues. It recorded three advisories, plus the limitation that it could not see the screenshots.
- **Tests:** 29 synthetic unit tests pass, and the browser test passes, including at 390 px width.

## Open items

- `references/visual-selection.md` describes timelines and tables, but the brief holds only text and previews. Adding small structured blocks to the brief is a later extension.
- `decisions.json` was written by hand for the acceptance run. Who produces it in the unattended pipeline belongs to Stage 6.
- If the brief's wording degrades, upgrade the author model only. Statuses do not depend on the model.
