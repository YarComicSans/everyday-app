"""Offline Stage 2 calibration fixtures. Assessments are explicit stubs, never model observations."""
from copy import deepcopy
from contextlib import redirect_stdout
from io import StringIO
import json
import sys
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest

import test_review_projections as legacy
import discovery
import pipeline
import relevance
import render
import representations
import rp_common as rc
import showcase
import stages


def commit(root, changes):
    for name, value in changes.items():
        p = root / name
        if value is None:
            p.unlink()
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(value.encode() if isinstance(value, str) else value)
    rc.git(root, "add", "-A")
    rc.git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture")
    return rc.resolve(root, "HEAD")


def citation(sha, path, line, quote, side="head"):
    return {"side": side, "revision": sha, "file": path, "line": line, "quote": quote}


def assessment(dimension, ref, value, applicability="applicable", override=None):
    support = {"reason": "Fixture judgment from the changed declaration.", "evidence": [ref]}
    row = {"dimension": dimension, "applicability": applicability, **support}
    if applicability == "applicable":
        row["criteria"] = {k: {"value": value, **support} for k in relevance.DEFAULTS["weights"]}
    if override:
        row["override"] = {"kind": override, **support}
    return row


def candidate(pid, path, dimension, representation, **extra):
    return legacy.semantic(pid, [path], kinds=("entry",), dimension=dimension, representation=representation,
                           comparisonMode="before-after-diff", reviewQuestion="How does this declaration change?",
                           semanticModel="Versioned source declarations and their explicit relations.",
                           representationReason="The view aligns the declaration and its before and after values.",
                           **extra)


def extraction(data, path, before, after, edges=False):
    out = {}
    for side, content in zip(rc.SIDES, (before, after)):
        if not content:
            out[side] = legacy.side([], [], "absent")
            continue
        lines = content.splitlines()
        nodes = [legacy.ent("main", "entry", "Entry", legacy.ev(path, 1, lines[0]), data=data[side])]
        rels = []
        if edges:
            nodes[0]["symbol"] = "entry"
            nodes.append(legacy.ent("target", "entry", "Target", legacy.ev(path, 2, lines[1])))
            rels.append(legacy.rel("uses", "uses", "main", "target", legacy.ev(path, 3, lines[2])))
        out[side] = legacy.side(nodes, rels)
    return out


