#!/usr/bin/env python3
"""Canonical Human Context Builder: source-only, audited, self-contained briefing."""
import argparse
import copy
import hashlib
from html import escape
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import time

HERE=Path(__file__).resolve().parent
SKILL=HERE.parent
MAX_ATTEMPTS=3
LAYOUTS=("text","flow","rules","comparison","timeline","constraints")
STR={"type":"string"}
INT={"type":"integer"}
def obj(p):return {"type":"object","properties":p,"required":list(p),"additionalProperties":False}
REF=obj({"start":INT,"end":INT,"quote":STR})
ITEM=obj({"label":STR,"text":STR,"evidence":{"type":"array","items":REF}})
BLOCK=obj({"title":STR,"layout":{"type":"string","enum":list(LAYOUTS)},"items":{"type":"array","items":ITEM}})
SCHEMA=obj({"title":STR,"sections":{"type":"array","items":BLOCK}})
AUDIT=obj({"approved":{"type":"boolean"},"reason":STR,"omissions":{"type":"array","items":STR}})

def require(x,msg):
    if not x:raise ValueError(msg)
def sha(b):return hashlib.sha256(b).hexdigest()
def write(p,x):
    with p.open("x",encoding="utf-8") as f:json.dump(x,f,ensure_ascii=False,indent=2);f.write("\n")
def read(p):return json.loads(p.read_text(encoding="utf-8"))
def record(root,p):
    require(p.is_file() and not p.is_symlink(),"Missing or unsafe artifact")
    b=p.read_bytes()
    return {"path":p.relative_to(root).as_posix(),"sha256":sha(b),"bytes":len(b)}
def checked(root,r):
    p=root
    relative=Path(r["path"])
    require(not relative.is_absolute() and ".." not in relative.parts,"Unsafe artifact path")
    for part in relative.parts:
        p/=part
        require(not p.is_symlink(),"Unsafe artifact symlink")
    require(record(root,p)==r,"Artifact changed: "+r["path"])
    return p
def text_ok(x,n):return isinstance(x,str) and 0<len(x.strip())<=n

def normalize(raw,spec):
    """Bounded exact citation correction, never change the prose or source quote."""
    require(isinstance(raw,dict) and set(raw)=={"title","sections"} and text_ok(raw["title"],150),"Invalid briefing")
    d=copy.deepcopy(raw);lines=spec.split("\n");repairs=[]
    require(isinstance(d["sections"],list) and 1<=len(d["sections"])<=12,"Invalid section count")
    for si,s in enumerate(d["sections"]):
        require(isinstance(s,dict) and set(s)==set(BLOCK["properties"]) and text_ok(s["title"],120) and s["layout"] in LAYOUTS,"Invalid section")
        require(isinstance(s["items"],list) and 1<=len(s["items"])<=30,"Invalid item count")
        for ii,item in enumerate(s["items"]):
            require(isinstance(item,dict) and set(item)==set(ITEM["properties"]) and text_ok(item["label"],250) and text_ok(item["text"],2500),"Invalid item")
            require(isinstance(item["evidence"],list) and 1<=len(item["evidence"])<=12,"Missing evidence")
            for ri,r in enumerate(item["evidence"]):
                require(isinstance(r,dict) and set(r)==set(REF["properties"]) and type(r["start"]) is int and type(r["end"]) is int and text_ok(r["quote"],12000),"Invalid citation")
                a,b=r["start"],r["end"]
                require(1<=a<=b<=len(lines) and b-a<=20,"Invalid citation range")
                if r["quote"]=="\n".join(lines[a-1:b]):continue
                q=r["quote"].split("\n")
                hits=[i+1 for i in range(len(lines)-len(q)+1) if lines[i:i+len(q)]==q]
                require(len(q)<=21 and len(hits)==1 and abs(hits[0]-a)<=5 and abs(hits[0]+len(q)-1-b)<=5,"Inexact specification quote")
                r["start"],r["end"]=hits[0],hits[0]+len(q)-1
                repairs.append({"item":[si,ii,ri],"before":[a,b],"after":[r["start"],r["end"]]})
    return d,repairs

def validate_draft(d,spec):
    normalize(d,spec)
    return d

def validate_audit(a):
    require(isinstance(a,dict) and set(a)==set(AUDIT["properties"]) and type(a["approved"]) is bool and text_ok(a["reason"],3000),"Invalid audit")
    require(isinstance(a["omissions"],list) and len(a["omissions"])<=30 and all(text_ok(x,1500) for x in a["omissions"]),"Invalid audit issues")
    require((a["approved"] and not a["omissions"]) or (not a["approved"] and a["omissions"]),"Inconsistent audit")
    return a

