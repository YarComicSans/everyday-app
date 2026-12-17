#!/usr/bin/env python3
"""Review exact Git revisions and explicitly supplied media. Uses Python stdlib and Git."""
import sys

sys.dont_write_bytecode = True

import argparse
import json
from pathlib import Path
import re
import shutil

from changes import collect
from claims import validate_claims
from core import (Git, MIB, TEXT_LIMIT, ReviewError, Snapshots, digest, identifier, json_bytes,
                  load_json, read_file, relative, require)
from media import MEDIA, inspect_media, read_manifest
from report import render

SNAPSHOT_NAME = re.compile(r"(?:inputs|media)/[a-f0-9]{64}\.(?:bin|txt|json|png|jpg|jpeg|webp|mov|mp4|webm)\Z")


def write(path, data):
    with path.open("xb") as output:
        output.write(data)


def runs_dir(root, create=False):
    root = root.resolve(strict=True)
    parent = root
    for name in (".development", "runs"):
        parent = parent / name
        if create and not parent.is_symlink():
            parent.mkdir(exist_ok=True)
        require(parent.is_dir() and not parent.is_symlink(), f"Unsafe runs directory {parent}")
    return parent


def run_path(args, create=False):
    path = runs_dir(args.root, create) / identifier(args.run_id)
    if create:
        path.mkdir(mode=0o700)
    require(path.is_dir() and not path.is_symlink(), f"Invalid run directory {path}")
    return path


def spec_input(args, git, snapshots, head):
    if args.spec_path is not None:
        path, mode, oid, commit = git.path(head, args.spec_path)
        origin = {"path": path, "commit": commit, "git_oid": oid, "git_mode": mode}
        data = git.blob(oid, TEXT_LIMIT)
    elif args.spec_file is not None:
        origin = {"path": str(args.spec_file.absolute()), "commit": None, "source": args.spec_source}
        data = read_file(args.spec_file, TEXT_LIMIT)
    else:
        return None
    require("\0" not in data.decode("utf-8"), "Spec must be UTF-8 text")
    return {**origin, **snapshots.save(data, ".txt")}


def prepare(args, run):
    git = Git(args.root)
    base, head = git.commit(args.base), git.commit(args.head)
    snapshots = Snapshots(run)
    spec = spec_input(args, git, snapshots, head)
    media, pairs, manifest = [], {}, None
    if args.manifest is not None:
        data = read_file(args.manifest, TEXT_LIMIT)
        manifest = {"path": str(args.manifest.absolute()), **snapshots.save(data, ".json")}
        media, pairs = read_manifest(load_json(data), git.root, snapshots, not args.no_optional_tools)
    facts = {"version": 1, "stage": 3, "run_id": args.run_id, "base": base, "head": head,
             "spec": spec, "manifest": manifest, "media": media, "pairs": pairs,
             **collect(git, snapshots, base, head), "snapshots": snapshots.files}
    raw = json_bytes(facts)
    require(len(raw) <= 32*MIB, "Evidence document exceeds 32 MiB")
    validate_evidence(run, facts)
    write(run / "evidence.json", raw)
    write(run / "evidence.sha256", (digest(raw) + "\n").encode("ascii"))


def verify_ref(item, snapshots):
    require(item["snapshot"] in snapshots, "Snapshot reference is missing")
    entry = snapshots[item["snapshot"]]
    require(all(entry[key] == item[key] for key in ("bytes", "sha256")), "Snapshot reference digest or size mismatch")


