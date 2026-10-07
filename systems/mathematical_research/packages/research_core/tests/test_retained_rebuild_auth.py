"""Source-authentication fixtures; execution belongs to RH staging.

The hash callback below is a deliberately small-fixture hashlib oracle, not the
portable native codec and not production resumability qualification. It checks
that interrupted canonical framing emits exactly the original commitment bytes.
Native state codec vectors and practical unit latency have their own owner.
"""
from __future__ import annotations

from contextlib import ExitStack, closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for path in (PACKAGE_ROOT, TEST_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from research_core import workspace_store as store
from research_core.json_support import canonical_json_bytes
from research_core.retained_rebuild_auth import RetainedSourceAuthentication
from research_core.retained_rebuild_source import SourceExtractor
from research_core.workspace_schema import _connect_workspace
import test_workspace_store_retained_head_binding as retained_fixture


def _oracle_hash_step(state, chunk, final):
    raw = (b"" if state is None else bytes(state)) + chunk
    return raw, hashlib.sha256(raw).digest() if final else None


class RetainedRebuildAuthenticationTests(unittest.TestCase):
    def _fixture(self):
        # This real fixture owns root4 genesis, the populated root5 cutover,
        # retired/headless Strategies, inherited commit-zero Branches, and the
        # registered 9->10 migration. No modern row is relabelled as inherited.
        legacy_type = retained_fixture.legacy_fixture.Dot6SuccessorUpgradeTests
        create_source = legacy_type._create_schema8_source

        def source_with_headless(owner, **kwargs):
            create_source(owner, **kwargs)
            if kwargs.get("direct"):
                owner._append_schema8_headless_strategy_revision()

        with patch.object(legacy_type, "_create_schema8_source", source_with_headless):
            fixture = retained_fixture._RetainedFixture(self, member_count=3,
                source_label="quoted \"Unicode λ∑\"", migrate=False)
        fixture.migrate()
        source = _connect_workspace(fixture.paths.database)
        source.row_factory = sqlite3.Row
        self.addCleanup(source.close)
        source.execute("BEGIN")
        metadata = source.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone()
        binding = {"request_sha256": "a" * 64, "source": {
            "backup_root": str(fixture.paths.root), "manifest_sha256": "b" * 64,
            "database_sha256": hashlib.sha256(fixture.paths.database.read_bytes()).hexdigest(),
            "project_id": metadata["project_id"], "project_commit": metadata["current_project_commit"],
            "root_digest": metadata["current_root_digest"], "transition_head_digest": metadata["transition_head_digest"],
            "canonical_authority_digest": metadata["canonical_authority_digest"],
            "captured_at": "2026-10-07T00:00:00Z",
        }}
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        target_path = Path(directory.name) / "retained-auth.sqlite3"
        target = self._open_target(target_path)
        extractor = SourceExtractor(source, target, binding, hash_step=_oracle_hash_step)
        # Stop at the actual source journal owner's completed boundary. The
        # fixture does not issue a fabricated authenticated-prefix boolean.
        for _ in range(10000):
            result = extractor.step({"max_units": 1, "max_bytes": 16 << 20})
            if result["journal_prefix_complete"]:
                break
        else:
            self.fail("fixture journal prefix did not finish")
        return fixture, source, target, target_path, binding

    def _open_target(self, path):
        target = sqlite3.connect(path)
        target.row_factory = sqlite3.Row
        target.execute("BEGIN")
        self.addCleanup(target.close)
        return target

    def _finish(self, source, target, binding, *, target_path=None):
        phases = set()
        for number in range(100000):
            authentication = RetainedSourceAuthentication(source, target, binding, hash_step=_oracle_hash_step)
            state = json.loads(target.execute("SELECT state_json FROM rebuild_auth_state").fetchone()[0])
            # Tiny hash chunks force interruption inside canonical UTF-8 rows;
            # ordinary canonical row validation remains an admitted whole unit.
            size = 31 if state.get("hash_name") else 16 << 20
            result = authentication.step({"max_units": 1, "max_bytes": size})
            phases.add(result["phase"])
            self.assertNotIn("required_bytes", result, result)
            self.assertLessEqual(result["units"], 1)
            self.assertLessEqual(result["bytes"], size)
            if result["complete"]:
                return authentication, target, phases
            if target_path is not None and number % 11 == 0:
                target.commit()
                target.close()
                target = self._open_target(target_path)
        self.fail("bounded retained authentication did not terminate")

    def test_real_migrated_history_resumes_and_preserves_genesis_retirement(self):
        fixture, source, target, target_path, binding = self._fixture()
        # These full-history helpers must never become an implicit fallback.
        with ExitStack() as stack:
            for name in ("_validated_journal_index", "_direct_recovery_facts_from_connection",
                         "_validate_root6_retained_auxiliary_rows", "_validate_root5_cutover_source_binding",
                         "_retained_head_set", "_require_historical_typed_revision_origin"):
                stack.enter_context(patch.object(store, name, side_effect=AssertionError(name)))
            authentication, target, phases = self._finish(source, target, binding, target_path=target_path)
            self.assertTrue({"hash_cutover", "hash_root5", "frontier", "complete"} <= phases)
            for identity in fixture.retained_ids:
                proof = target.execute("SELECT project_commit FROM rebuild_auth_revision WHERE kind='branch' AND identity=? AND revision=1", (identity,)).fetchone()
                self.assertEqual(proof[0], 0)
                row = source.execute("SELECT * FROM branch_revision WHERE object_id=? AND revision=1", (identity,)).fetchone()
                projected = authentication.authenticate_source("branch", row)
                self.assertEqual(projected.origin_commit, 0)
                self.assertEqual(projected.mission_id, retained_fixture._MISSION)
                self.assertGreaterEqual(authentication.source_unit_bytes("branch", identity, 1), len(row["payload_json"].encode("utf-8")))
            retired = list(target.execute("SELECT kind,identity,revision,project_commit FROM rebuild_source_retirement"))
            self.assertTrue(retired, "real fixture must exercise owner retirement, not lexical withdrawal")
            for row in retired:
                self.assertIsNone(target.execute("SELECT 1 FROM rebuild_auth_value WHERE section='root5_heads' AND identity=?", (row["kind"] + ":" + row["identity"],)).fetchone())
            self.assertTrue(target.execute("SELECT 1 FROM rebuild_auth_lineage WHERE headless=1").fetchone())
            self.assertTrue(target.in_transaction, "authentication never commits its caller")

    def test_undersized_unit_and_caller_rollback_preserve_exact_cursor(self):
        _, source, target, _, binding = self._fixture()
        authentication = RetainedSourceAuthentication(source, target, binding, hash_step=_oracle_hash_step)
        before = tuple(target.execute("SELECT state_json,hash_state FROM rebuild_auth_state").fetchone())
        result = authentication.step({"max_units": 1, "max_bytes": 1})
        self.assertFalse(result["complete"])
        self.assertEqual(result["units"], 0)
        self.assertGreater(result["required_bytes"], 1)
        self.assertFalse(result["workload_qualified"])
        self.assertEqual(tuple(target.execute("SELECT state_json,hash_state FROM rebuild_auth_state").fetchone()), before)
        target.execute("SAVEPOINT caller_unit")
        authentication.step({"max_units": 4, "max_bytes": 16 << 20})
        target.execute("ROLLBACK TO caller_unit")
        target.execute("RELEASE caller_unit")
        self.assertEqual(tuple(target.execute("SELECT state_json,hash_state FROM rebuild_auth_state").fetchone()), before)

    def test_binding_and_incomplete_proof_cannot_project(self):
        fixture, source, target, _, binding = self._fixture()
        authentication = RetainedSourceAuthentication(source, target, binding, hash_step=_oracle_hash_step)
        row = source.execute("SELECT * FROM branch_revision WHERE object_id=? AND revision=1", (fixture.retained_ids[0],)).fetchone()
        with self.assertRaisesRegex(store.WorkspaceIntegrityError, "not complete"):
            authentication.authenticate_source("branch", row)
        changed = {**binding, "request_sha256": "c" * 64}
        with self.assertRaisesRegex(store.WorkspaceIntegrityError, "another pinned"):
            RetainedSourceAuthentication(source, target, changed, hash_step=_oracle_hash_step)

    def test_missing_origin_or_revision_fails_without_candidate_index(self):
        _, source, target, _, binding = self._fixture()
        row = target.execute("SELECT kind,identity,revision FROM rebuild_source_origin WHERE revision>1 ORDER BY kind,identity,revision LIMIT 1").fetchone()
        self.assertIsNotNone(row, "real cutover must supply a journal-authored successor")
        target.execute("DELETE FROM rebuild_source_origin WHERE kind=? AND identity=? AND revision=?", tuple(row))
        with self.assertRaises(store.WorkspaceIntegrityError):
            self._finish(source, target, binding)

    def test_altered_root5_inventory_and_frontier_rank_are_rejected(self):
        for fault in ("inventory", "ordinal"):
            with self.subTest(fault=fault):
                _, source, target, _, binding = self._fixture()
                authentication = RetainedSourceAuthentication(source, target, binding, hash_step=_oracle_hash_step)
                boundary = "hash_root5" if fault == "inventory" else "frontier"
                for _ in range(100000):
                    state = json.loads(target.execute("SELECT state_json FROM rebuild_auth_state").fetchone()[0])
                    if state["phase"] == boundary:
                        break
                    result = authentication.step({"max_units": 1, "max_bytes": 16 << 20})
                    self.assertFalse(result["complete"])
                else:
                    self.fail("fault boundary not reached")
                if fault == "inventory":
                    row = target.execute("SELECT ordinal,value_json FROM rebuild_auth_value WHERE section='root5_heads' ORDER BY ordinal LIMIT 1").fetchone()
                    value = json.loads(row[1])
                    value["payload_digest"] = "f" * 64
                    target.execute("UPDATE rebuild_auth_value SET value_json=? WHERE section='root5_heads' AND ordinal=?", (canonical_json_bytes(value).decode(), row[0]))
                else:
                    # Corrupt the disposable source fixture, never manufacture
                    # an alternative valid migration frontier.
                    source.execute("UPDATE workspace_root_transition_retained_head SET ordinal=ordinal+100")
                with self.assertRaises(store.WorkspaceIntegrityError):
                    self._finish(source, target, binding)

    def test_canonical_stream_hash_matches_whole_body_across_many_reopens(self):
        _, source, target, target_path, binding = self._fixture()
        _, target, _ = self._finish(source, target, binding, target_path=target_path)
        for name in ("cutover", "root5"):
            raw = bytearray()
            for part in target.execute("SELECT section,raw FROM rebuild_auth_hash_part WHERE hash_name=? ORDER BY ordinal", (name,)):
                if part[0] is None:
                    raw.extend(part[1])
                else:
                    raw.extend(b",".join(row[0].encode("utf-8") for row in target.execute("SELECT value_json FROM rebuild_auth_value WHERE section=? ORDER BY ordinal", (part[0],))))
            decoded = json.loads(raw)
            self.assertEqual(bytes(raw), canonical_json_bytes(decoded))
            expected = (json.loads(source.execute("SELECT authorization_json FROM transition_journal WHERE command_kind=?", (store._ROOT5_AUXILIARY_CUTOVER_COMMAND_KIND,)).fetchone()[0])["source_digest"]
                if name == "cutover" else source.execute("SELECT source_root_digest FROM workspace_root_contract_transition WHERE target_schema_version=10").fetchone()[0])
            self.assertEqual(hashlib.sha256(raw).hexdigest(), expected)


if __name__ == "__main__":
    unittest.main()
