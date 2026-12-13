"""Stages of a review-projections run.

  change packet  (deterministic)  what git says changed between two exact revisions
  selection      (fresh AI)       which projections are meaningful for this change
  extraction     (fresh AI per projection, or upstream built-in extractor)
  evidence       (deterministic)  every item's file/line checked against the revision's git objects
  comparison     (deterministic)  upstream default comparator through the adapter; local fallback
  view           (deterministic)  what to draw, with exact-revision source excerpts

Nothing here knows any language, framework or feature. Each projection's stages
are independent: failures are recorded in that projection's status and the run
continues.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import quote

import rp_common as rc
import agent as agent_mod
import discovery
import relevance
import representations
from adapter import Adapter, AdapterError

MAX_PROJECTIONS = 6
DIFF_BUDGET = 60_000
SPEC_BUDGET = 20_000
MAX_VISIBLE_ENTITIES = 60
MAX_TOGGLE_ENTITIES = 150
EXCERPT_CONTEXT = 2
EXCERPT_MAX_LINES = 16
SCHEMAS = ("graph/v0", "dag/v0", "architecture/v0")
CONFIDENCE = {"fact": "authoritative", "interpretation": "inferred", "derived": "inferred"}

# ============================================================== change packet


def change_packet(root, base, head, spec=None):
    """Deterministic description of the change: files, stats, bounded diffs, layout, optional spec."""
    files = discovery.changed_files(root, base, head)
    diffs, used, omitted = [], 0, []
    for index, f in enumerate(sorted(files, key=lambda f: (f.get("added") or 0) + (f.get("deleted") or 0))):
        paths = [f["path"]] + ([f["previousPath"]] if f.get("previousPath") else [])
        if index >= 200 or used >= DIFF_BUDGET:
            omitted.append(f["path"])
            continue
        text = rc.git(root, "--literal-pathspecs", "diff", *discovery.DIFF_ARGS, "-U3",
                      base, head, "--", *paths).stdout
        if used + len(text) > DIFF_BUDGET:
            omitted.append(f["path"])
            continue
        used += len(text)
        diffs.append({"path": f["path"], "diff": text})
    diffs.sort(key=lambda d: d["path"])
    changed_dirs = sorted({str(Path(f["path"]).parent) for f in files})
    layout = {}
    for d in [""] + changed_dirs[:20]:
        spec_dir = f"{head}:{d}" if d not in ("", ".") else head
        r = rc.git(root, "ls-tree", "--name-only", spec_dir, check=False)
        if r.returncode == 0:
            layout[d or "."] = r.stdout.splitlines()[:60]
    packet = {"base": base, "head": head, "files": files, "diffs": diffs, "omittedDiffs": omitted,
              "layout": layout, "statistics": discovery.summarize(files)}
    packet["discovery"] = discovery.inspect(packet)
    if spec:
        text = spec["text"]
        packet["spec"] = {"path": spec["path"], "revision": spec.get("revision"),
                          "text": text[:SPEC_BUDGET], "truncated": len(text) > SPEC_BUDGET}
    return packet


def load_spec(root, path, head):
    """Read a specification from the head revision if it exists there, else from the working tree."""
    if not path:
        return None
    data = rc.show_bytes(root, head, path)
    if data is not None:
        return {"path": path, "revision": head, "text": data.decode("utf-8", errors="replace"),
                "sha256": rc.digest_bytes(data)}
    p = Path(root, path)
    rc.require(p.is_file(), f"specification {path} not found at head or in the working tree")
    return {"path": path, "revision": "working-tree", "text": p.read_text(encoding="utf-8"), "sha256": rc.digest(p)}


# ================================================================== selection

_STR = {"type": "string"}
_STRS = {"type": "array", "items": _STR}
SELECTION_SCHEMA = {
    "type": "object",
    "required": ["changeSummary", "projections", "rejected", "assessments"],
    "properties": {
        "changeSummary": _STR, "assessments": relevance.ASSESSMENTS_SCHEMA,
        "projections": {"type": "array", "maxItems": 20, "items": {
            "type": "object",
            "required": ["id", "title", "purpose", "source", "schema", "focus", "paths",
                         "dimension", "reviewQuestion", "semanticModel", "representation",
                         "representationReason", "comparisonMode"],
            "properties": {
                "id": _STR, "title": _STR, "purpose": _STR, "reviewQuestion": _STR,
                "dimension": {"enum": list(relevance.DIMENSIONS)}, "semanticModel": _STR,
                "representation": {"enum": list(representations.CATALOG)}, "representationReason": _STR,
                "comparisonMode": {"enum": ["before-after-diff", "diff"]}, "distinctValue": _STR,
                "source": {"enum": ["semantic", "builtin"]},
                "extractor": {"type": ["string", "null"]},
                "inputs": {"type": "object"},
                "schema": {"enum": list(SCHEMAS)},
                "focus": {"enum": ["changed", "context"]},
                "unchangedRationale": {"type": ["string", "null"]},
                "paths": _STRS, "entityKinds": _STRS, "relationshipKinds": _STRS,
                "instructions": _STR,
                "platform": {"type": ["string", "null"]},
                "platformGroup": {"type": ["string", "null"]},
                "platformRationale": {"type": ["string", "null"]},
            }}},
        "rejected": {"type": "array", "items": {"type": "object", "required": ["candidate", "reason"],
                                                "properties": {"candidate": _STR, "reason": _STR,
                                                               "dimension": {"enum": list(relevance.DIMENSIONS)}}}},
    },
}

SELECTION_PROMPT = """\
Select the projections that best help a reviewer understand ONE code change without reading its code.

