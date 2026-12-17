"""Targeted Human Context repairs. Preserve every item outside the audit scope."""
import argparse
import copy
import json
import re
from pathlib import Path
import shutil
import sys

import briefing as b

PATCH=b.obj({"replacements":{"type":"array","items":b.obj({"section":b.INT,"item":b.INT,"replacement":b.ITEM})}})
MAX_PATCHES=2
MAX_CHAIN=6

def targets(draft,issues):
    """Map explicit named audit locations to item indexes; unresolved feedback is not guessed."""
    found={};unmapped=[]
    for issue in issues:
        q=issue.casefold()
        hits=[]
        for si,section in enumerate(draft["sections"]):
            for ii,item in enumerate(section["items"]):
                label=item["label"].casefold()
                if len(label)>=5 and label in q:
                    hits.append((si,ii))
        if not hits:
            # Auditors may cite the exact problematic wording rather than the item label.
            quotes=re.findall(r'“([^”]+)”|"([^"]+)"|`([^`]+)`',issue)
            for phrase in (next((x for x in q if x),"").casefold() for q in quotes):
                if len(phrase)<8:continue
                matches=[(si,ii) for si,section in enumerate(draft["sections"])
                         for ii,item in enumerate(section["items"]) if phrase in item["text"].casefold()]
                if len(matches)==1:hits.extend(matches)
        if not hits:
            unmapped.append(issue)
        for key in sorted(set(hits)):
            found.setdefault(key,[]).append(issue)
    return [{"section":s,"item":i,"issues":v} for (s,i),v in sorted(found.items())],unmapped

def latest(folder,r):
    if r["status"]=="complete":
        return b.read(b.checked(folder,r["briefing"])),[]
    for a in reversed(r["attempts"]):
        if a["status"]=="rejected":
            return b.read(b.checked(folder,a["draft"])),a["issues"]
    return None,[]

