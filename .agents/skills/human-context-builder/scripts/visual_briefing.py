"""Visual-first, source-audited presentation of an approved Human Context briefing."""
import argparse
from html import escape
import json
from pathlib import Path
import shutil
import sys
import tempfile

import briefing as b

HERE=Path(__file__).resolve().parent
LAYOUTS=("wireflow","timeline","decision","lifecycle","flow","comparison","constraints","map","text")
KINDS=("media","control","row","option","toast","text")
STR=b.STR
REF=b.obj({"section":b.INT,"item":b.INT})
ELEMENT=b.obj({"kind":{"type":"string","enum":list(KINDS)},"label":STR,"value":STR,"state":{"type":"string","enum":["","checked"]}})
ITEM=b.obj({"label":STR,"text":STR,"refs":{"type":"array","items":REF},"elements":{"type":"array","items":ELEMENT}})
SECTION=b.obj({"title":STR,"layout":{"type":"string","enum":list(LAYOUTS)},"items":{"type":"array","items":ITEM}})
SCHEMA=b.obj({"problem":STR,"outcome":STR,"overview_refs":{"type":"array","items":REF},"sections":{"type":"array","items":SECTION}})

def validate_plan(plan,draft):
    b.require(isinstance(plan,dict) and set(plan)==set(SCHEMA["properties"]),"Invalid visual plan")
    def text(s,n,empty=False):
        b.require(isinstance(s,str) and (empty or s.strip()) and len(s)<=n,"Invalid or overlong visual label")
    def refs(rs):
        b.require(isinstance(rs,list) and 1<=len(rs)<=15,"Missing visual evidence references")
        seen=set()
        for r in rs:
            b.require(isinstance(r,dict) and set(r)=={"section","item"} and type(r["section"]) is int and type(r["item"]) is int,"Invalid visual reference")
            si,ii=r["section"],r["item"]
            b.require(0<=si<len(draft["sections"]) and 0<=ii<len(draft["sections"][si]["items"]) and (si,ii) not in seen,"Unknown or duplicate briefing item")
            seen.add((si,ii))
    text(plan["problem"],180);text(plan["outcome"],180);refs(plan["overview_refs"])
    b.require(isinstance(plan["sections"],list) and 1<=len(plan["sections"])<=8,"Invalid visual section count")
    for s in plan["sections"]:
        b.require(isinstance(s,dict) and set(s)==set(SECTION["properties"]) and s["layout"] in LAYOUTS,"Invalid visual section")
        text(s["title"],85)
        b.require(isinstance(s["items"],list) and 1<=len(s["items"])<=12,"Invalid visual item count")
        for item in s["items"]:
            b.require(isinstance(item,dict) and set(item)==set(ITEM["properties"]),"Invalid visual item")
            text(item["label"],80);text(item["text"],240,True);refs(item["refs"])
            es=item["elements"]
            b.require(isinstance(es,list) and len(es)<=12,"Invalid UI element list")
            b.require((s["layout"]=="wireflow" and bool(es)) or (s["layout"]!="wireflow" and not es),"UI elements belong only in a wireflow")
            for el in es:
                b.require(isinstance(el,dict) and set(el)==set(ELEMENT["properties"]) and el["kind"] in KINDS and el["state"] in ("","checked"),"Invalid UI element")
                text(el["label"],100);text(el["value"],100,True)
                b.require(el["state"]=="" or el["kind"]=="option","Invalid selected state")
    return plan

def element(x):
    kind=x["kind"];label=b.inline(x["label"]);value=b.inline(x["value"])
    if kind=="media":
        return '<div class="ui-media"><span>'+label+'</span><span class="play-glyph" aria-hidden="true">▷</span></div>'
    if kind=="control":
        return '<div class="ui-control"><span>'+label+'</span><small>'+value+'</small></div>'
    if kind=="option":
        mark='<span class="checkmark" aria-label="Selected">✓</span>' if x["state"]=="checked" else '<span class="option-space"></span>'
        return '<div class="ui-option">'+label+mark+'</div>'
    if kind=="toast":return '<div class="ui-toast">'+label+'</div>'
    return '<div class="ui-'+kind+'"><span>'+label+'</span><span>'+value+'</span></div>'

