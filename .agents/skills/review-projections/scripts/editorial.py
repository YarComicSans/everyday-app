"""Bounded editorial pass: prose only, before HTML; independent fidelity check."""
from __future__ import annotations

import hashlib
import json
import uuid
import agent
import rp_common as rc

STR = {"type": "string"}
SCHEMA = {"type": "object", "required": ["summary", "reasons", "rejected", "notes"], "properties": {
    "summary": STR,
    "notes": {"type": "array", "items": {"type": "object", "required": ["id", "text"], "properties": {"id": STR, "text": STR}}},
    "reasons": {"type": "array", "items": {"type": "object", "required": ["id", "question", "reason"],
        "properties": {"id": STR, "question": STR, "reason": STR}}},
    "rejected": {"type": "array", "items": {"type": "object", "required": ["candidate", "reason"],
        "properties": {"candidate": STR, "reason": STR}}}}}
AUDIT = {"type": "object", "required": ["accepted", "issues"], "properties": {
    "accepted": {"type": "boolean"}, "issues": {"type": "array", "items": STR}}}

def notes_for(run, selection):
    notes = []
    for p in selection["projections"]:
        path = run.projection_dir(p["id"]) / "status.json"
        if not path.exists():
            continue
        for stage, record in rc.read(path).get("stages", {}).items():
            values = record.get("notes") or []
            if isinstance(values, str):
                values = [values]
            for i, value in enumerate(values):
                if isinstance(value, str) and value.strip():
                    notes.append({"id": f"{p['id']}/{stage}/{i}", "text": value.strip()})
    return notes

def packet(run, selection):
    projections = []
    for p in selection["projections"]:
        path = run.projection_dir(p["id"]) / "view.json"
        view = rc.read(path) if path.exists() else {}
        projections.append({"selection": p, "items": [
            {k: item[k] for k in ("label", "kind", "status", "basis", "sources") if k in item}
            for item in view.get("entities", []) + view.get("relationships", [])]})
    return {"summary": selection["changeSummary"], "projections": projections,
            "rejected": selection.get("rejected", []), "notes": notes_for(run, selection),
            "change": rc.read(run.path("change", "packet.json"))}

def validate(draft, selection, notes=()):
    rc.require(isinstance(draft.get("summary"), str) and draft["summary"].strip(), "missing edited summary")
    for key, identity, expected, fields in (
        ("reasons", "id", [p["id"] for p in selection["projections"]], ("question", "reason")),
        ("rejected", "candidate", [p["candidate"] for p in selection.get("rejected", [])], ("reason",)),
        ("notes", "id", [p["id"] for p in notes], ("text",)),
    ):
        rows = draft.get(key, [])
        rc.require(isinstance(rows, list) and all(isinstance(r, dict) for r in rows), "invalid editorial rows")
        rc.require([r.get(identity) for r in rows] == expected, "editor changed selection/order")
        for row in rows:
            rc.require(all(isinstance(row.get(f), str) and row[f].strip() for f in fields), "empty editorial prose")
    for row in draft["reasons"]:
        rc.require(len(row["question"].split()) <= 45 and row["question"].count("?") <= 1,
                   "review question must be one concise question")
        rc.require(len(row["reason"].split()) <= 65, "review rationale exceeds 65 words")
    return draft

