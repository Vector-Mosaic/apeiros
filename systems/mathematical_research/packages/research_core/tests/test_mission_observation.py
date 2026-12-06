from __future__ import annotations

import base64
import contextlib
import functools
import hashlib
import inspect
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for path in (PACKAGE_ROOT, TEST_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from jsonschema import Draft7Validator
import test_mission_interface_direct as fixtures
import test_mission_retrieval as retrieval_fixtures
from systems.mathematical_research.packages.research_core.tests.test_research_read import CurrentParticipantReadFixture
from research_core import mission_observation, workspace_store
from research_core.evidence_store import DeletionDirective
from research_core.mission_evidence import CaptureScope
from research_core.mission_operation_contract import (
    CHECKPOINT, INTERPRET_MATERIAL, RECORD_CANDIDATE, RECORD_CONTEXT, RECORD_STRATEGY,
    research_read_selection_schema, research_retrieval_result_schema, research_read_result_schema,
    validate_participant_research_read_result,
)
from research_core.research_model import deep_thaw
from research_core.workspace_store import RawCaptureArtifactUnavailableError, StaleCommandError, WorkspaceIntegrityError

REPO_ROOT = PACKAGE_ROOT.parents[3]
SCHEMA_PATH = REPO_ROOT / "systems/mathematical_research/contracts/schemas/mission_observation.v1.schema.json"


def _retained_seed_paths(scratch_root, expected):
    """Fixed staging-only probe layout; admission remains with the root controller."""
    from research_core.workspace_recovery import derive_staging_portable_migration_operation_id

    if not isinstance(expected, dict) or set(expected) != {
        "source_generation_id", "source_backup_id", "source_manifest_sha256",
        "source_release_sha", "candidate_release_sha",
    }:
        raise ValueError("retained seed probe requires exact authenticated source metadata")
    root = Path(scratch_root)
    if not root.is_absolute() or root != root.resolve(strict=True):
        raise ValueError("retained seed probe requires its exact absolute scratch root")
    operation = derive_staging_portable_migration_operation_id(
        source_generation_id=expected["source_generation_id"],
        mission_id="mission.example.rh.fixture6",
        source_backup_id=expected["source_backup_id"],
        source_manifest_sha256=expected["source_manifest_sha256"],
        source_release_sha=expected["source_release_sha"],
        migration_executor_release_sha=expected["candidate_release_sha"],
        source_schema_version=10,
    )
    return (
        root / "research-staging" / "imports" / operation / "backups" / expected["source_backup_id"],
        root / "authority" / expected["source_release_sha"],
        root / "research-staging" / "workspaces" / "mission.example.rh.fixture6",
        operation,
    )


def _retained_source_selection(source_path):
    """Navigate one already authenticated immutable seed; no all-owner fallback.

    This SQL is fixture selection, not permission or integrity authority. Both
    ordinary exact retrieval and the cut-aware observer subsequently authenticate
    the selected revision and its complete recorded relation at their owners.
    """
    from research_core.json_support import canonical_json_bytes
    from research_core.workspace_schema import open_immutable_snapshot_connection

    connection = open_immutable_snapshot_connection(source_path / "workspace.sqlite3")
    try:
        row = connection.execute(
            "SELECT evidence_id, evidence_revision, source_ordinal, capture_id, "
            "artifact_ordinal, exact_scope_json FROM evidence_capture_source "
            "ORDER BY evidence_id, evidence_revision, source_ordinal LIMIT 1"
        ).fetchone()
        if row is None:
            raise AssertionError("retained seed has no supporting source relation")
        evidence = connection.execute(
            "SELECT subtype, subject_json, payload_digest FROM evidence_item_revision "
            "WHERE evidence_id = ? AND revision = ?",
            (row["evidence_id"], row["evidence_revision"]),
        ).fetchone()
        if (evidence is None or evidence["subtype"] != "evidence_meaning"
                or json.loads(evidence["subject_json"]).get("mission_id") != "mission.example.rh.fixture6"):
            raise AssertionError("first retained source does not select ordinary Mission Evidence")
        artifact = connection.execute(
            "SELECT artifact.blob_sha256, blob.byte_length FROM raw_capture_artifact AS artifact "
            "JOIN blob ON blob.sha256 = artifact.blob_sha256 "
            "WHERE artifact.capture_id = ? AND artifact.ordinal = ?",
            (row["capture_id"], row["artifact_ordinal"]),
        ).fetchone()
        if artifact is None:
            raise AssertionError("selected retained source has no exact artifact identity")
        sources = tuple({
            "source_ordinal": int(item["source_ordinal"]),
            "capture_id": str(item["capture_id"]),
            "artifact_ordinal": int(item["artifact_ordinal"]),
            "exact_scope": json.loads(item["exact_scope_json"]),
        } for item in connection.execute(
            "SELECT source_ordinal, capture_id, artifact_ordinal, exact_scope_json "
            "FROM evidence_capture_source WHERE evidence_id = ? AND evidence_revision = ? "
            "ORDER BY source_ordinal", (row["evidence_id"], row["evidence_revision"]),
        ))
        selected = {
            "evidence_id": str(row["evidence_id"]),
            "evidence_revision": int(row["evidence_revision"]),
            "payload_sha256": str(evidence["payload_digest"]),
            "source_ordinal": int(row["source_ordinal"]),
            "capture_id": str(row["capture_id"]),
            "artifact_ordinal": int(row["artifact_ordinal"]),
            "scope_sha256": hashlib.sha256(canonical_json_bytes(json.loads(row["exact_scope_json"]))).hexdigest(),
        }
        return selected, sources, {
            "sha256": str(artifact["blob_sha256"]),
            "byte_length": int(artifact["byte_length"]),
        }
    finally:
        connection.close()


def prepare_preserved_rehearsal_oracle(request):
    """Select checks from the authenticated scientific source, never its index.

    Paths and identities are supplied only by the closed staging controller. The
    historical migration-pair mode uses its separate schema10 source. Current
    snapshot mode reads the frozen schema12 source directly and exercises only a
    disposable derivative. Returned selectors stay private to the rehearsal.
    """
    from research_core.executive_orientation import semantic_owner_document
    from research_core.json_support import canonical_json_bytes
    from research_core.workspace_recovery import inspect_portable_backup_set
    from research_core.workspace_schema import open_immutable_snapshot_connection

    source = Path(request["oracle_backup_root"])
    assert source.is_absolute() and source.resolve(strict=True) == source
    _backup, report = inspect_portable_backup_set(
        source, expected_manifest_sha256=request["oracle_manifest_sha256"],
    )
    assert report.backup_id == request["oracle_backup_id"]
    assert report.manifest_sha256 == request["oracle_manifest_sha256"]
    assert report.database_sha256 == request["oracle_database_sha256"]
    current_snapshot = request.get("schema_version") == "workstation_control.rh_mission_preserved_rehearsal.v3"
    assert report.backup_schema_version == (12 if current_snapshot else 10)
    if current_snapshot:
        assert request["oracle_backup_root"] == request["source_backup_root"]
        assert request["oracle_manifest_sha256"] == request["backup_manifest_sha256"]
        assert request["oracle_database_sha256"] == request["database_sha256"]
    assert report.project_id == request["project_id"]
    selected, sources, artifact = _retained_source_selection(source)
    connection = open_immutable_snapshot_connection(source / "workspace.sqlite3")
    try:
        # Identity-field search has an independent, exact SQL oracle: it does
        # not reuse the migrated lexical index or its source projector.
        evidence = [f"evidence:{row['evidence_id']}@{row['revision']}" for row in connection.execute(
            "SELECT h.evidence_id, h.revision, r.subject_json FROM evidence_item_head h "
            "JOIN evidence_item_revision r ON r.evidence_id=h.evidence_id AND r.revision=h.revision "
            "ORDER BY h.evidence_id, h.revision")
            if json.loads(row["subject_json"]).get("mission_id") == request["mission_id"]]
        assert len(evidence) >= 2, "prepared acceptance needs two real Evidence owners"
        # Select authored text, not an identifier or JSON key. Independently
        # enumerate the authenticated source rows; never ask either index for
        # the query or expected matches. Keep only handles, not all documents.
        content_rows = (
            "SELECT r.* FROM evidence_item_head h JOIN evidence_item_revision r "
            "ON r.evidence_id=h.evidence_id AND r.revision=h.revision "
            "ORDER BY h.evidence_id,h.revision"
        )
        content_query = None
        for row in connection.execute(content_rows):
            subject = json.loads(row["subject_json"])
            if subject.get("mission_id") != request["mission_id"] or row["subtype"] != "evidence_meaning":
                continue
            statement = subject.get("statement")
            if not isinstance(statement, str):
                continue
            for fragment in re.split(r'["\\\x00-\x1f]', statement):
                fragment = fragment.strip()[:96]
                if (fragment and any(character.isalpha() for character in fragment)
                        and not any(fragment.casefold() in handle.casefold() for handle in evidence)):
                    content_query = fragment
                    break
            if content_query is not None:
                break
        assert content_query is not None, "prepared acceptance needs a real authored Evidence text fragment"
        content_absent = "prepared-content-absent-" + request["oracle_database_sha256"]
        content_matches = []
        for row in connection.execute(content_rows):
            subject = json.loads(row["subject_json"])
            if subject.get("mission_id") != request["mission_id"]:
                continue
            # This is the ordinary content-field definition, projected directly
            # from source columns, not the indexed engine or migrated payload.
            document = {"subtype": row["subtype"], "subject": subject, "rigor": row["rigor"],
                        **{field: json.loads(row[field + "_json"])
                           for field in ("exact_scope", "limitations", "non_inferences")}}
            if set(document["exact_scope"]) == {"scope"}:
                document["exact_scope"] = document["exact_scope"]["scope"]
            content = canonical_json_bytes(semantic_owner_document("evidence", document)).decode("utf-8").casefold()
            assert content_absent.casefold() not in content
            if content_query.casefold() in content:
                content_matches.append(f"evidence:{row['evidence_id']}@{row['revision']}")
        assert content_matches
        strategy_id = request["strategy_handle"].split(":", 1)[1].rsplit("@", 1)[0]
        history = [dict(row) for row in connection.execute(
            "SELECT revision,payload_digest FROM strategy_revision WHERE object_id=? ORDER BY revision",
            (strategy_id,))]
        assert len(history) >= 2, "prepared acceptance needs a real historical Strategy revision"
        history_pages = []
        history_documents = []
        for row in connection.execute(
                "SELECT object_id,revision,payload_digest,payload_json FROM strategy_revision ORDER BY object_id,revision"):
            document = json.loads(row["payload_json"])
            if document.get("mission_id") != request["mission_id"]:
                continue
            history_pages.append({"handle": f"strategy:{row['object_id']}@{row['revision']}",
                                  "payload_sha256": row["payload_digest"]})
            history_documents.append(document)
            if len(history_pages) == 3:
                break
        assert len(history_pages) >= 2
        discovery = (_snapshot_discovery_oracle(connection, request, history_pages, history_documents)
                     if current_snapshot else None)
    finally:
        connection.close()
    absent = "prepared-acceptance-absent-" + request["oracle_database_sha256"]
    assert not any(absent.casefold() in handle.casefold() for handle in evidence)
    known_query = evidence[0]
    known_matches = [handle for handle in evidence if known_query.casefold() in handle.casefold()]
    return {
        "search": {"known_query": known_query, "known_ids": known_matches[:1],
                   "known_has_more": len(known_matches) > 1,
                   "content_query": content_query, "content_ids": content_matches[:1],
                   "content_has_more": len(content_matches) > 1, "content_absent_query": content_absent,
                   "page_query": "evidence:", "page_ids": evidence[:2],
                   "page_has_more": [True, len(evidence) > 2], "absent_query": absent},
        "history": {"handle": f"strategy:{strategy_id}@{history[0]['revision']}",
                    "payload_sha256": history[0]["payload_digest"], "pages": history_pages[:2]},
        "selected": selected, "sources": sources, "artifact": artifact,
        **({"discovery": discovery} if discovery is not None else {}),
    }


def _snapshot_discovery_oracle(connection, request, history_pages, history_documents):
    """Small current-data expectations from source rows, never serving readers.

    This is selected entry-path assurance, not a corpus audit. The source is the
    already authenticated frozen schema12 database. Historical ordering is by
    family/identity/numeric revision, not a claimed cross-owner causal timeline.
    """
    mission_id = request["mission_id"]
    first = history_documents[0]
    if "decision_capsule" in first or first.get("placeholder") is True:
        scientific = {"retained": True, "fields": {
            key: value for key, value in first.items()
            if key not in {"mission_id", "decision_capsule_sha256"}
        }}
    else:
        # These authored fields are literal, unlike typed references that are
        # intentionally rendered as handles. Do not reuse the runtime projector
        # to manufacture the expected scientific argument.
        assert isinstance(first.get("integrated_comparison"), str)
        scientific = {"retained": False, "fields": {
            key: first[key] for key in ("mission_continuation", "integrated_comparison")
        }}
    branch_ids = []
    for row in connection.execute(
            "SELECT r.object_id,r.revision,r.payload_json FROM branch_head h "
            "JOIN branch_revision r ON r.object_id=h.object_id AND r.revision=h.revision ORDER BY r.object_id"):
        document = json.loads(row["payload_json"])
        scope = document.get("mission_id")
        if scope is None and isinstance(document.get("current_strategy_id"), str):
            # A retained Branch has no direct Mission field. Independently
            # inspect its exact authored Strategy link, rather than consulting
            # the inventory/scope resolver whose delivery we are checking.
            linked = connection.execute(
                "SELECT payload_json FROM strategy_revision WHERE object_id=? "
                "AND json_extract(payload_json,'$.branch_id')=? "
                "AND json_extract(payload_json,'$.branch_revision')=? "
                "AND json_extract(payload_json,'$.is_current')=1 ORDER BY revision DESC LIMIT 1",
                (document["current_strategy_id"], row["object_id"], document.get("revision")),
            ).fetchone()
            assert linked is not None, "selected retained Branch lacks its source Strategy link"
            scope = json.loads(linked["payload_json"])["mission_id"]
        if scope == mission_id:
            branch_ids.append(f"branch:{row['object_id']}@{row['revision']}")
            if len(branch_ids) == 3:
                break
    checkpoint_row = connection.execute(
        "SELECT document_json,payload_digest FROM continuation_checkpoint WHERE checkpoint_id=? AND mission_id=?",
        (request["checkpoint_id"], mission_id),
    ).fetchone()
    assert checkpoint_row is not None and checkpoint_row["payload_digest"] == request["checkpoint_sha256"]
    checkpoint = json.loads(checkpoint_row["document_json"])
    strategy_ref = checkpoint["strategy_root"]
    selected_strategy = connection.execute(
        "SELECT payload_json,payload_digest FROM strategy_revision WHERE object_id=? AND revision=?",
        (strategy_ref["identity"], strategy_ref["revision"]),
    ).fetchone()
    assert selected_strategy is not None and selected_strategy["payload_digest"] == strategy_ref["payload_sha256"]
    causal_count = (len(checkpoint["causal_pointers"]) if checkpoint["schema_version"] == 1 else
                    len(json.loads(selected_strategy["payload_json"])["causal_inputs"]))
    handle = lambda ref: f"{ref['kind']}:{ref['identity']}@{ref['revision']}"
    failed = connection.execute(
        "SELECT c.capture_id,c.executive_epoch_id FROM raw_capture c WHERE c.mission_id=? "
        "AND c.capture_kind='output' AND EXISTS (SELECT 1 FROM executive_epoch_event e "
        "WHERE e.executive_epoch_id=c.executive_epoch_id AND e.mission_id=c.mission_id "
        "AND e.event_kind='failed_before_checkpoint' AND e.project_commit_no<=?) ORDER BY c.capture_id LIMIT 1",
        (mission_id, request["project_commit"]),
    ).fetchone()
    failed_output = None
    if failed is not None:
        failed_output = {
            "id": f"capture:{failed['capture_id']}", "epoch_id": failed["executive_epoch_id"],
            "artifacts": [f"capture-artifact:{failed['capture_id']}#{row['ordinal']}" for row in connection.execute(
                "SELECT ordinal FROM raw_capture_artifact WHERE capture_id=? ORDER BY ordinal", (failed["capture_id"],))],
            # Filtered pages may be empty but nonterminal. This source-derived
            # bound permits normal continuation without a fixed reading quota.
            "capture_population": connection.execute(
                "SELECT COUNT(*) FROM raw_capture WHERE mission_id=?", (mission_id,)).fetchone()[0],
        }
    return {
        "history_ids": [row["handle"] for row in history_pages[:2]],
        "history_has_more": len(history_pages) > 2, "scientific": scientific,
        "branch_ids": branch_ids[:2], "branch_has_more": len(branch_ids) > 2,
        "checkpoint": {"checkpoint_id": request["checkpoint_id"],
            "mission_root_handle": handle(checkpoint["mission_root"]), "strategy_root_handle": handle(strategy_ref),
            "causal_pointers": causal_count, "unresolved_pointers": len(checkpoint["unresolved_pointers"])},
        "failed_output": failed_output,
    }


def verify_preserved_rehearsal_reads(request, workspace_root, oracle):
    """Exercise the preserved runtime's real private CLI, not current Core readers.

    Every measured page includes process startup, request/response serialization,
    and the actual runtime owner read. These are not SSH/browser measurements or
    a cold-cache claim. Raw research and cursor keys never enter the TAP receipt.
    """
    import secrets
    import subprocess
    from research_core.json_support import canonical_json_bytes, loads_strict_json_bytes

    runtime = Path(request["runtime_release_root"]).resolve(strict=True)
    assert runtime.name == request["runtime_release_sha"]
    selected = oracle["selected"]
    evidence_handle = f"evidence:{selected['evidence_id']}@{selected['evidence_revision']}"
    artifact_handle = f"capture-artifact:{selected['capture_id']}#{selected['artifact_ordinal']}"
    key = secrets.token_hex(32)
    measurements = {}
    validator = Draft7Validator(json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))

    def observe(selection, label):
        started = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="preserved-read-", dir=Path(workspace_root).parent) as temporary:
            incoming, outgoing = Path(temporary) / "request.json", Path(temporary) / "response.json"
            incoming.write_bytes(canonical_json_bytes({
                "schema_version": "mathematical_research.mission_host_bridge_request.v1",
                "action": "observe_mission",
                "binding": {"project_id": request["project_id"], "mission_id": request["mission_id"]},
                "payload": {"request": selection, "cursor_mac_key": key,
                            "canonical_source": {"repo_root": str(runtime), "release_sha": request["runtime_release_sha"]}},
            }))
            result = subprocess.run([request["python_path"], str(runtime / "scripts/tools/rh_mission.py"),
                "host-bridge", "--workspace-root", str(workspace_root), "--project-id", request["project_id"],
                "--mission-id", request["mission_id"], "--request", str(incoming), "--response", str(outgoing),
                "--format", "json"], cwd=runtime, capture_output=True, check=False)
            assert result.returncode == 0, "preserved runtime observation process failed"
            assert result.stdout == result.stderr == b"", "preserved observation emitted unexpected output"
            envelope = loads_strict_json_bytes(outgoing.read_bytes())
        assert envelope["status"] == "ok" and envelope["errors"] == []
        value = envelope["data"]
        assert validator.is_valid(value) and value["state"] == "present"
        elapsed = (time.perf_counter() - started) * 1000
        measurement = measurements.setdefault(label, {"label": label, "count": 0,
            "total_milliseconds": 0.0, "max_milliseconds": 0.0,
            "buckets": {"le_2000": 0, "gt_2000_le_5000": 0, "gt_5000_lt_10000": 0, "ge_10000": 0}})
        measurement["count"] += 1
        measurement["total_milliseconds"] += elapsed
        measurement["max_milliseconds"] = max(measurement["max_milliseconds"], elapsed)
        bucket = "le_2000" if elapsed <= 2000 else "gt_2000_le_5000" if elapsed <= 5000 else "gt_5000_lt_10000" if elapsed < 10000 else "ge_10000"
        measurement["buckets"][bucket] += 1
        return value

    current = observe({"operation": "current_decision"}, "observer_current")
    binding = current["source_binding"]
    history = observe({"operation": "decision_history", "collection": "strategies", "page_size": 1,
                       "source_binding": binding}, "history_first_page")
    assert history["items"][0]["handle"] == oracle["history"]["pages"][0]["handle"]
    assert history["items"][0]["after"]["payload_sha256"] == oracle["history"]["pages"][0]["payload_sha256"]
    assert history["next_cursor"] is not None
    continuation = observe({"operation": "decision_history", "collection": "strategies", "page_size": 1,
                            "source_binding": binding, "cursor": history["next_cursor"]}, "history_continuation_page")
    assert continuation["items"][0]["handle"] == oracle["history"]["pages"][1]["handle"]
    assert continuation["items"][0]["after"]["payload_sha256"] == oracle["history"]["pages"][1]["payload_sha256"]

    def pages(handle, label, relation=None):
        offset, digest, chunks = 0, hashlib.sha256(), []
        while offset is not None:
            value = observe({"operation": "exact_record", "handle": handle, "source_binding": binding,
                             "offset_bytes": offset, "max_bytes": 65536, **(relation or {})},
                            label + ("_first_page" if offset == 0 else "_continuation_page"))
            assert len(value["items"]) == 1
            page = value["items"][0]
            raw = base64.b64decode(page["content_base64"], validate=True)
            assert page["offset_bytes"] == offset and page["returned_bytes"] == len(raw)
            assert hashlib.sha256(raw).hexdigest() == page["page_sha256"]
            if relation:
                assert page["sha256"] == oracle["artifact"]["sha256"]
                assert page["total_bytes"] == oracle["artifact"]["byte_length"]
                source = oracle["sources"][selected["source_ordinal"]]
                assert page["source_relation"]["exact_scope"] == source["exact_scope"]
                assert page["source_relation"]["source_ordinal"] == selected["source_ordinal"]
                assert page["source_relation"]["evidence_reference"]["payload_sha256"] == selected["payload_sha256"]
                assert page["source_relation"]["evidence_reference"]["revision"] == selected["evidence_revision"]
            else:
                expected_digest = selected["payload_sha256"] if handle == evidence_handle else oracle["history"]["payload_sha256"]
                assert page["reference"]["payload_sha256"] == expected_digest
                assert page["handle"] == handle
                chunks.append(raw)
            digest.update(raw)
            following = page["next_offset_bytes"]
            assert following is None or following == offset + len(raw) > offset
            offset = following
        return b"".join(chunks), digest.hexdigest()

    pages(oracle["history"]["handle"], "historical_record")
    raw, _digest = pages(evidence_handle, "evidence")
    document = loads_strict_json_bytes(raw)
    assert document["source_navigation"] == {
        "schema_version": "mathematical_research.evidence_source_navigation.v1",
        "relation": "recorded_capture_scopes",
        "items": [{"ordinal": item["source_ordinal"],
                   "handle": f"capture-artifact:{item['capture_id']}#{item['artifact_ordinal']}",
                   "exact_scope": item["exact_scope"]} for item in oracle["sources"]],
    }
    _raw, artifact_digest = pages(artifact_handle, "artifact",
                                {"source_evidence": evidence_handle, "source_ordinal": selected["source_ordinal"]})
    assert artifact_digest == oracle["artifact"]["sha256"]
    closeout = observe({"operation": "current_decision"}, "observer_closeout")
    assert closeout["source_binding"] == binding, "read-only acceptance changed the derivative cut"
    return {"history": True, "evidence_sources": True, "measurements": list(measurements.values())}


