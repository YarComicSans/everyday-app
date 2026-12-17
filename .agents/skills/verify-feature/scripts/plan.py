"""Validate and cache agent-authored verification plans; never operate devices."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[4]
SKILL = Path(__file__).resolve().parents[1]
SUPPORTED = {"interactive_ui", "structured_text", "visual_assertion",
             "deterministic_wait", "temporal_measurement"}
CAPABILITIES = SUPPORTED | {"deterministic_wait", "temporal_measurement",
                            "audio_measurement", "physical_device",
                            "independent_flow_reset", "other"}
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def contract_hash():
    return digest(b"\0".join((SKILL / name).read_bytes() for name in
                   ("SKILL.md", "REFERENCE.md", "plan.schema.json", "scripts/plan.py")))


def spec_path(root, value):
    if not isinstance(value, str) or Path(value).is_absolute():
        raise ValueError("spec must be a project-relative path")
    path = (root / value).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError("spec is missing or outside project")
    return path


def fields(value, required, optional=()):
    if not isinstance(value, dict) or not set(required) <= value.keys() or not value.keys() <= set(required) | set(optional):
        raise ValueError("missing or unexpected object fields")


def string(value, maximum):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError("invalid string")


def array(value, minimum, maximum):
    if not isinstance(value, list) or not minimum <= len(value) <= maximum:
        raise ValueError("invalid array length")


def identifier(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise ValueError("invalid identifier")


def validate(plan, root=ROOT, execution=False, platform=None, context=None, context_flag="--context"):
    fields(plan, ("schemaVersion", "id", "spec", "purpose", "selectionReason",
                  "objectives", "limitations", "requiredCapabilities"), ("provenance",))
    if type(plan["schemaVersion"]) is not int or plan["schemaVersion"] != 2:
        raise ValueError("unsupported plan schema")
    identifier(plan["id"])
    for name, limit in (("spec", 500), ("purpose", 1000), ("selectionReason", 1000)):
        string(plan[name], limit)
    path = spec_path(root, plan["spec"])
    array(plan["objectives"], 1, 12)
    ids = {"open-app"}
    capabilities = plan["requiredCapabilities"]
    array(capabilities, 1, 12)
    if (any(not isinstance(x, str) or x not in CAPABILITIES for x in capabilities)
            or len(set(capabilities)) != len(capabilities) or "interactive_ui" not in capabilities):
        raise ValueError("invalid required capabilities")
    for obj in plan["objectives"]:
        fields(obj, ("id", "instruction", "expectedBehavior", "sourceRef"), ("expectText", "allowVisual", "requireVisual"))
        identifier(obj["id"])
        if obj["id"] in ids:
            raise ValueError("duplicate or reserved objective")
        ids.add(obj["id"])
        for name, limit in (("instruction", 1000), ("expectedBehavior", 1000), ("sourceRef", 500)):
            string(obj[name], limit)
        values = obj.get("expectText", [])
        array(values, 0, 8)
        for value in values:
            string(value, 250)
        if values and "structured_text" not in capabilities:
            raise ValueError("structured assertion capability missing")
        if type(obj.get("allowVisual", False)) is not bool:
            raise ValueError("allowVisual must be boolean")
        if obj.get("allowVisual") and "visual_assertion" not in capabilities:
            raise ValueError("visual assertion capability missing")
        if type(obj.get("requireVisual", False)) is not bool:
            raise ValueError("requireVisual must be boolean")
        if obj.get("requireVisual") and not obj.get("allowVisual"):
            raise ValueError("requireVisual requires allowVisual")
    array(plan["limitations"], 0, 20)
    for item in plan["limitations"]:
        fields(item, ("behavior", "reason", "essential"))
        string(item["behavior"], 1000)
        string(item["reason"], 1000)
        if type(item["essential"]) is not bool:
            raise ValueError("essential must be boolean")
    provenance = plan.get("provenance")
    if provenance is not None:
        fields(provenance, ("specSha256", "contextSha256", "contractSha256", "platform"))
        for key in ("specSha256", "contextSha256", "contractSha256"):
            if not isinstance(provenance[key], str) or not re.fullmatch("[0-9a-f]{64}", provenance[key]):
                raise ValueError("invalid provenance digest")
        if provenance["platform"] not in ("android", "ios", "all"):
            raise ValueError("invalid provenance platform")
        if provenance["specSha256"] != digest(path.read_bytes()):
            raise ValueError("specification changed; regenerate plan")
        if provenance["contractSha256"] != contract_hash():
            raise ValueError("planning contract changed; regenerate plan")
        if platform and provenance["platform"] != platform:
            raise ValueError("plan target platform differs; regenerate plan")
        if context is not None and provenance["contextSha256"] != digest(context):
            raise ValueError("planning context changed; regenerate plan")
    if execution:
        if provenance is None:
            raise ValueError("save plan with provenance before execution")
        if context is None and provenance["contextSha256"] != digest(b"{}"):
            raise ValueError(f"execution requires the original planning context; pass {context_flag} PATH")
        blockers = execution_blockers(plan)
        if blockers:
            raise ValueError("execution blocked: " + "; ".join(blockers))
    return plan


def execution_blockers(plan):
    return (["unsupported capability: " + x for x in plan["requiredCapabilities"] if x not in SUPPORTED]
            + [x["behavior"] + ": " + x["reason"] for x in plan["limitations"] if x["essential"]])


def context_bytes(path):
    if path is None:
        return b"{}"
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("context must be a JSON object")
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def identity(root, spec, platform, context):
    path = spec_path(root, spec)
    relative = path.relative_to(root.resolve()).as_posix()
    provenance = {"specSha256": digest(path.read_bytes()), "contextSha256": digest(context),
                  "contractSha256": contract_hash(), "platform": platform}
    key = digest(json.dumps({"spec": relative, **provenance}, sort_keys=True).encode())
    return root / ".development/verification/plans" / (key + ".json"), relative, provenance


def save(root, spec, platform, context, candidate, replace=False):
    target, relative, provenance = identity(root, spec, platform, context)
    if not isinstance(candidate, dict):
        raise ValueError("candidate must be an object")
    if "provenance" in candidate:
        raise ValueError("candidate provenance is assigned by the validator")
    if candidate.get("spec") != relative:
        raise ValueError("candidate spec differs from requested spec")
    plan = dict(candidate, provenance=provenance)
    validate(plan, root, platform=platform, context=context)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=target.parent, delete=False, encoding="utf-8") as f:
        temporary = Path(f.name)
        json.dump(plan, f, indent=2, ensure_ascii=False)
        f.write("\n")
    try:
        if replace:
            temporary.replace(target)
        else:
            target.hardlink_to(temporary)
    except FileExistsError:
        raise ValueError("cached plan exists; use --replace only if regeneration is intentional")
    finally:
        temporary.unlink(missing_ok=True)
    return target, plan


def lookup(root, spec, platform, context):
    target, relative, provenance = identity(root, spec, platform, context)
    if not target.is_file():
        return None
    if target.is_symlink():
        raise ValueError("cached plan must be a regular file")
    plan = json.loads(target.read_text())
    validate(plan, root, platform=platform, context=context)
    if plan["spec"] != relative or plan["provenance"] != provenance:
        raise ValueError("cached plan provenance mismatch")
    return target, plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("lookup", "save"):
        command = sub.add_parser(action)
        command.add_argument("--spec", required=True)
        command.add_argument("--platform", choices=("android", "ios", "all"), default="all")
        command.add_argument("--context", type=Path)
        if action == "save":
            command.add_argument("--candidate", type=Path, required=True)
            command.add_argument("--replace", action="store_true")
    command = sub.add_parser("validate")
    command.add_argument("--plan", type=Path, required=True)
    command.add_argument("--execution", action="store_true")
    command.add_argument("--context", type=Path)
    command.add_argument("--platform", choices=("android", "ios", "all"))
    args = parser.parse_args()
    try:
        if args.action == "validate":
            plan = validate(json.loads(args.plan.read_text(encoding="utf-8")),
                            execution=args.execution, platform=args.platform,
                            context=context_bytes(args.context) if args.context is not None else None,
                            context_flag="--context")
            path = args.plan
        elif args.action == "save":
            path, plan = save(ROOT, args.spec, args.platform, context_bytes(args.context),
                              json.loads(args.candidate.read_text()), args.replace)
        else:
            hit = lookup(ROOT, args.spec, args.platform, context_bytes(args.context))
            if hit is None:
                print(json.dumps({"status": "miss"}))
                return 3
            path, plan = hit
        print(json.dumps({"status": "valid", "path": str(path), "purpose": plan["purpose"],
                          "executionBlockers": execution_blockers(plan)}, ensure_ascii=False))
        return 0
    except (ValueError, OSError, TypeError, KeyError, AttributeError) as exc:
        print(json.dumps({"status": "invalid", "reason": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
