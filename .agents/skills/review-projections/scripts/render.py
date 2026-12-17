"""Standalone interactive HTML report for a review-projections run.

Reads only the run's files on disk (run.json, selection, per-projection status and
view). Diagrams are laid out deterministically here as SVG; report.js adds
interaction: clicking (or Enter on) any node or edge opens its exact source at
its revision. No network, no external assets.
"""

from __future__ import annotations

import html as _html
import json
import re
from pathlib import Path

import rp_common as rc
import editorial
import showcase
import report_stage2
import discovery

ASSETS = Path(__file__).resolve().parent / "assets"
NODE_H = 46
LAYER_GAP = 86
NODE_GAP = 26
PAD = 24
EDGE_SPACING = 18


def esc(x):
    return _html.escape(str(x if x is not None else ""), quote=True)


# ====================================================================== layout


def layout(nodes, edges):
    """Layered top-to-bottom layout. nodes: [{id,label,kind}], edges: [(from,to)]. Deterministic."""
    ids = [n["id"] for n in nodes]
    out = {i: [] for i in ids}
    for f, t in edges:
        if f in out and t in out and f != t:
            out[f].append(t)
    # Break cycles with a DFS in id order; back edges are ignored for layering.
    state, back = {}, set()

    for i in sorted(ids):
        if i in state:
            continue
        state[i] = 1
        stack = [(i, iter(sorted(out[i])))]
        while stack:
            u, neighbors = stack[-1]
            v = next(neighbors, None)
            if v is None:
                state[u] = 2
                stack.pop()
            elif state.get(v) == 1:
                back.add((u, v))
            elif v not in state:
                state[v] = 1
                stack.append((v, iter(sorted(out[v]))))
    dag = {i: [v for v in out[i] if (i, v) not in back] for i in ids}
    indeg = {i: 0 for i in ids}
    for i in ids:
        for v in dag[i]:
            indeg[v] += 1
    layer = {i: 0 for i in ids}
    queue = sorted(i for i in ids if indeg[i] == 0)
    while queue:
        u = queue.pop(0)
        for v in sorted(dag[u]):
            layer[v] = max(layer[v], layer[u] + 1)
            indeg[v] -= 1
            if indeg[v] == 0:
                queue.append(v)
    layers = {}
    for i in ids:
        layers.setdefault(layer[i], []).append(i)
    for k in layers:
        layers[k].sort()
    preds = {i: [] for i in ids}
    for i in ids:
        for v in dag[i]:
            preds[v].append(i)
    for sweep in range(4):
        rng = range(1, len(layers)) if sweep % 2 == 0 else range(len(layers) - 2, -1, -1)
        for k in rng:
            ref = {n: p for p, n in enumerate(layers[k - 1 if sweep % 2 == 0 else k + 1])}
            here = {n: p for p, n in enumerate(layers[k])}
            def bary(n):
                nb = preds[n] if sweep % 2 == 0 else dag[n]
                pos = [ref[x] for x in nb if x in ref]
                return sum(pos) / len(pos) if pos else here[n]
            layers[k] = sorted(layers[k], key=lambda n: (bary(n), n))
    byid = {n["id"]: n for n in nodes}
    size = {}
    for n in nodes:
        lines = wrap(n["label"])
        w = max(96, min(260, 16 + 7.4 * max(len(x) for x in lines + [n.get("kind", "")])))
        size[n["id"]] = (w, NODE_H + 14 * (len(lines) - 1), lines)
    widths = {k: sum(size[i][0] for i in v) + NODE_GAP * (len(v) - 1) for k, v in layers.items()}
    total_w = max(widths.values(), default=0) + 2 * PAD
    pos, y = {}, PAD
    for k in sorted(layers):
        x = PAD + (total_w - 2 * PAD - widths[k]) / 2
        h = max(size[i][1] for i in layers[k])
        for i in layers[k]:
            w, nh, lines = size[i]
            pos[i] = {"x": round(x, 1), "y": round(y, 1), "w": round(w, 1), "h": nh, "lines": lines,
                      "layer": k, "kind": byid[i].get("kind", "")}
            x += w + NODE_GAP
        y += h + LAYER_GAP
    return pos, round(total_w), round(y - LAYER_GAP + PAD)


