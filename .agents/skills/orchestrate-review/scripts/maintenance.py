"""Read-only review maintenance guidance, separate from product findings."""
from pathlib import Path
import sys

SCRIPTS=Path(__file__).resolve().parents[2]/"human-context-builder/scripts"
if str(SCRIPTS) not in sys.path:sys.path.insert(0,str(SCRIPTS))
import briefing as b
import repair_briefing as repair

def entry(stage,action,title,reason,items=None):
    return {"stage":stage,"action":action,"title":title,"reason":reason,"items":items or []}

def attention(root,stages):
    """Only derive guidance from already validated stage outputs; no AI or writes."""
    rows=[]
    for key,s in stages.items():
        if s["status"]=="blocked":
            rows.append(entry(key,"refresh","Stage unavailable",s.get("reason","Stage did not complete")))
            continue
        if s["status"]=="complete":continue
        summary=s["summary"]
        if key=="context":
            folder=root/".development/runs"/s["run_id"]/"context"
            r=b.read(folder/"result.json")
            if r.get("version")==4:
                rows.append(entry(key,"manual","Visual presentation needs review",r["reason"]))
                continue
            if r.get("version") in (2,3):
                draft,issues=repair.latest(folder,r)
                if draft is not None and issues:
                    scope,unmapped=repair.targets(draft,issues)
                    items=[{"section":draft["sections"][x["section"]]["title"],
                            "item":draft["sections"][x["section"]]["items"][x["item"]]["label"],
                            "issues":x["issues"]} for x in scope]
                    items.extend({"section":"Target not identified","item":"Needs scoping","issues":[x]} for x in unmapped)
                    rows.append(entry(key,"repair" if scope and not unmapped else "manual",
                                      "Briefing editorial repair","The auditor rejected the draft. Only the identified items may be changed.",items))
                    continue
            rows.append(entry(key,"refresh","Briefing unavailable",summary.get("reason","No audited briefing")))
        elif key=="projections":
            rows.append(entry(key,"refresh","Projection coverage incomplete",summary.get("reason","Review projection generation")))
        elif key=="assets":
            rows.append(entry(key,"manual","Visual evidence pending",
                              "Visual judgments require independently reviewed asset claims. Metadata and reference media are not visual verification." if summary.get("visual_status")=="pending" else
                              "Inspect the asset evidence and limitations before deciding whether additional media or audited claims are needed."))
        elif key=="standards":
            native=summary.get("native")
            blocked=not isinstance(native,dict) or any(x.get("base")=="blocked" or x.get("head")=="blocked" for x in native.values())
            semantic=summary.get("semantic_status")
            if blocked or semantic in ("blocked","not-run","skipped"):
                rows.append(entry(key,"refresh","Review coverage incomplete","Native or semantic review did not complete; refresh only when the required tools and inputs are available."))
            else:
                rows.append(entry(key,"manual","Semantic coverage limitations","Inspect the semantic review limitations and audit decisions. Rejected advisories must not be reinstated merely to obtain complete coverage."))
    return rows
