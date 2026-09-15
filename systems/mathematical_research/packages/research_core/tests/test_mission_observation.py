from __future__ import annotations

import base64
import hashlib
import json
import sys
import tempfile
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
from research_core import mission_observation
from research_core.mission_evidence import CaptureScope
from research_core.mission_operation_contract import CHECKPOINT, RECORD_STRATEGY, mission_host_snapshot_schema
from research_core.research_model import deep_thaw
from research_core.workspace_store import RawCaptureArtifactUnavailableError, WorkspaceIntegrityError

REPO_ROOT = PACKAGE_ROOT.parents[3]
SCHEMA_PATH = REPO_ROOT / "systems/mathematical_research/contracts/schemas/mission_observation.v1.schema.json"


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
            schema = json.loads((REPO_ROOT / "systems/mathematical_research/contracts/mission_host_snapshot.v4.schema.json").read_text(encoding="utf-8"))
            # Artifact metadata may add $schema/$id; owner properties must match.
            authored = deep_thaw(mission_host_snapshot_schema())
            self.assertEqual({key: schema[key] for key in authored}, authored)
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
        document = json.loads(base64.b64decode(read["items"][0]["content_base64"]))
        self.assertEqual(document["source_navigation"]["items"][0]["exact_scope"], deep_thaw(scopes[0].exact_scope))
        self._source_evidence(epoch, first.evidence_id, sources=(scopes[1],), previous=first)
        before = deep_thaw(self.store.read_metadata())
        for ordinal, expected in ((0, binary), (1, text)):
            handle = document["source_navigation"]["items"][ordinal]["handle"]
            offset, pieces = 0, []
            while offset is not None:
                result = self._observe("exact_record", handle=handle, source_evidence=first_handle, source_ordinal=ordinal,
                                       source_binding=read["source_binding"], offset_bytes=offset, max_bytes=7)
                page = result["items"][0]
                chunk = base64.b64decode(page["content_base64"], validate=True)
                self.assertEqual(hashlib.sha256(chunk).hexdigest(), page["page_sha256"])
                self.assertEqual(page["sha256"], hashlib.sha256(expected).hexdigest())
                self.assertEqual(page["source_relation"]["exact_scope"], deep_thaw(scopes[ordinal].exact_scope))
                self.assertEqual(page["trust_class"], "untrusted_raw_material")
                pieces.append(chunk)
                offset = page["next_offset_bytes"]
            self.assertEqual(b"".join(pieces), expected)
        artifact = document["source_navigation"]["items"][0]["handle"]
        self.assertEqual(self._observe("exact_record", handle=artifact)["state"], "denied")
        self.assertEqual(self._observe("exact_record", handle=artifact, source_evidence=f"evidence:{first.evidence_id}@2", source_ordinal=0)["state"], "denied")
        for handle in ("session:private@1", "capture-annotation:private@1", f"capture:{capture.capture_id}"):
            self.assertEqual(self._observe("exact_record", handle=handle)["state"], "denied")
        with mock.patch.object(self.store, "read_raw_capture_artifact_bytes", side_effect=RawCaptureArtifactUnavailableError(
            capture_id=capture.capture_id, artifact_ordinal=1, disposition="quarantined")):
            unavailable = self._observe("exact_record", handle=artifact, source_evidence=first_handle, source_ordinal=0)
            self.assertEqual(unavailable["state"], "unavailable")
        with mock.patch.object(self.store, "read_raw_capture_artifact_bytes", side_effect=WorkspaceIntegrityError("fixture integrity failure")):
            with self.assertRaises(WorkspaceIntegrityError):
                self._observe("exact_record", handle=artifact, source_evidence=first_handle, source_ordinal=0)
        self.assertEqual(deep_thaw(self.store.read_metadata()), before)

    def test_output_catalog_scans_one_bounded_page_and_response_extent_is_explicit(self):
        epoch = self._authorize()
        self._bind(epoch)
        capture_id = retrieval_fixtures.RootRetrievalTests._capture(self, epoch, "observation-assignment", kind="assignment")
        output_id = retrieval_fixtures.RootRetrievalTests._capture(self, epoch, "observation-output")
        with mock.patch.object(self.store, "read_observation_capture_page", wraps=self.store.read_observation_capture_page) as pages:
            first = self._observe("catalog", collection="latest_outputs", page_size=1)
            self.assertEqual(pages.call_count, 1)
            self.assertEqual(first["completeness"], "page")
            self.assertEqual(first["coverage"]["ordering"], "ascending_capture_identity")
            self.assertEqual(first["state"], "empty" if capture_id < output_id else "present")
            second = self._observe("catalog", collection="latest_outputs", page_size=1,
                                   source_binding=first["source_binding"], cursor=first["next_cursor"])
            rows = first["items"] + second["items"]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["value"]["handle"], output_id)
            self.assertIsNone(second["next_cursor"])
            self.assertEqual(pages.call_count, 2)
        with mock.patch.object(mission_observation, "_current", return_value={"oversized": "x" * (1024 * 1024)}):
            result = self._observe("current_decision")
            self.assertEqual(result["reason"], "observation_response_extent_exceeded")
            self.assertEqual(result["items"], [])


class MissionObservationMigrationTests(unittest.TestCase):
    def test_migrated_root5_decisions_and_exact_evidence_sources_use_authenticated_index(self):
        from contextlib import ExitStack

        from research_core import workspace_store as store_module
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
        from test_workspace_schema11_migration import Schema11MigrationTests

        # The established BackupSet fixture supplies its required persisted
        # closure. The ordinary scientific records exercised below are distinct
        # from that reserved recovery/A1 material and predate both migrations.
        migration = Schema11MigrationTests(methodName="runTest")
        self.addCleanup(migration.doCleanups)
        source = migration._fixture(retained_root5=True)
        self.fixture = source
        old_strategy = source.store.get_head(store_module.TypedWorkspaceId(
            store_module.IdentityKind.STRATEGY, "strategy.recovery",
        ))
        self.assertIsNotNone(old_strategy)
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
        indexed = migration._migrate(root6, target=11, label="observation-indexed-root6")
        self.assertEqual(indexed.manifest.store.schema_version, 11)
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
        self.assertEqual(before["schema_version"], 11)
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
        epoch = fixture._authorize()
        fixture._bind(epoch)
        capture_handle = retrieval_fixtures.RootRetrievalTests._capture(fixture, epoch, "fixed-producer-source")
        capture_id = capture_handle.removeprefix("capture:")
        evidence = fixture._source_evidence(epoch, "evidence.observer-boundary-fixture", sources=(
            CaptureScope(capture_id, 0, {"description": "Exact synthetic boundary fixture; no RH claim."}),
        ))
        evidence_handle = f"evidence:{evidence.evidence_id}@1"
        fixture._bind_independent_scientific_context(epoch)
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


if __name__ == "__main__":
    unittest.main()
