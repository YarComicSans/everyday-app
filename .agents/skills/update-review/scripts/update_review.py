#!/usr/bin/env python3
"""Assess an existing review, selectively update its stale or repairable stages."""
import argparse
import copy
import json
from pathlib import Path
import subprocess
import sys

SKILLS=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(SKILLS/"orchestrate-review/scripts"))
import orchestrate as o
from maintenance import attention

def dependencies(inputs,key):
    spec=inputs["spec"]
    if key=="context":return (inputs["head"],spec["path"],spec["sha256"])
    if key=="projections":return (inputs["base"],inputs["head"],spec["path"],spec["sha256"])
    if key=="assets":return (inputs["base"],inputs["head"],spec["path"],spec["sha256"],(inputs.get("manifest") or {}).get("sha256"))
    return (inputs["base"],inputs["head"],inputs["policy"])

def plan_stages(old,new,stages,guidance,invalid=None):
    invalid=invalid or {}
    by_stage={x["stage"]:x for x in guidance}
    out=[]
    for key in o.STAGES:
        stage=stages[key]
        if dependencies(old,key)!=dependencies(new,key):
            action="refresh";reason="Pinned inputs for this stage changed."
        elif key in invalid:
            action="refresh";reason="Existing evidence failed revalidation: "+invalid[key]
        elif key in by_stage:
            a=by_stage[key];action=a["action"];reason=a["reason"]
        else:
            action="retain";reason="Pinned inputs and validated coverage remain unchanged."
        out.append({"stage":key,"action":action,"reason":reason,"previous_run":stage["run_id"],
                    "items":by_stage.get(key,{}).get("items",[]) if action in ("repair","manual") else []})
    return out

def assess(root,run,a):
    prior=o.read(o.safe(run,"result.json"))
    o.require(prior["run_id"]==run.name and set(prior["stages"])==set(o.STAGES),"Review identity differs")
    old=prior["inputs"]
    data=o.spec_bytes(root,old["head"],old["spec"]["path"])
    o.require(o.digest(data)==old["spec"]["sha256"] and o.safe(run,"spec.md").read_bytes()==data,"Original specification changed")
    o.require(o.digest(o.safe(run,"report.html").read_bytes())==prior["report_sha256"],"Original report changed")
    new=copy.deepcopy(old)
    for k in ("base","head","policy"):
        value=getattr(a,k,None)
        if value:new[k]=o.resolve(root,value)
    path=getattr(a,"spec_path",None) or old["spec"]["path"]
    spec=o.spec_bytes(root,new["head"],path)
    new["spec"]={"path":path,"sha256":o.digest(spec)}
    manifest=None
    if getattr(a,"manifest",None):
        manifest=a.manifest.resolve(strict=True)
    elif old.get("manifest") and not getattr(a,"no_manifest",False):
        manifest=o.safe(run,"media-manifest.json")
        o.require(o.digest(manifest.read_bytes())==old["manifest"]["sha256"],"Original manifest changed")
    if manifest:
        raw=manifest.read_bytes();o.require(len(raw)<=1_000_000,"Manifest too large");json.loads(raw)
        new["manifest"]={"source":str(manifest),"sha256":o.digest(raw)}
    else:new["manifest"]=None
    invalid={};valid={}
    for key,s in prior["stages"].items():
        if s["status"]=="blocked":
            valid[key]=s;continue
        try:
            actual=o.verify_stage(root,run,old,key,s["run_id"])
            o.require({k:v for k,v in s.items() if k!="origin"}==actual,"Stage provenance differs")
            valid[key]=s
        except (ValueError,OSError,KeyError,TypeError,subprocess.SubprocessError) as exc:
            invalid[key]=str(exc)[:1000]
    guidance=attention(root,valid)
    plan=plan_stages(old,new,prior["stages"],guidance,invalid)
    return {"version":1,"previous":run.name,"inputs":new,"plan":plan},prior

