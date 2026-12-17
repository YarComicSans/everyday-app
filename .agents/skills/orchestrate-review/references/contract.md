# Review orchestration contract v1

## Inputs and execution

The parent run ID is lowercase kebab-case and at most 47 characters, ensuring derived stage run IDs fit their contracts. Pin base/head/policy Git commit IDs once; require a regular UTF-8 Markdown/text spec at head (100 KB limit). If supplied, freeze the explicit local JSON media manifest (1 MB limit) and hash its exact bytes; the assets skill validates the referenced media. No implicit working-tree spec, remote lookup, installation or native device testing. AI and native execution are separately opted in. Reused runs are explicit and may contain previously recorded AI/native evidence even if no new execution was requested.

The parent schedules context, projections, assets and standards independently with 1–4 concurrent children (default two). Per-child timeout defaults to 1800 seconds; model timeout for the projection pipeline defaults to 180 seconds per session. The context and standards model workers retain their own existing limits. Child stdout/stderr is captured in stage logs; the parent writes JSONL events and prints stage transitions. Timeouts terminate the immediate stage process group; nested tools retain their own bounded timeouts. An unexpected failure produces a blocked stage record rather than inventing findings. No automatic retries. A fresh stage never overwrites a previous run.

## Validation

Context: exact specification bytes, citations, recorded distinct completed reviewer/auditor sessions and approved audit, deterministic report regeneration. Spec-only fallback is explicitly partial. New runs call the canonical Human Context Builder pipeline directly, with exact source identity and a single initial draft/audit. Use the separate update-review skill to request bounded item-level repairs. The skill owns the report and validator. Older v1 reports remain readable through the legacy validator. The canonical renderer uses HTML flows, rules, comparison, timeline, constraints and prose; it does not yet automatically select the existing external graph renderers.

Projections: verify base/head and spec revision/digest, recorded projection inventory, report source validation and editorial approval fingerprint. Revalidate without rewriting child artifacts. Deterministic-only selection is allowed with partial coverage; unaudited model prose is not published.

Assets: verify base/head/spec and exact media manifest digest; invoke existing evidence and publication validator. Visual claims require the original skill's evidence-backed independent workflow. Fresh orchestration currently prepares/publishes deterministic assets; use an explicitly validated existing assets run for audited vision findings. Missing vision review, missing media or tool gaps remain visible as partial coverage.

Standards: verify base/head/policy, invoke existing full review validator, preserve static findings, native comparison and semantic status. Native errors or advisories are review results, not orchestration failures. Incomplete native or semantic coverage remains partial.

The parent records SHA-256 and size for each report and key stage records, plus status, origin, stage summaries and child IDs. Validation reopens the actual child artifacts, reruns their validators without launching new model/native checks, checks recorded identities and hashes, and regenerates the parent report. A blocked stage exposes no report link. Parent validation checks output and evidence consistency, not model truth or application correctness. A parent with any incomplete stage has partial coverage; zero findings never implies complete conformance. Each child preserves its own richer evidence and tool provenance.

## Outputs

`.development/runs/ID/`: `inputs.json`, `spec.md`, optional `media-manifest.json`, `events.jsonl`, stage execution and validation logs, `result.json`, `report.html`.

Fresh child IDs: ID-context, ID-projections, ID-assets and ID-standards (which owns its own static child). Reused IDs are not modified. The report is a responsive tabbed shell using full-width local document panes; local relative links keep each validated report's own styles and scripts independent. A full-report link remains available. Keep all referenced runs together. The shell contains only deterministic summary templates and validated child artifacts, not new generated review prose.

## Tests

`python3 -B -m unittest discover -s .agents/skills/orchestrate-review/tests -v`

The real Sleep Timer acceptance run covers all four integrated child reports, source/asset controls, native and semantic findings, and offline browser navigation. The separate fresh deterministic run checks the orchestration path without reuse. No application code is changed.

Parent format v2 adds a read-only maintenance summary, derived from validated child results, with exact identified Human Context audit locations and reasons, refresh needs and manual coverage limitations. Parent validation re-derives this summary. Format v1 remains valid. No browser-triggered commands or local server.