def wrap(label, width=30):
    words, lines, cur = str(label).split(), [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > width:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    lines.append(cur)
    if len(lines) > 3:
        lines = lines[:3]
        lines[2] = lines[2][:width - 1] + "…"
    return lines or [""]


def edge_path(a, b, offset=0, obstacles=()):
    """A cubic path from a to b that does not run behind other boxes. Returns (d, label point)."""
    if b["layer"] > a["layer"]:
        x1, y1 = a["x"] + a["w"] / 2 + offset, a["y"] + a["h"]
        x2, y2 = b["x"] + b["w"] / 2 + offset, b["y"]
        blocked = [o for o in obstacles if a["layer"] < o["layer"] < b["layer"]
                   and _crosses(o, x1, y1, x2, y2)]
        if not blocked:
            dy = (y2 - y1) / 2
            return f"M{x1:.1f},{y1:.1f} C{x1:.1f},{y1 + dy:.1f} {x2:.1f},{y2 - dy:.1f} {x2:.1f},{y2:.1f}", \
                ((x1 + x2) / 2, (y1 + y2) / 2)
        # Detour beside the blocking boxes, on the side nearer the straight line.
        left = min(o["x"] for o in blocked) - 22
        right = max(o["x"] + o["w"] for o in blocked) + 22
        xs = left if abs(left - (x1 + x2) / 2) < abs(right - (x1 + x2) / 2) and left > 0 else right
        ym = (y1 + y2) / 2
        return (f"M{x1:.1f},{y1:.1f} C{x1:.1f},{y1 + 40:.1f} {xs:.1f},{y1 + 20:.1f} {xs:.1f},{ym:.1f} "
                f"S{x2:.1f},{y2 - 40:.1f} {x2:.1f},{y2:.1f}"), (xs, ym)
    # Same layer or upward: route around the right-hand side.
    x1, y1 = a["x"] + a["w"], a["y"] + a["h"] / 2 + offset
    x2, y2 = b["x"] + b["w"], b["y"] + b["h"] / 2 + offset
    if b["layer"] == a["layer"] and b["x"] > a["x"]:
        x1, x2 = a["x"] + a["w"], b["x"]
        mid = (x1 + x2) / 2
        return f"M{x1:.1f},{y1:.1f} C{mid:.1f},{y1 - 30:.1f} {mid:.1f},{y2 - 30:.1f} {x2:.1f},{y2:.1f}", (mid, y1 - 22)
    bulge = max([x1, x2] + [o["x"] + o["w"] for o in obstacles
                            if min(a["layer"], b["layer"]) <= o["layer"] <= max(a["layer"], b["layer"])]) + 40
    return f"M{x1:.1f},{y1:.1f} C{bulge:.1f},{y1:.1f} {bulge:.1f},{y2:.1f} {x2:.1f},{y2:.1f}", (bulge - 14, (y1 + y2) / 2)


def _crosses(box, x1, y1, x2, y2):
    """Whether the straight segment passes through the box (with a small margin)."""
    cy = box["y"] + box["h"] / 2
    t = (cy - y1) / (y2 - y1) if y2 != y1 else 0
    x = x1 + (x2 - x1) * t
    return box["x"] - 10 <= x <= box["x"] + box["w"] + 10


def svg(view, entity_idx, rel_idx, *, full, variant=None):
    ents = [e for e in view["entities"] if full or e["default"]]
    keep = {e["id"] for e in ents}
    rels = [r for r in view["relationships"] if (full or r["default"]) and r["from"] in keep and r["to"] in keep]
    pos, w, h = layout(ents, [(r["from"], r["to"]) for r in rels])
    pid = view["id"]
    marker = f'{pid}-{variant or ("all" if full else "changed")}'
    parts = [f'<svg class="diagram" viewBox="0 0 {w + 80} {h}" width="{w + 80}" height="{h}" role="img" '
             f'aria-label="{esc(view["title"])}" data-projection="{esc(pid)}">',
             '<defs>' + "".join(
                 f'<marker id="arrow-{esc(marker)}-{s}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" '
                 f'markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" class="arrow st-{s}"/></marker>'
                 for s in ("added", "removed", "modified", "unchanged")) + '</defs>']
    # Parallel edges between one pair are spread wider than their 14px hit stroke, centred on the
    # boxes, so each stays separately clickable along its whole length.
    bundle = {}
    for r in rels:
        bundle.setdefault(tuple(sorted((r["from"], r["to"]))), []).append(r["id"])
    for r in rels:
        members = bundle[tuple(sorted((r["from"], r["to"])))]
        offset = (members.index(r["id"]) - (len(members) - 1) / 2) * EDGE_SPACING
        d, (lx, ly) = edge_path(pos[r["from"]], pos[r["to"]], offset=offset,
                                obstacles=[v for k, v in pos.items() if k not in (r["from"], r["to"])])
        ref = f"{pid}/r/{rel_idx[r['id']]}"
        label = r["label"] if r["label"] and r["label"] != r["id"] else r["kind"]
        parts.append(
            f'<g class="edge st-{r["status"]} basis-{r["basis"]}" data-ref="{esc(ref)}" data-id="{esc(r["id"])}" '
            f'data-from="{esc(r["from"])}" data-to="{esc(r["to"])}" tabindex="0" role="button" '
            f'aria-label="{esc(r["status"])} relationship {esc(label)}: {esc(r["from"])} to {esc(r["to"])}">'
            f'<path class="hit" d="{d}"/><path class="line" d="{d}" marker-end="url(#arrow-{esc(marker)}-{r["status"]})"/>'
            f'<text class="edge-label" x="{lx:.1f}" y="{ly:.1f}">{esc(label[:28])}</text></g>')
    for e in ents:
        p = pos[e["id"]]
        ref = f"{pid}/e/{entity_idx[e['id']]}"
        text = "".join(f'<text class="label" x="{p["x"] + p["w"] / 2:.1f}" y="{p["y"] + 30 + 14 * k:.1f}">{esc(line)}</text>'
                       for k, line in enumerate(p["lines"]))
        parts.append(
            f'<g class="node st-{e["status"]} basis-{e["basis"]}" data-ref="{esc(ref)}" data-id="{esc(e["id"])}" '
            f'tabindex="0" role="button" aria-label="{esc(e["status"])} {esc(e["kind"])} {esc(e["label"])}">'
            f'<rect x="{p["x"]}" y="{p["y"]}" width="{p["w"]}" height="{p["h"]}" rx="6"/>'
            f'<text class="kind" x="{p["x"] + p["w"] / 2:.1f}" y="{p["y"] + 14:.1f}">{esc(e["kind"])}</text>{text}</g>')
    parts.append("</svg>")
    return "".join(parts), len(ents), len(rels)


# ====================================================================== report


def load(run):
    m = run.manifest
    sel_path = run.path("selection", "selection.json")
    selection = rc.read(sel_path) if sel_path.exists() else None
    statuses, views = [], {}
    pdir = run.path("projections")
    order = [p["id"] for p in (selection or {}).get("projections", [])]
    for pid in order:
        s = pdir / pid / "status.json"
        statuses.append(rc.read(s) if s.exists() else {"id": pid, "status": "failed", "failedStage": "extract",
                                                       "stages": {"extract": {"status": "failed", "error": "not run"}}})
        v = pdir / pid / "view.json"
        if v.exists():
            views[pid] = rc.read(v)
    return m, selection, statuses, views


def render(run):
    m, selection, statuses, views = load(run)
    selection = editorial.apply(run, selection)
    defs = {p["id"]: p for p in (selection or {}).get("projections", [])}
    data, sections, overview = {"base": m["base"], "head": m["head"], "projections": {}}, [], []
    order = {pid: i for i, pid in enumerate(defs)}
    statuses = sorted(statuses, key=lambda st: order.get(st["id"], len(order)))
    for st in statuses:
        pid = st["id"]
        if selection and selection.get("editedNotes"):
            st = _edited_status(st, selection["editedNotes"])
        p = defs.get(pid, {"title": pid, "purpose": ""})
        v = views.get(pid)
        if not v:
            stage = st.get("failedStage") or "?"
            err = (st["stages"].get(stage) or {}).get("error", "")
            overview.append(f'<tr class="row-failed"><td><a href="#p-{esc(pid)}">{esc(p["title"])}</a></td>'
                            f'<td colspan="4">Failed at {esc(stage)}</td></tr>')
            sections.append(f'<section class="projection failed" id="p-{esc(pid)}"><h2>{esc(p["title"])}</h2>'
                            f'<p class="purpose">{esc(p.get("purpose"))}</p>'
                            f'<p class="failure" data-failed-stage="{esc(stage)}">This projection failed at the '
                            f'<strong>{esc(stage)}</strong> stage. The other projections are unaffected.</p>'
                            f'<pre class="error">{esc(err)}</pre></section>')
            continue
        eidx = {e["id"]: i for i, e in enumerate(v["entities"])}
        ridx = {r["id"]: i for i, r in enumerate(v["relationships"])}
        data["projections"][pid] = {"title": v["title"], "entities": v["entities"], "relationships": v["relationships"],
                                    "steps": v["steps"], "representation": v.get("representation"),
                                    "visible": v["visual"]["kind"] == "diagram"}
        c = v["counts"]
        overview.append(
            f'<tr><td><a href="#p-{esc(pid)}">{esc(v["title"])}</a>{_platform(v)}</td>'
            f'<td class="n st-added">{c["added"]}</td><td class="n st-removed">{c["removed"]}</td>'
            f'<td class="n st-modified">{c["modified"]}</td>'
            f'<td>{esc(_visual_text(v, st))}</td></tr>')
        sections.append(_section(v, st, eidx, ridx, m, p))
    sel_step = m["steps"].get("selection", {})
    css = (ASSETS / "report.css").read_text(encoding="utf-8")
    js = (ASSETS / "report.js").read_text(encoding="utf-8")
    experimental = showcase.render(run, data)
    packet_path = run.path("change", "packet.json")
    packet = rc.read(packet_path) if packet_path.exists() else {}
    git_views, limitations = report_stage2.git_sections(run, packet, data) if packet else ("", "")
    relevance_html = report_stage2.score_section(run, data)
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    ticket = Path(m["spec"]["path"]).stem if m.get("spec") else m["head"]["ref"].split("/")[-1]
    ticket = ticket.replace("-", " ").replace("_", " ").title()
    head = f'{esc(ticket)} · Code review'
    navigation = ('<nav class="report-nav" aria-label="Report sections"><a href="#overview">Overview</a>'
                  '<a href="#code-statistics">Statistics</a><a href="#review-relevance">Relevance</a>'
                  '<a href="#why-projections">Projections</a><a href="#files-map">Changed files</a></nav>')
    body = [
        f'<header><div class="eyebrow">REVIEW PROJECTIONS</div><h1>{head}</h1><p class="revs">Before <code title="{esc(m["base"]["sha"])}">{esc(m["base"]["sha"][:10])}</code>'
        f' · After <code title="{esc(m["head"]["sha"])}">{esc(m["head"]["sha"][:10])}</code>'
        + (f' · Spec <code>{esc(m["spec"]["path"])}</code>' if m.get("spec") else "")
        + f'</p>{navigation}</header><main><div class="content">']
    if m["steps"].get("editorial", {}).get("status") == "degraded":
        body.append('<section class="editorial-warning"><h2>Draft — editorial review not passed</h2><p>Source validation and model prose are separate. Review the unapproved wording before sharing.</p></section>')
    if selection:
        body.append(f'<section class="summary" id="overview"><h2>What changed</h2><p class="interp">{esc(selection.get("changeSummary"))}</p>')
        if m.get("replayOf"):
            body.append(f'<p class="note">Semantic views and prose reused from {esc(m["replayOf"])}.</p>')
        if overview:
            body.append('<details class="projection-inventory"><summary>Projection inventory</summary><table class="overview"><thead><tr><th>Projection</th><th>Added</th><th>Removed</th>'
                        '<th>Modified</th><th>Shown as</th></tr></thead><tbody>' + "".join(overview) + '</tbody></table></details>')
        else:
            body.append('<p class="note">No semantic projections selected.</p>')
        body.append('</section>')
    else:
        body.append(f'<section class="projection failed"><h2>Projection selection failed</h2>'
                    f'<pre class="error">{esc(sel_step.get("error"))}</pre></section>')
    stats_html, separator, files_html = git_views.partition('<section id="files-map">')
    body.extend((stats_html, relevance_html))
    if selection and (defs or selection.get("rejected") or selection.get("droppedByValidation")):
        body.append(_selection_rationale(selection, defs))
    body.extend(sections)
    if separator:
        body.append(separator + files_html)
    if experimental:
        body.append(experimental)
    body.extend((limitations, _method(m)))
    body.append('</div><aside id="source-panel" tabindex="-1" aria-label="Source inspector" aria-live="polite"><div class="inspector-empty"><div class="inspector-icon" aria-hidden="true">⌕</div><h2>Source inspector</h2><p class="hint">Select a rule, component, connection or changed file. Its source and diff will appear here.</p></div></aside></main>')
    page = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width,initial-scale=1"><title>{head}</title><style>{css}</style></head><body>'
            + "".join(body) + f'<script type="application/json" id="rp-data">{payload}</script><script>{js}</script>'
            '</body></html>')
    out = run.path("report", "report.html")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")
    rc.save(run.path("report", "report.json"), data)
    return out