A projection is a repeatable structural picture of part of the system: entities (things) and
directed relationships (connections), extracted separately at the base and head revisions and
then compared deterministically, so the picture shows what was added, removed or modified.

Read-only copies of the two exact revisions are in:
  base: {base_dir}   (commit {base})
  head: {head_dir}   (commit {head})
Use Read, Grep and Glob there to look beyond the diff where you need to.

Rules:
- Choose only projections that explain the CHANGED behavior and the components it affects. Prefer
  fewer, sharper projections (the final cap is {max_projections}). A projection must answer: "This shows how ___ works,
  which matters for this change because ___." Write that sentence as `purpose`, naming the specific
  review question and why this representation is better suited to it than a generic graph or another view.
  Record the exact review question separately in `reviewQuestion` (one concise question).
- Unchanged structure is included only when a reviewer needs it to understand the change: then
  set focus "context" and say why in `unchangedRationale`. Otherwise focus is "changed".
- Prefer a built-in deterministic extractor (source "builtin", `extractor` = its id, optional
  `inputs` object) when one listed below describes the needed structure AND applies to the changed files.
  Never choose one that is marked requiresTrust. If no built-in fits, use source "semantic" and
  define a task-specific model: `entityKinds`, `relationshipKinds`, `instructions` (what counts
  as each kind, what the arrows mean, what to leave out), and `paths` (files or directories the
  extractor must read; repository-relative; at least one must contain changed files when focus is "changed").
- Pick the schema by the system's nature: "dag/v0" for ordered flow or state progression without
  cycles, "architecture/v0" for components and their connections, otherwise "graph/v0".
- Do not create projections that would show the same picture twice, generic file or folder maps,
  line-count statistics, or anything empty at both revisions.
- Split by platform (set `platform`, a shared `platformGroup` and `platformRationale`) ONLY when
  the platforms really behave or are wired differently in this change; otherwise leave platform null.
- `id` is lowercase kebab-case, unique. List considered-but-rejected candidates in `rejected` with reasons.
- `changeSummary` is a short, neutral summary of what the change does, based on what you read.

Built-in extractors upstream proposes for the head revision (id, applicability):
{proposed}

All built-in extractors available:
{catalog}

