"""Render audited judgments and native evidence beside the static report."""
from html import escape

def e(value):
    return escape(str(value if value is not None else ""), quote=True)


def native_section(native):
    if not native or native.get("status") == "blocked":
        reason = (native or {}).get("reason", "Not requested")
        return f'<section><h2>Native checks</h2><p>{e(reason)}</p></section>'
    labels = {"eslint": "ESLint", "typecheck": "TypeScript", "jest": "Jest"}
    rows, details = [], []
    for key, label in labels.items():
        a, b = (native["sides"][side]["tools"][key] for side in ("base", "head"))
        comp = native["comparison"][key]
        def summary(tool):
            status = tool["status"]
            if tool.get("tests"):
                tests = tool["tests"]
                text = f'{tests["numPassedTests"]}/{tests["numTotalTests"]} tests passed'
            elif status == "blocked":
                text = tool.get("reason", tool.get("parse_error", "Check logs"))
            else:
                text = f'{len(tool["diagnostics"])} diagnostics'
            color = "good" if status == "passed" else "error" if status == "failed" else "warn"
            return f'<span class="native-status {color}">{e(status.capitalize())}</span><br><small>{e(text)}</small>'
        counts = [str(len(comp[x])) if comp["status"] == "compared" else "—"
                  for x in ("new", "preexisting", "resolved")]
        rows.append(f'<tr><th scope="row">{label}</th><td>{summary(a)}</td><td>{summary(b)}</td>'
                    + "".join(f'<td>{e(c)}</td>' for c in counts) + '</tr>')
        cards = []
        for group in ("new", "preexisting", "resolved"):
            for d in comp[group]:
                loc = f'{d["file"] or "Global diagnostic"}' + (f':{d["line"]}' if d.get("line") else "")
                cards.append(f'<article class="finding"><div class="muted">{e(group.capitalize())} · {e(d["rule"])}</div>'
                             f'<strong>{e(loc)}</strong><pre>{e(d["message"])}</pre>'
                             + (f'<details><summary>Failure output</summary><pre>{e(d["detail"])}</pre></details>' if d.get("detail") else "")+'</article>')
        logs = []
        for side, item in (("Base", a), ("Head", b)):
            for k in ("stdout", "stderr", "structured"):
                if item.get(k):
                    logs.append(f'<a href="{e(item[k]["path"])}">{side} {k}</a>')
        details.append(f'<details class="native-details"><summary>{label} · diagnostics and logs</summary>'
                       + ("".join(cards) or '<p class="muted">No comparable diagnostics.</p>')
                       + '<div class="log-links">'+" · ".join(logs)+'</div></details>')
    limitations = "".join(f'<li>{e(x)}</li>' for x in native.get("limitations", []))
    return ('<section id="native-checks"><h2>Native checks</h2>'
            '<p>Full-project checks on the pinned revisions. New diagnostics are compared with the baseline; '
            'existing failures are not treated as a pass.</p><div class="scroll"><table><thead><tr>'
            '<th>Check</th><th>Before</th><th>After</th><th>New</th><th>Existing</th><th>Resolved</th>'
            '</tr></thead><tbody>'+"".join(rows)+'</tbody></table></div>'+"".join(details)
            +f'<details><summary>Execution and dependency provenance</summary><p>{e(native["isolation"])}</p>'
            f'<p>Node {e(native["node"])} · {len(native["fixtures"])} local fixture files</p>'
            f'<ul>{limitations}</ul><p><a href="native.json">Native result and artifact hashes</a></p></details></section>')


def semantic_section(semantic):
    if not semantic:
        return '<section><h2>Semantic review</h2><p>Not requested.</p></section>'
    cards = []
    labels = {"code-smell": "Code smell", "architecture": "Architecture", "semantic-naming": "Semantic naming"}
    for f in semantic["findings"]:
        evidence = "".join(f'<details><summary>{e(r["file"])}:{r["start"]}–{r["end"]}</summary>'
                           f'<pre>{e(r["quote"])}</pre><small>Revision {e(r["revision"])}</small></details>' for r in f["evidence"])
        category = labels[f["category"]] + (" · "+f["smell"] if f["smell"] else "")
        cards.append(f'<article class="finding semantic-card" data-category="{e(f["category"])}">'
                     f'<p class="muted">{e(category)} · AI advisory</p><h3>{e(f["title"])}</h3>'
                     f'<p><strong>Observation:</strong> {e(f["observation"])}</p>'
                     f'<p><strong>Concern:</strong> {e(f["concern"])}</p>'
                     f'<p><strong>Suggested change:</strong> {e(f["suggestion"])}</p>{evidence}</article>')
    rejected = "".join(f'<li><strong>{e(r["id"])}</strong> — {e(r["reason"])}</li>' for r in semantic["rejected"])
    limitations = "".join(f'<li>{e(x)}</li>' for x in dict.fromkeys(semantic["limitations"]))
    categories = "".join(
        f'<span class="semantic-count">{e(label)}: {sum(f["category"]==key for f in semantic["findings"])}</span>'
        for key,label in labels.items())
    audit = ('Independent No AI Slop and source-fidelity audit completed.' if semantic["status"] in ("reviewed","partial")
             else 'No approved semantic findings; the review or audit was blocked.')
    return (f'<section id="semantic-review"><h2>Semantic review</h2><p>{e(audit)} '
            'These are judgments, not deterministic violations.</p>'
            f'<div class="metrics"><div class="metric"><span>Approved advisories</span><strong>{len(cards)}</strong></div>'
            f'<div class="metric"><span>Rejected by audit</span><strong>{len(semantic["rejected"])}</strong></div></div>'
            + f'<p class="semantic-categories">{categories}</p>'
            + ("".join(cards) or '<p class="muted">No approved advisories.</p>')
            + (f'<details><summary>Rejected findings</summary><ul>{rejected}</ul></details>' if rejected else '')
            + (f'<details><summary>Coverage and limitations</summary><ul>{limitations}</ul></details>' if limitations else '')
            + '<p><a href="semantic.json">Review and audit provenance</a></p></section>')


def render(static_html, native, semantic):
    anchor = '<section><h2>Manual checks</h2>'
    if static_html.count(anchor) != 1:
        raise ValueError("Static report template is incompatible")
    static_html = static_html.replace(
        'Full ESLint, typecheck and Jest not run; this is not a lint or test pass.',
        'Native tooling and semantic judgments are reported separately below.')
    static_html = static_html.replace(
        "Full ESLint, TypeScript type checking and Jest are separate checks, not executed by this read-only static review.",
        "The native checks are separate from static analysis; see their actual execution status above.")
    static_html = static_html.replace('</style>', '''
.native-status{font-weight:650}.native-status.good{color:#19774e}.native-status.error{color:#b03b4b}
.native-status.warn{color:#956518}.native-details{border-top:1px solid var(--line);padding:10px 0}
.log-links{font-size:12px;overflow-wrap:anywhere}.semantic-categories{display:flex;flex-wrap:wrap;gap:12px;color:var(--muted)}.semantic-card{border-left-color:#758bbd}
</style>''', 1)
    return static_html.replace(anchor, native_section(native)+semantic_section(semantic)+anchor, 1)