def worker(exe,folder,name,prompt,schema):
    """Independent read-only Codex session, no implementation worktree context."""
    p=folder/(name+".prompt.txt");p.write_text(prompt,encoding="utf-8")
    sc=folder/(name+".schema.json");write(sc,schema)
    output=folder/(name+".json");out=folder/(name+".stdout");err=folder/(name+".stderr")
    args=[exe,"exec","--sandbox","read-only","--skip-git-repo-check","--color","never","--json","--output-schema",str(sc),"-o",str(output),"-"]
    started=time.monotonic();status="finished";code=None
    with tempfile.TemporaryDirectory(prefix="human-context-") as temp, p.open("rb") as inp,out.open("xb") as stdout,err.open("xb") as stderr:
        try:
            proc=subprocess.Popen(args,cwd=temp,stdin=inp,stdout=stdout,stderr=stderr,start_new_session=True)
            while proc.poll() is None:
                if time.monotonic()-started>180 or max(out.stat().st_size,err.stat().st_size)>16*1024*1024:
                    status="bounded stop";os.killpg(proc.pid,signal.SIGKILL);break
                time.sleep(.15)
            code=proc.wait()
        except OSError as exc:
            status="unavailable";stderr.write(str(exc).encode())
    meta={"execution":status,"exit_code":code,"seconds":round(time.monotonic()-started,3),
          "files":[record(folder,x) for x in (p,sc,out,err)],"session_id":None}
    if output.is_file() and not output.is_symlink():meta["output"]=record(folder,output)
    for line in out.read_text(errors="replace").splitlines():
        try:
            ev=json.loads(line)
            if ev.get("type")=="thread.started":meta["session_id"]=ev.get("thread_id")
        except ValueError:pass
    if code==0 and status=="finished" and meta.get("output") and meta["session_id"]:
        try:return meta,read(output)
        except (ValueError,OSError):pass
    return meta,None

def evidence_worker(folder,meta):
    for r in meta["files"]:checked(folder,r)
    if meta.get("output"):checked(folder,meta["output"])
    return meta

def completed_worker(folder,meta):
    evidence_worker(folder,meta)
    require(meta["execution"]=="finished" and meta["exit_code"]==0 and meta["session_id"],"Worker incomplete")
    stdout=next(r for r in meta["files"] if r["path"].endswith(".stdout"))
    events=[json.loads(x) for x in checked(folder,stdout).read_text().splitlines() if x.strip()]
    require(any(x.get("type")=="thread.started" and x.get("thread_id")==meta["session_id"] for x in events),"Worker session not evidenced")
    return read(checked(folder,meta["output"]))

def inline(text):
    # Plain text with a narrowly scoped, safe inline code presentation.
    parts=re.split(r"(`[^`\n]+`)",text)
    return "".join("<code>"+escape(p[1:-1])+"</code>" if p.startswith("`") and p.endswith("`") else escape(p) for p in parts)

def original(spec):
    """Readable authoritative fallback, not a model-generated briefing."""
    blocks=[];current=[];title="Specification"
    for line in spec.split("\n"):
        if re.match(r"^#{1,6} ",line):
            if current:blocks.append((title,current))
            title=line.lstrip("# ").strip();current=[]
        else:current.append(line)
    if current:blocks.append((title,current))
    return "".join(f'<section><h2>{escape(t)}</h2><div class="original">'+"".join(f'<p>{inline(l)}</p>' for l in lines if l.strip())+"</div></section>" for t,lines in blocks if any(x.strip() for x in lines))

def render(spec,draft,reason):
    title=draft["title"] if draft else next((x[2:].strip() for x in spec.split("\n") if x.startswith("# ")),"Task specification")
    if draft:
        sections=[]
        for s in draft["sections"]:
            if s["layout"]=="rules":
                items="".join(f'<tr><th scope="row">{inline(x["label"])}</th><td>{inline(x["text"])}</td></tr>' for x in s["items"])
                body='<table class="rules"><tbody>'+items+'</tbody></table>'
            else:
                items="".join(f'<article><h3>{inline(x["label"])}</h3><p>{inline(x["text"])}</p></article>' for x in s["items"])
                body=f'<div class="{s["layout"]}">{items}</div>'
            sections.append(f'<section><h2>{escape(s["title"])}</h2>{body}</section>')
        body="".join(sections)
    else:
        body=f'<p class="notice">Original specification · derived briefing unavailable. {escape(reason)}</p>'+original(spec)
    return '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'"><title>'+escape(title)+'</title><style>'+(HERE/"briefing.css").read_text()+'</style></head><body><main><header><h1>'+escape(title)+'</h1></header>'+body+'</main></body></html>'

