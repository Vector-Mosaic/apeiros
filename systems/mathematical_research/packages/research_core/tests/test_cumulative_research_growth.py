"""Explicit, provider-free staging qualification of cumulative research costs.

Run the named module with RH_CUMULATIVE_RESEARCH_GROWTH_QUALIFICATION=1, or its
--cumulative-research-growth-qualification flag. The approved staging suite must
assert both tests executed, not merely report a successful skipped test run.
The separate unskipped Capture checkpoint discriminator is ordinary focused
verification, not either full-growth qualification or its aggregate evidence.
No owner/provider/service is operated except this fixture's disposable Store.

Counters observe real writer/read paths. SQL VM steps are sampled at 100-op
quantum; statement counts are not row counts or physical disk IO. Context byte
counters identify canonical full-document arguments to particular real copy,
hash and validation calls; they are not allocation/RSS/physical-IO measurements.
Instrumentation itself serializes selected Context arguments to measure their
size, so instrumented elapsed time is diagnostic, not a bare runtime benchmark.
There is deliberately no retained SQL transcript, corpus copy or result ledger.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from contextlib import ExitStack
from dataclasses import replace
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
import unittest
from unittest import mock


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for path in (PACKAGE_ROOT, TEST_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from research_core import context_revision as context_module
from research_core import executive_orientation as orientation_module
from research_core import mission_interface as interface_module
from research_core import owner_content_access as access_module
from research_core import owner_content_capture as capture_module
from research_core import owner_content_index as index_module
from research_core import workspace_store as store_module
from research_core.evidence_store import EvidenceCAS
from research_core.json_support import canonical_json_bytes
from research_core.research_model import deep_thaw
from research_core.workspace_store import canonical_raw_capture_id
import test_mission_interface_direct as direct_fixture
import test_executive_orientation as orientation_fixture
import test_mission_retrieval as retrieval_fixture


_FLAG = "--cumulative-research-growth-qualification"
_CLI = __name__ == "__main__" and _FLAG in sys.argv[1:]
_ENABLED = _CLI or os.environ.get("RH_CUMULATIVE_RESEARCH_GROWTH_QUALIFICATION") == "1"
HISTORY_SIZES = (100, 1_000, 10_000)
CONTEXT_SIZES = (1_024, 16_384, 65_536)
_MATH_KINDS = ["branch", "candidate", "evidence", "context", "strategy"]
_NEEDLE = "qualifiedgrowthneedle"
_ABSENT = "missinggrowthneedlezzzz"
_ADVISORY_ASSIGNMENT = "Synthetic contribution-centered compatible interface."


def _context_document(value):
    return isinstance(value, Mapping) and value.get("kind") == "first_class_context"


class _Work:
    """Bounded aggregates over the complete measured operation, including pages."""

    def __init__(self):
        self.counts = Counter()
        self.source_reads = Counter()
        self.contexts = Counter()
        self.elapsed_seconds = 0.0

    def summary(self):
        return {
            "counts": dict(sorted(self.counts.items())),
            "authenticated_index_source_reads_by_kind": dict(sorted(self.source_reads.items())),
            "context_work": dict(sorted(self.contexts.items())),
            "instrumented_elapsed_seconds": round(self.elapsed_seconds, 6),
        }

    def trace(self, statement):
        self.counts["sql_statements"] += 1
        lowered = statement.lower()
        if re.match(r"\s*(?:insert|update|delete|replace|create|drop|alter|vacuum|reindex)\b", lowered):
            self.counts["write_sql_statements"] += 1
        if "owner_content_index_node" in lowered:
            if re.match(r"\s*select\b", lowered):
                self.counts["index_node_select_statements"] += 1
            elif re.match(r"\s*insert\b", lowered):
                self.counts["index_node_insert_statements"] += 1
        if re.match(r"\s*insert\s+(?:or\s+\w+\s+)?into\s+context_revision\b", lowered):
            self.counts["context_revision_insert_statements"] += 1

    def progress(self):
        self.counts["sql_vm_steps_100_quantum"] += 100
        return 0

    def observe_context(self, operation, value):
        if _context_document(value):
            self.contexts[f"{operation}_calls"] += 1
            # Measurement-only serialization is outside the patched owner hooks.
            self.contexts[f"{operation}_canonical_document_bytes"] += len(canonical_json_bytes(value))


def _measure(operation, *, routine=True):
    work = _Work()
    connect = sqlite3.connect
    source_read = access_module.read_authenticated_source
    typed_validation = store_module._validate_typed_revision_row
    posting_validation = index_module._validate_posting_value
    context_hash = context_module._sha256

    def metered_connect(*args, **kwargs):
        connection = connect(*args, **kwargs)
        work.counts["sqlite_connections"] += 1
        connection.set_trace_callback(work.trace)
        connection.set_progress_handler(work.progress, 100)
        return connection

    def metered_source(*args, **kwargs):
        work.source_reads[str(kwargs["reference"]["kind"])] += 1
        return source_read(*args, **kwargs)

    def metered_validation(object_id, row):
        if object_id.kind.value == "context":
            work.contexts["typed_row_authentication_calls"] += 1
            work.contexts["typed_row_authenticated_payload_bytes"] += len(str(row["payload_json"]).encode("utf-8"))
        return typed_validation(object_id, row)

    def metered_posting(*args, **kwargs):
        work.counts["posting_decode_or_validation_calls"] += 1
        return posting_validation(*args, **kwargs)

    def metered_hash(value):
        work.observe_context("context_owner_hash", value)
        return context_hash(value)

    started = time.perf_counter()
    with ExitStack() as stack:
        stack.enter_context(mock.patch.object(sqlite3, "connect", metered_connect))
        stack.enter_context(mock.patch.object(access_module, "read_authenticated_source", metered_source))
        stack.enter_context(mock.patch.object(store_module, "_validate_typed_revision_row", metered_validation))
        # Returned decoding and internal checks share one validation boundary;
        # count each once even when no outward Posting copy is needed.
        stack.enter_context(mock.patch.object(index_module, "_validate_posting_value", metered_posting))
        stack.enter_context(mock.patch.object(context_module, "_sha256", metered_hash))
        # Counts are deliberately separated by real call site. They must not be
        # summed and reported as distinct documents or physical allocated bytes.
        for name, module in (
            ("context_owner_copy", context_module),
            ("mission_interface_copy", interface_module),
            ("orientation_copy", orientation_module),
        ):
            original = module.deep_thaw

            def metered_copy(value, *, _original=original, _name=name):
                work.observe_context(_name, value)
                return _original(value)

            stack.enter_context(mock.patch.object(module, "deep_thaw", metered_copy))
        if routine:
            stack.enter_context(mock.patch.object(
                store_module.WorkspaceStore, "verify_integrity",
                side_effect=AssertionError("routine operation invoked complete Store audit"),
            ))
        result = operation()
    work.elapsed_seconds = time.perf_counter() - started
    return result, work


@unittest.skipUnless(_ENABLED, "explicit staging-only cumulative research growth qualification")
class CumulativeResearchGrowthTests(unittest.TestCase):
    """Real current Store fixtures; inherited test cases are not duplicated."""

    setUpClass = classmethod(direct_fixture.DirectMissionInterfaceTests.setUpClass.__func__)
    setUp = direct_fixture.DirectMissionInterfaceTests.setUp
    _request = staticmethod(direct_fixture.DirectMissionInterfaceTests._request)
    _authorize = direct_fixture.DirectMissionInterfaceTests._authorize
    _bind = direct_fixture.DirectMissionInterfaceTests._bind
    _execute = direct_fixture.DirectMissionInterfaceTests._execute
    _start = retrieval_fixture.RootRetrievalTests._start
    _fail = retrieval_fixture.RootRetrievalTests._fail
    _successor = retrieval_fixture.RootRetrievalTests._successor
    _query = retrieval_fixture.RootRetrievalTests._query
    key = retrieval_fixture.RootRetrievalTests.key
    _scientific_treatment = staticmethod(orientation_fixture.ExecutiveOrientationTests._scientific_treatment)
    _scientific_source = staticmethod(orientation_fixture.ExecutiveOrientationTests._scientific_source)
    _scientific_context = orientation_fixture.ExecutiveOrientationTests._scientific_context

    def _bind_science(self, epoch, root):
        self._fail(epoch)
        mission, _ = self.interface._resolve_owner_selector({"id": "mission:mission.1"})
        self.interface.bind_scientific_context_from_owner(
            expected_mission_revision=mission["revision"],
            expected_mission_payload_sha256=mission["payload_sha256"],
            expected_canonical_authority_digest=self.store.read_metadata()["canonical_authority_digest"],
            context_id=root.record.document["context_id"],
            expected_context_revision=root.revision,
            expected_context_payload_sha256=root.payload_digest,
        )
        return self._successor("cumulative-growth-bound")

    def _advisory(self, epoch):
        result = self._execute("record_context", {
            "context_id": "context:context.growth.advisory",
            "subject": "Synthetic qualified contribution and parent interface.",
            "question": "Which exact compatible synthetic result could be reused?",
            "material": [{"id": "context:context.growth.root", "why": "Exact parent question and qualification."}],
            "historical_advisory": {
                "assignment_mode": "historical_opportunity_scout",
                "search_lens": _ADVISORY_ASSIGNMENT,
                "source_families": ["branches", "candidates", "contexts", "evidence", "strategies"],
                "historical_references": [], "untrusted_material_locators": [],
                "known_omissions": ["No mathematical qualification is claimed."],
                "coverage_limits": ["Disposable fixture only."],
            },
        }, executive_epoch_id=epoch)
        self.assertEqual(result["status"], "completed", result)

    def _child_orientation(self, epoch, label):
        child = f"child-thread:growth-{label}"
        binding = {
            "project_id": "project.rh", "mission_id": "mission.1",
            "executive_epoch_id": epoch, "root_thread_id": self.goal_thread_id,
            "actual_child_thread_id": child, "actual_parent_thread_id": self.goal_thread_id,
            "actual_depth": 1,
        }
        grant = self.interface.issue_historical_read_grant({
            "child_thread_id": child, "assignment_mode": "historical_opportunity_scout",
            "assignment": _ADVISORY_ASSIGNMENT,
            "context": {"id": "context:context.growth.advisory", "revision": 1},
            "source_families": ["branches", "candidates", "contexts", "evidence", "strategies"],
            "raw_body_policy": "metadata_only",
        }, binding=binding)
        return self.interface.execute_delegated_read(
            self._request("orient", {}), grant=grant,
            binding={**binding, "expected_grant_id": grant["grant_id"]},
        )

    def _append_capture(self, epoch, ordinal, blob):
        observation = f"observation.growthfixture.{ordinal:05d}"
        capture = canonical_raw_capture_id(
            project_id="project.rh", capture_kind="output", observation_id=observation,
        )
        self.store.commit_raw_capture(
            record={
                "capture_id": capture, "mission_id": "mission.1",
                "executive_epoch_id": epoch, "capture_kind": "output",
                "observation_id": observation,
                "assignment_id": f"assignment.growthfixture.{ordinal:05d}",
                "provenance": {"kind": "synthetic_growthfixture"},
                "completion": {"lifecycle": "completed"},
            },
            artifacts=({"ordinal": 0, "role": "result", "logical_name": "growthfixture.txt",
                        "blob_sha256": blob.sha256},),
            blobs=(blob,), lease=self.interface._writer_lease(),
            command_id=f"cumulative-growth.capture.{ordinal:05d}", actor="cumulative-growth-fixture",
        )

    def _all_search_pages(self, epoch, **selection):
        cursor = None
        handles = []
        pages = 0
        min_page_size = max_page_size = 0
        seen_cursors = set()
        while True:
            page = self._query(epoch, "search", **selection, **({"cursor": cursor} if cursor else {}))
            handles.extend(item["id"] for item in page["items"])
            page_size = len(page["items"])
            min_page_size = page_size if pages == 0 else min(min_page_size, page_size)
            max_page_size = max(max_page_size, page_size)
            pages += 1
            cursor = page["next_cursor"]
            if cursor is None:
                self.assertEqual(page["completeness"], "exhausted")
                break
            self.assertNotIn(cursor, seen_cursors, "continuation did not advance")
            seen_cursors.add(cursor)
        self.assertEqual(len(handles), len(set(handles)), "fixed-cut pages repeated owners")
        return {
            "handles": handles, "pages": pages,
            "min_page_size": min_page_size, "max_page_size": max_page_size,
        }

    def _checkpoint_successor(self, epoch, size):
        strategy = self._execute("record_strategy", {
            "mission_continuation": "continue",
            "integrated_comparison": f"Preserve unchanged synthetic science at history size {size:05d}.",
            "reconsideration_conditions": [{"condition": "Only exact synthetic mathematical changes."}],
        }, executive_epoch_id=epoch)
        self.assertEqual(strategy["status"], "completed", strategy)
        checkpoint = self._execute("checkpoint", {}, executive_epoch_id=epoch)
        self.assertEqual(checkpoint["status"], "completed", checkpoint)
        successor = self._successor(f"cumulative-growth-{size}")
        return successor, self.interface.host_snapshot()

    @staticmethod
    def _local_treatment_patch(previous, treatment_id, treatment):
        return {
            "mode": "scientific",
            "updates": [{
                "context_id": f"context:{previous.record.document['context_id']}",
                "expected_head": {
                    "kind": "context", "identity": previous.record.document["context_id"],
                    "revision": previous.revision, "payload_sha256": previous.payload_digest,
                },
                "create": None,
                "patch": {
                    "insert": {}, "replace": {treatment_id: treatment}, "remove": [],
                    "exposure_add": [], "exposure_remove": [], "metadata_replace": {},
                },
            }],
            "exposure_required": [],
        }

    def _publish_local_patch(self, epoch, request):
        result = self._execute("record_context", request, executive_epoch_id=epoch)
        self.assertEqual(result["status"], "completed", result)
        identity = request["updates"][0]["expected_head"]["identity"]
        return context_module.read_context_revision(self.store, context_id=identity)

    def test_unchanged_science_across_100_1000_10000_irrelevant_captures(self):
        self.assertEqual(self.store.read_metadata()["schema_version"], 11)
        epoch = self._start()
        source = self._scientific_context(epoch, "context.growth.source", {
            "used": self._scientific_treatment("Exact synthetic finite interface.", qualifications=["For each fixed degree only."]),
        })
        source_ref, _ = self.interface._resolve_owner_selector({"id": "context:context.growth.source"})
        root = self._scientific_context(epoch, "context.growth.root", {
            "parent": self._scientific_treatment("Retain the parent program and qualified alternatives.", sources=[
                self._scientific_source(source_ref, selection={"mode": "treatments", "treatment_ids": ["used"]}),
            ]),
        })
        epoch = self._bind_science(epoch, root)
        self._advisory(epoch)
        expected_matches = set()
        for ordinal in range(5):
            identity = f"branch.growthfixture.{ordinal:02d}"
            result = self._execute("record_branch", {
                "branch_id": f"branch:{identity}",
                "question": f"{_NEEDLE} growthfixture synthetic interface {ordinal}.",
                "leverage_fingerprint": "Synthetic scaling fixture, no mathematical claim.",
                "target_hook": "Only an exact finite qualification fixture.",
            }, executive_epoch_id=epoch)
            self.assertEqual(result["status"], "completed", result)
            expected_matches.add(f"branch:{identity}@1")
        blob = replace(EvidenceCAS(self.store.paths).ingest_bytes(
            b"Synthetic observation; not a theorem or provider output.",
            original_name="growthfixture.txt", media_type="text/plain", encoding="utf-8",
        ).record, availability_state="verified_available")
        baseline = self.interface.executive_orientation()["scientific_context"]
        measurements = []
        count = 0
        for size in HISTORY_SIZES:
            start_count = count

            def grow():
                nonlocal count
                while count < size:
                    self._append_capture(epoch, count, blob)
                    count += 1
                    if count % 1_000 == 0:
                        print("CUMULATIVE_GROWTH_PROGRESS=" + json.dumps({"captures": count}), flush=True)

            _, maintenance = _measure(grow)
            orientation, opening = _measure(self.interface.executive_orientation)
            self.assertEqual(orientation["scientific_context"], baseline)
            self.assertNotIn("observation.growthfixture", json.dumps(orientation))
            self.assertEqual(opening.counts["write_sql_statements"], 0)
            searches = {}
            for name, selection in (
                ("mathematical_rare", {"query": _NEEDLE, "kinds": _MATH_KINDS, "page_size": 2}),
                ("mathematical_absent", {"query": _ABSENT, "kinds": _MATH_KINDS, "page_size": 2}),
                ("default_rare", {"query": _NEEDLE, "page_size": 2}),
                ("default_absent", {"query": _ABSENT, "page_size": 2}),
                ("default_broad", {"query": "growthfixture", "page_size": 25}),
            ):
                with mock.patch.object(self.store, "read_root_owner_page", side_effect=AssertionError("indexed search fell back to an owner inventory")):
                    pages, work = _measure(lambda: self._all_search_pages(epoch, **selection))
                handles = pages.pop("handles")
                if name.endswith("absent"):
                    self.assertEqual(handles, [])
                    self.assertEqual(sum(work.source_reads.values()), 0)
                elif name.endswith("rare"):
                    self.assertEqual(set(handles), expected_matches)
                    self.assertGreater(pages["pages"], 1)
                    self.assertEqual(work.source_reads["capture"], 0)
                else:
                    self.assertGreaterEqual(sum(handle.startswith("capture:") for handle in handles), size)
                self.assertEqual(work.counts["write_sql_statements"], 0)
                searches[name] = {**pages, "items": len(handles), **work.summary()}
            child, child_work = _measure(lambda: self._child_orientation(epoch, str(size)))
            self.assertEqual(child["status"], "completed", child)
            self.assertNotIn("current_frontier", json.dumps(child))
            self.assertNotIn("observation.growthfixture", json.dumps(child))
            (epoch, successor), succession = _measure(lambda: self._checkpoint_successor(epoch, size))
            self.assertEqual(successor["executive_orientation"]["scientific_context"], baseline)
            measurements.append({
                "irrelevant_captures": size, "new_capture_writes": size - start_count,
                "history_maintenance_including_index": maintenance.summary(),
                "opening": opening.summary(), "searches": searches,
                "advisory_grant_and_child_orientation": child_work.summary(),
                "strategy_checkpoint_authorization_binding_successor_snapshot": succession.summary(),
                "owner_orientation_utf8_bytes": len(canonical_json_bytes(orientation)),
            })
        self.assertEqual([item["irrelevant_captures"] for item in measurements], list(HISTORY_SIZES))
        print("CUMULATIVE_RESEARCH_GROWTH=" + json.dumps({
            "history_sizes": HISTORY_SIZES, "measurements": measurements,
            "limits": [
                "Numeric costs require explicit disposition; test success is not a universal asymptotic guarantee.",
                "Default broad results necessarily grow; no result-byte count is used as a preparation-work proxy.",
                "Checkpoint dynamic Capture reindexing and owner writes are included, not hidden as setup.",
                "No provider request/framing/history, model child computation, RSS, network or physical disk IO measured.",
                "Unique-match every supported kind is a separate route-coverage fixture; this is not that claim.",
                "Bootstrap/migration cost is not measured by a native schema11 fixture.",
            ],
        }, sort_keys=True), flush=True)

    def test_full_context_update_cost_and_scoped_source_correction(self):
        epoch = self._start()
        selected = self._scientific_treatment("The exact used treatment remains finite.", qualifications=["Normalization: pi; fixed degree only."])
        source = self._scientific_context(epoch, "context.growth.source", {
            "used": selected, "unrelated": self._scientific_treatment("Unrelated synthetic account."),
        })
        pinned, _ = self.interface._resolve_owner_selector({"id": "context:context.growth.source"})
        root = self._scientific_context(epoch, "context.growth.root", {
            "parent": self._scientific_treatment("Use exactly one qualified source treatment.", sources=[
                self._scientific_source(pinned, selection={"mode": "treatments", "treatment_ids": ["used"]}),
            ]),
        })
        epoch = self._bind_science(epoch, root)
        measurements = []
        prior_output_bytes = None
        for size in CONTEXT_SIZES:
            source = self._scientific_context(epoch, "context.growth.source", {
                "used": selected,
                "unrelated": self._scientific_treatment("UNRELATED-CONTEXT-GROWTH:" + "x" * size),
            }, previous=source)
            orientation, exposure = _measure(self.interface.executive_orientation)
            science = orientation["scientific_context"]
            self.assertNotIn("UNRELATED-CONTEXT-GROWTH", json.dumps(science))
            change = science["source_changes"][0]
            self.assertEqual(change["cited_reference"], pinned)
            self.assertEqual(change["qualification"]["treatments"], {"used": selected})
            output_bytes = len(canonical_json_bytes(change["qualification"]))
            if prior_output_bytes is not None:
                self.assertEqual(output_bytes, prior_output_bytes)
            prior_output_bytes = output_bytes
            self.assertGreaterEqual(exposure.contexts["typed_row_authenticated_payload_bytes"], size)
            replacement = {**selected, "account": "The same exact used treatment now has a local authored refinement."}
            before = source
            request = self._local_treatment_patch(before, "used", replacement)
            self.assertNotIn("UNRELATED-CONTEXT-GROWTH", json.dumps(request))
            source, update = _measure(lambda: self._publish_local_patch(epoch, request))
            persisted_bytes = len(canonical_json_bytes(source.record.document))
            self.assertEqual(source.revision, before.revision + 1)
            self.assertEqual(source.record.document["treatments"]["unrelated"], before.record.document["treatments"]["unrelated"])
            self.assertGreaterEqual(update.contexts["context_owner_copy_canonical_document_bytes"], persisted_bytes)
            self.assertGreaterEqual(update.contexts["context_owner_hash_canonical_document_bytes"], persisted_bytes)
            self.assertGreaterEqual(update.counts["context_revision_insert_statements"], 1)
            measurements.append({
                "unrelated_treatment_utf8_filler": size,
                "authored_local_patch_utf8_bytes": len(canonical_json_bytes(request)),
                "scoped_qualification_utf8_bytes": output_bytes,
                "full_persisted_context_canonical_bytes": persisted_bytes,
                "source_exposure": exposure.summary(), "small_treatment_update": update.summary(),
            })
        selected_correction = {**selected, "qualifications": [
            "Corrected normalization: 2*pi, not pi.", "All uses require n>=N; not uniform in degree.",
        ]}
        source = self._scientific_context(epoch, "context.growth.source", {
            **deep_thaw(source.record.document["treatments"]), "used": selected_correction,
        }, previous=source)
        final = self.interface.executive_orientation()["scientific_context"]
        self.assertEqual(final["source_changes"][0]["qualification"]["treatments"]["used"], selected_correction)
        self.assertEqual(final["source_changes"][0]["cited_reference"], pinned)
        self.assertNotIn("UNRELATED-CONTEXT-GROWTH", json.dumps(final))
        print("CUMULATIVE_CONTEXT_COST=" + json.dumps({
            "measurements": measurements,
            "limits": [
                "Observed copy/hash byte arguments include repeated invocations; not distinct payload count or memory allocation.",
                "Full affected Context payload cost is exposed; no strict Delta-local storage claim.",
                "Real complete source-custody verification remains inside inherited owner reads.",
                "Only synthetic Context-source correction measured here; Evidence blob sizes need separate cost points.",
                "No provider/model behavioral experiment executed.",
            ],
        }, sort_keys=True), flush=True)


class CaptureCheckpointMaintenanceTests(unittest.TestCase):
    """Small real-Store discriminator, not a reduced growth qualification."""

    setUpClass = classmethod(direct_fixture.DirectMissionInterfaceTests.setUpClass.__func__)
    setUp = direct_fixture.DirectMissionInterfaceTests.setUp
    _request = staticmethod(direct_fixture.DirectMissionInterfaceTests._request)
    _authorize = direct_fixture.DirectMissionInterfaceTests._authorize
    _bind = direct_fixture.DirectMissionInterfaceTests._bind
    _execute = direct_fixture.DirectMissionInterfaceTests._execute
    _start = retrieval_fixture.RootRetrievalTests._start
    _successor = retrieval_fixture.RootRetrievalTests._successor
    _append_capture = CumulativeResearchGrowthTests._append_capture
    _checkpoint_successor = CumulativeResearchGrowthTests._checkpoint_successor

    def test_checkpoint_successor_updates_only_new_epoch_captures_and_preserves_fixed_cuts(self):
        epoch = self._start()
        blob = replace(EvidenceCAS(self.store.paths).ingest_bytes(
            b"Synthetic checkpoint cost discriminator; no mathematical claim.",
            original_name="growthfixture.txt", media_type="text/plain", encoding="utf-8",
        ).record, availability_state="verified_available")
        original_projection = capture_module.capture_projection_changes
        original_issued = capture_module._issued_capture
        measurements = []
        fixed_cuts = []
        previous_current = {}
        all_captures = set()
        ordinal = 0

        def descriptors_at(cut):
            with self.store.direct_recovery_read_scope():
                page = self.store.read_owner_content_search_page(
                    mission_id="mission.1", projection_variant="root", kinds=("capture",),
                    fields=("content",), query="growthfixture", source_project_commit=cut,
                    revision_scope="current_at_cut", page_size=10,
                )
            self.assertFalse(page["has_more"])
            self.assertIsNone(page["next_after"])
            return {str(item["reference"]["identity"]): deep_thaw(item["capture_descriptor"])
                    for item in page["items"]}

        for new_count in (2, 3):
            expected_new = {
                canonical_raw_capture_id(project_id="project.rh", capture_kind="output",
                    observation_id=f"observation.growthfixture.{number:05d}")
                for number in range(ordinal, ordinal + new_count)
            }

            def append_batch():
                for number in range(ordinal, ordinal + new_count):
                    self._append_capture(epoch, number, blob)

            _, append_work = _measure(append_batch)
            ordinal += new_count
            all_captures.update(expected_new)
            cut = int(self.store.read_metadata()["current_project_commit"])
            before = descriptors_at(cut)
            self.assertEqual(set(before), all_captures)
            for identity in expected_new:
                self.assertEqual(before[identity]["origin_epoch_state"], "epoch_not_terminal")
                self.assertEqual(before[identity]["cut_relation"],
                                 "no_checkpoint" if new_count == 2 else "after_latest_checkpoint")
            fixed_cuts.append((cut, before))
            issued = Counter()
            changed = Counter()

            def observed_issued(connection, capture_id, **kwargs):
                issued[capture_id] += 1
                return original_issued(connection, capture_id, **kwargs)

            def observed_projection(*args, **kwargs):
                changes = original_projection(*args, **kwargs)
                changed.update(after.identity for _before, after in changes)
                return changes

            with (
                mock.patch.object(capture_module, "_issued_capture", observed_issued),
                mock.patch.object(capture_module, "capture_projection_changes", observed_projection),
            ):
                (epoch, _snapshot), checkpoint_work = _measure(
                    lambda: self._checkpoint_successor(epoch, ordinal),
                )
            # Recomputing every old Capture and merely discarding unchanged
            # descriptors must fail, as must writing duplicate/new occurrences.
            expected_calls = Counter({identity: 1 for identity in expected_new})
            self.assertEqual(issued, expected_calls, checkpoint_work.summary())
            self.assertEqual(changed, expected_calls, checkpoint_work.summary())
            current = descriptors_at(int(self.store.read_metadata()["current_project_commit"]))
            self.assertEqual(set(current), all_captures)
            for identity, descriptor in previous_current.items():
                self.assertEqual(current[identity], descriptor)
            for identity in expected_new:
                self.assertEqual(current[identity]["origin_epoch_state"], "checkpointed")
                self.assertEqual(current[identity]["cut_relation"], "at_or_before_latest_checkpoint")
            for fixed_cut, expected in fixed_cuts:
                self.assertEqual(descriptors_at(fixed_cut), expected)
            _, audit_work = _measure(self.store.verify_integrity, routine=False)
            measurements.append({
                "new_captures": new_count, "retained_captures": len(all_captures),
                "authenticated_previous_captures": sum(issued.values()),
                "changed_capture_projections": sum(changed.values()),
                "append": append_work.summary(),
                "strategy_checkpoint_authorization_binding_successor_snapshot": checkpoint_work.summary(),
                "full_audit": audit_work.summary(),
            })
            previous_current = current

        # Diagnostic output only: this is not either closed full-growth metric,
        # and its 2/3 population must never impersonate 100/1000/10000 evidence.
        print("CAPTURE_CHECKPOINT_DIAGNOSTIC=" + json.dumps(measurements, sort_keys=True), flush=True)


if __name__ == "__main__":
    if _CLI:
        sys.argv.remove(_FLAG)
    unittest.main()
