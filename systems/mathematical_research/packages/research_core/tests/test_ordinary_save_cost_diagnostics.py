"""Focused ordinary-save diagnosis on disposable RH staging state.

Real facade, Store, CAS and index paths; no production data, provider or checkpoint.
The selectable index matrix uses bounded synthetic populations and source/graph
oracles outside measured updates. Timings do not establish production latency.
Importing helper modules does not discover their test suites.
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
from research_core.owner_content_storage import page_reference_count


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


class _IndexSaveProbe:
    """Test-local attribution; never changes a writer input or cache decision."""

    def __init__(self, engine):
        self.engine = engine
        self.phase, self.role, self.encoding_site = "update", "other", "other"
        self.profile_value = None
        self.last_membership = None
        self.last_lifetime = None
        self.event_fusion_used = False
        self.counts = defaultdict(Counter)
        self.loads = defaultdict(Counter)
        self.encoding = defaultdict(Counter)
        self.spans = _Spans()

    def tree_role(self, scope):
        if scope == self.engine._ROOT:
            return "manifest"
        if scope == ():
            return "ordinary_directory"
        for name in ("events", "current", "heads", "occurrences"):
            if scope == self.engine._scope(name):
                return name
        return "field_map" if scope[:1] == ("occurrence-field-map",) else "other"

    @contextmanager
    def state(self, **changes):
        previous = {name: getattr(self, name) for name in changes}
        for name, value in changes.items():
            setattr(self, name, value)
        try:
            yield
        finally:
            for name, value in previous.items():
                setattr(self, name, value)

    @staticmethod
    def membership(value):
        # Classify ONLY this closed builtin shape; arbitrary domain mappings
        # are not equivalent merely because Python mapping equality says so.
        if type(value) is dict and set(value) == {"inline"}:
            inner = value["inline"]
            if type(inner) is dict and set(inner) == {"present"} and type(inner["present"]) is bool:
                return int(inner["present"])
        return None

    @contextmanager
    def installed(self):
        engine, packed = self.engine, self.engine.packed
        original = {name: getattr(engine, name) for name in (
            "_get_many", "_edit", "_replace_event_targets", "_node", "_pack", "_compact_profile", "_compact_payload",
            "_write", "_mutate_leaf_entries", "replace_live_root", "_object_references",
            "prepare_lifetime_reuse", "_lifetime_references")}
        load, lifetime, stored_bytes = packed._load_record, packed._lifetime_row, packed._stored_bytes
        encode = index_fixture.pages_module.canonical_json_bytes
        native_encode = index_fixture.pages_module._native_json_bytes
        normalize = index_fixture.pages_module.json_compatible

        def many(root, scope, keys):
            outer = scope == engine._scope("events") and self.phase != "event_preimages"
            if not outer:
                return original["_get_many"](root, scope, keys)
            self.counts["event_keys"]["target_keys"] += len(keys)
            with self.state(phase="event_preimages"), self.spans.span("event_preimages"):
                return original["_get_many"](root, scope, keys)

        def edit(root, scope, changes):
            role = self.tree_role(scope)
            self.counts[role]["submitted_changes"] += len(changes)
            if role == "events":
                self.counts["event_keys"]["changed_keys"] += len(changes)
            with self.state(phase="event_edit" if role == "events" else self.phase, role=role):
                return original["_edit"](root, scope, changes)

        def event_targets(root, targets):
            # The fused interval contains reads AND edits; do not relabel it
            # as the former pure preimage pass. The owner timing records just
            # branch/leaf authentication under index_event_preimages.
            self.event_fusion_used = True
            with self.state(phase="event_fusion", role="events"):
                return original["_replace_event_targets"](root, targets)

        def node(root, scope, *, children=True):
            self.counts[self.phase]["node_calls"] += 1
            return original["_node"](root, scope, children=children)

        def loaded(digest, kind):
            result = load(digest, kind)
            self.loads[self.phase][digest] += 1
            self.counts[self.phase]["authenticated_bytes"] += result[1]
            return result

        def decoded(value):
            result = stored_bytes(value)
            self.counts[self.phase]["decoded_bytes"] += len(result)
            self.counts[self.phase]["decode_calls"] += 1
            return result

        def lifetime_row(digest):
            result = lifetime(digest)
            self.last_lifetime = (digest, page_reference_count(result[1]))
            self.counts["lifetime"]["row_acquisitions"] += 1
            return result

        def references(digest, kind):
            # Admission derives edges before any mutable count is acquired;
            # zero-crossing traversal can later reuse those exact byte facts.
            # Do not mistake earlier derivation for an activation or release.
            assert self.phase in ("lifetime_prepare", "lifetime_activate", "lifetime_release")
            self.counts[self.phase]["edge_derivations"] += 1
            result = original["_object_references"](digest, kind)
            self.counts[self.phase]["derived_outgoing_edges"] += len(result)
            return result

        def lifetime_references(digest, kind, stored):
            assert self.last_lifetime is not None and self.last_lifetime[0] == digest
            direction = "lifetime_activate" if self.last_lifetime[1] == 0 else "lifetime_release"
            # In this ordinary update, only zero-count activation and count-one
            # release visit edges. A shared live reference changes its count only.
            assert self.last_lifetime[1] in (0, 1)
            assert page_reference_count(stored) == self.last_lifetime[1]
            self.counts[direction]["edge_visits"] += 1
            before = self.counts[direction]["edge_derivations"]
            with self.state(phase=direction), self.spans.span(direction):
                result = original["_lifetime_references"](digest, kind, stored)
            derived = self.counts[direction]["edge_derivations"] - before
            assert derived in (0, 1)
            self.counts[direction]["reused_edge_visits"] += int(derived == 0)
            self.counts[direction]["outgoing_edges"] += len(result)
            return result

        def prepare_lifetime_reuse():
            with self.state(phase="lifetime_prepare"), self.spans.span("lifetime_prepare"):
                return original["prepare_lifetime_reuse"]()

        def retired(old, new):
            with self.state(phase="lifetime"), self.spans.span("lifetime"):
                return original["replace_live_root"](old, new)

        def mutate(entries, changes):
            if self.phase == "event_fusion" and self.role == "events":
                self.counts["events"]["submitted_changes"] += len(changes)
                self.counts["event_keys"]["changed_keys"] += len(changes)
            result = original["_mutate_leaf_entries"](entries, changes)
            # These fixtures contain builtin source-derived JSON. Comparison
            # is diagnostic only and cannot influence the writer's result.
            before = {tuple(item["key"]): item["value"] for item in entries}
            after = {tuple(item["key"]): item["value"] for item in result}
            changed = {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
            row = self.counts[self.role + "_mutated_leaves"]
            row["calls"] += 1
            row["input_rows"] += len(entries)
            row["changed_existing_rows"] += len(changed & before.keys())
            row["unchanged_existing_rows"] += len(before.keys() - changed)
            row["added_rows"] += len(after.keys() - before.keys())
            row["same_contents_calls"] += int(not changed)
            return result

        def pack(scope, kind, items):
            role = self.tree_role(scope) + ("_leaf" if kind == "range-cell" else "_branch")
            row = self.counts[role]
            row["pack_calls"] += 1
            row["packed_input_rows"] += len(items)
            with self.state(role=role, last_membership=None), self.spans.span("pack"):
                result = original["_pack"](scope, kind, items)
            row["candidate_output_pages"] += len(result)
            return result

        def profile(kind, item, *, previous_key_lengths=None, membership_lengths=None):
            with self.state(encoding_site="row_profile", profile_value=item.get("value")):
                return original["_compact_profile"](kind, item, previous_key_lengths=previous_key_lengths,
                                                     membership_lengths=membership_lengths)

        def payload(kind, items, *, prepared=None):
            with self.state(encoding_site="final_payload"):
                return original["_compact_payload"](kind, items, prepared=prepared)

        def write(kind, references=(), **payload):
            with self.state(encoding_site="full_body"):
                return original["_write"](kind, references, **payload)

        def encoded(value, *, encoder=encode):
            site = self.encoding_site
            if site == "row_profile":
                site = "leaf_value_width" if value is self.profile_value else "key_or_child_width"
            row = self.encoding[self.role + "_" + site]
            started = time.perf_counter()
            result = encoder(value)
            row["wall_seconds"] += time.perf_counter() - started
            row["calls"] += 1
            row["encoded_bytes"] += len(result)
            if site == "leaf_value_width":
                member = self.membership(value)
                if member is not None:
                    row["closed_membership_calls"] += 1
                    row["same_previous_membership"] += int(member == self.last_membership)
                self.last_membership = member
            return result

        def native_encoded(value):
            if self.encoding_site not in {"final_payload", "full_body"}:
                return native_encode(value)
            return encoded(value, encoder=native_encode)

        def normalized(value):
            row = self.encoding[self.role + "_" + self.encoding_site + "_normalization"]
            started = time.perf_counter()
            result = normalize(value)
            row["wall_seconds"] += time.perf_counter() - started
            row["calls"] += 1
            return result

        replacements = {"_get_many": many, "_edit": edit, "_replace_event_targets": event_targets,
            "_node": node, "_pack": pack,
            "_compact_profile": profile, "_compact_payload": payload, "_write": write,
            "_mutate_leaf_entries": mutate, "replace_live_root": retired, "_object_references": references,
            "prepare_lifetime_reuse": prepare_lifetime_reuse, "_lifetime_references": lifetime_references}
        with ExitStack() as patches:
            for name, replacement in replacements.items():
                patches.enter_context(mock.patch.object(engine, name, new=replacement))
            for name, replacement in (("_load_record", loaded), ("_lifetime_row", lifetime_row), ("_stored_bytes", decoded)):
                patches.enter_context(mock.patch.object(packed, name, new=replacement))
            patches.enter_context(mock.patch.object(index_fixture.pages_module, "canonical_json_bytes", new=encoded))
            patches.enter_context(mock.patch.object(index_fixture.pages_module, "_native_json_bytes", new=native_encoded))
            patches.enter_context(mock.patch.object(index_fixture.pages_module, "json_compatible", new=normalized))
            yield

    def summary(self):
        result = {"counts": {name: dict(row) for name, row in self.counts.items()},
            "encoding": {name: dict(row) for name, row in self.encoding.items()},
            "loads": {name: {"calls": sum(row.values()), "unique_digests": len(row),
                              "repeat_calls": sum(row.values()) - len(row)} for name, row in self.loads.items()},
            "event_fusion_used": int(self.event_fusion_used),
            "spans": self.spans.summary()}
        if not self.event_fusion_used:
            shared = self.loads["event_preimages"].keys() & self.loads["event_edit"].keys()
            result["event_edit_reloads"] = sum(self.loads["event_edit"][digest] for digest in shared)
        return result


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

                def row_profile(kind, item, *, previous_key_lengths=None, membership_lengths=None):
                    if mode == "batch_full_key_encoding":
                        return index_fixture._full_key_compact_profile(engine, kind, item)
                    return original_profile(kind, item, previous_key_lengths=previous_key_lengths,
                                            membership_lengths=membership_lengths)

                def unfused_events(root, targets):
                    # Keep this historical point/batch/encoding comparison on
                    # its original two-pass route in EVERY arm. The separate
                    # qualified save-matrix evidence separately isolates fusion.
                    return index_fixture._unfused_event_targets(engine, root, targets)

                profiler = cProfile.Profile()
                reads_before = index.node_reads
                normalizer = (_legacy_json_compatible if mode == "batch_legacy_normalizer"
                              else json_module.json_compatible)
                with ExitStack() as counters:
                    for owner, name, replacement in ((engine, "_get_many", preimages),
                            (engine, "_edit", edit), (engine, "_pack", pack),
                            (engine, "_replace_event_targets", unfused_events),
                            (engine, "_node", node), (engine, "_rebalance", rebalance),
                            (engine, "_compact_profile", row_profile),
                            (engine.packed, "_load_record", load),
                            (index_fixture.pages_module, "json_compatible", normalizer),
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

    def test_index_save_baseline_costs(self):
        self._index_save_workload(owner_count=64, revisions=(8,), marker="RH_INDEX_SAVE_BASELINE_COST")

    def test_index_save_breadth_costs(self):
        self._index_save_workload(owner_count=256, revisions=(8,), marker="RH_INDEX_SAVE_BREADTH_COST")

    def test_index_save_revision_depth_costs(self):
        self._index_save_workload(owner_count=64, revisions=(2, 4, 6, 8), marker="RH_INDEX_SAVE_REVISION_DEPTH_COST")

    @staticmethod
    def _workload_unit(ordinal):
        return (f"Synthetic finite branch {ordinal}: preserve assumptions, counterexamples, "
                "exact identities, Unicode Straße and independent source qualifications. ")

    @classmethod
    def _workload_text(cls, ordinal, size):
        unit = cls._workload_unit(ordinal)
        return (unit * (size // len(unit) + 1))[:size]

    @staticmethod
    def _workload_source(ordinal, revision, text):
        identity = f"context.save-matrix.{ordinal}"
        document = {"account": text}
        fields = {variant: {field: text if field == "content" else identity if field == "id" else ""
                            for field in PROJECTION_FIELDS[variant]["context"]}
                  for variant in ("root", "delegated")}
        commit = revision * 1000 + ordinal + 1
        return owner_content_access.SourceProjection("project.rh", "mission.save-matrix", "context",
            identity, revision, hashlib.sha256(canonical_json_bytes(document)).hexdigest(), commit,
            document, fields, selected_at_commit=commit)

    def _assert_workload_graph(self, index, rows):
        # Independently derive incoming edge counts from the resulting graph,
        # not from the lifetime transition's decisions. This reuses the codec;
        # it is not an independent implementation of page authentication.
        root = index.descriptor["root"]["digest"]
        expected, visited, pending = Counter({root: 1}), set(), [root]
        with index.operation():
            while pending:
                digest = pending.pop()
                if digest in visited:
                    continue
                visited.add(digest)
                kind, _stored = index._engine.packed._lifetime_row(digest)
                references = index._engine._object_references(digest, kind)
                expected.update(references)
                pending.extend(references)
        self.assertEqual({row[0] for row in rows}, visited)
        self.assertEqual({digest: page_reference_count(stored) for digest, _kind, stored in rows}, dict(expected))

    def _assert_workload_queries(self, index, inventory):
        # Literal source-text oracle, independent of indexed gram derivation.
        for selected in ("current_at_cut", "retained_history"):
            for variant in ("root", "delegated"):
                for query in ("finite branch 0:", "Straße", "assumptioΩs", "not-in-this-synthetic-source"):
                    expected = sorted((source.kind, source.identity, source.revision)
                        for selection, source in inventory if selection == selected
                        and query.casefold() in source.fields[variant]["content"].casefold())
                    found = tuple(index.search_field(directory_prefix=("lexical", "project.rh", "mission.save-matrix",
                        selected, variant, "context", "content"), query=query))
                    self.assertEqual([posting.key for posting in found], expected)

    def _assert_membership_widths(self):
        from types import MappingProxyType
        class DomainString(str):
            pass
        class EqualityTrapString(str):
            __hash__ = str.__hash__
            def __eq__(self, other):
                raise AssertionError("domain key equality is outside canonical normalization")
        class DomainDict(dict):
            pass
        method = index_fixture.pages_module.PageTree._compact_value_size
        widths = {}
        values = [{"inline": {"present": flag}} for flag in (True, False, True, False)]
        with mock.patch.object(index_fixture.pages_module, "canonical_json_bytes", wraps=canonical_json_bytes) as encoded:
            self.assertEqual([method(value, widths) for value in values],
                             [len(canonical_json_bytes(value)) for value in values])
            self.assertEqual(encoded.call_count, 2)
        # Similar spellings/shapes and Python's bool/int equality never admit
        # a value to the closed builtin membership path.
        domain = [None, {"inline": {"present": 1}}, {"inline": {"present": "true"}},
            {"inline": {"present": True, "extra": 0}}, {"inline": {"present": True}, "extra": 0},
            {"inline": {DomainString("present"): True}}, {DomainString("inline"): {"present": True}},
            {"inline": {EqualityTrapString("present"): True}}, {EqualityTrapString("inline"): {"present": True}},
            DomainDict(inline={"present": True}), {"inline": DomainDict(present=True)},
            MappingProxyType({"inline": MappingProxyType({"present": True})})]
        with mock.patch.object(index_fixture.pages_module, "canonical_json_bytes", wraps=canonical_json_bytes) as encoded:
            self.assertEqual([method(value, widths) for value in domain],
                             [len(canonical_json_bytes(value)) for value in domain])
            self.assertEqual(encoded.call_count, len(domain))
        for value in ({"inline": {"present": float("nan")}}, {"inline": {"present": "\ud800"}}):
            with self.assertRaises((ValueError, UnicodeEncodeError)):
                method(value, widths)
        self.assertEqual(set(widths), {True, False})

    def _matched_cache_accounting(self, connection, view, rows, original, original_rows, delta, after, observed_rows):
        """Compare exact expanded charge with its former full-encoding route."""
        results = {"full_encoding": [], "exact_accounting": []}
        for mode in ("full_encoding", "exact_accounting", "exact_accounting", "full_encoding"):
            connection.execute("BEGIN")
            index = view(original)
            original_size = index._engine._compact_logical_size
            accounting_cost = {"wall_inclusive_seconds": 0.0, "cpu_inclusive_seconds": 0.0,
                               "calls": 0, "charged_bytes": 0, "physical_bytes": 0}
            def size(body, logical, physical_size, *, encode_size):
                wall, cpu = time.perf_counter(), time.process_time()
                # Only strict-decoded pages enter this hook. The control does
                # exactly the old complete logical encode; pending/domain
                # fallback, all authentication and all writer work stay equal.
                result = (len(encode_size(logical)) if mode == "full_encoding" else
                    original_size(body, logical, physical_size, encode_size=encode_size))
                accounting_cost["wall_inclusive_seconds"] += time.perf_counter() - wall
                accounting_cost["cpu_inclusive_seconds"] += time.process_time() - cpu
                accounting_cost["calls"] += 1
                accounting_cost["charged_bytes"] += result
                accounting_cost["physical_bytes"] += physical_size
                return result
            with mock.patch.object(index._engine, "_compact_logical_size", new=size), capture_operation_timing() as timings:
                wall, cpu = time.perf_counter(), time.process_time()
                result = index.apply_delta(delta)
                elapsed, cpu_elapsed = time.perf_counter() - wall, time.process_time() - cpu
            self.assertEqual(result, after)
            self.assertEqual(rows(), observed_rows)
            self.assertTrue(all(value["failed_calls"] == 0 for value in timings.snapshot().values()))
            results[mode].append({"wall_seconds": elapsed, "cpu_seconds": cpu_elapsed,
                "page_loads": index.node_reads, "pages_written": index.nodes_written,
                "peak_cache_items": index._engine.peak_cache_items, "peak_cache_bytes": index._engine.peak_cache_bytes,
                "accounting_interval": accounting_cost, "owner_stage_timings": timings.snapshot()})
            connection.rollback()
            self.assertEqual(rows(), original_rows)
        for reference, candidate in zip(results["full_encoding"], results["exact_accounting"]):
            for name in ("pages_written", "page_loads", "peak_cache_items", "peak_cache_bytes"):
                self.assertEqual(reference[name], candidate[name])
            for name in ("calls", "charged_bytes", "physical_bytes"):
                self.assertEqual(reference["accounting_interval"][name], candidate["accounting_interval"][name])
            self.assertGreater(candidate["accounting_interval"]["calls"], 0)
        return {**results, "exact_root_and_rows_equal": 1, "exact_cache_charge_and_peaks_equal": 1,
                "rollback_preserved": 1}

    def _index_save_workload(self, *, owner_count, revisions, marker):
        """One fixed population; three actual deltas from the identical root."""
        self._assert_membership_widths()
        self.assertIn((owner_count, revisions), ((64, (8,)), (256, (8,)), (64, (2, 4, 6, 8))))
        sources = []
        for ordinal in range(owner_count):
            current_text = self._workload_text(ordinal, 1842 if ordinal == 0 else 192)
            for revision in revisions:
                text = current_text if revision == 8 else current_text + f" Earlier correction stage {revision}."
                sources.append(self._workload_source(ordinal, revision, text))
        inventory = tuple((selection, source) for source in sources
                          for selection in (("retained_history", "current_at_cut") if source.revision == 8
                                            else ("retained_history",)))
        previous = next(source for source in sources if source.identity == "context.save-matrix.0" and source.revision == 8)
        original_text = previous.fields["root"]["content"]
        edits = {
            "new_owner": self._workload_source(512, 9, self._workload_text(512, 1842)),
            "positions_only": self._workload_source(0, 9, self._workload_unit(0) + original_text),
            "tiny_gram_change": self._workload_source(0, 9, original_text.replace("assumptions", "assumptioΩs", 1)),
        }
        def grams(source):
            return {field: values for field, _length, values in
                    owner_content_index._field_gram_positions(source.fields["root"])}
        before, shifted, tiny = (grams(source) for source in (previous, edits["positions_only"], edits["tiny_gram_change"]))
        self.assertEqual({field: set(values) for field, values in before.items()},
                         {field: set(values) for field, values in shifted.items()})
        self.assertNotEqual(before["content"], shifted["content"])
        self.assertGreater(len(before["content"].keys() ^ tiny["content"].keys()), 0)
        # Latest revision, commit, identity, input document and projection are
        # fixed across selectable populations, not merely equal text lengths.
        connection = sqlite3.connect(":memory:")
        try:
            connection.execute("CREATE TABLE owner_content_index_node (node_digest TEXT PRIMARY KEY,node_kind TEXT,node_json TEXT)")
            def view(descriptor=None):
                return owner_content_index.OwnerContentIndex(connection, PROFILE_SHA256, descriptor,
                    compressed_storage=True, current_root_storage=True)
            def rows():
                return connection.execute("SELECT node_digest,node_kind,node_json FROM owner_content_index_node ORDER BY node_digest").fetchall()
            connection.execute("BEGIN")
            original = view().bootstrap(inventory)
            connection.commit()
            original_rows = rows()
            records = []
            for label, addition in edits.items():
                replacement = label != "new_owner"
                delta = owner_content_access.OwnerContentDelta(removed_current=(previous,) if replacement else (),
                    added_current=(addition,), added_retained=(addition,))
                expected_inventory = tuple((selection, source) for selection, source in inventory
                    if not (replacement and selection == "current_at_cut" and source is previous)) + (
                    ("retained_history", addition), ("current_at_cut", addition))
                connection.execute("BEGIN")
                index = view(original)
                probe, profiler = _IndexSaveProbe(index._engine), cProfile.Profile()
                reads_before = index.node_reads
                with probe.installed(), capture_operation_timing() as timings:
                    wall, cpu = time.perf_counter(), time.process_time()
                    with profiler:
                        after = index.apply_delta(delta)
                    elapsed, cpu_elapsed = time.perf_counter() - wall, time.process_time() - cpu
                observed_rows = rows()
                work = probe.summary()
                self.assertEqual(sum(row["calls"] for row in work["loads"].values()), index.node_reads - reads_before)
                self.assertLessEqual(work["counts"]["event_keys"].get("changed_keys", 0),
                                     work["counts"]["event_keys"]["target_keys"])
                if label == "positions_only":
                    self.assertEqual(work["counts"]["event_keys"].get("changed_keys", 0), 0)
                    self.assertEqual(work["counts"].get("current", {}).get("submitted_changes", 0), 0)
                self.assertNotEqual(after, original)
                self.assertNotIn(original["root"]["digest"], {row[0] for row in observed_rows})
                # Oracles run after all measurement hooks are removed, on a
                # fresh view. They cannot warm the measured update's cache.
                oracle = view(after)
                audited_memberships = oracle.audit_sources(expected_inventory)
                self.assertGreater(audited_memberships, 0)
                self._assert_workload_graph(oracle, observed_rows)
                self._assert_workload_queries(oracle, expected_inventory)
                connection.rollback()
                self.assertEqual(rows(), original_rows)
                # Frozen pre-reuse packing arithmetic supplies a physical-byte
                # control on the same exact root/delta. This is not a bootstrap
                # root comparison, and its unprofiled duration is not compared
                # with the instrumented arm's elapsed time.
                connection.execute("BEGIN")
                control = view(original)
                def full_profile(kind, item, *, previous_key_lengths=None, membership_lengths=None):
                    return index_fixture._full_key_compact_profile(control._engine, kind, item)
                with mock.patch.object(control._engine, "_compact_profile", new=full_profile):
                    control_after = control.apply_delta(delta)
                self.assertEqual(control_after, after)
                self.assertEqual(rows(), observed_rows)
                connection.rollback()
                self.assertEqual(rows(), original_rows)
                self.assertTrue(all(value["failed_calls"] == 0 for value in timings.snapshot().values()))
                accounting_matched = self._matched_cache_accounting(connection, view, rows, original, original_rows,
                    delta, after, observed_rows)
                # SourceProjection freezes nested mappings. asdict() tries to
                # deepcopy those proxies; the canonical Mapping owner already
                # normalizes them without copying or changing the source.
                projection = {name: getattr(addition, name) for name in (
                    "project_id", "mission_id", "kind", "identity", "revision", "payload_digest",
                    "origin_commit", "document", "fields", "source_origin_commit", "selected_at_commit",
                    "retired_at_commit", "inventory_metadata")}
                records.append({label: {"fixture": {"owner_count": owner_count, "revisions_per_owner": len(revisions),
                        "retained_sources": len(sources), "latest_revision": 8, "incoming_revision": 9,
                        "incoming_content_utf8_bytes": len(addition.fields["root"]["content"].encode("utf-8")),
                        "incoming_projection_utf8_bytes": len(canonical_json_bytes(projection)),
                        "changed_content_grams": (len(before["content"].keys() ^ grams(addition)["content"].keys())
                                                  if replacement else len(grams(addition)["content"]))},
                    "wall_seconds": elapsed, "cpu_seconds": cpu_elapsed,
                    "page_loads": index.node_reads - reads_before, "pages_written": index.nodes_written,
                    "cache_items_limit": index._engine.cache_items_limit, "cache_bytes_limit": index._engine.cache_bytes_limit,
                    "peak_cache_items": index._engine.peak_cache_items, "peak_cache_bytes": index._engine.peak_cache_bytes,
                    "owner_stage_timings": timings.snapshot(), "function_profile": _profile_numeric(profiler),
                    "cache_accounting_comparison": accounting_matched,
                    "work": work, "audited_memberships": audited_memberships,
                    "exact_root_and_rows_equal": 1, "rollback_preserved": 1,
                    "reachable_pages_and_counts_exact": 1, "literal_queries_equal": 1,
                    "obsolete_root_reclaimed": 1}})
            print(marker + "=" + json.dumps({"measurements": records, "limits": [
                "Fixed synthetic source populations; not restored production data or a production speedup claim.",
                "One profiled actual index write per delta; fresh index view and exact transaction rollback to the same root.",
                "Owner breadth and retained revisions vary separately; all populations use identical incoming source/projection bytes.",
                "Setup, complete source-derived audit, graph/count/query oracles and frozen packing control are outside measured writes.",
                "Instrumentation adds overhead; nested stages and callsite encoding times overlap and must not be summed.",
                "Reference packing control establishes bytes/roots; qualified width-reuse timing evidence is retained separately rather than repeated.",
                "Production page/cache settings retained; no cache enlargement, schema/layout change or additional retained index roots.",
                "Cold loads, warm node calls and lifetime count acquisitions are separate; preparation derivation, zero-crossing visits and byte-bound reuse are distinguished.",
                "Packed rows/candidate pages are work counts, not distinct scientific contributions or newly persisted pages.",
                "No Host queue, provider, Python startup or production filesystem latency is represented by the in-memory SQLite fixture.",
                "Cache-accounting ABBA retains width reuse, event fusion, seal normalization and lifetime reuse in both arms; no profiler/phase probe runs in these paired writer intervals.",
                "Only the expanded-view byte charge for strict-decoded pages differs: complete logical encoding versus exact compact-to-logical arithmetic; pending/domain bodies retain full encoding.",
                "Roots, physical rows, load/write counts, charged-byte totals and cache peaks must agree; no cache-budget change or moved validation is credited as a saving.",
                "index_event_preimages remains authentication only: one unfused interval versus multiple disjoint fused branch/leaf intervals, excluding mutation/packing.",
                "Accounting hook durations are inclusive instrumentation and overlap their owner stages; full writer intervals, not hook savings alone, establish total synthetic effect.",
            ]}, sort_keys=True), flush=True)
        finally:
            connection.close()
