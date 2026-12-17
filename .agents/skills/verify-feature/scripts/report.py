"""Deterministic, local HTML summary of a completed verification run."""
import argparse
from datetime import datetime
from html import escape
import json
from pathlib import Path
import subprocess
import sys
from urllib.parse import quote

CSS = """
:root{color-scheme:light dark;--bg:#f3f5f8;--panel:#fff;--ink:#162336;--muted:#526176;--line:#dce2ea;--pass:#16734c;--warn:#98620b;--fail:#b52d36;--soft:#eef2f7}
@media(prefers-color-scheme:dark){:root{--bg:#101722;--panel:#192330;--ink:#eef3fa;--muted:#b1bed0;--line:#344255;--pass:#75d5a5;--warn:#f4c36c;--fail:#ff9ba2;--soft:#233044}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
main{max-width:1060px;margin:auto;padding:40px 24px 64px}h1{font-size:34px;letter-spacing:-1px;margin:5px 0}h2{font-size:19px;margin:0 0 16px}h3{font-size:15px;margin:0 0 8px}
.eyebrow{font-size:12px;font-weight:700;letter-spacing:1.5px;text-transform:uppercase;color:var(--muted)}.muted,small{color:var(--muted)}.mono,pre{font-family:ui-monospace,SFMono-Regular,Consolas,monospace}
header{margin-bottom:26px}.subtitle{margin:8px 0;color:var(--muted);overflow-wrap:anywhere}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:14px;margin-bottom:20px}
.card,section{border:1px solid var(--line);background:var(--panel);border-radius:14px;padding:21px}section{margin:16px 0}.metric{font-size:26px;font-weight:700;margin:5px 0}.passed{color:var(--pass)}.blocked,.inconclusive,.interrupted,.requested{color:var(--warn)}.failed,.cleanup_failed{color:var(--fail)}.skipped,.not_attempted{color:var(--muted)}
.status{font-weight:650;text-transform:capitalize}.status:before{content:"●";font-size:10px;margin-right:7px;vertical-align:2px}
table{width:100%;border-collapse:collapse;text-align:left}th,td{padding:11px 9px;border-bottom:1px solid var(--line);vertical-align:top}th{font-size:12px;color:var(--muted);font-weight:650}tr:last-child td{border-bottom:0}.table-wrap{overflow-x:auto}
pre{white-space:pre-wrap;overflow-wrap:anywhere;background:var(--soft);border-radius:8px;padding:12px;font-size:12px;margin:9px 0}details{border-top:1px solid var(--line);padding:12px 0}summary{cursor:pointer;font-weight:550}a{color:inherit;text-decoration:underline;text-underline-offset:3px}img{display:block;max-width:100%;max-height:620px;width:auto;border:1px solid var(--line);border-radius:10px;margin:12px 0}figure{margin:0}figcaption{color:var(--muted);font-size:13px}.note{font-size:13px;color:var(--muted);margin:12px 0 0}.bar{height:7px;border-radius:5px;background:var(--line);overflow:hidden;margin-top:14px}.bar i{display:block;height:100%;background:var(--pass)}footer{font-size:12px;color:var(--muted);margin-top:25px}
@media(max-width:580px){main{padding:22px 12px}h1{font-size:27px}.card,section{padding:14px}th,td{padding:9px 5px}}
"""


def e(value):
    return escape(str(value), quote=True)


def label(value):
    return str(value).replace("-", " ").replace("_", " ").capitalize()


def status(value):
    value = str(value)
    css = value if value in {"passed", "blocked", "failed", "skipped", "inconclusive",
                             "cleanup_failed", "interrupted", "requested", "not_attempted"} else ""
    return f'<span class="status {css}">{e(label(value))}</span>'


def load_events(folder):
    events = []
    file = folder / "events.jsonl"
    if file.is_file():
        with file.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    event = json.loads(line)
                    if isinstance(event, dict):
                        events.append(event)
                except json.JSONDecodeError:
                    continue
    return events


def duration(events):
    finish = next((i for i, v in enumerate(events) if v.get("status") == "finished"), len(events)-1)
    times = [v["time"] for v in events[:finish+1] if isinstance(v.get("time"), (float, int))]
    if len(times) < 2:
        return "Not recorded"
    seconds = round(max(times) - min(times))
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes}m {seconds:02d}s"


def event_excerpt(event):
    observation = str(event.get("observation", ""))
    lines = observation.splitlines()
    # Prefer the actual error or compact changed state, not a whole UI dump.
    errors = [s for s in lines if s.startswith("Error")]
    if errors:
        return errors[0][:1000]
    return "\n".join(lines[:3])[:600]