def validate_evidence(run, facts):
    require(facts["version"] == 1 and facts["stage"] == 3 and facts["run_id"] == run.name, "Unexpected run evidence")
    snapshots = facts["snapshots"]
    for name, record in snapshots.items():
        require(SNAPSHOT_NAME.fullmatch(name) and Path(name).stem == record["sha256"],
                f"Unsafe or mismatched snapshot reference {name!r}")
        data = read_file(run / name, 64*MIB)
        require(len(data) == record["bytes"] and digest(data) == record["sha256"], f"Snapshot changed: {name}")

    for item in (facts["spec"], facts["manifest"], *facts["sources"]):
        if item:
            verify_ref(item, snapshots)
    for row in facts["git_assets"]:
        for side in (row["before"], row["after"]):
            if side and "snapshot" in side:
                verify_ref(side, snapshots)
    assets = {item["id"]: item for item in facts["media"]}
    require(len(assets) == len(facts["media"]), "Duplicate media identifier")
    for name, asset in assets.items():
        identifier(name)
        for item in (asset, *asset["frames"]):
            verify_ref(item, snapshots)
            local = run / item["snapshot"]
            require(local.parent.name == "media" and local.suffix in MEDIA
                    and inspect_media(read_file(local, 64*MIB), local.suffix)["safe_preview"],
                    f"Unsafe media preview for {name}")
    for name, pair in facts["pairs"].items():
        identifier(name)
        require(pair.keys() == {"before", "after"} and all(key in assets and assets[key]["role"] == role
                and assets[key].get("pair_id") == name for role, key in pair.items()), "Invalid comparison references")
    source_records = {(item["commit"], item["path"]): item for item in facts["sources"]}
    line_cache = {}
    for row in facts["text"]:
        for key, commit in (("before", facts["base"]), ("after", facts["head"])):
            ref = row[key]
            if ref is None:
                continue
            source = source_records.get((commit, ref["path"]))
            require(source and all(ref[k] == v for k, v in source.items()), "Text reference does not match analyzed Git blob")
            if source["snapshot"] not in line_cache:
                line_cache[source["snapshot"]] = read_file(run / source["snapshot"], TEXT_LIMIT).decode("utf-8").split("\n")
            lines = line_cache[source["snapshot"]]
            line = ref["line"]
            raw = ref["raw"]
            span = raw.count("\n") + 1
            require(type(line) is int and 1 <= line <= len(lines) and raw in "\n".join(lines[line-1:line+span-1]),
                    "Text evidence does not match snapshot line")
            if row["basis"] == "locale":
                require(json.loads(raw) == ref["value"], "Locale value does not match token")
            else:
                require(raw == ref["value"], "Source literal does not match token")


def load_evidence(run):
    raw = read_file(run / "evidence.json", 32*MIB)
    sha = digest(raw)
    require(read_file(run / "evidence.sha256", 100) == (sha + "\n").encode(), "Evidence digest mismatch")
    facts = load_json(raw)
    validate_evidence(run, facts)
    return facts, sha


def load_claims(run, facts, sha, path):
    if path is None:
        return None
    spec = facts["spec"]
    text = read_file(run / spec["snapshot"], TEXT_LIMIT).decode("utf-8") if spec else None
    return validate_claims(load_json(read_file(path, TEXT_LIMIT)), facts, sha, text)


def artifact_result(facts, sha, claims, report_bytes):
    inspected = set(claims["inspected"]) if claims else set()
    viewed_assets = inspected | {ref.split(":")[0] for ref in inspected}
    unknown = [asset["id"] for asset in facts["media"] if asset["id"] not in viewed_assets]
    video_metadata_gaps = [asset["id"] for asset in facts["media"] if asset["kind"] == "video"
                           and not all(key in asset["metadata"] for key in ("width", "height", "duration_seconds"))]
    return {"version": 1, "stage": 3, "run_id": facts["run_id"], "base": facts["base"], "head": facts["head"],
            "status": "partial" if claims is None or unknown or video_metadata_gaps or facts["gaps"] else "complete",
            "visual_status": "reviewed" if claims and not unknown else "partial" if claims else
                             "pending" if facts["media"] else "unavailable",
            "uninspected_media": unknown, "incomplete_video_metadata": video_metadata_gaps,
            "evidence": "../evidence.json", "evidence_sha256": sha,
            "report": "report.html", "report_sha256": digest(report_bytes),
            "claims": "claims.json" if claims else None,
            "claims_sha256": digest(json_bytes(claims)) if claims else None,
            "counts": {"changed_paths": facts["changed_paths"], "git_assets": len(facts["git_assets"]),
                       "locale_changes": sum(row["basis"] == "locale" for row in facts["text"]),
                       "source_candidates": sum(row["basis"] == "candidate" for row in facts["text"]),
                       "supplied_media": len(facts["media"]), "pairs": len(facts["pairs"]),
                       "claims": len(claims["claims"]) if claims else 0}}


