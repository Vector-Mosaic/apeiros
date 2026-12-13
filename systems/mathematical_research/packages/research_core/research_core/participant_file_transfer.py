"""Transfer exact files between private participant workspaces through Mission Capture custody."""
from __future__ import annotations

import hashlib
from contextlib import ExitStack
from functools import partial
import re
from typing import Any, Mapping

from .evidence_store import EvidenceStoreError, check_shared_file_prefix
from .json_support import canonical_json_bytes
from .mission_evidence import (
    RawCaptureArtifactFileInput, commit_raw_capture, prepare_raw_capture, read_raw_capture,
)
from .participant_authority import authority_actor
from .participant_file_workspace import (
    publish_workspace_files, seal_workspace_files, validate_file_paths, validate_relative_path,
)
from .participant_operations import participant_operation_scope
from .workspace_store import (
    RawCaptureArtifactUnavailableError, StaleCommandError, WorkspaceIntegrityError,
    canonical_raw_capture_id,
)


_BRIDGE = "participant_shared_files"
_FILE_ROLE = "participant_shared_file"


def _rejected(operation, code, message, **details):
    return {"operation": operation, "status": "rejected",
            "error": {"code": code, "message": message, **details}}


def _file_receipts(record, lengths):
    return [{"path": artifact.logical_name, "byte_length": lengths[artifact.ordinal],
             "sha256": artifact.blob_sha256,
             "artifact_handle": f"capture-artifact:{record.capture_id}#{artifact.ordinal}"}
            for artifact in record.artifacts]


def _observation_id(mission_id, operation_id):
    identity = hashlib.sha256(canonical_json_bytes({"mission_id": mission_id, "operation_id": operation_id})).hexdigest()
    return "participant-shared-files:" + identity


def _can_pack(facts):
    # As with ordinary attributed material, a preparing successor may contribute,
    # and a reviewer retains research access while its formal verdict stays personal.
    return facts["role"] != "closeout" and facts["work_disposition"] == "continue"


def validate_participant_file_capture(record, artifacts, facts):
    """Recheck the original request and active sharing rights in the committing transaction."""
    p = record["provenance"]
    if not _can_pack(facts):
        raise StaleCommandError("participant no longer has continuing research authority")
    keys = {"bridge", "operation_id", "participant_id", "execution_id", "native_thread_id",
            "paths", "assignment_id", "responsibility_id"}
    if (set(p) != keys or not isinstance(p["operation_id"], str) or not p["operation_id"].strip()
            or record.get("capture_kind") != "output" or record.get("executive_epoch_id") is not None
            or record.get("observation_id") != _observation_id(record["mission_id"], p["operation_id"])
            or not artifacts or any(a["role"] != _FILE_ROLE for a in artifacts)
            or validate_file_paths(p["paths"]) != [a["logical_name"] for a in artifacts]):
        raise WorkspaceIntegrityError("Participant file Capture differs from its exact source request.")


def _original_pack(service, capture_id, provenance):
    """Resolve an existing exact receipt before touching disposable producer files."""
    try:
        record = read_raw_capture(service._store, capture_id=capture_id)
    except StaleCommandError:
        return None
    if (record.mission_id != service._mission_id or
            canonical_json_bytes(record.provenance) != canonical_json_bytes(provenance)):
        return _rejected("pack_files", "operation_conflict",
                         "This operation already captured a different request or participant.")
    try:
        lengths = [service._store.read_raw_capture_artifact_binding(cas=service._cas,
                   mission_id=service._mission_id, capture_id=capture_id,
                   artifact_ordinal=a.ordinal)["byte_length"] for a in record.artifacts]
    except RawCaptureArtifactUnavailableError as exc:
        return _rejected("pack_files", "capture_unavailable",
            "The original Capture exists but its artifact is unavailable.",
            capture_handle="capture:" + capture_id, disposition=exc.disposition)
    return {"operation": "pack_files", "status": "packed", "capture_handle": "capture:" + capture_id,
            "files": _file_receipts(record, lengths)}


