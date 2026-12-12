"""Focused ordinary-save diagnosis on disposable RH staging state.

Fresh BSD participant facade, Store, CAS and index paths on synthetic inputs.
No production data, provider or checkpoint.
The four dispatches measure native Store writes and check their scientific readback.
Importing helper modules does not discover their test suites.
"""
from __future__ import annotations

from collections import defaultdict
from contextlib import ExitStack, contextmanager
import cProfile
import functools
import json
import os
from pathlib import Path
import sys
import time
import unittest
from unittest import mock


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for location in (PACKAGE_ROOT, TEST_ROOT):
    if str(location) not in sys.path:
        sys.path.insert(0, str(location))

import test_bsd_mission_genesis_cli as genesis
import test_scientific_publication as publication_fixture
from research_core import context_revision, evidence_store, mission_interface
from research_core import owner_content_access, owner_content_capture, native_store
from research_core import release_native_runtime, workspace_store
from research_core.json_support import canonical_json_bytes
from research_core.mission_evidence import read_evidence_meaning, read_raw_capture_artifact
from research_core.mission_operation_contract import MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION
from research_core.operation_timing import capture_operation_timing


def _profile_numeric(profiler):
    """Fixed source owners and numeric leaves accepted by staging collection."""
    owners = {
        "native_store.py": "native",
        "owner_content_access.py": "projection",
        "json_support.py": "json",
        "encoder.py": "json_encoder",
        "decoder.py": "json_decoder",
    }
    result = {}
    for entry in profiler.getstats():
        code = entry.code
        if isinstance(code, str) or Path(code.co_filename).name not in owners:
            continue
        name = code.co_name.strip("_")
        # Ignore comprehensions/lambdas rather than inventing labels for them.
        if not name or not name.isascii() or not all(char.isalnum() or char == "_" for char in name):
            continue
        label = f"{owners[Path(code.co_filename).name]}_{name.lower()}_l{code.co_firstlineno}"
        result[label] = {"calls": entry.callcount, "recursive_calls": entry.reccallcount,
            "elapsed_exclusive_seconds": round(entry.inlinetime, 9),
            "elapsed_inclusive_seconds": round(entry.totaltime, 9)}
    hot = sorted(result, key=lambda key: result[key]["elapsed_exclusive_seconds"], reverse=True)[:20]
    paths = sorted(result, key=lambda key: result[key]["elapsed_inclusive_seconds"], reverse=True)[:20]
    return {key: result[key] for key in dict.fromkeys(hot + paths)}


