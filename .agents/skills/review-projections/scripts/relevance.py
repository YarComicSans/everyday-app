"""Review Projection Score contracts and deterministic selection gates."""
from __future__ import annotations

import rp_common as rc

DIMENSIONS = (
    "business-logic", "architecture", "dependencies", "databases", "api", "infrastructure",
    "pipelines", "texts-labels", "security-policy", "agentic-flows",
)
DEFAULTS = {
    "weights": {"directImpact": 30, "reviewValue": 25, "risk": 20, "complexity": 15, "indirectImpact": 10},
    "thresholds": {"essential": 80, "relevant": 60, "optional": 40},
}
CRITICAL = ("security-sensitive", "destructive-migration", "breaking-api")
CRITICAL_DIMENSION = dict(zip(CRITICAL, ("security-policy", "databases", "api")))
MAX_CITATION_SPAN = 16
MAX_CITATION_OFFSET = 5


def config(raw=None):
    raw = DEFAULTS if raw is None else raw
    rc.require(isinstance(raw, dict) and raw.keys() == DEFAULTS.keys(), "PRS config needs weights and thresholds")
    for k, defaults in DEFAULTS.items():
        values = raw[k]
        rc.require(isinstance(values, dict) and values.keys() == defaults.keys() and
                   all(type(v) is int and 0 <= v <= 100 for v in values.values()), f"invalid PRS {k}")
    rc.require(sum(raw["weights"].values()) == 100, "PRS weights must sum to 100")
    t = raw["thresholds"]
    rc.require(100 >= t["essential"] > t["relevant"] > t["optional"] > 0, "invalid PRS threshold order")
    return raw


def tier(score, thresholds):
    return next((k for k in DEFAULTS["thresholds"] if score >= thresholds[k]), "below-threshold")


_STR = {"type": "string"}
_CITATION = {"type": "object", "required": ["side", "revision", "file", "line", "quote"], "properties": {
    "side": {"enum": list(rc.SIDES)}, "revision": _STR, "file": _STR, "line": {"type": "integer", "minimum": 1},
    "endLine": {"type": "integer", "minimum": 1}, "quote": _STR,
}}
_JUDGMENT = {"type": "object", "required": ["reason", "evidence"], "properties": {
    "reason": _STR, "evidence": {"type": "array", "items": _CITATION},
}}
_CRITERION = {"type": "object", "required": ["value", *_JUDGMENT["required"]], "properties": {
    **_JUDGMENT["properties"], "value": {"type": "integer", "minimum": 0, "maximum": 4},
}}
ASSESSMENTS_SCHEMA = {"type": "array", "minItems": 10, "maxItems": 10, "items": {
    "type": "object", "required": ["dimension", "applicability", "reason", "evidence"], "properties": {
        **_JUDGMENT["properties"], "dimension": {"enum": list(DIMENSIONS)},
        "applicability": {"enum": ["applicable", "not-applicable", "unknown"]},
        "criteria": {"type": "object", "required": list(DEFAULTS["weights"]),
                     "properties": dict.fromkeys(DEFAULTS["weights"], _CRITERION)},
        "override": {"type": ["object", "null"], "required": ["kind", *_JUDGMENT["required"]],
                     "properties": {**_JUDGMENT["properties"], "kind": {"enum": list(CRITICAL)}}},
    },
}}


def reason(obj):
    value = obj.get("reason")
    return value.strip() if isinstance(value, str) else ""


def exact_citation(ev, files_by_side, *, allow_relocation=False):
    """Check a verbatim quote at its claimed span, optionally repairing a scoring citation."""
    if not isinstance(ev, dict) or not isinstance(ev.get("side"), str):
        return None
    side = ev["side"]
    files = files_by_side.get(side)
    path, line, quote = ev.get("file"), ev.get("line"), ev.get("quote")
    end = ev.get("endLine", line)
    if not files or files.sha != ev.get("revision") or not isinstance(path, str) or not (
            type(line) is type(end) is int and 1 <= line <= end < line + MAX_CITATION_SPAN) or not isinstance(quote, str) or not quote.strip():
        return None
    lines = files.lines(path)
    if not lines or end > len(lines):
        return None
    citation = {"side": side, "revision": files.sha, "file": path, "line": line,
                "endLine": end if end != line else None, "quote": quote, "status": "verified"}
    if quote.split("\n", 1)[0] in lines[line - 1] and quote in "\n".join(lines[line - 1:end]):
        return citation
    if not allow_relocation:
        return None

    source = "\n".join(lines)
    start = source.find(quote)
    if start == -1 or source.find(quote, start + 1) != -1:
        return None
    actual_line = source.count("\n", 0, start) + 1
    actual_end = actual_line + quote.count("\n")
    if actual_end - actual_line >= MAX_CITATION_SPAN or max(
            abs(actual_line - line), abs(actual_end - end)) > MAX_CITATION_OFFSET:
        return None
    return {**citation, "line": actual_line, "endLine": actual_end if actual_end != actual_line else None,
            "status": "relocated", "originalLine": line, "originalEndLine": ev.get("endLine"),
            "correctionReason": "The verbatim quote occurs once in the cited file at this revision "
                                "and its span is within five lines of the reported span."}


