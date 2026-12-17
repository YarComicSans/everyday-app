"""Bounded local inputs and exact Git objects for the assets review."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess

MIB = 1024 * 1024
TEXT_LIMIT = 2 * MIB
HASH = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\Z")
REGULAR = {"100644", "100755"}


class ReviewError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise ReviewError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=True, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def pairs_dict(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"Duplicate JSON key {key!r}")
        result[key] = value
    return result


def invalid_constant(value):
    raise ReviewError(f"Invalid JSON constant {value}")


def load_json(data):
    return json.loads(data.decode("utf-8-sig"), object_pairs_hook=pairs_dict, parse_constant=invalid_constant)


def fields(value, required, optional=()):
    require(isinstance(value, dict) and set(required) <= value.keys()
            and value.keys() <= set(required) | set(optional), f"Expected fields {required}, optional {optional}")


def string(value, label, limit=500):
    require(isinstance(value, str) and value.strip() and len(value) <= limit
            and not any(ord(c) < 32 and c not in "\n\t" or 0xD800 <= ord(c) <= 0xDFFF for c in value),
            f"Invalid {label}")
    return value


def identifier(value):
    require(isinstance(value, str) and ID.fullmatch(value), f"Invalid identifier {value!r}")
    return value


def relative(value):
    string(value, "relative path", 2048)
    require(not value.startswith("/") and "\\" not in value
            and all(part not in {"", ".", "..", ".git"} for part in value.split("/"))
            and not any(ord(c) < 32 for c in value), f"Unsafe relative path {value!r}")
    return PurePosixPath(value)


def read_file(path, limit):
    """Open each component without following symlinks or blocking on special files."""
    path = Path(path)
    if not path.is_absolute():
        path = Path.cwd() / path
    require(".." not in path.parts, f"Parent traversal in {path}")
    descriptor = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for component in path.parts[1:-1]:
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        with os.fdopen(os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=descriptor), "rb") as stream:
            info = os.fstat(stream.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_size <= limit, f"Invalid or oversized file {path}")
            data = stream.read(limit + 1)
        require(len(data) <= limit, f"Oversized file {path}")
        return data
    finally:
        os.close(descriptor)


class Git:
    def __init__(self, root):
        self.root = root.resolve(strict=True)
        require(Path(os.fsdecode(self.run("rev-parse", "--show-toplevel")).rstrip("\n")) == self.root,
                "--root must be the Git worktree root")

    def run(self, *args, limit=TEXT_LIMIT):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1", GIT_OPTIONAL_LOCKS="0",
                   GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="", LC_ALL="C")
        with subprocess.Popen(["git", "-C", str(self.root), *args], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env=env) as proc:
            data = proc.stdout.read(limit + 1)
            if len(data) > limit:
                proc.kill()
                raise ReviewError(f"Git {args[0]} exceeded the output limit")
            require(proc.wait(timeout=30) == 0, f"Git {args[0]} failed for {args[-1]!r}")
        return data

    def commit(self, value):
        require(HASH.fullmatch(value), "Base and head must be full commit IDs")
        require(self.run("cat-file", "-t", value).strip() == b"commit", f"Not a commit: {value}")
        return value

    def changes(self, base, head):
        raw = self.run("diff", "--raw", "-z", "--no-abbrev", "--no-ext-diff", "--no-textconv",
                       "--find-renames", "--diff-filter=ADMRT", base, head, "--", limit=8 * MIB)
        parts = iter(raw.split(b"\0")[:-1])
        for entry in parts:
            old_mode, new_mode, old_oid, new_oid, status = entry[1:].decode("ascii").split()
            first = next(parts).decode("utf-8", "surrogateescape")
            last = next(parts).decode("utf-8", "surrogateescape") if status.startswith("R") else first
            yield status[0], (first, old_mode, old_oid, base), (last, new_mode, new_oid, head)

    def path(self, commit, path):
        relative(path)
        raw = self.run("--literal-pathspecs", "ls-tree", "-z", commit, "--", path)
        require(raw.count(b"\0") == 1, f"Expected one Git entry for {path}")
        meta, actual = raw[:-1].split(b"\t", 1)
        mode, _, oid = meta.decode("ascii").split()
        require(actual.decode("utf-8") == path and mode in REGULAR, f"Spec is not a regular blob: {path}")
        return path, mode, oid, commit

    def size(self, oid):
        return int(self.run("cat-file", "-s", oid))

    def blob(self, oid, limit):
        return self.run("cat-file", "blob", oid, limit=limit)


class Snapshots:
    def __init__(self, run):
        self.run = run
        self.files = {}
        self.total = 0

    def save(self, data, suffix=".bin", group="inputs"):
        sha = digest(data)
        name = f"{group}/{sha}{suffix}"
        if name not in self.files:
            self.total += len(data)
            require(self.total <= 256 * MIB, "Run input limit is 256 MiB")
            dest = self.run / name
            dest.parent.mkdir(exist_ok=True)
            with dest.open("xb") as stream:
                stream.write(data)
            self.files[name] = {"sha256": sha, "bytes": len(data)}
        return {"snapshot": name, **self.files[name]}
