"""Compact review dashboard. Every published finding appears in one explorer."""
from collections import Counter
from html import escape
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCES = {"standards": "Coding standards", "eslint": "ESLint", "typecheck": "TypeScript",
           "jest": "Jest", "semantic": "Semantic review"}
GROUPS = {"new": "New", "baseline": "Pre-existing", "resolved": "Resolved",
          "unknown": "Unclassified"}
CATEGORIES = {"code-smell": "Code smells", "architecture": "Architecture", "semantic-naming": "Semantic naming"}
RULE_CATEGORIES = {
    "route-reexport": "architecture", "screen-layout": "architecture", "component-layout": "architecture",
    "section-boundary": "architecture", "youtube-service": "architecture", "section-package": "architecture",
    "parent-import": "imports", "import-order": "imports", "path-name": "semantic-naming",
    "component-name": "semantic-naming", "hook-name": "semantic-naming", "constant-name": "semantic-naming",
    "export-doc": "documentation", "theme-spacing": "styling", "theme-color": "styling",
    "disable-reason": "linting", "test-location": "testing", "ui-snapshot": "testing",
}
CATEGORY_LABELS = {**CATEGORIES, "imports": "Imports", "documentation": "Documentation",
                   "styling": "Styling", "linting": "Linting", "testing": "Testing", "types": "Types",
                   "other": "Other"}
SEVERITIES = {"violation": "Rule violation", "error": "Error", "warning": "Warning", "advisory": "Advisory"}
SEVERITY_FILTERS = {"objective": "Violations and errors", "judgment": "Warnings and advisories", **SEVERITIES}


def e(value):
    return escape(str(value if value is not None else ""), quote=True)


def detail(title, body, cls=""):
    return f'<details class="{e(cls)}"><summary>{e(title)}</summary><div class="detail-body">{body}</div></details>'


def status(label, color):
    return f'<span class="status-label {e(color)}"><span class="dot" aria-hidden="true"></span>{e(label)}</span>'


def jump(label, *, source="", scope="", severity="", category="", cls="jump"):
    return (f'<button type="button" class="{e(cls)}" data-findings-jump data-source="{e(source)}" '
            f'data-scope="{e(scope)}" data-severity="{e(severity)}" data-category="{e(category)}">{label}</button>')


def metric(label, value, note="", color=""):
    return f'<div class="metric {e(color)}"><span>{e(label)}</span><strong>{e(value)}</strong><small>{e(note)}</small></div>'


def bar(parts, label):
    total = sum(n for _, n in parts)
    segments = "".join(f'<span class="{e(color)}" style="width:{n / total * 100:.6f}%"></span>'
                       for color, n in parts if n > 0) if total else ""
    return f'<div class="progress-track" role="img" aria-label="{e(label)}">{segments}</div>'


