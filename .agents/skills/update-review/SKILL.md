---
name: update-review
description: Check an explicitly identified existing integrated code review for stale inputs, invalid evidence and repairable editorial findings. Retain valid unaffected stages, delegate bounded output repairs to the owning skill, and publish a new immutable review. Never repair application code or execute actions from the report.
---

# Update an existing review

Use this skill after review preparation when inputs changed, review coverage is incomplete, or the user requests a recheck. The report is read-only; the skill owns execution. Do not infer the latest run. Ask for an explicit review identity only if it cannot be resolved from context.

## Provider selection

When invoked from Claude Code, explicitly pass `--context-provider claude`; from Codex pass `--context-provider codex`. Respect an explicit user override. For Human Context workers only, the shared runner otherwise uses `EVERYDAY_AI_PROVIDER`, then the invoking CLI environment, then Claude as the default. Do not silently fall back to a different provider. Existing Codex artifacts remain valid. `--codex PATH` remains the legacy Codex executable override.

This flag selects only Human Context workers; it does not migrate the projections or standards provider.

## Assess

```sh
S=.agents/skills/update-review/scripts/update_review.py
python3 -B "$S" assess --root . --review EXISTING_REVIEW_ID
```

This checks pinned inputs, revalidates each child and separates retain, refresh, targeted repair and manual evidence needs. It does not call models or native tooling. Optional `--base`, `--head`, `--policy`, `--spec-path`, `--manifest` or `--no-manifest` propose changed inputs; defaults preserve the existing pins. Show which stages and exact items need attention and why. Application rule violations and failed application tests are not review maintenance issues.

## Update

```sh
python3 -B "$S" update --root . --review EXISTING_REVIEW_ID --run-id NEW_REVIEW_ID --ai --native
```

Use only explicit AI/native opt-ins relevant to the requested work. Pass the same proposed input flags if applicable. Existing valid child reports remain immutable and are reused. Only stale/invalid or unavailable stages are refreshed. For an audited rejected Human Context draft, invoke its targeted patch pipeline with exact audit scope, preserving every unrelated item. It allows at most two independently audited patch attempts. If feedback cannot be mapped automatically, inspect the exact rejected draft, audit and source. A source-grounded explicit patch may be supplied via `--context-patch PATH`: bind it to the draft digest and full audit feedback, map every issue to exact item indexes with reasons, and provide only the scoped replacements. The Human Context pipeline independently audits the complete patched briefing. If reliable scoping or evidence remains unavailable, retain/report the limitation rather than rewrite unrelated content. Visual evidence and semantic coverage limitations that need judgment or new evidence are not automatic refresh loops. Optional `--reuse-STAGE RUN_ID` incorporates an explicitly supplied separately validated replacement (context, projections, assets, standards). Every replacement is revalidated with pinned inputs.

Validate the new integrated report and preserve the original. Report exactly what was repaired, refreshed, retained, deferred or blocked. Never claim an unaudited repair passed. Use `--no-open` when requested. No application changes, browser execution buttons, local server or commits.
