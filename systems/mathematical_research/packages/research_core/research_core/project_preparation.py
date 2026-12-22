"""Read an open scientific objective for inactive Mission preparation."""

from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path
from typing import Any, Mapping

from .json_support import loads_strict_json_object
from .scientific_target import BSD, COLLATZ, ScientificTarget
from .validator import STATE_SCHEMA_PATH, _schema_violations


BSD_STATE_PATH = "systems/mathematical_research/projects/birch_swinnerton_dyer/research_state.json"
CHARTER_PATHS = {
    BSD.project_id: BSD_STATE_PATH,
    COLLATZ.project_id: "systems/mathematical_research/projects/collatz/research_state.json",
}
_SCHEMA = STATE_SCHEMA_PATH.with_name("scientific_project_charter.v1.schema.json")


def validate_project_research_state(state: Mapping[str, Any], target: ScientificTarget) -> None:
    """Validate the charter at this exact project's open or admitted state."""
    schema = loads_strict_json_object(_SCHEMA.read_bytes())
    violations = _schema_violations(state, schema, schema, "$")
    if violations:
        location, message = violations[0]
        raise ValueError(f"{target.short_name} scientific state {location}: {message}")
    project = state["project"]
    if project["id"] != target.project_id:
        raise ValueError("scientific charter belongs to a different project")
    if "admitted_result" in project and project["admitted_result"]["disposition"] != project["proof_status"]:
        raise ValueError("project proof status must equal the admitted result's disposition")
    source_ids = [source["id"] for source in state["sources"]]
    if len(set(source_ids)) != len(source_ids) or state["target"]["source_ref"] not in source_ids:
        raise ValueError("project target citation must resolve to a uniquely identified source")


def validate_bsd_research_state(state: Mapping[str, Any]) -> None:
    validate_project_research_state(state, BSD)


def load_project_preparation_source(repo_root: Path, *, source_commit: str, target: ScientificTarget) -> dict[str, str]:
    """Read the exact committed seed. This binding confers no runtime authority."""

    root = Path(repo_root).resolve()
    state_path = CHARTER_PATHS[target.project_id]
    path = root / state_path
    if not isinstance(source_commit, str) or re.fullmatch(r"[0-9a-f]{40}", source_commit) is None:
        raise ValueError("project preparation needs the full lowercase Git commit ID")
    if not (root / ".git").exists() or path.resolve() != path:
        raise ValueError("project preparation needs the canonical file in its source checkout")
    git = ["git", "--no-replace-objects", "-C", str(root), "cat-file"]
    try:
        object_type = subprocess.run(
            [*git, "-t", source_commit], capture_output=True, check=True
        ).stdout
        if object_type != b"commit\n":
            raise ValueError("the project source identity must name a Git commit")
        committed = subprocess.run(
            [*git, "blob", f"{source_commit}:{state_path}"], capture_output=True, check=True
        ).stdout
        raw = path.read_bytes()
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ValueError("unable to read the committed project preparation source or its schema") from exc
    if raw != committed:
        raise ValueError("project preparation source differs from its named Git commit")
    try:
        state = loads_strict_json_object(raw)
    except (UnicodeError, ValueError, TypeError) as exc:
        raise ValueError("invalid strict JSON in the project preparation source") from exc
    validate_project_research_state(state, target)
    if state["project"]["proof_status"] != "incomplete":
        raise ValueError("a fresh Mission preparation requires an open scientific target")
    charter = state["target"]
    return {
        "canonical_state_path": state_path,
        "canonical_state_sha256": hashlib.sha256(raw).hexdigest(),
        "project_id": state["project"]["id"],
        "target_id": charter["id"],
        "objective": charter["objective"],
    }


def load_bsd_preparation_source(repo_root: Path, *, source_commit: str) -> dict[str, str]:
    return load_project_preparation_source(repo_root, source_commit=source_commit, target=BSD)
