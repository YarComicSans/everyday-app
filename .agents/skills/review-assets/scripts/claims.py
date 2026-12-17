"""Validate evidence-backed prose and the two independent review attestations."""
import math

from core import digest, fields, identifier, require, string


def validate_claims(value, facts, facts_sha, spec_text):
    fields(value, ("version", "evidence_sha256", "reviewer", "editor", "fidelity", "inspected", "claims"))
    require(type(value["version"]) is int and value["version"] == 1 and value["evidence_sha256"] == facts_sha,
            "Claims must reference the exact prepared evidence digest")
    reviewer = identifier(value["reviewer"])
    editor = identifier(value["editor"])
    fields(value["fidelity"], ("reviewer", "decision", "reason"))
    fidelity = identifier(value["fidelity"]["reviewer"])
    require(fidelity not in {reviewer, editor} and value["fidelity"]["decision"] == "approved",
            "An independent fidelity reviewer must approve the edited claims")
    string(value["fidelity"]["reason"], "fidelity rationale")
    media = {item["id"]: item for item in facts["media"]}
    frames = {frame["id"]: (item["id"], frame) for item in media.values() for frame in item["frames"]}
    inspected = value["inspected"]
    require(isinstance(inspected, list) and 0 < len(inspected) <= 160, "Record the media or frames actually inspected")
    viewed = set()
    for reference in inspected:
        require(isinstance(reference, str) and (reference in media or reference in frames)
                and reference not in viewed, f"Unknown or duplicate inspected media {reference!r}")
        viewed.add(reference)

    claims = value["claims"]
    require(isinstance(claims, list) and 0 < len(claims) <= 100, "Expected one to 100 evidence-backed claims")
    ids = set()
    observations = set()
    spec_lines = spec_text.split("\n") if spec_text is not None else []
    for claim in claims:
        fields(claim, ("id", "kind", "text", "evidence"), ("spec", "observations"))
        name = identifier(claim["id"])
        require(name not in ids, f"Duplicate claim ID {name}")
        ids.add(name)
        kind = claim["kind"]
        require(kind in ("observation", "interpretation"), f"Invalid claim kind for {name}")
        string(claim["text"], "claim text", 1600)
        refs = claim["evidence"]
        require(isinstance(refs, list) and 0 < len(refs) <= 12, f"Missing evidence for {name}")
        for ref in refs:
            fields(ref, ("asset_id",), ("frame_id", "seconds", "box"))
            asset_id = identifier(ref["asset_id"])
            require(asset_id in media, f"Unknown asset {asset_id}")
            asset = media[asset_id]
            metadata = asset["metadata"]
            frame_id = ref.get("frame_id")
            if "frame_id" in ref:
                require(isinstance(frame_id, str) and frame_id in frames and frame_id in viewed
                        and frames[frame_id][0] == asset_id, f"Invalid or uninspected frame {frame_id!r}")
                metadata = frames[frame_id][1]
            else:
                require(asset_id in viewed, f"Uninspected asset {asset_id}")
            if "seconds" in ref:
                seconds = ref["seconds"]
                duration = asset["metadata"].get("duration_seconds")
                require(type(seconds) in (float, int) and duration and 0 <= seconds < duration
                        and asset["kind"] == "video", "Timestamp must be within a video with known duration")
                if frame_id:
                    require(seconds == metadata["seconds"], "Timestamp must match the sampled frame")
            if "box" in ref:
                box = ref["box"]
                require((asset["kind"] == "image" or frame_id) and isinstance(box, list)
                        and len(box) == 4 and all(type(n) is int for n in box), "Expected a pixel box on an image or frame")
                x, y, width, height = box
                require(x >= 0 and y >= 0 and width > 0 and height > 0
                        and x+width <= metadata.get("width", 0) and y+height <= metadata.get("height", 0),
                        "Evidence box exceeds image bounds")
        if kind == "observation":
            observations.add(name)
            require("observations" not in claim, "Observation cannot cite another observation")
        else:
            links = claim.get("observations")
            require(isinstance(links, list) and links and all(identifier(link) for link in links),
                    "Interpretation must reference observations")
        if "spec" in claim:
            citation = claim["spec"]
            fields(citation, ("sha256", "start", "end", "quote"))
            start, end = citation["start"], citation["end"]
            require(facts["spec"] and citation["sha256"] == facts["spec"]["sha256"] == digest(spec_text.encode())
                    and type(start) is int and type(end) is int and 1 <= start <= end <= len(spec_lines)
                    and end-start <= 15 and citation["quote"] == "\n".join(spec_lines[start-1:end])
                    and bool(citation["quote"].strip()), f"Spec citation does not match prepared lines for {name}")
    for claim in claims:
        require(set(claim.get("observations", ())) <= observations, "Unknown observation reference")
    return value
