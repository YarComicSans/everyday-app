"""Stage 4 evidence review: build an evidence index from named verification runs,
then validate reviewer claims and compute requirement roll-ups deterministically.

The script never judges whether evidence supports a claim; the reviewer does.
Python standard library only. Exit codes: 0 success, 2 invalid, 3 stale input.
"""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import sys
import tempfile
import os

ROOT = Path(__file__).resolve().parents[4]
RUNS = ".development/runs"
SCHEMA_VERSION = 1
CLAIM_STATUSES = ("passed", "failed", "blocked", "inconclusive", "not_verified")
ROLLUP_STATUSES = ("passed", "failed", "blocked", "inconclusive", "partial", "not_verified")
REASONS = ("out_of_scope", "unsupported_capability", "physical_device", "declared_limitation")
PLATFORMS = ("android", "ios")
DEFAULT_SECTIONS = ("Solution", "User flow", "Rules", "Verification")
RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
CLAIM_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")
OBSERVATION_CHARS = 6000  # matches the runner's own observation cap
LIMITS = {"claims": 300, "text": 300, "sourceRef": 200, "note": 500, "reason": 300, "followUp": 500}


class Invalid(ValueError):
    pass


class Stale(ValueError):
    pass


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_sha(path):
    return digest(Path(path).read_bytes())


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    with tempfile.NamedTemporaryFile("wb", dir=path.parent, delete=False, prefix=f".{path.name}.") as f:
        f.write(raw)
        temp = Path(f.name)
    os.replace(temp, path)
    return digest(raw)


def project_path(root, value, what):
    if not isinstance(value, str) or not value or Path(value).is_absolute() or ".." in PurePosixPath(value).parts:
        raise Invalid(f"{what} must be a project-relative path")
    path = (root / value).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise Invalid(f"{what} missing or outside the project: {value}")
    return path


# ---------------------------------------------------------------- requirements

HEADING = re.compile(r"(#{1,6})\s+(.*?)\s*#*\s*$")
ITEM = re.compile(r"(\d+)\.\s+(.*)|[-*+]\s+(.*)")


def requirements(text, sections=DEFAULT_SECTIONS):
    """Spec items to cover: numbered or bulleted top-level items per section, else the section."""
    wanted = {s.lower(): s for s in sections}
    found, current, level, items, body = [], None, 0, [], []

    def close():
        if current is None:
            return
        name = wanted[current]
        if items:
            for n, excerpt in items:
                found.append({"id": f"{name} {n}", "section": name, "excerpt": excerpt[:240]})
        else:
            excerpt = " ".join(" ".join(body).split())[:240]
            if excerpt:
                found.append({"id": name, "section": name, "excerpt": excerpt})

    for line in text.splitlines():
        heading = HEADING.match(line)
        if heading:
            if current is not None and len(heading.group(1)) <= level:
                close()
                current, items, body = None, [], []
            if current is None and heading.group(2).strip().lower() in wanted:
                current, level, items, body = heading.group(2).strip().lower(), len(heading.group(1)), [], []
            continue
        if current is None:
            continue
        item = ITEM.match(line)  # top level only: no leading indentation
        if item:
            number = item.group(1) or str(len(items) + 1)
            items.append((number, (item.group(2) or item.group(3)).strip()))
        elif line.strip():
            body.append(line.strip())
    close()
    ids = [r["id"] for r in found]
    if len(set(ids)) != len(ids):
        raise Invalid("spec has duplicate requirement items; number them uniquely")
    return found


# ---------------------------------------------------------------- index

def platform_build(simulator_result, platform):
    entry = simulator_result.get("platforms", {}).get(platform, {})
    artifact = entry.get("artifact") or {}
    # iOS app bundles record a manifest digest; Android APKs record the file digest.
    artifact_sha = artifact.get("manifestSha256") or artifact.get("sha256")
    if not artifact.get("buildRunId") or not artifact_sha:
        raise Invalid(f"simulator result lacks build identity for {platform}")
    return {"buildRunId": artifact["buildRunId"], "artifactSha256": artifact_sha,
            "revision": (artifact.get("provenance") or {}).get("revision")}


