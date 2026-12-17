"""Render a local HTML report using escaped text and validated asset references."""
import base64
import hashlib
from html import escape
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def e(value):
    # Git filenames may carry invalid UTF-8. Show the escaped bytes as evidence labels.
    return escape(str(value).encode("utf-8", "backslashreplace").decode("utf-8"), quote=True)


def option_list(values):
    return '<option value="">All</option>' + "".join(
        f'<option value="{e(value)}">{e(value)}</option>' for value in sorted({v for v in values if v}))


def source_cell(ref):
    if ref is None:
        return '<span class="muted">—</span>'
    value = json.dumps(ref["value"], ensure_ascii=False) if ref["value"] != ref["raw"] else ref["value"]
    return (f'<pre>{e(value)}</pre><small class="citation">'
            f'{e(ref["commit"])} · {e(ref["path"])}:{ref["line"]}</small>')


def text_section(facts):
    rows = facts["text"]
    if not rows:
        return '<section><h2>Text changes</h2><p>No changes found in supported locale strings or source text candidates.</p></section>'
    output = []
    for row in rows:
        locale = row["locale"] or ""
        label = e(row["label"])
        if row["bundle"]:
            label += f'<small>{e(row["bundle"])}</small>'
        placeholder = row["placeholder_change"]
        if placeholder:
            before, after = (", ".join(f"{name} ×{count}" for name, count in placeholder[side].items()) or "none"
                             for side in ("before", "after"))
            label += f'<small>Placeholder signature changed<br>{e(before)} → {e(after)}</small>'
        basis = "Locale string" if row["basis"] == "locale" else "Source candidate"
        output.append(f'<tr data-locale="{e(locale)}" data-basis="{row["basis"]}">'
                      f'<td><span class="tag {row["change"]}">{row["change"]}</span><small>{basis}'
                      f'{e(" · " + locale) if locale else ""}</small>{label}</td>'
                      f'<td>{source_cell(row["before"])}</td><td>{source_cell(row["after"])}</td></tr>')
    locales = option_list(row["locale"] for row in rows)
    return f'''<section id="text"><h2>Text changes</h2>
<p class="muted">Locale rows compare exact strings within the same bundle. Source candidates identify likely UI literals and preserve source spelling. Placeholder signatures are best effort.</p>
<div class="filters"><label>Search <input id="text-search" type="search"></label>
<label>Locale <select id="text-locale">{locales}</select></label>
<label>Evidence <select id="text-basis"><option value="">All</option><option value="locale">Locale strings</option><option value="candidate">Source candidates</option></select></label>
<output id="text-count" aria-live="polite">{len(rows)} shown</output></div>
<div class="scroll" tabindex="0" aria-label="Text changes table"><table><thead><tr><th scope="col">Change</th><th scope="col">Base</th><th scope="col">Head</th></tr></thead>
<tbody>{"".join(output)}</tbody></table></div></section>'''


def asset_meta(metadata):
    parts = []
    if metadata.get("width") and metadata.get("height"):
        parts.append(f'{metadata["width"]} × {metadata["height"]} px')
    if "duration_seconds" in metadata:
        parts.append(f'{metadata["duration_seconds"]:.3f} s')
    return " · ".join(parts)


def git_cell(side):
    if not side:
        return '<span class="muted">—</span>'
    meta = asset_meta(side.get("metadata", {}))
    size = f'{side["bytes"]:,} bytes' if "bytes" in side else "Size unavailable"
    hash_text = f'SHA-256 {side["sha256"]}' if "sha256" in side else f'Git object {side["git_oid"]}'
    return (f'{e(side["path"])}<small>{e(size)}{e(" · " + meta) if meta else ""}</small>'
            f'<small class="citation">{e(hash_text)}</small>')


def inventory(facts):
    rows = facts["git_assets"]
    body = "".join(f'<tr><td><span class="tag {row["change"]}">{row["change"]}</span></td>'
                   f'<td>{git_cell(row["before"])}</td><td>{git_cell(row["after"])}</td></tr>' for row in rows)
    content = ('<div class="scroll" tabindex="0" aria-label="Git asset changes table"><table><thead>'
               '<tr><th scope="col">Change</th><th scope="col">Base</th><th scope="col">Head</th></tr>'
               f'</thead><tbody>{body}</tbody></table></div>') if rows else '<p>No asset paths changed in the pinned diff.</p>'
    return f'<section><h2>Git asset changes</h2>{content}</section>'


def img(item, label):
    return f'<img src="../{e(item["snapshot"])}" alt="{e(label)}" loading="lazy">'


def media_dims(item):
    meta = item["metadata"]
    description = asset_meta(meta)
    if item["kind"] == "video":
        missing = []
        if "duration_seconds" not in meta:
            missing.append("duration unavailable")
        if not meta.get("width") or not meta.get("height"):
            missing.append("dimensions unavailable")
        description = " · ".join(filter(None, (description, *missing)))
    return description


