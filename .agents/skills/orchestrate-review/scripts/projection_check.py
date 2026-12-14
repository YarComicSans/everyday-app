"""Read-only revalidation of a projection report with its existing validator."""
import hashlib
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"review-projections/scripts"))
import rp_common as rc
import render
import editorial

def main():
    root,runid=sys.argv[1:]
    run=rc.Run(root,runid)
    manifest=run.manifest
    selection=run.path("selection","selection.json")
    state=manifest["steps"].get("editorial",{}).get("status")
    if state=="ok":
        sel=rc.read(selection)
        source=editorial.packet(run,sel)
        approved=rc.read(run.path("editorial","approved.json"))
        rc.require(approved["fingerprint"]==hashlib.sha256(rc.compact(source).encode()).hexdigest(),"Editorial packet changed")
        editorial.validate(approved["draft"],sel,source["notes"])
    elif state!="skipped":
        raise ValueError("Projection editorial review not approved")
    elif selection.exists():
        sel=rc.read(selection)
        rc.require(not sel.get("projections") and sel.get("origin",{}).get("kind")=="deterministic-only",
                   "Unaudited model selection")
    # The existing validation helper normally writes validation.json; validation
    # here must be read-only, including when a stage is reused.
    saved=rc.save
    rc.save=lambda *a,**k:None
    try:
        result=render.validate_report(run,run.path("report","report.html"))
    finally:
        rc.save=saved
    rc.require(result["status"]=="passed","Projection evidence failed validation")
    rc.require(result==rc.read(run.path("report","validation.json")),"Projection validation record differs")
    print(json.dumps(result))
if __name__=="__main__":main()
