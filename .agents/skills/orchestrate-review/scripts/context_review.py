"""Legacy v1 compatibility for immutable reports. New runs use Human Context Builder briefing.py."""
from pathlib import Path
import json
import sys
from html import escape

SKILLS=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(SKILLS/"review-standards/scripts"))
from semantic_review import schema_object
from native_checks import record

STR={"type":"string"}
INT={"type":"integer"}
REF=schema_object({"start":INT,"end":INT,"quote":STR})
BLOCK=schema_object({"title":STR,"layout":{"type":"string","enum":["text","flow","rules","comparison"]},
                     "items":{"type":"array","items":schema_object({"label":STR,"text":STR,"evidence":{"type":"array","items":REF}})}})
SCHEMA=schema_object({"title":STR,"sections":{"type":"array","items":BLOCK}})
AUDIT=schema_object({"approved":{"type":"boolean"},"reason":STR,"omissions":{"type":"array","items":STR}})

def require(x,msg):
    if not x:raise ValueError(msg)

def validate_draft(draft,spec):
    require(isinstance(draft,dict) and set(draft)=={"title","sections"},"Invalid context draft")
    require(isinstance(draft["title"],str) and 0<len(draft["title"].strip())<=150,"Invalid title")
    sections=draft["sections"]
    require(isinstance(sections,list) and 1<=len(sections)<=12,"Invalid section count")
    lines=spec.split("\n")
    for section in sections:
        require(set(section)==set(BLOCK["properties"]) and section["layout"] in ("text","flow","rules","comparison"),"Invalid section")
        require(isinstance(section["title"],str) and 0<len(section["title"].strip())<=120,"Invalid section title")
        require(isinstance(section["items"],list) and 1<=len(section["items"])<=30,"Invalid item count")
        for item in section["items"]:
            require(set(item)=={"label","text","evidence"} and all(isinstance(item[k],str) and 0<len(item[k].strip())<=2500 for k in ("label","text")),"Invalid context item")
            require(isinstance(item["evidence"],list) and 1<=len(item["evidence"])<=12,"Missing evidence")
            for r in item["evidence"]:
                require(set(r)=={"start","end","quote"} and type(r["start"]) is int and type(r["end"]) is int,"Invalid citation")
                a,b=r["start"],r["end"]
                require(1<=a<=b<=len(lines) and b-a<=20 and r["quote"].strip(),"Invalid citation range")
                # exact unique quote permits bounded line-number correction, without changing raw draft
                expected="\n".join(lines[a-1:b])
                if r["quote"]!=expected:
                    q=r["quote"].split("\n"); hits=[i+1 for i in range(len(lines)-len(q)+1) if lines[i:i+len(q)]==q]
                    require(len(hits)==1 and abs(hits[0]-a)<=5 and abs(hits[0]+len(q)-1-b)<=5,"Inexact specification quote")
    return draft

def render(spec,draft,reason):
    e=lambda x:escape(str(x),quote=True)
    title=draft["title"] if draft else next((line.lstrip("# ").strip() for line in spec.splitlines() if line.startswith("# ")),"Task specification")
    if draft:
        sections=[]
        for s in draft["sections"]:
            items="".join(f'<article><h3>{e(x["label"])}</h3><p>{e(x["text"])}</p></article>' for x in s["items"])
            sections.append(f'<section><h2>{e(s["title"])}</h2><div class="{e(s["layout"])}">{items}</div></section>')
        body="".join(sections)
    else:
        body=f'<section><h2>Original specification</h2><p class="note">{e(reason)}. This is the authoritative text, not an approved derived briefing.</p><pre>{e(spec)}</pre></section>'
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'"><title>{e(title)}</title><style>
*{{box-sizing:border-box}}body{{margin:0;background:#f3f5f9;color:#253044;font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}}main{{max-width:1000px;margin:auto;padding:24px clamp(12px,3vw,30px)}}h1{{font-size:30px;letter-spacing:-.035em}}h2{{font-size:20px;margin:0 0 14px}}h3{{font-size:14px;margin:0 0 6px}}section{{border:1px solid #dce3ed;background:#fff;border-radius:12px;padding:20px;margin:12px 0}}article{{padding:10px 12px;border-bottom:1px solid #e8edf3;min-width:0}}p{{margin:0;white-space:pre-wrap;overflow-wrap:anywhere}}.flow,.comparison{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,220px),1fr));gap:8px}}.flow article,.comparison article{{border:1px solid #d8e1ef;border-radius:8px;background:#f5f8fd}}.flow{{counter-reset:step}}.flow h3:before{{counter-increment:step;content:counter(step) ". ";color:#5278b4}}.rules article{{display:grid;grid-template-columns:minmax(110px,1fr) 3fr;gap:12px}}pre{{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit}}.note{{color:#657286}}@media(max-width:550px){{section{{padding:14px}}.rules article{{grid-template-columns:1fr;gap:4px}}}}</style></head><body><main><h1>{e(title)}</h1>{body}</main></body></html>'''

def verify(folder,spec):
    result=json.loads((folder/"result.json").read_text())
    def verify_record(rec):
        p=folder/rec["path"]
        require(p.resolve().is_relative_to(folder.resolve()) and p.is_file() and not p.is_symlink(),"Unsafe context artifact")
        require(record(p,folder)==rec,"Context artifact changed")
        return p
    require(verify_record(result["spec"]).read_text()==spec,"Context spec differs")
    draft=None
    for w in result["workers"].values():
        for k in ("stdout","stderr","schema","prompt","output"):
            if k in w:verify_record(w[k])
    if result["status"]=="complete":
        w,a=(result["workers"][k] for k in ("writer","audit"))
        require(w["session_id"] and a["session_id"] and w["session_id"]!=a["session_id"],"Independent sessions required")
        for x in (w,a):
            require(x["execution"]=="finished" and x["exit_code"]==0,"Worker not complete")
            events=[json.loads(l) for l in verify_record(x["stdout"]).read_text().splitlines() if l.strip()]
            require(any(t.get("type")=="thread.started" and t.get("thread_id")==x["session_id"] for t in events),"No session evidence")
        draft=validate_draft(json.loads(verify_record(w["output"]).read_text()),spec)
        audit=json.loads(verify_record(a["output"]).read_text())
        require(audit["approved"] is True and not audit["omissions"],"Context audit not approved")
    else:require(result["status"]=="partial","Unknown context state")
    require(verify_record(result["report"]).read_text()==render(spec,draft,result["reason"]),"Context report differs")
    return result
