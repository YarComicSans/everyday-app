# Assets review contract (v1)

## Input

`run` and `prepare` accept `--root`, `--base`, `--head`, `--run-id`, optional `--spec-path` or `--spec-file` with `--spec-source`, `--manifest`, and `--no-optional-tools`. Revisions must be full commit IDs. Manifest paths are regular local files relative to the repository root, with no symlink traversal. Explicit external specs are read as local UTF-8 files. The manifest has this shape:

```json
{"version":1,"assets":[
  {"id":"old-screen","path":"review-inputs/old.png","role":"before","source":"Ticket attachment A","platform":"ios","locale":"en","caption":"Previous screen","pair_id":"screen"},
  {"id":"new-screen","path":"review-inputs/new.png","role":"after","source":"Ticket attachment B","platform":"ios","locale":"en","caption":"Updated screen","pair_id":"screen"}
]}
```

Each entry requires `id`, `path`, `role`, `source`; optional `platform`, `locale`, `caption`, `pair_id`, `sha256`. Roles include before, after, design, reference and demo. A pair must be exactly one before and one after image with matching platform and locale. Never pair by filename or visual similarity alone. Historical material belongs in `reference` with truthful source provenance. Media types supported by the preview validator are PNG, JPEG, WebP, MP4, MOV and WebM; no active SVG or HTML previews. Other changed Git asset types can be inventoried without preview. Input limits: 40 media entries, 16 MiB per image, 64 MiB per video, 256 MiB total snapshots, 2 MiB text per input. Check actual error and limitation messages. Unavailable metadata is not zero.

## Artifacts

`prepare` creates `.development/runs/ID/evidence.json` with pinned commits, spec, media, pairs, changed Git assets, source-linked text, source snapshots and gaps, plus `evidence.sha256`. Snapshot paths use content digests. `publish` validates the evidence and optional claims, renders `publication/report.html`, and writes `publication/result.json` and optional `claims.json`. `validate` rechecks the report, claims, snapshot digests and exact source tokens. No published run is overwritten. `status` is `complete` (all supplied media reviewed and no recorded gaps), `partial` (missing visual review, incomplete coverage or gaps), or `blocked` (invalid/failed input). A complete status does not establish feature correctness. Result fields include `visual_status`, `uninspected_media`, `incomplete_video_metadata`, `counts`, evidence and report paths and hashes. Report paths are relative to `publication`. Preserve the entire run for offline viewing.

## Visual claims

The prepared evidence digest must match `evidence.sha256`. Supply a JSON object with version, evidence_sha256, reviewer, editor, fidelity, inspected, claims. Identifiers use letters/digits, hyphens or underscores. The independent fidelity reviewer ID must differ from reviewer and editor. Do not invent IDs or approvals.

```json
{"version":1,"evidence_sha256":"<actual digest>","reviewer":"<actual reviewer ID>","editor":"<actual editor ID>","fidelity":{"reviewer":"<independent reviewer ID>","decision":"approved","reason":"<actual audit reason>"},"inspected":["new-screen"],"claims":[{"id":"visible-label","kind":"observation","text":"<actual visible finding>","evidence":[{"asset_id":"new-screen"}]}]}
```

Every claim requires id, kind (`observation` or `interpretation`), text, evidence. Interpretation must also reference existing observation IDs via `observations`. Every evidence reference requires `asset_id`, optional `frame_id`, `seconds` (within known video duration and matching sampled frame if present), or `box` (pixel `[x,y,width,height]` within image/frame). Record inspected asset/frame IDs only after real inspection. Optional `spec` citation requires `sha256`, one-based inclusive `start`, `end`, and verbatim `quote` matching the saved spec lines. Unsupported runtime claims must not be included. The schema validates structure and evidence bounds, not semantic fidelity; the independent reviewer is required for that. If no claims can be supported, omit claims and retain partial status.

## Text comparison

Structured JSON locale values are compared by locale, bundle and JSON pointer when identities match. Placeholder signatures are best-effort indicators, not translation errors. Source candidates preserve raw literal spelling and exact location, including template expressions. A source candidate is not necessarily user-visible. Missing keys are reported within compared locale files, not a claim of cross-language completeness. The report filters text and supplied media and provides local side-by-side comparisons, fit-to-view screenshot sizing without internal scrolling, and video controls. No network resources or application code execution are required.
