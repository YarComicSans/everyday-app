---
name: generate-report
description: Generate and open a human-first report from an explicitly named finalized Stage 4 evidence review. Surface outstanding human decisions and actions first, retain automation results in details, and validate against authoritative source records. Not for verification or repair.
---

# Generate report — Stage 5

## Purpose

In the unattended implementation → verification → review → report pipeline, the developer should immediately see what only they can decide or do. Do not ask them to repeat work that automation has settled or present an accepted defect as an outstanding fix. Stage 4 owns evidence verdicts; authorized later decisions own disposition. Neither replaces the other.

## Inputs and budget

- Require repository root and explicit review ID. Optional --decisions JSON binds later decisions to the exact review digest. An explicitly named framework-spec section may be used instead: normalize only documented decisions into that JSON and give the independent reviewer the original source. Never select latest implicitly or infer approval from a proposal.
- Default total Stage 5 budget: 40k model tokens and 10 minutes elapsed; reserve 15k author, 18k independent reviewer, 7k repair/recheck. The reviewer receives a deterministic semantic packet, never the full HTML, full review, repeated logs or encoded screenshots. Fixed packet cap: 24 KiB UTF-8; no truncation of material facts to fit. If oversized, simplify the brief or use deterministic fallback. At most two selected image previews if needed, within the same budget. Use low reasoning effort and bounded output where supported. Track input (including cached), output and image tokens; enforce a hard cap in the runtime if available. If telemetry or enforcement is unavailable, record that limitation. One author pass, one independent reviewer pass, at most one targeted repair/recheck. No recursive agents or automatic retries on budget exhaustion.
- Default no optional humanizer or extra visual pass. An available humanizer may be invoked explicitly within the same author budget, before independent review; it must not modify evidence blocks, dispositions, exact strings or numbers. No other skill may rerun verification or alter source artifacts.
- Read compact structured results and selected evidence, never full logs or screenshot directories. No installations, code/app/device changes or automatic follow-ups.

## 1. Prepare deterministic inputs

Use the fixed scripts in this skill, not agent-authored per-run check code. Run prepare_report.py with root, review ID, output directory and optional decisions file (see references/contract.md). It validates source identity and generates authoritative technical details, a compact author packet, and optional selected screenshot previews. The author does not write the ledger, counts, disposition records or canonical technical details. Source files and the skill's scripts are read-only for report agents.

## 2. Compose a short decision-first brief

Use the prepared packet and only necessary indexed evidence. Write a structured brief.json: title, short outcome, outstanding human actions/decisions, optional compact observed-behavior explanation and selected visuals. No author-written HTML for canonical results. Every statement references applicable claim/platform pairs or documented decisions; the renderer escapes content.

- Lead with **Your attention**: assigned human actions, unresolved decisions, and manual verification that current automation cannot complete, including physical-device checks. Show manual work even without an explicit assignee; label it proposed/manual, not a mandated release gate or deadline. Explicit accepted/deferred decisions take priority. Declared limitations remain deferred unless a later decision reopens them. Automation-capable checks and settled results belong lower down. The fixed renderer derives these groups from status, structured reason, follow-up capability and explicit decisions.
- Separate **Known/accepted findings**, **Automation follow-ups** and **Deferred or unavailable verification**. An accepted failure remains failed in the review. An accepted simulator limitation remains unverified. An automation-owned evidence capture problem is not a request for the developer to fix the app.
- Show overall review verdict and counts compactly below the human action block. Put settled main flow, detailed observations, all claim/platform records, original follow-ups and provenance further down. Group equivalent facts and preserve exceptions. Consolidate identical follow-up objectives across claims and platforms; use self-contained, platform-scoped acceptance conditions for manual work, not raw reviewer procedures. Use product vocabulary, not claim IDs, in default prose.
- Render overall requirement counts as clickable outcome cards with a proportional status bar. Group technical details by the same overall outcome; each card selects that outcome only, navigates to its group, and expands failures. Provide multi-select filters, show-all and clear-all controls, visible counts and working source links even when their target group is filtered. Keep platform-level results distinct from requirement roll-ups.
- Choose visual evidence based on references/visual-selection.md. Prefer a useful crop/preview with provenance and access to the original indexed file; do not embed every original. Default at most 4 previews, each longest edge 1200 px and 350 KiB, total embedded preview bytes at most 1.4 MiB. If image tooling unavailable, omit previews and retain original references. Do not downscale away the relevant evidence.

## 3. Render and independently validate

Run fixed render_report.py and validate_report.py. Validator reads review.json, evidence-index.json and decisions directly, not an author ledger. Every canonical displayed status/count/disposition has machine-readable attributes and matching visible text; reject unrecognized or conflicting records. The author must not edit generated HTML. Mechanical validation does not prove narrative entailment.

Start a fresh independent subagent that did not compose, verify or review this report. Run prepare_semantic_review.py after mechanical validation. Give the reviewer only semantic-packet.json, the bounded original decision-source excerpt if required, and at most two relevant previews. The packet is generated from source records and the brief, covers all narrative references and handoff groups, and binds the exact validated HTML hash. Do not send full HTML, raw logs, author reasoning or unrelated claim notes. The fixed renderer/validator already establish canonical technical fidelity. The reviewer checks narrative entailment, disposition and manual-action coverage, not duplicated deterministic records. If packet exceeds the cap, use fallback rather than silently omit evidence. It writes a separate semantic-review.json with report hash, pass/fail and concrete issues (unsupported statements, omissions, wrong ownership/disposition, misleading visuals). Reviewer cannot edit report or source. If unavailable, record not_run and do not claim independent approval. One targeted author repair and one independent recheck within reserved budget; otherwise fall back to deterministic report with limitations. No unbounded repair loops.

Render desktop once if browser tooling available; narrow-width or deeper inspection optional if layout is complex or explicitly requested, within budget. Do not claim checks not performed.

## 4. Deliver

Default output .development/runs/<review-id>/report.html and report.json, plus private preparation/semantic records. For experiments use an explicitly named separate output directory. Do not overwrite existing reports without authorization. Fixed renderer generates one standalone HTML with embedded bounded previews, internal links and optional local original-image links; no external dependencies or network loads. Essential information works offline; original image inspection may require the source workspace.

After successful mechanical validation, open the final report automatically using platform default browser (macOS open, Linux xdg-open, Windows start), unless caller requests headless/no-open. Browser failure is a delivery limitation, not evidence failure. If editorial review unavailable or failed, open only deterministic fallback with explicit limitation. Return paths, actual validation results, human actions and limitations concisely. No commits or further tests.

### Semantic review boundary

The reviewer must distinguish report defects (blocking issues) from concerns about authoritative Stage 4 verdicts (advisories). A faithfully reproduced verdict with its material limitations is not a Stage 5 failure. The semantic packet carries indexed evidence IDs and kinds, including assertion-screenshot. If screenshot pixels are not supplied, record the visual-inspection limitation rather than treating the reference as missing. Do not claim independent visual inspection. Return separate issues, advisories and limitations; fail for material report defects only.