def explicit_patch(draft,issues,document,spec):
    """An operator-scoped patch is bound to the rejected draft and exact audit feedback."""
    b.require(isinstance(document,dict) and set(document)=={"draft_sha256","issues","mappings","patch"},"Invalid explicit patch")
    digest=b.sha(json.dumps(draft,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode())
    b.require(document["draft_sha256"]==digest and document["issues"]==issues,"Patch belongs to a different draft or audit")
    mapped={};covered=set()
    for x in document["mappings"]:
        b.require(set(x)=={"issue","section","item","reason"} and all(type(x[k]) is int for k in ("issue","section","item")),"Invalid mapping")
        n,si,ii=x["issue"],x["section"],x["item"]
        b.require(0<=n<len(issues) and 0<=si<len(draft["sections"]) and 0<=ii<len(draft["sections"][si]["items"]) and b.text_ok(x["reason"],1500),"Invalid explicit scope")
        key=(si,ii)
        b.require(n not in mapped.get(key,[]),"Duplicate issue mapping")
        mapped.setdefault(key,[]).append(n);covered.add(n)
    b.require(covered==set(range(len(issues))),"Every audit issue must be scoped")
    scope=[{"section":si,"item":ii,"issues":[issues[n] for n in sorted(ns)]} for (si,ii),ns in sorted(mapped.items())]
    normalized,repairs=apply_patch(draft,document["patch"],scope,spec)
    return scope,normalized,repairs

def apply_patch(draft,raw,scope,spec):
    b.require(isinstance(raw,dict) and set(raw)=={"replacements"} and isinstance(raw["replacements"],list),"Invalid patch")
    allowed={(x["section"],x["item"]) for x in scope}
    seen=set();d=copy.deepcopy(draft)
    for p in raw["replacements"]:
        b.require(isinstance(p,dict) and set(p)=={"section","item","replacement"} and type(p["section"]) is int and type(p["item"]) is int,"Invalid replacement")
        key=(p["section"],p["item"])
        b.require(key in allowed and key not in seen,"Patch modifies an unapproved item")
        seen.add(key);d["sections"][key[0]]["items"][key[1]]=p["replacement"]
    b.require(seen==allowed,"Patch must address every scoped item")
    normalized,repairs=b.normalize(d,spec)
    for si,s in enumerate(draft["sections"]):
        for ii,item in enumerate(s["items"]):
            if (si,ii) not in allowed:
                b.require(normalized["sections"][si]["items"][ii]==item,"Unrelated item changed")
    return normalized,repairs

def safe_copy(old,new):
    for p in old.rglob("*"):
        b.require(not p.is_symlink(),"Unsafe prior artifact")
    b.require(sum(p.stat().st_size for p in old.rglob("*") if p.is_file())<=64*1024*1024,"Prior evidence too large")
    shutil.copytree(old,new)

def verify(folder,spec,source=None,depth=0):
    b.require(depth<MAX_CHAIN,"Repair history exceeds validation limit")
    r=b.read(folder/"result.json")
    b.require(r["version"]==3 and r["status"] in ("complete","partial"),"Unknown repair result")
    b.require(b.checked(folder,r["spec"]).read_bytes()==spec.encode(),"Specification differs")
    if source is not None:b.require(r["source"]==source,"Source identity differs")
    prior=folder/"prior"
    b.require(not prior.is_symlink(),"Unsafe prior folder")
    b.checked(folder,r["prior"])
    old=b.verify(prior,spec,r["source"],depth=depth+1)
    draft,issues=latest(prior,old)
    b.require(draft is not None and issues,"No rejected draft to repair")
    attempts=r["attempts"];b.require(len(attempts)<=MAX_PATCHES,"Patch budget exceeded")
    sessions=set()
    selected=None;approved=None
    for i,a in enumerate(attempts,1):
        b.require(a["number"]==i and selected is None,"Invalid patch order")
        if a.get("explicit_patch"):
            document=b.read(b.checked(folder,a["explicit_patch"]))
            scope,patched,patch_repairs=explicit_patch(draft,issues,document,spec)
            unmapped=[]
        else:
            scope,unmapped=targets(draft,issues)
        b.require(a["scope"]==scope and a["unmapped"]==unmapped,"Patch scope differs")
        for k in ("writer","audit"):
            if k in a:
                w=b.evidence_worker(folder,a[k]);sid=w.get("session_id")
                if sid:b.require(sid not in sessions,"Reused repair session");sessions.add(sid)
        if a["status"] in ("approved","rejected"):
            b.require(scope and not unmapped,"Unresolved scope")
            normalized,repairs=(patched,patch_repairs) if a.get("explicit_patch") else apply_patch(draft,b.completed_worker(folder,a["writer"]),scope,spec)
            b.require(normalized==b.read(b.checked(folder,a["draft"])) and repairs==a["citation_repairs"],"Patched draft differs")
            audit=b.validate_audit(b.completed_worker(folder,a["audit"]))
            b.require(audit["approved"]==(a["status"]=="approved"),"Audit mismatch")
            if audit["approved"]:selected=i;approved=normalized
            else:
                b.require(a["issues"]==audit["omissions"],"Feedback differs")
                draft,issues=normalized,audit["omissions"]
        else:
            b.require(a["status"]=="blocked" and i==len(attempts),"Invalid blocked attempt")
    b.require(selected==r["selected"] and (selected is not None)==(r["status"]=="complete"),"Approval differs")
    if approved is not None:b.require(b.read(b.checked(folder,r["briefing"]))==approved,"Approved briefing differs")
    else:b.require("briefing" not in r,"Unapproved briefing published")
    b.require(b.checked(folder,r["report"]).read_text()==b.render(spec,approved,r["reason"]),"Report differs")
    return r

def repair(previous,folder,spec,source,codex=None,patch_file=None,provider=None,worker_executable=None):
    previous=previous.resolve();b.require(not folder.exists() and not folder.is_symlink(),"Output already exists")
    old=b.verify(previous,spec,source)
    draft,issues=latest(previous,old)
    b.require(old["status"]=="partial" and draft is not None and issues,"No audited rejected draft to repair")
    folder=folder.resolve();folder.mkdir()
    safe_copy(previous,folder/"prior")
    (folder/"spec.md").write_bytes(spec.encode())
    r={"version":3,"status":"partial","reason":"Repair not approved","source":source,"spec":b.record(folder,folder/"spec.md"),
       "prior":b.record(folder,folder/"prior/result.json"),"attempts":[],"selected":None}
    exe=b.mw.select_worker(provider,codex=codex,executable=worker_executable)
    packet=b.prompt_packet(spec);approved=None;used=set()
    for n in range(1,MAX_PATCHES+1):
        document=b.read(patch_file) if n==1 and patch_file else None
        if document is not None:
            scope,patched,patch_repairs=explicit_patch(draft,issues,document,spec)
            unmapped=[]
        else:
            scope,unmapped=targets(draft,issues)
        a={"number":n,"status":"blocked","scope":scope,"unmapped":unmapped};r["attempts"].append(a)
        if document is not None:
            explicit=folder/"explicit-patch.json";b.write(explicit,document);a["explicit_patch"]=b.record(folder,explicit)
        if not scope or unmapped:
            r["reason"]="Audit feedback needs explicit item targeting; no unsafe rewrite attempted"
            break
        try:
            print(f"Context repair {n}/{MAX_PATCHES}: {len(scope)} targeted items",flush=True)
            selected=[{**x,"current":draft["sections"][x["section"]]["items"][x["item"]]} for x in scope]
            prompt=("Repair only the listed items, based on the exact specification and their audit feedback. "
                    "Return one replacement ITEM for each specified section/item index. Do not add or remove items, change other sections, or alter their content. "
                    "Keep original labels unless feedback requires a change. Preserve every valid condition, exact UI text and citations. "
                    "Use the whole draft as read-only context to avoid duplication. Only correct the named issues. "
                    "For each replacement use exact verbatim source citations with one-based inclusive lines. Copy the entire source line text, including Markdown list markers, numbers and indentation; for multiple lines join the complete text values with newline. Return JSON only.\nSPEC:\n"+packet+
                    "\nTARGETS:\n"+json.dumps(selected,ensure_ascii=False)+"\nREAD-ONLY FULL DRAFT:\n"+json.dumps(draft,ensure_ascii=False))
            if document is not None:
                normalized,repairs=patched,patch_repairs
            else:
                w,raw=b.worker(exe,folder,f"patch-{n}",prompt,PATCH);a["writer"]=w
                b.require(raw is not None and w["session_id"] not in used and w["session_id"],"Repair writer unavailable");used.add(w["session_id"])
                normalized,repairs=apply_patch(draft,raw,scope,spec)
            a["citation_repairs"]=repairs
            p=folder/f"draft-{n}.json";b.write(p,normalized);a["draft"]=b.record(folder,p)
            print(f"Context repair {n}/{MAX_PATCHES}: independent full audit",flush=True)
            w2,audit=b.worker(exe,folder,f"audit-{n}",b.audit_prompt(packet,normalized),b.AUDIT);a["audit"]=w2
            b.require(w2["session_id"] and w2["session_id"] not in used,"Audit not independent");used.add(w2["session_id"])
            b.validate_audit(audit)
            if audit["approved"]:
                a["status"]="approved";approved=normalized
                r.update(status="complete",reason="Targeted repair independently approved",selected=n);break
            a.update(status="rejected",issues=audit["omissions"]);draft,issues=normalized,audit["omissions"]
            r["reason"]="Independent audit rejected repair: "+audit["reason"]
        except (ValueError,OSError,KeyError,TypeError) as exc:
            a["reason"]=str(exc);r["reason"]="Repair blocked: "+str(exc);break
    if approved is not None:
        b.write(folder/"briefing.json",approved);r["briefing"]=b.record(folder,folder/"briefing.json")
    (folder/"report.html").write_text(b.render(spec,approved,r["reason"]));r["report"]=b.record(folder,folder/"report.html")
    b.write(folder/"result.json",r);verify(folder,spec,source);return r

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--previous",type=Path,required=True);p.add_argument("--folder",type=Path,required=True)
    p.add_argument("--spec",type=Path,required=True);p.add_argument("--source-revision",required=True);p.add_argument("--source-path",required=True);p.add_argument("--codex");p.add_argument("--provider",choices=b.mw.PROVIDERS);p.add_argument("--worker-executable");p.add_argument("--patch-file",type=Path)
    a=p.parse_args()
    try:
        r=repair(a.previous,a.folder,a.spec.read_bytes().decode(),{"kind":"git","revision":a.source_revision,"path":a.source_path},a.codex,a.patch_file,a.provider,a.worker_executable)
        print(json.dumps({"status":r["status"],"reason":r["reason"]},ensure_ascii=False))
    except (ValueError,OSError,KeyError,TypeError) as e:
        print(json.dumps({"status":"blocked","reason":str(e)}),file=sys.stderr);sys.exit(2)