def render(draft,plan):
    e=lambda x:escape(str(x),quote=True)
    parts=[]
    for s in plan["sections"]:
        layout=s["layout"];title=e(s["title"])
        if layout=="decision":
            body='<table class="decision"><thead><tr><th scope="col">When</th><th scope="col">Outcome</th></tr></thead><tbody>'+''.join('<tr><th scope="row">'+b.inline(i["label"])+'</th><td>'+b.inline(i["text"])+'</td></tr>' for i in s["items"])+'</tbody></table>'
        else:
            cards=[]
            for i in s["items"]:
                visual='<div class="ui-screen">'+''.join(element(x) for x in i["elements"])+'</div>' if layout=="wireflow" else ""
                cards.append('<article><h3>'+b.inline(i["label"])+'</h3>'+visual+('<p>'+b.inline(i["text"])+'</p>' if i["text"] else '')+'</article>')
            body='<div class="visual-grid '+layout+'">'+''.join(cards)+'</div>'
        parts.append('<section class="visual-section"><h2>'+title+'</h2>'+body+'</section>')
    details=[]
    for s in draft["sections"]:
        details.append('<details class="detail-group"><summary>'+e(s["title"])+'</summary><div class="detail-content">'+''.join('<article><h3>'+b.inline(i["label"])+'</h3><p>'+b.inline(i["text"])+'</p></article>' for i in s["items"])+'</div></details>')
    return '''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"><title>'''+e(draft["title"])+'''</title><style>'''+(HERE/"visual_briefing.css").read_text()+'''</style></head><body><main><header><h1>'''+e(draft["title"])+'''</h1><div class="overview"><div><span>Before</span><strong>'''+b.inline(plan["problem"])+'''</strong></div><span class="overview-arrow" aria-hidden="true">→</span><div><span>Expected outcome</span><strong>'''+b.inline(plan["outcome"])+'''</strong></div></div></header><div id="quick-context">'''+''.join(parts)+'''</div><section id="details"><h2>Detailed requirements</h2><p class="muted">The full approved briefing, including technical decisions and acceptance conditions.</p>'''+''.join(details)+'''</section></main></body></html>'''

def verify(folder,spec,source=None,depth=0):
    b.require(depth<=1,"Nested visual presentations are not supported")
    r=b.read(folder/"result.json")
    b.require(r["version"]==4 and r["status"] in ("complete","partial"),"Invalid visual result")
    b.require(b.checked(folder,r["spec"]).read_bytes()==spec.encode(),"Specification differs")
    if source is not None:b.require(r["source"]==source,"Source identity differs")
    b.checked(folder,r["prior"])
    prior=b.verify(folder/"prior",spec,r["source"])
    b.require(prior["status"]=="complete" and prior["version"] in (2,3),"Prior briefing must be approved")
    draft=b.read(b.checked(folder/"prior",prior["briefing"]))
    b.require(b.read(b.checked(folder,r["briefing"]))==draft,"Approved detailed briefing changed")
    for key in ("writer","audit"):
        if r.get(key):b.evidence_worker(folder,r[key])
    if r["status"]=="complete":
        plan=validate_plan(b.read(b.checked(folder,r["visual"])),draft)
        if r.get("writer"):
            b.require(b.completed_worker(folder,r["writer"])==plan,"Visual writer output differs")
            b.require(r["writer"]["session_id"]!=r["audit"]["session_id"],"Audit must be independent")
        else:
            b.require(b.read(b.checked(folder,r["explicit_plan"]))==plan,"Explicit plan differs")
        audit=b.validate_audit(b.completed_worker(folder,r["audit"]))
        b.require(audit["approved"],"Visual plan not approved")
        expected=render(draft,plan)
    else:
        b.require("visual" not in r,"Unapproved visuals published")
        expected=b.checked(folder/"prior",prior["report"]).read_text()
    b.require(b.checked(folder,r["report"]).read_text()==expected,"Visual report differs")
    return r

