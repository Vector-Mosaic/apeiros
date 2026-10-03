"""Focused ordinary-save diagnosis on disposable RH staging state.

Real facade, Store, CAS and index paths; no production data, provider, checkpoint,
full audit or growth population. Timings diagnose this fixture, not production's
historical latency. Importing helper modules does not discover their test suites.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, is_dataclass
from enum import Enum
from typing import Mapping
import cProfile
import hashlib
import sqlite3
import functools
import importlib.util
import json
from pathlib import Path
import sys
import time
import unittest
from unittest import mock


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
REPO_ROOT = Path(__file__).resolve().parents[5]
for location in (PACKAGE_ROOT, TEST_ROOT):
    if str(location) not in sys.path:
        sys.path.insert(0, str(location))

import test_mission_interface_direct as direct_fixture
import test_mission_retrieval as retrieval_fixture
import test_owner_content_index as index_fixture
import test_scientific_publication as publication_fixture
from research_core import context_revision, evidence_store, mission_interface
from research_core import owner_content_access, owner_content_capture, owner_content_index
from research_core import workspace_store
from research_core import json_support as json_module
from research_core.json_support import canonical_json_bytes
from research_core.mission_evidence import read_evidence_meaning, read_raw_capture_artifact
from research_core.operation_timing import capture_operation_timing
from research_core.owner_content_projection import PROFILE_SHA256, PROJECTION_FIELDS


def _legacy_json_compatible(value):
    """Frozen pre-fastpath normalizer, solely a matched measurement control."""
    if isinstance(value, Enum):
        return _legacy_json_compatible(value.value)
    if isinstance(value, Mapping):
        return {str(key): _legacy_json_compatible(item) for key, item in value.items()}
    if is_dataclass(value) and not isinstance(value, type):
        return _legacy_json_compatible(asdict(value))
    if isinstance(value, (list, tuple)):
        return [_legacy_json_compatible(item) for item in value]
    if isinstance(value, (set, frozenset)):
        normalized = [_legacy_json_compatible(item) for item in value]
        return sorted(normalized, key=lambda item: json.dumps(item,
            ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")))
    return value


def _profile_numeric(profiler):
    """Fixed source owners and numeric leaves accepted by staging collection."""
    owners = {
        "owner_content_pages.py": "pages",
        "owner_content_index.py": "index",
        "owner_content_storage.py": "storage",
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
            (owner_content_index.OwnerContentIndex, "retire_previous_root", "index_retirement"),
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
    setUpClass = classmethod(direct_fixture.DirectMissionInterfaceTests.setUpClass.__func__)
    setUp = direct_fixture.DirectMissionInterfaceTests.setUp
    _request = staticmethod(direct_fixture.DirectMissionInterfaceTests._request)
    _execute = direct_fixture.DirectMissionInterfaceTests._execute
    _authorize = direct_fixture.DirectMissionInterfaceTests._authorize
    _bind = direct_fixture.DirectMissionInterfaceTests._bind
    _start = retrieval_fixture.RootRetrievalTests._start
    _fail = retrieval_fixture.RootRetrievalTests._fail
    _successor = retrieval_fixture.RootRetrievalTests._successor
    _document = staticmethod(publication_fixture.ScientificPublicationTests._document)
    _treatment = staticmethod(publication_fixture.ScientificPublicationTests._treatment)
    _reference = publication_fixture.ScientificPublicationTests._reference
    _create = publication_fixture.ScientificPublicationTests._create
    _patch = publication_fixture.ScientificPublicationTests._patch
    _context = publication_fixture.ScientificPublicationTests._context

    @staticmethod
    def _text(label, byte_length):
        unit = f"{label}: finite synthetic source, assumptions and limitations remain explicit. "
        return (unit * (byte_length // len(unit) + 1))[:byte_length]

    def _capture_payload(self, name, kind, content):
        return {"binding": {"rootThreadId": self.goal_thread_id, "executiveEpochId": self.epoch},
                "observation": {"observationId": f"ordinary-save-cost:{name}", "materialKind": kind,
                    "content": content, "rootThreadId": self.goal_thread_id,
                    "parentThreadId": self.goal_thread_id, "childThreadId": "child:ordinary-save-cost"}}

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
        return {"binding": {"rootThreadId": self.goal_thread_id, "executiveEpochId": self.epoch},
                "request": self._request("interpret_material", semantic_input)}

    def _measured(self, bridge, action, payload, scale):
        spans = _Spans()
        profiler = cProfile.Profile()
        # Match ordinary production's default observer. Direct method spans
        # measure actual work, independently of optional best-effort telemetry.
        with profiler, capture_operation_timing() as owner_timings, spans.installed(), spans.span("owner_dispatch"):
            result = bridge._dispatch_host_bridge_attempt(
                workspace_root=str(self.store.paths.root), project_id="project.rh",
                mission_id="mission.1", action=action, payload=payload,
            )
        if action == "capture_native_material_observation":
            self.assertEqual(result["custody_status"], "store_cas_verified", result)
        else:
            self.assertEqual(result["status"], "completed", result)
        self.assertEqual(spans.rows["facade_open"]["calls"], 1)
        self.assertGreater(spans.rows["transaction"]["calls"], 0)
        stages = owner_timings.snapshot()
        # Exercise the actual production callsites as well as this fixture's
        # test-only profiler. Semantic success remains checked first above.
        for stage in ("transaction", "index_update", "page_retirement",
                      "index_event_preimages", "index_page_pack", "index_page_persist", "index_lifetime_edges"):
            self.assertGreater(stages[stage]["calls"], 0, stage)
            self.assertEqual(stages[stage]["failed_calls"], 0, stage)
        if action == "capture_native_material_observation":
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
        specification = importlib.util.spec_from_file_location(
            "rh_ordinary_save_cost_bridge", REPO_ROOT / "scripts/tools/rh_mission.py",
        )
        assert specification is not None and specification.loader is not None
        bridge = importlib.util.module_from_spec(specification)
        with mock.patch.dict(sys.modules, {specification.name: bridge}):
            specification.loader.exec_module(bridge)

        self.epoch = self._start()
        source_references = []
        for ordinal in range(4):
            capture = self.interface.capture_native_material_observation(
                self._capture_payload(f"source-{ordinal}", "output", self._text(f"source {ordinal}", 2048))["observation"],
                executive_epoch_id=self.epoch,
            )
            identity = f"ordinary-save-source-{ordinal}"
            result = self._execute("interpret_material", self._interpretation(identity, capture["material_id"]),
                                   executive_epoch_id=self.epoch)
            self.assertEqual(result["status"], "completed", result)
            evidence = read_evidence_meaning(self.store, evidence_id=identity)
            source_references.append({"kind": "evidence", "identity": identity,
                                      "revision": evidence.revision, "payload_sha256": evidence.payload_digest})
        treatments = {f"treatment_{ordinal}": self._treatment(
            self._text(f"treatment {ordinal}", 1024), sources=[{
                "reference": source_references[ordinal % 4], "selection": None,
                "roles": ["reliance"], "why": "Retain this exact qualified synthetic source.", "dependency": None,
            }]) for ordinal in range(8)}
        self._context([self._create("ordinary-save-science", self._document("ordinary-save-science", treatments))])
        original_context = context_revision.read_context_revision(self.store, context_id="ordinary-save-science")
        # Existing stopped scientific binding owner; no checkpoint/source snapshot.
        self._fail(self.epoch)
        mission, _ = self.interface._resolve_owner_selector({"id": "mission:mission.1"})
        self.interface.bind_scientific_context_from_owner(
            expected_mission_revision=mission["revision"], expected_mission_payload_sha256=mission["payload_sha256"],
            expected_canonical_authority_digest=self.store.read_metadata()["canonical_authority_digest"],
            context_id="ordinary-save-science", expected_context_revision=original_context.revision,
            expected_context_payload_sha256=original_context.payload_digest,
        )
        self.epoch = self._successor("ordinary-save-cost-measured")
        scale = {"setup_output_captures": 4, "setup_evidence_owners": 4,
                 "context_owners": 1, "context_treatments": 8, "context_source_edges": 8,
                 "distinct_context_source_references": 4, "setup_source_utf8_bytes": 8192,
                 "context_treatment_account_utf8_bytes_before": 8192}
        records = []
        measured_captures = {}
        for label, kind, size in (("assignment_capture", "assignment", 2048), ("output_capture", "output", 4096)):
            content = self._text(label, size)
            result, measurement = self._measured(bridge, "capture_native_material_observation",
                                                self._capture_payload(label, kind, content),
                                                {**scale, "new_capture_utf8_bytes": size})
            self.assertEqual(result["custody_status"], "store_cas_verified", result)
            measured_captures[kind] = result["material_id"]
            artifact = read_raw_capture_artifact(
                self.store, cas=self.cas, mission_id="mission.1",
                capture_id=result["material_id"].partition(":")[2], artifact_ordinal=0,
            )
            self.assertEqual(artifact.content_bytes, content.encode("utf-8"))
            records.append({label: measurement})

        ordinary = self._interpretation("ordinary-save-measured-evidence", measured_captures["output"])
        result, measurement = self._measured(bridge, "execute_semantic_operation",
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
        result, measurement = self._measured(bridge, "execute_semantic_operation", self._semantic_payload(paired),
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
        # Keep the existing four admitted measurement records. This is a
        # separate, bounded index comparison, not another research dispatch.
        comparison = self._index_batch_comparison()
        records[0]["index_batch_comparison"] = comparison
        if not comparison["batch"]["work"]["preimage_distinct_loads_exceed_cache_item_limit"]:
            # At most one fixed wider fixture, not a scale-search loop. Keep
            # the same text shape and page/cache settings; only population grows.
            records[0]["index_wider_comparison"] = self._index_batch_comparison(source_count=64)
        print("RH_ORDINARY_SAVE_COST=" + json.dumps({"measurements": records, "limits": [
            "Disposable synthetic fixture, not a replica or causal attribution of production latency.",
            "Fresh facade per dispatch; Python process startup, imports, Host queue and transport are excluded.",
            "Stage times include timing-wrapper overhead; inclusive stages overlap and must not be summed.",
            "Test-only cProfile adds call overhead; function elapsed times are not production CPU attribution or an uninstrumented speed claim.",
            "Index point/batch/legacy-normalizer/full-key-encoding comparisons use identical synthetic inputs and exact rollback resets; elapsed/CPU costs describe only this fixture.",
            "Test-only phase counters add overhead; cross-pass digest overlap counts repeated successful cold loads, while node calls also include warm validation.",
            "Packing outputs are candidate page summaries, not necessarily new persisted objects; nodes_written remains separate.",
            "A fixed 64-source comparison runs only if distinct preimage-loaded digests in the 12-source fixture do not exceed the unchanged cache item limit; no further widening or retained-corpus inference.",
            "Exclusive stages subtract immediate measured children; owner_dispatch exclusive is otherwise unclassified work.",
            "Transaction spans include owner work, not only SQLite COMMIT; direct return/replay/no-op counts describe their outcomes.",
            "The ordinary default observer is unchanged; timing collection does not depend on optional generic metric delivery.",
            "Setup and post-save semantic readback assertions are outside the measured dispatches; four dispatches run once each.",
            "No elapsed-time assertion, benchmark threshold, full audit, checkpoint, index rebuild or production mutation.",
        ]}, sort_keys=True), flush=True)

    def _index_batch_comparison(self, *, source_count=12):
        """Same input/root; isolate preimage batching and scalar normalization."""
        def source(ordinal, size):
            identity = f"context.index-cost.{ordinal}"
            unit = (f"Synthetic finite branch {ordinal}: preserve assumptions, counterexamples, "
                    "exact identities, Unicode Straße and independent source qualifications. ")
            text = (unit * (size // len(unit) + 1))[:size]
            document = {"account": text}
            fields = {variant: {field: text if field == "content" else identity if field == "id" else ""
                                for field in PROJECTION_FIELDS[variant]["context"]}
                      for variant in ("root", "delegated")}
            return owner_content_access.SourceProjection("project.rh", "mission.index-cost", "context",
                identity, 1, hashlib.sha256(canonical_json_bytes(document)).hexdigest(), ordinal + 1,
                document, fields, selected_at_commit=ordinal + 1)

        # Preserve the original addition byte-for-byte in the wider population,
        # and keep its owner absent from both baselines.
        sources = tuple(source(ordinal, 192) for ordinal in range(source_count + 1) if ordinal != 12)
        addition = source(12, 1842)
        delta = owner_content_access.OwnerContentDelta(added_current=(addition,), added_retained=(addition,))
        connection = sqlite3.connect(":memory:")
        try:
            connection.execute("CREATE TABLE owner_content_index_node (node_digest TEXT PRIMARY KEY,node_kind TEXT,node_json TEXT)")
            def view(descriptor=None):
                return owner_content_index.OwnerContentIndex(connection, PROFILE_SHA256, descriptor,
                    compressed_storage=True, current_root_storage=True)
            def rows():
                return connection.execute("SELECT node_digest,node_kind,node_json FROM owner_content_index_node ORDER BY node_digest").fetchall()
            connection.execute("BEGIN")
            original = view().bootstrap(tuple((selection, value) for value in sources
                for selection in ("retained_history", "current_at_cut")))
            connection.commit()
            original_rows = rows()
            measurements, results = {}, {}
            for mode in ("point", "batch_legacy_normalizer", "batch_full_key_encoding", "batch"):
                connection.execute("BEGIN")
                index = view(original)
                engine = index._engine
                original_many = engine._get_many
                original_edit, original_pack = engine._edit, engine._pack
                original_node, original_load = engine._node, engine.packed._load_record
                original_rebalance = engine._rebalance
                original_profile = engine._compact_profile
                event_scope = engine._scope("events")
                phase = "other"
                loads = {name: Counter() for name in ("event_preimages", "event_edit", "other")}
                node_calls = Counter()
                event_counts = {"preimage_calls": 0, "target_keys": 0, "edit_calls": 0, "changed_keys": 0}
                packing, packed_digests = {}, defaultdict(set)
                rebalance_depth = 0

                def role(scope):
                    if scope == engine._ROOT:
                        return "manifest"
                    if scope == ():
                        return "ordinary_directory"
                    for name in ("events", "current", "heads", "occurrences"):
                        if scope == engine._scope(name):
                            return name
                    if scope[:1] == ("occurrence-field-map",):
                        return "field_map"
                    if scope == engine._OVERFLOW:
                        return "overflow"
                    return "ordinary_postings"

                def load(digest, kind):
                    result = original_load(digest, kind)
                    loads[phase][digest] += 1
                    return result

                def node(root, scope, *, children=True):
                    node_calls[phase] += 1
                    return original_node(root, scope, children=children)

                def preimages(root, scope, keys):
                    nonlocal phase
                    outer = scope == event_scope and phase != "event_preimages"
                    previous = phase
                    if outer:
                        event_counts["preimage_calls"] += 1
                        event_counts["target_keys"] += len(keys)
                        phase = "event_preimages"
                    try:
                        if mode == "point":
                            return {key: engine._get(root, scope, key) for key in keys}
                        return original_many(root, scope, keys)
                    finally:
                        phase = previous

                def edit(root, scope, changes):
                    nonlocal phase
                    previous = phase
                    if scope == event_scope:
                        event_counts["edit_calls"] += 1
                        event_counts["changed_keys"] += len(changes)
                        phase = "event_edit"
                    try:
                        return original_edit(root, scope, changes)
                    finally:
                        phase = previous

                def pack(scope, kind, items):
                    # Ordinary _pack callers supply existing lists. Counting
                    # must not consume or replace the writer's input iterable.
                    count = len(items)
                    result = original_pack(scope, kind, items)
                    label = role(scope) + ("_leaf" if kind == "range-cell" else "_branch")
                    row = packing.setdefault(label, {"calls": 0, "input_rows": 0,
                        "output_page_summaries": 0, "rebalance_pack_calls": 0,
                        "rebalance_input_rows": 0, "rebalance_output_page_summaries": 0})
                    row["calls"] += 1
                    row["input_rows"] += count
                    row["output_page_summaries"] += len(result)
                    if rebalance_depth:
                        row["rebalance_pack_calls"] += 1
                        row["rebalance_input_rows"] += count
                        row["rebalance_output_page_summaries"] += len(result)
                    packed_digests[label].update(page["digest"] for page in result)
                    return result

                def rebalance(scope, pages):
                    nonlocal rebalance_depth
                    rebalance_depth += 1
                    try:
                        return original_rebalance(scope, pages)
                    finally:
                        rebalance_depth -= 1

                def row_profile(kind, item, *, previous_key_lengths=None):
                    if mode == "batch_full_key_encoding":
                        return index_fixture._full_key_compact_profile(engine, kind, item)
                    return original_profile(kind, item, previous_key_lengths=previous_key_lengths)

                profiler = cProfile.Profile()
                reads_before = index.node_reads
                normalizer = (_legacy_json_compatible if mode == "batch_legacy_normalizer"
                              else json_module.json_compatible)
                with ExitStack() as counters:
                    for owner, name, replacement in ((engine, "_get_many", preimages),
                            (engine, "_edit", edit), (engine, "_pack", pack),
                            (engine, "_node", node), (engine, "_rebalance", rebalance),
                            (engine, "_compact_profile", row_profile),
                            (engine.packed, "_load_record", load),
                            (json_module, "json_compatible", normalizer)):
                        counters.enter_context(mock.patch.object(owner, name, new=replacement))
                    wall, cpu = time.perf_counter(), time.process_time()
                    with profiler:
                        after = index.apply_delta(delta)
                    elapsed_wall, elapsed_cpu = time.perf_counter() - wall, time.process_time() - cpu
                shared = loads["event_preimages"].keys() & loads["event_edit"].keys()
                work = {"event_keys": event_counts,
                    "phases": {name: {"successful_page_loads": sum(counts.values()),
                        "distinct_loaded_digests": len(counts),
                        "repeated_page_loads": sum(counts.values()) - len(counts),
                        "node_calls": node_calls[name]} for name, counts in loads.items()},
                    "preimage_edit_shared_loaded_digests": len(shared),
                    "edit_loads_of_preimage_loaded_digests": sum(loads["event_edit"][key] for key in shared),
                    "packing": {name: {**counts, "distinct_candidate_output_digests": len(packed_digests[name])}
                                for name, counts in packing.items()},
                    "cache_items_limit": engine.cache_items_limit,
                    "cache_bytes_limit": engine.cache_bytes_limit,
                    "peak_cache_items": engine.peak_cache_items,
                    "peak_cache_bytes": engine.peak_cache_bytes,
                    "preimage_distinct_loads_exceed_cache_item_limit": int(
                        len(loads["event_preimages"]) > engine.cache_items_limit)}
                self.assertEqual(phase, "other")
                self.assertEqual(rebalance_depth, 0)
                self.assertEqual(event_counts["preimage_calls"], 1)
                self.assertEqual(event_counts["edit_calls"], 1)
                self.assertGreater(event_counts["target_keys"], 0)
                self.assertLessEqual(event_counts["changed_keys"], event_counts["target_keys"])
                self.assertEqual(sum(sum(counts.values()) for counts in loads.values()), index.node_reads - reads_before)
                self.assertEqual(sum(node_calls.values()), sum(entry.callcount for entry in profiler.getstats()
                    if entry.code is engine._node.__func__.__code__))
                profile = _profile_numeric(profiler)
                normalization = [entry for entry in profiler.getstats()
                                 if entry.code is normalizer.__code__]
                self.assertEqual(len(normalization), 1)
                measurements[mode] = {"wall_seconds": elapsed_wall, "cpu_seconds": elapsed_cpu,
                    "page_loads": index.node_reads - reads_before, "pages_written": index.nodes_written,
                    "node_visits": sum(entry.callcount for entry in profiler.getstats()
                        if entry.code is engine._node.__func__.__code__),
                    "normalization_calls": normalization[0].callcount,
                    "normalization_inclusive_seconds": normalization[0].totaltime,
                    "normalization_exclusive_seconds": normalization[0].inlinetime,
                    "canonical_json_calls": sum(entry.callcount for entry in profiler.getstats()
                        if entry.code is canonical_json_bytes.__code__),
                    "work": work,
                    "function_profile": profile}
                results[mode] = after, rows()
                self.assertNotIn(original["root"]["digest"], {row[0] for row in results[mode][1]})
                connection.rollback()
                self.assertEqual(rows(), original_rows)
            self.assertEqual(results["batch"], results["point"])
            self.assertEqual(results["batch"], results["batch_legacy_normalizer"])
            self.assertEqual(results["batch"], results["batch_full_key_encoding"])
            for name in ("page_loads", "pages_written", "node_visits", "normalization_calls"):
                self.assertEqual(measurements["batch"][name], measurements["batch_legacy_normalizer"][name])
            self.assertEqual(measurements["batch"]["work"], measurements["batch_legacy_normalizer"]["work"])
            for name in ("page_loads", "pages_written", "node_visits", "work"):
                self.assertEqual(measurements["batch"][name], measurements["batch_full_key_encoding"][name])
            self.assertLess(measurements["batch"]["canonical_json_calls"],
                            measurements["batch_full_key_encoding"]["canonical_json_calls"])
            self.assertLess(measurements["batch"]["node_visits"], measurements["point"]["node_visits"])
            return {**measurements, "existing_sources": len(sources),
                "new_content_utf8_bytes": len(addition.fields["root"]["content"].encode("utf-8")),
                "exact_root_and_rows_equal": 1, "rollback_preserved": 1, "obsolete_root_reclaimed": 1}
        finally:
            connection.close()
