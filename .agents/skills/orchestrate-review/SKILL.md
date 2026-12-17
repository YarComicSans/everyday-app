---
name: orchestrate-review
description: Prepare one integrated human code-review workspace by orchestrating human context, review projections, assets analysis and standards review against pinned task inputs. Validate each child report, preserve partial results and open one offline dashboard. Not implementation, automatic repair or device verification.
---

# Orchestrate review

Use the four existing review-preparation skills in one workflow. Their results remain independently inspectable, with the original report interactions and evidence. Never replace actual findings with an invented overall verdict.

## Provider selection

When invoked from Claude Code, explicitly pass `--context-provider claude`; from Codex pass `--context-provider codex`. Respect an explicit user override. For Human Context workers only, the shared runner otherwise uses `EVERYDAY_AI_PROVIDER`, then the invoking CLI environment, then Claude as the default. Do not silently fall back to a different provider. Existing Codex artifacts remain valid. `--codex PATH` remains the legacy Codex executable override.

This flag selects only Human Context workers; it does not migrate the projections or standards provider.

## Inputs

Resolve the repository root, base and head revisions, trusted coding-standards policy revision, and an explicit Markdown/text specification committed at head. The specification is the shared authority; do not read a dirty working-tree copy. Optionally accept an explicit local screenshot/video manifest following the review-assets contract. Never select an implicit latest run or fetch attachments.

```sh
S=.agents/skills/orchestrate-review/scripts/orchestrate.py
python3 -B "$S" run --root . --base BASE --head HEAD --policy TRUSTED_POLICY \
  --spec-path docs/specs/FEATURE.md --run-id REVIEW_ID --ai --native
python3 -B "$S" validate --root . --run-id REVIEW_ID
```

Add `--manifest PATH` to include supplied media. The `--ai` flag authorizes the existing model-backed projection and standards workflows and the canonical Human Context Builder pipeline. Native execution is a separate explicit opt-in with `--native`; only use it for trusted repository code, because disposable snapshots are not a security sandbox. Omit both flags for an offline deterministic review with explicit coverage limitations. No tools or packages are installed.

## Stages

1. Human context: invoke Human Context Builder’s standalone pipeline using only the pinned specification. Generate structured JSON and HTML with exact citation checks, an independent No AI Slop/fidelity audit; rejected content is reported for the update-review skill rather than automatically regenerated. If unavailable, show a formatted original specification and mark coverage partial.
2. Review projections: use the existing pipeline; deterministic code statistics remain available when model extraction is not requested. Validate the report's source evidence and editorial approval.
3. Assets analysis: inventory changed texts and supplied media through the existing skill. Visual judgment remains pending unless an explicitly reused assets run contains validated visual claims. Do not equate metadata or historical media with current appearance or device verification.
4. Standards review: run the existing static/native/semantic workflow. Preserve baseline failures and distinguish audited judgments from deterministic violations.

All stages are independent and run with bounded concurrency (default two). A blocked stage is identified with its own log and does not block others. Each stage writes its own immutable child run. A stage can be explicitly reused with `--reuse-context`, `--reuse-projections`, `--reuse-assets`, or `--reuse-standards` and an existing run ID. Reuse requires matching pinned inputs relevant to that stage and revalidation; never silently fall back to an unrelated run.

## Delivery

The parent run contains a single local HTML navigation report, shared input manifest, specification snapshot, stage logs, events and result manifest. It opens each child report in an isolated document pane, retaining the source and media controls and a full-report link. Keep parent and child run directories together; the report is offline, not a single portable HTML file. Show overall coverage, unavailable stages, and a read-only Review maintenance section identifying exact repairable report items or evidence gaps. Use update-review to assess and update an existing review; never add browser execution controls. Only open after validation; use `--no-open` when requested.

See [references/contract.md](references/contract.md). Do not change application code or commit unless requested.
