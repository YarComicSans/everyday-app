"""Fixed Stage 5 source loader and deterministic report assembly."""

import argparse, base64, hashlib, html, json, pathlib, collections, subprocess, tempfile, shutil
from urllib.parse import quote

E = html.escape


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def load(p):
    return json.loads(p.read_text())


def save(p, v):
    p.write_text(json.dumps(v, indent=2, ensure_ascii=False))


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def args():
    p = argparse.ArgumentParser()
    p.add_argument("--root", type=pathlib.Path, required=True)
    p.add_argument("--review-id", required=True)
    p.add_argument("--output", type=pathlib.Path, required=True)
    p.add_argument("--decisions", type=pathlib.Path)
    p.add_argument("--preview", action="append", default=[])
    p.add_argument("--fallback", action="store_true")
    return p.parse_args()


def roll(statuses):
    if "failed" in statuses:
        return "failed"
    if all(x == "passed" for x in statuses):
        return "passed"
    if "passed" in statuses:
        return "partial"
    return next(x for x in ("blocked", "inconclusive", "not_verified") if x in statuses)


def sources(a):
    root = a.root.resolve()
    require(
        pathlib.Path(a.review_id).name == a.review_id and a.review_id not in (".", ".."),
        "Invalid review ID",
    )
    p = root / ".development/runs" / a.review_id
    r = load(p / "review.json")
    i = load(p / "evidence-index.json")
    require(
        r["schemaVersion"] == i["schemaVersion"] == 1
        and r["kind"] == "evidence-review"
        and i["kind"] == "evidence-index",
        "Unsupported source schema",
    )
    require(r["input"] == i["input"], "Source input mismatch")
    require(
        digest(p / "evidence-index.json") == r["indexSha256"]
        and digest(p / "claims.json") == r["claimsSha256"],
        "Stale review sources",
    )
    spec = (root / r["input"]["spec"]).resolve()
    require(
        spec.is_relative_to(root) and digest(spec) == r["input"]["specSha256"],
        "Stale specification",
    )
    items = {x["id"]: x for x in i["items"]}
    require(len(items) == len(i["items"]), "Duplicate evidence")
    cs = {x["id"]: x for x in r["claims"]}
    require(len(cs) == len(r["claims"]) and bool(cs), "Duplicate or empty claims")
    raw = load(p / "claims.json")
    require(
        raw.get("claims") == r["claims"] and raw.get("reviewer") == r["reviewer"],
        "Finalized claims differ from original claims",
    )
    pairs = {(c["id"], k): v for c in cs.values() for k, v in c["results"].items()}
    allowed = {"passed", "failed", "blocked", "inconclusive", "not_verified"}
    for c in cs.values():
        require(
            bool(c["platforms"])
            and set(c["platforms"]) == set(c["results"])
            and set(c["platforms"]) <= set(r["input"]["platforms"]),
            "Invalid applicability",
        )
    for (cid, k), v in pairs.items():
        require(
            v["status"] in allowed
            and all(x in items and items[x]["platform"] == k for x in v["evidence"]),
            "Invalid claim evidence/status",
        )
    require(
        len({q["id"] for q in r["requirements"]}) == len(r["requirements"]), "Duplicate requirement"
    )
    require(
        set(r["counts"]["claims"]) == set(r["input"]["platforms"]), "Platform count keys mismatch"
    )
    assigned = []
    for q in r["requirements"]:
        require(
            q["claims"] and all(cs[c]["requirement"] == q["id"] for c in q["claims"]),
            "Invalid requirement claims",
        )
        assigned += q["claims"]
        by = collections.defaultdict(list)
        for c in q["claims"]:
            for k, v in cs[c]["results"].items():
                by[k].append(v["status"])
        require(
            {k: roll(v) for k, v in by.items()} == q["platforms"]
            and roll([x for v in by.values() for x in v]) == q["overall"],
            "Invalid roll-up",
        )
    require(
        collections.Counter(assigned) == collections.Counter(cs.keys()),
        "Requirement coverage mismatch",
    )
    require(
        r["featurePassed"] == all(q["overall"] == "passed" for q in r["requirements"]),
        "Feature verdict mismatch",
    )
    require(
        collections.Counter(q["overall"] for q in r["requirements"])
        == collections.Counter({k: v for k, v in r["counts"]["requirements"].items() if v}),
        "Requirement count mismatch",
    )
    for k, counts in r["counts"]["claims"].items():
        actual = collections.Counter(v["status"] for (_, plat), v in pairs.items() if plat == k)
        require(
            actual
            == collections.Counter(
                {x: y for x, y in counts.items() if x != "passedFraction" and y}
            ),
            "Claim counts mismatch",
        )
    require(
        len({x["claim"] for x in r["followUps"]}) == len(r["followUps"])
        and all(x["claim"] in cs for x in r["followUps"]),
        "Invalid follow-ups",
    )
    decisions = {}
    if a.decisions:
        d = load(a.decisions)
        require(
            d["schemaVersion"] == 1 and d["reviewSha256"] == digest(p / "review.json"),
            "Stale decisions",
        )
        for x in d["decisions"]:
            key = x["claimId"], x["platform"]
            require(
                key in pairs and key not in decisions and pairs[key]["status"] != "passed",
                "Invalid decision target",
            )
            disp, owner = x["disposition"], x["owner"]
            require(
                (disp in ("accepted", "deferred") and owner == "none")
                or (disp == "action_required" and owner in ("human", "automation"))
                or (disp == "automation_follow_up" and owner == "automation"),
                "Invalid decision/owner",
            )
            require(
                all(isinstance(x.get(k), str) and x[k].strip() for k in ("note", "source", "date")),
                "Missing decision provenance",
            )
            decisions[key] = x
    return root, p, r, items, cs, pairs, decisions


