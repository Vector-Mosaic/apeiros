"""Explicit, provider-free staging qualification of cumulative research costs.

Run the named module with RH_CUMULATIVE_RESEARCH_GROWTH_QUALIFICATION=1, or its
--cumulative-research-growth-qualification flag. The approved staging suite must
assert both tests executed, not merely report a successful skipped test run.
The separate unskipped Capture checkpoint discriminator is ordinary focused
verification, not either full-growth qualification or its aggregate evidence.
The unskipped index development control likewise measures a small synthetic
current-codec rung; it is not the release growth qualification or a production
workload claim. Ordinary Store construction and scratch bulk build are distinct.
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
from contextlib import ExitStack, closing
from dataclasses import replace
from itertools import zip_longest
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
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
from research_core import owner_content_projection as projection_module
from research_core import workspace_store as store_module
from research_core.evidence_store import EvidenceCAS
from research_core.json_support import canonical_json_bytes
from research_core.mission_evidence import CaptureScope
from research_core.research_model import deep_thaw
from research_core.workspace_store import canonical_raw_capture_id
import test_mission_interface_direct as direct_fixture
import test_executive_orientation as orientation_fixture
import test_mission_retrieval as retrieval_fixture
import test_owner_content_index as layout_fixture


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

    def _report_fixture_progress(self, phase, completed, total):
        # Ordinary unittest has no progress hook. The staging runner validates
        # this exact active fixture and owns its closed labels and totals.
        result = getattr(getattr(self, "_outcome", None), "result", None)
        report = getattr(result, "fixture_progress", None)
        if report is not None:
            report(self, phase, completed, total)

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
        self._report_fixture_progress(0, 0, 1)
        self.assertEqual(self.store.read_metadata()["schema_version"], 12)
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
        self._report_fixture_progress(0, 1, 1)
        for rung, size in enumerate(HISTORY_SIZES):
            phase = 1 + 5 * rung
            start_count = count

            def grow():
                nonlocal count
                while count < size:
                    self._append_capture(epoch, count, blob)
                    count += 1
                    if count % 1_000 == 0:
                        print("CUMULATIVE_GROWTH_PROGRESS=" + json.dumps({"captures": count}), flush=True)

            # Fixed stage boundaries stay outside all measured operations;
            # progress does not add per-capture or per-page callbacks.
            self._report_fixture_progress(phase, 0, 1)
            _, maintenance = _measure(grow)
            self._report_fixture_progress(phase, 1, 1)
            self._report_fixture_progress(phase + 1, 0, 1)
            orientation, opening = _measure(self.interface.executive_orientation)
            self.assertEqual(orientation["scientific_context"], baseline)
            self.assertNotIn("observation.growthfixture", json.dumps(orientation))
            self.assertEqual(opening.counts["write_sql_statements"], 0)
            self._report_fixture_progress(phase + 1, 1, 1)
            searches = {}
            self._report_fixture_progress(phase + 2, 0, 5)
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
                self._report_fixture_progress(phase + 2, len(searches), 5)
            self._report_fixture_progress(phase + 3, 0, 1)
            child, child_work = _measure(lambda: self._child_orientation(epoch, str(size)))
            self.assertEqual(child["status"], "completed", child)
            self.assertNotIn("current_frontier", json.dumps(child))
            self.assertNotIn("observation.growthfixture", json.dumps(child))
            self._report_fixture_progress(phase + 3, 1, 1)
            self._report_fixture_progress(phase + 4, 0, 1)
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
            self._report_fixture_progress(phase + 4, 1, 1)
        self.assertEqual([item["irrelevant_captures"] for item in measurements], list(HISTORY_SIZES))
        print("CUMULATIVE_RESEARCH_GROWTH=" + json.dumps({
            "history_sizes": HISTORY_SIZES, "measurements": measurements,
            "limits": [
                "Numeric costs require explicit disposition; test success is not a universal asymptotic guarantee.",
                "Default broad results necessarily grow; no result-byte count is used as a preparation-work proxy.",
                "Checkpoint dynamic Capture reindexing and owner writes are included, not hidden as setup.",
                "No provider request/framing/history, model child computation, RSS, network or physical disk IO measured.",
                "Unique-match every supported kind is a separate route-coverage fixture; this is not that claim.",
                "Bootstrap/migration cost is not measured by a native schema12 fixture.",
            ],
        }, sort_keys=True), flush=True)

    def test_full_context_update_cost_and_scoped_source_correction(self):
        self._report_fixture_progress(0, 0, 1)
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
        self._report_fixture_progress(0, 1, 1)
        for rung, size in enumerate(CONTEXT_SIZES):
            phase = 1 + 3 * rung
            self._report_fixture_progress(phase, 0, 1)
            source = self._scientific_context(epoch, "context.growth.source", {
                "used": selected,
                "unrelated": self._scientific_treatment("UNRELATED-CONTEXT-GROWTH:" + "x" * size),
            }, previous=source)
            self._report_fixture_progress(phase, 1, 1)
            self._report_fixture_progress(phase + 1, 0, 1)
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
            self._report_fixture_progress(phase + 1, 1, 1)
            self._report_fixture_progress(phase + 2, 0, 1)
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
            self._report_fixture_progress(phase + 2, 1, 1)
        self._report_fixture_progress(10, 0, 1)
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
        self._report_fixture_progress(10, 1, 1)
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


class IndexDevelopmentControlTests(unittest.TestCase):
    """Small completed codec control through existing Store/index owners."""

    setUpClass = classmethod(direct_fixture.DirectMissionInterfaceTests.setUpClass.__func__)
    setUp = direct_fixture.DirectMissionInterfaceTests.setUp
    _request = staticmethod(direct_fixture.DirectMissionInterfaceTests._request)
    _authorize = direct_fixture.DirectMissionInterfaceTests._authorize
    _bind = direct_fixture.DirectMissionInterfaceTests._bind
    _execute = direct_fixture.DirectMissionInterfaceTests._execute
    _start = retrieval_fixture.RootRetrievalTests._start
    _fail = retrieval_fixture.RootRetrievalTests._fail
    _successor = retrieval_fixture.RootRetrievalTests._successor
    _source_evidence = retrieval_fixture.RootRetrievalTests._source_evidence
    _query = retrieval_fixture.RootRetrievalTests._query
    key = retrieval_fixture.RootRetrievalTests.key
    _scientific_treatment = staticmethod(orientation_fixture.ExecutiveOrientationTests._scientific_treatment)
    _scientific_context = orientation_fixture.ExecutiveOrientationTests._scientific_context
    _all_search_pages = CumulativeResearchGrowthTests._all_search_pages
    _local_treatment_patch = staticmethod(CumulativeResearchGrowthTests._local_treatment_patch)
    _publish_local_patch = CumulativeResearchGrowthTests._publish_local_patch
    _append_capture = CumulativeResearchGrowthTests._append_capture
    _report_fixture_progress = CumulativeResearchGrowthTests._report_fixture_progress

    @staticmethod
    def _resources():
        values = {"getrusage_available": 0, "linux_proc_io_available": 0}
        try:
            import resource
        except ImportError:
            pass
        else:
            usage = resource.getrusage(resource.RUSAGE_SELF)
            values.update({
                "getrusage_available": 1,
                "process_peak_rss_bytes": int(usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024)),
                "user_cpu_seconds": usage.ru_utime, "system_cpu_seconds": usage.ru_stime,
                "input_blocks": usage.ru_inblock, "output_blocks": usage.ru_oublock,
            })
        try:
            io_values = dict(line.split(":", 1) for line in Path("/proc/self/io").read_text().splitlines())
            values.update({"linux_" + key: int(io_values[key]) for key in ("read_bytes", "write_bytes", "rchar", "wchar")})
            values["linux_proc_io_available"] = 1
        except (OSError, KeyError, ValueError):
            pass
        return values

    def _phase(self, operation, *, routine=True):
        before = self._resources()
        result, work = _measure(operation, routine=routine)
        after = self._resources()
        availability = ("getrusage_available", "linux_proc_io_available")
        resources = {
            # A phase delta requires both endpoint samples. Unavailable
            # families omit their counters rather than inventing zero cost.
            **{key: min(before[key], after[key]) for key in availability},
            **{key + ("_after" if key == "process_peak_rss_bytes" else "_delta"):
                value if key == "process_peak_rss_bytes" else value - before[key]
               for key, value in after.items() if key in before and key not in availability},
        }
        return result, {**work.summary(), "process_resources": resources}

    def _extent(self, database=None):
        database = self.store.paths.database if database is None else database
        with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as connection:
            nodes, payload_bytes = connection.execute(
                "SELECT COUNT(*), COALESCE(SUM(length(CAST(node_json AS BLOB))),0) FROM owner_content_index_node"
            ).fetchone()
            logical_bytes = connection.execute("PRAGMA page_count").fetchone()[0] * connection.execute("PRAGMA page_size").fetchone()[0]
        return {"index_node_rows": nodes, "stored_node_json_bytes": payload_bytes,
                "sqlite_logical_bytes": logical_bytes,
                "database_file_bytes": database.stat().st_size,
                "wal_file_bytes": Path(str(database) + "-wal").stat().st_size if Path(str(database) + "-wal").exists() else 0}

    def _compare_retained_source_layouts(self, before_inventory, after_inventory, before_cut, after_cut,
                                        *, continuations=(), multiway_only=False, progress=None,
                                        position_mode=None, selected_queries=None, position_census=False,
                                        inline_posting_leaves=False, occurrence_factoring=False, query_page_size=3,
                                        capture_cache_diagnostic=False, compact_page_keys=False):
        """Existing physical experiments over explicitly supplied source cuts.

        Immutable source inventories are shared inputs, never index-derived
        expected relations. The caller owns their authentication claim; the
        projection-only control supplies synthetic cuts, not Store custody.
        Unspecified options preserve the authenticated 8/64-owner workloads.
        """
        def report(phase, completed, total):
            if progress is not None:
                progress(phase, completed, total)

        def entries(inventory):
            for scope, source in inventory:
                yield from access_module.source_entries(source, scope)

        def keyed_sources(inventory):
            result = {}
            for scope, source in inventory:
                self.assertIn(scope, ("current_at_cut", "retained_history"))
                key = (scope, source.project_id, source.mission_id, source.kind, source.identity,
                       source.revision, source.origin_commit, tuple(sorted(source.fields)))
                self.assertNotIn(key, result)
                result[key] = (scope, source)
            return result

        def prepare_delta(left=before_inventory, right=after_inventory):
            old, new = keyed_sources(left), keyed_sources(right)
            removed_sources = [value for key, value in old.items() if key not in new or new[key] != value]
            added_sources = [value for key, value in new.items() if key not in old or old[key] != value]
            if occurrence_factoring:
                delta = access_module.OwnerContentDelta(
                    removed_current=tuple(source for scope, source in removed_sources if scope == "current_at_cut"),
                    removed_retained=tuple(source for scope, source in removed_sources if scope == "retained_history"),
                    added_current=tuple(source for scope, source in added_sources if scope == "current_at_cut"),
                    added_retained=tuple(source for scope, source in added_sources if scope == "retained_history"),
                )
            else:
                delta = tuple(entries(removed_sources)), tuple(entries(added_sources))
            return delta, len(removed_sources), len(added_sources)

        if capture_cache_diagnostic:
            self.assertTrue(occurrence_factoring)
            self.assertFalse(continuations)
            self.assertEqual(before_inventory, after_inventory)
            self.assertEqual(before_cut, after_cut)
            initial_delta = preparation = None
        else:
            report(6, 0, 1)
            (initial_delta, removed_sources, added_sources), preparation = self._phase(prepare_delta)
            self.assertGreater(removed_sources, 0)
            report(6, 1, 1)

        def delta_census(removed, added):
            # Compare current-cut memberships ignoring only the revision key.
            # Retained additions are separately counted by the full delta;
            # presence/inventory entries remain in these complete memberships.
            def is_current(directory):
                return directory[0] == "current_field_presence" or directory[3] == "current_at_cut"
            def keyed(values):
                result = {(directory, posting.key[:2]): posting for directory, posting in values
                          if is_current(directory)}
                self.assertEqual(len(result), sum(is_current(directory) for directory, _ in values))
                return result
            old, new = keyed(removed), keyed(added)
            common = old.keys() & new.keys()
            result = {
                "old_current_memberships": len(old), "new_current_memberships": len(new),
                "common_directories": len(common), "added_directories": len(new.keys() - old.keys()),
                "removed_directories": len(old.keys() - new.keys()),
                "common_revision_rekeys": sum(old[key].key != new[key].key for key in common),
                "common_positions_unchanged": sum(old[key].positions == new[key].positions for key in common),
                "common_positions_changed": sum(old[key].positions != new[key].positions for key in common),
                "common_field_length_changed": sum(old[key].field_length != new[key].field_length for key in common),
                "common_source_digest_changed": sum(old[key].payload_digest != new[key].payload_digest for key in common),
            }
            if position_census:
                counts = Counter()
                for key in common:
                    prior, following = old[key], new[key]
                    if key[0][0] != "lexical":
                        continue
                    prior_bytes = len(canonical_json_bytes({"positions": list(prior.positions)}))
                    following_bytes = len(canonical_json_bytes({"positions": list(following.positions)}))
                    oversized = max(prior_bytes, following_bytes) > 4096 // 3
                    equal = prior.positions == following.positions
                    translated = (
                        not equal and len(prior.positions) == len(following.positions)
                        and bool(prior.positions)
                        and all(after - before == following.positions[0] - prior.positions[0]
                                for before, after in zip(prior.positions, following.positions))
                    )
                    counts["lexical_common_memberships"] += 1
                    counts["old_position_offsets"] += len(prior.positions)
                    counts["new_position_offsets"] += len(following.positions)
                    counts["old_absolute_vector_json_bytes"] += prior_bytes
                    counts["new_absolute_vector_json_bytes"] += following_bytes
                    counts["exact_vector_equal"] += int(equal)
                    counts["constant_translation_nonzero"] += int(translated)
                    counts["changed_nontranslation"] += int(not equal and not translated)
                    counts["oversized_common_memberships"] += int(oversized)
                    counts["oversized_exact_vector_equal"] += int(oversized and equal)
                    counts["oversized_constant_translation_nonzero"] += int(oversized and translated)
                    counts["oversized_changed_nontranslation"] += int(oversized and not equal and not translated)
                    counts["equal_vector_changed_field_length"] += int(equal and prior.field_length != following.field_length)
                result["position_vectors"] = dict(counts)
            return result

        def diagnose_delta(delta):
            # Expanded lexical tuples serve the retained diagnostic census,
            # never the occurrence candidate's mutation input. Report their
            # entire cost separately and release them before later phases.
            expansion_cost = None
            if isinstance(delta, access_module.OwnerContentDelta):
                def expand():
                    removed = ((scope, source) for scope, sources in (
                        ("current_at_cut", delta.removed_current),
                        ("retained_history", delta.removed_retained)) for source in sources)
                    added = ((scope, source) for scope, sources in (
                        ("retained_history", delta.added_retained),
                        ("current_at_cut", delta.added_current)) for source in sources)
                    return tuple(entries(removed)), tuple(entries(added))
                (removed, added), expansion_cost = self._phase(expand)
            else:
                removed, added = delta
            counts = len(removed), len(added)
            if continuations:
                if position_census:
                    census, census_cost = self._phase(lambda: delta_census(removed, added))
                else:
                    census, census_cost = delta_census(removed, added), None
            else:
                census = census_cost = None
            return (*counts, census, census_cost, expansion_cost)

        def audit(layout, root, inventory, components):
            if isinstance(layout, layout_fixture._OccurrenceRangeDiscriminator):
                # Compare qualified sources and their freshly derived maps
                # directly; the same graph verifier backs logical iteration.
                # Do not expand source descriptors once for every gram merely
                # to refactor them into their stored occurrence form again.
                return layout.audit_sources(root, inventory, components=components)
            count = 0
            started = time.perf_counter()
            with index_module._SortedEntries(entries(inventory), integrity_error=layout_fixture.IndexIntegrityError) as expected:
                prepared = time.perf_counter()
                for wanted, observed in zip_longest(expected.iter_entries(), layout.iter_entries(root)):
                    self.assertIsNotNone(wanted)
                    self.assertIsNotNone(observed)
                    self.assertEqual((observed[0], observed[1].key), (wanted[0], wanted[1].key))
                    self.assertEqual(observed[1]._canonical_bytes(), wanted[1]._canonical_bytes())
                    count += 1
                compared = time.perf_counter()
            components.update(
                source_derivation_and_sort_seconds=prepared - started,
                ordered_source_graph_comparison_seconds=compared - prepared,
                scratch_cleanup_seconds=time.perf_counter() - compared,
            )
            return count

        def query_sources(inventory, scope, variant, kind="context"):
            return {
                (source.kind, source.identity, source.revision): source
                for source_scope, source in inventory
                if source_scope == scope and source.kind == kind and variant in source.fields
            }

        def query(layout, root, sources, cut, query_text, *, scope="current_at_cut", variant="root",
                  kind="context", field="content", after=None):
            view = layout_fixture._LayoutSearchDiscriminator(layout, root)
            prefix = ("lexical", "project.rh", "mission.1", scope, variant, kind, field)
            found, cursor, page_count = [], after, 0
            # Time only candidate view.page, including its generator close;
            # this is not Store/Host end-to-end latency or a percentile sample.
            # Each page's operation-local authentication cache starts empty;
            # OS/process caches are not reset. Empty pages have their own
            # disjoint bucket; a nonempty page with an input cursor is a
            # continuation, including cases that begin at a supplied cursor.
            page_calls = {name: {"count": 0, "elapsed_seconds": 0.0, "max_elapsed_seconds": 0.0}
                          for name in ("first", "continuation", "empty")}
            while True:
                page_started = time.perf_counter()
                page, more = view.page(prefix, query_text, query_page_size, after=cursor, origin_commit_at_most=cut)
                page_elapsed = time.perf_counter() - page_started
                timing = page_calls["empty" if not page else "first" if cursor is None else "continuation"]
                timing["count"] += 1
                timing["elapsed_seconds"] += page_elapsed
                timing["max_elapsed_seconds"] = max(timing["max_elapsed_seconds"], page_elapsed)
                if isinstance(layout, layout_fixture._MultiwayRangeDiscriminator):
                    self.assertEqual((layout._depth, layout._cache, layout._pending, layout._cache_bytes), (0, {}, {}, 0))
                page_count += 1
                for posting in page:
                    source = sources[posting.key]
                    self.assertIn(query_text.casefold(), source.fields[variant][field].casefold())
                    self.assertLessEqual(posting.origin_commit, cut)
                    self.assertTrue(cursor is None or posting.key > cursor)
                    self.assertEqual((posting.reference, posting.payload_digest, posting.origin_commit),
                                     (source.handle, source.payload_digest, source.origin_commit))
                    self.assertEqual(posting.source_origin_commit,
                                     source.origin_commit if source.source_origin_commit is None else source.source_origin_commit)
                    self.assertEqual(posting.metadata, {"reference": source.reference,
                        "selected_at_commit": source.selected_at_commit, "retired_at_commit": source.retired_at_commit})
                    found.append(posting.key)
                if not more:
                    break
                self.assertTrue(page)
                self.assertTrue(cursor is None or page[-1].key > cursor)
                cursor = page[-1].key
            return {"keys": found, "returned_items": len(found), "pages": page_count,
                    "candidate_page_calls": page_calls}

        if position_mode is not None:
            self.assertFalse(multiway_only)
            self.assertIn(position_mode, ("inline", "oversized_exact", "oversized_compact"))
        if inline_posting_leaves:
            self.assertEqual(position_mode, "oversized_compact")
        if occurrence_factoring:
            self.assertEqual(position_mode, "oversized_compact")
            self.assertFalse(inline_posting_leaves)
        if compact_page_keys:
            self.assertTrue(occurrence_factoring)
        # Each explicit mode needs a fresh schema as well as empty data; the
        # comparison savepoint rolls back rows, not the committed table setup.
        target_name = ("small-layout-control.sqlite3" if position_mode is None
                       else f"small-layout-control-{position_mode}{'-occurrences' if occurrence_factoring else '-inline-leaves' if inline_posting_leaves else ''}.sqlite3")
        target_path = Path(self.temporary.name) / target_name
        rows = []
        with closing(sqlite3.connect(target_path)) as target:
            packed = layout_fixture._PackedPostingDiscriminator(target, leaf_bytes=2048)
            if occurrence_factoring:
                ranges = layout_fixture._OccurrenceRangeDiscriminator(
                    packed, page_bytes=4096, compact_page_keys=compact_page_keys)
            elif position_mode is None:
                ranges = layout_fixture._MultiwayRangeDiscriminator(packed)
            else:
                ranges = layout_fixture._MultiwayRangeDiscriminator(
                    packed, position_mode=position_mode, inline_posting_leaves=inline_posting_leaves)
            target.commit()

            def measure(action, *, classify=False):
                work = None
                def measured_action():
                    nonlocal work
                    result, work = self._phase(action)
                    return result
                result, physical = layout_fixture._measure_layout(
                    self, packed, ranges, measured_action, classify=classify,
                )
                return result, {"physical": physical, "work": work}

            def measure_audit(layout, root, inventory):
                components = {}
                count, costs = measure(lambda: audit(layout, root, inventory, components))
                self.assertTrue(all(value >= 0 for value in components.values()))
                self.assertLessEqual(sum(components.values()), costs["physical"]["elapsed_seconds"])
                # Component boundaries depend on the representation: occurrence
                # comparison freshly derives source grams here; other layouts
                # decode sorted Postings. Neither is isolated graph I/O.
                costs["audit_components"] = components
                return count, costs

            def measure_query(layout, root, inventory, case):
                self.assertIn(len(case), (5, 8))
                name, text, selected_scope, projection, selected_cut = case[:5]
                kind, field, after = ("context", "content", None) if len(case) == 5 else case[5:]
                sources = query_sources(inventory, selected_scope, projection, kind)
                expected = sorted(key for key, source in sources.items()
                                  if text.casefold() in source.fields[projection][field].casefold()
                                  and source.origin_commit <= selected_cut
                                  and (after is None or key > after))
                result, work = measure(lambda: query(layout, root, sources, selected_cut,
                    text, scope=selected_scope, variant=projection, kind=kind, field=field, after=after))
                self.assertEqual(result.pop("keys"), expected)
                self.assertEqual(work["physical"]["new_objects"], 0)
                self.assertEqual(work["physical"]["new_encoded_bytes"], 0)
                return {"source_cut": selected_cut, **result, **work}

            def occurrence_role_census():
                # Actual stored bytes, not the old broad 'posting' category.
                # This read-only scan is measured separately from build/audit.
                roles = {name: {"objects": 0, "encoded_bytes": 0,
                    "leaf_objects": 0, "leaf_encoded_bytes": 0,
                    "branch_objects": 0, "branch_encoded_bytes": 0}
                    for name in ("field_map", "current", "events", "heads", "occurrences",
                                 "ordinary_inventory", "ordinary_presence", "ordinary_directory",
                                 "manifest", "source", "vector", "overflow")}
                for role, kind, count, size in target.execute(
                    "SELECT CASE WHEN kind IN ('source','range-source') THEN 'source' "
                    "WHEN kind='range-position-vector' THEN 'vector' "
                    "WHEN json_extract(body,'$.scope[0]')='overflow' THEN 'overflow' "
                    "WHEN json_extract(body,'$.scope[0]')='occurrence-field-map' THEN 'field_map' "
                    "WHEN json_extract(body,'$.scope[0]')='occurrence-experiment' "
                    "THEN COALESCE(json_extract(body,'$.scope[1]'),'manifest') "
                    "WHEN json_extract(body,'$.scope[0]')='owner_inventory' THEN 'ordinary_inventory' "
                    "WHEN json_extract(body,'$.scope[0]')='current_field_presence' THEN 'ordinary_presence' "
                    "WHEN json_extract(body,'$.scope')='[]' THEN 'ordinary_directory' ELSE 'unexpected' END, "
                    "kind,COUNT(*),SUM(length(CAST(body AS BLOB))) "
                    "FROM packed_posting_experiment GROUP BY 1,2"
                ):
                    self.assertIn(role, roles)
                    values = roles[role]
                    values["objects"] += count
                    values["encoded_bytes"] += size
                    if kind in ("range-cell", "range-branch"):
                        prefix = "leaf" if kind == "range-cell" else "branch"
                        values[prefix + "_objects"] += count
                        values[prefix + "_encoded_bytes"] += size
                self.assertEqual((sum(item["objects"] for item in roles.values()),
                                  sum(item["encoded_bytes"] for item in roles.values())),
                                 layout_fixture._layout_totals(target))
                return roles

            def extent():
                count, size = layout_fixture._layout_totals(target)
                return {"objects": count, "encoded_bytes": size,
                        "sqlite_logical_bytes": target.execute("PRAGMA page_count").fetchone()[0]
                            * target.execute("PRAGMA page_size").fetchone()[0],
                        "database_file_bytes": target_path.stat().st_size,
                        "journal_file_bytes": Path(str(target_path) + "-journal").stat().st_size
                            if Path(str(target_path) + "-journal").exists() else 0}

            def affected_page_counts(body, counts, *, encoded_bytes=None):
                # Whole encoded pages can contain both owners. Do not charge
                # their entire byte cost to either logical membership subset.
                category = "structural_source_overflow"
                if (body["kind"] == "range-cell" and body["scope"] not in ([], ["overflow"])
                        and body["entries"]):
                    affected = sum(item["key"][:2] == ["context", "context.index-control.00"]
                                   for item in body["entries"])
                    unrelated = len(body["entries"]) - affected
                    counts["affected_owner_memberships"] += affected
                    counts["unrelated_owner_memberships"] += unrelated
                    category = "mixed" if affected and unrelated else "affected_only" if affected else "unrelated_only"
                counts[category + "_objects"] += 1
                counts[category + "_encoded_bytes"] += (len(canonical_json_bytes(body))
                    if encoded_bytes is None else encoded_bytes)

            def measure_update(layout, root, delta):
                def apply_delta():
                    if isinstance(layout, layout_fixture._OccurrenceRangeDiscriminator):
                        self.assertIsInstance(delta, access_module.OwnerContentDelta)
                        return layout.replace_source(root, delta)
                    return layout.replace_source(root, *delta)
                if not multiway_only:
                    return measure(apply_delta, classify=True)
                boundary = target.execute("SELECT COALESCE(MAX(rowid),0) FROM packed_posting_experiment").fetchone()[0]
                loaded, persisted = Counter(), Counter()

                def update():
                    original_load = packed._load_record
                    def observed_load(digest, kind):
                        record = original_load(digest, kind)
                        affected_page_counts(record[0], loaded, encoded_bytes=record[1])
                        return record
                    with mock.patch.object(packed, "_load_record", new=observed_load):
                        return apply_delta()

                changed, costs = measure(update, classify=True)
                # Classification scans only newly inserted immutable objects,
                # outside measured update time; staged hashes are not writes.
                for (body,) in target.execute("SELECT body FROM packed_posting_experiment WHERE rowid>?", (boundary,)):
                    affected_page_counts(json.loads(body), persisted)
                self.assertEqual(sum(value for key, value in persisted.items() if key.endswith("_objects")),
                                 costs["physical"]["new_objects"])
                self.assertEqual(sum(value for key, value in persisted.items() if key.endswith("_encoded_bytes")),
                                 costs["physical"]["new_encoded_bytes"])
                costs["owner_affinity"] = {"loaded_objects": dict(loaded), "new_persisted_objects": dict(persisted)}
                return changed, costs

            if position_mode is not None:
                variant = (7 if compact_page_keys else 6 if occurrence_factoring else 5 if inline_posting_leaves else
                           {"inline": 1, "oversized_exact": 3, "oversized_compact": 4}[position_mode])
                selected_layouts = ((variant, ranges),)
            else:
                selected_layouts = ((1, ranges),) if multiway_only else tuple(enumerate((packed, ranges)))
            for layout_number, (variant, layout) in enumerate(selected_layouts):
                target.execute("SAVEPOINT layout_control")
                try:
                    costs, query_costs = {}, {}
                    source_build_count = None
                    def build():
                        nonlocal source_build_count
                        if isinstance(layout, layout_fixture._OccurrenceRangeDiscriminator):
                            built = layout.build(before_inventory)
                            # Unique memberships freshly derived from supplied
                            # sources, not candidate node/object cardinality.
                            # Saved-root audit still independently proves them.
                            source_build_count = layout.bootstrap_buffers["logical_memberships"]
                            return built
                        with index_module._SortedEntries(entries(before_inventory),
                                                        integrity_error=layout_fixture.IndexIntegrityError) as ordered:
                            if continuations:
                                # Provisional independent input cardinality,
                                # not graph equality or an audit substitute.
                                source_build_count = sum(count for _directory, count in ordered.groups())
                            return layout.build(ordered)

                    report(7, 0, 1)
                    root, costs["build"] = measure(build, classify=True)
                    initial_extent = extent()
                    if capture_cache_diagnostic:
                        report(7, 1, 1)
                        report(11, 0, 1)
                        roles, census_cost = self._phase(occurrence_role_census)
                        report(11, 1, 1)
                        report(9, 0, 1)
                        count, costs["initial_source_audit"] = measure_audit(layout, root, before_inventory)
                        self.assertEqual(count, source_build_count)
                        report(9, 1, 1)
                        self.assertEqual(len(selected_queries), 3)
                        self.assertTrue(all(case[4] == before_cut for case in selected_queries))
                        original_limits = layout.cache_items_limit, layout.cache_bytes_limit
                        self.assertEqual(original_limits, (128, 2 * 1024 * 1024))
                        report(10, 0, 6)
                        try:
                            for configuration, (items, byte_limit) in enumerate((original_limits, (1024, 8 * 1024 * 1024))):
                                layout.cache_items_limit, layout.cache_bytes_limit = items, byte_limit
                                for ordinal, case in enumerate(selected_queries, 1):
                                    self.assertEqual((layout._cache, layout._pending, layout._depth), ({}, {}, 0))
                                    layout.peak_cache_items = layout.peak_cache_bytes = 0
                                    result = measure_query(layout, root, before_inventory, case)
                                    result.update(cache_configuration=configuration, cache_items_limit=items,
                                        cache_encoded_bytes_limit=byte_limit, cache_peak_items=layout.peak_cache_items,
                                        cache_peak_encoded_bytes=layout.peak_cache_bytes)
                                    query_costs[f"configuration_{configuration}_{case[0]}"] = result
                                    report(10, configuration * 3 + ordinal, 6)
                        finally:
                            layout.cache_items_limit, layout.cache_bytes_limit = original_limits
                        final_extent = extent()
                        # Reads may cause SQLite to spill earlier uncommitted
                        # dirty pages. Physical file/journal extent is observed,
                        # not mistaken for a mutation of the logical index.
                        for key in ("objects", "encoded_bytes", "sqlite_logical_bytes"):
                            self.assertEqual(final_extent[key], initial_extent[key])
                        rows.append({"variant": variant, "diagnostic_only": 1, "source_cut": before_cut,
                            "source_visits": len(before_inventory), "memberships": count,
                            "independent_relation_equal": 1, "phases": costs, "role_census": roles,
                            "role_census_work": census_cost, "queries": query_costs,
                            "page_payload_bytes": layout.page_bytes,
                            "extents": {"after_build": initial_extent, "after_reads": final_extent}})
                        continue
                    if continuations:
                        before_count = source_build_count
                    else:
                        before_count, costs["before_source_audit"] = measure_audit(layout, root, before_inventory)
                    report(7, 1, 1)
                    report(8, 0, 3)
                    changed_root, costs["update"] = measure_update(layout, root, initial_delta)
                    changed_extent = extent()
                    (removed_memberships, added_memberships, initial_census,
                     initial_census_cost, initial_expansion_cost) = diagnose_delta(initial_delta)
                    self.assertGreater(removed_memberships, 0)
                    self.assertGreater(added_memberships, removed_memberships)
                    if continuations:
                        after_count = before_count - removed_memberships + added_memberships
                    else:
                        after_count, costs["after_source_audit"] = measure_audit(layout, changed_root, after_inventory)
                        old_count, costs["old_root_source_audit"] = measure_audit(layout, root, before_inventory)
                        self.assertEqual(old_count, before_count)
                    self.assertEqual(after_count, before_count - removed_memberships + added_memberships)
                    if layout_number == len(selected_layouts) - 1:
                        # No later layout needs this exact shared input. Keep
                        # only its numeric census/counts, not completed dense
                        # position tuples through later updates and audits.
                        del initial_delta
                    report(8, 1, 3)
                    successive_updates, old_roots = [], [(root, before_inventory, before_cut, before_count)]
                    latest_root, latest_inventory, latest_cut, latest_count = changed_root, after_inventory, after_cut, after_count
                    for update_number, (next_cut, next_inventory) in enumerate(continuations, 2):
                        old_roots.append((latest_root, latest_inventory, latest_cut, latest_count))
                        (next_delta, removed_count, added_count), delta_cost = self._phase(
                            lambda: prepare_delta(latest_inventory, next_inventory))
                        next_root, update_cost = measure_update(layout, latest_root, next_delta)
                        (removed_size, added_size, census, census_cost, expansion_cost) = diagnose_delta(next_delta)
                        next_count = latest_count - removed_size + added_size
                        successive_updates.append({
                            "before_cut": latest_cut, "after_cut": next_cut,
                            "before_sources": len(latest_inventory), "after_sources": len(next_inventory),
                            "before_memberships": latest_count, "after_memberships": next_count,
                            "removed_sources": removed_count, "added_sources": added_count,
                            "removed_memberships": removed_size, "added_memberships": added_size,
                            "source_delta_preparation": delta_cost, "update": update_cost,
                            "extent": extent(), "current_delta_census": census,
                            **({"diagnostic_delta_expansion": expansion_cost} if expansion_cost is not None else {}),
                            **({"position_census_work": census_cost} if position_census else {}),
                        })
                        del next_delta
                        latest_root, latest_inventory, latest_cut, latest_count = next_root, next_inventory, next_cut, next_count
                        report(8, update_number, 3)
                    post_update_cut_audits = []
                    if continuations:
                        # Each exact root is independently checked once AFTER
                        # all later writes, proving both source equality and
                        # old-root preservation without repeated full audits.
                        all_roots = old_roots + [(latest_root, latest_inventory, latest_cut, latest_count)]
                        verified_counts = {}
                        report(9, 0, 4)
                        for audit_number, (saved_root, inventory, saved_cut, expected_count) in enumerate(all_roots, 1):
                            count, audit_cost = measure_audit(layout, saved_root, inventory)
                            self.assertEqual(count, expected_count)
                            verified_counts[saved_cut] = count
                            post_update_cut_audits.append({"source_cut": saved_cut, "memberships": count,
                                "is_old_root": int(saved_cut != latest_cut),
                                "independent_relation_equal": 1, "audit": audit_cost})
                            report(9, audit_number, 4)
                        before_count, after_count = verified_counts[before_cut], verified_counts[after_cut]
                        latest_count = verified_counts[latest_cut]
                        for update in successive_updates:
                            update["before_memberships"] = verified_counts[update["before_cut"]]
                            update["after_memberships"] = verified_counts[update["after_cut"]]
                            update["independent_relation_equal_after_all_updates"] = 1
                    # The rejected whole-manifest query measurements are
                    # retained at source checkpoint 0000000000; do not repeat
                    # their expensive full-manifest reads in this next pass.
                    if selected_queries is None:
                        query_cases = (
                            ("literal", "finite interface", "current_at_cut", "root", before_cut),
                            ("short_casefold", "ß", "current_at_cut", "root", before_cut),
                            ("rare", "only-owner-07", "current_at_cut", "root", before_cut),
                            ("broad", "controlcase", "current_at_cut", "root", before_cut),
                            ("absent", "absent-control-query-987654321", "current_at_cut", "root", before_cut),
                            ("updated", "local-delta-control", "current_at_cut", "root", after_cut),
                            ("retained_updated", "local-delta-control", "retained_history", "root", after_cut),
                            ("delegated_short", "ß", "current_at_cut", "delegated", after_cut),
                        ) if variant else ()
                        if variant:
                            sources = query_sources(before_inventory, "current_at_cut", "root")
                            self.assertFalse(any("local-delta-control" in source.fields["root"]["content"]
                                                 for source in sources.values()))
                            query_cases += (("old_root_updated", "local-delta-control", "current_at_cut", "root", before_cut),)
                        if continuations:
                            query_cases += (
                                ("final_equal_length", "term999", "current_at_cut", "root", latest_cut),
                                ("final_shift", "offset-shift-control", "current_at_cut", "root", latest_cut),
                                ("final_retained_equal_length", "term999", "retained_history", "root", latest_cut),
                            )
                        query_total = 12
                    else:
                        query_cases = selected_queries
                        query_total = len(query_cases)
                    roots_by_cut = {cut: (saved_root, inventory) for saved_root, inventory, cut, _count
                                    in old_roots + [(latest_root, latest_inventory, latest_cut, latest_count)]}
                    self.assertEqual(len({case[0] for case in query_cases}), len(query_cases))
                    report(10, 0, query_total)
                    for query_number, case in enumerate(query_cases, 1):
                        name, selected_cut = case[0], case[4]
                        selected_root, selected_inventory = roots_by_cut[selected_cut]
                        query_costs[name] = measure_query(layout, selected_root, selected_inventory, case)
                        report(10, query_number, query_total)
                    row = {"variant": variant, "before_cut": before_cut, "after_cut": after_cut,
                           "before_sources": len(before_inventory), "after_sources": len(after_inventory),
                           "before_memberships": before_count, "after_memberships": after_count,
                           "removed_sources": removed_sources, "added_sources": added_sources,
                           "removed_memberships": removed_memberships, "added_memberships": added_memberships,
                           "independent_relation_equal": 1, "old_root_equal": 1,
                           "phases": costs, "query_measurements_available": int(bool(variant)),
                           "extents": {"after_build": initial_extent, "after_update": changed_extent}}
                    if initial_expansion_cost is not None:
                        row["initial_diagnostic_delta_expansion"] = initial_expansion_cost
                    if variant:
                        self.assertEqual((ranges._cache, ranges._pending, ranges._depth), ({}, {}, 0))
                        row.update(queries=query_costs, query_page_local_reuse=1,
                                   page_payload_bytes=ranges.page_bytes, cache_peak_items=ranges.peak_cache_items,
                                   cache_peak_encoded_bytes=ranges.peak_cache_bytes,
                                   cache_items_limit=ranges.cache_items_limit,
                                   cache_encoded_bytes_limit=ranges.cache_bytes_limit)
                    if continuations:
                        row.update(successive_updates=successive_updates, post_update_cut_audits=post_update_cut_audits,
                                   final_cut=latest_cut, final_memberships=latest_count,
                                   initial_current_delta_census=initial_census)
                        if position_census:
                            row["initial_position_census_work"] = initial_census_cost
                    rows.append(row)
                finally:
                    target.execute("ROLLBACK TO layout_control")
                    target.execute("RELEASE layout_control")
                    self.assertEqual(layout_fixture._layout_totals(target), (0, 0))
        return rows, preparation

    def _index_context_treatments(self, owner, *, account_codepoints=2048):
        """The unchanged shared-term recipe, without Store publication."""
        treatments = {}
        qualification = "Synthetic finite interface only; uniform extension requires another argument."
        for ordinal in range(8):
            words = " ".join(f"controlcase Straße finite interface term{number:03d}" for number in range(64))
            account = (words * 2)[:account_codepoints]
            if owner == 7 and ordinal == 7:
                account += " only-owner-07"
            treatments[f"part{ordinal}"] = self._scientific_treatment(account, qualifications=[qualification])
        return treatments

    def _construct_index_contexts(self, epoch, owners, *, progress=None):
        records = {}
        for owner in range(owners):
            treatments = self._index_context_treatments(owner)
            identity = f"context.index-control.{owner:02d}"
            records[identity] = self._scientific_context(epoch, identity, treatments)
            if progress is not None:
                progress(owner + 1)
        return records

    def test_small_current_codec_build_query_update_and_independent_audit(self):
        epoch = self._start()
        phases = {}
        extents = {"before": self._extent()}
        records, phases["ordinary_store_construction"] = self._phase(lambda: self._construct_index_contexts(epoch, 8))
        extents["after_construction"] = self._extent()
        fields = {}
        payload_bytes = 0
        projected_bytes = Counter()
        for identity, record in records.items():
            reference = {"kind": "context", "identity": identity, "revision": record.revision,
                         "payload_sha256": record.payload_digest}
            payload_bytes += len(canonical_json_bytes(record.record.document))
            fields[identity] = projection_module.project_root_owner_fields(reference, record.record.document)
            for variant, projected in (
                ("root", fields[identity]),
                ("delegated", projection_module.project_delegated_owner_fields(reference, record.record.document)),
            ):
                projected_bytes[variant] += sum(len(value.encode("utf-8")) for value in projected.values())
        self.assertGreaterEqual(sum(projected_bytes.values()), 256 * 1024)
        self.assertLess(sum(projected_bytes.values()), 384 * 1024)
        # Full Store verification authenticates source inventory independently
        # of the derived index. Do not replace it with graph-only self-checking.
        with mock.patch.object(access_module, "verify_owner_content_relation", wraps=access_module.verify_owner_content_relation) as audit:
            _, phases["independent_store_audit"] = self._phase(self.store.verify_integrity, routine=False)
            self.assertGreater(audit.call_count, 0)

        scratch = Path(self.temporary.name) / "small-index-control.sqlite3"
        cut = int(self.store.read_metadata()["current_project_commit"])

        def with_sources(action, selected_cut=cut):
            with self.store.direct_recovery_read_scope():
                source = self.store._direct_recovery_read_connection.get()
                return action(
                    access_module.iter_authenticated_sources(source, project_id="project.rh", source_project_commit=selected_cut, revision_scope="retained_history"),
                    access_module.iter_authenticated_sources(source, project_id="project.rh", source_project_commit=selected_cut, revision_scope="current_at_cut"),
                )

        def bulk_build():
            with closing(sqlite3.connect(scratch)) as target, target:
                target.row_factory = sqlite3.Row
                # This is the same private node-table shape, not a fake Store or
                # a migration receipt. Only the real bulk index owner runs here.
                target.execute("CREATE TABLE owner_content_index_node (node_digest TEXT PRIMARY KEY NOT NULL CHECK(length(node_digest)=64), node_kind TEXT NOT NULL CHECK(node_kind IN ('range-cell','range-branch','range-source','range-position-vector')), node_json TEXT NOT NULL)")
                target.execute("BEGIN")
                return with_sources(lambda retained, current: access_module.bootstrap_owner_content_index(
                    target, project_id="project.rh", source_project_commit=cut,
                    retained_sources=retained, current_sources=current))

        descriptor, phases["bulk_authenticate_sort_build_commit"] = self._phase(bulk_build)
        extents["bulk_target"] = self._extent(scratch)
        self.assertGreater(extents["bulk_target"]["index_node_rows"], 0)

        def audit_bulk():
            with closing(sqlite3.connect(f"{scratch.as_uri()}?mode=ro", uri=True)) as target:
                target.row_factory = sqlite3.Row
                return with_sources(lambda retained, current: access_module.verify_owner_content_relation(
                    target, descriptor=descriptor, retained_sources=retained, current_sources=current))

        _, phases["independent_bulk_source_audit"] = self._phase(audit_bulk, routine=False)
        queries = {}
        for name, query in (("literal", "finite interface"), ("short_casefold", "ß"),
                            ("rare", "only-owner-07"), ("broad", "controlcase"),
                            ("absent", "absent-control-query-987654321")):
            expected = {f"context:{identity}@1" for identity, projected in fields.items()
                        if query.casefold() in projected["content"].casefold()}
            pages, work = self._phase(lambda: self._all_search_pages(
                epoch, query=query, kinds=["context"], fields=["content"], page_size=3))
            self.assertEqual(set(pages.pop("handles")), expected)
            self.assertEqual(work["counts"].get("write_sql_statements", 0), 0)
            queries[name] = {"source_cut": cut, "returned_items": len(expected), **pages, **work}

        def retain_inventory(selected_cut):
            return with_sources(lambda retained, current: tuple(
                (scope, source) for scope, sources in (("retained_history", retained), ("current_at_cut", current))
                for source in sources
            ), selected_cut)

        # Current-scope enumeration requires the physical current cut: capture
        # it before the real patch, never reconstruct it from later head rows.
        before_inventory, phases["layout_before_source_authentication"] = self._phase(lambda: retain_inventory(cut))
        before = records["context.index-control.00"]
        replacement = deep_thaw(before.record.document["treatments"]["part0"])
        replacement["account"] += " local-delta-control"
        request = self._local_treatment_patch(before, "part0", replacement)
        after, phases["one_treatment_delta"] = self._phase(lambda: self._publish_local_patch(epoch, request))
        self.assertEqual(after.revision, before.revision + 1)
        self.assertEqual(after.record.document["treatments"]["part1"], before.record.document["treatments"]["part1"])
        old, phases["retained_exact_revision_read"] = self._phase(lambda: self._query(
            epoch, "read", ids=["context:context.index-control.00@1"]))
        self.assertEqual(old["items"][0]["status"], "readable")
        self.assertNotIn("local-delta-control", old["items"][0]["readable_content"])
        changed = self._all_search_pages(epoch, query="local-delta-control", kinds=["context"], fields=["content"], page_size=3)
        self.assertEqual(changed["handles"], ["context:context.index-control.00@2"])
        _, phases["post_delta_independent_audit"] = self._phase(self.store.verify_integrity, routine=False)
        extents["after_delta"] = self._extent()
        after_cut = int(self.store.read_metadata()["current_project_commit"])
        after_inventory, phases["layout_after_source_authentication"] = self._phase(lambda: retain_inventory(after_cut))
        layouts, phases["layout_delta_preparation"] = self._compare_retained_source_layouts(
            before_inventory, after_inventory, cut, after_cut,
        )
        print("CUMULATIVE_INDEX_CONTROL=" + json.dumps({"measurements": [{
            "owners": 8, "treatments_per_owner": 8,
            "unique_context_payload_bytes": payload_bytes,
            "authorized_projected_field_bytes": dict(projected_bytes),
            "initial_current_plus_retained_field_membership_bytes": 2 * sum(projected_bytes.values()),
            "bulk_index_node_rows_including_genesis": extents["bulk_target"]["index_node_rows"],
            "small_patch_request_bytes": len(canonical_json_bytes(request)),
            "phases": phases, "queries": queries, "extents": extents, "experimental_layouts": layouts,
            }],
            "limits": [
                "Synthetic ~256 KiB authorized-field development rung; no production source-shape or scale qualification.",
                "Ordinary construction includes real owner publication; bulk build is a fresh private index from authenticated real Store sources, not an offline migration or deployment proof.",
                "Bulk scope includes small genesis owners; its node-row count measures physical stored rows, not logical memberships or the five-role manifest count. Reported Context payload/field bytes describe only the eight added Contexts.",
                "Instrumented timings include counters and source authentication; cache state is uncontrolled and phases share one process.",
                "Peak RSS is process-lifetime high water after each phase, not phase allocation. Block counters are OS blocks; Linux IO counters are process observations, not corpus size.",
                "Extent inspection is outside phase timing/resource deltas; database/node totals include retained historical roots and exclude temporary sort peak storage.",
                "No new codec, complete growth qualification, provider experiment, production preparation or performance threshold is selected by this control.",
                "Experimental rows reuse the existing whole-manifest and multiway test layouts over authenticated before/after inventories, including genesis; they do not replace the Store's active codec. Each starts with an empty private object table under savepoint rollback.",
                "Source authentication and source-delta projection are shared, separately measured preparation. Experimental builds/audits include source-to-posting projection and sort; updates include qualified explicit-delta application but not that shared preparation.",
                "Experimental expected relations are independently source-derived, never read from either index. Current/retained inventory, presence, qualification and both root/delegated projections are fully compared, including old roots after update.",
                "Only candidate queries are remeasured; rejected whole-manifest evidence remains at source 0000000000. The five baseline cases use Store's same before cut. Candidate pages reuse production positional search with bounded page-local authentication, unchanged checks, source-body checks and keyset pages; no public cursor/authorization or migration qualification.",
                "Experimental encodings remain test-only and unchanged, with fixture-materialized source inventories/deltas/staged graphs and oversized decoded values. Candidate cache limits remain 128 entries/2MiB encoded accounting, not RSS; explicit generator close clears them after every page/error, never across pages.",
                "Experimental directory bytes combine directory cells/branches or the control manifest; posting/source/overflow are disjoint. Hash attribution includes transient/reused encodings, not only new persisted writes; counters themselves add timing/memory cost.",
                "Private-layout extents are observed inside uncommitted savepoints: encoded rows are exact, while database/journal/page counts are not durable commit/checkpoint costs; rollback may retain allocated file space. Actual Store extents remain separate.",
                "Experimental physical elapsed includes inner work/resource observation; inner intervals exclude extent/category inspection. Inner work SQL/VM counts cover newly opened sorter connections, not the reused target; physical object SELECT counters cover that target. Retained before-inventory changes memory versus earlier runs.",
                "Experimental query expected sets are prepared outside timing and never choose index candidates. Returned-body checks use already authenticated source inventories, not per-query Store reads; body/auth acquisition costs are reported in the shared preparation phases.",
            ],
        }, sort_keys=True), flush=True)

    def test_64_owner_current_codec_and_multiway_revision_growth(self):
        """Named development selection; raw unittest discovery includes it."""
        started = time.perf_counter()
        epoch = self._start()
        self._report_fixture_progress(0, 0, 64)
        records, construction = self._phase(lambda: self._construct_index_contexts(
            epoch, 64, progress=lambda completed: self._report_fixture_progress(0, completed, 64)))
        extents = {"after_construction": self._extent()}
        phases, cuts, inventories, summaries, queries, revisions = {}, [], [], [], {}, []
        identity = "context.index-control.00"

        def inventory():
            cut = int(self.store.read_metadata()["current_project_commit"])
            with self.store.direct_recovery_read_scope():
                source = self.store._direct_recovery_read_connection.get()
                result = tuple((scope, item)
                    for scope in ("retained_history", "current_at_cut")
                    for item in access_module.iter_authenticated_sources(source, project_id="project.rh",
                        source_project_commit=cut, revision_scope=scope))
            return cut, result

        def source_summary(cut, sources):
            counts = Counter(source_projections=len(sources))
            owners, owner_revisions = set(), set()
            for scope, source in sources:
                owners.add((source.kind, source.identity))
                owner_revisions.add((source.kind, source.identity, source.revision))
                counts[scope + "_source_projections"] += 1
                for variant, fields in source.fields.items():
                    size = sum(len(text.encode("utf-8")) for text in fields.values())
                    counts[scope + "_" + variant + "_field_bytes"] += size
                    counts[scope + "_field_bytes"] += size
                    counts[scope + "_fields"] += len(fields)
                    if source.kind == "context":
                        counts[scope + "_context_field_bytes"] += size
                    affected = "affected_owner" if (source.kind, source.identity) == ("context", identity) else "unrelated_owners"
                    counts[scope + "_" + affected + "_field_bytes"] += size
            return {"source_cut": cut, "unique_owners": len(owners), "unique_owner_revisions": len(owner_revisions),
                    "current_plus_retained_field_bytes": counts["current_at_cut_field_bytes"] + counts["retained_history_field_bytes"],
                    **dict(counts)}

        def capture(label):
            (cut, sources), phases[label + "_source_authentication"] = self._phase(inventory)
            cuts.append(cut)
            inventories.append(sources)
            summaries.append(source_summary(cut, sources))
            return cut, sources

        def public_queries(label, sources, cases, *, progress=None):
            current = {source.handle: source for scope, source in sources
                       if scope == "current_at_cut" and source.kind == "context"}
            observed = {}
            for query_number, (name, text) in enumerate(cases, 1):
                expected = {key for key, source in current.items()
                            if text.casefold() in source.fields["root"]["content"].casefold()}
                result, cost = self._phase(lambda: self._all_search_pages(
                    epoch, query=text, kinds=["context"], fields=["content"], page_size=3))
                self.assertEqual(set(result.pop("handles")), expected)
                self.assertEqual(cost["counts"].get("write_sql_statements", 0), 0)
                observed[name] = {"source_cut": cuts[-1], "returned_items": len(expected), **result, **cost,
                                  "elapsed_seconds_per_page": cost["instrumented_elapsed_seconds"] / result["pages"]}
                if progress is not None:
                    progress(query_number)
            queries[label] = observed

        self._report_fixture_progress(1, 0, 1)
        _, initial = capture("initial")
        actual_initial_bytes = summaries[0]["current_at_cut_context_field_bytes"]
        self.assertGreaterEqual(actual_initial_bytes, 2 * 1024 * 1024)
        self.assertLess(actual_initial_bytes, 3 * 1024 * 1024)
        self._report_fixture_progress(1, 1, 1)
        self._report_fixture_progress(2, 0, 5)
        public_queries("initial", initial, (
            ("literal", "finite interface"), ("short_casefold", "ß"),
            ("rare", "only-owner-07"), ("broad", "controlcase"),
            ("absent", "absent-control-query-987654321"),
        ), progress=lambda completed: self._report_fixture_progress(2, completed, 5))
        before = records[identity]
        old_records = [before]
        self._report_fixture_progress(3, 0, 3)
        for ordinal, label in enumerate(("local_append", "equal_length", "offset_shift"), 1):
            replacement = deep_thaw(before.record.document["treatments"]["part0"])
            previous_account = replacement["account"]
            if label == "local_append":
                replacement["account"] += " local-delta-control"
            elif label == "equal_length":
                self.assertIn("term000", previous_account)
                replacement["account"] = previous_account.replace("term000", "term999", 1)
                self.assertEqual(len(replacement["account"].encode("utf-8")), len(previous_account.encode("utf-8")))
            else:
                replacement["account"] = "offset-shift-control " + previous_account
            request = self._local_treatment_patch(before, "part0", replacement)
            after, cost = self._phase(lambda: self._publish_local_patch(epoch, request))
            self.assertEqual(after.revision, before.revision + 1)
            self.assertEqual(
                {key: value for key, value in after.record.document["treatments"].items() if key != "part0"},
                {key: value for key, value in before.record.document["treatments"].items() if key != "part0"},
            )
            self.assertEqual(
                {key: value for key, value in after.record.document["treatments"]["part0"].items() if key != "account"},
                {key: value for key, value in before.record.document["treatments"]["part0"].items() if key != "account"},
            )
            cut, sources = capture(label)
            # Assert equality of actual authenticated unrelated sources, not
            # just an unchanged source count or assumed owner boundary.
            def unrelated(items):
                return {(scope, source.kind, source.identity, source.revision): source for scope, source in items
                        if (source.kind, source.identity) != ("context", identity)}
            self.assertEqual(unrelated(inventories[-2]), unrelated(sources))
            revisions.append({"ordinal": ordinal, "before_revision": before.revision, "after_revision": after.revision,
                "before_cut": cuts[-2], "after_cut": cut, "patch_request_bytes": len(canonical_json_bytes(request)),
                "before_account_bytes": len(previous_account.encode("utf-8")),
                "after_account_bytes": len(replacement["account"].encode("utf-8")),
                "unrelated_authenticated_sources_equal": 1, "store_update": cost})
            extents[label] = self._extent()
            cases = [("updated", "local-delta-control"), ("rare", "only-owner-07")]
            if ordinal >= 2:
                cases.append(("equal_length", "term999"))
            if ordinal == 3:
                cases.append(("offset_shift", "offset-shift-control"))
            public_queries(label, sources, cases)
            old_records.append(after)
            before = after
            self._report_fixture_progress(3, ordinal, 3)
        # One final real Store audit covers its own graph/history; candidate
        # source equality does not stand in for this distinct guarantee.
        self._report_fixture_progress(4, 0, 1)
        _, phases["final_independent_store_audit"] = self._phase(self.store.verify_integrity, routine=False)
        self._report_fixture_progress(4, 1, 1)
        def retained_reads():
            for read_number, record in enumerate(old_records, 1):
                result = self._query(epoch, "read", ids=[f"context:{identity}@{record.revision}"])
                self.assertEqual(result["items"][0]["status"], "readable")
                body = result["items"][0]["readable_content"]
                self.assertEqual("local-delta-control" in body, record.revision >= 2)
                self.assertEqual("term999" in body, record.revision >= 3)
                self.assertEqual("offset-shift-control" in body, record.revision >= 4)
                self._report_fixture_progress(5, read_number, 4)
        self._report_fixture_progress(5, 0, 4)
        _, phases["retained_exact_revision_reads"] = self._phase(retained_reads)
        preparation_elapsed = time.perf_counter() - started
        layouts, delta_preparation = self._compare_retained_source_layouts(
            inventories[0], inventories[1], cuts[0], cuts[1],
            continuations=tuple(zip(cuts[2:], inventories[2:])), multiway_only=True,
            progress=self._report_fixture_progress,
        )
        self.assertEqual(len(layouts), 1)
        self.assertEqual(layouts[0]["variant"], 1)
        for result in layouts[0]["queries"].values():
            result["elapsed_seconds_per_page"] = result["physical"]["elapsed_seconds"] / result["pages"]
        print("CUMULATIVE_INDEX_SCALE_CONTROL=" + json.dumps({"measurements": [{
            "owners": 64, "treatments_per_owner": 8, "account_characters_before_markers": 2048,
            "fixture_preparation_elapsed_seconds": preparation_elapsed,
            "ordinary_store_construction": construction, "source_cuts": summaries,
            "store_revisions": revisions, "store_queries": queries, "store_extents": extents,
            "source_phases": phases, "initial_delta_preparation": delta_preparation,
            "experimental_layouts": layouts, "total_elapsed_seconds": time.perf_counter() - started,
        }], "limits": [
            "Explicit 64-owner development selection; raw unittest discovery includes it. Not a production workload, accepted SLO or full-growth qualification.",
            "Actual scoped source/field bytes and memberships are measured, including genesis/current/retained/root/delegated distinctions; anticipated ~2MiB is not input evidence.",
            "One real Store construction and one multiway build carry three real same-owner revisions. No repeated whole-manifest matrix or fresh production bulk build is included.",
            "Final Store integrity is distinct from candidate audit. Each candidate root/cut is independently source-audited exactly once after all updates, including old roots. Provisional input/delta counts are verified before emission; no index supplies its own expected relation.",
            "Equal-length correction and early insertion separate revision/header changes from offset/length changes. Other authenticated owners and exact qualifications stay unchanged; no owner fragmentation is proposed.",
            "Current-delta census includes lexical, inventory and presence memberships, ignoring only revision in matching keys. Position/length/digest counters overlap; they are not disjoint byte allocations or unique grams.",
            "Whole-page owner affinity distinguishes affected-only, unrelated-only and mixed posting cells; structural/source/overflow costs are unassigned. Loaded visits include repeats; new persisted rows count actual inserted objects, not staged hashes.",
            "Affinity classification canonicalizes loaded bodies inside update timing and inspects new rows outside it. Diagnostic overhead prevents bare timing comparisons with earlier controls lacking this instrumentation.",
            "Page counts and per-page averages accompany totals; broad queries legitimately return more owners. Prototype bodies use preauthenticated inventories, excluding per-query Store source acquisition and public cursor/authorization costs.",
            "Source authentication, fixture preparation, delta projection and candidate phases are separate costs. Retained source cuts/deltas/pending graphs remain materialized test inputs, not a streaming production builder.",
            "Candidate encoding/profile/cache limits are unchanged: 128 entries and 2MiB encoded accounting, not RAM, cleared each page. Oversized routing keys, general migrations and crash/recovery remain unqualified.",
            "Experimental encoded extents are exact inside one uncommitted savepoint, not durable commit/checkpoint/copy costs. Store extents are separate; sorter peak disk is not measured.",
            "Process peak RSS is lifetime high water, not phase allocation. Inner SQL/VM counts omit the reused target; separate physical counters cover it. Hash attempts are not persisted writes.",
        ]}, sort_keys=True), flush=True)

    def test_single_1mib_context_update_checkpoint_cost(self):
        """Named development control; raw unittest discovery also includes it."""
        size = 1024 * 1024
        marker = "UNRELATED-LARGE-CONTEXT:"
        account = marker + "x" * (size - len(marker))
        selected = self._scientific_treatment(
            "The selected finite treatment remains small.",
            qualifications=["Normalization: pi; fixed degree only."],
        )
        epoch = self._start()
        phases, extents = {}, {"initial": self._extent()}
        self._report_fixture_progress(0, 0, 1)
        source, phases["source_publication_and_owner_read"] = self._phase(
            lambda: self._scientific_context(epoch, "context.large-control.source", {
                "used": selected, "unrelated": self._scientific_treatment(account),
            }),
        )
        self.assertEqual(len(account.encode("utf-8")), size)
        original_bytes = len(canonical_json_bytes(source.record.document))
        self.assertGreaterEqual(original_bytes, size)
        self._report_fixture_progress(0, 1, 1)
        pinned, _ = self.interface._resolve_owner_selector({"id": "context:context.large-control.source"})
        self._report_fixture_progress(1, 0, 1)
        root, phases["parent_publication_and_owner_read"] = self._phase(
            lambda: self._scientific_context(epoch, "context.large-control.parent", {
                "parent": self._scientific_treatment("Use only the selected finite treatment.", sources=[
                    orientation_fixture.ExecutiveOrientationTests._scientific_source(
                        pinned, selection={"mode": "treatments", "treatment_ids": ["used"]},
                    ),
                ]),
            }),
        )
        self._report_fixture_progress(1, 1, 1)
        self._report_fixture_progress(2, 0, 1)
        epoch, phases["science_binding_and_setup_successor"] = self._phase(
            lambda: CumulativeResearchGrowthTests._bind_science(self, epoch, root),
        )
        extents["after_publication_and_binding"] = self._extent()
        self._report_fixture_progress(2, 1, 1)
        before_read = deep_thaw(self.store.read_metadata())
        self._report_fixture_progress(3, 0, 1)
        initial, phases["ordinary_orientation_before_patch"] = self._phase(self.interface.executive_orientation)
        self.assertNotIn(marker, json.dumps(initial["scientific_context"]))
        self.assertEqual(initial["scientific_context"]["source_changes"], [])
        self.assertEqual(phases["ordinary_orientation_before_patch"]["counts"].get("write_sql_statements", 0), 0)
        self.assertEqual(deep_thaw(self.store.read_metadata()), before_read)
        self._report_fixture_progress(3, 1, 1)

        replacement = {**selected, "account": "The selected finite treatment has one local authored refinement."}
        request = self._local_treatment_patch(source, "used", replacement)
        request_bytes = len(canonical_json_bytes(request))
        self.assertLess(request_bytes, 4096)
        self.assertNotIn(marker, json.dumps(request))
        self._report_fixture_progress(4, 0, 1)
        updated, phases["small_patch_and_owner_read"] = self._phase(
            lambda: self._publish_local_patch(epoch, request),
        )
        self.assertEqual(updated.revision, source.revision + 1)
        self.assertTrue(updated.record.document["treatments"]["unrelated"] == source.record.document["treatments"]["unrelated"])
        self.assertEqual(deep_thaw(updated.record.document["treatments"]["used"]), replacement)
        updated_bytes = len(canonical_json_bytes(updated.record.document))
        update_cost = phases["small_patch_and_owner_read"]
        self.assertGreaterEqual(update_cost["context_work"]["context_owner_copy_canonical_document_bytes"], updated_bytes)
        self.assertGreaterEqual(update_cost["context_work"]["context_owner_hash_canonical_document_bytes"], updated_bytes)
        self.assertGreaterEqual(update_cost["counts"]["context_revision_insert_statements"], 1)
        extents["after_small_patch"] = self._extent()
        self._report_fixture_progress(4, 1, 1)
        before_read = deep_thaw(self.store.read_metadata())
        self._report_fixture_progress(5, 0, 1)
        corrected, phases["ordinary_orientation_after_patch"] = self._phase(self.interface.executive_orientation)
        science = corrected["scientific_context"]
        self.assertNotIn(marker, json.dumps(science))
        self.assertEqual(len(science["source_changes"]), 1)
        change = science["source_changes"][0]
        self.assertEqual(change["cited_reference"], pinned)
        self.assertEqual(change["state"], "advanced_same_identity")
        self.assertEqual(change["selection"], {"mode": "treatments", "treatment_ids": ["used"]})
        self.assertEqual(change["current_reference"], {
            "kind": "context", "identity": "context.large-control.source",
            "revision": updated.revision, "payload_sha256": updated.payload_digest,
        })
        self.assertEqual(change["qualification"]["treatments"], {"used": replacement})
        self.assertEqual(change["qualification"]["context_qualifications"], {
            field: deep_thaw(updated.record.document[field])
            for field in ("known_omissions", "restricted_uses", "restrictions", "independence_treatment")
        })
        self.assertGreaterEqual(
            phases["ordinary_orientation_after_patch"]["context_work"]["typed_row_authenticated_payload_bytes"],
            updated_bytes,
        )
        self.assertEqual(phases["ordinary_orientation_after_patch"]["counts"].get("write_sql_statements", 0), 0)
        self.assertEqual(deep_thaw(self.store.read_metadata()), before_read)
        self._report_fixture_progress(5, 1, 1)

        # Observe real owner calls, never replace source publication with a
        # fabricated image or infer that a completed checkpoint copied a DB.
        original_copy = self.store._copy_quiesced_store_to_checkpoint_source_stage
        original_digest = self.store._checkpoint_source_digest
        original_handoff = self.store.publish_checkpoint_source_handoff
        transfer = Counter()
        handoffs = []

        def observed_copy(**kwargs):
            stage_descriptor = kwargs["stage_descriptor"]
            source_descriptors = set()
            original_open, original_read, original_write = os.open, os.read, os.write

            def opened(path, *args, **options):
                descriptor = original_open(path, *args, **options)
                if Path(path) == self.store.paths.database:
                    source_descriptors.add(descriptor)
                return descriptor

            def read(descriptor, count):
                raw = original_read(descriptor, count)
                if descriptor in source_descriptors:
                    transfer["database_copy_read_bytes"] += len(raw)
                elif descriptor == stage_descriptor:
                    transfer["stage_readback_bytes"] += len(raw)
                return raw

            def write(descriptor, data):
                written = original_write(descriptor, data)
                if descriptor == stage_descriptor:
                    transfer["stage_written_bytes"] += written
                return written

            started = time.perf_counter()
            with mock.patch.object(os, "open", opened), mock.patch.object(os, "read", read), mock.patch.object(os, "write", write):
                result = original_copy(**kwargs)
            transfer["copy_calls"] += 1
            transfer["copy_including_wal_checkpoint_seconds"] += time.perf_counter() - started
            return result

        def observed_digest(*args, **kwargs):
            started = time.perf_counter()
            result = original_digest(*args, **kwargs)
            transfer["snapshot_digest_calls"] += 1
            transfer["snapshot_digest_verified_bytes"] += result[1]
            transfer["snapshot_digest_seconds"] += time.perf_counter() - started
            return result

        def observed_handoff(**kwargs):
            result = original_handoff(**kwargs)
            handoffs.append((result, kwargs))
            return result

        checkpoint_epoch = epoch
        self._report_fixture_progress(6, 0, 1)
        with (
            mock.patch.object(self.store, "_copy_quiesced_store_to_checkpoint_source_stage", side_effect=observed_copy),
            mock.patch.object(self.store, "_checkpoint_source_digest", side_effect=observed_digest),
            mock.patch.object(self.store, "publish_checkpoint_source_handoff", side_effect=observed_handoff),
        ):
            (epoch, snapshot), phases["strategy_checkpoint_handoff_successor_snapshot"] = self._phase(
                lambda: CumulativeResearchGrowthTests._checkpoint_successor(self, epoch, size),
            )
        self.assertEqual(len(handoffs), 1)
        handoff, binding = handoffs[0]
        self.assertEqual(handoff.status, "published")
        self.assertTrue(handoff.checkpoint_completed)
        self.assertIsNone(handoff.operation_failure_code)
        self.assertIsNotNone(handoff.source)
        self.assertIsNotNone(handoff.successor_lease)
        self.assertEqual(handoff.source.checkpoint_id, binding["checkpoint_id"])
        self.assertEqual(handoff.source.checkpoint_sha256, binding["checkpoint_sha256"])
        self.assertEqual(handoff.source.checkpoint_project_commit, binding["expected_project_commit"])
        self.assertEqual(handoff.source.byte_length, handoff.database_bytes)
        self.assertEqual(transfer["copy_calls"], 1)
        for key in ("database_copy_read_bytes", "stage_written_bytes", "stage_readback_bytes"):
            self.assertEqual(transfer[key], handoff.database_bytes)
        self.assertGreaterEqual(transfer["snapshot_digest_calls"], 1)
        self.assertGreaterEqual(transfer["snapshot_digest_verified_bytes"], handoff.database_bytes)
        checkpoint = self.store.read_continuation_checkpoint(executive_epoch_id=checkpoint_epoch)
        self.assertEqual(checkpoint["checkpoint_id"], handoff.source.checkpoint_id)
        self.assertEqual(checkpoint["payload_digest"], handoff.source.checkpoint_sha256)
        self.assertNotEqual(epoch, checkpoint_epoch)
        self.assertEqual(snapshot["executive_orientation"]["scientific_context"], science)
        extents["after_checkpoint_and_successor"] = self._extent()
        extents["published_checkpoint_source"] = self._extent(handoff.source.path)
        self.assertEqual(extents["published_checkpoint_source"]["database_file_bytes"], handoff.database_bytes)
        self._report_fixture_progress(6, 1, 1)

        before_read = deep_thaw(self.store.read_metadata())
        self._report_fixture_progress(7, 0, 1)
        retained, phases["retained_source_revision_read_after_successor"] = self._phase(
            lambda: context_module.read_context_revision(
                self.store, context_id="context.large-control.source", revision=source.revision,
            ),
        )
        self.assertEqual(retained.payload_digest, source.payload_digest)
        self.assertTrue(retained.record.document == source.record.document)
        self.assertEqual(phases["retained_source_revision_read_after_successor"]["counts"].get("write_sql_statements", 0), 0)
        self.assertEqual(deep_thaw(self.store.read_metadata()), before_read)
        self._report_fixture_progress(7, 1, 1)
        print("CUMULATIVE_LARGE_CONTEXT_CONTROL=" + json.dumps({"measurements": [{
            "unrelated_treatment_account_utf8_bytes": size,
            "initial_context_canonical_bytes": original_bytes,
            "updated_context_canonical_bytes": updated_bytes,
            "local_patch_request_utf8_bytes": request_bytes,
            "scoped_qualification_utf8_bytes": len(canonical_json_bytes(change["qualification"])),
            "before_revision": source.revision, "after_revision": updated.revision,
            "checkpoint_project_commit": handoff.source.checkpoint_project_commit,
            "checkpoint_source_bytes": handoff.database_bytes,
            "checkpoint_handoff_elapsed_ms": handoff.handoff_elapsed_ms,
            "checkpoint_transfer": dict(transfer), "phases": phases, "extents": extents,
            }], "limits": [
                "One synthetic Context with a repetitive 1 MiB unrelated account, one small selected treatment and one citing parent; field-size/position-list cost, not lexical diversity, Capture history, corpus-scale, 8 MiB or production qualification.",
                "Real public publication, orientation, patch, checkpoint source handoff and successor owners execute. Successful source publication is asserted separately from semantic checkpoint completion.",
                "Context byte counters attribute repeated full-document copy/hash/validation arguments, not unique data or allocation. Instrumentation adds serialization and callback overhead.",
                "Copy byte counters observe actual Python descriptor reads/writes inside the existing copy owner; later snapshot-digest bytes are returned verified extents from that real owner. Neither measures SQLite native IO or physical disk traffic.",
                "Copy timing includes WAL checkpointing. Handoff and whole checkpoint/successor timings contain nested work; do not sum them or combine repeated byte counts as unique DB size.",
                "Database/index extents are measured outside operation timing; WAL truncation and the checkpoint source image are distinct from semantic Context bytes.",
                "Process peak RSS is lifetime high water, not phase allocation; unavailable resource counters remain explicit. Cache state and OS IO effects are uncontrolled.",
                "Real positional index maintenance is included in Context publication and patch; a 1 MiB account does not imply a 1 MiB index or database image.",
                "Raw unittest discovery includes this unskipped named development control. It does not replace the existing explicit full-growth qualification or its fixed sizes.",
            ]}, sort_keys=True), flush=True)

    def test_small_latest_output_amplification(self):
        epoch = self._start()
        cas = EvidenceCAS(self.store.paths)
        blob = replace(cas.ingest_bytes(
            b"Synthetic navigation discriminator; no mathematical claim.",
            original_name="growthfixture.txt", media_type="text/plain", encoding="utf-8",
        ).record, availability_state="verified_available")
        latest_outputs = []
        ordinal = 0
        cursor_key = "cd" * 32

        def observe(**request):
            return self.interface.observe_mission(request, cursor_mac_key=cursor_key)

        def capture_id(number):
            return canonical_raw_capture_id(project_id="project.rh", capture_kind="output",
                observation_id=f"observation.growthfixture.{number:05d}")

        # Exactly 8 then 32 old outputs, with two selected-Epoch outputs in
        # each measured cut. Fixture construction/succession is not timed as a
        # read. No assumed ordering advantage from hashed Capture identities.
        for old_outputs in (8, 32):
            while ordinal < old_outputs:
                self._append_capture(epoch, ordinal, blob)
                ordinal += 1
            self._fail(epoch)
            epoch = self._successor(f"navigation-control-{old_outputs}")
            selected = {f"capture:{capture_id(number)}" for number in range(ordinal, ordinal + 2)}
            for number in range(ordinal, ordinal + 2):
                self._append_capture(epoch, number, blob)
            ordinal += 2
            count = Counter()
            original_page = self.store.read_observation_capture_page

            def metered_page(**kwargs):
                batch = original_page(**kwargs)
                count["capture_page_calls"] += 1
                count["capture_records_inspected"] += len(batch["records"])
                return batch

            def read_outputs():
                result_handles = []
                binding = cursor = None
                seen = set()
                while True:
                    selection = {} if binding is None else {"source_binding": binding}
                    if cursor is not None:
                        selection["cursor"] = cursor
                    result = observe(operation="catalog", collection="latest_outputs", page_size=4, **selection)
                    self.assertIn(result["state"], ("present", "empty"))
                    count["response_pages"] += 1
                    if not result["items"]:
                        count["empty_response_pages"] += 1
                    elif "capture_records_to_first_result" not in count:
                        count["capture_records_to_first_result"] = count["capture_records_inspected"]
                    result_handles.extend(item["value"]["handle"] for item in result["items"])
                    binding, cursor = result["source_binding"], result["next_cursor"]
                    if cursor is None:
                        return result_handles
                    self.assertNotIn(cursor, seen)
                    seen.add(cursor)

            before = deep_thaw(self.store.read_metadata())
            with mock.patch.object(self.store, "read_observation_capture_page", side_effect=metered_page):
                handles, work = self._phase(read_outputs)
            self.assertEqual(set(handles), selected)
            self.assertEqual(len(handles), len(selected))
            self.assertEqual(deep_thaw(self.store.read_metadata()), before)
            self.assertEqual(work["counts"].get("write_sql_statements", 0), 0)
            latest_outputs.append({"old_output_captures": old_outputs, "selected_output_captures": 2,
                "requested_page_size": 4, "returned_items": len(handles),
                "inspected_to_returned_ratio": count["capture_records_inspected"] / len(handles),
                **dict(count), **work})

        print("CUMULATIVE_LATEST_OUTPUT_CONTROL=" + json.dumps({"measurements": [{
            "latest_outputs": latest_outputs,
            }], "limits": [
                "Synthetic 8/32 old Capture fixtures only; no production-scale or source-shape claim.",
                "Read phases exclude fixture construction and succession.",
                "Capture records inspected counts authenticated batch descriptors before latest-output filtering, not underlying index nodes; SQL/index counters report separate work.",
                "Instrumented cache-warm process observations are diagnostic; peak RSS is process-lifetime high water and OS IO counters may reflect caching.",
                "Exact selected-Epoch output membership, pagination and read-only Store metadata remain asserted; no retrieval policy or index format changes here.",
            ]}, sort_keys=True), flush=True)

    def test_small_exact_source_amplification(self):
        epoch = self._start()
        cas = EvidenceCAS(self.store.paths)
        exact_sources = []
        ordinal = 0
        cursor_key = "cd" * 32

        def observe(**request):
            return self.interface.observe_mission(request, cursor_mac_key=cursor_key)

        def capture_id(number):
            return canonical_raw_capture_id(project_id="project.rh", capture_kind="output",
                observation_id=f"observation.growthfixture.{number:05d}")

        for size in (4096, 65536, 2 * 1024 * 1024 + 257):
            requested_bytes = 1024 if size <= 65536 else 65536
            raw = (b"Finite case only; exact qualifications remain available.\n" * (size // 20 + 1))[:size]
            blob = replace(cas.ingest_bytes(raw, original_name="growthfixture.txt",
                media_type="text/plain", encoding="utf-8").record, availability_state="verified_available")
            self._append_capture(epoch, ordinal, blob)
            identity = capture_id(ordinal)
            ordinal += 1
            scope = {"description": "Synthetic finite case only.", "excluded": "uniform statement"}
            evidence = self._source_evidence(epoch, f"evidence.navigation-control.{size}",
                sources=(CaptureScope(identity, 0, scope),))
            self._source_evidence(epoch, evidence.evidence_id,
                sources=(CaptureScope(identity, 0, {"description": "A distinct later scope."}),),
                previous=evidence)
            binding = observe(operation="current_decision")["source_binding"]
            selected_path = cas.path_for_digest(blob.sha256)
            original_open = Path.open
            original_descriptor_open, original_fdopen = os.open, os.fdopen
            selected_descriptors: set[int] = set()
            count = Counter()

            class MeteredBlobStream:
                def __init__(self, stream):
                    self.stream = stream

                def __enter__(self):
                    self.stream.__enter__()
                    return self

                def __exit__(self, *args):
                    return self.stream.__exit__(*args)

                def read(self, *args, **kwargs):
                    requested = args[0] if args else kwargs.get("size", -1)
                    self_outer.assertGreater(requested, 0)
                    self_outer.assertEqual(requested, size + 1)
                    count["largest_blob_read_request"] = max(count["largest_blob_read_request"], requested)
                    value = self.stream.read(*args, **kwargs)
                    count["selected_blob_read_calls"] += 1
                    count["selected_blob_bytes_read"] += len(value)
                    return value

                def __getattr__(self, name):
                    return getattr(self.stream, name)

            def metered_open(path, *args, **kwargs):
                stream = original_open(path, *args, **kwargs)
                if path == selected_path:
                    count["selected_blob_opens"] += 1
                    return MeteredBlobStream(stream)
                return stream

            def metered_descriptor_open(path, *args, **kwargs):
                descriptor = original_descriptor_open(path, *args, **kwargs)
                if Path(path) == selected_path:
                    count["selected_blob_opens"] += 1
                    selected_descriptors.add(descriptor)
                return descriptor

            def metered_fdopen(descriptor, *args, **kwargs):
                stream = original_fdopen(descriptor, *args, **kwargs)
                if descriptor in selected_descriptors:
                    selected_descriptors.remove(descriptor)
                    return MeteredBlobStream(stream)
                return stream

            def read_source():
                offset, pieces = 0, []
                while offset is not None:
                    result = observe(operation="exact_record", handle=f"capture-artifact:{identity}#0",
                        source_evidence=f"evidence:{evidence.evidence_id}@1", source_ordinal=0,
                        source_binding=binding, offset_bytes=offset, max_bytes=requested_bytes)
                    self.assertEqual(result["state"], "present")
                    page = result["items"][0]
                    chunk = base64.b64decode(page["content_base64"], validate=True)
                    self.assertEqual(page["page_sha256"], hashlib.sha256(chunk).hexdigest())
                    self.assertEqual(page["sha256"], blob.sha256)
                    self.assertEqual(page["source_relation"]["exact_scope"], scope)
                    self.assertEqual(page["source_relation"]["source_ordinal"], 0)
                    self.assertEqual(page["source_relation"]["evidence_reference"]["revision"], 1)
                    self.assertEqual(page["offset_bytes"], offset)
                    self.assertEqual(page["total_bytes"], size)
                    self.assertEqual(page["returned_bytes"], len(chunk))
                    self.assertLessEqual(len(chunk), requested_bytes)
                    count["response_pages"] += 1
                    count["returned_bytes"] += len(chunk)
                    pieces.append(chunk)
                    next_offset = page["next_offset_bytes"]
                    if next_offset is not None:
                        self.assertGreater(next_offset, offset)
                    offset = next_offset
                return b"".join(pieces)

            before = deep_thaw(self.store.read_metadata())
            self_outer = self
            with mock.patch.object(Path, "open", metered_open), mock.patch.object(
                os, "open", metered_descriptor_open,
            ), mock.patch.object(os, "fdopen", metered_fdopen):
                returned, work = self._phase(read_source)
            self.assertEqual(returned, raw)
            self.assertEqual(count["response_pages"], (size + requested_bytes - 1) // requested_bytes)
            self.assertEqual(count["selected_blob_opens"], count["response_pages"])
            self.assertEqual(count["selected_blob_bytes_read"], size * count["response_pages"])
            self.assertEqual(work["counts"].get("write_sql_statements", 0), 0)
            self.assertEqual(deep_thaw(self.store.read_metadata()), before)
            exact_sources.append({"source_bytes": size, "requested_page_bytes": requested_bytes,
                "selected_blob_read_to_returned_ratio": count["selected_blob_bytes_read"] / size,
                **dict(count), **work})

        print("CUMULATIVE_EXACT_SOURCE_CONTROL=" + json.dumps({"measurements": [{
            "exact_sources": exact_sources,
            }], "limits": [
                "Synthetic 4/64 KiB plus 2 MiB+257-byte sources in a fresh workspace, with three Captures and six Evidence revisions; no production-scale or source-shape claim.",
                "Source pages reuse one full selected-Blob snapshot per page. Canonical whole-buffer secret classification retains O(Blob size) memory; neither chunk/page allocation nor page-proportional IO is established.",
                "Read phases exclude fixture construction, source publication and initial source-binding lookup. Unrelated latest-output history is not constructed; elapsed/SQL costs are not directly comparable with the prior combined fixture.",
                "Selected-blob bytes count actual Python stream reads, including security/authentication reads, not physical disk IO or unique bytes.",
                "Instrumented cache-warm process observations are diagnostic; peak RSS is process-lifetime high water and OS IO counters may reflect caching.",
                "The caller retains fixture bytes and reassembles all pages; process RSS does not isolate server page working memory.",
                "Exact bytes, scopes, historical revision binding, page digests and read-only Store metadata remain asserted; no retrieval policy or index format changes here.",
            ]}, sort_keys=True), flush=True)


class IndexProjectionDevelopmentControlTests(unittest.TestCase):
    """Synthetic projection cuts only; no Store setup or publication route."""

    _resources = staticmethod(IndexDevelopmentControlTests._resources)
    _phase = IndexDevelopmentControlTests._phase
    _report_fixture_progress = IndexDevelopmentControlTests._report_fixture_progress
    _compare_retained_source_layouts = IndexDevelopmentControlTests._compare_retained_source_layouts
    _scientific_treatment = staticmethod(orientation_fixture.ExecutiveOrientationTests._scientific_treatment)
    _index_context_treatments = IndexDevelopmentControlTests._index_context_treatments

    def setUp(self):
        self.temporary, self.setup_work = self._phase(tempfile.TemporaryDirectory)
        self.addCleanup(self.temporary.cleanup)

    def _projected_population_comparison(self, *, occurrence_control=False):
        """One fixture and source oracle for the two fixed population controls."""
        started = time.perf_counter()
        account_codepoints = 2048
        initial_revisions = tuple(range(1, 9)) if occurrence_control else (1,)
        source_cuts = (8, 9, 10, 11) if occurrence_control else (1, 2, 3, 4)
        affected = "context.index-control.00"

        def treatments(owner):
            result = self._index_context_treatments(owner, account_codepoints=account_codepoints)
            if not occurrence_control:
                return result
            # Moderate, alphabetic vocabulary rather than numeric labels or a
            # random near-maximal trigram corpus. Repeated sentence structure
            # remains deliberate and is not representative Mission prose.
            vocabularies = (
                "apricot blossom cedar daffodil elder fern garden hazel iris jasmine kale lavender meadow nectarine orchard petal quince rosemary seed thyme umber violet willow yarrow zinnia acorn bramble clover dahlia elm fig grove heather ivy juniper lilac moss nettle olive pear",
                "anchor beacon canvas dock estuary ferry gulf harbor inlet jetty keel lagoon marina narwhal ocean pier quay rudder sailor tide vessel wharf yacht ballast channel current drift eider foam gull horizon island launch mast oar pilot reef shoal trawler wake",
                "anvil bracket chisel drill enamel forge gauge hinge iron joint kiln lathe mallet nail oil plane rivet saw tongs varnish wedge axle bolt clamp dowel edge file groove handle inlay jig knurl lever mould notch panel rasp spindle timber vise",
                "badger canopy deer evergreen fox glade hawk insect jay kestrel lichen maple nest owl pine rabbit squirrel thicket undergrowth vole woodpecker bark creek dusk earth feather granite hollow leaf mist needle pebble root shade trail valley walnut brook clearing soil",
                "almond barley cinnamon dumpling endive fennel ginger honey icing jelly kidney lemon millet nutmeg oat parsley radish saffron turnip vanilla yeast zest basil carrot date escarole flour garlic herb lentil mushroom onion pepper raisin sesame tarragon vinegar wheat yogurt zucchini",
                "archive binding chapter dictionary edition folio glossary heading index journal keyword ledger margin notebook outline paragraph quotation reader shelf title volume writing appendix bibliography catalogue document excerpt footnote guide handbook illustration leaflet manuscript novel preface register section transcript typology verse",
                "ascent boulder cairn descent escarpment foothill glacier height incline knoll ledge moraine outcrop plateau ridge scree summit traverse upland vista watershed altitude basin col peak saddle slope talus ravine pass contour ice snow gravel crag couloir gully horizon shelter terrace",
                "avenue bakery courtyard doorway entrance fountain gallery hospital inn kiosk lane market nursery office pavement plaza quarter roadway station tower arcade bridge clock district fence gate hall intersection landmark mill porch ramp sidewalk tavern viaduct wall window workshop square park",
            )
            words = vocabularies[owner].split()
            self.assertEqual(len(words), len(set(words)))
            self.assertTrue(32 <= len(words) <= 64)
            for ordinal, treatment in enumerate(result.values()):
                sentences = []
                for number in range(48):
                    offset = ordinal * 7 + number * 11
                    terms = [words[(offset + step) % len(words)] for step in (0, 3, 9, 14, 22, 31)]
                    sentences.append(f"The {terms[0]} account links {terms[1]} with {terms[2]}. "
                                     f"A {terms[3]} note preserves {terms[4]} alongside {terms[5]}. ")
                account = ("controlcase Straße finite interface term000. " + "".join(sentences))[:account_codepoints]
                self.assertEqual(len(account), account_codepoints)
                if owner == 7 and ordinal == 7:
                    account += " only-owner-07"
                treatment["account"] = account
            self.assertEqual(len({item["account"] for item in result.values()}), 8)
            return result

        def project(document, revision):
            record = context_module._record_from_document(document)
            source = access_module.owner_source_projection(
                project_id="project.rh", kind="context", identity=record.document["context_id"],
                revision=revision, payload_digest=record.digest_sha256,
                origin_commit=revision, selected_at_commit=revision, document=record.document,
            )
            self.assertEqual(deep_thaw(source.document), deep_thaw(record.document))
            self.assertEqual(set(source.fields), {"root", "delegated"})
            self.assertEqual(len(source.document["treatments"]), 8)
            self.assertEqual(source.document["known_omissions"], ())
            return source

        def source_summary(cut, inventory):
            counts = Counter()
            distinct_grams, distinct_accounts = {}, {}
            for scope, source in inventory:
                counts[scope + "_source_projections"] += 1
                counts[scope + "_document_utf8_bytes"] += len(canonical_json_bytes(source.document))
                counts[scope + "_account_utf8_bytes"] += sum(
                    len(treatment["account"].encode("utf-8"))
                    for treatment in source.document["treatments"].values())
                for variant, fields in source.fields.items():
                    size = sum(len(text.encode("utf-8")) for text in fields.values())
                    counts[scope + "_" + variant + "_field_utf8_bytes"] += size
                    counts[scope + "_field_utf8_bytes"] += size
                    counts[scope + "_" + variant + "_casefolded_field_codepoints"] += sum(
                        len(text.casefold()) for text in fields.values())
                    if occurrence_control:
                        vocabulary = distinct_grams.setdefault((scope, variant), set())
                        for text in fields.values():
                            folded = text.casefold()
                            grams = {folded[position:position + width] for width in (1, 2, 3)
                                     for position in range(len(folded) - width + 1)}
                            vocabulary.update(grams)
                            counts[scope + "_" + variant + "_distinct_field_grams_sum"] += len(grams)
                            counts["expected_lexical_memberships"] += len(grams)
                            counts[scope + "_" + variant + "_position_offsets"] += sum(
                                max(0, len(folded) - width + 1) for width in (1, 2, 3))
                        counts["expected_inventory_memberships"] += 1
                if occurrence_control:
                    distinct_accounts.setdefault(scope, set()).update(
                        treatment["account"] for treatment in source.document["treatments"].values())
            for (scope, variant), grams in distinct_grams.items():
                counts[scope + "_" + variant + "_unique_grams"] = len(grams)
            for scope, accounts in distinct_accounts.items():
                counts[scope + "_distinct_accounts"] = len(accounts)
            return {"synthetic_cut": cut, "source_projections": len(inventory),
                    "unique_owners": len({source.identity for _, source in inventory}),
                    "unique_owner_revisions": len({(source.identity, source.revision) for _, source in inventory}),
                    **({"unique_owner_payload_digests": len({source.payload_digest for _, source in inventory})}
                       if occurrence_control else {}),
                    "current_plus_retained_field_utf8_bytes": counts["current_at_cut_field_utf8_bytes"] + counts["retained_history_field_utf8_bytes"],
                    **dict(counts)}

        def prepare_sources():
            current, retained = {}, []
            for owner in range(8):
                identity = f"context.index-control.{owner:02d}"
                # Match the existing Store fixture's document defaults, but
                # validate synthetic records without issuing live authority.
                base_document = {
                    "schema_version": 3, "kind": "first_class_context",
                    "project_id": "project.rh", "mission_id": "mission.1", "context_id": identity,
                    "purpose": "Synthetic Mission-wide understanding, not Strategy selection.",
                    "question": "What remains established across the parent program?",
                    "treatments": treatments(owner), "exposed_treatments": [],
                    "known_omissions": [], "restricted_uses": [],
                    "restrictions": ["Synthetic structural fixture; no mathematical proof."],
                    "independence_treatment": {"approach": "Synthetic fixture; no independence claim."},
                }
                owner_history = []
                for revision in initial_revisions:
                    document = deep_thaw(base_document)
                    if occurrence_control:
                        # Eight genuinely different qualified documents, not
                        # repeated copies counted as extra history. Equal-size
                        # alternating markers change lexical presence while
                        # rank words also distinguish recurring states.
                        rank_words = ("alpha", "bravo", "cider", "delta", "ember", "flint", "grain", "heath")
                        state = "present" if revision % 2 == 0 else "missing"
                        suffix = f" history-state-{state} {rank_words[revision - 1]}"
                        original = document["treatments"]["part6"]["account"]
                        document["treatments"]["part6"]["account"] = original[:-len(suffix)] + suffix
                        self.assertEqual(len(document["treatments"]["part6"]["account"]), account_codepoints)
                        self.assertEqual(
                            {key: value for key, value in document.items() if key != "treatments"},
                            {key: value for key, value in base_document.items() if key != "treatments"})
                        self.assertEqual(
                            {key: value for key, value in document["treatments"].items() if key != "part6"},
                            {key: value for key, value in base_document["treatments"].items() if key != "part6"})
                        self.assertEqual(
                            {key: value for key, value in document["treatments"]["part6"].items() if key != "account"},
                            {key: value for key, value in base_document["treatments"]["part6"].items() if key != "account"})
                    owner_history.append(project(document, revision))
                self.assertEqual(len({source.payload_digest for source in owner_history}), len(initial_revisions))
                current[identity] = owner_history[-1]
                retained.extend(owner_history)
            initial_unrelated = {identity: source for identity, source in current.items() if identity != affected}
            inventories, summaries, corrections = [], [], []

            def capture(cut):
                inventory = (tuple(("retained_history", source) for source in retained)
                             + tuple(("current_at_cut", current[identity]) for identity in sorted(current)))
                self.assertEqual(len(inventory), 8 + 8 * len(initial_revisions) + len(corrections))
                self.assertEqual({identity: source for identity, source in current.items() if identity != affected}, initial_unrelated)
                self.assertTrue(all(source.origin_commit <= cut and source.selected_at_commit <= cut
                                    for _scope, source in inventory))
                inventories.append(inventory)
                summaries.append(source_summary(cut, inventory))
                self.assertEqual(summaries[-1]["current_at_cut_source_projections"], 8)
                self.assertEqual(summaries[-1]["retained_history_source_projections"], 8 * len(initial_revisions) + len(corrections))
                if occurrence_control:
                    self.assertEqual(summaries[-1]["current_at_cut_distinct_accounts"], 64)
                    self.assertEqual(summaries[-1]["unique_owner_revisions"], 8 * len(initial_revisions) + len(corrections))
                    self.assertEqual(summaries[-1]["unique_owner_payload_digests"], 8 * len(initial_revisions) + len(corrections))

            capture(source_cuts[0])
            for correction, revision in enumerate(source_cuts[1:], 1):
                before = current[affected]
                document = deep_thaw(before.document)
                previous_account = document["treatments"]["part0"]["account"]
                if correction == 1:
                    account = previous_account + " local-delta-control"
                elif correction == 2:
                    self.assertIn("term000", previous_account)
                    account = previous_account.replace("term000", "term999", 1)
                    self.assertEqual(len(account.encode("utf-8")), len(previous_account.encode("utf-8")))
                else:
                    account = "offset-shift-control " + previous_account
                document["treatments"]["part0"]["account"] = account
                after = project(document, revision)
                self.assertNotEqual(after.payload_digest, before.payload_digest)
                self.assertEqual(
                    {key: value for key, value in after.document.items() if key != "treatments"},
                    {key: value for key, value in before.document.items() if key != "treatments"})
                self.assertEqual(
                    {key: value for key, value in after.document["treatments"].items() if key != "part0"},
                    {key: value for key, value in before.document["treatments"].items() if key != "part0"})
                self.assertEqual(
                    {key: value for key, value in after.document["treatments"]["part0"].items() if key != "account"},
                    {key: value for key, value in before.document["treatments"]["part0"].items() if key != "account"})
                current[affected] = after
                retained.append(after)
                corrections.append({"before_cut": source_cuts[correction - 1], "after_cut": source_cuts[correction],
                    "before_account_utf8_bytes": len(previous_account.encode("utf-8")),
                    "after_account_utf8_bytes": len(account.encode("utf-8")),
                    "unrelated_owners_equal": 1, "other_treatments_equal": 1,
                    "treatment_qualifications_equal": 1, "context_metadata_equal": 1})
                capture(source_cuts[correction])
            return tuple(inventories), summaries, corrections

        self._report_fixture_progress(0, 0, 1)
        (inventories, summaries, corrections), source_work = self._phase(prepare_sources)
        self._report_fixture_progress(0, 1, 1)
        first_cut, second_cut, third_cut, final_cut = source_cuts
        query_cases = (
            ("common_initial_root", "controlcase", "current_at_cut", "root", first_cut),
            ("common_initial_delegated", "controlcase", "current_at_cut", "delegated", first_cut),
            ("rare_initial", "only-owner-07", "current_at_cut", "root", first_cut),
            ("old_root_append_absent", "local-delta-control", "current_at_cut", "root", first_cut),
            ("append_current", "local-delta-control", "current_at_cut", "root", second_cut),
            ("old_root_equal_absent", "term999", "current_at_cut", "root", second_cut),
            ("equal_current", "term999", "current_at_cut", "root", third_cut),
            ("shift_current_root", "offset-shift-control", "current_at_cut", "root", final_cut),
            ("shift_current_delegated", "offset-shift-control", "current_at_cut", "delegated", final_cut),
            ("rare_final", "only-owner-07", "current_at_cut", "delegated", final_cut),
            ("common_retained_root", "controlcase", "retained_history", "root", final_cut),
            ("common_retained_delegated", "controlcase", "retained_history", "delegated", final_cut),
            ("append_retained", "local-delta-control", "retained_history", "delegated", final_cut),
            ("equal_retained", "term999", "retained_history", "root", final_cut),
            ("unicode_casefold", "STRASSE", "current_at_cut", "root", final_cut),
            ("absent_final", "missing-population-marker-9071", "retained_history", "delegated", final_cut),
        )
        if occurrence_control:
            query_cases += (
                ("history_reappearance_retained", "history-state-present", "retained_history", "root", final_cut),
                ("history_absent_current", "history-state-missing", "current_at_cut", "delegated", final_cut),
            )
        inventories_by_cut = dict(zip(source_cuts, inventories))
        expected_counts = {
            name: sum(source_scope == scope and text.casefold() in source.fields[variant]["content"].casefold()
                      for source_scope, source in inventories_by_cut[cut])
            for name, text, scope, variant, cut in query_cases
        }
        retained_count = 8 * len(initial_revisions) + 3
        self.assertEqual(list(expected_counts.values()),
            [8, 8, 1, 0, 1, 0, 1, 1, 1, 1, retained_count, retained_count, 3, 2, 8, 0]
            + ([35, 0] if occurrence_control else []))
        layouts, preparations, comparisons = [], [], []
        for phase, alternative in enumerate((True,) if occurrence_control else (False, True), 1):
            if not occurrence_control:
                self._report_fixture_progress(phase, 0, 1)
            comparison_started = time.perf_counter()
            rows, preparation = self._compare_retained_source_layouts(
                inventories[0], inventories[1], first_cut, second_cut,
                continuations=((third_cut, inventories[2]), (final_cut, inventories[3])),
                progress=(lambda phase, completed, total: self._report_fixture_progress(phase - 5, completed, total))
                         if occurrence_control else None,
                position_mode="oversized_compact", selected_queries=query_cases,
                position_census=True, inline_posting_leaves=alternative and not occurrence_control,
                occurrence_factoring=alternative and occurrence_control,
            )
            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertEqual(row["variant"], 4 + int(alternative) * (2 if occurrence_control else 1))
            self.assertEqual([item["source_cut"] for item in row["post_update_cut_audits"]], list(source_cuts))
            if occurrence_control:
                for observed, source_shape in zip(row["post_update_cut_audits"], summaries):
                    self.assertEqual(observed["memberships"], source_shape["expected_lexical_memberships"]
                                     + source_shape["expected_inventory_memberships"])
            for name, expected in expected_counts.items():
                self.assertEqual(row["queries"][name]["returned_items"], expected)
                self.assertEqual(row["queries"][name]["pages"], max(1, (expected + 2) // 3))
            updates = [row["phases"]["update"]] + [item["update"] for item in row["successive_updates"]]
            comparison = {
                "variant": row["variant"], "total_comparison_elapsed_seconds": time.perf_counter() - comparison_started,
                "build_elapsed_seconds": row["phases"]["build"]["physical"]["elapsed_seconds"],
                "all_updates_elapsed_seconds": sum(item["physical"]["elapsed_seconds"] for item in updates),
                "all_queries_elapsed_seconds": sum(item["physical"]["elapsed_seconds"] for item in row["queries"].values()),
                "all_audits_elapsed_seconds": sum(item["audit"]["physical"]["elapsed_seconds"] for item in row["post_update_cut_audits"]),
                "all_updates_new_objects": sum(item["physical"]["new_objects"] for item in updates),
                "all_updates_new_encoded_bytes": sum(item["physical"]["new_encoded_bytes"] for item in updates),
                "all_updates_encode_hash_calls": sum(item["physical"]["attribution"]["object_encode"]["hash_calls"] for item in updates),
                "all_updates_encode_hash_bytes": sum(item["physical"]["attribution"]["object_encode"]["hash_bytes"] for item in updates),
                "final_retained_encoded_bytes": row["successive_updates"][-1]["extent"]["encoded_bytes"],
            }
            if all("user_cpu_seconds_delta" in item["work"]["process_resources"] for item in updates):
                comparison["all_updates_user_cpu_seconds"] = sum(item["work"]["process_resources"]["user_cpu_seconds_delta"] for item in updates)
            comparison["update_cpu_available"] = int("all_updates_user_cpu_seconds" in comparison)
            layouts.append(row)
            preparations.append({"variant": row["variant"], "initial_delta_preparation": preparation})
            comparisons.append(comparison)
            if not occurrence_control:
                self._report_fixture_progress(phase, 1, 1)
        if not occurrence_control:
            self.assertEqual(layouts[0]["initial_current_delta_census"], layouts[1]["initial_current_delta_census"])
            self.assertEqual([item["current_delta_census"] for item in layouts[0]["successive_updates"]],
                             [item["current_delta_census"] for item in layouts[1]["successive_updates"]])
            for comparison in comparisons:
                for metric in ("final_retained_encoded_bytes", "all_updates_new_encoded_bytes",
                               "all_updates_elapsed_seconds", "all_queries_elapsed_seconds"):
                    comparison[metric + "_relative_to_external_compact"] = comparison[metric] / comparisons[0][metric]
                if comparison["update_cpu_available"] and comparisons[0]["update_cpu_available"] and comparisons[0]["all_updates_user_cpu_seconds"] > 0:
                    comparison["update_cpu_relative_to_external_compact"] = comparison["all_updates_user_cpu_seconds"] / comparisons[0]["all_updates_user_cpu_seconds"]
        current_bytes = summaries[0]["current_at_cut_field_utf8_bytes"]
        prefix = ("CUMULATIVE_OCCURRENCE_FACTORING_CONTROL" if occurrence_control
                  else "CUMULATIVE_PROJECTED_POPULATION_CONTROL")
        print(prefix + "=" + json.dumps({"measurements": [{
            "owners": 8, "treatments_per_owner": 8, "synthetic_cuts": 4, "corrections": 3,
            "final_owner_revisions": retained_count, "query_cases": len(query_cases), "query_page_size": 3,
            "store_setup_performed": 0, "store_publications": 0,
            "checkpoint_copy_calls": 0, "copied_database_bytes": 0,
            "initial_current_projected_field_utf8_bytes": current_bytes,
            "initial_current_projected_bytes_within_nominal_rung": int(256 * 1024 <= current_bytes <= 384 * 1024),
            **({"account_codepoints": account_codepoints, "occurrence_factoring_control": 1,
                "initial_retained_revisions_per_owner": len(initial_revisions),
                "external_compact_control_available": 0, "fixture_phase_events": 1} if occurrence_control else {}),
            "current_field_presence_expected_memberships": 0,
            "page_payload_bytes": 4096, "externalization_threshold_bytes": 4096 // 3,
            "temporary_directory_setup": self.setup_work, "source_projection_preparation": source_work,
            "source_cuts": summaries, "source_corrections": corrections,
            "layout_delta_preparations": preparations, "experimental_layouts": layouts,
            "comparison_observations": comparisons, "total_elapsed_seconds": time.perf_counter() - started,
        }], "limits": [
            "Fixed eight-owner synthetic projection control; raw unittest discovery includes it. No larger corpus ladder, production workload, full-growth qualification or format-selection gate.",
            ("Occurrence6 alone uses eight distinct qualified revisions per owner,2048-codepoint accounts and forty-word alphabetic vocabularies. Fixed-size alternating part6 markers/rank words create real document and presence changes; templates repeat and are not Mission prose."
             if occurrence_control else "The unchanged Store fixture recipe supplies eight treatments per owner, shared prose and one rare marker. Numeric owner labels do not establish meaningful lexical diversity."),
            "The Context owner validates records and real projectors/source_entries derive memberships. Synthetic origins, selections and cuts are not authenticated Store history, grants or publication proof.",
            ("This is a retained-history density rung, not2MiB current text: current bytes remain near the prior256-384KiB shape, while retained bytes grow. Actual bytes, distinct-gram sums/unions and offsets are measured; unions are not physical counts and size flags are not gates."
             if occurrence_control else "Actual current root-plus-delegated field UTF8 bytes are measured against a nominal256-384KiB rung; the flag reports shape, not assumed size or a cost threshold. Retained extents are separate."),
            "After bootstrap only owner00/part0 changes: append, equal-length correction, prefix insertion. Seven other owners, other treatments and all non-account qualifications/metadata are asserted equal.",
            "Preserved Context defaults have empty known_omissions and therefore no current-field-presence memberships. This control does not establish presence replacement/removal behavior.",
            ("Only occurrence6 runs; no external4 baseline or relative costs. Existing callbacks report source preparation, delta preparation, build, three updates, four audits and eighteen queries; completion units are phases/cuts/cases, not nodes remaining or ETA."
             if occurrence_control else "Only compact external4 and compact inline-leaf5 run, sequentially over identical inputs in separate scratch databases. No rejected control or legacy Store history is constructed."),
            f"Four exact roots are independently source-audited after later writes. Both projections/scopes preserve full Posting meaning, and{len(query_cases)} source-derived query cases traverse all advancing pages without writes.",
            "Audit components separate source derivation/sort, ordered source-plus-graph comparison and cleanup. Comparison includes source decoding and equality, not isolated graph IO.",
            ("Occurrence build/audit/update use qualified sources directly. Diagnostic Posting expansion follows each measured update and is reported separately; census and total fixture costs still include it."
             if occurrence_control else
             "Source projection and delta preparation are separate. Candidate build/audit includes source-to-Posting work; update cost includes only application of the explicit Posting delta."),
            "No Store checkpoint/copy occurs. Retained encoded JSON, SQLite/database/journal extents and process counters have distinct meanings; savepoint extents are not durable Store growth.",
            ("Encode hashes include transient work. Existing legacy category labels do not identify new occurrence/map roles; total encoded objects/bytes and actual query/audit costs are the comparison."
             if occurrence_control else "Encode hash counters include transient staged work, not just persisted objects. Inline payloads count as directory bytes; compare total objects/bytes as well as categories."),
            "Owner-affinity instrumentation is not active for these modes; absence is not zero unrelated-page work or locality proof. Position census measures current memberships, not unique vectors or allocations.",
            "Process peak RSS is lifetime high water; fixture source inventories and decoded positions remain materialized. Page/cache bounds do not establish whole-process bounded memory.",
            "Sequential instrumented elapsed/CPU and OS IO are diagnostic and cache-sensitive, not randomized performance proof or an accepted SLO. Unavailable resource counters remain explicit.",
            ("History now spans eight distinct source revisions per owner before three edits; current owner count and field sizes remain fixed. Numeric revision gaps and larger individual fields remain separate tiny/scale evidence. No format, SLO or production claim follows."
             if occurrence_control else "Both candidates and relative costs are emitted without a savings gate. A semantic pass does not select a format; missing savings or CPU regression needs explicit interpretation."),
        ]}, sort_keys=True), flush=True)

    def test_eight_owner_projected_population_compact_leaf_comparison(self):
        """Fixed synthetic population control; raw unittest discovery includes it."""
        self._projected_population_comparison()

    def test_small_owner_occurrence_factoring_comparison(self):
        """One occurrence-only history-density rung; eight owners and four cuts."""
        self._projected_population_comparison(occurrence_control=True)

    def _capture_population_comparison(self, owners, *, cache_diagnostic=False, compact_page_keys=False):
        """One small-metadata population recipe, selected at either fixed size."""
        self.assertIn(owners, (128, 1024))
        if compact_page_keys:
            self.assertEqual(owners, 128)
        started = time.perf_counter()
        cuts = tuple(32 * owners + offset for offset in (0, 7, 13, 29))
        batch = tuple(range(1, 17))

        def prepare_sources():
            captures, custody, histories = {}, {}, {}
            for owner in range(owners):
                observation = f"observation.capture-population.{owner:04d}"
                identity = canonical_raw_capture_id(project_id="project.rh", capture_kind="output",
                                                    observation_id=observation)
                rare = " rarecapture Straße İ" if owner == owners - 1 else ""
                capture = {
                    "capture_id": identity, "project_id": "project.rh", "mission_id": "mission.1",
                    "executive_epoch_id": None if owner % 4 == 0 else f"epoch.capture-population.{owner // 4:04d}",
                    "capture_kind": "output", "observation_id": observation,
                    "assignment_id": f"sharedcapture assignment.{owner:04d}{rare}",
                    "provenance": {"parent_thread_id": f"thread.parent.{owner // 4:04d}",
                                   "child_thread_id": f"thread.child.{owner:04d}"},
                    "completion": {"state": "completed"},
                    "artifacts": [{"ordinal": 0, "role": "output",
                        "logical_name": f"sharedartifact note.{owner:04d}" + (" rareartifact" if rare else ""),
                        "blob_sha256": hashlib.sha256(observation.encode("ascii")).hexdigest()}],
                }
                captures[owner] = capture
                origin = 32 * owner + 2
                custody[owner] = access_module.capture_source_projections(
                    project_id="project.rh", capture=capture, origin_commit=origin)
                self.assertEqual([(source.kind, source.revision) for source in custody[owner]],
                                 [("capture", 0), ("capture-artifact", 0)])
                self.assertEqual(deep_thaw(custody[owner][0].document), capture)
                self.assertEqual(deep_thaw(custody[owner][1].document),
                                 {"capture_id": identity, "artifact": capture["artifacts"][0]})
                histories[owner] = []

            def root_source(owner, occurrence, *, pending):
                capture = captures[owner]
                origin = custody[owner][0].origin_commit
                descriptor = capture_module.build_capture_descriptor({
                    "capture_id": capture["capture_id"], "record": capture,
                    "origin_project_commit": origin, "terminal": None,
                    "artifacts": [{**capture["artifacts"][0], "pending": pending}],
                }, checkpoint=None)
                sources = access_module.capture_source_projections(project_id="project.rh", capture=capture,
                    origin_commit=origin, root_descriptor=descriptor, projection_commit=occurrence)
                self.assertEqual((sources[0], sources[2]), custody[owner])
                selected = sources[1]
                self.assertEqual((selected.source_origin_commit, selected.origin_commit, selected.revision),
                                 (origin, occurrence, occurrence))
                self.assertEqual(selected.reference["revision"], 0)
                self.assertEqual(selected.payload_digest, custody[owner][0].payload_digest)
                self.assertEqual(deep_thaw(selected.document), capture)
                self.assertEqual(deep_thaw(selected.inventory_metadata), {"capture_descriptor": descriptor})
                self.assertEqual(descriptor["origin_epoch_state"],
                                 "unbound_to_epoch" if capture["executive_epoch_id"] is None else "epoch_not_terminal")
                return selected

            for owner in range(owners):
                origin = custody[owner][0].origin_commit
                count = 6 if owner % 8 == 7 else 2
                histories[owner].extend(root_source(owner, origin + 1 + 4 * ordinal, pending=bool(ordinal % 2))
                                        for ordinal in range(count))
                self.assertEqual(histories[owner][-1].inventory_metadata["capture_descriptor"]["pending_state"],
                                 "current_pending")
            initial_root_occurrences = owners * 2 + (owners // 8) * 4
            self.assertEqual(sum(map(len, histories.values())), initial_root_occurrences)
            inventories, summaries = [], []

            def retain_cut(cut):
                current = tuple(source for owner in range(owners)
                                for source in (*custody[owner], histories[owner][-1]))
                retained = tuple(source for owner in range(owners)
                                 for source in (*custody[owner], *histories[owner]))
                inventory = tuple((scope, source) for scope, sources in (
                    ("retained_history", retained), ("current_at_cut", current)) for source in sources)
                totals, maximum = Counter(), Counter()
                for scope, source in inventory:
                    self.assertLessEqual(source.origin_commit, cut)
                    self.assertIsNone(source.selected_at_commit)
                    self.assertIsNone(source.retired_at_commit)
                    for variant, fields in source.fields.items():
                        self.assertEqual(set(fields), set(projection_module.PROJECTION_FIELDS[variant][source.kind]))
                        totals[scope + "_projections"] += 1
                        for text in fields.values():
                            size = len(text.encode("utf-8"))
                            totals[scope + "_projected_utf8_bytes"] += size
                            totals[scope + "_field_codepoints"] += len(text)
                            totals[scope + "_casefold_field_codepoints"] += len(text.casefold())
                            maximum["field_utf8_bytes"] = max(maximum["field_utf8_bytes"], size)
                self.assertEqual(len(current), owners * 3)
                self.assertEqual(len({(source.kind, source.identity, tuple(source.fields)) for source in current}), owners * 3)
                inventories.append(inventory)
                summaries.append({"source_cut": cut, "current_sources": len(current), "retained_sources": len(retained),
                    "retained_root_occurrences": sum(map(len, histories.values())),
                    "max_root_occurrences_per_capture": max(map(len, histories.values())),
                    "largest_field_utf8_bytes": maximum["field_utf8_bytes"], **totals,
                    "current_and_retained_projected_utf8_bytes": sum(
                        totals[scope + "_projected_utf8_bytes"] for scope in ("current_at_cut", "retained_history"))})

            retain_cut(cuts[0])
            for cut, affected, pending in ((cuts[1], (0,), False), (cuts[2], batch, False), (cuts[3], (0,), True)):
                previous = {owner: histories[owner][-1] for owner in range(owners)}
                for owner in affected:
                    source = root_source(owner, cut, pending=pending)
                    self.assertNotEqual(source.fields, previous[owner].fields)
                    histories[owner].append(source)
                for owner in set(range(owners)) - set(affected):
                    self.assertIs(histories[owner][-1], previous[owner])
                retain_cut(cut)
            self.assertEqual(histories[0][-1].fields, histories[0][1].fields)
            self.assertEqual([summary["retained_root_occurrences"] for summary in summaries],
                             [initial_root_occurrences + extra for extra in (0, 1, 17, 18)])
            self.assertEqual(summaries[0]["retained_sources"], owners * 2 + initial_root_occurrences)
            self.assertEqual(sum(summary["current_sources"] for summary in summaries), owners * 12)
            initial_roots = sorted((source.identity, source.revision) for scope, source in inventories[0]
                                   if scope == "current_at_cut" and "root" in source.fields)
            tail_identity, _tail_revision = initial_roots[-1]
            prior_identity, prior_revision = initial_roots[-2]
            retained_tail = sorted(source.revision for scope, source in inventories[0]
                                   if scope == "retained_history" and "root" in source.fields and source.identity == tail_identity)
            return tuple(inventories), summaries, ("capture", prior_identity, prior_revision), (
                "capture", tail_identity, retained_tail[-2])

        self._report_fixture_progress(0, 0, 1)
        (inventories, summaries, current_after, retained_after), source_work = self._phase(prepare_sources)
        self._report_fixture_progress(0, 1, 1)
        # Five existing fields identify the exact cut/scope/variant; the extra
        # three select kind, field and keyset cursor without changing old callers.
        query_cases = (
            ("current_common", "sharedcapture", "current_at_cut", "root", cuts[0], "capture", "title", None),
            ("retained_common", "sharedcapture", "retained_history", "root", cuts[0], "capture", "title", None),
            ("current_rare", "rarecapture", "current_at_cut", "root", cuts[0], "capture", "title", None),
            ("retained_rare", "rarecapture", "retained_history", "root", cuts[0], "capture", "title", None),
            ("absent", "missing-capture-population-needle", "retained_history", "root", cuts[3], "capture", "content", None),
            ("unicode_casefold", "STRASSE", "current_at_cut", "root", cuts[0], "capture", "title", None),
            ("unicode_short", "İ", "current_at_cut", "root", cuts[0], "capture", "title", None),
            ("current_tail", "sharedcapture", "current_at_cut", "root", cuts[0], "capture", "title", current_after),
            ("retained_tail", "sharedcapture", "retained_history", "root", cuts[0], "capture", "title", retained_after),
            ("delegated_current", "sharedcapture", "current_at_cut", "delegated", cuts[3], "capture", "content", None),
            ("delegated_retained", "sharedcapture", "retained_history", "delegated", cuts[3], "capture", "content", None),
            ("artifact_current", "sharedartifact", "current_at_cut", "delegated", cuts[3], "capture-artifact", "title", None),
            ("artifact_retained_rare", "rareartifact", "retained_history", "delegated", cuts[3], "capture-artifact", "content", None),
            ("single_changed", "fully_covered", "current_at_cut", "root", cuts[1], "capture", "content", None),
            ("batch_changed", "fully_covered", "current_at_cut", "root", cuts[2], "capture", "content", None),
            ("reappeared_current", "current_pending", "current_at_cut", "root", cuts[3], "capture", "content", None),
            ("original_root_pending", "current_pending", "current_at_cut", "root", cuts[0], "capture", "content", None),
            ("retained_covered", "fully_covered", "retained_history", "root", cuts[3], "capture", "content", None),
        )
        self.assertEqual(len(query_cases), 18)
        if cache_diagnostic:
            self.assertEqual(owners, 128)
            # Reuse the exact source recipe but retain only its initial cut.
            # Delegated custody is unchanged in all cuts; still bind this
            # diagnostic query truthfully to the one root actually built.
            diagnostic_queries = tuple(case[:4] + (cuts[0],) + case[5:]
                for case in query_cases if case[0] in ("current_common", "retained_common", "delegated_current"))
            inventories, summaries = inventories[:1], summaries[:1]
            phases = {7: 1, 11: 2, 9: 3, 10: 4}
            layouts, preparation = self._compare_retained_source_layouts(
                inventories[0], inventories[0], cuts[0], cuts[0], position_mode="oversized_compact",
                selected_queries=diagnostic_queries, occurrence_factoring=True, query_page_size=25,
                capture_cache_diagnostic=True, compact_page_keys=compact_page_keys,
                progress=lambda phase, completed, total: self._report_fixture_progress(phases[phase], completed, total))
            self.assertIsNone(preparation)
            self.assertEqual(len(layouts), 1)
            row = layouts[0]
            self.assertEqual(row["variant"], 7 if compact_page_keys else 6)
            self.assertEqual(len(row["queries"]), 6)
            for configuration in (0, 1):
                for name, count in (("current_common", 128), ("retained_common", 320), ("delegated_current", 128)):
                    result = row["queries"][f"configuration_{configuration}_{name}"]
                    self.assertEqual((result["returned_items"], result["pages"]), (count, (count + 24) // 25))
            prefix = "CUMULATIVE_CAPTURE_128_COMPACT_DIAGNOSTIC" if compact_page_keys else "CUMULATIVE_CAPTURE_128_DIAGNOSTIC"
            print(prefix + "=" + json.dumps({"measurements": [{
                "capture_owners": 128, "artifact_owners": 128, "source_cuts": summaries,
                "compact_page_keys": int(compact_page_keys),
                "updates": 0, "independent_audits": 1, "query_cases": 3, "cache_configurations": 2,
                "query_measurements": 6, "query_page_size": 25, "fixture_phase_events": 1,
                "temporary_directory_setup": self.setup_work, "source_projection_preparation": source_work,
                "experimental_layouts": layouts, "total_elapsed_seconds": time.perf_counter() - started,
            }], "limits": [
                "Focused128-Capture diagnostic reuses the full fixture's exact synthetic source recipe, then releases the other three prepared cuts before building only the initial root; source preparation includes that shared recipe's assertions.",
                "Actual Capture projectors and complete qualified source audit are reused. Synthetic custody/coverage is not authenticated Store history; artifact metadata is not artifact bytes; no live publication, migration or production format selection.",
                "One build, one read-only scope-role/leaf-branch census and one independently derived initial-source audit. The full128/1024 four-cut selectors remain unchanged; this diagnostic makes no update or old-root preservation claim.",
                "Physical role counts classify every stored authenticated object exactly once by its envelope scope/kind, not logical Posting cardinality or exclusive semantic attribution of shared source/overflow objects. Census cost is separately measured.",
                "The same root serves current root common, retained root common and delegated current common queries under128items/2MiB then1024items/8MiB. Constructor defaults are unchanged and restored; neither resource policy is selected for production.",
                "All pages start with empty operation-local authentication state and close it afterward; full source references, custody origins, qualifications, exact keys and25-item continuations are checked. OS/process caches are not reset between configurations.",
                "The three queries are lexical descriptor text with explicit kind/field/variant/initial cut, not the proposed typed Mission/Epoch/kind namespace. Broad-case cache effects do not prove rare, absent or every production query.",
                "Read-only queries/audit leave encoded object extent unchanged. Encoded cache limits/peaks are not Python RSS; process memory is lifetime high water. Reused-target SQL/VM counters omit its connection, while physical object loads count it.",
                "Timings include instrumentation and run order; role census/audit warm OS state before both configurations. A single result cannot attribute every latency change to cache size or establish a scaling law/SLO.",
                "Variant6 uses unchanged page keys; variant7 opts into lossless page-local key packing in the same tree owner. Encoded and retained expanded cache views are charged; neither comparison is a production profile or aggregate-memory proof.",
                "Five truthful phases count source preparation, build, census, one source audit and six query measurements; these are not nodes remaining or ETA. No delta expansion or repeated updates/four-root audits occur in this diagnostic.",
            ]}, sort_keys=True), flush=True)
            return
        variant = 7 if compact_page_keys else 6
        comparison_started = time.perf_counter()
        layouts, preparation = self._compare_retained_source_layouts(inventories[0], inventories[1], *cuts[:2],
            continuations=tuple(zip(cuts[2:], inventories[2:])), position_mode="oversized_compact",
            selected_queries=query_cases, occurrence_factoring=True, query_page_size=25, compact_page_keys=compact_page_keys,
            progress=lambda phase, completed, total: self._report_fixture_progress(phase - 5, completed, total))
        comparison_elapsed = time.perf_counter() - comparison_started
        self.assertEqual(len(layouts), 1)
        row = layouts[0]
        self.assertEqual(row["variant"], variant)
        self.assertEqual([audit["source_cut"] for audit in row["post_update_cut_audits"]], list(cuts))
        wanted_counts = {"current_common": owners, "retained_common": summaries[0]["retained_root_occurrences"],
            "current_rare": 1, "retained_rare": 6, "absent": 0, "unicode_casefold": 1, "unicode_short": 1,
            "current_tail": 1, "retained_tail": 1, "delegated_current": owners, "delegated_retained": owners,
            "artifact_current": owners, "artifact_retained_rare": 1, "single_changed": 1, "batch_changed": 17,
            "reappeared_current": owners - 16, "original_root_pending": owners,
            "retained_covered": summaries[0]["retained_root_occurrences"] // 2 + 17}
        self.assertEqual({name: values["returned_items"] for name, values in row["queries"].items()}, wanted_counts)
        for values in row["queries"].values():
            self.assertEqual(values["pages"], max(1, (values["returned_items"] + 24) // 25))
        updates = [row["phases"]["update"]] + [item["update"] for item in row["successive_updates"]]
        comparison = {"variant": variant, "total_comparison_elapsed_seconds": comparison_elapsed,
            "build_elapsed_seconds": row["phases"]["build"]["physical"]["elapsed_seconds"],
            "all_updates_elapsed_seconds": sum(item["physical"]["elapsed_seconds"] for item in updates),
            "all_queries_elapsed_seconds": sum(item["physical"]["elapsed_seconds"] for item in row["queries"].values()),
            "all_audits_elapsed_seconds": sum(item["audit"]["physical"]["elapsed_seconds"] for item in row["post_update_cut_audits"]),
            "all_updates_new_encoded_bytes": sum(item["physical"]["new_encoded_bytes"] for item in updates),
            "final_retained_encoded_bytes": row["successive_updates"][-1]["extent"]["encoded_bytes"]}
        prefix = ("CUMULATIVE_CAPTURE_128_COMPACT_CONTROL" if compact_page_keys else
                  {128: "CUMULATIVE_CAPTURE_128_CONTROL", 1024: "CUMULATIVE_CAPTURE_1024_CONTROL"}[owners])
        print(prefix + "=" + json.dumps({"measurements": [{
            "capture_owners": owners, "artifact_owners": owners, "initial_two_occurrence_owners": owners * 7 // 8,
            "initial_six_occurrence_owners": owners // 8, "batch_changed_captures": len(batch),
            "updates": 3, "source_cuts": summaries, "query_cases": 18, "query_page_size": 25,
            "fixture_phase_events": 1, "comparison_baseline_available": 0, "store_setup_performed": 0,
            "temporary_directory_setup": self.setup_work, "source_projection_preparation": source_work,
            "initial_delta_preparation": preparation, "experimental_layouts": layouts,
            "comparison_observations": [comparison], "total_elapsed_seconds": time.perf_counter() - started,
        }], "limits": [
            ("The separately selected128-Capture compact-key control reuses the full population recipe with lossless page-local key packing. Compact1024 is not admitted. Raw unittest discovery includes this control."
             if compact_page_keys else
             "Separately selected128/1024-Capture synthetic population controls share one recipe; neither runs automatically with the other or full qualification. Raw unittest discovery includes both."),
            "Real canonical Capture identities, descriptor renderer and source projectors derive fields. Synthetic custody/coverage cuts are not authenticated Store history, retained scientific material or production grants.",
            "Seven-eighths of Captures start with two gapped root occurrences; one-eighth with six. Each has one immutable delegated custody source and one artifact source in each scope, not repeated artifact revisions.",
            "Metadata templates repeat; numeric/hashes distinguish identities but do not establish prose diversity or match actual corpus bytes. Actual projected UTF8/codepoint/casefold extents and largest field are measured.",
            "No Store/index migration, source artifact-byte read, provider call, checkpoint or database copy occurs. Root descriptor metadata and delegated raw-body-withheld metadata are not artifact content.",
            f"Only candidate{variant} is measured with the default128-item/2MiB operation-local cache. Single Capture, fixed16-other-Capture batch and first Capture reappearance preserve exact source digest/custody origin and both scopes; no comparison ratio or production format selection.",
            "One build and three source-delta updates retain four roots, each independently source-audited after all writes. Fresh source derivation is not a builder-prepared index oracle.",
            "Eighteen lexical queries specify kind/field/variant/cut and optional keyset cursor, then exhaust advancing25-item pages. This is not typed Mission/Epoch/kind membership. Root occurrences and delegated revision0 remain distinct; full references/qualifications and original roots are asserted.",
            "Source deltas are candidate inputs; expanded Posting diagnostics follow measured updates and remain separately timed in total fixture cost. They are not free preparation or a replacement audit.",
            "Encoded extents are experimental JSON in uncommitted savepoints, not durable Store/WAL growth. Transient encode hashes are not persisted writes; legacy attribution category names do not classify every occurrence role.",
            "Process RSS is lifetime high water, not phase allocation. Fixture source inventories, one field map and decoded vectors remain materialized; bounded pages/cache do not establish bounded whole-process memory.",
            "Reused-target SQL/VM counters omit that existing connection; physical object counters cover it. Instrumented timings and OS cache effects are diagnostic, not an SLO or guaranteed scaling law.",
            "Six progress phases count source preparation, delta, build, three updates, four audits and eighteen query cases, not index nodes remaining or ETA. Source preparation includes source-oracle assertions and extent accounting.",
        ]}, sort_keys=True), flush=True)

    def test_128_capture_occurrence_population(self):
        self._capture_population_comparison(128)

    def test_128_capture_compact_keys_population(self):
        self._capture_population_comparison(128, compact_page_keys=True)

    def test_1024_capture_occurrence_population(self):
        self._capture_population_comparison(1024)

    def test_128_capture_occurrence_build_and_page_cache_diagnostic(self):
        self._capture_population_comparison(128, cache_diagnostic=True)

    def test_128_capture_compact_keys_build_and_page_cache_diagnostic(self):
        self._capture_population_comparison(128, cache_diagnostic=True, compact_page_keys=True)

    def test_single_1mib_context_occurrence_comparison(self):
        """One explicit development rung; raw unittest discovery includes it."""
        started = time.perf_counter()
        size, marker, shift = 1024 * 1024, "POSITION-RUN:", "offset-marker "
        run = "x" * (size - len(marker))
        account = marker + run
        first_selected, second_selected = "selected-term-a", "selected-term-b"
        append = " after-run-extension"
        qualification = "Normalization: pi; Straße finite degree only."
        self.assertEqual(len(account.encode("utf-8")), size)
        self.assertEqual(len(first_selected), len(second_selected))
        self.assertEqual(len(append), 20)

        def prepare_sources():
            sources, summaries = [], []
            for revision, (long_account, selected_account) in enumerate((
                (account, first_selected),
                (account, second_selected),
                (account, second_selected + append),
                (marker + shift + run, second_selected + append),
            ), 1):
                # The existing Context owner validates the complete semantic
                # record. This does not issue live authority or publish a head.
                record = context_module._record_from_document({
                    "schema_version": 3, "kind": "first_class_context",
                    "project_id": "project.rh", "mission_id": "mission.1",
                    "context_id": "context.position-control",
                    "purpose": "Synthetic position-encoding comparison only.",
                    "question": "Does complete qualified content survive physical encoding?",
                    "treatments": {
                        "unrelated": self._scientific_treatment(long_account, qualifications=[qualification]),
                        "used": self._scientific_treatment(selected_account, qualifications=[qualification]),
                    },
                    "exposed_treatments": [],
                    "known_omissions": ["No mathematical proof or source-custody claim."],
                    "restricted_uses": ["No omission of exact source qualifications."],
                    "restrictions": ["Synthetic structural fixture; no live authority."],
                    "independence_treatment": {"approach": "No independence claim."},
                })
                source = access_module.owner_source_projection(
                    project_id="project.rh", kind="context", identity="context.position-control",
                    revision=revision, payload_digest=record.digest_sha256,
                    origin_commit=revision, selected_at_commit=revision, document=record.document,
                )
                self.assertEqual(deep_thaw(source.document), deep_thaw(record.document))
                self.assertEqual(set(source.fields), {"root", "delegated"})
                summary = {"synthetic_cut": revision, "owner_document_bytes": len(canonical_json_bytes(record.document)),
                           "unrelated_account_utf8_bytes": len(long_account.encode("utf-8")),
                           "retained_sources": revision, "current_sources": 1}
                for variant, fields in source.fields.items():
                    content = fields["content"].casefold()
                    self.assertLess(content.index('"unrelated"'), content.index('"used"'))
                    self.assertIn(qualification.casefold(), content)
                    summary.update({variant + "_projected_utf8_bytes": sum(len(value.encode("utf-8")) for value in fields.values()),
                                    variant + "_casefolded_content_length": len(content),
                                    variant + "_dense_run_start": content.index(run)})
                if sources:
                    for field in ("known_omissions", "restricted_uses", "restrictions", "independence_treatment"):
                        self.assertEqual(source.document[field], sources[0].document[field])
                    for treatment in ("unrelated", "used"):
                        for field in ("question", "qualifications", "sources"):
                            self.assertEqual(source.document["treatments"][treatment][field],
                                             sources[0].document["treatments"][treatment][field])
                    self.assertNotEqual(source.payload_digest, sources[-1].payload_digest)
                sources.append(source)
                summaries.append(summary)
            retained_bytes = 0
            for summary in summaries:
                current_bytes = summary["root_projected_utf8_bytes"] + summary["delegated_projected_utf8_bytes"]
                retained_bytes += current_bytes
                summary.update(current_projected_utf8_bytes=current_bytes,
                               retained_projected_utf8_bytes=retained_bytes,
                               current_and_retained_projected_utf8_bytes=current_bytes + retained_bytes)
            for variant in ("root", "delegated"):
                lengths = [summary[variant + "_casefolded_content_length"] for summary in summaries]
                offsets = [summary[variant + "_dense_run_start"] for summary in summaries]
                self.assertEqual(lengths[1], lengths[0])
                self.assertEqual(lengths[2] - lengths[1], len(append))
                self.assertEqual(lengths[3] - lengths[2], len(shift))
                self.assertEqual(offsets[:3], [offsets[0]] * 3)
                self.assertEqual(offsets[3] - offsets[2], len(shift))
            inventories = tuple(
                tuple(("retained_history", source) for source in sources[:cut])
                + (("current_at_cut", sources[cut - 1]),)
                for cut in range(1, 5)
            )
            return inventories, summaries

        self._report_fixture_progress(0, 0, 1)
        (inventories, summaries), source_work = self._phase(prepare_sources)
        self._report_fixture_progress(0, 1, 1)
        query_cases = (
            ("dense_before_root", "xxx", "current_at_cut", "root", 1),
            ("dense_before_delegated", "xxx", "retained_history", "delegated", 1),
            ("equal_length_current", second_selected, "current_at_cut", "root", 2),
            ("old_selected_retained", first_selected, "retained_history", "delegated", 2),
            ("append_current", append.strip(), "current_at_cut", "root", 3),
            ("append_retained", second_selected, "retained_history", "delegated", 3),
            ("shift_current_root", shift.strip(), "current_at_cut", "root", 4),
            ("shift_current_delegated", shift.strip(), "current_at_cut", "delegated", 4),
            ("dense_final_retained_root", "xxx", "retained_history", "root", 4),
            ("dense_final_retained_delegated", "xxx", "retained_history", "delegated", 4),
            ("old_root_shift_absent", shift.strip(), "current_at_cut", "root", 1),
            ("absent_final", "missing-position-marker-9071", "retained_history", "delegated", 4),
            ("unicode_casefold", "STRASSE", "current_at_cut", "root", 4),
        )
        self.assertEqual(len(query_cases), 13)
        comparison_started = time.perf_counter()
        layouts, preparation = self._compare_retained_source_layouts(
            inventories[0], inventories[1], 1, 2,
            continuations=((3, inventories[2]), (4, inventories[3])),
            position_mode="oversized_compact", selected_queries=query_cases, position_census=True,
            occurrence_factoring=True,
            progress=lambda phase, completed, total: self._report_fixture_progress(phase - 5, completed, total),
        )
        comparison_elapsed = time.perf_counter() - comparison_started
        self.assertEqual(len(layouts), 1)
        row = layouts[0]
        self.assertEqual(row["variant"], 6)
        self.assertEqual([audit["source_cut"] for audit in row["post_update_cut_audits"]], [1, 2, 3, 4])
        censuses = [row["initial_current_delta_census"]] + [item["current_delta_census"] for item in row["successive_updates"]]
        self.assertGreaterEqual(censuses[0]["position_vectors"]["oversized_exact_vector_equal"], 2)
        self.assertGreaterEqual(censuses[1]["position_vectors"]["oversized_exact_vector_equal"], 2)
        self.assertGreater(censuses[1]["position_vectors"]["equal_vector_changed_field_length"], 0)
        self.assertGreaterEqual(censuses[2]["position_vectors"]["oversized_constant_translation_nonzero"], 2)
        self.assertEqual(row["queries"]["old_root_shift_absent"]["returned_items"], 0)
        self.assertEqual(row["queries"]["dense_final_retained_root"]["returned_items"], 4)
        self.assertEqual(row["queries"]["dense_final_retained_delegated"]["returned_items"], 4)
        self.assertEqual(row["queries"]["dense_final_retained_root"]["pages"], 2)
        updates = [row["phases"]["update"]] + [item["update"] for item in row["successive_updates"]]
        comparison = {
            "variant": row["variant"], "total_comparison_elapsed_seconds": comparison_elapsed,
            "build_elapsed_seconds": row["phases"]["build"]["physical"]["elapsed_seconds"],
            "all_updates_elapsed_seconds": sum(item["physical"]["elapsed_seconds"] for item in updates),
            "all_queries_elapsed_seconds": sum(item["physical"]["elapsed_seconds"] for item in row["queries"].values()),
            "all_audits_elapsed_seconds": sum(item["audit"]["physical"]["elapsed_seconds"] for item in row["post_update_cut_audits"]),
            "all_updates_new_encoded_bytes": sum(item["physical"]["new_encoded_bytes"] for item in updates),
            "final_retained_encoded_bytes": row["successive_updates"][-1]["extent"]["encoded_bytes"],
        }
        if all("user_cpu_seconds_delta" in item["work"]["process_resources"] for item in updates):
            comparison["all_updates_user_cpu_seconds"] = sum(item["work"]["process_resources"]["user_cpu_seconds_delta"] for item in updates)
        comparison["update_cpu_available"] = int("all_updates_user_cpu_seconds" in comparison)
        print("CUMULATIVE_POSITION_CODEC_CONTROL=" + json.dumps({"measurements": [{
            "owners": 1, "base_unrelated_account_utf8_bytes": size, "dense_run_codepoints": len(run), "synthetic_revisions": 4,
            "corrections": 3, "query_cases": 13, "fixture_phase_events": 1,
            "comparison_baseline_available": 0, "store_setup_performed": 0, "store_publications": 0,
            "checkpoint_copy_calls": 0, "copied_database_bytes": 0,
            "page_payload_bytes": 4096, "externalization_threshold_bytes": 4096 // 3,
            "temporary_directory_setup": self.setup_work,
            "source_projection_preparation": source_work, "source_cuts": summaries,
            "layout_delta_preparations": [{"variant": 6, "initial_delta_preparation": preparation}], "experimental_layouts": layouts,
            "comparison_observations": [comparison], "total_elapsed_seconds": time.perf_counter() - started,
        }], "limits": [
            "One explicit 1MiB individual-account synthetic Context control; raw unittest discovery includes it. Account, document and projected current/retained extents differ. Not the earlier Store result or full-growth qualification.",
            "The Context owner validates semantic records; real projectors derive qualified source fields. Separate source_entries diagnostics count the same logical relation. Synthetic origins/cuts/selections are not authenticated Store history or grants.",
            "No Store is constructed, published, checkpointed or copied. Temporary-directory setup, source projection and candidate phases are separate; zero copy counters describe absent operations.",
            "Only occurrence variant6 runs: owner-local field maps, current heads and retained presence events. Prior comparison arms are not rerun; no cross-shape timing ratio or production-format selection is claimed.",
            "Unrelated sorts before used in both canonical projections. Equal-length correction, later append and deliberate pre-run insertion separate source rekey, field-length change and absolute-position translation.",
            "Every root is independently source-audited after all updates. Audit components separate source derivation/sort, ordered source-plus-graph comparison and cleanup, not pure graph IO. Both scopes/projections retain exact reference, digest, origin, selection metadata and substring results with advancing pages.",
            "Qualifications and unchanged treatment/context fields are exact source assertions; index membership never replaces source authority or mathematical validity.",
            "Position census counts current lexical memberships, offsets and canonical absolute-vector bytes, not unique vectors or physical allocations. Equality and nonzero constant translation are distinct.",
            "The compact codec changes only lossless representation and still reconstructs complete positions. Sparse/tiny/grammar/corruption checks belong to the existing codec test owner, not this cost fixture.",
            "Writer externalizes positions above page/3 and uses compact only when smaller. Bootstrap, updates and independent audit derive qualified source maps. Update preimages retain exact source and typed-position checks, not digest-only trust.",
            "Encoded extents are retained experimental JSON inside uncommitted savepoints, not durable SQLite/WAL/checkpoint growth. Database/journal extents and phase resource counters remain separate.",
            "Hash calls/bytes include authentication and transient encodings, not just persisted writes. Overflow categories include every overflow use, not position vectors alone.",
            "Instrumented elapsed and process CPU observations are diagnostic, not an accepted SLO. Smaller retained bytes with material CPU regression does not authorize candidate promotion.",
            "Process peak RSS is lifetime high water, not phase allocation or bounded decode memory. Source maps/vectors still materialize. Expanded diagnostic deltas run after measured updates, are timed separately and released after their census; their cost remains in total fixture time.",
            "Page/cache bounds are unchanged. Source extent sums exact projected fields, not physical deduplication or allocation. Reused-target SQL/VM counters omit that connection; physical object counters cover it. OS warming is not isolated.",
            "One build, three updates, four independent exact-cut audits and thirteen qualified queries use six truthful progress phases. Semantic divergence fails; costs require explicit interpretation, not an automatic savings gate.",
        ]}, sort_keys=True), flush=True)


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