def prepare(run, *, command=None, budget=None, timeout=900, refresh=False):
    path = run.path("selection", "selection.json")
    if not path.exists():
        return
    selection = rc.read(path)
    source = packet(run, selection)
    fingerprint = hashlib.sha256(rc.compact(source).encode()).hexdigest()
    target = run.path("editorial", "approved.json")
    if target.exists() and not refresh:
        cached = rc.read(target)
        if cached.get("fingerprint") == fingerprint:
            try:
                validate(cached["draft"], selection, source["notes"])
            except rc.Invalid:
                pass
            else:
                run.step("editorial", "ok", reused=True)
                return
    folder = run.path("editorial", "worker-" + uuid.uuid4().hex[:12])
    # Prior rejected edits may inform a retry; never treat them as factual evidence.
    feedback = []
    for previous in sorted(run.path("editorial").glob("*-audit/result.json")):
        result = rc.read(previous)
        if not result.get("accepted"):
            feedback.extend(result.get("issues", []))
    editorial_prompt = """Edit the review briefing before HTML generation. Read all supplied source
material and the draft. Preserve exact technical terms, conditions, limitations, and source distinctions.
Use the human-context-builder editorial approach: minimal effective edits, concrete verbs, natural
sentences, no filler, repeated conclusions, generic introductions, empty contrasts, AI self-narration,
inflated adjectives or redundant captions. Do not rewrite code labels, statuses, evidence or selection.
For EACH selected projection, rewrite its original purpose and representation rationale as one open-ended review question
and a reason of at most 65 words. Ask "Where ...?", "How ...?" or "Under which conditions ...?"
rather than a leading yes/no question. Use the original purpose as the authority for the reason:
what relationships or branches it shows and why those matter to the reviewer. Do not introduce new
claims about implementation ownership, exclusive call sites, individual props, test coverage, or
correctness. Do not enumerate every edge. Avoid words "only", "every", "always" unless quoted in
the original purpose. A review risk is a question for the reviewer to investigate, not a new fact.
Use the recorded selection question as input, but rewrite leading yes/no questions into natural open questions. Explain why the actual view helps; avoid redundant technical labels, vague judgment such as "easy to get wrong", and repeating the question. Prefer a short, faithful restatement over more detail.
Do not claim a defect exists unless the evidence establishes it. Avoid repeating the title.
A purpose is a review lens, not a verdict. Phrase what the reviewer can inspect; do not claim
that all components or tests were inspected or that any view proves absence of a defect.
Preserve rejected candidates and specific reasons. Preserve every note and its uncertainty, but
replace first-person narration with precise statements about which source was not examined.
Retain order and IDs. Keep all unique material claims in the summary. Distinguish implementation
from spec. Do not invent explanations. Do not expand the scope.
"""
    audit_prompt = """Independently compare the edited review prose to the original selection, source excerpts,
and change packet. Read revision copies if needed. Reject changed conditions, unsupported rationale,
misleading certainty, missing unique material claims, generic reasons, factual drift or hidden
extraction limitations. Return accepted only when faithful and concrete. Review the purpose as a
question to investigate, not as proof that the implementation is correct.
"""
    last_error = "not attempted"
    for attempt in range(2):
        worker = folder.with_name(folder.name + f"-{attempt+1}")
        try:
            draft, _ = agent.run(worker, editorial_prompt +
                ("Prior rejected draft issues to avoid (not source evidence): " + json.dumps(feedback) + "\n" if feedback else "") +
                "SOURCE AND DRAFT:\n" + json.dumps(source, ensure_ascii=False), SCHEMA,
                cwd=run.path("snapshots"), add_dirs=[run.snapshot("base"), run.snapshot("head")],
                command=command, max_budget_usd=budget, timeout=timeout)
            validate(draft, selection, source["notes"])
            audit, _ = agent.run(worker.with_name(worker.name + "-audit"), audit_prompt +
                "ORIGINAL:\n" + json.dumps(source, ensure_ascii=False) + "\nEDITED:\n" + json.dumps(draft, ensure_ascii=False),
                AUDIT, cwd=run.path("snapshots"), add_dirs=[run.snapshot("base"), run.snapshot("head")],
                command=command, max_budget_usd=budget, timeout=timeout)
            if audit.get("accepted") is not True or audit.get("issues"):
                feedback = audit.get("issues") or ["Audit did not accept the draft."]
                last_error = "editorial audit rejected: " + str(feedback)
                continue
            rc.save(target, {"fingerprint": fingerprint, "draft": draft})
            run.step("editorial", "ok", attempts=attempt+1)
            return
        except Exception as exc:
            last_error = str(exc)
            feedback = [last_error]
            continue
    if target.exists():
        target.unlink()
    run.step("editorial", "degraded", error=last_error[:1000])

def apply(run, selection):
    if not selection:
        return selection
    path = run.path("editorial", "approved.json")
    if not path.exists():
        return selection
    from copy import deepcopy
    result = deepcopy(selection)
    stored = rc.read(path)
    fingerprint = hashlib.sha256(rc.compact(packet(run, selection)).encode()).hexdigest()
    if stored.get("fingerprint") != fingerprint:
        return selection
    draft = validate(stored["draft"], selection, notes_for(run, selection))
    result["changeSummary"] = draft["summary"]
    for p, reason in zip(result["projections"], draft["reasons"]):
        p["reviewQuestion"] = reason["question"]
        p["reviewReason"] = reason["reason"]
    result["rejected"] = draft["rejected"]
    result["editedNotes"] = {row["id"]: row["text"] for row in draft["notes"]}
    return result
