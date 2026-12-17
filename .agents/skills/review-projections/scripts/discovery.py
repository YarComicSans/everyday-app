"""Compact observations and candidate signals from exact git patches."""
from __future__ import annotations

from collections import Counter, defaultdict
import json
import re

import rp_common as rc
from relevance import DIMENSIONS

DIFF_ARGS = ("--no-ext-diff", "--no-textconv", "--no-color", "--find-renames=50%")
HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
PATH_HINTS = {
    "dependencies": r"(?:^|/)(?:package\.json|pyproject\.toml|Gemfile|Cargo\.toml|go\.mod|[^/]*lock(?:\.json|\.yaml)?)$",
    "databases": r"(?:^|/)(?:migrations?/|schema\.[^/]+$)|\.sql$",
    "api": r"(?:^|/)(?:api/|openapi\.|swagger\.)|\.proto$",
    "infrastructure": r"\.tf(?:vars)?$|(?:^|/)(?:Dockerfile|compose\.ya?ml|infra/)",
    "pipelines": r"(?:^|/)(?:\.github/workflows/|\.gitlab-ci\.yml$|\.husky/|Jenkinsfile$)",
    "texts-labels": r"(?:^|/)(?:i18n/|locales/|translations?/)|\.strings$",
    "security-policy": r"(?:^|/)(?:auth/|policy/|policies/|permissions?/)",
    "agentic-flows": r"(?:^|/)(?:AGENTS\.md$|SKILL\.md$|\.agents/|\.claude/)",
}
LINE_HINTS = {
    "business-logic": r"\b(?:if|else|switch|case|return|match|raise|throw|transition)\b",
    "architecture": r"\b(?:interface|class|module|namespace|component)\s+\w+",
    "dependencies": r"\b(?:import|require|dependencies|devDependencies|peerDependencies)\b",
    "databases": r"\b(?:CREATE|ALTER|DROP|TRUNCATE)\s+(?:TABLE|INDEX|COLUMN|SCHEMA)\b|\bREFERENCES\s+\w+",
    "api": r"\b(?:openapi|swagger|rpc|operationId)\b|\b(?:get|post|put|patch|delete)\s*:\s*$",
    "infrastructure": r'\b(?:resource|provider|data)\s+"[^"]+"|^\s*(?:image|replicas):',
    "pipelines": r"^\s*(?:jobs|steps|uses|runs-on|stages|workflow_dispatch)\s*:",
    "security-policy": r"\b(?:permissions|authorization|authentication|allow|deny|grants?|roles?|policies)\b",
    "agentic-flows": r"\b(?:agent|subagent|handoff|worker|orchestrat(?:e|ion)|skill)\b",
}
STRING = re.compile(r"""(?:"([^"\\]*(?:\\.[^"\\]*)*)"|'([^'\\]*(?:\\.[^'\\]*)*)')""")
JSON_ENTRY = re.compile(r'^\s*("(?:[^"\\]|\\.)*")\s*:\s*("(?:[^"\\]|\\.)*")\s*,?\s*$')
CONTRACT = re.compile(
    r"^\s*(?:(?:CREATE|ALTER|DROP|TRUNCATE)\s+(?:TABLE|INDEX|SCHEMA)\s+\S+|"
    r"(?:openapi|swagger|operationId|responses):|rpc\s+\w+\s*\(|"
    r"(?:interface|type|export (?:async )?function)\s+\w+)", re.I)


def fields(root, *args):
    return iter(rc.git(root, "diff", *DIFF_ARGS, *args).stdout.split("\0")[:-1])


def changed_files(root, base, head):
    statuses = fields(root, "--name-status", "-z", base, head)
    files = []
    for status in statuses:
        first = next(statuses)
        row = {"status": status[0], "path": first}
        if status[0] in "RC":
            row.update(previousPath=first, path=next(statuses), similarity=int(status[1:]))
        files.append(row)

    stats = {}
    nums = fields(root, "--numstat", "-z", base, head)
    for entry in nums:
        a, d, path = entry.split("\t", 2)
        previous = None
        if not path:
            previous, path = next(nums), next(nums)
        stats[(previous, path)] = {
            "added": None if a == "-" else int(a), "deleted": None if d == "-" else int(d),
            "binary": a == "-",
        }
    for row in files:
        row.update(stats[(row.get("previousPath"), row["path"])])
    return files


