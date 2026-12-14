"""Canonical briefing contract and bounded repair tests (no external model calls)."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import briefing as b

SPEC="# Feature\n\nThe user selects Off.\nThe sheet closes.\n"
SOURCE={"kind":"git","revision":"a"*40,"path":"spec.md"}
DRAFT={"title":"Feature","sections":[{"title":"Selection","layout":"flow","items":[{"label":"Select Off","text":"The sheet closes.","evidence":[{"start":3,"end":4,"quote":"The user selects Off.\nThe sheet closes."}]}]}]}
YES={"approved":True,"reason":"Faithful","omissions":[]}
NO={"approved":False,"reason":"Fix order","omissions":["State the result with the action."]}

class BriefingTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder=Path(self.tmp.name)/"context"

    def mock_worker(self, responses):
        answers=iter(responses)
        def fake(exe,folder,name,prompt,schema):
            raw=next(answers)
            sid="test-"+name
            files=[]
            for suffix,data in ((".prompt.txt",prompt),(".schema.json",json.dumps(schema)),(".stdout",json.dumps({"type":"thread.started","thread_id":sid})+"\n"),(".stderr","")):
                p=folder/(name+suffix);p.write_text(data);files.append(b.record(folder,p))
            output=folder/(name+".json");b.write(output,raw)
            return {"execution":"finished","exit_code":0,"seconds":.1,"files":files,"session_id":sid,"output":b.record(folder,output)},raw
        return fake

    def test_approved_html_and_structured_briefing(self):
        with patch.object(b,"worker",side_effect=self.mock_worker([DRAFT,YES])):
            result=b.build(SPEC,self.folder,True,source=SOURCE)
        self.assertEqual(result["status"],"complete")
        self.assertEqual(result["selected"],1)
        self.assertEqual(b.read(self.folder/"briefing.json"),DRAFT)
        self.assertIn('class="flow"',(self.folder/"report.html").read_text())
        self.assertEqual(b.verify(self.folder,SPEC,SOURCE),result)
        with self.assertRaises(ValueError):b.verify(self.folder,SPEC,{**SOURCE,"path":"other.md"})

    def test_repair_reaudits_and_preserves_raw_draft(self):
        first=copy.deepcopy(DRAFT);first["sections"][0]["items"][0]["text"]="Select Off."
        with patch.object(b,"worker",side_effect=self.mock_worker([first,NO,DRAFT,YES])):
            result=b.build(SPEC,self.folder,True,source=SOURCE,attempt_limit=3)
        self.assertEqual([a["status"] for a in result["attempts"]],["rejected","approved"])
        self.assertEqual(result["selected"],2)
        self.assertIn(NO["omissions"][0],(self.folder/"writer-2.prompt.txt").read_text())
        self.assertEqual(b.read(self.folder/"writer-1.json"),first)
        self.assertEqual(b.verify(self.folder,SPEC,SOURCE),result)

    def test_repair_budget_never_publishes_rejected_draft(self):
        with patch.object(b,"worker",side_effect=self.mock_worker([DRAFT,NO]*3)):
            r=b.build(SPEC,self.folder,True,attempt_limit=3)
        self.assertEqual(r["status"],"partial")
        self.assertEqual(len(r["attempts"]),3)
        self.assertFalse((self.folder/"briefing.json").exists())
        html=(self.folder/"report.html").read_text()
        self.assertIn("Original specification",html)
        self.assertNotIn("<pre>",html)
        self.assertIn("The sheet closes.",html)

    def test_citation_normalization_unique_only(self):
        d=copy.deepcopy(DRAFT)
        ref=d["sections"][0]["items"][0]["evidence"][0];ref["start"]=2;ref["end"]=3
        normalized,repairs=b.normalize(d,SPEC)
        self.assertEqual(normalized,DRAFT)
        self.assertEqual(len(repairs),1)
        self.assertEqual(ref["start"],2)
        with self.assertRaises(ValueError):b.normalize(d,SPEC+SPEC)
        ref["quote"]="Invented"
        with self.assertRaises(ValueError):b.normalize(d,SPEC)

    def test_fallback_and_no_overwrite(self):
        r=b.build(SPEC,self.folder,False,source=SOURCE)
        self.assertEqual(r["status"],"partial")
        self.assertEqual(b.verify(self.folder,SPEC,SOURCE),r)
        with self.assertRaises(FileExistsError):b.build(SPEC,self.folder,False)
        with self.assertRaises(ValueError):b.verify(self.folder,SPEC+"extra",SOURCE)
        (self.folder/"report.html").write_text("tampered")
        with self.assertRaises(ValueError):b.verify(self.folder,SPEC,SOURCE)

    def test_raw_artifact_tampering_rejected(self):
        with patch.object(b,"worker",side_effect=self.mock_worker([DRAFT,YES])):
            b.build(SPEC,self.folder,True)
        (self.folder/"audit-1.json").write_text(json.dumps(NO))
        with self.assertRaises(ValueError):b.verify(self.folder,SPEC)

    def test_html_escaping_and_all_layouts(self):
        d=copy.deepcopy(DRAFT);d["title"]="<script>alert(1)</script>"
        d["sections"]=[{**d["sections"][0],"layout":kind} for kind in b.LAYOUTS]
        html=b.render(SPEC,d,"Approved")
        self.assertNotIn("<script>alert",html)
        self.assertIn("&lt;script&gt;",html)
        self.assertIn('<table class="rules">',html)
        self.assertIn('class="timeline"',html)

if __name__=="__main__":unittest.main()

class TargetedRepairTests(unittest.TestCase):
    mock_worker=BriefingTests.mock_worker
    def setUp(self):
        BriefingTests.setUp(self)
        import repair_briefing as repair
        self.repair=repair
        self.draft=copy.deepcopy(DRAFT)
        self.draft["sections"][0]["items"].append({"label":"Other item","text":"Other item remains untouched.","evidence":[{"start":3,"end":3,"quote":"The user selects Off."}]})
        self.no={"approved":False,"reason":"Fix named action","omissions":["In Select Off, keep the result with the action."]}
        self.patch={"replacements":[{"section":0,"item":0,"replacement":{**self.draft["sections"][0]["items"][0],"text":"Selecting Off closes the sheet."}}]}

    def test_targeted_patch_preserves_other_items(self):
        scope,unmapped=self.repair.targets(self.draft,self.no["omissions"])
        self.assertEqual(len(scope),1);self.assertFalse(unmapped)
        new,_=self.repair.apply_patch(self.draft,self.patch,scope,SPEC)
        self.assertEqual(new["sections"][0]["items"][1],self.draft["sections"][0]["items"][1])
        unauthorized=copy.deepcopy(self.patch);unauthorized["replacements"][0]["item"]=1
        with self.assertRaises(ValueError):self.repair.apply_patch(self.draft,unauthorized,scope,SPEC)

    def test_targeted_repair_new_immutable_artifact(self):
        with patch.object(b,"worker",side_effect=self.mock_worker([self.draft,self.no])):
            old=b.build(SPEC,self.folder,True,source=SOURCE)
        self.assertEqual(len(old["attempts"]),1)
        before=(self.folder/"result.json").read_bytes()
        new=self.folder.parent/"repaired"
        with patch.object(b,"worker",side_effect=self.mock_worker([self.patch,YES])):
            result=self.repair.repair(self.folder,new,SPEC,SOURCE)
        self.assertEqual(result["status"],"complete")
        self.assertEqual(b.verify(new,SPEC,SOURCE),result)
        self.assertEqual((self.folder/"result.json").read_bytes(),before)
        self.assertEqual(b.read(new/"briefing.json")["sections"][0]["items"][1],self.draft["sections"][0]["items"][1])

    def test_explicit_scoped_patch_requires_exact_draft_and_feedback(self):
        import json
        doc={"draft_sha256":b.sha(json.dumps(self.draft,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()),
             "issues":self.no["omissions"],"mappings":[{"issue":0,"section":0,"item":0,"reason":"Named action."}],"patch":self.patch}
        scope,new,_=self.repair.explicit_patch(self.draft,self.no["omissions"],doc,SPEC)
        self.assertEqual(len(scope),1)
        self.assertEqual(new["sections"][0]["items"][1],self.draft["sections"][0]["items"][1])
        bad=copy.deepcopy(doc);bad["draft_sha256"]="changed"
        with self.assertRaises(ValueError):self.repair.explicit_patch(self.draft,self.no["omissions"],bad,SPEC)
        bad=copy.deepcopy(doc);bad["mappings"]=[]
        with self.assertRaises(ValueError):self.repair.explicit_patch(self.draft,self.no["omissions"],bad,SPEC)
        with patch.object(b,"worker",side_effect=self.mock_worker([self.draft,self.no])):
            b.build(SPEC,self.folder,True,source=SOURCE)
        patch_path=self.folder.parent/"explicit.json";b.write(patch_path,doc)
        new_folder=self.folder.parent/"repaired"
        with patch.object(b,"worker",side_effect=self.mock_worker([YES])):
            result=self.repair.repair(self.folder,new_folder,SPEC,SOURCE,patch_file=patch_path)
        self.assertEqual(result["status"],"complete")
        self.assertEqual(b.verify(new_folder,SPEC,SOURCE),result)
        self.assertNotIn("writer",result["attempts"][0])
        self.assertIn("audit",result["attempts"][0])
        self.assertIn("explicit_patch",result["attempts"][0])

    def test_unmapped_feedback_stops_instead_of_guessing(self):
        scope,unmapped=self.repair.targets(self.draft,["Unclear wording somewhere."])
        self.assertFalse(scope);self.assertEqual(len(unmapped),1)