def handoff(r, cs, pairs, decisions):
    """Classify outstanding work, not evidence status. Inference is explicit."""
    follow = {f["claim"]: f for f in r["followUps"]}
    groups = collections.defaultdict(list)
    for (cid, k), v in pairs.items():
        if v["status"] == "passed":
            continue
        d = decisions.get((cid, k))
        reason = v.get("reason", "")
        capability = follow.get(cid, {}).get("capability", "")
        if d:
            group = {
                "accepted": "accepted",
                "deferred": "deferred",
                "automation_follow_up": "automation",
            }.get(d["disposition"])
            if group is None:
                group = "assigned_human" if d["owner"] == "human" else "automation"
        elif v["status"] == "failed":
            group = "decision"
        elif reason.startswith("declared_limitation:"):
            group = "deferred"
        elif reason.startswith("physical_device:") or capability in (
            "physical_device",
            "audio_capture",
            "manual",
            "manual_check",
        ):
            group = "manual"
        elif capability in ("ui_interaction", "deterministic_wait", "unit_tests") or v[
            "status"
        ] in ("blocked", "inconclusive"):
            group = "automation"
        elif reason.startswith("unsupported_capability:"):
            group = "decision"
        else:
            group = "unassigned"
        groups[group].append(
            {
                "claimId": cid,
                "platform": k,
                "status": v["status"],
                "text": cs[cid]["text"],
                "reason": reason,
                "note": v.get("note", ""),
                "followUp": follow.get(cid),
                "decision": d,
            }
        )
    return dict(groups)


def followup_key(followup):
    return (followup["capability"], followup["objective"])


def handoff_actions(groups, key):
    """One self-contained action per equivalent task; retain every source pair."""
    merged = {}
    for item in groups.get(key, []):
        followup = item["followUp"]
        decision = item["decision"]
        original = None
        if key == "manual":
            # A claim is a platform-applicable acceptance condition. The reviewer's
            # proposed procedure may refer to another claim or to an accepted platform.
            prefix = (
                "Verify on a physical device: "
                if item["reason"].startswith("physical_device:")
                or (followup or {}).get("capability") == "physical_device"
                else "Verify manually: "
            )
            action = prefix + item["text"]
        elif key == "decision":
            prefix = (
                "Fix or accept observed failure: "
                if item["status"] == "failed"
                else "Decide how to handle: "
            )
            action = prefix + item["text"]
        elif key == "assigned_human":
            action = decision["note"]
        elif key == "deferred":
            action = item["text"] + " — " + (decision["note"] if decision else item["reason"])
        elif key == "automation" and followup:
            original = followup_key(followup)
            action = followup["objective"]
        else:
            action = item["text"]
        # Merge equivalent objectives, not merely matching claim IDs. Do not
        # merge across different capabilities or distinct explicit assignments.
        identity = (action, original)
        row = merged.setdefault(identity, {"text": action, "refs": [], "original": original})
        row["refs"].append([item["claimId"], item["platform"]])
    return list(merged.values())