class _Spans:
    """Test-only nesting: exclusive time subtracts immediate measured children."""

    def __init__(self):
        self.rows = defaultdict(lambda: {
            "calls": 0, "wall_inclusive_seconds": 0.0, "wall_exclusive_seconds": 0.0,
            "cpu_inclusive_seconds": 0.0, "cpu_exclusive_seconds": 0.0,
        })
        self.stack = []

    @contextmanager
    def span(self, label):
        row = self.rows[label]
        frame = [0.0, 0.0]
        self.stack.append(frame)
        wall, cpu = time.perf_counter(), time.process_time()
        try:
            yield
        finally:
            elapsed_wall = time.perf_counter() - wall
            elapsed_cpu = time.process_time() - cpu
            self.stack.pop()
            row["calls"] += 1
            row["wall_inclusive_seconds"] += elapsed_wall
            row["cpu_inclusive_seconds"] += elapsed_cpu
            row["wall_exclusive_seconds"] += max(0.0, elapsed_wall - frame[0])
            row["cpu_exclusive_seconds"] += max(0.0, elapsed_cpu - frame[1])
            if self.stack:
                self.stack[-1][0] += elapsed_wall
                self.stack[-1][1] += elapsed_cpu

    def wrap(self, label, original):
        @functools.wraps(original)
        def observed(*args, **kwargs):
            with self.span(label):
                result = original(*args, **kwargs)
                if label == "transaction":
                    row = self.rows[label]
                    row["returned_calls"] = row.get("returned_calls", 0) + 1
                    row["replayed_returns"] = row.get("replayed_returns", 0) + int(result.replayed)
                    row["semantic_noop_returns"] = row.get("semantic_noop_returns", 0) + int(
                        result.result.get("semantic_noop") is True
                    )
                return result
        return observed

    @contextmanager
    def installed(self):
        boundaries = (
            (evidence_store.EvidenceCAS, "ingest_bytes", "cas_ingest"),
            (evidence_store.EvidenceCAS, "verify_record", "cas_verify"),
            (evidence_store.EvidenceCAS, "_read_verified_record_bytes", "cas_read"),
            (workspace_store.WorkspaceStore, "_apply_successor_storage_transaction_authoritative", "transaction"),
            (workspace_store.WorkspaceStore, "_verify_current_boundary", "current_boundary"),
            (workspace_store, "_validate_scientific_publication_transaction", "publication_validation"),
            (workspace_store, "_validate_interpreted_evidence_inputs", "evidence_validation"),
            (workspace_store, "_scientific_exact_source", "exact_scientific_source"),
            (context_revision, "prepare_scientific_context_update_for_scope", "context_preparation"),
            (owner_content_access, "prepare_owner_content_delta", "index_projection"),
            (owner_content_capture, "capture_projection_changes", "capture_projection"),
            (owner_content_access, "apply_owner_content_delta", "index_update"),
            (native_store.NativeIndex, "retire_previous_root", "index_retirement"),
            (workspace_store.WorkspaceStore, "read_scientific_publication_result", "publication_readback"),
            (workspace_store.WorkspaceStore, "read_raw_capture", "capture_readback"),
            (workspace_store.WorkspaceStore, "read_verified_evidence_revision", "evidence_readback"),
        )
        with ExitStack() as patches:
            def expose_owner_failure(_operation, error):
                # The staging finding retains exception type and source location,
                # not semantic error messages. Preserve the original failing
                # owner frame instead of hiding it behind the result assertion.
                # Successful dispatches never enter this error-only boundary.
                raise error

            patches.enter_context(mock.patch.object(
                mission_interface, "_semantic_owner_failure_code", expose_owner_failure,
            ))
            facade = mission_interface.MissionInterface
            original_open = facade.__dict__["open"].__func__
            patches.enter_context(mock.patch.object(
                facade, "open", classmethod(self.wrap("facade_open", original_open)),
            ))
            for owner, method, label in boundaries:
                patches.enter_context(mock.patch.object(owner, method, self.wrap(label, getattr(owner, method))))
            patches.enter_context(mock.patch.object(
                workspace_store.WorkspaceStore, "verify_integrity",
                side_effect=AssertionError("ordinary save unexpectedly invoked full Store audit"),
            ))
            yield
        assert not self.stack

    def summary(self):
        return {label: {key: round(value, 9) if isinstance(value, float) else value
                        for key, value in row.items()}
                for label, row in sorted(self.rows.items())}


