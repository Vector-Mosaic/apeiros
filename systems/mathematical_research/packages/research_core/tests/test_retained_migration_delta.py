"""Focused genuine serial-tail/native-delta proof; execute only on RH staging.

The independent oracle is each actual Store writer-issued delta, captured before
the final serial endpoint is frozen. This tests historical derivation from that
later endpoint, not a full catch-up/copy/publication qualification.
"""
from contextlib import closing
from dataclasses import replace
import sqlite3
from unittest.mock import patch

from research_core import native_store as native
from research_core import owner_content_access as access
from research_core import retained_migration_delta as migration
from research_core import workspace_schema as schema
from research_core import workspace_store as store
from research_core.evidence_store import EvidenceCAS, EvidenceItemRevision
from research_core.json_support import canonical_json_bytes
from research_core.workspace_paths import WorkspacePaths
from test_retained_migration_seed import RetainedMigrationSeedTests as _SeedFixture


LIMITS = dict(journal_bytes=8_000_000, journal_items=10_000, affected_owners=1000,
    source_bytes=16_000_000, projection_bytes=32_000_000, source_fields=20_000,
    scope_actions=10_000)


def exact_delta(value):
    return {name: sorted(canonical_json_bytes(native._source(source))
                        for source in getattr(value, name)) for name in migration._ACTIONS}


