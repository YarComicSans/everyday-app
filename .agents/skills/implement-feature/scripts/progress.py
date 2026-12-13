#!/usr/bin/env python3
"""Read-only terminal reporter for Claude Code stream-json logs."""
import argparse
import collections
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ESC = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
def clean(value, limit=160):
    return ESC.sub("", " ".join(str(value or "").split()))[:limit]

def git(root, *args):
    if not root:
        return ""
    try:
        return subprocess.run(["git", "-C", root, *args], capture_output=True,
                              text=True, timeout=2, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""

class Reporter:
    def __init__(self):
        self.root = ""
        self.model = ""
        self.session = ""
        self.events = collections.deque(maxlen=9)
        self.tools = {}
        self.active = {}
        self.files = set()
        self.checks = {}
        self.denied = 0
        self.compactions = 0
        self.total = 0
        self.usage = {}
        self.result = None
        self.cost = None
        self.start = None
        self.last = None
        self.activity = "Waiting for execution events"
        self.final_text = ""

    def add(self, kind, message):
        self.events.append((kind, clean(message, 500)))

    def feed(self, event):
        self.total += 1
        stamp = event.get("timestamp")
        if stamp:
            try:
                t = datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                self.start = self.start or t
                self.last = t
            except ValueError:
                pass
        kind, sub = event.get("type"), event.get("subtype")
        if kind == "system":
            if sub == "init":
                self.root = event.get("cwd", "")
                self.session = event.get("session_id", "")
                self.model = event.get("model", "")
                self.add("START", "Session initialized")
            elif sub == "task_started":
                desc = event.get("description", "Task")
                self.active[event.get("task_id")] = desc
                self.add("TASK", desc)
            elif sub == "task_notification":
                self.active.pop(event.get("task_id"), None)
                self.add("TASK", str(event.get("status", "")) + ": " + event.get("summary", ""))
            elif sub == "permission_denied":
                self.denied += 1
                self.add("WARN", event.get("message", "Permission denied"))
            elif sub in ("compact_boundary", "context_compacted"):
                self.compactions += 1
                self.add("CTX", "Context compacted")
            return
        if kind == "assistant":
            msg = event.get("message", {})
            for item in msg.get("content", []):
                typ = item.get("type")
                if typ == "text" and item.get("text"):
                    self.activity = clean(item["text"], 180)
                    self.add("AGENT", self.activity)
                elif typ == "tool_use":
                    name, arg = item.get("name", ""), item.get("input", {})
                    desc = arg.get("description") or arg.get("file_path") or name
                    self.tools[item.get("id")] = (name, arg)
                    if name in ("Write", "Edit", "MultiEdit") and arg.get("file_path"):
                        self.files.add(arg["file_path"])
                    if name not in ("Read", "Glob", "Grep"):
                        self.activity = clean(desc)
                        self.add("TOOL", name + ": " + str(desc))
            return
        if kind == "user":
            for item in event.get("message", {}).get("content", []):
                if item.get("type") != "tool_result":
                    continue
                name, arg = self.tools.get(item.get("tool_use_id"), ("", {}))
                command = arg.get("command", "")
                output = item.get("content", "")
                if not isinstance(output, str):
                    output = " ".join(str(c.get("text", "")) for c in output if isinstance(c, dict))
                if item.get("is_error"):
                    self.add("WARN", (arg.get("description") or name or "Tool") + ": " + clean(output, 100))
                    continue
                test = re.search(r"(?m)^Tests:\s*(.+)$", output)
                if test:
                    self.checks["Tests"] = clean(test.group(1))
                    self.add("CHECK", "Tests: " + self.checks["Tests"])
                # A piped command can hide the exit code; report only actual observable evidence.
                if re.search(r"\b(?:npm run lint|expo lint|eslint)\b", command):
                    if re.search(r"\b[1-9]\d* errors?\b", output):
                        self.checks["Lint"] = "Errors reported"
                    elif "Done in" in output and not re.search(r"\berror\b", output, re.I):
                        self.checks["Lint"] = "No errors reported"
                    else:
                        self.checks["Lint"] = "Executed; inspect output"
                if re.search(r"\btsc\s+--noEmit\b", command):
                    if re.search(r"error TS\d+", output):
                        self.checks["Types"] = "Errors reported"
                    elif command.strip() == "npx tsc --noEmit" and output.strip() in ("", "(Bash completed with no output)"):
                        self.checks["Types"] = "Passed"
                    else:
                        self.checks["Types"] = "Executed; inspect output"
            return
        if kind == "result":
            self.result = event.get("subtype", "unknown")
            self.usage = event.get("usage", {})
            self.cost = event.get("total_cost_usd")
            self.final_text = str(event.get("result", ""))
            self.add("END", "Agent exited: " + self.result)

    def render(self, mode, git_state=False):
        width = min(110, max(54, shutil.get_terminal_size((100, 30)).columns))
        lines = ["DEVELOPMENT / EXECUTION REPORTER  ·  " + mode, "─" * (width-1)]
        def line(label, value):
            lines.append(f"{label:<15} {clean(value, width-17)}")
        line("Session", self.session[:12] or "—")
        line("Model", self.model or "—")
        line("Workspace", self.root or "—")
        line("Execution", ("Ended: " + self.result) if self.result else "Active / awaiting events")
        if self.start and self.last:
            line("Recorded time", f"{max(0, int((self.last-self.start).total_seconds()))}s")
        line("Activity", self.activity)
        line("Events", f"{self.total}  |  files touched: {len(self.files)}  |  permissions denied: {self.denied}")
        line("Tasks", f"{len(self.active)} active  |  context compactions observed: {self.compactions}")
        if git_state:
            branch = git(self.root, "branch", "--show-current")
            head = git(self.root, "log", "-1", "--format=%h %s")
            if branch: line("Git (current)", branch)
            if head: line("HEAD (current)", head)
        lines.extend(["", "VERIFICATION EVIDENCE"])
        if self.checks:
            for k, v in self.checks.items(): line(k, v)
        else: lines.append("  No check results observed yet.")
        if self.usage:
            lines.extend(["", "REPORTED MODEL USAGE (final totals)"])
            line("Output tokens", f"{self.usage.get('output_tokens', 0):,}")
            line("Cache reads", f"{self.usage.get('cache_read_input_tokens', 0):,} tokens")
            if isinstance(self.cost, (int, float)): line("Reported cost", f"${self.cost:.4f}")
        lines.extend(["", "RECENT EVENTS"])
        for kind, message in self.events:
            lines.append(f" {kind:<6} {clean(message, width-10)}")
        if self.result:
            lines.extend(["", "Agent finished. Final report below; execution success is not feature verification."])
        return "\n".join(lines)

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("log", type=Path)
    ap.add_argument("--replay", action="store_true", help="Replay recorded events, accelerated")
    ap.add_argument("--speed", type=float, default=40, help="Replay events per second")
    ap.add_argument("--follow", action="store_true", help="Follow until a result event appears")
    ap.add_argument("--git", action="store_true", help="Show current Git state (not historical)")
    ap.add_argument("--snapshot", action="store_true", help="Read once and print final snapshot")
    args = ap.parse_args()
    if args.speed <= 0: ap.error("--speed must be positive")
    if sum((args.replay,args.follow,args.snapshot)) > 1: ap.error("choose one mode")
    r = Reporter()
    mode = "REPLAY" if args.replay else "LIVE LOG" if args.follow else "SNAPSHOT"
    screen = sys.stdout.isatty() and not args.snapshot
    last_draw = 0.0
    def draw(force=False):
        nonlocal last_draw
        now = time.monotonic()
        if not force and now-last_draw < .15: return
        last_draw = now
        if screen: print("\033[2J\033[H", end="")
        print(r.render(mode, args.git and (not args.replay or bool(r.result))), flush=True)
    with args.log.open(encoding="utf-8") as f:
        while True:
            pos = f.tell()
            raw = f.readline()
            if not raw or not raw.endswith("\n"):
                if args.follow and r.result is None:
                    f.seek(pos)
                    if screen: draw()
                    time.sleep(.25)
                    continue
                if not raw: break
            try:
                event = json.loads(raw)
                if isinstance(event, dict): r.feed(event)
            except json.JSONDecodeError:
                r.add("WARN", "Skipped non-JSON log line")
            if args.replay:
                if screen: draw()
                time.sleep(1/args.speed)
            elif args.follow and screen: draw()
            if args.follow and r.result: break
    draw(True)
    if r.final_text:
        print("\nFINAL AGENT REPORT\n" + ESC.sub("", r.final_text))
    elif not args.follow:
        print("\nNo final result recorded in this log.")
    return 1 if r.result and r.result != "success" else 0

if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nReporter stopped. Agent execution is unaffected.")
