#!/usr/bin/env python3
"""Private stdio MCP transport for the issued verifier and indexed screenshots.

No model-supplied shell commands, filesystem paths, or device targets are executed.
"""
import base64
import hashlib
import json
from pathlib import Path
import queue
import re
import secrets
import socket
import socketserver
import tempfile
import signal
import subprocess
import sys
import threading

LIMIT = 10_000  # per exchange; the runner already compacts observations (--compact-output)
SCREEN = re.compile(r"^Screenshot (\S+): (.+)$")
INPUT = re.compile(r"^\[INPUT\] (android|ios): ([A-Za-z0-9_-]+) attempt (\d+)")
OUTCOME = re.compile(r"^\[(PASSED|BLOCKED)\] (android|ios): ([A-Za-z0-9_-]+)")
HANDOFF_SNAPSHOT_CHARS = 3000


def tool_specs(mode):
    image = {"name": "image", "description": "Inspect an original screenshot by its evidence ID.",
             "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}},
                             "required": ["id"], "additionalProperties": False}}
    if mode == "review":
        return [image]
    exchange = {"name": "exchange",
                "description": "First call with request null. Thereafter send one Stage 3 JSON request and receive actual observations up to the next INPUT or final result. Never invent observations.",
                "inputSchema": {"type": "object", "properties": {
                    "request": {"type": ["object", "null"], "description": "Stage 3 request, or null for initial prompt"}},
                    "required": ["request"], "additionalProperties": False}}
    return [exchange, image]


