"""Shared, dependency-free helpers for the review-projections skill.

Everything here is deterministic: JSON I/O, git object access at exact revisions,
run-directory layout and per-step status records. No model calls.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import io
from pathlib import Path

SCHEMA_VERSION = 1
RUNS = Path(".development/runs")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
SIDES = ("base", "head")


class Invalid(Exception):
    """A contract violation with a message fit for a status record."""


def require(cond, message):
    if not cond:
        raise Invalid(message)


def now():
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat()


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False, sort_keys=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def digest_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def digest(path) -> str:
    return digest_bytes(Path(path).read_bytes())


# --------------------------------------------------------------------- git


def git(root, *args, check=True, binary=False, input=None):
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, input=input,
                       text=not binary)
    if check and r.returncode != 0:
        err = r.stderr if not binary else r.stderr.decode(errors="replace")
        raise Invalid(f"git {' '.join(args)} failed: {err.strip()}")
    return r


def resolve(root, rev) -> str:
    return git(root, "rev-parse", "--verify", f"{rev}^{{commit}}").stdout.strip()


def show_bytes(root, sha, path):
    r = git(root, "show", f"{sha}:{path}", check=False, binary=True)
    return r.stdout if r.returncode == 0 else None


class RevisionFiles:
    """Cached, read-only access to files at one exact commit."""

    def __init__(self, root, sha):
        self.root, self.sha = Path(root), sha
        self._lines = {}
        self._list = None

    def files(self):
        if self._list is None:
            out = git(self.root, "ls-tree", "-r", "--name-only", "-z", self.sha).stdout
            self._list = set(p for p in out.split("\0") if p)
        return self._list

    def exists(self, path):
        return path in self.files()

    def lines(self, path):
        if path not in self._lines:
            data = show_bytes(self.root, self.sha, path) if self.exists(path) else None
            self._lines[path] = None if data is None else data.decode("utf-8", errors="replace").splitlines()
        return self._lines[path]

    def text(self, path):
        lines = self.lines(path)
        return None if lines is None else "\n".join(lines)


def materialize(root, sha, dest):
    """Write the exact tree of `sha` to `dest` (no .git), so tools can read one revision."""
    dest = Path(dest)
    if dest.exists():
        marker = dest / ".rp-revision"
        if marker.exists() and marker.read_text().strip() == sha:
            return dest
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    data = git(root, "archive", "--format=tar", sha, binary=True).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(dest, filter="data")
    (dest / ".rp-revision").write_text(sha + "\n")
    return dest


def remote_permalink(root, sha):
    """A web permalink base for `sha` when a remote branch contains it, else None (local-only commit)."""
    contains = git(root, "branch", "-r", "--contains", sha, check=False).stdout.split()
    if not contains:
        return None
    url = git(root, "remote", "get-url", "origin", check=False).stdout.strip()
    m = re.match(r"^(?:git@([^:]+):|https?://([^/]+)/)(.+?)(?:\.git)?$", url)
    if not m:
        return None
    host = m.group(1) or m.group(2)
    return f"https://{host}/{m.group(3)}/blob/{sha}/"


# --------------------------------------------------------------------- run layout


class Run:
    """The on-disk record of one review-projections run under .development/runs/<id>/."""

    def __init__(self, root, run_id):
        require(ID_RE.match(run_id or ""), f"invalid run id {run_id!r}")
        self.root = Path(root).resolve()
        self.id = run_id
        self.dir = self.root / RUNS / run_id

    def path(self, *parts):
        return self.dir.joinpath(*parts)

    def projection_dir(self, pid):
        return self.path("projections", pid)

    def snapshot(self, side):
        return self.path("snapshots", side)

    @property
    def manifest(self):
        return read(self.path("run.json"))

    def update(self, **changes):
        m = self.manifest
        m.update(changes)
        save(self.path("run.json"), m)
        return m

    def step(self, name, status, **detail):
        """Record a stage outcome; failures never raise past this point."""
        m = self.manifest
        m.setdefault("steps", {})[name] = {"status": status, "at": now(), **detail}
        save(self.path("run.json"), m)

    def event(self, message, **detail):
        with self.path("events.jsonl").open("a", encoding="utf-8") as f:
            f.write(compact({"at": now(), "message": message, **detail}) + "\n")


def projection_status(run, pid, stage, status, **detail):
    """Per-projection, per-stage status. One projection's failure is recorded, never propagated."""
    path = run.projection_dir(pid) / "status.json"
    current = read(path) if path.exists() else {"id": pid, "stages": {}}
    current["stages"][stage] = {"status": status, "at": now(), **detail}
    order = ["extract", "evidence", "compare", "view"]
    failed = [s for s in order if current["stages"].get(s, {}).get("status") == "failed"]
    current["status"] = "failed" if failed else (
        "degraded" if any(v.get("status") == "degraded" for v in current["stages"].values()) else "ok")
    current["failedStage"] = failed[0] if failed else None
    save(path, current)
    return current
