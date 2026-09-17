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

    def _compare_retained_source_layouts(self, before_inventory, after_inventory, before_cut, after_cut):
        """Same two physical experiments over this fixture's authenticated cuts.

        Immutable source inventories are shared inputs, never index-derived
        expected relations. This coordinator does not create a Store codec.
        """
        def entries(inventory):
            for scope, source in inventory:
                yield from access_module.source_entries(source, scope)

        def keyed_sources(inventory):
            result = {}
            for scope, source in inventory:
                key = (scope, source.project_id, source.mission_id, source.kind, source.identity,
                       source.revision, source.origin_commit, tuple(sorted(source.fields)))
                self.assertNotIn(key, result)
                result[key] = (scope, source)
            return result

        def prepare_delta():
            old, new = keyed_sources(before_inventory), keyed_sources(after_inventory)
            removed_sources = [value for key, value in old.items() if key not in new or new[key] != value]
            added_sources = [value for key, value in new.items() if key not in old or old[key] != value]
            return tuple(entries(removed_sources)), tuple(entries(added_sources)), len(removed_sources), len(added_sources)

        (removals, additions, removed_sources, added_sources), preparation = self._phase(prepare_delta)
        self.assertGreater(len(removals), 0)
        self.assertGreater(len(additions), len(removals))

        def audit(layout, root, inventory):
            count = 0
            with index_module._SortedEntries(entries(inventory), integrity_error=layout_fixture.IndexIntegrityError) as expected:
                for wanted, observed in zip_longest(expected.iter_entries(), layout.iter_entries(root)):
                    self.assertIsNotNone(wanted)
                    self.assertIsNotNone(observed)
                    self.assertEqual((observed[0], observed[1].key), (wanted[0], wanted[1].key))
                    self.assertEqual(observed[1]._canonical_bytes(), wanted[1]._canonical_bytes())
                    count += 1
            return count

        def query_sources(inventory, scope, variant):
            return {
                (source.kind, source.identity, source.revision): source
                for source_scope, source in inventory
                if source_scope == scope and source.kind == "context" and variant in source.fields
            }

        def query(layout, root, sources, cut, query_text, *, scope="current_at_cut", variant="root"):
            view = layout_fixture._LayoutSearchDiscriminator(layout, root)
            prefix = ("lexical", "project.rh", "mission.1", scope, variant, "context", "content")
            found, cursor, page_count = [], None, 0
            while True:
                page, more = view.page(prefix, query_text, 3, after=cursor, origin_commit_at_most=cut)
                if isinstance(layout, layout_fixture._MultiwayRangeDiscriminator):
                    self.assertEqual((layout._depth, layout._cache, layout._pending, layout._cache_bytes), (0, {}, {}, 0))
                page_count += 1
                for posting in page:
                    source = sources[posting.key]
                    self.assertIn(query_text.casefold(), source.fields[variant]["content"].casefold())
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
            return {"keys": found, "returned_items": len(found), "pages": page_count}

        target_path = Path(self.temporary.name) / "small-layout-control.sqlite3"
        rows = []
        with closing(sqlite3.connect(target_path)) as target:
            packed = layout_fixture._PackedPostingDiscriminator(target, leaf_bytes=2048)
            ranges = layout_fixture._MultiwayRangeDiscriminator(packed)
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

            def extent():
                count, size = layout_fixture._layout_totals(target)
                return {"objects": count, "encoded_bytes": size,
                        "sqlite_logical_bytes": target.execute("PRAGMA page_count").fetchone()[0]
                            * target.execute("PRAGMA page_size").fetchone()[0],
                        "database_file_bytes": target_path.stat().st_size,
                        "journal_file_bytes": Path(str(target_path) + "-journal").stat().st_size
                            if Path(str(target_path) + "-journal").exists() else 0}

            for variant, layout in enumerate((packed, ranges)):
                target.execute("SAVEPOINT layout_control")
                try:
                    costs, query_costs = {}, {}
                    def build():
                        with index_module._SortedEntries(entries(before_inventory),
                                                        integrity_error=layout_fixture.IndexIntegrityError) as ordered:
                            return layout.build(ordered)

                    root, costs["build"] = measure(build, classify=True)
                    initial_extent = extent()
                    before_count, costs["before_source_audit"] = measure(lambda: audit(layout, root, before_inventory))
                    changed_root, costs["update"] = measure(
                        lambda: layout.replace_source(root, removals, additions), classify=True,
                    )
                    changed_extent = extent()
                    after_count, costs["after_source_audit"] = measure(lambda: audit(layout, changed_root, after_inventory))
                    old_count, costs["old_root_source_audit"] = measure(lambda: audit(layout, root, before_inventory))
                    self.assertEqual(old_count, before_count)
                    self.assertEqual(after_count, before_count - len(removals) + len(additions))
                    # The rejected whole-manifest query measurements are
                    # retained at source checkpoint 0000000000; do not repeat
                    # their expensive full-manifest reads in this next pass.
                    query_cases = (
                        ("literal", "finite interface", "current_at_cut", "root", True),
                        ("short_casefold", "ß", "current_at_cut", "root", True),
                        ("rare", "only-owner-07", "current_at_cut", "root", True),
                        ("broad", "controlcase", "current_at_cut", "root", True),
                        ("absent", "absent-control-query-987654321", "current_at_cut", "root", True),
                        ("updated", "local-delta-control", "current_at_cut", "root", False),
                        ("retained_updated", "local-delta-control", "retained_history", "root", False),
                        ("delegated_short", "ß", "current_at_cut", "delegated", False),
                    ) if variant else ()
                    for name, text, selected_scope, projection, use_before in query_cases:
                        selected_root, selected_inventory, selected_cut = (
                            (root, before_inventory, before_cut) if use_before
                            else (changed_root, after_inventory, after_cut)
                        )
                        sources = query_sources(selected_inventory, selected_scope, projection)
                        expected = sorted(key for key, source in sources.items()
                                          if text.casefold() in source.fields[projection]["content"].casefold())
                        result, work = measure(lambda: query(layout, selected_root, sources, selected_cut,
                            text, scope=selected_scope, variant=projection))
                        self.assertEqual(result.pop("keys"), expected)
                        self.assertEqual(work["physical"]["new_objects"], 0)
                        self.assertEqual(work["physical"]["new_encoded_bytes"], 0)
                        query_costs[name] = {"source_cut": selected_cut, **result, **work}
                    if variant:
                        sources = query_sources(before_inventory, "current_at_cut", "root")
                        self.assertFalse(any("local-delta-control" in source.fields["root"]["content"]
                                             for source in sources.values()))
                        absent, work = measure(lambda: query(layout, root, sources, before_cut, "local-delta-control"))
                        self.assertEqual(absent.pop("keys"), [])
                        self.assertEqual(absent["returned_items"], 0)
                        self.assertEqual(work["physical"]["new_objects"], 0)
                        query_costs["old_root_updated"] = {"source_cut": before_cut, **absent, **work}
                    row = {"variant": variant, "before_cut": before_cut, "after_cut": after_cut,
                           "before_sources": len(before_inventory), "after_sources": len(after_inventory),
                           "before_memberships": before_count, "after_memberships": after_count,
                           "removed_sources": removed_sources, "added_sources": added_sources,
                           "removed_memberships": len(removals), "added_memberships": len(additions),
                           "independent_relation_equal": 1, "old_root_equal": 1,
                           "phases": costs, "query_measurements_available": int(bool(variant)),
                           "extents": {"after_build": initial_extent, "after_update": changed_extent}}
                    if variant:
                        self.assertEqual((ranges._cache, ranges._pending, ranges._depth), ({}, {}, 0))
                        row.update(queries=query_costs, query_page_local_reuse=1,
                                   page_payload_bytes=ranges.page_bytes, cache_peak_items=ranges.peak_cache_items,
                                   cache_peak_encoded_bytes=ranges.peak_cache_bytes,
                                   cache_items_limit=ranges.cache_items_limit,
                                   cache_encoded_bytes_limit=ranges.cache_bytes_limit)
                    rows.append(row)
                finally:
                    target.execute("ROLLBACK TO layout_control")
                    target.execute("RELEASE layout_control")
                self.assertEqual(layout_fixture._layout_totals(target), (0, 0))
        return rows, preparation

    def test_small_current_codec_build_query_update_and_independent_audit(self):
        epoch = self._start()
        records = {}
        phases = {}
        extents = {"before": self._extent()}
        qualification = "Synthetic finite interface only; uniform extension requires another argument."

        def construct():
            for owner in range(8):
                treatments = {}
                for ordinal in range(8):
                    words = " ".join(f"controlcase Straße finite interface term{number:03d}" for number in range(64))
                    account = (words * 2)[:2048]
                    if owner == 7 and ordinal == 7:
                        account += " only-owner-07"
                    treatments[f"part{ordinal}"] = self._scientific_treatment(account, qualifications=[qualification])
                identity = f"context.index-control.{owner:02d}"
                records[identity] = self._scientific_context(epoch, identity, treatments)

        _, phases["ordinary_store_construction"] = self._phase(construct)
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
                target.execute("CREATE TABLE owner_content_index_node (node_digest TEXT PRIMARY KEY NOT NULL CHECK(length(node_digest)=64), node_kind TEXT NOT NULL CHECK(node_kind IN ('directory','posting')), node_json TEXT NOT NULL)")
                target.execute("BEGIN")
                return with_sources(lambda retained, current: access_module.bootstrap_owner_content_index(
                    target, project_id="project.rh", source_project_commit=cut,
                    retained_sources=retained, current_sources=current))

        descriptor, phases["bulk_authenticate_sort_build_commit"] = self._phase(bulk_build)
        extents["bulk_target"] = self._extent(scratch)
        self.assertGreater(descriptor["entry_count"], 0)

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
            "bulk_entry_count_including_genesis": descriptor["entry_count"],
            "small_patch_request_bytes": len(canonical_json_bytes(request)),
            "phases": phases, "queries": queries, "extents": extents, "experimental_layouts": layouts,
            }],
            "limits": [
                "Synthetic ~256 KiB authorized-field development rung; no production source-shape or scale qualification.",
                "Ordinary construction includes real owner publication; bulk build is a fresh private index from authenticated real Store sources, not an offline migration or deployment proof.",
                "Bulk scope includes small genesis owners; reported Context payload/field bytes describe only the eight added Contexts.",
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

    def test_small_exact_source_and_latest_output_amplification(self):
        epoch = self._start()
        cas = EvidenceCAS(self.store.paths)
        blob = replace(cas.ingest_bytes(
            b"Synthetic navigation discriminator; no mathematical claim.",
            original_name="growthfixture.txt", media_type="text/plain", encoding="utf-8",
        ).record, availability_state="verified_available")
        latest_outputs = []
        exact_sources = []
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

        print("CUMULATIVE_NAVIGATION_CONTROL=" + json.dumps({"measurements": [{
            "latest_outputs": latest_outputs, "exact_sources": exact_sources,
            }], "limits": [
                "Synthetic 8/32 old Capture and 4/64 KiB plus 2 MiB+257-byte source fixtures only; no production-scale or source-shape claim.",
                "Source pages reuse one full selected-Blob snapshot per page. Canonical whole-buffer secret classification retains O(Blob size) memory; neither chunk/page allocation nor page-proportional IO is established.",
                "Read phases exclude fixture construction, source publication, succession and initial source-binding lookup.",
                "Selected-blob bytes count actual Python stream reads, including security/authentication reads, not physical disk IO or unique bytes.",
                "Capture records inspected counts authenticated batch descriptors before latest-output filtering, not underlying index nodes; SQL/index counters report separate work.",
                "Instrumented cache-warm process observations are diagnostic; peak RSS is process-lifetime high water and OS IO counters may reflect caching.",
                "The caller retains fixture bytes and reassembles all pages; process RSS does not isolate server page working memory.",
                "Exact bytes, scopes, historical revision binding, page digests and read-only Store metadata remain asserted; no retrieval policy or index format changes here.",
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