def _retained_setup_error_code(stage, error):
    """Expose bounded source coordinates, never exception text or research data.

    The deepest mapped caller in at most eight causes/contexts and 64 frames per
    exception is useful when migration wraps Store errors. Generic assertion
    helpers are skipped. Unknown classes and files stay literal closed tokens;
    neither arbitrary ``.code`` values nor paths enter the loader's result.
    """
    stage = stage if isinstance(stage, str) and stage in {"migrate", "select", "import"} else "setup"
    classes = {
        ("research_core.workspace_recovery", "RecoveryError"): "recovery",
        ("research_core.migration_executor", "MigrationExecutionError"): "migration",
        ("research_core.workspace_store", "WorkspaceIntegrityError"): "integrity",
        ("research_core.workspace_schema", "WorkspaceSchemaError"): "schema",
        ("research_core.workspace_paths", "WorkspacePathError"): "path",
        ("research_core.evidence_store", "EvidenceStoreError"): "evidence",
        ("research_core.evidence_store", "IntegrityFreeze"): "freeze",
        ("sqlite3", "OperationalError"): "sqlite",
        ("sqlite3", "DatabaseError"): "sqlite",
        ("sqlite3", "IntegrityError"): "sqlite",
        ("builtins", "MemoryError"): "memory",
        ("builtins", "RecursionError"): "recursion",
        ("builtins", "OSError"): "os",
        ("builtins", "FileNotFoundError"): "missing",
        ("builtins", "PermissionError"): "permission",
        ("builtins", "AssertionError"): "assert",
        ("builtins", "ValueError"): "value",
        ("builtins", "TypeError"): "type",
        ("builtins", "KeyError"): "key",
        ("builtins", "AttributeError"): "attribute",
        ("builtins", "IndexError"): "index",
        ("builtins", "RuntimeError"): "runtime",
    }
    files = {
        str(PACKAGE_ROOT / relative).replace("\\", "/").casefold(): token
        for relative, token in (
            ("research_core/workspace_recovery.py", "recovery"),
            ("research_core/migration_executor.py", "executor"),
            ("research_core/workspace_store.py", "store"),
            ("research_core/workspace_schema.py", "schema"),
            ("research_core/workspace_paths.py", "paths"),
            ("research_core/owner_content_access.py", "access"),
            ("research_core/owner_content_index.py", "index"),
            ("research_core/owner_content_capture.py", "capture"),
            ("research_core/evidence_store.py", "cas"),
            ("research_core/canonical_snapshot.py", "canon"),
            ("research_core/json_support.py", "json"),
            ("tests/test_mission_observation.py", "probe"),
        )
    }
    seen = set()
    selected = None
    classification = "unknown"
    owner_family = None
    owner_families = {"mission": "mi", "strategy": "st", "branch": "br",
                     "candidate": "ca", "context": "cx", "evidence": "ev",
                     "session": "se", "capture-annotation": "an"}
    for _ in range(8):
        if not isinstance(error, BaseException) or id(error) in seen:
            break
        seen.add(id(error))
        kind = classes.get((type(error).__module__, type(error).__name__), "unknown")
        if selected is None:
            classification = kind
        trace = error.__traceback__
        for _ in range(64):
            if trace is None:
                break
            code = trace.tb_frame.f_code
            token = files.get(code.co_filename.replace("\\", "/").casefold())
            if token == "access" and code.co_name == "owner_source_projection":
                family = trace.tb_frame.f_locals.get("kind")
                if type(family) is str and family in owner_families:
                    owner_family = owner_families[family]
            if token is not None and code.co_name not in {"_fail", "_integrity"} and 1 <= trace.tb_lineno <= 999999:
                selected = (kind, token, trace.tb_lineno)
            trace = trace.tb_next
        error = (error.__cause__ if error.__cause__ is not None
                 else None if error.__suppress_context__ else error.__context__)
    kind, token, line = selected or (classification, "unknown", 0)
    suffix = "" if owner_family is None else f"_{owner_family}"
    return f"retained_seed_probe_{stage}_{kind}_{token}_{line}{suffix}"


class _RetainedSetupSpans:
    """Best-effort last-observed eager boundaries in this isolated probe only.

    Eager spans, completed work counters and one periodic observer belong only
    to this probe. Eight names and fixed-size cumulative totals bound retained
    diagnostic state, not the operation's duration. Heartbeats with unchanged
    work totals do not establish progress or eventual completion.
    """

    stages = frozenset({
        "migration", "select", "import", "backup_validation", "execution",
        "artifact", "database_check", "index_build", "index_ingest",
        "index_nodes", "index_audit", "logical_digest", "rebackup",
    })
    maximum = (1 << 53) - 1

    def __init__(self, progress):
        self.progress = progress if callable(progress) else None
        self.path = []
        self.attempts = 0
        self._lock = threading.Lock()
        self._delivery_lock = threading.Lock()
        self._started = time.monotonic()
        self._counts = dict.fromkeys(("source", "posting", "codec", "scratch_sql", "unknown"), 0)
        self._first_sample = None
        self._last_sample = None
        self._emitted_samples = 0
        self._emitted_at = self._started
        self._sampler = None
        self._monitor_active = False
        self._sampling_active = False
        self._sample_codes = None
        self._sampling_supported = False
        self._work_supported = False
        self._work = dict.fromkeys(("sources_processed", "postings_processed", "nodes_written", "postings_verified"), 0)
        try:
            parameters = tuple(inspect.signature(self.progress).parameters.values())
            for name in ("sampling", "work"):
                supported = any(parameter.kind is inspect.Parameter.VAR_KEYWORD
                    or (parameter.name == name and parameter.kind in {
                        inspect.Parameter.KEYWORD_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD})
                    for parameter in parameters)
                setattr(self, f"_{name}_supported", supported)
        except Exception:
            pass

    def _observe(self, *, periodic_only=False):
        # Skip an overlapping optional observation rather than reorder older
        # snapshots after newer totals, or wait behind a blocked sink callback.
        if not self._delivery_lock.acquire(blocking=False):
            return
        try:
            self._observe_serialized(periodic_only=periodic_only)
        finally:
            self._delivery_lock.release()

    def _observe_serialized(self, *, periodic_only=False):
        with self._lock:
            if self.progress is None or not self.path:
                return
            if periodic_only and not self._monitor_active:
                return
            self.attempts = min(self.maximum, self.attempts + 1)
            path = list(self.path)
            extra = {}
            observations = sum(self._counts.values())
            if self._sampling_supported and observations:
                extra["sampling"] = {
                    "schema": "wc.rh_staging_retained_sampling.v1",
                    "observations": observations,
                    "first_elapsed_seconds": self._first_sample,
                    "last_elapsed_seconds": self._last_sample,
                    "counts": dict(self._counts),
                }
                self._emitted_samples = observations
            if self._work_supported:
                extra["work"] = {"schema": "wc.rh_staging_retained_work.v1", **self._work}
            self._emitted_at = time.monotonic()
        try:
            self.progress(path, **extra)
        except Exception:
            # Observation cannot change the original call's result or failure.
            pass

    def _completed(self, name, amount=1):
        # Sole-main-thread increments; snapshots copy fixed integer fields.
        # No per-item clock, lock, frame capture, output, or retained values.
        self._work[name] = min(self.maximum, self._work[name] + amount)

    class _CountedIterator:
        """Delegate generator protocol; count only the specified completion."""

        def __init__(self, iterator, completed, *, after_resume):
            self.iterator, self.completed = iterator, completed
            self.after_resume = after_resume
            self.pending = False

        def __iter__(self):
            return self

        def _count(self):
            try:
                self.completed()
            except Exception:
                pass

        def _received(self, value):
            self.pending = True
            if not self.after_resume:
                self._count()
            return value

        def _resume(self):
            if self.pending and self.after_resume:
                self._count()
            self.pending = False

        def __next__(self):
            self._resume()
            return self._received(next(self.iterator))

        def send(self, value):
            self._resume()
            return self._received(self.iterator.send(value))

        def throw(self, *args):
            self.pending = False
            return self._received(self.iterator.throw(*args))

        def close(self):
            self.pending = False
            close = getattr(self.iterator, "close", None)
            if close is not None:
                return close()

    def _count_iterator(self, iterator, counter, *, after_resume):
        return self._CountedIterator(iterator, lambda: self._completed(counter), after_resume=after_resume)

    def _wrap_work(self, counter, original):
        @functools.wraps(original)
        def observed(*args, **kwargs):
            if counter == "nodes_written":
                index = args[0]
                before = index.nodes_written
                result = original(*args, **kwargs)
                try:
                    self._completed(counter, max(0, index.nodes_written - before))
                except Exception:
                    pass
                return result
            iterator = original(*args, **kwargs)
            return self._count_iterator(iterator, counter, after_resume=counter == "sources_processed")
        return observed

    @staticmethod
    def _work_bindings():
        from research_core import owner_content_access, owner_content_index, owner_content_pages

        # Repeated passes count again. Source completion is consumption,
        # written nodes are transaction writes (not commit proof), and verified
        # postings are authenticated yields, not completed relation comparisons.
        # The occurrence bootstrap does not expand/ingest lexical Postings;
        # postings_processed therefore stays zero, not a logical-work estimate.
        return (
            (owner_content_access, "iter_authenticated_sources", "sources_processed"),
            (owner_content_pages.PageObjectStore, "_persist", "nodes_written"),
            (owner_content_index.OwnerContentIndex, "postings", "postings_verified"),
        )

    @staticmethod
    def _scratch_callsites(original):
        """Exact current source calls, not an inference from the outer span."""
        import ast
        import textwrap

        lines, first = inspect.getsourcelines(original)
        syntax = ast.parse(textwrap.dedent("".join(lines)))
        sql, codec = set(), set()
        for node in ast.walk(syntax):
            if not isinstance(node, ast.Call):
                continue
            function = node.func
            if (isinstance(function, ast.Attribute) and isinstance(function.value, ast.Name)
                    and function.value.id in {"connection", "scratch"} and function.attr in {"execute", "commit"}):
                sql.add(first + node.lineno - 1)
            elif ((isinstance(function, ast.Name)
                   and function.id in {"canonical_json_bytes", "loads_strict_json_object"})
                  or (isinstance(function, ast.Attribute) and isinstance(function.value, ast.Name)
                      and function.value.id == "index_module"
                      and function.attr in {"loads_strict_json", "loads_strict_json_object"})):
                codec.update(range(first + node.lineno - 1, first + node.end_lineno))
        return original.__code__, frozenset(sql), frozenset(codec)

    @staticmethod
    def _sampling_bindings():
        from research_core import owner_content_access as access, owner_content_capture as capture
        from research_core import owner_content_index as index, owner_content_pages as pages

        return {
            "source": (access.iter_authenticated_sources, access.read_authenticated_source,
                       access.owner_source_projection, access.capture_source_projections,
                       access._source_descriptor_entries,
                       capture.iter_capture_projection_occurrences, capture._root_source),
            "posting": (index._field_gram_positions, index.entries_for_fields,
                        index.entries_for_inventory, index.entries_for_presence),
            "codec": (index.Posting._canonical_bytes, index.Posting.to_mapping,
                      index._validate_posting_value, index._tuple_sort_key,
                      pages._native_json_bytes),
        }

    def _classify_sample(self, frame):
        # Copy only code identities and line numbers. Never inspect locals or
        # retain frame chains, research values, filenames, or formatted stacks.
        coordinates = []
        try:
            for _ in range(64):
                if frame is None:
                    break
                coordinates.append((frame.f_code, frame.f_lineno))
                frame = frame.f_back
            truncated = frame is not None
        finally:
            frame = None
        if truncated:
            return "unknown"
        codes, scratch, sql, scratch_codec = self._sample_codes
        if any(code in codes["source"] for code, _line in coordinates):
            return "source"
        if any(code in codes["codec"] or (code is scratch and line in scratch_codec)
               for code, line in coordinates):
            return "codec"
        if any(code in codes["posting"] for code, _line in coordinates):
            return "posting"
        if coordinates and coordinates[0][0] is scratch and coordinates[0][1] in sql:
            return "scratch_sql"
        return "unknown"

    def _sample_once(self):
        frames = frame = None
        try:
            frames = sys._current_frames()
            frame = frames.get(threading.main_thread().ident)
            category = self._classify_sample(frame)
        finally:
            frame = frames = None
        elapsed = time.monotonic() - self._started
        # Representation safety only: no wall-time or sample-count deadline.
        if not 0 <= elapsed <= self.maximum:
            return True
        with self._lock:
            if not self._sampling_active:
                return False
            if sum(self._counts.values()) >= self.maximum:
                return True
            self._counts[category] += 1
            if self._first_sample is None:
                self._first_sample = elapsed
            self._last_sample = elapsed
        return True

    def _sample_loop(self, stopped):
        try:
            while not stopped.wait(5):
                with self._lock:
                    active = self._monitor_active
                    sample = self._sampling_active
                if not active:
                    break
                if sample:
                    try:
                        self._sample_once()
                    except Exception:
                        pass
                if time.monotonic() - self._emitted_at >= 30:
                    self._observe(periodic_only=True)
        except Exception:
            # Sampling is optional diagnostic evidence, not a workload gate.
            pass

    @contextlib.contextmanager
    def _sample_ingestion(self, original):
        enabled = False
        try:
            if self._sampling_supported and not self._sampling_active:
                if self._sample_codes is None:
                    codes = {name: frozenset(inspect.unwrap(function).__code__ for function in functions)
                             for name, functions in self._sampling_bindings().items()}
                    self._sample_codes = (codes, *self._scratch_callsites(original))
                with self._lock:
                    self._sampling_active = enabled = True
        except Exception:
            pass
        try:
            yield
        finally:
            if enabled:
                with self._lock:
                    self._sampling_active = False
                self._observe()

    @contextlib.contextmanager
    def _monitor_preparation(self):
        stopped = worker = None
        if ((self._sampling_supported or self._work_supported) and self._sampler is None
                and threading.current_thread() is threading.main_thread()):
            try:
                stopped = threading.Event()
                worker = threading.Thread(target=self._sample_loop, args=(stopped,), daemon=True)
                self._sampler = worker
                with self._lock:
                    self._monitor_active = True
                worker.start()
            except Exception:
                # No sampler start/setup error replaces the real operation.
                with self._lock:
                    self._monitor_active = False
        try:
            yield
        finally:
            if worker is not None:
                with self._lock:
                    self._monitor_active = self._sampling_active = False
                try:
                    stopped.set()
                except Exception:
                    pass
                try:
                    worker.join(timeout=1)
                except Exception:
                    pass
                try:
                    if not worker.is_alive():
                        self._sampler = None
                except Exception:
                    pass
                # An unproved/stuck daemon stays registered, preventing a new
                # sampler. No new count or sampling callback is admitted after
                # deactivation; an already admitted callback cannot be cancelled.
                with self._lock:
                    changed = sum(self._counts.values()) > self._emitted_samples
                if changed:
                    self._observe()

    @contextlib.contextmanager
    def span(self, stage):
        if (self.progress is None or stage not in self.stages
                or stage in self.path or len(self.path) >= 8):
            yield
            return
        with self._lock:
            self.path.append(stage)
        self._observe()
        returned = False
        try:
            yield
            returned = True
        finally:
            with self._lock:
                self.path.pop()
            # Preserve the deepest observed path during exception propagation.
            # A recovered exception does not freeze later entry/return events.
            if returned:
                self._observe()

    def _wrap(self, stage, original):
        @functools.wraps(original)
        def observed(*args, **kwargs):
            with self.span(stage):
                if stage == "index_nodes":
                    # This existing bootstrap span now includes direct source
                    # ingestion and page assembly; empty scratch creation is
                    # not a separate ingestion phase. Sample the actual engine.
                    target = original
                    try:
                        target = args[0]._engine.build
                    except (AttributeError, IndexError):
                        pass
                    with self._sample_ingestion(target):
                        return original(*args, **kwargs)
                else:
                    return original(*args, **kwargs)
        return observed

    @staticmethod
    def _bindings():
        from research_core import (
            migration_executor, owner_content_access, owner_content_index,
            workspace_recovery,
        )

        return (
            (workspace_recovery, "_verify_recovery_snapshot_semantics", "backup_validation"),
            (migration_executor, "execute_offline_migration", "execution"),
            (migration_executor, "_prepare_artifact", "artifact"),
            (migration_executor, "_inspect_database", "database_check"),
            (migration_executor, "_logical_database_digest", "logical_digest"),
            (owner_content_access, "bootstrap_owner_content_index", "index_build"),
            (owner_content_access, "verify_owner_content_relation", "index_audit"),
            (owner_content_index.OwnerContentIndex, "bootstrap", "index_nodes"),
            (workspace_recovery, "rebackup_verified_offline_migration", "rebackup"),
        )

    @contextlib.contextmanager
    def installed(self):
        if self.progress is None:
            yield self
            return
        with contextlib.ExitStack() as patches:
            for owner, name, stage in self._bindings():
                original = getattr(owner, name)
                patches.enter_context(mock.patch.object(owner, name, self._wrap(stage, original)))
            if self._work_supported:
                for owner, name, counter in self._work_bindings():
                    patches.enter_context(mock.patch.object(owner, name, self._wrap_work(counter, getattr(owner, name))))
            with self._monitor_preparation():
                yield self