def summarize(files):
    counts = Counter(f["status"] for f in files)
    return {"files": len(files), "added": sum(f["added"] or 0 for f in files),
            "deleted": sum(f["deleted"] or 0 for f in files), "binary": sum(f["binary"] for f in files),
            "statuses": dict(sorted(counts.items()))}


def changed_lines(diff):
    side_lines = None
    for text in diff.split("\n"):
        match = HUNK.match(text)
        if match:
            side_lines = dict(zip(rc.SIDES, map(int, match.groups())))
        elif side_lines and text[:1] in ("+", "-", " "):
            sides = {"+": ("head",), "-": ("base",), " ": rc.SIDES}[text[0]]
            for side in sides:
                if text[0] != " ":
                    yield side, side_lines[side], text[1:]
                side_lines[side] += 1


def inspect(packet):
    files = {f["path"]: f for f in packet["files"]}
    patterns = {key: re.compile(value, re.I) for key, value in LINE_HINTS.items()}
    signals = {d: {"paths": [], "lines": []} for d in DIMENSIONS}
    strings, contracts, truncated = [], [], set()
    for dim, pattern in PATH_HINTS.items():
        candidates = [f["path"] for f in files.values()
                      if any(re.search(pattern, p, re.I) for p in (f["path"], f.get("previousPath", "")))]
        signals[dim]["paths"] = candidates[:12]
        if len(candidates) > 12:
            truncated.add("candidate paths")
    for patch in packet["diffs"]:
        file = files[patch["path"]]
        for side, line, text in changed_lines(patch["diff"]):
            path = file.get("previousPath", file["path"]) if side == "base" else file["path"]
            ref = {"side": side, "revision": packet[side], "file": path, "line": line, "quote": text[:300]}
            for dim, pattern in patterns.items():
                if pattern.search(text):
                    if len(signals[dim]["lines"]) < 8:
                        signals[dim]["lines"].append(ref)
                    else:
                        truncated.add("candidate lines")
            entry = JSON_ENTRY.fullmatch(text) if path.lower().endswith(".json") else None
            matches = STRING.finditer(text)
            if entry or next(matches, None):
                if len(strings) < 35:
                    try:
                        value = {"key": json.loads(entry[1]), "value": json.loads(entry[2])} if entry else {}
                    except ValueError:
                        value = {}
                    strings.append({**ref, **{k: v[:300] for k, v in value.items()},
                                    "kind": "json-string-entry" if value else "quoted-line-candidate"})
                else:
                    truncated.add("strings")
            if CONTRACT.search(text):
                if len(contracts) < 35:
                    contracts.append(ref)
                else:
                    truncated.add("contract candidates")
    signals["texts-labels"]["lines"] = strings[:8]
    return {"signals": signals, "changedStrings": strings, "contractCandidates": contracts,
            "truncated": sorted(truncated), "limitations": [
                "Paths and line patterns are candidates. Unmatched dimensions remain unknown.",
                "Quoted lines may contain syntax or internal strings. Localization and contract compatibility require source review.",
                "General semantic structure, runtime behavior and effective permissions require source-backed assessment.",
            ]}


def changed_locations(packet):
    """Side-specific path/line sets from exact bounded hunks. None denotes file-level changes."""
    locations = {}
    files = {f["path"]: f for f in packet["files"]}
    for f in files.values():
        if f["status"] != "A":
            locations[("base", f.get("previousPath", f["path"]))] = None
        if f["status"] != "D":
            locations[("head", f["path"])] = None
    for diff in packet["diffs"]:
        f = files[diff["path"]]
        lines = defaultdict(set)
        for side, line, _ in changed_lines(diff["diff"]):
            lines[side].add(line)
        for side, changed in lines.items():
            path = f.get("previousPath", f["path"]) if side == "base" else f["path"]
            locations[(side, path)] = changed
    return locations
