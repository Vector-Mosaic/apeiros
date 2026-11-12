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

from research_core.discovery_feed import FeedStopped, advance_feed, source_from_selector, text_passages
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

    def _finish(self, sink, *, page_size=2):
        for _ in range(100):
            result = advance_feed(self.interface, state_path=self._state(), sink=sink, page_size=page_size)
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


if __name__ == "__main__":
    unittest.main()