def index_run(root, alias, run_id, platforms_wanted):
    if not RUN_ID.fullmatch(run_id):
        raise Invalid(f"invalid run id {run_id!r}")
    folder = root / RUNS / run_id
    result_path = folder / "verification-result.json"
    if not result_path.is_file():
        raise Invalid(f"{run_id}: not a verify-feature run (no verification-result.json)")
    result = json.loads(result_path.read_text(encoding="utf-8"))
    sim_path = Path(result.get("simulatorResult", ""))
    if not sim_path.is_file():
        raise Invalid(f"{run_id}: its Stage 2 simulator result is missing: {sim_path}")
    simulator = json.loads(sim_path.read_text(encoding="utf-8"))
    events_path = folder / "events.jsonl"
    events = events_path.read_bytes().splitlines() if events_path.is_file() else []
    run = {"alias": alias, "runId": run_id, "resultSha256": file_sha(result_path),
           "eventsSha256": digest(events_path.read_bytes()) if events_path.is_file() else None,
           "status": result.get("status"), "scenario": result.get("scenario"),
           "plan": {k: result.get("plan", {}).get(k) for k in ("purpose", "spec", "limitations")} if result.get("plan") else None,
           "platforms": {}}
    items = []
    for platform, outcome in result.get("platforms", {}).items():
        if platform_wanted(platform, platforms_wanted) is False:
            continue
        build = platform_build(simulator, platform)
        run["platforms"][platform] = {"status": outcome.get("status"), "build": build,
                                      "holdSeconds": outcome.get("holdSeconds"), "marks": outcome.get("marks")}
        objectives = {o["id"]: o for o in outcome.get("objectives", [])}
        for ident, obj in objectives.items():
            base = f"{alias}:{platform}:{ident}"
            assertion = obj.get("assertion") or {}
            items.append({"id": base, "kind": "objective", "run": run_id, "platform": platform, "objective": ident,
                          "objectiveStatus": obj.get("status"), "attempts": obj.get("attempts"),
                          "expectedBehavior": obj.get("expectedBehavior"), "expected": obj.get("expected"),
                          "assertionMethod": assertion.get("method"), "note": assertion.get("note"),
                          "observed": assertion.get("observed"), "reason": obj.get("reason"),
                          "timing": obj.get("timing")})
            if isinstance(assertion.get("evidence"), str):
                items.append({"id": base + ":assertion", "kind": "assertion-screenshot", "run": run_id,
                              "platform": platform, "objective": ident, "objectiveStatus": obj.get("status"),
                              "path": f"{RUNS}/{run_id}/{assertion['evidence']}", "sha256": assertion.get("sha256"),
                              "note": assertion.get("note")})
        for number, line in enumerate(events, 1):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("platform") != platform or event.get("objective") not in objectives:
                continue
            obj_status = objectives[event["objective"]].get("status")
            base = f"{alias}:{platform}:{event['objective']}"
            if event.get("status") == "evidence" and event.get("path"):
                items.append({"id": f"{base}:screenshot:{event.get('id')}", "kind": "screenshot", "run": run_id,
                              "platform": platform, "objective": event["objective"], "objectiveStatus": obj_status,
                              "path": f"{RUNS}/{run_id}/{event['path']}", "sha256": event.get("sha256"),
                              "attempt": event.get("attempt"), "sinceMarks": event.get("sinceMarks")})
            elif event.get("status") in ("observation", "hold", "mark"):
                items.append({"id": f"{base}:event:{number}", "kind": event["status"], "run": run_id,
                              "platform": platform, "objective": event["objective"], "objectiveStatus": obj_status,
                              "eventLine": number, "lineSha256": digest(line), "attempt": event.get("attempt"),
                              "command": event.get("command"), "exitCode": event.get("exitCode"),
                              "sinceMarks": event.get("sinceMarks"),
                              "text": (event.get("observation") or event.get("message") or "")[:OBSERVATION_CHARS]})
    for item in items:
        if item.get("path"):
            path = root / item["path"]
            if not path.is_file() or (item.get("sha256") and file_sha(path) != item["sha256"]):
                raise Invalid(f"{item['id']}: evidence file missing or changed since the run: {item['path']}")
    return run, items


def platform_wanted(platform, wanted):
    return None if not wanted else platform in wanted


