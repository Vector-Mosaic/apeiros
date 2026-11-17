from __future__ import annotations

import hashlib
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

PACKAGE = Path(__file__).resolve().parents[1]
for directory in (PACKAGE, Path(__file__).resolve().parent):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

from research_core.discovery_feed import (FeedStopped, LEGACY_SCHEMA, SCHEMA, advance_feed,
    source_from_selector, source_from_canonical_record, text_passages, _scope)
from research_core.discovery_semantic import (RECIPE, LEGACY_RECIPE, canonical_records,
    canonical_source_document, semantic_passages)
from research_core.json_support import canonical_json_bytes
from research_core.workspace_store import WorkspaceIntegrityError
from research_core.mission_operation_contract import RECORD_BRANCH
from research_core.research_model import deep_thaw
from research_core import workspace_store as store_module
import test_mission_retrieval as retrieval_fixtures


class AcknowledgedIndex:
    """Deterministic sink models an effect acknowledged before local crash."""

    def __init__(self):
        self.index_id = "a" * 64
        self.requests = []
        self.sources = {}
        self.fail_next_ingest = False

    def __call__(self, request):
        self.requests.append(deep_thaw(request))
        if request["operation"] == "ingest_source":
            source = deep_thaw(request["source"])
            self.sources[source["source_id"]] = source
            if self.fail_next_ingest:
                self.fail_next_ingest = False
                raise ConnectionError("lost reply after durable source ingestion")
        return {"status": "ok", "index_id": self.index_id}


class PassageTests(unittest.TestCase):
    def test_utf8_partition_has_no_gaps_rewrites_or_truncation(self):
        body = ("A proof fragment: ∀ε>0, δ ≤ ε. 𝛇 😀\n" * 2000) + "\nend"
        passages = text_passages(body, representation="captured_text")
        self.assertGreater(len(passages), 1)
        self.assertEqual("".join(item["text"] for item in passages), body)
        raw = body.encode("utf-8")
        offset = 0
        for item in passages:
            self.assertEqual(item["location"]["utf8_start"], offset)
            offset = item["location"]["utf8_end"]
            self.assertEqual(raw[item["location"]["utf8_start"]:offset].decode("utf-8"), item["text"])
            self.assertLessEqual(len(item["text"].encode("utf-8")), 16384)
        self.assertEqual(offset, len(raw))

    def test_context_entries_keep_every_authored_field_and_inherited_qualification(self):
        document = {"question": "Can the tail be controlled?", "restrictions": ["Only fixed degree."],
            "unknown_future_field": {"literal": "must not disappear"},
            "treatments": {"a": {"account": "An upper bound", "qualifications": ["not uniform"]},
                           "b": {"account": "A lower bound", "sources": ["claim:C-1"]}}}
        passages = semantic_passages(document, kind="context", representation="semantic_owner_projection")
        self.assertEqual(len(passages), 2)
        recovered = {}
        for passage in passages:
            unit = json.loads(passage["text"])
            self.assertEqual(unit["owner_context"], {key: value for key, value in document.items() if key != "treatments"})
            recovered.update(unit["authored_entry"]["treatments"])
            self.assertEqual(passage["extraction_recipe"], RECIPE)
            self.assertEqual(passage["location"]["fragment_count"], 1)
        self.assertEqual(recovered, document["treatments"])

    def test_unrelated_exposure_change_does_not_change_mathematical_treatment(self):
        document = {"purpose": "Mathematical context", "restrictions": ["Conditional only"],
            "treatments": {"bridge": {"question": "What remains?", "account": "Need a uniform estimate", "qualifications": [], "sources": []}},
            "exposed_treatments": [{"context_id": "other", "treatment_id": "a"}]}
        original = semantic_passages(document, kind="context", representation="semantic_owner_projection")
        revised = semantic_passages({**document, "exposed_treatments": [{"context_id": "other", "treatment_id": "b"}]},
            kind="context", representation="semantic_owner_projection")
        self.assertEqual(original[0], revised[0])
        self.assertNotEqual(original[-1]["text"], revised[-1]["text"])
        self.assertEqual(json.loads(original[-1]["text"])["authored_entry"]["exposed_treatments"], document["exposed_treatments"])

    def test_oversize_unit_is_lossless_and_changed_qualification_changes_whole_unit_digest(self):
        document = {"statement": "A long argument ∀ε>0. " * 3000, "hypotheses": ["positive measure only"]}
        passages = semantic_passages(document, kind="canonical", representation="canonical_record_projection")
        self.assertGreater(len(passages), 1)
        self.assertEqual(json.loads("".join(p["text"] for p in passages)), document)
        digest = hashlib.sha256("".join(p["text"] for p in passages).encode()).hexdigest()
        for index, passage in enumerate(passages):
            self.assertEqual(passage["location"]["semantic_unit_sha256"], digest)
            self.assertEqual(passage["location"]["fragment_index"], index)
            self.assertEqual(passage["location"]["fragment_count"], len(passages))
            self.assertTrue(passage["qualifications"])
            self.assertLessEqual(len(passage["text"].encode()), 16384)
        changed = semantic_passages({**document, "hypotheses": ["signed measure"]},
                                    kind="canonical", representation="canonical_record_projection")
        self.assertNotEqual(changed[-1]["location"]["semantic_unit_sha256"], digest)