class GitFixtures(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="rp-stage2-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        rc.git(self.root, "init", "-q", "-b", "main")
        self.base = commit(self.root, {".gitignore": ".development/runs/\n"})

    def test_git_stats_for_special_paths_and_binary_rename(self):
        base = commit(self.root, {"before/a => b\tfile\n.json": b"\x00\x01", "delete.txt": "old\n",
                                  "rename.txt": "unchanged\nseveral\nlines\n", "changed.txt": "before\n"})
        head = commit(self.root, {"before/a => b\tfile\n.json": None, "after/a => b\tfile\n.json": b"\x00\x01",
                                  "delete.txt": None, "rename.txt": None, "longer/final.txt": "unchanged\nseveral\nlines\n",
                                  "changed.txt": "after\n", "new.txt": "first\nsecond\n", ":literal": "yes\n"})
        p = stages.change_packet(self.root, base, head)
        self.assertEqual(p["statistics"], {"files": 6, "added": 4, "deleted": 2, "binary": 1,
                                          "statuses": {"A": 2, "D": 1, "M": 1, "R": 2}})
        renamed = next(f for f in p["files"] if f["binary"])
        self.assertEqual(renamed["previousPath"], "before/a => b\tfile\n.json")
        self.assertEqual(renamed["path"], "after/a => b\tfile\n.json")
        self.assertIsNone(renamed["added"])
        self.assertIn("+yes", next(f["diff"] for f in p["diffs"] if f["path"] == ":literal"))

    def test_scoring_gates_exact_lines_thresholds_and_critical_override(self):
        head = commit(self.root, {"policy.txt": "deny upload\nallow read\n"})
        sides = {s: rc.RevisionFiles(self.root, rev) for s, rev in zip(rc.SIDES, (self.base, head))}
        ref = citation(head, "policy.txt", 1, "deny upload")
        rows = [
            assessment("api", {**ref, "quote": "nonexistent policy"}, 4),
            assessment("architecture", ref, 4, "not-applicable"),
            assessment("business-logic", ref, 3),
            assessment("dependencies", ref, 2),
            assessment("security-policy", ref, 1, override="security-sensitive"),
            assessment("databases", ref, 0),
        ]
        rows[-1]["criteria"]["risk"]["evidence"] = []
        report = relevance.assess(rows, sides, relevance.DEFAULTS)
        by = {x["dimension"]: x for x in report["dimensions"]}
        self.assertEqual(len(by), 10)
        self.assertEqual(by["api"]["applicability"], "unknown")
        self.assertIsNone(by["architecture"]["score"])
        self.assertEqual(by["business-logic"]["score"], 75.0)
        self.assertEqual(by["business-logic"]["criteria"]["directImpact"]["points"], 22.5)
        self.assertIsNone(by["databases"]["score"])
        self.assertEqual(by["databases"]["criteria"]["directImpact"]["value"], 0)
        self.assertIsNone(by["databases"]["criteria"]["risk"]["value"])
        self.assertEqual(by["security-policy"]["score"], 25)
        self.assertEqual(by["security-policy"]["override"]["kind"], "security-sensitive")
        self.assertEqual([relevance.tier(n, relevance.DEFAULTS["thresholds"]) for n in (80, 60, 40, 39)],
                         ["essential", "relevant", "optional", "below-threshold"])
        attempts = [candidate("flow", "policy.txt", "business-logic", "flow-graph"),
                    candidate("maybe", "policy.txt", "dependencies", "dependency-graph"),
                    candidate("useful", "policy.txt", "dependencies", "dependency-graph", distinctValue="Shows package reach."),
                    candidate("critical", "policy.txt", "security-policy", "permission-matrix"),
                    candidate("bad", "policy.txt", "api", "contract-comparison")]
        accepted, rejected = representations.rank(attempts, report)
        self.assertEqual([x["id"] for x in accepted], ["critical", "flow", "useful"])
        self.assertEqual([x["id"] for x in rejected], ["maybe", "bad"])
        cfg = {"weights": dict(zip(relevance.DEFAULTS["weights"], (0, 0, 100, 0, 0))),
               "thresholds": {"essential": 90, "relevant": 70, "optional": 55}}
        weights = relevance.config(cfg)
        rows[2]["criteria"]["risk"]["value"] = 4
        tuned = relevance.assess(rows, sides, weights)["dimensions"][0]
        self.assertEqual((tuned["score"], tuned["tier"]), (100, "essential"))
        cfg["weights"]["risk"] = 101
        with self.assertRaises(rc.Invalid):
            relevance.config(cfg)

    def test_discovery_reports_candidates_without_path_proof(self):
        head = commit(self.root, {".github/workflows/empty.yml": "# comment\n", "locales/en.json": '{"entry": "a"}\n',
                                  "work.sql": "ALTER TABLE address ADD COLUMN zip text;\n",
                                  "public.proto": "rpc Get(GetRequest) returns (GetResponse);\n"})
        packet = stages.change_packet(self.root, self.base, head)
        signals = packet["discovery"]
        self.assertEqual(signals["signals"]["pipelines"]["paths"], [".github/workflows/empty.yml"])
        self.assertEqual(signals["signals"]["pipelines"]["lines"], [])
        self.assertEqual({x["file"] for x in signals["contractCandidates"]}, {"work.sql", "public.proto"})
        self.assertTrue(signals["limitations"])
        self.assertEqual(discovery.summarize([])["files"], 0)

    def test_state_replay_rejects_non_literal_or_ambiguous_rules(self):
        rule = {"from": "idle", "event": "start", "to": "active"}
        line = json.dumps(rule)
        head = commit(self.root, {"rules.json": f'[\n{line}\n]\n'})
        run = rc.Run(self.root, "scenario")
        rc.save(run.path("run.json"), {"base": {"sha": self.base}, "head": {"sha": head}})
        row = {**rule, "evidence": [citation(head, "rules.json", 2, line)]}
        doc = {"revision": head, "views": [{"kind": "state-machine", "simulate": True, "title": "Machine",
                                            "purpose": "Explore explicit rules", "rows": [row]}]}
        self.assertEqual(len(showcase.build(run, doc)), 1)
        show_data = {"projections": {}}
        rc.save(run.path("showcase", "input.json"), doc)
        self.assertIn("data-rules", showcase.render(run, show_data))
        bad = deepcopy(doc)
        bad["views"][0]["rows"][0]["to"] = "missing"
        with self.assertRaisesRegex(rc.Invalid, "whole-line"):
            showcase.build(run, bad)
        bad["views"][0]["rows"].append(row)
        with self.assertRaisesRegex(rc.Invalid, "ambiguous"):
            showcase.build(run, bad)


# Source data, not expectations about what a real selector would score.
CASES = (
    ("feature", "business-logic", "decision-table", "rules.txt", "", "if active return send\n",
     {}, {"condition": "active", "outcome": "send"}),
    ("bugfix", "business-logic", "flow-graph", "logic.txt", "entry returns wrong\n", "entry returns right\n",
     {"result": "wrong"}, {"result": "right"}),
    ("refactor", "architecture", "component-graph", "components.txt", "entry owns worker\n", "entry delegates worker\n",
     {"responsibility": "owner"}, {"responsibility": "delegate"}),
    ("dependencies", "dependencies", "dependency-graph", "dependencies.txt", "entry uses v1\n", "entry uses v2\n",
     {"version": "v1"}, {"version": "v2"}),
    ("text", "texts-labels", "texts-comparison", "locales/en.json", '\n  "entry": "A"\n', '\n  "entry": "B"\n',
     {"key": "entry", "locale": "en", "text": "A"}, {"key": "entry", "locale": "en", "text": "B"}),
    ("pipeline", "pipelines", "flow-graph", ".github/workflows/main.yml", "jobs: build\n", "jobs: release\n",
     {"job": "build"}, {"job": "release"}),
    ("agentic", "agentic-flows", "flow-graph", "SKILL.md", "Agent handles\n", "Agent delegates\n",
     {"handover": "self"}, {"handover": "worker"}),
    ("api", "api", "contract-comparison", "api/public.txt", "entry returns string\n", "entry returns number\n",
     {"contract": {"returns": "string"}}, {"contract": {"returns": "number"}}),
    ("database", "databases", "erd", "schema.sql", "CREATE TABLE entry (name text);\n",
     "CREATE TABLE entry (name text, zip text);\n", {"fields": {"name": "text"}},
     {"fields": {"name": "text", "zip": "text"}}),
    ("security", "security-policy", "permission-matrix", "policy.txt", "entry may write records\n",
     "entry may read records\n",
     {"principal": "entry", "resource": "records", "action": "write", "effect": "allow"},
     {"principal": "entry", "resource": "records", "action": "read", "effect": "allow"}),
)


class OfflineScenarios(unittest.TestCase):
    def test_fixture_matrix_and_report_validation(self):
        for name, dim, rep, path, before, after, old, new in CASES:
            with self.subTest(case=name), tempfile.TemporaryDirectory(prefix="rp-fixture-") as tmp:
                root = Path(tmp)
                rc.git(root, "init", "-q", "-b", "main")
                base = commit(root, {".gitignore": ".development/runs/\n", **({path: before} if before else {})})
                head = commit(root, {path: after})
                lines = after.splitlines()
                if name == "text":
                    base = commit(root, {path: before.strip() + "\n"})
                    head = commit(root, {path: after.strip() + "\n"})
                    before, after = before.strip() + "\n", after.strip() + "\n"
                    lines = after.splitlines()
                ref = citation(head, path, 1, lines[0])
                sel = {"changeSummary": "Reviewed fixture.", "rejected": [], "projections": [candidate(name, path, dim, rep)],
                       "assessments": [assessment(d, ref, 4, "applicable" if d == dim else "unknown")
                                       for d in relevance.DIMENSIONS]}
                fixture = {"selection": sel, "extractions": {name: extraction({"base": old, "head": new}, path, before, after)}}
                run, summary = self.execute(root, base, head, name, fixture)
                self.assertEqual(summary["steps"]["selection"], "ok")
                self.assertEqual(summary["steps"]["editorial"], "ok")
                self.assertEqual(summary["steps"]["projections"], "ok")
                self.assertEqual(summary["projections"][0]["visual"], "diagram")
                recorded = rc.read(run.path("selection", "relevance.json"))
                self.assertEqual([r["dimension"] for r in recorded["dimensions"] if r["decision"] == "selected"], [dim])
                self.assertEqual(len(recorded["dimensions"]), 10)
                data = rc.read(run.path("report", "report.json"))
                self.assertEqual(data["projections"][name]["representation"], rep)
                item = data["projections"][name]["entities"][0]
                self.assertEqual(item["status"], "modified" if before else "added")
                self.assertEqual(item["sources"][-1]["revision"], head)
                self.assertIn("comparisonMode", run.path("selection", "worker", "prompt.txt").read_text())
                perf = rc.read(run.path("calibration.json"))
                self.assertEqual(perf["feedback"]["status"], "not-collected")
                self.assertEqual(len(perf["workers"]), 4)
                if name == "api":
                    html = run.path("report", "report.html")
                    self.assertIn("<del>", html.read_text())
                    self.assertEqual(render.validate_report(run, html)["status"], "passed")

    def test_trivial_change_has_zero_semantic_workers(self):
        with tempfile.TemporaryDirectory(prefix="rp-trivial-") as tmp:
            root = Path(tmp)
            rc.git(root, "init", "-q", "-b", "main")
            base = commit(root, {"README.md": "Hello.\n"})
            head = commit(root, {"README.md": "Hello!\n"})
            ref = citation(head, "README.md", 1, "Hello!")
            fixture = {"selection": {"changeSummary": "Punctuation.", "rejected": [], "projections": [],
                                     "assessments": [assessment(d, ref, 0, "not-applicable") for d in relevance.DIMENSIONS]},
                       "extractions": {}}
            run, summary = self.execute(root, base, head, "trivial", fixture)
            self.assertEqual(summary["projections"], [])
            self.assertFalse(run.path("projections").exists())
            self.assertEqual(rc.read(run.path("report", "report.json"))["git"]["statistics"]["files"], 1)
            self.assertTrue(all(r["score"] is None for r in rc.read(run.path("selection", "relevance.json"))["dimensions"]))

    @unittest.skipUnless(shutil.which("node") and (legacy.REPO / "node_modules/jsdom/package.json").is_file(),
                         "existing jsdom dependency unavailable")
    def test_offline_dom_navigation_and_controls(self):
        with tempfile.TemporaryDirectory(prefix="rp-interactive-") as tmp:
            root = Path(tmp)
            rc.git(root, "init", "-q", "-b", "main")
            before = "entry uses v1\ntarget declared\nentry calls target\n"
            after = "entry uses v2\ntarget declared\nentry calls target\n"
            literal = json.dumps({"from": "idle", "event": "start", "to": "active"})
            rule_path = "rules.json"
            base = commit(root, {"model.txt": before, rule_path: "{}\n"})
            head = commit(root, {"model.txt": after, rule_path: literal + "\n"})
            ref = citation(head, "model.txt", 1, after.splitlines()[0])
            picks = [candidate("depends", "model.txt", "dependencies", "dependency-graph"),
                     candidate("behavior", "model.txt", "business-logic", "flow-graph")]
            for p in picks:
                p["title"] = "Model"
            assessments = [assessment(d, ref, 4, "applicable" if d in ("dependencies", "business-logic") else "unknown")
                           for d in relevance.DIMENSIONS]
            x = extraction({"base": {"version": 1}, "head": {"version": 2}}, "model.txt", before, after, edges=True)
            sel = {"changeSummary": "Test versioned navigation.", "rejected": [], "projections": picks,
                   "assessments": assessments}
            run, _ = self.execute(root, base, head, "interaction", {"selection": sel, "extractions": dict.fromkeys(
                (p["id"] for p in picks), x)})
            rc.save(run.path("showcase", "input.json"), {"revision": head, "views": [
                {"kind": "state-machine", "title": "Transitions", "purpose": "Replay literal rules", "simulate": True,
                 "rows": [{**json.loads(literal), "evidence": [citation(head, rule_path, 1, literal)]}]}]})
            html = render.render(run)
            self.assertEqual(render.validate_report(run, html)["status"], "passed")
            args = ["node", str(legacy.HERE / "test_report_dom.mjs"), str(html), str(root), str(legacy.REPO)]
            result = subprocess.run(args, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            self.assertEqual(json.loads(result.stdout)["status"], "passed")
            if os.environ.get("RP_STAGE2_CHROME") == "1":
                args = ["node", str(legacy.HERE / "test_navigation.mjs"), str(html), str(root), "--all", "--stage2"]
                result = subprocess.run(args, capture_output=True, text=True, timeout=180)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                self.assertEqual(json.loads(result.stdout)["status"], "passed")

    def execute(self, root, base, head, name, fixture):
        folder = root / ".development/runs/fixture"
        folder.mkdir(parents=True)
        fixture_path = rc.save(folder / "agent.json", fixture)
        worker = legacy.HERE / "fake_agent.py"
        wrapper = folder / "agent"
        wrapper.write_text(f'#!/bin/sh\nexport RP_FAKE_FIXTURE="{fixture_path}" RP_FAKE_LOG="{folder / "agent.log"}"\n'
                           f'exec "{sys.executable}" -B "{worker}" "$@"\n')
        wrapper.chmod(0o755)
        out = StringIO()
        with redirect_stdout(out):
            code = pipeline.main(["run", "--root", str(root), "--base", base, "--head", head, "--run-id", name,
                                  "--agent", str(wrapper), "--no-open", "--no-adapter", "--parallel", "1"])
        summary = json.loads(out.getvalue())
        self.assertEqual(code, 0, summary)
        self.assertEqual(summary["reportValidation"], "passed")
        return rc.Run(root, name), summary


if __name__ == "__main__":
    unittest.main()