class _RetainedSourceShape:
    """Numeric projection extents, not a searchable or authenticated index.

    The Store source iterator owns uniqueness of exact revision/occurrence rows.
    We retain only per-group owner counters, not source bodies or revision sets.
    Thus collector memory grows with distinct scoped owners plus the largest
    supplied source/field; the enclosing audit's journal/Capture state is extra.
    Capture root descriptors count projection occurrences, not owner revisions.
    Delegated Capture/artifact identities count immutable custody, separately.
    """

    scopes = ("current_at_cut", "retained_history")
    maximum = 2**53 - 1

    def __init__(self, profile, *, progress=None):
        self.profile = profile
        self.progress = progress
        self.sources_processed = 0
        self.seen_scopes = set()
        self.groups = {}
        self.fields = {}
        self.owners = {}
        for scope in self.scopes:
            for variant, kinds in profile.items():
                for kind, fields in kinds.items():
                    key = (scope, kind, variant)
                    self.groups[key] = {"scope": scope, "kind": kind, "variant": variant,
                        "projection_count": 0, "distinct_owner_count": 0,
                        "distinct_revision_count": 0, "distinct_custody_count": 0,
                        "distinct_occurrence_count": 0, "max_revisions_per_owner": 0,
                        "max_occurrences_per_owner": 0}
                    self.owners[key] = {}
                    for name in fields:
                        self.fields[(*key, name)] = {"scope": scope, "kind": kind,
                            "variant": variant, "field": name, "projection_count": 0,
                            "utf8_bytes_total": 0, "utf8_bytes_max": 0,
                            "codepoints_total": 0, "codepoints_max": 0,
                            "casefold_codepoints_total": 0, "casefold_codepoints_max": 0}

    def _add(self, row, name, value):
        result = row[name] + value
        if type(value) is not int or value < 0 or result > self.maximum:
            raise ValueError("source characterization exceeds its numeric envelope")
        row[name] = result

    def emit(self, stage):
        if self.progress is not None:
            # Optional progress cannot turn successful authentication into failure.
            try:
                self.progress([stage], work={
                    "schema": "wc.rh_staging_retained_work.v1",
                    "sources_processed": self.sources_processed,
                    "postings_processed": 0, "nodes_written": 0, "postings_verified": 0,
                })
            except Exception:
                pass

    def accept(self, scope, source):
        if scope not in self.scopes:
            raise ValueError("source characterization scope is unsupported")
        if scope not in self.seen_scopes:
            self.seen_scopes.add(scope)
            self.emit(scope)
        for variant, values in source.fields.items():
            key = (scope, source.kind, variant)
            if key not in self.groups or set(values) != set(self.profile[variant][source.kind]):
                raise ValueError("source characterization projection is unsupported")
            group = self.groups[key]
            owners = self.owners[key]
            owner_count = owners.get(source.identity, 0) + 1
            owners[source.identity] = owner_count
            for name in ("projection_count", "distinct_occurrence_count"):
                self._add(group, name, 1)
            if owner_count == 1:
                self._add(group, "distinct_owner_count", 1)
            group["max_occurrences_per_owner"] = max(group["max_occurrences_per_owner"], owner_count)
            if source.kind in {"capture", "capture-artifact"}:
                if owner_count == 1:
                    self._add(group, "distinct_custody_count", 1)
            else:
                self._add(group, "distinct_revision_count", 1)
                group["max_revisions_per_owner"] = group["max_occurrences_per_owner"]
            for name, value in values.items():
                row = self.fields[(*key, name)]
                self._add(row, "projection_count", 1)
                # Bounded encoding slices avoid a second whole-field UTF-8 copy;
                # casefold length still temporarily holds one folded field.
                lengths = {"utf8_bytes": sum(len(value[start:start + 65536].encode("utf-8"))
                    for start in range(0, len(value), 65536)),
                    "codepoints": len(value), "casefold_codepoints": len(value.casefold())}
                for metric, amount in lengths.items():
                    self._add(row, metric + "_total", amount)
                    row[metric + "_max"] = max(row[metric + "_max"], amount)
        self.sources_processed += 1
        if self.sources_processed > self.maximum:
            raise ValueError("source characterization exceeds its numeric envelope")
        if self.sources_processed % 128 == 0:
            self.emit("source_shape")

    def result(self):
        return {"projection_groups": [dict(self.groups[key]) for key in sorted(self.groups)],
                "fields": [dict(self.fields[key]) for key in sorted(self.fields)]}


def characterize_retained_seed_sources(*, scratch_root, expected, progress=None):
    """Characterize only the fixed controller-admitted frozen schema10 seed.

    This neither migrates nor imports nor constructs/searches an index. All
    observations are provisional until normal Store, Recovery and tree closeout
    succeed; the controller separately withholds publication through cleanup.
    The same-connection journal index is reused, but source derivation and Capture
    replay still run twice (one complete current and one retained scope).
    """
    from research_core import workspace_recovery
    from research_core.owner_content_projection import PROJECTION_FIELDS

    stage = "admission"
    try:
        source, _, _, _ = _retained_seed_paths(scratch_root, expected)
        shape = _RetainedSourceShape(PROJECTION_FIELDS, progress=progress)
        shape.emit("source_validation")
        stage = "verification"
        report = workspace_recovery._verify_portable_backup_set(
            source, _source_projection_sink=shape.accept,
        )
        stage = "binding"
        if (report.backup_schema_version != 10
                or report.backup_id != expected["source_backup_id"]
                or report.manifest_sha256 != expected["source_manifest_sha256"]
                or report.project_id != "project.riemann_hypothesis"
                or expected["source_generation_id"] != f"checkpoint-{report.checkpoint_project_commit}-{report.checkpoint_sha256}"
                or not report.structural_verification_passed
                or not report.semantic_verification_passed
                or not report.read_only_tree_verified
                or report.capability_bearing_values_returned):
            raise ValueError("source characterization lost its exact admitted binding")
        shape.emit("source_closeout")
        return {
            "schema_version": "mathematical_research.retained_seed_source_shape.v1",
            "status": "characterized",
            "source": {"schema_version": 10, "root_digest_version": 6,
                "backup_id": report.backup_id, "manifest_sha256": report.manifest_sha256,
                "database_sha256": report.database_sha256, "project_commit": report.project_commit,
                "project_root_digest": report.project_root_digest,
                "transition_head": report.transition_head, "checkpoint_sha256": report.checkpoint_sha256},
            **shape.result(), "source_scope_passes": 2, "capture_replay_passes": 2,
            "structural_verification_passed": True, "semantic_verification_passed": True,
            "read_only_tree_verified": True, "mission_mutations": 0,
            "provider_effect": False, "canonical_effect": "none",
        }
    except Exception as error:
        raise AssertionError(f"retained_seed_probe_source_shape_{stage}") from error


def prepare_retained_seed_evidence_source(*, scratch_root, expected, progress=None):
    """Migrate the admitted real seed, then import once into a disposable root.

    Only the fixed staging verifier calls this helper. It does not fabricate
    scientific records or reinterpret a synthetic fixture as retained history.
    Setup and observation are separate sandbox invocations, so the latter does
    not retain permission to write migration/import parents or source material.
    """
    stage = "migrate"
    try:
        from research_core.workspace_recovery import (
            import_portable_backup_to_staging, migrate_portable_backup_to_staging,
        )

        source, authority, target, operation = _retained_seed_paths(scratch_root, expected)
        if target.exists() or target.is_symlink():
            raise AssertionError("retained seed probe requires one fresh staging target")
        with _RetainedSetupSpans(progress).installed() as spans:
            with spans.span("migration"):
                migrated = migrate_portable_backup_to_staging(
                    backup_directory=source,
                    source_generation_id=expected["source_generation_id"],
                    migration_operation_id=operation,
                    migration_executor_release_sha=expected["candidate_release_sha"],
                    mission_id="mission.example.rh.fixture6",
                    expected_backup_id=expected["source_backup_id"],
                    expected_manifest_sha256=expected["source_manifest_sha256"],
                    installed_release_root=authority,
                    installed_release_sha=expected["source_release_sha"],
                )
            # The migration owner has fully authenticated this exact frozen input.
            stage = "select"
            with spans.span("select"):
                selected, _, _ = _retained_source_selection(source)
            stage = "import"
            with spans.span("import"):
                target.parent.mkdir(parents=True, exist_ok=True)
                imported = import_portable_backup_to_staging(
                    backup_directory=migrated.backup.path, target_root=target,
                    installed_release_root=authority,
                    installed_release_sha=expected["source_release_sha"],
                    mission_id="mission.example.rh.fixture6",
                    expected_backup_id=migrated.backup.manifest.backup_id,
                    expected_manifest_sha256=migrated.backup.manifest.manifest_sha256,
                )
        if (imported.status != "staging_imported_quiesced" or imported.mission_mutations != 0
                or imported.provider_effect or imported.canonical_effect != "none"):
            raise AssertionError("retained seed preparation did not preserve its staging boundary")
        return {
            "schema_version": "mathematical_research.retained_seed_evidence_source_setup.v1",
            "status": "prepared", "migration": migrated.to_payload(),
            "import": imported.to_payload(), "selected": selected,
        }
    except Exception as error:
        raise AssertionError(_retained_setup_error_code(stage, error)) from error


class RetainedSourceShapeTests(unittest.TestCase):
    def test_prepared_acceptance_oracle_is_source_bound_and_independent_of_target_index(self):
        """Inert selection seam; not a real portable/source-custody proof."""
        import sqlite3
        from types import SimpleNamespace
        from research_core import executive_orientation, workspace_recovery

        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary).resolve() / "oracle-backup"
            source.mkdir()
            with sqlite3.connect(source / "workspace.sqlite3") as connection:
                connection.executescript(
                    "CREATE TABLE evidence_item_head(evidence_id TEXT,revision INTEGER);"
                    "CREATE TABLE evidence_item_revision(evidence_id TEXT,revision INTEGER,subject_json TEXT,"
                    "subtype TEXT,exact_scope_json TEXT,rigor TEXT,limitations_json TEXT,non_inferences_json TEXT);"
                    "CREATE TABLE strategy_revision(object_id TEXT,revision INTEGER,payload_digest TEXT,payload_json TEXT);"
                    "CREATE TABLE branch_head(object_id TEXT,revision INTEGER);"
                    "CREATE TABLE branch_revision(object_id TEXT,revision INTEGER,payload_json TEXT);"
                    "CREATE TABLE continuation_checkpoint(checkpoint_id TEXT,mission_id TEXT,document_json TEXT,payload_digest TEXT);"
                    "CREATE TABLE raw_capture(capture_id TEXT,mission_id TEXT,capture_kind TEXT,executive_epoch_id TEXT);"
                    "CREATE TABLE raw_capture_artifact(capture_id TEXT,ordinal INTEGER);"
                    "CREATE TABLE executive_epoch_event(executive_epoch_id TEXT,mission_id TEXT,event_kind TEXT,project_commit_no INTEGER);")
                for identity, mission in (("evidence.A", "mission.example.rh.fixture6"),
                                          ("evidence.a", "mission.example.rh.fixture6"),
                                          ("evidence.b", "mission.example.rh.fixture6"), ("foreign", "mission.other")):
                    connection.execute("INSERT INTO evidence_item_head VALUES (?,2)", (identity,))
                    statement = "An authored content-only needle" if identity != "evidence.b" else "Another authored result"
                    if identity == "evidence.a":
                        statement = statement.upper()
                    scope = {"scope": "fixture source scope"} if identity == "evidence.A" else {"region": "finite"}
                    connection.execute("INSERT INTO evidence_item_revision VALUES (?,2,?,'evidence_meaning',?,'heuristic','[]','[]')",
                                       (identity, json.dumps({"mission_id": mission, "statement": statement}), json.dumps(scope)))
                for revision in (1, 2):
                    connection.execute("INSERT INTO strategy_revision VALUES ('strategy.one',?,?,?)",
                                       (revision, str(revision) * 64, json.dumps({"mission_id": "mission.example.rh.fixture6",
                                        "mission_continuation": "continue", "integrated_comparison": f"Finite source argument {revision}; no uniform conclusion.",
                                        "causal_inputs": [{"why": "qualified source"}]})))
                connection.execute("INSERT INTO branch_head VALUES ('branch.one',1)")
                connection.execute("INSERT INTO branch_revision VALUES ('branch.one',1,?)",
                                   (json.dumps({"mission_id": "mission.example.rh.fixture6"}),))
                checkpoint = {"schema_version": 2,
                    "mission_root": {"kind": "mission", "identity": "mission.example.rh.fixture6", "revision": 1},
                    "strategy_root": {"kind": "strategy", "identity": "strategy.one", "revision": 2, "payload_sha256": "2" * 64},
                    "unresolved_pointers": [{"json_pointer": "/open"}, {"json_pointer": "/qualified"}]}
                connection.execute("INSERT INTO continuation_checkpoint VALUES ('checkpoint.one','mission.example.rh.fixture6',? ,?)",
                                   (json.dumps(checkpoint), "c" * 64))
            request = {"oracle_backup_root": str(source), "oracle_backup_id": source.name,
                       "oracle_manifest_sha256": "a" * 64, "oracle_database_sha256": "b" * 64,
                       "project_id": "project.fixture", "mission_id": "mission.example.rh.fixture6",
                       "strategy_handle": "strategy:strategy.one@2"}
            report = SimpleNamespace(backup_id=source.name, manifest_sha256="a" * 64,
                                     database_sha256="b" * 64, backup_schema_version=10, project_id="project.fixture")
            with mock.patch.object(workspace_recovery, "inspect_portable_backup_set", return_value=(None, report)) as verify, \
                 mock.patch.object(executive_orientation, "semantic_owner_document", wraps=executive_orientation.semantic_owner_document) as projection, \
                 mock.patch(__name__ + "._retained_source_selection", return_value=({}, (), {})):
                oracle = prepare_preserved_rehearsal_oracle(request)
                verify.assert_called_once_with(source, expected_manifest_sha256=request["oracle_manifest_sha256"])
                self.assertEqual(projection.call_args_list[0].args[1]["exact_scope"], "fixture source scope")
                self.assertEqual(projection.call_args_list[1].args[1]["exact_scope"], {"region": "finite"})
                self.assertEqual(oracle["search"]["known_query"], "evidence:evidence.A@2")
                self.assertEqual(oracle["search"]["known_ids"], ["evidence:evidence.A@2"])
                self.assertTrue(oracle["search"]["known_has_more"])
                self.assertEqual(oracle["search"]["page_ids"], ["evidence:evidence.A@2", "evidence:evidence.a@2"])
                self.assertEqual(oracle["search"]["page_has_more"], [True, True])
                self.assertEqual(oracle["search"]["content_query"], "An authored content-only needle")
                self.assertEqual(oracle["search"]["content_ids"], ["evidence:evidence.A@2"])
                self.assertTrue(oracle["search"]["content_has_more"])
                self.assertTrue(oracle["search"]["content_absent_query"].startswith("prepared-content-absent-"))
                self.assertFalse(any(oracle["search"]["content_query"].casefold() in handle.casefold()
                                     for handle in oracle["search"]["page_ids"]))
                self.assertEqual(oracle["history"]["handle"], "strategy:strategy.one@1")
                self.assertEqual(oracle["history"]["payload_sha256"], "1" * 64)
                for field in ("oracle_backup_id", "oracle_manifest_sha256", "oracle_database_sha256", "project_id"):
                    with self.subTest(field=field), self.assertRaises(AssertionError):
                        prepare_preserved_rehearsal_oracle({**request, field: "changed"})
                current_request = {
                    **request,
                    "schema_version": "workstation_control.rh_mission_preserved_rehearsal.v3",
                    "source_backup_root": str(source),
                    "backup_manifest_sha256": request["oracle_manifest_sha256"],
                    "database_sha256": request["oracle_database_sha256"],
                    "checkpoint_id": "checkpoint.one", "checkpoint_sha256": "c" * 64, "project_commit": 5,
                }
                report.backup_schema_version = 12
                current_oracle = prepare_preserved_rehearsal_oracle(current_request)
                self.assertEqual({key: value for key, value in current_oracle.items() if key != "discovery"}, oracle)
                discovery = current_oracle["discovery"]
                self.assertEqual(discovery["history_ids"], ["strategy:strategy.one@1", "strategy:strategy.one@2"])
                self.assertEqual(discovery["scientific"], {"retained": False, "fields": {
                    "mission_continuation": "continue", "integrated_comparison": "Finite source argument 1; no uniform conclusion."}})
                self.assertEqual(discovery["branch_ids"], ["branch:branch.one@1"])
                self.assertEqual(discovery["checkpoint"]["causal_pointers"], 1)
                self.assertEqual(discovery["checkpoint"]["unresolved_pointers"], 2)
                self.assertIsNone(discovery["failed_output"])
                with sqlite3.connect(source / "workspace.sqlite3") as connection:
                    connection.execute("INSERT INTO raw_capture VALUES ('output.old','mission.example.rh.fixture6','output','epoch.failed')")
                    connection.execute("INSERT INTO raw_capture_artifact VALUES ('output.old',0)")
                    connection.execute("INSERT INTO executive_epoch_event VALUES ('epoch.failed','mission.example.rh.fixture6','failed_before_checkpoint',4)")
                failed_oracle = prepare_preserved_rehearsal_oracle(current_request)["discovery"]["failed_output"]
                self.assertEqual(failed_oracle, {"id": "capture:output.old", "epoch_id": "epoch.failed",
                    "artifacts": ["capture-artifact:output.old#0"], "capture_population": 1})
                with self.assertRaises(AssertionError):
                    prepare_preserved_rehearsal_oracle(request)
                for field in ("source_backup_root", "backup_manifest_sha256", "database_sha256"):
                    with self.subTest(current_field=field), self.assertRaises(AssertionError):
                        prepare_preserved_rehearsal_oracle({**current_request, field: "changed"})
                report.backup_schema_version = 10
                with self.assertRaises(AssertionError):
                    prepare_preserved_rehearsal_oracle(current_request)

    def test_projection_extents_distinguish_capture_custody_and_occurrences(self):
        from research_core.owner_content_access import SourceProjection
        from research_core.owner_content_projection import PROJECTION_FIELDS

        def source(kind, identity, revision, variant, text):
            return SourceProjection(project_id="project.fixture", mission_id="mission.fixture",
                kind=kind, identity=identity, revision=revision, payload_digest="a" * 64,
                origin_commit=revision, document={},
                fields={variant: {field: text if field == "content" else ""
                    for field in PROJECTION_FIELDS[variant][kind]}})

        shape = _RetainedSourceShape(PROJECTION_FIELDS)
        rows = [source("context", "context.one", 1, "root", "Straße🙂"),
                source("context", "context.one", 2, "root", "é"),
                source("capture", "capture.one", 1, "root", ""),
                source("capture", "capture.one", 3, "root", ""),
                source("capture", "capture.one", 1, "delegated", ""),
                source("capture-artifact", "capture.one:0", 1, "delegated", "")]
        for item in rows:
            shape.accept("retained_history", item)
        payload = shape.result()
        groups = {(row["scope"], row["kind"], row["variant"]): row for row in payload["projection_groups"]}
        self.assertEqual(len(groups), 2 * sum(len(kinds) for kinds in PROJECTION_FIELDS.values()))
        self.assertEqual(len(payload["fields"]), 2 * sum(len(fields)
            for kinds in PROJECTION_FIELDS.values() for fields in kinds.values()))
        context = groups[("retained_history", "context", "root")]
        self.assertEqual([context[key] for key in ("projection_count", "distinct_owner_count",
            "distinct_revision_count", "distinct_custody_count", "distinct_occurrence_count",
            "max_revisions_per_owner", "max_occurrences_per_owner")], [2, 1, 2, 0, 2, 2, 2])
        for variant, occurrences in (("root", 2), ("delegated", 1)):
            capture = groups[("retained_history", "capture", variant)]
            self.assertEqual([capture[key] for key in ("distinct_owner_count",
                "distinct_revision_count", "distinct_custody_count", "distinct_occurrence_count",
                "max_revisions_per_owner", "max_occurrences_per_owner")], [1, 0, 1, occurrences, 0, occurrences])
        content = next(row for row in payload["fields"] if
            (row["scope"], row["kind"], row["variant"], row["field"])
            == ("retained_history", "context", "root", "content"))
        self.assertEqual([content[key] for key in ("projection_count", "utf8_bytes_total",
            "utf8_bytes_max", "codepoints_total", "codepoints_max",
            "casefold_codepoints_total", "casefold_codepoints_max")], [2, 13, 11, 8, 7, 9, 8])
        self.assertTrue(all(row["projection_count"] == 0 for row in payload["fields"]
            if row["scope"] == "current_at_cut"))
        rendered = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn("context.one", rendered)
        self.assertNotIn("Straße", rendered)
        self.assertNotIn("capture.one", rendered)
        with self.assertRaises(ValueError):
            shape.accept("unqualified", rows[0])
        shape.groups[("retained_history", "context", "root")]["projection_count"] = shape.maximum
        with self.assertRaises(ValueError):
            shape.accept("retained_history", rows[0])

    def test_portable_characterization_reuses_audit_scope_and_closes_failures(self):
        import sqlite3
        from dataclasses import replace
        from test_workspace_recovery import WorkspaceRecoveryTests
        from test_workspace_schema12_migration import initialize_schema10_fixture
        from research_core import owner_content_access, owner_content_index, workspace_recovery
        from research_core.owner_content_projection import PROJECTION_FIELDS

        fixture = WorkspaceRecoveryTests(methodName="runTest")
        self.addCleanup(fixture.doCleanups)
        with mock.patch.object(workspace_store.WorkspaceStore, "initialize_direct_mission_workspace",
                side_effect=initialize_schema10_fixture):
            fixture.setUp()
        backup = fixture.create_backup("schema10-source-shape")
        copied = fixture.portable_copy(backup, "source-shape-copy")
        with self.assertRaisesRegex(WorkspaceIntegrityError, "issued portable backup scope"):
            fixture.store.verify_integrity(_source_projection_sink=lambda scope, source: None)

        scopes = (workspace_store._ACTIVE_AUDIT_JOURNAL_INDEX,
                  workspace_store._ACTIVE_COMMIT_ENVELOPE_CACHE,
                  workspace_store._ACTIVE_EXPLICIT_HISTORY_READ_CACHE)
        initial_scopes = tuple(scope.get() for scope in scopes)
        connections = []
        enumerated = []
        state = {"enumerating": False, "seen": False}
        real_open = workspace_recovery.open_snapshot_connection
        real_sources = owner_content_access.iter_authenticated_sources
        real_chain = workspace_store._validated_transition_journal_chain

        def opened(*args, **kwargs):
            connection = real_open(*args, **kwargs)
            connections.append(connection)
            return connection

        def source_rows(connection, **kwargs):
            audit = workspace_store._ACTIVE_AUDIT_JOURNAL_INDEX.get()
            self.assertIsNotNone(audit)
            self.assertIs(audit.connection, connection)
            self.assertIn(connection, connections)
            self.assertEqual(kwargs["source_project_commit"], backup.manifest.store.project_commit_id)
            enumerated.append(kwargs["revision_scope"])
            state["enumerating"] = True
            try:
                yield from real_sources(connection, **kwargs)
            finally:
                state["enumerating"] = False

        def chain(*args, **kwargs):
            self.assertFalse(state["enumerating"], "source traversal repeated whole-journal authentication")
            return real_chain(*args, **kwargs)

        def assert_closed():
            self.assertEqual(tuple(scope.get() for scope in scopes), initial_scopes)
            for connection in connections:
                with self.assertRaises(sqlite3.ProgrammingError):
                    connection.execute("SELECT 1")

        with contextlib.ExitStack() as patches:
            patches.enter_context(mock.patch.object(workspace_recovery, "open_snapshot_connection", side_effect=opened))
            patches.enter_context(mock.patch.object(owner_content_access, "iter_authenticated_sources", side_effect=source_rows))
            patches.enter_context(mock.patch.object(workspace_store, "_validated_transition_journal_chain", side_effect=chain))
            for owner, name in ((owner_content_access, "bootstrap_owner_content_index"),
                    (owner_content_index, "_field_gram_positions"),
                    (workspace_recovery, "migrate_portable_backup_to_staging"),
                    (workspace_recovery, "import_portable_backup_to_staging")):
                patches.enter_context(mock.patch.object(owner, name,
                    side_effect=AssertionError("source shape invoked an excluded owner")))
            shape = _RetainedSourceShape(PROJECTION_FIELDS)
            sample = []

            def collected(scope, source):
                if not sample:
                    sample.append(source)
                shape.accept(scope, source)

            report = workspace_recovery._verify_portable_backup_set(copied, _source_projection_sink=collected)
            self.assertTrue(report.semantic_verification_passed and report.read_only_tree_verified)
            self.assertFalse(report.capability_bearing_values_returned)
            self.assertEqual(enumerated, ["retained_history", "current_at_cut"])
            self.assertGreater(shape.sources_processed, 0)
            assert_closed()

            # This recovery fixture has no continuation checkpoint. Compose the
            # real audit proof above with a STUBBED checkpoint/report contract
            # check below, not another audit or a claimed fixed-seed native run.
            contract_report = replace(report, checkpoint_id="checkpoint.fixture",
                checkpoint_sha256="b" * 64, checkpoint_project_commit=report.project_commit)
            expected = {"source_generation_id": f"checkpoint-{report.project_commit}-{'b' * 64}",
                "source_backup_id": report.backup_id, "source_manifest_sha256": report.manifest_sha256,
                "source_release_sha": "c" * 40, "candidate_release_sha": "d" * 40}

            def verified_contract(path, *, _source_projection_sink):
                self.assertEqual(path, copied)
                for scope in ("retained_history", "current_at_cut"):
                    self.assertIsNone(_source_projection_sink(scope, sample[0]))
                return contract_report

            with mock.patch.object(sys.modules[__name__], "_retained_seed_paths",
                    return_value=(copied, copied, copied, "fixture.operation")), mock.patch.object(
                    workspace_recovery, "_verify_portable_backup_set", side_effect=verified_contract):
                result = characterize_retained_seed_sources(scratch_root=fixture.root, expected=expected)
                self.assertEqual(set(result), {"schema_version", "status", "source", "projection_groups", "fields",
                    "source_scope_passes", "capture_replay_passes", "structural_verification_passed",
                    "semantic_verification_passed", "read_only_tree_verified", "mission_mutations",
                    "provider_effect", "canonical_effect"})
                self.assertEqual(result["source"], {"schema_version": 10, "root_digest_version": 6,
                    "backup_id": report.backup_id, "manifest_sha256": report.manifest_sha256,
                    "database_sha256": report.database_sha256, "project_commit": report.project_commit,
                    "project_root_digest": report.project_root_digest, "transition_head": report.transition_head,
                    "checkpoint_sha256": "b" * 64})
                self.assertEqual(result["status"], "characterized")
                self.assertEqual(result["source_scope_passes"], 2)
                self.assertEqual(result["capture_replay_passes"], 2)
                self.assertEqual(len(result["projection_groups"]), len(shape.groups))
                self.assertEqual(len(result["fields"]), len(shape.fields))
                for changed in ({"source_generation_id": "checkpoint-0-" + "b" * 64},
                        {"source_manifest_sha256": "e" * 64}, {"source_backup_id": "other.backup"}):
                    with self.subTest(binding=tuple(changed)), self.assertRaisesRegex(
                            AssertionError, "retained_seed_probe_source_shape_binding"):
                        characterize_retained_seed_sources(scratch_root=fixture.root, expected={**expected, **changed})
                for flag in ("structural_verification_passed", "semantic_verification_passed", "read_only_tree_verified"):
                    contract_report = replace(report, checkpoint_id="checkpoint.fixture",
                        checkpoint_sha256="b" * 64, checkpoint_project_commit=report.project_commit, **{flag: False})
                    with self.subTest(closeout=flag), self.assertRaisesRegex(
                            AssertionError, "retained_seed_probe_source_shape_binding"):
                        characterize_retained_seed_sources(scratch_root=fixture.root, expected=expected)

            def failed_sink(scope, source):
                state["seen"] = True
                raise ValueError("fixture source sink failure")

            with self.assertRaisesRegex(workspace_recovery.RecoveryError, "fixture source sink failure"):
                workspace_recovery._verify_portable_backup_set(copied, _source_projection_sink=failed_sink)
            self.assertTrue(state["seen"])
            assert_closed()
            with self.assertRaisesRegex(workspace_recovery.RecoveryError, "must complete synchronously"):
                workspace_recovery._verify_portable_backup_set(copied, _source_projection_sink=lambda *_: iter(()))
            assert_closed()

            # Perturb the owning post-read identity observation, not source rows:
            # successful provisional collection must not bypass physical closeout.
            state["seen"] = False
            real_identity = workspace_store._recovery_scope_file_identity

            def identity(path):
                digest, length = real_identity(path)
                return (("0" if digest[0] != "0" else "1") + digest[1:], length) if state["seen"] else (digest, length)

            def marked_sink(scope, source):
                state["seen"] = True

            with mock.patch.object(workspace_store, "_recovery_scope_file_identity", side_effect=identity):
                with self.assertRaisesRegex(workspace_recovery.RecoveryError, "changed during integrity verification"):
                    workspace_recovery._verify_portable_backup_set(copied, _source_projection_sink=marked_sink)
            assert_closed()


