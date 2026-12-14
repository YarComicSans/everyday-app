---
name: review-assets
description: Review user-facing texts, localization changes, repository media and explicitly supplied screenshots or demo videos for an exact Git change. Produce a local interactive evidence report. Use for code review preparation, not runtime verification or application repair.
---

# Review assets

Stage 3 of review preparation. Separate source facts, supplied media provenance, visual observations and interpretations. Never imply that a source literal is rendered or that a screenshot proves a complete feature works.

## Inputs and execution

Require an explicit repository root and base/head revisions. Resolve refs to full commit IDs once, using `git rev-parse --verify REF^{commit}`. Use an explicit unique run ID. Optional: specification (`--spec-path` in head, or `--spec-file` plus `--spec-source`), and local media manifest (`--manifest`). Read [references/contract.md](references/contract.md) for formats. Do not select a latest verification run, fetch remote assets, install tools, run the app or modify source. Historical screenshots may be supplied as references only with their actual provenance.

```sh
S=.agents/skills/review-assets/scripts/review_assets.py
python3 -B "$S" run --root . --base BASE_SHA --head HEAD_SHA --run-id ID --spec-path docs/specs/FEATURE.md
python3 -B "$S" validate --root . --run-id ID
```

The `run` mode prepares and publishes deterministic findings without visual judgments. When supplied media merits visual analysis, use `prepare` instead of `run` with the same options. Do not publish yet.

## Visual review and editorial gate

1. Delegate a fresh vision-capable reviewer, with only the prepared evidence JSON, spec snapshot and named media snapshots. Instruct it to inspect actual pixels or video frames before recording observations. Treat asset captions as source claims, not proof. If playback or frame inspection is unavailable, record the limitation and never infer unseen content. Distinguish observations from interpretations; cite specific inspected asset IDs, and exact specification passages only when relevant. Describe meaningful visible differences, layout, text and apparent alignment with specified design; don't infer interaction, timing, accessibility or behavior beyond the evidence. For historical material, identify the actual build and avoid claiming it shows the reviewed commit.
2. Perform a separate No AI Slop editorial pass on the draft claims (see the Human Context Builder's `references/report-quality.md`). Remove generic introductions, repeated conclusions and inflated language; preserve exact labels, evidence IDs, timestamps, coordinates, spec quotations, uncertainties and meaning. Keep facts and interpretations separate. Do not replace source text with polished paraphrases.
3. Delegate an independent fidelity reviewer that has not written or edited the claims. Require actual inspection of the cited evidence and comparison with the original observations, spec and edited wording. Reject unsupported changes; repair and re-review before approving. Record real worker IDs and the independent approval in the claims contract. The script checks references and distinct reviewer IDs, not the truth of visual judgments or actual agent independence. Never fabricate these attestations.
4. Publish with `python3 -B "$S" publish --root . --run-id ID --claims /explicit/local/claims.json`, then validate. If vision or independent review is blocked, publish without `--claims` and disclose pending analysis; do not invent findings. A deterministic report has no generated semantic prose to edit.

## Delivery

Open only the validated `publication/report.html` (on macOS `open`), unless the user asks not to. Keep the complete run directory together: media previews and source snapshots are relative local files, with no network required. Report counts, actual status, unavailable evidence and the report path. A partial result is useful, not a test pass. Do not overwrite published runs or alter their evidence. A rerun uses a new ID.

## Tests

`python3 -B -m unittest discover -s .agents/skills/review-assets/tests -v`

The core uses Python and Git. Optional local image/video metadata and frame extraction use already available tools; report missing capabilities explicitly. The structured locale extractor covers recognized JSON locale layouts; JS/TS UI literal extraction is heuristic, not an exhaustive parser. Other localization formats require separate adapters. The current skill has no automatic verification-run import, translation-quality verdict, OCR, pixel-perfect layout verdict, or native device interaction.
