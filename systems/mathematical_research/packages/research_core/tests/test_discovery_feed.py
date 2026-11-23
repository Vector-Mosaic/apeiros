from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from functools import partial
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from unittest import mock

PACKAGE = Path(__file__).resolve().parents[1]
for directory in (PACKAGE, Path(__file__).resolve().parent):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

from research_core.discovery_feed import (FeedStopped, LEGACY_SCHEMA, SCHEMA, advance_feed,
    source_from_selector, source_from_canonical_record, text_passages, _scope)
from research_core.discovery_semantic import (RECIPE, PREVIOUS_RECIPE, LEGACY_RECIPE, canonical_records,
    canonical_source_document, semantic_passages)
from research_core.json_support import canonical_json_bytes
from research_core.workspace_store import WorkspaceIntegrityError
from research_core.mission_operation_contract import RECORD_BRANCH
from research_core.research_model import deep_thaw
from research_core import workspace_store as store_module
import test_mission_retrieval as retrieval_fixtures


def _upkeep_retry(database):
    path = Path(os.environ.get("RH_DISCOVERY_UPKEEP_ADAPTER",
        PACKAGE.parents[1] / "services/research-discovery/deploy/upkeep/source.py"))
    spec = spec_from_file_location("discovery_test_upkeep_source", path)
    adapter = module_from_spec(spec)
    spec.loader.exec_module(adapter)
    return partial(adapter.read_with_retry, database)


def _sqlite_busy():
    exc = sqlite3.OperationalError("database is locked")
    exc.sqlite_errorcode = sqlite3.SQLITE_BUSY
    exc.sqlite_errorname = "SQLITE_BUSY"
    return exc


def assert_published_discovery(test, service, *, claim_id, seed_ref, published):
    """Exercise discovery on the live publication in the participant Admission fixture."""
    from research_core.discovery_feed import _published_claim_source
    from research_core.intermediate_admission import published_claim_id
    from research_core.mission_discovery import _authorized_hit
    with service._store.direct_recovery_read_scope():
        origin = published["origin_project_commit"]
        cut = service._store.read_observation_cut()["project_commit"]
        selector = {"source_family": "evidence", "identity": published_claim_id(service._mission_id, claim_id),
                    "revision": published["revision"]}
        evidence = source_from_selector(service, selector, cut=cut)
        current, item = _published_claim_source(service, selector, evidence, cut=cut)
        test.assertEqual(item["payload_sha256"], published["payload_sha256"])
        test.assertEqual(deep_thaw(canonical_source_document(service, current, cut=cut)), published["document"])
        old_binding = _scope(service, service._store.read_observation_cut(cut_project_commit=origin - 1))
        authority, records = canonical_records(service, authority_digest=old_binding["canonical_authority_digest"])
        original = next(r for r in records if (r["family"], r["identity"]) == ("claims", claim_id))
        seed = source_from_canonical_record(service, original, authority=authority, binding=old_binding)
        test.assertEqual(seed["original"]["sha256"], seed_ref["payload_sha256"])
        test.assertEqual(seed["work_id"], current["work_id"])
        seed_hit = {"source": seed, "handle": "rd1:fixture-seed"}
        kwargs = {"cut": cut, "purpose": "Read the corrected canonical premise", "canonical_cache": {}}
        test.assertIsNone(_authorized_hit(service, seed_hit, current=True, **kwargs))
        retained = _authorized_hit(service, seed_hit, current=False, **kwargs)
        test.assertEqual(retained["canonical_standing"]["current_read"]["ids"], [published["handle"]])
        qualifications = {key: published[key] for key in
                          ("review_limitations", "review_non_inferences", "decision_limitations", "decision_non_inferences")
                          if published.get(key)}
        for source in (evidence, current):
            hit = _authorized_hit(service, {"source": source, "handle": "rd1:fixture-published"},
                                  current=True, **kwargs)
            test.assertEqual(hit["qualified_item_read"]["ids"], [published["handle"]])
            test.assertEqual(hit.get("admission_qualifications", {}), qualifications)


