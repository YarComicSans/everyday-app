"""Regression tests for verbatim PRS citation anchoring."""

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import relevance  # noqa: E402
from rp_common import RevisionFiles  # noqa: E402


class PRSCitationTests(unittest.TestCase):
    def setUp(self):
        self.path = "watch.ts"
        self.sha = "a" * 40
        self.quote = "    player.pause();"
        self.source = [f"line {number}" for number in range(1, 26)]
        self.source[7:10] = [self.quote, "    player.volume = 1;", "    return;"]
        self.files = Mock(spec=RevisionFiles)
        self.files.sha = self.sha
        self.files.lines.side_effect = lambda path: self.source if path == self.path else None
        self.revisions = {"head": self.files}

    def citation(self, **changes):
        return {"side": "head", "revision": self.sha, "file": self.path,
                "line": 8, "quote": self.quote, **changes}

    def check(self, **changes):
        refs, rejected = relevance.evidence({"evidence": [self.citation(**changes)]}, self.revisions)
        self.assertEqual(rejected, 1 - len(refs))
        return refs[0] if refs else None

    def test_exact_span_takes_precedence_even_if_quote_repeats(self):
        self.source[19] = self.quote
        self.assertEqual(self.check(), {**self.citation(), "endLine": None, "status": "verified"})

    def test_wrong_revision_is_rejected_before_file_lookup(self):
        self.assertIsNone(self.check(revision="b" * 40, line=7))
        self.files.lines.assert_not_called()

    def test_unique_shift_at_limit_preserves_original_single_line(self):
        original = self.citation(line=13)
        checked = self.check(line=13)
        self.assertEqual((checked["line"], checked["endLine"]), (8, None))
        self.assertEqual((checked["originalLine"], checked["originalEndLine"]), (13, None))
        self.assertEqual(checked["status"], "relocated")
        self.assertIn("occurs once", checked["correctionReason"])
        self.assertEqual(checked["quote"], self.quote)
        self.assertIsNone(relevance.exact_citation(original, self.revisions))

    def test_unique_multiline_shift_preserves_original_span(self):
        quote = "\n".join(self.source[7:10])
        checked = self.check(line=6, endLine=8, quote=quote)
        self.assertEqual((checked["line"], checked["endLine"]), (8, 10))
        self.assertEqual((checked["originalLine"], checked["originalEndLine"]), (6, 8))
        self.assertEqual(checked["status"], "relocated")

    def test_repeated_quote_is_rejected_even_if_only_one_match_is_nearby(self):
        self.source[19] = self.quote
        self.assertIsNone(self.check(line=7))

    def test_overlapping_occurrences_are_ambiguous(self):
        self.source[7] = "aaaa"
        self.assertIsNone(self.check(line=7, quote="aaa"))

    def test_offset_limit_applies_to_both_endpoints(self):
        self.assertIsNone(self.check(line=14))
        self.assertIsNone(self.check(line=9, endLine=14))

    def test_wrong_quote_or_file_is_rejected(self):
        self.assertIsNone(self.check(line=7, quote="    player  .pause();"))
        self.assertIsNone(self.check(line=7, quote="    player.play();"))
        self.assertIsNone(self.check(line=7, file="other.ts"))

    def test_invalid_ranges_are_rejected_before_relocation(self):
        for span in ({"line": 0}, {"line": True}, {"line": "7"}, {"line": 26},
                     {"line": 7, "endLine": 6}, {"line": 7, "endLine": 26},
                     {"line": 1, "endLine": 17}, {"line": 7, "endLine": None}):
            with self.subTest(span=span):
                self.assertIsNone(self.check(**span))

    def test_scoring_uses_relocated_evidence_and_leaves_ambiguous_criteria_unscored(self):
        cfg = relevance.config()
        judgment = {"reason": "Playback stops.", "evidence": [self.citation(line=7)]}
        raw = [{"dimension": "business-logic", "applicability": "applicable", **judgment,
                "criteria": {key: {**judgment, "value": 4} for key in cfg["weights"]}}]
        row = relevance.assess(raw, self.revisions, cfg)["dimensions"][0]
        self.assertEqual((row["score"], row["tier"]), (100, "essential"))
        self.assertEqual(row["criteria"]["risk"]["evidence"][0]["status"], "relocated")

        self.source[19] = self.source[8]
        raw[0]["criteria"]["risk"]["evidence"] = [self.citation(line=7, quote=self.source[8])]
        row = relevance.assess(raw, self.revisions, cfg)["dimensions"][0]
        self.assertIsNone(row["score"])
        self.assertIsNone(row["criteria"]["risk"]["value"])
        self.assertEqual(row["criteria"]["risk"]["invalidEvidence"], 1)


    def test_bounded_repair_changes_only_requested_evidence(self):
        import repair_prs
        from copy import deepcopy
        self.source[19] = self.quote
        cfg = relevance.config()
        judgment = {"reason": "Playback stops.", "evidence": [self.citation()]}
        raw = {"projections": [{"dimension": "business-logic"}],
               "assessments": [{"dimension": "business-logic", "applicability": "applicable",
                                **judgment, "criteria": {key: {**judgment, "value": 3}
                                                        for key in cfg["weights"]}}]}
        raw["assessments"][0]["criteria"]["risk"]["evidence"] = [self.citation(line=7)]
        original = deepcopy(raw)
        report = relevance.assess(raw["assessments"], self.revisions, cfg)
        jobs = repair_prs.pending(raw, report)
        self.assertEqual([(j["dimension"], j["criterion"]) for j in jobs], [("business-logic", "risk")])
        item = {"dimension": "business-logic", "criterion": "risk", "evidence": [self.citation()]}
        unchanged, applied = repair_prs.apply(raw, jobs, {"repairs": [item, item]}, self.revisions)
        self.assertEqual((unchanged, applied), (raw, []))
        repaired, applied = repair_prs.apply(raw, jobs, {"repairs": [{**item, "value": 0, "reason": "replace"}]}, self.revisions)
        self.assertEqual(len(applied), 1)
        self.assertEqual(raw, original)
        self.assertEqual(repaired["assessments"][0]["criteria"]["risk"]["value"], 3)
        self.assertEqual(repaired["assessments"][0]["criteria"]["risk"]["reason"], "Playback stops.")
        self.assertEqual(relevance.assess(repaired["assessments"], self.revisions, cfg)["dimensions"][0]["score"], 75)
