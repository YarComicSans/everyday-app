import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
from native_checks import parse_lint, parse_tsc, parse_jest, compare, snapshot, execute
from semantic_review import validate_draft, validate_audit, normalize_citations
from full_review import verify_record, validate_semantic, validate_native
from full_report import render

class NativeTests(unittest.TestCase):
    def test_lint_parser(self):
        data=[{"filePath":"/tmp/base/src/a.ts","messages":[{"line":2,"column":1,"severity":2,"ruleId":"no-undef","message":"oops"}]}]
        rows=parse_lint(json.dumps(data),Path("/tmp/base"))
        self.assertEqual(rows,[{"file":"src/a.ts","line":2,"column":1,"severity":2,"rule":"no-undef","message":"oops"}])
    def test_tsc_parser(self):
        rows=parse_tsc("src/a.ts(3,4): error TS2322: Invalid type\n  details\nerror TS5000: Global\n",Path("/tmp/x"))
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[0]["rule"],"TS2322")
        self.assertIn("details",rows[0]["message"])
        self.assertIsNone(rows[1]["file"])
    def test_jest_suite_failure_and_assertions(self):
        raw={"numTotalTests":2,"numPassedTests":1,"numFailedTests":1,"testResults":[
            {"name":"/tmp/base/src/a.test.ts","status":"failed","assertionResults":[{"status":"failed","fullName":"does thing","failureMessages":["m"]}]},
            {"name":"/tmp/base/src/b.test.ts","status":"failed","assertionResults":[],"message":"load error"}]}
        rows,counts=parse_jest(json.dumps(raw),Path("/tmp/base"))
        self.assertEqual([x["rule"] for x in rows],["test","suite"])
        self.assertEqual(counts["numPassedTests"],1)
    def test_baseline_rename_multiset_and_blocked(self):
        a={"file":"old.ts","rule":"x","severity":2,"message":"m"}
        b={**a,"file":"new.ts"}
        base={"status":"failed","diagnostics":[a]}
        head={"status":"failed","diagnostics":[b,b]}
        out=compare(base,head,{"old.ts":"new.ts"})
        self.assertEqual(len(out["preexisting"]),1)
        self.assertEqual(len(out["new"]),1)
        self.assertEqual(compare({"status":"blocked"},head,{})["status"],"unavailable")
    def test_snapshot_rejects_export_substitution(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve();repo=root/"repo";repo.mkdir()
            def git(*args):return subprocess.check_output(["git","-C",str(repo),*args],stderr=subprocess.DEVNULL,text=True).strip()
            git("init","-q");git("config","user.name","Test");git("config","user.email","test@example.test")
            (repo/"file.txt").write_text("original\n")
            git("add",".");git("commit","-qm","base");rev=git("rev-parse","HEAD")
            (repo/"file.txt").write_text("dirty\n")
            snapshot(repo,rev,root/"snapshot");self.assertEqual((root/"snapshot/file.txt").read_text(),"original\n")
            (repo/".gitattributes").write_text("file.txt export-ignore\n");git("add",".");git("commit","-qm","ignored")
            with self.assertRaises(ValueError):snapshot(repo,git("rev-parse","HEAD"),root/"bad")
    def test_timeout_and_artifact_tampering(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            result=execute([sys.executable,"-c","import time; time.sleep(5)"],root,{},root,"test",root,timeout=.15)
            self.assertEqual(result["execution"],"timeout")
            p=verify_record(root,result["stdout"]);p.write_text("changed")
            with self.assertRaises(ValueError):verify_record(root,result["stdout"])

class SemanticTests(unittest.TestCase):
    def setUp(self):
        self.evidence={"sources":[{"revision":"rev","file":"a.ts","role":"source","lines":["old","  new"],"changed_ranges":[[2,2]]}]}
        self.draft={"limitations":[],"findings":[{"id":"f","category":"architecture","smell":"","title":"Title","observation":"Observed","concern":"Concern","suggestion":"Suggestion","evidence":[{"revision":"rev","file":"a.ts","start":2,"end":2,"quote":"  new"}]}]}
    def test_exact_citation_and_changed_anchor(self):
        self.assertEqual(validate_draft(self.draft,self.evidence),self.draft)
        for updates in ({"quote":"new"},{"start":1,"end":1,"quote":"old"},{"file":"other"},{"start":0}):
            changed=copy.deepcopy(self.draft);changed["findings"][0]["evidence"][0].update(updates)
            with self.assertRaises(ValueError):validate_draft(changed,self.evidence)
    def test_unique_citation_relocation_only(self):
        raw=copy.deepcopy(self.draft)
        ref=raw["findings"][0]["evidence"][0]
        ref["start"]=ref["end"]=1
        repaired,log=normalize_citations(raw,self.evidence)
        self.assertEqual(repaired,self.draft)
        self.assertEqual(log[0]["before"],[1,1])
        self.assertEqual(log[0]["after"],[2,2])
        self.assertEqual(ref["start"],1)
        ambiguous=copy.deepcopy(self.evidence)
        ambiguous["sources"][0]["lines"].append("  new")
        with self.assertRaises(ValueError):normalize_citations(raw,ambiguous)
        ref["quote"]="not verbatim"
        with self.assertRaises(ValueError):normalize_citations(raw,self.evidence)

    def test_audit_must_decide_all_once(self):
        good={"limitations":[],"decisions":[{"id":"f","decision":"approve","reason":"supported"}]}
        self.assertEqual(validate_audit(good,self.draft),good)
        with self.assertRaises(ValueError):validate_audit({"decisions":[],"limitations":[]},self.draft)
        with self.assertRaises(ValueError):validate_audit({"decisions":good["decisions"]*2,"limitations":[]},self.draft)
    def test_blocked_review_cannot_publish_findings(self):
        with self.assertRaises(ValueError):validate_semantic({"status":"blocked","findings":[self.draft]}, {},Path("."),Path("."))
    def test_native_report_with_all_checks(self):
        t={"status":"passed","diagnostics":[]}
        tools={k:dict(t) for k in ("eslint","typecheck","jest")}
        comp={k:{"status":"compared","new":[],"preexisting":[],"resolved":[]} for k in tools}
        n={"sides":{"base":{"tools":tools},"head":{"tools":tools}},"comparison":comp,
           "limitations":[],"fixtures":[],"node":"v24","isolation":"Disposable"}
        html=render("<html><style></style><section><h2>Manual checks</h2></section></html>",n,None)
        for name in ("ESLint","TypeScript","Jest"):self.assertIn(name,html)
        self.assertIn("Passed",html)

    def test_report_escape_and_separation(self):
        findings=copy.deepcopy(self.draft["findings"]);findings[0]["title"]="<script>bad</script>"
        semantic={"status":"partial","findings":findings,"rejected":[],"limitations":["Coverage limited"]}
        html=render("<html><style></style><section><h2>Manual checks</h2></section></html>",None,semantic)
        self.assertIn("&lt;script&gt;bad&lt;/script&gt;",html)
        self.assertIn("AI advisory",html)
        self.assertIn("Not requested",html)
        self.assertNotIn("<script>bad</script>",html)

if __name__=="__main__":unittest.main()
