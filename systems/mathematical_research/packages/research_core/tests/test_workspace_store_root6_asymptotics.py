from __future__ import annotations

import json
import re
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import ExitStack, closing
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, TypeVar
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
REPO_ROOT = Path(__file__).resolve().parents[5]
for candidate in (PACKAGE_ROOT, TEST_ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from research_core.canonical_snapshot import load_canonical_snapshot  # noqa: E402
from research_core import workspace_store as store_module  # noqa: E402
from research_core.candidate_revision import (  # noqa: E402
    candidate_a1_requirement,
    candidate_schema_digest_v3,
)
from research_core.evidence_store import EvidenceCAS  # noqa: E402
from research_core.mission_interface import MissionInterface  # noqa: E402
from research_core.mission_operation_contract import (  # noqa: E402
    CHECKPOINT,
    MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
)
from research_core.mission_executive import (  # noqa: E402
    OwnerRevisionRef,
    prepare_direct_executive_epoch_authorized_event,
    prepare_direct_executive_epoch_bound_event,
    prepare_direct_executive_epoch_failed_before_checkpoint_event,
    reissue_direct_executive_epoch_authority,
)
from research_core.workspace_paths import (  # noqa: E402
    WorkspacePaths,
    attest_current_principal,
    stable_principal_owner_binding,
)
from research_core.workspace_schema import IdentityKind, TypedWorkspaceId  # noqa: E402
from research_core.workspace_store import (  # noqa: E402
    _AUXILIARY_SPECS,
    WorkspaceIntegrityError,
    WorkspaceStore,
    canonical_raw_capture_id,
)
from test_workspace_store_successor_writes import _direct_genesis_fixture  # noqa: E402


_T = TypeVar("_T")
def _CLOCK():
    return "2026-09-07T00:00:00Z"


_HISTORY_TABLE = re.compile(
    r"\b(?:project_commit|transition_journal|command_result|writer_epoch|"
    r"current_dependency_node|current_dependency_projection|"
    r"\w+_revision|\w+_head|"
    + "|".join(re.escape(table.value) for table in _AUXILIARY_SPECS)
    + r")\b",
    re.IGNORECASE,
)


class _HistoryFixture:
    """A real Store history; no copied journal rows or bypassed validators."""

    def __init__(self, root: Path, canonical: object):
        self.paths = WorkspacePaths.from_root(root)
        self.store = WorkspaceStore.initialize_direct_mission_workspace(
            self.paths,
            project_id="project.rh",
            canonical_snapshot=canonical,
            actor="root6-fixture",
            clock=_CLOCK,
        )
        self.paths = self.store.paths
        metadata = self.store.read_metadata()
        self.authority_digest = str(metadata["canonical_authority_digest"])
        self.principal = attest_current_principal()
        self.lease = self.store.claim_writer(
            owner=stable_principal_owner_binding(self.principal),
            creation_basis="root6-focused-fixture",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=self.authority_digest,
        )
        self.store.initialize_direct_mission_genesis(
            _direct_genesis_fixture(),
            mission_id="mission.1",
            canonical_snapshot=canonical,
            lease=self.lease,
            command_id="root6.genesis",
            actor="root6-fixture",
        )
        mission = self.store.get_head(TypedWorkspaceId(IdentityKind.MISSION, "mission.1"))
        assert mission is not None
        self.epoch_id = "epoch.root6.fixture"
        authorized = prepare_direct_executive_epoch_authorized_event(
            executive_epoch_id=self.epoch_id,
            mission_root=OwnerRevisionRef(
                "mission", "mission.1", mission.reference.revision, mission.payload_digest
            ),
            predecessor_checkpoint=None,
        )
        self.store.authorize_executive_epoch(
            mission_id="mission.1",
            executive_epoch_id=self.epoch_id,
            event=authorized,
            lease=self.lease,
            command_id="root6.epoch.authorize",
            actor="root6-fixture",
            expected_canonical_authority_digest=self.authority_digest,
        )
        self.store.bind_executive_epoch(
            mission_id="mission.1",
            executive_epoch_id=self.epoch_id,
            event=prepare_direct_executive_epoch_bound_event(
                executive_epoch_id=self.epoch_id,
                mission_id="mission.1",
                goal_thread_id="goal-thread:root6-fixture",
                workspace_root=str(root.resolve()),
            ),
            expected_event_ordinal=1,
            expected_event_digest=authorized.digest_sha256,
            lease=self.lease,
            command_id="root6.epoch.bind",
            actor="root6-fixture",
            expected_canonical_authority_digest=self.authority_digest,
        )
        authority_sha256 = reissue_direct_executive_epoch_authority(
            event_readbacks=self.store.read_active_executive_epoch("mission.1"),
            project_id="project.rh",
            root_identity=self.store.paths.root_identity,
            canonical_authority_digest=self.authority_digest,
        ).authority_sha256
        candidate_id = "candidate.root6.current-a1"
        candidate_payload = {
            "schema_version": 3,
            "kind": "candidate_revision",
            "contract_schema_sha256": candidate_schema_digest_v3(REPO_ROOT),
            "candidate_id": candidate_id,
            "mission_id": "mission.1",
            "proposal_kind": "mathematical_statement",
            "exact_statement": "Synthetic complete-target Candidate for Store scaling only.",
            "scope_and_reach": "synthetic complete unconditional proof of RH",
            "complete_target_claim": {
                "target": "riemann_hypothesis",
                "disposition": "proof",
            },
            "standing": {
                "status": "open",
                "basis": "synthetic unverified complete-target Candidate",
            },
            "provenance": {
                "kind": "native_executive_epoch",
                "executive_epoch_id": self.epoch_id,
                "executive_epoch_authority_sha256": authority_sha256,
            },
            "authority_class": "candidate_only",
            "canonical_effect": "none",
        }
        self.store.commit_candidate_revision(
            executive_epoch_id=self.epoch_id,
            mission_id="mission.1",
            candidate_id=candidate_id,
            payload=candidate_payload,
            expected_head_revision=None,
            expected_head_payload_digest=None,
            a1_requirement=candidate_a1_requirement(candidate_payload),
            lease=self.lease,
            command_id="root6.candidate.current-a1",
            actor="root6-fixture",
            expected_canonical_authority_digest=self.authority_digest,
        )
        self.commit = int(self.store.read_metadata()["current_project_commit"])
        self.branches = []
        self.captures = []
        self.blob = replace(
            EvidenceCAS(self.paths).ingest_bytes(
                b"A synthetic retained observation, with no mathematical claim.",
                original_name="observation.txt",
                media_type="text/plain",
                encoding="utf-8",
            ).record,
            availability_state="verified_available",
        )

    def append_branch(self):
        suffix = f"{self.commit + 1:06d}"
        return self.append_named_branch(f"branch.root6.{suffix}")

    def append_named_branch(self, branch_id: str):
        suffix = f"{self.commit + 1:06d}"
        result = self.store.commit_branch_revision(
            executive_epoch_id=self.epoch_id,
            mission_id="mission.1",
            branch_id=branch_id,
            payload={
                "branch_id": branch_id,
                "mission_id": "mission.1",
                "meaning": "Synthetic Store scaling fixture; no mathematical claim.",
            },
            expected_head_revision=None,
            expected_head_payload_digest=None,
            lease=self.lease,
            command_id=f"root6.branch.{suffix}",
            actor="root6-fixture",
            expected_canonical_authority_digest=self.authority_digest,
        )
        self.commit = result.project_commit
        self.branches.append(result.changed_heads[0])
        return result

    def append_capture(self, *, artifact_count: int = 1):
        suffix = f"{self.commit + 1:06d}"
        observation_id = f"observation.root6.{suffix}"
        capture_id = canonical_raw_capture_id(
            project_id="project.rh", capture_kind="output", observation_id=observation_id
        )
        result = self.store.commit_raw_capture(
            record={
                "capture_id": capture_id,
                "mission_id": "mission.1",
                "executive_epoch_id": self.epoch_id,
                "capture_kind": "output",
                "observation_id": observation_id,
                "assignment_id": f"assignment.root6.{suffix}",
                "provenance": {"kind": "synthetic_store_scaling_fixture"},
                "completion": {"lifecycle": "completed"},
            },
            artifacts=tuple(
                {
                    "ordinal": ordinal,
                    "role": "result",
                    "logical_name": f"observation-{ordinal}.txt",
                    "blob_sha256": self.blob.sha256,
                }
                for ordinal in range(artifact_count)
            ),
            blobs=(self.blob,),
            lease=self.lease,
            command_id=f"root6.capture.{suffix}",
            actor="root6-fixture",
        )
        self.commit = result.project_commit
        self.captures.append(capture_id)
        return result

    def advance_branch(self, branch_id: str):
        object_id = TypedWorkspaceId(IdentityKind.BRANCH, branch_id)
        head = self.store.get_head(object_id)
        assert head is not None
        result = self.store.commit_branch_revision(
            executive_epoch_id=self.epoch_id,
            mission_id="mission.1",
            branch_id=branch_id,
            payload={
                "branch_id": branch_id,
                "mission_id": "mission.1",
                "meaning": (
                    "Synthetic advanced Store scaling fixture revision "
                    f"{head.reference.revision + 1}; no claim."
                ),
            },
            expected_head_revision=head.reference.revision,
            expected_head_payload_digest=head.payload_digest,
            lease=self.lease,
            command_id=f"root6.branch.advance.{branch_id}.{self.commit + 1}",
            actor="root6-fixture",
            expected_canonical_authority_digest=self.authority_digest,
        )
        self.commit = result.project_commit
        return result

    def grow_to(self, project_commits: int):
        while self.commit < project_commits:
            if (self.commit + 1) % 2:
                self.append_capture()
            else:
                self.append_branch()


@dataclass
class _SqlWork:
    statements: list[str] = field(default_factory=list)
    vm_steps: int = 0
    elapsed_seconds: float = 0

    def progress(self):
        self.vm_steps += 100
        return 0

    def summary(self):
        return {
            "statements": len(self.statements),
            "vm_steps_100_quantum": self.vm_steps,
            "elapsed_seconds": round(self.elapsed_seconds, 6),
        }


def _measure(operation: Callable[[], _T], *, routine: bool) -> tuple[_T, _SqlWork]:
    work = _SqlWork()
    connect = sqlite3.connect

    def instrumented_connect(*args, **kwargs):
        connection = connect(*args, **kwargs)
        connection.set_trace_callback(work.statements.append)
        connection.set_progress_handler(work.progress, 100)
        return connection

    started = time.perf_counter()
    with ExitStack() as stack:
        stack.enter_context(patch.object(sqlite3, "connect", instrumented_connect))
        if routine:
            stack.enter_context(patch.object(
                WorkspaceStore,
                "verify_integrity",
                side_effect=AssertionError("routine root6 called the complete audit"),
            ))
        result = operation()
    work.elapsed_seconds = time.perf_counter() - started
    return result, work


class Root6AsymptoticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        loaded = load_canonical_snapshot(REPO_ROOT, source_commit="a" * 40)
        if not loaded.ok or loaded.value is None:
            raise AssertionError(loaded.failure)
        cls.canonical = loaded.value

    def _assert_routine_plans(self, fixture: _HistoryFixture, work: _SqlWork):
        forbidden = [
            statement for statement in work.statements
            if re.search(r"PRAGMA\s+(?:\w+\.)?(?:integrity_check|foreign_key_check)\b", statement, re.I)
        ]
        self.assertFalse(forbidden, forbidden)
        with closing(sqlite3.connect(fixture.paths.database)) as connection:
            for statement in set(work.statements):
                if not statement.lstrip().upper().startswith("SELECT"):
                    continue
                if not _HISTORY_TABLE.search(statement):
                    continue
                plans = [str(row[3]) for row in connection.execute("EXPLAIN QUERY PLAN " + statement)]
                # An ordered index endpoint with LIMIT 1 consumes one entry.
                endpoint = (
                    bool(re.search(r"\bLIMIT\s+1\s*$", statement, re.I))
                    and not re.search(r"\bWHERE\b", statement, re.I)
                    and not any("TEMP B-TREE" in plan.upper() for plan in plans)
                )
                scans = [plan for plan in plans if "SCAN " in plan.upper()]
                bounded_index_page = (
                    bool(re.search(r"\bLIMIT\s+\d+\s*$", statement, re.I))
                    and scans
                    and all("USING" in plan.upper() and "INDEX" in plan.upper() for plan in scans)
                    and not any("TEMP B-TREE" in plan.upper() for plan in plans)
                )
                self.assertTrue(
                    not scans or endpoint or bounded_index_page,
                    (statement, plans),
                )

    def test_one_write_validates_each_shared_origin_delta_once(self):
        with tempfile.TemporaryDirectory() as temporary:
            fixture = _HistoryFixture(Path(temporary) / "workspace", self.canonical)
            dependencies = {}
            with closing(sqlite3.connect(fixture.paths.database)) as connection:
                connection.row_factory = sqlite3.Row
                for kind, table in (
                    ("mission", "mission_head"),
                    ("branch", "branch_head"),
                    ("strategy", "strategy_head"),
                ):
                    row = connection.execute(
                        f"SELECT object_id, revision, payload_digest, project_commit_no "
                        f"FROM {table}"
                    ).fetchone()
                    self.assertEqual(int(row["project_commit_no"]), 1)
                    dependencies[f"{kind}:{row['object_id']}"] = (
                        int(row["revision"]),
                        str(row["payload_digest"]),
                    )

            with patch.object(
                store_module,
                "_validated_transition_journal_row",
                wraps=store_module._validated_transition_journal_row,
            ) as validate_journal:
                fixture.store.commit_branch_revision(
                    executive_epoch_id=fixture.epoch_id,
                    mission_id="mission.1",
                    branch_id="branch.root6.shared-origin",
                    payload={
                        "branch_id": "branch.root6.shared-origin",
                        "mission_id": "mission.1",
                        "meaning": "Exercise one operation-local shared-origin validation.",
                    },
                    expected_head_revision=None,
                    expected_head_payload_digest=None,
                    dependency_heads=dependencies,
                    lease=fixture.lease,
                    command_id="root6.branch.shared-origin",
                    actor="root6-fixture",
                    expected_canonical_authority_digest=fixture.authority_digest,
                )

            validated_commits = tuple(
                int(call.args[0]["project_commit_no"])
                for call in validate_journal.call_args_list
            )
            self.assertEqual(validated_commits.count(1), 1, validated_commits)
            self.assertIsNone(store_module._ACTIVE_COMMIT_ENVELOPE_CACHE.get())

    def test_compact_checkpoint_creation_does_not_traverse_retained_history(self):
        observations = []
        with tempfile.TemporaryDirectory() as temporary:
            for size in (16, 32, 64):
                fixture = _HistoryFixture(
                    Path(temporary) / f"workspace-{size}", self.canonical
                )
                fixture.grow_to(size)
                interface = MissionInterface(
                    store=fixture.store,
                    cas=EvidenceCAS(fixture.paths),
                    expected_mission_id="mission.1",
                    canonical_snapshot=self.canonical,
                )
                request = {
                    "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
                    "operation": CHECKPOINT,
                    "input": {},
                }
                with (
                    patch.object(
                        interface,
                        "_current_open_candidate_a1",
                        return_value=(),
                    ),
                    patch.object(
                        interface,
                        "_pending_capture_locators",
                        side_effect=AssertionError(
                            "compact checkpoint enumerated Capture history"
                        ),
                    ),
                    patch.object(
                        interface,
                        "_resolve_direct_checkpoint_owner",
                        side_effect=AssertionError(
                            "compact checkpoint traversed its owner closure"
                        ),
                    ),
                    patch.object(
                        store_module,
                        "_validated_journal_index",
                        side_effect=AssertionError(
                            "compact checkpoint built the complete journal index"
                        ),
                    ),
                ):
                    result, work = _measure(
                        lambda: interface.execute_semantic_operation(
                            request,
                            executive_epoch_id=fixture.epoch_id,
                        ),
                        routine=True,
                    )
                self.assertEqual(result["status"], "completed", result)
                checkpoint = fixture.store.read_continuation_checkpoint(
                    executive_epoch_id=fixture.epoch_id
                )
                self.assertIsNotNone(checkpoint)
                assert checkpoint is not None
                self.assertEqual(checkpoint["document"]["schema_version"], 2)
                self.assertLess(
                    len(json.dumps(checkpoint["document"], sort_keys=True)),
                    1024,
                )
                fixture.store.verify_integrity()
                self.assertFalse(
                    any(
                        "SELECT * FROM transition_journal ORDER BY sequence_no"
                        in statement
                        for statement in work.statements
                    ),
                    work.statements,
                )
                self._assert_routine_plans(fixture, work)
                observations.append(work.summary())

        statement_counts = [item["statements"] for item in observations]
        # Authenticated AVL lookups may cross a few different tree levels; no
        # statement family may scale with the retained transition population.
        self.assertLessEqual(
            max(statement_counts) - min(statement_counts),
            6,
            observations,
        )
        steps = [item["vm_steps_100_quantum"] for item in observations]
        self.assertLessEqual(max(steps), min(steps) * 1.15 + 1000, observations)

    def test_exact_historical_origin_and_seek_page_do_not_build_history_index(self):
        observations = []
        with tempfile.TemporaryDirectory() as temporary:
            for size in (24, 64):
                fixture = _HistoryFixture(
                    Path(temporary) / f"retrieval-{size}", self.canonical
                )
                created = fixture.append_branch()
                historical = created.changed_heads[0]
                fixture.advance_branch(historical.object_id.value)
                fixture.grow_to(size)

                def retrieve():
                    with fixture.store.direct_recovery_read_scope():
                        exact = fixture.store.read_retained_history_record(
                            source_family="branches",
                            identity=historical.object_id.value,
                            revision=historical.revision,
                            cut_project_commit=fixture.commit,
                        )
                        first = fixture.store.read_retained_history_page(
                            source_families=("branches", "captures"),
                            cut_project_commit=fixture.commit,
                            after=None,
                            limit=2,
                        )
                        second = fixture.store.read_retained_history_page(
                            source_families=("branches", "captures"),
                            cut_project_commit=fixture.commit,
                            after=first["next_after"],
                            limit=2,
                        )
                    return exact, first, second

                with (
                    patch.object(
                        store_module,
                        "_validated_journal_index",
                        side_effect=AssertionError(
                            "targeted retrieval built the complete journal index"
                        ),
                    ),
                    patch.object(
                        store_module,
                        "_validated_transition_journal_chain",
                        side_effect=AssertionError(
                            "targeted retrieval scanned the journal chain"
                        ),
                    ),
                ):
                    (exact, first, second), work = _measure(
                        retrieve,
                        routine=True,
                    )
                self.assertIsNotNone(exact)
                self.assertEqual(exact["revision"], historical.revision)
                self.assertEqual(len(first["records"]), 2)
                self.assertEqual(len(second["records"]), 2)
                self.assertTrue(
                    set(
                        (item["source_family"], item["identity"], item["revision"])
                        for item in first["records"]
                    ).isdisjoint(
                        (item["source_family"], item["identity"], item["revision"])
                        for item in second["records"]
                    )
                )
                self.assertFalse(
                    any(
                        "SELECT * FROM transition_journal ORDER BY sequence_no"
                        in statement
                        for statement in work.statements
                    ),
                    work.statements,
                )
                self._assert_routine_plans(fixture, work)
                observations.append(work.summary())

        # The same exact record and two fixed-size pages perform the same
        # statement families as unrelated retained history grows.
        counts = [item["statements"] for item in observations]
        self.assertLessEqual(max(counts) - min(counts), 8, observations)

    def test_seek_page_preserves_legacy_serialized_order_and_uses_expression_index(self):
        with tempfile.TemporaryDirectory() as temporary:
            fixture = _HistoryFixture(Path(temporary) / "workspace", self.canonical)
            first = fixture.append_named_branch("branch.order")
            fixture.append_named_branch("branch.order.more")
            for _ in range(9):
                fixture.advance_branch(first.changed_heads[0].object_id.value)
            fixture.append_capture(artifact_count=12)
            head = fixture.store.get_head(
                TypedWorkspaceId(IdentityKind.BRANCH, "branch.order")
            )
            self.assertIsNotNone(head)
            assert head is not None
            self.assertEqual(head.reference.revision, 10)
            self.assertEqual(
                fixture.commit,
                int(fixture.store.read_metadata()["current_project_commit"]),
            )

            with fixture.store.direct_recovery_read_scope():
                for invalid_cut in (True, 1.5, "1", -1):
                    with self.subTest(invalid_cut=invalid_cut):
                        with self.assertRaises(ValueError):
                            fixture.store.read_retained_history_page(
                                source_families=("branches",),
                                cut_project_commit=invalid_cut,
                                after=None,
                                limit=1,
                            )

            records = []
            after = None
            with fixture.store.direct_recovery_read_scope():
                while True:
                    page = fixture.store.read_retained_history_page(
                        source_families=("branches",),
                        cut_project_commit=fixture.commit,
                        after=after,
                        limit=1,
                    )
                    records.extend(page["records"])
                    after = page["next_after"]
                    if after is None:
                        break

            serialized = [
                f"{item['identity']}@{item['revision']}" for item in records
            ]
            self.assertEqual(serialized, sorted(serialized))
            self.assertLess(
                serialized.index("branch.order.more@1"),
                serialized.index("branch.order@1"),
            )
            self.assertIn("branch.order@10", serialized, serialized)
            self.assertIn("branch.order@2", serialized, serialized)
            self.assertLess(
                serialized.index("branch.order@10"),
                serialized.index("branch.order@2"),
            )
            self.assertEqual(len(serialized), len(set(serialized)))

            with closing(sqlite3.connect(fixture.paths.database)) as connection:
                plans = tuple(
                    str(row[3])
                    for row in connection.execute(
                        "EXPLAIN QUERY PLAN "
                        "SELECT object_id, revision FROM branch_revision "
                        "WHERE object_id || '@' || CAST(revision AS TEXT) > ? "
                        "ORDER BY object_id || '@' || CAST(revision AS TEXT) LIMIT ?",
                        ("branch.order@1", 32),
                    )
                )
            self.assertTrue(
                any("branch_revision_history_seek" in plan for plan in plans),
                plans,
            )

            artifact_records = []
            after = None
            with fixture.store.direct_recovery_read_scope():
                while True:
                    page = fixture.store.read_retained_history_page(
                        source_families=("capture_artifacts",),
                        cut_project_commit=fixture.commit,
                        after=after,
                        limit=1,
                    )
                    artifact_records.extend(page["records"])
                    after = page["next_after"]
                    if after is None:
                        break
            artifact_ids = [str(item["identity"]) for item in artifact_records]
            self.assertEqual(artifact_ids, sorted(artifact_ids))
            capture_id = fixture.captures[-1]
            self.assertLess(
                artifact_ids.index(f"{capture_id}#10"),
                artifact_ids.index(f"{capture_id}#2"),
            )
            with closing(sqlite3.connect(fixture.paths.database)) as connection:
                artifact_plans = tuple(
                    str(row[3])
                    for row in connection.execute(
                        "EXPLAIN QUERY PLAN "
                        "SELECT capture_id, ordinal FROM raw_capture_artifact "
                        "WHERE capture_id || '#' || CAST(ordinal AS TEXT) > ? "
                        "ORDER BY capture_id || '#' || CAST(ordinal AS TEXT) LIMIT ?",
                        (f"{capture_id}#1", 32),
                    )
                )
            self.assertTrue(
                any("raw_capture_artifact_history_seek" in plan for plan in artifact_plans),
                artifact_plans,
            )

    def test_capture_history_page_collects_rows_artifacts_and_origins_as_sets(self):
        with tempfile.TemporaryDirectory() as temporary:
            fixture = _HistoryFixture(
                Path(temporary) / "capture-page",
                self.canonical,
            )
            for _ in range(6):
                fixture.append_capture(artifact_count=2)

            def retrieve():
                with fixture.store.direct_recovery_read_scope():
                    return fixture.store.read_retained_history_page(
                        source_families=("captures",),
                        cut_project_commit=fixture.commit,
                        after=None,
                        limit=4,
                    )

            page, work = _measure(retrieve, routine=True)
            self.assertEqual(len(page["records"]), 4)
            self.assertIsNotNone(page["next_after"])
            statements = [statement.casefold() for statement in work.statements]
            self.assertEqual(
                sum(
                    "select * from raw_capture where capture_id in (" in statement
                    for statement in statements
                ),
                1,
                work.statements,
            )
            self.assertEqual(
                sum(
                    "select * from raw_capture_artifact where capture_id in ("
                    in statement
                    for statement in statements
                ),
                1,
                work.statements,
            )
            self.assertEqual(
                sum(
                    "as capture_id, project_commit_no from transition_journal"
                    in statement
                    and " in (" in statement
                    for statement in statements
                ),
                1,
                work.statements,
            )
            self.assertFalse(
                any(
                    "select * from raw_capture where capture_id =" in statement
                    for statement in statements
                ),
                work.statements,
            )

    def test_equal_delta_open_write_reissue_and_full_audit_at_three_history_sizes(self):
        """The 1000-commit probe is one sequential fixture, never a production root."""
        observations = []
        with tempfile.TemporaryDirectory() as temporary:
            fixture = _HistoryFixture(Path(temporary) / "workspace", self.canonical)
            interface = MissionInterface(
                store=fixture.store,
                cas=EvidenceCAS(fixture.paths),
                expected_mission_id="mission.1",
                canonical_snapshot=self.canonical,
            )
            self.assertEqual(
                (fixture.store.read_metadata()["schema_version"], fixture.store.read_metadata()["root_digest_version"]),
                (10, 6),
            )
            for size in (16, 128, 1000):
                fixture.grow_to(size)
                _, opened = _measure(lambda: WorkspaceStore.open(fixture.paths), routine=True)
                _, reissued = _measure(
                    lambda: fixture.store.reissue_writer_lease(fixture.principal), routine=True
                )
                outcome, written = _measure(fixture.append_branch, routine=True)
                self.assertEqual(len(outcome.changed_heads), 1)
                _, capture_written = _measure(fixture.append_capture, routine=True)
                _, capture_opened = _measure(lambda: WorkspaceStore.open(fixture.paths), routine=True)
                snapshot, host_snapshot = _measure(
                    interface.host_snapshot, routine=True
                )
                self.assertEqual(
                    snapshot["current_state"]["observed_project_commit"], size + 2
                )
                self.assertEqual(
                    tuple(
                        item["candidate_ref"]["identity"]
                        for item in snapshot["current_state"]["open_candidate_a1"]
                    ),
                    ("candidate.root6.current-a1",),
                )
                audited, audit = _measure(fixture.store.verify_integrity, routine=False)
                self.assertEqual(audited.current_project_commit, size + 2)
                for work in (
                    opened,
                    reissued,
                    written,
                    capture_written,
                    capture_opened,
                    host_snapshot,
                ):
                    self._assert_routine_plans(fixture, work)
                counts = {}
                with closing(sqlite3.connect(fixture.paths.database)) as connection:
                    for table in ("project_commit", "transition_journal", "branch_revision", "branch_head", "raw_capture", "raw_capture_artifact"):
                        counts[table] = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                observations.append({
                    "retained_project_commits_before_write": size,
                    "rows_after_write": counts,
                    "open": opened.summary(),
                    "reissue": reissued.summary(),
                    "write": written.summary(),
                    "capture_write": capture_written.summary(),
                    "capture_open": capture_opened.summary(),
                    "host_snapshot": host_snapshot.summary(),
                    "audit": audit.summary(),
                })

            plans = {}
            with closing(sqlite3.connect(fixture.paths.database)) as connection:
                for table in ("transition_journal", "command_result"):
                    index_name = f"{table}_project_commit"
                    self.assertEqual(
                        tuple(row[2] for row in connection.execute(f"PRAGMA index_info({index_name})")),
                        ("project_commit_no",),
                    )
                    plans[table] = [str(row[3]) for row in connection.execute(
                        f"EXPLAIN QUERY PLAN SELECT * FROM {table} WHERE project_commit_no = ?", (500,)
                    )]
                    self.assertTrue(any("SEARCH " in plan and index_name in plan for plan in plans[table]), plans)
                    self.assertFalse(any("SCAN " in plan for plan in plans[table]), plans)

        print("ROOT6_ASYMPTOTIC_EVIDENCE=" + json.dumps({
            "fixture": "supported_branch_and_raw_capture_commands_one_sequential_store",
            "measurements": observations,
            "exact_project_commit_query_plans": plans,
        }, sort_keys=True))
        for operation in (
            "open",
            "reissue",
            "write",
            "capture_write",
            "capture_open",
            "host_snapshot",
        ):
            statements = [item[operation]["statements"] for item in observations]
            steps = [item[operation]["vm_steps_100_quantum"] for item in observations]
            self.assertEqual(min(statements), max(statements), (operation, observations))
            # Progress callbacks round each connection down by <100 VM steps;
            # B-tree lookup depth can change without consuming history-sized rows.
            self.assertLessEqual(max(steps), min(steps) * 1.15 + 1000, (operation, observations))
        for metric in ("statements", "vm_steps_100_quantum"):
            first, middle, last = (item["audit"][metric] for item in observations)
            early_slope = (middle - first) / (128 - 16)
            late_slope = (last - middle) / (1000 - 128)
            self.assertGreater(early_slope, 0, (metric, observations))
            self.assertLessEqual(late_slope, early_slope * 1.75, (metric, observations))


class Root6TamperBoundaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        loaded = load_canonical_snapshot(REPO_ROOT, source_commit="a" * 40)
        if not loaded.ok or loaded.value is None:
            raise AssertionError(loaded.failure)
        cls.canonical = loaded.value

    def _fixture(self, root: Path):
        fixture = _HistoryFixture(root, self.canonical)
        fixture.grow_to(10)
        return fixture

    @staticmethod
    def _tamper(fixture: _HistoryFixture, sql: str, parameters=()):
        with closing(sqlite3.connect(fixture.paths.database)) as connection:
            connection.execute(sql, parameters)
            connection.commit()

    def test_routine_open_rejects_corruption_of_the_current_envelope(self):
        changes = {
            "metadata": "UPDATE workspace_metadata SET current_root_digest = ?",
            "current_commit": "UPDATE project_commit SET root_digest = ? WHERE commit_no = 10",
            "previous_root": "UPDATE project_commit SET root_digest = ? WHERE commit_no = 9",
            "current_transition": "UPDATE transition_journal SET actor = ? WHERE project_commit_no = 10",
            "transition_predecessor": "UPDATE transition_journal SET predecessor_digest = ? WHERE project_commit_no = 10",
            "current_result": "UPDATE command_result SET result_json = ? WHERE project_commit_no = 10",
            "current_writer": "UPDATE writer_epoch SET creation_basis = ? WHERE epoch = 1",
            "current_revision": "UPDATE branch_revision SET payload_json = ? WHERE object_id = 'branch.root6.000010'",
            "current_head": "UPDATE branch_head SET payload_digest = ? WHERE object_id = 'branch.root6.000010'",
        }
        with tempfile.TemporaryDirectory() as temporary:
            for name, sql in changes.items():
                with self.subTest(corruption=name):
                    fixture = self._fixture(Path(temporary) / name)
                    self._tamper(fixture, sql, ("0" * 64,))
                    with self.assertRaises(WorkspaceIntegrityError):
                        WorkspaceStore.open(fixture.paths)

    def test_routine_open_rejects_current_delta_auxiliary_corruption(self):
        with tempfile.TemporaryDirectory() as temporary:
            for table, column in (("raw_capture", "provenance_json"), ("raw_capture_artifact", "logical_name")):
                with self.subTest(table=table):
                    fixture = self._fixture(Path(temporary) / table)
                    fixture.append_capture()
                    self._tamper(
                        fixture,
                        f"UPDATE {table} SET {column} = ? WHERE capture_id = ?",
                        ("tampered", fixture.captures[-1]),
                    )
                    with self.assertRaises(WorkspaceIntegrityError):
                        WorkspaceStore.open(fixture.paths)

    def test_schema10_writer_routes_do_not_trust_downgraded_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            for operation in ("open", "reissue", "write", "claim"):
                for tamper in ("root_only", "schema_and_root"):
                    with self.subTest(operation=operation, tamper=tamper):
                        fixture = self._fixture(
                            Path(temporary) / f"{operation}-{tamper}"
                        )
                        if operation == "claim":
                            metadata = fixture.store.read_metadata()
                            fixture.store.release_writer(
                                fixture.lease,
                                expected_project_commit=int(
                                    metadata["current_project_commit"]
                                ),
                                expected_root_digest=str(
                                    metadata["current_root_digest"]
                                ),
                                expected_canonical_authority_digest=(
                                    fixture.authority_digest
                                ),
                            )
                        metadata = fixture.store.read_metadata()
                        if tamper == "root_only":
                            self._tamper(
                                fixture,
                                "UPDATE workspace_metadata "
                                "SET root_digest_version = 5",
                            )
                        else:
                            with closing(
                                sqlite3.connect(fixture.paths.database)
                            ) as connection:
                                connection.execute("PRAGMA user_version = 9")
                                connection.execute(
                                    "UPDATE workspace_metadata SET "
                                    "schema_version = 9, root_digest_version = 5"
                                )
                                connection.commit()
                        with self.assertRaises(WorkspaceIntegrityError):
                            if operation == "open":
                                with patch.object(
                                    WorkspaceStore,
                                    "verify_integrity",
                                    side_effect=AssertionError(
                                        "invalid schema10 tuple entered full audit"
                                    ),
                                ):
                                    WorkspaceStore.open(fixture.paths)
                            elif operation == "reissue":
                                fixture.store.reissue_writer_lease(
                                    fixture.principal
                                )
                            elif operation == "write":
                                fixture.append_branch()
                            else:
                                fixture.store.claim_writer(
                                    owner=stable_principal_owner_binding(
                                        fixture.principal
                                    ),
                                    creation_basis=(
                                        "must-not-adopt-downgraded-metadata"
                                    ),
                                    expected_project_commit=int(
                                        metadata["current_project_commit"]
                                    ),
                                    expected_root_digest=str(
                                        metadata["current_root_digest"]
                                    ),
                                    expected_canonical_authority_digest=(
                                        fixture.authority_digest
                                    ),
                                )

    def test_claim_writer_validates_the_exact_predecessor_epoch_row(self):
        with tempfile.TemporaryDirectory() as temporary:
            fixture = self._fixture(Path(temporary) / "workspace")
            metadata = fixture.store.read_metadata()
            fixture.store.release_writer(
                fixture.lease,
                expected_project_commit=int(metadata["current_project_commit"]),
                expected_root_digest=str(metadata["current_root_digest"]),
                expected_canonical_authority_digest=fixture.authority_digest,
            )
            metadata = fixture.store.read_metadata()
            second_lease = fixture.store.claim_writer(
                owner=stable_principal_owner_binding(fixture.principal),
                creation_basis="unjournaled-second-writer-epoch",
                expected_project_commit=int(metadata["current_project_commit"]),
                expected_root_digest=str(metadata["current_root_digest"]),
                expected_canonical_authority_digest=fixture.authority_digest,
            )
            fixture.store.release_writer(
                second_lease,
                expected_project_commit=int(metadata["current_project_commit"]),
                expected_root_digest=str(metadata["current_root_digest"]),
                expected_canonical_authority_digest=fixture.authority_digest,
            )
            metadata = fixture.store.read_metadata()
            self._tamper(
                fixture,
                "UPDATE writer_epoch SET creation_basis = ? WHERE epoch = 2",
                ("forged-without-row-digest",),
            )
            with self.assertRaisesRegex(
                WorkspaceIntegrityError, "writer epoch tail is corrupt"
            ):
                fixture.store.claim_writer(
                    owner=stable_principal_owner_binding(fixture.principal),
                    creation_basis="exact-predecessor-validation",
                    expected_project_commit=int(metadata["current_project_commit"]),
                    expected_root_digest=str(metadata["current_root_digest"]),
                    expected_canonical_authority_digest=fixture.authority_digest,
                )

    def test_current_dependency_advance_rolls_back_with_the_owner_command(self):
        with tempfile.TemporaryDirectory() as temporary:
            fixture = self._fixture(Path(temporary) / "workspace")

            def snapshot():
                with closing(sqlite3.connect(fixture.paths.database)) as connection:
                    projection = connection.execute(
                        "SELECT * FROM current_dependency_projection"
                    ).fetchall()
                    nodes = connection.execute(
                        "SELECT * FROM current_dependency_node ORDER BY scope_key"
                    ).fetchall()
                    metadata = connection.execute(
                        "SELECT current_project_commit, current_root_digest, "
                        "transition_head_digest FROM workspace_metadata"
                    ).fetchall()
                    return projection, nodes, metadata

            before = snapshot()

            original_advance = store_module._apply_current_dependency_changes

            def fail_after_projection(*args, **kwargs):
                original_advance(*args, **kwargs)
                raise RuntimeError("injected post-projection fault")

            with patch.object(
                store_module,
                "_apply_current_dependency_changes",
                side_effect=fail_after_projection,
            ) as advance:
                with self.assertRaisesRegex(
                    RuntimeError,
                    "post-projection fault",
                ):
                    fixture.append_branch()
            self.assertEqual(advance.call_count, 1)
            self.assertEqual(snapshot(), before)
            with closing(sqlite3.connect(fixture.paths.database)) as connection:
                self.assertIsNone(
                    connection.execute(
                        "SELECT 1 FROM command_result "
                        "WHERE command_id = 'root6.branch.000011'"
                    ).fetchone()
                )

    def test_epoch_terminal_transition_updates_authenticated_current_continuity(self):
        with tempfile.TemporaryDirectory() as temporary:
            fixture = self._fixture(Path(temporary) / "workspace")
            chain = fixture.store.read_active_executive_epoch("mission.1")
            self.assertIsNotNone(chain)
            assert chain is not None
            failed = prepare_direct_executive_epoch_failed_before_checkpoint_event(
                executive_epoch_id=fixture.epoch_id,
                mission_id="mission.1",
                reconciliation={
                    "stage": "goal_runtime",
                    "failure_reason": "synthetic terminal transition",
                },
            )
            outcome = fixture.store.fail_executive_epoch_before_checkpoint(
                mission_id="mission.1",
                executive_epoch_id=fixture.epoch_id,
                event=failed,
                expected_event_ordinal=int(chain[-1]["event_ordinal"]),
                expected_event_digest=str(chain[-1]["event_digest"]),
                lease=fixture.lease,
                command_id="root6.epoch.fail",
                actor="root6-fixture",
                expected_canonical_authority_digest=fixture.authority_digest,
            )
            self.assertEqual(outcome.project_commit, 11)
            self.assertIsNone(
                fixture.store.read_active_executive_epoch("mission.1")
            )
            latest = fixture.store.read_latest_executive_epoch_events(
                "mission.1"
            )
            self.assertEqual(latest[-1]["event_kind"], "failed_before_checkpoint")
            with fixture.store._connection(read_only=True) as connection:
                state = store_module._current_mission_continuity(
                    connection,
                    project_id="project.rh",
                    mission_id="mission.1",
                )
            self.assertIsNotNone(state)
            assert state is not None
            self.assertIsNone(state["active_executive_epoch_id"])
            self.assertEqual(
                state["latest_epoch"]["event_kind"],
                "failed_before_checkpoint",
            )
            fixture.store.verify_integrity()

    def test_unaccessed_history_waits_for_full_audit_or_exact_access(self):
        changes = {
            "old_revision": "UPDATE branch_revision SET payload_json = ? WHERE object_id = 'branch.root6.000006'",
            "old_journal": "UPDATE transition_journal SET actor = ? WHERE project_commit_no = 4",
            "old_result": "UPDATE command_result SET result_json = ? WHERE project_commit_no = 4",
            "old_head": "UPDATE branch_head SET payload_digest = ? WHERE object_id = 'branch.root6.000006'",
            "old_transition_predecessor": "UPDATE transition_journal SET predecessor_digest = ? WHERE project_commit_no = 4",
            "old_auxiliary": "UPDATE raw_capture SET provenance_json = ? WHERE observation_id = 'observation.root6.000005'",
            "old_foreign_key": "UPDATE raw_capture_artifact SET blob_sha256 = ? WHERE capture_id = (SELECT capture_id FROM raw_capture WHERE observation_id = 'observation.root6.000005')",
        }
        with tempfile.TemporaryDirectory() as temporary:
            for name, sql in changes.items():
                with self.subTest(corruption=name):
                    fixture = self._fixture(Path(temporary) / name)
                    self._tamper(fixture, sql, ("0" * 64,))
                    reopened = WorkspaceStore.open(fixture.paths)
                    with self.assertRaises(WorkspaceIntegrityError):
                        reopened.verify_integrity()
                    if name == "old_revision":
                        with self.assertRaises(WorkspaceIntegrityError):
                            reopened.get_revision(fixture.branches[0])
                    if name == "old_head":
                        with self.assertRaises(WorkspaceIntegrityError):
                            reopened.get_head(TypedWorkspaceId(IdentityKind.BRANCH, "branch.root6.000006"))


if __name__ == "__main__":
    unittest.main()