def enhance(previous,folder,spec,source,codex=None,plan_file=None,provider=None,worker_executable=None):
    old=b.verify(previous,spec,source)
    b.require(old["status"]=="complete" and old["version"] in (2,3),"Need approved content before visual composition")
    draft=b.read(b.checked(previous,old["briefing"]))
    b.require(not folder.exists() and not folder.is_symlink(),"Output already exists")
    folder=folder.resolve();folder.mkdir()
    from repair_briefing import safe_copy
    safe_copy(previous,folder/"prior")
    (folder/"spec.md").write_bytes(spec.encode());b.write(folder/"briefing.json",draft)
    r={"version":4,"status":"partial","reason":"Visual presentation not approved","source":source,
       "spec":b.record(folder,folder/"spec.md"),"prior":b.record(folder,folder/"prior/result.json"),
       "briefing":b.record(folder,folder/"briefing.json")}
    exe=b.mw.select_worker(provider,codex=codex,executable=worker_executable)
    packet=json.dumps(draft,ensure_ascii=False);plan=None
    try:
        if plan_file:
            candidate=validate_plan(b.read(plan_file),draft)
            b.write(folder/"explicit-plan.json",candidate);r["explicit_plan"]=b.record(folder,folder/"explicit-plan.json")
        else:
            print("Human Context: select and compose visual overview",flush=True)
            prompt=("Design a rapid context-switching briefing from the APPROVED CONTENT and specification only. No tools. "
                    "Choose representations by the central change: wireflow for actual specified screens or controls, timeline for time, decision for conditional behavior, lifecycle for retain/restart/end, map for boundaries, comparison for alternatives. "
                    "Use genuine schematic UI elements only when specified; no invented screens, controls, layout detail, architecture or curve. Use short labels and fragments, not paragraph cards. "
                    "Lead with a short problem/outcome, then one main visual and only complementary visuals that reduce mental reconstruction. Aim for 150–300 words in the visual overview when feasible. "
                    "All essential interaction and outcome distinctions must be visible; complete approved detailed content remains separately expandable, so do not repeat technical prose. Preserve exact UI strings, state and platform conditions; don't generalize acceptance checks. "
                    "Use exact zero-based section/item refs for each claim to the approved content. Elements are only for wireflow; media is a schematic placeholder, control a specified control, row a label/value, option may be checked only for a sourced state, toast exact copy, text otherwise. "
                    "Return JSON only. APPROVED CONTENT:\n"+packet+"\nSPECIFICATION:\n"+spec)
            w,raw=b.worker(exe,folder,"visual-writer",prompt,SCHEMA);r["writer"]=w
            candidate=validate_plan(raw,draft)
        print("Human Context: independent visual fidelity and editorial audit",flush=True)
        prompt=("Audit this visual overview independently against the specification and complete already-approved briefing. "
                "The full approved briefing remains byte-for-byte unchanged in expandable details; the overview is a quick orientation, not a replacement for every technical detail. "
                "Reject unsupported visual elements, wrong ordering, conditions, copy, scope, timing or misleading omitted central behavior; reject visuals that merely restate paragraphs or materially obscure the main change. "
                "Do not demand every detail in the overview, invent test scenarios, or reject for stylistic preference. Distinguish illustrative UI placeholders from actual app designs. "
                "Check each reference and whether concise visual labels accurately represent its source. Approve if the overview is faithful, useful and compact. Return JSON only.\nSPECIFICATION:\n"+spec+"\nAPPROVED CONTENT:\n"+packet+"\nVISUAL OVERVIEW:\n"+json.dumps(candidate,ensure_ascii=False))
        w,audit=b.worker(exe,folder,"visual-audit",prompt,b.AUDIT);r["audit"]=w
        b.validate_audit(audit)
        b.require(w.get("session_id") and (not r.get("writer") or w["session_id"]!=r["writer"]["session_id"]),"Visual audit not independent")
        if audit["approved"]:
            plan=candidate;b.write(folder/"visual.json",plan);r["visual"]=b.record(folder,folder/"visual.json")
            r.update(status="complete",reason="Approved briefing with independently audited visual overview")
        else:r["reason"]="Visual overview rejected: "+audit["reason"]
    except (ValueError,KeyError,TypeError,OSError) as exc:r["reason"]="Visual overview unavailable: "+str(exc)
    (folder/"report.html").write_text(render(draft,plan) if plan else b.checked(previous,old["report"]).read_text())
    r["report"]=b.record(folder,folder/"report.html");b.write(folder/"result.json",r)
    verify(folder,spec,source)
    return r

def build(spec,folder,ai,codex,source,provider=None,worker_executable=None):
    if not ai:return b.build(spec,folder,False,codex,source,provider=provider,worker_executable=worker_executable)
    b.require(not folder.exists() and not folder.is_symlink(),"Output already exists")
    with tempfile.TemporaryDirectory(prefix="context-base-",dir=folder.parent) as temp:
        base=Path(temp)/"base"
        r=b.build(spec,base,True,codex,source,provider=provider,worker_executable=worker_executable)
        if r["status"]!="complete":
            shutil.move(str(base),str(folder));return r
        return enhance(base,folder,spec,source,codex,provider=provider,worker_executable=worker_executable)

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--previous",type=Path,required=True);p.add_argument("--folder",type=Path,required=True)
    p.add_argument("--spec",type=Path,required=True);p.add_argument("--source-revision",required=True);p.add_argument("--source-path",required=True)
    p.add_argument("--plan",type=Path);p.add_argument("--codex");p.add_argument("--provider",choices=b.mw.PROVIDERS);p.add_argument("--worker-executable")
    a=p.parse_args()
    try:
        r=enhance(a.previous,a.folder,a.spec.read_bytes().decode(),{"kind":"git","revision":a.source_revision,"path":a.source_path},a.codex,a.plan,a.provider,a.worker_executable)
        print(json.dumps({"status":r["status"],"reason":r["reason"]},ensure_ascii=False))
    except (ValueError,OSError,KeyError,TypeError) as exc:
        print(json.dumps({"status":"blocked","reason":str(exc)}),file=sys.stderr);sys.exit(2)
