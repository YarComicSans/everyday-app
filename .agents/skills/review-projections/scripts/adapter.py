#!/usr/bin/env python3
"""Adapter around the upstream githubnext/projections CLI, pinned to one release.

The rest of the skill talks only to this module. It isolates the dependency:
installation, verification, environment validation, the built-in extractor catalog,
running a built-in extractor on one exact revision, validating saved extractions,
comparing two saved extractions with the upstream default comparator and the
optional upstream HTML rendering. Every operation returns a result or raises
AdapterError; callers record the error and continue.

CLI:
  adapter.py install  --root R            download + verify sha256 + attestation
  adapter.py doctor   --root R [--json]   validate the environment, run nothing else
  adapter.py catalog  --root R            built-in extractors and those proposed for a revision
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rp_common as rc  # noqa: E402

PINNED_VERSION = "0.5.0"
UPSTREAM_REPO = "githubnext/projections"
TAG = f"v{PINNED_VERSION}"
ASSETS = {
    ("Darwin", "arm64"): "gh-projections-darwin-arm64",
    ("Darwin", "x86_64"): "gh-projections-darwin-amd64",
    ("Linux", "x86_64"): "gh-projections-linux-amd64",
    ("Linux", "aarch64"): "gh-projections-linux-arm64",
    ("Linux", "arm64"): "gh-projections-linux-arm64",
}
# The definition project lives outside the reviewed repository: the CLI needs a
# committed repository holding a definition to compare saved extractor output.
DEFINITION_ID = "rp-semantic"
GIT_ID = ["-c", "user.name=review-projections", "-c", "user.email=review-projections@localhost",
          "-c", "commit.gpgsign=false"]


class AdapterError(Exception):
    """The upstream dependency could not do what was asked. Message is user-facing."""


def default_install_dir(root):
    return Path(root).resolve() / rc.RUNS / ".tools" / "projections" / PINNED_VERSION


def asset_name():
    key = (platform.system(), platform.machine())
    if key not in ASSETS:
        raise AdapterError(f"no pinned {TAG} asset for platform {key[0]}/{key[1]}")
    return ASSETS[key]


def install(root, dest=None, gh="gh"):
    """Download the pinned release asset, verify checksum and attestation, install it privately.

    Never touches PATH or the user's home; the binary lives under the ignored runs folder.
    Returns the verification record.
    """
    dest = Path(dest or default_install_dir(root))
    asset = asset_name()
    if shutil.which(gh) is None:
        raise AdapterError("GitHub CLI `gh` is required to download and verify the pinned release")
    with tempfile.TemporaryDirectory(prefix="rp-dl-") as tmp:
        commands = [
            [gh, "release", "download", TAG, "--repo", UPSTREAM_REPO, "--pattern", f"{asset}*", "--dir", tmp],
            ["shasum", "-a", "256", "--check", f"{asset}.sha256"] if shutil.which("shasum")
            else ["sha256sum", "--check", f"{asset}.sha256"],
            [gh, "attestation", "verify", asset, "--repo", UPSTREAM_REPO],
        ]
        log = []
        for argv in commands:
            r = subprocess.run(argv, cwd=tmp, capture_output=True, text=True, timeout=600)
            log.append({"argv": argv, "exit": r.returncode, "stdout": r.stdout.strip()[-400:],
                        "stderr": r.stderr.strip()[-400:]})
            if r.returncode != 0:
                raise AdapterError(f"`{' '.join(argv[:3])}` failed (exit {r.returncode}): {r.stderr.strip()[-300:]}")
        dest.mkdir(parents=True, exist_ok=True)
        binary = dest / "projections"
        shutil.copyfile(Path(tmp) / asset, binary)
        binary.chmod(binary.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        record = {"version": PINNED_VERSION, "tag": TAG, "asset": asset, "sha256": rc.digest(binary),
                  "verifiedAt": rc.now(), "commands": log}
        rc.save(dest / "install.json", record)
    adapter = Adapter(binary)
    adapter.check_version()
    return record


class Adapter:
    """Typed operations over one verified, pinned CLI binary."""

    def __init__(self, binary, timeout=300):
        self.binary = str(binary)
        self.timeout = timeout
        self._defs = None

    # -- discovery ---------------------------------------------------------

    @classmethod
    def locate(cls, root, explicit=None):
        """Find the pinned CLI: explicit path, $REVIEW_PROJECTIONS_CLI, then the private install."""
        candidates = [explicit, os.environ.get("REVIEW_PROJECTIONS_CLI"),
                      str(default_install_dir(root) / "projections")]
        for c in candidates:
            if c and Path(c).is_file() and os.access(c, os.X_OK):
                adapter = cls(c)
                adapter.check_version()
                return adapter
        raise AdapterError(f"projections {PINNED_VERSION} is not installed; run adapter.py install --root {root}")

    def _run(self, argv, cwd=None, timeout=None, input=None):
        try:
            return subprocess.run([self.binary, *argv], cwd=cwd, capture_output=True, text=True,
                                  timeout=timeout or self.timeout, input=input)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise AdapterError(f"projections {' '.join(argv[:2])}: {exc}") from exc

    def version(self):
        r = self._run(["--version"], timeout=30)
        if r.returncode != 0:
            raise AdapterError(f"projections --version exited {r.returncode}")
        return r.stdout.strip().split()[-1]

    def check_version(self):
        found = self.version()
        if found != PINNED_VERSION:
            raise AdapterError(f"projections {found} found, but the adapter is pinned to {PINNED_VERSION}")
        return found

    def doctor(self):
        """Environment validation: binary, version, git, and a real validate+compare round trip."""
        checks = {"binary": self.binary, "version": self.check_version(),
                  "git": shutil.which("git") is not None}
        sample = {"protocolVersion": 0, "schema": "graph/v0", "presence": "present",
                  "entities": [{"id": "a", "kind": "k", "label": "A",
                                "evidence": [{"kind": "file", "source": "x", "location": {"line": 1}}]}],
                  "relationships": []}
        after = json.loads(json.dumps(sample))
        after["entities"].append({"id": "b", "kind": "k", "label": "B"})
        with tempfile.TemporaryDirectory(prefix="rp-doctor-") as tmp:
            a, b = Path(tmp, "a.json"), Path(tmp, "b.json")
            rc.save(a, sample)
            rc.save(b, after)
            self.validate_extraction(a)
            cmp = self.compare(a, b)
            statuses = sorted(c["status"] for c in cmp["comparison"]["changes"])
            if statuses != ["added"]:
                raise AdapterError(f"comparator round trip returned {statuses}, expected ['added']")
        checks["roundTrip"] = "ok"
        return checks

    # -- built-in extractors ------------------------------------------------

    def extractor_catalog(self):
        r = self._run(["extractor", "list"], timeout=60)
        if r.returncode != 0:
            raise AdapterError(f"extractor list failed: {r.stderr.strip()[-300:]}")
        catalog = []
        for line in r.stdout.splitlines():
            parts = line.split(None, 1)
            if len(parts) == 2 and rc.ID_RE.match(parts[0]):
                catalog.append({"id": parts[0], "title": parts[1].replace("(runs repository code: --trust)", "").strip(),
                                "requiresTrust": "--trust" in parts[1]})
        return catalog

    def explore(self, workspace):
        """Built-ins upstream proposes for one materialized revision (runs nothing)."""
        r = self._run(["explore", "--list", "--json"], cwd=workspace, timeout=120)
        try:
            doc = json.loads(r.stdout)
        except ValueError as exc:
            raise AdapterError(f"explore returned no JSON: {r.stderr.strip()[-300:]}") from exc
        if r.returncode != 0 or doc.get("format") == "projections.error":
            raise AdapterError(f"explore failed: {doc.get('error', {}).get('message', r.stderr)[:300]}")
        return [{"id": c["id"], "extractor": c["extractor"], "title": c.get("title"),
                 "description": c.get("description"), "basis": c.get("basis"),
                 "needs": [n.get("message") for n in c.get("needs") or []],
                 "requiresTrust": c.get("requiresTrust", False)} for c in doc.get("candidates", [])]

    def builtin_definition(self, extractor, pid, inputs=None):
        """Upstream's own definition template for a built-in, under our id, with the selected inputs."""
        r = self._run(["extractor", "view", extractor, "--json"], timeout=60)
        try:
            doc = json.loads(r.stdout)
        except ValueError as exc:
            raise AdapterError(f"extractor view {extractor} returned no JSON: {r.stderr.strip()[-300:]}") from exc
        if r.returncode != 0 or not isinstance(doc.get("template"), dict):
            raise AdapterError(f"extractor view {extractor} failed: {r.stderr.strip()[-300:]}")
        body = {**doc["template"], "id": pid, "title": doc["template"].get("title") or pid}
        if inputs:
            body["inputs"] = {**(body.get("inputs") or {}), **inputs}
        return body

    @staticmethod
    def prepare_workspace(snapshot, workspace, definitions):
        """A throwaway git repository holding one revision's files plus built-in definitions.

        `definitions` maps projection id → a definition body. The reviewed repository is never modified.
        """
        workspace = Path(workspace)
        if workspace.exists():
            shutil.rmtree(workspace)
        shutil.copytree(snapshot, workspace, symlinks=True)
        for pid, body in definitions.items():
            rc.save(workspace / ".projections" / pid / "projection.json", body)
        for argv in (["init", "-q"], ["add", "-A"], [*GIT_ID, "commit", "-q", "-m", "revision snapshot"]):
            r = subprocess.run(["git", *argv], cwd=workspace, capture_output=True, text=True)
            if r.returncode != 0:
                raise AdapterError(f"workspace git {argv[-1]} failed: {r.stderr.strip()[-300:]}")
        return workspace

    def extract_builtin(self, workspace, pid, trust=False):
        """Run a built-in extractor on a prepared workspace; return the raw extraction."""
        argv = ["show", "-p", pid, "--json"] + (["--trust"] if trust else [])
        r = self._run(argv, cwd=workspace, timeout=600)
        try:
            doc = json.loads(r.stdout)
        except ValueError:
            doc = None
        if r.returncode != 0 or not doc or doc.get("format") == "projections.error":
            msg = (doc or {}).get("error", {}).get("message") if doc else None
            stderr = r.stderr.strip()
            raise AdapterError(f"built-in extractor {pid} failed: {msg or ''} {stderr[-500:]}".strip())
        return doc["extraction"], {k: doc.get("provenance", {}).get(k) for k in ("extractor", "toolchain", "limitations")}

    # -- saved extractions -----------------------------------------------------

    def _definitions(self):
        if self._defs is None:
            d = Path(tempfile.mkdtemp(prefix="rp-defs-"))
            rc.save(d / ".projections" / DEFINITION_ID / "projection.json",
                    {"id": DEFINITION_ID, "title": "Review projection",
                     "extractor": {"command": ["/bin/cat", "unused.json"]}, "renderer": "graph"})
            for argv in (["init", "-q"], ["add", "-A"], [*GIT_ID, "commit", "-q", "-m", "definitions"]):
                subprocess.run(["git", *argv], cwd=d, capture_output=True, check=True)
            self._defs = d
        return self._defs

    def validate_extraction(self, path):
        r = self._run(["validate", str(path), "--json"], timeout=60)
        try:
            doc = json.loads(r.stdout)
        except ValueError:
            doc = {}
        if r.returncode != 0:
            raise AdapterError("upstream rejected the extraction: " + _diagnostics(doc, r.stderr))
        return doc

    def compare(self, before, after, html=None):
        """Upstream default comparator over two saved extractions. Optional upstream HTML rendering."""
        argv = ["compare", "-C", str(self._definitions()), "-p", DEFINITION_ID,
                "--before-extraction", str(before), "--after-extraction", str(after), "--json"]
        if html:
            argv += ["--html", str(html)]
        r = self._run(argv, timeout=300)
        try:
            doc = json.loads(r.stdout)
        except ValueError:
            doc = {}
        if r.returncode != 0 or doc.get("format") != "projections.comparison":
            raise AdapterError("upstream comparison failed: " + _diagnostics(doc, r.stderr))
        return doc