def assert_reviewed_criterion_consumers(test, service, *, criterion_handle, before_cut, after_cut):
    """A source indexed before the decision must carry the applicable requirement at the reader's cut."""
    from research_core.mission_discovery import _authorized_hit
    from research_core.mission_operation_contract import validate_research_read_request

    with service._store.direct_recovery_read_scope():
        old_binding = _scope(service, service._store.read_observation_cut(cut_project_commit=before_cut))
        authority, records = canonical_records(service, authority_digest=old_binding["canonical_authority_digest"])
        for family, identity in (("claims", "claim.T-001"), ("obligations", "obligation.stieltjes")):
            original = next(r for r in records if (r["family"], r["identity"]) == (family, identity))
            source = source_from_canonical_record(service, original, authority=authority, binding=old_binding)
            # Unauthenticated annotation from a derived source must never survive an old-cut read.
            hit = {"source": source, "handle": "rd1:fixture-seed", "reviewed_proof_criterion": {"forged": True}}
            args = {"purpose": "Read sufficient premises at the selected cut.", "canonical_cache": {}}
            old = _authorized_hit(service, dict(hit), current=True, cut=before_cut, **args)
            test.assertNotIn("reviewed_proof_criterion", old)
            for current in (True, False):
                selected = _authorized_hit(service, dict(hit), current=current, cut=after_cut, **args)
                criterion = selected["reviewed_proof_criterion"]
                test.assertEqual(criterion["status"], "reviewed_sufficient_route_applies")
                test.assertEqual(criterion["project_commit_cut"], after_cut)
                test.assertEqual(criterion["premise_conflicts"], [])
                test.assertTrue(criterion["exact_statement"])
                test.assertTrue(criterion["decision_ref"])
                test.assertEqual(criterion["read"]["ids"], [criterion_handle])
                test.assertEqual(criterion["subject_read"]["ids"], [f"canonical:{family}/{identity}"])
                for selection in (criterion["read"], criterion["subject_read"]):
                    validate_research_read_request({"mode": "retrieve", "selection": selection})
            authenticated = canonical_source_document(service, source, cut=after_cut)
            test.assertEqual(deep_thaw(authenticated), original["document"])

    orientation = service.executive_orientation()
    test.assertIsNone(orientation["proof_attention"]["admitted_result"])
    test.assertIn([criterion_handle], [
        list(call["input"]["ids"]) for call in orientation["retrieval"]["recommended_calls"]
        if call["input"]["mode"] == "read"
    ])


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
        self.assertEqual(len(passages), 3)
        context = passages[0]
        self.assertEqual(json.loads(context["text"])["owner_context"],
                         {key: value for key, value in document.items() if key != "treatments"})
        self.assertIn("shared_owner_context_not_a_standalone_authored_result", context["qualifications"])
        recovered = {}
        for passage in passages[1:]:
            unit = json.loads(passage["text"])
            self.assertNotIn("owner_context", unit)
            self.assertEqual(passage["location"]["owner_context_ref"],
                             {"semantic_unit": 0, "semantic_unit_sha256": hashlib.sha256(context["text"].encode()).hexdigest()})
            self.assertIn("linked_owner_context_required_before_mathematical_reliance", passage["qualifications"])
            recovered.update(unit["authored_entry"]["treatments"])
            self.assertEqual(passage["extraction_recipe"], RECIPE)
            self.assertEqual(passage["location"]["fragment_count"], 1)
        self.assertEqual({**json.loads(context["text"])["owner_context"], "treatments": recovered}, document)

    def test_changed_enclosing_conditions_preserve_entry_text_but_change_its_binding(self):
        document = {"restrictions": ["fixed degree only"],
                    "treatments": {"estimate": {"account": "The same stated bound"}}}
        original = semantic_passages(document, kind="context", representation="semantic_owner_projection")
        changed = semantic_passages({**document, "restrictions": ["uniform in degree"]},
                                    kind="context", representation="semantic_owner_projection")
        self.assertEqual(original[1]["text"], changed[1]["text"])
        self.assertEqual(original[1]["location"]["semantic_unit_sha256"], changed[1]["location"]["semantic_unit_sha256"])
        self.assertNotEqual(original[1]["location"]["owner_context_ref"], changed[1]["location"]["owner_context_ref"])
        self.assertNotEqual(original[0]["text"], changed[0]["text"])

    def test_strategy_and_candidate_entries_reconstruct_ordered_collections_and_unknown_fields(self):
        for kind, fields in (("strategy", ("serious_opportunities", "selected_bets", "attention_actions")),
                             ("candidate", ("argument_edges", "argument_steps"))):
            with self.subTest(kind=kind):
                document = {"restrictions": ["conditional"], "future_field": {"retain": True},
                            **{field: [{"ordinal": n, "account": "A distinct mathematical step"} for n in range(12)]
                               for field in fields}}
                passages = semantic_passages(document, kind=kind, representation="semantic_owner_projection")
                recovered = json.loads(passages[0]["text"])["owner_context"]
                entries = {field: {} for field in fields}
                for passage in passages[1:]:
                    for field, values in json.loads(passage["text"])["authored_entry"].items():
                        entries[field].update(values)
                recovered.update({field: [values[str(n)] for n in range(len(values))] for field, values in entries.items()})
                self.assertEqual(recovered, document)

    def test_unrelated_exposure_change_does_not_change_mathematical_treatment(self):
        document = {"purpose": "Mathematical context", "restrictions": ["Conditional only"],
            "treatments": {"bridge": {"question": "What remains?", "account": "Need a uniform estimate", "qualifications": [], "sources": []}},
            "exposed_treatments": [{"context_id": "other", "treatment_id": "a"}]}
        original = semantic_passages(document, kind="context", representation="semantic_owner_projection")
        revised = semantic_passages({**document, "exposed_treatments": [{"context_id": "other", "treatment_id": "b"}]},
            kind="context", representation="semantic_owner_projection")
        self.assertEqual(original[:-1], revised[:-1])
        self.assertNotEqual(original[-1]["text"], revised[-1]["text"])
        self.assertEqual(json.loads(original[-1]["text"])["authored_entry"]["exposed_treatments"], document["exposed_treatments"])
        self.assertEqual(original[-1]["location"]["owner_context_ref"], revised[-1]["location"]["owner_context_ref"])

    def test_oversized_shared_context_and_entry_reconstruct_without_repeated_context(self):
        document = {"restrictions": ["∀ε>0, fixed degree; do not infer uniformity. " * 1000],
                    "treatments": {"long": {"account": "A mathematical argument ∀ε>0. " * 1000}}}
        passages = semantic_passages(document, kind="context", representation="semantic_owner_projection")
        units = {}
        for passage in passages:
            units.setdefault(passage["location"]["semantic_unit"], []).append(passage)
            self.assertLessEqual(len(passage["text"].encode()), 16384)
        self.assertEqual(set(units), {0, 1})
        recovered = {}
        for ordinal, fragments in units.items():
            self.assertGreater(len(fragments), 1)
            body = "".join(item["text"] for item in fragments)
            digest = hashlib.sha256(body.encode()).hexdigest()
            offset = 0
            for n, fragment in enumerate(fragments):
                location = fragment["location"]
                self.assertEqual(location["semantic_unit_sha256"], digest)
                self.assertEqual(location["fragment_index"], n)
                self.assertEqual(location["fragment_count"], len(fragments))
                self.assertEqual(location["unit_utf8_start"], offset)
                offset += len(fragment["text"].encode())
                self.assertEqual(location["unit_utf8_end"], offset)
                if ordinal == 1:
                    self.assertEqual(location["owner_context_ref"],
                                     {"semantic_unit": 0, "semantic_unit_sha256": units[0][0]["location"]["semantic_unit_sha256"]})
                    self.assertIn("linked_owner_context_required_before_mathematical_reliance", fragment["qualifications"])
            value = json.loads(body)
            recovered.update(value["owner_context"] if ordinal == 0 else value["authored_entry"])
        self.assertEqual(recovered, document)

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

    def test_published_claim_source_binds_its_own_bytes_and_not_the_evidence_projection(self):
        from research_core import canonical_items, discovery_feed
        from research_core.intermediate_admission import published_claim_id
        self._start()
        claim_id = "claim.local"
        claim = {"id": claim_id, "title": "A corrected intermediate claim", "statement": "The original sign is reversed."}
        with self.store.direct_recovery_read_scope():
            binding = _scope(self.interface, self.store.read_observation_cut())
            cut = binding["project_commit"]
            item = {"handle": "canonical-claim:fixture@1", "revision": 1, "decision_ref": {"id": "reviewed"},
                    "document": claim, "payload_sha256": "b" * 64, "origin_project_commit": cut}
            evidence_id = published_claim_id(self.interface._mission_id, claim_id)
            selector = {"source_family": "evidence", "identity": evidence_id, "revision": 1}
            source = {"source_commit": cut, "metadata": {"source_binding": binding, "payload_sha256": item["payload_sha256"]}}
            with mock.patch.object(canonical_items, "resolve_canonical_item", return_value=item):
                projected, _ = discovery_feed._published_claim_source(self.interface, selector, source, cut=cut)
                self.assertEqual(projected["metadata"]["canonical_record"]["identity"], claim_id)
                self.assertNotEqual(projected["original"]["sha256"], item["payload_sha256"])
                self.assertEqual(canonical_source_document(self.interface, projected, cut=cut), claim)
                projected["original"]["sha256"] = item["payload_sha256"]
                with self.assertRaisesRegex(WorkspaceIntegrityError, "differs from its published item"):
                    canonical_source_document(self.interface, projected, cut=cut)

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

    def test_v2_checkpoint_upgrade_reextracts_canonical_records_and_replays_both_lost_replies(self):
        epoch = self._start()
        sink = AcknowledgedIndex()
        self._finish(sink)
        prior = json.loads(self._state().read_text())
        prior["recipe"] = PREVIOUS_RECIPE
        prior["canonical"].pop("recipe")  # Actual completed v2 checkpoint shape.
        older = {"schema_version": LEGACY_SCHEMA, "recipe": LEGACY_RECIPE,
                 "completed_binding": prior["completed_binding"], "sources_processed": 7, "pages_committed": 3}
        prior["prior_extraction"] = older
        self._state().write_text(json.dumps(prior))
        originals = {key: deep_thaw(source["original"]) for key, source in sink.sources.items()}
        canonical_before = {key: deep_thaw(source) for key, source in sink.sources.items()
                            if source["metadata"].get("canonical_record")}
        self.assertTrue(canonical_before)
        with self.assertRaisesRegex(ValueError, "extraction recipe"):
            advance_feed(self.interface, state_path=self._state(), sink=sink)
        self.assertEqual(json.loads(self._state().read_text()), prior)

        # Advance the scientific cut independently: re-extraction must not
        # rewrite the existing canonical records' availability or originals.
        self._branch(epoch)
        baseline = len(sink.requests)
        sink.fail_next_ingest = True
        with self.assertRaises(ConnectionError):
            advance_feed(self.interface, state_path=self._state(), sink=sink,
                         page_size=1, upgrade_recipe_from=PREVIOUS_RECIPE)
        interrupted = json.loads(self._state().read_text())
        self.assertEqual(interrupted["recipe"], RECIPE)
        self.assertEqual(interrupted["sources_processed"], prior["sources_processed"])
        self.assertEqual(interrupted["pages_committed"], prior["pages_committed"])
        self.assertEqual(interrupted["prior_extraction"]["prior_extraction"], older)
        self.assertEqual(interrupted["prior_extraction"]["canonical"], prior["canonical"])
        self.assertEqual(interrupted["prior_extraction"]["completed_binding"], prior["completed_binding"])
        self.assertGreater(interrupted["run"]["binding"]["project_commit"], prior["completed_binding"]["project_commit"])
        exact_owner = [r["source"] for r in sink.requests if r["operation"] == "ingest_source"][-1]
        advance_feed(self.interface, state_path=self._state(), sink=sink,
                     page_size=1, upgrade_recipe_from=PREVIOUS_RECIPE)
        self.assertEqual(exact_owner, [r["source"] for r in sink.requests if r["operation"] == "ingest_source"][-1])
        self.assertEqual(json.loads(self._state().read_text())["run"]["binding"], interrupted["run"]["binding"])

        for _ in range(1000):
            state = json.loads(self._state().read_text())
            if state["run"]["phase"] == "canonical":
                break
            advance_feed(self.interface, state_path=self._state(), sink=sink,
                         page_size=64, upgrade_recipe_from=PREVIOUS_RECIPE)
        else:
            self.fail("upgrade did not reach canonical re-extraction")
        sink.fail_next_ingest = True
        with self.assertRaises(ConnectionError):
            advance_feed(self.interface, state_path=self._state(), sink=sink,
                         page_size=1, upgrade_recipe_from=PREVIOUS_RECIPE)
        lost_state = json.loads(self._state().read_text())
        self.assertEqual(lost_state["run"], state["run"])
        self.assertEqual(lost_state["sources_processed"], state["sources_processed"])
        exact_canonical = [r["source"] for r in sink.requests if r["operation"] == "ingest_source"][-1]
        self.assertIn(exact_canonical["source_id"], canonical_before)
        advance_feed(self.interface, state_path=self._state(), sink=sink,
                     page_size=1, upgrade_recipe_from=PREVIOUS_RECIPE)
        self.assertEqual(exact_canonical, [r["source"] for r in sink.requests if r["operation"] == "ingest_source"][-1])
        self._finish(sink, upgrade_recipe_from=PREVIOUS_RECIPE)
        final = json.loads(self._state().read_text())
        self.assertEqual(final["canonical"]["recipe"], RECIPE)
        self.assertEqual(final["canonical"]["availability_binding"], prior["canonical"]["availability_binding"])
        self.assertEqual(final["canonical"]["source_ids"], prior["canonical"]["source_ids"])
        self.assertEqual(final["prior_extraction"], interrupted["prior_extraction"])
        self.assertGreater(final["pages_committed"], prior["pages_committed"])
        ingests = [r["source"] for r in sink.requests[baseline:] if r["operation"] == "ingest_source"]
        reextracted = {source["source_id"]: source for source in ingests if source["metadata"].get("canonical_record")}
        self.assertEqual(set(reextracted), set(canonical_before))
        for identity, source in reextracted.items():
            self.assertEqual(source["original"], canonical_before[identity]["original"])
            self.assertEqual(source["source_commit"], canonical_before[identity]["source_commit"])
            self.assertEqual(source["metadata"]["source_binding"], canonical_before[identity]["metadata"]["source_binding"])
            self.assertEqual(source["metadata"]["discovery_extraction"]["recipe"], RECIPE)
            self.assertTrue(all(p["extraction_recipe"] == RECIPE for p in source["passages"]))
        for source in ingests:
            if source["source_id"] in originals:
                self.assertEqual(source["original"], originals[source["source_id"]])
        self.assertFalse(any(r["operation"] == "set_source_current" and not r["current"]
                             and r["source_id"] in canonical_before for r in sink.requests[baseline:]))

    def test_in_progress_prior_recipe_upgrade_refuses_without_index_effect(self):
        self._start()
        sink = AcknowledgedIndex()
        advance_feed(self.interface, state_path=self._state(), sink=sink, page_size=1)
        state = json.loads(self._state().read_text())
        for schema, recipe in ((LEGACY_SCHEMA, LEGACY_RECIPE), (SCHEMA, PREVIOUS_RECIPE)):
            with self.subTest(recipe=recipe):
                prior = {**state, "schema_version": schema, "recipe": recipe}
                self._state().write_text(json.dumps(prior))
                before = self._state().read_bytes()
                count = len(sink.requests)
                with self.assertRaisesRegex(ValueError, "finish the retained feed"):
                    advance_feed(self.interface, state_path=self._state(), sink=sink, upgrade_recipe_from=recipe)
                self.assertEqual(before, self._state().read_bytes())
                self.assertEqual([r["operation"] for r in sink.requests[count:]], ["status"])