The change (git, deterministic):
{packet}
"""


LEGACY_SELECTION_SCHEMA = {
    **SELECTION_SCHEMA,
    "required": ["changeSummary", "projections", "rejected"],
    "properties": {**SELECTION_SCHEMA["properties"], "projections": {
        **SELECTION_SCHEMA["properties"]["projections"],
        "items": {**SELECTION_SCHEMA["properties"]["projections"]["items"],
                  "required": ["id", "title", "purpose", "source", "schema", "focus", "paths"]},
    }},
}


def selection_prompt(run, packet, catalog, proposed, max_projections, cfg=relevance.DEFAULTS, legacy=False):
    m = run.manifest
    return SELECTION_PROMPT.format(
        base_dir=run.snapshot("base"), head_dir=run.snapshot("head"), base=m["base"]["sha"],
        head=m["head"]["sha"], max_projections=max_projections,
        proposed=rc.compact(proposed) if proposed else "(none)",
        catalog=rc.compact([{k: c[k] for k in ("id", "title", "requiresTrust")} for c in catalog]) or "(unavailable)",
        packet=rc.compact(packet)) + ("" if legacy else relevance.SELECTION_GUIDANCE.format(
        dimensions=", ".join(relevance.DIMENSIONS), weights=rc.compact(cfg["weights"]),
        thresholds=rc.compact(cfg["thresholds"]), representations=representations.description()))


def _path_matches(path, prefix):
    prefix = prefix.strip("/")
    return prefix in ("", ".") or path == prefix or path.startswith(prefix + "/")


def validate_selection(raw, *, changed_paths, base_files, head_files, catalog, max_projections=MAX_PROJECTIONS, allow_empty=False):
    """Deterministic checks of an AI selection. Invalid projections are dropped with a reason."""
    rc.require(isinstance(raw, dict) and isinstance(raw.get("projections"), list), "selection has no projections list")
    by_id = {c["id"]: c for c in catalog}
    accepted, dropped, seen, shapes = [], [], set(), set()
    for p in raw["projections"]:
        if not isinstance(p, dict):
            dropped.append({"id": None, "problems": ["projection must be a JSON object"]})
            continue
        p = dict(p)
        problems = []
        pid = p.get("id")
        if not isinstance(pid, str) or not rc.ID_RE.match(pid) or pid in seen or pid in {"showcase", "relevance"}:
            problems.append(f"invalid or duplicate id {pid!r}")
        for key in ("title", "purpose"):
            if not str(p.get(key) or "").strip():
                problems.append(f"missing {key}")
        if p.get("schema") not in SCHEMAS:
            problems.append(f"unsupported schema {p.get('schema')!r}")
        raw_paths = p.get("paths")
        if not isinstance(raw_paths, list) or any(not isinstance(x, str) for x in raw_paths):
            problems.append("paths must be an array of strings")
            raw_paths = []
        paths = [x.strip().removeprefix("./") for x in raw_paths]
        if any(not x or x.startswith("/") or ".." in Path(x).parts for x in paths):
            problems.append("invalid repository-relative scope")
        p["paths"] = paths
        src = p.get("source")
        if src == "builtin":
            ext = by_id.get(str(p.get("extractor") or ""))
            if not ext:
                problems.append(f"unknown built-in extractor {p.get('extractor')!r}")
            elif ext.get("requiresTrust"):
                problems.append(f"built-in {ext['id']} runs repository code (--trust); not allowed")
        elif src == "semantic":
            if not paths:
                problems.append("semantic projection without paths")
            if not p.get("entityKinds"):
                problems.append("semantic projection without entityKinds")
            for path in paths:
                if not any(_path_matches(f, path) for f in base_files | head_files):
                    problems.append(f"path {path!r} exists at neither revision")
        else:
            problems.append(f"unknown source {src!r}")
        if p.get("focus") == "context":
            if not str(p.get("unchangedRationale") or "").strip():
                problems.append("context projection without unchangedRationale")
        elif p.get("focus") == "changed":
            if src == "semantic" and paths and not any(_path_matches(c, x) for c in changed_paths for x in paths):
                problems.append("focus is 'changed' but no path covers a changed file")
        else:
            problems.append(f"invalid focus {p.get('focus')!r}")
        kinds = p.get("entityKinds") or []
        if not isinstance(kinds, list) or any(not isinstance(k, str) for k in kinds):
            problems.append("entityKinds must be an array of strings")
            kinds = []
        platform = p.get("platform")
        if platform is not None and not isinstance(platform, str):
            problems.append("platform must be a string when supplied")
        shape = (str(src), str(p.get("extractor")), tuple(sorted(paths)), tuple(sorted(kinds)),
                 str(platform), p.get("representation"))
        if not problems and shape in shapes:
            problems.append("redundant: same source, paths and model as another projection")
        if problems:
            dropped.append({"id": pid, "dimension": p.get("dimension"), "problems": problems})
            continue
        seen.add(pid)
        shapes.add(shape)
        accepted.append(p)
    # Platform split only as a real group with distinct platforms and a reason.
    groups = {}
    for p in accepted:
        if p.get("platform"):
            groups.setdefault(str(p.get("platformGroup") or ""), []).append(p)
    for group, members in groups.items():
        platforms = {m["platform"] for m in members}
        ok = group and len(platforms) == len(members) >= 2 and all(
            str(m.get("platformRationale") or "").strip() for m in members)
        if not ok:
            for m in members:
                accepted.remove(m)
                dropped.append({"id": m["id"], "dimension": m.get("dimension"), "problems": [
                    "platform split without a group of distinct platforms and a rationale"]})
    limited = []
    for p in accepted:
        group = p.get("platformGroup") if p.get("platform") else None
        if p in limited:
            continue
        bundle = [m for m in accepted if m.get("platform") and m.get("platformGroup") == group] if group else [p]
        if len(limited) + len(bundle) <= max_projections:
            limited.extend(bundle)
        elif p == bundle[0]:
            dropped.extend({"id": m["id"], "dimension": m.get("dimension"),
                            "problems": [f"more than {max_projections} projections (selection limit)"]} for m in bundle)
    accepted = limited
    rc.require(accepted or allow_empty or not dropped, "no valid projection selected: " + "; ".join(
        f"{d['id']}: {', '.join(d['problems'])}" for d in dropped))
    return {"changeSummary": raw.get("changeSummary", ""), "projections": accepted,
            "rejected": [r for r in (raw.get("rejected") or []) if isinstance(r, dict)
                         and isinstance(r.get("candidate"), str) and isinstance(r.get("reason"), str)], "droppedByValidation": dropped}


# ============================================================ semantic extraction

_EVIDENCE = {"type": "object", "required": ["file", "line", "quote"], "properties": {
    "file": _STR, "line": {"type": "integer", "minimum": 1}, "endLine": {"type": ["integer", "null"]},
    "quote": _STR}}
_ITEM = {"id": _STR, "kind": _STR, "label": _STR, "basis": {"enum": list(CONFIDENCE)},
         "rationale": _STR, "description": _STR, "symbol": _STR, "data": {"type": "object"},
         "evidence": {"type": "array", "minItems": 1, "items": _EVIDENCE}}
_SIDE = {"type": "object", "required": ["presence", "entities", "relationships"], "properties": {
    "presence": {"enum": ["present", "absent"]},
    "entities": {"type": "array", "items": {"type": "object", "properties": _ITEM,
                                            "required": ["id", "kind", "label", "basis", "evidence"]}},
    "relationships": {"type": "array", "items": {"type": "object",
                                                 "properties": {**_ITEM, "from": _STR, "to": _STR},
                                                 "required": ["id", "kind", "from", "to", "basis", "evidence"]}}}}
EXTRACTION_SCHEMA = {"type": "object", "required": ["base", "head"],
                     "properties": {"base": _SIDE, "head": _SIDE, "notes": _STR}}

EXTRACTION_PROMPT = """\
Extract one projection of a code change at two exact revisions.

