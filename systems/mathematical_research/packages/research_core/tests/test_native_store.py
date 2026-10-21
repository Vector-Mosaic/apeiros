"""Production profile/cold-open tests; execute only on the RH staging owner.

The small fixture uses the native import control to populate index facts. This
tests profile publication and ordinary runtime consumers, not resumable bulk
construction or independent source qualification. Its real authenticated freeze
starts from a sealed verified database export, not BackupSet/materializer, Capture
corpus, ASR or filesystem-capability qualification. No profile monkeypatch exists.
"""
from __future__ import annotations

from contextlib import closing
from copy import deepcopy
from dataclasses import asdict
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock
import uuid

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for path in (PACKAGE_ROOT, TEST_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from research_core import native_store as native
from research_core import native_store_profile as profile
from research_core import owner_content_access as access
from research_core import workspace_schema as schema
from research_core import workspace_store as store_module
from research_core.operation_timing import capture_operation_timing
from research_core.owner_content_projection import projection_profile_digest
from research_core.workspace_paths import WorkspacePaths


class NativeDescriptorTests(unittest.TestCase):
    def test_publication_request_binds_semantic_projection_not_native_physical_profile(self):
        from research_core.json_support import canonical_json_bytes
        from research_core.retained_rebuild_contract import request_digest
        from research_core.retained_rebuild_job import RetainedJob
        from test_retained_rebuild_job import request_fixture

        request = request_fixture()
        request["software"]["projection_digest"] = projection_profile_digest()
        bridge = SimpleNamespace(library_sha256=request["software"]["native_sha256"], profile_digest="b" * 64)
        self.assertNotEqual(request["software"]["projection_digest"], bridge.profile_digest)
        source_tail = {key: request["source"][key] for key in (
            "project_id", "project_commit", "root_digest", "transition_head_digest", "canonical_authority_digest")}
        with closing(sqlite3.connect(":memory:", isolation_level=None)) as connection:
            connection.execute("BEGIN")
            RetainedJob.initialize(connection, request)
            before = connection.total_changes
            self.assertEqual(profile._job_request(connection, request_digest(request), source_tail, bridge), request)
            self.assertEqual(connection.total_changes, before)
            for field, value in (("projection_digest", bridge.profile_digest),
                                 ("projection_digest", "0" * 64), ("native_sha256", "0" * 64),
                                 ("format_id", "another-format")):
                changed = deepcopy(request)
                changed["software"][field] = value
                digest = request_digest(changed)
                connection.execute("UPDATE rhx_rebuild_job SET request_sha256=?,request_json=? WHERE singleton=1",
                                   (digest, canonical_json_bytes(changed).decode("utf-8")))
                before = connection.total_changes
                # The outer identity is also updated: rejection must reach the
                # source/software binding rather than merely a stale digest.
                with self.subTest(field=field, value=value), self.assertRaises(store_module.WorkspaceIntegrityError):
                    profile._job_request(connection, digest, source_tail, bridge)
                self.assertEqual(connection.total_changes, before)
                self.assertFalse(profile.has_profile(connection))

    def test_closed_shape_is_not_profile_admission(self):
        value = dict(contract_version=1, prototype="rhx-index-v1",
            projection_profile_digest="1" * 64, generation=1, root_digest="2" * 64)
        self.assertEqual(native.validate_descriptor(value), value)
        with self.assertRaises(ValueError):
            native.validate_descriptor(value, "3" * 64)
        for change in ({"generation": True}, {"generation": 0}, {"extra": 1}, {"root_digest": ""}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                native.validate_descriptor({**value, **change})
        with closing(sqlite3.connect(":memory:")) as connection:
            with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "no persisted"):
                profile.index(connection, value)

    def test_lexical_fetch_limit_tracks_remaining_demand(self):
        descriptor = dict(contract_version=1, prototype="rhx-index-v1",
            projection_profile_digest="1" * 64, generation=1, root_digest="2" * 64)
        rows = [{"key": ["context", f"context.{number}", 1], "value": {
            "reference": f"context:context.{number}@1", "payload_digest": "3" * 64,
            "origin_commit": 1, "source_origin_commit": None, "metadata": {},
            "positions": [0], "field_length": 6}} for number in range(3)]
        requests = []

        def read(name, actual_descriptor, request):
            self.assertEqual(name, "rhx_read")
            self.assertEqual(actual_descriptor, descriptor)
            requests.append(dict(request))
            remaining = [row for row in rows if request["after"] is None
                or tuple(row["key"]) > tuple(request["after"])]
            page = remaining[:request["limit"]]
            more = len(remaining) > len(page)
            return {"items": page, "has_more": more,
                "next_after": page[-1]["key"] if more else None}

        bridge = SimpleNamespace(connection=None, profile_digest="1" * 64, call=read)
        index = native.NativeIndex(bridge, descriptor, source_cut=5)
        arguments = dict(directory_prefix=("lexical", "project", "mission",
            "current_at_cut", "root", "context", "content"),
            query="needle", origin_commit_at_most=5)
        demand = 2
        with closing(index.search_field(**arguments, fetch_limit=lambda: demand)) as stream:
            first = next(stream)
            self.assertEqual(len(requests), 1)
            demand = 1
            second = next(stream)
            self.assertEqual(len(requests), 1)  # consume the buffered second row
            third = next(stream)
            self.assertEqual([request["limit"] for request in requests], [2, 1])
            self.assertEqual(requests[-1]["after"], rows[1]["key"])
            self.assertIsNone(next(stream, None))
        expected = (first, second, third)
        self.assertTrue(all(request["op"] == "search_field_at_cut"
            and request["origin_commit_at_most"] == 5 for request in requests))
        for hint in (None, lambda: 1001):
            requests.clear()
            self.assertEqual(tuple(index.search_field(**arguments, fetch_limit=hint)), expected)
            self.assertEqual([request["limit"] for request in requests], [128])
        for invalid in (0, -1, True):
            requests.clear()
            with self.subTest(demand=invalid), self.assertRaisesRegex(ValueError, "fetch demand"):
                tuple(index.search_field(**arguments, fetch_limit=lambda: invalid))
            self.assertEqual(requests, [])

    def test_schema_omits_only_the_derived_index_and_is_closed(self):
        scientific = profile.scientific_schema_objects()
        self.assertFalse(any(row["name"].startswith("rhx_") for row in scientific))
        scientific[0]["sql"] = "caller mutation"
        self.assertNotEqual(profile.scientific_schema_objects()[0]["sql"], "caller mutation")
        main, temporary = profile.expected_schema_objects()
        names = {row["name"] for row in main}
        self.assertNotIn("owner_content_index_node", names)
        self.assertIn("transition_journal", names)
        self.assertIn("rhx_store_profile", names)
        self.assertIn("rhx_rebuild_job", names)
        self.assertEqual({row["name"] for row in temporary}, {
            "rhx_stage_control", "rhx_stage_pages", "rhx_stage_blobs", "rhx_stage_blob_refs",
            "rhx_temporal_events", "rhx_temporal_scratch", "rhx_save_scratch"})

    def test_experimental_witness_is_not_production_runtime_admission(self):
        with closing(sqlite3.connect(":memory:")) as connection:
            connection.execute(profile.WITNESS_DDL)
            connection.execute("INSERT INTO rhx_store_profile VALUES(1,?,?)",
                ('{"prototype":"rhx-store-profile-v1"}', "0" * 64))
            self.assertTrue(profile.has_profile(connection))
            self.assertFalse(profile.requires_runtime(connection))
            with self.assertRaises(ValueError):
                native.bridge_for(connection)
            connection.execute("UPDATE rhx_store_profile SET witness_json=?",
                (json.dumps({"profile": profile.TAG}),))
            self.assertTrue(profile.requires_runtime(connection))
            # A routing hint never installs a bridge or authenticates the Store.
            with self.assertRaises(ValueError):
                native.bridge_for(connection)


@unittest.skipUnless(os.environ.get("RH_NATIVE_INDEX_LIBRARY") and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the exact staging-admitted native library")
class NativeStoreColdOpenTests(unittest.TestCase):
    def fixture(self):
        from test_workspace_store_successor_writes import SuccessorWorkspaceWriterTests
        fixture = SuccessorWorkspaceWriterTests(methodName="runTest")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        return fixture

    @staticmethod
    def quiesce(fixture):
        metadata = fixture.store.read_metadata()
        fixture.store.release_writer(fixture.lease,
            expected_project_commit=metadata["current_project_commit"],
            expected_root_digest=metadata["current_root_digest"],
            expected_canonical_authority_digest=metadata["canonical_authority_digest"])

    @staticmethod
    def history_rows(connection, cut):
        return {table: tuple(tuple(row) for row in connection.execute(
            f"SELECT * FROM {table} WHERE {column}<=? ORDER BY {column}", (cut,)))
            for table, column in (("project_commit", "commit_no"),
                ("transition_journal", "project_commit_no"), ("command_result", "project_commit_no"))}

    def frozen_source(self, fixture, *, before_freeze=None):
        """Real source authentication/preparation, not a fabricated freeze token.

        This fixture starts at the Store's verified database export. It does not
        qualify BackupSet admission or the retained bulk builder: manifest_sha256
        binds a clearly named test export envelope, not a BackupSet manifest.
        The filesystem capability pin likewise binds a fixture-only declaration,
        not a passed capability; this request is never used by the CLI or CAS
        materializer. Source authentication and native preparation are real.
        """
        from research_core import workspace_recovery as recovery
        from research_core.retained_rebuild_contract import REQUEST_SCHEMA, request_digest
        from research_core.retained_rebuild_extraction import ExtractionStage, verify_frozen
        from research_core.retained_rebuild_input import _identity, _plain
        from research_core.retained_rebuild_native import NativeBulk
        from research_core.retained_rebuild_runs import RunFiles
        # Reuse the existing staging-bound fixture seam. The runner authenticates
        # this module's exact archive path and supplies its admitted release SHA;
        # ordinary checkout use retains the owner's Git/bundle verification.
        from test_workspace_recovery import resolve_verified_test_source_commit
        root = Path(tempfile.mkdtemp(prefix="native-freeze-", dir=fixture.temporary.name))
        self.addCleanup(recovery._remove_tree, root, owned_parent=Path(fixture.temporary.name), ignore_errors=True)
        source_root = root / "verified-export"
        source_root.mkdir()
        source_database = source_root / "workspace.sqlite3"
        report = fixture.store.export_verified_backup(source_database)
        recovery._make_owner_read_only(source_database)
        recovery._apply_windows_write_deny(source_database, deny_delete=False)
        exported = asdict(report)
        exported["target"] = str(report.target)
        envelope = store_module.canonical_payload({"schema": "native-store-test-verified-export.v1", "export": exported})
        filesystem_fixture = store_module.canonical_payload({
            "schema": "native-store-test-no-filesystem-qualification.v1",
            "scope": "export-only-profile-fixture",
            "filesystem_capability_qualified": False,
        })
        working = schema._connect_workspace(root / "extraction.sqlite3")
        self.addCleanup(working.close)
        bridge = native.attach(working)
        release, _ = resolve_verified_test_source_commit(PACKAGE_ROOT.parents[3])
        request = dict(schema=REQUEST_SCHEMA, job_id=uuid.uuid4().hex,
            source=dict(backup_root=str(source_root), manifest_sha256=envelope.sha256,
                database_sha256=report.backup_sha256, project_id=report.project_id,
                project_commit=report.project_commit, root_digest=report.root_digest,
                transition_head_digest=report.transition_head_digest,
                canonical_authority_digest=report.canonical_authority_digest, captured_at=report.created_at),
            software=dict(release_sha=release, native_sha256=bridge.library_sha256,
                format_id=native.FORMAT_ID, projection_digest=projection_profile_digest(),
                filesystem_capability_sha256=filesystem_fixture.sha256,
                algorithm_id="native-cold-open-fixture"),
            resources=dict(workers=1, memory_bytes=16 * 1024 * 1024, disk_reserve_bytes=0,
                unit_target_ms=1000, stop_timeout_seconds=10))
        bulk = NativeBulk(working, dict(build_digest=request_digest(request), workers=1, max_inflight=2,
            memory_bytes=request["resources"]["memory_bytes"], max_chunk_bytes=4096,
            max_frame_payload=2 * 1024 * 1024, max_batch_input=1024 * 1024,
            max_batch_frames=2, max_response_bytes=2 * 1024 * 1024, max_call_ms=50))
        stage = ExtractionStage(source_database, working, request,
            source_file_identity=_identity(_plain(source_database, protected=True)), native=bulk,
            files=RunFiles(root / "runs", max_segment_bytes=2 * 1024 * 1024),
            initialize=True, field_chunk_bytes=4096)
        self.addCleanup(stage.close)
        deadline = time.monotonic() + 120
        for _ in range(10000):
            self.assertLess(time.monotonic(), deadline, "tiny real extraction fixture exceeded its time bound")
            progress = stage.step({"max_units": 128, "max_bytes": 8 * 1024 * 1024})
            self.assertLessEqual(progress["required_bytes"], 8 * 1024 * 1024)
            if progress["complete"]:
                break
        else:
            self.fail("tiny real extraction fixture exceeded its unit bound")
        if before_freeze is not None:
            before_freeze(stage)
        frozen = verify_frozen(stage.freeze(), request)
        self.addCleanup(frozen.close)
        return frozen, request

    def test_capture_original_bytes_survive_freeze_and_native_json_rejects_lost_input(self):
        """Real source/preparation and JSON reducer, not all field assembly.

        This tiny verified-export fixture is not BackupSet/ASR or whole-builder
        qualification. Corrupt copies below never impersonate a frozen owner.
        """
        from research_core import retained_rebuild_extraction as extraction
        from research_core.retained_rebuild_contract import RebuildContractError, request_digest, safe_failure
        from research_core.retained_rebuild_native import NativeConstruction
        from research_core.retained_rebuild_runtime import connect_working
        fixture = self.fixture()
        capture_id = fixture._commit_raw_capture(suffix="OriginalCase")
        self.quiesce(fixture)
        captured = {}

        def before_freeze(stage):
            connection = stage.connection
            row = connection.execute(
                "SELECT f.source_id,f.utf8,f.byte_count,f.sha256 FROM rebuild_source_field f "
                "JOIN rebuild_source_group g ON g.descriptor_source_id=f.source_id "
                "WHERE f.field_no=2").fetchone()
            self.assertIsNotNone(row)
            source_id, raw, size, digest = tuple(row)
            self.assertIs(type(raw), bytes)
            self.assertEqual(len(raw), size)
            self.assertNotEqual(raw, raw.decode("utf-8").casefold().encode("utf-8"))
            self.assertEqual(json.loads(raw)["id"], f"capture:{capture_id}")
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM rebuild_source_field f WHERE utf8 IS NOT NULL AND NOT "
                "(field_no=2 AND EXISTS(SELECT 1 FROM rebuild_source_group g "
                "WHERE g.descriptor_source_id=f.source_id))").fetchone()[0], 0)
            captured.update(source_id=source_id, raw=raw, size=size, digest=digest)
            # Closure must reject released bytes, TEXT coercion and truncation,
            # even if all preparation receipts and final lexical cursors exist.
            for value in (None, raw.decode("utf-8"), raw[:-1]):
                connection.execute("BEGIN IMMEDIATE")
                try:
                    connection.execute("UPDATE rebuild_source_field SET utf8=? WHERE source_id=? AND field_no=2",
                                       (value, source_id))
                    cursor = extraction._initial_state()
                    cursor["field_after"] = [source_id, 1]
                    cursor["fields_checked"] = 1  # Exercise this exact later field boundary.
                    with self.assertRaises(RebuildContractError):
                        stage._field(cursor, 1024 * 1024)
                finally:
                    connection.execute("ROLLBACK")
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute("UPDATE rebuild_source_item SET kind='context' WHERE source_id=?", (source_id,))
                cursor = extraction._initial_state()
                cursor["field_after"] = [source_id, 1]
                cursor["fields_checked"] = 1
                with self.assertRaises(store_module.WorkspaceIntegrityError):
                    stage._field(cursor, 1024 * 1024)
            finally:
                connection.execute("ROLLBACK")

        frozen, request = self.frozen_source(fixture, before_freeze=before_freeze)
        retained = frozen.connection.execute(
            "SELECT utf8 FROM rebuild_source_field WHERE source_id=? AND field_no=2", (captured["source_id"],)).fetchone()[0]
        self.assertEqual(retained, captured["raw"])
        root = Path(fixture.temporary.name)
        binding, scope = list(bytes.fromhex(request_digest(request))), list(b"capture-json-guard")
        with closing(connect_working(root / "json-target.sqlite3", create=True)) as connection:
            native.attach(connection)
            connection.execute("ATTACH DATABASE ? AS rebuild_source", (frozen.path.as_uri() + "?mode=ro&immutable=1",))
            connection.execute("BEGIN IMMEDIATE")
            for statement in profile.declared_schema()["main"]:
                connection.execute(statement)
            builder = NativeConstruction(connection)
            builder.construct({"action": "prepare", "first_page": 1})
            builder.reduce({"action": "prepare"})
            # Preserve small emitted edge facts in this test-owned transaction;
            # this is not final Store publication or a run-pump qualification.
            connection.execute("CREATE TABLE fixture_json_edges(seq INTEGER PRIMARY KEY,stream BLOB,key BLOB,value BLOB)")
            initial = builder.reduce({"action": "initialize", "scope": scope, "binding": binding,
                "initialization": {"kind": "json", "source_id": captured["source_id"]}})
            self.assertEqual(initial["total_bytes"], captured["size"])
            connection.execute("COMMIT")
            for _ in range(64):
                connection.execute("BEGIN IMMEDIATE")
                result = builder.reduce({"action": "step", "scope": scope, "binding": binding,
                    "budget": {"max_units": 1, "max_millis": 1000, "max_output_bytes": 2 * 1024 * 1024}})
                count = connection.execute("SELECT count(*) FROM rhx_bulk_output").fetchone()[0]
                self.assertLessEqual(count, 128)
                connection.execute("INSERT INTO fixture_json_edges SELECT seq,stream,key,value FROM rhx_bulk_output")
                connection.execute("DELETE FROM rhx_bulk_output")
                connection.execute("COMMIT")
                if result["step"]["completed"]:
                    break
            else:
                self.fail("tiny Capture JSON reducer did not finish its bounded steps")
            reference_raw, receipt = connection.execute(
                "SELECT reference,receipt FROM rhx_rebuild_json WHERE source_id=?", (captured["source_id"],)).fetchone()
            reference = json.loads(reference_raw)
            self.assertEqual((reference["sha256"], reference["utf8_bytes"]), (captured["digest"], captured["size"]))
            self.assertTrue(receipt)
            self.assertEqual(frozen.connection.execute(
                "SELECT utf8 FROM rebuild_source_field WHERE source_id=? AND field_no=2", (captured["source_id"],)).fetchone()[0],
                captured["raw"])
            connection.execute("DETACH DATABASE rebuild_source")
            # A deliberately corrupt small copy tests the native ingress too;
            # the protected, issued source and its original bytes stay intact.
            bad_path = root / "json-corrupt-source.sqlite3"
            with closing(sqlite3.connect(bad_path)) as bad:
                frozen.connection.backup(bad)
            for index, value in enumerate((None, captured["raw"].decode("utf-8"), captured["raw"][:-1])):
                with self.subTest(invalid_input=index):
                    with closing(sqlite3.connect(bad_path)) as bad:
                        bad.execute("UPDATE rebuild_source_field SET utf8=? WHERE source_id=? AND field_no=2",
                                    (value, captured["source_id"]))
                        bad.commit()
                    connection.execute("ATTACH DATABASE ? AS rebuild_source", (bad_path.as_uri() + "?mode=ro&immutable=1",))
                    connection.execute("BEGIN IMMEDIATE")
                    try:
                        with self.assertRaises(sqlite3.DatabaseError) as caught:
                            builder.reduce({"action": "initialize", "scope": list(b"bad-json" + bytes([index])),
                                "binding": binding, "initialization": {"kind": "json", "source_id": captured["source_id"]}})
                        cause = safe_failure(caught.exception)["causes"][0]
                        self.assertEqual((cause["operation"], cause["reason"]), ("rebuild_reduce", "invalid_source"))
                    finally:
                        connection.execute("ROLLBACK")
                        connection.execute("DETACH DATABASE rebuild_source")

    def introduce(self, fixture, *, rollback=False, target_paths=None):
        # Test source authentication and timeline are deliberately independent of
        # production profile discovery. The scope never installs global patches.
        from rust_store_profile import authenticated_source_scope
        from rust_store_temporal_source import TemporalSourceHistory
        frozen, request = self.frozen_source(fixture)
        paths = target_paths or fixture.store.paths
        with closing(schema._connect_workspace(paths.database)) as connection:
            bridge = native.attach(connection)
            connection.execute("BEGIN IMMEDIATE")
            try:
                fixture.store._verify_current_boundary(connection)
                metadata = dict(connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone())
                old_schema = schema.verify_schema_contract(connection)
                old_rows = self.history_rows(connection, metadata["current_project_commit"])
                def send(payload):
                    return json.loads(connection.execute("SELECT rhx_import(?)", (json.dumps(payload),)).fetchone()[0])
                with authenticated_source_scope(connection, project_id=fixture.store.project_id, verified_schema=old_schema), closing(sqlite3.connect(":memory:")) as history_db:
                    history = TemporalSourceHistory(history_db, project_id=fixture.store.project_id,
                        cut=metadata["current_project_commit"])
                    send({"action": "begin", "temporal": {"project_id": fixture.store.project_id,
                        "source_cut": metadata["current_project_commit"], "target_cut": metadata["current_project_commit"] + 1}})
                    for scope, lane in (("retained_history", "retained"), ("current_at_cut", "current")):
                        for source in access.iter_authenticated_sources(connection, project_id=fixture.store.project_id,
                                source_project_commit=metadata["current_project_commit"], revision_scope=scope):
                            history.add_source(source, current=lane == "current")
                            send({"action": "append", "retained": [], "current": [], lane: [native._source(source)]})
                    history.add_journals(connection, store_module._ACTIVE_AUDIT_JOURNAL_INDEX.get().journals)
                    history.build()
                    for event in history.events():
                        send({"action": "temporal_events", "events": [event]})
                    descriptor = send({"action": "temporal_finish"})
                bridge.call("rhx_finalize", None, descriptor)
                connection.execute("DROP TABLE owner_content_index_node")
                for statement in profile.declared_schema()["store"]:
                    connection.execute(statement)
                request_payload = store_module.canonical_payload(request)
                connection.execute("INSERT INTO rhx_rebuild_job VALUES(1,?,?,?)", (request_payload.sha256, request_payload.text, "{}"))
                next_epoch = connection.execute("SELECT COALESCE(MAX(epoch),0)+1 FROM writer_epoch").fetchone()[0]
                value = profile.publish_profile(connection, source_metadata=metadata, source_schema=old_schema,
                    frozen_extraction=frozen, descriptor=descriptor, command_id="native.production.introduction",
                    actor="native-retained-test-publication", writer_epoch=next_epoch, created_at="2026-10-07T00:00:00+00:00",
                    target_paths=target_paths)
                self.assertEqual(self.history_rows(connection, metadata["current_project_commit"]), old_rows)
                if rollback:
                    connection.execute("ROLLBACK")
                else:
                    connection.execute("COMMIT")
                return value
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise

    def copy_fixture(self, fixture):
        # Real SQLite backup and immutable payload copy, confined to this small
        # staging fixture. No runtime factory or physical identity is patched.
        root = Path(fixture.temporary.name) / "native-copy"
        root.mkdir()
        paths = WorkspacePaths.from_root(root)
        with fixture.store.snapshot_connection() as source, closing(sqlite3.connect(paths.database)) as target:
            source.backup(target)
        shutil.copytree(fixture.store.paths.cas_sha256, paths.cas_sha256)
        return paths

    def seal_fixture(self, paths):
        from research_core import workspace_recovery as recovery
        with closing(schema._connect_workspace(paths.database)) as connection:
            result = tuple(connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone())
            self.assertEqual(result[0], 0)
            self.assertEqual(result[1], result[2])
            self.assertEqual(connection.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
        recovery._make_owner_read_only(paths.database)
        recovery._apply_windows_write_deny(paths.database, deny_delete=False)
        def unprotect():
            recovery._remove_windows_write_deny(paths.database)
            recovery._make_owner_writable(paths.database)
        self.addCleanup(unprotect)
        self.assertFalse(any(os.path.lexists(str(paths.database) + suffix)
                             for suffix in ("-wal", "-shm", "-journal")))

    def _profile_read_fixture(self):
        fixture = self.fixture()
        fixture._commit_context(context_id="context.profile-read", payload={"purpose": "original snapshot"},
            command_id="native.profile-read.original", expected_revision=None, expected_digest=None)
        self.quiesce(fixture)
        introduction = self.introduce(fixture)
        fixture.store = store_module.WorkspaceStore.open(fixture.store.paths)
        return fixture, introduction

    def test_direct_snapshot_profile_reuses_proof_without_mutable_aliases(self):
        fixture, introduction = self._profile_read_fixture()
        other_store = store_module.WorkspaceStore.open(fixture.store.paths)
        with (
            mock.patch.object(profile, "_verify_witness", wraps=profile._verify_witness) as witnesses,
            mock.patch.object(profile, "_verify_physical_contract", wraps=profile._verify_physical_contract) as physical,
        ):
            with fixture.store.direct_recovery_read_scope():
                connection = fixture.store._direct_recovery_read_connection.get()
                for _ in range(3):
                    verified = profile.verify_schema_contract(connection)
                    for cut, expected in (
                        (introduction["source_project_commit"], introduction["source_schema_contract"]),
                        (introduction["source_project_commit"] + 1, introduction["target_schema_contract"]),
                    ):
                        self.assertEqual(profile.contract_value(profile.schema_at_cut(connection, cut, verified)), expected)
                    profile.validate_cut_descriptor(connection, introduction["source_project_commit"] + 1,
                                                    introduction["initial_index_descriptor"])
                    profile.index(connection, introduction["initial_index_descriptor"])
                caller_value = profile.witness(connection)
                caller_value["source_tail"]["root_digest"] = "0" * 64
                self.assertEqual(profile.witness(connection), introduction)
                self.assertEqual((witnesses.call_count, physical.call_count), (1, 1))
                # Permission for DELETE-mode validation is not borrowed from
                # the ordinary WAL key, even on this valid WAL fixture.
                with self.assertRaises(store_module.WorkspaceIntegrityError):
                    profile.physical_contract(connection, allow_sealed_delete=True)
                self.assertEqual(physical.call_count, 2)
                self.assertEqual(profile.verify_schema_contract(connection), verified)
                # Another exact connection has no proof from this scope.
                with closing(schema.open_snapshot_connection(fixture.store.paths.database)) as other:
                    other.execute("BEGIN")
                    self.assertEqual(profile.witness(other), introduction)
                self.assertEqual(witnesses.call_count, 2)
                outer_proofs = profile._DIRECT_READ_PROOFS.get()
                with other_store.direct_recovery_read_scope():
                    other = other_store._direct_recovery_read_connection.get()
                    self.assertIsNot(other, connection)
                    self.assertEqual(profile.witness(other), introduction)
                self.assertIs(profile._DIRECT_READ_PROOFS.get(), outer_proofs)
                self.assertEqual(profile.witness(connection), introduction)
                self.assertEqual(witnesses.call_count, 3)
            self.assertIsNone(profile._DIRECT_READ_PROOFS.get())
            with fixture.store.direct_recovery_read_scope():
                self.assertEqual(profile.witness(fixture.store._direct_recovery_read_connection.get()), introduction)
            self.assertEqual(witnesses.call_count, 4)
            # A writer connection never receives this read-only reuse.
            with closing(schema._connect_workspace(fixture.store.paths.database)) as writer:
                writer.execute("BEGIN")
                self.assertEqual(profile.witness(writer), introduction)
                self.assertEqual(profile.witness(writer), introduction)
                writer.execute("ROLLBACK")
            self.assertEqual(witnesses.call_count, 6)

    def test_direct_snapshot_profile_guard_and_exception_teardown(self):
        fixture, introduction = self._profile_read_fixture()
        with mock.patch.object(profile, "_verify_witness", wraps=profile._verify_witness) as witnesses:
            with self.assertRaisesRegex(RuntimeError, "fixture scope exit"):
                with fixture.store.direct_recovery_read_scope():
                    connection = fixture.store._direct_recovery_read_connection.get()
                    self.assertEqual(profile.witness(connection), introduction)
                    for statement in (
                        "PRAGMA trusted_schema=ON", "PRAGMA foreign_keys=OFF", "PRAGMA query_only=OFF",
                        "PRAGMA busy_timeout=5000", "PRAGMA user_version=13", "PRAGMA temp_store=MEMORY",
                        "CREATE TEMP TABLE changed(value)", "ATTACH DATABASE ':memory:' AS changed",
                        "SAVEPOINT changed", "COMMIT", "ROLLBACK",
                        "UPDATE workspace_metadata SET updated_at='changed'",
                    ):
                        with self.subTest(statement=statement), self.assertRaises(sqlite3.DatabaseError):
                            connection.execute(statement)
                        self.assertTrue(connection.in_transaction)
                    self.assertTrue(tuple(connection.execute("PRAGMA table_info(workspace_metadata)")))
                    self.assertTrue(tuple(connection.execute("PRAGMA index_list(raw_capture)")))
                    self.assertEqual(profile.witness(connection), introduction)
                    self.assertEqual(witnesses.call_count, 1)
                    raise RuntimeError("fixture scope exit")
            self.assertIsNone(profile._DIRECT_READ_PROOFS.get())
            self.assertIsNone(fixture.store._direct_recovery_read_connection.get())
            # Both the connection and its authorizer were released on error.
            with fixture.store.direct_recovery_read_scope():
                self.assertEqual(profile.witness(fixture.store._direct_recovery_read_connection.get()), introduction)
            self.assertEqual(witnesses.call_count, 2)

    def test_direct_snapshot_profile_preserves_external_wal_commit(self):
        fixture, introduction = self._profile_read_fixture()
        reader = store_module.WorkspaceStore.open(fixture.store.paths)
        prior = fixture.store.read_context_revision("context.profile-read")
        metadata = fixture.store.read_metadata()
        fixture.lease = fixture.store.claim_writer(owner="successor-writer-test", creation_basis="snapshot-proof-test",
            expected_project_commit=metadata["current_project_commit"], expected_root_digest=metadata["current_root_digest"],
            expected_canonical_authority_digest=metadata["canonical_authority_digest"])
        with reader.direct_recovery_read_scope():
            connection = reader._direct_recovery_read_connection.get()
            with mock.patch.object(profile, "_verify_witness", wraps=profile._verify_witness) as witnesses:
                self.assertEqual(profile.witness(connection), introduction)
                before = reader.read_metadata()
                fixture._commit_context(context_id="context.profile-read", payload={"purpose": "new committed snapshot"},
                    command_id="native.profile-read.successor", expected_revision=prior["revision"],
                    expected_digest=prior["payload_digest"])
                self.assertEqual(reader.read_metadata(), before)
                self.assertEqual(reader.read_context_revision("context.profile-read"), prior)
                self.assertEqual(profile.witness(connection), introduction)
                self.assertEqual(sum(call.args[0] is connection for call in witnesses.call_args_list), 1)
        # The next owner scope observes and validates the real successor cut.
        with reader.direct_recovery_read_scope():
            self.assertEqual(reader.read_metadata()["current_project_commit"], before["current_project_commit"] + 1)
            self.assertEqual(reader.read_context_revision("context.profile-read")["revision"], prior["revision"] + 1)
            self.assertEqual(profile.witness(reader._direct_recovery_read_connection.get()), introduction)

    def test_direct_snapshot_profile_reauthenticates_corruption_after_exit(self):
        fixture, introduction = self._profile_read_fixture()
        with fixture.store.direct_recovery_read_scope():
            self.assertEqual(profile.witness(fixture.store._direct_recovery_read_connection.get()), introduction)
        with closing(sqlite3.connect(fixture.store.paths.database)) as connection:
            saved = connection.execute("SELECT witness_sha256 FROM rhx_store_profile WHERE singleton=1").fetchone()[0]
            connection.execute("UPDATE rhx_store_profile SET witness_sha256=? WHERE singleton=1", ("0" * 64,))
            connection.commit()
        with fixture.store.direct_recovery_read_scope():
            connection = fixture.store._direct_recovery_read_connection.get()
            with mock.patch.object(profile, "_verify_witness", wraps=profile._verify_witness) as witnesses:
                for _ in range(2):
                    with self.assertRaises(store_module.WorkspaceIntegrityError):
                        profile.witness(connection)
                self.assertEqual(witnesses.call_count, 2)  # Failed proof is never cached.
        with closing(sqlite3.connect(fixture.store.paths.database)) as connection:
            connection.execute("UPDATE rhx_store_profile SET witness_sha256=? WHERE singleton=1", (saved,))
            connection.execute("CREATE TABLE undeclared_profile_state(value)")
            connection.commit()
        with fixture.store.direct_recovery_read_scope(), self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "physical schema"):
            profile.verify_schema_contract(fixture.store._direct_recovery_read_connection.get())

    def test_direct_snapshot_profile_rejects_changed_native_binding(self):
        fixture, introduction = self._profile_read_fixture()
        with fixture.store.direct_recovery_read_scope():
            connection = fixture.store._direct_recovery_read_connection.get()
            bridge = native.bridge_for(connection)
            self.assertEqual(profile.witness(connection), introduction)
            for field, value in (("library_sha256", "0" * 64), ("profile_digest", "0" * 64),
                                 ("reader_admission", {}), ("writer_admission", {}), ("connection", object())):
                original = getattr(bridge, field)
                try:
                    setattr(bridge, field, value)
                    with self.subTest(field=field), self.assertRaises(store_module.WorkspaceIntegrityError):
                        profile.witness(connection)
                finally:
                    setattr(bridge, field, original)
            self.assertEqual(profile.witness(connection), introduction)

    def test_explicit_sealed_reader_uses_public_reads_and_rejects_writes(self):
        fixture = self.fixture()
        fixture._commit_context(context_id="context.sealed", payload={"purpose": "sealed needle"},
            command_id="native.sealed.original", expected_revision=None, expected_digest=None)
        prior = fixture.store.read_context_revision("context.sealed")
        self.quiesce(fixture)
        introduction = self.introduce(fixture)
        paths = fixture.store.paths
        with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "protected read-only"):
            store_module.WorkspaceStore.open_sealed_read_only(paths)
        self.seal_fixture(paths)
        with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "WAL"):
            store_module.WorkspaceStore.open(paths)
        sealed = store_module.WorkspaceStore.open_sealed_read_only(paths,
            expected_project_id=fixture.store.project_id)
        self.assertEqual(sealed.read_context_revision("context.sealed"), prior)
        metadata = sealed.read_metadata()
        with sealed.direct_recovery_read_scope():
            from research_core.evidence_store import EvidenceCAS
            with sealed.snapshot_connection() as held:
                self.assertTrue(held.in_transaction)
                with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "Evidence head is absent"):
                    sealed.read_verified_evidence_revision(cas=EvidenceCAS(paths), evidence_id="evidence.absent")
                self.assertTrue(held.in_transaction)
                self.assertEqual(sealed.read_context_revision("context.sealed"), prior)
            page = sealed.read_owner_content_search_page(mission_id=fixture.mission_id,
                projection_variant="root", kinds=("context",), fields=("content",), query="needle",
                source_project_commit=introduction["source_project_commit"], revision_scope="current_at_cut")
        self.assertEqual([item["reference"]["identity"] for item in page["items"]], ["context.sealed"])
        with sealed.snapshot_connection() as connection:
            self.assertEqual(connection.execute("PRAGMA query_only").fetchone()[0], 1)
            self.assertTrue(connection._workspace_immutable_snapshot)
            with self.assertRaises(sqlite3.OperationalError):
                connection.execute("UPDATE workspace_metadata SET updated_at='forbidden'")
        before = tuple(sorted(str(path) for path in paths.root.parent.iterdir()))
        with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "read-only Store rejects"):
            sealed.claim_writer(owner="forbidden", creation_basis="forbidden",
                expected_project_commit=metadata["current_project_commit"],
                expected_root_digest=metadata["current_root_digest"],
                expected_canonical_authority_digest=metadata["canonical_authority_digest"])
        self.assertEqual(tuple(sorted(str(path) for path in paths.root.parent.iterdir())), before)
        for scope in (sealed._connection(), sealed.direct_checkpoint_write_scope()):
            with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "read-only Store rejects"):
                with scope:
                    self.fail("sealed writer scope was entered")
        export = paths.root / "forbidden-export.sqlite3"
        with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "read-only Store rejects"):
            sealed.export_verified_backup(export)
        self.assertFalse(export.exists())
        self.assertEqual(sealed.read_metadata(), metadata)

    def test_sealed_reader_rejects_identity_protection_and_sidecar_changes(self):
        from research_core import workspace_recovery as recovery
        fixture = self.fixture()
        self.quiesce(fixture)
        self.introduce(fixture)
        paths = fixture.store.paths
        self.seal_fixture(paths)
        with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "project identity"):
            store_module.WorkspaceStore.open_sealed_read_only(paths, expected_project_id="another-project")
        sealed = store_module.WorkspaceStore.open_sealed_read_only(paths)
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = Path(str(paths.database) + suffix)
            sidecar.touch()
            try:
                with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "sidecars"):
                    store_module.WorkspaceStore.open_sealed_read_only(paths)
                with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "sidecars"):
                    sealed.read_metadata()
            finally:
                sidecar.unlink()
        marker = paths.root / store_module._TAKEOVER_UNSEAL_MARKER
        marker.touch()
        try:
            with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "incomplete takeover"):
                store_module.WorkspaceStore.open_sealed_read_only(paths)
        finally:
            marker.unlink()
        recovery._remove_windows_write_deny(paths.database)
        recovery._make_owner_writable(paths.database)
        with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "protected read-only"):
            sealed.read_metadata()

    def test_side_by_side_publication_cold_opens_without_source_or_writer_change(self):
        fixture = self.fixture()
        fixture._commit_context(context_id="context.native-copy", payload={"purpose": "retained copy"},
            command_id="native.copy.original", expected_revision=None, expected_digest=None)
        self.quiesce(fixture)
        original = fixture.store.read_metadata()
        paths = self.copy_fixture(fixture)
        with fixture.store.snapshot_connection() as source:
            writer_rows = tuple(tuple(row) for row in source.execute("SELECT * FROM writer_epoch ORDER BY epoch"))
        with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "root identity"):
            store_module.WorkspaceStore.open(paths)
        introduction = self.introduce(fixture, target_paths=paths)
        reopened = store_module.WorkspaceStore.open(paths, expected_project_id=fixture.store.project_id)
        copied = reopened.read_metadata()
        self.assertEqual(copied["root_identity"], paths.root_identity)
        self.assertIsNone(copied["current_writer_epoch"])
        self.assertEqual(copied["lifecycle"], "quiesced")
        self.assertEqual(introduction["source_root_digest"], original["current_root_digest"])
        self.assertEqual(reopened.read_context_revision("context.native-copy"),
                         fixture.store.read_context_revision("context.native-copy"))
        self.assertEqual(fixture.store.read_metadata(), original)
        with reopened.snapshot_connection() as connection:
            copied_writers = tuple(connection.execute("SELECT * FROM writer_epoch ORDER BY epoch"))
            self.assertEqual(tuple(tuple(row) for row in copied_writers[:-1]), writer_rows)
            self.assertEqual(len(copied_writers), len(writer_rows) + 1)
            self.assertEqual(copied_writers[-1]["epoch"], introduction["writer_epoch"])
            self.assertEqual(copied_writers[-1]["owner"], introduction["actor"])
            self.assertEqual(copied_writers[-1]["lifecycle"], "quiesced")
            self.assertEqual(copied_writers[-1]["closed_at"], introduction["created_at"])
        from research_core.mission_interface import MissionInterface
        self.assertIsNotNone(MissionInterface.open(paths.root, fixture.store.project_id,
            fixture.mission_id, canonical_snapshot=fixture.canonical_snapshot))

    def test_side_by_side_publication_rejects_active_source_and_rolls_back(self):
        fixture = self.fixture()
        original = fixture.store.read_metadata()
        paths = self.copy_fixture(fixture)
        with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "no current writer"):
            self.introduce(fixture, target_paths=paths)
        self.assertEqual(fixture.store.read_metadata(), original)
        with closing(schema._connect_workspace(paths.database)) as connection:
            self.assertFalse(profile.has_profile(connection))
            self.assertEqual(dict(connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone()), original)

    def test_fresh_open_real_write_and_historical_current_without_profile_scope(self):
        fixture = self.fixture()
        fixture._commit_context(context_id="context.native-cold", payload={"purpose": "native original casefold Straße"},
            command_id="native.cold.original", expected_revision=None, expected_digest=None)
        prior = fixture.store.read_context_revision("context.native-cold")
        self.quiesce(fixture)
        introduction = self.introduce(fixture)
        cut = introduction["source_project_commit"]
        fixture.store = store_module.WorkspaceStore.open(fixture.store.paths, expected_project_id=fixture.store.project_id)
        self.assertEqual(fixture.store.read_context_revision("context.native-cold"), prior)
        metadata = fixture.store.read_metadata()
        fixture.lease = fixture.store.claim_writer(owner="successor-writer-test", creation_basis="native-post-introduction-test",
            expected_project_commit=metadata["current_project_commit"], expected_root_digest=metadata["current_root_digest"],
            expected_canonical_authority_digest=metadata["canonical_authority_digest"])
        with capture_operation_timing() as write_timings:
            fixture._commit_context(context_id="context.native-cold", payload={"purpose": "native replacement"},
                command_id="native.cold.replacement", expected_revision=prior["revision"], expected_digest=prior["payload_digest"])
        for stage in ("native_apply", "native_finalize"):
            self.assertEqual(write_timings.snapshot()[stage]["calls"], 1, stage)
            self.assertEqual(write_timings.snapshot()[stage]["failed_calls"], 0, stage)
        # Close/reopen again; neither original bridge nor a test context survives.
        reopened = store_module.WorkspaceStore.open(fixture.store.paths)
        from research_core.mission_interface import MissionInterface
        self.assertIsNotNone(MissionInterface.open(fixture.store.paths.root,
            fixture.store.project_id, fixture.mission_id, canonical_snapshot=fixture.canonical_snapshot))
        with capture_operation_timing() as read_timings, reopened.direct_recovery_read_scope():
            page = reopened.read_owner_content_search_page(mission_id=fixture.mission_id,
                projection_variant="root", kinds=("context",), fields=("content",), query="strasse",
                source_project_commit=cut, revision_scope="current_at_cut")
        self.assertEqual([item["reference"]["identity"] for item in page["items"]], ["context.native-cold"])
        self.assertGreater(read_timings.snapshot()["native_read"]["calls"], 0)
        self.assertEqual(read_timings.snapshot()["native_read"]["failed_calls"], 0)
        # The same real successor write is also visible at the current cut;
        # immutable read reuse never substitutes the earlier source occurrence.
        current_cut = reopened.read_metadata()["current_project_commit"]
        with reopened.direct_recovery_read_scope():
            current = reopened.read_owner_content_search_page(mission_id=fixture.mission_id,
                projection_variant="root", kinds=("context",), fields=("content",),
                query="native replacement", source_project_commit=current_cut,
                revision_scope="current_at_cut")
        self.assertEqual([item["reference"]["identity"] for item in current["items"]],
            ["context.native-cold"])
        self.assertEqual(current["items"][0]["reference"]["revision"], prior["revision"] + 1)
        self.assertNotEqual(current["items"][0]["reference"]["payload_sha256"], prior["payload_digest"])
        with reopened.snapshot_connection() as connection:
            verified = schema.verify_schema_contract(connection)
            selected = store_module._root6_schema_contract_at_cut(connection, project_commit_no=cut, physical_schema=verified)
            self.assertEqual(selected, introduction["source_schema_contract"])
            self.assertFalse(native.bridge_for(connection).call("rhx_stats")["staged"])

    def test_publication_rolls_back_and_extra_schema_is_rejected(self):
        fixture = self.fixture()
        self.quiesce(fixture)
        before = fixture.store.read_metadata()
        self.introduce(fixture, rollback=True)
        self.assertEqual(fixture.store.read_metadata(), before)
        with fixture.store.snapshot_connection() as connection:
            self.assertFalse(profile.has_profile(connection))
        self.introduce(fixture)
        with closing(schema._connect_workspace(fixture.store.paths.database)) as connection:
            # '_' is a LIKE wildcard; a sqliteX name is not SQLite-internal.
            connection.execute("CREATE TABLE sqliteXundeclared_native_state(value TEXT)")
        with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "physical schema"):
            store_module.WorkspaceStore.open(fixture.store.paths)

    def test_matched_positions_continue_through_bounded_native_pages(self):
        fixture = self.fixture()
        fixture._commit_context(context_id="context.native-positions", payload={"purpose": "needle " * 1200},
            command_id="native.positions.original", expected_revision=None, expected_digest=None)
        self.quiesce(fixture)
        introduction = self.introduce(fixture)
        reopened = store_module.WorkspaceStore.open(fixture.store.paths)
        with reopened.snapshot_connection() as connection:
            index = profile.index(connection, introduction["initial_index_descriptor"],
                source_cut=introduction["source_project_commit"])
            postings = tuple(index.search_field(
                directory_prefix=("lexical", fixture.store.project_id, fixture.mission_id,
                                  "current_at_cut", "root", "context", "content"),
                query="needle", origin_commit_at_most=introduction["source_project_commit"]))
            with mock.patch.object(index.bridge, "call", wraps=index.bridge.call) as calls:
                hinted = tuple(index.search_field(
                    directory_prefix=("lexical", fixture.store.project_id, fixture.mission_id,
                                      "current_at_cut", "root", "context", "content"),
                    query="needle", origin_commit_at_most=introduction["source_project_commit"],
                    fetch_limit=lambda: 1))
            lexical = [call.args[2] for call in calls.call_args_list
                if call.args[0] == "rhx_read" and call.args[2]["op"] == "search_field_at_cut"]
            self.assertEqual([request["limit"] for request in lexical], [1])
            self.assertEqual(hinted, postings)
        self.assertEqual(len(postings), 1)
        self.assertEqual(len(postings[0].positions), 1200)
        self.assertEqual(postings[0].positions, tuple(sorted(set(postings[0].positions))))

    def test_lexical_public_page_uses_one_demanded_batch_per_field(self):
        fixture = self.fixture()
        identities = [f"context.needle.{number:03}" for number in range(12)]
        for number, identity in enumerate(identities):
            fixture._commit_context(context_id=identity, payload={"purpose": "needle"},
                command_id=f"native.page-demand.{number}",
                expected_revision=None, expected_digest=None)
        expected = [fixture.store.read_context_revision(identity) for identity in identities]
        self.quiesce(fixture)
        introduction = self.introduce(fixture)
        reopened = store_module.WorkspaceStore.open(fixture.store.paths)
        for page_size in (1, 10):
            with self.subTest(page_size=page_size), reopened.direct_recovery_read_scope():
                connection = reopened._direct_recovery_read_connection.get()
                bridge = native.bridge_for(connection)
                with mock.patch.object(bridge, "call", wraps=bridge.call) as calls:
                    page = reopened.read_owner_content_search_page(mission_id=fixture.mission_id,
                        projection_variant="root", kinds=("evidence", "context"),
                        fields=("title", "content", "title"), query="needle",
                        source_project_commit=introduction["source_project_commit"],
                        revision_scope="retained_history", page_size=page_size)
                lexical = [call.args[2] for call in calls.call_args_list
                    if call.args[0] == "rhx_read" and call.args[2]["op"] == "search_field"]
                self.assertEqual([(request["directory_prefix"][-2:], request["limit"],
                    request["after"]) for request in lexical], [
                    (["context", "title"], page_size + 1, None),
                    (["context", "content"], page_size + 1, None)])
                self.assertEqual([dict(item["reference"]) for item in page["items"]], [
                    {"kind": "context", "identity": identity, "revision": row["revision"],
                     "payload_sha256": row["payload_digest"]}
                    for identity, row in zip(identities[:page_size], expected[:page_size])])
                self.assertEqual([list(item["matched_fields"]) for item in page["items"]],
                    [["title", "content"]] * page_size)
                self.assertTrue(page["has_more"])
                self.assertEqual(list(page["next_after"]),
                    ["context", identities[page_size - 1], expected[page_size - 1]["revision"]])

    def test_ordinary_content_cache_reauthenticates_each_callback(self):
        import hashlib

        fixture = self.fixture()
        fixture._commit_context(context_id="context.native-content-cache",
            payload={"purpose": "quasarneedle " * 1200},
            command_id="native.content-cache.original",
            expected_revision=None, expected_digest=None)
        self.quiesce(fixture)
        introduction = self.introduce(fixture)
        descriptor = introduction["initial_index_descriptor"]
        request = {"op": "search_field",
            "directory_prefix": ["lexical", fixture.store.project_id, fixture.mission_id,
                "retained_history", "root", "context", "content"],
            "query": "quasarneedle", "after": None,
            "origin_commit_at_most": introduction["source_project_commit"], "limit": 1}

        with closing(schema._connect_workspace(fixture.store.paths.database)) as connection:
            bridge = native.attach(connection)

            def query():
                return bridge.call("rhx_read", descriptor, request)

            def body(digest):
                row = connection.execute(
                    "SELECT body FROM rhx_index_blobs WHERE digest=?", (digest,)).fetchone()
                self.assertIsNotNone(row)
                self.assertIs(type(row[0]), bytes)
                self.assertEqual(hashlib.sha256(row[0]).hexdigest(), digest)
                return row[0]

            before = bridge.call("rhx_stats")["counters"]
            expected = query()
            after = bridge.call("rhx_stats")["counters"]
            self.assertEqual(len(expected["items"]), 1)
            row = expected["items"][0]
            self.assertEqual(row["key"][:2], ["context", "context.native-content-cache"])
            continuation = row["native_positions"]
            self.assertIsNotNone(continuation)
            for name in ("ordinary_read_content_cache_hits", "ordinary_read_content_cache_misses",
                         "blob_bytes_authenticated"):
                self.assertGreater(after.get(name, 0), before.get(name, 0), name)
            self.assertGreater(after["ordinary_read_content_cache_peak_bytes"], 0)
            self.assertLessEqual(after["ordinary_read_content_cache_peak_bytes"], 8 * 1024 * 1024)

            # Follow the actual native result's exact source/field bindings to
            # a touched content TreeRef; no corpus scan or fabricated digest.
            source = json.loads(body(continuation["source"]))
            field = json.loads(body(source["fields"]["content"]))
            digest = field["grams"]["digest"]
            original = body(digest)
            self.assertTrue(original.startswith(b"RHXBLK02"))
            refs = connection.execute(
                "SELECT refs FROM rhx_index_blob_refs WHERE digest=?", (digest,)).fetchone()
            self.assertIsNotNone(refs)
            self.assertGreater(refs[0], 0)

            # Complete-audit/export callbacks must not use ordinary residency.
            audit_before = bridge.call("rhx_stats")["counters"]
            audited = bridge.call("rhx_read", descriptor, {"op": "audit_content",
                "source": continuation["source"], "kind": "positions", "field": "content",
                "after": None, "limit_bytes": 1024})
            self.assertGreater(audited["scanned_records"], 0)
            audit_after = bridge.call("rhx_stats")["counters"]
            for name in ("ordinary_read_content_cache_hits", "ordinary_read_content_cache_misses",
                         "ordinary_read_content_cache_evictions", "ordinary_read_content_cache_peak_bytes"):
                self.assertEqual(audit_after.get(name, 0), audit_before.get(name, 0), name)

            faults = (
                ("body", "UPDATE rhx_index_blobs SET body=? WHERE digest=?",
                 (original[:-1] + bytes([original[-1] ^ 1]), digest), "content hash differs"),
                ("reference", "DELETE FROM rhx_index_blob_refs WHERE digest=?",
                 (digest,), "referenced native source/field count is absent"),
            )
            for label, statement, arguments, error in faults:
                with self.subTest(fault=label):
                    # Even immediately after success on the SAME loaded
                    # connection, the next native callback authenticates cold.
                    prior = bridge.call("rhx_stats")["counters"]
                    self.assertEqual(query(), expected)
                    again = bridge.call("rhx_stats")["counters"]
                    self.assertGreater(again["ordinary_read_content_cache_misses"],
                        prior["ordinary_read_content_cache_misses"])
                    self.assertGreater(again["blob_bytes_authenticated"], prior["blob_bytes_authenticated"])
                    connection.execute("SAVEPOINT content_cache_fault")
                    try:
                        changed = connection.execute(statement, arguments)
                        self.assertEqual(changed.rowcount, 1)
                        with self.assertRaisesRegex(sqlite3.DatabaseError, error):
                            query()
                    finally:
                        connection.execute("ROLLBACK TO content_cache_fault")
                        connection.execute("RELEASE content_cache_fault")
                    self.assertEqual(body(digest), original)
                    self.assertEqual(connection.execute(
                        "SELECT refs FROM rhx_index_blob_refs WHERE digest=?", (digest,)).fetchone()[0], refs[0])
                    self.assertEqual(query(), expected)

    def test_json_typed_residency_rechecks_summary_and_cold_body(self):
        """Loaded reducer guard, not full construction or scale qualification."""
        from dataclasses import replace
        from research_core.evidence_store import EvidenceCAS
        from research_core.retained_rebuild_contract import request_digest
        from research_core.retained_rebuild_native import NativeConstruction
        from research_core.retained_rebuild_runtime import connect_working

        fixture = self.fixture()
        installed = EvidenceCAS(fixture.store.paths).ingest_bytes(
            b"typed-residency-fixture", original_name="typed-residency.txt",
            media_type="text/plain", encoding="utf-8")
        observation_id = "observation.native-typed-residency"
        capture_id = store_module.canonical_raw_capture_id(
            project_id=fixture.store.project_id, capture_kind="output", observation_id=observation_id)
        # This is descriptor text, not an operating-system filename. Its bounded
        # size makes three real JSON input chunks and one persisted tree frontier.
        fixture.store.commit_raw_capture(
            record={"capture_id": capture_id, "mission_id": fixture.mission_id,
                "executive_epoch_id": fixture.executive_epoch_id, "capture_kind": "output",
                "observation_id": observation_id, "assignment_id": "assignment.native-typed-residency",
                "provenance": {"kind": "focused_store_test"}, "completion": {"lifecycle": "completed"}},
            artifacts=({"ordinal": 0, "role": "result", "logical_name": "x" * (600 * 1024),
                        "blob_sha256": installed.record.sha256},),
            blobs=(replace(installed.record, availability_state="verified_available"),),
            lease=fixture.lease, command_id="capture.native-typed-residency", actor="successor-writer-test")
        self.quiesce(fixture)
        frozen, request = self.frozen_source(fixture)
        source_id, raw, total, digest = tuple(frozen.connection.execute(
            "SELECT f.source_id,f.utf8,f.byte_count,f.sha256 FROM rebuild_source_field f "
            "JOIN rebuild_source_group g ON g.descriptor_source_id=f.source_id "
            "WHERE f.field_no=2").fetchone())
        self.assertIs(type(raw), bytes)
        self.assertEqual(len(raw), total)
        self.assertEqual(json.loads(raw)["id"], f"capture:{capture_id}")
        chunk_bytes = 256 * 1024
        self.assertGreater(total, 2 * chunk_bytes)
        self.assertLess(total, 3 * chunk_bytes)
        target = Path(fixture.temporary.name) / "typed-residency.sqlite3"
        scope = b"json-typed-residency"
        binding = list(bytes.fromhex(request_digest(request)))
        step = {"action": "step", "scope": list(scope), "binding": binding,
            "budget": {"max_units": 1, "max_millis": 1000, "max_output_bytes": 16 * 1024 * 1024}}
        assembly = {"action": "configure_assembly", "memory_bytes": 512 * 1024 * 1024,
            "cache_bytes": 8 * 1024 * 1024, "packed_target_bytes": 1024 * 1024,
            "max_batch_bytes": 16 * 1024 * 1024}

        def control(connection, payload):
            return json.loads(connection.execute(
                "SELECT rhx_bulk_control(?)", (json.dumps(payload),)).fetchone()[0])

        with closing(connect_working(target, create=True)) as connection:
            native.attach(connection)
            connection.execute("ATTACH DATABASE ? AS rebuild_source", (frozen.path.as_uri() + "?mode=ro&immutable=1",))
            self.assertTrue(control(connection, assembly)["configured"])
            connection.execute("BEGIN IMMEDIATE")
            for statement in profile.declared_schema()["main"]:
                connection.execute(statement)
            builder = NativeConstruction(connection)
            builder.construct({"action": "prepare", "first_page": 1})
            builder.reduce({"action": "prepare"})
            initial = builder.reduce({"action": "initialize", "scope": list(scope), "binding": binding,
                "initialization": {"kind": "json", "source_id": source_id}})
            self.assertEqual(initial["total_bytes"], total)
            connection.execute("COMMIT")
            for number in range(1, 4):
                connection.execute("BEGIN IMMEDIATE")
                result = builder.reduce(step)
                self.assertFalse(result["step"]["completed"])
                self.assertEqual(result["state"]["bytes"], min(number * chunk_bytes, total))
                connection.execute("COMMIT")
            saved = connection.execute("SELECT state FROM rhx_bulk_cursor WHERE scope=?", (scope,)).fetchone()[0]
            self.assertLess(len(saved), 3 * 1024 * 1024)
            self.assertEqual(saved[:24], b"RHXCUR03" + bytes(16))
            cursor = json.loads(saved[24:])
            self.assertEqual(cursor["state"]["kind"], "json")
            json_cursor = cursor["state"]["cursor"]
            self.assertIsNone(json_cursor["reference"])
            levels = json_cursor["builder"]["tree"]["levels"]
            self.assertEqual([len(level) for level in levels], [1])
            frontier = levels[0][0]
            self.assertEqual((frontier["height"], frontier["count"]), (0, 1))
            body = connection.execute("SELECT body FROM rhx_index_blobs WHERE digest=?", (frontier["digest"],)).fetchone()[0]
            warm = control(connection, {"action": "assembly_status"})["assembly"]
            self.assertGreater(warm["resident_bytes"], 0)
            self.assertLessEqual(warm["resident_bytes"], warm["cache_limit_bytes"])
            self.assertEqual((warm["authenticated_bytes"], warm["decoded_bytes"]), (len(body), len(body)))
            emitted = connection.execute("SELECT count(*) FROM rhx_bulk_output").fetchone()[0]
            # Keep the same digest but change its requested summary. Also corrupt
            # the owned destination body: a warm rejection must come from the
            # exact TreeRef comparison, not from rehashing that SQL body.
            frontier["count"] += 1
            changed = saved[:24] + json.dumps(cursor, separators=(",", ":")).encode()
            corrupt = body[:-1] + bytes([body[-1] ^ 1])
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("UPDATE rhx_bulk_cursor SET state=? WHERE scope=?", (changed, scope))
            connection.execute("UPDATE rhx_index_blobs SET body=? WHERE digest=?", (corrupt, frontier["digest"]))
            connection.execute("COMMIT")
            connection.execute("BEGIN IMMEDIATE")
            try:
                with self.assertRaisesRegex(sqlite3.DatabaseError, "content summary differs"):
                    builder.reduce(step)
                rejected = control(connection, {"action": "assembly_status"})["assembly"]
                self.assertEqual((rejected["authenticated_bytes"], rejected["decoded_bytes"]),
                                 (warm["authenticated_bytes"], warm["decoded_bytes"]))
            finally:
                connection.execute("ROLLBACK")
            self.assertEqual(connection.execute("SELECT state FROM rhx_bulk_cursor WHERE scope=?", (scope,)).fetchone()[0], changed)
            self.assertEqual(connection.execute("SELECT count(*) FROM rhx_bulk_output").fetchone()[0], emitted)
            connection.execute("UPDATE rhx_bulk_cursor SET state=? WHERE scope=?", (saved, scope))
            self.assertTrue(control(connection, {"action": "discard_assembly"})["durable_state_unchanged"])
            self.assertEqual(control(connection, {"action": "assembly_status"})["assembly"]["resident_bytes"], 0)

        with closing(connect_working(target, create=False)) as connection:
            native.attach(connection)
            connection.execute("ATTACH DATABASE ? AS rebuild_source", (frozen.path.as_uri() + "?mode=ro&immutable=1",))
            self.assertFalse(control(connection, {"action": "assembly_status"})["configured"])
            self.assertTrue(control(connection, assembly)["configured"])
            builder = NativeConstruction(connection)
            connection.execute("BEGIN IMMEDIATE")
            try:
                with self.assertRaisesRegex(sqlite3.DatabaseError, "content hash differs"):
                    builder.reduce(step)
            finally:
                connection.execute("ROLLBACK")
            self.assertEqual(connection.execute("SELECT state FROM rhx_bulk_cursor WHERE scope=?", (scope,)).fetchone()[0], saved)
            self.assertEqual(connection.execute("SELECT count(*) FROM rhx_bulk_output").fetchone()[0], emitted)
            # Restore the test-owned body and prove that the same persisted
            # checkpoint resumes cold. Stop before full Capture validation.
            connection.execute("UPDATE rhx_index_blobs SET body=? WHERE digest=?", (body, frontier["digest"]))
            connection.execute("BEGIN IMMEDIATE")
            result = builder.reduce(step)
            self.assertFalse(result["step"]["completed"])
            resumed = json.loads(connection.execute("SELECT state FROM rhx_bulk_cursor WHERE scope=?", (scope,)).fetchone()[0][24:])
            reference = resumed["state"]["cursor"]["reference"]
            self.assertEqual((reference["sha256"], reference["utf8_bytes"]), (digest, total))
            connection.execute("COMMIT")
        self.assertEqual(frozen.connection.execute(
            "SELECT utf8 FROM rebuild_source_field WHERE source_id=? AND field_no=2", (source_id,)).fetchone()[0], raw)


if __name__ == "__main__":
    unittest.main()