DIMENSION_LABELS = {"business-logic": "Business Logic", "architecture": "Architecture",
                    "dependencies": "Dependencies", "databases": "Databases", "api": "API",
                    "infrastructure": "Infrastructure", "pipelines": "Pipelines",
                    "texts-labels": "Texts and Labels", "security-policy": "Security Policy",
                    "agentic-flows": "Agentic Flows"}


def _projection_title(p):
    category = DIMENSION_LABELS.get(p.get("dimension"))
    return f'{category}. {p["title"]}' if category else p["title"]


def _selection_rationale(selection, defs):
    """Expose the recorded selection reasoning, not a new model judgment."""
    parts = ['<section class="selection-rationale" id="why-projections"><h2>Why these projections?</h2>'
]
    if not defs:
        parts.append('<p>No projections met the selection criteria.</p>')
    schema_names = {"architecture/v0": "Component and responsibility relationships",
                    "dag/v0": "Directed flow and decisions",
                    "graph/v0": "General relationships"}
    for pid, p in defs.items():
        source = ("Built-in extractor: " + str(p.get("extractor") or "unspecified")
                  if p["source"] == "builtin" else "Task-specific semantic extraction")
        parts.append(f'<div class="selection-item"><h3><a href="#p-{esc(pid)}">{esc(_projection_title(p))}</a></h3>')
        if p.get("reviewQuestion"):
            parts.append(f'<p class="review-question">{esc(p["reviewQuestion"])}</p>')
        parts.append(f'<p>{esc(p.get("reviewReason") or p["purpose"])}</p>')
        meta = [schema_names.get(p["schema"], p["schema"]), source]
        if p.get("representation"):
            meta.extend((p["dimension"], f'{p["representation"]} ({p["renderer"]})', p["comparisonMode"]))
        parts.append(f'<p class="note">{esc(" · ".join(meta))}</p>'
                     f'<a class="open-projection" href="#p-{esc(pid)}">Explore projection <span aria-hidden="true">→</span></a>')
        for key, label in (("unchangedRationale", "Unchanged context"), ("platformRationale", "Platform split")):
            if p.get(key):
                parts.append(f'<p class="note">{label}: {esc(p[key])}</p>')
        parts.append('</div>')
    if selection.get("rejected") or selection.get("droppedByValidation"):
        items = "".join(f'<li><strong>{esc(r.get("candidate"))}</strong>: {esc(r.get("reason"))}</li>'
                        for r in selection.get("rejected", []))
        items += "".join(f'<li><strong>{esc(d.get("id"))}</strong> (dropped by validation): '
                         f'{esc("; ".join(d.get("problems", [])))}</li>'
                         for d in selection.get("droppedByValidation", []))
        parts.append(f'<details class="considered"><summary>Considered, not shown</summary><ul>{items}</ul></details>')
    parts.append('</section>')
    return "".join(parts)