class RetainedMigrationDeltaTests(_SeedFixture):
    """Select the one method below, not inherited seed/copy fixture tests."""

    def test_fixed_endpoint_deltas_match_writer_and_native_rollback_cold_history(self):
        paths = self._prepared()
        parent = self.case_root / "delta-serial" / "research-staging" / "workspaces"
        parent.mkdir(parents=True)
        serial_root = parent / self.fixture.mission_id
        self.prepare(arm="serial", target_root=serial_root, state_root=self.case_root / "delta-serial-state")
        serial = store.WorkspaceStore.open(WorkspacePaths.from_root(serial_root))
        beginning = self.request["source"]["project_commit"]
        metadata = serial.read_metadata()
        lease = serial.claim_writer(owner="migration-delta-fixture", creation_basis="finite genuine source tail",
            expected_project_commit=beginning, expected_root_digest=metadata["current_root_digest"],
            expected_canonical_authority_digest=metadata["canonical_authority_digest"])
        issued = []
        apply = access.apply_owner_content_delta
        def record(connection, **arguments):
            issued.append(arguments["delta"])
            return apply(connection, **arguments)
        outcomes = []
        with patch.object(access, "apply_owner_content_delta", side_effect=record):
            for ordinal, content in enumerate(("middle tail sentinel", "latest tail sentinel"), 1):
                prior = serial.read_context_revision(self.context_id)
                outcomes.append(serial.commit_context_revision(executive_epoch_id=self.fixture.epoch_id,
                    context_id=self.context_id, payload={"mission_id": self.fixture.mission_id, "purpose": content},
                    expected_head_revision=prior["revision"], expected_head_payload_digest=prior["payload_digest"],
                    lease=lease, command_id=f"migration.delta.context.{ordinal}", actor="migration-delta-fixture",
                    expected_canonical_authority_digest=metadata["canonical_authority_digest"]))
            installed = EvidenceCAS(serial.paths).ingest_bytes(b"small immutable capture fixture\n",
                original_name="migration-delta.txt", media_type="text/plain", encoding="utf-8")
            capture_id = store.canonical_raw_capture_id(project_id=self.fixture.project_id,
                capture_kind="output", observation_id="migration.delta.capture")
            outcomes.append(serial.commit_raw_capture(record={"capture_id": capture_id,
                "mission_id": self.fixture.mission_id, "executive_epoch_id": self.fixture.epoch_id,
                "capture_kind": "output", "observation_id": "migration.delta.capture",
                "assignment_id": "migration.delta.assignment", "provenance": {"kind": "focused_store_test"},
                "completion": {"lifecycle": "completed"}},
                artifacts=({"ordinal": 0, "role": "result", "logical_name": "migration-delta.txt",
                            "blob_sha256": installed.record.sha256},),
                blobs=(replace(installed.record, availability_state="verified_available"),), lease=lease,
                command_id="migration.delta.capture", actor="migration-delta-fixture"))
            outcomes.append(serial.commit_capture_scope_annotation_revision(
                executive_epoch_id=self.fixture.epoch_id, annotation_id="annotation.migration.delta",
                capture_id=capture_id, exact_scope={"coverage": "complete_artifact", "artifact_ordinal": 0},
                lifecycle="active", created_epoch_id=self.fixture.epoch_id,
                expected_head_revision=None, expected_head_payload_digest=None, lease=lease,
                command_id="migration.delta.annotation", actor="migration-delta-fixture",
                expected_canonical_authority_digest=metadata["canonical_authority_digest"]))
            # The seed's existing Evidence is reserved Candidate closure
            # material. Create one ordinary family, then genuinely replace its
            # head so the frozen endpoint cannot serve as the first cut's head.
            evidence_id = "evidence.migration.delta"
            prior_evidence = None
            for revision, statement in ((1, "evidencemiddle bounded interpretation"),
                                        (2, "evidencelatest corrected interpretation")):
                record = EvidenceItemRevision(evidence_id=evidence_id, revision=revision,
                    subtype="evidence_meaning", subject={"mission_id": self.fixture.mission_id,
                        "statement": statement, "semantic_role": "result",
                        "authority_basis": "focused fixture interpretation"},
                    exact_scope="The one small captured artifact only.", rigor="heuristic",
                    limitations=("Authored migration fixture only.",),
                    non_inferences=("No mathematical conclusion is established.",),
                    security_classification="workspace_internal", retention="mission_evidence_meaning",
                    blob_roles=(), availability_state="verified_available")
                outcomes.append(serial.commit_evidence_meaning_revision(
                    executive_epoch_id=self.fixture.epoch_id, record=record,
                    sources=({"source_ordinal": 0, "capture_id": capture_id, "artifact_ordinal": 0,
                              "exact_scope": {"coverage": "complete_artifact"}},),
                    expected_head_revision=None if prior_evidence is None else revision - 1,
                    expected_head_payload_digest=None if prior_evidence is None else prior_evidence["payload_digest"],
                    lease=lease, command_id=f"migration.delta.evidence.{revision}",
                    actor="migration-delta-fixture",
                    expected_canonical_authority_digest=metadata["canonical_authority_digest"]))
                prior_evidence = serial.read_evidence_meaning_revision(evidence_id)
        self.assertEqual(len(issued), len(outcomes))
        self.assertEqual([item.project_commit for item in outcomes], list(range(beginning + 1, beginning + 7)))
        self.assertEqual([(item.identity, item.revision) for item in issued[-1].removed_current
                          if item.kind == "evidence"], [(evidence_id, 1)])
        self.assertEqual([(item.identity, item.revision) for item in issued[-1].added_current
                          if item.kind == "evidence"], [(evidence_id, 2)])
        metadata = serial.read_metadata()
        serial.release_writer(lease, expected_project_commit=metadata["current_project_commit"],
            expected_root_digest=metadata["current_root_digest"],
            expected_canonical_authority_digest=metadata["canonical_authority_digest"])
        with closing(sqlite3.connect(serial.paths.database)) as checkpoint:
            self.assertEqual(checkpoint.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0], 0)
        serial.paths.database.chmod(0o444)
        self.addCleanup(serial.paths.database.chmod, 0o600)

        with closing(schema.open_immutable_snapshot_connection(serial.paths.database)) as source:
            cache = migration.SourceCache(source)
            plans, deltas = [], []
            for outcome, expected in zip(outcomes, issued):
                observations = []
                plan, derived = migration.prepare_cut(source, project_id=self.fixture.project_id,
                    cut=outcome.project_commit, limits=LIMITS, cache=cache,
                    progress=observations.append)
                self.assertFalse(source.in_transaction, "derivation must release its own read snapshot")
                self.assertEqual(plan, migration.inspect_cut(source, project_id=self.fixture.project_id,
                    cut=outcome.project_commit, limits=LIMITS))
                self.assertEqual(exact_delta(derived), exact_delta(
                    migration.derive_delta(source, plan=plan, limits=LIMITS, cache=cache)))
                self.assertEqual(exact_delta(derived), exact_delta(expected))
                self.assertEqual(observations[-1]["phase"], "source_delta_ready")
                self.assertEqual(observations[-1]["work"], plan["work"])
                self.assertTrue(all(item["cut"] == outcome.project_commit for item in observations))
                plans.append(plan)
                deltas.append(derived)
            self.assertLessEqual(cache.bytes, cache.max_bytes)
            with self.assertRaises(migration.DeltaAdmissionError):
                migration.inspect_cut(source, project_id=self.fixture.project_id,
                    cut=beginning + 1, limits={**LIMITS, "projection_bytes": 1})
            with self.assertRaisesRegex(store.WorkspaceIntegrityError, "plan changed"):
                migration.derive_delta(source, plan={**plans[0], "delta_sha256": "0" * 64}, limits=LIMITS)
            with self.assertRaises(sqlite3.OperationalError):
                source.execute("UPDATE workspace_metadata SET current_project_commit=0")

        with self._candidate(paths):
            descriptor = self._normalize()["descriptor"]
            first_attempt = None
            for ordinal, (plan, delta) in enumerate(zip(plans, deltas)):
                with closing(self._open_native(paths)[0]) as target:
                    target.execute("BEGIN IMMEDIATE")
                    changed = migration.apply_cut(target, previous_descriptor=descriptor, delta=delta,
                        project_id=self.fixture.project_id, previous_cut=plan["cut"] - 1, target_cut=plan["cut"])
                    if ordinal == 0:
                        first_attempt = changed
                        target.execute("ROLLBACK")
                        native.bridge_for(target).call("rhx_abort")
                        target.execute("BEGIN IMMEDIATE")
                        changed = migration.apply_cut(target, previous_descriptor=descriptor, delta=delta,
                            project_id=self.fixture.project_id, previous_cut=plan["cut"] - 1, target_cut=plan["cut"])
                        self.assertEqual(changed, first_attempt)
                    target.execute("COMMIT")
                    descriptor = changed
            with closing(self._open_native(paths)[0]) as target:
                bridge = native.bridge_for(target)
                self.assertEqual(self._matches(bridge, descriptor, beginning, "strasse"),
                    [(self.context_id, self.source_context["revision"])])
                self.assertEqual(self._matches(bridge, descriptor, beginning + 1, "middle"),
                    [(self.context_id, self.source_context["revision"] + 1)])
                self.assertEqual(self._matches(bridge, descriptor, beginning + 2, "latest"),
                    [(self.context_id, self.source_context["revision"] + 2)])
                self.assertEqual(self._matches(bridge, descriptor, beginning + 4, "middle"), [])
                self.assertEqual(self._matches(bridge, descriptor, beginning + 4, "middle", "retained_history"),
                    [(self.context_id, self.source_context["revision"] + 1)])
                def evidence_matches(cut, query, scope="current_at_cut"):
                    index = native.NativeIndex(bridge, descriptor, source_cut=cut)
                    return sorted(row.key[2] for row in index.search_field(
                        directory_prefix=("lexical", self.fixture.project_id, self.fixture.mission_id,
                                          scope, "root", "evidence", "content"),
                        query=query, origin_commit_at_most=cut)
                        if row.key[:2] == ("evidence", evidence_id))
                self.assertEqual(evidence_matches(beginning + 5, "evidencemiddle"), [1])
                self.assertEqual(evidence_matches(beginning + 6, "evidencemiddle"), [])
                self.assertEqual(evidence_matches(beginning + 6, "evidencemiddle", "retained_history"), [1])
                self.assertEqual(evidence_matches(beginning + 6, "evidencelatest"), [2])
