"""Prepare a fresh offline Mission foundation from its committed scientific target."""

from __future__ import annotations

import re
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Mapping

from .json_support import loads_strict_json_object
from .project_preparation import CHARTER_PATHS, load_project_preparation_source
from .scientific_target import BSD, COLLATZ, for_project
from .workspace_paths import WorkspacePaths


PROJECT_ID = BSD.project_id
MISSION_ID = "mission.bsd.autonomous.1"
CHARTER_MISSIONS = {
    BSD.project_id: MISSION_ID,
    COLLATZ.project_id: "mission.collatz.autonomous.1",
}
PREPARATION_SCHEMA = "mathematical_research.pending_mission.v1"


def validate_pending_mission(authority: Mapping[str, Any]) -> None:
    """Validate the stored preparation contract without conferring execution authority."""

    project = authority.get("project_id")
    if (
        set(authority) != {
            "schema_version", "project_id", "mission_id", "target_id", "objective",
            "canonical_state_path", "canonical_state_sha256", "source_commit",
        }
        or authority["schema_version"] != PREPARATION_SCHEMA
        or not isinstance(project, str) or project not in CHARTER_MISSIONS
        or authority["mission_id"] != CHARTER_MISSIONS[project]
        or authority["target_id"] != for_project(project).claim_id
        or authority["canonical_state_path"] != CHARTER_PATHS[project]
        or not isinstance(authority["objective"], str)
        or not authority["objective"].strip()
        or not isinstance(authority["source_commit"], str)
        or not re.fullmatch("[0-9a-f]{40}", authority["source_commit"])
        or not isinstance(authority["canonical_state_sha256"], str)
        or not re.fullmatch("[0-9a-f]{64}", authority["canonical_state_sha256"])
    ):
        raise ValueError("invalid pending scientific Mission binding")


def _binding(repo_root: Path, source_commit: str, project_id: str = PROJECT_ID) -> dict[str, str]:
    source = load_project_preparation_source(repo_root, source_commit=source_commit, target=for_project(project_id))
    authority = dict(source, schema_version=PREPARATION_SCHEMA,
                     source_commit=source_commit, mission_id=CHARTER_MISSIONS[project_id])
    validate_pending_mission(authority)
    return authority


def _paths(workspace_root: Path) -> WorkspacePaths:
    paths = WorkspacePaths.from_root(workspace_root)
    if any((parent / "workspace.sqlite3").exists() for parent in paths.root.parents):
        raise ValueError("an independent Mission cannot be nested in another Store")
    return paths


def inspect_preparation(
    workspace_root: Path, *, repo_root: Path, source_commit: str, project_id: str = PROJECT_ID,
) -> dict[str, Any]:
    from .workspace_store import WorkspaceStore

    authority = _binding(repo_root, source_commit, project_id)
    paths = _paths(workspace_root)
    with WorkspaceStore.open_read_setup(
        paths, expected_project_id=project_id, expected_canonical_authority=authority,
    ) as store:
        metadata = store.read_metadata()
        pending = loads_strict_json_object(metadata["canonical_authority_json"])
        return {
            "status": "prepared_inactive", "pending_mission": pending,
            "workspace_root": str(paths.root), "lifecycle": metadata["lifecycle"],
            "operating_mode": metadata["operating_mode"],
            "project_commit": metadata["current_project_commit"],
            "writer_epoch": metadata["current_writer_epoch"],
        }


def prepare_mission(
    workspace_root: Path, *, repo_root: Path, source_commit: str, project_id: str = PROJECT_ID,
) -> dict[str, Any]:
    from .workspace_store import WorkspaceAlreadyInitializedError, WorkspaceStore

    authority = _binding(repo_root, source_commit, project_id)
    paths = _paths(workspace_root)
    paths.root.mkdir(parents=True, exist_ok=True)
    paths = _paths(workspace_root)
    paths.revalidate_physical(require_root=True)
    if not paths.database.exists():
        # Do not adopt arbitrary directories as a fresh Store. Only native working
        # directories can be present after a prior interrupted preparation.
        owned = {paths.cas_sha256.parent, paths.staging, paths.recovery, paths.backups}
        foreign_entries = any(entry not in owned for entry in paths.root.iterdir())
        if foreign_entries and not paths.database.exists():
            raise ValueError("fresh Mission preparation needs a separate empty Store directory")
        paths.staging.mkdir(exist_ok=True)
        with TemporaryDirectory(prefix="mission-preparation-", dir=paths.staging) as scratch:
            def revalidate() -> None:
                if _binding(repo_root, source_commit, project_id) != authority:
                    raise ValueError("scientific target changed during Mission preparation")

            try:
                WorkspaceStore._initialize_offline_store(
                    paths, project_id=project_id, actor="operator.mission_preparation",
                    canonical_authority=authority, operating_mode="inactive_foundation",
                    root_digest_version=1, revalidate_authority=revalidate,
                    preparation_database=Path(scratch) / "workspace.sqlite3",
                )
            except (WorkspaceAlreadyInitializedError, FileExistsError):
                # A concurrent preparer may have published. Authenticate its result.
                if not paths.database.is_file():
                    raise
    return inspect_preparation(workspace_root, repo_root=repo_root, source_commit=source_commit, project_id=project_id)
