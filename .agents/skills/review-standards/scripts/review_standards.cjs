#!/usr/bin/env node
"use strict";
const fs=require("node:fs"), path=require("node:path"), crypto=require("node:crypto");
const {execFileSync}=require("node:child_process");
const R=require("./rules.cjs"), {render}=require("./report.cjs");
const hash=data=>crypto.createHash("sha256").update(data).digest("hex");
const limit=2*1024*1024;
const requireThat=(ok,message)=>{if(!ok)throw Error(message)};
const pretty=value=>JSON.stringify(value,null,2)+"\n";
const sha=/^(?:[a-f0-9]{40}|[a-f0-9]{64})$/;
function git(root,...args){
  const env=Object.fromEntries(Object.entries(process.env).filter(([key])=>!key.startsWith("GIT_")));
  Object.assign(env,{GIT_NO_LAZY_FETCH:"1",GIT_NO_REPLACE_OBJECTS:"1",GIT_OPTIONAL_LOCKS:"0",GIT_TERMINAL_PROMPT:"0",GIT_ALLOW_PROTOCOL:"",LC_ALL:"C"});
  return execFileSync("git",["-C",root,...args],{env,timeout:30000,maxBuffer:32*1024*1024,stdio:["ignore","pipe","pipe"]});
}
function commit(root,id){
  requireThat(sha.test(id||""),"Use full base, head and policy commit IDs.");
  requireThat(git(root,"cat-file","-t",id).toString().trim()==="commit","Not a commit: "+id);
  return id;
}
function tree(root,rev){
  const out=new Map();
  for(const line of git(root,"ls-tree","-r","-z",rev).toString().split("\0").filter(Boolean)){
    const i=line.indexOf("\t"), [mode,type,oid]=line.slice(0,i).split(" "), name=line.slice(i+1);
    if(type==="blob"&&["100644","100755"].includes(mode))out.set(name,{oid,mode});
  }
  return out;
}
function blob(root,files,name){
  const entry=files.get(name);if(!entry)return null;
  requireThat(Number(git(root,"cat-file","-s",entry.oid))<=limit,"Blob exceeds 2 MiB: "+name);
  const data=git(root,"cat-file","blob",entry.oid);
  const text=new TextDecoder("utf-8",{fatal:true,ignoreBOM:true}).decode(data);
  requireThat(!text.includes("\0"),"Binary file: "+name);
  return {text,sha256:hash(data),git_oid:entry.oid};
}
function changes(root,base,head){
  const raw=git(root,"diff","--name-status","-z","--no-ext-diff","--no-textconv","--find-renames",base,head,"--").toString().split("\0");
  const out=[];
  for(let i=0;i<raw.length&&raw[i];){
    const status=raw[i++],old=raw[i++],next=status.startsWith("R")||status.startsWith("C")?raw[i++]:old;
    out.push({status,before:status==="A"?null:old,after:status==="D"?null:next});
  }
  return out;
}
function sections(root,files){
  const registry=blob(root,files,"sections.json");
  requireThat(registry,"No committed sections.json.");
  const ids=JSON.parse(registry.text).sections;
  requireThat(Array.isArray(ids)&&ids.every(id=>typeof id==="string"&&/^[a-z0-9-]+$/.test(id))&&new Set(ids).size===ids.length,"Invalid Section registry.");
  const result=new Map();
  for(const id of ids){
    const record=blob(root,files,"src/sections/"+id+"/section.json");
    requireThat(record,"Missing Section manifest: "+id);
    const data=JSON.parse(record.text);
    requireThat(Array.isArray(data.jsPackages??[])&&Array.isArray(data.nativePackages??[]),"Invalid Section package list: "+id);
    const packages=[...(data.jsPackages??[]),...(data.nativePackages??[])];
    requireThat(packages.every(p=>typeof p==="string"&&p.length>0),"Invalid Section package: "+id);
    result.set(id,packages);
  }
  return result;
}
const relevant=p=>p&&R.APP.test(p)&&R.CODE.test(p)&&!R.GENERATED.test(p);
function plan(delta,oldFiles,newFiles){
  const pairs=new Map();
  const put=(old,next,reason)=>pairs.set(next||old,{before:old,after:next,reason});
  for(const c of delta){
    if(relevant(c.before)||relevant(c.after))put(c.before,c.after,"changed");
    // Deleting/renaming a companion file can create a layout issue in an unchanged component.
    for(const p of [c.before,c.after]){
      if(!p||!/(?:^|\/)(?:styles|types)\.ts$/.test(p))continue;
      const sibling=path.posix.join(path.posix.dirname(p),"index.tsx");
      if((oldFiles.has(sibling)||newFiles.has(sibling))&&!pairs.has(sibling))put(oldFiles.has(sibling)?sibling:null,newFiles.has(sibling)?sibling:null,"companion changed");
    }
  }
  const configChanged=delta.some(c=>[c.before,c.after].some(p=>p==="sections.json"||/^src\/sections\/[^/]+\/section\.json$/.test(p||"")));
  if(configChanged)for(const p of new Set([...oldFiles.keys(),...newFiles.keys()])){
    if(relevant(p)&&!pairs.has(p))put(oldFiles.has(p)?p:null,newFiles.has(p)?p:null,"Section configuration changed");
  }
  requireThat(pairs.size<=5000,"Review scope exceeds 5,000 files.");
  return [...pairs.values()].sort((a,b)=>(a.after||a.before).localeCompare(b.after||b.before,"en"));
}
function inspectSide(root,files,rev,file,sectionMap,catalog,gaps){
  if(!relevant(file))return {findings:[],parsed:false,absent:true};
  try{
    const source=blob(root,files,file);
    requireThat(source,"Source not a regular tracked blob.");
    const result=R.inspect(file,source.text,files,sectionMap,catalog);
    for(const error of result.errors)gaps.push({revision:rev,file,line:error.line,message:"Syntax parse: "+error.message});
    const findings=result.findings.map(f=>({...f,file,revision:rev,git_oid:source.git_oid,sha256:source.sha256}));
    return {findings,parsed:result.parsed,absent:false};
  }catch(error){gaps.push({revision:rev,file,message:error.message});return {findings:[],parsed:false,absent:false}}
}
function analyze(root,base,head,policy,id){
  const oldFiles=tree(root,base),newFiles=tree(root,head),policyFiles=tree(root,policy);
  const doc=blob(root,policyFiles,"CODING_STANDARDS.md");
  requireThat(doc,"The policy revision has no CODING_STANDARDS.md.");
  let catalog=R.catalog(doc.text);
  const gaps=[];
  let oldSections,newSections;
  try{oldSections=sections(root,oldFiles);newSections=sections(root,newFiles)}
  catch(e){
    gaps.push({file:"sections.json",message:"Section configuration unavailable; Section boundary and package rules are disabled: "+e.message});
    oldSections=new Map();newSections=new Map();
    catalog=catalog.map(r=>["section-boundary","section-package"].includes(r.id)?{...r,disabled:"Section configuration unavailable"}:r);
  }
  catalog=catalog.map(r=>r.standard?{...r,standard:{...r.standard,file:"CODING_STANDARDS.md",revision:policy,git_oid:doc.git_oid}}:{...r,disabled:"Documented rule anchor missing or ambiguous"});
  const active=catalog.filter(r=>!r.disabled);
  const delta=changes(root,base,head), scope=plan(delta,oldFiles,newFiles);
  const findings=[],preexisting=[],resolved=[],unclassified=[],scanned=[];
  for(const f of scope){
    const old=inspectSide(root,oldFiles,base,f.before,oldSections,active,gaps);
    const next=inspectSide(root,newFiles,head,f.after,newSections,active,gaps);
    scanned.push({...f,baseParsed:old.parsed,headParsed:next.parsed});
    const remaining=old.findings.slice();
    // Multiset match avoids hiding a second newly introduced duplicate of the same rule.
    for(const finding of next.findings){
      const at=remaining.findIndex(o=>o.rule===finding.rule&&o.subject===finding.subject);
      if(at>=0){preexisting.push(finding);remaining.splice(at,1)}
      else if((old.parsed||old.absent)&&(next.parsed||next.absent))findings.push(finding);
      else unclassified.push(finding);
    }
    if(next.parsed||next.absent)resolved.push(...remaining);
  }
  const sort=(a,b)=>a.file.localeCompare(b.file,"en")||a.line-b.line||a.rule.localeCompare(b.rule,"en");
  for(const arr of [findings,preexisting,resolved,unclassified])arr.sort(sort);
  const manual=R.MANUAL.map(([title,fragment,reason])=>({title,reason,standard:R.anchor(doc.text,fragment)})).filter(r=>r.standard);
  return {version:1,stage:4,run_id:id,base,head,policy,policy_sha256:doc.sha256,typescript:R.version,
    status:gaps.length||catalog.some(r=>r.disabled)||unclassified.length?"partial":"complete",
    delta,scanned,catalog,findings,preexisting,resolved,unclassified,gaps,manual,
    native_checks:{eslint:"not run",typecheck:"not run",jest:"not run"},
    counts:{files:scope.length,changed:delta.length,violations:findings.filter(f=>f.severity==="violation").length,
      review:findings.filter(f=>f.severity==="review").length,preexisting:preexisting.length,resolved:resolved.length,
      unclassified:unclassified.length,gaps:gaps.length}};
}
function readArgs(argv){
  const mode=argv.shift();
  if(!mode||mode==="--help"||mode==="-h")return {help:true};
  requireThat(["run","validate"].includes(mode),"Expected run or validate.");
  const result={mode};
  while(argv.length){
    const key=argv.shift(),value=argv.shift();
    requireThat(["--root","--base","--head","--policy","--run-id"].includes(key)&&value&&!value.startsWith("--")&&!Object.hasOwn(result,key),"Invalid or duplicate option: "+key);
    result[key]=value;
  }
  requireThat(result["--root"]&&/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/.test(result["--run-id"]||""),"Explicit --root and safe --run-id required.");
  return result;
}
function directory(root,id,create){
  let p=root;
  for(const name of [".development","runs",id]){
    p=path.join(p,name);
    if(!fs.existsSync(p)&&create)fs.mkdirSync(p,{mode:0o700});
    const st=fs.lstatSync(p);requireThat(st.isDirectory()&&!st.isSymbolicLink(),"Unsafe run directory: "+p);
  }
  return p;
}
function write(file,data){fs.writeFileSync(file,data,{flag:"wx",mode:0o600})}
function main(){
  const args=readArgs(process.argv.slice(2));
  if(args.help){console.log("Usage: review_standards.cjs run --root PATH --base FULL_SHA --head FULL_SHA --policy FULL_SHA --run-id ID\n       review_standards.cjs validate --root PATH --run-id ID");return}
  const root=fs.realpathSync(args["--root"]),id=args["--run-id"];
  requireThat(git(root,"rev-parse","--show-toplevel").toString().trim()===root,"--root must be the repository root.");
  let result,report,dir;
  if(args.mode==="run"){
    const base=commit(root,args["--base"]),head=commit(root,args["--head"]),policy=commit(root,args["--policy"]);
    const dest=path.join(root,".development","runs",id);
    requireThat(!fs.existsSync(dest),"Run already exists.");
    result=analyze(root,base,head,policy,id);
    report=render(result);dir=directory(root,id,true);
    write(path.join(dir,"result.json"),pretty(result));write(path.join(dir,"report.html"),report);
  }else{
    dir=directory(root,id,false);
    for(const name of ["result.json","report.html"]){const st=fs.lstatSync(path.join(dir,name));requireThat(st.isFile()&&!st.isSymbolicLink(),"Unsafe result file.");}
    result=JSON.parse(fs.readFileSync(path.join(dir,"result.json"),"utf8"));
    requireThat(result.run_id===id,"Run identity mismatch.");
    const fresh=analyze(root,commit(root,result.base),commit(root,result.head),commit(root,result.policy),id);
    requireThat(pretty(fresh)===pretty(result),"Evidence or analysis changed.");
    report=render(result);
    requireThat(report===fs.readFileSync(path.join(dir,"report.html"),"utf8"),"Report differs from validated result.");
  }
  console.log(JSON.stringify({status:result.status,counts:result.counts,report:path.join(dir,"report.html"),sha256:hash(report),native_checks:result.native_checks}));
}
if(require.main===module){try{main()}catch(e){console.error(JSON.stringify({status:"blocked",reason:e.message}));process.exitCode=2}}
module.exports={analyze,tree,changes,plan,blob};
