#!/usr/bin/env python3
"""Coordinate static, native and audited semantic review for trusted local code."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys

from native_checks import run_native, compare, parse_lint, parse_tsc, parse_jest, TOOLS
from semantic_review import run_semantic, packet, validate_draft, validate_audit, normalize_citations
from full_report import render

HERE = Path(__file__).resolve().parent
ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\Z")
SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def save(path, data):
    with path.open("x") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")


def load(path):
    require(path.is_file() and not path.is_symlink(), f"Missing or unsafe {path.name}")
    return json.loads(path.read_text())


def safe_path(root, relative):
    p = PurePosixPath(relative)
    require(not p.is_absolute() and p.parts and not any(x in (".","..") for x in p.parts), "Unsafe artifact path")
    current = root
    for part in p.parts:
        current /= part
        require(not current.is_symlink(), f"Symlink in artifact: {relative}")
    return current


def verify_record(root, obj):
    p = safe_path(root, obj["path"])
    require(p.is_file(), f"Missing artifact {obj['path']}")
    data = p.read_bytes()
    require(len(data) == obj["bytes"] and digest(data) == obj["sha256"], f"Changed artifact {obj['path']}")
    return p


def records(value):
    if isinstance(value, dict):
        if {"path","sha256","bytes"} <= value.keys():
            yield value
        for v in value.values():
            yield from records(v)
    elif isinstance(value, list):
        for v in value:
            yield from records(v)


def runs(root):
    p=root
    for component in (".development","runs"):
        p /= component
        require(not p.is_symlink(), "Unsafe runs path")
        p.mkdir(exist_ok=True)
    return p


def run_dir(root, name, create=False):
    require(ID.fullmatch(name), "Invalid run ID")
    p=runs(root)/name
    if create:
        p.mkdir(mode=0o700)
    require(p.is_dir() and not p.is_symlink(), "Invalid run directory")
    return p


def static_result(root, name):
    p=run_dir(root,name)
    subprocess.run(["node",str(HERE/"review_standards.cjs"),"validate","--root",str(root),"--run-id",name],check=True,stdout=subprocess.DEVNULL)
    return load(p/"result.json"), (p/"report.html").read_text()


def renames(static):
    return {r["before"]:r["after"] for r in static["delta"] if r["status"].startswith("R")}


def validate_native(native, static, root):
    if native.get("status")=="blocked":
        require(bool(native.get("reason")), "Missing blocked reason")
        return
    require(native["base"]==static["base"] and native["head"]==static["head"],"Native revision mismatch")
    for side in ("base","head"):
        entry=native["sides"][side]
        require(entry["revision"]==static[side],"Native side revision mismatch")
        for key in TOOLS:
            item=entry["tools"][key]
            require(item["status"] in ("blocked","passed","failed","warnings"),"Invalid native status")
            if item["status"]=="blocked":
                continue
            require(item["execution"]=="finished" and item["exit_code"] in (0,1,2),"Invalid native execution")
            expected_status="failed" if item["exit_code"] else "passed"
            if key=="eslint" and not item["exit_code"] and item["diagnostics"]:
                expected_status="warnings"
            require(item["status"]==expected_status,"Native status does not match exit code")
            w=Path(entry["workspace"])
            data=verify_record(root,item["stdout"]).read_text(errors="replace")
            if key=="eslint":
                parsed=parse_lint(data,w)
            elif key=="typecheck":
                parsed=parse_tsc(data,w)
            else:
                parsed,counts=parse_jest(verify_record(root,item["structured"]).read_text(),w)
                require(counts==item["tests"],"Jest counts changed")
            require(parsed==item["diagnostics"],"Native diagnostics differ from raw output")
    for key in TOOLS:
        expected=compare(native["sides"]["base"]["tools"][key],native["sides"]["head"]["tools"][key],renames(static))
        require(expected==native["comparison"][key],"Native baseline comparison changed")


def validate_semantic(semantic,static,root,repo):
    if not semantic:
        return
    if semantic["status"]=="blocked":
        require(not semantic["findings"],"Blocked review cannot publish findings")
        return
    require(semantic["status"] in ("reviewed","partial"),"Invalid semantic status")
    evidence=load(verify_record(root,semantic["packet"]))
    require(evidence==packet(repo,static),"Semantic packet no longer matches exact Git evidence")
    a,b=(semantic["workers"][k] for k in ("reviewer","audit"))
    require(a["session_id"] and b["session_id"] and a["session_id"]!=b["session_id"],"Audit is not independent")
    for worker in (a,b):
        events=[json.loads(x) for x in verify_record(root,worker["stdout"]).read_text().splitlines() if x.strip()]
        require(any(ev.get("type")=="thread.started" and ev.get("thread_id")==worker["session_id"] for ev in events),"Missing session evidence")
        require(worker["exit_code"]==0 and worker["execution"]=="finished","Worker did not complete")
    raw=load(verify_record(root,a["output"]))
    if "citation_repairs" in semantic:
        draft,repairs=normalize_citations(raw,evidence)
        require(semantic["citation_repairs"]==repairs,"Citation repair provenance changed")
    else:
        draft=validate_draft(raw,evidence)
    audit=validate_audit(load(verify_record(root,b["output"])),draft)
    approved={x["id"] for x in audit["decisions"] if x["decision"]=="approve"}
    require(semantic["findings"]==[f for f in draft["findings"] if f["id"] in approved],"Unaudited finding")
    require(semantic["rejected"]==[x for x in audit["decisions"] if x["decision"]=="reject"],"Audit decisions changed")
    require(semantic["limitations"]==evidence["gaps"]+draft["limitations"]+audit["limitations"],"Semantic coverage changed")


def validate_parts(root, repo, static, native, semantic):
    for obj in (native,semantic):
        for item in records(obj):
            verify_record(root,item)
    if native:
        validate_native(native,static,root)
    if semantic:
        validate_semantic(semantic,static,root,repo)


def copy_part(source,dest,name):
    obj=load(source/(name+".json"))
    for rec in records(obj):
        src=verify_record(source,rec)
        target=safe_path(dest,rec["path"])
        target.parent.mkdir(parents=True,exist_ok=True)
        if target.exists():
            require(target.read_bytes()==src.read_bytes(),"Duplicate artifact mismatch")
        else:
            shutil.copyfile(src,target)
    # Include original prompts and schemas for auditability, even though they are not executable.
    if name=="semantic":
        for p in sorted((source/"semantic").glob("*")):
            if p.is_file() and not p.is_symlink() and (p.name.endswith(".prompt.txt") or p.name.endswith(".schema.json")):
                target=dest/"semantic"/p.name
                target.parent.mkdir(exist_ok=True)
                if not target.exists():
                    shutil.copyfile(p,target)
    return obj


def summarize(static,native,semantic):
    return {"static":static["status"],"native":(
        {k:{"base":native["sides"]["base"]["tools"][k]["status"],"head":native["sides"]["head"]["tools"][k]["status"],
            "new":len(native["comparison"][k]["new"]) if native["comparison"][k]["status"]=="compared" else None}
         for k in TOOLS} if native and native.get("status")!="blocked" else "blocked" if native else "not requested"),
            "semantic":semantic["status"] if semantic else "not requested",
            "advisories":len(semantic["findings"]) if semantic else 0}


def publish(root,repo,static_id,native,semantic):
    static,html=static_result(repo,static_id)
    validate_parts(root,repo,static,native,semantic)
    parts={}
    for name,obj in (("native",native),("semantic",semantic)):
        if obj is not None:
            dest=root/(name+".json");save(dest,obj)
            parts[name]=digest(dest.read_bytes())
    report=render(html,native,semantic,static)
    (root/"report.html").write_text(report)
    result={"version":1,"report_format":2,"stage":4,"run_id":root.name,"static_run":static_id,
            "base":static["base"],"head":static["head"],"policy":static["policy"],
            "static_sha256":digest((run_dir(repo,static_id)/"result.json").read_bytes()),
            "parts":parts,"report_sha256":digest(report.encode()),"summary":summarize(static,native,semantic)}
    save(root/"result.json",result)
    return result


def validate(root,repo):
    result=load(root/"result.json")
    require(result["run_id"]==root.name,"Run identity mismatch")
    static,html=static_result(repo,result["static_run"])
    require(all(result[k]==static[k] for k in ("base","head","policy")),"Static revisions changed")
    require(result["static_sha256"]==digest((run_dir(repo,result["static_run"])/"result.json").read_bytes()),"Static result changed")
    require(set(result["parts"])<= {"native","semantic"},"Unknown part")
    parts={}
    for name,h in result["parts"].items():
        p=safe_path(root,name+".json")
        require(digest(p.read_bytes())==h,"Part manifest changed")
        parts[name]=load(p)
    n,s=parts.get("native"),parts.get("semantic")
    validate_parts(root,repo,static,n,s)
    require(result.get("report_format",1) in (1,2),"Unsupported report format")
    expected=render(html,n,s,static if result.get("report_format")==2 else None).encode()
    require(digest(expected)==result["report_sha256"] and safe_path(root,"report.html").read_bytes()==expected,"Combined report changed")
    require(result["summary"]==summarize(static,n,s),"Summary changed")
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    modes=p.add_subparsers(dest="mode",required=True)
    for mode in ("run","assemble","validate"):
        q=modes.add_parser(mode)
        q.add_argument("--root",type=Path,required=True);q.add_argument("--run-id",required=True)
        if mode=="run":
            for k in ("base","head","policy"):q.add_argument("--"+k,required=True)
            q.add_argument("--native",action="store_true",help="Execute trusted local project config and tests in disposable snapshots")
            q.add_argument("--semantic",action="store_true",help="Send source evidence to a fresh Codex reviewer and auditor")
            q.add_argument("--codex")
        if mode=="assemble":
            q.add_argument("--static-run",required=True);q.add_argument("--native-run");q.add_argument("--semantic-run")
    a=p.parse_args()
    repo=a.root.resolve(strict=True)
    require(subprocess.check_output(["git","-C",str(repo),"rev-parse","--show-toplevel"],text=True).strip()==str(repo),"Repository root required")
    root=run_dir(repo,a.run_id,create=a.mode!="validate")
    if a.mode=="validate":
        result=validate(root,repo)
    elif a.mode=="assemble":
        n=copy_part(run_dir(repo,a.native_run),root,"native") if a.native_run else None
        s=copy_part(run_dir(repo,a.semantic_run),root,"semantic") if a.semantic_run else None
        result=publish(root,repo,a.static_run,n,s)
    else:
        require(all(SHA.fullmatch(getattr(a,k)) for k in ("base","head","policy")),"Full Git IDs required")
        static_id=a.run_id+"-static"
        require(ID.fullmatch(static_id),"Run ID too long")
        subprocess.run(["node",str(HERE/"review_standards.cjs"),"run","--root",str(repo),"--base",a.base,
                        "--head",a.head,"--policy",a.policy,"--run-id",static_id],check=True)
        static,_=static_result(repo,static_id)
        n=s=None
        with ThreadPoolExecutor(max_workers=2) as pool:
            nf=pool.submit(run_native,repo,a.base,a.head,root,renames(static)) if a.native else None
            sf=pool.submit(run_semantic,repo,static,root,a.codex) if a.semantic else None
            if nf:
                try:n=nf.result()
                except Exception as exc:n={"status":"blocked","reason":str(exc)}
            if sf:
                try:s=sf.result()
                except Exception as exc:s={"status":"blocked","findings":[],"rejected":[],"limitations":[str(exc)],"workers":{}}
        result=publish(root,repo,static_id,n,s)
    print(json.dumps({"report":str(root/"report.html"),**result["summary"]},ensure_ascii=False))


if __name__=="__main__":
    try:main()
    except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as exc:
        print(json.dumps({"status":"blocked","reason":str(exc)}),file=sys.stderr)
        sys.exit(2)