class MissionObservationTests(unittest.TestCase):
    setUpClass = classmethod(fixtures.DirectMissionInterfaceTests.setUpClass.__func__)
    setUp = fixtures.DirectMissionInterfaceTests.setUp
    _request = staticmethod(fixtures.DirectMissionInterfaceTests._request)
    _authorize = fixtures.DirectMissionInterfaceTests._authorize
    _bind = fixtures.DirectMissionInterfaceTests._bind
    _execute = fixtures.DirectMissionInterfaceTests._execute
    _prepare_exact_retrieval_fixture = fixtures.DirectMissionInterfaceTests._prepare_exact_retrieval_fixture
    _source_evidence = retrieval_fixtures.RootRetrievalTests._source_evidence
    key = "ad" * 32

    def _observe(self, operation, **selection):
        if operation == "exact_record" and "source_binding" not in selection:
            selection["source_binding"] = self._observe("current_decision")["source_binding"]
        value = deep_thaw(self.interface.observe_mission({"operation": operation, **selection}, cursor_mac_key=self.key))
        Draft7Validator(json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))).validate(value)
        self.assertNotIn(self.key, json.dumps(value))
        return value

    def _strategy(self, epoch, name):
        result = self._execute(RECORD_STRATEGY, {
            "mission_continuation": "continue", "integrated_comparison": name,
            "reconsideration_conditions": [{"condition": "Only the exact new finding changes this decision."}],
        }, executive_epoch_id=epoch)
        self.assertEqual(result["status"], "completed", result)

    def _bind_independent_scientific_context(self, epoch):
        from test_executive_orientation import ExecutiveOrientationTests

        context = ExecutiveOrientationTests._scientific_context(self, epoch, "context.observer.science", {
            "parent": {"question": "Which qualified result survives a scoped correction?",
                       "account": "The parent question remains open; the finite result survives.",
                       "qualifications": ["Finite support does not establish a uniform bound."], "sources": []},
        })  # Root-local treatments are exposed without cross-Context selectors.
        checkpoint = self._execute(CHECKPOINT, {}, executive_epoch_id=epoch)
        self.assertEqual(checkpoint["status"], "completed", checkpoint)
        mission, _ = self.interface._resolve_owner_selector({"id": f"mission:{self.interface._mission_id}"})
        self.interface.bind_scientific_context_from_owner(
            expected_mission_revision=mission["revision"], expected_mission_payload_sha256=mission["payload_sha256"],
            expected_canonical_authority_digest=self.store.read_metadata()["canonical_authority_digest"],
            context_id="context.observer.science", expected_context_revision=context.revision,
            expected_context_payload_sha256=context.payload_digest,
        )
        return context

    def test_current_catalog_and_exported_contract_are_owner_derived_without_writes(self):
        for request in ({"operation": []}, {"operation": {}}, {"operation": "catalog", "collection": []},
                        {"operation": "current_decision", "source_binding": None},
                        {"operation": "exact_record", "handle": "mission:mission.1@1"}):
            with self.assertRaises(ValueError):
                mission_observation.validate_observation_request(request)
        epoch = self._authorize()
        self._bind(epoch)
        context = self._bind_independent_scientific_context(epoch)
        before = deep_thaw(self.store.read_metadata())
        with mock.patch.object(self.store, "claim_writer", side_effect=AssertionError("observer acquired writer")), \
             mock.patch.object(self.interface, "execute_semantic_operation", side_effect=AssertionError("observer borrowed executive")), \
             mock.patch.object(self.interface, "reconstruct", side_effect=AssertionError("observer built panorama")), \
             mock.patch.object(self.store, "read_raw_capture_artifact_bytes", side_effect=AssertionError("catalog read raw body")):
            current = self._observe("current_decision")
            self.assertEqual(current["state"], "present")
            decision = current["items"][0]
            self.assertEqual(decision["mission"]["handle"], "mission:mission.1@2")
            self.assertEqual(decision["strategy"]["handle"], "strategy:strategy.theta.1@1")
            self.assertNotIn("execution_policy", decision["mission"]["semantic"])
            self.assertEqual(decision["strategy"]["semantic"]["integrated_comparison"], self.genesis_seed["strategy"]["integrated_comparison"])
            self.assertNotIn("context.observer.science", json.dumps(decision["strategy"]["semantic"]))
            owners = self._observe("catalog", collection="owner_records")["items"]
            scientific = [row for row in owners if row["source_field"] == "scientific_context"]
            self.assertEqual(len(scientific), 1)
            self.assertEqual(scientific[0]["value"]["reference"]["payload_sha256"], context.payload_digest)
            exact_context = self._observe("exact_record", handle=scientific[0]["value"]["handle"], source_binding=current["source_binding"])
            self.assertIn("Finite support does not establish a uniform bound.",
                base64.b64decode(exact_context["items"][0]["content_base64"]).decode("utf-8"))
            for collection in sorted(mission_observation.COLLECTIONS):
                result = self._observe("catalog", collection=collection, page_size=1)
                self.assertEqual(result["source_binding"], current["source_binding"])
                self.assertEqual(result["coverage"]["collection"], collection)
        self.assertEqual(deep_thaw(self.store.read_metadata()), before)

    def test_fixed_cut_strategy_pages_and_exact_reads_survive_unrelated_writes(self):
        epoch = self._authorize()
        self._bind(epoch)
        self._strategy(epoch, "Second authored decision.")
        first = self._observe("decision_history", collection="strategies", page_size=1)
        self.assertIsNotNone(first["next_cursor"])
        self._strategy(epoch, "Third authored decision must not splice into the fixed cut.")
        before = deep_thaw(self.store.read_metadata())
        second = self._observe("decision_history", collection="strategies", page_size=1,
                               source_binding=first["source_binding"], cursor=first["next_cursor"])
        self.assertIsNone(second["next_cursor"])
        self.assertEqual([first["items"][0]["after"]["revision"], second["items"][0]["after"]["revision"]], [1, 2])
        self.assertEqual(second["items"][0]["before"], first["items"][0]["after"])
        self.assertEqual(second["items"][0]["temporal_status"], "current_at_cut")
        with self.store.direct_recovery_read_scope():
            historical_head = self.store.read_indexed_observation_owner(
                mission_id="mission.1", kind="strategy", identity="strategy.theta.1",
                source_project_commit=first["source_binding"]["project_commit"],
            )
            self.assertIsNotNone(historical_head)
            self.assertEqual(historical_head["revision"], 2)
            self.assertEqual(deep_thaw(historical_head["owner"]["reference"]),
                             second["items"][0]["after"])
            self.assertIsNone(self.store.read_indexed_observation_owner(
                mission_id="mission.1", kind="strategy", identity="strategy.theta.1", revision=3,
                source_project_commit=first["source_binding"]["project_commit"],
            ))
            latest_head = self.store.read_indexed_observation_owner(
                mission_id="mission.1", kind="strategy", identity="strategy.theta.1",
                source_project_commit=before["current_project_commit"],
            )
            self.assertEqual(latest_head["revision"], 3)
        exact = self._observe("exact_record", handle="strategy:strategy.theta.1@2", source_binding=first["source_binding"])
        self.assertEqual(json.loads(base64.b64decode(exact["items"][0]["content_base64"]))["integrated_comparison"], "Second authored decision.")
        later = self._observe("exact_record", handle="strategy:strategy.theta.1@3", source_binding=first["source_binding"])
        self.assertEqual(later["state"], "unavailable")
        for binding in ({**first["source_binding"], "root_identity": "another-incarnation"},
                        {**first["source_binding"], "mission_id": "another-mission"}):
            self.assertEqual(self._observe("exact_record", handle="strategy:strategy.theta.1@2", source_binding=binding)["state"], "expired")
        changed = self._observe("decision_history", collection="strategies", page_size=2,
                                source_binding=first["source_binding"], cursor=first["next_cursor"])
        self.assertEqual(changed["state"], "expired")
        corrupted = self._observe("decision_history", collection="strategies", page_size=1,
                                  source_binding=first["source_binding"], cursor="broken")
        self.assertEqual(corrupted["state"], "expired")
        self.assertEqual(deep_thaw(self.store.read_metadata()), before)

    def test_checkpoint_history_uses_exact_predecessors_and_bounded_scan_pages(self):
        first_epoch = self._authorize()
        self._bind(first_epoch)
        self._strategy(first_epoch, "First checkpoint ground.")
        first = self._execute(CHECKPOINT, {}, executive_epoch_id=first_epoch)
        self.assertEqual(first["status"], "completed", first)
        fixed = self._observe("current_decision")["source_binding"]
        self.goal_thread_id = "goal-thread:observation-successor"
        second_epoch = self._authorize()
        self._bind(second_epoch)
        self._strategy(second_epoch, "Second checkpoint ground.")
        second = self._execute(CHECKPOINT, {}, executive_epoch_id=second_epoch)
        self.assertEqual(second["status"], "completed", second)
        history = self._observe("decision_history", collection="checkpoints", page_size=1)
        self.assertEqual(history["items"][0]["after"]["checkpoint_id"], second["result"]["checkpoint_id"])
        self.assertEqual(history["items"][0]["before"]["checkpoint_id"], first["result"]["checkpoint_id"])
        older = self._observe("decision_history", collection="checkpoints", page_size=1,
                              source_binding=history["source_binding"], cursor=history["next_cursor"])
        self.assertEqual(older["items"][0]["temporal_status"], "historical_at_cut")
        self.assertIsNone(older["next_cursor"])
        empty = self._observe("decision_history", collection="checkpoints", page_size=1, source_binding=fixed)
        self.assertEqual(empty["state"], "empty")
        self.assertEqual(empty["completeness"], "page")
        self.assertIsNotNone(empty["next_cursor"])
        selected = self._observe("decision_history", collection="checkpoints", page_size=1, source_binding=fixed, cursor=empty["next_cursor"])
        self.assertEqual(selected["items"][0]["after"]["checkpoint_id"], first["result"]["checkpoint_id"])
        self.assertEqual(selected["items"][0]["temporal_status"], "current_at_cut")

    def test_exact_source_pages_preserve_revision_scope_bytes_and_denials(self):
        epoch, text, binary, capture = self._prepare_exact_retrieval_fixture()
        scopes = (CaptureScope(capture.capture_id, 1, {"description": "  binary finite case only\n", "excluded": "uniform statement"}),
                  CaptureScope(capture.capture_id, 0, {"description": "δ😀 exact text"}))
        first = self._source_evidence(epoch, "evidence.observation", sources=scopes)
        first_handle = f"evidence:{first.evidence_id}@1"
        with mock.patch.object(self.store, "read_raw_capture_artifact_bytes", side_effect=AssertionError("navigation loaded raw bytes")):
            read = self._observe("exact_record", handle=first_handle)
        encoded_document = base64.b64decode(read["items"][0]["content_base64"])
        document = json.loads(encoded_document)
        self.assertIsNone(read["items"][0]["next_offset_bytes"])
        self.assertEqual(read["items"][0]["sha256"], hashlib.sha256(encoded_document).hexdigest())
        self.assertEqual(document["source_navigation"]["items"][0]["exact_scope"], deep_thaw(scopes[0].exact_scope))
        self._source_evidence(epoch, first.evidence_id, sources=(scopes[1],), previous=first)
        before = deep_thaw(self.store.read_metadata())

        @contextlib.contextmanager
        def selected_blob_io(paths):
            # Count both dependency verification's Path streams and the exact
            # raw snapshot's descriptor stream; neither is physical disk IO.
            original_open, original_fdopen = os.open, os.fdopen
            original_path_open = Path.open
            descriptors = {}
            counts = {path: {"opens": 0, "bytes": 0, "max_read": 0} for path in paths}

            class MeteredStream:
                def __init__(self, stream, path):
                    self.stream = stream
                    self.count = counts[path]

                def __enter__(self):
                    self.stream.__enter__()
                    return self

                def __exit__(self, *arguments):
                    return self.stream.__exit__(*arguments)

                def __getattr__(self, name):
                    return getattr(self.stream, name)

                def read(self, *arguments, **keywords):
                    raw = self.stream.read(*arguments, **keywords)
                    requested = arguments[0] if arguments else keywords.get("size", -1)
                    self.count["max_read"] = max(self.count["max_read"], requested)
                    self.count["bytes"] += len(raw)
                    return raw

            def path_open(selected, *arguments, **keywords):
                stream = original_path_open(selected, *arguments, **keywords)
                if selected in counts:
                    counts[selected]["opens"] += 1
                    return MeteredStream(stream, selected)
                return stream

            def descriptor_open(selected, *arguments, **keywords):
                descriptor = original_open(selected, *arguments, **keywords)
                if Path(selected) in counts:
                    counts[Path(selected)]["opens"] += 1
                    descriptors[descriptor] = Path(selected)
                return descriptor

            def fdopen(descriptor, *arguments, **keywords):
                stream = original_fdopen(descriptor, *arguments, **keywords)
                if descriptor in descriptors:
                    return MeteredStream(stream, descriptors.pop(descriptor))
                return stream

            with mock.patch.object(Path, "open", path_open), mock.patch.object(
                os, "open", descriptor_open,
            ), mock.patch.object(os, "fdopen", fdopen):
                yield counts

        paths = {self.cas.path_for_digest(hashlib.sha256(raw).hexdigest()): raw for raw in (binary, text)}
        for ordinal, expected in ((0, binary), (1, text)):
            handle = document["source_navigation"]["items"][ordinal]["handle"]
            selected_path = self.cas.path_for_digest(hashlib.sha256(expected).hexdigest())
            offset, pieces = 0, []
            while offset is not None:
                # Isolate the projection's hashing from the Store/CAS hashing
                # that must still authenticate the exact returned raw bytes.
                with mock.patch.object(mission_observation, "hashlib", wraps=hashlib) as projection_hashes, selected_blob_io(paths) as physical:
                    result = self._observe("exact_record", handle=handle, source_evidence=first_handle, source_ordinal=ordinal,
                                           source_binding=read["source_binding"], offset_bytes=offset, max_bytes=7)
                for path, expected_bytes in paths.items():
                    passes = 1 if path == selected_path else 2
                    self.assertEqual(physical[path]["opens"], passes)
                    self.assertEqual(physical[path]["bytes"], passes * len(expected_bytes))
                    self.assertLessEqual(physical[path]["max_read"], 1024 * 1024)
                page = result["items"][0]
                chunk = base64.b64decode(page["content_base64"], validate=True)
                projection_hashes.sha256.assert_called_once_with(chunk)
                self.assertEqual(hashlib.sha256(chunk).hexdigest(), page["page_sha256"])
                self.assertEqual(page["sha256"], hashlib.sha256(expected).hexdigest())
                self.assertEqual(page["source_relation"]["exact_scope"], deep_thaw(scopes[ordinal].exact_scope))
                self.assertEqual(page["source_relation"]["source_ordinal"], ordinal)
                self.assertEqual(page["source_relation"]["evidence_reference"]["revision"], 1)
                self.assertEqual(page["trust_class"], "untrusted_raw_material")
                pieces.append(chunk)
                offset = page["next_offset_bytes"]
            self.assertEqual(b"".join(pieces), expected)
            descriptor, full = self.store.read_raw_capture_artifact_bytes(
                cas=self.cas, mission_id="mission.1", capture_id=capture.capture_id,
                artifact_ordinal=1 if ordinal == 0 else 0,
            )
            self.assertEqual(full, expected)
            self.assertEqual(descriptor["blob_sha256"], hashlib.sha256(expected).hexdigest())
        artifact = document["source_navigation"]["items"][0]["handle"]
        self.assertEqual(self._observe("exact_record", handle=artifact)["state"], "denied")
        self.assertEqual(self._observe("exact_record", handle=artifact, source_evidence=f"evidence:{first.evidence_id}@2", source_ordinal=0)["state"], "denied")
        for handle, ordinal in ((artifact, 99), (artifact + "@1", 0), ("capture-artifact:malformed", 0)):
            denied = self._observe("exact_record", handle=handle, source_evidence=first_handle, source_ordinal=ordinal)
            self.assertEqual((denied["state"], denied["reason"]), ("denied", "artifact_not_in_selected_evidence_relation"))
        end = self._observe("exact_record", handle=artifact, source_evidence=first_handle,
                            source_ordinal=0, offset_bytes=len(binary))
        self.assertEqual(end["items"][0]["content_base64"], "")
        self.assertIsNone(end["items"][0]["next_offset_bytes"])
        with self.assertRaisesRegex(ValueError, "exceeds exact extent"):
            self._observe("exact_record", handle=artifact, source_evidence=first_handle,
                          source_ordinal=0, offset_bytes=len(binary) + 1)
        for handle in ("session:private@1", "capture-annotation:private@1", f"capture:{capture.capture_id}"):
            self.assertEqual(self._observe("exact_record", handle=handle)["state"], "denied")
        with mock.patch.object(self.store, "_raw_capture_artifact_read_authority", side_effect=RawCaptureArtifactUnavailableError(
            capture_id=capture.capture_id, artifact_ordinal=1, disposition="quarantined")):
            unavailable = self._observe("exact_record", handle=artifact, source_evidence=first_handle, source_ordinal=0)
            self.assertEqual(unavailable["state"], "unavailable")
        with mock.patch.object(self.store, "_raw_capture_artifact_read_authority", side_effect=WorkspaceIntegrityError("fixture integrity failure")):
            with self.assertRaises(WorkspaceIntegrityError):
                self._observe("exact_record", handle=artifact, source_evidence=first_handle, source_ordinal=0)
        self.assertEqual(deep_thaw(self.store.read_metadata()), before)

    def test_exact_source_page_rechecks_related_blobs_and_current_security(self):
        epoch, text, binary, capture = self._prepare_exact_retrieval_fixture()
        evidence = self._source_evidence(epoch, "evidence.page-dependencies", sources=(
            CaptureScope(capture.capture_id, 0, "The selected text."),
            CaptureScope(capture.capture_id, 1, "The independently required binary."),
        ))
        selection = {
            "handle": f"capture-artifact:{capture.capture_id}#0",
            "source_evidence": f"evidence:{evidence.evidence_id}@1", "source_ordinal": 0,
            "offset_bytes": 0, "max_bytes": 1,
            "source_binding": self._observe("current_decision")["source_binding"],
        }
        before = deep_thaw(self.store.read_metadata())
        self.assertEqual(self._observe("exact_record", **selection)["state"], "present")
        for raw in (text, binary):
            path = self.cas.path_for_digest(hashlib.sha256(raw).hexdigest())
            with self.subTest(corrupt_selected=raw == text):
                path.chmod(0o600)
                try:
                    with path.open("r+b") as stream:
                        stream.seek(len(raw) - 1)
                        stream.write(b"!")
                    rejected = self._observe("exact_record", **selection)
                    self.assertEqual((rejected["state"], rejected["reason"]),
                                     ("unavailable", "selected_record_not_retained"))
                    self.assertEqual(rejected["items"], [])
                    # Missing/mismatched relation remains subordinate to the
                    # same Evidence dependency failure as the ordinary reader.
                    rejected = self._observe("exact_record", **{**selection, "source_ordinal": 99})
                    self.assertEqual(rejected["state"], "unavailable")
                    with self.assertRaises(StaleCommandError):
                        self.store.read_evidence_meaning_revision(evidence.evidence_id, 1)
                finally:
                    path.write_bytes(raw)

        # Inject a newly observed disposition at the existing security-record
        # boundary. The real enforcement runs; this does not prove a writer or
        # invent current ordinary Evidence Blob-role publication authority.
        for blobs, references in (
            ((hashlib.sha256(text).hexdigest(),), ()),
            ((hashlib.sha256(binary).hexdigest(),), ()),
            ((), ((evidence.evidence_id, 1),)),
        ):
            with self.subTest(disposed_blobs=blobs, disposed_evidence=references):
                directive = DeletionDirective(
                    directive_id="directive.page-test", authorization_sha256="a" * 64,
                    reason="Exact fixture security disposition.",
                    blob_sha256s=blobs, evidence_references=references,
                )
                self.assertEqual(self._observe("exact_record", **selection)["state"], "present")
                with mock.patch.object(workspace_store, "_closure_security_records", return_value=((directive,), ())):
                    rejected = self._observe("exact_record", **selection)
                    self.assertEqual((rejected["state"], rejected["reason"]),
                                     ("unavailable", "selected_record_not_retained"))
                    self.assertEqual(rejected["items"], [])
                    with self.assertRaisesRegex(StaleCommandError, "security-disposed"):
                        self.store.read_evidence_meaning_revision(evidence.evidence_id, 1)
        self.assertEqual(deep_thaw(self.store.read_metadata()), before)

    def test_source_page_physical_selection_does_not_skip_other_blob_roles(self):
        _epoch, text, binary, _capture = self._prepare_exact_retrieval_fixture()
        blobs = sorted((hashlib.sha256(raw).hexdigest(), raw) for raw in (text, binary))
        selected_digest, selected_raw = blobs[0]
        role_digest, role_raw = blobs[1]
        selection = workspace_store._SelectedBlobRange(selected_digest, 0, 1)
        # The shared physical boundary receives the source/role union, not
        # source provenance. Current ordinary Evidence writers forbid private
        # roles; this oracle preserves the retained-role consumer boundary.
        with self.store.direct_recovery_read_scope(), self.store._connection(read_only=True) as connection:
            verified, page = workspace_store._require_selected_blob_physical_availability(
                connection, cas=self.cas, blob_sha256s=(selected_digest, role_digest),
                label="source plus retained role fixture", selected_range=selection,
            )
            self.assertEqual((verified.sha256, page), (selected_digest, selected_raw[:1]))
            role_path = self.cas.path_for_digest(role_digest)
            role_path.chmod(0o600)
            try:
                role_path.write_bytes(b"!" * len(role_raw))
                # The selected prefix was already collected; a later role
                # failure must prevent any page/result from escaping.
                with self.assertRaises(StaleCommandError):
                    workspace_store._require_selected_blob_physical_availability(
                        connection, cas=self.cas, blob_sha256s=(selected_digest, role_digest),
                        label="source plus retained role fixture", selected_range=selection,
                    )
            finally:
                role_path.write_bytes(role_raw)

    def test_exact_source_page_requires_indexed_digest_and_snapshot(self):
        epoch, _text, _binary, capture = self._prepare_exact_retrieval_fixture()
        evidence = self._source_evidence(epoch, "evidence.page-authority", sources=(
            CaptureScope(capture.capture_id, 0, "The exact selected source."),
        ))
        options = {
            "mission_id": "mission.1", "evidence_id": evidence.evidence_id, "revision": 1,
            "expected_payload_digest": evidence.payload_digest,
            "source_project_commit": int(self.store.read_metadata()["current_project_commit"]),
            "source_ordinal": 0, "artifact_handle": f"capture-artifact:{capture.capture_id}#0",
            "offset_bytes": 0, "max_bytes": 1,
        }
        with self.assertRaisesRegex(WorkspaceIntegrityError, "held read snapshot"):
            self.store.read_evidence_source_artifact_page(**options)
        with self.store.direct_recovery_read_scope():
            with self.assertRaisesRegex(WorkspaceIntegrityError, "authenticated payload"):
                self.store.read_evidence_source_artifact_page(**{**options, "expected_payload_digest": "0" * 64})
            self.assertIsNotNone(self.store.read_evidence_source_artifact_page(**options))

    def test_output_catalog_scans_one_bounded_page_and_response_extent_is_explicit(self):
        from dataclasses import replace
        from research_core import owner_content_access
        from research_core.mission_evidence import (
            RawCaptureArtifactInput, commit_raw_capture, prepare_raw_capture,
        )

        # None is an exact Epoch selection, not a wildcard or an empty string.
        # Before the first Epoch there can still be authentic unbound custody.
        self.assertEqual(self._observe("catalog", collection="latest_outputs")["state"], "empty")
        null_output = None
        for kind in ("assignment", "output"):
            capture = prepare_raw_capture(self.store, mission_id="mission.1", executive_epoch_id=None,
                capture_kind=kind, observation_id=f"observation.null-epoch.{kind}",
                assignment_id="observation.null-epoch", provenance={"kind": "observation_fixture"},
                artifacts=(RawCaptureArtifactInput(role="text_result", logical_name="unbound.txt",
                    content_bytes=b"Unbound synthetic observation.", media_type="text/plain", encoding="utf-8"),))
            commit_raw_capture(self.store, cas=self.cas, record=capture,
                lease=self.interface._writer_lease(), actor="test.observation.null-epoch")
            if kind == "output":
                null_output = f"capture:{capture.capture_id}"
        with mock.patch.object(self.store, "read_owner_content_inventory_page",
                side_effect=AssertionError("latest output must not scan Mission-wide inventory")):
            unbound = self._observe("catalog", collection="latest_outputs", page_size=1)
        self.assertEqual([row["value"]["handle"] for row in unbound["items"]], [null_output])
        self.assertIsNone(unbound["items"][0]["value"]["executive_epoch_id"])
        self.assertEqual(unbound["completeness"], "exhausted")
        self.assertIsNone(unbound["next_cursor"])
        with self.assertRaisesRegex(WorkspaceIntegrityError, "direct_recovery_read_scope"):
            self.store.read_observation_capture_page(mission_id="mission.1",
                source_project_commit=unbound["source_binding"]["project_commit"],
                origin_epoch_id=None, capture_kind="output")
        with self.store.direct_recovery_read_scope():
            cut = int(self.store.read_metadata()["current_project_commit"])
            missing = self.store.read_observation_capture_page(mission_id="mission.1", source_project_commit=cut,
                origin_epoch_id="epoch.not-present", capture_kind="output", page_size=1)
            self.assertEqual(deep_thaw(missing), {"records": [], "next_after": None})
            for changed in ({"origin_epoch_id": ""}, {"origin_epoch_id": False}, {"capture_kind": "unknown"},
                            {"page_size": True}, {"after": ("capture", "x", True)}):
                with self.subTest(invalid_selection=changed), self.assertRaises(ValueError):
                    self.store.read_observation_capture_page(**{
                        "mission_id": "mission.1", "source_project_commit": cut,
                        "origin_epoch_id": None, "capture_kind": "output", "page_size": 1, **changed})
            # Inject a broken positive join after real authenticated membership
            # traversal. It must fail, not masquerade as negative exhaustion.
            real_index = owner_content_access._index
            for fault in (None, "missing", "epoch", "kind"):
                observed_indexes = []

                def broken_index(*args, **kwargs):
                    actual = real_index(*args, **kwargs)
                    observed_indexes.append(actual)
                    proxy = mock.Mock(wraps=actual)

                    def posting(directory, key):
                        # Membership traversal has closed its generator, but
                        # its authenticated page cache must survive the joins.
                        self.assertEqual(actual._engine._depth, 1)
                        self.assertTrue(actual._engine._cache)
                        found = actual.posting(directory, key)
                        self.assertIsNotNone(found)
                        if fault is None:
                            return found
                        if fault == "missing":
                            return None
                        metadata = deep_thaw(found.metadata)
                        metadata["capture_descriptor"]["origin_epoch_id" if fault == "epoch" else "capture_kind"] = (
                            "epoch.wrong" if fault == "epoch" else "assignment")
                        return replace(found, metadata=metadata)

                    proxy.posting.side_effect = posting
                    return proxy

                with self.subTest(positive_join_fault=fault), mock.patch.object(
                        owner_content_access, "_index", side_effect=broken_index):
                    with (contextlib.nullcontext() if fault is None else self.assertRaisesRegex(
                            WorkspaceIntegrityError, "exact posting|typed membership")):
                        result = self.store.read_observation_capture_page(mission_id="mission.1", source_project_commit=cut,
                            origin_epoch_id=None, capture_kind="output", page_size=1)
                    if fault is None:
                        self.assertEqual([row["descriptor"]["id"] for row in result["records"]], [null_output])
                    self.assertEqual(len(observed_indexes), 1)
                    engine = observed_indexes[0]._engine
                    self.assertEqual((engine._depth, engine._cache_bytes), (0, 0))
                    self.assertFalse(engine._cache)
                    self.assertFalse(engine._pending)

        epoch = self._authorize()
        self._bind(epoch)
        retrieval_fixtures.RootRetrievalTests._capture(self, epoch, "observation-assignment", kind="assignment")
        output_id = retrieval_fixtures.RootRetrievalTests._capture(self, epoch, "observation-output")
        other_output_id = retrieval_fixtures.RootRetrievalTests._capture(self, epoch, "observation-other-output")
        expected_outputs = sorted((output_id, other_output_id))
        with mock.patch.object(self.store, "read_observation_capture_page", wraps=self.store.read_observation_capture_page) as pages, \
                mock.patch.object(self.store, "read_owner_content_inventory_page",
                    side_effect=AssertionError("latest output must not scan Mission-wide inventory")):
            def bounded_page(**selection):
                calls_before = pages.call_count
                result = self._observe("catalog", collection="latest_outputs", page_size=1, **selection)
                self.assertEqual(pages.call_count, calls_before + 1)
                self.assertEqual(pages.call_args.kwargs["page_size"], 1)
                self.assertEqual(pages.call_args.kwargs["capture_kind"], "output")
                self.assertEqual(pages.call_args.kwargs["source_project_commit"], result["source_binding"]["project_commit"])
                self.assertEqual(result["completeness"], "page" if result["next_cursor"] is not None else "exhausted")
                self.assertEqual(result["coverage"]["ordering"], "ascending_capture_identity")
                self.assertEqual(result["coverage"]["scope"], "selected_epoch_captured_outputs")
                self.assertLessEqual(len(result["items"]), 1)
                return result

            first = bounded_page()
            self.assertEqual(first["state"], "present")
            self.assertEqual(first["items"][0]["value"]["handle"], expected_outputs[0])
            self.assertEqual(pages.call_args.kwargs["origin_epoch_id"], epoch)
            self.assertIsNotNone(first["next_cursor"])
            fixed = first["source_binding"]
            with self.store.direct_recovery_read_scope():
                original_projections = deep_thaw(self.store.read_observation_capture_page(
                    mission_id="mission.1", source_project_commit=fixed["project_commit"],
                    origin_epoch_id=epoch, capture_kind="output", page_size=25,
                ))

            # This output shares the selected Epoch/kind but did not exist at
            # the cursor's cut. Membership in today's directory is not enough.
            future_output = retrieval_fixtures.RootRetrievalTests._capture(
                self, epoch, "observation-same-epoch-after-cut")
            for number, capture_handle in enumerate(expected_outputs):
                covered = self._execute(INTERPRET_MATERIAL, {
                    "judgment": "reviewed_no_current_semantic_delta",
                    "annotation_id": f"capture-annotation:observation-after-cut-{number}",
                    "captured_material_id": capture_handle, "artifact_ordinal": 0,
                    "exact_scope": "The exact complete artifact.",
                    "coverage": "complete_artifact", "lifecycle": "active",
                }, executive_epoch_id=epoch)
                self.assertEqual(covered["status"], "completed", covered)

            # A genuine successor changes both the latest Epoch and the old
            # Captures' current descriptors, but cannot splice into this cursor.
            checkpoint = self._execute(CHECKPOINT, {}, executive_epoch_id=epoch)
            self.assertEqual(checkpoint["status"], "completed", checkpoint)
            self.goal_thread_id = "goal-thread:observation-output-successor"
            successor = self._authorize()
            self._bind(successor)
            self.assertNotEqual(successor, epoch)
            successor_output = retrieval_fixtures.RootRetrievalTests._capture(self, successor, "observation-successor-output")
            before_reads = deep_thaw(self.store.read_metadata())

            rows = list(first["items"])
            page = first
            for _ in range(1):  # Only the second selected output remains.
                if page["next_cursor"] is None:
                    break
                page = bounded_page(source_binding=fixed, cursor=page["next_cursor"])
                self.assertEqual(page["source_binding"], fixed)
                self.assertEqual(pages.call_args.kwargs["origin_epoch_id"], epoch)
                rows.extend(page["items"])
            self.assertIsNone(page["next_cursor"])
            self.assertEqual([row["value"]["handle"] for row in rows], expected_outputs)
            self.assertNotIn(future_output, [row["value"]["handle"] for row in rows])
            self.assertTrue(all(row["value"]["executive_epoch_id"] == epoch and
                                row["value"]["capture_kind"] == "output" for row in rows))
            # Preserve the whole old-cut projection, not merely capture IDs:
            # coverage and Epoch transitions have since changed both records.
            with self.store.direct_recovery_read_scope():
                historical_projections = deep_thaw(self.store.read_observation_capture_page(
                    mission_id="mission.1", source_project_commit=fixed["project_commit"],
                    origin_epoch_id=epoch, capture_kind="output", page_size=25,
                ))
            self.assertEqual(historical_projections, original_projections)

            calls_before = pages.call_count
            stale_first = self._observe("catalog", collection="latest_outputs", page_size=1, source_binding=fixed)
            self.assertEqual(stale_first["state"], "unavailable")
            self.assertEqual(stale_first["reason"], "output_catalog_first_page_requires_current_cut")
            self.assertEqual(stale_first["items"], [])
            self.assertEqual(stale_first["source_binding"], fixed)
            self.assertEqual(pages.call_count, calls_before)

            fresh = bounded_page()
            self.assertGreater(fresh["source_binding"]["project_commit"], fixed["project_commit"])
            self.assertEqual(pages.call_args.kwargs["origin_epoch_id"], successor)
            self.assertIsNone(fresh["next_cursor"])
            rows = list(fresh["items"])
            self.assertEqual([row["value"]["handle"] for row in rows], [successor_output])
            self.assertEqual(rows[0]["value"]["executive_epoch_id"], successor)
            self.assertEqual(rows[0]["value"]["capture_kind"], "output")
            self.assertEqual(deep_thaw(self.store.read_metadata()), before_reads)
        with mock.patch.object(mission_observation, "_current", return_value={"oversized": "x" * (1024 * 1024)}):
            result = self._observe("current_decision")
            self.assertEqual(result["reason"], "observation_response_extent_exceeded")
            self.assertEqual(result["items"], [])


