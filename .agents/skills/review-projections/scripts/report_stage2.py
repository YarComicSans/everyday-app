"""Offline HTML sections and representation primitives for Stage 2."""
from __future__ import annotations

import html
from pathlib import PurePosixPath
from urllib.parse import quote

import discovery
import relevance
import representations
import rp_common as rc
import showcase
import stages

STATUS = {"A": "Added", "D": "Deleted", "M": "Modified", "R": "Renamed", "C": "Copied", "T": "Type changed"}


def esc(x):
    return html.escape(str(x if x is not None else ""), quote=True)


def git_sections(run, packet, data):
    m = run.manifest
    if "statistics" not in packet:
        packet = stages.change_packet(run.root, m["base"]["sha"], m["head"]["sha"])
    files, stats = packet["files"], packet["statistics"]
    patches = {p["path"]: p["diff"] for p in packet["diffs"]}
    urls = {side: rc.remote_permalink(run.root, m[side]["sha"]) for side in rc.SIDES}
    tree = {"dirs": {}, "files": [], "count": 0}
    entries = []
    for f in files:
        status = f["status"]
        links = {}
        for side in rc.SIDES:
            if (side, status) in (("base", "A"), ("head", "D")):
                continue
            path = f.get("previousPath", f["path"]) if side == "base" else f["path"]
            source = run.snapshot(side) / path
            links[side] = {"path": path, "revision": m[side]["sha"],
                           "url": urls[side] + quote(path) if urls[side] else source.as_uri()}
        index = len(entries)
        entries.append({**f, "diff": patches.get(f["path"]), "links": links})
        branch = tree
        branch["count"] += 1
        for directory in PurePosixPath(f["path"]).parts[:-1]:
            branch = branch["dirs"].setdefault(directory, {"dirs": {}, "files": [], "count": 0})
            branch["count"] += 1
        branch["files"].append(index)

    def file_rows(node, depth=0):
        parts = ['<ul class="file-branches">']
        for name, branch in sorted(node["dirs"].items()):
            opened = " open" if len(files) <= 24 and depth <= 2 else ""
            parts.append(f'<li><details class="file-directory"{opened}><summary>{esc(name)}/ '
                         f'<span class="note">({branch["count"]})</span></summary>{file_rows(branch, depth+1)}</details></li>')
        for i in node["files"]:
            f = entries[i]
            amounts = "binary" if f["binary"] else f'+{f["added"]} −{f["deleted"]}'
            label = esc(PurePosixPath(f["path"]).name)
            if f.get("previousPath"):
                label = f'{esc(f["previousPath"])} → {label}'
            parts.append(f'<li class="file-row" data-file-index="{i}"><button type="button" data-file="{i}">{label}</button> '
                         f'<span class="note">{esc(STATUS.get(f["status"], f["status"]))} · {amounts}</span></li>')
        parts.append('</ul>')
        return "".join(parts)

    data["git"] = {"statistics": stats, "files": entries, "omittedDiffs": packet["omittedDiffs"]}
    total = stats["files"]
    statuses = stats["statuses"]
    filters = "".join(f'<button type="button" class="stat-filter status-{esc(k)}" data-file-filter="{esc(k)}">'
                      f'<span class="status-dot"></span>{n} {esc(STATUS.get(k,k).lower())}</button>' for k,n in statuses.items())
    if stats["binary"]:
        filters += f'<button type="button" data-file-filter="binary">{stats["binary"]} binary</button>'
    colors = "".join(f'<span class="status-{esc(k)}" style="flex:{n}" title="{n} {esc(STATUS.get(k,k))}"></span>'
                     for k,n in statuses.items() if n)
    stats_section = (f'<section id="code-statistics"><h2>Code statistics</h2>'
                     '<div class="stat-grid">'
                     f'<div class="stat"><span>Changed files</span><strong>{total:,}</strong></div>'
                     f'<div class="stat stat-add"><span>Lines added</span><strong>+{stats["added"]:,}</strong></div>'
                     f'<div class="stat stat-remove"><span>Lines removed</span><strong>−{stats["deleted"]:,}</strong></div></div>'
                     + (f'<div class="stat-stack" aria-label="Changed files by status">{colors}</div>' if total else '') +
                     f'<div class="controls stat-filters">{filters}</div></section>')
    map_section = ('<section id="files-map"><h2>Changed files</h2>'
                   '<div class="controls"><label>Find a file <input type="search" class="file-search"></label>'
                   '<button type="button" data-file-filter="">Clear filters</button></div>'
                   '<p class="note" id="file-result" aria-live="polite"></p>'
                   + (file_rows(tree) if files else '<p>The revisions have identical trees.</p>') + '</section>')
    signals = packet["discovery"]
    notes = [*signals["limitations"]]
    if packet["omittedDiffs"]:
        notes.append(f'{len(packet["omittedDiffs"])} file patches omitted from the bounded discovery packet.')
    if signals["truncated"]:
        notes.append("Discovery lists capped: " + ", ".join(signals["truncated"]) + ".")
    limitations = ('<section id="discovery-limitations"><h2>Discovery limitations</h2><ul>'
                   + "".join(f"<li>{esc(x)}</li>" for x in notes) + "</ul></section>")
    return stats_section + map_section, limitations


