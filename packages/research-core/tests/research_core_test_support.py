from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import sqlite3
import subprocess
import tarfile
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any


_SOURCE_COMMIT_RE = re.compile(r"[0-9a-f]{40}")

ROOT6_BODY_KEYS = frozenset(
    {
        "root_digest_version",
        "project_id",
        "operating_mode",
        "schema_contract",
        "project_commit_no",
        "canonical_authority_digest",
        "predecessor_project_commit_no",
        "predecessor_root_digest",
        "predecessor_transition_head_digest",
        "transition_head_digest",
    }
)
ROOT6_SCHEMA_CONTRACT_KEYS = frozenset(
    {"schema_version", "migration_set_digest", "schema_object_digest"}
)
_ROOT6_DOMAIN = b"mathematical_research.workspace_root.v6\x00"


def _different_digest(value: object, marker: str) -> str:
    candidate = marker * 64
    return ("0" * 64) if value == candidate else candidate


def independent_root6_digest(body: Mapping[str, Any]) -> str:
    """Recompute the published root6 formula without a production helper."""

    if set(body) != ROOT6_BODY_KEYS:
        raise AssertionError("root6 oracle body must contain exactly ten keys")
    schema_contract = body["schema_contract"]
    if (
        not isinstance(schema_contract, Mapping)
        or set(schema_contract) != ROOT6_SCHEMA_CONTRACT_KEYS
    ):
        raise AssertionError("root6 oracle schema contract is not exact")
    encoded = json.dumps(
        body,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(_ROOT6_DOMAIN + encoded).hexdigest()


def independent_root6_body_at_commit(
    connection: sqlite3.Connection,
    *,
    schema_contract: Mapping[str, Any],
    project_commit_no: int,
) -> tuple[dict[str, Any], str]:
    """Build the literal ten-key body from persisted commit rows only."""

    current = connection.execute(
        "SELECT commit_no, project_id, root_digest, "
        "canonical_authority_digest, transition_head_digest "
        "FROM project_commit WHERE commit_no = ?",
        (project_commit_no,),
    ).fetchone()
    if current is None:
        raise AssertionError("root6 oracle current commit is absent")
    predecessor = (
        connection.execute(
            "SELECT commit_no, project_id, root_digest, "
            "canonical_authority_digest, transition_head_digest "
            "FROM project_commit WHERE commit_no = ?",
            (project_commit_no - 1,),
        ).fetchone()
        if project_commit_no
        else None
    )
    if project_commit_no and predecessor is None:
        raise AssertionError("root6 oracle predecessor commit is absent")
    if predecessor is not None and str(predecessor[1]) != str(current[1]):
        raise AssertionError("root6 oracle predecessor belongs to another project")
    body = {
        "root_digest_version": 6,
        "project_id": str(current[1]),
        "operating_mode": "mission_runtime",
        "schema_contract": dict(schema_contract),
        "project_commit_no": int(current[0]),
        "canonical_authority_digest": str(current[3]),
        "predecessor_project_commit_no": (
            None if predecessor is None else int(predecessor[0])
        ),
        "predecessor_root_digest": (
            None if predecessor is None else str(predecessor[2])
        ),
        "predecessor_transition_head_digest": (
            None if predecessor is None or predecessor[4] is None else str(predecessor[4])
        ),
        "transition_head_digest": (
            None if current[4] is None else str(current[4])
        ),
    }
    return body, str(current[2])


def independent_root6_member_mutations(
    body: Mapping[str, Any],
) -> Iterator[tuple[str, dict[str, Any]]]:
    """Yield one type-valid, digest-sensitive mutation for every body member."""

    if set(body) != ROOT6_BODY_KEYS:
        raise AssertionError("root6 sensitivity body must contain exactly ten keys")
    replacements: dict[str, Any] = {
        "root_digest_version": 7,
        "project_id": f"{body['project_id']}.changed",
        "operating_mode": "mission_runtime.changed",
        "schema_contract": {
            **dict(body["schema_contract"]),
            "schema_version": int(body["schema_contract"]["schema_version"]) + 1,
        },
        "project_commit_no": int(body["project_commit_no"]) + 1,
        "canonical_authority_digest": _different_digest(
            body["canonical_authority_digest"], "f"
        ),
        "predecessor_project_commit_no": (
            None
            if body["predecessor_project_commit_no"] is not None
            else 0
        ),
        "predecessor_root_digest": (
            None
            if body["predecessor_root_digest"] is not None
            else _different_digest(body["predecessor_root_digest"], "e")
        ),
        "predecessor_transition_head_digest": (
            None
            if body["predecessor_transition_head_digest"] is not None
            else _different_digest(
                body["predecessor_transition_head_digest"], "d"
            )
        ),
        "transition_head_digest": (
            None
            if body["transition_head_digest"] is not None
            else _different_digest(body["transition_head_digest"], "c")
        ),
    }
    for key in ROOT6_BODY_KEYS:
        changed = dict(body)
        changed[key] = replacements[key]
        yield key, changed


class TestSourceBindingError(RuntimeError):
    """Raised when neither Git nor the exact public Git archive proves identity."""


def resolve_verified_test_source_commit(repo_root: Path | str) -> tuple[str, bool]:
    """Return ``(commit, archive_bound)`` for a checkout or exact public Git archive."""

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

    # Archive-based staging uses the same source binding as the public installer.
    # The caller supplies the exact transferred Git archive, never a private
    # deployment request, a guessed commit or a synthetic clean-checkout result.
    bundle_name = os.environ.get("MATHEMATICAL_RESEARCH_TEST_SOURCE_BUNDLE")
    if not bundle_name or not Path(bundle_name).is_absolute():
        raise TestSourceBindingError(
            "archive tests require MATHEMATICAL_RESEARCH_TEST_SOURCE_BUNDLE "
            "set to the absolute path of their exact uncompressed Git archive"
        )
    bundle = Path(bundle_name)
    try:
        with tarfile.open(bundle, "r:") as archive:
            commit = archive.pax_headers.get("comment")
        if not isinstance(commit, str) or _SOURCE_COMMIT_RE.fullmatch(commit) is None:
            raise ValueError("source bundle lacks its exact Git commit")
        spec = importlib.util.spec_from_file_location(
            "_mathematical_research_test_installer", root / "scripts" / "research.py",
        )
        if spec is None or spec.loader is None:
            raise ValueError("public installation owner is unavailable")
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        if installer.ROOT.resolve() != root:
            raise ValueError("public installer belongs to another source tree")
        installer.source_bundle_identity(bundle, commit)
    except (OSError, ValueError, tarfile.TarError, ImportError, AttributeError) as exc:
        raise TestSourceBindingError("public Git archive does not verify this source tree") from exc
    return commit, True