def preview(root, x):
    original = (root / x["path"]).resolve()
    require(
        original.is_relative_to(root) and digest(original) == x["sha256"],
        "Original evidence hash mismatch",
    )
    if not shutil.which("sips"):
        return None
    with tempfile.TemporaryDirectory() as t:
        dest = pathlib.Path(t) / "preview.jpg"
        subprocess.run(
            [
                "sips",
                "-Z",
                "1200",
                "-s",
                "format",
                "jpeg",
                "-s",
                "formatOptions",
                "65",
                str(original),
                "--out",
                str(dest),
            ],
            check=True,
            capture_output=True,
        )
        b = dest.read_bytes()
        if len(b) > 350 * 1024:
            return None
        return b


def attrs(**kw):
    return " ".join(
        "data-" + k.replace("_", "-") + '="' + E(str(v), quote=True) + '"' for k, v in kw.items()
    )


def label(s):
    return s.replace("_", " ").capitalize()


def stat(s, **kw):
    return "<span " + attrs(status=s, **kw) + ">" + E(label(s)) + "</span>"


def brief_check(b, pairs, previews):
    require(isinstance(b["title"], str) and len(b["title"]) <= 120, "Invalid title")
    require(len(b["sections"]) <= 6, "Too many sections")
    for x in [b["outcome"]] + b["sections"]:
        require(
            isinstance(x["text"], str) and 0 < len(x["text"]) <= 1800, "Invalid narrative length"
        )
        require(x["refs"] and all(tuple(k) in pairs for k in x["refs"]), "Invalid narrative refs")
        require(all(k in previews for k in x.get("previews", [])), "Unknown preview")


def packet(r, cs, pairs, decisions):
    return {
        "spec": r["input"]["spec"],
        "scope": r["input"].get("context", {}),
        "featurePassed": r["featurePassed"],
        "counts": r["counts"],
        "claims": [
            {
                "id": cid,
                "text": cs[cid]["text"],
                "platform": k,
                "status": v["status"],
                "note": v.get("note"),
                "reason": v.get("reason"),
                "evidence": v["evidence"],
                "decision": decisions.get((cid, k)),
            }
            for (cid, k), v in pairs.items()
        ],
        "followUps": r["followUps"],
    }


OUTCOMES = ("failed", "blocked", "inconclusive", "partial", "not_verified", "passed")
OUTCOME_COLORS = {
    "failed": "#b4474c",
    "blocked": "#8153a2",
    "inconclusive": "#a46b19",
    "partial": "#3879b2",
    "not_verified": "#87919d",
    "passed": "#30805a",
}


def render_outcomes(counts):
    total = sum(counts.values())
    bar = "".join(
        '<span class="outcome-segment" style="--tone:'
        + OUTCOME_COLORS[k]
        + ";flex-grow:"
        + str(counts[k])
        + '" title="'
        + E(label(k))
        + ": "
        + str(counts[k])
        + '"></span>'
        for k in OUTCOMES
        if counts[k]
    )
    cards = "".join(
        '<a class="outcome-card" href="#outcome-'
        + k
        + '" data-jump-outcome="'
        + k
        + '" style="--tone:'
        + OUTCOME_COLORS[k]
        + '"><span class="outcome-number" '
        + attrs(count_scope="requirements", platform="overall", status=k, count=counts[k])
        + "><strong>"
        + str(counts[k])
        + "</strong><span>"
        + E(label(k))
        + '</span></span><span class="outcome-arrow" aria-hidden="true">↗</span></a>'
        for k in OUTCOMES
    )
    return (
        '<div class="outcome-summary"><p class="outcome-caption"><strong>'
        + str(total)
        + ' requirements</strong> · Select an outcome to view its details.</p><div class="outcome-bar" aria-hidden="true">'
        + bar
        + '</div><div class="outcome-cards">'
        + cards
        + "</div></div>"
    )