class MissionObservationResearchContractTests(unittest.TestCase):
    """Wire-schema checks require no Store, native library, or Mission fixture."""

    def test_invalid_selection_is_rejected_and_exported_schema_matches_scientific_owner(self):
        for selection in (None, {}, {"mode": "record_strategy"},
                          {"mode": "read", "purpose": "Exact", "ids": ["strategy:strategy.theta.1"], "writer": True},
                          {"mode": "search", "purpose": "Search", "query": "fixture", "cursor": "without-source"}):
            with self.subTest(selection=selection), self.assertRaises(ValueError):
                mission_observation.validate_observation_request({"operation": "research_query", "selection": selection})
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        images = next(item["properties"]["page_images"] for item in deep_thaw(research_read_result_schema())["oneOf"]
                      if item["properties"]["mode"]["const"] == "retrieve")
        for name, owned in (("researchSelection", research_read_selection_schema()),
                            ("researchResult", research_retrieval_result_schema()), ("pageImages", images)):
            derived = dict(schema["definitions"][name])
            derived.pop("$comment")
            self.assertEqual(derived, deep_thaw(owned))
        self.assertEqual(schema["properties"]["page_images"], {"$ref": "#/definitions/pageImages"})
        request_validator = Draft7Validator({**schema, "$ref": "#/definitions/request"})
        request_validator.validate({"operation": "research_query",
            "selection": {"mode": "read", "purpose": "Exact", "ids": ["strategy:strategy.theta.1"]}})
        self.assertFalse(request_validator.is_valid({"operation": "research_query",
            "selection": {"mode": "search", "purpose": "Search", "query": "fixture", "cursor": "without-source"}}))

    def test_closed_candidate_links_require_complete_target_and_post_closure_origin(self):
        from research_core.mission_retrieval import _candidate_link_notices

        original = "Proof"
        def owner(identity, complete=True, target=original):
            document = {"schema_version": 5, "genealogy": [{"relation": "successor_of",
                        "candidate_ref": {"candidate_id": target, "revision": 1, "digest_sha256": "a" * 64}}]}
            if complete:
                document["complete_target_claim"] = {"direction": "proof"}
            return {"reference": {"kind": "candidate", "identity": identity, "revision": 1,
                                  "payload_sha256": "a" * 64}, "document": document}

        records = {original: owner(original), "before": owner("before"), "after": owner("after"),
                   "lemma": owner("lemma", complete=False), "wrong": owner("wrong", target="proof")}
        origins = {"before": 9, "after": 13, "lemma": 14, "wrong": 15}
        service = mock.Mock()
        service._mission_id = "mission.1"
        service._parse_retrieval_id.return_value = ("candidate", original, 1)
        def page(*, source_project_commit, **filters):
            self.assertEqual(filters["query"], '{"candidate_ref":{"id":"candidate:Proof","revision":1},"relation":')
            return {"items": [{"reference": records[name]["reference"], "source_origin_project_commit": origin}
                              for name, origin in origins.items() if origin <= source_project_commit], "has_more": False}
        def finding(ref, *, as_of_project_commit):
            self.assertEqual((ref.candidate_id, ref.revision, ref.digest_sha256), (original, 1, "a" * 64))
            return {"disposition": "reject", "project_commit": 12} if as_of_project_commit >= 12 else None
        service._store.read_owner_content_search_page.side_effect = page
        service._store.read_candidate_a1_closed_finding.side_effect = finding
        with mock.patch("research_core.mission_retrieval._owner",
                        side_effect=lambda service, kind, identity, revision, **kwargs: records[identity]):
            for cut in (8, 10, 12):
                self.assertEqual(_candidate_link_notices(service, "candidate:Proof@1", cut), {})
            self.assertEqual(_candidate_link_notices(service, "candidate:Proof@1", 15), {
                "linked_complete_target_successors": {"as_of_project_commit": 15, "handles": ["candidate:after@1"]}})

    def test_discovery_modes_and_page_images_cross_actual_observer_contract(self):
        from systems.workstation_control.packages.rh_observation import observation_contract as wire

        binding = {"project_id": wire.MISSION_OBSERVE_PROJECT, "mission_id": wire.MISSION_OBSERVE_MISSION,
                   "root_identity": "fixture-root", "project_commit": 7, "root_digest": "a" * 64,
                   "transition_head_digest": None, "canonical_authority_digest": "b" * 64}
        handle = "rd1:" + "c" * 64 + ":fixture-exact-passage"
        selections = [
            *({"mode": "discover", "purpose": "Find mathematical leads.", "query": "positive Laplace measure",
               "matching": matching, "corpora": ["internal", "external"], "revision_scope": "retained"}
              for matching in ("text", "literal", "description", "combined")),
            {"mode": "discover", "purpose": "Find source-bound terminology.", "query": 'measure "positive half-line"',
             "text_mode": "all", "exclude": ["signed measure"], "bibliography": {"author": "Schilling", "year_to": 2012}},
            {"mode": "discover_batch", "purpose": "Explore terminology together.", "queries": [
                {"query": "unique measure"}, {"query": "Laplace", "matching": "literal"}]},
            *({"mode": "source_read", "purpose": "Read the exact source.", "handle": handle,
               "representation": representation, **({"page_number": 17} if representation == "page_image" else {})}
              for representation in ("text", "original_info", "page_image")),
            {"mode": "discovery_status", "purpose": "Inspect exact coverage."},
        ]
        png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aX1sAAAAASUVORK5CYII=")
        for selection in selections:
            with self.subTest(selection=selection):
                request = {"operation": "research_query", "selection": selection, "source_binding": binding}
                envelope = {"request": request, "cursor_mac_key": "d" * 64}
                decoded = wire.decode_mission_request(json.dumps(envelope).encode(), contract_path=SCHEMA_PATH)
                self.assertEqual(decoded, envelope)
                result = {"mode": selection["mode"], "purpose": selection["purpose"], "project_commit_cut": 7,
                          "state": "present", "snapshot": 11, "recipe_id": "fixture-recipe", "coverage": {},
                          "candidate_scope": {}, "items": [{"handle": handle}], "next_cursor": None}
                response = {"schema_version": mission_observation.SCHEMA, "operation": "research_query",
                            "source_binding": binding, "state": "present", "reason": None,
                            "completeness": "exhausted", "items": [{"kind": "research_query", "result": result}],
                            "next_cursor": None, "coverage": None}
                if selection.get("representation") == "page_image":
                    response["page_images"] = {"schema_version": "mathematical_research.page_images.v1",
                        "items": [{"source_id": "fixture-original", "source_sha256": "e" * 64,
                                   "page_number": 17, "context_id": "fixture-page17", "mime_type": "image/png",
                                   "sha256": hashlib.sha256(png).hexdigest(), "bytes": len(png),
                                   "data_base64": base64.b64encode(png).decode()}]}
                wire.validate_mission_result(response, request, contract_path=SCHEMA_PATH)
                with self.assertRaises(wire.ObservationContractError):
                    wire.validate_mission_result({**response, "writer": True}, request, contract_path=SCHEMA_PATH)
                if "page_images" in response:
                    response["page_images"]["items"][0]["mime_type"] = "application/pdf"
                    with self.assertRaises(wire.ObservationContractError):
                        wire.validate_mission_result(response, request, contract_path=SCHEMA_PATH)
        for selection in ({"mode": "ingest_source", "purpose": "Invalid write"},
                          {"mode": "discovery_status", "purpose": "Inspect", "writer": True},
                          {"mode": "source_read", "purpose": "Read", "handle": handle,
                           "representation": "page_image", "page_number": 0},
                          {"mode": "discover", "purpose": "Find", "query": "measure", "source_config": "/tmp/root"}):
            with self.subTest(selection=selection), self.assertRaises(wire.ObservationContractError):
                wire.decode_mission_request(json.dumps({"request": {"operation": "research_query", "selection": selection},
                    "cursor_mac_key": "d" * 64}).encode(), contract_path=SCHEMA_PATH)