class OrdinarySaveCostDiagnosticsTests(unittest.TestCase):
    # Borrow helpers, never inherit or load another class's tests.
    run_genesis = genesis.BSDMissionGenesisCliTests.run_genesis
    open_organization = genesis.BSDMissionGenesisCliTests.open_organization
    _treatment = staticmethod(publication_fixture.ScientificPublicationTests._treatment)
    _reference = publication_fixture.ScientificPublicationTests._reference
    _patch = publication_fixture.ScientificPublicationTests._patch

    def setUp(self):
        genesis.BSDMissionGenesisCliTests.setUp(self)
        library = os.environ.get("RH_NATIVE_INDEX_LIBRARY")
        self.release_root = Path(library).resolve().parents[1] if library else genesis.REPO_ROOT
        self.enterContext(release_native_runtime.release_native_environment(self.release_root))
        self.interface, organization = self.open_organization()
        self.store, self.cas = self.interface._store, self.interface._cas
        self.mission_id = genesis.TOOL.BSD_MISSION_ID

        # Bind the synthetic Context before any participant executes. The fresh
        # Store uses the admitted writer and its own current native witness.
        metadata = self.store.read_metadata()
        self.assertEqual(metadata["schema_version"], 13)
        mission = self.store.get_head(genesis.TOOL.TypedWorkspaceId(genesis.TOOL.IdentityKind.MISSION, self.mission_id))
        cut = {"project_commit": metadata["current_project_commit"], **{
            key: metadata[key] for key in ("current_root_digest", "transition_head_digest", "canonical_authority_digest")}}
        self.store.release_writer(organization.lease, expected_project_commit=cut["project_commit"],
                                  expected_root_digest=cut["current_root_digest"],
                                  expected_canonical_authority_digest=cut["canonical_authority_digest"])
        document = publication_fixture.ScientificPublicationTests._document("ordinary-save-science")
        document.update(project_id=self.store.project_id, mission_id=self.mission_id,
                        restrictions=["Synthetic fixture only."])
        self.interface.initialize_scientific_context_from_owner(
            expected_mission_revision=mission.reference.revision, expected_mission_payload_sha256=mission.payload_digest,
            expected_canonical_authority_digest=cut["canonical_authority_digest"], expected_store_cut=cut,
            context_document=document,
        )
        self.interface.admit_participant_runtime()
        organization.lease = self.interface._writer_lease()
        self.binding = organization.bootstrap()

    @staticmethod
    def _text(label, byte_length):
        unit = f"{label}: finite synthetic source, assumptions and limitations remain explicit. "
        return (unit * (byte_length // len(unit) + 1))[:byte_length]

    def _capture_payload(self, name, kind, content):
        thread = self.binding["native_thread_id"]
        return {"binding": self.binding,
                "observation": {"observation_id": f"ordinary-save-cost:{name}", "material_kind": kind,
                    "content": content, "native_lineage": {"root_thread_id": thread,
                    "parent_thread_id": thread, "child_thread_id": "child:ordinary-save-cost"}}}

    def _interpretation(self, identity, material):
        return {"evidence_id": f"evidence:{identity}", "capture_scopes": [{
                    "captured_material_id": material, "artifact_ordinal": 0,
                    "exact_scope": "Complete synthetic source; no research conclusion.",
                    "coverage": "complete_artifact"}],
                "interpretation": "The finite synthetic source preserves its stated qualifications.",
                "scope": "This diagnostic fixture only.", "strength": "source",
                "limitations": ["No mathematical proof or production performance claim."],
                "significance": "Retain the qualified source for the next synthetic step."}

    def _semantic_payload(self, semantic_input):
        return {"binding": self.binding, "operation_id": "ordinary-save-cost:" + semantic_input["evidence_id"],
                "request": {"schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
                            "operation": "interpret_material", "input": semantic_input}}

    def _measured(self, bridge, action, payload, scale):
        spans = _Spans()
        profiler = cProfile.Profile()
        # The bridge admits the native runtime once per invocation. Reset that
        # scope before timing so no measured call borrows setup's verified bytes.
        with (release_native_runtime.release_native_environment(self.release_root),
              profiler, capture_operation_timing() as owner_timings, spans.installed(), spans.span("owner_dispatch")):
            result = bridge._dispatch_host_bridge_attempt(
                workspace_root=str(self.store.paths.root), project_id=self.store.project_id,
                mission_id=self.mission_id, action=action, payload=payload,
            )
        if action == "capture_participant_material_observation":
            self.assertEqual(result["custody_status"], "store_cas_verified", result)
        else:
            self.assertEqual(result["status"], "completed", result)
        self.assertEqual(spans.rows["facade_open"]["calls"], 1)
        self.assertGreater(spans.rows["transaction"]["calls"], 0)
        stages = owner_timings.snapshot()
        # Exercise the actual production callsites as well as this fixture's
        # test-only profiler. Semantic success remains checked first above.
        for stage in ("transaction", "native_apply", "native_finalize"):
            self.assertGreater(stages[stage]["calls"], 0, stage)
            self.assertEqual(stages[stage]["failed_calls"], 0, stage)
        if action == "capture_participant_material_observation":
            self.assertGreater(stages["capture_cas"]["calls"], 0)
        if scale.get("changed_treatments"):
            self.assertGreater(stages["context_prepare"]["calls"], 0)
            self.assertGreater(stages["scientific_validation"]["calls"], 0)
        # Every measured interval belongs to exactly one exclusive span, including
        # unclassified dispatch time. Inclusive spans are deliberately overlapping.
        for clock in ("wall", "cpu"):
            total = spans.rows["owner_dispatch"][f"{clock}_inclusive_seconds"]
            exclusive = sum(row[f"{clock}_exclusive_seconds"] for row in spans.rows.values())
            self.assertAlmostEqual(total, exclusive, places=6)
        return result, {"fixture": scale, "spans": spans.summary(),
                        "function_profile": _profile_numeric(profiler),
                        "owner_stage_timings": stages,
                        "request_utf8_bytes": len(canonical_json_bytes(payload))}

    def test_fresh_bridge_ordinary_save_stage_costs(self):
        bridge = genesis.TOOL
        source_references = []
        for ordinal in range(4):
            capture = self.interface.capture_participant_material_observation(
                **self._capture_payload(f"source-{ordinal}", "output", self._text(f"source {ordinal}", 2048)),
            )
            identity = f"ordinary-save-source-{ordinal}"
            result = self.interface.execute_participant_semantic_operation(
                **self._semantic_payload(self._interpretation(identity, capture["material_id"])))
            self.assertEqual(result["status"], "completed", result)
            evidence = read_evidence_meaning(self.store, evidence_id=identity)
            source_references.append({"kind": "evidence", "identity": identity,
                                      "revision": evidence.revision, "payload_sha256": evidence.payload_digest})
        treatments = {f"treatment_{ordinal}": self._treatment(
            self._text(f"treatment {ordinal}", 1024), sources=[{
                "reference": source_references[ordinal % 4], "selection": None,
                "roles": ["reliance"], "why": "Retain this exact qualified synthetic source.", "dependency": None,
            }]) for ordinal in range(8)}
        prepared = self.interface.execute_participant_semantic_operation({
            "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION, "operation": "record_context",
            "input": {"mode": "scientific", "updates": [self._patch("ordinary-save-science", insert=treatments)],
                      "exposure_required": []},
        }, binding=self.binding, operation_id="ordinary-save-cost:setup")
        self.assertEqual(prepared["status"], "completed", prepared)
        original_context = context_revision.read_context_revision(self.store, context_id="ordinary-save-science")
        scale = {"setup_output_captures": 4, "setup_evidence_owners": 4,
                 "context_owners": 1, "context_treatments": 8, "context_source_edges": 8,
                 "distinct_context_source_references": 4, "setup_source_utf8_bytes": 8192,
                 "context_treatment_account_utf8_bytes_before": 8192}
        records = []
        measured_captures = {}
        for label, kind, size in (("assignment_capture", "assignment", 2048), ("output_capture", "output", 4096)):
            content = self._text(label, size)
            result, measurement = self._measured(bridge, "capture_participant_material_observation",
                                                self._capture_payload(label, kind, content),
                                                {**scale, "new_capture_utf8_bytes": size})
            self.assertEqual(result["custody_status"], "store_cas_verified", result)
            measured_captures[kind] = result["material_id"]
            artifact = read_raw_capture_artifact(
                self.store, cas=self.cas, mission_id=self.mission_id,
                capture_id=result["material_id"].partition(":")[2], artifact_ordinal=0,
            )
            self.assertEqual(artifact.content_bytes, content.encode("utf-8"))
            records.append({label: measurement})

        ordinary = self._interpretation("ordinary-save-measured-evidence", measured_captures["output"])
        result, measurement = self._measured(bridge, "execute_participant_semantic_operation",
                                            self._semantic_payload(ordinary), scale)
        self.assertEqual(result["status"], "completed", result)
        ordinary_evidence = read_evidence_meaning(self.store, evidence_id="ordinary-save-measured-evidence")
        self.assertEqual(ordinary_evidence.revision, 1)
        self.assertEqual(ordinary_evidence.evidence.subject["statement"], ordinary["interpretation"])
        self.assertEqual(ordinary_evidence.evidence.exact_scope, ordinary["scope"])
        self.assertEqual(ordinary_evidence.evidence.limitations, tuple(ordinary["limitations"]))
        records.append({"evidence_only": measurement})

        paired = self._interpretation("ordinary-save-paired-evidence", measured_captures["output"])
        paired["expected_head"] = None
        paired["scientific_continuation"] = {"updates": [self._patch("ordinary-save-science", replace={
            "treatment_0": self._treatment("The new synthetic Evidence refines only this treatment.", sources=[{
                "reference": {"source": "this_evidence"}, "selection": None, "roles": ["recognition"],
                "why": "This exact Evidence supports the qualified continuation.", "dependency": None,
            }]),
        })], "exposure_required": [{"context_id": "ordinary-save-science", "treatment_id": "treatment_0"}]}
        result, measurement = self._measured(bridge, "execute_participant_semantic_operation", self._semantic_payload(paired),
                                            {**scale, "changed_treatments": 1, "unchanged_treatments": 7})
        self.assertEqual(result["status"], "completed", result)
        updated = context_revision.read_context_revision(self.store, context_id="ordinary-save-science")
        self.assertEqual(updated.revision, original_context.revision + 1)
        for identity in treatments:
            if identity != "treatment_0":
                self.assertEqual(updated.record.document["treatments"][identity], original_context.record.document["treatments"][identity])
        evidence = read_evidence_meaning(self.store, evidence_id="ordinary-save-paired-evidence")
        self.assertEqual(evidence.revision, 1)
        self.assertEqual(evidence.evidence.subject["statement"], paired["interpretation"])
        self.assertEqual(evidence.evidence.exact_scope, paired["scope"])
        self.assertEqual(evidence.evidence.limitations, tuple(paired["limitations"]))
        self.assertEqual(updated.record.document["treatments"]["treatment_0"]["sources"][0]["reference"],
                         {"kind": "evidence", "identity": evidence.evidence_id,
                          "revision": evidence.revision, "payload_sha256": evidence.payload_digest})
        measurement["fixture"]["context_treatment_account_utf8_bytes_after"] = (
            7 * 1024 + len(updated.record.document["treatments"]["treatment_0"]["account"].encode("utf-8"))
        )
        records.append({"paired_evidence_context": measurement})
        print("RH_ORDINARY_SAVE_COST=" + json.dumps({"measurements": records, "limits": [
            "Disposable synthetic fixture, not a replica or causal attribution of production latency.",
            "Each dispatch opens a fresh facade within its own native runtime admission.",
            "Python startup, imports, runtime scope entry, Host queue and transport are excluded.",
            "Stage times include timing-wrapper overhead; inclusive stages overlap and must not be summed.",
            "Test-only cProfile adds call overhead; function elapsed times are not production CPU attribution or an uninstrumented speed claim.",
            "Exclusive stages subtract immediate measured children; owner_dispatch exclusive is otherwise unclassified work.",
            "Transaction spans include owner work, not only SQLite COMMIT; direct return/replay/no-op counts describe their outcomes.",
            "The ordinary default observer is unchanged; timing collection does not depend on optional generic metric delivery.",
            "Setup and post-save semantic readback assertions are outside the measured dispatches; four dispatches run once each.",
            "No elapsed-time assertion, benchmark threshold, full audit, checkpoint, index rebuild or production mutation.",
        ]}, sort_keys=True), flush=True)
