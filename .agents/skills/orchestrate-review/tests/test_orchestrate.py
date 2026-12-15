"""Regression tests for pinned inputs, independent stage outcomes and the integrated report."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import orchestrate as o
import context_review as context


def legacy_fixture(spec,folder):
    """Historical v1 shape, for validating existing published runs only."""
    folder.mkdir()
    (folder/"spec.md").write_text(spec)
    reason="AI context not requested"
    (folder/"report.html").write_text(context.render(spec,None,reason))
    result={"status":"partial","reason":reason,"workers":{},
            "spec":context.record(folder/"spec.md",folder),
            "report":context.record(folder/"report.html",folder)}
    o.write(folder/"result.json",result)
    return result


class OrchestrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve()
        def git(*args):
            return subprocess.check_output(["git","-C",str(self.root),*args],stderr=subprocess.DEVNULL,text=True).strip()
        self.git=git
        git("init","-q")
        git("config","user.name","Fixture")
        git("config","user.email","fixture@example.test")
        (self.root/"spec.md").write_text("# Feature\n\nKeep state local.\n")
        git("add",".");git("commit","-qm","base")
        self.rev=git("rev-parse","HEAD")
        self.inputs={"base":self.rev,"head":self.rev,"policy":self.rev,
                     "spec":{"path":"spec.md","sha256":o.digest((self.root/"spec.md").read_bytes())},
                     "manifest":None,"ai":False,"native":False}
        self.run=o.run_path(self.root,"parent",True)
        (self.run/"spec.md").write_bytes((self.root/"spec.md").read_bytes())

    def test_pin_uses_committed_bytes_not_dirty_worktree(self):
        (self.root/"spec.md").write_text("not committed")
        self.assertEqual(o.spec_bytes(self.root,self.rev,"spec.md"),b"# Feature\n\nKeep state local.\n")
        self.assertEqual(o.resolve(self.root,"HEAD"),self.rev)
        for path in ("../spec.md","/spec.md","missing.md"):
            with self.assertRaises((ValueError,subprocess.SubprocessError)):
                o.spec_bytes(self.root,self.rev,path)

    def test_run_identity_and_no_overwrite(self):
        with self.assertRaises(FileExistsError):
            o.run_path(self.root,"parent",True)
        for rid in ("../outside","UPPER","bad/id"):
            with self.assertRaises(ValueError):o.run_path(self.root,rid)
        (self.run.parent/"linked").symlink_to(self.run,target_is_directory=True)
        with self.assertRaises(ValueError):o.run_path(self.root,"linked")

    def test_context_fallback_and_tampering(self):
        folder=o.run_path(self.root,"context-child",True)/"context"
        spec=o.spec_bytes(self.root,self.rev,"spec.md").decode()
        result=legacy_fixture(spec,folder)
        self.assertEqual(result["status"],"partial")
        self.assertIn("authoritative text",(folder/"report.html").read_text())
        self.assertEqual(context.verify(folder,spec),result)
        with self.assertRaises(ValueError):context.verify(folder,"different specification")
        (folder/"report.html").write_text("changed")
        with self.assertRaises(ValueError):context.verify(folder,spec)

    def test_canonical_context_integration(self):
        child=o.run_path(self.root,"canonical-context",True)
        script=o.SKILLS/"human-context-builder/scripts/briefing.py"
        args=["--spec",str(self.run/"spec.md"),"--folder",str(child/"context"),
              "--source-revision",self.rev,"--source-path","spec.md"]
        subprocess.run([sys.executable,"-B",str(script),"run",*args],check=True,stdout=subprocess.DEVNULL)
        result=o.verify_stage(self.root,self.run,self.inputs,"context","canonical-context")
        self.assertEqual(result["status"],"partial")
        self.assertEqual(result["report"]["path"],".development/runs/canonical-context/context/report.html")
        self.assertIn("Original specification",(child/"context/report.html").read_text())
        manifest=json.loads((child/"context/result.json").read_text())
        self.assertEqual(manifest["version"],2)
        self.assertEqual(manifest["source"]["revision"],self.rev)
        bad=copy.deepcopy(self.inputs);bad["spec"]["path"]="missing.md"
        with self.assertRaises((ValueError,subprocess.SubprocessError)):
            o.verify_stage(self.root,self.run,bad,"context","canonical-context")

    def test_context_provider_forwarding_is_scoped(self):
        a=SimpleNamespace(reuse_context=None,reuse_standards=None,ai=True,native=False,
                          codex="/legacy/codex",context_provider="claude",stage_timeout=30)
        with patch.object(o,"call") as call, patch.object(o,"verify_stage",return_value={"status":"complete"}):
            self.assertEqual(o.execute_stage(self.root,self.run,self.inputs,"context",a)["status"],"complete")
            cmd=call.call_args.args[0]
            self.assertEqual(cmd[cmd.index("--provider")+1],"claude")
            self.assertNotIn("--codex",cmd)
            self.assertEqual(o.execute_stage(self.root,self.run,self.inputs,"standards",a)["status"],"complete")
            cmd=call.call_args.args[0]
            self.assertNotIn("--provider",cmd)
            self.assertEqual(cmd[cmd.index("--codex")+1],"/legacy/codex")

    def test_context_quote_validation(self):
        draft={"title":"Feature","sections":[{"title":"Expected behavior","layout":"rules",
                  "items":[{"label":"State","text":"Keep state local.","evidence":[{"start":3,"end":3,"quote":"Keep state local."}]}]}]}
        spec="# Feature\n\nKeep state local.\n"
        self.assertEqual(context.validate_draft(draft,spec),draft)
        bad=copy.deepcopy(draft);bad["sections"][0]["items"][0]["evidence"][0]["quote"]="Invented"
        with self.assertRaises(ValueError):context.validate_draft(bad,spec)

    def test_reuse_rejects_wrong_revision_before_child_validation(self):
        child=o.run_path(self.root,"wrong-assets",True)
        (child/"publication").mkdir()
        o.write(child/"evidence.json",{})
        o.write(child/"publication/result.json",{"run_id":"wrong-assets","base":"wrong","head":self.rev})
        with self.assertRaisesRegex(ValueError,"Asset revisions differ"):
            o.verify_stage(self.root,self.run,self.inputs,"assets","wrong-assets")

    def test_failed_stage_is_recorded_and_does_not_prevent_others(self):
        a=SimpleNamespace(reuse_context="nonexistent",reuse_assets="valid")
        with patch.object(o,"verify_stage",side_effect=[ValueError("Invalid evidence"),{"status":"partial","run_id":"valid"}]):
            first=o.execute_stage(self.root,self.run,self.inputs,"context",a)
            second=o.execute_stage(self.root,self.run,self.inputs,"assets",a)
        self.assertEqual(first["status"],"blocked")
        self.assertNotIn("report",first)
        self.assertEqual(second["status"],"partial")
        events=[json.loads(line) for line in (self.run/"events.jsonl").read_text().splitlines()]
        self.assertEqual([x["status"] for x in events],["validating reused evidence","blocked","validating reused evidence","partial"])

    def test_integrated_manifest_revalidation_and_tamper(self):
        child=o.run_path(self.root,"context-child",True)
        spec=o.spec_bytes(self.root,self.rev,"spec.md").decode()
        legacy_fixture(spec,child/"context")
        s=o.verify_stage(self.root,self.run,self.inputs,"context","context-child")
        s["origin"]="fresh"
        stages={k:{"status":"blocked","run_id":"unavailable-"+k,"origin":"fresh","reason":"Unavailable"} for k in o.STAGES}
        stages["context"]=s
        report=o.render(self.run,self.root,self.inputs,stages)
        (self.run/"report.html").write_text(report)
        result={"version":1,"run_id":"parent","inputs":self.inputs,"stages":stages,
                "status":"partial","report_sha256":o.digest(report.encode())}
        o.write(self.run/"result.json",result)
        self.assertEqual(o.validate(self.root,self.run),result)
        self.assertIn("context-child/context/report.html",report)
        self.assertNotIn("unavailable-assets/report.html",report)
        self.assertIn("Partial coverage",report)
        (self.run/"report.html").write_text(report+"tamper")
        with self.assertRaisesRegex(ValueError,"Integrated report changed"):
            o.validate(self.root,self.run)

if __name__=="__main__":unittest.main()