class MissionOperatorResearchQueryTests(CurrentParticipantReadFixture, unittest.TestCase):
    """The native operator composes science reads without a live research worker."""

    _observe = MissionObservationTests._observe
    key = "ad" * 32

    def _research(self, mode, *, source_binding=None, **selection):
        request = {"selection": {"mode": mode, "purpose": "Investigate exact retained research.", **selection}}
        if source_binding is not None:
            request["source_binding"] = source_binding
        result = self._observe("research_query", **request)
        if result["items"]:
            self.assertEqual(result["next_cursor"], result["items"][0]["result"]["next_cursor"])
        return result

    def _candidate(self, identity):
        result = self._execute(RECORD_CANDIDATE, {
            "candidate_id": "candidate:" + identity, "proposal_kind": "lemma",
            "exact_statement": "operator-query-marker: finite diagnostic " + identity,
            "standing": {"status": "open", "basis": "An unverified finite fixture."},
        })
        self.assertEqual(result["status"], "completed", result)

    def test_candidate_reads_discover_current_exact_repairs_without_changing_proof(self):
        researcher = self._assignment("read.repairs")
        self._candidate("Original")
        self._candidate("original")
        original = "candidate:original"
        initial = self._research("read", ids=[original])
        before = initial["source_binding"]
        preserved = initial["items"][0]["result"]["items"][0]
        self.assertNotIn("linked_repair_candidates", preserved)

        def write(identity, relation=None, prior=original):
            value = {"candidate_id": "candidate:" + identity, "proposal_kind": "lemma",
                     "exact_statement": "Isolated claim " + identity,
                     "standing": {"status": "open", "basis": "Researcher proposal only."}}
            if relation:
                value["genealogy"] = [{"relation": relation, "candidate": {"id": prior, "revision": 1}}]
            result = self._execute(RECORD_CANDIDATE, value)
            self.assertEqual(result["status"], "completed", result)

        write("repair-1", "repair_of")
        write("repair-2", "repair_of")
        write("competing-argument", "alternative_to")
        write("ordinary-successor", "successor_of")
        write("wrong-case", "repair_of", "candidate:Original")
        active = self._research("read", ids=[original, original + "@1"])
        cut = active["source_binding"]
        expected = {"as_of_project_commit": cut["project_commit"],
                    "handles": ["candidate:repair-1@1", "candidate:repair-2@1"]}
        for item in active["items"][0]["result"]["items"]:
            self.assertEqual(item["linked_repair_candidates"], expected)
            self.assertNotIn("linked_complete_target_successors", item)
            self.assertEqual(item["readable_content"], preserved["readable_content"])
        matches = self._research("search", kinds=["candidate"], fields=["id"], query=original)["items"][0]["result"]["items"]
        original_hit = next(item for item in matches if item["id"] == original + "@1")
        self.assertEqual(original_hit["linked_repair_candidates"], expected)
        for mode in ("read", "history_read"):
            query = {"mode": mode, "purpose": "Recover the exact frozen argument.", "ids": [original + "@1"]}
            if mode == "history_read":
                query["include_raw_bodies"] = False
            read = deep_thaw(self.interface.execute_participant_research_read(
                {"mode": "retrieve", "selection": query}, binding=researcher,
                participant_query_context={"cursor_mac_key": self.key}))
            validate_participant_research_read_result(read)
            self.assertEqual(read["result"]["items"][0]["linked_repair_candidates"], expected)
        with mock.patch("research_core.mission_retrieval._CANDIDATE_LINK_PAGE_SIZE", 1):
            limited = self._research("read", ids=[original])["items"][0]["result"]["items"][0]
        notice = limited["linked_repair_candidates"]
        self.assertEqual(notice["handles"], expected["handles"][:1])
        query = notice["search"].copy()
        mode = query.pop("mode")
        query.pop("purpose")
        page = self._research(mode, source_binding=cut, page_size=1, **query)["items"][0]["result"]
        self.assertEqual(page["items"][0]["id"], expected["handles"][0])
        self.assertIsNotNone(page["next_cursor"])
        next_page = self._research(mode, source_binding=cut, page_size=1, cursor=page["next_cursor"],
                                  **query)["items"][0]["result"]
        self.assertEqual(next_page["items"][0]["id"], expected["handles"][1])

        self._organization("grant_maintenance", {"grant_id": "revise-repair", "grantee_kind": "participant",
            "grantee_id": self.role1["participant_id"], "scope": {"owner_kind": "candidate",
                "owner_id": "repair-2", "treatment_ids": None},
            "reason": "Reassess this one proposed repair."}, binding=self.role1)
        write("repair-2", "alternative_to")
        fresh = self._research("read", ids=[original])["items"][0]["result"]["items"][0]
        self.assertEqual(fresh["linked_repair_candidates"]["handles"], ["candidate:repair-1@1"])
        prior_id = "candidate:repair-2@1"
        head_id = "candidate:repair-2@2"
        changed = self._research("read", ids=[prior_id, head_id])
        latest_cut = changed["source_binding"]["project_commit"]
        old, head = changed["items"][0]["result"]["items"]
        newer = {"as_of_project_commit": latest_cut, "handle": head_id}
        self.assertEqual(old["newer_revision"], newer)
        self.assertNotIn("newer_revision", head)
        old_at_cut = self._research("read", ids=[prior_id], source_binding=cut)["items"][0]["result"]["items"][0]
        self.assertNotIn("newer_revision", old_at_cut)
        self.assertEqual(old["readable_content"], old_at_cut["readable_content"])
        history = self._research("history_search", source_families=["candidates"], fields=["id"], query="repair-2")
        hits = {item["id"]: item for item in history["items"][0]["result"]["items"]}
        self.assertEqual(hits[prior_id]["newer_revision"], newer)
        self.assertNotIn("newer_revision", hits[head_id])
        for mode in ("read", "history_read"):
            args = {"ids": [original + "@1"]}
            if mode == "history_read":
                args["include_raw_bodies"] = False
            then = self._research(mode, source_binding=before, **args)["items"][0]["result"]["items"][0]
            previously = self._research(mode, source_binding=cut, **args)["items"][0]["result"]["items"][0]
            self.assertNotIn("linked_repair_candidates", then)
            self.assertEqual(previously["linked_repair_candidates"], expected)
            self.assertEqual(previously["readable_content"], then["readable_content"])
        current_body = self.store.read_candidate_revision(mission_id="mission.1", candidate_id="original")
        self.assertNotIn("linked_repair_candidates", current_body["payload"])
        self.assertEqual(current_body["revision"], 1)

    def test_canonical_seed_read_and_operator_byte_pages_bind_the_same_exact_cut(self):
        handle = "canonical:claims/claim.T-001"
        observed = self._research("read", ids=[handle, handle + "@0", handle + "@1"])
        binding = observed["source_binding"]
        current, exact, absent = observed["items"][0]["result"]["items"]
        self.assertEqual(current["id"], handle + "@0")
        self.assertEqual(current["readable_content"], exact["readable_content"])
        self.assertEqual(absent["status"], "not_found")
        self.assertEqual(current["trust_class"], "authenticated_canonical_item")
        raw = current["readable_content"].encode("utf-8")
        document = json.loads(raw)
        self.assertEqual(document["revision"], 0)
        first = self._observe("exact_record", handle=handle, source_binding=binding, max_bytes=17)["items"][0]
        self.assertEqual(first["reference"], document["current_ref"])
        self.assertEqual(first["trust_class"], current["trust_class"])
        self.assertEqual(first["next_offset_bytes"], 17)
        self._candidate("operator-after-canonical-read")
        next_page = self._observe("exact_record", handle=handle + "@0", source_binding=binding,
                                  offset_bytes=17, max_bytes=13)["items"][0]
        self.assertEqual(next_page["sha256"], first["sha256"])
        self.assertEqual(base64.b64decode(first["content_base64"]), raw[:17])
        self.assertEqual(base64.b64decode(next_page["content_base64"]), raw[17:30])
        inventory = self._research("canonical_items", source_binding=binding)
        self.assertEqual(inventory["items"][0]["result"]["items"], [])

    def test_stopped_operator_reuses_current_history_search_and_trace_without_writer(self):
        first = self._context("operator-history", "Original operator investigation fixture.")
        self._context("operator-history", "Second operator investigation fixture.", previous=first)
        self._stop_fixture()
        before = deep_thaw(self.store.read_metadata())
        selections = [
            ("read", {"ids": ["mission:mission.1", "strategy:strategy.theta.1", "context:operator-history"]}),
            ("search", {"query": "operator-history", "fields": ["id"], "page_size": 5}),
            ("history_inventory", {"source_families": ["contexts"], "page_size": 5}),
            ("history_search", {"source_families": ["contexts"], "query": "operator-history", "fields": ["id"], "page_size": 5}),
            ("history_read", {"ids": ["context:operator-history@1"], "include_raw_bodies": False}),
            ("history_traverse", {"ids": ["context:operator-history@2"], "relationship_kinds": ["revision_predecessor"]}),
        ]
        with mock.patch.object(self.store, "claim_writer", side_effect=AssertionError("operator claimed writer")), \
             mock.patch.object(self.interface, "_writer_lease", side_effect=AssertionError("operator reissued writer")), \
             mock.patch.object(self.interface, "_direct_epoch_authority", side_effect=AssertionError("operator borrowed Epoch")), \
             mock.patch.object(self.interface, "_participant_authority", side_effect=AssertionError("operator borrowed participant")), \
             mock.patch.object(self.interface, "_participant_authority_in_snapshot", side_effect=AssertionError("operator borrowed participant snapshot")), \
             mock.patch.object(self.interface, "execute_participant_research_read", side_effect=AssertionError("operator impersonated participant reader")), \
             mock.patch.object(self.interface, "execute_participant_semantic_operation", side_effect=AssertionError("operator impersonated participant writer")), \
             mock.patch.object(self.interface, "execute_research_read", side_effect=AssertionError("operator impersonated worker")), \
             mock.patch.object(self.interface, "execute_semantic_operation", side_effect=AssertionError("operator entered root console")), \
             mock.patch.object(self.store, "read_direct_recovery_facts", side_effect=AssertionError("operator reconstructed all history")), \
             mock.patch.object(self.store, "read_retained_history_index", side_effect=AssertionError("operator scanned all history")):
            for mode, selection in selections:
                with self.subTest(mode=mode):
                    response = self._research(mode, **selection)
                    self.assertEqual(response["state"], "present")
                    result = response["items"][0]["result"]
                    self.assertEqual(result["mode"], mode)
                    self.assertTrue(result["items"])
                    if mode == "history_traverse":
                        self.assertEqual(result["items"][0]["id"], "context:operator-history@1")
                        self.assertEqual(result["items"][0]["edge_provenance"][0]["source_id"], "context:operator-history@2")
        self.assertEqual(deep_thaw(self.store.read_metadata()), before)

    def test_query_and_exact_reads_keep_selected_cut_across_later_writes(self):
        context = self._context("operator-cut", "Original fixed-cut account.")
        self._candidate("operator-a")
        self._candidate("operator-b")
        first = self._research("search", query="operator-query-marker", page_size=1)
        binding, cursor = first["source_binding"], first["next_cursor"]
        self.assertIsNotNone(cursor)
        original = self._research("read", ids=["context:operator-cut"], source_binding=binding)
        selected = self._research("selected_context", id="context:operator-cut@1",
            selection={"mode": "treatments", "treatment_ids": ["retained"]}, source_binding=binding)
        history_first = self._research("history_inventory", source_families=["candidates"], page_size=1,
                                       source_binding=binding)
        self.assertIsNotNone(history_first["next_cursor"])
        self._candidate("operator-c")
        self._context("operator-cut", "Later Context is outside the selected operator cut.", previous=context)
        self._context("operator-future", "This owner did not exist at the selected cut.")
        self._stop_fixture()
        before = deep_thaw(self.store.read_metadata())
        second = self._research("search", query="operator-query-marker", page_size=50,
                                source_binding=binding, cursor=cursor)
        self.assertEqual(second["source_binding"], binding)
        self.assertIsNone(second["next_cursor"])
        ids = [item["id"] for response in (first, second) for item in response["items"][0]["result"]["items"]]
        self.assertEqual(ids, ["candidate:operator-a@1", "candidate:operator-b@1"])
        old = self._research("read", ids=["context:operator-cut"], source_binding=binding)
        self.assertEqual(old["items"], original["items"])
        old_selected = self._research("selected_context", id="context:operator-cut@1",
            selection={"mode": "treatments", "treatment_ids": ["retained"]}, source_binding=binding)
        self.assertEqual(old_selected["items"], selected["items"])
        future = self._research("read", ids=["context:operator-cut@2", "context:operator-future",
            "context:operator-future@1", "candidate:operator-c", "candidate:operator-c@1"], source_binding=binding)
        self.assertTrue(all(item["status"] == "not_found" for item in future["items"][0]["result"]["items"]))
        from research_core.mission_interface import MissionInterfaceError
        with self.assertRaisesRegex(MissionInterfaceError, "not available.*read cut"):
            self._research("selected_context", id="context:operator-cut@2",
                selection={"mode": "treatments", "treatment_ids": ["retained"]}, source_binding=binding)
        current = self._research("read", ids=["context:operator-cut"])
        self.assertEqual(current["items"][0]["result"]["items"][0]["id"], "context:operator-cut@2")
        current_selected = self._research("selected_context", id="context:operator-cut@2",
            selection={"mode": "treatments", "treatment_ids": ["retained"]})
        self.assertIn("Later Context", current_selected["items"][0]["result"]["items"][0]["readable_content"])
        historical = self._research("history_inventory", source_families=["candidates"], page_size=50,
                                    source_binding=binding, cursor=history_first["next_cursor"])
        self.assertEqual(historical["source_binding"], binding)
        self.assertEqual([item["id"] for item in historical["items"][0]["result"]["items"]], ["candidate:operator-b@1"])
        fresh = self._research("search", query="operator-query-marker", page_size=50)
        self.assertGreater(fresh["source_binding"]["project_commit"], binding["project_commit"])
        self.assertEqual(len(fresh["items"][0]["result"]["items"]), 3)
        for changes in ({"query": "different query", "source_binding": binding},
                        {"query": "operator-query-marker", "source_binding": fresh["source_binding"]},
                        {"query": "operator-query-marker", "source_binding": {**binding, "root_identity": "different-root"}}):
            with self.subTest(changes=changes):
                expired = self._research("search", page_size=1, cursor=cursor, **changes)
                self.assertEqual(expired["state"], "expired")
                self.assertEqual(expired["items"], [])
        changed_key = self.interface.observe_mission({"operation": "research_query", "source_binding": binding,
            "selection": {"mode": "search", "purpose": "Continue", "query": "operator-query-marker", "cursor": cursor}},
            cursor_mac_key="bc" * 32)
        self.assertEqual(changed_key["state"], "expired")
        self.assertEqual(deep_thaw(self.store.read_metadata()), before)

    def test_exact_capture_and_annotation_reads_respect_cut_and_current_availability(self):
        def capture(identity):
            return self.interface.capture_participant_material_observation({
                "observation_id": identity, "material_kind": "output", "content": "Exact finite source " + identity,
            }, binding=self.role1)["material_id"]

        original = capture("operator-original")
        request = {"judgment": "reviewed_no_current_semantic_delta",
            "annotation_id": "capture-annotation:operator-cut", "captured_material_id": original,
            "artifact_ordinal": 0, "exact_scope": "The exact complete artifact.",
            "coverage": "complete_artifact", "lifecycle": "active"}
        annotated = self._execute(INTERPRET_MATERIAL, request)
        self.assertEqual(annotated["status"], "completed", annotated)
        artifact = "capture-artifact:" + original.removeprefix("capture:") + "#0"
        first = self._research("read", ids=[original, artifact, "capture-annotation:operator-cut"])
        self.assertTrue(all(item["status"] == "readable" for item in first["items"][0]["result"]["items"]))
        binding = first["source_binding"]
        removed = self._execute(INTERPRET_MATERIAL, {**request, "lifecycle": "removed"})
        self.assertEqual(removed["status"], "completed", removed)
        later = capture("operator-after-cut")
        later_artifact = "capture-artifact:" + later.removeprefix("capture:") + "#0"
        self._stop_fixture()
        before = deep_thaw(self.store.read_metadata())
        old = self._research("read", ids=[original, artifact, "capture-annotation:operator-cut"], source_binding=binding)
        self.assertEqual(old["items"], first["items"])
        absent = self._research("read", ids=[later, later_artifact, "capture-annotation:operator-cut@2"], source_binding=binding)
        self.assertTrue(all(item["status"] == "not_found" for item in absent["items"][0]["result"]["items"]))
        current = self._research("read", ids=[later, later_artifact, "capture-annotation:operator-cut"])
        self.assertTrue(all(item["status"] == "readable" for item in current["items"][0]["result"]["items"]))
        self.assertEqual(current["items"][0]["result"]["items"][-1]["id"], "capture-annotation:operator-cut@2")
        with mock.patch.object(self.store, "_raw_capture_artifact_read_authority",
                side_effect=RawCaptureArtifactUnavailableError(capture_id=original.removeprefix("capture:"),
                    artifact_ordinal=0, disposition="quarantined")):
            denied = self._research("read", ids=[artifact], source_binding=binding)
        self.assertEqual(denied["items"][0]["result"]["items"][0]["status"], "unavailable")
        self.assertEqual(deep_thaw(self.store.read_metadata()), before)

    def test_cut_selected_evidence_and_session_keep_exact_domain_validation(self):
        from types import SimpleNamespace
        from research_core import mission_retrieval

        for kind in ("evidence", "session"):
            reference = {"kind": kind, "identity": "selected", "revision": 1, "payload_sha256": "a" * 64}
            source = {"source_ordinal": 0, "capture_id": "source", "artifact_ordinal": 2,
                      "exact_scope": {"description": "The entire qualified finite source."}}
            owner = {"mission_id": "mission.1", "reference": reference, "document": {"account": "Exact meaning."}}
            domain = {**owner, **({"evidence_sources": [source]} if kind == "evidence" else {})}
            service = SimpleNamespace(_mission_id="mission.1", _parse_retrieval_id=lambda value: (kind, "selected", None),
                _store=SimpleNamespace(read_indexed_observation_owner=mock.Mock(return_value={"owner": owner}),
                    get_head=mock.Mock(side_effect=AssertionError("cut read selected current head"))),
                _read_recovery_owner_revision=mock.Mock(return_value=domain))
            with self.subTest(kind=kind), mock.patch.object(mission_retrieval, "_semantic_document",
                    return_value={"account": "Exact meaning."}):
                result = mission_retrieval._exact_read(service, kind + ":selected", source_project_commit=7)
                self.assertEqual(result["id"], kind + ":selected@1")
                service._store.read_indexed_observation_owner.assert_called_once_with(
                    mission_id="mission.1", kind=kind, identity="selected", revision=None, source_project_commit=7)
                service._read_recovery_owner_revision.assert_called_once_with(
                    kind=kind, identity="selected", revision=1,
                    **({"include_evidence_sources": True} if kind == "evidence" else {}))
                if kind == "evidence":
                    content = json.loads(result["readable_content"])
                    self.assertEqual(content["source_navigation"]["items"][0]["exact_scope"], source["exact_scope"])
                service._read_recovery_owner_revision.return_value = {
                    **domain, "reference": {**reference, "payload_sha256": "b" * 64}}
                with self.assertRaises(WorkspaceIntegrityError):
                    mission_retrieval._exact_read(service, kind + ":selected", source_project_commit=7)

    def test_selected_context_keeps_scoped_meaning_and_enclosing_qualifications(self):
        document = {
            "schema_version": 3, "kind": "first_class_context", "project_id": "project.rh", "mission_id": "mission.1",
            "context_id": "operator-context", "purpose": "Qualified finite result.", "question": "What transfers?",
            "treatments": {identity: {"question": "Does this transfer?", "account": account,
                "qualifications": ["Finite support only."], "sources": []}
                for identity, account in (("selected", "The exact retained result."), ("other", "UNSELECTED-TREATMENT"))},
            "exposed_treatments": [], "known_omissions": ["Uniform control is missing."], "restricted_uses": [],
            "restrictions": ["Assume n >= N."], "independence_treatment": {"treatment": "ordinary integrated judgment"},
        }
        saved = self._execute(RECORD_CONTEXT, {"mode": "scientific", "updates": [{
            "context_id": "context:operator-context", "expected_head": None, "create": document, "patch": None,
        }], "exposure_required": []})
        self.assertEqual(saved["status"], "completed", saved)
        self._stop_fixture()
        response = self._research("selected_context", id="context:operator-context@1",
                                  selection={"mode": "treatments", "treatment_ids": ["selected"]})
        content = json.loads(response["items"][0]["result"]["items"][0]["readable_content"])
        self.assertEqual(content["treatments"], {"selected": document["treatments"]["selected"]})
        self.assertEqual(content["context_qualifications"]["restrictions"], ["Assume n >= N."])
        self.assertNotIn("UNSELECTED-TREATMENT", json.dumps(content))

    def test_large_exact_research_result_is_complete_for_native_transport_paging(self):
        self._stop_fixture()
        response = self._research("read", ids=["strategy:strategy.theta.1"])
        complete = response["items"][0]["result"]
        exact_content = json.dumps({"exact_meaning": "x" * (1024 * 1024), "last_qualification": "Retain this ending."})
        complete["items"][0]["readable_content"] = exact_content
        with mock.patch.object(mission_observation, "research_retrieve",
                return_value=(complete, response["source_binding"]["project_commit"])):
            large = self._research("read", ids=["strategy:strategy.theta.1"], source_binding=response["source_binding"])
        self.assertEqual(large["state"], "present")
        self.assertEqual(large["items"][0]["result"]["items"][0]["readable_content"], exact_content)
        self.assertIsNone(large["next_cursor"])


