from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

from research_core.json_support import loads_strict_json_bytes


_SOURCE_COMMIT_RE = re.compile(r"[0-9a-f]{40}")


class TestSourceBindingError(RuntimeError):
    """Raised when neither Git nor the sealed worker source bundle proves identity."""


def resolve_verified_test_source_commit(repo_root: Path | str) -> tuple[str, bool]:
    """Return ``(commit, archive_bound)`` for a checkout or sealed worker archive."""

    root = Path(repo_root).resolve()
    result = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    checkout_commit = result.stdout.strip().lower()
    if result.returncode == 0 and _SOURCE_COMMIT_RE.fullmatch(checkout_commit):
        return checkout_commit, False

    request_path = root.parent / "request.json"
    manifest_path = root.parent / "source-manifest.json"
    try:
        request = loads_strict_json_bytes(request_path.read_bytes())
        manifest_raw = manifest_path.read_bytes()
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise TestSourceBindingError(
            "source identity is unavailable from Git or a sealed worker bundle"
        ) from exc
    if not isinstance(request, Mapping):
        raise TestSourceBindingError("worker request must be a JSON object")
    commit = request.get("source_commit")
    expected_manifest_digest = request.get("source_tree_manifest_sha256")
    if (
        not isinstance(commit, str)
        or _SOURCE_COMMIT_RE.fullmatch(commit) is None
        or request.get("source_delivery") != "exact_pushed_commit_archive"
        or request.get("controller_worktree_included") is not False
        or not isinstance(expected_manifest_digest, str)
        or hashlib.sha256(manifest_raw).hexdigest() != expected_manifest_digest
    ):
        raise TestSourceBindingError("worker request does not bind an exact source archive")

    repository_root = Path(__file__).resolve().parents[5]
    remote_compute_packages = repository_root / "systems" / "workstation_control" / "packages"
    verifier_environment = {
        key: value
        for key in (
            "HOME",
            "LANG",
            "LC_ALL",
            "PATH",
            "SYSTEMROOT",
            "TEMP",
            "TMP",
            "TMPDIR",
            "WINDIR",
        )
        if (value := os.environ.get(key)) is not None
    }
    verifier_environment["PYTHONPATH"] = os.pathsep.join(
        (str(repository_root), str(remote_compute_packages))
    )
    verifier_environment["PYTHONSAFEPATH"] = "1"
    verifier_environment["PYTHONDONTWRITEBYTECODE"] = "1"
    verifier_code = (
        "import json,sys;"
        "from pathlib import Path;"
        "from remote_compute.source import verify_source_tree;"
        "print(json.dumps(verify_source_tree(Path(sys.argv[1]),Path(sys.argv[2])),"
        "sort_keys=True,separators=(',',':')))"
    )
    try:
        verification = subprocess.run(
            [sys.executable, "-c", verifier_code, str(root), str(manifest_path)],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=verifier_environment,
            timeout=120,
        )
        verified = loads_strict_json_bytes(verification.stdout.encode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError, subprocess.TimeoutExpired) as exc:
        raise TestSourceBindingError("worker source tree verification failed") from exc
    if verification.returncode != 0 or not isinstance(verified, Mapping):
        raise TestSourceBindingError("worker source tree verification failed")
    if (
        verified.get("clean") is not True
        or verified.get("source_commit") != commit
        or verified.get("manifest_sha256") != expected_manifest_digest
    ):
        raise TestSourceBindingError("worker source tree identity does not match its request")
    return commit, True
