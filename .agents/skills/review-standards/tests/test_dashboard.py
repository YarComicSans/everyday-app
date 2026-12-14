"""Regression coverage for unified findings and compact report navigation."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
from full_report import render, make_rows
from native_checks import compare


def fixture():
    rule={"id":"export-doc","title":"Export documentation","severity":"violation",
          "standard":{"file":"CODING_STANDARDS.md","line":18,"quote":"Document exported functions.","revision":"policy"}}
    finding={"rule":"export-doc","severity":"violation","message":"Missing doc comment","file":"src/example.ts",
             "line":1,"quote":"export function example() {}","revision":"head","git_oid":"blob"}
    static={"catalog":[rule],"findings":[finding],"preexisting":[],"resolved":[],"unclassified":[],
            "manual":[{"title":"Documentation quality","reason":"Check intent.","standard":{"line":18,"quote":"Document exported functions."}}],
            "gaps":[],"counts":{"files":1},"base":"base","head":"head","policy":"policy",
            "policy_sha256":"digest","typescript":"6"}
    diag={"file":"src/example.ts","line":1,"column":1,"rule":"no-undef","severity":2,"message":"Existing lint error"}
    typ={**diag,"rule":"TS2322","message":"New type error"}
    test={**diag,"rule":"test","file":"src/example.test.ts","message":"New assertion failure","detail":"Expected true"}
    def tool(rows):
        return {"status":"failed" if rows else "passed","diagnostics":rows}
    base={"eslint":tool([diag]),"typecheck":tool([]),"jest":tool([])}
    head={"eslint":tool([diag]),"typecheck":tool([typ]),"jest":tool([test])}
    native={"sides":{"base":{"tools":base,"revision":"base"},"head":{"tools":head,"revision":"head"}},
            "comparison":{k:compare(base[k],head[k],{}) for k in base},"fixtures":[],"limitations":[],
            "node":"v24","isolation":"Disposable"}
    semantic={"status":"partial","findings":[{"id":"advice","category":"architecture","smell":"","title":"Separate concern",
                "observation":"Observed","concern":"Architectural concern","suggestion":"Suggestion",
                "evidence":[{"file":"src/example.ts","revision":"head","start":1,"end":1,"quote":"export function example() {}"}]}],
              "rejected":[],"limitations":["Bounded evidence"]}
    return static,native,semantic


class DashboardTests(unittest.TestCase):
    def test_all_sources_once(self):
        s,n,a=fixture()
        rows=make_rows(s,n,a)
        self.assertEqual(len(rows),5)
        self.assertEqual({r["source"] for r in rows},{"standards","eslint","typecheck","jest","semantic"})
        self.assertEqual(next(r["group"] for r in rows if r["source"]=="eslint"),"baseline")
        self.assertEqual(next(r["severity"] for r in rows if r["source"]=="semantic"),"advisory")
        self.assertIn("Expected true",next(r["evidence"] for r in rows if r["source"]=="jest"))

    def test_blocked_comparison_does_not_hide_available_diagnostics(self):
        s,n,a=fixture()
        n["sides"]["base"]["tools"]["typecheck"]={"status":"blocked","diagnostics":[]}
        n["comparison"]["typecheck"]={"status":"unavailable","new":[],"preexisting":[],"resolved":[]}
        rows=make_rows(s,n,a)
        self.assertEqual(next(r["group"] for r in rows if r["source"]=="typecheck"),"unknown")

    def test_browser_filters_and_disclosures(self):
        s,n,a=fixture()
        html=render("<html><style></style></html>",n,a,s)
        script=r'''
const assert=require("node:assert/strict"),fs=require("node:fs"),{JSDOM}=require("jsdom");
const dom=new JSDOM(fs.readFileSync(0,"utf8"),{runScripts:"dangerously"});
const d=dom.window.document,$=s=>d.querySelector(s),visible=()=>[...d.querySelectorAll("#findings .finding:not([hidden])")];
const count=n=>assert.equal(visible().length,n);
count(4);
assert.equal(d.querySelectorAll(".finding").length,5);
$('[data-findings-jump][data-source="eslint"][data-scope="baseline"]').click();count(1);assert.equal(visible()[0].dataset.source,"eslint");
$('[data-findings-jump][data-source="jest"][data-scope="new"]').click();count(1);assert.equal(visible()[0].dataset.source,"jest");
$('[data-findings-jump][data-source="typecheck"][data-scope="new"]').click();count(1);assert.equal(visible()[0].dataset.source,"typecheck");
$('[data-findings-jump][data-category="architecture"]').click();count(1);assert.equal(visible()[0].dataset.source,"semantic");
$('[data-findings-jump][data-severity="objective"]').click();count(3);
$('[data-findings-jump][data-severity="judgment"]').click();count(1);
$("#reset-filters").click();count(4);
$("#search").value="does not exist";$("#search").dispatchEvent(new dom.window.Event("input"));count(0);assert(!$("#empty").hidden);
assert(!$("#coverage .catalogue").open);
$("#coverage .catalogue summary").click();assert($("#coverage .catalogue").open);
$("[data-expand-group]").click();assert([...d.querySelectorAll("#manual-checks details")].every(x=>x.open));
$("[data-expand-group]").click();assert([...d.querySelectorAll("#manual-checks details")].every(x=>!x.open));
$('[data-evidence-target="evidence-semantic"]').click();assert($(".evidence-semantic").open);
assert(!$("#native-checks").hidden&&!$("#semantic-review").hidden);
dom.window.close();
'''
        subprocess.run(["node","-e",script],input=html,text=True,check=True,cwd=Path(__file__).resolve().parents[4])

    def test_static_only_retains_native_manual_topic(self):
        s,_,_=fixture()
        s["manual"].append({"title":"Import resolution and native tools","reason":"Separate tools not executed.","standard":{"line":3,"quote":"Run native checks."}})
        html=render("<html><style></style></html>",None,None,s)
        self.assertIn("Import resolution and native tools",html)
        self.assertIn("Not requested",html)

if __name__=="__main__":unittest.main()