def evidence_for(events, platform, objective):
    relevant = [v for v in events if v.get("platform") == platform and v.get("objective") == objective]
    errors = [v for v in relevant if v.get("exitCode", 0) != 0]
    if errors:
        return "\n".join(event_excerpt(v) for v in errors[:2])
    return ""


def render(folder):
    folder = Path(folder).resolve()
    result_path = folder / "verification-result.json"
    data = json.loads(result_path.read_text(encoding="utf-8"))
    events = load_events(folder)
    platforms = data.get("platforms", {})
    overall = data.get("status", "unknown")
    started = next((v.get("time") for v in events if isinstance(v.get("time"), (int, float))), None)
    date = datetime.fromtimestamp(started).astimezone().strftime("%d %b %Y · %H:%M:%S %Z") if started is not None else "Date not recorded"
    parts = [
        '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
        '<title>Feature verification · ' + e(folder.name) + '</title><style>' + CSS + '</style></head><body><main>',
        '<header><div class="eyebrow">Feature verification / Run results</div><h1>' + e(label(data.get("scenario", "Verification"))) + '</h1>',
        '<p class="subtitle mono">' + e(folder.name) + '</p><div class="muted">' + e(date) + '</div></header>',
        '<div class="grid"><div class="card"><div class="eyebrow">Overall result</div><div class="metric">' + status(overall) + '</div><small>Selected scenario only</small></div>',
        '<div class="card"><div class="eyebrow">Recorded duration</div><div class="metric">' + e(duration(events)) + '</div><small>First to last recorded event</small></div>',
    ]
    for platform, report in platforms.items():
        objectives = report.get("objectives", [])
        count = sum(o.get("status") == "passed" for o in objectives)
        total = len(objectives)
        pct = round(100 * count / total) if total else 0
        parts.append(f'<div class="card"><div class="eyebrow">{e(platform)}</div><div class="metric">{status(report.get("status", "unknown"))}</div><small>{count}/{total} objectives passed</small><div class="bar"><i style="width:{pct}%"></i></div></div>')
    parts.append("</div>")
    plan = data.get("plan")
    if plan:
        parts.append('<section><h2>Selected verification scope</h2>')
        parts.append('<p><strong>Purpose:</strong> ' + e(plan.get("purpose", "")) + '</p>')
        parts.append('<p><strong>Selection rationale:</strong> ' + e(plan.get("selectionReason", "")) + '</p>')
        parts.append('<p><strong>Specification:</strong> ' + e(plan.get("spec", "")) + '</p>')
        parts.append('<p><a href="verification-plan.json">Exact execution plan</a></p>')
        if plan.get("limitations"):
            parts.append('<h3>Limitations and unverified behavior</h3><ul>')
            for limitation in plan["limitations"]:
                parts.append('<li>' + e(limitation["behavior"]) + ' — ' + e(limitation["reason"]) + '</li>')
            parts.append('</ul>')
        parts.append('</section>')
    for platform, report in platforms.items():
        parts.append(f'<section><h2>{e(platform.upper() if platform == "ios" else platform.capitalize())} · {status(report.get("status","unknown"))}</h2>')
        if report.get("reason"):
            parts.append(f'<p>{e(report["reason"])}</p>')
        if report.get("holdSeconds") is not None:
            parts.append(f'<p><small>Deliberate waits: {e(report["holdSeconds"])} s; marks: {e(", ".join(report.get("marks", [])) or "none")}</small></p>')
        objectives = report.get("objectives", [])
        if objectives:
            parts.append('<div class="table-wrap"><table><thead><tr><th>Objective</th><th>Result</th><th>Attempts</th><th>Expected state / observation</th></tr></thead><tbody>')
            for obj in objectives:
                ident = obj.get("id", "")
                expected = ", ".join(map(str, obj.get("expected", [])))
                reason = obj.get("reason", "")
                detail = evidence_for(events, platform, ident)
                description = "<br>".join(e(v) for v in (expected, reason) if v) or "—"
                if obj.get("expectedBehavior"):
                    description += "<br><strong>Expected:</strong> " + e(obj["expectedBehavior"])
                if obj.get("sourceRef"):
                    description += "<br><small>Source: " + e(obj["sourceRef"]) + "</small>"
                assertion = obj.get("assertion", {})
                method = assertion.get("method")
                if method:
                    description += "<br><small>Assertion: " + e(label(method)) + "</small>"
                if assertion.get("note"):
                    description += "<br>" + e(assertion["note"])
                evidence = assertion.get("evidence")
                if isinstance(evidence, str):
                    candidate = folder / evidence
                    if (not candidate.is_symlink() and candidate.is_file() and
                            candidate.resolve().is_relative_to(folder)):
                        description += '<br><a href="' + e(quote(evidence)) + '">Assertion screenshot</a>'
                if obj.get("timing"):
                    description += "<br><small>Timing: " + e(", ".join(f"{k} {v:+.1f} s" for k, v in obj["timing"].items())) + "</small>"
                if obj.get("automationSeconds") is not None:
                    description += "<br><small>Automation: " + e(obj["automationSeconds"]) + " s</small>"
                if detail:
                    description += '<pre>' + e(detail) + '</pre>'
                parts.append(f'<tr><td>{e(label(ident))}</td><td>{status(obj.get("status","unknown"))}</td><td>{e(obj.get("attempts","—"))}</td><td>{description}</td></tr>')
            parts.append("</tbody></table></div>")
        parts.append("</section>")
    if data.get("error") or data.get("interrupted"):
        parts.append('<section><h2>Execution interruption</h2><p>' + e(data.get("error") or "Run interrupted") + '</p></section>')
    parts.append('<section><h2>Cleanup</h2><div class="table-wrap"><table><tbody>')
    for name, outcome in data.get("cleanup", {}).items():
        note = "; ".join(str(outcome[k]) for k in ("reason", "automationCloseWarning") if outcome.get(k))
        parts.append(f'<tr><td>{e(label(name))}</td><td>{status(outcome.get("status","unknown"))}</td><td>{e(note)}</td></tr>')
    if not data.get("cleanup"):
        parts.append('<tr><td colspan="3" class="muted">No cleanup outcomes recorded.</td></tr>')
    parts.append('</tbody></table></div></section>')
    # Only local, regular, run-owned image files; never load URLs or follow symlinks.
    pictures = [p for p in sorted(folder.glob("*.png")) if p.is_file() and not p.is_symlink()]
    evidence_dir = folder / "evidence"
    if evidence_dir.is_dir() and not evidence_dir.is_symlink():
        pictures += [p for p in sorted(evidence_dir.glob("*.png")) if p.is_file() and not p.is_symlink()]
    if pictures:
        parts.append('<section><h2>Captured evidence</h2>')
        for pic in pictures[:12]:
            href = quote(pic.relative_to(folder).as_posix())
            parts.append(f'<figure><a href="{e(href)}"><img src="{e(href)}" alt="{e(pic.stem)}" loading="lazy"></a><figcaption>{e(pic.name)}</figcaption></figure>')
        parts.append('<p class="note">Screenshots document observed state; they do not by themselves establish the cause of a failure.</p></section>')
    parts.append('<section><h2>Execution events</h2>')
    # Collapsed per-platform action log avoids clutter; raw events remain available.
    for platform in platforms:
        relevant = [v for v in events if v.get("platform") == platform and v.get("status") == "observation"]
        if not relevant:
            continue
        parts.append(f'<details><summary>{e(platform)} · {len(relevant)} recorded commands</summary>')
        for v in relevant:
            parts.append(f'<p><strong>{e(label(v.get("objective","")))} / {e(v.get("command",""))}</strong> · attempt {e(v.get("attempt","—"))} · exit {e(v.get("exitCode","—"))}</p>')
            if v.get("observation"):
                parts.append('<pre>' + e(event_excerpt(v)) + '</pre>')
        parts.append('</details>')
    parts.append('<p class="note">A blocked objective is not automatically an application defect. This report does not imply coverage beyond the selected scenario.</p></section>')
    parts.append('<footer>Source: <a href="verification-result.json">verification-result.json</a> · <a href="events.jsonl">events.jsonl</a> · Generated locally without AI or external resources.</footer></main></body></html>')
    out = folder / "report.html"
    tmp = folder / ".report.html.tmp"
    tmp.write_text("\n".join(parts), encoding="utf-8")
    tmp.replace(out)
    return out


def open_report(path):
    """Request the default browser without waiting for it to close."""
    if sys.platform == "darwin":
        subprocess.run(["open", str(path)], check=True, timeout=10,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    elif sys.platform.startswith("linux"):
        subprocess.run(["xdg-open", str(path)], check=True, timeout=10,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    elif sys.platform == "win32":
        import os
        os.startfile(str(path))
    else:
        raise RuntimeError("No supported browser launcher")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_directory", type=Path)
    parser.add_argument("--open", action="store_true", dest="show")
    args = parser.parse_args()
    path = render(args.run_directory)
    print(f"Report generated: {path}", flush=True)
    if args.show:
        open_report(path)
        print("Browser opening requested.", flush=True)


if __name__ == "__main__":
    main()