def init(root, spec, run_ids, review_id, context=None, sections=DEFAULT_SECTIONS, platforms=None):
    root = Path(root).resolve()
    if not RUN_ID.fullmatch(review_id or ""):
        raise Invalid("invalid review id")
    if not run_ids or len(set(run_ids)) != len(run_ids):
        raise Invalid("name one or more distinct verification runs")
    folder = root / RUNS / review_id
    if folder.exists():
        raise Invalid(f"review folder already exists: {RUNS}/{review_id}")
    spec_path = project_path(root, spec, "spec")
    reqs = requirements(spec_path.read_text(encoding="utf-8"), sections)
    if not reqs:
        raise Invalid(f"spec has none of the sections {list(sections)}")
    runs, items = [], []
    for n, run_id in enumerate(run_ids, 1):
        run, run_items = index_run(root, f"r{n}", run_id, platforms)
        runs.append(run)
        items.extend(run_items)
    builds = {}
    for run in runs:
        for platform, info in run["platforms"].items():
            key = (info["build"]["buildRunId"], info["build"]["artifactSha256"])
            if builds.setdefault(platform, key) != key:
                raise Invalid(f"{platform}: runs come from different builds ({builds[platform][0]} vs {key[0]}); "
                              "evidence from different code cannot be combined")
    covered = sorted(builds)
    if not covered:
        raise Invalid("no platform results in the named runs")
    context_data = None
    if context is not None:
        context_data = json.loads(Path(context).read_text(encoding="utf-8"))
        if not isinstance(context_data, dict):
            raise Invalid("context must be a JSON object")
    review_input = {"schemaVersion": SCHEMA_VERSION, "kind": "review-input", "spec": spec,
                    "specSha256": file_sha(spec_path), "runs": run_ids, "platforms": covered,
                    "build": {p: {"buildRunId": k[0], "artifactSha256": k[1]} for p, k in builds.items()},
                    "sections": list(sections), "context": context_data}
    index = {"schemaVersion": SCHEMA_VERSION, "kind": "evidence-index", "input": review_input,
             "requirements": reqs, "runs": runs, "items": items,
             "statuses": list(CLAIM_STATUSES), "reasonCategories": list(REASONS)}
    folder.mkdir(parents=True)
    write_json(folder / "review-input.json", review_input)
    index_sha = write_json(folder / "evidence-index.json", index)
    return {"status": "indexed", "reviewDir": f"{RUNS}/{review_id}", "indexSha256": index_sha,
            "requirements": len(reqs), "items": len(items), "platforms": covered}


# ---------------------------------------------------------------- finalize

def check_fresh(root, index):
    review_input = index["input"]
    spec_path = root / review_input["spec"]
    if not spec_path.is_file() or file_sha(spec_path) != review_input["specSha256"]:
        raise Stale("spec changed since init; re-run init")
    for run in index["runs"]:
        folder = root / RUNS / run["runId"]
        if file_sha(folder / "verification-result.json") != run["resultSha256"]:
            raise Stale(f"{run['runId']}: results changed since init; re-run init")
        events = folder / "events.jsonl"
        if run["eventsSha256"] and (not events.is_file() or digest(events.read_bytes()) != run["eventsSha256"]):
            raise Stale(f"{run['runId']}: events changed since init; re-run init")
    for item in index["items"]:
        if item.get("path"):
            path = root / item["path"]
            if not path.is_file() or (item.get("sha256") and file_sha(path) != item["sha256"]):
                raise Stale(f"{item['id']}: evidence file changed or missing: {item['path']}")


def bounded(value, limit):
    return isinstance(value, str) and value.strip() and len(value) <= limit


