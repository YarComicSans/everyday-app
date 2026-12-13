"""One bounded, evidence-only repair of an incomplete fresh PRS assessment."""
from copy import deepcopy

import agent
import relevance
import rp_common as rc


SCHEMA = {"type": "object", "required": ["repairs"], "properties": {
    "repairs": {"type": "array", "items": {
        "type": "object", "required": ["dimension", "criterion", "evidence"],
        "properties": {"dimension": {"enum": list(relevance.DIMENSIONS)},
                       "criterion": {"enum": list(relevance.DEFAULTS["weights"])},
                       "evidence": {"type": "array", "items": relevance._CITATION}}}}}}


def pending(raw, report):
    """Request only missing citations for an existing scored judgment and proposed view."""
    candidates = {p.get("dimension") for p in raw.get("projections", []) if isinstance(p, dict)}
    assessments = raw.get("assessments", [])
    jobs = []
    for row in report["dimensions"]:
        dim = row["dimension"]
        if dim not in candidates or row["applicability"] != "applicable" or row["score"] is not None:
            continue
        originals = [x for x in assessments if isinstance(x, dict) and x.get("dimension") == dim]
        if len(originals) != 1:
            continue
        for k, score in row["criteria"].items():
            original = originals[0].get("criteria", {}).get(k, {})
            if score["value"] is None and type(original.get("value")) is int and 0 <= original["value"] <= 4 and relevance.reason(original):
                jobs.append({"dimension": dim, "criterion": k, "judgment": original})
    return jobs


def apply(raw, jobs, response, files):
    out = deepcopy(raw)
    allowed = {(j["dimension"], j["criterion"]) for j in jobs}
    repaired = []
    records = response.get("repairs", [])
    if not isinstance(records, list):
        return out, repaired
    for key in sorted(allowed):
        matches = [r for r in records if isinstance(r, dict) and (r.get("dimension"), r.get("criterion")) == key]
        if len(matches) != 1:
            continue
        refs = matches[0].get("evidence")
        if not isinstance(refs, list) or not refs or not all(relevance.exact_citation(e, files) for e in refs):
            continue
        dim, criterion = key
        original = next(a for a in out["assessments"] if a["dimension"] == dim)
        original["criteria"][criterion]["evidence"] = refs
        repaired.append({"dimension": dim, "criterion": criterion, "evidence": refs})
    return out, repaired


def run(run, raw, report, files, args):
    jobs = pending(raw, report)
    if not jobs:
        return raw
    folder = run.path("selection", "repair")
    rc.save(run.path("selection", "repair-request.json"), jobs)
    prompt = (
        "Repair source citations only for the following existing judgments. Do not change the "
        "judgment, score, criterion or dimension. Use exact line numbers and verbatim code from "
        "the read-only snapshots below, including enough unique context to disambiguate repeated "
        "quotes. Return no citation if the claim is unsupported. No other changes.\n"
        + rc.compact({side: {"revision": files[side].sha, "path": str(run.snapshot(side))}
                      for side in rc.SIDES}) + "\nJUDGMENTS:\n" + rc.compact(jobs))
    try:
        result, _ = agent.run(folder, prompt, SCHEMA, cwd=run.path("snapshots"),
                              add_dirs=[run.snapshot(s) for s in rc.SIDES], command=args.agent,
                              max_budget_usd=args.budget_usd, timeout=min(args.timeout, 120))
        repaired, applied = apply(raw, jobs, result, files)
        rc.save(run.path("selection", "repair-applied.json"), applied)
        run.step("relevanceRepair", "ok" if applied else "degraded", requested=len(jobs), applied=len(applied))
        return repaired
    except Exception as exc:
        run.step("relevanceRepair", "degraded", error=str(exc)[:500], requested=len(jobs), applied=0)
        return raw