def _edited_status(st, edits):
    from copy import deepcopy
    st = deepcopy(st)
    for stage, record in st.get("stages", {}).items():
        values = record.get("notes") or []
        if isinstance(values, str):
            values = [values]
        record["notes"] = [edits.get(f"{st['id']}/{stage}/{i}", value) for i, value in enumerate(values)]
    return st


def _stage_notes(st):
    """Older runs store semantic notes as a string, newer runs as a list."""
    for stage, record in st.get("stages", {}).items():
        values = record.get("notes") or []
        if isinstance(values, str):
            values = [values]
        for value in values:
            if isinstance(value, str) and value.strip():
                yield stage, value.strip()


def _platform(v):
    return f' <span class="tag">{esc(v["platform"])}</span>' if v.get("platform") else ""


def _visual_text(v, st):
    vis = v["visual"]
    if vis["kind"] == "diagram":
        display = {"graph": "Graph", "ordered-table": "Ordered table", "comparison-table": "Comparison table",
                   "point-plot": "Point plot"}.get(v.get("renderer"), "Diagram")
        return display + (" (degraded)" if st["status"] == "degraded" else "")
    return vis["reason"] if vis["kind"] == "none" else vis["kind"]


def _diff_stats(run):
    p = run.path("change", "packet.json")
    if not p.exists():
        return ""
    files = rc.read(p)["files"]
    add = sum(f.get("added") or 0 for f in files)
    rem = sum(f.get("deleted") or 0 for f in files)
    return f"{len(files)} files changed, +{add} −{rem}"