def validate_claims(index, claims_doc):
    errors = []
    items = {i["id"]: i for i in index["items"]}
    req_ids = {r["id"] for r in index["requirements"]}
    run_platforms = set(index["input"]["platforms"])
    if not isinstance(claims_doc, dict) or claims_doc.get("schemaVersion") != SCHEMA_VERSION:
        return ["claims.json must be an object with schemaVersion 1"]
    reviewer = claims_doc.get("reviewer")
    if (not isinstance(reviewer, dict) or reviewer.get("independent") is not True
            or not bounded(reviewer.get("isolation"), 500)):
        errors.append("reviewer must declare independent: true and describe its isolation")
    claims = claims_doc.get("claims")
    if not isinstance(claims, list) or not claims or len(claims) > LIMITS["claims"]:
        return errors + [f"claims must be a list of 1-{LIMITS['claims']} items"]
    seen = set()
    for claim in claims:
        if not isinstance(claim, dict):
            errors.append("each claim must be an object")
            continue
        cid = claim.get("id")
        where = f"claim {cid!r}"
        allowed = {"id", "requirement", "sourceRef", "text", "platforms", "results", "followUp"}
        if claim.keys() - allowed or not {"id", "requirement", "sourceRef", "text", "platforms", "results"} <= claim.keys():
            errors.append(f"{where}: missing or unexpected fields")
            continue
        if not isinstance(cid, str) or not CLAIM_ID.fullmatch(cid) or cid in seen:
            errors.append(f"{where}: id must be unique, lowercase, e.g. rule-6a")
        seen.add(cid)
        if claim["requirement"] not in req_ids:
            errors.append(f"{where}: unknown requirement {claim['requirement']!r}")
        for field in ("sourceRef", "text"):
            if not bounded(claim[field], LIMITS[field]):
                errors.append(f"{where}: {field} must be 1-{LIMITS[field]} characters")
        platforms = claim["platforms"]
        if (not isinstance(platforms, list) or not platforms or len(set(platforms)) != len(platforms)
                or not set(platforms) <= set(PLATFORMS)):
            errors.append(f"{where}: platforms must be a non-empty subset of {list(PLATFORMS)}")
            continue
        results = claim["results"]
        if not isinstance(results, dict) or set(results) != set(platforms):
            errors.append(f"{where}: results must have exactly one entry per listed platform")
            continue
        for platform, res in results.items():
            here = f"{where} [{platform}]"
            if not isinstance(res, dict) or res.keys() - {"status", "evidence", "reason", "note"}:
                errors.append(f"{here}: result needs status, evidence, reason, note only")
                continue
            status, evidence = res.get("status"), res.get("evidence", [])
            reason, note = res.get("reason"), res.get("note")
            if status not in CLAIM_STATUSES:
                errors.append(f"{here}: status must be one of {list(CLAIM_STATUSES)}")
                continue
            if not isinstance(evidence, list) or len(set(evidence)) != len(evidence):
                errors.append(f"{here}: evidence must be a list of distinct index ids")
                continue
            if note is not None and not bounded(note, LIMITS["note"]):
                errors.append(f"{here}: note must be 1-{LIMITS['note']} characters")
            if status != "passed" and not bounded(reason, LIMITS["reason"]):
                errors.append(f"{here}: {status} needs a reason")
            if status == "passed" and reason is not None:
                errors.append(f"{here}: passed takes no reason")
            cited = []
            for ref in evidence:
                item = items.get(ref)
                if item is None:
                    errors.append(f"{here}: unknown evidence id {ref!r}")
                elif item["platform"] != platform:
                    errors.append(f"{here}: evidence {ref!r} comes from {item['platform']}")
                else:
                    cited.append(item)
            if platform not in run_platforms and status != "not_verified":
                errors.append(f"{here}: no run covered {platform}; status must be not_verified")
            if status == "not_verified":
                if evidence:
                    errors.append(f"{here}: not_verified cites no evidence")
                if isinstance(reason, str) and reason.split(":", 1)[0].strip() not in REASONS:
                    errors.append(f"{here}: not_verified reason must start with one of {list(REASONS)} and ':'")
            elif status != "blocked" and not evidence:
                errors.append(f"{here}: {status} must cite evidence")
            if status == "passed" and cited and not any(i.get("objectiveStatus") == "passed" for i in cited):
                errors.append(f"{here}: passed must cite evidence from an objective that passed")
        follow = claim.get("followUp")
        if follow is not None:
            if (not isinstance(follow, dict) or set(follow) - {"objective", "capability"}
                    or not bounded(follow.get("objective"), LIMITS["followUp"])
                    or not bounded(follow.get("capability"), 100)):
                errors.append(f"{where}: followUp needs objective and capability")
            elif all(r.get("status") == "passed" for r in results.values() if isinstance(r, dict)):
                errors.append(f"{where}: followUp only for claims not passed on every platform")
    covered = {c.get("requirement") for c in claims if isinstance(c, dict)}
    for missing in sorted(req_ids - covered):
        errors.append(f"requirement {missing!r} has no claim; add one (not_verified with a reason if excluded)")
    return errors


