# review-projections contract

## Run layout

`.development/runs/<run-id>/` (Git-ignored):

| Path | Written by | Content |
|---|---|---|
| `run.json` | pipeline | inputs (base/head ref + commit, spec path/revision/sha256), adapter status, step statuses |
| `events.jsonl` | pipeline | progress log |
| `snapshots/{base,head}/` | `rp_common.materialize` | exact trees of both commits (`.rp-revision` holds the commit) |
| `change/packet.json` | `stages.change_packet` | files (status, previousPath, added, deleted), bounded diffs, omitted diffs, layout, spec |
| `change/builtins.json` | adapter | upstream built-in catalog and the built-ins upstream proposes for head |
| `selection/worker/` | `agent.run` | prompt.txt, schema.json, invocation.json (argv, session ID), response.json, usage.json, result.json |
| `selection/relevance.json` | pipeline | PRS configuration, applicability, criteria, validated citations, overrides, recorded selection and view outcomes |
| `selection/assessed.json` | pipeline | final assessment after bounded evidence repair |
| `calibration.json` | pipeline | observed runtime, per-worker usage, PRS artifact and feedback status |
| `selection/raw.json`, `selection/selection.json` | pipeline | raw and validated selection (`droppedByValidation`, `origin`) |
| `projections/<id>/definition.json` | pipeline | the selected projection |
| `projections/<id>/worker/` | `agent.run` | the extraction session (semantic only) |
| `projections/<id>/extraction.raw.json` | stages | both sides as extracted |
| `projections/<id>/evidence.json` | stages | per side: revision, evidence status counts, dropped items with reasons |
| `projections/<id>/extraction.validated.json` | stages | both sides after evidence checks (with checked locations) |
| `projections/<id>/{base,head}.extraction.json` | stages | upstream `extraction/v0` documents (closed schema) |
| `projections/<id>/comparison.json` | adapter | upstream `projections.comparison` (or local fallback) |
| `projections/<id>/upstream.html` | adapter | upstream renderer, standalone (optional) |
| `projections/<id>/view.json` | stages | drawn items with sources and excerpts, counts, steps, visual decision |
| `projections/<id>/status.json` | stages | per-stage status: ok, degraded or failed (with error) |
| `workspaces/` | adapter | throwaway git repositories for built-in extractors and explore |
| `report/report.html`, `report.json`, `validation.json` | render | the report, its data, its validation |
| `summary.json` | pipeline | the printed summary |

The pinned CLI is installed privately at `.development/runs/.tools/projections/0.5.0/`
with `install.json` (asset, sha256, verification commands and results).

## PRS and selection

Git always supplies `code-statistics` and `files-map`. The ten conditional dimensions are
`business-logic`, `architecture`, `dependencies`, `databases`, `api`, `infrastructure`,
`pipelines`, `texts-labels`, `security-policy` and `agentic-flows`.

Fresh Stage 2 selection returns `assessments` alongside `projections`. Each assessment
contains `dimension`, `applicability` (`applicable`, `not-applicable` or `unknown`),
`reason`, and `evidence`. Each evidence entry requires `side`, the exact `revision` SHA,
`file`, `line` and a verbatim `quote`, with optional `endLine`. Applicability needs
an exact changed-location citation or a file-level citation where patch lines are unavailable.
An applicable assessment supplies a `criteria` object. Each criterion has `value` (integer
0–4), `reason` and validated `evidence`. Omitted or unsupported criteria leave the score
unknown. Not-applicable and unknown rows carry no score.

A verbatim quote can be relocated only if unique in its file at the exact revision and both
span endpoints move at most five lines; original coordinates and correction reason are recorded.
Ambiguous quotes remain invalid. One bounded fresh repair of missing criterion citations is
allowed for proposed views; it cannot change the judgment or numeric value. Raw selection,
repair request, validated repair and final assessment are kept separately.

An optional `override` contains `kind`, `reason` and `evidence`. The permitted values are
`security-sensitive` for security-policy, `destructive-migration` for databases, and
`breaking-api` for api. Overrides need evidence tied to a changed location and prioritize an
eligible candidate ahead of the numeric scores.

The default configuration is also the shape accepted by `--prs-config`:

```json
{"weights":{"directImpact":30,"reviewValue":25,"risk":20,"complexity":15,"indirectImpact":10},
 "thresholds":{"essential":80,"relevant":60,"optional":40}}
```

PRS sums `weight × value / 4` across the five criteria. The weights must total 100 and
the thresholds descend strictly. Optional candidates need `distinctValue`. The report's
threshold controls preview the resulting tier from recorded scores. The actual selection
has its own column and stays fixed.

Projection base fields, shared with legacy selection files:

```json
{"changeSummary": "...",
 "projections": [{
   "id": "kebab-id", "title": "...", "purpose": "This shows how ___ works, which matters because ___",
   "source": "semantic | builtin", "extractor": "<built-in id> | null", "inputs": {},
   "schema": "graph/v0 | dag/v0 | architecture/v0", "focus": "changed | context",
   "unchangedRationale": "required for context",
   "paths": ["repository-relative files or directories"],
   "entityKinds": ["..."], "relationshipKinds": ["..."], "instructions": "...",
   "platform": null, "platformGroup": null, "platformRationale": null}],
 "rejected": [{"candidate": "...", "reason": "..."}]}
```