def _pack(service, binding, workspace_root, operation_id, paths, admit_pack):
    observation_id = _observation_id(service._mission_id, operation_id)
    capture_id = canonical_raw_capture_id(project_id=service.project_id,
        capture_kind="output", observation_id=observation_id)
    with service._store.direct_recovery_read_scope():
        try:
            authority = service._participant_authority_in_snapshot(binding)
        except ValueError as exc:
            return _rejected("pack_files", getattr(exc, "code", "invalid_request"), str(exc))
        if not _can_pack(authority.material["authorization"]):
            return _rejected("pack_files", "permission_denied", "Packing requires an active research assignment.")
        provenance = {"bridge": _BRIDGE, "operation_id": operation_id, **dict(authority.binding),
                      "paths": paths, "assignment_id": authority.assignment_id,
                      "responsibility_id": authority.responsibility_id}
        prior_result = _original_pack(service, capture_id, provenance)
        if prior_result is not None:
            return prior_result

    # Never wait for a writer with a database snapshot pinned. Only the private
    # files (in request order, with exact byte lengths and digests) survive.
    with ExitStack() as staging:
        try:
            files = staging.enter_context(seal_workspace_files(
                workspace_root, paths, check_prefix=check_shared_file_prefix))
        except (ValueError, OSError) as exc:
            missing = getattr(exc, "filename", None)
            return _rejected("pack_files", "source_unavailable", str(exc),
                **({"path": missing} if missing in paths else {"paths": paths}))
        digests = [digest for _, _, _, digest in files]

        def prepare(inventory):
            artifacts = []
            for path, sealed, size, digest in files:
                prior = inventory.get(digest)
                if prior is not None and not prior.ordinary_available:
                    return None, _rejected("pack_files", "source_unavailable",
                                          "These bytes are unavailable in shared custody.", path=path)
                artifacts.append(RawCaptureArtifactFileInput(role=_FILE_ROLE, logical_name=path,
                    source_path=sealed, byte_length=size, sha256=digest,
                    media_type=prior.media_type if prior else "application/octet-stream",
                    encoding=prior.encoding if prior else None))
            return prepare_raw_capture(service._store, mission_id=service._mission_id,
                executive_epoch_id=None, capture_kind="output", observation_id=observation_id,
                assignment_id=authority.assignment_id or authority.native_thread_id,
                provenance=provenance, artifacts=artifacts, cas=service._cas), None

        # Perform the independent exact-file verification before entering the
        # writer queue. Preparation never installs bytes or takes a writer lease.
        with service._store.direct_recovery_read_scope():
            inventory = service._store.read_capture_blob_inventory(digests)
            record, rejection = prepare(inventory)
            if rejection is not None:
                return rejection

        # Re-read mutable authorization and byte dispositions under admission.
        # A competing commit of the same original wins. A replacement assignment
        # cannot adopt a previous participant's prepared bytes. Store repeats
        # effect authorization inside the sole publishing transaction.
        if admit_pack is not None:
            if admit_pack() is not True:
                return _rejected("pack_files", "writer_admission_denied", "No file Capture was published.")
            with service._store.direct_recovery_read_scope():
                try:
                    current = service._participant_authority_in_snapshot(binding)
                except ValueError:
                    return _rejected("pack_files", "permission_denied", "The research assignment changed.")
                if (not _can_pack(current.material["authorization"])
                        or current.assignment_id != authority.assignment_id
                        or current.responsibility_id != authority.responsibility_id
                        or current.binding != authority.binding
                        or current.root_identity != authority.root_identity
                        or current.canonical_authority_digest != authority.canonical_authority_digest):
                    return _rejected("pack_files", "permission_denied", "The research assignment changed.")
                authority = current
                prior_result = _original_pack(service, capture_id, provenance)
                if prior_result is not None:
                    return prior_result
                fresh = service._store.read_capture_blob_inventory(digests)
                if fresh != inventory:
                    record, rejection = prepare(fresh)
                    if rejection is not None:
                        return rejection

        with participant_operation_scope(mission_id=service._mission_id, operation_id=operation_id,
                binding=authority.binding, request={"operation": "pack_files", "input": {"paths": paths}}):
            commit_raw_capture(service._store, cas=service._cas, record=record,
                lease=service._writer_lease(), actor=authority_actor(authority), participant_authority=authority)
    return {"operation": "pack_files", "status": "packed", "capture_handle": "capture:" + capture_id,
            "files": _file_receipts(record, [size for _, _, size, _ in files])}