def evidence(obj, files_by_side):
    citations = obj.get("evidence")
    if not isinstance(citations, list):
        return [], 0
    good = []
    for ev in citations:
        checked = exact_citation(ev, files_by_side, allow_relocation=True)
        if checked is not None:
            good.append(checked)
    return good, len(citations) - len(good)


def assess(raw, files_by_side, cfg, unavailable="No assessment was returned.", changes=None):
    """Preserve all dimensions and incomplete criteria without assigning missing values."""
    def touches_change(citations):
        if changes is None:
            return bool(citations)
        for ev in citations:
            key = (ev["side"], ev["file"])
            if key in changes and (changes[key] is None or any(
                    i in changes[key] for i in range(ev["line"], (ev["endLine"] or ev["line"]) + 1))):
                return True
        return False

    rows = []
    for dim in DIMENSIONS:
        matches = [x for x in (raw if isinstance(raw, list) else []) if isinstance(x, dict) and x.get("dimension") == dim]
        row = {"dimension": dim, "applicability": "unknown", "reason": unavailable, "evidence": [],
               "criteria": {}, "score": None, "tier": None, "override": None, "decision": "excluded",
               "decisionReason": "Applicability is unknown.", "limitations": []}
        rows.append(row)
        if len(matches) != 1:
            if matches:
                row["limitations"].append("Duplicate dimension assessments.")
            continue
        item = matches[0]
        citations, invalid = evidence(item, files_by_side)
        row["reason"] = reason(item) or unavailable
        row["evidence"] = citations
        if invalid:
            row["limitations"].append(f"{invalid} applicability citation(s) failed validation.")
        state = item.get("applicability")
        if state not in ("applicable", "not-applicable") or not citations or not reason(item):
            if state in ("applicable", "not-applicable"):
                row["limitations"].append("Applicability needs a reason and a validated citation.")
            continue
        if state == "applicable" and not touches_change(citations):
            row["limitations"].append("Applicability lacks a citation tied to a changed location.")
            continue
        row["applicability"] = state
        row["decisionReason"] = "Dimension is not applicable." if state == "not-applicable" else "No eligible projection was supplied."
        if state == "not-applicable":
            continue
        requested = item.get("criteria")
        for k, weight in cfg["weights"].items():
            requested_value = requested.get(k) if isinstance(requested, dict) else None
            judge = requested_value if isinstance(requested_value, dict) else {}
            refs, rejected = evidence(judge, files_by_side)
            value = judge.get("value")
            valid = bool(refs and reason(judge) and type(value) is int and 0 <= value <= 4)
            row["criteria"][k] = {"value": value if valid else None, "weight": weight,
                                  "points": weight * value / 4 if valid else None,
                                  "reason": reason(judge), "evidence": refs, "invalidEvidence": rejected}
        if all(c["points"] is not None for c in row["criteria"].values()):
            row["score"] = sum(c["points"] for c in row["criteria"].values())
            row["tier"] = tier(row["score"], cfg["thresholds"])
        else:
            row["limitations"].append("Score unavailable because one or more criteria lack validated support.")
            row["decisionReason"] = "Insufficient evidence to calculate PRS."
        if row["tier"] == "below-threshold":
            row["decisionReason"] = "Score is below the optional threshold."
        override = item.get("override")
        if isinstance(override, dict):
            kind = override.get("kind")
            refs, rejected = evidence(override, files_by_side)
            if isinstance(kind, str) and CRITICAL_DIMENSION.get(kind) == dim and reason(override) and touches_change(refs):
                row["override"] = {"kind": kind, "reason": reason(override), "evidence": refs,
                                   "invalidEvidence": rejected}
                row["decisionReason"] = "Critical override eligible. No eligible projection was supplied."
            else:
                row["limitations"].append("Critical override lacked a supported kind, reason or validated change citation.")
    return {"config": cfg, "dimensions": rows}


SELECTION_GUIDANCE = """
Stage 2 output requires assessments for all ten conditional dimensions: {dimensions}.
For each dimension assess applicable, not-applicable, or unknown, with an explicit reason and exact
revision SHA, side, repository path, line and verbatim quote for every citation. Applicable judgments
and critical overrides must include a citation overlapping a changed line, or the affected file
for a file-level change such as a pure rename. Filename signals only
guide where to look. Lack of a match is unknown if source cannot establish applicability. For each
applicable dimension assess these five criteria independently on an integer scale 0–4 (none, low,
moderate, high, very high). Cite evidence for EACH judgment, even 0. Omit criteria without support.
- directImpact: changed behavior/structure within the dimension
- reviewValue: how much the view improves review of consequential changes
- risk: observable severity and scope of a plausible regression
- complexity: distinct states, contracts, or interconnections a reviewer must track
- indirectImpact: observable effects on adjacent systems or users
Code computes PRS from criteria and weights {weights}, with thresholds {thresholds}.
Do not supply numeric scores or tiers. Use override only for a source-backed security-sensitive
change (security-policy), destructive migration (databases), or breaking API (api). Explain why.
Propose zero or more projection candidates with dimension, reviewQuestion, semanticModel (a
concise description of entities and their meaning), representation, representationReason,
and comparisonMode ("before-after-diff" or "diff"). Provide distinctValue for each candidate
that offers enough independent value to include even at the optional tier. Do not invent
candidates to fill the budget. Code filters, ranks, and caps candidates. Code statistics and
the changed-files map are provided automatically.
Representation contracts:
{representations}
"""