Validation drops a projection when: the id is invalid or repeated; the built-in is unknown or
runs repository code; a semantic projection lacks paths or entity kinds, or a path exists at
neither commit; `focus: "changed"` has no path covering a changed file; `context` lacks a
reason; it repeats another's source, paths, model and platform; a platform split is not a group
of at least two distinct platforms with reasons; or it exceeds the maximum. Stage 2 adds `dimension`, `reviewQuestion`, `semanticModel`,
`representation`, `representationReason`, and `comparisonMode` (`before-after-diff` or
`diff`). The renderer is resolved from the catalog. Zero selections are supported. A legacy
unscored file can still be supplied via `--selection`. `--legacy-agent-selection` explicitly
opts a compatible worker into the old output contract. Saved legacy runs can be rendered offline.

## Semantic extraction (model output)

`{"base": SIDE, "head": SIDE, "notes": "..."}`; SIDE is
`{"presence": "present|absent", "entities": [ITEM], "relationships": [ITEM + from, to]}`;
ITEM is `{id, kind, label, basis: "fact|interpretation|derived", rationale, description, data,
symbol?, evidence: [{file, line, endLine, quote}]}`. Stable IDs match across revisions within
a projection. Cross-view navigation requires a matching revision, path, source line and
identifier in a uniquely located exact declaration quote. IDs are stable names shared across sides.
`data` holds stable, comparable values. Put prose in `description`, and state any inference
or derivation in `rationale`. Stage 2 semantic citations must resolve to an exact quote.
Optional `symbol` enables cross-view links when the identifier is anchored by a uniquely
located declaration quote at the same revision, file and line.

Converted to upstream `extraction/v0`: `basis` → `confidence` (`authoritative` / `inferred`),
evidence → `{kind: "file", source, location: {line}}`. Quote, end line, revision and
excerpts stay in the sidecar, because the upstream evidence object is closed.

## Evidence statuses

`verified` quote at the cited lines · `relocated` quote found elsewhere in the same file at that
commit (nearest occurrence; line corrected) · `located` line exists, no quote (upstream built-ins)
· `resolved` no line given, name found by search in the cited file (or, when the extractor gave
no source, in files the same extraction cites) · `invalid` (discarded): path outside the
repository, file absent at that commit, quote not found, line out of range.

## View decision

- Drawn by default: changed items, endpoints of changed relationships, and upstream comparison
  context. Context projections draw everything up to 60 boxes.
- Toggle: all items up to 150 boxes; beyond that, the count of undrawn unchanged items.
- No drawing: `empty`, `unchanged` when the focus is change, or `redundant`. Stage 2 compares
  evidence-backed item signatures within the same representation. Legacy runs retain their
  prior label-based policy.
- Alternate revision and unchanged views use offline templates mounted on demand.

## Report navigation

Each drawn node and edge is `<g data-ref="<projection>/<e|r>/<index>">` indexing the embedded
`rp-data` JSON. A source is `{side, revision, file, line, endLine, status, reason, quote,
excerpt: {start, lines}, permalink, snapshot, editor}`. `validate_report` requires, for every
drawn ref, at least one source whose revision is the run's base or head commit and whose
excerpt equals `git show <commit>:<file>` at those lines, containing the cited line.

## Editorial gate

After comparison and before HTML, a fresh read-only worker edits the summary, selection rationale
and extraction notes using the human-context-builder editorial approach. It writes one review question
and a concrete reason per selected projection, preserving all IDs, source limitations and exact
technical vocabulary. A separate fresh worker audits the edited prose against the original packet and
revision sources. One bounded repair is allowed; if the gate fails, keep the original prose and record
a degraded editorial stage. Approved prose is fingerprinted and cached in `editorial/approved.json`;
raw selection, graph items, facts, evidence and comparison are never rewritten. Worker artifacts
record both editorial and audit decisions. `--refresh-editorial` forces a new pass.

## Representation catalog

| Representation | Report primitive | Required comparable data |
|---|---|---|
| Component, dependency and flow graphs | Layered graph | Entities and directed connections |
| State machine, data flow | Layered graph | Relationship `event` or `payload` |
| ERD | Layered graph and field inspector | Entity `fields` object |
| Sequence, swimlane | Ordered table with endpoints | Relationship `order` and `message`, or `order`, `lane` and `step` |
| Decision table | Comparison table | `condition`, `outcome` |
| Contract comparison | Comparison table | Structured `contract` |
| Texts comparison | Comparison table with locale filter | `key`, `locale`, `text` |
| Permission matrix | Comparison table | `principal`, `resource`, `action`, `effect` |
| Traceability matrix | Comparison table | `requirement`, `implementation` |
| Timeline | Discrete source-backed point plot | Numeric `x`, `y` and named `xUnit`, `yUnit` |
| Files map, code statistics | File tree and bars | Exact Git output |

Stage 2 selection and extraction share these contracts. Sequence and swimlane tables encode
ordering and handovers. The experimental lab also has a lifeline sequence diagram. The file tree
is the supported files-map representation. Point plots show cited values and units.

## Representation laboratory (opt-in)

`--showcase FILE` reads a JSON document with `revision` (exact head SHA) and `views`.
Each view has `kind`, `title`, `purpose`, and nonempty `rows`. Every row has `evidence`:
`[{side?: "head"|"base", file, line, endLine?, quote}]`, validated against the git objects.
Decision-table and traceability views use `columns` and row `cells`; state-machine uses
`from,event,to`; sequence uses `lanes` and row `from,to,message`; timeline uses
`xLabel,yLabel` and strictly increasing numeric `x,y` pairs. This is an experimental data
contract, not a new automated extraction path. The lab does not affect selection, comparison
or the ordinary non-redundancy policy. The supplied specification is saved as
`showcase/input.json`; its evidence references use the same source panel and report validator.


The lab shares its table primitive with contract, permission and text examples. A state-machine
example may set `simulate: true` when each transition cites a whole-line JSON object at head
containing exactly `from`, `event` and `to`. A duplicate state/event pair fails validation.
The browser replays those explicit transitions and links to each applied rule.