class Transport:
    def __init__(self, config):
        self.config = config
        self.root = Path(config["root"]).resolve()
        self.process = None
        self.lines = queue.Queue()
        self.waiting = False
        self.finished = False
        self.images = {}
        # A pending context boundary: {"platform": ..., "objective": id or None}.
        self.boundary = None
        self.platform = config.get("platform")
        self.objective = None  # objective the attached worker is driving
        self.pending = []  # runner prompt lines held for the next worker
        self.progress = []  # (platform, objective, PASSED|BLOCKED) seen so far
        if config["mode"] == "review":
            index = json.loads(Path(config["index"]).read_text())
            for item in index["items"]:
                if item.get("kind") in ("screenshot", "assertion-screenshot") and item.get("path"):
                    self.images[item["id"]] = (self.root / item["path"], item["sha256"])

    def tools(self):
        return tool_specs(self.config["mode"])

    def start(self):
        # Trusted descriptor supplied by the bridge, never by the model.
        argv = self.config["runCommand"]
        self.process = subprocess.Popen(argv, cwd=self.root, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        text=True, bufsize=1)
        def pump():
            try:
                for line in self.process.stdout:
                    self.lines.put(line.rstrip("\n"))
            finally:
                self.lines.put(None)
        self.pump = threading.Thread(target=pump, daemon=True)
        self.pump.start()

    def exchange(self, request):
        if self.config["mode"] != "verify" or self.finished:
            raise ValueError("verification is not active")
        if self.process is None:
            if request is not None:
                raise ValueError("initial request must be null")
            self.start()
        elif self.boundary is not None:
            raise ValueError("previous platform ended; a new worker must attach")
        else:
            if not self.waiting or not isinstance(request, dict):
                raise ValueError("one JSON object required for current INPUT")
            payload = json.dumps(request, ensure_ascii=False)
            if len(payload) > 16000:
                raise ValueError("request too large")
            self.process.stdin.write(payload + "\n")
            self.process.stdin.flush()
        self.waiting = False
        return self.collect()

    def attach(self, boundary):
        if self.boundary != boundary or self.finished:
            raise ValueError("no context handoff is pending")
        self.boundary = None
        self.images.clear()
        if boundary["objective"] is not None:
            # The runner is already waiting on this objective's first INPUT.
            self.objective = boundary["objective"]
            lines, self.pending = self.pending, []
            return [{"type": "text", "text": "\n".join(lines)}]
        if self.waiting:
            raise ValueError("no platform handoff is pending")
        self.platform = platform = boundary["platform"]
        self.objective = None
        return self.collect([f"[START] {platform}: verification"])

    def confirmed(self, status, test):
        # The real runner appends its machine event before printing, so a line that UI
        # snapshot text happens to contain cannot create a boundary by itself.
        events = self.config.get("events")
        if not events:
            return True
        entries = Path(events).read_bytes().split(b"\n")[:-1]  # ignore an incomplete last record
        return any(e.get("status") == status and test(e.get("message", "")) for e in map(json.loads, entries) if e)

    def handoff(self, objective):
        """Compact state for a fresh objective worker, from runner output and events only."""
        state = {"platform": self.platform, "objective": objective,
                 "done": [f"{o}: {s.lower()}" for p, o, s in self.progress if p == self.platform]}
        events = self.config.get("events")
        if events and Path(events).is_file():
            for raw in reversed(Path(events).read_bytes().split(b"\n")[:-1]):
                e = json.loads(raw) if raw else {}
                if (e.get("status") == "observation" and e.get("platform") == self.platform
                        and e.get("command") == "snapshot" and e.get("exitCode") == 0):
                    state["lastSnapshot"] = str(e.get("observation", ""))[:HANDOFF_SNAPSHOT_CHARS]
                    break
        return state

    def collect(self, lines=None):
        lines = [] if lines is None else lines
        while True:
            try:
                line = self.lines.get(timeout=480)
            except queue.Empty:
                raise TimeoutError("verifier produced no response within bound")
            if line is None:
                self.finished = True
                self.process.wait(timeout=30)
                lines.append(f"Verifier driver exit: {self.process.returncode}")
                break
            if self.config.get("splitPlatforms") and self.platform == "android" and line == "[START] ios: verification":
                if not self.confirmed("start", lambda m: m == "ios: verification"):
                    lines.append(line)
                    continue
                self.boundary = {"platform": "ios", "objective": None}
                self.images.clear()
                lines.append("PLATFORM_CONTEXT_END: android. Return now; the bridge will launch a fresh iOS worker. Do not send further tool requests.")
                break
            outcome = OUTCOME.match(line)
            if outcome:
                self.progress.append((outcome.group(2), outcome.group(3), outcome.group(1)))
            prompt = INPUT.match(line)
            if prompt and prompt.group(1) == self.platform and prompt.group(3) == "1":
                ident = prompt.group(2)
                if self.objective is None:
                    self.objective = ident
                elif (ident != self.objective and self.config.get("splitObjectives")
                      and self.confirmed("input", lambda m: line[len("[INPUT] "):].startswith(m) and bool(m))):
                    # Fresh context per objective: hold this prompt for the next worker.
                    following = self.lines.get(timeout=10)
                    if following is None:
                        self.finished = True
                        lines.append(line)
                        break
                    self.pending = [line, following]
                    self.waiting = True
                    self.boundary = {"platform": self.platform, "objective": ident}
                    self.images.clear()
                    lines.append(f"OBJECTIVE_CONTEXT_END: {self.objective}. Return now; the bridge will launch a fresh worker "
                                 "for the next objective. Do not send further tool requests.")
                    break
            lines.append(line)
            match = SCREEN.fullmatch(line)
            if match:
                path = Path(match.group(2)).resolve()
                evidence = Path(self.config["result"]).parent.resolve() / "evidence"
                if (path.is_relative_to(evidence) and path.is_file()
                        and (not self.platform or path.name.startswith(self.platform + "-"))):
                    self.images[match.group(1)] = (path, hashlib.sha256(path.read_bytes()).hexdigest())
            if line.startswith("[INPUT]"):
                # Version 2 runner always follows INPUT with Expected behavior.
                following = self.lines.get(timeout=10)
                if following is None:
                    self.finished = True
                else:
                    lines.append(following)
                    self.waiting = True
                break
        text = "\n".join(lines)
        if len(text) > LIMIT:
            text = text[:LIMIT//2] + "\n[Middle omitted; complete runner events retained. Do not infer missing evidence.]\n" + text[-LIMIT//2:]
        return [{"type": "text", "text": text}]

    def image(self, evidence_id):
        path, expected = self.images[evidence_id]
        path = Path(path).resolve()
        if not path.is_relative_to(self.root) or not path.is_file():
            raise ValueError("screenshot is outside the recorded workspace")
        data = path.read_bytes()
        if len(data) > 8 * 1024 * 1024 or hashlib.sha256(data).hexdigest() != expected:
            raise ValueError("screenshot is too large or changed")
        mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}.get(path.suffix.lower())
        if mime is None:
            raise ValueError("unsupported screenshot type")
        return [{"type": "image", "data": base64.b64encode(data).decode(), "mimeType": mime}]

    def close(self):
        if self.process and self.process.poll() is None:
            # The bridge owns the pipe and keeps draining it during cleanup.
            # Signal only the issued driver, not the Claude worker process group.
            self.process.terminate()
            try:
                self.process.wait(timeout=60)
            except subprocess.TimeoutExpired:
                # Do not blindly kill a cleanup in progress.
                return
        if self.process:
            self.pump.join(timeout=5)
            for stream in (self.process.stdin, self.process.stdout):
                if stream and not stream.closed:
                    stream.close()

    def call(self, name, args):
        if name == "exchange" and set(args) == {"request"}:
            return self.exchange(args["request"])
        if name == "image" and set(args) == {"id"} and isinstance(args["id"], str):
            return self.image(args["id"])
        raise ValueError("unknown or malformed tool request")