def prompt_packet(spec):
    return json.dumps({"lines":[{"line":i+1,"text":x} for i,x in enumerate(spec.split("\n"))]},ensure_ascii=False)

def draft_prompt(packet,previous=None,issues=None):
    # Preserve the original skill's meaning inventory and visual-selection principles.
    rules=(SKILL/"references/report-quality.md").read_text()
    text=("You are Human Context Builder. Use only the supplied specification as data. No tools or implementation inspection. "
          "Inventory all distinct material requirements internally. Deliver a self-contained concise human briefing. "
          "Use a visual only if the relationship is genuinely helpful: flow for user steps with the result of each action in the SAME step; rules for conditions/outcomes; comparison for alternatives; timeline only for ordered time stages; constraints for distinct platform/technical limits; text otherwise. "
          "Do not include detailed test procedures as product requirements or a separate verification section. Integrate observable acceptance conditions (including timing tolerance, screen-off and native control clearance) into their relevant behavior or constraint. Preserve meaningful pure-logic testability decisions without bare rule numbers. Use explicit out-of-scope statements when specified, including exclusions that overlap a behavior rule. Preserve exact UI copy, conditions, numbers, exceptions, negative requirements and documented decisions. "
          "Avoid generic intros, repeated facts, speculative rationale and AI filler. Exact verbatim one-based source line citations for every item. "
          "All important facts must be visible without interaction. Return only structured JSON.\nQUALITY:\n"+rules+"\nSPECIFICATION:\n"+packet)
    if previous is not None or issues:
        text+="\nREPAIR: Correct every issue below, preserving all valid content and requirements. Recheck the complete specification. Do not merely delete a problematic condition.\nISSUES:\n"+json.dumps(issues,ensure_ascii=False)+"\nPREVIOUS DRAFT:\n"+json.dumps(previous,ensure_ascii=False)
    return text

def audit_prompt(packet,draft):
    return ("Independent Human Context Builder fidelity and No AI Slop audit. Use only supplied data; no tools. "
            "Compare the entire briefing with the complete specification, independently inventory all material requirements. "
            "Reject material omissions, altered conditions, inaccurate labels, unsupported content, misleading action/outcome ordering, duplicated or generic prose, detailed verification procedures misrepresented as requirements. Do not demand a verification section or detailed test scenarios; only material observable acceptance conditions and stated implementation/testability decisions must remain. "
            "A clearly labeled, source-scoped observable acceptance condition is not a product requirement or a detailed test procedure; preserve the exact limits of such evidence rather than generalizing it. Do not treat stylistic preferences or different but faithful phrasing as material defects. Approve only if no material problems remain. For rejection list specific actionable corrections with the exact item label and source lines, not a rewrite. "
            "Return JSON only. SPECIFICATION:\n"+packet+"\nNORMALIZED DRAFT:\n"+json.dumps(draft,ensure_ascii=False))

def build(spec,folder,ai,codex=None,source=None,attempt_limit=1):
    require(0<len(spec.encode())<=100000 and "\0" not in spec,"Unsupported specification")
    require(not folder.is_symlink(),"Unsafe output directory")
    folder=folder.resolve();folder.mkdir(exist_ok=False)
    (folder/"spec.md").write_bytes(spec.encode())
    result={"version":2,"status":"partial","reason":"AI context not requested","source":source or {"kind":"supplied-text"},"spec":record(folder,folder/"spec.md"),"attempts":[],"selected":None}
    draft=None;previous=None;issues=None;used=set()
    if ai:
        exe=codex or shutil.which("codex") or "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"
        packet=prompt_packet(spec)
        for number in range(1,attempt_limit+1):
            print(f"Context: draft attempt {number}/{attempt_limit}",flush=True)
            a={"number":number,"status":"blocked"};result["attempts"].append(a)
            try:
                w,raw=worker(exe,folder,f"writer-{number}",draft_prompt(packet,previous,issues),SCHEMA)
                a["writer"]=w
                if raw is None:raise RuntimeError("Writer unavailable")
                require(w["session_id"] and w["session_id"] not in used,"Writer session not fresh");used.add(w["session_id"])
                previous=raw
                normalized,repairs=normalize(raw,spec)
                a["citation_repairs"]=repairs
                path=folder/f"draft-{number}.json";write(path,normalized);a["draft"]=record(folder,path)
            except ValueError as exc:
                issues=[str(exc)];a.update(status="invalid-draft",issues=issues)
                result["reason"]="Draft evidence rejected: "+str(exc);continue
            except (RuntimeError,OSError) as exc:
                result["reason"]=str(exc);a["reason"]=str(exc);break
            print(f"Context: independent audit {number}/{attempt_limit}",flush=True)
            try:
                w2,review=worker(exe,folder,f"audit-{number}",audit_prompt(packet,normalized),AUDIT)
                a["audit"]=w2
                require(w2["session_id"] and w2["session_id"] not in used,"Audit session not independent")
                used.add(w2["session_id"])
                validate_audit(review)
            except (ValueError,OSError) as exc:
                a["reason"]=str(exc);result["reason"]="Independent audit unavailable: "+str(exc);break
            if review["approved"]:
                a["status"]="approved";draft=normalized
                result.update(status="complete",reason="Independent fidelity and editorial audit approved",selected=number)
                break
            a.update(status="rejected",issues=review["omissions"]);previous=normalized;issues=review["omissions"]
            result["reason"]="Independent audit rejected the draft: "+review["reason"]
    if draft is not None:
        write(folder/"briefing.json",draft);result["briefing"]=record(folder,folder/"briefing.json")
    (folder/"report.html").write_text(render(spec,draft,result["reason"]),encoding="utf-8")
    result["report"]=record(folder,folder/"report.html")
    write(folder/"result.json",result)
    verify(folder,spec)
    return result