Projection: {title} (id {pid})
Purpose: {purpose}
Entity kinds: {entity_kinds}
Relationship kinds: {relationship_kinds}
Instructions: {instructions}
Scope (repository-relative; read these, follow references only as far as the purpose needs): {paths}
{platform}
Read-only revision copies (paths inside them are repository-relative):
  base: {base_dir}   (commit {base})
  head: {head_dir}   (commit {head})
Changed files in scope: {changed}

Return `base` and `head`, each the projection at that revision, from files you actually read there.
- Same concept at both revisions → same `id` (stable names such as "kind:Name", never line numbers
  or positions), so the deterministic comparator can tell added, removed and modified apart.
- Every entity and every relationship needs evidence: `file` (repository-relative), `line` (1-based,
  at THAT revision), optional `endLine`, and `quote`: text copied exactly from that line (a short,
  distinctive fragment of one line, or consecutive lines up to endLine). Evidence is checked
  mechanically; items whose quote is not in the file at that revision are discarded.
- `basis`: "fact" when the item is directly declared in code at the cited line (a definition, a
  call, an import, a rendered element, a constant, a condition). "interpretation" when you infer it
  (a behavior, an intent, a state that is not named in code); then say why in `rationale`. Use
  "derived" for a deterministic reading of explicit source values (e.g. unit conversion). Give
  the derivation in `rationale` and cite every input.
- `data`: only short, stable facts about the item that a reviewer would want compared (values,
  options, conditions). No counts of other things, no line numbers, no prose. Prose goes to `description`.
- Relationships point the way things flow (caller → callee, owner → owned, state → next state);
  both ends must be entities in the same side.
