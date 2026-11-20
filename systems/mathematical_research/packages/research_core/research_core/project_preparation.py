"""Read the open BSD scientific objective for inactive Mission preparation."""

from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path
from typing import Any, Mapping

from .json_support import loads_strict_json_object
from .validator import STATE_SCHEMA_PATH, _schema_violations


BSD_STATE_PATH = "systems/mathematical_research/projects/birch_swinnerton_dyer/research_state.json"
_SCHEMA = STATE_SCHEMA_PATH.with_name("bsd_project_preparation.v1.schema.json")


def validate_bsd_research_state(state: Mapping[str, Any]) -> None:
    """Validate both the open rank target and its exact admitted successor."""
    schema = loads_strict_json_object(_SCHEMA.read_bytes())
    violations = _schema_violations(state, schema, schema, "$")
    if violations:
        location, message = violations[0]
        raise ValueError(f"BSD scientific state {location}: {message}")
    project = state["project"]
    if "admitted_result" in project and project["admitted_result"]["disposition"] != project["proof_status"]:
        raise ValueError("BSD proof status must equal the admitted result's disposition")
    target = state["target"]
    source_ids = [source["id"] for source in state["sources"]]
    if len(set(source_ids)) != len(source_ids) or target["source_ref"] not in source_ids:
        raise ValueError("BSD target citation must resolve to a uniquely identified source")


def load_bsd_preparation_source(repo_root: Path, *, source_commit: str) -> dict[str, str]:
    """Read the exact committed seed. This binding confers no runtime authority."""

    root = Path(repo_root).resolve()
    path = root / BSD_STATE_PATH
    if not isinstance(source_commit, str) or re.fullmatch(r"[0-9a-f]{40}", source_commit) is None:
        raise ValueError("BSD preparation needs the full lowercase Git commit ID")
    if not (root / ".git").exists() or path.resolve() != path:
        raise ValueError("BSD preparation needs the canonical file in its source checkout")
    git = ["git", "--no-replace-objects", "-C", str(root), "cat-file"]
    try:
        object_type = subprocess.run(
            [*git, "-t", source_commit], capture_output=True, check=True
        ).stdout
        if object_type != b"commit\n":
            raise ValueError("the BSD source identity must name a Git commit")
        committed = subprocess.run(
            [*git, "blob", f"{source_commit}:{BSD_STATE_PATH}"], capture_output=True, check=True
        ).stdout
        raw = path.read_bytes()
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ValueError("unable to read the committed BSD preparation source or its schema") from exc
    if raw != committed:
        raise ValueError("BSD preparation source differs from its named Git commit")
    try:
        state = loads_strict_json_object(raw)
    except (UnicodeError, ValueError, TypeError) as exc:
        raise ValueError("invalid strict JSON in the BSD preparation source") from exc
    validate_bsd_research_state(state)
    if state["project"]["proof_status"] != "incomplete":
        raise ValueError("a fresh BSD Mission preparation requires an open scientific target")
    target = state["target"]
    return {
        "canonical_state_path": BSD_STATE_PATH,
        "canonical_state_sha256": hashlib.sha256(raw).hexdigest(),
        "project_id": state["project"]["id"],
        "target_id": target["id"],
        "objective": target["objective"],
    }
