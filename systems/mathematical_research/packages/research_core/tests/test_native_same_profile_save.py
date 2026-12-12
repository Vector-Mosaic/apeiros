"""RH staging only. Exercise two installed v4 writers on one synthetic BSD Store.

The incumbent is RH_NATIVE_INDEX_WRITER_TEST_LIBRARY/SHA256 and the candidate
is RH_NATIVE_INDEX_LIBRARY/SHA256. Both come from separately sealed products.
This fixture uses their real issuer custody and compatibility declarations.

For the additional schema13 introduction and adoption case, pass absolute
sealed release roots in RH_NATIVE_INDEX_INTRODUCTION_TEST_RELEASE (original
v3), RH_NATIVE_INDEX_PREDECESSOR_TEST_RELEASE (last v3) and
RH_NATIVE_INDEX_ADOPTION_TEST_RELEASE (v4 upgrade). The only mutable data
is the private six-cut synthetic historical fixture and its working index.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_bsd_mission_genesis_cli as genesis
import test_scientific_save_replay as replay
import schema13_incumbent_fixture as historical
from research_core import native_store as native, release_native_runtime as runtime
from research_core import native_store_profile as profile
from research_core.native_store_readiness import read_native_index_readiness
from research_core.workspace_paths import attest_current_principal, stable_principal_owner_binding


_OLD = ("RH_NATIVE_INDEX_WRITER_TEST_LIBRARY", "RH_NATIVE_INDEX_WRITER_TEST_SHA256")
_NEW = ("RH_NATIVE_INDEX_LIBRARY", "RH_NATIVE_INDEX_SHA256")
_ORIGIN = "RH_NATIVE_INDEX_INTRODUCTION_TEST_RELEASE"
_PREDECESSOR = "RH_NATIVE_INDEX_PREDECESSOR_TEST_RELEASE"
_ADOPTER = "RH_NATIVE_INDEX_ADOPTION_TEST_RELEASE"
_TABLES = ("rhx_index_meta", "rhx_index_pages", "rhx_index_blobs", "rhx_index_blob_refs",
           "rhx_rebuild_job", "rhx_store_profile")


def _image(connection):
    # Compare the actual rows, including keys, counts, page IDs and complete
    # bodies. Only used for the small disposable Store created by this test.
    return {table: [tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY 1")]
            for table in _TABLES}


@unittest.skipUnless(os.name == "posix" and all(os.environ.get(key) for key in _OLD + _NEW),
                     "requires two installed v4 releases on staging")
class NativeSameProfileSaveTests(unittest.TestCase):
    setUp = genesis.BSDMissionGenesisCliTests.setUp
    run_genesis = genesis.BSDMissionGenesisCliTests.run_genesis
    open_organization = genesis.BSDMissionGenesisCliTests.open_organization
    _publish = replay.ScientificSaveReplayTests._publish
    mission_id = genesis.TOOL.BSD_MISSION_ID
    witness_version = 4

    @contextmanager
    def _release(self, root):
        with patch.dict(os.environ):
            for key in _NEW:
                os.environ.pop(key, None)
            with runtime.release_native_environment(root):
                capability = native._INSTALLED_RUNTIME_COMPATIBILITY.get()
                self.assertIsNotNone(capability)
                yield capability

    @contextmanager
    def _installed(self, keys):
        library = Path(os.environ[keys[0]]).resolve(strict=True)
        digest = os.environ[keys[1]]
        with self._release(library.parents[1]) as capability:
            self.assertEqual(tuple(os.environ.get(k) for k in _NEW), (str(library), digest))
            self.assertIs(type(capability), native.InstalledPostingSegmentUpgrade)
            if self.witness_version == 3:
                self.assertEqual(capability.producer_native_sha256, self.producer)
                self.assertEqual(capability.predecessor_native_sha256, self.predecessor)
                self.assertNotIn(self.producer, capability.v4_genesis_producer_sha256s)
            elif keys == _NEW:
                self.assertIn(self.producer, capability.v4_genesis_producer_sha256s)
            yield

    def _reopen(self):
        self.mission = genesis.TOOL.MissionInterface.open(
            self.workspace, genesis.TOOL.BSD_PROJECT_ID, self.mission_id,
            canonical_repo_root=genesis.REPO_ROOT,
        )
        return self.mission._store

    def _check_image(self, expected, actual):
        for table in _TABLES:
            self.assertTrue(expected[table] == actual[table], f"native bytes differ in {table}")

    def _check_cut(self, store, expected, *, serving=native.POSTING_SEGMENT_FORMAT_ID):
        ready = read_native_index_readiness(store)
        self.assertEqual(ready["native_sha256"], os.environ[_NEW[1]])
        self.assertEqual(ready["producer_native_sha256"], self.producer)
        self.assertEqual(ready["format_id"], serving)
        self.assertEqual(ready["witness_version"], self.witness_version)
        if self.witness_version == 3 and serving == native.POSTING_SEGMENT_FORMAT_ID:
            with store.snapshot_connection() as connection:
                self.assertEqual(profile.witness(connection), self.introduction)
                self.assertEqual(profile._authenticated_adoptions(connection), (self.adoption,))
        if expected is not None:
            self.assertEqual(ready, expected | {"native_sha256": ready["native_sha256"]})
        return ready

    def _refuse_commit(self, update):
        original = native.NativeIndex.retire_previous_root
        finalized, denied = [], []

        def authorize(code, first, *_):
            if code == sqlite3.SQLITE_TRANSACTION and first == "COMMIT":
                denied.append(True)
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        def observe(index, previous):
            original(index, previous)
            self.assertTrue(index.connection.in_transaction)
            self.assertFalse(getattr(index.connection, "_workspace_authorizer_active", False))
            finalized.append((index.descriptor, _image(index.connection)))
            index.connection.set_authorizer(authorize)

        with patch.object(native.NativeIndex, "retire_previous_root", observe):
            with self.assertRaises(sqlite3.DatabaseError) as error:
                self._publish("same-revision", update)
        self.assertEqual(error.exception.sqlite_errorcode, sqlite3.SQLITE_AUTH)
        self.assertEqual(denied, [True])
        self.assertEqual(len(finalized), 1)
        self.assertEqual(self.mission.original_participant_operation(
            "same-revision", binding=self.worker)["state"], "no_committed_effects")
        return finalized[0]

    def _check_history(self, store, old, new):
        with store.direct_recovery_read_scope():
            for cut, scope, text, revisions in (
                (old, "current_at_cut", "needleold", [1]),
                (old, "current_at_cut", "needlenew", []),
                (new, "current_at_cut", "needleold", []),
                (new, "current_at_cut", "needlenew", [2]),
                (new, "retained_history", "needleold", [1]),
                (new, "retained_history", "needlenew", [2]),
            ):
                page = store.read_owner_content_search_page(
                    mission_id=self.mission_id, projection_variant="root",
                    kinds=("context",), fields=("content",), query=text,
                    source_project_commit=cut, revision_scope=scope,
                )
                self.assertEqual([(item["reference"]["identity"], item["reference"]["revision"])
                                  for item in page["items"]], [("selected", rev) for rev in revisions])

    def test_installed_same_v4_writers_match_after_refused_commits_and_cold_retry(self):
        self.producer = os.environ[_OLD[1]]
        self.assertNotEqual(self.producer, os.environ[_NEW[1]])
        with self._installed(_OLD):
            self.mission, organization = self.open_organization()
            self.worker = organization.bootstrap(scopes=[
                {"owner_kind": "context", "owner_id": "selected", "treatment_ids": None}])
            seed = replay._create("selected", {"input": replay._treatment("needleold Straße λ")})
            prior, = self._publish("seed", seed)["context_references"]
            store = self.mission._store
            self.assertEqual(store.read_metadata()["schema_version"], 13)
            self.assertEqual(store.read_metadata()["root_digest_version"], 6)
        self._compare_writers(prior)

    def _introduce_v3(self):
        from research_core.mission_attempt_runtime import installed_release_source_digest

        root = Path(os.environ[_ORIGIN])
        with self._release(root) as origin:
            self.assertIs(type(origin), native.InstalledRuntimeProfileUpgrade)
            self.producer = origin.runtime_native_sha256
            # This v3 producer's private TEMP schema predates the successor
            # declaration. Only its genuine paired Python owner can construct
            # these pages. Re-open the durable bytes here from a fresh handle.
            installed_release_source_digest(root, root.name)
            subprocess.run([sys.executable, "-IB", Path(__file__).with_name("native_schema13_replay_fixture.py"),
                            root, self.directory], check=True)
            store = self._reopen()
            with store.snapshot_connection() as connection:
                self.introduction = profile.witness(connection)
                self.assertEqual(self.introduction["format_id"], native.PREDECESSOR_FORMAT_ID)
                self.assertEqual(self.introduction["construction"]["catchup_count"], 6)
            ready = self._check_cut(store, None, serving=native.PREDECESSOR_FORMAT_ID)
            self.assertEqual(ready["current_project_commit"], 7)
            return ready

    def _seed(self, identity, text):
        create = replay._create(identity, {"input": replay._treatment(text)})
        create["create"]["mission_id"] = self.mission_id
        reference, = self._publish("seed-" + identity, create)["context_references"]
        return reference

    @unittest.skipUnless(all(os.environ.get(key) for key in (_ORIGIN, _PREDECESSOR, _ADOPTER)),
                         "requires original v3, last v3 and v4 upgrade releases")
    def test_introduced_v3_adopted_v4_matches_after_refused_commits_and_cold_retry(self):
        self.witness_version = 3
        self.mission_id = historical.MISSION
        self.workspace = self.directory / self.mission_id
        self.assertEqual(genesis.TOOL.BSD_PROJECT_ID, historical.PROJECT)
        initial = self._introduce_v3()
        with self._release(Path(os.environ[_PREDECESSOR])) as predecessor:
            self.assertIs(type(predecessor), native.InstalledRuntimeProfileUpgrade)
            self.assertEqual(predecessor.producer_native_sha256, self.producer)
            self.predecessor = predecessor.runtime_native_sha256
            store = self._reopen()
            self._check_cut(store, initial, serving=native.PREDECESSOR_FORMAT_ID)
            self.assertEqual(self.mission.admit_participant_runtime()["runtime_kind"], "research")
            participant = store.read_mission_organization_record(
                self.mission_id, "participant", "p.bsd.fixture")["document"]
            self.worker = {"participant_id": participant["record_id"], "execution_id": participant["execution_id"],
                           "native_thread_id": participant["native_thread_id"]}
            prior = self._seed("selected", "needleold Straße λ")
            previous = self._check_cut(store, None, serving=native.PREDECESSOR_FORMAT_ID)

        with self._release(Path(os.environ[_ADOPTER])) as adopter:
            self.assertIs(type(adopter), native.InstalledPostingSegmentUpgrade)
            self.assertEqual(adopter.producer_native_sha256, self.producer)
            self.assertEqual(adopter.predecessor_native_sha256, self.predecessor)
            self.assertFalse(adopter.v4_genesis_producer_sha256s)
            store = self._reopen()
            with self.assertRaisesRegex(ValueError, "requires explicit adoption before writes"):
                read_native_index_readiness(store)
            principal = attest_current_principal()
            adopted = store.adopt_native_storage_profile(
                operation=profile.POSTING_ADOPTION_COMMAND, command_id="test.v4-adoption",
                expected_project_commit=previous["current_project_commit"],
                expected_root_digest=previous["current_root_digest"],
                expected_canonical_authority_digest=store.read_metadata()["canonical_authority_digest"],
                actor=stable_principal_owner_binding(principal), created_at=store._clock(),
                retained_writer_lease=store.reissue_writer_lease(principal))
            self.adoption = adopted["adoption"]
            self.assertEqual(self.adoption["qualification_sha256"], adopter.qualification_sha256)
            self.assertEqual(self.adoption["previous_index_descriptor"], previous["descriptor"])
            after = self._check_cut(self._reopen(), None)
            self.assertEqual(after["current_project_commit"], previous["current_project_commit"] + 1)
            self.assertEqual(after["descriptor"], adopted["descriptor"])

        # A real v4 filing under the incumbent precedes the comparison. The
        # selected owner is deliberately still in the original frozen v3 base.
        with self._installed(_OLD):
            self._check_cut(self._reopen(), after)
            self.assertEqual(self.mission.admit_participant_runtime()["runtime_kind"], "research")
            self._seed("incumbent", "A committed v4 posting before the candidate.")
        self._compare_writers(prior, historical_cut=previous["current_project_commit"])

    def _compare_writers(self, prior, *, historical_cut=None):
        self.assertNotEqual(os.environ[_OLD[1]], os.environ[_NEW[1]])
        with self._installed(_OLD):
            store = self._reopen()
            initial = self._check_cut(store, None)
            with store.snapshot_connection() as connection:
                before = _image(connection)

        # Enough folded characters to span preparation chunks, SQL spill and
        # multiple immutable gram leaves. Smaller fields take the resident path.
        update = replay._replace(prior, input=replay._treatment("needlenew " + "Straße Ω 🦀 " * 12_000))
        for keys in (_OLD, _NEW):
            with self._installed(keys):
                self._check_cut(self._reopen(), initial)
                descriptor, image = self._refuse_commit(update)
                store = self._reopen()
                self._check_cut(store, initial)
                with store.snapshot_connection() as connection:
                    self._check_image(before, _image(connection))
                if keys == _OLD:
                    control, expected = descriptor, image
                    self.assertEqual(expected["rhx_store_profile"], before["rhx_store_profile"])
                else:
                    self.assertEqual(descriptor, control)
                    self._check_image(expected, image)

        with self._installed(_NEW):
            self._reopen()
            with native.capture_native_work() as work:
                result = self._publish("same-revision", update)
            counters = work.snapshot()["counters"]
            for key in ("save_gram_resident_rows", "save_gram_spill_rows", "save_fact_gram_leaves"):
                self.assertGreater(counters[key], 0)
            self.assertEqual(result["project_commit"], initial["current_project_commit"] + 1)
            self.assertFalse(result["replayed"])
            final = self._check_cut(self._reopen(), None)
            self.assertEqual(final["descriptor"], control)

        for keys in (_NEW, _OLD):
            with self._installed(keys):
                store = self._reopen()
                self._check_cut(store, final)
                with store.snapshot_connection() as connection:
                    self._check_image(expected, _image(connection))
                self._check_history(store, initial["current_project_commit"], result["project_commit"])
                if historical_cut is not None:
                    self._check_history(store, historical_cut, result["project_commit"])