def platform_key(item):
    platform = (item.get("platform") or "").strip()
    if not platform:
        return "unspecified"
    key = platform.casefold()
    return key if key in ("ios", "android") else "other:" + key


def platform_label(key, item):
    return {"ios": "iOS", "android": "Android", "unspecified": "Platform not specified"}.get(
        key, (item.get("platform") or "").strip())


def card(item):
    name = item["id"]
    caption = item.get("caption") or f'{item["role"]} · {name}'
    if item["kind"] == "image":
        preview = f'<div class="viewport">{img(item, caption)}</div>'
    else:
        video = f'<video id="video-{e(name)}" controls preload="metadata" playsinline src="../{e(item["snapshot"])}"></video>'
        frames = "".join(f'<button type="button" id="frame-{e(frame["id"])}" data-time="{frame["seconds"]}" data-video="{e(name)}">'
                         f'{img(frame, "Sampled video frame")}<span>{frame["seconds"]:.3f} s</span></button>' for frame in item["frames"])
        preview = video + (f'<div class="frames">{frames}</div>' if frames else '<p class="muted">No sampled frames available.</p>')
    details = " · ".join(filter(None, (item["role"], item.get("platform"), item.get("locale"), media_dims(item))))
    return (f'<article class="media-card" id="media-{e(name)}" data-platform="{e(platform_key(item))}" '
            f'data-locale="{e(item.get("locale", ""))}"><h3>{e(caption)}</h3><p class="muted">{e(details)}</p>{preview}'
            f'<details><summary>Source and file digest</summary><small>{e(name)} · {e(item["source"])}</small>'
            f'<small>{e(item["path"])} · {item["bytes"]:,} bytes · {e(item["metadata"]["basis"])}</small>'
            f'<small class="citation">SHA-256 {e(item["sha256"])}</small></details></article>')


def gallery(facts):
    items = facts["media"]
    if not items:
        return '<section><h2>Supplied media</h2><p>Visual evidence unavailable. No screenshots or videos were supplied.</p></section>'
    by_id = {item["id"]: item for item in items}
    groups = {}
    for item in items:
        key = platform_key(item)
        group = groups.setdefault(key, {"label": platform_label(key, item), "items": [], "pairs": []})
        group["items"].append(item)
    for name, pair in facts["pairs"].items():
        before, after = (by_id[pair[key]] for key in ("before", "after"))
        panels = "".join(f'<figure><figcaption>{role.capitalize()} · {e(item["id"])}</figcaption>'
                         f'<div class="viewport">{img(item, item.get("caption") or item["id"])}</div></figure>'
                         for role, item in (("before", before), ("after", after)))
        key = platform_key(before)
        groups[key]["pairs"].append(f'<article class="comparison media-card" data-platform="{e(key)}" '
                     f'data-locale="{e(before.get("locale", ""))}"><h4>Comparison · {e(name)}</h4><div class="pair">{panels}</div></article>')
    order = sorted(groups, key=lambda k: ({"ios": 0, "android": 1, "unspecified": 3}.get(k, 2), k))
    options = '<option value="">All platforms</option>' + "".join(
        f'<option value="{e(key)}">{e(groups[key]["label"])}</option>' for key in order)
    sections = []
    for index, key in enumerate(order):
        group = groups[key]
        count = len(group["items"])
        heading_id = f"media-platform-heading-{index}"
        sections.append(
            f'<section class="platform-group" data-platform-group="{e(key)}" aria-labelledby="{heading_id}">'
            f'<div class="platform-heading"><h3 id="{heading_id}">{e(group["label"])}</h3>'
            f'<span class="platform-count" aria-live="polite">{count} {"asset" if count == 1 else "assets"}</span></div>'
            f'<div class="comparisons">{"".join(group["pairs"])}</div>'
            f'<div class="gallery">{"".join(map(card, group["items"]))}</div></section>')
    return f'''<section id="media"><h2>Supplied media</h2>
<div class="filters"><label>Platform <select id="media-platform">{options}</select></label>
<label>Locale <select id="media-locale">{option_list(item.get("locale", "") for item in items)}</select></label>
<label>Screenshot size <select id="media-size"><option value="280">Compact</option><option value="400" selected>Default</option><option value="640">Large</option></select></label></div>
<div class="platform-groups">{"".join(sections)}</div>
<p id="media-empty" hidden>No media matches these filters.</p></section>'''


