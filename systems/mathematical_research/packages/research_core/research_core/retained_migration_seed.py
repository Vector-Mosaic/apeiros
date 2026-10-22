"""Normalize one unused retained staging derivative into a private seed shadow.

This is not an ordinary Store, a catch-up importer or a live-format publication.
The native owner changes only its generation/horizon metadata. This owner binds
that operation to the genuine retained completion and prepared derivative, and
atomically records a private receipt. The extra singleton intentionally fails
the ordinary Store's closed physical-schema contract. Original science, journals,
the introduction witness and construction evidence are never rewritten.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack, closing
import hashlib
from pathlib import Path
import sqlite3

from . import native_store, native_store_profile, workspace_recovery as recovery
from .json_support import canonical_json_bytes, loads_strict_json_bytes
from .retained_rebuild_contract import request_digest, validate_id
from .retained_rebuild_execution import verify_completion_execution
from .retained_rebuild_input import _identity, _plain
from .retained_rebuild_job import _state
from .retained_rebuild_publish import _sidecar_free
from .retained_rebuild_runtime import JobLayout, read_bound_manifest, read_request
from .workspace_operation_lease import acquire_kernel_lease
from .workspace_paths import WorkspacePaths
from .workspace_schema import _WorkspaceConnection, verify_schema_contract
from .workspace_store import WorkspaceStore

SCHEMA = "research_core.retained_migration_seed.v1"
NATIVE_CONTRACT = "rhx.retained-seed-normalize.v1"
TABLE = "rhx_migration_seed"
DDL = ("CREATE TABLE rhx_migration_seed(singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
       "binding_json TEXT NOT NULL, binding_sha256 TEXT NOT NULL, "
       "result_json TEXT NOT NULL, result_sha256 TEXT NOT NULL)")


def _sha(value):
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _fail(message):
    raise recovery.RecoveryError("retained_migration_seed_invalid", message)


def _receipt(path, expected):
    before = _identity(_plain(path))
    if not 0 < before[2] <= 65536:
        _fail("derivative receipt exceeds its bounded record")
    raw = path.read_bytes()
    if _identity(_plain(path)) != before or hashlib.sha256(raw).hexdigest() != expected:
        _fail("derivative receipt bytes or identity differ")
    value = loads_strict_json_bytes(raw)
    if canonical_json_bytes(value) != raw:
        _fail("derivative receipt is not canonical")
    if (value.get("schema") != "rhx.retained_staging_derivative.v1"
            or value.get("arm") != "native_store" or value.get("status") != "complete"
            or value.get("prepared") is not True or value.get("phase") != "complete"
            or value.get("files_completed") != value.get("total_files")
            or value.get("files_identity_verified") != value.get("total_files")
            or value.get("copied_bytes") != value.get("total_bytes")):
        _fail("normalization requires a genuinely complete native derivative receipt")
    return value


def _manifest(connection):
    row = connection.execute("SELECT length(manifest),substr(manifest,1,1048577),next_page FROM rhx_index_meta WHERE singleton=1").fetchone()
    if row is None or type(row[1]) is not bytes or not 0 < row[0] <= 1024 * 1024:
        _fail("native manifest is absent or outside its metadata bound")
    return row[1], row[2]


def _check_native_result(result, origin, request, before, after, bridge):
    expected = {"contract", "origin_descriptor", "descriptor", "project_id", "source_cut",
                "introduction_cut", "structural_digest", "page_writes", "blob_writes",
                "reference_writes", "next_page", "requires_outer_commit"}
    source = request["source"]
    if request["software"]["format_id"] != native_store.LEGACY_FORMAT_ID:
        _fail("retained migration seed requires its original legacy format")
    descriptor = native_store.validate_descriptor(result.get("descriptor"), bridge.legacy_profile_digest)
    if (set(result) != expected or result["contract"] != NATIVE_CONTRACT
            or result["origin_descriptor"] != origin
            or result["project_id"] != source["project_id"]
            or result["source_cut"] != source["project_commit"]
            or result["introduction_cut"] != source["project_commit"] + 1
            or descriptor["generation"] != 2
            or any(type(result[key]) is not int or result[key] != 0
                   for key in ("page_writes", "blob_writes", "reference_writes"))
            or result["requires_outer_commit"] is not True
            or type(result["structural_digest"]) is not str or len(result["structural_digest"]) != 64
            or result["next_page"] != before[1] or after[1] != before[1]
            or hashlib.sha256(after[0]).hexdigest() != descriptor["root_digest"]):
        _fail("native normalization result differs from its exact bounded contract")
    # This checks the complete small manifest, not any page/corpus enumeration.
    expected_manifest = loads_strict_json_bytes(before[0])
    expected_manifest["generation"] = 2
    expected_manifest["temporal"]["tree"]["latest_cut"] = source["project_commit"]
    if loads_strict_json_bytes(after[0]) != expected_manifest:
        _fail("native normalization changed more than generation and eventless horizon")
    return descriptor


def _commit(connection):
    """One outcome boundary, separately injectable by loaded rollback tests."""
    connection.execute("COMMIT")


def _boundary(connection, witness):
    cut, command = witness["source_project_commit"] + 1, witness["command_id"]
    return [dict(connection.execute(sql, (value,)).fetchone()) for sql, value in (
        ("SELECT * FROM project_commit WHERE commit_no=?", cut),
        ("SELECT * FROM transition_journal WHERE project_commit_no=?", cut),
        ("SELECT * FROM command_result WHERE command_id=?", command))]


def _original(layout, request, producer_library, completion_sha256):
    """Use the original sealed producer on the original, never the target grant."""
    database = layout.workspace.database
    _plain(database, protected=True)
    _sidecar_free(database)
    recovery._verify_windows_paths_write_denied((database,), deny_delete=False)
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True,
            timeout=0, isolation_level=None, factory=_WorkspaceConnection)) as connection:
        connection.row_factory = sqlite3.Row
        connection._workspace_read_only_snapshot = True
        connection._workspace_immutable_snapshot = True
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA trusted_schema=OFF")
        connection.execute("PRAGMA query_only=ON")
        connection._native_store_bridge = native_store.NativeConnection(connection,
            library_binding=(str(producer_library), request["software"]["native_sha256"]))
        if connection._native_store_bridge.format_id != native_store.LEGACY_FORMAT_ID:
            _fail("retained migration original requires its legacy producer")
        connection.execute("BEGIN")
        verify_schema_contract(connection, schema_version=12, allow_sealed_delete=True)
        witness = native_store_profile.witness(connection)
        row = connection.execute("SELECT request_sha256,request_json,state_json FROM rhx_rebuild_job WHERE singleton=1").fetchone()
        if (row is None or row[0] != request_digest(request)
                or loads_strict_json_bytes(row[1].encode()) != request):
            _fail("protected original request differs")
        state = _state(loads_strict_json_bytes(row[2].encode()))
        if not state["built"] or _sha(state["completion"]) != completion_sha256:
            _fail("protected original completion differs")
        verify_completion_execution(state["completion"], request, layout.root)
        metadata = dict(connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone())
        if (metadata["root_identity"] != layout.workspace.root_identity
                or metadata["current_project_commit"] != request["source"]["project_commit"] + 1
                or metadata["current_writer_epoch"] is not None or metadata["lifecycle"] != "quiesced"):
            _fail("protected original is not its inactive completed boundary")
        return witness, state, metadata, _boundary(connection, witness), _manifest(connection)


def normalize(*, request_path, job_root, derivative_root, derivative_receipt,
              derivative_receipt_sha256, completion_sha256, mission_id, attempt_id,
              producer_library):
    """Normalize/reconcile one exact private seed, without replaying a new save.

    Runtime native selection uses the ordinary sealed-library binding and, for
    a different binary, its exact target-bound compatible-writer admission.
    The caller must mount originals read-only. An acknowledgment loss is resolved
    by the atomic seed row; an already consumed/altered seed is never re-admitted.
    """
    validate_id(attempt_id, "seed attempt")
    request_path, job_root, receipt_path = map(Path, (request_path, job_root, derivative_receipt))
    target, _, _ = recovery._validated_staging_target_path(Path(derivative_root), mission_id=mission_id)
    recovery._require_provider_free_staging_environment(target_root=target, mission_id=mission_id)
    request = read_request(request_path)
    if request["software"]["format_id"] != native_store.LEGACY_FORMAT_ID:
        _fail("retained migration seed requires its original legacy request")
    layout = JobLayout.open(job_root, request, create=False)
    read_bound_manifest(request)
    frozen = Path(request["source"]["backup_root"])
    if (request_path != job_root.parent / "request.json" or job_root.name != "state"
            or job_root.parent.name != request["job_id"]):
        _fail("retained job/request path differs")
    from .workspace_retained_derivative import _disjoint
    _disjoint(layout.root, frozen, target)
    paths = WorkspacePaths.from_root(target)
    paths.revalidate_physical(require_root=True, require_database=True)
    prepared = _receipt(receipt_path, derivative_receipt_sha256)
    source = request["source"]
    target_binding = prepared["target"]
    if (prepared["mission_id"] != mission_id or prepared["project_id"] != source["project_id"]
            or prepared["source"]["request_sha256"] != request_digest(request)
            or prepared["source"]["completion_sha256"] != completion_sha256
            or prepared["source"]["manifest_sha256"] != source["manifest_sha256"]
            or target_binding["workspace_root"] != str(paths.root)
            or target_binding["root_identity"] != paths.root_identity
            or target_binding["database_identity"] != _identity(_plain(paths.database))[:2]
            or target_binding["starting_commit_seq"] != source["project_commit"] + 1):
        _fail("prepared derivative does not bind this exact original and target")
    protected = (request_path, frozen / "manifest.json", frozen / "workspace.sqlite3", layout.workspace.database)
    protected_before = tuple(_identity(_plain(path, protected=True)) for path in protected)
    original_witness, original_state, original_metadata, original_boundary, original_manifest = _original(
        layout, request, producer_library, completion_sha256)
    binding = {"schema": SCHEMA, "request_sha256": request_digest(request),
        "completion_sha256": completion_sha256, "derivative_receipt_sha256": derivative_receipt_sha256,
        "derivative_binding_sha256": prepared["binding_sha256"], "target": target_binding,
        "source": source, "mission_id": mission_id}
    store = WorkspaceStore(paths, source["project_id"])
    with ExitStack() as stack:
        stack.enter_context(acquire_kernel_lease(recovery._staging_import_lock_path(target),
            format_name="rh-retained-staging-derivative-v1",
            scope={"target_root": str(target), "state_root": str(receipt_path.parent)}))
        stack.enter_context(store._checkpoint_source_operation())
        connection = stack.enter_context(closing(sqlite3.connect(paths.database.as_uri() + "?mode=rw",
            uri=True, timeout=0, isolation_level=None, factory=_WorkspaceConnection)))
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA trusted_schema=OFF")
        connection.execute("PRAGMA synchronous=FULL")
        if str(connection.execute("PRAGMA journal_mode").fetchone()[0]).lower() != "wal":
            _fail("prepared derivative must retain its active WAL profile")
        bridge = native_store.attach(connection)
        # Historical validation can use the explicitly configured legacy hash,
        # but executing this old seed lane is not successor-format adoption.
        # The original library has no format selector in its closed grammar;
        # reject a successor before BEGIN rather than silently normalizing it.
        if bridge.format_id != native_store.LEGACY_FORMAT_ID:
            _fail("retained migration seed execution requires a legacy runtime")
        qualification = (None if bridge.writer_admission is None
                         else bridge.writer_admission["qualification_sha256"])
        binding.update(executor_native_sha256=bridge.library_sha256,
                       executor_qualification_sha256=qualification,
                       original_witness_sha256=_sha(original_witness),
                       original_boundary_sha256=_sha(original_boundary))
        connection.execute("BEGIN IMMEDIATE")
        try:
            state_row = connection.execute("SELECT request_json,state_json FROM rhx_rebuild_job WHERE singleton=1").fetchone()
            if state_row is None or loads_strict_json_bytes(state_row[0].encode()) != request:
                _fail("copied construction request differs")
            state = _state(loads_strict_json_bytes(state_row[1].encode()))
            if state != original_state:
                _fail("copied construction completion differs")
            verify_completion_execution(state["completion"], request, job_root)
            metadata = dict(connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone())
            if (metadata["project_id"] != source["project_id"]
                    or metadata["root_identity"] != paths.root_identity
                    or metadata["current_project_commit"] != target_binding["starting_commit_seq"]
                    or metadata["current_root_digest"] != target_binding["root_sha256"]
                    or metadata["transition_head_digest"] != target_binding["journal_sha256"]
                    or metadata["canonical_authority_digest"] != source["canonical_authority_digest"]
                    or metadata["current_writer_epoch"] is not None or metadata["lifecycle"] != "quiesced"
                    or connection.execute("SELECT 1 FROM writer_epoch WHERE lifecycle='active' LIMIT 1").fetchone()):
                _fail("prepared derivative was consumed or its inactive boundary changed")
            tail = recovery._validated_writer_epoch_tail(connection, project_id=source["project_id"])
            if (tail is None or tail["epoch"] != prepared["rebind_writer_epoch"]
                    or tail["epoch"] != original_witness["writer_epoch"] + 1
                    or tail["creation_basis"] != "staging-retained-derivative:" + prepared["binding_sha256"]
                    or tail["lifecycle"] != "quiesced" or tail["closed_at"] != tail["created_at"]):
                _fail("prepared derivative closed rebind writer differs")
            rebind = {"schema": "rhx.retained_staging_rebind.v1", "binding_sha256": prepared["binding_sha256"],
                "source_request_sha256": request_digest(request), "source_completion_sha256": completion_sha256,
                "source_database_sha256": prepared["source"]["database_sha256"],
                "source_manifest_sha256": source["manifest_sha256"], "arm": "native_store",
                "source_root_identity": original_metadata["root_identity"], "target_root_identity": paths.root_identity,
                "canonical_effect": "none"}
            if tail["takeover_evidence_json"] != canonical_json_bytes(rebind).decode():
                _fail("closed derivative writer does not bind original byte-copy custody")
            if metadata != dict(original_metadata, root_identity=paths.root_identity,
                    updated_at=tail["created_at"], lifecycle="quiesced", current_writer_epoch=None):
                _fail("copied metadata differs beyond its closed physical rebind")
            copied_witness = connection.execute("SELECT witness_json,witness_sha256 FROM rhx_store_profile WHERE singleton=1").fetchone()
            if (copied_witness is None or copied_witness[0] != canonical_json_bytes(original_witness).decode()
                    or copied_witness[1] != _sha(original_witness)
                    or _boundary(connection, original_witness) != original_boundary):
                _fail("copied original witness or introduction boundary changed")
            fixed_result = {"schema": SCHEMA, "status": "complete", "binding_sha256": _sha(binding),
                "metadata_sha256": _sha(metadata), "witness_sha256": _sha(original_witness),
                "boundary_sha256": _sha(original_boundary),
                "producer_native_sha256": original_witness["native_sha256"],
                "executor_native_sha256": bridge.library_sha256,
                "executor_qualification_sha256": qualification,
                "seed_source_cut": source["project_commit"], "ordinary_store_eligible": False,
                "catch_up_complete": False, "canonical_effect": "none"}
            existing = connection.execute("SELECT sql FROM sqlite_master WHERE name=?", (TABLE,)).fetchone()
            if existing is not None:
                if " ".join(existing[0].split()) != DDL:
                    _fail("private seed schema differs")
                main, temporary = native_store_profile.expected_schema_objects()
                expected_objects = sorted([*main, dict(type="table", name=TABLE, table=TABLE, sql=DDL)],
                                          key=lambda item: (item["type"], item["name"]))
                if (native_store_profile._objects(connection) != expected_objects
                        or native_store_profile._objects(connection, temporary=True) not in ([], temporary)):
                    _fail("private seed contains undeclared schema objects")
                row = connection.execute("SELECT * FROM rhx_migration_seed WHERE singleton=1").fetchone()
                if row is None or row["binding_json"] != canonical_json_bytes(binding).decode() or row["binding_sha256"] != _sha(binding):
                    _fail("existing seed belongs to another exact preparation")
                result = loads_strict_json_bytes(row["result_json"].encode())
                if (set(result) != set(fixed_result) | {"attempt_id", "descriptor", "normalization"}
                        or any(result[key] != value for key, value in fixed_result.items())
                        or _sha(result) != row["result_sha256"]
                        or canonical_json_bytes(result).decode() != row["result_json"]):
                    _fail("private seed result is corrupt")
                validate_id(result["attempt_id"], "persisted seed attempt")
                native_store.validate_descriptor(result["descriptor"], bridge.legacy_profile_digest)
                if (hashlib.sha256(_manifest(connection)[0]).hexdigest() != result["descriptor"]["root_digest"]
                        or result["metadata_sha256"] != _sha(metadata)):
                    _fail("private seed was consumed or changed after normalization")
                normalized = _check_native_result(result["normalization"], original_witness["initial_index_descriptor"],
                    request, original_manifest, _manifest(connection), bridge)
                if result["descriptor"] != normalized:
                    _fail("private seed descriptor differs from its normalized result")
            else:
                witness = native_store_profile.witness(connection)
                origin = witness["initial_index_descriptor"]
                if (origin["generation"] != 1 or witness["source_project_commit"] != source["project_commit"]
                        or witness["source_root_digest"] != source["root_digest"]
                        or witness["source_transition_head_digest"] != source["transition_head_digest"]
                        or witness["request_sha256"] != request_digest(request)
                        or _sha(origin) != state["completion"]["index_descriptor_sha256"]):
                    _fail("retained initial witness differs from construction/source")
                before = _manifest(connection)
                result = bridge.call("rhx_seed_normalize", {"contract": NATIVE_CONTRACT,
                    "origin_descriptor": origin, "project_id": source["project_id"],
                    "source_cut": source["project_commit"], "introduction_cut": source["project_commit"] + 1})
                descriptor = _check_native_result(result, origin, request, before, _manifest(connection), bridge)
                result = {**fixed_result, "attempt_id": attempt_id,
                          "descriptor": descriptor, "normalization": result}
                connection.execute(DDL)
                connection.execute("INSERT INTO rhx_migration_seed VALUES(1,?,?,?,?)",
                    (canonical_json_bytes(binding).decode(), _sha(binding), canonical_json_bytes(result).decode(), _sha(result)))
            if tuple(_identity(_plain(path, protected=True)) for path in protected) != protected_before:
                _fail("protected original changed during seed admission")
            paths.revalidate_physical(require_root=True, require_database=True)
            if _identity(_plain(paths.database))[:2] != target_binding["database_identity"]:
                _fail("derivative database incarnation changed")
            _commit(connection)
            return result
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("request-path", "job-root", "derivative-root", "derivative-receipt",
                 "derivative-receipt-sha256", "completion-sha256", "mission-id", "attempt-id", "producer-library"):
        parser.add_argument("--" + name, required=True)
    print(canonical_json_bytes(normalize(**vars(parser.parse_args(argv)))).decode())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
