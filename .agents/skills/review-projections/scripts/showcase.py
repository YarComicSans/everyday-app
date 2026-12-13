"""Optional renderer laboratory. Input is generic data, never application-specific logic."""
from __future__ import annotations

import html
import json
import math
import rp_common as rc

TABLES = {"decision-table", "traceability", "contract-comparison", "permission-matrix", "texts-comparison"}
KINDS = TABLES | {"state-machine", "sequence", "timeline"}

def esc(x):
    return html.escape(str(x), quote=True)

def install(run, path):
    doc = rc.read(path)
    build(run, doc)
    rc.save(run.path("showcase", "input.json"), doc)

def build(run, doc):
    m = run.manifest
    rc.require(isinstance(doc, dict) and doc.get("revision") == m["head"]["sha"],
               "showcase must target the exact reviewed head")
    views = doc.get("views", [])
    rc.require(isinstance(views, list) and views, "no experimental representations")
    files = {side: rc.RevisionFiles(run.root, m[side]["sha"]) for side in rc.SIDES}
    entries = []
    seen = set()
    for view in views:
        kind = view.get("kind")
        rc.require(kind in KINDS and kind not in seen, "unsupported or duplicate experimental representation")
        seen.add(kind)
        rc.require(view.get("title") and view.get("purpose"), "showcase needs title and purpose")
        rows = view.get("rows")
        rc.require(isinstance(rows, list) and rows, "empty representation")
        if kind in TABLES:
            cols = view.get("columns", [])
            rc.require(isinstance(cols, list) and cols and all(isinstance(c, str) for c in cols), "missing columns")
        elif kind == "sequence":
            lanes = view.get("lanes", [])
            rc.require(isinstance(lanes, list) and len(lanes) >= 2 and len(set(lanes)) == len(lanes), "invalid lanes")
        elif kind == "timeline":
            rc.require(len(rows) >= 2 and view.get("xLabel") and view.get("yLabel"), "invalid timeline")
        if view.get("simulate"):
            rc.require(kind == "state-machine", "only explicit state-machine rows support replay")
            rc.require(all(isinstance(r, dict) and all(isinstance(r.get(k), str) and r[k].strip()
                           for k in ("from", "event", "to")) for r in rows), "invalid state replay row")
            keys = {(r["from"], r["event"]) for r in rows}
            rc.require(len(keys) == len(rows), "ambiguous state replay rule")
        for row in rows:
            if kind in TABLES:
                rc.require(isinstance(row.get("cells"), list) and len(row["cells"]) == len(cols), "wrong cell count")
            elif kind == "state-machine":
                rc.require(all(row.get(k) for k in ("from", "event", "to")), "invalid transition")
            elif kind == "sequence":
                rc.require(row.get("from") in lanes and row.get("to") in lanes and row.get("message"), "invalid sequence step")
            elif kind == "timeline":
                rc.require(all(isinstance(row.get(k), (int, float)) and math.isfinite(row[k]) for k in ("x", "y")), "invalid point")
            sources = []
            for ev in row.get("evidence", []):
                side = ev.get("side", "head")
                rc.require(side in files, "invalid source revision")
                src = files[side]
                lines = src.lines(ev["file"])
                start, end = ev["line"], ev.get("endLine", ev["line"])
                rc.require(lines is not None and 1 <= start <= end <= len(lines), "invalid source location")
                quote = ev.get("quote")
                rc.require(isinstance(quote, str) and quote and quote in "\n".join(lines[start-1:end]), "experimental source quote mismatch")
                lo, hi = max(1, start-2), min(len(lines), end+2)
                snap = run.snapshot(side) / ev["file"]
                sources.append({"side": side, "revision": src.sha, "file": ev["file"], "line": start,
                    "endLine": end if end != start else None, "status": "verified", "quote": quote,
                    "excerpt": {"start": lo, "lines": lines[lo-1:hi]}, "permalink": None,
                    "snapshot": str(snap), "editor": f"vscode://file/{snap}:{start}"})
            rc.require(bool(sources), "experimental item has no evidence")
            if view.get("simulate"):
                rule = {k: row[k] for k in ("from", "event", "to")}
                def source_declares_rule(source):
                    citation = source["quote"]
                    try:
                        return (source["side"] == "head" and json.loads(citation) == rule
                                and any(citation.strip() == line.strip().removesuffix(",")
                                        for line in source["excerpt"]["lines"]))
                    except (TypeError, ValueError):
                        return False
                rc.require(any(source_declares_rule(s) for s in sources),
                           "state replay needs a whole-line head JSON declaration of the unconditional rule")
            label = row.get("label") or " · ".join(str(c) for c in row.get("cells", [])) or row.get("message") or row.get("event") or f'{row.get("x")}, {row.get("y")}'
            # The alternative model is an interpretation, not an independently extracted fact.
            entries.append({"id": str(len(entries)), "collection": "entities", "kind": kind,
                "label": label, "status": "unchanged", "basis": "interpretation",
                "rationale": "Experimental representation of the cited source; not a review finding.",
                "description": row.get("description", ""), "sources": sources, "data": {"value": {}}})
        if kind == "timeline":
            rc.require(all(a["x"] < b["x"] for a,b in zip(rows, rows[1:])), "timeline x must increase")
    return entries