def _section(v, st, eidx, ridx, m, definition=None):
    pid = v["id"]
    definition = definition or v
    meta = ("Built-in extractor " + esc(v["extractor"]) if v["source"] == "builtin" else "Source-backed semantic model")
    question = definition.get("reviewQuestion") or ""
    parts = [f'<section class="projection" id="p-{esc(pid)}" data-projection="{esc(pid)}">'
             f'<h2>{esc(_projection_title(definition))}{_platform(v)}</h2>'
             f'<p class="meta">{meta}</p>'
             + (f'<p class="projection-question">{esc(question)}</p>' if question else "")]
    if v["focus"] == "context" and v.get("unchangedRationale"):
        parts.append(f'<p class="note">Included as unchanged context: {esc(v["unchangedRationale"])}</p>')
    if v["visual"]["kind"] != "diagram":
        parts.append(f'<p class="no-visual" data-visual="{esc(v["visual"]["reason"])}">{esc(v["visual"]["note"])}</p>')
    elif v.get("representation"):
        parts.append(report_stage2.interactive(v, eidx, ridx, svg))
        if v.get("hiddenUnchanged"):
            parts.append(f'<p class="note">{v["hiddenUnchanged"]} unchanged entities are outside the displayed scope.</p>')
    else:
        default_svg, ne, nr = svg(v, eidx, ridx, full=False)
        full_svg, fe, fr = svg(v, eidx, ridx, full=True)
        toggle = fe > ne or fr > nr
        parts.append('<div class="legend"><span class="sw st-added">added</span><span class="sw st-removed">removed</span>'
                     '<span class="sw st-modified">modified</span><span class="sw st-unchanged">unchanged</span>'
                     '<span class="sw basis-fact">fact (declared in code)</span>'
                     '<span class="sw basis-interpretation">interpretation (inferred)</span></div>')
        if toggle:
            parts.append(f'<label class="toggle"><input type="checkbox" class="show-all"> Show unchanged '
                         f'({fe - ne} more boxes, {fr - nr} more arrows)</label>')
        parts.append(f'<div class="canvas view-default">{default_svg}</div>')
        if toggle:
            parts.append(f'<div class="canvas view-full" hidden>{full_svg}</div>')
        if v["steps"]:
            parts.append('<ol class="steps">' + "".join(
                f'<li><button type="button" data-step="{i}">{esc((s.get("kind") or "change").capitalize())}: '
                f'{len(s["changes"])} item{"s" if len(s["changes"]) != 1 else ""}</button></li>'
                for i, s in enumerate(v["steps"])) + '</ol>')
        if v.get("hiddenUnchanged"):
            parts.append(f'<p class="note">{v["hiddenUnchanged"]} unchanged items are not drawn.</p>')
        interp = [x for x in v["entities"] + v["relationships"] if x["basis"] == "interpretation" and x["default"]]
        if interp:
            idx = lambda x: f'{pid}/{"e" if x["collection"] == "entities" else "r"}/' + str(
                (eidx if x["collection"] == "entities" else ridx)[x["id"]])
            parts.append('<details class="interpretations"><summary>Interpretations in this picture '
                         f'({len(interp)})</summary><ul>' + "".join(
                             f'<li><a href="#" data-goto="{esc(idx(x))}">{esc(x["label"])}</a>: {esc(x["rationale"] or x["description"])}</li>'
                             for x in interp) + '</ul></details>')
    ev = v.get("evidence") or {}
    dropped = [d for s in rc.SIDES for d in (ev.get(s) or {}).get("dropped", [])]
    if dropped:
        parts.append('<details class="dropped"><summary>Discarded for lack of valid source evidence '
                     f'({len(dropped)})</summary><ul>' + "".join(
                         f'<li><code>{esc(d["id"])}</code>: {esc(d["reason"])}</li>' for d in dropped[:50]) + '</ul></details>')
    notes = list(_stage_notes(st))
    if notes:
        parts.append('<details class="stage-notes"><summary>Extraction notes and limitations</summary>'
                     + "".join(f'<p><strong>{esc(stage.capitalize())}:</strong> {esc(note)}</p>'
                               for stage, note in notes)
                     + '</details>')
    if v.get("upstreamHtml"):
        parts.append(f'<p class="meta"><a href="{esc(Path(v["upstreamHtml"]).as_uri())}">Open in the upstream Projections renderer</a></p>')
    parts.append('</section>')
    return "".join(parts)