def update(root,run,a,assessment,prior):
    new=assessment["inputs"]
    rid=a.run_id
    o.require(o.ID.fullmatch(rid or "") and len(rid)<=47 and rid!=run.name,"New review run ID required")
    o.require(not (root/".development/runs"/rid).exists(),"New review already exists")
    overrides={k:getattr(a,"reuse_"+k,None) for k in o.STAGES}
    chosen={};work=[]
    for row in assessment["plan"]:
        key=row["stage"];action=row["action"]
        explicit=getattr(a,"context_patch",None) if key=="context" else None
        if explicit:
            o.require(action in ("repair","manual") and dependencies(prior["inputs"],key)==dependencies(new,key),"Explicit patch requires unchanged context and rejected draft")
            action="repair"
        if overrides[key]:
            # Explicit replacement artifacts still go through orchestration validation.
            chosen[key]=overrides[key];work.append((key,"validated replacement"));continue
        if action in ("retain","manual"):
            chosen[key]=row["previous_run"]
        elif action=="repair":
            if not a.ai:
                chosen[key]=row["previous_run"]
                print(f"[{key}] repair deferred: --ai required",flush=True);continue
            child_id=rid+"-context-repair"
            child=o.run_path(root,child_id,True)
            previous=o.safe(o.run_path(root,row["previous_run"]),"context")
            cmd=o.python_cmd("human-context-builder","repair_briefing.py","--previous",str(previous),
                             "--folder",str(child/"context"),"--spec",str(o.safe(run,"spec.md")),
                             "--source-revision",new["head"],"--source-path",new["spec"]["path"])
            if getattr(a,"context_provider",None):cmd+=["--provider",a.context_provider]
            if a.codex and getattr(a,"context_provider",None)!="claude":cmd+=["--codex",a.codex]
            if explicit:cmd+=["--patch-file",str(explicit.resolve(strict=True))]
            try:
                o.call(cmd,root,child/"repair.log",900)
                result=o.read(child/"context/result.json")
                chosen[key]=child_id;work.append((key,"targeted repair "+result["status"]))
            except (ValueError,OSError,subprocess.SubprocessError) as exc:
                chosen[key]=row["previous_run"];work.append((key,"repair execution failed; kept prior report"))
                print(f"[{key}] repair failed: {exc}",flush=True)
        elif action=="refresh":
            # Refresh only affected stages. Preserve an existing valid report if the
            # missing capability was not authorized and its inputs are unchanged.
            unchanged=dependencies(prior["inputs"],key)==dependencies(new,key)
            if unchanged and prior["stages"][key]["status"]!="blocked" and (
                (key in ("context","projections") and not a.ai) or
                (key=="standards" and not (a.ai or a.native))
            ) and not row["reason"].startswith("Existing evidence failed"):
                chosen[key]=row["previous_run"]
                print(f"[{key}] refresh deferred: required capability not enabled",flush=True)
            else:
                work.append((key,"refresh"))
    # Always publish a new read-only assessment view, even when all children are reused.
    cmd=[sys.executable,"-B",str(o.HERE/"orchestrate.py"),"run","--root",str(root),"--run-id",rid,
         "--base",new["base"],"--head",new["head"],"--policy",new["policy"],"--spec-path",new["spec"]["path"],"--no-open"]
    if new["manifest"]:cmd+=["--manifest",new["manifest"]["source"]]
    if a.ai:cmd+=["--ai"]
    if a.native:cmd+=["--native"]
    if a.codex:cmd+=["--codex",a.codex]
    if getattr(a,"context_provider",None):cmd+=["--context-provider",a.context_provider]
    for key,value in chosen.items():cmd+=["--reuse-"+key,value]
    print("Update plan:",json.dumps(work,ensure_ascii=False),flush=True)
    subprocess.run(cmd,cwd=root,check=True)
    out=o.run_path(root,rid);result=o.validate(root,out)
    o.write(out/"update-assessment.json",assessment)
    o.write(out/"update-result.json",{"previous":run.name,"work":work,"reused":chosen,"result":result["status"]})
    if not a.no_open and sys.platform=="darwin":subprocess.run(["open",str(out/"report.html")],check=False)
    return {"status":result["status"],"report":str(out/"report.html"),"work":work,"attention":result["attention"]}

def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest="mode",required=True)
    for mode in ("assess","update"):
        q=sub.add_parser(mode);q.add_argument("--root",type=Path,required=True);q.add_argument("--review",required=True)
        for k in ("base","head","policy","spec-path"):q.add_argument("--"+k)
        group=q.add_mutually_exclusive_group();group.add_argument("--manifest",type=Path);group.add_argument("--no-manifest",action="store_true")
        if mode=="update":
            q.add_argument("--run-id",required=True);q.add_argument("--ai",action="store_true");q.add_argument("--native",action="store_true")
            q.add_argument("--codex");q.add_argument("--context-provider",choices=("claude","codex"));q.add_argument("--context-patch",type=Path);q.add_argument("--no-open",action="store_true")
            for key in o.STAGES:q.add_argument("--reuse-"+key)
    a=p.parse_args();root=a.root.resolve(strict=True)
    o.require(o.git(root,"rev-parse","--show-toplevel").decode().strip()==str(root),"Explicit repository root required")
    run=o.run_path(root,a.review);result,prior=assess(root,run,a)
    if a.mode=="update":result=update(root,run,a,result,prior)
    print(json.dumps(result,ensure_ascii=False,indent=2))
if __name__=="__main__":
    try:main()
    except (ValueError,OSError,KeyError,TypeError,subprocess.SubprocessError) as exc:
        print(json.dumps({"status":"blocked","reason":str(exc)}),file=sys.stderr);sys.exit(2)