def _diagnostics(doc, stderr):
    err = doc.get("error") or {}
    parts = [err.get("message") or ""]
    for d in (err.get("diagnostics") or [])[:5]:
        parts.append(f"{d.get('code')} at {d.get('path')}: {d.get('message')}")
    text = "; ".join(p for p in parts if p) or stderr.strip()[-500:]
    return text[:800]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("install", "doctor", "catalog"))
    ap.add_argument("--root", default=".")
    ap.add_argument("--cli", help="explicit path to a projections binary (must report the pinned version)")
    a = ap.parse_args(argv)
    try:
        if a.command == "install":
            existing = None
            try:
                existing = Adapter.locate(a.root, a.cli)
            except AdapterError:
                pass
            if existing:
                print(json.dumps({"status": "already-installed", "binary": existing.binary,
                                  "version": PINNED_VERSION}, indent=2))
                return 0
            print(json.dumps({"status": "installed", **install(a.root)}, indent=2))
        elif a.command == "doctor":
            print(json.dumps({"status": "ok", **Adapter.locate(a.root, a.cli).doctor()}, indent=2))
        else:
            print(json.dumps(Adapter.locate(a.root, a.cli).extractor_catalog(), indent=2))
        return 0
    except AdapterError as exc:
        print(json.dumps({"status": "unavailable", "error": str(exc)}, indent=2))
        return 2


if __name__ == "__main__":
    sys.exit(main())