def _method(m):
    a = m.get("adapter", {})
    adapter = (f'projections {esc(a.get("version") or a.get("pinned"))} ({esc(a.get("status"))})'
               + (f': {esc(a.get("error"))}' if a.get("error") else ""))
    return ('<section class="method"><h2>How to read this</h2><ul>'
            '<li>The summary and selection rationale are interpretive; the source citations are checked mechanically.</li>'
            '<li><strong>Facts</strong> (solid outline) are declared in code at the cited line. '
            '<strong>Interpretations</strong> (dashed outline) were inferred by the extraction session, which says why. <strong>Derived</strong> values include an explanation from cited source inputs.</li>'
            '<li>Every box and arrow cites a file and line at an exact commit. Each citation was checked against that '
            'commit: <em>verified</em> (quoted text found at the line), <em>relocated</em> (found nearby, line corrected), '
            '<em>located</em> (line exists; no quote), <em>resolved</em> (line found by searching for the name). '
            'Items without any valid citation were discarded.</li>'
            '<li>Added, removed and modified come from a deterministic comparison of the two extractions, not from the model.</li>'
            f'<li>Upstream: {adapter}.</li></ul></section>')


# ================================================================== validation


def validate_report(run, html_path):
    """Every drawn node and edge must resolve to source at the base or head commit, with an exact excerpt."""
    m = run.manifest
    text = Path(html_path).read_text(encoding="utf-8")
    mjson = re.search(r'<script type="application/json" id="rp-data">(.*?)</script>', text, re.S)
    problems = []
    rc.require(mjson, "report has no embedded data")
    data = json.loads(mjson.group(1).replace("<\\/", "</"))
    refs = re.findall(r'<g class="(node|edge)[^"]*" data-ref="([^"]+)"', text)
    refs += [("experimental" if ref.startswith("showcase/") else "inspection", ref)
             for ref in re.findall(r'data-goto="([^"]+/[er]/[0-9]+)"', text)]
    shas = {"base": m["base"]["sha"], "head": m["head"]["sha"]}
    files = {s: rc.RevisionFiles(run.root, sha) for s, sha in shas.items()}
    checked = set()
    for kind, ref in refs:
        if ref in checked:
            continue
        checked.add(ref)
        pid, coll, i = _html.unescape(ref).rsplit("/", 2)
        items = data["projections"].get(pid, {}).get("entities" if coll == "e" else "relationships", [])
        if int(i) >= len(items):
            problems.append(f"{ref}: no item")
            continue
        item = items[int(i)]
        if not item["sources"]:
            problems.append(f"{ref}: no source")
        for s in item["sources"]:
            if s["revision"] != shas.get(s["side"]):
                problems.append(f"{ref}: revision {s['revision'][:10]} is not the {s['side']} commit")
                continue
            lines = files[s["side"]].lines(s["file"])
            if lines is None or not (1 <= s["line"] <= len(lines)):
                problems.append(f"{ref}: {s['file']}:{s['line']} not in {s['side']}")
                continue
            ex = s["excerpt"]
            if lines[ex["start"] - 1:ex["start"] - 1 + len(ex["lines"])] != ex["lines"] or not (
                    ex["start"] <= s["line"] < ex["start"] + len(ex["lines"])):
                problems.append(f"{ref}: excerpt does not match {s['file']} at {s['side']}")
    if "git" in data:
        actual = discovery.changed_files(run.root, shas["base"], shas["head"])
        recorded = data["git"]["files"]
        if actual != [{k: v for k, v in f.items() if k not in ("diff", "links")} for f in recorded]:
            problems.append("Changed-file map differs from Git.")
        if data["git"]["statistics"] != discovery.summarize(actual):
            problems.append("Code statistics differ from Git.")
        for f in recorded:
            for side, link in f["links"].items():
                if link["revision"] != shas[side] or not files[side].exists(link["path"]):
                    problems.append(f'{side} file link does not resolve at the reviewed commit: {link["path"]}')
    result = {"status": "failed" if problems else "passed", "checkedItems": len(checked),
              "nodes": sum(1 for k, _ in refs if k == "node"), "edges": sum(1 for k, _ in refs if k == "edge"),
              "experimentalItems": len({ref for k, ref in refs if k == "experimental"}),
              "problems": problems[:50]}
    rc.save(run.path("report", "validation.json"), result)
    return result
