"use strict";
const {test}=require("node:test"), assert=require("node:assert/strict");
const fs=require("node:fs"),os=require("node:os"),path=require("node:path");
const {execFileSync,spawnSync}=require("node:child_process");
const R=require("../scripts/rules.cjs"), {analyze}=require("../scripts/review_standards.cjs"),{render}=require("../scripts/report.cjs");
const repo=path.resolve(__dirname,"../../../..");
const policy=fs.readFileSync(path.join(repo,"CODING_STANDARDS.md"),"utf8");
const cli=path.join(__dirname,"../scripts/review_standards.cjs");
const git=(root,...args)=>execFileSync("git",["-C",root,...args],{encoding:"utf8",stdio:["ignore","pipe","pipe"]}).trim();
function write(root,name,data){const p=path.join(root,name);fs.mkdirSync(path.dirname(p),{recursive:true});fs.writeFileSync(p,data)}
function commit(root,msg){git(root,"add","-A");git(root,"commit","-qm",msg);return git(root,"rev-parse","HEAD")}
function fixture(t){
 const root=fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(),"standards-fixture-")));t.after(()=>fs.rmSync(root,{recursive:true,force:true}));
 git(root,"init","-q");git(root,"config","user.name","Fixture");git(root,"config","user.email","fixture@example.test");
 write(root,".gitignore",".development/\n");write(root,"CODING_STANDARDS.md",policy);
 write(root,"sections.json",JSON.stringify({sections:["video","bus"]}));
 write(root,"src/sections/video/section.json",JSON.stringify({jsPackages:["youtubei.js","video-only"]}));
 write(root,"src/sections/bus/section.json",JSON.stringify({nativePackages:["bus-only"]}));
 return root;
}
const all=R.catalog(policy), sectionMap=new Map([["video",["youtubei.js","video-only"]],["bus",["bus-only"]]]);
const check=(file,text,tree=new Set())=>R.inspect(file,text,tree,sectionMap,all);
test("all implemented rules have an unambiguous policy anchor",()=>{assert.equal(all.length,18);assert(all.every(r=>r.standard))});
test("imports include exact boundary, package, parent and order diagnostics",()=>{
 const text="import a from './a';\nimport b from '@/sections/bus/internal';\nimport c from 'bus-only';\nimport d from '../helper';\nimport e from 'youtubei.js';\n";
 const got=check("src/sections/video/foo.ts",text).findings;
 for(const id of ["section-boundary","section-package","parent-import","import-order","youtube-service"])assert(got.some(f=>f.rule===id),id);
 assert(got.every(f=>text.split("\n")[f.line-1]===f.quote));
 const allowed=check("src/sections/video/services/youtube/index.ts", "import x from 'youtubei.js';\nimport y from '@/sections/generated/enabled';");
 assert(!allowed.findings.length);
});
test("syntax, documentation, naming and spacing are distinct from judgment",()=>{
 const f="src/components/FooBar/index.tsx";
 const text="export function widget(){return <View/>;}\nexport type Props = { x: string };\nconst x=3;\nconst styles=StyleSheet.create({box:{padding:6,color:'#fff'}});";
 const got=check(f,text).findings;
 for(const id of ["component-name","export-doc","path-name","component-layout","constant-name","theme-spacing","theme-color"])assert(got.some(f=>f.rule===id),id);
 assert(got.filter(f=>["component-layout","constant-name","theme-spacing","theme-color"].includes(f.rule)).every(f=>f.severity==="review"));
 assert(!check("src/hooks/use-widget.ts","/** Hook. */\nexport function useWidget() {}").findings.length);
 assert(check("src/hooks/use-widget.ts","export function usewidget() {}").findings.some(f=>f.rule==="hook-name"));
 assert(check("src/broken.ts","export function nope( {").errors.length>0);
});
test("route and test conventions exclude navigators and non-UI snapshots",()=>{
 assert(check("src/sections/video/routes/foo.tsx","export default function Foo(){return null;}").findings.some(f=>f.rule==="route-reexport"));
 assert(!check("src/sections/video/routes/_layout.tsx","/** Layout. */\nexport default function Layout(){return null;}").findings.some(f=>f.rule==="route-reexport"));
 assert(!check("src/sections/video/routes/foo.tsx","export { default } from '@/sections/video/screens/foo';").findings.length);
 assert(!check("src/test/__tests__/thing.test.ts","expect(x).toMatchSnapshot();").findings.some(f=>f.rule==="ui-snapshot"));
 assert(check("src/test/thing.test.tsx","import {render} from '@testing-library/react-native';\nexpect(render(<X/>)).toMatchSnapshot();").findings.some(f=>f.rule==="ui-snapshot"&&f.severity==="review"));
});
test("baseline suppresses existing occurrences but not new duplicates; dirty tree ignored",t=>{
 const root=fixture(t);
 const f="src/components/example/index.tsx";
 write(root,f,"import x from '../parent';\n/** Example. */\nexport function Example(){return <View/>;}\n");
 write(root,"src/components/example/styles.ts","export const styles = {};");
 write(root,"src/components/example/types.ts","/** Props. */\nexport type ExampleProps={};");
 const base=commit(root,"base");
 write(root,f,"// moved\nimport x from '../parent';\nimport y from '../parent';\n/** Example. */\nexport function Example(){return <View/>;}\n");
 fs.unlinkSync(path.join(root,"src/components/example/styles.ts"));
 const head=commit(root,"head");
 write(root,f,"This is dirty and not the reviewed code");
 const d=analyze(root,base,head,base,"baseline");
 assert.equal(d.counts.violations,1);
 assert.equal(d.counts.review,1);
 assert(d.preexisting.some(f=>f.rule==="parent-import"));
 assert(d.findings.some(f=>f.rule==="component-layout"&&f.subject==="styles.ts"));
 assert(d.findings.every(f=>f.revision===head));
 for(const f of d.findings)assert.equal(git(root,"show",head+":"+f.file).split("\n")[f.line-1],f.quote);
 assert.equal(d.status,"complete");
});
test("companion deletion scans otherwise unchanged component",t=>{
 const root=fixture(t); const f="src/components/example/index.tsx";
 write(root,f,"/** Example. */\nexport function Example(){return <View/>;}\n");
 write(root,"src/components/example/styles.ts","export const styles={};");write(root,"src/components/example/types.ts","/** Props. */\nexport type Props={};");
 const base=commit(root,"base");fs.unlinkSync(path.join(root,"src/components/example/types.ts"));const head=commit(root,"head");
 const d=analyze(root,base,head,base,"companion");assert(d.scanned.some(x=>x.after===f&&x.reason==="companion changed"));assert(d.findings.some(f=>f.rule==="component-layout"&&f.subject==="types.ts"));
});
test("Section config changes expand scope and expose new restricted imports",t=>{
 const root=fixture(t);write(root,"src/hooks/example.ts","import thing from 'new-bus-package';");
 const base=commit(root,"base");write(root,"src/sections/bus/section.json",JSON.stringify({nativePackages:["bus-only","new-bus-package"]}));const head=commit(root,"head");
 const d=analyze(root,base,head,base,"config");assert(d.scanned.some(s=>s.reason==="Section configuration changed"));assert(d.findings.some(f=>f.rule==="section-package"));
});
test("changed policy anchors become unavailable; bad syntax is not a clean pass",t=>{
 const root=fixture(t);const base=commit(root,"base");
 write(root,"CODING_STANDARDS.md",policy.replace("Files and folders are kebab-case.","Files and folders may use any case."));
 write(root,"src/BrokenFile.ts","export function broken({");const head=commit(root,"head");
 const d=analyze(root,base,head,head,"partial");assert.equal(d.status,"partial");assert(d.catalog.find(r=>r.id==="path-name").disabled);assert(d.gaps.length>0);assert(!d.findings.some(f=>f.rule==="path-name"));
});
test("CLI rejects overwrite and tampering; HTML safely escapes source",t=>{
 const root=fixture(t);const base=commit(root,"base");
 write(root,"src/hook.ts","export type X = '<script>alert(1)</script>';");const head=commit(root,"head");
 const args=["--root",root,"--run-id","run1"];const call=(mode,more=[])=>spawnSync(process.execPath,[cli,mode,...args,...more],{encoding:"utf8"});
 assert.equal(call("run",["--base",base,"--head",head,"--policy",head]).status,0);
 assert.equal(call("validate").status,0);assert.equal(call("run",["--base",base,"--head",head,"--policy",head]).status,2);
 const report=path.join(root,".development/runs/run1/report.html");assert(fs.readFileSync(report,"utf8").includes("&lt;script&gt;alert(1)&lt;/script&gt;"));
 fs.appendFileSync(report,"tamper");assert.equal(call("validate").status,2);
});
test("report filters are functional using installed jsdom",t=>{
 const root=fixture(t);const base=commit(root,"base");write(root,"src/hook.ts","export type X=number;\nconst lower=3;");const head=commit(root,"head");
 const d=analyze(root,base,head,head,"dom");const {JSDOM}=require("jsdom"),dom=new JSDOM(render(d),{runScripts:"dangerously"});
 t.after(()=>dom.window.close());const doc=dom.window.document, input=(id,v,ev)=>{const x=doc.getElementById(id);x.value=v;x.dispatchEvent(new dom.window.Event(ev,{bubbles:true}))};
 assert.equal(doc.querySelectorAll(".finding:not([hidden])").length,2);
 input("severity","violation","change");assert.equal(doc.querySelectorAll(".finding:not([hidden])").length,1);
 input("search","nonsense","input");assert.equal(doc.querySelectorAll(".finding:not([hidden])").length,0);assert(!doc.getElementById("empty").hidden);
});