def make_rows(static, native, semantic):
    """Normalize display identity only. Preserve evidence and distinct source counts."""
    rows = []
    rules = {r["id"]: r for r in static["catalog"]}
    for group, key in (("new", "findings"), ("baseline", "preexisting"),
                       ("resolved", "resolved"), ("unknown", "unclassified")):
        for f in static[key]:
            rule = rules[f["rule"]]
            evidence = (f'<pre>{e(f["quote"])}</pre><p class="muted">Revision <code>{e(f["revision"])}</code>'
                        f'<br>Blob <code>{e(f["git_oid"])}</code></p><p><strong>Documented standard</strong></p>'
                        f'<blockquote>{e(rule["standard"]["quote"])}</blockquote>'
                        f'<small>{e(rule["standard"]["file"])}:{rule["standard"]["line"]} · {e(rule["standard"]["revision"])}</small>')
            rows.append(dict(source="standards", group=group, severity="advisory" if f["severity"]=="review" else "violation",
                             category=RULE_CATEGORIES.get(f["rule"], "other"), rule=f["rule"], title=rule["title"],
                             description=f["message"], location=f'{f["file"]}:{f["line"]}', evidence=evidence))
    if native and native.get("status")!="blocked":
        for key in ("eslint", "typecheck", "jest"):
            comp = native["comparison"][key]
            if comp["status"] == "compared":
                groups = [(group, "base" if group=="resolved" else "head", comp[k])
                          for group,k in (("new","new"),("baseline","preexisting"),("resolved","resolved"))]
            else:
                # A failed comparison is not a zero. Keep available raw diagnostics visible.
                groups = [("unknown",side,native["sides"][side]["tools"][key].get("diagnostics",[]))
                          for side in ("base","head")]
            for group, side, items in groups:
                for d in items:
                    tool = native["sides"][side]["tools"][key]
                    location = (d.get("file") or "Global diagnostic") + (f':{d["line"]}' if d.get("line") else "")
                    evidence = f'<p class="muted">{e(side.capitalize())} revision <code>{e(native.get("sides",{}).get(side,{}).get("revision",""))}</code></p>'
                    if d.get("detail"):
                        evidence += f'<pre>{e(d["detail"])}</pre>'
                    evidence += "".join(f'<a class="artifact-link" href="{e(tool[k]["path"])}">{e(k.capitalize())}</a> '
                                        for k in ("stdout","stderr","structured") if tool.get(k))
                    category = {"eslint":"linting","typecheck":"types","jest":"testing"}[key]
                    rows.append(dict(source=key,group=group,severity="error" if d["severity"]==2 else "warning",
                                     category=category,rule=d["rule"],title=f'{SOURCES[key]} · {d["rule"]}',
                                     description=d["message"],location=location,evidence=evidence))
    if semantic:
        for f in semantic.get("findings",[]):
            evidence = "".join(detail(f'{r["file"]}:{r["start"]}–{r["end"]}',
                                      f'<pre>{e(r["quote"])}</pre><small>Revision {e(r["revision"])}</small>')
                               for r in f["evidence"])
            evidence = (f'<p><strong>Observation</strong> · {e(f["observation"])}</p>'
                        f'<p><strong>Suggested change</strong> · {e(f["suggestion"])}</p>'+evidence)
            rows.append(dict(source="semantic",group="new",severity="advisory",category=f["category"],
                             rule=f["smell"] or f["category"],title=f["title"],description=f["concern"],
                             location=" · ".join(dict.fromkeys(r["file"] for r in f["evidence"])),evidence=evidence))
    rank = {"error":0,"violation":1,"warning":2,"advisory":3}
    rows.sort(key=lambda r: (list(GROUPS).index(r["group"]),rank[r["severity"]],list(SOURCES).index(r["source"])))
    return rows


def options(values, label, selected=""):
    return f'<option value=""{" selected" if not selected else ""}>{e(label)}</option>' + "".join(
        f'<option value="{e(k)}"{" selected" if selected==k else ""}>{e(v)}</option>' for k,v in values.items())


def findings_section(rows):
    counts = Counter(r["source"] for r in rows)
    source_buttons = "".join(jump(f'<span>{e(label)}</span><strong>{counts[key]}</strong>', source=key,
                                  cls="source-chip") for key,label in SOURCES.items())
    cards=[]
    for i,r in enumerate(rows,1):
        cards.append(f'<article class="finding" id="finding-{i}" data-source="{e(r["source"])}" '
                     f'data-group="{e(r["group"])}" data-severity="{e(r["severity"])}" '
                     f'data-category="{e(r["category"])}" data-rule="{e(r["rule"])}">'
                     f'<div class="finding-head"><span class="tag {e(r["severity"])}">{e(SEVERITIES[r["severity"]])}</span>'
                     f'<span class="muted">{e(SOURCES[r["source"]])} · {e(GROUPS[r["group"]])}</span></div>'
                     f'<h3>{e(r["title"])}</h3><p>{e(r["description"])}</p>'
                     f'<div class="finding-location">{e(r["location"])}</div>'
                     + detail("Inspect evidence",r["evidence"])+'</article>')
    return (f'<section id="findings-section"><div class="section-head"><h2>Findings</h2><output id="count" aria-live="polite"></output></div>'
            '<p class="muted">All sources in one list. Source counts include every status; the initial view shows new findings. Reports from different sources may overlap.</p>'
            f'<div class="source-chips">{source_buttons}</div>'
            '<div class="filters"><label>Source<select id="source">'+options(SOURCES,"All sources")+'</select></label>'
            '<label>Status<select id="scope">'+options(GROUPS,"All statuses","new")+'</select></label>'
            '<label>Severity<select id="severity">'+options(SEVERITY_FILTERS,"All severities")+'</select></label>'
            '<label>Category<select id="category">'+options(CATEGORY_LABELS,"All categories")+'</select></label>'
            '<label class="search-field">Search<input id="search" type="search" placeholder="File, rule, or text"></label>'
            '<button type="button" id="reset-filters">Reset</button></div>'
            '<div id="findings">'+''.join(cards)+'</div><p class="empty" id="empty" hidden>No findings match these filters.</p></section>')


def tool_state(tool):
    st=tool["status"]
    return status({"passed":"Passed","warnings":"Warnings","failed":"Failed","blocked":"Blocked"}.get(st,st),
                  {"passed":"good","warnings":"warn","failed":"error","blocked":"warn"}.get(st,"neutral"))