def roll_up(statuses):
    statuses = list(statuses)
    if not statuses:
        return "not_verified"
    if "failed" in statuses:
        return "failed"
    if all(s == "passed" for s in statuses):
        return "passed"
    if "passed" in statuses or "partial" in statuses:
        return "partial"
    for status in ("blocked", "inconclusive"):
        if status in statuses:
            return status
    return "not_verified"


def finalize(root, review_id, claims_path=None, dry_run=False):
    root = Path(root).resolve()
    folder = root / RUNS / review_id
    index_path = folder / "evidence-index.json"
    if not index_path.is_file():
        raise Invalid(f"no evidence index for review {review_id}; run init")
    index_raw = index_path.read_bytes()
    index = json.loads(index_raw)
    check_fresh(root, index)
    claims_path = Path(claims_path) if claims_path else folder / "claims.json"
    claims_raw = claims_path.read_bytes()
    claims_doc = json.loads(claims_raw)
    errors = validate_claims(index, claims_doc)
    if errors:
        return {"status": "invalid", "errors": errors}
    claims = claims_doc["claims"]
    reqs = []
    for req in index["requirements"]:
        own = [c for c in claims if c["requirement"] == req["id"]]
        per_platform = {}
        for platform in sorted({p for c in own for p in c["platforms"]}):
            per_platform[platform] = roll_up(c["results"][platform]["status"] for c in own if platform in c["results"])
        reqs.append({"id": req["id"], "section": req["section"], "excerpt": req["excerpt"],
                     "claims": [c["id"] for c in own], "platforms": per_platform,
                     "overall": roll_up(per_platform.values())})
    counts = {}
    for platform in PLATFORMS:
        results = [c["results"][platform]["status"] for c in claims if platform in c["results"]]
        if results:
            counts[platform] = {s: results.count(s) for s in CLAIM_STATUSES}
            counts[platform]["passedFraction"] = round(results.count("passed") / len(results), 3)
    review = {"schemaVersion": SCHEMA_VERSION, "kind": "evidence-review", "input": index["input"],
              "indexSha256": digest(index_raw), "claimsSha256": digest(claims_raw),
              "reviewer": claims_doc["reviewer"], "requirements": reqs, "claims": claims,
              "counts": {"claims": counts,
                         "requirements": {s: sum(r["overall"] == s for r in reqs) for s in ROLLUP_STATUSES}},
              "featurePassed": all(r["overall"] == "passed" for r in reqs),
              "followUps": [{"claim": c["id"], **c["followUp"]} for c in claims if c.get("followUp")]}
    if dry_run:
        return {"status": "valid", "requirements": {r["id"]: r["overall"] for r in reqs}}
    sha = write_json(folder / "review.json", review)
    return {"status": "finalized", "review": f"{RUNS}/{review_id}/review.json", "reviewSha256": sha,
            "featurePassed": review["featurePassed"], "requirements": {r["id"]: r["overall"] for r in reqs},
            "followUps": len(review["followUps"])}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--project", type=Path, default=ROOT)
    sub = parser.add_subparsers(dest="action", required=True)
    command = sub.add_parser("init")
    command.add_argument("--spec", required=True)
    command.add_argument("--run", action="append", dest="runs", required=True)
    command.add_argument("--review-id", required=True)
    command.add_argument("--context", type=Path)
    command.add_argument("--platform", action="append", dest="platforms", choices=PLATFORMS)
    command.add_argument("--section", action="append", dest="sections")
    command = sub.add_parser("finalize")
    command.add_argument("--review-id", required=True)
    command.add_argument("--claims", type=Path)
    command.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.action == "init":
            result = init(args.project, args.spec, args.runs, args.review_id, args.context,
                          tuple(args.sections) if args.sections else DEFAULT_SECTIONS, args.platforms)
        else:
            result = finalize(args.project, args.review_id, args.claims, args.dry_run)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 2 if result["status"] == "invalid" else 0
    except Stale as exc:
        print(json.dumps({"status": "stale", "reason": str(exc)}), file=sys.stderr)
        return 3
    except (Invalid, OSError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"status": "invalid", "reason": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