class MissionObservationMigrationTests(unittest.TestCase):
    def test_migrated_root5_decisions_and_exact_evidence_sources_use_authenticated_index(self):
        from contextlib import ExitStack

        from research_core import mission_frontier, mission_retrieval
        from research_core import workspace_store as store_module
        from research_core.mission_interface import _formal_request_projection
        from research_core.mission_evidence import (
            RawCaptureArtifactInput,
            commit_evidence_meaning,
            commit_raw_capture,
            prepare_evidence_meaning,
            prepare_raw_capture,
        )
        from research_core.workspace_recovery import (
            _remove_tree,
            import_portable_backup_to_staging,
        )
        from test_workspace_schema10_migration import Schema10MigrationTests
        from test_workspace_schema12_migration import Schema12MigrationTests

        # The established BackupSet fixture supplies its required persisted
        # closure. The ordinary scientific records exercised below are distinct
        # from that reserved recovery/A1 material and predate both migrations.
        migration = Schema12MigrationTests(methodName="runTest")
        self.addCleanup(migration.doCleanups)
        source = migration._fixture(retained_root5=True)
        self.fixture = source
        old_strategy = source.store.get_head(store_module.TypedWorkspaceId(
            store_module.IdentityKind.STRATEGY, "strategy.recovery",
        ))
        self.assertIsNotNone(old_strategy)
        original_strategy = deep_thaw(source.store.read_strategy_revision(
            mission_id=source.mission_id, strategy_id="strategy.recovery", revision=1,
        ))
        from research_core.json_support import canonical_json_bytes

        original_typed_strategy = mission_frontier._stored_strategy(original_strategy)
        expected_strategy_document = mission_retrieval._semantic_document(
            "strategy", original_typed_strategy.record.document,
        )
        expected_strategy_document["formal_requests"] = _formal_request_projection(
            original_typed_strategy,
        )
        expected_strategy_document["portfolio_metrics"] = {
            "top_level_owner_refs": len(expected_strategy_document["owner_refs"]),
            "causal_inputs": len(expected_strategy_document["causal_inputs"]),
            "selected_bet_count": len(expected_strategy_document["selected_bets"]),
            "total_bet_owner_refs": sum(
                len(bet.get("owner_refs", ()))
                for bet in expected_strategy_document["selected_bets"]
            ),
            "selected_bets": [
                {
                    "index": idx,
                    "utf8_bytes": len(canonical_json_bytes(bet)),
                    "owner_refs": len(bet.get("owner_refs", ())),
                }
                for idx, bet in enumerate(expected_strategy_document["selected_bets"])
            ],
        }
        new_strategy = Schema10MigrationTests._advance_strategy_revision(
            self, source.store, command_id="observation.schema9.strategy",
            marker="retained-observation-decision",
        )
        self.assertIsNotNone(new_strategy)
        metadata = source.store.read_metadata()
        lease = source.store.claim_writer(
            owner="test.observation.schema9-source",
            creation_basis="retain ordinary observation source records",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=source.authority_digest,
        )
        exact_text = "retained root5 source δ😀\n".encode("utf-8")
        exact_binary = b"\x00\xffretained-root5\x00\xfe"
        try:
            capture = prepare_raw_capture(
                source.store, mission_id=source.mission_id,
                executive_epoch_id=source.epoch_id, capture_kind="output",
                observation_id="observation.schema9-source",
                assignment_id="observation.schema9-source",
                provenance={"kind": "migrated_observation_fixture"},
                completion={"lifecycle": "completed"},
                artifacts=(
                    RawCaptureArtifactInput(role="text_result", logical_name="retained.txt",
                        content_bytes=exact_text, media_type="text/plain", encoding="utf-8"),
                    RawCaptureArtifactInput(role="binary_result", logical_name="retained.bin",
                        content_bytes=exact_binary),
                ),
            )
            commit_raw_capture(source.store, cas=source.cas, record=capture,
                lease=lease, actor="test.observation.schema9-source")
            scopes = (
                CaptureScope(capture.capture_id, 1,
                    {"description": "  finite binary case only\n", "excluded": "uniform claim"}),
                CaptureScope(capture.capture_id, 0,
                    {"description": "δ😀 exact retained text", "lines": [1, 1]}),
            )
            evidence = None
            for selected_scopes in (scopes, (scopes[1],)):
                record = prepare_evidence_meaning(
                    authority=source.epoch_authority,
                    evidence_id="evidence.observation.retained-root5",
                    statement="Exact retained source fixture; no mathematical theorem.",
                    exact_scope="Synthetic retained artifacts only.",
                    strength="conditional", semantic_role="result",
                    authority_basis="Interpretation of the exact synthetic artifacts.",
                    sources=selected_scopes, non_inferences=("No RH conclusion follows.",),
                    expected_head_revision=None if evidence is None else evidence.revision,
                    expected_head_payload_digest=None if evidence is None else evidence.payload_digest,
                )
                commit_evidence_meaning(source.store, record=record,
                    lease=lease, actor="test.observation.schema9-source")
                evidence = record
        finally:
            source.release_writer(lease)
        self.assertEqual(source.store.read_metadata()["schema_version"], 9)
        backup = source.create_backup("observation-retained-root5-source")
        root6 = migration._migrate(backup, target=10, label="observation-root6")
        indexed = migration._migrate(root6, target=12, label="observation-indexed-root6")
        self.assertEqual(indexed.manifest.store.schema_version, 12)
        self.assertEqual(indexed.manifest.store.root_digest_version, 6)

        # Use the existing staging import owner to rebind the sealed BackupSet
        # into a disposable WAL workspace. Do not open/unseal the artifact as
        # an ordinary Store or mutate historical schema/transition witnesses.
        release_root, release_sha = source.installed_release_fixture()
        target_parent = source.root / "research-staging" / "workspaces"
        target_parent.mkdir(parents=True)
        target = (target_parent / source.mission_id).resolve(strict=False)
        self.addCleanup(_remove_tree, target, owned_parent=target_parent, ignore_errors=True)
        imported = import_portable_backup_to_staging(
            backup_directory=indexed.path, target_root=target,
            installed_release_root=release_root, installed_release_sha=release_sha,
            mission_id=source.mission_id, expected_backup_id=indexed.manifest.backup_id,
            expected_manifest_sha256=indexed.manifest.manifest_sha256,
        )
        self.assertEqual(imported.status, "staging_imported_quiesced")
        interface = fixtures.MissionInterface.open(target,
            expected_project_id=source.project_id, expected_mission_id=source.mission_id,
            canonical_snapshot=source.snapshot)
        store = interface._store
        before = deep_thaw(store.read_metadata())
        self.assertEqual(before["schema_version"], 12)
        self.assertEqual(before["root_digest_version"], 6)
        self.assertIsNone(before["current_writer_epoch"])
        with store.direct_recovery_read_scope():
            self.assertEqual(store.read_root_retrieval_cut()["route"],
                "migrated_root5_exhaustive_compatibility")
            prebootstrap_binding = mission_observation._binding(interface,
                store.read_observation_cut(
                    cut_project_commit=root6.manifest.store.project_commit_id))

        validator = Draft7Validator(json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))
        key = "be" * 32

        def observe(operation, *, expected_state="present", **selection):
            result = deep_thaw(interface.observe_mission(
                {"operation": operation, **selection}, cursor_mac_key=key))
            validator.validate(result)
            self.assertNotIn(key, json.dumps(result))
            self.assertEqual(result["state"], expected_state, result)
            return result

        # Only the actual read interval is guarded: migration/backup/full audit
        # may legitimately enumerate the source once while constructing the
        # authenticated index. Observation must never rediscover that history.
        with ExitStack() as guards:
            for name in ("_validated_journal_index", "_validated_transition_journal_chain",
                         "_direct_recovery_facts_from_connection",
                         "_require_historical_typed_revision_origin"):
                guards.enter_context(mock.patch.object(store_module, name,
                    side_effect=AssertionError(f"observation entered legacy history route: {name}")))
            guards.enter_context(mock.patch.object(store, "claim_writer",
                side_effect=AssertionError("observation acquired a writer")))
            guards.enter_context(mock.patch.object(interface, "reconstruct",
                side_effect=AssertionError("observation reconstructed all owners")))
            current = observe("current_decision")
            binding = current["source_binding"]
            self.assertEqual(binding["project_commit"], before["current_project_commit"])
            decision = current["items"][0]
            self.assertEqual(decision["mission"]["handle"], f"mission:{source.mission_id}@1")
            self.assertEqual(decision["strategy"]["handle"], "strategy:strategy.recovery@2")
            self.assertEqual(decision["strategy"]["semantic"]["integrated_comparison"],
                new_strategy.payload["integrated_comparison"])
            with mock.patch.object(store, "read_raw_capture_artifact_bytes",
                    side_effect=AssertionError("catalog loaded raw artifact bytes")):
                outputs = observe("catalog", collection="latest_outputs", page_size=50,
                    source_binding=binding)
                owners = observe("catalog", collection="owner_records", page_size=50,
                    source_binding=binding)
            selected_outputs = [item["value"] for item in outputs["items"]
                if item["value"]["handle"] == f"capture:{capture.capture_id}"]
            self.assertEqual(len(selected_outputs), 1)
            self.assertEqual(selected_outputs[0]["executive_epoch_id"], source.epoch_id)
            self.assertEqual(selected_outputs[0]["artifact_count"], 2)
            self.assertEqual(outputs["coverage"]["scope"], "selected_epoch_captured_outputs")
            self.assertIsNone(outputs["coverage"]["source_inventory_count"])
            owner_handles = {item["value"]["handle"] for item in owners["items"]}
            self.assertTrue({f"mission:{source.mission_id}@1", "strategy:strategy.recovery@2"}
                <= owner_handles)
            unavailable = observe("current_decision", source_binding=prebootstrap_binding,
                expected_state="unavailable")
            self.assertEqual(unavailable["reason"], "owner_content_index_not_introduced_at_cut")
            self.assertEqual(unavailable["items"], [])
            first = observe("decision_history", collection="strategies", page_size=1,
                source_binding=binding)
            self.assertIsNotNone(first["next_cursor"])
            second = observe("decision_history", collection="strategies", page_size=1,
                source_binding=binding, cursor=first["next_cursor"])
            self.assertIsNone(second["next_cursor"])
            self.assertEqual(first["items"][0]["after"]["revision"], 1)
            self.assertEqual(second["items"][0]["after"]["revision"], 2)
            self.assertEqual(second["items"][0]["before"], first["items"][0]["after"])
            self.assertEqual(first["items"][0]["temporal_status"], "historical_at_cut")
            self.assertEqual(second["items"][0]["temporal_status"], "current_at_cut")
            old = observe("exact_record", handle="strategy:strategy.recovery@1", source_binding=binding)
            self.assertEqual(json.loads(base64.b64decode(old["items"][0]["content_base64"]))[
                "integrated_comparison"], old_strategy.payload["integrated_comparison"])

            # Exercise the real root dispatcher without activating the imported
            # Mission: its independent live Epoch gate is covered by root-query
            # tests. This interval proves exact historical Strategy projection
            # uses the same authenticated cut/index as observation, not the
            # exhaustive legacy-origin reader guarded above.
            strategy_handle = "strategy:strategy.recovery@1"
            selection = {"mode": "read", "purpose": "retained Strategy decision",
                         "ids": [strategy_handle]}
            with mock.patch.object(interface, "_direct_epoch_authority", return_value=object()), \
                    mock.patch.object(mission_frontier, "_stored_strategy",
                        wraps=mission_frontier._stored_strategy) as stored_strategy:
                exact = mission_retrieval.root_retrieve(interface, selection,
                    executive_epoch_id=source.epoch_id)["items"][0]
            self.assertEqual(exact["status"], "readable")
            self.assertEqual(exact["id"], strategy_handle)
            self.assertEqual(json.loads(exact["readable_content"]), expected_strategy_document)
            self.assertEqual(deep_thaw(stored_strategy.call_args.args[0]), original_strategy)
            with store.direct_recovery_read_scope():
                cut = int(store.read_root_retrieval_cut()["project_commit"])
                with mock.patch.object(interface, "_mission_id", "mission.other"):
                    absent = mission_retrieval._exact_read(interface, strategy_handle,
                        source_project_commit=cut)
                self.assertEqual(absent["status"], "not_found")
                for failure in (store_module.OwnerContentIndexUnavailableError,
                                store_module.WorkspaceIntegrityError):
                    with self.subTest(index_failure=failure.__name__), \
                            mock.patch.object(store, "read_indexed_observation_owner",
                                side_effect=failure("unavailable or inconsistent index")), \
                            self.assertRaises(failure):
                        mission_retrieval._exact_read(interface, strategy_handle,
                            source_project_commit=cut)

            old_handle = "evidence:evidence.observation.retained-root5@1"
            with mock.patch.object(store, "read_raw_capture_artifact_bytes",
                    side_effect=AssertionError("Evidence navigation loaded raw bytes")):
                old = observe("exact_record", handle=old_handle, source_binding=binding)
                newest = observe("exact_record", handle="evidence:evidence.observation.retained-root5@2",
                    source_binding=binding)
            old_document = json.loads(base64.b64decode(old["items"][0]["content_base64"]))
            new_document = json.loads(base64.b64decode(newest["items"][0]["content_base64"]))
            expected = [{"ordinal": ordinal,
                "handle": f"capture-artifact:{scope.capture_id}#{scope.artifact_ordinal}",
                "exact_scope": deep_thaw(scope.exact_scope)} for ordinal, scope in enumerate(scopes)]
            self.assertEqual(old_document["source_navigation"]["items"], expected)
            self.assertEqual(new_document["source_navigation"]["items"], [{**expected[1], "ordinal": 0}])
            for ordinal, raw in ((0, exact_binary), (1, exact_text)):
                artifact = observe("exact_record", handle=expected[ordinal]["handle"],
                    source_evidence=old_handle, source_ordinal=ordinal, source_binding=binding)
                page = artifact["items"][0]
                self.assertEqual(base64.b64decode(page["content_base64"], validate=True), raw)
                self.assertEqual(page["sha256"], hashlib.sha256(raw).hexdigest())
                self.assertEqual(page["source_relation"]["exact_scope"], expected[ordinal]["exact_scope"])
                self.assertEqual(page["trust_class"], "untrusted_raw_material")
        self.assertEqual(deep_thaw(store.read_metadata()), before)


