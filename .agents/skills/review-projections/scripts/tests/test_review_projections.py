"""Offline tests for review-projections. No model calls: a stub agent answers from fixtures.

Upstream-dependent tests use the pinned CLI when it is installed (adapter.py install) and are
skipped otherwise. The browser navigation test runs when node and a Chromium browser exist.

  python3 -B -m unittest discover -s .agents/skills/review-projections/scripts/tests -v
"""

import copy
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO

HERE = pathlib.Path(__file__).resolve().parent
SCRIPTS = HERE.parent
sys.path.insert(0, str(SCRIPTS))
import rp_common as rc  # noqa: E402
import stages  # noqa: E402
import render  # noqa: E402
import pipeline  # noqa: E402
import editorial  # noqa: E402
import showcase  # noqa: E402
from adapter import Adapter, AdapterError, PINNED_VERSION  # noqa: E402

REPO = pathlib.Path(os.environ.get("REVIEW_PROJECTIONS_REPO", SCRIPTS.parents[3]))
CLI = REPO / ".development/runs/.tools/projections" / PINNED_VERSION / "projections"
HAVE_CLI = CLI.is_file()
HAVE_NODE = shutil.which("node") is not None and os.environ.get("RP_SKIP_BROWSER") != "1"

BASE_FILES = {
    "service/app.py": "from service.store import Store\n\n\ndef handle(request):\n    store = Store()\n    return store.get(request.key)\n",
    "service/store.py": "class Store:\n    def get(self, key):\n        return None\n",
    "worker/main.go": 'package main\n\nimport "fmt"\n\nfunc main() {\n\tfmt.Println("worker")\n}\n',
    "package.json": json.dumps({"name": "demo", "version": "1.0.0", "dependencies": {"left-pad": "1.0.0"}}, indent=2) + "\n",
}
HEAD_FILES = {
    "service/app.py": "from service.store import Store\nfrom service.cache import Cache\n\n\ndef handle(request):\n    cache = Cache(Store())\n    return cache.get(request.key)\n",
    "service/cache.py": "class Cache:\n    def __init__(self, store):\n        self.store = store\n\n    def get(self, key):\n        return self.store.get(key)\n",
    "package.json": json.dumps({"name": "demo", "version": "1.0.0",
                                "dependencies": {"is-odd": "3.0.1", "left-pad": "1.0.0"}}, indent=2) + "\n",
}


def ev(file, line, quote):
    return [{"file": file, "line": line, "quote": quote}]


def ent(i, kind, label, evidence, basis="fact", **kw):
    return {"id": i, "kind": kind, "label": label, "basis": basis, "rationale": kw.get("rationale", ""),
            "description": kw.get("description", ""), "data": kw.get("data", {}), "evidence": evidence}


def rel(i, kind, f, t, evidence, basis="fact", **kw):
    return {**ent(i, kind, kw.get("label", kind), evidence, basis, **kw), "from": f, "to": t}


def side(entities, relationships, presence="present"):
    return {"presence": presence, "entities": entities, "relationships": relationships}


def semantic(pid, paths, focus="changed", kinds=("function", "class"), **kw):
    return {"id": pid, "title": pid.replace("-", " ").title(), "purpose": f"This shows how {pid} works.",
            "source": "semantic", "extractor": None, "schema": "graph/v0", "focus": focus, "paths": list(paths),
            "entityKinds": list(kinds), "relationshipKinds": ["uses"], "instructions": "", "platform": None,
            **kw}


