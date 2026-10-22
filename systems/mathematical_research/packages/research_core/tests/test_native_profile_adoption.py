"""Small, loaded v2 -> v3 Store lifecycle checks; RH staging only.

The original image is produced by the actual legacy library, never by a
successor encoder pretending to be v2. The installed successor declaration is
sealed and loaded through its real owner. Only root issuer custody is replaced
for the unprivileged fixture; source/profile/byte checks are not mocked.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import sqlite3
import unittest
from unittest.mock import patch

from research_core import native_store as native
from research_core import native_store_profile as profile
from research_core import release_native_runtime as runtime
from research_core import workspace_recovery as recovery
from research_core import workspace_schema as schema
from research_core import workspace_store as store_module
from research_core.json_support import canonical_json_bytes
from research_core.owner_content_projection import projection_profile_digest
from research_core.workspace_paths import WorkspacePaths
from test_native_store import NativeStoreColdOpenTests as _ColdFixture
from research_core_test_support import resolve_verified_test_source_commit


REPO_ROOT = Path(__file__).resolve().parents[5]
_REQUIRED_LIBRARIES = (
    "RH_NATIVE_INDEX_LIBRARY", "RH_NATIVE_INDEX_SHA256",
    "RH_NATIVE_INDEX_LEGACY_TEST_LIBRARY", "RH_NATIVE_INDEX_LEGACY_TEST_SHA256",
)


@unittest.skipUnless(os.name == "posix" and all(os.environ.get(key) for key in _REQUIRED_LIBRARIES),
    "requires both exact staging-admitted Linux successor and original v2 libraries")
class NativeProfileAdoptionTests(unittest.TestCase):
    def setUp(self):
        self.successor_library = Path(os.environ["RH_NATIVE_INDEX_LIBRARY"])
        self.successor_sha = os.environ["RH_NATIVE_INDEX_SHA256"]
        self.legacy_library = Path(os.environ["RH_NATIVE_INDEX_LEGACY_TEST_LIBRARY"])
        self.legacy_sha = os.environ["RH_NATIVE_INDEX_LEGACY_TEST_SHA256"]
        # This is the actual preceding native qualification result supplied by
        # the staging owner, not a manufactured compatibility assertion.
        self.qualification_sha = os.environ.get("RH_NATIVE_INDEX_INSTALLED_TEST_QUALIFICATION_SHA256")
        self.assertRegex(self.qualification_sha or "", r"^[0-9a-f]{64}$")
        self.assertNotEqual(self.successor_sha, self.legacy_sha)

    @contextmanager
    def _runtime_bytes(self, library, digest):
        environment = dict(os.environ)
        for name in (*runtime._LIBRARY_ENV, *runtime._ADMISSION_ENV):
            environment.pop(name, None)
        environment.update(RH_NATIVE_INDEX_LIBRARY=str(library), RH_NATIVE_INDEX_SHA256=digest)
        with patch.dict(os.environ, environment, clear=True), native._installed_compatibility_scope(None):
            yield

    def _legacy_runtime(self):
        return self._runtime_bytes(self.legacy_library, self.legacy_sha)

    def _helper(self):
        helper = _ColdFixture(methodName="runTest")
        self.addCleanup(helper.doCleanups)
        return helper

    def _legacy_fixture(self):
        helper = self._helper()
        with self._legacy_runtime():
            fixture = helper.fixture()
            fixture._commit_context(context_id="context.profile-adoption",
                payload={"purpose": "legacy sentinel Straße retained exactly"},
                command_id="profile.fixture.context", expected_revision=None, expected_digest=None)
            prior = fixture.store.read_context_revision("context.profile-adoption")
            helper.quiesce(fixture)
            introduction = helper.introduce(fixture)
            fixture.store = store_module.WorkspaceStore.open(fixture.store.paths)
            self.assertEqual(introduction["format_id"], native.LEGACY_FORMAT_ID)
            self.assertEqual(introduction["native_sha256"], self.legacy_sha)
            with fixture.store.snapshot_connection() as connection:
                self.assertEqual(native.bridge_for(connection).format_id, native.LEGACY_FORMAT_ID)
                self.assertIsNone(profile._authenticated_adoption(connection))
        return fixture, introduction, prior

    @contextmanager
    def _successor_runtime(self, fixture, introduction):
        with self._runtime_bytes(self.successor_library, self.successor_sha), \
                closing(sqlite3.connect(":memory:", isolation_level=None,
                    factory=schema._WorkspaceConnection)) as connection:
            configured = native.attach(connection)
            self.assertEqual(configured.format_id, native.FORMAT_ID)
            successor_profile = configured.profile_digest
            legacy_profile = configured.legacy_profile_digest
        self.assertEqual(legacy_profile, introduction["initial_index_descriptor"]["projection_profile_digest"])
        if hasattr(fixture, "installed_release_fixture"):
            # The existing recovery fixture supplies genuine matching canonical
            # bytes and its explicitly synthetic installed-release metadata.
            release_root, release_sha = fixture.installed_release_fixture()
        else:
            release_sha, _ = resolve_verified_test_source_commit(REPO_ROOT)
            release_root = Path(fixture.temporary.name) / "profile-installed" / release_sha
        library = release_root / runtime.LIBRARY_NAME
        library.parent.mkdir(parents=True)
        shutil.copyfile(self.successor_library, library)
        library.chmod(0o444)
        record = release_root / runtime.BINDING_NAME
        record.write_bytes(canonical_json_bytes({
            "schema": runtime.PROFILE_UPGRADE_SCHEMA, "release_sha": release_sha,
            "library": runtime.LIBRARY_NAME, "library_sha256": self.successor_sha,
            "qualification_sha256": self.qualification_sha,
            "compatibility": {
                "mode": native.INSTALLED_PROFILE_UPGRADE_MODE,
                "producer_native_sha256": self.legacy_sha,
                "format_id": native.FORMAT_ID, "projection_digest": projection_profile_digest(),
                "projection_profile_digest": successor_profile,
                "legacy_format_id": native.LEGACY_FORMAT_ID,
                "legacy_projection_profile_digest": legacy_profile,
                "qualification_sha256": self.qualification_sha,
            },
        }))
        record.chmod(0o444)
        library.parent.chmod(0o555)
        release_root.chmod(0o555)
        environment = dict(os.environ)
        for name in (*runtime._LIBRARY_ENV, *runtime._ADMISSION_ENV):
            environment.pop(name, None)
        try:
            with patch.dict(os.environ, environment, clear=True), \
                    patch.object(native, "_admission_custody"), runtime.release_native_environment(release_root):
                self.assertEqual(os.environ["RH_NATIVE_INDEX_SHA256"], self.successor_sha)
                yield release_root
        finally:
            release_root.chmod(0o755)
            library.parent.chmod(0o755)
            record.chmod(0o600)
            library.chmod(0o600)

    @staticmethod
    def _native_state(store):
        # Full small-fixture state is intentional here. Never use this helper
        # against the retained staging corpus or a production database.
        if store.paths.database.stat().st_size > 64 * 1024 * 1024:
            raise AssertionError("profile-adoption fixture unexpectedly exceeds its small-database bound")
        with closing(sqlite3.connect(store.paths.database, isolation_level=None, timeout=0)) as connection:
            connection.execute("BEGIN")
            tables = [row[0] for row in connection.execute(
                "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*' ORDER BY name")]
            result = {table: tuple(sorted((tuple(row) for row in connection.execute(
                'SELECT * FROM "' + table.replace('"', '""') + '"')), key=repr)) for table in tables}
        return result

    @staticmethod
    def _adopt(store, **changes):
        metadata = store.read_metadata()
        arguments = dict(expected_project_commit=metadata["current_project_commit"],
            expected_root_digest=metadata["current_root_digest"],
            expected_canonical_authority_digest=metadata["canonical_authority_digest"],
            command_id="profile.adoption", actor="profile-adoption-fixture",
            created_at="2026-10-22T00:00:00+00:00")
        arguments.update(changes)
        return store.adopt_native_compact_page_profile(**arguments)

    @staticmethod
    def _matches(store, fixture, cut, query):
        with store.direct_recovery_read_scope():
            page = store.read_owner_content_search_page(mission_id=fixture.mission_id,
                projection_variant="root", kinds=("context",), fields=("content",),
                query=query, source_project_commit=cut, revision_scope="current_at_cut")
        return [(item["reference"]["identity"], item["reference"]["revision"]) for item in page["items"]]

    def test_explicit_adoption_preserves_all_pages_witness_and_history(self):
        fixture, introduction, prior = self._legacy_fixture()
        before = self._native_state(fixture.store)
        with self._successor_runtime(fixture, introduction):
            store = store_module.WorkspaceStore.open(fixture.store.paths)
            metadata = store.read_metadata()
            cut = metadata["current_project_commit"]
            self.assertEqual(store.read_context_revision("context.profile-adoption"), prior)
            self.assertEqual(self._native_state(store), before, "opening or reading implicitly adopted the Store")
            with store.snapshot_connection() as connection:
                connection.execute("BEGIN")
                old_descriptor = json.loads(connection.execute(
                    "SELECT owner_content_index_json FROM transition_journal WHERE project_commit_no=?", (cut,)).fetchone()[0])
                self.assertIsNone(profile._authenticated_adoption(connection))
                # Exercise the loaded native writer, not only Python's earlier
                # admission refusal. No semantic delta can bypass adoption.
                with self.assertRaisesRegex(sqlite3.DatabaseError, "legacy stores require explicit profile adoption"):
                    connection.execute("SELECT rhx_apply_delta(?,?)",
                        (json.dumps(old_descriptor), json.dumps({}))).fetchone()
                connection.execute("ROLLBACK")
            adopted = self._adopt(store)
            current = store.read_metadata()
            self.assertEqual(adopted["project_commit"], cut + 1)
            self.assertEqual(adopted["descriptor"]["generation"], old_descriptor["generation"] + 1)
            self.assertNotEqual(adopted["descriptor"]["projection_profile_digest"],
                old_descriptor["projection_profile_digest"])
            self.assertEqual((current["current_project_commit"], current["canonical_authority_digest"],
                current["root_identity"], current["current_writer_epoch"], current["lifecycle"]),
                (cut + 1, metadata["canonical_authority_digest"], metadata["root_identity"], None, metadata["lifecycle"]))
            after = self._native_state(store)
            changed = {"rhx_index_meta", "workspace_metadata", "project_commit", "transition_journal",
                "command_result", "writer_epoch", "current_dependency_projection"}
            self.assertEqual(set(before), set(after))
            for table in set(before) - changed:
                self.assertEqual(after[table], before[table], table)
            self.assertTrue(before["rhx_index_pages"])
            self.assertTrue(any(bytes(row[1]).startswith(b"RHXMAP02") for row in before["rhx_index_pages"]))
            for table in ("project_commit", "transition_journal", "command_result", "writer_epoch"):
                self.assertEqual(len(after[table]), len(before[table]) + 1, table)
                self.assertTrue(set(before[table]).issubset(set(after[table])), table)
            old_manifest = json.loads(before["rhx_index_meta"][0][1])
            new_manifest = json.loads(after["rhx_index_meta"][0][1])
            self.assertEqual(new_manifest["roots"], old_manifest["roots"])
            self.assertEqual(new_manifest["next_page"], old_manifest["next_page"])
            self.assertEqual(new_manifest["profile_adoption"], adopted["adoption"])
            expected_temporal = deepcopy(old_manifest["temporal"])
            expected_temporal["tree"]["latest_cut"] = cut + 1
            self.assertEqual(new_manifest["temporal"], expected_temporal)
            with store.snapshot_connection() as connection:
                self.assertEqual(profile.witness(connection), introduction)
                self.assertEqual(profile._authenticated_adoption(connection), adopted["adoption"])
                self.assertFalse(native.bridge_for(connection).call("rhx_stats")["staged"])
                journal = connection.execute("SELECT * FROM transition_journal WHERE project_commit_no=?", (cut + 1,)).fetchone()
                self.assertEqual(journal["command_kind"], profile.ADOPTION_COMMAND)
                self.assertEqual(journal["canonical_effect"], "none")
                for column in ("changed_heads_json", "changed_head_rows_json", "auxiliary_writes_json", "evidence_head_advances_json"):
                    self.assertEqual(json.loads(journal[column]), [], column)
            self.assertEqual(self._matches(store, fixture, cut, "strasse"), [("context.profile-adoption", 1)])
            self.assertEqual(self._matches(store, fixture, cut + 1, "strasse"), [("context.profile-adoption", 1)])
            with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "already adopted"):
                self._adopt(store)
            self.assertEqual(self._native_state(store), after)
        with self._legacy_runtime(), self.assertRaises((store_module.WorkspaceIntegrityError, ValueError, sqlite3.DatabaseError)):
            store_module.WorkspaceStore.open(fixture.store.paths)

    def test_cold_successor_save_preserves_legacy_and_current_reads(self):
        fixture, introduction, prior = self._legacy_fixture()
        # Make the adoption source an ordinary native save, distinct from the
        # original bounded introduction boundary. This also makes the proof-cost
        # regression below capable of detecting a full unrelated envelope scan.
        with self._legacy_runtime():
            metadata = fixture.store.read_metadata()
            fixture.lease = fixture.store.claim_writer(owner="successor-writer-test", creation_basis="legacy-source-save",
                expected_project_commit=metadata["current_project_commit"], expected_root_digest=metadata["current_root_digest"],
                expected_canonical_authority_digest=metadata["canonical_authority_digest"])
            fixture._commit_context(context_id="context.legacy-after-introduction",
                payload={"purpose": "independent legacy source operation"}, command_id="profile.legacy.context",
                expected_revision=None, expected_digest=None)
            self._helper().quiesce(fixture)
        with self._successor_runtime(fixture, introduction):
            fixture.store = store_module.WorkspaceStore.open(fixture.store.paths)
            adopted = self._adopt(fixture.store)
            source_cut = adopted["adoption"]["source_tail"]["project_commit"]
            metadata = fixture.store.read_metadata()
            fixture.lease = fixture.store.claim_writer(owner="successor-writer-test", creation_basis="adopted-profile-test",
                expected_project_commit=metadata["current_project_commit"], expected_root_digest=metadata["current_root_digest"],
                expected_canonical_authority_digest=metadata["canonical_authority_digest"])
            saved = fixture._commit_context(context_id="context.profile-adoption",
                payload={"purpose": "compact successor replacement"}, command_id="profile.successor.context",
                expected_revision=prior["revision"], expected_digest=prior["payload_digest"])
            self._helper().quiesce(fixture)
            cold = store_module.WorkspaceStore.open(fixture.store.paths)
            self.assertEqual(cold.read_context_revision("context.profile-adoption")["revision"], 2)
            self.assertEqual(self._matches(cold, fixture, source_cut, "strasse"), [("context.profile-adoption", 1)])
            self.assertEqual(self._matches(cold, fixture, saved.project_commit, "compact successor"), [("context.profile-adoption", 2)])
            self.assertEqual(self._matches(cold, fixture, source_cut, "compact successor"), [])
            with cold.snapshot_connection() as connection:
                self.assertEqual(profile.witness(connection), introduction)
                with patch.object(store_module, "_validated_commit_envelope",
                        wraps=store_module._validated_commit_envelope) as envelopes:
                    self.assertEqual(profile._authenticated_adoption(connection), adopted["adoption"])
                full_cuts = {call.kwargs.get("commit_no") for call in envelopes.call_args_list}
                self.assertIn(adopted["project_commit"], full_cuts)
                self.assertNotIn(source_cut, full_cuts,
                    "ordinary adoption proof reparsed the historical source command's full envelope")
                self.assertNotIn(saved.project_commit, full_cuts,
                    "ordinary adoption proof reparsed the current command's full envelope")
                pages = tuple(bytes(row[0]) for row in connection.execute("SELECT body FROM rhx_index_pages"))
                self.assertTrue(any(body.startswith(b"RHXMAP03") for body in pages))
                self.assertTrue(any(body.startswith(b"RHXMAP02") for body in pages), "ordinary save unexpectedly rewrote the entire old graph")
                self.assertFalse(native.bridge_for(connection).call("rhx_stats")["staged"])

    def test_late_publication_and_native_finalization_failures_roll_back(self):
        fixture, introduction, _prior = self._legacy_fixture()
        before = self._native_state(fixture.store)
        with self._successor_runtime(fixture, introduction):
            store = store_module.WorkspaceStore.open(fixture.store.paths)
            append = profile._append_introduction
            native_call = native.NativeConnection.call
            for phase in ("publication", "native_finalize", "post_finalize_readback"):
                touched = []
                def fail_publication(*args, **kwargs):
                    result = append(*args, **kwargs)
                    if phase == "publication":
                        touched.append(phase)
                        raise RuntimeError("injected after eventless publication")
                    return result
                def fail_native(bridge, name, *args):
                    result = native_call(bridge, name, *args)
                    if name == "rhx_finalize":
                        touched.append("finalized")
                        if phase == "native_finalize":
                            raise RuntimeError("injected after actual native finalize")
                    if (phase == "post_finalize_readback" and "finalized" in touched
                            and name == "rhx_read" and args[-1] == {"op": "profile_adoption"}):
                        touched.append(phase)
                        raise RuntimeError("injected after finalized adoption readback")
                    return result
                with self.subTest(phase=phase), patch.object(profile, "_append_introduction", fail_publication), \
                        patch.object(native.NativeConnection, "call", fail_native), self.assertRaisesRegex(RuntimeError, "injected"):
                    self._adopt(store)
                self.assertTrue(touched, phase)
                self.assertEqual(self._native_state(store), before, phase)
                with store.snapshot_connection() as connection:
                    self.assertIsNone(profile._authenticated_adoption(connection))
                    self.assertFalse(native.bridge_for(connection).call("rhx_stats")["staged"])
            # Failures did not poison a later independently requested operation.
            adopted = self._adopt(store)
            self.assertEqual(store.read_metadata()["current_project_commit"], adopted["project_commit"])

    def test_retained_writer_adoption_authenticates_lease_and_releases_atomically(self):
        fixture, introduction, prior = self._legacy_fixture()

        def claim(store, owner):
            metadata = store.read_metadata()
            return store.claim_writer(owner=owner, creation_basis="retained adoption lease fixture",
                expected_project_commit=metadata["current_project_commit"],
                expected_root_digest=metadata["current_root_digest"],
                expected_canonical_authority_digest=metadata["canonical_authority_digest"])

        def release(store, lease):
            metadata = store.read_metadata()
            store.release_writer(lease, expected_project_commit=metadata["current_project_commit"],
                expected_root_digest=metadata["current_root_digest"],
                expected_canonical_authority_digest=metadata["canonical_authority_digest"])

        with self._legacy_runtime():
            stale = claim(fixture.store, "profile-stale-writer")
            release(fixture.store, stale)
            retained = claim(fixture.store, "profile-retained-writer")
            foreign_store = store_module.WorkspaceStore.initialize_direct_mission_workspace(
                WorkspacePaths.from_root(Path(fixture.temporary.name) / "foreign-lease"),
                project_id="project.profile-foreign", canonical_snapshot=fixture.canonical_snapshot,
                actor="profile-foreign-writer")
            foreign = claim(foreign_store, "profile-foreign-writer")
        # Forging the visible fields must not manufacture an issued capability.
        unissued = object.__new__(store_module.WriterLease)
        for key, value in (("project_id", retained.project_id), ("epoch", retained.epoch),
                ("owner", retained.owner), ("_issuer_seal", "0" * 64)):
            object.__setattr__(unissued, key, value)

        with self._successor_runtime(fixture, introduction):
            store = store_module.WorkspaceStore.open(fixture.store.paths)
            metadata = store.read_metadata()
            cut = metadata["current_project_commit"]
            before = self._native_state(store)
            executive = store.read_active_executive_epoch(fixture.mission_id)
            self.assertEqual(metadata["current_writer_epoch"], retained.epoch)
            self.assertEqual(metadata["lifecycle"], "active")
            with store.snapshot_connection() as connection:
                history = _ColdFixture.history_rows(connection, cut)
                original_writer = dict(connection.execute(
                    "SELECT * FROM writer_epoch WHERE epoch=?", (retained.epoch,)).fetchone())
            try:
                with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "inactive source"):
                    self._adopt(store)
                self.assertEqual(self._native_state(store), before)
                for name, rejected in (("stale", stale), ("foreign", foreign), ("unissued", unissued)):
                    with self.subTest(lease=name), self.assertRaises(store_module.StaleWriterError):
                        self._adopt(store, retained_writer_lease=rejected)
                    self.assertEqual(self._native_state(store), before, name)
                # Even a real current lease cannot bypass the exact source cut.
                with self.assertRaises(store_module.WorkspaceStoreError):
                    self._adopt(store, retained_writer_lease=retained, expected_project_commit=cut - 1)
                self.assertEqual(self._native_state(store), before)
            finally:
                # The foreign fixture keeps its original runtime custody;
                # never borrow the main fixture's successor release grant.
                with self._legacy_runtime():
                    release(foreign_store, foreign)

            native_call = native.NativeConnection.call
            finalized = []
            adoption_arguments = {"retained_writer_lease": retained, "created_at": store._clock()}
            def fail_after_finalize(bridge, name, *args):
                result = native_call(bridge, name, *args)
                if name == "rhx_finalize":
                    finalized.append(True)
                    raise RuntimeError("injected after retained-writer native finalize")
                return result

            with patch.object(store, "_release_writer_in_transaction",
                    wraps=store._release_writer_in_transaction) as released, \
                    patch.object(native.NativeConnection, "call", fail_after_finalize), \
                    self.assertRaisesRegex(RuntimeError, "injected after retained-writer"):
                self._adopt(store, **adoption_arguments)
            released.assert_called_once()
            self.assertEqual(finalized, [True])
            self.assertEqual(self._native_state(store), before,
                "late adoption failure did not roll back the original active writer and profile together")
            self.assertEqual(store.read_metadata(), metadata)
            with store.snapshot_connection() as connection:
                self.assertIsNone(profile._authenticated_adoption(connection))
                self.assertFalse(native.bridge_for(connection).call("rhx_stats")["staged"])
                store._assert_writer(connection, retained)

            adopted = self._adopt(store, **adoption_arguments)
            cold = store_module.WorkspaceStore.open(store.paths)
            current = cold.read_metadata()
            self.assertEqual(current["current_project_commit"], cut + 1)
            self.assertEqual(current["current_writer_epoch"], None)
            self.assertEqual(current["lifecycle"], "quiesced")
            self.assertEqual(current["canonical_authority_digest"], metadata["canonical_authority_digest"])
            self.assertEqual(cold.read_active_executive_epoch(fixture.mission_id), executive)
            self.assertEqual(cold.read_context_revision("context.profile-adoption"), prior)
            with cold.snapshot_connection() as connection:
                writer = dict(connection.execute("SELECT * FROM writer_epoch WHERE epoch=?",
                    (retained.epoch,)).fetchone())
                self.assertEqual(writer["lifecycle"], "quiesced")
                self.assertIsNotNone(writer["closed_at"])
                for key in set(original_writer) - {"lifecycle", "closed_at", "row_digest"}:
                    self.assertEqual(writer[key], original_writer[key], key)
                self.assertEqual(_ColdFixture.history_rows(connection, cut), history)
                self.assertEqual(profile.witness(connection), introduction)
                self.assertEqual(profile._authenticated_adoption(connection), adopted["adoption"])
                with self.assertRaises(store_module.StaleWriterError):
                    cold._assert_writer(connection, retained)
            after = self._native_state(cold)
            changed = {"rhx_index_meta", "workspace_metadata", "project_commit", "transition_journal",
                "command_result", "writer_epoch", "current_dependency_projection"}
            self.assertEqual(set(after), set(before))
            for table in set(before) - changed:
                self.assertEqual(after[table], before[table], table)

    def test_wrong_source_and_tampered_adoption_bindings_are_rejected(self):
        fixture, introduction, _prior = self._legacy_fixture()
        before = self._native_state(fixture.store)
        with self._successor_runtime(fixture, introduction):
            store = store_module.WorkspaceStore.open(fixture.store.paths)
            for changes in ({"expected_project_commit": store.read_metadata()["current_project_commit"] - 1},
                    {"expected_root_digest": "0" * 64}, {"expected_canonical_authority_digest": "0" * 64}):
                with self.subTest(changes=changes), self.assertRaises(store_module.WorkspaceStoreError):
                    self._adopt(store, **changes)
                self.assertEqual(self._native_state(store), before)
            with store.direct_recovery_read_scope(), self.assertRaisesRegex(
                    store_module.WorkspaceIntegrityError, "held Store scope"):
                self._adopt(store)
            self.assertEqual(self._native_state(store), before)
            metadata = store.read_metadata()
            lease = store.claim_writer(owner="profile-active-source", creation_basis="adoption active-source rejection",
                expected_project_commit=metadata["current_project_commit"], expected_root_digest=metadata["current_root_digest"],
                expected_canonical_authority_digest=metadata["canonical_authority_digest"])
            active = self._native_state(store)
            with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "inactive source"):
                self._adopt(store)
            self.assertEqual(self._native_state(store), active)
            metadata = store.read_metadata()
            store.release_writer(lease, expected_project_commit=metadata["current_project_commit"],
                expected_root_digest=metadata["current_root_digest"],
                expected_canonical_authority_digest=metadata["canonical_authority_digest"])
            adopted = self._adopt(store)
            after = self._native_state(store)
            body = adopted["adoption"]
            changes = (
                ("source_tail", "project_commit", body["source_tail"]["project_commit"] - 1),
                ("source_tail", "root_digest", "0" * 64),
                ("source_tail", "current_dependency_root_digest", "0" * 64),
                ("source_tail", "capture_coverage_root_digest", "0" * 64),
                ("previous_index_descriptor", "root_digest", "0" * 64),
                (None, "original_witness_sha256", "0" * 64),
                (None, "root_identity", "wrong-historical-root"),
                (None, "qualification_sha256", "0" * 64),
                (None, "target_profile_digest", body["source_profile_digest"]),
            )
            with store.snapshot_connection() as connection:
                for container, key, value in changes:
                    tampered = deepcopy(body)
                    (tampered if container is None else tampered[container])[key] = value
                    with self.subTest(container=container, key=key), self.assertRaises((store_module.WorkspaceIntegrityError, ValueError)):
                        profile._verify_adoption_boundary(connection, tampered, introduction)
            # Persisted source/journal/manifest corruption is also rejected by
            # the normal authenticated adoption read, in rollback-only fixture
            # transactions. No corruption is retained or repaired by this test.
            for fault in ("source", "boundary", "body"):
                with self.subTest(fault=fault), closing(schema._connect_workspace(store.paths.database)) as connection:
                    connection.execute("BEGIN IMMEDIATE")
                    try:
                        if fault == "source":
                            connection.execute("UPDATE project_commit SET root_digest=? WHERE commit_no=?",
                                ("0" * 64, body["source_tail"]["project_commit"]))
                        elif fault == "boundary":
                            connection.execute("UPDATE transition_journal SET authorization_json='{}' WHERE project_commit_no=?",
                                (adopted["project_commit"],))
                        else:
                            manifest = json.loads(connection.execute("SELECT manifest FROM rhx_index_meta").fetchone()[0])
                            manifest["profile_adoption"]["qualification_sha256"] = "0" * 64
                            connection.execute("UPDATE rhx_index_meta SET manifest=?", (canonical_json_bytes(manifest),))
                        with self.assertRaises((store_module.WorkspaceIntegrityError, ValueError, sqlite3.DatabaseError)):
                            profile._authenticated_adoption(connection)
                    finally:
                        connection.execute("ROLLBACK")
                self.assertEqual(self._native_state(store), after)

    def test_legacy_and_mixed_backups_restore_with_new_physical_root(self):
        from test_workspace_recovery import WorkspaceRecoveryTests
        # Two small, independently authored images qualify both asymmetric
        # reader cases. These are not copies of the retained staging database,
        # a full-corpus restore gate, or production takeover instructions.
        for mixed in (False, True):
            with self.subTest(mixed=mixed):
                fixture = WorkspaceRecoveryTests(methodName="runTest")
                self.addCleanup(fixture.doCleanups)
                with self._legacy_runtime():
                    fixture.setUp()
                    introduction = self._helper().introduce(fixture)
                with self._successor_runtime(fixture, introduction) as release_root:
                    fixture.store = store_module.WorkspaceStore.open(fixture.paths)
                    source_cut = fixture.store.read_metadata()["current_project_commit"]
                    prior_candidate = fixture.store.read_candidate_revision(
                        mission_id=fixture.mission_id, candidate_id="candidate.recovery-closure")
                    with fixture.store.snapshot_connection() as connection:
                        prior_history = _ColdFixture.history_rows(connection, source_cut)
                    adopted = None
                    if mixed:
                        adopted = self._adopt(fixture.store)
                        metadata = fixture.store.read_metadata()
                        lease = fixture.store.claim_writer(owner="profile-restore-source",
                            creation_basis="mixed-format recovery fixture",
                            expected_project_commit=metadata["current_project_commit"],
                            expected_root_digest=metadata["current_root_digest"],
                            expected_canonical_authority_digest=metadata["canonical_authority_digest"])
                        fixture.store.commit_context_revision(executive_epoch_id=fixture.epoch_id,
                            context_id="context.mixed-profile", payload={"mission_id": fixture.mission_id,
                                "purpose": "mixed-format restored context"},
                            expected_head_revision=None, expected_head_payload_digest=None,
                            lease=lease, command_id="profile.restore.context", actor="profile-restore-source",
                            expected_canonical_authority_digest=metadata["canonical_authority_digest"])
                        fixture.release_writer(lease)
                    source_metadata = fixture.store.read_metadata()
                    before = self._native_state(fixture.store)
                    backup = fixture.create_backup("profile-mixed" if mixed else "profile-legacy")
                    self.assertEqual(self._native_state(fixture.store), before)
                    portable = fixture.portable_copy(backup, "portable-profile")
                    parent = fixture.root / "research-staging" / "workspaces"
                    parent.mkdir(parents=True)
                    target = parent / fixture.mission_id
                    self.addCleanup(recovery._remove_tree, target, owned_parent=parent, ignore_errors=True)
                    imported = recovery.import_portable_backup_to_staging(
                        backup_directory=portable, target_root=target,
                        installed_release_root=release_root, installed_release_sha=release_root.name,
                        mission_id=fixture.mission_id, expected_backup_id=backup.manifest.backup_id,
                        expected_manifest_sha256=backup.manifest.manifest_sha256)
                    self.assertEqual(imported.status, "staging_imported_quiesced")
                    self.assertNotEqual(imported.source_root_identity, imported.target_root_identity)
                    self.assertTrue(imported.source_material_unchanged)
                    cold = store_module.WorkspaceStore.open(WorkspacePaths.from_root(target))
                    metadata = cold.read_metadata()
                    self.assertEqual(metadata["root_identity"], cold.paths.root_identity)
                    self.assertNotEqual(metadata["root_identity"], source_metadata["root_identity"])
                    for field in ("current_project_commit", "current_root_digest", "transition_head_digest",
                            "canonical_authority_digest"):
                        self.assertEqual(metadata[field], source_metadata[field], field)
                    self.assertEqual(cold.read_candidate_revision(mission_id=fixture.mission_id,
                        candidate_id="candidate.recovery-closure"), prior_candidate)
                    with cold.snapshot_connection() as connection:
                        self.assertEqual(profile.witness(connection), introduction)
                        self.assertEqual(_ColdFixture.history_rows(connection, source_cut), prior_history)
                        actual_adoption = profile._authenticated_adoption(connection)
                        self.assertEqual(actual_adoption, adopted["adoption"] if mixed else None)
                        if mixed:
                            self.assertNotEqual(actual_adoption["root_identity"], metadata["root_identity"])
                            pages = tuple(bytes(row[0]) for row in connection.execute("SELECT body FROM rhx_index_pages"))
                            self.assertTrue(any(body.startswith(b"RHXMAP02") for body in pages))
                            self.assertTrue(any(body.startswith(b"RHXMAP03") for body in pages))
                    if mixed:
                        self.assertEqual(cold.read_context_revision("context.mixed-profile")["revision"], 1)
                    else:
                        restored_legacy = self._native_state(cold)
                        with cold.snapshot_connection() as connection:
                            connection.execute("BEGIN")
                            descriptor = json.loads(connection.execute(
                                "SELECT owner_content_index_json FROM transition_journal "
                                "WHERE project_commit_no=?", (metadata["current_project_commit"],)).fetchone()[0])
                            with self.assertRaisesRegex(sqlite3.DatabaseError,
                                    "legacy stores require explicit profile adoption"):
                                connection.execute("SELECT rhx_apply_delta(?,?)",
                                    (json.dumps(descriptor), json.dumps({}))).fetchone()
                            connection.execute("ROLLBACK")
                        self.assertEqual(self._native_state(cold), restored_legacy)
                        adopted = self._adopt(cold, command_id="profile.restored.adoption")
                        self.assertEqual(adopted["adoption"]["root_identity"], metadata["root_identity"])

                    # A successful import/read is not serving-writer proof.
                    # Use the restored owner's ordinary lease and the fixture's
                    # existing executive epoch; no takeover or epoch fabrication.
                    metadata = cold.read_metadata()
                    lease = cold.claim_writer(owner=imported.writer_owner,
                        creation_basis="restored profile serving writer",
                        expected_project_commit=metadata["current_project_commit"],
                        expected_root_digest=metadata["current_root_digest"],
                        expected_canonical_authority_digest=metadata["canonical_authority_digest"])
                    try:
                        saved = cold.commit_context_revision(executive_epoch_id=fixture.epoch_id,
                            context_id="context.restored-successor", payload={"mission_id": fixture.mission_id,
                                "purpose": "ordinary save after physical-root rebinding"},
                            expected_head_revision=None, expected_head_payload_digest=None,
                            lease=lease, command_id="profile.restored.context", actor=imported.writer_owner,
                            expected_canonical_authority_digest=metadata["canonical_authority_digest"])
                    finally:
                        released = cold.read_metadata()
                        cold.release_writer(lease,
                            expected_project_commit=released["current_project_commit"],
                            expected_root_digest=released["current_root_digest"],
                            expected_canonical_authority_digest=released["canonical_authority_digest"])
                    reopened = store_module.WorkspaceStore.open(cold.paths)
                    current = reopened.read_context_revision("context.restored-successor")
                    self.assertEqual(current["revision"], 1)
                    self.assertEqual(current["payload"]["purpose"],
                        "ordinary save after physical-root rebinding")
                    self.assertEqual(reopened.read_metadata()["current_project_commit"], saved.project_commit)
                    self.assertEqual(reopened.read_candidate_revision(mission_id=fixture.mission_id,
                        candidate_id="candidate.recovery-closure"), prior_candidate)
                    with reopened.snapshot_connection() as connection:
                        self.assertEqual(profile.witness(connection), introduction)
                        self.assertEqual(_ColdFixture.history_rows(connection, source_cut), prior_history)
                        self.assertEqual(profile._authenticated_adoption(connection), adopted["adoption"])
                        self.assertFalse(native.bridge_for(connection).call("rhx_stats")["staged"])
                    self.assertEqual(self._native_state(fixture.store), before)


if __name__ == "__main__":
    unittest.main()
