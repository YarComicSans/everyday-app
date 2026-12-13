#!/usr/bin/env python3
"""Deterministic stand-in for the Claude CLI in offline tests.

Accepts the same flags agent.py passes, reads the prompt on stdin, and answers from the
fixture named by $RP_FAKE_FIXTURE: {"selection": {...} | "fail", "extractions": {id: {...} | "fail"}}.
Every invocation is appended to $RP_FAKE_LOG (argv, env flags, prompt) so tests can check
that each session is fresh and isolated.
"""

import json
import os
import re
import sys

argv = sys.argv[1:]
prompt = sys.stdin.read()
fixture = json.load(open(os.environ["RP_FAKE_FIXTURE"]))
session = argv[argv.index("--session-id") + 1]
schema = json.loads(argv[argv.index("--json-schema") + 1])
with open(os.environ["RP_FAKE_LOG"], "a") as log:
    log.write(json.dumps({"argv": argv, "autoMemoryDisabled": os.environ.get("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
                          "prompt": prompt, "cwd": os.getcwd()}) + "\n")
if "summary" in schema.get("properties", {}):
    packet = json.loads(prompt.split("SOURCE AND DRAFT:\n", 1)[1])
    answer = {"summary": packet["summary"], "reasons": [
        {"id": p["selection"]["id"], "question": "What changed in this model?",
         "reason": p["selection"]["purpose"]} for p in packet["projections"]],
        "rejected": packet["rejected"], "notes": packet["notes"]}
elif "accepted" in schema.get("properties", {}):
    answer = {"accepted": True, "issues": []}
elif "changeSummary" in schema.get("properties", {}):
    answer = fixture["selection"]
else:
    pid = re.search(r"\(id ([a-z0-9-]+)\)", prompt).group(1)
    answer = fixture["extractions"][pid]
if answer == "fail":
    print(json.dumps({"type": "result", "is_error": True, "session_id": session, "result": "simulated model failure"}))
    sys.exit(1)
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "session_id": session,
                  "structured_output": answer, "total_cost_usd": 0, "num_turns": 1,
                  "usage": {"input_tokens": len(prompt) // 4, "output_tokens": 10}}))
