#!/usr/bin/env python3
"""One pinned review, isolated stage execution, validated local navigation report."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from html import escape
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import signal
import subprocess
import sys
import threading
import time
from urllib.parse import quote

HERE=Path(__file__).resolve().parent
SKILLS=HERE.parents[1]
STAGES=("context","projections","assets","standards")
LABELS={"context":"Human context","projections":"Review projections","assets":"Assets analysis","standards":"Standards review"}
ID=re.compile(r"[a-z0-9][a-z0-9-]{0,62}\Z")
SHA=re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})\Z")
MAX_SPEC=100_000
LOCK=threading.Lock()

def require(ok,msg):
    if not ok:raise ValueError(msg)

def digest(data):return hashlib.sha256(data).hexdigest()

def read(path):
    require(path.is_file() and not path.is_symlink(),f"Missing or unsafe {path.name}")
    return json.loads(path.read_text())

def write(path,value):
    with path.open("x") as f:json.dump(value,f,indent=2,ensure_ascii=False);f.write("\n")

def git(root,*args):
    env={k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_NO_LAZY_FETCH="1",GIT_NO_REPLACE_OBJECTS="1",GIT_OPTIONAL_LOCKS="0",GIT_ALLOW_PROTOCOL="",GIT_TERMINAL_PROMPT="0")
    return subprocess.check_output(["git","-C",str(root),*args],env=env,timeout=60)

def resolve(root,ref):
    require(isinstance(ref,str) and ref and not ref.startswith("-"),"Invalid revision")
    value=git(root,"rev-parse","--verify","--end-of-options",ref+"^{commit}").decode().strip()
    require(SHA.fullmatch(value),"Cannot pin revision")
    return value

def safe(root,relative):
    p=PurePosixPath(relative)
    require(p.parts and not p.is_absolute() and ".." not in p.parts,"Unsafe path")
    dest=root
    for part in p.parts:
        dest=dest/part
        require(not dest.is_symlink(),f"Symlink path: {relative}")
    return dest

def run_path(root,rid,create=False):
    require(ID.fullmatch(rid or ""),"Invalid run ID")
    p=root
    for part in (".development","runs"):
        p=safe(p,part);p.mkdir(exist_ok=True)
        require(p.is_dir(),"Invalid runs directory")
    d=safe(p,rid)
    if create:d.mkdir(mode=0o700)
    require(d.is_dir(),"Run not found: "+rid)
    return d

def spec_bytes(root,head,path):
    p=PurePosixPath(path)
    require(p.parts and not p.is_absolute() and ".." not in p.parts and p.suffix.lower() in (".md",".txt"),"Require a committed markdown/text specification")
    row=git(root,"ls-tree","-z",head,"--",path).split(b"\0")
    require(len(row)==2 and row[0].startswith((b"100644 blob ",b"100755 blob ")),"Specification must be one regular tracked blob")
    data=git(root,"show",f"{head}:{path}")
    require(0<len(data)<=MAX_SPEC and b"\0" not in data,"Specification size or format unsupported")
    data.decode("utf-8")
    return data

def file_record(root,path):
    require(path.is_file() and not path.is_symlink(),"Missing artifact")
    data=path.read_bytes()
    return {"path":str(path.relative_to(root)),"bytes":len(data),"sha256":digest(data)}

def event(run,stage,status,**extra):
    obj={"at":datetime.now(timezone.utc).isoformat(),"stage":stage,"status":status,**extra}
    with LOCK:
        with (run/"events.jsonl").open("a") as f:f.write(json.dumps(obj,ensure_ascii=False)+"\n")
        print(f"[{stage}] {status}"+(" · "+str(extra["reason"]) if extra.get("reason") else ""),flush=True)

def call(argv,root,log,timeout=1800):
    with log.open("xb") as out:
        proc=subprocess.Popen([str(a) for a in argv],cwd=root,stdin=subprocess.DEVNULL,stdout=out,stderr=subprocess.STDOUT,start_new_session=True)
        deadline=time.monotonic()+timeout
        while proc.poll() is None:
            if time.monotonic()>deadline or log.stat().st_size>32*1024*1024:
                os.killpg(proc.pid,signal.SIGKILL);proc.wait()
                raise ValueError("Child timeout or log limit; see "+log.name)
            time.sleep(.15)
        require(proc.returncode==0,"Child exited "+str(proc.returncode)+"; see "+log.name)

def python_cmd(skill,script,*args):
    return [sys.executable,"-B",str(SKILLS/skill/"scripts"/script),*args]

def pin(root,a):
    b,h,p=[resolve(root,getattr(a,k)) for k in ("base","head","policy")]
    data=spec_bytes(root,h,a.spec_path)
    manifest=None
    if a.manifest:
        m=a.manifest.resolve(strict=True)
        raw=m.read_bytes();require(len(raw)<=1_000_000,"Manifest too large");json.loads(raw)
        manifest={"source":str(m),"sha256":digest(raw)}
    return {"base":b,"head":h,"policy":p,"spec":{"path":a.spec_path,"sha256":digest(data)},
            "manifest":manifest,"ai":a.ai,"native":a.native},data

def verify_stage(root,run,inputs,stage,rid,log=None):
    d=run_path(root,rid)
    spec=inputs["spec"]
    meta=[]
    if stage=="context":
        folder=safe(d,"context")
        data=spec_bytes(root,inputs["head"],spec["path"])
        saved=read(safe(folder,"result.json"))
        if saved.get("version") in (2,3,4):
            cmd=python_cmd("human-context-builder","briefing.py","validate",
                           "--spec",str(safe(run,"spec.md")),"--folder",str(folder),
                           "--source-revision",inputs["head"],"--source-path",spec["path"])
            require(safe(run,"spec.md").read_bytes()==data,"Parent specification differs")
            if log:call(cmd,root,log,120)
            else:subprocess.run(cmd,cwd=root,check=True,stdout=subprocess.DEVNULL,timeout=120)
            obj=saved
        else:
            # Legacy immutable runs remain readable; never use the old adapter for new generation.
            from context_review import verify
            obj=verify(folder,data.decode("utf-8"))
        report=folder/"report.html"
        meta=[folder/"result.json"]
        status=obj["status"];summary={"briefing":"Audited" if status=="complete" else "Original specification","reason":obj["reason"]}
    elif stage=="projections":
        obj=read(safe(d,"run.json"));summary_obj=read(safe(d,"summary.json"))
        require(obj["base"]["sha"]==inputs["base"] and obj["head"]["sha"]==inputs["head"],"Projection revisions differ")
        require(obj.get("spec",{}).get("path")==spec["path"] and obj["spec"].get("revision")==inputs["head"] and obj["spec"].get("sha256")==spec["sha256"],"Projection specification differs")
        require(summary_obj["runId"]==rid and summary_obj["base"]==obj["base"] and summary_obj["head"]==obj["head"],"Projection summary identity differs")
        cmd=[sys.executable,"-B",str(HERE/"projection_check.py"),str(root),rid]
        if log:call(cmd,root,log,120)
        else:subprocess.run(cmd,cwd=root,check=True,stdout=subprocess.DEVNULL,timeout=120)
        report=safe(d,"report/report.html")
        require(summary_obj["reportValidation"]=="passed","Unvalidated projection report")
        recorded=[]
        for path in sorted((d/"projections").glob("*/status.json")):
            st=read(path);vpath=path.parent/"view.json";v=read(vpath) if vpath.exists() else None
            recorded.append({"id":st["id"],"status":st["status"],"failedStage":st["failedStage"],
                             "visual":v["visual"]["kind"] if v else None,"counts":v["counts"] if v else None})
        require(recorded==summary_obj["projections"],"Projection result list differs")
        require(summary_obj["steps"]=={k:v["status"] for k,v in obj["steps"].items()},"Projection step summary differs")
        p=summary_obj["projections"]
        steps=obj["steps"]
        partial=any(x["status"] in ("failed","degraded","blocked") for x in steps.values()) or any(x["status"]!="ok" for x in p)
        if steps.get("editorial",{}).get("status")=="skipped":partial=True
        status="partial" if partial else "complete"
        summary={"projections":sum(x["status"]=="ok" for x in p),"failed":sum(x["status"]!="ok" for x in p),
                 "model_cost_usd":summary_obj.get("modelCostUsd"),"reason":"Some views unavailable or model selection skipped" if partial else "Evidence validated"}
        meta=[d/"run.json",d/"summary.json",d/"report/validation.json",d/"report/report.json"]
        if (d/"editorial/approved.json").is_file():meta.append(d/"editorial/approved.json")
    elif stage=="assets":
        evidence=read(safe(d,"evidence.json")); obj=read(safe(d,"publication/result.json"))
        require(obj["base"]==inputs["base"] and obj["head"]==inputs["head"] and obj["run_id"]==rid,"Asset revisions differ")
        require(evidence.get("spec",{}).get("commit")==inputs["head"] and evidence["spec"]["sha256"]==spec["sha256"] and evidence["spec"]["path"]==spec["path"],"Asset specification differs")
        expected=(inputs.get("manifest") or {}).get("sha256")
        require((evidence.get("manifest") or {}).get("sha256")==expected,"Asset manifest differs")
        cmd=python_cmd("review-assets","review_assets.py","validate","--root",str(root),"--run-id",rid)
        if log:call(cmd,root,log,120)
        else:subprocess.run(cmd,cwd=root,check=True,stdout=subprocess.DEVNULL,timeout=120)
        report=safe(d,"publication/report.html")
        status=obj["status"]
        counts=obj["counts"]
        summary={"source_candidates":counts["source_candidates"],"locale_changes":counts["locale_changes"],
                 "media":counts["supplied_media"],"visual_status":obj["visual_status"],"claims":counts["claims"]}
        meta=[d/"evidence.json",d/"publication/result.json"]
    else:
        obj=read(safe(d,"result.json"))
        require(all(obj[k]==inputs[k] for k in ("base","head","policy")) and obj["run_id"]==rid,"Standards revisions differ")
        cmd=python_cmd("review-standards","full_review.py","validate","--root",str(root),"--run-id",rid)
        if log:call(cmd,root,log,180)
        else:subprocess.run(cmd,cwd=root,check=True,stdout=subprocess.DEVNULL,timeout=180)
        report=safe(d,"report.html")
        raw=read(safe(run_path(root,obj["static_run"]),"result.json"))
        s=obj["summary"]
        native=s["native"]
        native_available=isinstance(native,dict) and all(v["base"]!="blocked" and v["head"]!="blocked" for v in native.values())
        partial=s["static"]!="complete" or not native_available or s["semantic"]!="reviewed"
        status="partial" if partial else "complete"
        summary={"static_violations":raw["counts"]["violations"],"static_candidates":raw["counts"]["review"],
                 "semantic_advisories":s["advisories"],"semantic_status":s["semantic"],"native":native}
        meta=[d/"result.json"]
    require(status in ("complete","partial"),"Stage unavailable")
    return {"status":status,"run_id":rid,"report":file_record(root,report),
            "records":[file_record(root,p) for p in meta],"summary":summary}

def execute_stage(root,run,inputs,stage,a):
    reuse=getattr(a,"reuse_"+stage)
    rid=reuse or run.name+"-"+stage
    event(run,stage,"validating reused evidence" if reuse else "running")
    try:
        if not reuse:
            require(ID.fullmatch(rid),"Derived run ID too long")
            common=["--root",str(root),"--run-id",rid,"--base",inputs["base"],"--head",inputs["head"]]
            spec=inputs["spec"]["path"]
            log=run/(stage+".log")
            if stage=="context":
                folder=run_path(root,rid,True)
                cmd=python_cmd("human-context-builder","briefing.py","run",
                               "--spec",str(run/"spec.md"),"--folder",str(folder/"context"),
                               "--source-revision",inputs["head"],"--source-path",spec)
                if a.ai:cmd+=["--ai"]
                if getattr(a,"context_provider",None):cmd+=["--provider",a.context_provider]
                if a.codex and getattr(a,"context_provider",None)!="claude":cmd+=["--codex",a.codex]
            elif stage=="projections":
                cmd=python_cmd("review-projections","pipeline.py","run",*common,"--spec",spec,"--no-open","--timeout",str(a.model_timeout),"--parallel","2")
                if not a.ai:cmd+=["--deterministic-only"]
            elif stage=="assets":
                cmd=python_cmd("review-assets","review_assets.py","run",*common,"--spec-path",spec)
                if inputs["manifest"]:cmd+=["--manifest",str(run/"media-manifest.json")]
            else:
                cmd=python_cmd("review-standards","full_review.py","run",*common,"--policy",inputs["policy"])
                if a.native:cmd+=["--native"]
                if a.ai:cmd+=["--semantic"]
                if a.codex:cmd+=["--codex",a.codex]
            call(cmd,root,log,a.stage_timeout)
        result=verify_stage(root,run,inputs,stage,rid,run/(stage+"-validate.log"))
        result["origin"]="reused" if reuse else "fresh"
        event(run,stage,result["status"])
        return result
    except Exception as exc:
        reason=str(exc)[:1200]
        event(run,stage,"blocked",reason=reason)
        return {"status":"blocked","run_id":rid,"origin":"reused" if reuse else "fresh","reason":reason}

def render(run,root,inputs,stages,attention=None):
    e=lambda s:escape(str(s),quote=True)
    def text_summary(key,s):
        if key=="context":return s.get("briefing","") + (" · "+s.get("reason","") if s.get("briefing")!="Audited" else "")
        if key=="projections":return f'{s["projections"]} projections · {s["failed"]} failed' + (" · "+s["reason"] if s.get("reason")!="Evidence validated" else "")
        if key=="assets":return f'{s["source_candidates"]} text candidates · {s["media"]} supplied media · visual review {s["visual_status"]}'
        native=s["native"]
        return f'{s["static_violations"]} rule violations · {s["static_candidates"]} static candidates · {s["semantic_advisories"]} AI advisories · semantic coverage {s["semantic_status"]}'
    cards=[]; tabs=[]
    for key in STAGES:
        s=stages[key];label=LABELS[key]
        summary=text_summary(key,s["summary"]) if "summary" in s else s.get("reason","Unavailable")
        color={"complete":"good","partial":"warn","blocked":"bad"}[s["status"]]
        if s.get("report"):
            target=quote(os.path.relpath(root/s["report"]["path"],run),safe="/.")
            tabs.append(f'<button type="button" class="tab" data-stage="{key}" data-url="{e(target)}">{label}</button>')
            action=f'<button type="button" class="open-card" data-stage="{key}" data-url="{e(target)}">Open section</button> <a href="{e(target)}" target="_blank" rel="noopener">Full report</a>'
        else:action='<small>Report unavailable</small>'
        cards.append(f'<article class="stage"><div class="stage-title"><h2>{label}</h2><span class="state {color}">{s["status"].capitalize()}</span></div>'
                     f'<p>{e(summary)}</p><small>{e(s["origin"].capitalize())} · {e(s["run_id"])}</small><div class="action">{action}</div></article>')
    allcomplete=all(s["status"]=="complete" for s in stages.values())
    title=next((line.lstrip("# ").strip() for line in (run/"spec.md").read_text().splitlines() if line.startswith("# ")),Path(inputs["spec"]["path"]).stem)
    native=stages["standards"].get("summary",{}).get("native")
    native_cards=[]
    if isinstance(native,dict):
        for k,label in (("eslint","ESLint"),("typecheck","TypeScript"),("jest","Jest")):
            n=native.get(k,{})
            native_cards.append(f'<div class="mini"><small>{label}</small><strong>{e(n.get("head","unknown").capitalize())}</strong><small>New diagnostics: {e(n.get("new") if n.get("new") is not None else "—")}</small></div>')
    maintenance=""
    if attention is not None:
        labels={"repair":"Targeted repair","refresh":"Refresh needed","manual":"Review needed"}
        lines=[]
        for row in attention:
            items="".join(f'<li><strong>{e(x["section"])} · {e(x["item"])}</strong><ul>'+
                          "".join(f'<li>{e(issue)}</li>' for issue in x["issues"])+"</ul></li>" for x in row["items"])
            detail=f'<details class="maintenance-details"><summary>{len(row["items"])} affected items</summary><ul>{items}</ul></details>' if items else ""
            lines.append(f'<article class="maintenance-row"><div class="stage-title"><strong>{e(LABELS[row["stage"]])} · {e(row["title"])}</strong><span class="state warn">{e(labels[row["action"]])}</span></div><p>{e(row["reason"])}</p>{detail}</article>')
        maintenance=('<section class="maintenance"><h2>Review maintenance</h2><p class="muted">Read-only guidance about the review report itself, not application bugs. '
                     'Use the update-review skill to reassess and update an existing review.</p>'+
                     ("".join(lines) if lines else '<p class="state good">No review maintenance identified for these inputs.</p>')+'</section>')
    css=(HERE/"review.css").read_text()
    if attention is not None:
        css+=".maintenance-row{padding:10px 0;border-top:1px solid var(--line)}.maintenance-row p{margin:5px 0;color:var(--muted)}.maintenance-details{padding:8px 10px;background:#f8fafc;margin:8px 0 0}.maintenance-details ul{padding-left:20px}.maintenance-details li{margin:5px 0;overflow-wrap:anywhere}.maintenance{margin-top:16px}"

    js=(HERE/"review.js").read_text()
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; frame-src file:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"><title>{e(title)} · Review</title><style>{css}</style></head><body><header><div class="brand"><div><p class="eyebrow">REVIEW PREPARATION</p><h1>{e(title)} <span>· Code review</span></h1></div><a id="external" hidden target="_blank" rel="noopener">Open full report</a></div><nav aria-label="Review sections"><button type="button" class="tab active" data-stage="overview" aria-current="page">Overview</button>{''.join(tabs)}</nav></header><main id="overview"><div class="top"><h2>Review overview</h2><span class="state {'good' if allcomplete else 'warn'}">{'Complete coverage' if allcomplete else 'Partial coverage'}</span></div><p class="muted">Review preparation, not a feature-verification verdict. Each section retains its original evidence and interactions.</p><div class="stages">{''.join(cards)}</div>{maintenance}{'<section><h2>Native results</h2><div class="native-grid">'+''.join(native_cards)+'</div></section>' if native_cards else ''}<details><summary>Pinned inputs and provenance</summary><dl><dt>Base</dt><dd>{e(inputs["base"])}</dd><dt>Head</dt><dd>{e(inputs["head"])}</dd><dt>Policy</dt><dd>{e(inputs["policy"])}</dd><dt>Specification</dt><dd>{e(inputs["spec"]["path"])} · <a href="spec.md">Original text</a></dd><dt>Specification SHA-256</dt><dd>{e(inputs["spec"]["sha256"])}</dd><dt>Manifest SHA-256</dt><dd>{e((inputs.get("manifest") or {}).get("sha256","Not supplied"))}</dd></dl></details></main><iframe id="review-pane" title="Selected review section" hidden></iframe><script>{js}</script></body></html>'''

def validate(root,run):
    manifest=read(safe(run,"result.json"));inputs=manifest["inputs"]
    require(manifest["run_id"]==run.name and set(manifest["stages"])==set(STAGES),"Run identity differs")
    require(all(resolve(root,inputs[k])==inputs[k] for k in ("base","head","policy")),"Pinned revision unavailable")
    spec=spec_bytes(root,inputs["head"],inputs["spec"]["path"])
    require(digest(spec)==inputs["spec"]["sha256"] and safe(run,"spec.md").read_bytes()==spec,"Specification changed")
    if inputs.get("manifest"):require(digest(safe(run,"media-manifest.json").read_bytes())==inputs["manifest"]["sha256"],"Manifest changed")
    for stage,s in manifest["stages"].items():
        if s["status"]=="blocked":
            require("report" not in s and bool(s.get("reason")),"Blocked stage cannot publish report")
            continue
        fresh=verify_stage(root,run,inputs,stage,s["run_id"])
        require({k:v for k,v in s.items() if k!="origin"}==fresh,stage+" evidence or report changed")
    attention=None
    if manifest.get("version")==2:
        from maintenance import attention as derive_attention
        attention=derive_attention(root,manifest["stages"])
        require(attention==manifest.get("attention"),"Review maintenance guidance differs")
    expected=render(run,root,inputs,manifest["stages"],attention).encode()
    require(safe(run,"report.html").read_bytes()==expected and digest(expected)==manifest["report_sha256"],"Integrated report changed")
    expected_status="complete" if all(s["status"]=="complete" for s in manifest["stages"].values()) else "partial"
    require(manifest["status"]==expected_status,"Overall coverage differs")
    return manifest

def main():
    p=argparse.ArgumentParser(description=__doc__); modes=p.add_subparsers(dest="mode",required=True)
    for mode in ("run","validate"):
        q=modes.add_parser(mode);q.add_argument("--root",type=Path,required=True);q.add_argument("--run-id",required=True)
        if mode=="run":
            for k in ("base","head","policy","spec-path"):q.add_argument("--"+k,required=True)
            q.add_argument("--manifest",type=Path);q.add_argument("--ai",action="store_true");q.add_argument("--native",action="store_true")
            q.add_argument("--codex");q.add_argument("--context-provider",choices=("claude","codex"));q.add_argument("--model-timeout",type=int,default=180);q.add_argument("--stage-timeout",type=int,default=1800)
            q.add_argument("--parallel",type=int,default=2);q.add_argument("--no-open",action="store_true")
            for stage in STAGES:q.add_argument("--reuse-"+stage)
    a=p.parse_args();root=a.root.resolve(strict=True)
    require(git(root,"rev-parse","--show-toplevel").decode().strip()==str(root),"Explicit repository root required")
    if a.mode=="validate":result=validate(root,run_path(root,a.run_id))
    else:
        require(ID.fullmatch(a.run_id) and len(a.run_id)<=47,"Invalid or too long parent run ID")
        require(1<=a.parallel<=4 and 10<=a.model_timeout<=900 and 30<=a.stage_timeout<=7200,"Invalid execution limits")
        inputs,data=pin(root,a)
        for stage in STAGES:
            rid=getattr(a,"reuse_"+stage)
            if rid:require(ID.fullmatch(rid) and rid!=a.run_id,"Invalid reused run ID")
            else:require(not (root/".development/runs"/(a.run_id+"-"+stage)).exists(),"Child run already exists")
        run=run_path(root,a.run_id,True)
        (run/"spec.md").write_bytes(data)
        if inputs["manifest"]:
            raw=Path(inputs["manifest"]["source"]).read_bytes()
            require(digest(raw)==inputs["manifest"]["sha256"],"Manifest changed during pinning")
            (run/"media-manifest.json").write_bytes(raw)
        write(run/"inputs.json",inputs)
        stages={}
        with ThreadPoolExecutor(max_workers=a.parallel) as pool:
            futures={pool.submit(execute_stage,root,run,inputs,s,a):s for s in STAGES}
            for f in as_completed(futures):
                stages[futures[f]]=f.result()
        stages={k:stages[k] for k in STAGES}
        from maintenance import attention as derive_attention
        attention=derive_attention(root,stages)
        report=render(run,root,inputs,stages,attention);(run/"report.html").write_text(report)
        result={"version":2,"attention":attention,"run_id":run.name,"inputs":inputs,"stages":stages,
                "status":"complete" if all(s["status"]=="complete" for s in stages.values()) else "partial",
                "report_sha256":digest(report.encode())}
        write(run/"result.json",result)
        validate(root,run)
        if not a.no_open and sys.platform=="darwin":subprocess.run(["open",str(run/"report.html")],check=False)
    print(json.dumps({"status":result["status"],"stages":{k:v["status"] for k,v in result["stages"].items()},
                      "report":str(root/".development/runs"/a.run_id/"report.html")},ensure_ascii=False))
if __name__=="__main__":
    try:main()
    except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as exc:
        print(json.dumps({"status":"blocked","reason":str(exc)}),file=sys.stderr);sys.exit(2)
