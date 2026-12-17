---
name: review-projections
description: Review a code change between two exact git revisions through relevance-ranked structural and behavioral projections (what was added, removed or modified), each extracted in a fresh model session or by an upstream built-in extractor, checked against the source at both revisions, compared deterministically and rendered as an interactive HTML report whose every box and arrow opens its exact revision, file and line. Use when asked to review, visualize or explain the structure of a change, branch or feature implementation. Not for line-by-line code review, verification on devices or fixing code.
---

# Review projections

Help a reviewer understand how a change reshapes the system before inspecting the code. A model picks
what is worth drawing and extracts task-specific semantic models; comparison, evidence and HTML generation are deterministic. A fresh editorial pass and independent fidelity check refine report prose before rendering. Language- and framework-independent; no feature knowledge.

Built on upstream [githubnext/projections](https://github.com/githubnext/projections),
pinned to **0.5.0**. Only `scripts/adapter.py` touches it.

## Inputs

- Repository root, `--base` and `--head` revisions (any git revision; resolved to commits once).
- Optional `--spec PATH`: read from the head commit if it exists there, else the working tree.
- Optional `--run-id` (lowercase kebab-case). Never reuse one; a run is never overwritten.

## Run

From the repository root (stdlib Python 3.10+, git; `gh` only for installing):

```sh
S=.agents/skills/review-projections/scripts
python3 -B $S/adapter.py install --root .     # once: download, sha256 + attestation verify
python3 -B $S/adapter.py doctor --root .      # pinned version + real validate/compare round trip
python3 -B $S/pipeline.py run --root . --base BASE --head HEAD [--spec PATH] [--run-id ID]
```

The pipeline prints a JSON summary (step and projection statuses, report path, report
validation, model cost) and opens `.development/runs/<run-id>/report/report.html` unless
`--no-open`. Re-render from saved artifacts with `pipeline.py render --run-id ID`.

Do not hand-edit run artifacts, selection or extraction results. To steer selection,
pass `--selection FILE` (same contract, still validated) and say so in your answer.

## What happens

1. **Change packet** (deterministic): name-status with renames, numstat, bounded diffs, layout
   of changed directories, optional spec. Both commits are materialized read-only under
   `snapshots/base` and `snapshots/head` (`git archive`; the repository is never touched).
2. **Selection and relevance** (one fresh model session): assesses the ten conditional review dimensions,
   cites each criterion, and proposes zero to six distinct projections. Code calculates PRS and applies
   applicability, evidence, critical-change and redundancy gates. A single fresh evidence-only repair
   may recover incomplete judgments without changing their scores or reasons. Each view has a review
   question, semantic model, representation and rationale. Code statistics and the changed-files map
   are generated deterministically for every run. Unchanged structure is
   included only as `focus: "context"` with a stated reason. Prefers an upstream built-in
   extractor when one fits (never one that runs repository code); otherwise defines a
   task-specific semantic model (entity kinds, relationship kinds, instructions, paths). Splits
   by platform only with a group of distinct platforms and a reason. `validate_selection`
   drops projections that break these rules and records why.
3. **Extraction**, per projection, in parallel: a new, independent model session (new session
   ID, no persistence, auto memory off, no MCP, no skills, read-only Read/Grep/Glob on the two
   snapshots) returns base and head extractions with a quote for every citation; or the upstream
   built-in runs on a throwaway git workspace per revision.
4. **Evidence** (deterministic): every citation is checked against the git objects of its own
   commit: `verified`, `relocated` (quote found nearby, line corrected), `located` (line exists,
   no quote), `resolved` (name found in a cited file). Items without valid evidence are
   discarded with their dangling relationships and listed in the report.
5. **Comparison** (deterministic): validated extractions in upstream format → upstream
   `validate` and default comparator (`compare --before-extraction/--after-extraction`), plus
   the upstream interactive HTML as an extra. Without the adapter: local ID-matching fallback,
   marked degraded.
6. **Editorial pass** (fresh session, followed by independent review): edit only the report summary and projection rationale, preserve conditions, exact identifiers, evidence and selection. Explain the specific review question and why the representation answers it. Reject unfaithful edits; retain original prose on failure.
7. **View and report** (deterministic): changed items plus the context the comparator names;
   unchanged items behind a toggle. No diagram for an empty or unchanged projection (one line
   instead) or for a picture that repeats another. Every box and arrow is clickable (or Enter):
   the side panel shows status, fact or interpretation (with why), data before → after, and each
   source at its commit with the exact excerpt, a permalink when a remote contains the commit,
   and an editor link into the revision copy. `validate_report` re-reads every drawn item's
   excerpt from git and fails the run on any mismatch.

## Failure semantics

A projection's failure (model error, invalid output, no valid evidence, adapter error) is
recorded in `projections/<id>/status.json` with its stage and shown in the report; the other
projections and the report continue. A failed selection still produces a report stating it.
An unavailable adapter degrades comparison to the fallback and fails only built-in projections.
Exit code: 0 when the report rendered and validated, 1 otherwise, 2 for invalid arguments.

## Facts and interpretations

Facts are declared in code at the cited line. Interpretations and derived values require a rationale or derivation with source inputs. Statuses (added/removed/modified)
are never model output. The selection's change summary is labeled as an interpretation.

## Budget

`--budget-usd` caps each model session, `--timeout` its seconds (default 900), `--parallel` the
concurrent extractions (default 3). Usage and cost per session are in each `worker*/usage.json`.

## Tests

```sh
python3 -B -m unittest discover -s .agents/skills/review-projections/scripts/tests -v
python3 -B .agents/skills/review-projections/scripts/tests/acceptance.py --root . --run-id ID [--expect-cited PATH ...]
```

Offline tests use a stub agent and fixtures across change types; set `RP_STAGE2_CHROME=1` for the additional Chromium fixture, or `RP_SKIP_BROWSER=1` when Chromium cannot launch. upstream and browser tests run when the pinned CLI, node
and Chromium exist. Run browser checks outside nested agent sandboxes when OS registration prevents Chrome from starting. `acceptance.py` checks a real run and clicks every drawn node and edge.

## Review dimensions and PRS

The ten conditional dimensions are business logic, architecture, dependencies, databases, API,
infrastructure (including external services), pipelines, texts and labels, security policy, and
agentic flows. Git discovery identifies candidates, not proof. Code statistics and files map are
always available, including in `--deterministic-only` mode.

Score each applicable category from 0–4 for direct impact (30%), review value (25%), risk (20%),
complexity (15%) and indirect impact (10%). Thresholds: essential 80, relevant 60, optional 40.
Below optional is normally excluded; unknown or not applicable is not zero. Critical overrides
need changed-source evidence. Use `--prs-config FILE` to supply validated weights and thresholds.
Retain all reasons, citations and exclusions in `selection/relevance.json`; do not edit scores in
the report. A threshold preview cannot generate new projections.

## Interactive report

The standalone report offers revision switching, unchanged context, search, focus and dependency
tracing where supported; exact source and file diff inspection, category score evidence, and
source-anchor links between projections. SVG graph/plot controls support zoom, pan, fullscreen
and export where available. Native tables cover structured conditions, contracts, texts,
permissions and ordered interactions; a file tree and change counts give the deterministic
overview. No runtime measurements are implied by inferred models. A scenario replay is only
enabled for literal, unambiguous source-backed transition rules in the opt-in lab.

Run `node scripts/tests/test_navigation.mjs REPORT REPO --all --stage2` using the skill directory's
script path to check offline interaction as well as source navigation. `calibration.json` records
elapsed time and worker usage; usefulness feedback and weight calibration remain a reviewer task.

Optional renderer lab: pass `--showcase FILE` to run or render. The file describes source-linked experimental decision tables, state transitions, sequences, quantitative timelines and requirement traceability; these never alter the selected projections. The input is saved with the run, validated against the exact revision, and rendered as a separate section.

See [references/contract.md](references/contract.md) for artifact layout and schemas.
