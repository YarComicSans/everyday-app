import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import briefing as b
import visual_briefing as v
import test_briefing as fixtures
from test_briefing import SPEC, SOURCE, DRAFT, YES, NO

PLAN={"problem":"Before","outcome":"After","overview_refs":[{"section":0,"item":0}],
      "sections":[{"title":"Selection","layout":"wireflow","items":[
          {"label":"Select Off","text":"Sheet closes.","refs":[{"section":0,"item":0}],
           "elements":[{"kind":"option","label":"Off","value":"","state":"checked"}]}]}]}

class VisualTests(unittest.TestCase):
    mock_worker=fixtures.BriefingTests.mock_worker
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
    def approved(self):
        prior=self.root/"prior"
        with patch.object(b,"worker",side_effect=self.mock_worker([DRAFT,YES])):
            b.build(SPEC,prior,True,source=SOURCE)
        return prior
    def test_references_and_typed_elements(self):
        self.assertEqual(v.validate_plan(PLAN,DRAFT),PLAN)
        bad=copy.deepcopy(PLAN);bad["sections"][0]["items"][0]["refs"][0]["item"]=99
        with self.assertRaises(ValueError):v.validate_plan(bad,DRAFT)
        bad=copy.deepcopy(PLAN);bad["sections"][0]["layout"]="timeline"
        with self.assertRaises(ValueError):v.validate_plan(bad,DRAFT)
    def test_approved_visual_preserves_full_content(self):
        prior=self.approved();out=self.root/"visual"
        with patch.object(b,"worker",side_effect=self.mock_worker([PLAN,YES])):
            r=v.enhance(prior,out,SPEC,SOURCE)
        self.assertEqual(r["status"],"complete")
        self.assertEqual(b.verify(out,SPEC,SOURCE),r)
        self.assertEqual(b.read(out/"briefing.json"),DRAFT)
        html=(out/"report.html").read_text()
        self.assertIn('class="ui-option"',html);self.assertIn('<details class="detail-group">',html)
        self.assertIn(DRAFT["sections"][0]["items"][0]["text"],html)
        self.assertNotIn("<details open",html)
        (out/"visual.json").write_text("{}")
        with self.assertRaises(ValueError):b.verify(out,SPEC,SOURCE)
    def test_rejected_visual_uses_approved_original(self):
        prior=self.approved();out=self.root/"visual"
        with patch.object(b,"worker",side_effect=self.mock_worker([PLAN,NO])):
            r=v.enhance(prior,out,SPEC,SOURCE)
        self.assertEqual(r["status"],"partial")
        self.assertFalse((out/"visual.json").exists())
        self.assertEqual((out/"report.html").read_bytes(),(prior/"report.html").read_bytes())
        self.assertEqual(b.verify(out,SPEC,SOURCE),r)
    def test_explicit_plan_still_requires_independent_audit(self):
        prior=self.approved();out=self.root/"visual";plan=self.root/"plan.json";b.write(plan,PLAN)
        with patch.object(b,"worker",side_effect=self.mock_worker([YES])):
            r=v.enhance(prior,out,SPEC,SOURCE,plan_file=plan)
        self.assertEqual(r["status"],"complete");self.assertIn("audit",r);self.assertNotIn("writer",r)
        self.assertEqual(b.verify(out,SPEC,SOURCE),r)
    def test_canonical_build_generates_visual_layer(self):
        out=self.root/"fresh"
        with patch.object(b,"worker",side_effect=self.mock_worker([DRAFT,YES,PLAN,YES])):
            r=v.build(SPEC,out,True,None,SOURCE)
        self.assertEqual(r["version"],4);self.assertEqual(r["status"],"complete")
        self.assertEqual(b.verify(out,SPEC,SOURCE),r)
    def test_renderer_escapes_model_text(self):
        plan=copy.deepcopy(PLAN);plan["problem"]="<script>alert(1)</script>"
        self.assertNotIn("<script>alert",v.render(DRAFT,plan))
        self.assertIn("&lt;script&gt;",v.render(DRAFT,plan))

if __name__=="__main__":unittest.main()