def score_section(run, data):
    path = run.path("selection", "relevance.json")
    m = run.manifest
    score = rc.read(path) if path.exists() else relevance.assess(
        None, {}, relevance.DEFAULTS, "Saved legacy run. No Stage 2 assessment was performed.")
    data["relevance"] = score
    files = {side: rc.RevisionFiles(run.root, m[side]["sha"]) for side in rc.SIDES}
    urls = {side: rc.remote_permalink(run.root, files[side].sha) for side in rc.SIDES}
    entries = []
    refs = {}

    def evidence_buttons(citations):
        buttons = []
        for ev in citations:
            side = ev["side"]
            key = (side, ev["file"], ev["line"], ev.get("endLine"), ev["quote"])
            if key not in refs:
                refs[key] = len(entries)
                entries.append({"label": f'{ev["file"]}:{ev["line"]}', "kind": "PRS citation",
                                "collection": "entities", "status": "observed", "basis": "fact",
                                "sources": [stages.source_record(run, side, files[side], urls[side], ev)]})
            buttons.append(f'<button class="exp-source" type="button" '
                           f'data-goto="relevance/e/{refs[key]}">{esc(side)} {esc(ev["file"])}:{ev["line"]}</button>'
                           + (f' <span class="note" title="{esc(ev.get("correctionReason"))}">(corrected from line {ev["originalLine"]})</span>'
                              if ev.get("status") == "relocated" else ""))
        return " ".join(buttons)

    rows = []
    for r in score["dimensions"]:
        description = [f'<p>{esc(r["reason"])} {evidence_buttons(r["evidence"])}</p>']
        for k, c in r["criteria"].items():
            value = "Unknown" if c["value"] is None else f'{c["value"]}/4 · {c["points"]:g} of {c["weight"]} points'
            rejected = f' · {c["invalidEvidence"]} invalid citation(s)' if c["invalidEvidence"] else ""
            description.append(f'<p><strong>{esc(k)}</strong> {value}{rejected} {esc(c["reason"])} '
                               f'{evidence_buttons(c["evidence"])}</p>')
        if o := r["override"]:
            description.append(f'<p><strong>{esc(o["kind"])}</strong> {esc(o["reason"])} '
                               f'{evidence_buttons(o["evidence"])}</p>')
        for note in r["limitations"] + r.get("distinctValues", []):
            description.append(f'<p class="note">{esc(note)}</p>')
        for pid, outcome in r.get("outcomes", {}).items():
            description.append(f'<p><a href="#p-{esc(pid)}">{esc(pid)}</a> · {esc(outcome["status"])} '
                               f'{esc(outcome["reason"])}</p>')
        number = "—" if r["score"] is None else f'{r["score"]:g}'
        band = f' · {esc(r["tier"])}' if r["tier"] else ""
        rows.append(f'<tr data-dimension="{esc(r["dimension"])}"><th scope="row">{esc(r["dimension"])}</th>'
                    f'<td>{esc(r["applicability"])}</td><td>{number}{band}</td>'
                    f'<td>{esc(r["decision"].capitalize())} · {esc(r["decisionReason"])}'
                    f'<details><summary>Criteria and evidence</summary>{"".join(description)}</details></td>'
                    '<td class="preview">—</td></tr>')
    data["projections"]["relevance"] = {"title": "Review relevance", "entities": entries, "relationships": [], "steps": []}
    controls = "".join(f'<label>{k.capitalize()} <input type="number" data-threshold="{k}" '
                       f'min="1" max="100" value="{v}"></label>' for k, v in score["config"]["thresholds"].items())
    labels = {"business-logic": "Business logic", "architecture": "Architecture",
              "dependencies": "Dependencies", "databases": "Databases", "api": "API changes",
              "infrastructure": "Infrastructure", "pipelines": "Pipelines",
              "texts-labels": "Texts and labels", "security-policy": "Security policy",
              "agentic-flows": "Agentic flows"}
    cutoff = score["config"]["thresholds"]["optional"]
    ranked = sorted(score["dimensions"], key=lambda r: (r["score"] is None, -(r["score"] or 0)))
    def matches(r):
        return bool(r["override"]) or (r["applicability"] == "applicable" and
               r["score"] is not None and r["score"] > 0 and r["score"] >= cutoff)
    bars = []
    for r in ranked:
        dim = r["dimension"]
        n = r["score"]
        selected = matches(r)
        number = f"{n:g}" if n is not None else "—"
        caption = ("Critical override" if r["override"] else
                   "Not applicable" if r["applicability"] == "not-applicable" else
                   "Unknown" if n is None else "Meets threshold" if selected else "Below threshold")
        bars.append(f'<div class="relevance-bar-row{" is-match" if selected else ""}" data-relevance-bar="{esc(dim)}">'
                    f'<div class="relevance-bar-head"><button class="relevance-detail-link" type="button" data-relevance-detail="{esc(dim)}">'
                    f'{esc(labels.get(dim,dim))}</button><span class="relevance-score">{number}</span>'
                    f'<span class="relevance-mark" aria-label="{esc(caption)}" title="{esc(caption)}">{"✓" if selected else "−"}</span></div>'
                    f'<div class="relevance-track" role="meter" aria-label="{esc(labels.get(dim,dim))} relevance"'
                    + (f' aria-valuemin="0" aria-valuemax="100" aria-valuenow="{n}"' if n is not None else ' aria-valuetext="Unscored"') +
                    f'><span style="width:{n or 0}%"></span></div>'
                    f'<div class="relevance-bar-note">{esc(caption)} · Recorded: {esc(r["decision"])}</div></div>')
    count = sum(matches(r) for r in ranked)
    recorded = sum(r["decision"] == "selected" for r in ranked)
    return ('<section id="review-relevance"><h2>Review relevance</h2>'
            '<p class="relevance-intro">Explore which review categories meet a different inclusion threshold.</p>'
            '<div class="relevance-slider-head"><label for="relevance-cutoff">Inclusion threshold</label>'
            f'<output id="relevance-cutoff-value" for="relevance-cutoff">{cutoff}/100</output></div>'
            f'<input id="relevance-cutoff" type="range" min="0" max="100" step="0.5" value="{cutoff}">'
            '<div class="relevance-slider-foot"><span>0</span><button type="button" id="relevance-reset">Reset</button><span>100</span></div>'
            f'<div class="relevance-count" id="relevance-count" aria-live="polite">{count} {"category" if count == 1 else "categories"} meet threshold</div>'
            f'<p class="note relevance-explainer">Recorded selection: {recorded}. Preview only; unscored categories remain unscored. Critical overrides remain included.</p>'
            f'<div class="relevance-bars">{"".join(bars)}</div>'
            '<details id="relevance-details" class="relevance-details"><summary>Scoring criteria, evidence and recorded decisions</summary>'
            '<details><summary>Advanced score-tier thresholds</summary>'
            f'<div class="controls">{controls}</div><p class="note" id="threshold-feedback" aria-live="polite">'
            'Preview changes score tiers only. Recorded decisions and rendered views stay fixed.</p></details>'
            '<div class="exp-scroll"><table class="exp-table"><thead><tr><th>Dimension</th><th>Applicability</th>'
            '<th>PRS</th><th>Recorded decision</th><th>Preview tier</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div></details></section>')