class Broker:
    """Own one verifier across disposable, mutually isolated platform sessions."""

    def __init__(self, config):
        self.transport = Transport(config)
        self.platform = config["platform"]
        self.segment = None  # boundary the current worker attaches to, if any
        self.key = secrets.token_hex(32)
        self.attached = False
        self.lock = threading.Lock()
        # macOS Unix-domain socket paths must be short.
        self.temp = tempfile.TemporaryDirectory(prefix="vf-", dir="/tmp")
        self.path = str(Path(self.temp.name) / "rpc")
        broker = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                try:
                    raw = self.rfile.readline(65537)
                    if len(raw) > 65536:
                        raise ValueError("request too large")
                    request = json.loads(raw)
                    result = {"content": broker.call(request)}
                except (ValueError, KeyError, TypeError, OSError, TimeoutError,
                        queue.Empty, subprocess.SubprocessError) as exc:
                    result = {"error": str(exc)}
                try:
                    self.wfile.write(json.dumps(result, ensure_ascii=False).encode() + b"\n")
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.server = socketserver.ThreadingUnixStreamServer(self.path, Handler)
        self.server.daemon_threads = True
        Path(self.path).chmod(0o600)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def config(self):
        return {"mode": "verify", "socket": self.path, "key": self.key,
                "platform": self.platform}

    def activate(self, boundary):
        with self.lock:
            if self.transport.boundary != boundary or self.transport.finished:
                raise ValueError("context boundary has not been reached")
            self.segment = boundary
            self.platform = boundary["platform"]
            self.key = secrets.token_hex(32)  # revokes the previous worker's capability
            self.attached = False

    def call(self, request):
        with self.lock:
            if (not isinstance(request, dict) or
                    not secrets.compare_digest(str(request.get("key", "")), self.key)
                    or request.get("platform") != self.platform):
                raise ValueError("stale or unauthorized worker")
            if self.transport.finished or (self.attached and self.transport.boundary):
                raise ValueError("worker context ended; return to bridge")
            name, args = request["name"], request.get("arguments") or {}
            if not self.attached:
                if name != "exchange" or args != {"request": None}:
                    raise ValueError("first call must attach with request null")
                self.attached = True
                if self.transport.boundary:
                    return self.transport.attach(self.segment)
            return self.transport.call(name, args)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.transport.close()
        self.thread.join(timeout=5)
        self.temp.cleanup()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class Proxy:
    """MCP worker receives only its own scoped broker capability, not the runner."""

    def __init__(self, config):
        self.config = config

    def tools(self):
        return tool_specs("verify")

    def call(self, name, args):
        payload = {**self.config, "name": name, "arguments": args}
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(510)
            conn.connect(self.config["socket"])
            conn.sendall(json.dumps(payload, ensure_ascii=False).encode() + b"\n")
            with conn.makefile("rb") as stream:
                raw = stream.readline(16 * 1024 * 1024)
        result = json.loads(raw)
        if "error" in result:
            raise ValueError(result["error"])
        return result["content"]

    def close(self):
        # The bridge, not the worker, owns the runner lifetime.
        pass


def main():
    config = json.loads(Path(sys.argv[1]).read_text())
    transport = Proxy(config) if "socket" in config else Transport(config)
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    try:
        for line in sys.stdin:
            request = json.loads(line)
            if "id" not in request:
                continue
            method = request.get("method")
            params = request.get("params") or {}
            result = None
            if method == "initialize":
                result = {"protocolVersion": params.get("protocolVersion", "2024-11-05"),
                          "capabilities": {"tools": {}}, "serverInfo": {"name": "pipeline", "version": "1"}}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": transport.tools()}
            elif method == "tools/call":
                try:
                    result = {"content": transport.call(params["name"], params.get("arguments") or {})}
                except (ValueError, KeyError, OSError, TimeoutError, queue.Empty, subprocess.SubprocessError) as exc:
                    result = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
            response = {"jsonrpc": "2.0", "id": request["id"]}
            if result is None:
                response["error"] = {"code": -32601, "message": "Method not found"}
            else:
                response["result"] = result
            print(json.dumps(response, ensure_ascii=False), flush=True)
    except (KeyboardInterrupt, BrokenPipeError):
        pass
    finally:
        transport.close()


if __name__ == "__main__":
    main()
