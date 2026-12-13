"""Bounded, source-derived packet for an independent semantic reviewer."""

from report_common import *

MAX_PACKET_BYTES = 24 * 1024


def semantic_packet(src, brief, report_hash):
    _, _, r, items, cs, pairs, decisions = src
    refs = {tuple(x) for section in [brief["outcome"]] + brief["sections"] for x in section["refs"]}
    groups = handoff(r, cs, pairs, decisions)
    # Full notes only for narrative references; compact routing facts for remaining gaps.
    observations = []
    for cid, k in sorted(refs):
        v = pairs[cid, k]
        observations.append(
            {
                "claimId": cid,
                "platform": k,
                "text": cs[cid]["text"],
                "status": v["status"],
                "note": v.get("note", ""),
                "reason": v.get("reason", ""),
                "evidence": [
                    {
                        "id": eid,
                        "kind": items[eid]["kind"] if "kind" in items[eid] else "unspecified",
                    }
                    for eid in v["evidence"]
                ],
            }
        )
    routing = {}
    for group, rows in groups.items():
        routing[group] = [
            {
                "claimId": x["claimId"],
                "platform": x["platform"],
                "status": x["status"],
                **(
                    {"text": x["text"], "reason": x["reason"], "followUp": x["followUp"]}
                    if group in ("manual", "decision", "assigned_human")
                    else {
                        "capability": (x["followUp"] or {}).get("capability"),
                        "reasonCategory": (
                            x["reason"].split(":", 1)[0]
                            if x["reason"].startswith(
                                (
                                    "declared_limitation:",
                                    "physical_device:",
                                    "out_of_scope:",
                                    "unsupported_capability:",
                                )
                            )
                            else None
                        ),
                    }
                ),
            }
            for x in rows
        ]
    packet = {
        "reportSha256": report_hash,
        "scope": r["input"].get("context", {}),
        "featurePassed": r["featurePassed"],
        "brief": brief,
        "observations": observations,
        "handoff": routing,
        "humanActions": {
            k: handoff_actions(groups, k)
            for k in ("manual", "decision", "assigned_human")
            if groups.get(k)
        },
        "decisions": list(decisions.values()),
        "reviewerTask": (
            "Check narrative entailment, material limitations, and handoff routing. Manual checks "
            "are proposed unless explicitly assigned; accepted/deferred decisions override "
            "routing. Do not re-adjudicate Stage 4 or mechanically validated HTML. Source-verdict "
            "concerns belong in advisories, not blocking issues, when the report accurately "
            "conveys the verdict and material limitations. An assertion-screenshot reference is "
            "screenshot evidence; if pixels were not supplied, record that inspection limitation, "
            "not a missing-reference defect. Fail only for material misrepresentation, omission, "
            "or incorrect handoff in the report. State visual/source limitations."
        ),
    }
    encoded = json.dumps(packet, ensure_ascii=False, separators=(",", ":")).encode()
    require(
        len(encoded) <= MAX_PACKET_BYTES,
        "Semantic packet exceeds 24 KiB; simplify brief or use fallback",
    )
    return encoded


if __name__ == "__main__":
    import sys

    a = args()
    src = sources(a)
    cmd = [
        sys.executable,
        "-B",
        str(pathlib.Path(__file__).with_name("validate_report.py")),
        "--root",
        str(a.root),
        "--review-id",
        a.review_id,
        "--output",
        str(a.output),
    ]
    if a.decisions:
        cmd += ["--decisions", str(a.decisions)]
    subprocess.run(cmd, check=True)
    m = load(a.output / "report.json")
    require(not m["fallback"], "Fallback has no AI narrative to review")
    b = load(a.output / "brief.json")
    data = semantic_packet(src, b, digest(a.output / "report.html"))
    (a.output / "semantic-packet.json").write_bytes(data)
    print("Semantic packet:", len(data), "bytes")