- If the subject does not exist at a revision, return presence "absent" with empty lists.
- Keep it to what the purpose needs: usually 4 to 25 entities per side. No generic file maps.
"""


def extract_semantic(run, p, packet, *, agent_command=None, budget=None, timeout=900):
    m = run.manifest
    changed = [f["path"] for f in packet["files"] if any(_path_matches(f["path"], x) for x in p["paths"])]
    platform = ""
    if p.get("platform"):
        platform = (f"Platform: only what applies to {p['platform']} (this projection is one of a "
                    f"platform split: {p.get('platformRationale')}).\n")
    prompt = EXTRACTION_PROMPT.format(
        pid=p["id"], title=p["title"], purpose=p["purpose"], entity_kinds=", ".join(p.get("entityKinds") or []),
        relationship_kinds=", ".join(p.get("relationshipKinds") or []) or "(as needed)",
        instructions=p.get("instructions") or "(none)", paths=", ".join(p["paths"]), platform=platform,
        base_dir=run.snapshot("base"), head_dir=run.snapshot("head"), base=m["base"]["sha"],
        head=m["head"]["sha"], changed=", ".join(changed) or "(none)")
    if p.get("representation"):
        rep = p["representation"]
        primitive, collection, fields = representations.CATALOG[rep]
        prompt += (f"\nReview question: {p['reviewQuestion']}\nModel: {p['semanticModel']}\n"
                   f"Representation: {rep} ({primitive}). Required {collection} data: {rc.compact(fields)}.\n"
                   "Use stable IDs across the revisions. For cross-view navigation, optionally return symbol "
                   "using an exact identifier in a unique quote at its declaration. Cite that actual text at "
                   "its exact line. Avoid citing a reference as a declaration. Only report explicit ordering "
                   "or values in source. Explain unsupported extraction in notes.\n")
    folder = run.projection_dir(p["id"]) / "worker"
    if folder.exists():
        folder = folder.with_name("worker-" + rc.now().replace(":", ""))
    result, usage = agent_mod.run(folder, prompt, EXTRACTION_SCHEMA, cwd=run.path("snapshots"),
                                  add_dirs=[run.snapshot("base"), run.snapshot("head")],
                                  command=agent_command, max_budget_usd=budget, timeout=timeout)
    sides = {}
    for side in rc.SIDES:
        s = result.get(side)
        rc.require(isinstance(s, dict), f"extraction has no {side} side")
        sides[side] = {"presence": s.get("presence", "present"),
                       "entities": [_semantic_item(e, side, run) for e in s.get("entities") or []],
                       "relationships": [_semantic_item(r, side, run, rel=True) for r in s.get("relationships") or []]}
    notes = result.get("notes")
    return sides, {"worker": str(folder.relative_to(run.dir)), "usage": usage,
                   "notes": [notes.strip()] if isinstance(notes, str) and notes.strip() else []}


def _semantic_item(item, side, run, rel=False):
    out = {"id": str(item.get("id", "")), "kind": str(item.get("kind", "")), "label": str(item.get("label") or item.get("id", "")),
           "basis": item.get("basis") if item.get("basis") in CONFIDENCE else "interpretation",
           "rationale": item.get("rationale") or "", "description": item.get("description") or "",
           "data": item.get("data") if isinstance(item.get("data"), dict) else {},
           "evidence": [{"file": _relativize(e.get("file", ""), run, side), "line": e.get("line"),
                         "endLine": e.get("endLine"), "quote": e.get("quote")} for e in item.get("evidence") or []]}
    if item.get("symbol") and not rel:
        out["symbol"] = item["symbol"]
    if rel:
        out["from"], out["to"] = str(item.get("from", "")), str(item.get("to", ""))
    return out


def _relativize(path, run, side):
    path = str(path or "").strip()
    for s in (side, *rc.SIDES):
        snap = str(run.snapshot(s)) + "/"
        if path.startswith(snap):
            return path[len(snap):]
    return path[2:] if path.startswith("./") else path


# ============================================================ built-in extraction


def extract_builtin(run, adapter, p, trust=False):
    """Run an upstream built-in extractor at both revisions, each in its own throwaway workspace."""
    sides, provenance = {}, {}
    definition = adapter.builtin_definition(p["extractor"], p["id"], p.get("inputs"))
    for side in rc.SIDES:
        ws = Adapter.prepare_workspace(run.snapshot(side), run.path("workspaces", p["id"], side), {p["id"]: definition})
        raw, prov = adapter.extract_builtin(ws, p["id"], trust=trust)
        provenance[side] = prov
        def conv(item, rel=False):
            out = {"id": item["id"], "kind": item["kind"], "label": item.get("label") or item["id"],
                   "basis": "fact" if item.get("confidence", "authoritative") != "inferred" else "interpretation",
                   "rationale": "", "description": "", "data": item.get("data") or {},
                   "evidence": [{"file": e.get("source"), "line": (e.get("location") or {}).get("line"),
                                 "endLine": None, "quote": None} for e in item.get("evidence") or []],
                   "upstreamConfidence": item.get("confidence"), "previousIds": item.get("previousIds")}
            if rel:
                out["from"], out["to"] = item["from"], item["to"]
            return out
        sides[side] = {"presence": raw.get("presence", "present"), "schema": raw.get("schema"),
                       "vocabularies": raw.get("vocabularies"),
                       "entities": [conv(e) for e in raw.get("entities", [])],
                       "relationships": [conv(r, True) for r in raw.get("relationships", [])]}
    return sides, {"extractor": p["extractor"], "provenance": provenance}


# ===================================================================== evidence

_WS = re.compile(r"\s+")


def _norm(text):
    return _WS.sub(" ", str(text or "")).strip()


def check_evidence(files: rc.RevisionFiles, ev, label_hints=()):
    """Return the evidence with `status` verified|relocated|located|resolved|invalid and a reason."""
    out = dict(ev)
    path = str(ev.get("file") or "")
    if not path or path.startswith("/") or ".." in Path(path).parts:
        return {**out, "status": "invalid", "reason": f"not a repository-relative path: {path!r}"}
    lines = files.lines(path)
    if lines is None:
        return {**out, "status": "invalid", "reason": f"{path} does not exist at {files.sha[:12]}"}
    line = ev.get("line") if isinstance(ev.get("line"), int) else None
    end = ev.get("endLine") if isinstance(ev.get("endLine"), int) else None
    quote = _norm(ev.get("quote"))
    n = len(lines)
    if quote:
        qlines = max(1, len([q for q in str(ev.get("quote")).splitlines() if q.strip()]))
        if line and 1 <= line <= n:
            stop = min(n, max(end or line, line + qlines - 1))
            if quote in _norm(" ".join(lines[line - 1:stop])):
                return {**out, "line": line, "endLine": stop if stop > line else None, "status": "verified"}
        # Relocate: nearest window containing the quote.
        hits = [i + 1 for i in range(n) if quote in _norm(" ".join(lines[i:i + qlines]))]
        if hits:
            best = min(hits, key=lambda h: abs(h - (line or 0)))
            span = best + qlines - 1
            return {**out, "line": best, "endLine": span if span > best else None, "status": "relocated",
                    "reason": f"quote found at line {best}, cited line {line}"}
        return {**out, "status": "invalid", "reason": f"quote not found in {path} at {files.sha[:12]}"}
    if line:
        if 1 <= line <= n:
            return {**out, "endLine": end if end and line < end <= n else None, "status": "located"}
        return {**out, "status": "invalid", "reason": f"line {line} outside {path} ({n} lines)"}
    for hint in label_hints:
        hint = str(hint or "").strip()
        if len(hint) < 2:
            continue
        for pattern in (f'"{hint}"', f"'{hint}'", f"/{hint}\"", hint):
            for i, text in enumerate(lines):
                if pattern in text:
                    return {**out, "line": i + 1, "status": "resolved",
                            "reason": f"no line in source evidence; resolved by searching for {pattern!r}"}
    return {**out, "status": "invalid", "reason": f"no line and label not found in {path}"}


def validate_evidence(sides, files_by_side, representation=None, semantic=False):
    """Check every item's evidence at its own revision. Drop items with none valid and dangling edges."""
    report = {}
    validated = {}
    for side in rc.SIDES:
        files = files_by_side[side]
        s = sides[side]
        counts = {"verified": 0, "relocated": 0, "located": 0, "resolved": 0, "invalid": 0}
        dropped, kept_entities, ids = [], [], set()
        cited = list(dict.fromkeys(ev.get("file") for x in s["entities"] + s["relationships"]
                                   for ev in x["evidence"] if ev.get("file")))

        def check_all(item, hints):
            if item["evidence"]:
                return [check_evidence(files, ev, hints) for ev in item["evidence"]]
            # No citation at all (some built-ins omit it): search the name in files this extraction cites.
            for f in cited:
                r = check_evidence(files, {"file": f, "line": None, "quote": None}, hints)
                if r["status"] != "invalid":
                    r["reason"] = f"extractor gave no source; {r['reason']} in {f}"
                    return [r]
            return []
        def good_evidence(evs):
            if not (representation and semantic):
                return [ev for ev in evs if ev["status"] != "invalid"]
            exact = []
            for ev in evs:
                if ev["status"] in ("verified", "relocated"):
                    citation = {**ev, "side": side, "revision": files.sha, "endLine": ev.get("endLine") or ev["line"]}
                    if relevance.exact_citation(citation, files_by_side):
                        exact.append(ev)
            return exact

        for e in s["entities"]:
            problem = _structural(e, ids) or representations.item_problem(representation, "entities", e)
            evs = [] if problem else check_all(e, (e["label"], e["data"].get("name")))
            for ev in evs:
                counts[ev["status"]] += 1
            good = good_evidence(evs)
            if problem or not good:
                dropped.append({"id": e.get("id"), "collection": "entities",
                                "reason": problem or "; ".join(ev.get("reason", "") for ev in evs if ev.get("reason")) or "no valid exact quote"})
                continue
            ids.add(e["id"])
            item = {**e, "evidence": good, "rejectedEvidence": [ev for ev in evs if ev not in good]}
            if anchor := representations.identity(item, files):
                item["identity"] = anchor
            kept_entities.append(item)
        kept_rels, rel_ids = [], set()
        for r in s["relationships"]:
            problem = _structural(r, rel_ids) or representations.item_problem(representation, "relationships", r)
            if not problem and (r["from"] not in ids or r["to"] not in ids):
                problem = f"dangling: endpoint {r['from'] if r['from'] not in ids else r['to']} is not a kept entity"
            evs = [] if problem else check_all(r, (r.get("label"),))
            for ev in evs:
                counts[ev["status"]] += 1
            good = good_evidence(evs)
            if problem or not good:
                dropped.append({"id": r.get("id"), "collection": "relationships",
                                "reason": problem or "; ".join(ev.get("reason", "") for ev in evs if ev.get("reason")) or "no valid exact quote"})
                continue
            rel_ids.add(r["id"])
            kept_rels.append({**r, "evidence": good, "rejectedEvidence": [ev for ev in evs if ev["status"] == "invalid"]})
        validated[side] = {**s, "entities": kept_entities, "relationships": kept_rels}
        report[side] = {"revision": files.sha, "evidence": counts, "dropped": dropped,
                        "kept": {"entities": len(kept_entities), "relationships": len(kept_rels)}}
    return validated, report


