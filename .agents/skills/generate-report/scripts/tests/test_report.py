"""Offline synthetic tests, no app, device, browser or model needed."""

import copy, json, pathlib, sys, tempfile, subprocess, unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import report_common as rc
from prepare_semantic_review import semantic_packet


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name).resolve()
        self.p = self.root / ".development/runs/demo"
        self.p.mkdir(parents=True)
        self.out = self.root / "output"
        self.out.mkdir()
        (self.root / "task.md").write_text("# Export")
        self.a = SimpleNamespace(
            root=self.root, review_id="demo", output=self.out, decisions=None, fallback=True
        )
        inp = {
            "spec": "task.md",
            "specSha256": rc.digest(self.root / "task.md"),
            "platforms": ["web", "desktop"],
        }
        self.items = [{"id": "e1", "platform": "web"}, {"id": "e2", "platform": "desktop"}]
        self.claims = []

        def claim(cid, status, platform, reason="", evidence=None):
            self.claims.append(
                {
                    "id": cid,
                    "requirement": cid,
                    "text": "Behavior " + cid,
                    "platforms": [platform],
                    "results": {
                        platform: {
                            "status": status,
                            "evidence": evidence or [],
                            "note": "Observation",
                            "reason": reason,
                        }
                    },
                }
            )

        claim("a", "passed", "web", evidence=["e1"])
        claim("b", "failed", "desktop", "Observed mismatch", ["e2"])
        claim("c", "not_verified", "desktop", "physical_device: hardware needed")
        claim("d", "not_verified", "web", "declared_limitation: accepted scope")
        claim("e", "inconclusive", "web", "Capture incomplete", ["e1"])
        claim("f", "not_verified", "web", "out_of_scope: not exercised")
        reviewer = {"independent": True}
        rc.save(self.p / "claims.json", {"claims": self.claims, "reviewer": reviewer})
        rc.save(
            self.p / "evidence-index.json",
            {"schemaVersion": 1, "kind": "evidence-index", "input": inp, "items": self.items},
        )
        self.r = {
            "schemaVersion": 1,
            "kind": "evidence-review",
            "input": inp,
            "reviewer": reviewer,
            "indexSha256": rc.digest(self.p / "evidence-index.json"),
            "claimsSha256": rc.digest(self.p / "claims.json"),
            "claims": self.claims,
            "requirements": [],
            "counts": {"requirements": dict.fromkeys(rc.OUTCOMES, 0), "claims": {}},
            "featurePassed": False,
            "followUps": [
                {
                    "claim": "c",
                    "capability": "physical_device",
                    "objective": "Connect hardware and check export.",
                },
                {"claim": "d", "capability": "audio_capture", "objective": "Measure audio."},
                {"claim": "e", "capability": "ui_interaction", "objective": "Capture again."},
            ],
        }
        for c in self.claims:
            k = c["platforms"][0]
            s = c["results"][k]["status"]
            self.r["requirements"].append(
                {
                    "id": c["id"],
                    "excerpt": c["text"],
                    "claims": [c["id"]],
                    "platforms": {k: s},
                    "overall": s,
                }
            )
            self.r["counts"]["requirements"][s] += 1
            counts = self.r["counts"]["claims"].setdefault(
                k, dict.fromkeys([x for x in rc.OUTCOMES if x != "partial"], 0)
            )
            counts[s] += 1
        self.write()
        rc.save(self.out / "previews.json", [])

    def write(self):
        rc.save(self.p / "review.json", self.r)

    def decide(self, cid, platform, disposition, owner):
        self.a.decisions = self.root / "decisions.json"
        rc.save(
            self.a.decisions,
            {
                "schemaVersion": 1,
                "reviewSha256": rc.digest(self.p / "review.json"),
                "decisions": [
                    {
                        "claimId": cid,
                        "platform": platform,
                        "disposition": disposition,
                        "owner": owner,
                        "note": "Confirmed decision",
                        "source": "test",
                        "date": "2026-01-01",
                    }
                ],
            },
        )

    def src(self):
        return rc.sources(self.a)

    def groups(self):
        _, _, r, _, cs, pairs, d = self.src()
        return rc.handoff(r, cs, pairs, d)

    def test_valid_source(self):
        self.assertEqual(len(self.src()[5]), 6)

    def test_stale_spec(self):
        (self.root / "task.md").write_text("changed")
        with self.assertRaisesRegex(ValueError, "Stale specification"):
            self.src()

    def test_stale_index(self):
        (self.p / "evidence-index.json").write_text("{}")
        with self.assertRaises((ValueError, KeyError)):
            self.src()

    def test_changed_finalized_claim(self):
        self.r["claims"][0]["text"] = "Changed"
        self.write()
        with self.assertRaisesRegex(ValueError, "Finalized claims"):
            self.src()

    def test_wrong_rollup(self):
        self.r["requirements"][0]["overall"] = "failed"
        self.write()
        with self.assertRaisesRegex(ValueError, "roll-up"):
            self.src()

    def test_wrong_count(self):
        self.r["counts"]["requirements"]["passed"] = 99
        self.write()
        with self.assertRaisesRegex(ValueError, "count mismatch"):
            self.src()

    def test_missing_platform_count(self):
        del self.r["counts"]["claims"]["web"]
        self.write()
        with self.assertRaisesRegex(ValueError, "Platform count"):
            self.src()

    def test_duplicate_requirement(self):
        self.r["requirements"].append(self.r["requirements"][0])
        self.write()
        with self.assertRaisesRegex(ValueError, "Duplicate requirement"):
            self.src()

    def test_manual_and_decision_visible(self):
        g = self.groups()
        self.assertEqual([x["claimId"] for x in g["manual"]], ["c"])
        self.assertEqual([x["claimId"] for x in g["decision"]], ["b"])
        src = self.src()
        h = rc.render(self.a, src, rc.fallback(src), {})
        self.assertIn("Manual verification needed", h)
        self.assertIn("Verify on a physical device: Behavior c", h.split("Review outcome")[0])

    def test_manual_action_uses_claim_not_cross_reference(self):
        self.r["followUps"][0]["objective"] = "Same run as other; test web too."
        self.write()
        src = self.src()
        actions = rc.handoff_actions(self.groups(), "manual")
        self.assertEqual(actions[0]["refs"], [["c", "desktop"]])
        self.assertEqual(actions[0]["text"], "Verify on a physical device: Behavior c")
        html = rc.render(self.a, src, rc.fallback(src), {})
        attention = html.split('id="human-attention"')[1].split("</section>")[0]
        self.assertNotIn("Same run", attention)
        self.assertIn("Same run as other; test web too.", html)

    def test_identical_followups_share_one_visible_objective(self):
        objective = "Collect the test results."
        self.r["followUps"].append(
            {"claim": "f", "capability": "unit_tests", "objective": objective}
        )
        self.r["followUps"][2] = {"claim": "e", "capability": "unit_tests", "objective": objective}
        self.write()
        src = self.src()
        actions = rc.handoff_actions(self.groups(), "automation")
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0]["refs"], [["e", "web"], ["f", "web"]])
        html = rc.render(self.a, src, rc.fallback(src), {})
        self.assertEqual(html.count("<span>" + objective + "</span>"), 1)
        self.assertEqual(html.count('data-objective="' + objective + '"'), 2)
        self.assertEqual(html.count(">" + objective + "<"), 1)
        self.assertIn('href="#followup-3"', html)

    def test_failed_claim_with_device_followup_needs_decision(self):
        self.r["followUps"].append(
            {
                "claim": "b",
                "capability": "physical_device",
                "objective": "Check the defect on hardware.",
            }
        )
        self.write()
        g = self.groups()
        self.assertEqual([x["claimId"] for x in g["decision"]], ["b"])
        self.assertEqual([x["claimId"] for x in g["manual"]], ["c"])
        src = self.src()
        h = rc.render(self.a, src, rc.fallback(src), {})
        attention = h.split('id="human-attention"')[1].split("</section>")[0]
        self.assertIn("Decisions needed", attention)
        self.assertIn("Behavior b", attention)
        self.assertNotIn("Check the defect on hardware.", attention)
        self.decide("b", "desktop", "accepted", "none")
        g = self.groups()
        self.assertNotIn("decision", g)
        self.assertEqual(g["accepted"][0]["status"], "failed")
        self.assertEqual([x["claimId"] for x in g["manual"]], ["c"])

    def test_accepted_failure_not_action(self):
        self.decide("b", "desktop", "accepted", "none")
        g = self.groups()
        self.assertNotIn("decision", g)
        self.assertEqual(g["accepted"][0]["status"], "failed")

    def test_declared_limitation_deferred(self):
        self.assertEqual(self.groups()["deferred"][0]["claimId"], "d")

    def test_automation_not_manual(self):
        self.assertEqual(self.groups()["automation"][0]["claimId"], "e")

    def test_unknown_remains_unassigned(self):
        self.assertEqual(self.groups()["unassigned"][0]["claimId"], "f")

    def test_explicit_deferral_overrides_manual(self):
        self.decide("c", "desktop", "deferred", "none")
        self.assertNotIn("manual", self.groups())

    def test_explicit_human_assignment(self):
        self.decide("e", "web", "action_required", "human")
        self.assertEqual(self.groups()["assigned_human"][0]["claimId"], "e")

    def test_decision_on_passed_rejected(self):
        self.decide("a", "web", "accepted", "none")
        with self.assertRaisesRegex(ValueError, "Invalid decision target"):
            self.src()

    def test_invalid_owner_rejected(self):
        self.decide("c", "desktop", "accepted", "human")
        with self.assertRaisesRegex(ValueError, "Invalid decision/owner"):
            self.src()

    def test_stale_decision(self):
        self.decide("b", "desktop", "accepted", "none")
        self.r["extra"] = 1
        self.write()
        with self.assertRaisesRegex(ValueError, "Stale decisions"):
            self.src()

    def test_preview_original_digest(self):
        f = self.root / "image.png"
        f.write_bytes(b"fake")
        with self.assertRaisesRegex(ValueError, "Original evidence hash"):
            rc.preview(self.root, {"path": "image.png", "sha256": "wrong"})

    def test_preview_no_tool(self):
        f = self.root / "image.png"
        f.write_bytes(b"fake")
        with patch("report_common.shutil.which", return_value=None):
            self.assertIsNone(rc.preview(self.root, {"path": "image.png", "sha256": rc.digest(f)}))

    def test_preview_size(self):
        f = self.root / "image.png"
        f.write_bytes(b"fake")

        def fake_run(args, **kw):
            pathlib.Path(args[-1]).write_bytes(b"x" * (350 * 1024 + 1))

        with patch("report_common.shutil.which", return_value="sips"), patch(
            "report_common.subprocess.run", side_effect=fake_run
        ):
            self.assertIsNone(rc.preview(self.root, {"path": "image.png", "sha256": rc.digest(f)}))

    def test_preview_path_traversal(self):
        rc.save(self.out / "previews.json", [{"id": "e1", "file": "../task.md"}])
        with self.assertRaisesRegex(ValueError, "outside output"):
            rc.prepared(self.a, self.src())

    def test_semantic_packet_only_referenced_notes(self):
        src = self.src()
        b = rc.fallback(src)
        data = json.loads(semantic_packet(src, b, "hash"))
        self.assertEqual(len(data["observations"]), 1)
        self.assertEqual(data["reportSha256"], "hash")
        self.assertIn("manual", data["handoff"])

    def test_semantic_packet_preserves_evidence_kind(self):
        src = self.src()
        src[3]["e1"]["kind"] = "assertion-screenshot"
        data = json.loads(semantic_packet(src, rc.fallback(src), "hash"))
        self.assertEqual(
            data["observations"][0]["evidence"], [{"id": "e1", "kind": "assertion-screenshot"}]
        )

    def test_semantic_packet_over_budget(self):
        src = self.src()
        b = rc.fallback(src)
        b["outcome"]["text"] = "x" * 25000
        with self.assertRaisesRegex(ValueError, "exceeds"):
            semantic_packet(src, b, "hash")

    def run_script(self, name):
        return subprocess.run(
            [
                sys.executable,
                str(pathlib.Path(rc.__file__).with_name(name)),
                "--root",
                str(self.root),
                "--review-id",
                "demo",
                "--output",
                str(self.out),
                "--fallback",
            ],
            capture_output=True,
            text=True,
        )

    def test_validator_valid_and_tampered(self):
        x = self.run_script("render_report.py")
        self.assertEqual(x.returncode, 0, x.stderr)
        x = self.run_script("validate_report.py")
        self.assertEqual(x.returncode, 0, x.stderr)
        f = self.out / "report.html"
        f.write_text(f.read_text().replace("Review not passed", "Review passed", 1))
        x = self.run_script("validate_report.py")
        self.assertNotEqual(x.returncode, 0)
        self.assertIn("HTML differs", x.stderr)


if __name__ == "__main__":
    unittest.main()