def tool_detail(tool, side):
    parts=[f'<p><strong>{e(side)}</strong> · {tool_state(tool)}</p>']
    if tool.get("command"):
        parts.append(f'<pre>{e(" ".join(tool["command"]))}</pre>')
    if tool.get("seconds") is not None:
        parts.append(f'<small>Exit {e(tool.get("exit_code"))} · {e(tool["seconds"])} s</small>')
    if tool.get("reason") or tool.get("parse_error"):
        parts.append(f'<p>{e(tool.get("reason") or tool.get("parse_error"))}</p>')
    parts.append('<div class="log-links">'+ " · ".join(f'<a href="{e(tool[k]["path"])}">{e(k.capitalize())}</a>'
                 for k in ("stdout","stderr","structured") if tool.get(k))+'</div>')
    return "".join(parts)


def native_side(tool, label):
    if tool.get("tests"):
        t=tool["tests"]
        count=f'{t["numPassedTests"]}/{t["numTotalTests"]} tests passed'
        passed=t["numPassedTests"] or 0; failed=t["numFailedTests"] or 0
        pending=max(0,(t["numTotalTests"] or 0)-passed-failed)
        visual=bar([("good",passed),("error",failed),("neutral",pending)],f"{passed} passed, {failed} failed, {pending} other")
    elif tool["status"]=="blocked":
        count="No verified result"; visual=""
    else:
        errors=sum(x["severity"]==2 for x in tool["diagnostics"])
        warnings=sum(x["severity"]!=2 for x in tool["diagnostics"])
        count=f'{errors} errors · {warnings} warnings'
        visual=""
    return f'<div class="check-side"><small>{label}</small>{tool_state(tool)}<strong>{e(count)}</strong>{visual}</div>'


def native_section(native):
    if not native or native.get("status")=="blocked":
        return f'<section id="native-checks"><h2>Native checks</h2><p>{e((native or {}).get("reason","Not requested"))}</p></section>'
    cards=[]
    for key in ("eslint","typecheck","jest"):
        a,b=(native["sides"][side]["tools"][key] for side in ("base","head"))
        comp=native["comparison"][key]
        if comp["status"]=="compared":
            new,existing,resolved=(len(comp[k]) for k in ("new","preexisting","resolved"))
            delta="No new diagnostics" if new==0 else f"{new} new diagnostics"
            buttons="".join(jump(f'<strong>{n}</strong><span>{label}</span>',source=key,scope=group,cls="mini-stat")
                            for n,label,group in ((new,"New","new"),(existing,"Existing","baseline"),(resolved,"Resolved","resolved")))
            delta_color="good" if new==0 else "error"
        else:
            delta="Comparison unavailable"; delta_color="warn"
            buttons=jump("Inspect available diagnostics",source=key,scope="unknown")
        note=""
        if key=="jest" and a.get("tests") and b.get("tests"):
            diff=b["tests"]["numPassedTests"]-a["tests"]["numPassedTests"]
            note=f'<p class="muted">{diff:+d} passing tests vs base</p>'
        cards.append(f'<article class="check-card"><h3>{SOURCES[key]}</h3><div class="check-sides">'
                     +native_side(a,"Before")+'<span class="arrow" aria-hidden="true">→</span>'+native_side(b,"After")+'</div>'
                     +f'<p>{status(delta,delta_color)}</p>{note}<div class="mini-stats">{buttons}</div>'
                     +detail("Commands and logs",tool_detail(a,"Base")+tool_detail(b,"Head"))+'</article>')
    return ('<section id="native-checks"><h2>Native checks</h2><p class="muted">Base → head. A pre-existing failure is still a failed check. Select a count to inspect its findings.</p>'
            '<div class="check-grid">'+''.join(cards)+'</div></section>')