def _structural(item, seen):
    if not item.get("id") or not item.get("kind"):
        return "missing id or kind"
    if item["id"] in seen:
        return f"duplicate id {item['id']}"
    return None


def to_upstream(side, schema, missing=()):
    """An upstream-valid extraction (closed schema): revision-specific evidence detail stays in the sidecar.

    `missing` lists the projection's paths that do not exist at this revision. Upstream requires an
    absent subject to name them; when none is missing, the subject is reported present but empty.
    """
    def item(x, rel=False):
        out = {"id": x["id"], "kind": x["kind"], "label": x["label"], "data": x["data"],
               "confidence": x.get("upstreamConfidence") or CONFIDENCE[x["basis"]],
               "evidence": [{"kind": "file", "source": ev["file"], "location": {"line": ev["line"]}}
                            for ev in x["evidence"]]}
        if rel:
            out["from"], out["to"] = x["from"], x["to"]
        if x.get("previousIds"):
            out["previousIds"] = x["previousIds"]
        return out
    absent = side.get("presence") == "absent" and not side["entities"] and bool(missing)
    doc = {"protocolVersion": 0, "schema": side.get("schema") or schema, "presence": "absent" if absent else "present",
           "entities": sorted((item(e) for e in side["entities"]), key=lambda x: x["id"]),
           "relationships": sorted((item(r, True) for r in side["relationships"]), key=lambda x: x["id"])}
    if side.get("vocabularies"):
        doc["vocabularies"] = side["vocabularies"]
    if absent:
        doc["missingInputs"] = sorted(set(missing))
    return doc


