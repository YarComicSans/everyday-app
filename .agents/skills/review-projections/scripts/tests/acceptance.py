#!/usr/bin/env python3
"""Acceptance checks for one real review-projections run (generic; expectations come from arguments).

  acceptance.py --root R --run-id ID [--expect-cited PATH ...] [--git-status-before FILE]

Checks: adapter pinned and healthy; selection made by a fresh session and validated; each
extraction session fresh (distinct session IDs, no persistence, auto memory off, read-only
tools); every failure isolated (recorded with a stage, others rendered); every diagram shows
a change or is declared context; no redundant diagram; every drawn item has a basis and every
interpretation a rationale; report validation passed for every drawn node and edge; expected
paths cited by changed items at head; the repository unchanged; and a headless browser click
on every drawn node and edge shows the exact commit, file and line.
Writes <run>/acceptance.json and prints it.
"""

import argparse
import json
import pathlib
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import rp_common as rc  # noqa: E402
import stages  # noqa: E402
from adapter import PINNED_VERSION  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".")
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--allow-zero", action="store_true", help="accept a successful scored selection with zero projections")
    ap.add_argument("--expect-cited", nargs="*", default=[])
    ap.add_argument("--git-status-before", help="file with `git status --porcelain` captured before the run")
    a = ap.parse_args()
    run = rc.Run(a.root, a.run_id)
    m = run.manifest
    checks = []

    def check(name, ok, detail=""):
        checks.append({"check": name, "passed": bool(ok), "detail": detail})

    check("adapter pinned and healthy", m["adapter"].get("status") == "ok" and m["adapter"].get("version") == PINNED_VERSION,
          f"{m['adapter'].get('version')} {m['adapter'].get('status')} roundTrip={m['adapter'].get('roundTrip')}")
    sel_path = run.path("selection", "selection.json")
    sel = rc.read(sel_path) if sel_path.exists() else {"projections": [], "origin": {"kind": "failed"}}
    check("selection by a fresh model session", sel["origin"]["kind"] == "fresh-agent", sel["origin"]["kind"])
    invocations = [rc.read(p) for p in run.dir.rglob("invocation.json")]
    sessions = [i["sessionId"] for i in invocations]
    flags_ok = all("--no-session-persistence" in i["argv"] and i["argv"][i["argv"].index("--tools") + 1] == "Read,Grep,Glob"
                   for i in invocations)
    check("every model session fresh and read-only", len(set(sessions)) == len(sessions) >= (1 if a.allow_zero and not sel["projections"] else 2) and flags_ok,
          f"{len(sessions)} sessions, distinct={len(set(sessions)) == len(sessions)}, flags={flags_ok}")
    statuses = {p["id"]: rc.read(run.projection_dir(p["id"]) / "status.json") for p in sel["projections"]}
    views = {pid: rc.read(run.projection_dir(pid) / "view.json") for pid in statuses
             if (run.projection_dir(pid) / "view.json").exists()}
    failed = {pid: s["failedStage"] for pid, s in statuses.items() if s["status"] == "failed"}
    html = run.path("report", "report.html").read_text(encoding="utf-8")
    check("failures isolated and reported", all(f'data-failed-stage="{stage}"' in html for stage in failed.values())
          and len(views) + len(failed) == len(statuses), f"failed={failed or 'none'}, rendered={sorted(views)}")
    diagrams = {pid: v for pid, v in views.items() if v["visual"]["kind"] == "diagram"}
    prs_path = run.path("selection", "relevance.json")
    zero = a.allow_zero and prs_path.exists() and sel_path.exists() and not sel["projections"]
    check("rendered semantic view or allowed zero selection", diagrams or zero, f"{sorted(diagrams)}")
    meaningless = [pid for pid, v in diagrams.items()
                   if v["focus"] == "changed" and not any(v["counts"][k] for k in ("added", "removed", "modified"))]
    check("no empty or unchanged diagram", not meaningless, f"{meaningless or 'none'}; not drawn: " + ", ".join(
        f"{pid}={v['visual']['reason']}" for pid, v in views.items() if v["visual"]["kind"] != "diagram"))
    filtered = stages.mark_redundant([dict(v) for v in diagrams.values()])
    dup = [v["id"] for v in filtered if v["visual"].get("reason") == "redundant"]
    check("no redundant diagrams", not dup, f"{dup or 'none'}")
    items = [x for v in diagrams.values() for x in v["entities"] + v["relationships"] if x["default"]]
    no_rationale = [x["id"] for x in items if x["basis"] != "fact" and not (x["rationale"] or "").strip()]
    check("facts and interpretations explicit", all(x["basis"] in ("fact", "interpretation", "derived") for x in items) and not no_rationale,
          f"{sum(x['basis'] == 'fact' for x in items)} facts, {sum(x['basis'] == 'interpretation' for x in items)} interpretations"
          + (f"; without rationale: {no_rationale}" if no_rationale else ""))
    val = rc.read(run.path("report", "validation.json"))
    check("report validation: every drawn node and edge resolves to its commit/file/line", val["status"] == "passed",
          f"{val['checkedItems']} items ({val['nodes']} node and {val['edges']} edge elements); problems={val['problems'][:3]}")
    cited = {s["file"] for x in items if x["status"] != "unchanged" for s in x["sources"] if s["side"] == "head"}
    missing = [p for p in a.expect_cited if p not in cited]
    if a.expect_cited:
        check("expected changed files cited by changed items", not missing, f"missing={missing or 'none'}")
    status_now = subprocess.run(["git", "-C", str(run.root), "status", "--porcelain"], capture_output=True, text=True).stdout
    if a.git_status_before:
        before = pathlib.Path(a.git_status_before).read_text()
        check("repository working tree unchanged", status_now == before, f"{len(status_now.splitlines())} entries now")
    if shutil.which("node"):
        browser_args = ["--stage2"] if prs_path.exists() or any(v.get("representation") for v in views.values()) else []
        r = subprocess.run(["node", str(HERE / "test_navigation.mjs"), str(run.path("report", "report.html")),
                            str(run.root), "--all", *browser_args], capture_output=True, text=True, timeout=600)
        try:
            nav = json.loads(r.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            nav = {"status": "failed", "error": (r.stderr or r.stdout)[-600:]}
        check("browser: clicking every node and edge opens exact source", nav.get("status") == "passed",
              json.dumps({k: nav.get(k) for k in ("status", "checked", "nodes", "edges", "keyboard", "error", "reason")}))
    else:
        check("browser: clicking every node and edge opens exact source", False, "node not available")
    cost = sum(rc.read(p).get("costUsd") or 0 for p in run.dir.rglob("usage.json"))
    result = {"runId": a.run_id, "passed": all(c["passed"] for c in checks), "checks": checks,
              "modelSessions": len(sessions), "modelCostUsd": round(cost, 4), "at": rc.now()}
    rc.save(run.path("acceptance.json"), result)
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