def btn(index, label="Source"):
    return f'<button class="exp-source" type="button" data-goto="showcase/e/{index}">{esc(label)}</button>'

def table(view, indices):
    head = "".join(f"<th>{esc(c)}</th>" for c in view["columns"]) + "<th>Evidence</th>"
    rows = "".join("<tr>" + "".join(f"<td>{esc(c)}</td>" for c in row["cells"]) +
                   f"<td>{btn(i)}</td></tr>" for row, i in zip(view["rows"], indices))
    return f'<div class="exp-scroll"><table class="exp-table"><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table></div>'

def state(view, indices):
    rows = '<div class="exp-states">' + "".join(
        f'<div class="exp-transition"><span class="exp-state">{esc(row["from"])}</span>'
        f'<span class="exp-arrow">{esc(row["event"])}<span aria-hidden="true"> → </span></span>'
        f'<span class="exp-state">{esc(row["to"])}</span>{btn(i)}</div>'
        for row, i in zip(view["rows"], indices)) + "</div>"
    if not view.get("simulate"):
        return rows
    states = sorted({r[k] for r in view["rows"] for k in ("from", "to")})
    events = sorted({r["event"] for r in view["rows"]})
    def choices(values, initial):
        return "".join(f'<option{" selected" if v == initial else ""}>{esc(v)}</option>' for v in values)
    rules = [{**{k: row[k] for k in ("from", "event", "to")}, "ref": f"showcase/e/{i}"}
             for row, i in zip(view["rows"], indices)]
    return (rows + f'<div class="scenario" data-rules="{esc(rc.compact(rules))}">'
            '<p class="note">Replay cited JSON rules in this view. This does not execute repository code.</p>'
            f'<div class="controls"><label>State <select class="scenario-state">{choices(states, rules[0]["from"])}</select></label>'
            f'<label>Event <select class="scenario-event">{choices(events, rules[0]["event"])}</select></label>'
            '<button type="button" class="scenario-step">Apply event</button></div>'
            '<p class="scenario-result" aria-live="polite"></p></div>')