HANDLE_BASE = ent("fn:handle", "function", "handle", ev("service/app.py", 4, "def handle(request):"))
STORE = ent("class:Store", "class", "Store", ev("service/store.py", 1, "class Store:"))
FIXTURE = {
    "selection": {
        "changeSummary": "Requests now go through a cache in front of the store.",
        "projections": [
            semantic("request-flow", ["service"]),
            semantic("broken", ["service/app.py"], kinds=("module",)),
            semantic("hallucinated", ["service/cache.py"], kinds=("thing",)),
            semantic("worker-context", ["worker"], focus="context", kinds=("entrypoint",),
                     unchangedRationale="The worker is the other caller a reviewer must keep in mind."),
            semantic("app-imports", ["service/app.py"], kinds=("import",)),
            semantic("cache-only", ["service/cache.py"], kinds=("cache",)),
            semantic("ios-only", ["service"], kinds=("screen",), platform="ios", platformGroup="g",
                     platformRationale="differs"),
            {"id": "deps", "title": "Dependencies", "purpose": "This shows declared packages.", "source": "builtin",
             "extractor": "workspace-dependencies", "inputs": {}, "schema": "graph/v0", "focus": "changed", "paths": []},
            {"id": "danger", "title": "Command", "purpose": "x", "source": "builtin", "extractor": "command-output",
             "schema": "graph/v0", "focus": "changed", "paths": []},
        ],
        "rejected": [{"candidate": "file map", "reason": "generic"}],
    },
    "extractions": {
        "request-flow": {
            "base": side([HANDLE_BASE, STORE],
                         [rel("uses:handle->store", "uses", "fn:handle", "class:Store",
                              ev("service/app.py", 5, "store = Store()"))]),
            "head": side([
                # Cited one line too early: must be relocated to line 5.
                ent("fn:handle", "function", "handle", ev("service/app.py", 4, "def handle(request):")),
                STORE,
                ent("class:Cache", "class", "Cache", ev("service/cache.py", 1, "class Cache:")),
                # Hallucinated: quote not in the file. Must be discarded, with its edge.
                ent("class:Redis", "class", "Redis", ev("service/cache.py", 1, "import redis")),
            ], [
                rel("uses:handle->cache", "uses", "fn:handle", "class:Cache", ev("service/app.py", 6, "cache = Cache(Store())")),
                rel("delegates:cache->store", "delegates", "class:Cache", "class:Store",
                    ev("service/cache.py", 6, "return self.store.get(key)"), basis="interpretation",
                    rationale="Cache forwards every read to the Store; no caching logic exists yet."),
                rel("uses:handle->redis", "uses", "fn:handle", "class:Redis", ev("service/app.py", 6, "Cache")),
            ]),
            "notes": "",
        },
        "broken": "fail",
        "hallucinated": {"base": side([], [], "absent"),
                         "head": side([ent("class:Ghost", "class", "Ghost", ev("service/cache.py", 2, "class Ghost"))], [])},
        # The subject does not exist at base: upstream needs missingInputs for an absent side.
        "cache-only": {"base": side([], [], "absent"),
                       "head": side([ent("class:Cache", "cache", "Cache", ev("service/cache.py", 1, "class Cache:"))], [])},
        "worker-context": {
            "base": side([ent("fn:main", "entrypoint", "main", ev("worker/main.go", 5, "func main() {"))], []),
            "head": side([ent("fn:main", "entrypoint", "main", ev("worker/main.go", 5, "func main() {"))], []),
        },
        "app-imports": {
            "base": side([ent("module:store", "import", "service.store", ev("service/app.py", 1, "from service.store import Store"))], []),
            "head": side([ent("module:store", "import", "service.store", ev("service/app.py", 1, "from service.store import Store"))], []),
        },
    },
}


