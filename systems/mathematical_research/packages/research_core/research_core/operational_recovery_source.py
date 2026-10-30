"""One operator-demanded recovery cut, independent of scientific succession.

The Host invokes this owner through its shared mutation admission. The anchored
source callback releases that admission only after the original cut is pinned
and writer custody has been restored. Bulk copying uses the existing source
lease and finalizer. This owner never launches a backup or changes its schedule.
"""
from __future__ import annotations

import os
import re
import stat
import uuid
from pathlib import Path
from typing import Any, Mapping

from .json_support import canonical_json_bytes, loads_strict_json_object
from .workspace_operation_lease import KernelLeaseError, acquire_kernel_lease

_SCHEMA = "mathematical_research.recovery_source_operation.v1"
_STATE_NAME = "recovery-source-operation.json"
_MAX_STATE_BYTES = 32768
_CUT_FIELDS = {"project_commit", "root_digest", "canonical_authority_digest", "source_root_identity"}
_TERMINAL = {"published", "source_available", "no_newer_cut", "safe_skip", "unsafe_failure"}


class RecoverySourceOperationError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _digest(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def validate_recovery_cut(value: Any) -> dict[str, Any]:
    if (not isinstance(value, Mapping) or set(value) != _CUT_FIELDS
            or type(value["project_commit"]) is not int or value["project_commit"] < 0
            or any(not _digest(value[name]) for name in _CUT_FIELDS - {"project_commit"})):
        raise RecoverySourceOperationError("recovery_source_request_invalid", "invalid exact recovery cut")
    return dict(value)


def _request(interface, request: Mapping[str, Any]) -> dict[str, Any]:
    fields = {"operation_id", "mission_id", "expected_release_sha", "expected_workspace_root_identity",
              "protected_cut", "protected_position"}
    if (not isinstance(request, Mapping) or set(request) != fields
            or not isinstance(request["operation_id"], str)
            or re.fullmatch(r"[0-9a-f]{32}", request["operation_id"]) is None
            or request["mission_id"] != interface._mission_id
            or not isinstance(request["expected_release_sha"], str)
            or re.fullmatch(r"[0-9a-f]{40}", request["expected_release_sha"]) is None
            or request["expected_workspace_root_identity"] != interface._store.paths.root_identity):
        raise RecoverySourceOperationError("recovery_source_request_invalid", "source demand has another owner or invalid binding")
    result = dict(request)
    if result["protected_cut"] is not None:
        result["protected_cut"] = validate_recovery_cut(result["protected_cut"])
        if result["protected_cut"]["source_root_identity"] != request["expected_workspace_root_identity"]:
            raise RecoverySourceOperationError("recovery_source_request_invalid", "protected cut belongs to another workspace")
    position = result["protected_position"]
    position_fields = _CUT_FIELDS - {"canonical_authority_digest"}
    if position is not None:
        if (not isinstance(position, Mapping) or set(position) != position_fields
                or type(position["project_commit"]) is not int or position["project_commit"] < 0
                or not _digest(position["root_digest"])
                or position["source_root_identity"] != request["expected_workspace_root_identity"]):
            raise RecoverySourceOperationError("recovery_source_request_invalid", "invalid protected historical position")
        result["protected_position"] = dict(position)
        if result["protected_cut"] is not None and any(
                result["protected_cut"][key] != position[key] for key in position_fields):
            raise RecoverySourceOperationError("recovery_source_request_invalid", "protected cut and historical position disagree")
    return result


def _protected_cut(store, request, current):
    """Authenticate old receipts without inventing their missing authority field."""
    asserted = request["protected_cut"]
    position = request["protected_position"] or asserted
    if position is None:
        return None
    if position["project_commit"] > current["project_commit"]:
        raise RecoverySourceOperationError("recovery_source_protected_cut_conflict", "protected position is ahead of current work")
    if position["project_commit"] == current["project_commit"]:
        actual = current
    else:
        from .workspace_store import _validated_commit_envelope
        with store.snapshot_connection() as connection:
            _validated_commit_envelope(connection, project_id=store.project_id,
                                       commit_no=position["project_commit"])
            row = connection.execute(
                "SELECT root_digest,canonical_authority_digest FROM project_commit WHERE commit_no=?",
                (position["project_commit"],)).fetchone()
            if row is None:
                raise RecoverySourceOperationError("recovery_source_protected_cut_conflict", "protected historical commit is absent")
            actual = {"project_commit": position["project_commit"], "root_digest": str(row["root_digest"]),
                      "canonical_authority_digest": str(row["canonical_authority_digest"]),
                      "source_root_identity": current["source_root_identity"]}
    if (any(actual[key] != position[key] for key in _CUT_FIELDS - {"canonical_authority_digest"})
            or (asserted is not None and actual != asserted)):
        raise RecoverySourceOperationError("recovery_source_protected_cut_conflict", "protected receipt differs from its authenticated historical cut")
    return dict(actual)


def _read_state(store) -> dict[str, Any] | None:
    path = store.paths.recovery / _STATE_NAME
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return None
    try:
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                or before.st_size > _MAX_STATE_BYTES):
            raise RecoverySourceOperationError("recovery_source_state_invalid", "source operation state is not a bounded plain file")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(_MAX_STATE_BYTES + 1)
        after = os.fstat(fd)
        if ((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
            raise RecoverySourceOperationError("recovery_source_state_invalid", "source operation state changed during read")
        state = loads_strict_json_object(raw)
        fields = {"schema_version", "request", "recovery_cut", "phase", "result"}
        extended = fields | {"original_writer", "publication_ready"}
        if (set(state) not in (fields, extended, extended | {"reconciliation_result"})
                or state["schema_version"] != _SCHEMA
                or state["phase"] not in {"admitted", "acquired", "terminal"}
                or not isinstance(state["request"], dict)):
            raise RecoverySourceOperationError("recovery_source_state_invalid", "source operation state has invalid shape")
        validate_recovery_cut(state["recovery_cut"])
        if state["recovery_cut"]["source_root_identity"] != store.paths.root_identity:
            raise RecoverySourceOperationError("recovery_source_state_invalid", "source operation state belongs to another workspace")
        if state["phase"] == "terminal":
            result = state["result"]
            if (not isinstance(result, dict) or result.get("status") not in _TERMINAL
                    or result.get("operation_id") != state["request"].get("operation_id")
                    or result.get("recovery_cut") != state["recovery_cut"]):
                raise RecoverySourceOperationError("recovery_source_state_invalid", "source operation terminal is not its original result")
        elif state["result"] is not None:
            raise RecoverySourceOperationError("recovery_source_state_invalid", "pending source operation has a terminal result")
        if "original_writer" in state:
            _validate_original_writer(state["original_writer"], store.project_id)
            if state["publication_ready"] is not None:
                _publication_proof(state["publication_ready"], state)
        if "reconciliation_result" in state:
            reconciled = state["reconciliation_result"]
            if (state["phase"] != "terminal" or state["result"].get("status") != "unsafe_failure"
                    or not isinstance(reconciled, dict) or reconciled.get("status") not in {"published", "safe_skip"}
                    or reconciled.get("operation_id") != state["request"].get("operation_id")
                    or reconciled.get("recovery_cut") != state["recovery_cut"]
                    or reconciled.get("failure", {}).get("original_failure") != state["result"].get("failure")):
                raise RecoverySourceOperationError("recovery_source_state_invalid", "source reconciliation does not preserve its original failure")
        return state
    finally:
        os.close(fd)


def _save_state(store, state: Mapping[str, Any]) -> None:
    data = canonical_json_bytes(state)
    if len(data) > _MAX_STATE_BYTES:
        raise RecoverySourceOperationError("recovery_source_state_invalid", "source operation state exceeds its bound")
    parent = store.paths.recovery
    target = parent / _STATE_NAME
    temporary = parent / (".recovery-source-operation-" + uuid.uuid4().hex + ".tmp")
    fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
    identity = os.fstat(fd)
    try:
        with os.fdopen(fd, "wb", closefd=False) as stream:
            stream.write(data)
            stream.flush()
            os.fsync(fd)
        if target.exists() or target.is_symlink():
            store._require_plain_checkpoint_source_file(target)
        os.replace(temporary, target)
        store._fsync_checkpoint_source_directory(parent)
    finally:
        os.close(fd)
        if temporary.exists() or temporary.is_symlink():
            actual = os.lstat(temporary)
            if (actual.st_dev, actual.st_ino) == (identity.st_dev, identity.st_ino):
                temporary.unlink()


def read_recovery_source(interface, request: Mapping[str, Any]) -> Mapping[str, Any]:
    """Read the original demand only; a pending result never authorizes a retry."""
    parsed = _request(interface, request)
    store = interface._store
    store.paths.revalidate_physical(require_root=True, require_database=True)
    state = _read_state(store)
    if state is None or state["request"]["operation_id"] != parsed["operation_id"]:
        raise RecoverySourceOperationError("recovery_source_operation_absent", "exact source operation is not retained here")
    if state["request"] != parsed:
        raise RecoverySourceOperationError("recovery_source_request_conflict", "source operation ID has another original request")
    if state["phase"] == "terminal":
        return state["result"]
    return {"operation_id": parsed["operation_id"], "status": "outcome_unresolved",
            "recovery_cut": state["recovery_cut"], "phase": state["phase"]}


def _validate_original_writer(value, project_id):
    from .workspace_store import _WRITER_DIGEST_COLUMNS, _writer_digest
    if (not isinstance(value, dict) or set(value) != set(_WRITER_DIGEST_COLUMNS) | {"row_digest"}
            or type(value["epoch"]) is not int or value["epoch"] < 1
            or value["project_id"] != project_id or value["lifecycle"] != "active"
            or value["closed_at"] is not None or not isinstance(value["owner"], str)
            or not value["owner"] or _writer_digest(value) != value["row_digest"]):
        raise RecoverySourceOperationError("recovery_source_state_invalid", "original source writer is not authenticated")
    return value


def _record_original_writer(interface, lease, cut):
    """Retain the actual pre-effect row, not a caller-supplied writer identity."""
    from .workspace_store import _WRITER_DIGEST_COLUMNS, _expected_state
    store = interface._store
    with store.snapshot_connection() as connection:
        store._assert_writer(connection, lease)
        _expected_state(store._metadata(connection),
            expected_project_commit=cut["project_commit"], expected_root_digest=cut["root_digest"],
            expected_canonical_authority_digest=cut["canonical_authority_digest"])
        row = connection.execute("SELECT * FROM writer_epoch WHERE epoch=?", (lease.epoch,)).fetchone()
        if row is None:
            raise RecoverySourceOperationError("recovery_source_state_invalid", "original writer row is absent")
        value = {key: row[key] for key in (*_WRITER_DIGEST_COLUMNS, "row_digest")}
    return dict(_validate_original_writer(value, store.project_id))


def _pin(value, *, nullable=False):
    if nullable and value is None:
        return None
    if (not isinstance(value, (list, tuple)) or len(value) != 7
            or any(type(part) is not int or part < 0 for part in value)
            or not stat.S_ISREG(value[5]) or value[6] != 1):
        raise RecoverySourceOperationError("recovery_source_state_invalid", "publication file pin is invalid")
    return tuple(value)


def _publication_proof(value, state):
    from .workspace_recovery import CheckpointSourceBinding
    if not isinstance(value, dict) or set(value) != {
            "source_binding", "stage_identity", "stage_pin", "old_latest_pin"}:
        raise RecoverySourceOperationError("recovery_source_state_invalid", "publication proof has an invalid shape")
    source = CheckpointSourceBinding.from_payload(value["source_binding"])
    pin = _pin(value["stage_pin"])
    _pin(value["old_latest_pin"], nullable=True)
    if (source.source_kind != "recovery" or source.recovery_cut != state["recovery_cut"]
            or source.mission_id != state["request"]["mission_id"]
            or source.project_id != state["original_writer"]["project_id"]
            or source.prior_writer_epoch != state["original_writer"]["epoch"]
            or source.prior_writer_owner != state["original_writer"]["owner"]
            or value["stage_identity"] != list(pin[:2])
            or pin[2] != source.database_length or stat.S_IMODE(pin[5]) != 0o400):
        raise RecoverySourceOperationError("recovery_source_state_invalid", "publication proof differs from the original cut or writer")
    return source


def _reconcile_writer(interface, state):
    """Recover only the source operation's exact original writer transition."""
    from .workspace_store import _WRITER_DIGEST_COLUMNS, _writer_digest, _validated_writer_epoch_tail
    store = interface._store
    original = _validate_original_writer(state.get("original_writer"), store.project_id)
    from .workspace_paths import attest_current_principal, stable_principal_owner_binding
    if stable_principal_owner_binding(attest_current_principal()) != original["owner"]:
        raise RecoverySourceOperationError("recovery_source_reconciliation_unverified", "reconciliation principal differs from the original writer")
    cut = state["recovery_cut"]
    basis = "operational recovery source " + state["request"]["operation_id"]

    def inspect():
        with store.snapshot_connection() as connection:
            metadata = dict(store._metadata(connection))
            store._verify_current_generation_if_required(connection, metadata)
            current_cut = {"project_commit": int(metadata["current_project_commit"]),
                "root_digest": str(metadata["current_root_digest"]),
                "canonical_authority_digest": str(metadata["canonical_authority_digest"]),
                "source_root_identity": str(metadata["root_identity"])}
            _protected_cut(store, {"protected_cut": cut, "protected_position": None}, current_cut)
            row = connection.execute("SELECT * FROM writer_epoch WHERE epoch=?", (original["epoch"],)).fetchone()
            tail = _validated_writer_epoch_tail(connection, project_id=store.project_id)
            immutable = set(_WRITER_DIGEST_COLUMNS) - {"lifecycle", "closed_at"}
            if (row is None or tail is None or any(row[key] != original[key] for key in immutable)
                    or _writer_digest(row) != row["row_digest"]):
                raise RecoverySourceOperationError("recovery_source_reconciliation_unverified", "original writer history changed")
            if row["lifecycle"] == "active":
                if (dict(row) != original or tail["epoch"] != original["epoch"]
                        or metadata["current_writer_epoch"] != original["epoch"]
                        or metadata["lifecycle"] != "active"):
                    raise RecoverySourceOperationError("recovery_source_reconciliation_unverified", "original writer is not current")
            elif row["lifecycle"] == "quiesced" and row["closed_at"] is not None:
                if tail["epoch"] == original["epoch"]:
                    if (metadata["current_writer_epoch"] is not None or metadata["lifecycle"] != "quiesced"
                            or current_cut != cut):
                        raise RecoverySourceOperationError("recovery_source_reconciliation_unverified", "released source writer no longer has its exact cut")
                    return True
                successor = connection.execute("SELECT * FROM writer_epoch WHERE epoch=?", (original["epoch"] + 1,)).fetchone()
                if (successor is None or _writer_digest(successor) != successor["row_digest"]
                        or successor["owner"] != original["owner"]
                        or successor["project_id"] != store.project_id
                        or successor["predecessor_epoch"] != original["epoch"]
                        or successor["creation_basis"] != basis
                        or successor["takeover_evidence_json"] is not None):
                    raise RecoverySourceOperationError("recovery_source_reconciliation_unverified", "source successor is not the original transition")
                if metadata["lifecycle"] != "active" or metadata["current_writer_epoch"] != tail["epoch"]:
                    raise RecoverySourceOperationError("recovery_source_reconciliation_unverified", "source successor has no current active writer")
            else:
                raise RecoverySourceOperationError("recovery_source_reconciliation_unverified", "source writer has another lifecycle")
        return False

    if inspect():
        # The source lease excludes all other writer transitions. This is one
        # exact recovery claim, never another snapshot/copy or a takeover.
        try:
            store._claim_writer_without_checkpoint_source_lock(owner=original["owner"],
                creation_basis=basis, expected_project_commit=cut["project_commit"],
                expected_root_digest=cut["root_digest"],
                expected_canonical_authority_digest=cut["canonical_authority_digest"],
                expected_current_epoch=None)
        except Exception:
            # An ambiguous commit may have succeeded. Inspect, never claim twice.
            if inspect():
                raise
    if inspect():
        raise RecoverySourceOperationError("recovery_source_reconciliation_unverified", "source writer recovery did not establish its successor")
    lease = interface._writer_lease()
    if lease.owner != original["owner"]:
        raise RecoverySourceOperationError("recovery_source_reconciliation_unverified", "current principal differs from the original writer")
    return lease


def _source_at_proven_path(store, path, proof, state, *, renamed):
    source = _publication_proof(proof, state)
    expected = _pin(proof["stage_pin"])
    before = store._checkpoint_source_pin(path)
    compared = (0, 1, 2, 3, 5, 6) if renamed else tuple(range(7))
    if any(before[index] != expected[index] for index in compared):
        raise RecoverySourceOperationError("recovery_source_reconciliation_unverified", "protected source changed after its verified readback")
    metadata = store._checkpoint_source_metadata_from_file(path, state="latest_unclaimed",
        mission_id=state["request"]["mission_id"], claim_id=None)
    bound = metadata.bind_database_digest(source.database_sha256)
    if bound.source_binding_payload() != proof["source_binding"] or store._checkpoint_source_pin(path) != before:
        raise RecoverySourceOperationError("recovery_source_reconciliation_unverified", "protected source metadata differs from its verified original")
    store._require_checkpoint_source_safe_in_live_store(bound)
    return bound


def _cleanup_original_scratch(store, state):
    from .checkpoint_source_snapshot import AnchoredSource, _INTENT_NAME
    intent = store.paths.recovery / _INTENT_NAME
    if intent.exists() or intent.is_symlink():
        store._require_plain_checkpoint_source_file(intent)
        with intent.open("rb") as stream:
            raw = stream.read(_MAX_STATE_BYTES + 1)
        value = loads_strict_json_object(raw)
        if (value.get("project_id") != store.project_id
                or value.get("source_root_identity") != state["recovery_cut"]["source_root_identity"]
                or value.get("project_commit") != state["recovery_cut"]["project_commit"]
                or value.get("root_digest") != state["recovery_cut"]["root_digest"]
                or value.get("canonical_authority_digest") != state["recovery_cut"]["canonical_authority_digest"]
                or value.get("prior_writer_epoch") != state["original_writer"]["epoch"]):
            raise RecoverySourceOperationError("recovery_source_reconciliation_unverified", "unpublished source scratch belongs to another operation")
    cut = state["recovery_cut"]
    image = AnchoredSource(store, mission_id=state["request"]["mission_id"],
        checkpoint_id=None, checkpoint_sha256=None, source_kind="recovery",
        expected_project_commit=cut["project_commit"], expected_root_digest=cut["root_digest"],
        expected_canonical_authority_digest=cut["canonical_authority_digest"])
    image._discard_abandoned()


def _reconcile_not_admitted(interface, parsed, previous):
    """Close a Host original that never crossed Core's durable admission.

    The Host serializes original source requests and forbids a later request
    while an earlier one is unresolved. Under both source exclusions, Core's
    absent/different safe terminal can therefore establish non-admission only
    with intact current writer custody and no contradictory source transition.
    This does not create a cut or authorize another attempt of this operation.
    """
    from .checkpoint_source_snapshot import _INTENT_NAME, _INTENT_STAGE_NAME, _WITNESS_NAME
    from .workspace_store import _CHECKPOINT_SOURCE_STAGE, _validated_writer_epoch_tail, _writer_digest
    store = interface._store
    if previous is not None:
        _request(interface, previous["request"])
        if (previous["phase"] != "terminal"
                or previous["result"]["status"] == "unsafe_failure" and "reconciliation_result" not in previous):
            raise RecoverySourceOperationError("recovery_source_outcome_unresolved", "another original source operation remains unresolved")
    for name in (_CHECKPOINT_SOURCE_STAGE, _INTENT_NAME, _INTENT_STAGE_NAME, _WITNESS_NAME):
        if os.path.lexists(store.paths.recovery / name):
            raise RecoverySourceOperationError("recovery_source_reconciliation_unverified", "unpublished source custody prevents a non-admission conclusion")
    lease = interface._writer_lease()
    basis = "operational recovery source " + parsed["operation_id"]
    with store.snapshot_connection() as connection:
        store._assert_writer(connection, lease)
        metadata = dict(store._metadata(connection))
        store._verify_current_generation_if_required(connection, metadata)
        if (int(metadata["schema_version"]) != 13 or int(metadata["root_digest_version"]) != 6
                or metadata["root_identity"] != parsed["expected_workspace_root_identity"]
                or metadata["lifecycle"] != "active" or metadata["current_writer_epoch"] != lease.epoch):
            raise RecoverySourceOperationError("recovery_source_reconciliation_unverified", "non-admission requires the current active selected writer")
        cut = validate_recovery_cut({"project_commit": int(metadata["current_project_commit"]),
            "root_digest": str(metadata["current_root_digest"]),
            "canonical_authority_digest": str(metadata["canonical_authority_digest"]),
            "source_root_identity": str(metadata["root_identity"])})
        tail = _validated_writer_epoch_tail(connection, project_id=store.project_id)
        if tail is None or tail["epoch"] != lease.epoch or tail["owner"] != lease.owner or tail["creation_basis"] == basis:
            raise RecoverySourceOperationError("recovery_source_reconciliation_unverified", "current writer does not prove the requested source was never admitted")
        writer = dict(_validate_original_writer(dict(tail), store.project_id))
        # Only the two fixed source slots and their exact indexed successor rows
        # are relevant. Do not scan writer or scientific history for this proof.
        for claimed in (False, True):
            path = store._checkpoint_source_path(claimed=claimed)
            if not os.path.lexists(path):
                continue
            before = store._checkpoint_source_pin(path)
            source = store._checkpoint_source_metadata_from_file(path, state="latest_unclaimed",
                mission_id=parsed["mission_id"], claim_id=None)
            store._require_checkpoint_source_safe_in_live_store(source)
            successor = connection.execute("SELECT * FROM writer_epoch WHERE epoch=?", (source.prior_writer_epoch + 1,)).fetchone()
            if (successor is None or _writer_digest(successor) != successor["row_digest"]
                    or successor["project_id"] != store.project_id
                    or successor["predecessor_epoch"] != source.prior_writer_epoch
                    or successor["creation_basis"] == basis
                    or store._checkpoint_source_pin(path) != before):
                raise RecoverySourceOperationError("recovery_source_reconciliation_unverified", "source custody contradicts non-admission or lacks its successor")
    _protected_cut(store, parsed, cut)
    result = {"operation_id": parsed["operation_id"], "status": "safe_skip", "recovery_cut": cut,
        "failure": {"code": "recovery_source_not_admitted", "source_effect_started": False,
            "source_publication_state": "not_started", "recovery_cut_scope": "observed_at_reconciliation"}}
    if previous is None:
        _save_state(store, {"schema_version": _SCHEMA, "request": parsed, "recovery_cut": cut,
            "phase": "terminal", "result": result, "original_writer": writer, "publication_ready": None})
    # A different safe original retains its exact result. The Host durably
    # retains this returned outcome for the request it recorded before dispatch.
    return result


def reconcile_recovery_source(interface, request: Mapping[str, Any]) -> Mapping[str, Any]:
    """Reconcile an abandoned original; never repeat source acquisition or copy.

    Both kernel leases must be acquired, so live owners remain unresolved.
    A durable verified stage may finish its original rename. Without that
    proof, only a truthful abandoned disposition is possible after writer proof.
    """
    parsed = _request(interface, request)
    store = interface._store
    try:
        original = read_recovery_source(interface, parsed)
    except RecoverySourceOperationError as exc:
        if exc.code != "recovery_source_operation_absent":
            raise
        original = None
    if original is not None and original["status"] not in {"outcome_unresolved", "unsafe_failure"}:
        return original
    try:
        with acquire_kernel_lease(store.paths.recovery / "recovery-source-operation.lock",
                format_name="research-workspace-recovery-source-operation-v1",
                scope={"project_id": store.project_id, "root_identity": store.paths.root_identity}):
            with store._checkpoint_source_operation():
                state = _read_state(store)
                if state is None or state["request"]["operation_id"] != parsed["operation_id"]:
                    return _reconcile_not_admitted(interface, parsed, state)
                current = read_recovery_source(interface, parsed)
                if current["status"] not in {"outcome_unresolved", "unsafe_failure"}:
                    return current
                if "reconciliation_result" in state:
                    return state["reconciliation_result"]
                original_failure = state["result"].get("failure") if state["phase"] == "terminal" else None
                _reconcile_writer(interface, state)
                proof = state.get("publication_ready")
                source = None
                if proof is not None:
                    from .workspace_store import _CHECKPOINT_SOURCE_STAGE
                    stage = store.paths.recovery / _CHECKPOINT_SOURCE_STAGE
                    latest = store._checkpoint_source_path(claimed=False)
                    latest_pin = store._checkpoint_source_pin(latest) if os.path.lexists(latest) else None
                    expected_pin = _pin(proof["stage_pin"])
                    if latest_pin is not None and latest_pin[:2] == expected_pin[:2]:
                        if os.path.lexists(stage):
                            raise RecoverySourceOperationError("recovery_source_reconciliation_unverified", "published source also has a conflicting stage")
                        source = _source_at_proven_path(store, latest, proof, state, renamed=True)
                    elif latest_pin == _pin(proof["old_latest_pin"], nullable=True):
                        if os.path.lexists(stage):
                            _source_at_proven_path(store, stage, proof, state, renamed=False)
                            os.replace(stage, latest)
                            store._fsync_checkpoint_source_directory(store.paths.recovery)
                            source = _source_at_proven_path(store, latest, proof, state, renamed=True)
                        # Normal error cleanup may already have discarded the
                        # unpublished stage. The unchanged old latest proves no
                        # replacement; do not manufacture the lost stage again.
                    else:
                        raise RecoverySourceOperationError("recovery_source_reconciliation_unverified", "source slots no longer match original publication custody")
                _cleanup_original_scratch(store, state)
                store._fsync_checkpoint_source_directory(store.paths.recovery)
                result = {"operation_id": parsed["operation_id"],
                    "status": "published" if source is not None else "safe_skip",
                    "recovery_cut": state["recovery_cut"]}
                if source is not None:
                    result["source_binding"] = source.source_binding_payload()
                else:
                    result["failure"] = {"code": "recovery_source_abandoned",
                        "source_effect_started": True if state["phase"] == "acquired" else None,
                        "source_publication_state": "not_published"}
                if state["phase"] == "terminal":
                    result.setdefault("failure", {})["original_failure"] = original_failure
                    state["reconciliation_result"] = result
                else:
                    state.update(phase="terminal", result=result)
                _save_state(store, state)
                return result
    except Exception as exc:
        if (isinstance(exc, KernelLeaseError) and exc.code == "kernel_lease_busy"
                or getattr(exc, "code", None) == "checkpoint_source_busy"):
            return read_recovery_source(interface, parsed)
        raise


def prepare_recovery_source(interface, request: Mapping[str, Any], *,
                            recovery_source_acquired=None, recovery_source_cancelled=None,
                            recovery_source_progress=None, recovery_source_finalized=None) -> Mapping[str, Any]:
    """Prepare at most one source for this original operator demand.

    Installed-release authentication is performed by the private CLI/Host before
    entry. This owner binds the actual workspace, Mission, native generation and
    committed cut. It is not an agent-visible scientific operation.
    """
    parsed = _request(interface, request)
    store = interface._store
    store.paths.revalidate_physical(require_root=True, require_database=True)
    with acquire_kernel_lease(store.paths.recovery / "recovery-source-operation.lock",
            format_name="research-workspace-recovery-source-operation-v1",
            scope={"project_id": store.project_id, "root_identity": store.paths.root_identity}):
        previous = _read_state(store)
        if previous is not None:
            if previous["request"]["operation_id"] == parsed["operation_id"]:
                return read_recovery_source(interface, parsed)
            if (previous["phase"] != "terminal"
                    or previous["result"]["status"] == "unsafe_failure" and "reconciliation_result" not in previous):
                raise RecoverySourceOperationError("recovery_source_outcome_unresolved", "prior source demand requires exact reconciliation")
        metadata = store.read_metadata()
        if (int(metadata["schema_version"]) != 13 or int(metadata["root_digest_version"]) != 6
                or metadata["root_identity"] != parsed["expected_workspace_root_identity"]):
            raise RecoverySourceOperationError("recovery_source_generation_invalid", "source demand requires the selected native organization generation")
        cut = validate_recovery_cut({"project_commit": int(metadata["current_project_commit"]),
            "root_digest": str(metadata["current_root_digest"]),
            "canonical_authority_digest": str(metadata["canonical_authority_digest"]),
            "source_root_identity": str(metadata["root_identity"])})
        protected = _protected_cut(store, parsed, cut)
        lease = interface._writer_lease()
        original_writer = _record_original_writer(interface, lease, cut)
        state = {"schema_version": _SCHEMA, "request": parsed, "recovery_cut": cut,
                 "phase": "admitted", "result": None,
                 "original_writer": original_writer, "publication_ready": None}
        _save_state(store, state)

        def finish(status, *, failure=None, source=None, result_cut=None):
            result = {"operation_id": parsed["operation_id"], "status": status,
                      "recovery_cut": validate_recovery_cut(result_cut if result_cut is not None else cut)}
            if failure is not None:
                result["failure"] = failure
            if source is not None:
                result["source_binding"] = source.source_binding_payload()
            state.update(recovery_cut=result["recovery_cut"], phase="terminal", result=result)
            _save_state(store, state)
            if recovery_source_finalized is not None:
                recovery_source_finalized(result)
            return result

        if protected == cut:
            return finish("no_newer_cut")
        effect_started = False
        try:
            # A claimed source is owned by its existing export; demand cannot
            # replace that operation or make another database-sized copy.
            preflight = store.inspect_checkpoint_source_preflight(
                mission_id=parsed["mission_id"], pending_claim_id=None)
            if preflight.get("claimed_source") is not None:
                return finish("safe_skip", failure={"code": "checkpoint_source_busy"})
            available = preflight.get("unclaimed_source")
            if available is not None:
                available_cut = available["recovery_cut"]
                if protected is None or available_cut["project_commit"] > protected["project_commit"]:
                    return finish("source_available", result_cut=available_cut)
            def acquired():
                state["phase"] = "acquired"
                _save_state(store, state)
                if recovery_source_acquired is not None:
                    recovery_source_acquired({"operation_id": parsed["operation_id"],
                        "status": "acquired", "recovery_cut": cut})

            def publication_ready(proof):
                _publication_proof(proof, state)
                state["publication_ready"] = dict(proof)
                _save_state(store, state)

            effect_started = True
            handoff = store.publish_recovery_source_handoff(
                lease=lease, mission_id=parsed["mission_id"],
                expected_project_commit=cut["project_commit"], expected_root_digest=cut["root_digest"],
                expected_canonical_authority_digest=cut["canonical_authority_digest"],
                successor_owner=lease.owner,
                successor_creation_basis="operational recovery source " + parsed["operation_id"],
                recovery_source_acquired=acquired, recovery_source_cancelled=recovery_source_cancelled,
                recovery_source_progress=recovery_source_progress,
                recovery_source_publication_ready=publication_ready)
            if handoff.operation_failure_code is not None:
                return finish("safe_skip", source=handoff.source, failure={
                    "code": handoff.operation_failure_code,
                    "message": handoff.operation_failure_message,
                    "source_status": handoff.status})
            if handoff.status == "published":
                return finish("published", source=handoff.source)
            return finish("safe_skip", failure={"code": handoff.capture_failure_code,
                "message": handoff.capture_failure_message, "source_status": handoff.status,
                "capacity_required_bytes": handoff.capacity_required_bytes,
                "capacity_available_bytes": handoff.capacity_available_bytes})
        except Exception as exc:
            if state["phase"] == "terminal":
                # A final reply/observer failure cannot rewrite the original
                # durable domain result. Exact readback returns that result.
                raise
            # Safe writer proof is explicit in the existing source owner. Other
            # failures remain unresolved even when a source file happens to exist.
            safe = getattr(exc, "writer_reacquired", False) is True
            if not effect_started:
                try:
                    interface._writer_lease()
                    safe = True
                except Exception:
                    pass
            return finish("safe_skip" if safe else "unsafe_failure",
                          failure={"code": str(getattr(exc, "code", "recovery_source_failed")),
                                   "error_type": type(exc).__name__, "message": str(exc),
                                   "source_effect_started": effect_started,
                                   "source_publication_state": (
                                       "published" if getattr(exc, "published_source", None) is not None
                                       else "unknown" if effect_started else "not_started")})