def producer_observation_fixture():
    """Ephemeral real Core producer fixture for remote cross-language tests only."""
    fixture = MissionObservationTests(methodName="runTest")
    fixture.setUpClass()
    temporary = tempfile.TemporaryDirectory()
    fixture.addCleanup(temporary.cleanup)
    root = Path(temporary.name)
    fixture.genesis_seed = fixtures._direct_genesis_fixture(
        project_id="project.riemann_hypothesis", mission_id="mission.example.rh.fixture6")
    fixture.interface = fixtures.MissionInterface.initialize_from_owner(
        root / "mission", project_id="project.riemann_hypothesis", mission_id="mission.example.rh.fixture6",
        canonical_snapshot=fixture.canonical, genesis_seed=fixture.genesis_seed,
        owner_command_id="observer-fixed-mission-producer-fixture")
    fixture.store = fixture.interface._store
    fixture.cas = fixtures.EvidenceCAS(fixture.store.paths)
    fixture.goal_thread_id = "goal-thread:observer-fixed-producer"
    fixture.goal_workspace = root / "goal-workspaces" / "fixed-producer"
    fixture.goal_workspace.mkdir(parents=True)
    try:
        # This is a current continuing Mission, not a historical Epoch replay.
        # Logical native identities below are synthetic fixture inputs; all
        # authority and scientific publication still pass through the real Store.
        from research_core.context_revision import issue_context_revision_v3, read_context_revision
        from research_core.mission_evidence import prepare_evidence_meaning, commit_evidence_meaning
        from research_core.participant_authority import authority_actor
        from research_core.participant_operations import participant_operation_scope

        interface = fixture.interface
        interface.admit_participant_runtime()
        def organization(operation, value):
            return interface.execute_organization_operation({
                "operation_id": "observer-producer." + operation,
                "operation": operation, "input": value,
            }, host_action=True)["result"]
        organization("bootstrap", {
            "participant_id": "participant.observer-producer", "launch_id": "launch.observer-producer",
            "mandate": "Prepare synthetic observation payloads; no RH claim.", "maintenance_scopes": [],
        })
        launch = fixture.store.read_mission_organization_record(
            interface._mission_id, "launch", "launch.observer-producer")
        organization("authorize_dispatch", {
            "launch_id": "launch.observer-producer", "expected_revision": launch["revision"],
            "expected_payload_digest": launch["payload_digest"], "dispatch_id": "dispatch.observer-producer",
        })
        materialized = organization("bind_materialization", {
            "launch_id": "launch.observer-producer", "dispatch_id": "dispatch.observer-producer",
            "execution_id": "execution.observer-producer", "native_thread_id": fixture.goal_thread_id,
        })
        participant = {key: materialized[key] for key in ("participant_id", "execution_id", "native_thread_id")}
        organization("report_execution", {**participant, "execution_state": "running"})
        capture = interface.capture_participant_material_observation({
            "observation_id": "observation:fixed-producer-source", "material_kind": "output",
            "content": 'Exact synthetic output. Quoted proof: {"closure":"δ😀"}',
        }, binding=participant)
        capture_id = capture["material_id"].removeprefix("capture:")
        authority = interface._participant_authority(participant)
        evidence = prepare_evidence_meaning(
            authority=authority, evidence_id="evidence.observer-boundary-fixture",
            statement="Exact source-navigation fixture.", exact_scope="Synthetic fixture only.",
            strength="conditional", semantic_role="result", authority_basis="Synthetic participant interpretation.",
            sources=(CaptureScope(capture_id, 0, {"description": "Exact synthetic boundary fixture; no RH claim."}),),
            interpreted_inputs=(), expected_dependency_heads={}, non_inferences=("No RH conclusion follows.",),
            expected_head_revision=None, expected_head_payload_digest=None,
        )
        with participant_operation_scope(mission_id=interface._mission_id,
                operation_id="observer-producer.evidence", binding=participant,
                request={"operation": "interpret_material", "input": {"evidence_id": evidence.evidence_id}}):
            commit_evidence_meaning(fixture.store, record=evidence, lease=interface._writer_lease(),
                actor=authority_actor(authority))
        evidence_handle = f"evidence:{evidence.evidence_id}@1"
        context = issue_context_revision_v3(
            authority=authority, context_id="context.observer.science",
            purpose="Synthetic Mission-wide understanding, not Strategy selection.",
            question="What remains established across the parent program?",
            treatments={"parent": {"question": "Which qualified result survives a scoped correction?",
                "account": "The parent question remains open; the finite result survives.",
                "qualifications": ["Finite support does not establish a uniform bound."], "sources": []}},
            exposed_treatments=[], known_omissions=[], restricted_uses=[],
            restrictions=["Synthetic structural fixture; no mathematical proof."],
            independence_treatment={"approach": "Synthetic fixture; no independence claim."},
        )
        result = interface.execute_participant_semantic_operation(fixture._request("record_context", {
            "mode": "scientific", "updates": [{"context_id": "context:context.observer.science",
                "expected_head": None, "create": deep_thaw(context.document), "patch": None}],
            "exposure_required": [],
        }), binding=participant, operation_id="observer-producer.context")
        fixture.assertEqual(result["status"], "completed", result)
        context = read_context_revision(fixture.store, context_id="context.observer.science")
        mission, _ = interface._resolve_owner_selector({"id": f"mission:{interface._mission_id}"})
        interface.bind_scientific_context_from_owner(
            expected_mission_revision=mission["revision"], expected_mission_payload_sha256=mission["payload_sha256"],
            expected_canonical_authority_digest=fixture.store.read_metadata()["canonical_authority_digest"],
            context_id="context.observer.science", expected_context_revision=context.revision,
            expected_context_payload_sha256=context.payload_digest,
        )
        current = fixture._observe("current_decision")
        binding = current["source_binding"]
        return {
            "current_decision": current,
            "decision_history": fixture._observe("decision_history", collection="strategies"),
            "exact_evidence": fixture._observe("exact_record", handle=evidence_handle, source_binding=binding),
            "exact_source": fixture._observe("exact_record", handle=f"capture-artifact:{capture_id}#0",
                source_evidence=evidence_handle, source_ordinal=0, source_binding=binding),
            "catalog": {collection: fixture._observe("catalog", collection=collection) for collection in sorted(mission_observation.COLLECTIONS)},
        }
    finally:
        fixture.doCleanups()


def verify_retained_seed_evidence_source(*, scratch_root, expected, prepared):
    """Prove one real retained relation through ordinary reads and private CLI.

    This observes the controller-admitted, already migrated/imported disposable
    root. The ordinary comparison invokes the exact-read owner, not public root
    authorization. The CLI proof is a real separate process with file transport;
    neither path starts an executive, claims a writer, or widens source access.
    Only closed identities, counts, hashes, and outcome facts leave this helper.
    """
    import re
    import secrets
    import subprocess

    from research_core.evidence_store import EvidenceCAS
    from research_core.executive_orientation import semantic_owner_document
    from research_core.json_support import canonical_json_bytes, loads_strict_json_bytes
    from research_core.mission_interface import MissionInterface
    from research_core.mission_retrieval import _exact_read

    def require(condition, code):
        if not condition:
            raise AssertionError(f"retained_seed_probe_{code}")

    def safe_code(value):
        return value if isinstance(value, str) and re.fullmatch(r"[a-z0-9_]{1,96}", value) else "unclassified"

    source, authority, target, operation = _retained_seed_paths(scratch_root, expected)
    require(isinstance(prepared, dict) and set(prepared) == {
        "schema_version", "status", "migration", "import", "selected",
    }, "setup_shape")
    require(prepared["schema_version"] == "mathematical_research.retained_seed_evidence_source_setup.v1"
        and prepared["status"] == "prepared", "setup_status")
    migration, imported = prepared["migration"], prepared["import"]
    require(isinstance(migration, dict) and isinstance(imported, dict), "setup_reports")
    source_report, migrated_report = migration["source"], migration["migrated"]
    require(migration["schema_version"] == "mathematical_research.staging_portable_migration_report.v3"
        and migration["status"] == "staging_migrated_side_by_side"
        and migration["source_generation_id"] == expected["source_generation_id"]
        and migration["source_release_sha"] == expected["source_release_sha"]
        and migration["migration_executor_release_sha"] == expected["candidate_release_sha"]
        and migration["migration_operation_id"] == operation
        and source_report["backup_id"] == expected["source_backup_id"]
        and source_report["manifest_sha256"] == expected["source_manifest_sha256"]
        and (source_report["schema_version"], source_report["root_digest_version"],
             migrated_report["schema_version"], migrated_report["root_digest_version"]) == (10, 6, 11, 6),
        "setup_source_binding")
    require(imported["status"] == "staging_imported_quiesced"
        and imported["project_id"] == "project.riemann_hypothesis"
        and imported["mission_id"] == "mission.example.rh.fixture6"
        and imported["backup_id"] == migrated_report["backup_id"]
        and imported["source_manifest_sha256"] == migrated_report["manifest_sha256"]
        and imported["source_database_sha256"] == migrated_report["database_sha256"]
        and imported["writer_lifecycle"] == "quiesced", "setup_import_binding")
    for report in (migration, imported):
        require(report["mission_mutations"] == 0 and report["provider_effect"] is False
            and report["canonical_effect"] == "none", "setup_effect_boundary")

    # The setup owner already performed complete source authentication. Rebind
    # this second process to those frozen database bytes before exact SQL
    # selection; do not repeat a whole-source semantic audit or inventory.
    source_digest = hashlib.sha256()
    with (source / "workspace.sqlite3").open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            source_digest.update(block)
    require(source_digest.hexdigest() == source_report["database_sha256"], "source_database_changed")
    selected, sources, original_artifact = _retained_source_selection(source)
    require(selected == prepared["selected"] and len(sources) > 0, "source_selection_changed")
    navigation = {
        "schema_version": "mathematical_research.evidence_source_navigation.v1",
        "relation": "recorded_capture_scopes",
        "items": [{"ordinal": item["source_ordinal"],
            "handle": f"capture-artifact:{item['capture_id']}#{item['artifact_ordinal']}",
            "exact_scope": item["exact_scope"]} for item in sources],
    }
    chosen = next((item for item in sources if item["source_ordinal"] == selected["source_ordinal"]), None)
    require(chosen is not None and chosen["capture_id"] == selected["capture_id"]
        and chosen["artifact_ordinal"] == selected["artifact_ordinal"]
        and hashlib.sha256(canonical_json_bytes(chosen["exact_scope"])).hexdigest() == selected["scope_sha256"],
        "source_scope_binding")
    evidence_handle = f"evidence:{selected['evidence_id']}@{selected['evidence_revision']}"
    artifact_handle = f"capture-artifact:{selected['capture_id']}#{selected['artifact_ordinal']}"
    reference = {"kind": "evidence", "identity": selected["evidence_id"],
        "revision": selected["evidence_revision"], "payload_sha256": selected["payload_sha256"]}
    interface = MissionInterface.open(target, "project.riemann_hypothesis", "mission.example.rh.fixture6",
        canonical_repo_root=authority)
    store, cas = interface._store, EvidenceCAS(interface._store.paths)
    before = deep_thaw(store.read_metadata())
    require((before["schema_version"], before["root_digest_version"]) == (11, 6)
        and before["lifecycle"] == "quiesced" and before["current_writer_epoch"] is None
        and before["root_identity"] == imported["target_root_identity"]
        and before["current_project_commit"] == imported["project_commit"]
        and before["current_root_digest"] == imported["project_root_digest"], "workspace_setup_changed")
    with store.direct_recovery_read_scope():
        exact = _exact_read(interface, evidence_handle)
        require(exact["status"] == "readable" and exact["id"] == evidence_handle, "ordinary_exact_unavailable")
        ordinary_document = loads_strict_json_bytes(exact["readable_content"].encode("utf-8"))
        meaning = deep_thaw(store.read_evidence_meaning_revision(selected["evidence_id"], selected["evidence_revision"]))
        require(meaning["payload_digest"] == selected["payload_sha256"]
            and tuple(meaning["sources"]) == sources, "ordinary_source_changed")
        owner_document = semantic_owner_document("evidence", meaning["record"])
        owner_document["source_navigation"] = navigation
        require(ordinary_document == owner_document, "ordinary_owner_document_differs")
    evidence_bytes = canonical_json_bytes(owner_document)
    artifact_arguments = {"cas": cas, "mission_id": "mission.example.rh.fixture6",
        "capture_id": selected["capture_id"], "artifact_ordinal": selected["artifact_ordinal"]}
    descriptor, artifact_bytes = store.read_raw_capture_artifact_bytes(**artifact_arguments)
    artifact_sha256 = hashlib.sha256(artifact_bytes).hexdigest()
    # The oracle comes from the authenticated original SQLite image, not the
    # same derivative reader used by the observed path. A shared wrong-artifact
    # selection must not make both sides of the roundtrip falsely agree.
    require(descriptor["blob_sha256"] == artifact_sha256 == original_artifact["sha256"]
        and len(artifact_bytes) == original_artifact["byte_length"], "artifact_original_identity")
    key = secrets.token_hex(32)
    validator = Draft7Validator(json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))

    def observe(request):
        with tempfile.TemporaryDirectory(prefix="retained-seed-observe-") as temporary:
            request_path, response_path = Path(temporary) / "request.json", Path(temporary) / "response.json"
            request_path.write_bytes(canonical_json_bytes({
                "schema_version": "mathematical_research.mission_host_bridge_request.v1",
                "action": "observe_mission",
                "binding": {"project_id": "project.riemann_hypothesis", "mission_id": "mission.example.rh.fixture6"},
                "payload": {"request": request, "cursor_mac_key": key,
                    "canonical_source": {"repo_root": str(authority), "release_sha": expected["source_release_sha"]}},
            }))
            executed = subprocess.run([sys.executable, str(REPO_ROOT / "scripts/tools/rh_mission.py"),
                "host-bridge", "--workspace-root", str(target), "--project-id", "project.riemann_hypothesis",
                "--mission-id", "mission.example.rh.fixture6", "--request", str(request_path),
                "--response", str(response_path), "--format", "json"],
                cwd=REPO_ROOT, capture_output=True, check=False)
            if executed.returncode != 0:
                code = "no_response"
                if response_path.is_file():
                    try:
                        failure = loads_strict_json_bytes(response_path.read_bytes())
                        errors = failure.get("errors") if isinstance(failure, dict) else None
                        if isinstance(errors, list) and errors and isinstance(errors[0], dict):
                            code = safe_code(errors[0].get("code"))
                    except (TypeError, ValueError, UnicodeError):
                        code = "invalid_response"
                raise AssertionError(f"retained_seed_probe_cli_exit_{executed.returncode}"
                    f"_{code}_stdout_bytes_{len(executed.stdout)}_stderr_bytes_{len(executed.stderr)}")
            require(executed.stdout == b"" and executed.stderr == b"", "cli_unexpected_output")
            response_bytes = response_path.read_bytes()
            require(key.encode("ascii") not in response_bytes, "cli_key_echo")
            try:
                envelope = loads_strict_json_bytes(response_bytes)
            except (TypeError, ValueError, UnicodeError):
                raise AssertionError("retained_seed_probe_cli_invalid_json") from None
            require(isinstance(envelope, dict) and envelope.get("status") == "ok"
                and envelope.get("errors") == [], "cli_error_envelope")
            result = envelope["data"]
            require(validator.is_valid(result), "cli_observation_schema")
            require(result["operation"] == request["operation"]
                and result["state"] == "present" and len(result["items"]) == 1,
                f"cli_observation_{safe_code(result['state'])}_{safe_code(result['reason'])}")
            return result

    current = observe({"operation": "current_decision"})
    binding = current["source_binding"]
    require(binding["root_identity"] == before["root_identity"]
        and binding["project_commit"] == before["current_project_commit"]
        and binding["root_digest"] == before["current_root_digest"], "cli_source_cut")

    def verify_pages(handle, expected_bytes, *, source_relation=None):
        offset, pages = 0, 0
        total_digest = hashlib.sha256()
        expected_digest = hashlib.sha256(expected_bytes).hexdigest()
        while True:
            request = {"operation": "exact_record", "handle": handle, "source_binding": binding,
                "offset_bytes": offset, "max_bytes": 65536}
            if source_relation is not None:
                request.update(source_evidence=evidence_handle, source_ordinal=selected["source_ordinal"])
            result = observe(request)
            require(result["source_binding"] == binding, "cli_page_cut_changed")
            page = result["items"][0]
            try:
                raw = base64.b64decode(page["content_base64"], validate=True)
            except (TypeError, ValueError):
                raise AssertionError("retained_seed_probe_cli_invalid_page_encoding") from None
            require(page["handle"] == handle and page["offset_bytes"] == offset
                and page["total_bytes"] == len(expected_bytes) and page["returned_bytes"] == len(raw)
                and page["sha256"] == expected_digest and page["page_sha256"] == hashlib.sha256(raw).hexdigest()
                and raw == expected_bytes[offset:offset + 65536], "cli_page_bytes_differ")
            require(page["source_relation"] == source_relation, "cli_page_source_relation")
            if source_relation is None:
                require(page["reference"] == reference and page["trust_class"] == "semantic_owner_projection",
                    "cli_evidence_reference")
            else:
                require(page["reference"] == {"capture_id": selected["capture_id"],
                    "artifact_ordinal": selected["artifact_ordinal"], "blob_sha256": artifact_sha256}
                    and page["trust_class"] == "untrusted_raw_material", "cli_artifact_reference")
            pages += 1
            offset += len(raw)
            total_digest.update(raw)
            expected_next = offset if offset < len(expected_bytes) else None
            require(page["next_offset_bytes"] == expected_next, "cli_page_extent")
            if expected_next is None:
                break
        require(offset == len(expected_bytes) and total_digest.hexdigest() == expected_digest, "cli_complete_extent")
        return pages

    verify_pages(evidence_handle, evidence_bytes)
    artifact_pages = verify_pages(artifact_handle, artifact_bytes, source_relation={
        "evidence_reference": reference, "source_ordinal": selected["source_ordinal"],
        "exact_scope": chosen["exact_scope"],
    })
    after_descriptor, after_bytes = store.read_raw_capture_artifact_bytes(**artifact_arguments)
    require(len(after_bytes) == len(artifact_bytes) and hashlib.sha256(after_bytes).hexdigest() == artifact_sha256
        and after_descriptor["blob_sha256"] == artifact_sha256, "artifact_changed")
    require(deep_thaw(store.read_metadata()) == before, "workspace_metadata_changed")
    return {
        "schema_version": "mathematical_research.retained_seed_evidence_source_probe.v1",
        "status": "verified", "selected": selected, "source_count": len(sources),
        "source_navigation_sha256": hashlib.sha256(canonical_json_bytes(navigation)).hexdigest(),
        "artifact_sha256": artifact_sha256, "artifact_bytes": len(artifact_bytes),
        "artifact_pages": artifact_pages, "ordinary_exact_owner_equal": True,
        "host_exact_evidence_equal": True, "host_source_bytes_equal": True,
        "workspace_metadata_unchanged": True, "mission_mutations": 0,
        "provider_effect": False, "canonical_effect": "none",
    }


if __name__ == "__main__":
    unittest.main()
