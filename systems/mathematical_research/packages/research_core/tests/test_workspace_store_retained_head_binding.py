from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import sys
import tempfile
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for candidate in (PACKAGE_ROOT, TEST_ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from research_core import workspace_store as store_module  # noqa: E402
from research_core.canonical_snapshot import load_canonical_snapshot  # noqa: E402
from research_core.candidate_revision import candidate_a1_requirement  # noqa: E402
from research_core.evidence_store import EvidenceCAS  # noqa: E402
from research_core.migration_executor import execute_offline_migration  # noqa: E402
from research_core.mission_executive import (  # noqa: E402
    OwnerRevisionRef,
    prepare_direct_executive_epoch_authorized_event,
    prepare_direct_executive_epoch_bound_event,
    reissue_direct_executive_epoch_authority,
)
from research_core.workspace_paths import (  # noqa: E402
    attest_current_principal,
    stable_principal_owner_binding,
)
from research_core.workspace_schema import (  # noqa: E402
    IdentityKind,
    TypedWorkspaceId,
    _connect_workspace,
    canonical_payload,
)
from research_core.workspace_recovery import (  # noqa: E402
    RecoveryLifecycle,
    _remove_tree,
    create_bound_backup,
    prepare_offline_migration,
    rebackup_verified_offline_migration,
    verify_portable_backup_set,
)
from research_core.workspace_store import (  # noqa: E402
    StaleCommandError,
    WorkspaceIntegrityError,
    WorkspaceStore,
)
import test_dot6_successor_upgrade as legacy_fixture  # noqa: E402
import test_candidate_a1_triage_store as candidate_fixture  # noqa: E402
import test_workspace_store_root6_asymptotics as asymptotic_fixture  # noqa: E402
from research_core_test_support import resolve_verified_test_source_commit  # noqa: E402


_TABLE = "workspace_root_transition_retained_head"
_PROJECT = legacy_fixture.DOT6_PROJECT_ID
_MISSION = legacy_fixture.DOT6_MISSION_ID
_FORBIDDEN_ROUTINE_HELPERS = (
    "_validated_transition_journal_chain",
    "_validated_journal_index",
    "_direct_recovery_facts_from_connection",
    "_validate_root5_cutover_source_binding",
    "_retained_head_set",
)


class _RetainedFixture:
    """Real root4 genesis -> legacy cutover -> registered 9->10 migration.

    Only the predecessor BackupSet envelope uses the existing legacy fixture's
    fake verification boundary. The source root, cutover, revisions, migration,
    and later Store commands are real. Portable-backup qualification remains in
    test_workspace_schema10_migration.py.
    """

    def __init__(self, case, *, member_count=4, source_label="source", migrate=True, target_release=None):
        self.legacy = legacy_fixture.Dot6SuccessorUpgradeTests(methodName="runTest")
        case.addCleanup(self.legacy.doCleanups)
        self.retained_ids = tuple(f"branch.retained.{index:05d}" for index in range(member_count))
        self.payloads = {
            identity: {
                "branch_id": identity,
                "mission_id": _MISSION,
                "meaning": f"Synthetic retained Branch ({source_label}); no mathematical claim.",
            }
            for identity in self.retained_ids
        }
        self.digests = {
            identity: canonical_payload(payload).sha256
            for identity, payload in self.payloads.items()
        }
        insert = self.legacy._insert_owner_revision
        create_source = self.legacy._create_schema8_source

        def insert_with_retained(connection, *, kind, object_id, payload):
            insert(connection, kind=kind, object_id=object_id, payload=payload)
            if object_id == legacy_fixture.DOT6_OBSOLETE_STRATEGY_ID:
                # Insert before the source helper computes the root4 root and
                # commit 0. Never relabel native journaled rows as inherited.
                for identity, document in self.payloads.items():
                    insert(connection, kind="branch", object_id=identity, payload=document)

        with (
            patch.object(self.legacy, "_insert_owner_revision", side_effect=insert_with_retained),
            patch.object(self.legacy, "_create_schema8_source", side_effect=lambda: create_source(direct=True)),
        ):
            self.legacy.setUp()
        self.legacy._upgrade(target_release=target_release or legacy_fixture.TARGET_RELEASE)
        self.paths = self.legacy.paths
        self.store = WorkspaceStore.open(self.paths, clock=asymptotic_fixture._CLOCK)
        case.assertEqual(
            (self.store.read_metadata()["schema_version"], self.store.read_metadata()["root_digest_version"]),
            (9, 5),
        )
        with closing(sqlite3.connect(self.paths.database)) as connection:
            source_heads = tuple(connection.execute(
                "SELECT object_id, revision, payload_digest, project_commit_no "
                "FROM branch_head ORDER BY object_id"
            ))
        case.assertEqual(
            source_heads,
            tuple((identity, 1, self.digests[identity], 0) for identity in self.retained_ids),
        )
        self.principal = attest_current_principal()
        self.lease = None
        self.epoch_id = "epoch.retained.fixture"
        if migrate:
            self.migrate()
            self.start_writer()

    def migrate(self):
        with closing(_connect_workspace(self.paths.database)) as connection:
            self.legacy._migrate_one(connection, source=9, target=10)
        self.store = WorkspaceStore.open(self.paths, clock=asymptotic_fixture._CLOCK)

    def start_writer(self):
        metadata = self.store.read_metadata()
        self.authority_digest = str(metadata["canonical_authority_digest"])
        self.lease = self.store.claim_writer(
            owner=stable_principal_owner_binding(self.principal),
            creation_basis="retained-head-focused-fixture",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=self.authority_digest,
        )
        mission = self.store.get_head(TypedWorkspaceId(IdentityKind.MISSION, _MISSION))
        assert mission is not None
        authorized = prepare_direct_executive_epoch_authorized_event(
            executive_epoch_id=self.epoch_id,
            mission_root=OwnerRevisionRef(
                "mission", _MISSION, mission.reference.revision, mission.payload_digest
            ),
            predecessor_checkpoint=None,
        )
        authorization_metadata = self.store.read_metadata()
        self.store.authorize_executive_epoch(
            mission_id=_MISSION,
            executive_epoch_id=self.epoch_id,
            event=authorized,
            lease=self.lease,
            command_id="retained.epoch.authorize",
            actor="retained-fixture",
            expected_canonical_authority_digest=self.authority_digest,
            expected_mission_host_store_cut={
                "project_commit": int(
                    authorization_metadata["current_project_commit"]
                ),
                "current_root_digest": str(
                    authorization_metadata["current_root_digest"]
                ),
                "transition_head_digest": authorization_metadata[
                    "transition_head_digest"
                ],
                "canonical_authority_digest": str(
                    authorization_metadata["canonical_authority_digest"]
                ),
            },
        )
        self.store.bind_executive_epoch(
            mission_id=_MISSION,
            executive_epoch_id=self.epoch_id,
            event=prepare_direct_executive_epoch_bound_event(
                executive_epoch_id=self.epoch_id,
                mission_id=_MISSION,
                goal_thread_id="goal-thread:retained-fixture",
                workspace_root=str(self.paths.root.resolve()),
            ),
            expected_event_ordinal=1,
            expected_event_digest=authorized.digest_sha256,
            lease=self.lease,
            command_id="retained.epoch.bind",
            actor="retained-fixture",
            expected_canonical_authority_digest=self.authority_digest,
        )
        self.commit = int(self.store.read_metadata()["current_project_commit"])

    def write_branch(self, *, identity=None, expected=None, dependencies=None):
        identity = identity or f"branch.native.{self.commit + 1:06d}"
        result = self.store.commit_branch_revision(
            executive_epoch_id=self.epoch_id,
            mission_id=_MISSION,
            branch_id=identity,
            payload={
                "branch_id": identity,
                "mission_id": _MISSION,
                "meaning": "Equal ordinary Branch delta; no mathematical claim.",
            },
            expected_head_revision=None if expected is None else expected[0],
            expected_head_payload_digest=None if expected is None else expected[1],
            dependency_heads=dependencies,
            lease=self.lease,
            command_id=f"retained.branch.{self.commit + 1:06d}",
            actor="retained-fixture",
            expected_canonical_authority_digest=self.authority_digest,
        )
        self.commit = result.project_commit
        return result

    def grow_to(self, commits):
        while self.commit < commits:
            self.write_branch()

    def head(self, index=0):
        return self.store.get_head(TypedWorkspaceId(IdentityKind.BRANCH, self.retained_ids[index]))

    def binding(self, index=0):
        with closing(sqlite3.connect(self.paths.database)) as connection:
            connection.row_factory = sqlite3.Row
            return dict(connection.execute(
                f"SELECT * FROM {_TABLE} WHERE kind = 'branch' AND object_id = ?",
                (self.retained_ids[index],),
            ).fetchone())

    def commitment(self):
        with closing(sqlite3.connect(self.paths.database)) as connection:
            raw = connection.execute(
                "SELECT authorization_json FROM transition_journal WHERE command_id = "
                "(SELECT command_id FROM workspace_root_contract_transition WHERE target_schema_version = 10)"
            ).fetchone()[0]
        authorization = json.loads(raw)
        return authorization["retained_head_root"], authorization["retained_head_count"]

    def tamper(self, sql, parameters=()):
        with closing(sqlite3.connect(self.paths.database)) as connection:
            # Corruption tests deliberately bypass CHECK/FK prevention so they
            # exercise the reader/auditor rather than merely SQLite's writer.
            connection.execute("PRAGMA ignore_check_constraints = ON")
            connection.execute(sql, parameters)
            connection.commit()


def _measure_retained(operation):
    with ExitStack() as stack:
        for helper in _FORBIDDEN_ROUTINE_HELPERS:
            stack.enter_context(patch.object(
                store_module, helper,
                side_effect=AssertionError(f"ordinary retained access called {helper}"),
            ))
        proof = stack.enter_context(patch.object(
            store_module, "_validate_retained_head_proof",
            wraps=store_module._validate_retained_head_proof,
        ))
        result, work = asymptotic_fixture._measure(operation, routine=True)
    return result, work, proof.call_count


class RetainedHeadBindingTests(unittest.TestCase):
    def _assert_indexed(self, fixture, work, *, selected=False):
        asymptotic_fixture.Root6AsymptoticTests._assert_routine_plans(self, fixture, work)
        bindings = [
            sql for sql in work.statements
            if sql.lstrip().upper().startswith("SELECT")
            and re.search(rf"\b{_TABLE}\b", sql, re.I)
        ]
        if selected:
            self.assertTrue(bindings, work.statements)
        with closing(sqlite3.connect(fixture.paths.database)) as connection:
            for sql in bindings:
                self.assertRegex(sql, r"(?i)WHERE\s+transition_id\s*=")
                self.assertRegex(sql, r"(?i)\bkind\s*=")
                self.assertRegex(sql, r"(?i)\bobject_id\s*=")
                plans = [str(row[3]) for row in connection.execute("EXPLAIN QUERY PLAN " + sql)]
                self.assertTrue(any("SEARCH " in plan and "INDEX" in plan for plan in plans), plans)
                self.assertFalse(any("SCAN " in plan for plan in plans), plans)
        return bindings

    def test_migrated_target_dependency_open_and_reissue_at_three_history_sizes(self):
        fixture = _RetainedFixture(self)
        observations = []
        for index, size in enumerate((16, 128, 1000)):
            fixture.grow_to(size)
            target = fixture.retained_ids[index]
            dependency = fixture.retained_ids[-1]
            with closing(sqlite3.connect(fixture.paths.database)) as connection:
                self.assertEqual(connection.execute(
                    "SELECT project_commit_no FROM branch_head WHERE object_id = ?", (target,)
                ).fetchone()[0], 0)
                self.assertEqual(connection.execute(
                    "SELECT project_commit_no FROM branch_head WHERE object_id = ?", (dependency,)
                ).fetchone()[0], 0)
            _, opened, _ = _measure_retained(lambda: WorkspaceStore.open(fixture.paths))
            _, reissued, _ = _measure_retained(
                lambda: fixture.store.reissue_writer_lease(fixture.principal)
            )
            target_result, target_work, target_proofs = _measure_retained(
                lambda: fixture.write_branch(identity=target, expected=(1, fixture.digests[target]))
            )
            dependency_result, dependency_work, dependency_proofs = _measure_retained(
                lambda: fixture.write_branch(dependencies={f"branch:{dependency}": (1, fixture.digests[dependency])})
            )
            self.assertEqual(len(target_result.changed_heads), 1)
            self.assertEqual(len(dependency_result.changed_heads), 1)
            self.assertGreater(target_proofs, 0)
            self.assertGreater(dependency_proofs, 0)
            for work in (opened, reissued):
                self._assert_indexed(fixture, work)
            for work in (target_work, dependency_work):
                self._assert_indexed(fixture, work, selected=True)
            with patch.object(
                store_module, "_validated_transition_journal_chain",
                wraps=store_module._validated_transition_journal_chain,
            ) as chain:
                report, audit = asymptotic_fixture._measure(fixture.store.verify_integrity, routine=False)
            self.assertEqual(report.current_project_commit, size + 2)
            self.assertEqual(chain.call_count, 1)
            observations.append({
                "retained_commits_before_write": size,
                "binding_count": len(fixture.retained_ids),
                "open": opened.summary(),
                "reissue": reissued.summary(),
                "target_write": target_work.summary(),
                "dependency_write": dependency_work.summary(),
                "target_proofs": target_proofs,
                "dependency_proofs": dependency_proofs,
                "audit": audit.summary(),
            })
        print("RETAINED_HEAD_HISTORY_EVIDENCE=" + json.dumps(observations, sort_keys=True))
        for operation in ("open", "reissue", "target_write", "dependency_write"):
            statements = [item[operation]["statements"] for item in observations]
            steps = [item[operation]["vm_steps_100_quantum"] for item in observations]
            if operation == "target_write":
                # Each iteration removes one authenticated current marker from
                # the fixed migration set, so bounded AVL rebalancing may vary
                # by a few statements; retained-history size is irrelevant.
                self.assertLessEqual(
                    max(statements) - min(statements),
                    8,
                    (operation, observations),
                )
            else:
                self.assertEqual(min(statements), max(statements), (operation, observations))
            self.assertLessEqual(max(steps), min(steps) * 1.15 + 1000, (operation, observations))
        for proof_key in ("target_proofs", "dependency_proofs"):
            self.assertEqual(len({item[proof_key] for item in observations}), 1, observations)
        for metric in ("statements", "vm_steps_100_quantum"):
            first, middle, last = (item["audit"][metric] for item in observations)
            early_slope = (middle - first) / (128 - 16)
            late_slope = (last - middle) / (1000 - 128)
            if early_slope == 0:
                self.assertEqual(metric, "statements", observations)
                self.assertEqual((first, middle, last), (first, first, first), observations)
                continue
            self.assertGreater(early_slope, 0, (metric, observations))
            self.assertLessEqual(late_slope, early_slope * 1.75, (metric, observations))

    def test_selected_membership_uses_one_indexed_proof_at_varying_set_sizes(self):
        observations = []
        for count in (1, 8, 65):
            fixture = _RetainedFixture(self, member_count=count)
            fixture.grow_to(16)
            selected, work, proofs = _measure_retained(lambda: fixture.head(count - 1))
            self.assertEqual(selected.reference.revision, 1)
            self.assertEqual(proofs, 1)
            binding_queries = self._assert_indexed(fixture, work, selected=True)
            self.assertEqual(len(binding_queries), 1)
            binding = fixture.binding(count - 1)
            self.assertEqual(binding["ordinal"], count - 1)
            self.assertNotIn("member_count", binding)
            _root, total_count = fixture.commitment()
            self.assertGreaterEqual(total_count, count)
            self.assertEqual(
                len(json.loads(binding["proof_json"])["siblings"]),
                (total_count - 1).bit_length(),
            )
            with closing(sqlite3.connect(fixture.paths.database)) as connection:
                plan = [str(row[3]) for row in connection.execute(
                    f"EXPLAIN QUERY PLAN SELECT * FROM {_TABLE} "
                    "WHERE transition_id = ? AND kind = ? AND object_id = ?",
                    (binding["transition_id"], binding["kind"], binding["object_id"]),
                )]
            observations.append({"binding_count": count, "proof_count": proofs, "work": work.summary(), "plan": plan})
        print("RETAINED_HEAD_SET_EVIDENCE=" + json.dumps(observations, sort_keys=True))
        statement_counts = [item["work"]["statements"] for item in observations]
        self.assertLessEqual(
            max(statement_counts) - min(statement_counts),
            2 * max(item["binding_count"].bit_length() for item in observations),
            observations,
        )
        steps = [item["work"]["vm_steps_100_quantum"] for item in observations]
        self.assertLessEqual(max(steps), min(steps) * 1.15 + 1000, observations)

    def test_advanced_frontier_historical_reads_use_exact_indexed_proof(self):
        fixture = _RetainedFixture(self, member_count=3)
        identity = fixture.retained_ids[0]
        original = fixture.head()
        fixture.write_branch(identity=identity, expected=(1, fixture.digests[identity]))

        historical, work, proofs = _measure_retained(
            lambda: fixture.store.read_branch_revision(
                mission_id=_MISSION, branch_id=identity, revision=1,
            )
        )
        self.assertEqual(historical["revision"], 1)
        self.assertEqual(historical["payload"], original.payload)
        self.assertEqual(historical["payload_digest"], original.payload_digest)
        self.assertEqual(proofs, 1)
        self._assert_indexed(fixture, work, selected=True)

        def read_current_bound():
            with fixture.store.direct_recovery_read_scope():
                return fixture.store._read_current_bound_owner_revision(
                    kind="branch", identity=identity, revision=1,
                    payload_sha256=fixture.digests[identity],
                )

        selected, work, proofs = _measure_retained(read_current_bound)
        self.assertEqual(selected["selected_revision_state"], "historical_revision")
        self.assertEqual(selected["current_reference"]["revision"], 2)
        self.assertEqual(selected["reference"]["revision"], 1)
        self.assertEqual(selected["document"], original.payload)
        self.assertEqual(proofs, 1)
        self._assert_indexed(fixture, work, selected=True)

    def test_advanced_frontier_rejects_changed_proof_or_full_row_provenance(self):
        for change in ("proof", "provenance"):
            with self.subTest(change=change):
                fixture = _RetainedFixture(self, member_count=3)
                identity = fixture.retained_ids[0]
                fixture.write_branch(identity=identity, expected=(1, fixture.digests[identity]))
                if change == "proof":
                    fixture.tamper(
                        f"UPDATE {_TABLE} SET proof_json = ? WHERE object_id = ?",
                        (fixture.binding(1)["proof_json"], identity),
                    )
                else:
                    with closing(sqlite3.connect(fixture.paths.database)) as connection:
                        connection.row_factory = sqlite3.Row
                        row = connection.execute(
                            "SELECT * FROM branch_revision WHERE object_id = ? AND revision = 1",
                            (identity,),
                        ).fetchone()
                        values = {
                            column: row[column]
                            for column in store_module._REVISION_DIGEST_COLUMNS
                        }
                        values["created_actor"] = "forged historical provenance"
                        connection.execute(
                            "UPDATE branch_revision SET created_actor = ?, row_digest = ? "
                            "WHERE object_id = ? AND revision = 1",
                            (values["created_actor"], store_module._row_digest("branch_revision", values), identity),
                        )
                        connection.commit()
                with self.assertRaises(WorkspaceIntegrityError):
                    _measure_retained(lambda: fixture.store.read_branch_revision(
                        mission_id=_MISSION, branch_id=identity, revision=1,
                    ))
                with self.assertRaises(WorkspaceIntegrityError):
                    fixture.store.verify_integrity()

    def test_stale_target_and_dependency_expectations_fail_without_history(self):
        fixture = _RetainedFixture(self, member_count=2)
        for label, operation in (
            ("target_revision", lambda: fixture.write_branch(identity=fixture.retained_ids[0], expected=(2, fixture.digests[fixture.retained_ids[0]]))),
            ("target_digest", lambda: fixture.write_branch(identity=fixture.retained_ids[0], expected=(1, "0" * 64))),
            ("dependency_revision", lambda: fixture.write_branch(dependencies={f"branch:{fixture.retained_ids[1]}": (2, fixture.digests[fixture.retained_ids[1]])})),
            ("dependency_digest", lambda: fixture.write_branch(dependencies={f"branch:{fixture.retained_ids[1]}": (1, "0" * 64)})),
        ):
            with self.subTest(case=label):
                before = dict(fixture.store.read_metadata())
                with self.assertRaises(StaleCommandError):
                    _measure_retained(operation)
                self.assertEqual(dict(fixture.store.read_metadata()), before)
        self.assertEqual(fixture.store.verify_integrity().current_project_commit, fixture.commit)

    def test_selected_and_audit_reject_changed_binding_fields_and_proof(self):
        mutations = {
            "transition_id": ("transition_id", "workspace-root-contract.other"),
            "kind": ("kind", "context"),
            "object_id": ("object_id", "branch.retained.foreign"),
            "revision": ("revision", 2),
            "source_commit": ("source_project_commit", 1),
            "payload_digest": ("payload_digest", "0" * 64),
            "revision_row_digest": ("revision_row_digest", "0" * 64),
            "ordinal": ("ordinal", -1),
            "noncanonical_json": ("proof_json", lambda proof: json.dumps(proof, indent=2)),
            "duplicate_json_key": ("proof_json", '{"siblings":[],"siblings":[]}'),
            "short_proof": ("proof_json", lambda proof: canonical_payload({"siblings": proof["siblings"][:-1]}).text),
            "long_proof": ("proof_json", lambda proof: canonical_payload({"siblings": proof["siblings"] + [proof["siblings"][0]]}).text),
            "sibling_hash": ("proof_json", lambda proof: canonical_payload({"siblings": ["0" * 64, *proof["siblings"][1:]]}).text),
            "structured_sibling": ("proof_json", lambda proof: canonical_payload({"siblings": [{"sha256": proof["siblings"][0]}, *proof["siblings"][1:]]}).text),
        }
        for label, (column, change) in mutations.items():
            with self.subTest(case=label):
                fixture = _RetainedFixture(self, member_count=3)
                binding = fixture.binding()
                value = change(json.loads(binding["proof_json"])) if callable(change) else change
                fixture.tamper(
                    f"UPDATE {_TABLE} SET {column} = ? WHERE object_id = ?",
                    (value, fixture.retained_ids[0]),
                )
                with self.assertRaises(WorkspaceIntegrityError):
                    _measure_retained(fixture.head)
                with self.assertRaises(WorkspaceIntegrityError):
                    fixture.store.verify_integrity()

    def test_missing_binding_rejects_selected_target_and_dependency(self):
        fixture = _RetainedFixture(self, member_count=2)
        identity = fixture.retained_ids[0]
        fixture.tamper(f"DELETE FROM {_TABLE} WHERE object_id = ?", (identity,))
        for operation in (
            fixture.head,
            lambda: fixture.write_branch(identity=identity, expected=(1, fixture.digests[identity])),
            lambda: fixture.write_branch(dependencies={f"branch:{identity}": (1, fixture.digests[identity])}),
        ):
            with self.assertRaises(WorkspaceIntegrityError):
                _measure_retained(operation)
        with self.assertRaises(WorkspaceIntegrityError):
            fixture.store.verify_integrity()

    def test_missing_inherited_head_rejects_instead_of_returning_false_absence(self):
        fixture = _RetainedFixture(self, member_count=2)
        identity = fixture.retained_ids[0]
        fixture.tamper(
            "DELETE FROM branch_head WHERE object_id = ?",
            (identity,),
        )
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "inherited current head is absent",
        ):
            _measure_retained(lambda: fixture.store.get_head(
                TypedWorkspaceId(IdentityKind.BRANCH, identity)
            ))
        with self.assertRaises(WorkspaceIntegrityError):
            fixture.store.verify_integrity()

    def test_noninteger_head_ownership_rejects_routine_and_full_audit(self):
        fixture = _RetainedFixture(self, member_count=2)
        identity = fixture.retained_ids[0]
        fixture.tamper(
            "UPDATE branch_head SET project_commit_no = 0.5 "
            "WHERE object_id = ?",
            (identity,),
        )
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "invalid typed ownership fields",
        ):
            _measure_retained(lambda: fixture.store.get_head(
                TypedWorkspaceId(IdentityKind.BRANCH, identity)
            ))
        with self.assertRaises(WorkspaceIntegrityError):
            fixture.store.verify_integrity()

    def test_binding_identity_and_ordinal_duplicates_are_rejected_by_schema(self):
        fixture = _RetainedFixture(self, member_count=2)
        row = fixture.binding()
        columns = tuple(row)
        sql = f"INSERT INTO {_TABLE} ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})"
        for label, changed in (("identity", row), ("ordinal", {**row, "object_id": "branch.duplicate.ordinal"})):
            with self.subTest(case=label), closing(sqlite3.connect(fixture.paths.database)) as connection:
                with self.assertRaises(sqlite3.IntegrityError):
                    connection.execute(sql, tuple(changed[column] for column in columns))
        self.assertEqual(fixture.store.verify_integrity().current_project_commit, fixture.commit)

    def test_full_audit_requires_original_exact_set_after_all_heads_advance(self):
        for label in ("missing", "extra", "changed_old_binding"):
            with self.subTest(case=label):
                fixture = _RetainedFixture(self, member_count=3)
                for identity in fixture.retained_ids:
                    fixture.write_branch(identity=identity, expected=(1, fixture.digests[identity]))
                binding = fixture.binding()
                if label == "missing":
                    fixture.tamper(f"DELETE FROM {_TABLE} WHERE object_id = ?", (fixture.retained_ids[0],))
                elif label == "changed_old_binding":
                    fixture.tamper(f"UPDATE {_TABLE} SET payload_digest = ? WHERE object_id = ?", ("0" * 64, fixture.retained_ids[0]))
                else:
                    _root, retained_count = fixture.commitment()
                    extra = {
                        **binding,
                        "object_id": "branch.unaccounted",
                        "ordinal": retained_count,
                    }
                    columns = tuple(extra)
                    fixture.tamper(
                        f"INSERT INTO {_TABLE} ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
                        tuple(extra[column] for column in columns),
                    )
                # No current head uses the retired source binding; a complete
                # audit must still reconstruct and compare the migration set.
                head, work, proofs = _measure_retained(fixture.head)
                self.assertEqual(head.reference.revision, 2)
                self.assertEqual(proofs, 0)
                self._assert_indexed(fixture, work)
                with self.assertRaises(WorkspaceIntegrityError):
                    fixture.store.verify_integrity()

    def test_foreign_head_source_project_transition_and_root_proofs_reject(self):
        fixture = _RetainedFixture(self, member_count=3)
        foreign_source = _RetainedFixture(self, member_count=3, source_label="another-source")
        binding = fixture.binding()
        root, count = fixture.commitment()
        for label, project, changed, expected_root in (
            ("other_head", _PROJECT, {**binding, "proof_json": fixture.binding(1)["proof_json"]}, root),
            ("other_source", _PROJECT, {**binding, "proof_json": foreign_source.binding()["proof_json"]}, root),
            ("other_project", "project.other", binding, root),
            ("other_transition", _PROJECT, {**binding, "transition_id": "workspace-root-contract.other"}, root),
            ("wrong_root", _PROJECT, binding, "0" * 64),
        ):
            with self.subTest(case=label), self.assertRaises(WorkspaceIntegrityError):
                store_module._validate_retained_head_proof(project, changed, root=expected_root, count=count)
        fixture.tamper(
            f"UPDATE {_TABLE} SET proof_json = ? WHERE object_id = ?",
            (foreign_source.binding()["proof_json"], fixture.retained_ids[0]),
        )
        with self.assertRaises(WorkspaceIntegrityError):
            _measure_retained(fixture.head)
        with self.assertRaises(WorkspaceIntegrityError):
            fixture.store.verify_integrity()

    def test_coordinated_row_head_and_binding_forgery_cannot_rewrite_source(self):
        fixture = _RetainedFixture(self, member_count=3)
        identity = fixture.retained_ids[0]
        with closing(sqlite3.connect(fixture.paths.database)) as connection:
            connection.row_factory = sqlite3.Row
            row = dict(connection.execute(
                "SELECT * FROM branch_revision WHERE object_id = ? AND revision = 1", (identity,)
            ).fetchone())
            document = json.loads(row["payload_json"])
            document["meaning"] = "Forged retained mathematical bytes."
            payload = canonical_payload(document)
            values = {column: row[column] for column in store_module._REVISION_DIGEST_COLUMNS}
            values.update(payload_json=payload.text, payload_digest=payload.sha256)
            row_digest = store_module._row_digest("branch_revision", values)
            connection.execute(
                "UPDATE branch_revision SET payload_json = ?, payload_digest = ?, row_digest = ? WHERE object_id = ?",
                (payload.text, payload.sha256, row_digest, identity),
            )
            connection.execute("UPDATE branch_head SET payload_digest = ? WHERE object_id = ?", (payload.sha256, identity))
            connection.execute(
                f"UPDATE {_TABLE} SET payload_digest = ?, revision_row_digest = ? WHERE object_id = ?",
                (payload.sha256, row_digest, identity),
            )
            connection.commit()
        with self.assertRaises(WorkspaceIntegrityError):
            _measure_retained(fixture.head)
        with self.assertRaises(WorkspaceIntegrityError):
            fixture.store.verify_integrity()

    def test_incomplete_migration_projection_rejects_and_rolls_back(self):
        fixture = _RetainedFixture(self, member_count=3, migrate=False)
        original_set = store_module._retained_head_set
        calls = 0

        def omit_first_materialization(project_id, members):
            nonlocal calls
            calls += 1
            return original_set(project_id, members[1:] if calls == 1 else members)

        # Model an incomplete projection whose own root/count/proofs agree.
        # The audit must compare with the authenticated source, not just prove
        # consistency among these newly materialized values.
        with patch.object(
            store_module, "_retained_head_set",
            side_effect=omit_first_materialization,
        ):
            with self.assertRaises(WorkspaceIntegrityError):
                fixture.migrate()
        self.assertGreaterEqual(calls, 2)
        with closing(sqlite3.connect(fixture.paths.database)) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 9)
            self.assertIsNone(connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (_TABLE,)
            ).fetchone())
        self.assertEqual(WorkspaceStore.open(fixture.paths).read_metadata()["root_digest_version"], 5)

    def test_incomplete_inherited_current_projection_rejects_and_rolls_back(self):
        fixture = _RetainedFixture(self, member_count=3, migrate=False)
        original = store_module._derive_current_dependency_entries
        calls = 0

        def omit_first_inherited_marker(
            connection, *, project_id, journal_index=None, cas=None
        ):
            nonlocal calls
            calls += 1
            if calls == 1:
                self.assertIsNotNone(journal_index)
            entries = original(
                connection,
                project_id=project_id,
                journal_index=journal_index,
                cas=cas,
            )
            if calls != 1:
                return entries
            omitted = False
            incomplete = []
            for entry in entries:
                if not omitted and entry[0] == "inherited_current_head":
                    omitted = True
                    continue
                incomplete.append(entry)
            self.assertTrue(omitted)
            return tuple(incomplete)

        with patch.object(
            store_module,
            "_derive_current_dependency_entries",
            side_effect=omit_first_inherited_marker,
        ):
            with self.assertRaises(WorkspaceIntegrityError):
                fixture.migrate()
        self.assertGreaterEqual(calls, 2)
        with closing(sqlite3.connect(fixture.paths.database)) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 9)
            self.assertIsNone(
                connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name='current_dependency_projection'"
                ).fetchone()
            )
        self.assertEqual(
            WorkspaceStore.open(fixture.paths).read_metadata()["root_digest_version"],
            5,
        )

    def test_inherited_schema9_backup_migration_rebackup_and_portable_verification(self):
        repo_root = asymptotic_fixture.REPO_ROOT
        source_commit, archive_bound = resolve_verified_test_source_commit(repo_root)
        if archive_bound:
            binding = patch("research_core.workspace_recovery._git_head", return_value=source_commit)
            binding.start()
            self.addCleanup(binding.stop)
        fixture = _RetainedFixture(self, member_count=3, migrate=False, target_release=source_commit)
        self.addCleanup(
            _remove_tree, fixture.paths.root,
            owned_parent=Path(fixture.legacy.temporary.name), ignore_errors=True,
        )
        fixture.start_writer()
        authority = reissue_direct_executive_epoch_authority(
            event_readbacks=fixture.store.read_active_executive_epoch(_MISSION),
            project_id=_PROJECT,
            root_identity=fixture.paths.root_identity,
            canonical_authority_digest=fixture.authority_digest,
        )
        payload = candidate_fixture.CandidateA1TriageStoreTests._full_rh_candidate_payload(
            SimpleNamespace(
                executive_epoch_id=fixture.epoch_id,
                executive_epoch_authority_sha256=authority.authority_sha256,
            ),
            "candidate.retained-backup",
        )
        payload["mission_id"] = _MISSION
        fixture.store.commit_candidate_revision(
            executive_epoch_id=fixture.epoch_id,
            mission_id=_MISSION,
            candidate_id=payload["candidate_id"],
            payload=payload,
            expected_head_revision=None,
            expected_head_payload_digest=None,
            a1_requirement=candidate_a1_requirement(payload),
            lease=fixture.lease,
            command_id="retained.backup.candidate",
            actor="retained-fixture",
            expected_canonical_authority_digest=fixture.authority_digest,
        )
        candidate = fixture.store.read_candidate_revision(mission_id=_MISSION, candidate_id=payload["candidate_id"])
        a1 = fixture.store.read_candidate_a1_binding(
            candidate_id=payload["candidate_id"],
            candidate_revision=candidate["revision"],
            candidate_digest=candidate["payload_digest"],
        )
        metadata = fixture.store.read_metadata()
        fixture.store.release_writer(
            fixture.lease,
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=fixture.authority_digest,
        )
        source = create_bound_backup(
            store=fixture.store,
            cas=EvidenceCAS(fixture.paths),
            backup_id="retained-schema9-source",
            authority_repo_root=repo_root,
            closure_id=a1.closure_id,
        )
        source_database = source.path / "workspace.sqlite3"
        before_sha256 = hashlib.sha256(source_database.read_bytes()).hexdigest()
        self.assertTrue(verify_portable_backup_set(source.path).semantic_verification_passed)
        plan = prepare_offline_migration(
            backup=source, target_schema_version=10, lifecycle=RecoveryLifecycle.QUIESCED,
        )
        migration = execute_offline_migration(
            plan=plan, backup=source, migration_id="retained-schema10", actor="retained-fixture",
        )
        migrated = rebackup_verified_offline_migration(
            source_backup=source,
            migration_result=migration,
            backup_id="retained-schema10-rebackup",
            authority_repo_root=repo_root,
        )
        self.assertTrue(verify_portable_backup_set(migrated.path).semantic_verification_passed)
        self.assertEqual(migrated.manifest.store.schema_version, 10)
        self.assertEqual(migrated.manifest.store.root_digest_version, 6)
        self.assertEqual(migrated.manifest.canonical, source.manifest.canonical)
        self.assertEqual(migrated.manifest.evidence_inventory, source.manifest.evidence_inventory)
        self.assertEqual(hashlib.sha256(source_database.read_bytes()).hexdigest(), before_sha256)
        with (
            closing(sqlite3.connect(source_database)) as before,
            closing(sqlite3.connect(migrated.path / "workspace.sqlite3")) as after,
        ):
            for table in ("branch_revision", "branch_head"):
                self.assertEqual(
                    tuple(before.execute(f"SELECT * FROM {table} ORDER BY object_id")),
                    tuple(after.execute(f"SELECT * FROM {table} ORDER BY object_id")),
                    table,
                )
            expected_frontier = []
            for kind, (_revision_table, head_table) in store_module._REVISION_TABLES.items():
                expected_frontier.extend(
                    (kind.value, object_id, revision, source_commit)
                    for object_id, revision, source_commit in before.execute(
                        f"SELECT object_id, revision, project_commit_no "
                        f"FROM {head_table} ORDER BY object_id"
                    )
                )
            self.assertEqual(
                tuple(after.execute(
                    f"SELECT kind, object_id, revision, source_project_commit "
                    f"FROM {_TABLE} ORDER BY kind, object_id"
                )),
                tuple(sorted(expected_frontier)),
            )

    def test_native_root6_genesis_has_no_retained_authority_and_forged_commit_zero_rejects(self):
        self.assertEqual(
            store_module._RETAINED_HEAD_EMPTY_ROOT,
            hashlib.sha256(b"mathematical_research.retained_head.empty.v1\x00").hexdigest(),
        )
        loaded = load_canonical_snapshot(asymptotic_fixture.REPO_ROOT, source_commit="a" * 40)
        self.assertTrue(loaded.ok, loaded.failure)
        with tempfile.TemporaryDirectory() as temporary:
            fixture = asymptotic_fixture._HistoryFixture(Path(temporary) / "workspace", loaded.value)
            fixture.grow_to(16)
            identity = fixture.branches[0].object_id.value
            with closing(sqlite3.connect(fixture.paths.database)) as connection:
                connection.row_factory = sqlite3.Row
                genesis = connection.execute(
                    "SELECT * FROM project_commit WHERE commit_no = 0"
                ).fetchone()
                self.assertIsNotNone(genesis)
                expected_body = {
                    "root_digest_version": 6,
                    "project_id": str(genesis["project_id"]),
                    "operating_mode": "mission_runtime",
                    "schema_contract": {
                        "schema_version": 10,
                        "migration_set_digest": store_module.migration_set_digest(
                            store_module.load_migrations()
                        ),
                        "schema_object_digest": (
                            store_module._expected_schema_object_digest_for_version(10)
                        ),
                    },
                    "project_commit_no": 0,
                    "canonical_authority_digest": str(
                        genesis["canonical_authority_digest"]
                    ),
                    "predecessor_project_commit_no": None,
                    "predecessor_root_digest": None,
                    "predecessor_transition_head_digest": None,
                    "transition_head_digest": None,
                }
                self.assertNotIn("retained_head_root", expected_body)
                self.assertNotIn("retained_head_count", expected_body)
                self.assertEqual(
                    str(genesis["root_digest"]),
                    hashlib.sha256(
                        b"mathematical_research.workspace_root.v6\x00"
                        + store_module.canonical_json_bytes(expected_body)
                    ).hexdigest(),
                )
                self.assertEqual(connection.execute(f"SELECT COUNT(*) FROM {_TABLE}").fetchone()[0], 0)
                self.assertEqual(connection.execute(
                    "SELECT COUNT(*) FROM workspace_root_contract_transition WHERE target_schema_version = 10"
                ).fetchone()[0], 0)
                self.assertEqual(connection.execute(
                    "SELECT COUNT(*) FROM migration_execution WHERE target_schema_version = 10"
                ).fetchone()[0], 0)
                connection.execute("UPDATE branch_head SET project_commit_no = 0 WHERE object_id = ?", (identity,))
                connection.commit()
            with self.assertRaises(WorkspaceIntegrityError):
                _measure_retained(lambda: fixture.store.get_head(TypedWorkspaceId(IdentityKind.BRANCH, identity)))
            with self.assertRaises(WorkspaceIntegrityError):
                fixture.store.verify_integrity()


if __name__ == "__main__":
    unittest.main()