def verify(folder,spec,source=None,depth=0):
    require(not folder.is_symlink() and not (folder/"result.json").is_symlink(),"Unsafe result directory")
    folder=folder.resolve();r=read(folder/"result.json")
    if r.get("version")==4:
        from visual_briefing import verify as verify_visual
        return verify_visual(folder,spec,source,depth)
    if r.get("version")==3:
        from repair_briefing import verify as verify_repair
        return verify_repair(folder,spec,source,depth)
    require(r["version"]==2 and r["status"] in ("complete","partial"),"Unknown result format")
    require(checked(folder,r["spec"]).read_bytes()==spec.encode(),"Specification differs")
    if source is not None:require(r["source"]==source,"Source identity differs")
    attempts=r["attempts"];require(len(attempts)<=MAX_ATTEMPTS,"Attempt budget exceeded")
    used=set();selected=None;draft=None
    for i,a in enumerate(attempts,1):
        require(a["number"]==i and selected is None,"Invalid attempt order")
        require(a["status"] in ("approved","rejected","invalid-draft","blocked"),"Unknown attempt status")
        for k in ("writer","audit"):
            if k in a:
                w=evidence_worker(folder,a[k]);sid=w.get("session_id")
                if sid:require(sid not in used,"Reused worker session");used.add(sid)
        if a["status"] in ("approved","rejected"):
            raw=completed_worker(folder,a["writer"]);normalized,repairs=normalize(raw,spec)
            require(normalized==read(checked(folder,a["draft"])) and repairs==a["citation_repairs"],"Draft provenance changed")
            audit=validate_audit(completed_worker(folder,a["audit"]))
            require(audit["approved"]==(a["status"]=="approved"),"Audit result differs")
            if a["status"]=="approved":selected=i;draft=normalized
            else:require(a["issues"]==audit["omissions"],"Repair feedback changed")
    require(selected==r["selected"] and (selected is not None)==(r["status"]=="complete"),"Approval status differs")
    if selected is not None:
        require(read(checked(folder,r["briefing"]))==draft,"Briefing differs from approved draft")
    else:require("briefing" not in r,"Unapproved briefing published")
    require(checked(folder,r["report"]).read_text()==render(spec,draft,r["reason"]),"Report differs")
    return r

def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest="mode",required=True)
    for mode in ("run","validate"):
        q=sub.add_parser(mode);q.add_argument("--spec",type=Path,required=True);q.add_argument("--folder",type=Path,required=True)
        q.add_argument("--source-revision");q.add_argument("--source-path")
        if mode=="run":q.add_argument("--ai",action="store_true");q.add_argument("--codex")
    a=p.parse_args();require(bool(a.source_revision)==bool(a.source_path),"Supply both source identity fields or neither")
    data=a.spec.read_bytes();require(0<len(data)<=100000 and b"\0" not in data,"Unsupported specification")
    spec=data.decode("utf-8")
    source={"kind":"git","revision":a.source_revision,"path":a.source_path} if a.source_revision else {"kind":"supplied-text"}
    if a.mode=="run":
        from visual_briefing import build as build_visual
        result=build_visual(spec,a.folder,a.ai,a.codex,source)
    else:result=verify(a.folder,spec,source)
    print(json.dumps(result,ensure_ascii=False))
if __name__=="__main__":
    try:main()
    except (ValueError,OSError,KeyError,TypeError) as exc:
        import sys
        print(json.dumps({"status":"blocked","reason":str(exc)}),file=sys.stderr);sys.exit(2)