@unittest.skipUnless(os.environ.get("RH_NATIVE_INDEX_LIBRARY") and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the staging native Store")
class ProtectedBSDFeedTests(unittest.TestCase):
    def test_first_delta_plan_keeps_its_authenticated_head_when_writer_advances_before_retry(self):
        from research_core.mission_interface import MissionInterface
        from research_core.scientific_target import BSD
        from test_workspace_organization_store import organization_store_fixture

        h = organization_store_fixture(self, commissioning_project_id=BSD.project_id)
        service = MissionInterface.open(h.store.paths.root, BSD.project_id, h.mission_id)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        state_path = Path(temp.name) / "state.json"
        sink = AcknowledgedIndex()
        for _ in range(100):
            page = advance_feed(service, state_path=state_path, sink=sink)
            if page["complete"]:
                break
        self.assertTrue(page["complete"])
        baseline = page["source_binding"]["project_commit"]
        def save(label):
            h.save_context(h.role1, context_id="context.discovery-" + label, purpose="Retain " + label,
                           operation_id="discovery.delta." + label)
        save("first")
        target = h.store.read_metadata()["current_project_commit"]
        scans = []
        real_scan = service._store.read_discovery_change_page
        policy = _upkeep_retry(h.store.paths.database)

        def scan(**selection):
            scans.append((selection["after_project_commit"], selection["cut_project_commit"]))
            if len(scans) == 1:
                raise _sqlite_busy()
            return real_scan(**selection)

        def read(phase, plan):
            def attempt():
                if scans:
                    save("later")
                return plan()
            return policy(phase, attempt)

        with mock.patch.object(service._store, "read_discovery_change_page", side_effect=scan):
            page = advance_feed(service, state_path=state_path, sink=sink, source_read=read)
        self.assertEqual(scans, [(baseline, target), (baseline, target)])
        self.assertEqual(page["source_binding"]["project_commit"], target)
        self.assertGreater(h.store.read_metadata()["current_project_commit"], target)

    @unittest.skipUnless(os.environ.get("RH_DISCOVERY_ENGINE_BINARY"), "requires the staged Discovery executable")
    def test_recovery_keeps_delta_cursor_committed_text_and_vector(self):
        from research_core.mission_interface import MissionInterface
        from research_core.scientific_target import BSD
        from test_workspace_organization_store import organization_store_fixture

        if (os.geteuid() != 0 or os.readlink("/proc/self/ns/mnt") == os.readlink("/proc/1/ns/mnt")):
            self.skipTest("run in a private staging mount namespace to protect only this fixture")
        h = organization_store_fixture(self, commissioning_project_id=BSD.project_id)
        root = h.store.paths.root
        temp = tempfile.TemporaryDirectory(prefix="bsd-discovery-plan-")
        self.addCleanup(temp.cleanup)
        work = Path(temp.name)
        index = work / "index.sqlite"
        state_path = work / "state.json"
        def save(label):
            h.save_context(h.role1, context_id="context.discovery-" + label,
                purpose="Isolate the mathematical contribution called bsdmarker" + label + ".",
                operation_id="discovery.delta." + label)
            return h.store.read_metadata()["current_project_commit"]

        @contextmanager
        def protected():
            subprocess.run(["mount", "--bind", root, root], check=True)
            try:
                subprocess.run(["mount", "-o", "remount,bind,ro", root], check=True)
                self.assertTrue(os.statvfs(root).f_flag & os.ST_RDONLY)
                yield MissionInterface.open(root, BSD.project_id, h.mission_id)
            finally:
                subprocess.run(["umount", root], check=True)

        def start_engine(*flags):
            engine = subprocess.Popen([os.environ["RH_DISCOVERY_ENGINE_BINARY"], "serve", "--database", index, *flags],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            def stop_engine():
                engine.stdin.close()
                try:
                    self.assertEqual(engine.wait(timeout=10), 0)
                finally:
                    if engine.poll() is None:
                        engine.kill()
                        engine.wait()
                    engine.stdout.close()
            self.addCleanup(stop_engine)
            def request(value):
                engine.stdin.write(json.dumps(value) + "\n")
                engine.stdin.flush()
                response = json.loads(engine.stdout.readline())
                self.assertEqual(response.get("status"), "ok", response)
                return response
            return request

        sink = start_engine("--writable")
        sink({"operation": "status"})
        query = start_engine()
        policy = _upkeep_retry(h.store.paths.database)
        def page(service, *, size=1, send=sink):
            return advance_feed(service, state_path=state_path, sink=send, page_size=size, source_read=policy)

        def finish(service, **kwargs):
            for _ in range(100):
                result = page(service, **kwargs)
                if result["complete"]:
                    return result["source_binding"]
            self.fail("the bounded BSD fixture did not finish")

        def search(binding, marker):
            return query({"operation": "search", "corpora": ["internal"], "matching": "literal", "query": marker,
                "project_id": BSD.project_id, "mission_id": h.mission_id, "root_identity": binding["root_identity"],
                "project_commit_cut": binding["project_commit"]})["items"]

        # Keep a genuine SQLite reader, as on the scientific host, so read-only
        # mounts can share the existing WAL coordination files with the writer.
        source_db = sqlite3.connect(h.store.paths.database.as_uri() + "?mode=ro", uri=True)
        self.addCleanup(source_db.close)
        source_db.execute("SELECT count(*) FROM sqlite_schema").fetchone()
        save("original")
        with protected() as reader:
            baseline = finish(reader, size=64)
            self.assertTrue(search(baseline, "bsdmarkeroriginal"))
        db = sqlite3.connect(index.as_uri() + "?mode=ro", uri=True)
        self.addCleanup(db.close)
        passage = db.execute("SELECT record_id,passage_id,text,text_sha256 FROM passages "
                             "WHERE text LIKE '%bsdmarkeroriginal%' ORDER BY id LIMIT 1").fetchone()
        self.assertIsNotNone(passage)
        recipe = "fixture-preservation"
        sink({"operation": "put_embeddings", "recipe_id": recipe, "dimensions": 2,
              "items": [{"text_sha256": passage[3], "vector": [1.0, 0.0]}]})
        def vector():
            return db.execute("SELECT dimensions,generation,signature,vector FROM vectors WHERE recipe_id=? AND text_sha256=?",
                              (recipe, passage[3])).fetchone()
        original_vector = vector()
        self.assertIsNotNone(original_vector)

        first_cut = save("first")
        target = save("second")
        with protected() as reader:
            self.assertFalse(page(reader)["complete"])
            checkpoint = json.loads(state_path.read_text())
            self.assertEqual(checkpoint["run"]["after"], first_cut)
            self.assertEqual(checkpoint["run"]["binding"]["project_commit"], target)
        later = save("later")
        with protected() as reader:
            real_scan = reader._store.read_discovery_change_page
            scans, operations = [], []
            def scan(**selection):
                scans.append((selection["after_project_commit"], selection["cut_project_commit"]))
                if len(scans) == 1:
                    raise _sqlite_busy()
                return real_scan(**selection)
            def counted(request):
                operations.append(request["operation"])
                return sink(request)
            with mock.patch.object(reader._store, "read_discovery_change_page", side_effect=scan):
                page(reader, send=counted)
            self.assertEqual(scans, [(first_cut, target), (first_cut, target)])
            self.assertEqual(operations.count("ingest_source"), 1)
            finished = finish(reader)
            self.assertEqual(finished["project_commit"], target)
            self.assertTrue(search(finished, "bsdmarkerfirst"))
            self.assertTrue(search(finished, "bsdmarkersecond"))
            self.assertFalse(search(finished, "bsdmarkerlater"))
            attempted = []
            def drop_reply(request):
                response = sink(request)
                if request["operation"] == "ingest_source":
                    attempted.append(request["source"]["source_id"])
                    raise _sqlite_busy()
                return response
            with self.assertRaises(sqlite3.OperationalError):
                page(reader, send=drop_reply)
            self.assertEqual(len(attempted), 1)
            checkpoint = json.loads(state_path.read_text())
            self.assertEqual(checkpoint["completed_binding"], finished)
            self.assertEqual(checkpoint["run"]["after"], target)
            restored = finish(reader)
            self.assertEqual(restored["project_commit"], later)
            self.assertTrue(search(restored, "bsdmarkerlater"))
            self.assertTrue(search(restored, "bsdmarkeroriginal"))
            self.assertEqual(vector(), original_vector)
            self.assertEqual(db.execute("SELECT record_id,passage_id,text,text_sha256 FROM passages "
                "WHERE record_id=? AND passage_id=?", passage[:2]).fetchone(), passage)

            cursor = json.loads(state_path.read_text())
            cursor["completed_binding"]["root_digest"] = "0" * 64
            state_path.write_text(json.dumps(cursor))
            with mock.patch.object(reader._store, "read_observation_cut", wraps=reader._store.read_observation_cut) as heads:
                with self.assertRaisesRegex(WorkspaceIntegrityError, "source cut changed"):
                    page(reader)
                self.assertEqual(heads.call_count, 2)
            self.assertEqual(json.loads(state_path.read_text()), cursor)
            self.assertEqual(vector(), original_vector)


if __name__ == "__main__":
    unittest.main()