def _unpack(service, binding, workspace_root, handle, destination):
    capture_id = handle.removeprefix("capture:")
    try:
        with service._store.direct_recovery_read_scope():
            authority = service._participant_authority_in_snapshot(binding)
            if authority.role == "closeout":
                return _rejected("unpack_files", "permission_denied", "This role has no file handoff.")
            record = read_raw_capture(service._store, capture_id=capture_id)
            if record.mission_id != service._mission_id or record.provenance.get("bridge") != _BRIDGE:
                return _rejected("unpack_files", "capture_not_shared",
                                 "This is not a shared file Capture in this Mission.")
            paths = validate_file_paths([a.logical_name for a in record.artifacts])
            if (not paths or tuple(paths) != tuple(record.provenance["paths"]) or
                    any(a.role != _FILE_ROLE for a in record.artifacts)):
                raise WorkspaceIntegrityError("Shared Capture inventory differs from its original file request.")
            files = []
            for a in record.artifacts:
                location = {"cas": service._cas, "mission_id": service._mission_id, "capture_id": capture_id,
                            "artifact_ordinal": a.ordinal}
                metadata = service._store.read_raw_capture_artifact_binding(**location)
                copy_to = partial(service._store.copy_raw_capture_artifact, **location)
                files.append((a.logical_name, metadata["byte_length"], a.blob_sha256, copy_to))
            try:
                publish_workspace_files(workspace_root, destination, files)
            except (ValueError, OSError) as exc:
                return _rejected("unpack_files", "destination_unavailable", str(exc), destination=destination)
    except StaleCommandError:
        return _rejected("unpack_files", "capture_unavailable", "Shared Capture unavailable in this Mission.")
    except RawCaptureArtifactUnavailableError as exc:
        return _rejected("unpack_files", "capture_unavailable", "The shared artifact is unavailable.",
                         path=record.artifacts[exc.artifact_ordinal].logical_name, disposition=exc.disposition)
    except WorkspaceIntegrityError as exc:
        return _rejected("unpack_files", "capture_integrity_error", str(exc))
    return {"operation": "unpack_files", "status": "unpacked", "capture_handle": handle,
            "destination": destination, "workspace_status": "present_verified",
            "files": _file_receipts(record, [size for _, size, _, _ in files])}


def share_participant_files(service, request: Mapping[str, Any], *, binding, workspace_root, operation_id,
                            admit_pack=None):
    operation = request.get("operation") if isinstance(request, Mapping) else None
    if operation == "unpack_files" and set(request) == {"operation", "capture_handle", "destination"}:
        handle = request["capture_handle"]
        try:
            destination = validate_relative_path(request["destination"])
            if not isinstance(handle, str) or not re.fullmatch(r"capture:raw-capture:[0-9a-f]{48}", handle):
                raise ValueError("expected an exact shared Capture handle")
            return _unpack(service, binding, workspace_root, handle, destination)
        except ValueError as exc:
            return _rejected(operation, getattr(exc, "code", "invalid_request"), str(exc))
    if operation == "pack_files" and set(request) == {"operation", "paths"}:
        try:
            paths = validate_file_paths(request["paths"])
            if not paths:
                raise ValueError("pack_files needs at least one file")
        except ValueError as exc:
            return _rejected(operation, getattr(exc, "code", "invalid_request"), str(exc))
        try:
            return _pack(service, binding, workspace_root, operation_id, paths, admit_pack)
        except EvidenceStoreError as exc:
            if exc.code not in {"unsafe_logical_path", "archive_payload_forbidden"}:
                raise
            return _rejected("pack_files", exc.code, str(exc), paths=paths)
    return _rejected(operation, "invalid_request", "Expected pack_files with paths or unpack_files with a Capture and destination.")
