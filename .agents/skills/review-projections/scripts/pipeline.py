#!/usr/bin/env python3
"""Review a change through projections: select, extract, validate, compare, render.

  pipeline.py run --root R --base REV --head REV [--spec PATH] [--run-id ID]
                  [--selection FILE] [--max-projections N] [--parallel N] [--budget-usd X]
                  [--agent CMD] [--cli PATH] [--no-adapter] [--no-open]
  pipeline.py render --root R --run-id ID [--no-open]

Artifacts go to R/.development/runs/<run-id>/ (Git-ignored). The reviewed repository,
its working tree and its refs are never modified. One projection's failure is recorded
and never blocks other projections or later stages; the report always renders.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import subprocess
import sys
import traceback
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rp_common as rc  # noqa: E402
import relevance
import discovery
import representations
import stages  # noqa: E402
import agent as agent_mod  # noqa: E402
import render  # noqa: E402
import editorial  # noqa: E402
from adapter import Adapter, AdapterError, PINNED_VERSION  # noqa: E402


def _err(exc):
    return f"{type(exc).__name__}: {exc}"[:1200]


def process_projection(run, p, packet, adapter, files_by_side, permalinks, a):
    """All per-projection stages. Returns a view or None; never raises."""
    pid = p["id"]
    d = run.projection_dir(pid)
    rc.save(d / "definition.json", p)
    try:
        if p["source"] == "builtin":
            if adapter is None:
                raise AdapterError("built-in extractors need the upstream adapter, which is unavailable")
            sides, info = stages.extract_builtin(run, adapter, p)
        else:
            sides, info = stages.extract_semantic(run, p, packet, agent_command=a.agent,
                                                  budget=a.budget_usd, timeout=a.timeout)
        rc.save(d / "extraction.raw.json", sides)
        rc.projection_status(run, pid, "extract", "ok", **info)
    except Exception as exc:  # noqa: BLE001 - isolation boundary
        rc.projection_status(run, pid, "extract", "failed", error=_err(exc), trace=traceback.format_exc()[-1500:])
        return None
    try:
        validated, report = stages.validate_evidence(sides, files_by_side, p.get("representation"), p["source"] == "semantic")
        rc.save(d / "evidence.json", report)
        rc.save(d / "extraction.validated.json", validated)
        raw_items = sum(len(sides[s]["entities"]) for s in rc.SIDES)
        kept = sum(len(validated[s]["entities"]) for s in rc.SIDES)
        if raw_items and not kept:
            raise rc.Invalid("every extracted entity lacked valid source evidence")
        dropped = sum(len(report[s]["dropped"]) for s in rc.SIDES)
        rc.projection_status(run, pid, "evidence", "degraded" if dropped else "ok",
                             dropped=dropped, evidence={s: report[s]["evidence"] for s in rc.SIDES})
    except Exception as exc:  # noqa: BLE001
        rc.projection_status(run, pid, "evidence", "failed", error=_err(exc))
        return None
    try:
        schema = sides["base"].get("schema") or sides["head"].get("schema") or p["schema"]
        comparison, notes = stages.compare(run, pid, validated, schema, adapter,
                                          scope=p.get("paths") or [], files_by_side=files_by_side)
        rc.save(d / "comparison.json", comparison)
        fallback = comparison.get("comparator", {}).get("id") == "local-fallback"
        rc.projection_status(run, pid, "compare", "degraded" if fallback else "ok",
                             comparator=comparison.get("comparator", {}).get("id"), notes=notes)
    except Exception as exc:  # noqa: BLE001
        rc.projection_status(run, pid, "compare", "failed", error=_err(exc))
        return None
    try:
        view = stages.build_view(run, p, validated, comparison, files_by_side, permalinks)
        view["upstreamHtml"] = str(d / "upstream.html") if (d / "upstream.html").exists() else None
        view["evidence"] = {s: report[s] for s in rc.SIDES}
        rc.projection_status(run, pid, "view", "ok", visual=view["visual"]["kind"])
        return view
    except Exception as exc:  # noqa: BLE001
        rc.projection_status(run, pid, "view", "failed", error=_err(exc))
        return None


def run_pipeline(a):
    started = time.monotonic()
    cfg = relevance.config(rc.read(a.prs_config) if a.prs_config else None)
    rc.require(a.max_projections >= 0, "max projections cannot be negative")
    rc.require(not (a.selection and a.deterministic_only), "--selection and --deterministic-only are mutually exclusive")
    root = Path(a.root).resolve()
    base, head = rc.resolve(root, a.base), rc.resolve(root, a.head)
    run_id = a.run_id or f"projections-{base[:7]}-{head[:7]}-{rc.now()[11:19].replace(':', '')}"
    run = rc.Run(root, run_id)
    rc.require(not run.dir.exists(), f"run {run_id} already exists; choose another --run-id")
    spec = stages.load_spec(root, a.spec, head)
    rc.save(run.path("run.json"), {
        "schemaVersion": rc.SCHEMA_VERSION, "skill": "review-projections", "runId": run_id, "createdAt": rc.now(),
        "root": str(root), "base": {"ref": a.base, "sha": base}, "head": {"ref": a.head, "sha": head},
        "spec": {k: spec[k] for k in ("path", "revision", "sha256")} if spec else None,
        "adapter": {"pinned": PINNED_VERSION}, "steps": {}})
    run.event("run started", base=base, head=head)
    for side, sha in (("base", base), ("head", head)):
        rc.materialize(root, sha, run.snapshot(side))
    files_by_side = {"base": rc.RevisionFiles(root, base), "head": rc.RevisionFiles(root, head)}
    permalinks = {s: rc.remote_permalink(root, files_by_side[s].sha) for s in rc.SIDES}

    adapter = None
    if not a.no_adapter:
        try:
            adapter = Adapter.locate(root, a.cli)
            checks = adapter.doctor()
            run.update(adapter={"pinned": PINNED_VERSION, "status": "ok", **checks})
            run.step("adapter", "ok")
        except AdapterError as exc:
            adapter = None
            run.update(adapter={"pinned": PINNED_VERSION, "status": "unavailable", "error": str(exc)})
            run.step("adapter", "failed", error=str(exc))
    else:
        run.update(adapter={"pinned": PINNED_VERSION, "status": "disabled"})
        run.step("adapter", "skipped")

    packet = stages.change_packet(root, base, head, spec)
    rc.save(run.path("change", "packet.json"), packet)
    run.step("change", "ok", files=len(packet["files"]))

    catalog, proposed = [], []
    if adapter and not a.deterministic_only:
        try:
            catalog = adapter.extractor_catalog()
            ws = Adapter.prepare_workspace(run.snapshot("head"), run.path("workspaces", "_explore"), {})
            proposed = adapter.explore(ws)
            run.step("catalog", "ok", builtins=len(catalog), proposed=[c["id"] for c in proposed])
        except AdapterError as exc:
            run.step("catalog", "failed", error=str(exc))
    rc.save(run.path("change", "builtins.json"), {"catalog": catalog, "proposed": proposed})

    selection = None
    prs = relevance.assess(None, files_by_side, cfg, "Selection assessment unavailable.")
    try:
        if a.selection:
            raw = rc.read(a.selection)
            origin = {"kind": "file", "path": str(Path(a.selection).resolve())}
        elif a.deterministic_only:
            raw = {"changeSummary": "Git changes at the reviewed revisions.", "assessments": [], "projections": []}
            origin = {"kind": "deterministic-only"}
        else:
            prompt = stages.selection_prompt(run, packet, catalog, proposed, a.max_projections, cfg, a.legacy_agent_selection)
            schema = stages.LEGACY_SELECTION_SCHEMA if a.legacy_agent_selection else stages.SELECTION_SCHEMA
            raw, usage = agent_mod.run(run.path("selection", "worker"), prompt, schema,
                                       cwd=run.path("snapshots"),
                                       add_dirs=[run.snapshot("base"), run.snapshot("head")],
                                       command=a.agent, max_budget_usd=a.budget_usd, timeout=a.timeout)
            origin = {"kind": "fresh-agent", "worker": "selection/worker", "usage": usage}
        rc.save(run.path("selection", "raw.json"), raw)
        rc.require(isinstance(raw, dict) and isinstance(raw.get("projections"), list), "invalid selection")
        stage2 = "assessments" in raw or any(isinstance(p, dict) and "dimension" in p for p in raw["projections"])
        rc.require(stage2 or a.selection or a.legacy_agent_selection, "fresh selection lacks Stage 2 assessments")
        unavailable = ("Only deterministic views were requested." if a.deterministic_only else
                       "No assessment was returned." if stage2 else
                       "Legacy selection supplied without Stage 2 assessments.")
        prs = relevance.assess(raw.get("assessments"), files_by_side, cfg, unavailable,
                                   changes=discovery.changed_locations(packet))
        if stage2 and origin["kind"] == "fresh-agent":
            import repair_prs
            raw = repair_prs.run(run, raw, prs, files_by_side, a)
            prs = relevance.assess(raw.get("assessments"), files_by_side, cfg, unavailable,
                                   changes=discovery.changed_locations(packet))
            rc.save(run.path("selection", "assessed.json"), raw)
        ranked, gated = representations.rank(raw["projections"], prs) if stage2 else (raw["projections"], [])
        selection = stages.validate_selection(
            {**raw, "projections": ranked}, changed_paths=[f["path"] for f in packet["files"]] +
            [f["previousPath"] for f in packet["files"] if f.get("previousPath")],
            base_files=files_by_side["base"].files(), head_files=files_by_side["head"].files(),
            catalog=catalog, max_projections=a.max_projections, allow_empty=stage2 or a.max_projections == 0)
        selection["droppedByValidation"] = gated + selection["droppedByValidation"]
        selection["origin"] = origin
        rc.save(run.path("selection", "selection.json"), selection)
        run.step("selection", "ok", projections=[p["id"] for p in selection["projections"]],
                 dropped=len(selection["droppedByValidation"]))
    except Exception as exc:  # noqa: BLE001 - the report still renders
        run.step("selection", "failed", error=_err(exc))

    views = []
    if selection:
        with cf.ThreadPoolExecutor(max_workers=max(1, a.parallel)) as pool:
            futures = [pool.submit(process_projection, run, p, packet, adapter, files_by_side, permalinks, a)
                       for p in selection["projections"]]
            results = [f.result() for f in futures]
        views = stages.mark_redundant([v for v in results if v])
        for v in views:
            rc.save(run.projection_dir(v["id"]) / "view.json", v)
        run.step("projections", "ok", rendered=len(views), failed=len(selection["projections"]) - len(views))
    selected = (selection or {}).get("projections", [])
    dropped = (selection or {}).get("droppedByValidation", [])
    view_by_id = {v["id"]: v for v in views}
    for row in prs["dimensions"]:
        dim = row["dimension"]
        matches = [p for p in selected if p.get("dimension") == dim]
        row["selectedProjections"] = [p["id"] for p in matches]
        row["outcomes"] = {}
        for p in matches:
            v = view_by_id.get(p["id"])
            if v:
                outcome = v["visual"].get("reason", "rendered")
                detail = v["visual"].get("note")
            else:
                outcome = "failed"
                status = rc.read(run.projection_dir(p["id"]) / "status.json")
                detail = f"Projection failed at {status['failedStage']}."
            row["outcomes"][p["id"]] = {"status": outcome, "reason": detail}
        if matches:
            row["decision"] = "selected"
            row["decisionReason"] = ("Critical override." if row["override"] else
                                     "Optional, with distinct value." if row["tier"] == "optional" else
                                     f"{row['tier'].capitalize()} score and eligible review question.")
            row["distinctValues"] = [p["distinctValue"] for p in matches if p.get("distinctValue")]
        else:
            problems = [problem for d in dropped if d.get("dimension") == dim for problem in d["problems"]]
            if selection:
                problems += [r["reason"] for r in selection["rejected"]
                             if r.get("dimension") == dim and r.get("reason")]
            if problems:
                row["decisionReason"] = " ".join(dict.fromkeys(problems))
    rc.save(run.path("selection", "relevance.json"), prs)
    return finish(run, a, started)


def finish(run, a, started=None):
    try:
        if getattr(a, "deterministic_only", False) or getattr(a, "offline", False):
            if not run.manifest["steps"].get("editorial"):
                run.step("editorial", "skipped", reason="offline rendering")
        else:
            editorial.prepare(run, command=getattr(a, "agent", None), budget=getattr(a, "budget_usd", None),
                              timeout=getattr(a, "timeout", 900), refresh=getattr(a, "refresh_editorial", False))
        if getattr(a, "showcase", None):
            import showcase
            showcase.install(run, Path(a.showcase))
        html = render.render(run)
        validation = render.validate_report(run, html)
        run.step("report", "ok" if validation["status"] == "passed" else "failed", path=str(html),
                 validation=validation["status"])
    except Exception as exc:  # noqa: BLE001
        run.step("report", "failed", error=_err(exc))
        print(json.dumps({"runId": run.id, "status": "failed", "error": _err(exc)}, indent=2))
        return 1
    editorial_state = run.manifest["steps"].get("editorial", {}).get("status")
    # Retain a diagnostic report, but do not automatically publish unapproved model prose.
    if not a.no_open and validation["status"] == "passed" and editorial_state != "degraded":
        opener = {"darwin": ["open"], "linux": ["xdg-open"]}.get(sys.platform)
        if opener:
            subprocess.run([*opener, str(html)], check=False)
    summary = summarize(run, html, validation)
    if started is not None:
        summary["elapsedSeconds"] = round(time.monotonic() - started, 2)
        rc.save(run.path("calibration.json"), {
            "elapsedSeconds": summary["elapsedSeconds"], "modelCostUsd": summary["modelCostUsd"],
            "selection": "selection/relevance.json",
            "workers": [{**rc.read(p), "artifact": str(p.relative_to(run.dir))}
                        for p in sorted(run.dir.rglob("usage.json"))],
            "feedback": {"status": "not-collected"},
        })
    rc.save(run.path("summary.json"), summary)
    print(json.dumps(summary, indent=2))
    return 0 if validation["status"] == "passed" else 1


def summarize(run, html, validation):
    m = run.manifest
    projections = []
    for d in sorted(run.path("projections").glob("*/status.json")) if run.path("projections").exists() else []:
        s = rc.read(d)
        vpath = d.parent / "view.json"
        v = rc.read(vpath) if vpath.exists() else None
        projections.append({"id": s["id"], "status": s["status"], "failedStage": s["failedStage"],
                            "visual": v["visual"]["kind"] if v else None, "counts": v["counts"] if v else None})
    cost = 0.0
    for u in run.dir.rglob("usage.json"):
        cost += rc.read(u).get("costUsd") or 0
    return {"runId": run.id, "base": m["base"], "head": m["head"], "steps": {k: v["status"] for k, v in m["steps"].items()},
            "projections": projections, "report": str(html), "reportValidation": validation["status"],
            "modelCostUsd": round(cost, 4)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run")
    r.add_argument("--root", default=".")
    r.add_argument("--base", required=True)
    r.add_argument("--head", required=True)
    r.add_argument("--spec")
    r.add_argument("--run-id")
    r.add_argument("--selection", help="use this selection JSON instead of a selection session (still validated)")
    r.add_argument("--legacy-agent-selection", action="store_true",
                   help="allow an explicitly configured legacy agent to use the unscored selection contract")
    r.add_argument("--prs-config", help="JSON PRS weights and thresholds")
    r.add_argument("--deterministic-only", action="store_true", help="skip model sessions and render git views")
    r.add_argument("--max-projections", type=int, default=stages.MAX_PROJECTIONS)
    r.add_argument("--parallel", type=int, default=3)
    r.add_argument("--budget-usd", type=float, default=None, help="per model session")
    r.add_argument("--timeout", type=int, default=900, help="seconds per model session")
    r.add_argument("--agent", help="agent executable (default: $REVIEW_PROJECTIONS_AGENT or claude)")
    r.add_argument("--cli", help="explicit projections binary (must be the pinned version)")
    r.add_argument("--no-adapter", action="store_true", help="run without upstream (local comparator fallback)")
    r.add_argument("--no-open", action="store_true")
    g = sub.add_parser("render")
    g.add_argument("--root", default=".")
    g.add_argument("--run-id", required=True)
    g.add_argument("--no-open", action="store_true")
    g.add_argument("--offline", action="store_true", help="use saved editorial prose if available")
    for parser in (r, g):
        parser.add_argument("--showcase", help="opt-in experimental representation specification JSON")
        parser.add_argument("--refresh-editorial", action="store_true")
    g.add_argument("--agent")
    g.add_argument("--budget-usd", type=float)
    g.add_argument("--timeout", type=int, default=900)
    a = ap.parse_args(argv)
    try:
        if a.command == "run":
            return run_pipeline(a)
        return finish(rc.Run(Path(a.root).resolve(), a.run_id), a)
    except rc.Invalid as exc:
        print(json.dumps({"status": "invalid", "error": str(exc)}, indent=2))
        return 2


if __name__ == "__main__":
    sys.exit(main())