def publish(run, claims_path=None):
    target = run / "publication"
    require(not target.exists() and not target.is_symlink(), "Run already published")
    staging = run / ".publishing"
    staging.mkdir(mode=0o700)
    try:
        facts, sha = load_evidence(run)
        claims = load_claims(run, facts, sha, claims_path)
        report = render(facts, claims, sha).encode("utf-8")
        result = artifact_result(facts, sha, claims, report)
        write(staging / "report.html", report)
        if claims is not None:
            write(staging / "claims.json", json_bytes(claims))
        write(staging / "result.json", json_bytes(result))
        validate_publication(run, staging)
        staging.rename(target)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return result


def validate_publication(run, publication):
    facts, sha = load_evidence(run)
    result = load_json(read_file(publication / "result.json", TEXT_LIMIT))
    require(result["claims"] in (None, "claims.json"), "Unexpected claims path")
    claims = load_claims(run, facts, sha, publication / "claims.json" if result["claims"] else None)
    expected = render(facts, claims, sha).encode("utf-8")
    actual = read_file(publication / "report.html", 64*MIB)
    require(actual == expected, "Report does not match validated evidence")
    require(result == artifact_result(facts, sha, claims, expected), "Result does not match validated report")
    return result


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    modes = cli.add_subparsers(dest="mode", required=True)
    for name, help_text in (("run", "prepare and publish a deterministic report"),
                            ("prepare", "freeze exact inputs for a fresh visual reviewer"),
                            ("publish", "validate and publish a prepared run once"),
                            ("validate", "recheck a published report, evidence, and local assets")):
        command = modes.add_parser(name, help=help_text)
        command.add_argument("--root", required=True, type=Path, help="explicit Git worktree root")
        command.add_argument("--run-id", required=True, help="unique path under .development/runs")
        if name in ("run", "prepare"):
            command.add_argument("--base", required=True, help="full base commit ID")
            command.add_argument("--head", required=True, help="full head commit ID")
            spec = command.add_mutually_exclusive_group()
            spec.add_argument("--spec-path", help="repo-relative path read from the exact head")
            spec.add_argument("--spec-file", type=Path, help="explicit local UTF-8 spec")
            command.add_argument("--spec-source", help="named provenance for --spec-file")
            command.add_argument("--manifest", type=Path, help="explicit JSON media manifest")
            command.add_argument("--no-optional-tools", action="store_true", help="use only Python and Git")
        elif name == "publish":
            command.add_argument("--claims", type=Path, help="edited and independently reviewed claims JSON")
    return cli


def main():
    cli = parser()
    args = cli.parse_args()
    run = None
    preparing = args.mode in ("run", "prepare")
    try:
        if preparing:
            from core import string
            if args.spec_file:
                string(args.spec_source, "external spec source")
            else:
                require(args.spec_source is None, "--spec-source requires --spec-file")
        run = run_path(args, create=preparing)
        if preparing:
            prepare(args, run)
            if args.mode == "prepare":
                print(json.dumps({"status": "prepared", "evidence": str(run / "evidence.json")}))
                return 0
        if args.mode in ("run", "publish"):
            summary = publish(run, getattr(args, "claims", None))
        else:
            summary = validate_publication(run, run / "publication")
        print(json.dumps({**summary, "report_path": str(run / "publication/report.html")}))
        return 0
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
        problem = {"status": "blocked", "run_id": args.run_id, "reason": str(error)}
        if preparing and run is not None:
            write(run / "blocked.json", json_bytes(problem))
        print(json.dumps(problem), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