def side_view(view, side):
    if side == "diff":
        return view
    return {**view, **{coll: [{**x, **x["bySide"][side], "data": {"value": x["bySide"][side]["data"]}}
                             for x in view[coll] if side in x.get("bySide", {})]
                      for coll in ("entities", "relationships")}}


def drawing(view, eidx, ridx, side, full, graph):
    v = side_view(view, side)
    if not any(x["default"] or full for x in v["entities"]):
        return '<p class="note">No items in this revision and filter.</p>'
    rep = view["representation"]
    primitive, collection, fields = representations.CATALOG[rep]
    if primitive == "graph":
        if rep in ("data-flow", "state-machine"):
            key = "event" if rep == "state-machine" else "payload"
            v = {**v, "relationships": [{**x, "label": value(x).get(key, x["label"])} for x in v["relationships"]]}
        return graph(v, eidx, ridx, full=full, variant=f'{side}-{"all" if full else "changed"}')[0]
    items = [x for x in v[collection] if full or x["default"]]
    if primitive == "point-plot":
        return point_plot(v, items, eidx, side)
    parts = ['<div class="exp-scroll"><table class="exp-table"><thead><tr><th>Item</th><th>Change</th>']
    parts.extend(f'<th>{esc(k.replace("xUnit", "X unit").replace("yUnit", "Y unit").capitalize())}</th>' for k in fields)
    parts.append('<th>Source</th></tr></thead><tbody>')
    code, idx = ("e", eidx) if collection == "entities" else ("r", ridx)
    names = {e["id"]: e["label"] for e in v["entities"]}
    if primitive == "ordered-table":
        items.sort(key=lambda x: (value(x).get("order", 0), x["id"]))
    for item in items:
        ref = f'{v["id"]}/{code}/{idx[item["id"]]}'
        label = item["label"]
        if code == "r":
            label = f'{names.get(item["from"], item["from"])} → {names.get(item["to"], item["to"])}'
        parts.append(f'<tr data-item-ref="{esc(ref)}" class="model-row st-{esc(item["status"])}"><th scope="row"><button class="row-inspect" type="button" data-goto="{esc(ref)}">{esc(label)}</button></th><td><span class="change-label">{esc(item["status"])}</span></td>')
        for k in fields:
            d = item["data"]
            raw = value(item).get(k)
            cell = esc(rc.compact(raw) if isinstance(raw, (dict, list)) else raw)
            if side == "diff" and "before" in d and d["before"].get(k) != raw:
                before = d["before"].get(k)
                cell = f'<del>{esc(rc.compact(before) if isinstance(before, (dict, list)) else before)}</del> → <ins>{cell}</ins>'
            parts.append(f'<td>{cell}</td>')
        parts.append(f'<td><button type="button" class="exp-source" data-goto="{esc(ref)}">Inspect</button></td></tr>')
    parts.append('</tbody></table></div>')
    return "".join(parts)