def semantic_section(semantic):
    if not semantic:
        return '<section id="semantic-review"><h2>Semantic review</h2><p>Not requested.</p></section>'
    findings=semantic["findings"]; rejected=semantic["rejected"]
    audited=semantic["status"] in ("reviewed","partial")
    counts=Counter(f["category"] for f in findings)
    total=len(findings)+len(rejected)
    pipeline=('<div class="audit-flow">'+metric("Proposed",total,"Audited draft")+
              '<span class="arrow" aria-hidden="true">→</span>'+
              jump(f'<span>Accepted</span><strong>{len(findings)}</strong><small>View advisories</small>',source="semantic",scope="new",cls="metric metric-button")+
              metric("Rejected",len(rejected),"Not published")+'</div>') if audited else '<p>No audited draft available.</p>'
    categories="".join(jump(f'<span>{e(label)}</span><strong>{counts[key]}</strong>'+
                            bar([("blue",counts[key]),("neutral",max(0,len(findings)-counts[key]))],
                                f"{counts[key]} of {len(findings)} advisories"),
                            source="semantic",scope="new",category=key,cls="category-button")
                       for key,label in CATEGORIES.items())
    decisions="".join(f'<div class="audit-decision"><strong>{e(r["id"])}</strong><p>{e(r["reason"])}</p></div>' for r in rejected)
    label={"partial":"Reviewed · limited coverage","reviewed":"Reviewed","blocked":"Blocked"}.get(semantic["status"],semantic["status"])
    return (f'<section id="semantic-review"><div class="section-head"><h2>Semantic review</h2>{status(label,"warn" if semantic["status"]!="reviewed" else "good")}</div>'
            '<p class="muted">Independent No AI Slop and source-fidelity audit. Approved judgments are advisories, not violations.</p>'
            +pipeline+'<div class="category-grid">'+categories+'</div>'
            +(detail(f"Audit rejections ({len(rejected)})",decisions) if rejected else '')
            +'<p><a href="semantic.json">Review and audit evidence</a></p></section>')


def coverage_section(static):
    rules=static["catalog"]; counts=Counter(f["rule"] for f in static["findings"])
    hard=sum(not r.get("disabled") and r["severity"]=="violation" for r in rules)
    advisory=sum(not r.get("disabled") and r["severity"]=="review" for r in rules)
    unavailable=len(rules)-hard-advisory
    entries=[]
    for r in rules:
        label="Unavailable" if r.get("disabled") else "Deterministic" if r["severity"]=="violation" else "Advisory"
        text=r.get("disabled") or f'{r["standard"]["file"]}:{r["standard"]["line"]} · {r["standard"]["quote"]}'
        entries.append(detail(f'{r["title"]} · {label} · {counts[r["id"]]} new',f'<p>{e(text)}</p>'))
    return ('<section id="coverage"><div class="section-head"><h2>Rule coverage</h2><small>Implemented patterns, not all possible standards</small></div>'
            +bar([("blue",hard),("gold",advisory),("neutral",unavailable)],f"{hard} deterministic, {advisory} advisory, {unavailable} unavailable")
            +f'<div class="legend"><span><i class="swatch blue"></i>{hard} deterministic</span><span><i class="swatch gold"></i>{advisory} advisory</span><span><i class="swatch neutral"></i>{unavailable} unavailable</span></div>'
            +detail(f"Inspect {len(rules)} mapped rules","".join(entries),"catalogue")+'</section>')


def manual_section(static,native):
    entries=[]
    for r in static["manual"]:
        if r["title"]=="Import resolution and native tools" and native and native.get("status")!="blocked" and all(
                native["sides"][side]["tools"][key]["status"]!="blocked"
                for side in ("base","head") for key in ("eslint","typecheck","jest")):
            continue
        body=f'<p>{e(r["reason"])}</p><blockquote>{e(r["standard"]["quote"])}</blockquote><small>Coding standards, line {r["standard"]["line"]}</small>'
        entries.append(detail(r["title"],body,"manual-item"))
    return (f'<section id="manual-checks"><div class="section-head"><h2>Manual checks</h2><small>{len(entries)} review topics</small></div>'
            '<p class="muted">Questions that still require human judgment; no completion or pass is inferred.</p><button type="button" class="expand-toggle" data-expand-group="manual-checks" aria-expanded="false">Expand review topics</button><div class="manual-grid">'+''.join(entries)+'</div></section>')


def evidence_metric(label,value,note,target,color=""):
    return (f'<button type="button" class="metric metric-button {e(color)}" data-evidence-target="{e(target)}">'
            f'<span>{e(label)}</span><strong>{e(value)}</strong><small>{e(note)}</small></button>')


