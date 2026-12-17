"""Representation contracts shared by selection, extraction, and rendering.

A representation names its model shape and renderer primitive separately.
"""
from __future__ import annotations

import math
import re

# (primitive, row collection, required comparable attributes)
CATALOG = {
    "component-graph": ("graph", "entities", {}),
    "dependency-graph": ("graph", "entities", {}),
    "flow-graph": ("graph", "entities", {}),
    "data-flow": ("graph", "relationships", {"payload": "text"}),
    "state-machine": ("graph", "relationships", {"event": "text"}),
    "sequence": ("ordered-table", "relationships", {"order": "ordinal", "message": "text"}),
    "swimlane": ("ordered-table", "relationships", {"order": "ordinal", "lane": "text", "step": "text"}),
    "decision-table": ("comparison-table", "entities", {"condition": "text", "outcome": "text"}),
    "erd": ("graph", "entities", {"fields": "object"}),
    "contract-comparison": ("comparison-table", "entities", {"contract": "structured"}),
    "timeline": ("point-plot", "entities", {"x": "number", "y": "number", "xUnit": "text", "yUnit": "text"}),
    "texts-comparison": ("comparison-table", "entities", {"key": "text", "locale": "text", "text": "string"}),
    "permission-matrix": ("comparison-table", "entities", {"principal": "text", "resource": "text", "action": "text", "effect": "text"}),
    "traceability-matrix": ("comparison-table", "entities", {"requirement": "text", "implementation": "text"}),
}
DEFAULT_VIEWS = {"files-map": "file-tree", "code-statistics": "stats-bars"}


def description():
    return "\n".join(
        f"- {name}: {primitive} primitive, fields in {collection} item data: "
        + (", ".join(f"{k} ({v})" for k, v in fields.items()) or "no additional fields")
        for name, (primitive, collection, fields) in CATALOG.items())


def item_problem(representation, collection, item):
    if representation not in CATALOG:
        return None
    primitive, rows, fields = CATALOG[representation]
    if item["basis"] in ("interpretation", "derived") and not str(item.get("rationale") or "").strip():
        return "inferred or derived item needs a rationale"
    if rows != collection:
        return None
    for name, kind in fields.items():
        value = item["data"].get(name)
        if kind == "text":
            ok = isinstance(value, str) and bool(value.strip())
        elif kind == "string":
            ok = isinstance(value, str)
        elif kind == "ordinal":
            ok = type(value) is int and value > 0
        elif kind == "number":
            ok = type(value) in (int, float) and -1e12 <= value <= 1e12 and math.isfinite(value)
        elif kind == "object":
            ok = isinstance(value, dict)
        else:
            ok = isinstance(value, (dict, list, str)) and bool(value)
        if not ok:
            return f"{representation} needs {name} ({kind}) in {collection} data"
    return None


def identity(item, files):
    """Only a quoted, uniquely located source anchor may link projections."""
    symbol = item.get("symbol")
    if not isinstance(symbol, str) or not symbol.strip() or len(symbol) > 150:
        return None
    token = re.compile(r"(?<![\w$])" + re.escape(symbol) + r"(?![\w$])")
    for ev in item["evidence"]:
        quote = ev.get("quote")
        if ev["status"] != "verified" or not isinstance(quote, str) or not token.search(quote):
            continue
        lines = files.lines(ev["file"])
        start, end = ev["line"], ev.get("endLine") or ev["line"]
        actual = "\n".join(lines[start-1:end])
        if quote not in actual:
            continue
        # A repeated source token needs a more specific evidence fragment.
        occurrences = files.text(ev["file"]).count(quote)
        if occurrences == 1 and len(token.findall(actual)) == 1:
            return {"revision": files.sha, "file": ev["file"], "line": start, "symbol": symbol}
    return None


def rank(candidates, report):
    """Return eligible candidates in priority order and record exclusion reasons."""
    rows = {r["dimension"]: r for r in report["dimensions"]}
    eligible, dropped = [], []
    for cand in candidates:
        if not isinstance(cand, dict):
            dropped.append({"id": None, "problems": ["projection must be a JSON object"]})
            continue
        dim, rep = cand.get("dimension"), cand.get("representation")
        row = rows.get(dim) if isinstance(dim, str) else None
        problems = []
        if not row:
            problems.append("unknown review dimension")
        elif not row["override"] and (row["applicability"] != "applicable" or row["tier"] in (None, "below-threshold")):
            problems.append(row["decisionReason"])
        elif not row["override"] and row["tier"] == "optional" and not _text(cand, "distinctValue"):
            problems.append("optional projection needs a distinct value")
        if not isinstance(rep, str) or rep not in CATALOG:
            problems.append("unsupported representation")
        if cand.get("comparisonMode") not in ("before-after-diff", "diff"):
            problems.append("unsupported comparison mode")
        for k in ("reviewQuestion", "semanticModel", "representationReason"):
            if not _text(cand, k):
                problems.append(f"missing {k}")
        if cand.get("source") == "builtin" and isinstance(rep, str) and rep in CATALOG and CATALOG[rep][2]:
            problems.append("built-in does not guarantee the representation's structured attributes")
        if problems:
            dropped.append({"id": cand.get("id"), "dimension": dim, "problems": problems})
        else:
            eligible.append({**cand, "renderer": CATALOG[rep][0]})
    eligible.sort(key=lambda p: (not rows[p["dimension"]]["override"], -(rows[p["dimension"]]["score"] or 0)))
    return eligible, dropped


def _text(obj, key):
    return isinstance(obj.get(key), str) and bool(obj[key].strip())
