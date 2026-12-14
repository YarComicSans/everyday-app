"""End-to-end tests using disposable Git repositories under .development/runs."""
import base64
import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
CLI = HERE.parent / "scripts/review_assets.py"
OUTPUT = HERE.parents[3] / ".development/runs"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aJQAAAABJRU5ErkJggg==")
# Small EBML header with a WebM doctype. It deliberately has no video metadata.
WEBM_HEADER = bytes.fromhex("1a45dfa3874282847765626d")


class AssetsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="review-assets-test-", dir=OUTPUT))
        self.keep = os.environ.get("REVIEW_ASSETS_KEEP_FIXTURES") == "1"
        if not self.keep:
            self.addCleanup(shutil.rmtree, self.root)
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.root, *args], text=True).strip()

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "fixture", "--allow-empty")
        return self.git("rev-parse", "HEAD")

    def put(self, path, data):
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data.encode() if isinstance(data, str) else data)
        return path

    def put_json(self, path, value):
        return self.put(path, json.dumps(value, indent=2))

    def run_cli(self, mode, run_id="review", *args, expect=0):
        command = [str(CLI), mode, "--root", str(self.root), "--run-id", run_id, *map(str, args)]
        result = subprocess.run(command, text=True, capture_output=True)
        self.assertEqual(result.returncode, expect, result.stdout + result.stderr)
        return json.loads(result.stdout if expect == 0 else result.stderr)

    def revisions(self, base, head):
        return "--base", base, "--head", head, "--no-optional-tools"

    def output(self, run_id="review"):
        return self.root / ".development/runs" / run_id

    def evidence(self, run_id="review"):
        return json.loads((self.output(run_id) / "evidence.json").read_text())

    def manifest(self, items):
        return self.put_json("manifest.json", {"version": 1, "assets": items})

    def media(self):
        self.put("captures/before.png", PNG)
        self.put("captures/after.png", PNG)
        self.put("captures/demo.webm", WEBM_HEADER)
        return self.manifest([
            {"id": "before", "path": "captures/before.png", "role": "before", "source": "Fixture",
             "pair_id": "screen", "platform": "iOS", "locale": "en", "sha256": hashlib.sha256(PNG).hexdigest()},
            {"id": "after", "path": "captures/after.png", "role": "after", "source": "Fixture <img src=x onerror=alert(1)>",
             "caption": "</script><script>globalThis.injected=true</script>",
             "pair_id": "screen", "platform": "iOS", "locale": "en"},
            {"id": "demo", "path": "captures/demo.webm", "role": "demo", "source": "Fixture",
             "platform": "Android", "locale": "fr"},
        ])

    def test_empty_and_no_overwrite(self):
        rev = self.commit()
        result = self.run_cli("run", "empty", *self.revisions(rev, rev))
        self.assertEqual(result["counts"]["changed_paths"], 0)
        self.assertEqual(result["visual_status"], "unavailable")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(self.run_cli("validate", "empty"), result)
        digest = result["report_sha256"]
        self.run_cli("run", "empty", *self.revisions(rev, rev), expect=2)
        self.assertEqual(self.run_cli("validate", "empty")["report_sha256"], digest)
        self.run_cli("publish", "empty", expect=2)
        self.run_cli("run", "bad-revision", *self.revisions("HEAD", rev), expect=2)
        self.assertTrue((self.output("bad-revision") / "blocked.json").is_file())

    def test_pinned_strings_renames_binary_and_malformed_locale(self):
        self.put("src/locales/en.json", '{\n "dialog": {"greeting": "Hello %1$s, {count, number}", "gone": "Gone"},\n "stable": "Same"\n}')
        self.put("src/locales/fr.json", '{"dialog": {"greeting": "Bonjour"}}')
        self.put("src/labels.tsx", '<Text accessibilityLabel="Old label">Old title</Text>\n'
                 '// <Text>Fake text</Text>\nconst route = "route-string";\n')
        self.put("images/gone.png", PNG)
        self.put("images/old.svg", '<svg width="10"/>')
        self.put("images/changed.woff2", b"wOF2\x00\x01")
        base = self.commit()
        self.put("src/locales/en.json", '{\n "dialog": {"greeting": "Hello %1$d, {total, plural, one {one} other {many}}", "new": "Added"},\n "stable": "Same"\n}')
        self.put("src/locales/fr.json", '{"dialog": {"greeting": "one", "greeting": "two"}}')
        self.put("src/labels.tsx", '<Text accessibilityLabel="New label">New title</Text>\n'
                 '// <Text>Changed fake text</Text>\nconst route = "changed-route-string";\n')
        self.put("images/changed.woff2", b"wOF2\x00\x02")
        self.put("images/new.webp", b"deliberately invalid image")
        (self.root / "images/gone.png").unlink()
        self.git("mv", "images/old.svg", "images/new.svg")
        self.put("docs/spec.md", "Pinned spec\n")
        head = self.commit()
        self.put("docs/spec.md", "Worktree spec must be ignored\n")
        self.put("src/labels.tsx", "<Text>Working tree text</Text>")
        self.run_cli("run", "pinned", *self.revisions(base, head), "--spec-path", "docs/spec.md")
        facts = self.evidence("pinned")
        self.assertEqual((self.output("pinned") / facts["spec"]["snapshot"]).read_text(), "Pinned spec\n")
        locale = {r["label"]: r for r in facts["text"] if r["basis"] == "locale"}
        change = locale["/dialog/greeting"]
        self.assertEqual(change["before"]["value"], "Hello %1$s, {count, number}")
        self.assertEqual(change["before"]["line"], 2)
        self.assertEqual(change["after"]["commit"], head)
        self.assertIn("printf:1:d", change["placeholder_change"]["after"])
        self.assertIn("brace:total,plural", change["placeholder_change"]["after"])
        self.assertEqual(locale["/dialog/gone"]["change"], "removed")
        self.assertEqual(locale["/dialog/new"]["change"], "added")
        self.assertNotIn("/stable", locale)
        self.assertTrue(any("fr.json" in gap for gap in facts["gaps"]))
        candidates = [row for row in facts["text"] if row["basis"] == "candidate"]
        values = {row["after"]["value"] for row in candidates if row["after"]}
        self.assertEqual(values, {'"New label"', "New title"})
        self.assertEqual({item["change"] for item in facts["git_assets"]}, {"renamed", "modified", "added", "removed"})
        renamed, = [item for item in facts["git_assets"] if item["change"] == "renamed"]
        self.assertEqual(renamed["before"]["sha256"], renamed["after"]["sha256"])
        binary, = [item for item in facts["git_assets"] if item["change"] == "modified"]
        self.assertNotEqual(binary["before"]["sha256"], binary["after"]["sha256"])

    def test_pairs_video_partial_and_offline_html(self):
        base = self.commit()
        self.put("src/locales/fr.json", '{"unsafe":"</td><img src=x onerror=alert(1)>"}')
        head = self.commit()
        manifest = self.media()
        result = self.run_cli("run", "interaction", *self.revisions(base, head), "--manifest", manifest)
        facts = self.evidence("interaction")
        self.assertEqual(result["counts"]["pairs"], 1)
        self.assertEqual(result["incomplete_video_metadata"], ["demo"])
        self.assertEqual(facts["pairs"]["screen"], {"before": "before", "after": "after"})
        self.assertEqual(facts["media"][0]["metadata"]["width"], 1)
        self.assertEqual(facts["media"][-1]["frames"], [])
        html = Path(result["report_path"]).read_text()
        self.assertNotIn("<img src=x onerror=alert", html)
        self.assertNotIn("<script>globalThis", html)
        self.assertIn("&lt;img src=x onerror=alert", html)
        self.assertIn("duration unavailable", html)
        self.run_cli("validate", "interaction")
        if self.keep:
            print(f"INTERACTION_REPORT={result['report_path']}")

    def test_manifest_rejects_unsafe_files_and_pairing(self):
        rev = self.commit()
        args = self.revisions(rev, rev)
        self.put("image.png", PNG)
        self.put("active.png", '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>')
        (self.root / "link.png").symlink_to(self.root / "image.png")
        for index, path in enumerate(("../image.png", "link.png", "active.png", "https://host/image.png")):
            result = self.run_cli("run", f"outside{index}", *args, "--manifest", self.manifest([
                {"id": "one", "path": path, "role": "before", "source": "Fixture"},
            ]), expect=2)
            self.assertEqual(result["status"], "blocked")
        for index, changes in enumerate(({"id": "../bad"}, {"pair_id": "missing"}, {"sha256": "0" * 64}, {"source": ""})):
            item = {"id": "one", "path": "image.png", "role": "before", "source": "Fixture", **changes}
            self.run_cli("run", f"badmedia{index}", *args, "--manifest", self.manifest([item]), expect=2)

    def test_external_spec_and_claim_gates(self):
        rev = self.commit()
        spec = self.put("supplied.md", "A visible label\nSecond line\n")
        manifest = self.media()
        self.run_cli("prepare", "claimed", *self.revisions(rev, rev), "--manifest", manifest,
                     "--spec-file", spec, "--spec-source", "Fixture handoff")
        run = self.output("claimed")
        facts = self.evidence("claimed")
        spec.write_text("Later edit")
        data = {"version": 1, "evidence_sha256": (run / "evidence.sha256").read_text().strip(),
                "reviewer": "viewer", "editor": "editor",
                "fidelity": {"reviewer": "checker", "decision": "approved", "reason": "Fixture validation"},
                "inspected": ["before", "after"], "claims": [
                    {"id": "seen", "kind": "observation", "text": "Fixture claim <script>unsafe</script>",
                     "evidence": [{"asset_id": "before", "box": [0, 0, 1, 1]}],
                     "spec": {"sha256": facts["spec"]["sha256"], "start": 1, "end": 1, "quote": "A visible label"}},
                    {"id": "read", "kind": "interpretation", "text": "Fixture interpretation",
                     "evidence": [{"asset_id": "after"}], "observations": ["seen"]}]}
        for mutate in (
            lambda d: d.update(evidence_sha256="f" * 64),
            lambda d: d["fidelity"].update(reviewer="viewer"),
            lambda d: d.update(inspected=["before", "demo"]),
            lambda d: d["claims"][0]["evidence"][0].update(box=[0, 0, 2, 1]),
            lambda d: d["claims"][0]["evidence"][0].update(asset_id="missing"),
            lambda d: d["claims"][0]["evidence"][0].update(frame_id=None),
            lambda d: (d["inspected"].append("demo"), d["claims"][0].update(evidence=[{"asset_id": "demo", "seconds": 1}])),
            lambda d: d["claims"][0]["spec"].update(quote="Later edit"),
            lambda d: d["claims"][1].update(observations=["read"]),
        ):
            invalid = copy.deepcopy(data)
            mutate(invalid)
            self.run_cli("publish", "claimed", "--claims", self.put_json("claims.json", invalid), expect=2)
            self.assertFalse((run / "publication").exists())
        result = self.run_cli("publish", "claimed", "--claims", self.put_json("claims.json", data))
        self.assertEqual(result["visual_status"], "partial")
        self.assertEqual(result["counts"]["claims"], 2)
        self.assertEqual(self.run_cli("validate", "claimed"), result)
        (run / facts["media"][0]["snapshot"]).write_bytes(b"corrupted")
        self.run_cli("validate", "claimed", expect=2)


if __name__ == "__main__":
    unittest.main()