def render(a, src, brief, previews):
    root, p, r, items, cs, pairs, decisions = src
    brief_check(brief, pairs, previews)
    sections = []

    def refs(x):
        return (
            "<details><summary>Source references</summary>"
            + ", ".join(
                '<a href="#' + E(c + "-" + k) + '">' + E(c + " / " + k) + "</a>"
                for c, k in x["refs"]
            )
            + "</details>"
        )

    def decision_group(title, keys, empty=""):
        parts = []
        for cid, k in keys:
            x = decisions[(cid, k)]
            parts.append(
                "<li "
                + attrs(claim=cid, platform=k, disposition=x["disposition"], owner=x["owner"])
                + "><b>"
                + E(cs[cid]["text"])
                + " ("
                + E(k)
                + ")</b> — "
                + E(x["note"])
                + " <small>"
                + E(label(x["disposition"]))
                + " · "
                + E(x["date"])
                + "</small></li>"
            )
        return (
            "<section><h2>"
            + title
            + "</h2>"
            + ("<ul>" + "".join(parts) + "</ul>" if parts else "<p>" + empty + "</p>")
            + "</section>"
        )

    groups = handoff(r, cs, pairs, decisions)
    followups = {}
    for followup in r["followUps"]:
        key = followup_key(followup)
        followups.setdefault(key, f"followup-{len(followups) + 1}")
    displayed_followups = set()

    def work_items(key):
        result = []
        for row in handoff_actions(groups, key):
            refs_by_platform = collections.defaultdict(list)
            for cid, platform in row["refs"]:
                refs_by_platform[platform].append(cid)
            platform_links = []
            for platform, ids in refs_by_platform.items():
                if len(ids) == 1:
                    platform_links.append(
                        f'<a href="#{E(ids[0] + "-" + platform)}">{E(platform)}</a>'
                    )
                else:
                    links = ", ".join(
                        f'<a href="#{E(cid + "-" + platform)}">{E(cid)}</a>' for cid in ids
                    )
                    platform_links.append(f"{E(platform)}: {links}")
            links = "; ".join(platform_links)
            original = row["original"]
            anchor = ""
            if original is not None:
                anchor = f' id="{followups[original]}"'
                displayed_followups.add(original)
            result.append(
                f'<li{anchor}><span>{E(row["text"])}</span> ' f"<small>({links})</small></li>"
            )
        return "<ul>" + "".join(result) + "</ul>" if result else ""

    attention = '<section id="human-attention"><h2>Your attention</h2>'
    if not any(groups.get(k) for k in ("assigned_human", "manual", "decision")):
        attention += (
            "<p>No manual checks or outstanding decisions identified from the supplied review.</p>"
        )
    if groups.get("assigned_human"):
        attention += "<h3>Assigned actions</h3>" + work_items("assigned_human")
    if groups.get("decision"):
        attention += (
            "<h3>Decisions needed</h3><p>Unresolved findings or capability decisions; no fix or release decision has been assumed.</p>"
            + work_items("decision")
        )
    if groups.get("manual"):
        attention += (
            "<h3>Manual verification needed</h3><p>These checks require human/device access to "
            "close the remaining coverage. They are proposed checks, not assigned deadlines or "
            "release gates.</p>"
        ) + work_items("manual")
    sections.append(attention + "</section>")
    accepted = [k for k, v in decisions.items() if v["disposition"] == "accepted"]
    if accepted:
        sections.append(decision_group("Known or accepted findings", accepted))
    # Explicit disposition records are still canonical even when the handoff is inferred.
    for title, keys in [
        ("Recorded human assignments", [k for k, v in decisions.items() if v["owner"] == "human"]),
        (
            "Recorded automation decisions",
            [k for k, v in decisions.items() if v["owner"] == "automation"],
        ),
        ("Recorded deferrals", [k for k, v in decisions.items() if v["disposition"] == "deferred"]),
    ]:
        if keys:
            sections.append(
                "<details><summary>"
                + title
                + "</summary>"
                + decision_group(title, keys)
                + "</details>"
            )
    sections.append(
        '<section><h2>Review outcome</h2><p data-feature-passed="'
        + str(r["featurePassed"]).lower()
        + '">'
        + ("Review passed" if r["featurePassed"] else "Review not passed")
        + "</p><p>"
        + E(brief["outcome"]["text"])
        + "</p>"
        + refs(brief["outcome"])
        + render_outcomes(r["counts"]["requirements"])
        + "</section>"
    )
    if a.fallback:
        sections.insert(
            0,
            "<section><strong>Deterministic fallback — narrative not independently approved.</strong></section>",
        )
    for x in brief["sections"]:
        body = "<section><h2>" + E(x["title"]) + "</h2><p>" + E(x["text"]) + "</p>" + refs(x)
        for eid in x.get("previews", []):
            meta, b = previews[eid]
            original = (root / items[eid]["path"]).resolve()
            body += (
                '<figure><img data-preview="'
                + E(eid)
                + '" src="data:image/jpeg;base64,'
                + base64.b64encode(b).decode()
                + '" alt="Evidence preview"><figcaption>Downscaled evidence preview · <a href="'
                + E(original.as_uri(), quote=True)
                + '">Original indexed image</a></figcaption></figure>'
            )
        sections.append(body + "</section>")
    for key, title, explanation in [
        (
            "automation",
            "Automation follow-ups",
            "Proposed automated checks or framework improvements; not a request for manual verification.",
        ),
        (
            "deferred",
            "Deferred or accepted limitations",
            "Coverage remains open, but these limitations are explicitly deferred or accepted for the reviewed scope.",
        ),
        (
            "unassigned",
            "Other verification gaps",
            "No owner or manual capability is established by the supplied review.",
        ),
    ]:
        if groups.get(key):
            sections.append(
                "<section><h2>"
                + title
                + "</h2><p>"
                + explanation
                + "</p><details><summary>"
                + str(len(groups[key]))
                + " platform results</summary>"
                + work_items(key)
                + "</details></section>"
            )
    t = [
        (
            '<section id="technical-details"><h2>Technical details</h2><p '
            'class="outcome-caption">Grouped by overall requirement outcome. Individual platform '
            "verdicts are inside each requirement.</p>"
        )
    ]
    t.append(
        '<div class="filter-panel" id="outcome-filters"><fieldset><legend>Filter by outcome</legend><div class="filter-options">'
        + "".join(
            '<label class="filter-option" style="--tone:'
            + OUTCOME_COLORS[k]
            + '"><input type="checkbox" name="outcome-filter" value="'
            + k
            + '" checked><span>'
            + E(label(k))
            + " ("
            + str(r["counts"]["requirements"][k])
            + ")</span></label>"
            for k in OUTCOMES
        )
        + (
            '</div><div class="filter-actions"><button type="button" id="filter-all">Show '
            'all</button><button type="button" id="filter-none">Clear all</button><span '
            'id="filter-summary" role="status" aria-live="polite"></span></div></fieldset></div>'
        )
    )
    t.append('<p id="no-outcomes" hidden>No requirements match the selected filters.</p>')
    t.append(
        '<details class="platform-counts"><summary>Individual platform result counts</summary>'
    )
    for k, counts in r["counts"]["claims"].items():
        t.append(
            "<p>"
            + E(k)
            + ": "
            + " · ".join(
                "<span "
                + attrs(count_scope="claims", platform=k, status=s, count=v)
                + ">"
                + str(v)
                + " "
                + E(label(s))
                + "</span>"
                for s, v in counts.items()
                if s != "passedFraction"
            )
            + "</p>"
        )
    t.append("</details>")
    for outcome in OUTCOMES:
        group = [q for q in r["requirements"] if q["overall"] == outcome]
        t.append(
            '<div class="outcome-group" id="outcome-'
            + outcome
            + '" data-outcome-group="'
            + outcome
            + '" style="--tone:'
            + OUTCOME_COLORS[outcome]
            + '"><h3 class="group-title">'
            + E(label(outcome))
            + ' <span class="group-count">'
            + str(len(group))
            + "</span></h3>"
        )
        if not group:
            t.append('<p class="group-empty">No requirements with this outcome.</p>')
        for q in group:
            t.append(
                '<details class="requirement"><summary>'
                + E(q["id"])
                + " "
                + stat(q["overall"], requirement=q["id"], platform="overall")
                + "</summary><p>"
                + E(q["excerpt"])
                + "</p>"
            )
            for k, v in q["platforms"].items():
                t.append("<p>" + E(k) + " " + stat(v, requirement=q["id"], platform=k) + "</p>")
            # Surface failing/inconclusive claims first within their parent requirement.
            priority = {k: n for n, k in enumerate(OUTCOMES)}
            ordered = sorted(
                q["claims"],
                key=lambda cid: min(priority[v["status"]] for v in cs[cid]["results"].values()),
            )
            for cid in ordered:
                c = cs[cid]
                t.append("<h4>" + E(c["text"]) + "</h4>")
                for k, v in sorted(c["results"].items(), key=lambda kv: priority[kv[1]["status"]]):
                    t.append(
                        '<div class="claim-result" id="'
                        + E(cid + "-" + k)
                        + '"><b>'
                        + E(k)
                        + "</b> "
                        + stat(v["status"], claim=cid, platform=k)
                        + "<p>"
                        + E(v.get("note", ""))
                        + "</p><p>"
                        + E(v.get("reason", ""))
                        + "</p><small>"
                        + E(", ".join(v["evidence"]))
                        + "</small></div>"
                    )
                for f in r["followUps"]:
                    if f["claim"] == cid:
                        anchor = followups[followup_key(f)]
                        t.append(
                            "<p "
                            + attrs(
                                followup=cid, capability=f["capability"], objective=f["objective"]
                            )
                            + f'><a href="#{anchor}">Original proposed follow-up</a></p>'
                        )
            t.append("</details>")
        t.append("</div>")
    undisplayed = [
        (key, anchor) for key, anchor in followups.items() if key not in displayed_followups
    ]
    if undisplayed:
        t.append("<details><summary>Original proposed follow-ups</summary><ul>")
        for (capability, objective), anchor in undisplayed:
            t.append(f'<li id="{anchor}">{E(objective)} ' f"<small>({E(capability)})</small></li>")
        t.append("</ul></details>")
    t.append(
        "<details><summary>Provenance</summary><pre>"
        + E(
            json.dumps(
                {
                    "input": r["input"],
                    "reviewer": r["reviewer"],
                    "decisions": list(decisions.values()),
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        + "</pre></details></section>"
    )
    assets = pathlib.Path(__file__).resolve().parent / "assets"
    css = (assets / "report.css").read_text()
    script = (assets / "report.js").read_text()
    return (
        (
            '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
            'content="width=device-width,initial-scale=1"><title>'
        )
        + E(brief["title"])
        + "</title><style>"
        + css
        + "</style></head><body><main><header><h1>"
        + E(brief["title"])
        + "</h1></header>"
        + "".join(sections + t)
        + "</main><script>"
        + script
        + "</script></body></html>"
    )


def prepared(a, src):
    root, p, r, items, cs, pairs, decisions = src
    meta = load(a.output / "previews.json")
    result = {}
    require(len(meta) <= 4, "Preview count exceeded")
    for x in meta:
        eid = x["id"]
        require(eid in items and eid not in result, "Unknown/duplicate preview")
        f = (a.output / x["file"]).resolve()
        require(f.is_relative_to(a.output.resolve()), "Preview path outside output")
        b = f.read_bytes()
        require(
            len(b) <= 350 * 1024 and hashlib.sha256(b).hexdigest() == x["previewSha256"],
            "Invalid preview",
        )
        require(
            x["originalSha256"] == items[eid]["sha256"] and x["originalPath"] == items[eid]["path"],
            "Preview provenance mismatch",
        )
        require(preview(root, items[eid]) == b, "Preview transform mismatch")
        result[eid] = (x, b)
    return result


def fallback(src):
    _, _, r, _, _, pairs, _ = src
    return {
        "title": pathlib.Path(r["input"]["spec"]).stem.replace("-", " ").title(),
        "outcome": {
            "text": "See the original review verdict and technical details.",
            "refs": [list(next(iter(pairs)))],
        },
        "sections": [],
    }