def sequence(view, indices):
    lanes = view["lanes"]
    width = max(560, len(lanes)*145)
    xs = [width*(j+.5)/len(lanes) for j in range(len(lanes))]
    height = 64+len(indices)*65
    parts = [f'<svg class="exp-sequence" viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img" aria-label="{esc(view["title"])}">']
    for x,lane in zip(xs,lanes):
        parts.append(f'<rect x="{x-65}" y="8" width="130" height="30" rx="5"/><text x="{x}" y="27">{esc(lane)}</text>'
                     f'<path class="lifeline" d="M{x} 38 V{height-10}"/>')
    for j,(row,i) in enumerate(zip(view["rows"], indices)):
        a,b=xs[lanes.index(row["from"])],xs[lanes.index(row["to"])]
        y=65+j*65
        if a==b:
            d=f"M{a} {y} h42 v22 h-42"
            tx=a+55
            arrow=f"M{a+7} {y+18} L{a} {y+22} L{a+7} {y+26}"
        else:
            d=f"M{a} {y} H{b}"
            tx=(a+b)/2
            offset=7 if b>a else -7
            arrow=f"M{b-offset} {y-4} L{b} {y} L{b-offset} {y+4}"
        parts.append(f'<a href="#" data-goto="showcase/e/{i}" aria-label="{esc(row["message"])}">'
                     f'<path class="seq-line" d="{d}"/><path class="seq-line" d="{arrow}"/>'
                     f'<text x="{tx}" y="{y-9}">{esc(row["message"])}</text></a>')
    return '<div class="exp-scroll">'+"".join(parts)+"</svg></div>"

def timeline(view, indices):
    rows=view["rows"]
    xmin,xmax=rows[0]["x"],rows[-1]["x"]
    ymin,ymax=min(0,min(r["y"] for r in rows)),max(0,max(r["y"] for r in rows))
    if ymin==ymax: ymax+=1
    x=lambda v: 64+(v-xmin)/(xmax-xmin)*500 if xmax != xmin else 314
    y=lambda v: 170-(v-ymin)/(ymax-ymin)*125
    path=" ".join(("M" if j==0 else "L")+f"{x(r['x']):.2f} {y(r['y']):.2f}" for j,r in enumerate(rows))
    parts=[f'<svg class="exp-timeline" viewBox="0 0 610 220" width="610" height="220" role="img" aria-label="{esc(view["title"])}">'
           f'<path class="axis" d="M64 25V170H578"/><text x="10" y="15" class="axis-label">{esc(view["yLabel"])}</text>'
           f'<text x="314" y="209" class="axis-label">{esc(view["xLabel"])}</text>']
    if not view.get("discrete"):
        parts.append(f'<path class="curve" d="{path}"/>')
    for row,i in zip(rows,indices):
        px,py=x(row["x"]),y(row["y"])
        ref = f"showcase/e/{i}" if isinstance(i, int) else i
        parts.append(f'<a href="#" data-item-ref="{esc(ref)}" data-goto="{esc(ref)}" aria-label="{esc(row.get("label", "Point"))}">'
                     f'<circle cx="{px}" cy="{py}" r="5"/><text x="{px}" y="{py-11}">{esc(row["y"])}</text>'
                     f'<text x="{px}" y="188">{esc(row["x"])}</text></a>')
    return '<div class="exp-scroll">'+"".join(parts)+"</svg></div>"

def render(run, data):
    path=run.path("showcase", "input.json")
    if not path.exists(): return ""
    doc=rc.read(path)
    entries=build(run,doc)
    rc.require("showcase" not in data["projections"], "reserved showcase id")
    data["projections"]["showcase"]={"title":"Representation laboratory","entities":entries,"relationships":[],"steps":[]}
    parts=['<section class="showcase"><h2>Representation laboratory</h2><p class="note">Experimental alternatives, not additional selected projections or review findings. Select an item to inspect its source. These examples deliberately overlap to compare readability.</p>']
    offset=0
    for view in doc["views"]:
        ids=range(offset,offset+len(view["rows"]))
        offset+=len(view["rows"])
        fn = table if view["kind"] in TABLES else {"state-machine": state, "sequence": sequence, "timeline": timeline}[view["kind"]]
        parts.append(f'<article class="experiment" data-representation="{esc(view["kind"])}"><h3>{esc(view["title"])}</h3><p>{esc(view["purpose"])}</p>{fn(view,ids)}</article>')
    return "".join(parts)+"</section>"