class InternalFeedTests(unittest.TestCase):
    setUpClass = classmethod(retrieval_fixtures.RootRetrievalTests.setUpClass.__func__)
    setUp = retrieval_fixtures.RootRetrievalTests.setUp
    _request = staticmethod(retrieval_fixtures.RootRetrievalTests._request)
    _authorize = retrieval_fixtures.RootRetrievalTests._authorize
    _bind = retrieval_fixtures.RootRetrievalTests._bind
    _execute = retrieval_fixtures.RootRetrievalTests._execute
    _start = retrieval_fixtures.RootRetrievalTests._start
    _capture = retrieval_fixtures.RootRetrievalTests._capture

    def _state(self):
        return Path(self.temporary.name) / "feed" / "progress.json"

    def _finish(self, sink, *, page_size=64, **kwargs):
        for _ in range(1000):
            result = advance_feed(self.interface, state_path=self._state(), sink=sink, page_size=page_size, **kwargs)
            if result["complete"]:
                return result
        self.fail("bounded fixture feed failed to finish")

    def _branch(self, epoch, *, revised=False):
        payload = {"branch_id": "branch:branch.discovery-feed", "question": "Can a uniform estimate bridge the remaining region?",
                   "leverage_fingerprint": "discovery-feed-uniformity", "target_hook": "Compare all required quantifiers."}
        if revised:
            payload["revival_conditions"] = [{"condition": "A new tail bound may change the remaining region.", "owner_refs": []}]
        result = self._execute(RECORD_BRANCH, payload, executive_epoch_id=epoch)
        self.assertEqual(result["status"], "completed", result)

    def test_captured_mathematics_does_not_need_interpretation(self):
        epoch = self._start()
        capture_id = self._capture(epoch, "unused-obstruction").removeprefix("capture:")
        with self.store.direct_recovery_read_scope():
            cut = int(self.store.read_observation_cut()["project_commit"])
            source = source_from_selector(self.interface, {"source_family": "capture_artifacts",
                "identity": capture_id + "#0", "revision": None}, cut=cut)
            descriptor, original = self.store.read_raw_capture_artifact_bytes(cas=self.cas,
                mission_id="mission.1", capture_id=capture_id, artifact_ordinal=0)
        self.assertIsNotNone(source)
        self.assertEqual(source["original"]["sha256"], descriptor["blob_sha256"])
        self.assertEqual(source["original"]["sha256"], hashlib.sha256(original).hexdigest())
        self.assertEqual("".join(item["text"] for item in source["passages"]), original.decode("utf-8"))
        self.assertEqual(source["metadata"]["source_handle"], f"capture-artifact:{capture_id}#0")
        self.assertEqual(source["metadata"]["source_binding"]["project_commit"], source["source_commit"])
        self.assertNotIn("evidence_id", source["metadata"])

    def test_lost_reply_replays_same_cut_without_advancing_progress(self):
        self._start()
        sink = AcknowledgedIndex()
        sink.fail_next_ingest = True
        with self.assertRaises(ConnectionError):
            advance_feed(self.interface, state_path=self._state(), sink=sink, page_size=1)
        interrupted = json.loads(self._state().read_text())
        self.assertEqual(interrupted["pages_committed"], 0)
        self.assertEqual(interrupted["sources_processed"], 0)
        cut = interrupted["run"]["binding"]
        first_source = next(item["source"] for item in sink.requests if item["operation"] == "ingest_source")
        advance_feed(self.interface, state_path=self._state(), sink=sink, page_size=1)
        resumed = json.loads(self._state().read_text())
        self.assertEqual(resumed["run"]["binding"], cut)
        ingests = [item["source"] for item in sink.requests if item["operation"] == "ingest_source"]
        self.assertEqual(ingests[0], ingests[1])
        self.assertEqual(first_source, ingests[1])
        self.assertEqual(resumed["pages_committed"], 1)

    def test_incremental_feed_seeks_commits_and_keeps_intermediate_revisions(self):
        epoch = self._start()
        sink = AcknowledgedIndex()
        self._finish(sink)
        baseline = json.loads(self._state().read_text())["completed_binding"]["project_commit"]
        self._branch(epoch)
        self._branch(epoch, revised=True)
        capture_id = self._capture(epoch, "new-useful-method").removeprefix("capture:")
        forbidden = AssertionError("incremental feed enumerated retained identities/history")
        with (
            mock.patch.object(self.store, "read_owner_content_inventory_page", side_effect=forbidden),
            mock.patch.object(self.store, "read_retained_history_page", side_effect=forbidden),
            mock.patch.object(self.store, "read_owner_content_changes_page", side_effect=forbidden),
            mock.patch.object(self.store, "read_direct_recovery_facts", side_effect=forbidden),
            mock.patch.object(store_module, "_validated_journal_index", side_effect=forbidden),
        ):
            result = self._finish(sink, page_size=1)
        handles = {item["metadata"]["source_handle"] for item in sink.sources.values()}
        self.assertIn("branch:branch.discovery-feed@1", handles)
        self.assertIn("branch:branch.discovery-feed@2", handles)
        self.assertIn(f"capture-artifact:{capture_id}#0", handles)
        self.assertGreater(result["source_binding"]["project_commit"], baseline)
        before = len(sink.requests)
        again = advance_feed(self.interface, state_path=self._state(), sink=sink)
        self.assertEqual(again["state"], "current")
        self.assertEqual([item["operation"] for item in sink.requests[before:]], ["status"])

    def test_index_replacement_cannot_inherit_another_indexes_watermark(self):
        self._start()
        sink = AcknowledgedIndex()
        self._finish(sink)
        before = self._state().read_bytes()
        sink.index_id = "b" * 64
        with self.assertRaisesRegex(ValueError, "another source incarnation"):
            advance_feed(self.interface, state_path=self._state(), sink=sink)
        self.assertEqual(before, self._state().read_bytes())

    def test_requested_stop_retains_exact_replayable_page(self):
        self._start()
        sink = AcknowledgedIndex()
        with self.assertRaises(FeedStopped):
            advance_feed(self.interface, state_path=self._state(), sink=sink, stop_requested=lambda: True)
        self.assertEqual(json.loads(self._state().read_text())["pages_committed"], 0)
        self.assertFalse(any(item["operation"] == "ingest_source" for item in sink.requests))
        self._finish(sink)

    def test_complete_canonical_families_are_bound_to_independent_authority_and_exact_reads(self):
        self._start()
        sink = AcknowledgedIndex()
        before = self.store.read_metadata()["current_project_commit"]
        self._finish(sink)
        sources = [s for s in sink.sources.values() if s["metadata"].get("canonical_record")]
        with self.store.direct_recovery_read_scope():
            binding = _scope(self.interface, self.store.read_observation_cut())
            authority, records = canonical_records(self.interface, authority_digest=binding["canonical_authority_digest"])
            self.assertEqual(len(sources), len(records))
            self.assertEqual({s["metadata"]["canonical_record"]["family"] for s in sources}, set(self.canonical.state))
            cache = {}
            for source in sources:
                document = canonical_source_document(self.interface, source, cut=binding["project_commit"], cache=cache)
                self.assertEqual(source["original"]["sha256"], hashlib.sha256(canonical_json_bytes(document)).hexdigest())
                self.assertEqual(source["metadata"]["canonical_authority"], authority)
                self.assertEqual(source["metadata"]["source_commit_meaning"], "authenticated_availability_cut_not_authorship")
                self.assertTrue(source["metadata"]["discovery_extraction"]["complete"])
            corrupted = deep_thaw(sources[0])
            corrupted["original"]["sha256"] = "0" * 64
            with self.assertRaisesRegex(WorkspaceIntegrityError, "differs from its exact"):
                canonical_source_document(self.interface, corrupted, cut=binding["project_commit"], cache=cache)
        self.assertEqual(self.store.read_metadata()["current_project_commit"], before)

    def test_canonical_identity_and_availability_cut_stay_stable_on_ordinary_catchup(self):
        epoch = self._start()
        sink = AcknowledgedIndex()
        self._finish(sink)
        canonical = json.loads(self._state().read_text())["canonical"]
        baseline = len(sink.requests)
        self._branch(epoch)
        self._finish(sink)
        self.assertEqual(json.loads(self._state().read_text())["canonical"], canonical)
        self.assertFalse(any(r["operation"] == "ingest_source" and r["source"]["metadata"].get("canonical_record")
                             for r in sink.requests[baseline:]))

    def test_explicit_finished_recipe_upgrade_preserves_checkpoint_and_replays_interruption(self):
        self._start()
        sink = AcknowledgedIndex()
        self._finish(sink)
        state = json.loads(self._state().read_text())
        state.update(schema_version=LEGACY_SCHEMA, recipe=LEGACY_RECIPE)
        state.pop("canonical")
        self._state().write_text(json.dumps(state))
        with self.assertRaisesRegex(ValueError, "extraction recipe"):
            advance_feed(self.interface, state_path=self._state(), sink=sink)
        sink.fail_next_ingest = True
        with self.assertRaises(ConnectionError):
            advance_feed(self.interface, state_path=self._state(), sink=sink, page_size=1,
                         upgrade_recipe_from=LEGACY_RECIPE)
        interrupted = json.loads(self._state().read_text())
        self.assertEqual(interrupted["schema_version"], SCHEMA)
        self.assertEqual(interrupted["prior_extraction"]["completed_binding"], state["completed_binding"])
        self.assertEqual(interrupted["sources_processed"], state["sources_processed"])
        exact = [r["source"] for r in sink.requests if r["operation"] == "ingest_source"][-1]
        advance_feed(self.interface, state_path=self._state(), sink=sink, page_size=1,
                     upgrade_recipe_from=LEGACY_RECIPE)
        self.assertEqual(exact, [r["source"] for r in sink.requests if r["operation"] == "ingest_source"][-1])
        self._finish(sink, upgrade_recipe_from=LEGACY_RECIPE)
        self.assertEqual(json.loads(self._state().read_text())["recipe"], RECIPE)

    def test_legacy_in_progress_upgrade_refuses_without_index_effect(self):
        self._start()
        sink = AcknowledgedIndex()
        advance_feed(self.interface, state_path=self._state(), sink=sink, page_size=1)
        state = json.loads(self._state().read_text())
        state.update(schema_version=LEGACY_SCHEMA, recipe=LEGACY_RECIPE)
        self._state().write_text(json.dumps(state))
        before = self._state().read_bytes()
        count = len(sink.requests)
        with self.assertRaisesRegex(ValueError, "finish the retained legacy feed"):
            advance_feed(self.interface, state_path=self._state(), sink=sink, upgrade_recipe_from=LEGACY_RECIPE)
        self.assertEqual(before, self._state().read_bytes())
        self.assertEqual([r["operation"] for r in sink.requests[count:]], ["status"])


if __name__ == "__main__":
    unittest.main()