def value(item):
    d = item["data"]
    return d.get("after", d.get("value", {}))


def point_plot(view, items, eidx, side):
    paths = []
    for revision in (rc.SIDES if side == "diff" else (side,)):
        points = []
        for x in items:
            values = x.get("bySide", {}).get(revision, {}).get("data")
            if values:
                points.append({**values, "label": x["label"], "ref": f'{view["id"]}/e/{eidx[x["id"]]}'})
        if points:
            units = sorted({(p["xUnit"], p["yUnit"]) for p in points})
            for xunit, yunit in units:
                rows = sorted((p for p in points if (p["xUnit"], p["yUnit"]) == (xunit, yunit)),
                              key=lambda p: (p["x"], p["y"], p["ref"]))
                # Plot discrete source values. Connecting points could imply interpolation.
                paths.append(showcase.timeline({"rows": rows, "xLabel": xunit, "yLabel": yunit,
                                                "title": revision.capitalize() + " source values", "discrete": True},
                                               [p["ref"] for p in rows]))
    return "".join(paths) or '<p class="note">No source values in this revision and filter.</p>'


def interactive(view, eidx, ridx, graph):
    if view["comparisonMode"] == "before-after-diff":
        compare = ('<label>Revision <select class="compare-mode"><option value="diff">Diff</option>'
                   '<option value="base">Before</option><option value="head">After</option></select></label>')
    else:
        compare = ''
    extra = ('<label>Change <select class="change-filter"><option value="">All changes</option>'
             '<option value="added">Added</option><option value="removed">Removed</option>'
             '<option value="modified">Modified</option><option value="unchanged">Unchanged</option></select></label>')
    if view["representation"] == "texts-comparison":
        locales = sorted({d["data"]["locale"] for x in view["entities"] for d in x.get("bySide", {}).values()})
        extra += ('<label>Locale <select class="locale-filter"><option value="">All</option>'
                 + "".join(f'<option>{esc(locale)}</option>' for locale in locales) + '</select></label>')
    if view["renderer"] == "graph":
        extra += '<button type="button" class="related" aria-pressed="false">Focus related</button>'
        if view["representation"] == "dependency-graph":
            extra += '<button type="button" class="dependency-paths" aria-pressed="false">Trace dependencies</button>'
    if view["renderer"] in ("graph", "point-plot"):
        extra += "".join(f'<button type="button" data-canvas-action="{action}">{label}</button>' for action, label in
                         (("in", "Zoom in"), ("out", "Zoom out"), ("reset", "Reset zoom"),
                          ("full", "Fullscreen"), ("svg", "Save SVG"), ("png", "Save PNG")))
    default = drawing(view, eidx, ridx, "diff", False, graph)
    modes = ("diff", "base", "head") if view["comparisonMode"] == "before-after-diff" else ("diff",)
    templates = []
    for mode in modes:
        for full in (False, True):
            if mode == "diff" and not full:
                continue
            drawing_html = drawing(view, eidx, ridx, mode, full, graph)
            templates.append(f'<template data-view="{mode}-{int(full)}">{drawing_html}</template>')
    templates.append(f'<template data-view="diff-0">{default}</template>')
    help_text = {"graph": "Select a component or connection to inspect its source. Use Focus related to isolate its immediate connections.",
                 "comparison-table": "Select a row to inspect the exact source behind its condition or value. Search to narrow the rules.",
                 "ordered-table": "Select a step to inspect the source behind the interaction.",
                 "point-plot": "Select a point to inspect the source behind the value."}.get(view["renderer"], "")
    legend = ('<div class="legend"><span class="sw st-added">Added</span><span class="sw st-removed">Removed</span>'
              '<span class="sw st-modified">Modified</span><span class="sw st-unchanged">Unchanged</span></div>')
    return (f'<p class="view-guide">{esc(help_text)}</p>{legend}<div class="controls review-controls">{compare}<label><input type="checkbox" class="stage2-all">'
            ' Show unchanged</label><label>Find <input class="projection-search" type="search"></label>'
            f'{extra}</div><p class="note view-feedback" aria-live="polite"></p>'
            f'<div class="canvas view-default stage2-canvas" tabindex="0" aria-label="Projection view">{default}</div>'
            + "".join(templates))
