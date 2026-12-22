"""Read the committed scientific seed of a prepared, inactive Mission."""
from __future__ import annotations

import hashlib
from pathlib import Path

from .json_support import canonical_json_bytes, loads_strict_json_object
from .mission_preparation import _binding, validate_pending_mission
from .workspace_paths import WorkspacePaths
from .workspace_store import WorkspaceIntegrityError, WorkspaceStore


class PreparedDiscoveryReader:
    """The preparation has a canonical target and no Mission participants or owners."""

    def __init__(self, workspace_root: Path, project_id: str, mission_id: str, *, canonical_root: Path,
                 expected_commit: str | None = None):
        if not canonical_root.is_absolute() or canonical_root != canonical_root.resolve(strict=True):
            raise ValueError("prepared Discovery needs its exact absolute canonical source checkout")
        self._store = WorkspaceStore.open(WorkspacePaths.from_root(workspace_root), expected_project_id=project_id)
        self.project_id = project_id
        self._mission_id = mission_id
        self._canonical_root = canonical_root
        authority, _ = self.canonical_state()
        if expected_commit is not None and authority["source_commit"] != expected_commit:
            raise WorkspaceIntegrityError("prepared Discovery was opened with a different scientific commit")

    def canonical_state(self):
        metadata = self._store.read_metadata()
        authority = loads_strict_json_object(metadata["canonical_authority_json"])
        validate_pending_mission(authority)
        if (metadata["operating_mode"] != "inactive_foundation" or metadata["lifecycle"] != "offline"
            or metadata["current_project_commit"] != 0 or metadata["current_writer_epoch"] is not None
            or authority["project_id"] != self.project_id or authority["mission_id"] != self._mission_id
            or _binding(self._canonical_root, authority["source_commit"], self.project_id) != authority):
            raise WorkspaceIntegrityError("prepared Discovery differs from its enrolled scientific source or Store")
        # Recheck the bytes actually parsed, including replacement after the
        # project's Git/source/schema validation.
        raw = (self._canonical_root / authority["canonical_state_path"]).read_bytes()
        if hashlib.sha256(raw).hexdigest() != authority["canonical_state_sha256"]:
            raise WorkspaceIntegrityError("prepared Discovery source changed")
        return authority, loads_strict_json_object(raw)

    def read(self, selection, *, collection=None, continuation=None):
        """Operator reads retain their exact source and index across CLI invocations."""
        from .mission_discovery import retrieve
        from .mission_operation_contract import validate_research_read_request

        validate_research_read_request({"mode": "retrieve", "selection": selection})
        if selection["mode"] not in ("discover", "source_read", "discovery_status") or "cursor" in selection:
            raise ValueError("select discover, source_read or discovery_status; pass its separate operator continuation")
        if collection is None:
            collection = selection.get("collection", "project")
        elif "collection" in selection and selection["collection"] != collection:
            raise ValueError("the prepared Discovery selection and operator collection differ")
        if collection not in ("project", "shared-library", "mission-archive"):
            raise ValueError("unknown prepared Discovery collection")
        with self._store.direct_recovery_read_scope():
            cut = self._store.read_observation_cut()
            # An operator can select query positions, but may not accidentally
            # join pages from independent queries or scientific/library cuts.
            binding = {"root_identity": cut["root_identity"], "scientific_authority": cut["canonical_authority_digest"],
                       "collection": collection, "selection_sha256": hashlib.sha256(canonical_json_bytes(selection)).hexdigest()}
            position = None
            if continuation is not None:
                if (set(continuation) != {"binding", "position"} or continuation["binding"] != binding
                    or not isinstance(continuation["position"], dict) or selection["mode"] != "discover"):
                    raise ValueError("prepared Discovery continuation belongs to a different selection or source")
                position = continuation["position"]
            result, following = retrieve(self, {**selection, "collection": collection},
                                         cut=cut["project_commit"], position=position)
            return {"collection": collection, "mission_id": self._mission_id, "project_id": self.project_id,
                    "root_identity": cut["root_identity"], "result": result,
                    "continuation": None if following is None else {"binding": binding, "position": following}}