# =================================================================== comparison


def local_compare(before, after):
    """Fallback ID-matching comparator, used only when the upstream adapter is unavailable."""
    def canon(x):
        return {k: v for k, v in x.items() if k != "evidence"}
    changes = []
    for coll in ("entities", "relationships"):
        b = {x["id"]: x for x in before[coll]}
        a = {x["id"]: x for x in after[coll]}
        for i in sorted(set(b) | set(a)):
            if i not in a:
                changes.append({"id": i, "collection": coll, "before": [i], "after": [], "status": "removed"})
            elif i not in b:
                changes.append({"id": i, "collection": coll, "before": [], "after": [i], "status": "added"})
            elif canon(a[i]) != canon(b[i]):
                changes.append({"id": i, "collection": coll, "before": [i], "after": [i], "status": "modified"})
    steps = [{"kind": k, "changes": [c["id"] for c in changes if c["status"] == s]}
             for k, s in (("remove", "removed"), ("restructure", "modified"), ("add", "added"))]
    return {"format": "projections.comparison", "comparator": {"id": "local-fallback"},
            "comparison": {"protocolVersion": 0, "changes": changes, "steps": [s for s in steps if s["changes"]]}}


def compare(run, pid, validated, schema, adapter, scope=(), files_by_side=None):
    """Write upstream extractions, validate and compare them. Returns (comparison, notes)."""
    d = run.projection_dir(pid)
    paths = {}
    for side in rc.SIDES:
        present = files_by_side[side].files() if files_by_side else set()
        missing = [x for x in scope if not any(_path_matches(f, x) for f in present)]
        paths[side] = rc.save(d / f"{side}.extraction.json", to_upstream(validated[side], schema, missing))
    notes = []
    if adapter is None:
        notes.append("Upstream adapter unavailable: compared with the local ID-matching fallback.")
        return local_compare(rc.read(paths["base"]), rc.read(paths["head"])), notes
    for side in rc.SIDES:
        adapter.validate_extraction(paths[side])
    html = d / "upstream.html"
    if html.exists():
        html.unlink()
    try:
        cmp = adapter.compare(paths["base"], paths["head"], html=html)
    except AdapterError as exc:
        notes.append(f"Upstream HTML rendering failed; comparison retried without it: {exc}")
        cmp = adapter.compare(paths["base"], paths["head"])
    return cmp, notes


# ========================================================================= view


def build_view(run, p, validated, comparison, files_by_side, permalinks):
    """Decide what to draw and attach exact-revision source for every drawn node and edge."""
    changes = {(c["collection"], c["id"]): c for c in comparison["comparison"]["changes"]}
    items = {}
    for coll in ("entities", "relationships"):
        for side in rc.SIDES:
            for x in validated[side][coll]:
                rec = items.setdefault((coll, x["id"]), {"collection": coll, "id": x["id"], "sides": {}})
                rec["sides"][side] = x
    for (coll, iid), rec in items.items():
        c = changes.get((coll, iid))
        if c and c["status"] in ("added", "removed", "modified"):
            rec["status"] = c["status"]
        else:
            rec["status"] = "unchanged"
        rec["context"] = sorted(set((c or {}).get("context", {}).get("before", [])) |
                                set((c or {}).get("context", {}).get("after", [])))
    entities = {i: r for (coll, i), r in items.items() if coll == "entities"}
    rels = {i: r for (coll, i), r in items.items() if coll == "relationships"}
    changed = {k for k, r in items.items() if r["status"] != "unchanged"}
    empty = not entities
    focus = p.get("focus", "changed")
    if focus == "context" and len(entities) <= MAX_VISIBLE_ENTITIES:
        shown = set(entities)
    else:
        shown = {i for (coll, i) in changed if coll == "entities"}
        for (coll, i) in changed:
            if coll == "relationships":
                shown |= _ends(rels[i])
            for ctx in items[(coll, i)]["context"]:
                if ctx in entities:
                    shown.add(ctx)
    shown_rels = {i for i, r in rels.items() if _ends(r) <= shown}
    toggle = set(entities) if len(entities) <= MAX_TOGGLE_ENTITIES else shown
    toggle_rels = {i for i, r in rels.items() if _ends(r) <= toggle}
    if empty:
        visual = {"kind": "none", "reason": "empty", "note": "Nothing of this kind exists at either revision."}
    elif not changed and focus == "changed":
        visual = {"kind": "none", "reason": "unchanged",
                  "note": "No change: the extracted structure is identical at both revisions."}
    else:
        visual = {"kind": "diagram"}

    def node(i, r):
        return _view_item(r, files_by_side, permalinks, run)
    out_entities = [node(i, entities[i]) for i in sorted(toggle)]
    out_rels = [node(i, rels[i]) for i in sorted(toggle_rels)]
    for x in out_entities:
        x["default"] = x["id"] in shown
    for x in out_rels:
        x["default"] = x["id"] in shown_rels
    counts = {s: sum(1 for r in items.values() if r["status"] == s) for s in ("added", "removed", "modified", "unchanged")}
    steps = [{"kind": s.get("kind"), "changes": s["changes"]} for s in comparison["comparison"].get("steps", [])]
    return {"id": p["id"], "title": p["title"], "purpose": p["purpose"], "focus": focus,
            "unchangedRationale": p.get("unchangedRationale"), "source": p["source"],
            "extractor": p.get("extractor"), "schema": p["schema"], "platform": p.get("platform"),
            "comparator": comparison.get("comparator", {}).get("id"), "visual": visual, "counts": counts,
            **{k: p[k] for k in ("dimension", "reviewQuestion", "semanticModel", "representation",
                                   "representationReason", "comparisonMode", "renderer") if k in p},
            "steps": steps, "entities": out_entities, "relationships": out_rels,
            "hiddenUnchanged": len(entities) - len(toggle),
            "interpretations": sum(1 for x in out_entities + out_rels if x["basis"] == "interpretation"),
            "signature": sorted(f"{x['kind']}|{x['label']}" for x in out_entities if x["default"])}