def observations(facts, claims):
    if claims is None:
        reason = "Pending a visual reviewer and independent fidelity review." if facts["media"] else "Unavailable without supplied media."
        return f'<section><h2>Visual analysis</h2><p>{reason}</p></section>'
    output = []
    spec = facts["spec"]
    if spec:
        provenance = f'{spec["commit"] or spec.get("source")} · {spec["path"]}'
    for claim in claims["claims"]:
        links = []
        for ref in claim["evidence"]:
            name = ref["asset_id"]
            seconds = f' · {ref["seconds"]:.3f} s' if "seconds" in ref else ""
            if "frame_id" in ref:
                target = f'frame-{ref["frame_id"]}'
                label = ref["frame_id"]
            else:
                target, label = f"media-{name}", name
            coords = f' · box {e(ref["box"])} px' if "box" in ref else ""
            links.append(f'<a class="evidence-link" href="#{e(target)}">{e(label)}{seconds}</a>{coords}')
        links.extend(f'<a href="#claim-{e(ref)}">{e(ref)}</a>' for ref in claim.get("observations", []))
        citation = claim.get("spec")
        cited = ""
        if citation:
            cited = (f'<details><summary>Spec lines {citation["start"]}–{citation["end"]}</summary>'
                     f'<small class="citation">{e(provenance)}</small><pre>{e(citation["quote"])}</pre></details>')
        output.append(f'<article class="claim" id="claim-{e(claim["id"])}"><h3>{e(claim["kind"].capitalize())} · {e(claim["id"])}</h3>'
                      f'<p>{e(claim["text"])}</p><small>{" · ".join(links)}</small>{cited}</article>')
    inspected = set(claims["inspected"])
    unseen = [item["id"] for item in facts["media"]
              if item["id"] not in inspected and not any(frame["id"] in inspected for frame in item["frames"])]
    coverage = (f'<p>Media without reviewer observations may have limited coverage. Uninspected assets · {e(", ".join(unseen))}.</p>'
                if unseen else '<p>The reviewer inspected each supplied asset or a sampled frame. Coverage follows the evidence and spec passages cited below.</p>')
    if spec and not any("spec" in record for record in claims["claims"]):
        coverage += "<p>No claim cites a requirement from the supplied spec.</p>"
    return (f'<section><h2>Visual analysis</h2>{coverage}{"".join(output)}'
            f'<details><summary>Review provenance</summary><p>Visual reviewer · {e(claims["reviewer"])}<br>'
            f'Editor · {e(claims["editor"])}<br>Independent fidelity reviewer · {e(claims["fidelity"]["reviewer"])}</p>'
            f'<p>{e(claims["fidelity"]["reason"])}</p></details></section>')


def render(facts, claims, evidence_sha):
    script = (HERE / "report.js").read_text(encoding="utf-8")
    css = (HERE / "report.css").read_text(encoding="utf-8")
    integrity = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode("ascii")
    policy = (f"default-src 'none'; script-src 'sha256-{integrity}'; style-src 'unsafe-inline'; "
              "img-src file:; media-src file:; base-uri 'none'; form-action 'none'; object-src 'none'")
    counts = (
        ("Changed paths", facts["changed_paths"]), ("Git asset changes", len(facts["git_assets"])),
        ("Locale strings", sum(row["basis"] == "locale" for row in facts["text"])),
        ("Source candidates", sum(row["basis"] == "candidate" for row in facts["text"])),
        ("Supplied media", len(facts["media"])), ("Comparisons", len(facts["pairs"])),
    )
    metrics = "".join(f'<div><dt>{e(label)}</dt><dd>{value:,}</dd></div>' for label, value in counts)
    gaps = "".join(f"<li>{e(gap)}</li>" for gap in facts["gaps"])
    spec = facts["spec"]
    spec_note = (f'<p>Spec · {e(spec["path"])} · {e(spec["commit"] or spec.get("source"))}'
                 f'<small class="citation">SHA-256 {e(spec["sha256"])}</small></p>') if spec else ''
    manifest = facts["manifest"]
    manifest_note = (f'<p>Media manifest · {e(manifest["path"])}<small class="citation">SHA-256 {e(manifest["sha256"])}'
                     '</small></p>') if manifest else ''
    limitations = (f'<section><h2>Scope and provenance</h2>{spec_note}{manifest_note}'
                   '<p>Source candidates can miss computed text and may include UI-like values used elsewhere. '
                   'Visual analysis describes supplied captures. A browser may lack a video codec. '
                   'Asset and source evidence supports review preparation.</p>'
                   f'{f"<ul>{gaps}</ul>" if gaps else ""}<small class="citation">Evidence SHA-256 {e(evidence_sha)}</small></section>')
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{e(policy)}">
<title>Asset review · {e(facts["run_id"])}</title><style>{css}</style></head>
<body><header><div class="wrap"><h1>Asset review</h1><p class="revs">Base <code>{e(facts["base"])}</code><br>Head <code>{e(facts["head"])}</code></p>
<dl class="metrics">{metrics}</dl></div></header><main class="wrap">
{text_section(facts)}{inventory(facts)}{gallery(facts)}{observations(facts, claims)}{limitations}
</main><script>{script}</script></body></html>
'''