def evidence_section(static,native,semantic):
    gap_rows=[f'{g["file"]}: {g["message"]}' for g in static["gaps"]]
    semantic_limits=list(dict.fromkeys((semantic or {}).get("limitations",[])))
    native_limits=(native or {}).get("limitations",[])
    provenance="".join(f'<div class="revision"><small>{label}</small><code>{e(static[k])}</code></div>'
                       for k,label in (("base","Base"),("head","Head"),("policy","Policy")))
    provenance+=f'<p class="muted">Policy SHA-256 <code>{e(static["policy_sha256"])}</code></p><small>TypeScript parser {e(static["typescript"])}</small>'
    blocks=[detail("Pinned revisions and policy",provenance,"evidence-provenance"),
            detail("Static analysis scope and evidence",'<p>Exact Git blobs; baseline matches rule and subject. Semantic impact may still change.</p>'+
                   ("<ul>"+"".join(f'<li>{e(x)}</li>' for x in gap_rows)+"</ul>" if gap_rows else '<p>No input or parse gaps recorded.</p>'),"evidence-static")]
    if native and native.get("status")!="blocked":
        body=(f'<p>{e(native["isolation"])}</p><small>Node {e(native["node"])} · {len(native["fixtures"])} local fixture files</small>'
              +'<ul>'+''.join(f'<li>{e(x)}</li>' for x in native_limits)+'</ul><a href="native.json">Raw native evidence and hashes</a>')
        blocks.append(detail("Native execution environment",body,"evidence-native"))
    else:
        blocks.append(detail("Native execution environment",f'<p>{e((native or {}).get("reason","Not requested"))}</p>',"evidence-native"))
    if semantic:
        blocks.append(detail("Semantic evidence boundaries",('<ul>'+''.join(f'<li>{e(x)}</li>' for x in semantic_limits)+'</ul>') if semantic_limits else '<p>No additional limitations recorded.</p>',"evidence-semantic"))
    else:
        blocks.append(detail("Semantic evidence boundaries",'<p>Not requested.</p>',"evidence-semantic"))
    return ('<section id="evidence-limitations"><h2>Evidence and limitations</h2><div class="metrics">'
            +evidence_metric("Static input gaps",len(gap_rows),"Source / parse evidence","evidence-static","good" if not gap_rows else "warn")
            +evidence_metric("Semantic limitations",len(semantic_limits) if semantic else "—","Recorded by review and audit","evidence-semantic")
            +evidence_metric("Native environment notes",len(native_limits) if native and native.get("status")!="blocked" else "—","Execution scope","evidence-native")+'</div>'
            +''.join(blocks)+'</section>')


def render(static_html, native, semantic, static=None):
    # Legacy call shape remains available for the immutable v1 reports.
    if static is None:
        from full_report_v1 import render as legacy
        return legacy(static_html,native,semantic)
    rows=make_rows(static,native,semantic)
    current=Counter(r["severity"] for r in rows if r["group"]=="new")
    groups=Counter(r["group"] for r in rows)
    summary=('<section id="summary"><h2>Review summary</h2><div class="metrics">'
             +metric("Source files reviewed",static["counts"]["files"])
             +jump(f'<span>New violations / errors</span><strong>{current["violation"]+current["error"]}</strong><small>Static and native reports</small>',scope="new",severity="objective",cls="metric metric-button error")
             +jump(f'<span>New advisories / warnings</span><strong>{current["advisory"]+current["warning"]}</strong><small>Includes audited judgments</small>',scope="new",severity="judgment",cls="metric metric-button warn")
             +jump(f'<span>Pre-existing</span><strong>{groups["baseline"]}</strong><small>All sources</small>',scope="baseline",cls="metric metric-button")
             +'</div><p class="muted">Counts are reported findings, not deduplicated defects.</p></section>')
    # Fixed static shell is only used for the known, validated base styles.
    start=static_html.index("<style>")+len("<style>")
    end=static_html.index("</style>",start)
    css=static_html[start:end]+(HERE/"dashboard.css").read_text()
    js=(HERE/"dashboard.js").read_text()
    sections=summary+findings_section(rows)+native_section(native)+semantic_section(semantic)+coverage_section(static)+manual_section(static,native)+evidence_section(static,native,semantic)
    nav="".join(f'<a href="#{anchor}">{label}</a>' for anchor,label in (("findings-section","Findings"),("native-checks","Native checks"),("semantic-review","Semantic review"),("coverage","Coverage"),("manual-checks","Manual checks"),("evidence-limitations","Evidence")))
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; script-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'">'
            '<title>Standards review</title><style>'+css+'</style></head><body><header><div class="wrap">'
            '<p class="muted eyebrow">REVIEW PREPARATION · STAGE 4</p><h1>Coding standards review</h1>'
            f'<p class="muted">Base <code>{e(static["base"][:10])}</code> → Head <code>{e(static["head"][:10])}</code> · <a href="#evidence-limitations">Evidence and provenance</a></p>'
            f'<nav aria-label="Report sections">{nav}</nav></div></header><main class="wrap">{sections}</main><script>{js}</script></body></html>')
