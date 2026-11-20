"""Prepare a fresh offline Mission foundation from its committed scientific target."""

from __future__ import annotations

import re
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Mapping

from .json_support import loads_strict_json_object
from .project_preparation import BSD_STATE_PATH, load_bsd_preparation_source
from .workspace_paths import WorkspacePaths


PROJECT_ID = "project.birch_swinnerton_dyer"
MISSION_ID = "mission.example.bsd.fixture1"
PREPARATION_SCHEMA = "mathematical_research.pending_mission.v1"


def validate_pending_mission(authority: Mapping[str, Any]) -> None:
    """Validate the stored preparation contract without conferring execution authority."""

    if (
        set(authority) != {
            "schema_version", "project_id", "mission_id", "target_id", "objective",
            "canonical_state_path", "canonical_state_sha256", "source_commit",
        }
        or authority["schema_version"] != PREPARATION_SCHEMA
        or authority["project_id"] != PROJECT_ID
        or authority["mission_id"] != MISSION_ID
        or authority["target_id"] != "claim.BSD-RANK"
        or authority["canonical_state_path"] != BSD_STATE_PATH
        or not isinstance(authority["objective"], str)
        or not authority["objective"].strip()
        or not isinstance(authority["source_commit"], str)
        or not re.fullmatch("[0-9a-f]{40}", authority["source_commit"])
        or not isinstance(authority["canonical_state_sha256"], str)
        or not re.fullmatch("[0-9a-f]{64}", authority["canonical_state_sha256"])
    ):
        raise ValueError("invalid pending BSD Mission binding")


def _binding(repo_root: Path, source_commit: str) -> dict[str, str]:
    source = load_bsd_preparation_source(repo_root, source_commit=source_commit)
    authority = dict(source, schema_version=PREPARATION_SCHEMA,
                     source_commit=source_commit, mission_id=MISSION_ID)
    validate_pending_mission(authority)
    return authority


def _paths(workspace_root: Path) -> WorkspacePaths:
    paths = WorkspacePaths.from_root(workspace_root)
    if any((parent / "workspace.sqlite3").exists() for parent in paths.root.parents):
        raise ValueError("an independent Mission cannot be nested in another Store")
    return paths


def inspect_preparation(
    workspace_root: Path, *, repo_root: Path, source_commit: str,
) -> dict[str, Any]:
    from .workspace_store import WorkspaceStore

    authority = _binding(repo_root, source_commit)
    paths = _paths(workspace_root)
    with WorkspaceStore.open_read_setup(
        paths, expected_project_id=PROJECT_ID, expected_canonical_authority=authority,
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
    workspace_root: Path, *, repo_root: Path, source_commit: str,
) -> dict[str, Any]:
    from .workspace_store import WorkspaceAlreadyInitializedError, WorkspaceStore

    authority = _binding(repo_root, source_commit)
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
                if _binding(repo_root, source_commit) != authority:
                    raise ValueError("scientific target changed during Mission preparation")

            try:
                WorkspaceStore._initialize_offline_store(
                    paths, project_id=PROJECT_ID, actor="operator.mission_preparation",
                    canonical_authority=authority, operating_mode="inactive_foundation",
                    root_digest_version=1, revalidate_authority=revalidate,
                    preparation_database=Path(scratch) / "workspace.sqlite3",
                )
            except (WorkspaceAlreadyInitializedError, FileExistsError):
                # A concurrent preparer may have published. Authenticate its result.
                if not paths.database.is_file():
                    raise
    return inspect_preparation(workspace_root, repo_root=repo_root, source_commit=source_commit)