def make_repo(path):
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    def commit(files, msg):
        for name, text in files.items():
            p = path / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        subprocess.run(["git", "-C", str(path), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", msg], check=True)
        return subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    (path / ".gitignore").write_text(".development/runs/\n")
    base = commit(BASE_FILES, "base")
    head = commit(HEAD_FILES, "head: add cache")
    return base, head


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="rp-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.base, self.head = make_repo(self.repo)
        self.log = self.tmp / "agent.log"
        self.fixture = self.tmp / "fixture.json"
        self.write_fixture(FIXTURE)
        agent = self.tmp / "agent.sh"
        agent.write_text(f'#!/bin/sh\nexec "{sys.executable}" -B "{HERE / "fake_agent.py"}" "$@"\n')
        agent.chmod(0o755)
        self.agent = str(agent)
        os.environ["RP_FAKE_FIXTURE"] = str(self.fixture)
        os.environ["RP_FAKE_LOG"] = str(self.log)

    def write_fixture(self, f):
        self.fixture.write_text(json.dumps(f))

    def run_pipeline(self, run_id, *extra):
        out = StringIO()
        with redirect_stdout(out):
            code = pipeline.main(["run", "--root", str(self.repo), "--base", "main~1", "--head", "main",
                                  "--run-id", run_id, "--agent", self.agent, "--legacy-agent-selection", "--no-open", "--parallel", "2", *extra])
        return code, json.loads(out.getvalue()), rc.Run(self.repo, run_id)


class EvidenceTests(Base):
    def test_statuses(self):
        files = rc.RevisionFiles(self.repo, self.head)
        check = lambda e, hints=(): stages.check_evidence(files, e, hints)
        self.assertEqual(check({"file": "service/cache.py", "line": 1, "quote": "class Cache:"})["status"], "verified")
        r = check({"file": "service/app.py", "line": 4, "quote": "def handle(request):"})
        self.assertEqual((r["status"], r["line"]), ("relocated", 5))
        self.assertEqual(check({"file": "service/app.py", "line": 2, "quote": None})["status"], "located")
        r = check({"file": "package.json", "line": None, "quote": None}, ("is-odd",))
        self.assertEqual((r["status"], r["line"]), ("resolved", 5))
        for bad in ({"file": "service/nope.py", "line": 1, "quote": "x"},
                    {"file": "service/app.py", "line": 1, "quote": "import redis"},
                    {"file": "../etc/passwd", "line": 1, "quote": "x"},
                    {"file": "service/app.py", "line": 99, "quote": None}):
            self.assertEqual(check(bad)["status"], "invalid", bad)

    def test_evidence_is_checked_at_its_own_revision(self):
        base = rc.RevisionFiles(self.repo, self.base)
        # cache.py exists only at head.
        self.assertEqual(stages.check_evidence(base, {"file": "service/cache.py", "line": 1, "quote": "class Cache:"})["status"],
                         "invalid")

    def test_dropped_entities_take_their_relationships(self):
        sides = copy.deepcopy(FIXTURE["extractions"]["request-flow"])
        files = {"base": rc.RevisionFiles(self.repo, self.base), "head": rc.RevisionFiles(self.repo, self.head)}
        valid, report = stages.validate_evidence(sides, files)
        self.assertEqual(sorted(e["id"] for e in valid["head"]["entities"]), ["class:Cache", "class:Store", "fn:handle"])
        self.assertNotIn("uses:handle->redis", [r["id"] for r in valid["head"]["relationships"]])
        reasons = {d["id"]: d["reason"] for d in report["head"]["dropped"]}
        self.assertIn("quote not found", reasons["class:Redis"])
        self.assertIn("dangling", reasons["uses:handle->redis"])


class SelectionTests(Base):
    def validate(self, projections, catalog=()):
        return stages.validate_selection({"changeSummary": "", "projections": projections, "rejected": []},
                                         changed_paths=["service/app.py", "service/cache.py"],
                                         base_files={"service/app.py", "worker/main.go"},
                                         head_files={"service/app.py", "service/cache.py", "worker/main.go"},
                                         catalog=list(catalog))

    def test_rules(self):
        catalog = [{"id": "workspace-dependencies", "requiresTrust": False}, {"id": "command-output", "requiresTrust": True}]
        s = self.validate(copy.deepcopy(FIXTURE["selection"]["projections"]), catalog)
        kept = [p["id"] for p in s["projections"]]
        self.assertEqual(kept, ["request-flow", "broken", "hallucinated", "worker-context", "app-imports", "cache-only"])
        self.assertEqual([d["id"] for d in s["droppedByValidation"] if "more than" in " ".join(d["problems"])], ["deps"])
        dropped = {d["id"]: " ".join(d["problems"]) for d in s["droppedByValidation"]}
        self.assertIn("--trust", dropped["danger"])
        self.assertIn("platform split", dropped["ios-only"])

    def test_rejects_unanchored_and_redundant(self):
        s = self.validate([semantic("a", ["worker"]), semantic("b", ["nowhere"]),
                           semantic("c", ["service"]), semantic("d", ["service"]),
                           semantic("e", ["worker"], focus="context")], [])
        dropped = {d["id"]: " ".join(d["problems"]) for d in s["droppedByValidation"]}
        self.assertIn("no path covers a changed file", dropped["a"])
        self.assertIn("exists at neither revision", dropped["b"])
        self.assertIn("redundant", dropped["d"])
        self.assertIn("unchangedRationale", dropped["e"])
        self.assertEqual([p["id"] for p in s["projections"]], ["c"])

    def test_none_valid_is_an_error(self):
        with self.assertRaises(rc.Invalid):
            self.validate([semantic("b", ["nowhere"])])


class ReportNotesTests(unittest.TestCase):
    def test_notes_accept_legacy_string_and_list(self):
        notes = {"stages": {"extract": {"notes": "I didn't read the base copy."},
                            "compare": {"notes": ["First", "Second"]},
                            "view": {"notes": None}}}
        self.assertEqual(list(render._stage_notes(notes)), [
            ("extract", "I didn't read the base copy."),
            ("compare", "First"), ("compare", "Second")])

    def test_selection_rationale(self):
        selection = {"projections": [], "rejected": [{"candidate": "File tree", "reason": "No value"}]}
        defs = {"example": {"title": "Example", "purpose": "Why this helps <review>", "source": "semantic",
                            "schema": "dag/v0"}}
        html = render._selection_rationale(selection, defs)
        self.assertIn("Why these projections?", html)
        self.assertIn("Why this helps &lt;review&gt;", html)
        self.assertIn("Directed flow and decisions", html)
        self.assertIn("No value", html)


class LayoutTests(unittest.TestCase):
    def test_deterministic_and_cycle_safe(self):
        nodes = [{"id": x, "label": x, "kind": "k"} for x in "abcd"]
        edges = [("a", "b"), ("b", "c"), ("c", "a"), ("a", "d")]
        one, two = render.layout(nodes, edges), render.layout(list(reversed(nodes)), list(reversed(edges)))
        self.assertEqual(one, two)
        self.assertEqual(len(one[0]), 4)


@unittest.skipUnless(HAVE_CLI, "pinned projections CLI not installed")
class AdapterTests(unittest.TestCase):
    def test_doctor_and_compare(self):
        a = Adapter(CLI)
        self.assertEqual(a.doctor()["roundTrip"], "ok")
        self.assertTrue(any(c["id"] == "workspace-dependencies" for c in a.extractor_catalog()))

    def test_version_pin_enforced(self):
        with tempfile.TemporaryDirectory() as d:
            fake = pathlib.Path(d, "projections")
            fake.write_text("#!/bin/sh\necho projections 0.4.0\n")
            fake.chmod(0o755)
            with self.assertRaisesRegex(AdapterError, "pinned to 0.5.0"):
                Adapter(fake).check_version()

    def test_upstream_rejects_invalid_extraction(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d, "x.json")
            p.write_text(json.dumps({"protocolVersion": 0, "schema": "graph/v0", "entities": [],
                                     "relationships": [{"id": "r", "kind": "k", "from": "a", "to": "b"}]}))
            with self.assertRaises(AdapterError):
                Adapter(CLI).validate_extraction(p)


class PipelineTests(Base):
    def assert_repo_untouched(self):
        status = subprocess.run(["git", "-C", str(self.repo), "status", "--porcelain"], capture_output=True, text=True).stdout
        self.assertEqual(status, "")
        self.assertEqual(rc.resolve(self.repo, "main"), self.head)

    def statuses(self, run):
        return {p.parent.name: rc.read(p) for p in run.path("projections").glob("*/status.json")}

    @unittest.skipUnless(HAVE_CLI, "pinned projections CLI not installed")
    def test_end_to_end_with_failure_isolation(self):
        code, summary, run = self.run_pipeline("e2e", "--cli", str(CLI), "--max-projections", "7")
        self.assertEqual(code, 0, summary)
        self.assertEqual(summary["reportValidation"], "passed")
        st = self.statuses(run)
        self.assertEqual((st["broken"]["status"], st["broken"]["failedStage"]), ("failed", "extract"))
        self.assertEqual((st["hallucinated"]["status"], st["hallucinated"]["failedStage"]), ("failed", "evidence"))
        self.assertEqual(st["request-flow"]["status"], "degraded")  # Redis discarded
        self.assertEqual(st["worker-context"]["status"], "ok")
        self.assertEqual(st["deps"]["status"], "ok", st["deps"])
        self.assertEqual(st["cache-only"]["status"], "ok", st["cache-only"])
        base_doc = rc.read(run.projection_dir("cache-only") / "base.extraction.json")
        self.assertEqual((base_doc["presence"], base_doc["missingInputs"]), ("absent", ["service/cache.py"]))
        self.assertEqual(rc.read(run.projection_dir("cache-only") / "view.json")["counts"]["added"], 1)
        view = rc.read(run.projection_dir("request-flow") / "view.json")
        self.assertEqual(view["comparator"], "default")
        self.assertEqual(view["visual"]["kind"], "diagram")
        status = {x["id"]: x["status"] for x in view["entities"] + view["relationships"]}
        self.assertEqual(status, {"class:Cache": "added", "class:Store": "unchanged", "fn:handle": "unchanged",
                                  "uses:handle->store": "removed", "uses:handle->cache": "added",
                                  "delegates:cache->store": "added"})
        handle = next(x for x in view["entities"] if x["id"] == "fn:handle")
        self.assertEqual({(s["side"], s["revision"], s["file"], s["line"], s["status"]) for s in handle["sources"]},
                         {("base", self.base, "service/app.py", 4, "verified"),
                          ("head", self.head, "service/app.py", 5, "relocated")})
        delegates = next(x for x in view["relationships"] if x["id"] == "delegates:cache->store")
        self.assertEqual(delegates["basis"], "interpretation")
        self.assertTrue(delegates["rationale"])
        self.assertEqual(rc.read(run.projection_dir("app-imports") / "view.json")["visual"]["reason"], "unchanged")
        self.assertEqual(rc.read(run.projection_dir("worker-context") / "view.json")["visual"]["kind"], "diagram")
        deps = rc.read(run.projection_dir("deps") / "view.json")
        self.assertIn("added", {x["status"] for x in deps["entities"] + deps["relationships"]})
        html = run.path("report", "report.html").read_text()
        self.assertIn('data-failed-stage="extract"', html)
        self.assertIn('data-failed-stage="evidence"', html)
        self.assertIn('data-visual="unchanged"', html)
        self.assertNotIn("http://", html.split('<script type="application/json"')[0].replace("http://www.w3.org", ""))
        self.assertTrue(str(run.dir).startswith(str(self.repo.resolve() / ".development/runs")))
        self.assert_repo_untouched()
        if HAVE_NODE:
            r = subprocess.run(["node", str(HERE / "test_navigation.mjs"), str(run.path("report", "report.html")),
                                str(self.repo), "--all"], capture_output=True, text=True, timeout=180)
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            result = json.loads(r.stdout.strip().splitlines()[-1])
            if result["status"] != "skipped":
                self.assertEqual(result["status"], "passed")
                self.assertGreaterEqual(result["edges"], 3)
                self.assertGreaterEqual(result["nodes"], 4)

    def test_fresh_isolated_sessions(self):
        code, summary, run = self.run_pipeline("fresh", "--no-adapter")
        calls = [json.loads(l) for l in self.log.read_text().splitlines()]
        self.assertGreaterEqual(len(calls), 4)
        sessions = [c["argv"][c["argv"].index("--session-id") + 1] for c in calls]
        self.assertEqual(len(set(sessions)), len(sessions))
        for c in calls:
            a = c["argv"]
            self.assertIn("--no-session-persistence", a)
            self.assertEqual(a[a.index("--tools") + 1], "Read,Grep,Glob")
            self.assertIn("Bash", a[a.index("--disallowedTools") + 1])
            self.assertEqual(c["autoMemoryDisabled"], "1")
        selection_prompt = calls[0]["prompt"]
        for c in calls[1:]:
            if "SOURCE AND DRAFT:" in c["prompt"] or "ORIGINAL:" in c["prompt"]:
                continue
            self.assertNotIn("Select the projections", c["prompt"])
            self.assertNotIn(FIXTURE["selection"]["changeSummary"], c["prompt"])
        self.assertIn("service/cache.py", selection_prompt)

    def test_without_adapter_falls_back_and_continues(self):
        code, summary, run = self.run_pipeline("noadapter", "--no-adapter")
        self.assertEqual(code, 0, summary)
        st = self.statuses(run)
        self.assertEqual(st["request-flow"]["stages"]["compare"]["status"], "degraded")
        self.assertEqual(st["request-flow"]["stages"]["compare"]["comparator"], "local-fallback")
        self.assertNotIn("deps", st)  # unknown built-in without a catalog: dropped by validation
        view = rc.read(run.projection_dir("request-flow") / "view.json")
        self.assertEqual({x["id"]: x["status"] for x in view["relationships"]}["uses:handle->cache"], "added")
        self.assertIn("local ID-matching fallback", run.path("report", "report.html").read_text())
        self.assert_repo_untouched()

    def test_selection_failure_still_reports(self):
        f = copy.deepcopy(FIXTURE)
        f["selection"] = "fail"
        self.write_fixture(f)
        code, summary, run = self.run_pipeline("selfail", "--no-adapter")
        self.assertEqual(summary["steps"]["selection"], "failed")
        self.assertIn("Projection selection failed", run.path("report", "report.html").read_text())

    def test_editorial_and_showcase(self):
        code, summary, run = self.run_pipeline("editorial", "--no-adapter")
        self.assertEqual(code, 0)
        self.assertEqual(summary["steps"]["editorial"], "ok")
        self.assertTrue(run.path("editorial", "approved.json").exists())
        original = rc.read(run.path("selection", "selection.json"))
        draft = rc.read(run.path("editorial", "approved.json"))["draft"]
        changed = copy.deepcopy(draft)
        changed["reasons"][0]["id"] = "fabricated"
        with self.assertRaises(rc.Invalid):
            editorial.validate(changed, original, editorial.notes_for(run, original))
        evidence = ev("service/cache.py", 1, "class Cache:")
        view = {"kind": "decision-table", "title": "Conditions", "purpose": "Compare conditions",
                "columns": ["Action"], "rows": [{"cells": ["Cache"], "evidence": evidence}]}
        doc = {"revision": self.head, "views": [view]}
        self.assertEqual(len(showcase.build(run, doc)), 1)
        bad = copy.deepcopy(doc)
        bad["views"][0]["rows"][0]["evidence"][0]["quote"] = "class Imaginary:"
        with self.assertRaises(rc.Invalid):
            showcase.build(run, bad)
        config = self.tmp / "lab.json"
        rc.save(config, doc)
        showcase.install(run, config)
        html = render.render(run)
        self.assertIn("Representation laboratory", html.read_text())
        self.assertIn('class="review-question"', html.read_text())
        self.assertIn("What changed in this model?", html.read_text())
        self.assertEqual(render.validate_report(run, html)["experimentalItems"], 1)
        self.assert_repo_untouched()

    def test_report_validation_detects_a_wrong_excerpt(self):
        code, summary, run = self.run_pipeline("tamper", "--no-adapter")
        html = run.path("report", "report.html")
        text = html.read_text()
        html.write_text(text.replace("class Cache:", "class Cash:"))
        result = render.validate_report(run, html)
        self.assertEqual(result["status"], "failed")
        self.assertIn("excerpt does not match", " ".join(result["problems"]))

    def test_refuses_to_overwrite_a_run(self):
        self.run_pipeline("once", "--no-adapter")
        code, summary, _ = self.run_pipeline("once", "--no-adapter")
        self.assertEqual(code, 2)
        self.assertIn("already exists", summary["error"])


if __name__ == "__main__":
    unittest.main()
