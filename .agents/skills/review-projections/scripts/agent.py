"""Fresh, independent model sessions for selection and semantic extraction.

Each call starts a new headless Claude Code CLI process with a new session ID,
no session persistence, auto memory disabled, no MCP servers, no slash commands
or skills, and read-only file tools. Nothing from the calling conversation is
passed: only the prompt written to the worker folder. The structured result is
enforced by a JSON Schema (`--json-schema`) and re-validated by the caller.

`REVIEW_PROJECTIONS_AGENT` (or the `command` argument) may name a different
executable that accepts the same flags; tests use a deterministic stub.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import uuid
from pathlib import Path

import rp_common as rc

SYSTEM = ("You are an independent code-structure analyst. You read files with the read-only tools you "
          "have and answer with exactly one JSON object matching the given schema. Never guess file "
          "contents you did not read. Never modify files.")
READ_TOOLS = "Read,Grep,Glob"


class AgentError(Exception):
    pass


def run(folder, prompt, schema, *, cwd, add_dirs=(), tools=READ_TOOLS, timeout=900, max_budget_usd=None,
        command=None, model=None, effort="low"):
    """Run one fresh session; return (structured_output, usage record). Raises AgentError."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "prompt.txt").write_text(prompt, encoding="utf-8")
    rc.save(folder / "schema.json", schema)
    session_id = str(uuid.uuid4())
    exe = command or os.environ.get("REVIEW_PROJECTIONS_AGENT") or "claude"
    argv = [exe, "--print", "--output-format", "json", "--session-id", session_id,
            "--no-session-persistence", "--permission-mode", "dontAsk", "--disable-slash-commands",
            "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
            "--system-prompt", SYSTEM, "--json-schema", rc.compact(schema),
            "--tools", tools, "--disallowedTools", "Agent,Task,WebSearch,WebFetch,Bash,Edit,Write,NotebookEdit"]
    if tools:
        argv += ["--allowedTools", *tools.split(",")]
    for d in add_dirs:
        argv += ["--add-dir", str(d)]
    if effort:
        argv += ["--effort", effort]
    if model:
        argv += ["--model", model]
    if max_budget_usd is not None:
        argv += ["--max-budget-usd", str(max_budget_usd)]
    rc.save(folder / "invocation.json", {"argv": [a if a != rc.compact(schema) else "<schema.json>" for a in argv],
                                         "cwd": str(cwd), "sessionId": session_id, "startedAt": rc.now(),
                                         "context": "fresh session; no persistence; auto memory disabled"})
    env = dict(os.environ, CLAUDE_CODE_DISABLE_AUTO_MEMORY="1")
    started = time.monotonic()
    with (folder / "response.json").open("w") as out, (folder / "stderr.log").open("w") as err:
        try:
            proc = subprocess.run(argv, cwd=cwd, input=prompt, stdout=out, stderr=err, text=True,
                                  timeout=timeout, env=env)
        except subprocess.TimeoutExpired as exc:
            rc.save(folder / "usage.json", {"sessionId": session_id, "elapsedSeconds": round(time.monotonic() - started, 1),
                                            "exit": None, "costUsd": None, "usage": {}, "status": "timed-out"})
            raise AgentError(f"agent timed out after {timeout}s") from exc
        except OSError as exc:
            raise AgentError(f"agent could not start: {exc}") from exc
    elapsed = round(time.monotonic() - started, 1)
    try:
        response = json.loads((folder / "response.json").read_text() or "{}")
    except ValueError:
        response = {}
    usage = {"sessionId": session_id, "elapsedSeconds": elapsed, "exit": proc.returncode,
             "costUsd": response.get("total_cost_usd"), "turns": response.get("num_turns"),
             "usage": {k: v for k, v in (response.get("usage") or {}).items() if isinstance(v, int)}}
    rc.save(folder / "usage.json", usage)
    if proc.returncode != 0 or response.get("is_error"):
        tail = (folder / "stderr.log").read_text()[-400:]
        raise AgentError(f"agent exited {proc.returncode}: {response.get('result') or tail}".strip()[:600])
    if response.get("session_id") not in (None, session_id):
        raise AgentError("agent returned a different session identity; refusing a non-fresh context")
    result = response.get("structured_output")
    if result is None:
        try:
            result = json.loads(response.get("result") or "")
        except ValueError as exc:
            raise AgentError("agent returned no structured JSON result") from exc
    if not isinstance(result, dict):
        raise AgentError("agent result is not a JSON object")
    rc.save(folder / "result.json", result)
    return result, usage