def _ends(r):
    return {item[key] for item in r["sides"].values() for key in ("from", "to")}


def _view_item(r, files_by_side, permalinks, run):
    primary = r["sides"].get("head") or r["sides"]["base"]
    out = {"id": r["id"], "collection": r["collection"], "kind": primary["kind"], "label": primary["label"],
           "status": r["status"], "basis": primary["basis"], "rationale": primary.get("rationale", ""),
           "description": primary.get("description", ""), "sources": []}
    out["bySide"] = {side: {k: x[k] for k in ("label", "kind", "data", "from", "to", "basis", "identity") if k in x}
                     for side, x in r["sides"].items()}
    if r["collection"] == "relationships":
        out["from"], out["to"] = primary["from"], primary["to"]
    if r["status"] == "modified":
        out["data"] = {"before": r["sides"]["base"]["data"], "after": r["sides"]["head"]["data"]}
    else:
        out["data"] = {"value": primary["data"]}
    for side in rc.SIDES:
        x = r["sides"].get(side)
        if not x:
            continue
        files = files_by_side[side]
        for ev in x["evidence"]:
            out["sources"].append(source_record(run, side, files, permalinks.get(side), ev))
    return out


def source_record(run, side, files, permalink, ev):
    lines = files.lines(ev["file"]) or []
    end = ev.get("endLine") or ev["line"]
    lo = max(1, ev["line"] - EXCERPT_CONTEXT)
    hi = min(len(lines), max(end, ev["line"]) + EXCERPT_CONTEXT, lo + EXCERPT_MAX_LINES + EXCERPT_CONTEXT - 1)
    anchor = f"#L{ev['line']}" + (f"-L{end}" if end != ev["line"] else "")
    snap = run.snapshot(side) / ev["file"]
    return {
        "side": side, "revision": files.sha, "file": ev["file"], "line": ev["line"],
        "endLine": end if end != ev["line"] else None, "status": ev["status"],
        "reason": ev.get("reason"), "quote": ev.get("quote"),
        "excerpt": {"start": lo, "lines": lines[lo - 1:hi]},
        "permalink": (permalink + quote(ev["file"]) + anchor) if permalink else None,
        "snapshot": str(snap), "editor": f"vscode://file/{quote(str(snap))}:{ev['line']}"}


def mark_redundant(views):
    """Suppress a diagram whose visible entities duplicate an earlier projection's picture."""
    shown = []
    for v in views:
        if v["visual"]["kind"] != "diagram":
            continue
        sig = _evidenced_signature(v) if v.get("representation") else set(v["signature"])
        for other in shown:
            if v.get("representation") != other.get("representation"):
                continue
            o = _evidenced_signature(other) if other.get("representation") else set(other["signature"])
            if sig and o and (sig == o if v.get("representation") else len(sig & o) / len(sig | o) >= 0.9):
                v["visual"] = {"kind": "none", "reason": "redundant",
                               "note": f"Same picture as “{other['title']}”; shown there."}
                break
        else:
            shown.append(v)
    return views


def _evidenced_signature(view):
    return {rc.compact([x["collection"], x["kind"], x["label"], x.get("from"), x.get("to"), x["data"],
                        sorted((s["side"], s["file"], s["line"]) for s in x["sources"])])
            for x in view["entities"] + view["relationships"] if x["default"]}
