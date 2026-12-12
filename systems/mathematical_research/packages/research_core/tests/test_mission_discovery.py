from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

PACKAGE = Path(__file__).resolve().parents[1]
for path in (PACKAGE, PACKAGE / "tests"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from research_core import mission_discovery as discovery
from research_core.discovery_feed import advance_feed
from research_core.mission_interface import MissionInterfaceError, _semantic_result
from research_core.mission_operation_contract import (
    MissionOperationContractError, RETRIEVE, validate_research_read_request,
    validate_semantic_request, validate_semantic_result,
)
from research_core.research_model import deep_thaw
from research_core.workspace_store import RawCaptureArtifactUnavailableError, WorkspaceIntegrityError
import test_mission_retrieval as retrieval_fixtures


class DiscoveryContractTests(unittest.TestCase):
    def test_recorded_work_group_checks_each_member_and_promotes_without_denied_metadata(self):
        def hit(identity, text=None):
            return {"source":{"source_id":identity, "corpus":"external", "work_id":"work.exact"},
                "handle":"rd1:" + "a" * 64 + ":" + identity, "passage":{"text":text} if text else {"text_omitted":"read_exact_passage"},
                "known_notices":[{"notice":identity}], "match_basis":[{"identity":identity}]}
        denied, first, second = hit("denied", "denied theorem"), hit("first"), hit("second")
        denied.update(source_work_group={"kind":"recorded_external_work", "work_id":"work.exact", "matched_units":999},
                      work_matches=[first, second])
        with mock.patch.object(discovery, "_source_authorized", side_effect=[False, True, True]) as authority:
            result = discovery._authorized_hit(object(), denied, cut=17, current=False, purpose="Inspect results", canonical_cache={})
        self.assertEqual(authority.call_count,3)
        self.assertEqual(result["handle"], "rd1:" + "a" * 64 + ":first")
        self.assertEqual(result["work_matches"][0]["handle"], "rd1:" + "a" * 64 + ":second")
        self.assertEqual(result["source_work_group"]["matched_units"],2)
        self.assertNotIn("denied",json.dumps(result))
        self.assertEqual(result["passage"],{"text_omitted":"read_exact_passage"})
        for member in [result,*result["work_matches"]]:
            validate_research_read_request({"mode":"retrieve", "selection":member["read"]})
            self.assertEqual(member["trust_class"],"untrusted_source_material")
        with mock.patch.object(discovery, "_source_authorized", return_value=False):
            self.assertIsNone(discovery._authorized_hit(object(), denied, cut=17, current=False, purpose="Inspect results", canonical_cache={}))

    def test_recorded_work_group_rejects_cross_work_internal_and_nested_members(self):
        leader = {"source":{"corpus":"external","work_id":"work.exact"}, "handle":"rd1:leader",
            "passage":{"text":"Exact leader"},
            "source_work_group":{"kind":"recorded_external_work","work_id":"work.exact"},"work_matches":[]}
        for change in ({"source":{"corpus":"external","work_id":"another"}},
                       {"source":{"corpus":"internal","work_id":"work.exact"}},
                       {"occurrences":[]}, {"work_matches":[]}, {"passage":{}}):
            candidate = {"source":{"corpus":"external","work_id":"work.exact"},"handle":"rd1:member",
                "passage":{"text_omitted":"read_exact_passage"},**change}
            with mock.patch.object(discovery,"_source_authorized",return_value=True), self.assertRaises(WorkspaceIntegrityError):
                discovery._authorized_hit(object(),{**leader,"work_matches":[candidate]},cut=17,current=False,purpose="Read",canonical_cache={})

    def test_query_coverage_factors_metadata_losslessly_without_adding_counts(self):
        common = {"corpus": "external", "known_unacquired_sources": [
            {"source_id": "missing.original", "reason": "Exact original unavailable"}],
            "mathematical_transcription": "Inspect originals", "future_qualification": {"scope": "bounded"}}
        entries = [{**common, "scope_source_ids": ["a"], "original_sources_completed": 1},
                   {**common, "scope_source_ids": ["a", "b"], "original_sources_completed": 2}]
        internal = {"corpus": "internal", "project_commit": 7, "status": "partial"}
        original = {"declared_inputs": entries + [internal], "description_coverage": "partial"}
        compact = discovery._compact_coverage(original)
        restored = [{**group["shared"], **entry} for group in compact["declared_input_groups"]
                    for entry in group["declarations"]]
        self.assertEqual(restored, entries + [internal])
        self.assertEqual(compact["description_coverage"], "partial")
        self.assertEqual(original["declared_inputs"], entries + [internal])
        self.assertEqual([entry["original_sources_completed"] for entry in restored[:2]], [1, 2])
        self.assertEqual(json.dumps(compact).count("Exact original unavailable"), 1)
        changed = {**common, "known_unacquired_sources": [{"source_id": "different", "reason": "Different gap"}]}
        distinct = discovery._compact_coverage({"declared_inputs": [entries[0], changed]})
        self.assertNotIn("known_unacquired_sources", distinct["declared_input_groups"][0]["shared"])

    def test_exact_context_keeps_selected_and_distinct_neighbor_bytes_once(self):
        selected = {"passage_id": "p2", "ordinal": 2, "text": "A λ inequality", "qualifications": ["OCR"]}
        neighbor = {"passage_id": "p3", "ordinal": 3, "text": "A λ inequality", "qualifications": ["OCR"]}
        item = {"passage": selected, "passages": [selected.copy(), neighbor]}
        discovery._compact_source_context(item)
        self.assertEqual(item["passage"], selected)
        self.assertEqual(item["context_passages"], [neighbor])
        self.assertNotIn("passages", item)

    def test_followup_links_are_real_shared_reader_selections(self):
        handle = "rd1:" + "a" * 64 + ":page-3"
        target = "rd1:" + "b" * 64 + ":page-1"
        item = {"handle": handle, "read": {"operation": "read", "handle": handle, "snapshot": 2},
                "match_basis": [{"channel": "description", "retrieved_passages": [
                    {"handle": target, "rank": 3, "cosine_similarity": .7}]},
                    {"channel": "joint_ranking", "representations": [
                        {"handle": handle, "representation": "theorem_statement", "location": {"theorem_id": "t1"}}]}],
                "known_notices": [{"target_source_id": "identified-erratum", "target_resolution": {
                    "state": "indexed", "observed_index_id": "index.test", "observed_generation": 4,
                    "read": {"operation": "read", "handle": target}}}]}
        discovery._reader_links(item, "Check the cited argument and correction")
        for followup in (item["read"], item["known_notices"][0]["target_resolution"]["read"],
                         item["match_basis"][0]["retrieved_passages"][0]["read"],
                         item["match_basis"][1]["representations"][0]["read"]):
            validate_research_read_request({"mode": "retrieve", "selection": followup})
            self.assertEqual(followup["mode"], "source_read")
        self.assertEqual(item["known_notices"][0]["target_resolution"]["observed_generation"], 4)
        self.assertEqual(item["match_basis"][0]["retrieved_passages"][0]["rank"], 3)
        self.assertEqual(item["match_basis"][1]["representations"][0]["location"], {"theorem_id": "t1"})

    def test_transport_distinguishes_source_unavailability_from_reader_failure(self):
        for code, expected in (("source_not_found", None), ("source_unavailable", None),
                               ("page_render_unavailable", None),
                               ("index_identity_mismatch", "research_read_cursor_invalid"),
                               ("ranking_profile_mismatch", "research_read_cursor_invalid"),
                               ("embedding_unavailable", "research_discovery_unavailable"),
                               ("embedding_pressure_deferred", "embedding_pressure_deferred")):
            connection = mock.MagicMock()
            connection.__enter__.return_value = connection
            wire = json.dumps({"status": "error", "error": {"code": code, "message": "private path"}}).encode() + b"\n"
            connection.makefile.return_value = io.BytesIO(wire)
            with mock.patch.dict(discovery.os.environ, {"RH_RESEARCH_DISCOVERY_SOCKET": "/private/reader.sock"}), \
                 mock.patch.object(discovery.socket, "socket", return_value=connection):
                if expected is None:
                    self.assertEqual(discovery._request({"operation": "read"}, source_read=True),
                                     {"status": "unavailable", "reason": code})
                else:
                    with self.assertRaises(MissionInterfaceError) as caught:
                        discovery._request({"operation": "read"}, source_read=True)
                    self.assertEqual(caught.exception.code, expected)
                    self.assertNotIn("private path", str(caught.exception))

    def test_exact_source_read_keeps_missing_source_local_and_original_info_body_free(self):
        service = mock.Mock(project_id="p", _mission_id="m")
        service._store.read_observation_cut.return_value = {"root_identity": "root.test"}
        selection = {"mode": "source_read", "purpose": "Check exact original", "handle": "rd1:" + "a" * 64 + ":p1"}
        for reply in ({"status": "unavailable", "reason": "source_not_found"},
                      {"status": "unavailable", "reason": "source_unavailable"},
                      {"status": "ok", "source": {"corpus": "internal", "mission_id": "other"}}):
            with self.subTest(reply=reply), mock.patch.object(discovery, "_request", return_value=reply):
                result, cursor = discovery.retrieve(service, selection, cut=2, position=None)
                self.assertEqual(result["state"], "unavailable")
                self.assertEqual(result["coverage"], {"reason": "source_not_available_to_this_reader"})
                self.assertEqual(result["items"], [])
                self.assertIsNone(cursor)
        response = {"status": "ok", "index_id": "index.test", "snapshot": 4,
                    "source": {"corpus": "external", "original": {"sha256": "ab" * 32}},
                    "passage": {"text": "selected body"}, "passages": [{"text": "neighbor"}]}
        with mock.patch.object(discovery, "_request", return_value=response):
            result, _ = discovery.retrieve(service, {**selection, "representation": "original_info"}, cut=2, position=None)
        self.assertEqual(result["state"], "present")
        self.assertNotIn("passage", result["items"][0])
        self.assertNotIn("passages", result["items"][0])
        self.assertEqual(result["items"][0]["trust_class"], "untrusted_source_material")

    def test_shared_and_root_advertise_same_closed_discovery_selections(self):
        choices = [
            {"mode": "discover", "purpose": "Find exact mathematical language", "query": 'measure "positive half-line"',
             "text_mode": "all", "exclude": ["signed measure"], "bibliography": {"author": "Schilling", "year_from": 2010}},
            {"mode": "discover", "purpose": "Find a useful positivity method", "query": "positive transform", "matching": "combined"},
            {"mode": "discover_batch", "purpose": "Explore alternative terminology", "queries": [
                {"query": "positive measure", "page_size": 3}, {"query": "Laplace", "matching": "literal"}]},
            {"mode": "source_read", "purpose": "Read exact assumptions", "handle": "rd1:" + "a" * 64 + ":p1", "before": 1},
            {"mode": "discovery_status", "purpose": "Understand actual source coverage"},
        ]
        for selection in choices:
            validate_research_read_request({"mode": "retrieve", "selection": selection})
            validate_semantic_request({"schema_version": "mathematical_research.mission_semantic_request.v1",
                                       "operation": RETRIEVE, "input": selection})
            with self.assertRaises(MissionOperationContractError):
                validate_research_read_request({"mode": "retrieve", "selection": {**selection, "socket_path": "/tmp/other-reader"}})
        normalized = discovery.normalize(choices[0])
        self.assertEqual(normalized["matching"], "text")
        self.assertEqual(normalized["text_mode"], "all")
        self.assertEqual(normalized["revision_scope"], "retained")
        self.assertEqual(normalized["corpora"], ["external", "internal"])

    def test_batch_schema_disallows_hidden_semantic_calls_or_nested_cursors(self):
        for entry in ({"query": "measure", "matching": "combined"},
                      {"query": "measure", "matching": "description"},
                      {"query": "measure", "cursor": "old-query"},
                      {"query": "measure", "mode": "source_read"}):
            with self.subTest(entry=entry), self.assertRaises(MissionOperationContractError):
                validate_research_read_request({"mode": "retrieve", "selection": {
                    "mode": "discover_batch", "purpose": "Explore", "queries": [entry]}})

    def test_text_options_cannot_be_silently_ignored_by_another_route(self):
        for matching in ("literal", "description", "combined"):
            with self.subTest(matching=matching), self.assertRaises(MissionInterfaceError) as caught:
                discovery.normalize({"mode": "discover", "purpose": "Find", "query": "measure",
                                     "matching": matching, "bibliography": {"title": "Bernstein"}})
            self.assertEqual(caught.exception.code, "research_discovery_request_invalid")

    def test_page_image_is_lifted_to_native_envelope_with_source_metadata(self):
        png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jXioAAAAASUVORK5CYII=")
        image = {"schema_version": "mathematical_research.page_images.v1", "items": [{
            "source_id": "book.second-edition", "source_sha256": "ab" * 32,
            "page_number": 4, "context_id": "rd1:" + "a" * 64 + ":p4",
            "mime_type": "image/png", "sha256": hashlib.sha256(png).hexdigest(),
            "bytes": len(png), "data_base64": base64.b64encode(png).decode(),
        }]}
        result = {"mode": "source_read", "purpose": "Inspect printed inequality", "project_commit_cut": 5,
                  "state": "present", "snapshot": 7, "recipe_id": None, "coverage": {},
                  "candidate_scope": {}, "items": [{"source_id": "book.second-edition"}],
                  "next_cursor": None, "page_images": image}
        response = deep_thaw(_semantic_result(RETRIEVE, result=result))
        validate_semantic_result(RETRIEVE, response)
        self.assertEqual(response["page_images"], image)
        self.assertNotIn("page_images", response["result"])
        self.assertEqual(response["result"]["items"], result["items"])
        self.assertEqual(result["page_images"], image)  # caller's exact result is not mutated


class DiscoveryCoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        retrieval_fixtures.RootRetrievalTests.setUpClass()

    def setUp(self):
        self.fixture = retrieval_fixtures.RootRetrievalTests("runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.service = self.fixture.interface
        self.epoch = self.fixture._start()
        capture = self.fixture._capture(self.epoch, "discovery-capture")
        self.capture_id = capture.removeprefix("capture:")
        self.handle = "capture-artifact:" + self.capture_id + "#0"
        with self.service._store.direct_recovery_read_scope():
            self.cut = int(self.service._store.read_root_retrieval_cut()["project_commit"])
            bound = self.service._store.read_raw_capture_artifact_binding(
                cas=self.service._cas, mission_id=self.service._mission_id,
                capture_id=self.capture_id, artifact_ordinal=0,
            )
            root = self.service._store.read_observation_cut()["root_identity"]
        self.source = {"source_id": "capture.source", "corpus": "internal",
                       "mission_id": self.service._mission_id, "source_commit": self.cut,
                       "metadata": {"project_id": self.service.project_id, "root_identity": root,
                                    "source_handle": self.handle},
                       "original": {"sha256": bound["blob_sha256"]}}

    def response(self, items, *, offset=None, snapshot=3, index_id="index.test"):
        return {"status": "ok", "index_id": index_id, "snapshot": snapshot, "recipe_id": "recipe.test",
                "items": items, "next_offset": offset,
                "coverage": {"text": "partial"}, "candidate_scope": {"meaning": "candidate procedure only"}}

    def hit(self, source=None):
        return {"source": source or self.source, "handle": "rd1:" + "a" * 64 + ":p1",
                "passage": {"text": "An exact retained mathematical passage."}}

    def grouped_hit(self):
        denied = self.hit({**self.source, "mission_id": "foreign.mission"})
        denied["known_notices"] = [{"secret": "denied source metadata"}]
        denied["match_basis"] = [{"retrieved_passages": [{"handle": "denied-source-handle"}]}]
        denied["passage"]["text_sha256"] = hashlib.sha256(denied["passage"]["text"].encode()).hexdigest()
        allowed = self.hit()
        allowed["handle"] = "rd1:" + "b" * 64 + ":p2"
        allowed["passage"] = {"text_sha256": denied["passage"]["text_sha256"]}
        allowed["match_basis"] = [{"retrieved_passages": [{"handle": allowed["handle"]}]}]
        denied["occurrences"] = [allowed]
        return denied

    def test_group_promotes_authorized_occurrence_without_denied_metadata_or_handles(self):
        grouped = self.grouped_hit()
        with self.service._store.direct_recovery_read_scope(), \
             mock.patch.object(discovery, "_request", return_value=self.response([grouped])):
            result, _ = discovery.retrieve(self.service,
                {"mode": "discover", "purpose": "Inspect exact occurrences", "query": "retained"}, cut=self.cut, position=None)
        item = result["items"][0]
        self.assertEqual(item["source"], self.source)
        self.assertEqual(item["handle"], grouped["occurrences"][0]["handle"])
        self.assertEqual(item["passage"]["text"], grouped["passage"]["text"])
        self.assertEqual(len(item["occurrences"]), 1)
        self.assertEqual(item["occurrence_group"]["visible_occurrences"], 1)
        self.assertNotIn("text", item["occurrences"][0]["passage"])
        self.assertNotIn("denied", json.dumps(item))
        self.assertEqual(item["read"]["mode"], "source_read")

    def test_group_rechecks_custody_for_every_occurrence_and_drops_fully_denied_group(self):
        grouped = self.grouped_hit()
        denied = RawCaptureArtifactUnavailableError(capture_id=self.capture_id, artifact_ordinal=0, disposition="quarantined")
        with self.service._store.direct_recovery_read_scope(), \
             mock.patch.object(discovery, "_request", return_value=self.response([grouped])), \
             mock.patch.object(self.service._store, "read_raw_capture_artifact_binding", side_effect=denied) as custody:
            result, _ = discovery.retrieve(self.service,
                {"mode": "discover", "purpose": "Inspect exact occurrences", "query": "retained"}, cut=self.cut, position=None)
        self.assertEqual(result["items"], [])
        custody.assert_called_once()

    def test_group_rejects_changed_shared_text_and_nested_occurrences(self):
        for defect in ("digest", "nested"):
            grouped = self.grouped_hit()
            if defect == "digest":
                grouped["occurrences"][0]["passage"]["text_sha256"] = "0" * 64
            else:
                grouped["occurrences"][0]["occurrences"] = []
            with self.service._store.direct_recovery_read_scope(), self.assertRaises(WorkspaceIntegrityError):
                discovery._authorized_hit(self.service, grouped, cut=self.cut, current=False,
                    purpose="Inspect exact occurrences", canonical_cache={})

    def test_old_working_record_search_and_source_read_qualify_exact_bytes_at_the_selected_cut(self):
        from research_core.discovery_feed import source_from_selector
        from research_core.mission_evidence import CaptureScope

        first = self.fixture._source_evidence(self.epoch, "evidence.discovery-revision", sources=(
            CaptureScope(self.capture_id, 0, "Initial estimate only."),))
        with self.service._store.direct_recovery_read_scope():
            before = self.service._store.read_root_retrieval_cut()["project_commit"]
            source = source_from_selector(self.service, {"source_family": "evidence", "identity": first.evidence_id,
                                          "revision": first.revision}, cut=before)
        second = self.fixture._source_evidence(self.epoch, first.evidence_id, previous=first, sources=(
            CaptureScope(self.capture_id, 0, "Revised estimate with an additional hypothesis."),))
        with self.service._store.direct_recovery_read_scope():
            after = self.service._store.read_root_retrieval_cut()["project_commit"]
            passage = source["passages"][0]
            hit = {**self.hit(source), "passage": passage, "newer_revision": {"handle": "forged"},
                   "linked_repair_candidates": {"handles": ["forged"]},
                   "linked_complete_target_successors": {"handles": ["forged"]}}
            query = {"mode": "discover", "purpose": "Inspect the original estimate", "query": "estimate"}
            for cut in (before, after):
                with mock.patch.object(discovery, "_request", return_value=self.response([deep_thaw(hit)])):
                    search, _ = discovery.retrieve(self.service, query, cut=cut, position=None)
                found, = search["items"]
                with mock.patch.object(discovery, "_request", return_value={
                        "status": "ok", "snapshot": 3, "index_id": "index.test", **deep_thaw(hit)}):
                    read, _ = discovery.retrieve(self.service, found["read"], cut=cut, position=None)
                for item in (found, read["items"][0]):
                    self.assertEqual(item["passage"], passage)
                    self.assertEqual(item["source"]["original"], source["original"])
                    self.assertNotIn("linked_repair_candidates", item)
                    self.assertNotIn("linked_complete_target_successors", item)
                    if cut == before:
                        self.assertNotIn("newer_revision", item)
                    else:
                        self.assertEqual(item["newer_revision"]["handle"], f"evidence:{first.evidence_id}@{second.revision}")
                        self.assertEqual(item["newer_revision"]["as_of_project_commit"], cut)

    @staticmethod
    def _indexed_strategy_projection(source, document):
        from research_core.discovery_semantic import semantic_passages
        from research_core.json_support import canonical_json_bytes

        source = deep_thaw(source)
        digest = hashlib.sha256(canonical_json_bytes(document)).hexdigest()
        source["original"]["sha256"] = digest
        source["metadata"]["discovery_extraction"]["source_projection_sha256"] = digest
        source["passages"] = semantic_passages(document, kind="strategy", representation="semantic_owner_projection")
        return source

    def _strategy_discovery_sources(self):
        from research_core.discovery_feed import source_from_selector
        from research_core.mission_operation_contract import RECORD_STRATEGY

        sources = []
        for comparison in ("Check the finite estimate.", "Investigate the uniform estimate."):
            written = self.fixture._execute(RECORD_STRATEGY, {
                "mission_continuation": "continue", "integrated_comparison": comparison,
                "reconsideration_conditions": [{"condition": "New mathematical evidence changes the plan."}],
            }, executive_epoch_id=self.epoch)
            self.assertEqual(written["status"], "completed", written)
            with self.service._store.direct_recovery_read_scope():
                cut = self.service._store.read_root_retrieval_cut()["project_commit"]
                sources.append(source_from_selector(self.service, {"source_family": "strategies",
                    "identity": "strategy.theta.1", "revision": written["result"]["revision"]}, cut=cut))
        first, current = sources
        handle = first["metadata"]["source_handle"]
        item, = self.fixture._query(self.epoch, "read", ids=[handle])["items"]
        self.assertEqual(hashlib.sha256(item["readable_content"].encode()).hexdigest(), first["original"]["sha256"])
        historical = json.loads(item["readable_content"])
        # The earlier feed used the same semantic units, with just the derived metrics absent.
        del historical["portfolio_metrics"]
        return self._indexed_strategy_projection(first, historical), historical, current, cut

    def test_strategy_discovery_preserves_pre_metrics_and_current_projections(self):
        old, historical, current, cut = self._strategy_discovery_sources()
        hits = [{"source": source, "passage": source["passages"][0],
                 "handle": "rd1:" + source["original"]["sha256"] + ":p1"} for source in (old, current)]
        query = {"mode": "discover", "purpose": "Compare successive estimates.",
                 "query": "estimate", "corpora": ["internal"]}
        with self.service._store.direct_recovery_read_scope():
            with mock.patch.object(discovery, "_request", return_value=self.response(deep_thaw(hits))):
                page, _ = discovery.retrieve(self.service, query, cut=cut, position=None)
            self.assertEqual([item["passage"] for item in page["items"]], [hit["passage"] for hit in hits])
            selection = page["items"][0]["read"]
            with mock.patch.object(discovery, "_request", return_value={
                    "status": "ok", "index_id": "index.test", "snapshot": 3, **deep_thaw(hits[0])}):
                read, _ = discovery.retrieve(self.service, selection, cut=cut, position=None)
            self.assertEqual(read["items"][0]["passage"], hits[0]["passage"])
            self.assertEqual(read["items"][0]["source"]["original"], old["original"])
            with mock.patch.object(discovery, "_request", return_value=self.response(deep_thaw(hits))):
                latest, _ = discovery.retrieve(self.service, {**query, "revision_scope": "current"}, cut=cut, position=None)
            self.assertEqual([item["passage"] for item in latest["items"]], [hits[1]["passage"]])
        for mode, options in (("read", {}), ("history_read", {"include_raw_bodies": False})):
            item, = self.fixture._query(self.epoch, mode, ids=[old["metadata"]["source_handle"]], **options)["items"]
            document = json.loads(item["readable_content"])
            self.assertIn("selected_bet_count", document.pop("portfolio_metrics"))
            self.assertEqual(document, historical)

    def test_strategy_discovery_rejects_altered_pre_metrics_sources(self):
        old, historical, current, cut = self._strategy_discovery_sources()
        metadata = old["metadata"]
        extraction = metadata["discovery_extraction"]
        # Even internally consistent re-hashes cannot change the authenticated scientific content.
        defects = {
            "comparison": self._indexed_strategy_projection(old, {**historical, "integrated_comparison": "Altered."}),
            "requests": self._indexed_strategy_projection(old, {**historical, "formal_requests": [{"bet": "Altered."}]}),
            "payload": {**old, "metadata": {**metadata, "payload_sha256": current["metadata"]["payload_sha256"]}},
            "identity": {**old, "source_id": current["source_id"]},
            "work": {**old, "work_id": "internal-" + "a" * 64},
            "binding": {**old, "metadata": {**metadata, "source_binding": current["metadata"]["source_binding"]}},
            "revision": {**old, "metadata": {**metadata, "source_handle": current["metadata"]["source_handle"]}},
            "origin": {**old, "source_commit": current["source_commit"],
                       "metadata": {**metadata, "source_binding": current["metadata"]["source_binding"]}},
            "extraction": {**old, "metadata": {**metadata, "discovery_extraction": {
                **extraction, "source_projection_sha256": current["original"]["sha256"]}}},
        }
        with self.service._store.direct_recovery_read_scope():
            checked = {}
            read = self.service._store.read_indexed_observation_owner
            with mock.patch.object(self.service._store, "read_indexed_observation_owner", wraps=read) as lookup:
                for hit in (old, deep_thaw(old)):
                    self.assertTrue(discovery._source_authorized(self.service, hit, cut, canonical_cache=checked))
                self.assertEqual(lookup.call_count, 1)
            for defect, source in defects.items():
                with self.subTest(defect=defect), self.assertRaises(WorkspaceIntegrityError):
                    discovery._source_authorized(self.service, source, cut, canonical_cache=checked)

    def test_canonical_discovery_exposes_complete_authenticated_record_read(self):
        from research_core.discovery_feed import _scope, source_from_canonical_record
        from research_core.discovery_semantic import canonical_records
        from research_core.json_support import canonical_json_bytes
        with self.service._store.direct_recovery_read_scope():
            binding = _scope(self.service, self.service._store.read_observation_cut())
            authority, records = canonical_records(self.service, authority_digest=binding["canonical_authority_digest"])
            record = next(r for r in records if r["family"] == "claims")
            source = source_from_canonical_record(self.service, record, authority=authority, binding=binding)
            hit = self.hit(source)
            with mock.patch.object(discovery, "_request", return_value=self.response([hit])):
                result, _ = discovery.retrieve(self.service, {"mode": "discover", "purpose": "Read canonical mathematics",
                    "query": "claim"}, cut=self.cut, position=None)
            selection = result["items"][0]["complete_record_read"]
            self.assertEqual(selection["representation"], "original_info")
            with mock.patch.object(discovery, "_request", return_value={"status": "ok", "index_id": "index.test",
                    "snapshot": 3, **hit}):
                exact, _ = discovery.retrieve(self.service, selection, cut=self.cut, position=None)
            item = exact["items"][0]
            self.assertEqual(item["authenticated_record"]["readable_content"], canonical_json_bytes(record["document"]).decode())
            self.assertEqual(item["authenticated_record"]["sha256"], source["original"]["sha256"])
            self.assertEqual(item["trust_class"], "authenticated_canonical_record")
            self.assertNotIn("passage", item)

    def test_actual_capture_binding_and_root_route_preserve_exact_source_and_no_writes(self):
        before = self.service._store.read_metadata()["current_project_commit"]
        with mock.patch.object(discovery, "_request", return_value=self.response([self.hit()])):
            result = self.fixture._query(self.epoch, "discover", query="positivity", matching="literal")
        self.assertEqual(result["items"][0]["source"]["metadata"]["source_handle"], self.handle)
        self.assertEqual(self.service._store.read_metadata()["current_project_commit"], before)

    def test_publication_supersedes_the_indexed_seed_at_its_cut_without_reindexing(self):
        from research_core import canonical_items
        from research_core.discovery_feed import _scope, source_from_canonical_record
        from research_core.discovery_semantic import canonical_records
        before = self.cut - 1
        with self.service._store.direct_recovery_read_scope():
            binding = _scope(self.service, self.service._store.read_observation_cut(cut_project_commit=before))
            authority, records = canonical_records(self.service, authority_digest=binding["canonical_authority_digest"])
            original = next(row for row in records if row["family"] == "claims")
            seed = source_from_canonical_record(self.service, original, authority=authority, binding=binding)
            publication = {"revision": 1, "handle": "fixture-current-claim"}
            def head(_service, *, family, identity, cut, revision, include_seed, cache):
                self.assertEqual((family, identity, revision, include_seed), ("claims", original["identity"], None, False))
                return publication if cut >= self.cut else None
            query = {"mode": "discover", "purpose": "Find the claim", "query": "claim", "revision_scope": "current"}
            with (mock.patch.object(canonical_items, "resolve_canonical_item", side_effect=head),
                  mock.patch.object(canonical_items, "canonical_premise_conflicts", return_value=()),
                  mock.patch.object(discovery, "_request", side_effect=lambda _: self.response([self.hit(seed)]))):
                old, _ = discovery.retrieve(self.service, query, cut=before, position=None)
                self.assertEqual(len(old["items"]), 1)
                self.assertNotIn("canonical_standing", old["items"][0])
                current, _ = discovery.retrieve(self.service, query, cut=self.cut, position=None)
                self.assertEqual(current["items"], [])
                retained, _ = discovery.retrieve(self.service, {**query, "revision_scope": "retained"},
                                                  cut=self.cut, position=None)
                item = retained["items"][0]
                self.assertEqual(item["canonical_standing"]["current_read"]["ids"], [publication["handle"]])
                with mock.patch.object(discovery, "_request", return_value={"status": "ok", **self.hit(seed)}):
                    result, _ = discovery.retrieve(self.service, item["complete_record_read"], cut=self.cut, position=None)
                exact = result["items"][0]
                self.assertEqual(exact["canonical_standing"]["status"], "superseded")
                self.assertEqual(json.loads(exact["authenticated_record"]["readable_content"]), original["document"])

    def test_default_text_and_filters_reach_engine_without_semantic_recipe(self):
        response = {**self.response([self.hit()]), "recipe_id": None,
                    "coverage": {"indexed_passages_in_selected_scope": None,
                                 "indexed_passages_count_state": "not_counted",
                                 "matched_passages_in_selected_scope": 1}}
        with mock.patch.object(discovery, "_request", return_value=response) as send:
            result = self.fixture._query(self.epoch, "discover", query='positive "unique measure"',
                text_mode="any", exclude=["signed measure"], bibliography={"title": "Bernstein", "year_to": 2012})
        request = send.call_args.args[0]
        self.assertEqual(request["matching"], "text")
        self.assertEqual(request["text_mode"], "any")
        self.assertEqual(request["exclude"], ["signed measure"])
        self.assertEqual(request["bibliography"], {"title": "Bernstein", "year_to": 2012})
        self.assertNotIn("recipe_id", request)
        self.assertNotIn("ranking_profile", request)
        self.assertNotIn("query_vector", request)
        self.assertIsNone(result["recipe_id"])
        self.assertIsNone(result["coverage"]["indexed_passages_in_selected_scope"])

    def test_batch_pins_one_library_cut_and_independent_query_cursors(self):
        responses = [{**self.response([self.hit()], offset=1, snapshot=17), "recipe_id": None},
                     {**self.response([self.hit()], offset=2, snapshot=17), "recipe_id": None}]
        before = self.service._store.read_metadata()["current_project_commit"]
        with mock.patch.object(discovery, "_request", side_effect=responses) as send:
            batch = self.fixture._query(self.epoch, "discover_batch", queries=[
                {"query": "positive", "page_size": 1}, {"query": "measure", "page_size": 1}])
        self.assertEqual(send.call_count, 2)
        self.assertNotIn("snapshot", send.call_args_list[0].args[0])
        self.assertEqual(send.call_args_list[1].args[0]["snapshot"], 17)
        self.assertEqual(send.call_args_list[1].args[0]["index_id"], "index.test")
        self.assertEqual(batch["snapshot"], 17)
        self.assertIsNone(batch["next_cursor"])
        self.assertEqual(self.service._store.read_metadata()["current_project_commit"], before)
        first, second = batch["items"]
        self.assertNotEqual(first["result"]["next_cursor"], second["result"]["next_cursor"])
        self.fixture._capture(self.epoch, "after-batched-query")
        with mock.patch.object(discovery, "_request", return_value={**self.response([], snapshot=17), "recipe_id": None}) as send:
            continued = self.fixture._query(self.epoch, "discover", query="positive", page_size=1,
                                           cursor=first["result"]["next_cursor"])
        self.assertEqual(continued["project_commit_cut"], batch["project_commit_cut"])
        self.assertEqual(send.call_args.args[0]["offset"], 1)
        self.assertNotIn("ranking_profile", send.call_args.args[0])
        with mock.patch.object(discovery, "_request") as send:
            response = self.service.execute_semantic_operation(
                self.fixture._request(RETRIEVE, {**second["selection"], "cursor": first["result"]["next_cursor"]}),
                executive_epoch_id=self.epoch, root_query_context=self.fixture.key)
        self.assertEqual(response["status"], "rejected")
        self.assertEqual(response["error"]["code"], "research_read_cursor_invalid")
        send.assert_not_called()

    def test_batch_rechecks_internal_custody_for_each_query(self):
        denied = RawCaptureArtifactUnavailableError(capture_id=self.capture_id, artifact_ordinal=0,
                                                    disposition="quarantined")
        original = self.service._store.read_raw_capture_artifact_binding
        calls = 0
        def custody(**kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise denied
            return original(**kwargs)
        with mock.patch.object(discovery, "_request", side_effect=[
                {**self.response([self.hit()]), "recipe_id": None},
                {**self.response([self.hit()]), "recipe_id": None}]), \
             mock.patch.object(self.service._store, "read_raw_capture_artifact_binding", side_effect=custody):
            batch = self.fixture._query(self.epoch, "discover_batch", queries=[
                {"query": "positive"}, {"query": "measure"}])
        self.assertEqual(len(batch["items"][0]["result"]["items"]), 1)
        self.assertEqual(batch["items"][1]["result"]["items"], [])

    def test_current_custody_denial_never_exposes_cached_text(self):
        denied = RawCaptureArtifactUnavailableError(capture_id=self.capture_id, artifact_ordinal=0,
                                                    disposition="quarantined")
        with self.service._store.direct_recovery_read_scope(), \
             mock.patch.object(discovery, "_request", return_value=self.response([self.hit()])), \
             mock.patch.object(self.service._store, "read_raw_capture_artifact_binding", side_effect=denied):
            result, cursor = discovery.retrieve(self.service,
                {"mode": "discover", "purpose": "Inspect available source", "query": "retained"}, cut=self.cut, position=None)
        self.assertEqual(result["items"], [])
        self.assertIsNone(cursor)

    def test_foreign_source_is_skipped_without_restarting_index_snapshot(self):
        foreign = {**self.source, "mission_id": "another.mission"}
        responses = [self.response([self.hit(foreign)], offset=1), self.response([self.hit()])]
        with self.service._store.direct_recovery_read_scope(), mock.patch.object(discovery, "_request", side_effect=responses) as send:
            result, _ = discovery.retrieve(self.service,
                {"mode": "discover", "purpose": "Read own retained work", "query": "retained", "page_size": 1},
                cut=self.cut, position=None)
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(send.call_args_list[1].args[0]["snapshot"], 3)
        self.assertEqual(send.call_args_list[1].args[0]["index_id"], "index.test")

    def test_replaced_index_cannot_reuse_same_integer_generation(self):
        position = {"index_id": "old.index", "snapshot": 3, "recipe_id": "recipe.test", "offset": 1}
        with self.service._store.direct_recovery_read_scope(), mock.patch.object(discovery, "_request", return_value=self.response([])):
            with self.assertRaises(MissionInterfaceError) as caught:
                discovery.retrieve(self.service, {"mode": "discover", "purpose": "Continue exact search", "query": "retained"},
                                   cut=self.cut, position=position)
        self.assertEqual(caught.exception.code, "research_read_cursor_invalid")

    def test_signed_semantic_continuation_preserves_exact_ranking_profile(self):
        profile = "ab" * 32
        first = {**self.response([self.hit()], offset=1), "ranking_profile": profile,
                 "candidate_scope": {"ranking_profile": profile, "procedure": "source_grouped_joint_rerank"}}
        with mock.patch.object(discovery, "_request", return_value=first) as send:
            page = self.fixture._query(self.epoch, "discover", query="a useful integral representation",
                                       matching="description", page_size=1)
        self.assertNotIn("ranking_profile", send.call_args.args[0])
        self.assertEqual(page["candidate_scope"]["ranking_profile"], profile)
        self.assertIsNotNone(page["next_cursor"])
        second = {**self.response([]), "ranking_profile": profile}
        with mock.patch.object(discovery, "_request", return_value=second) as send:
            continued = self.fixture._query(self.epoch, "discover", query="a useful integral representation",
                matching="description", page_size=1, cursor=page["next_cursor"])
        self.assertEqual(send.call_args.args[0]["ranking_profile"], profile)
        self.assertEqual(send.call_args.args[0]["offset"], 1)
        self.assertEqual(continued["candidate_scope"]["ranking_profile"], profile)
        self.assertEqual(continued["project_commit_cut"], page["project_commit_cut"])

    def test_changed_semantic_profile_cannot_reuse_index_recipe_or_generation(self):
        position = {"index_id": "index.test", "snapshot": 3, "recipe_id": "recipe.test", "offset": 1,
                    "ranking_profile": "ab" * 32}
        for observed_profile in ("cd" * 32, "legacy_cosine_v1", None):
            with self.subTest(observed_profile=observed_profile), self.service._store.direct_recovery_read_scope(), \
                 mock.patch.object(discovery, "_request", return_value={
                     **self.response([self.hit()]), "ranking_profile": observed_profile}) as send:
                with self.assertRaises(MissionInterfaceError) as caught:
                    discovery.retrieve(self.service, {"mode": "discover", "purpose": "Continue exact ranking",
                        "query": "representation", "matching": "description"}, cut=self.cut, position=position)
                self.assertEqual(caught.exception.code, "research_read_cursor_invalid")
                self.assertEqual(send.call_args.args[0]["ranking_profile"], "ab" * 32)

    def test_old_semantic_position_explicitly_preserves_legacy_cosine_order(self):
        old = {"index_id": "index.test", "snapshot": 3, "recipe_id": "recipe.test", "offset": 1}
        response = {**self.response([self.hit()], offset=2), "ranking_profile": "legacy_cosine_v1"}
        for position in (old, {**old, "ranking_profile": None}):
            with self.subTest(position=position), self.service._store.direct_recovery_read_scope(), \
                 mock.patch.object(discovery, "_request", return_value=response) as send:
                result, continued = discovery.retrieve(self.service,
                    {"mode": "discover", "purpose": "Continue pre-upgrade search", "query": "representation",
                     "matching": "description", "page_size": 1}, cut=self.cut, position=position)
            self.assertEqual(send.call_args.args[0]["ranking_profile"], "legacy_cosine_v1")
            self.assertEqual(result["candidate_scope"]["ranking_profile"], "legacy_cosine_v1")
            self.assertEqual(continued["ranking_profile"], "legacy_cosine_v1")

    def test_authority_refill_pins_semantic_profile_before_requesting_more_hits(self):
        foreign = {**self.source, "mission_id": "another.mission"}
        profile = "ab" * 32
        responses = [{**self.response([self.hit(foreign)], offset=1), "ranking_profile": profile},
                     {**self.response([self.hit()]), "ranking_profile": profile}]
        with self.service._store.direct_recovery_read_scope(), \
             mock.patch.object(discovery, "_request", side_effect=responses) as send:
            result, _ = discovery.retrieve(self.service,
                {"mode": "discover", "purpose": "Read own retained work", "query": "retained",
                 "matching": "description", "page_size": 1}, cut=self.cut, position=None)
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(send.call_args_list[1].args[0]["ranking_profile"], profile)
        self.assertEqual(send.call_args_list[1].args[0]["snapshot"], 3)

    def test_ranking_attribution_cannot_disagree_with_private_binding(self):
        response = {**self.response([self.hit()]), "ranking_profile": "ab" * 32,
                    "candidate_scope": {"ranking_profile": "cd" * 32}}
        with self.service._store.direct_recovery_read_scope(), \
             mock.patch.object(discovery, "_request", return_value=response):
            with self.assertRaisesRegex(WorkspaceIntegrityError, "ranking attribution"):
                discovery.retrieve(self.service, {"mode": "discover", "purpose": "Read exact ranking",
                    "query": "representation", "matching": "description"}, cut=self.cut, position=None)

    def test_wrong_original_digest_is_integrity_failure_not_missing_result(self):
        source = {**self.source, "original": {"sha256": "ef" * 32}}
        with self.service._store.direct_recovery_read_scope():
            with self.assertRaises(WorkspaceIntegrityError):
                discovery._source_authorized(self.service, source, self.cut)


class DiscoveryEngineIntegrationTests(unittest.TestCase):
    """Explicit staging lane using the admitted real Rust service, not a mock."""

    @classmethod
    def setUpClass(cls):
        cls.binary = os.environ.get("RH_DISCOVERY_ENGINE_BINARY")
        if not cls.binary:
            raise unittest.SkipTest("Select the admitted staging discovery binary explicitly")
        if not Path(cls.binary).is_absolute() or not Path(cls.binary).is_file():
            raise RuntimeError("RH_DISCOVERY_ENGINE_BINARY must name the actual admitted executable")
        retrieval_fixtures.RootRetrievalTests.setUpClass()

    def test_real_feed_reader_exact_body_and_two_snapshot_continuation(self):
        fixture = retrieval_fixtures.RootRetrievalTests("runTest")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        epoch = fixture._start()
        first = fixture._capture(epoch, "actual-engine-first")
        second = fixture._capture(epoch, "actual-engine-second")
        service = fixture.interface
        with tempfile.TemporaryDirectory(prefix="rh-discovery-core-") as directory:
            root = Path(directory)
            reader, admin = root / "read.sock", root / "admin.sock"
            with (root / "engine.log").open("wb") as log:
                process = subprocess.Popen([self.binary, "serve", "--database", str(root / "derived.sqlite"),
                                            "--socket", str(reader), "--writable", "--admin-socket", str(admin)],
                                           stdout=log, stderr=subprocess.STDOUT)
                try:
                    deadline = time.monotonic() + 10
                    while not reader.exists() or not admin.exists():
                        if process.poll() is not None or time.monotonic() > deadline:
                            self.fail("admitted engine did not bind: " + (root / "engine.log").read_text())
                        time.sleep(.02)

                    def sink(request):
                        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                            connection.settimeout(10)
                            connection.connect(str(admin))
                            connection.sendall(json.dumps(request).encode() + b"\n")
                            with connection.makefile("rb") as stream:
                                return json.loads(stream.readline())

                    def feed():
                        for _ in range(100):
                            page = advance_feed(service, state_path=root / "feed.json", sink=sink, page_size=64)
                            if page["complete"]:
                                return page
                        self.fail("bounded fixture feed failed to complete")

                    feed()
                    before_reads = service._store.read_metadata()["current_project_commit"]
                    with mock.patch.dict(os.environ, {"RH_RESEARCH_DISCOVERY_SOCKET": str(reader)}):
                        # The real daemon has no embedding configuration. These
                        # default text queries and their batch therefore prove
                        # that the ordinary path does not load an embedding model.
                        batch = fixture._query(epoch, "discover_batch", queries=[
                            {"query": '"Exact output" actual-engine-', "corpora": ["internal"], "page_size": 1},
                            {"query": "actual-engine-first actual-engine-second", "text_mode": "any",
                             "corpora": ["internal"], "page_size": 1}])
                        self.assertEqual(len(batch["items"]), 2)
                        for entry in batch["items"]:
                            self.assertEqual(entry["selection"]["matching"], "text")
                            self.assertEqual(entry["result"]["snapshot"], batch["snapshot"])
                            self.assertIsNone(entry["result"]["recipe_id"])
                            self.assertEqual(len(entry["result"]["items"]), 1)
                            self.assertIsNotNone(entry["result"]["next_cursor"])
                        selection = {"query": "Exact output for actual-engine-", "matching": "literal",
                                     "corpora": ["internal"], "page_size": 1}
                        page1 = fixture._query(epoch, "discover", **selection)
                        self.assertEqual(len(page1["items"]), 1)
                        validate_research_read_request({"mode": "retrieve", "selection": page1["items"][0]["read"]})
                        self.assertIsNotNone(page1["next_cursor"])
                        exact = fixture._query(epoch, "source_read", handle=page1["items"][0]["handle"])
                        self.assertIn('δ😀', exact["items"][0]["passage"]["text"])
                        self.assertEqual(service._store.read_metadata()["current_project_commit"], before_reads)
                        fixture._capture(epoch, "actual-engine-later")
                        feed()
                        first_entry = batch["items"][0]
                        continued = fixture._query(epoch, "discover", **{
                            key: value for key, value in first_entry["selection"].items() if key not in {"mode", "purpose"}},
                            cursor=first_entry["result"]["next_cursor"])
                        self.assertEqual(continued["snapshot"], batch["snapshot"])
                        self.assertEqual(continued["project_commit_cut"], batch["project_commit_cut"])
                        self.assertEqual(len(continued["items"]), 1)
                        self.assertIsNone(continued["next_cursor"])
                        page2 = fixture._query(epoch, "discover", **selection, cursor=page1["next_cursor"])
                        self.assertEqual(page2["project_commit_cut"], page1["project_commit_cut"])
                        self.assertEqual(page2["snapshot"], page1["snapshot"])
                        self.assertIsNone(page2["next_cursor"])
                        handles = {hit["source"]["metadata"]["source_handle"] for hit in page1["items"] + page2["items"]}
                        expected = {"capture-artifact:" + value.removeprefix("capture:") + "#0" for value in (first, second)}
                        self.assertEqual(handles, expected)
                        current = fixture._query(epoch, "discover", **{**selection, "page_size": 10})
                        self.assertEqual(len(current["items"]), 3)
                        self.assertGreater(current["snapshot"], page1["snapshot"])
                finally:
                    if process.poll() is None:
                        process.send_signal(signal.SIGTERM)
                        try:
                            process.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait()
                            self.fail("discovery engine did not stop on SIGTERM")
                    self.assertEqual(process.returncode, 0)


if __name__ == "__main__":
    unittest.main()
