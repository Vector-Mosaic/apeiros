"""Small-fixture shared Mission research-read regressions for the RH test owner."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest import mock

from systems.mathematical_research.packages.research_core.tests import test_mission_interface_direct as fixtures
from research_core.mission_interface import MissionInterface, MissionInterfaceError
from research_core.mission_operation_contract import (
    MissionOperationContractError, RECORD_CANDIDATE, RECORD_CONTEXT,
    validate_participant_research_read_result,
)
from research_core.mission_organization import OrganizationError, role1_responsibility_id
from research_core.research_model import deep_thaw


class CurrentParticipantReadFixture:
    """Real current authority on a tiny Store; no Host process or model runs.

    Only genesis is shared with the historical Epoch fixture. Every subsequent
    write uses the current organization and original participant-operation owner.
    """

    setUpClass = classmethod(fixtures.DirectMissionInterfaceTests.setUpClass.__func__)
    _request = staticmethod(fixtures.DirectMissionInterfaceTests._request)

    def setUp(self):
        fixtures.DirectMissionInterfaceTests.setUp(self)
        self._operation_serial = 0
        self.interface.admit_participant_runtime()
        self._organization("bootstrap", {
            "participant_id": "participant.read.role1", "launch_id": "launch.read.role1",
            "mandate": "Preserve exact finite research-reader fixtures; no mathematical claim.",
            "maintenance_scopes": [],
        }, host=True)
        self.role1 = self._materialize("launch.read.role1")
        self.binding = self.role1
        self.assertIsNone(self.store.read_active_executive_epoch("mission.1"))

    def _next_operation(self):
        self._operation_serial += 1
        return f"current-read-fixture.operation.{self._operation_serial}"

    def _organization(self, operation, value, *, binding=None, host=False):
        result = self.interface.execute_organization_operation({
            "operation_id": self._next_operation(), "operation": operation, "input": value,
        }, binding=binding, host_action=host)
        self.assertEqual(result["status"], "completed", result)
        return deep_thaw(result["result"])

    def _materialize(self, launch_id):
        launch = self.store.read_mission_organization_record("mission.1", "launch", launch_id)
        dispatch_id = "dispatch." + launch_id
        self._organization("authorize_dispatch", {
            "launch_id": launch_id, "expected_revision": launch["revision"],
            "expected_payload_digest": launch["payload_digest"], "dispatch_id": dispatch_id,
        }, host=True)
        result = self._organization("bind_materialization", {
            "launch_id": launch_id, "dispatch_id": dispatch_id,
            "execution_id": "execution." + launch_id, "native_thread_id": "native." + launch_id,
        }, host=True)
        binding = {key: result[key] for key in ("participant_id", "execution_id", "native_thread_id")}
        self._organization("report_execution", {**binding, "execution_state": "running"}, host=True)
        return binding

    def _assignment(self, identity, *, role="researcher", parent=None, actor=None):
        value = {
            "assignment_id": identity, "responsibility_id": role1_responsibility_id("mission.1"),
            "parent_assignment_id": parent, "role": role,
            "instructions": "Read exact retained research; this fixture performs no formal review.",
            "participant_id": "participant." + identity, "launch_id": "launch." + identity,
            "routine_succession": True,
        }
        if role in {"candidate_a1_reviewer", "admission_reviewer"}:
            # An assigned scope is not a formal grant or a completed review.
            value["formal_scope"] = {"role": role, "target": {
                "kind": "candidate" if role == "candidate_a1_reviewer" else "evidence",
                "identity": "fixture.formal.target", "revision": 1, "payload_sha256": "a" * 64,
            }, "context": {"id": "context:fixture.formal", "revision": 1, "payload_sha256": "b" * 64}}
        self._organization("assign_work", value, binding=actor or self.role1)
        return self._materialize(value["launch_id"])

    def _execute(self, operation, semantic_input, *, binding=None):
        return deep_thaw(self.interface.execute_participant_semantic_operation(
            self._request(operation, semantic_input), binding=binding or self.role1,
            operation_id=self._next_operation(),
        ))

    def _context(self, identity, account, *, previous=None):
        treatment = {"question": "What does this finite fixture retain?", "account": account,
                     "qualifications": ["Finite test material; no mathematical claim."], "sources": []}
        if previous is None:
            update = {"context_id": "context:" + identity, "expected_head": None, "patch": None,
                "create": {"schema_version": 3, "kind": "first_class_context", "project_id": "project.rh",
                    "mission_id": "mission.1", "context_id": identity, "purpose": "Retain exact reader fixture revisions.",
                    "question": "Which selected revision and cut does the reader return?",
                    "treatments": {"retained": treatment}, "exposed_treatments": [], "known_omissions": [],
                    "restricted_uses": [], "restrictions": [],
                    "independence_treatment": {"treatment": "ordinary integrated judgment"}}}
        else:
            update = {"context_id": "context:" + identity, "create": None,
                "expected_head": {"kind": "context", "identity": identity,
                    "revision": previous["revision"], "payload_sha256": previous["payload_digest"]},
                "patch": {"insert": {}, "replace": {"retained": treatment}, "remove": [],
                    "exposure_add": [], "exposure_remove": [], "metadata_replace": {}}}
        result = self._execute(RECORD_CONTEXT, {"mode": "scientific", "updates": [update], "exposure_required": []})
        self.assertEqual(result["status"], "completed", result)
        return self.store.read_context_revision(identity)

    def _stop_fixture(self):
        self._organization("report_execution", {**self.role1, "execution_state": "stopped"}, host=True)
        metadata = self.store.read_metadata()
        self.store.release_writer(self.interface._writer_lease(),
            expected_project_commit=metadata["current_project_commit"],
            expected_root_digest=metadata["current_root_digest"],
            expected_canonical_authority_digest=metadata["canonical_authority_digest"])
        self.assertIsNone(self.store.read_metadata()["current_writer_epoch"])
        self.assertIsNone(self.store.read_active_executive_epoch("mission.1"))


class ResearchReadTests(CurrentParticipantReadFixture, unittest.TestCase):
    key = {"cursor_mac_key": "de" * 32}

    def _read(self, mode, *, key=None, binding=None, **selection):
        result = deep_thaw(self.interface.execute_participant_research_read({
            "mode": "retrieve", "selection": {"mode": mode, "purpose": "Resolve the assigned question.", **selection},
        }, binding=binding or self.binding, participant_query_context=key or self.key))
        validate_participant_research_read_result(result)
        return result

    def _candidate(self, identity):
        result = self._execute(RECORD_CANDIDATE, {
            "candidate_id": "candidate:" + identity, "proposal_kind": "lemma",
            "exact_statement": "research-read-page-marker: finite diagnostic " + identity,
            "standing": {"status": "open", "basis": "An unverified finite fixture."},
        })
        self.assertEqual(result["status"], "completed", result)

    def test_documented_exact_read_examples_show_qualifications_and_follow_the_selected_original(self):
        researcher = self._assignment("assignment.example-read")
        helper = self._assignment("assignment.example-helper", role="helper",
            parent="assignment.example-read", actor=researcher)
        def usage(request, binding):
            receipt = self.interface.execute_participant_research_read(request, binding=binding,
                                                                       participant_query_context=self.key)
            validate_participant_research_read_result(receipt)
            return deep_thaw(receipt["result"]["exact_read_guide"])
        index = usage({"mode": "usage"}, researcher)
        self.assertNotIn("code_mode", index)
        example = usage(index["usage_call"], helper)["code_mode"]
        source = "1 + 3 + 5 + 7 = 16"
        filed = self._execute("interpret_material", {
            "evidence_id": "evidence:selected-scope", "interpretation": source, "scope": "n=4",
            "strength": "exact_finite_identity", "limitations": [],
            "significance": "Supplies a finite example.",
            "capture_scopes": [{"adopted_root_material": {"channel": "shell", "content": source},
                                "exact_scope": "All four summands.", "coverage": "complete_artifact"}]},
            binding=researcher)
        self.assertEqual(filed["status"], "completed", filed)
        self._candidate("selected-claim")
        repaired = self._execute(RECORD_CANDIDATE, {
            "candidate_id": "candidate:selected-repair", "proposal_kind": "lemma",
            "exact_statement": "The proposed argument applies at n=4.",
            "standing": {"status": "open", "basis": "A proposed restriction of the argument."},
            "genealogy": [{"relation": "repair_of", "candidate": {"id": "candidate:selected-claim", "revision": 1}}],
        })
        self.assertEqual(repaired["status"], "completed", repaired)
        ids = ["evidence:selected-scope@1", "candidate:selected-claim@1", "evidence:no-such-record@1"]
        receipts = [self._read("read", ids=[key], binding=helper) for key in ids]
        evidence = json.loads(receipts[0]["result"]["items"][0]["readable_content"])
        artifact = evidence["source_navigation"]["items"][0]["handle"]
        original = self._read("read", ids=[artifact], binding=helper)
        guide = Path(__file__).resolve().parents[5] / "docs/systems/mathematical_research/Instructions/Grounding_Discovery_And_Capabilities.md"
        section = guide.read_text().split("### Read qualifications and source attachments\n")[1].split("\n### ")[0]
        source_example = section.split("```js\n")[1].split("\n```")[0]
        # Evaluate the exact published cells on their genuine JSON transport values.
        # Check each request against the selected real read before exposing its reply.
        runner = """
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
const rows = JSON.parse(fs.readFileSync(0, 'utf8'));
const results = [];
for (const {code, id, receipt} of rows) {
  const output = [];
  const stored = {};
  const read = async request => {
    assert.equal(request.mode, 'retrieve');
    assert.equal(request.selection.mode, 'read');
    assert.deepEqual([...request.selection.ids], [id]);
    assert.ok(request.selection.purpose);
    return JSON.stringify(receipt);
  };
  await vm.runInNewContext('(async()=>{' + code + '})()', {recordId:id, artifactHandle:id,
    tools:{rh_mission_research_read:read}, text:value=>output.push(value), store:(key,value)=>stored[key]=value});
  assert.equal(output.length, 1);
  results.push({shown:output[0], stored:stored['scientificRecord:' + id]?.id});
}
console.log(JSON.stringify(results));
"""
        rows = [{"code": example, "id": key, "receipt": receipt} for key, receipt in zip(ids, receipts)]
        rows.append({"code": source_example, "id": artifact, "receipt": original})
        result = subprocess.run(["node", "--input-type=module", "-e", runner], input=json.dumps(rows),
                                capture_output=True, text=True, check=True)
        shown_evidence, shown_candidate, missing, body = json.loads(result.stdout)
        self.assertEqual(shown_evidence["stored"], ids[0])
        fields = shown_evidence["shown"]["selected"]
        self.assertEqual(fields["exact_scope"], "n=4")
        self.assertEqual(fields["limitations"], [])
        self.assertEqual(fields["non_inferences"], evidence["non_inferences"])
        self.assertTrue(fields["non_inferences"])
        self.assertEqual(fields["source_navigation"]["items"][0]["handle"], artifact)
        self.assertIn("All four summands.", fields["source_navigation"]["items"][0]["exact_scope"].values())
        self.assertEqual(shown_candidate["stored"], ids[1])
        repair_link = receipts[1]["result"]["items"][0]["linked_repair_candidates"]
        self.assertEqual(repair_link["handles"], ["candidate:selected-repair@1"])
        self.assertEqual(shown_candidate["shown"]["linked_repair_candidates"], repair_link)
        self.assertNotIn("canonical_item", shown_candidate["shown"])
        self.assertIn("selected-claim", shown_candidate["shown"]["selected"]["exact_statement"])
        self.assertIn("hypotheses", shown_candidate["shown"]["missing_fields"])
        self.assertNotIn("hypotheses", shown_candidate["shown"]["selected"])
        self.assertEqual(missing, {"shown": receipts[2]["result"]["items"][0]})
        self.assertEqual(json.loads(body["shown"])["content"], source)

    def test_shared_collection_followup_and_signed_cursor_stay_bound_for_researcher(self):
        from research_core import mission_discovery as discovery
        researcher = self._assignment("assignment.library")
        select = {"query": "Selmer", "collection": "shared-library", "page_size": 1}
        handle = "rd1:" + "a" * 64 + ":p1"
        hit = {"source": {"corpus": "external"}, "handle": handle, "passage": {"text": "A Selmer group."}}
        first = {"status": "ok", "index_id": "library", "snapshot": 7, "items": [hit], "next_offset": 1}
        exact = {"status": "ok", "index_id": "library", "snapshot": 7, **hit, "passages": [hit["passage"]]}
        last = {**first, "items": [], "next_offset": None}
        with mock.patch.object(discovery, "_request", side_effect=[first, exact, last]) as resolver:
            page = self._read("discover", binding=researcher, **select)["result"]
            followup = page["items"][0]["read"]
            self.assertEqual(followup["collection"], "shared-library")
            self.assertEqual(self._read(binding=researcher, **followup)["result"]["items"][0]["handle"], handle)
            self.assertTrue(page["next_cursor"])
            with self.assertRaisesRegex(MissionInterfaceError, "continuation"):
                self._read("discover", binding=researcher, **{**select, "collection": "project"}, cursor=page["next_cursor"])
            final = self._read("discover", binding=researcher, **select, cursor=page["next_cursor"])["result"]
            self.assertIsNone(final["next_cursor"])
        self.assertEqual(len(resolver.call_args_list), 3)
        self.assertTrue(all(call.kwargs["shared_library"] for call in resolver.call_args_list))
        self.assertEqual(resolver.call_args_list[0].args[0]["corpora"], ["external"])
        self.assertEqual(resolver.call_args_list[2].args[0]["index_id"], "library")
        with mock.patch.object(discovery, "_request") as resolver, self.assertRaisesRegex(MissionInterfaceError, "collection"):
            self._read("discover_batch", binding=researcher, queries=[
                {"query": "curve", "collection": "shared-library"}, {"query": "Selmer"}])
        resolver.assert_not_called()

    @unittest.skipUnless(os.environ.get("RESEARCH_SHARED_LIBRARY_SOCKET"),
                         "requires the selected staging external library reader")
    def test_role1_and_researcher_read_installed_shared_external_library(self):
        researcher = self._assignment("assignment.real-library")
        selection = {"query": "Selmer", "page_size": 1, "collection": "shared-library"}
        page = self._read("discover", **selection)["result"]
        self.assertEqual(page["state"], "present")
        self.assertTrue(page["next_cursor"])
        first = page["items"][0]
        self.assertEqual(first["source"]["corpus"], "external")
        exact = self._read(binding=researcher, **first["read"])["result"]
        self.assertEqual(exact["coverage"]["index_id"], page["coverage"]["index_id"])
        self.assertEqual(exact["items"][0]["passage"], first["passage"])
        second = self._read("discover", **selection, cursor=page["next_cursor"])["result"]
        self.assertEqual(second["snapshot"], page["snapshot"])
        self.assertNotEqual(second["items"][0]["handle"], first["handle"])
        status = self._read("discovery_status", collection="shared-library", binding=researcher)["result"]
        self.assertEqual(status["coverage"]["index_id"], page["coverage"]["index_id"])
        self.assertTrue(all(v["corpus"] == "external" for v in status["coverage"]["declared_inputs"]))

    def test_all_workers_and_helpers_read_without_grants_or_writers(self):
        researcher = self._assignment("assignment.read.researcher")
        participants = [("role1", self.role1), ("researcher", researcher),
            ("helper", self._assignment("assignment.read.helper", role="helper",
                parent="assignment.read.researcher", actor=researcher))]
        for role in ("advisory", "candidate_a1_reviewer", "admission_reviewer"):
            participants.append((role, self._assignment("assignment.read." + role, role=role)))
        before = deep_thaw(self.store.read_metadata())
        with mock.patch.object(self.interface, "_writer_lease", side_effect=AssertionError("research read acquired writer")), \
             mock.patch.object(self.interface, "execute_semantic_operation", side_effect=AssertionError("researcher impersonated root")), \
             mock.patch.object(self.interface, "_direct_epoch_authority", side_effect=AssertionError("researcher borrowed historical Epoch")):
            usage = self.interface.execute_participant_research_read({"mode": "usage"},
                binding=self.binding, participant_query_context=self.key)
            validate_participant_research_read_result(usage)
            self.assertIn("selection_schema", usage["result"])
            self.assertNotIn("raw_body_policy", usage)
            self.assertNotIn("raw_body_policy", usage["result"])
            for worker, binding in participants:
                with self.subTest(worker=worker):
                    result = self._read("read", binding=binding, ids=["strategy:strategy.theta.1"])
                    self.assertEqual(result["result"]["items"][0]["status"], "readable")
                    for key, value in binding.items():
                        self.assertEqual(result[key], value)
                    self.assertEqual(result["mission_id"], "mission.1")
                    self.assertNotIn("executive_epoch_id", result)
                    self.assertNotIn("child_thread_id", result)
                    self.assertNotIn("grant_id", result)
                    self.assertNotIn("assignment_id", result)
            history = self._read("history_inventory", source_families=["branches"], page_size=1)
            self.assertEqual(history["result"]["project_commit_cut"], history["project_commit_cut"])
        self.assertEqual(before, deep_thaw(self.store.read_metadata()))

    def test_native_helper_lineage_survives_capture_retrieval_and_recovery(self):
        researcher = self._assignment("assignment.read.native-helper-owner")
        lineage = {
            "root_thread_id": researcher["native_thread_id"],
            "parent_thread_id": researcher["native_thread_id"],
            "child_thread_id": "native.organic-helper.lineage",
        }
        organization = self.store.read_mission_organization_records("mission.1")
        captured = self.interface.capture_participant_material_observation({
            "observation_id": "observation.helper.lineage", "material_kind": "output",
            "content": "The helper isolates one unique obstruction.", "native_lineage": lineage,
        }, binding=researcher)
        capture_id = captured["material_id"].removeprefix("capture:")
        stored = self.store.read_raw_capture(capture_id)
        self.assertEqual(deep_thaw(stored["record"]["provenance"]["native_lineage"]), lineage)
        self.assertEqual(stored["record"]["provenance"]["native_thread_id"], researcher["native_thread_id"])
        self.assertIsNone(stored["record"]["executive_epoch_id"])
        self.assertEqual(self.store.read_mission_organization_records("mission.1"), organization)

        # Both the responsible participant and another current worker resolve
        # the child's provenance without creating a participant for the child.
        for binding in (researcher, self.role1):
            with self.subTest(reader=binding["participant_id"]):
                searched = self._read("search", binding=binding, query=lineage["child_thread_id"])
                capture_items = [item for item in searched["result"]["items"]
                                 if item["id"] == captured["material_id"]]
                self.assertEqual(len(capture_items), 1, capture_items)
                self.assertEqual(capture_items[0]["native_lineage"], lineage)
                exact = self._read("read", binding=binding, ids=[captured["material_id"]])
                self.assertEqual(exact["result"]["items"][0]["status"], "readable")
                document = json.loads(exact["result"]["items"][0]["readable_content"])
                self.assertEqual(document["native_lineage"], lineage)

        reopened = MissionInterface.open(self.store.paths.root,
            expected_project_id="project.rh", expected_mission_id="mission.1")
        reconstruction = reopened.reconstruct()
        descriptor = next(item for item in reconstruction["recovery_opening"]["raw_captures"]
                          if item["capture_id"] == capture_id)
        self.assertEqual(descriptor["native_lineage"], lineage)

    def test_participant_files_exact_helper_capture_or_own_observation_as_evidence(self):
        from research_core.mission_evidence import read_evidence_meaning

        researcher = self._assignment("assignment.read.cite-helper")
        child = "native.helper.finite-identity"
        lineage = {"root_thread_id": researcher["native_thread_id"],
                   "parent_thread_id": researcher["native_thread_id"], "child_thread_id": child}
        reports = ("For n=3 the first three odd numbers sum to 9.",
                   "For n=4, 1+3+5+7=16.")
        for ordinal, report in enumerate(reports):
            self.interface.capture_participant_material_observation({
                "observation_id": f"finite-identity.{ordinal}", "material_kind": "output",
                "content": report, "native_lineage": lineage,
            }, binding=researcher)
        matches = self._read("search", binding=researcher, query=child, kinds=["capture"])
        candidates = matches["result"]["items"]
        self.assertEqual(len(candidates), 2)
        for candidate in candidates:
            artifact = candidate["artifacts"][0]
            page = self._read("read", binding=researcher, ids=[artifact["handle"]])
            text = json.loads(page["result"]["items"][0]["readable_content"])["content"]
            if text == reports[1]:
                reference = {"captured_material_id": candidate["id"], "artifact_ordinal": artifact["ordinal"]}
                break
        else:
            self.fail("Neither Capture contains the exact returned helper result")
        scope = {"exact_scope": "The complete n=4 calculation.", "coverage": "complete_artifact"}
        own_source = {"adopted_root_material": {"channel": "shell", "content": "sum([1,3,5,7]) = 16"}, **scope}
        evidence = {"evidence_id": "evidence:finite-odd-sum", "interpretation": reports[1],
                    "scope": "n=4", "strength": "exact_finite_identity",
                    "limitations": ["Only this finite example was checked."], "significance": "Supplies a test case."}
        authored_lineage = {**own_source, "adopted_root_material": {
            "channel": "organic_helper_output", "content": reports[1],
            "native_lineage": {"parent_thread_id": lineage["parent_thread_id"], "child_thread_id": child, "material_kind": "output"},
        }}
        before = self.store.read_metadata()["current_project_commit"]
        refused = self._execute("interpret_material", {**evidence, "capture_scopes": [own_source, authored_lineage]}, binding=researcher)
        self.assertEqual(refused["error"]["location"], "$.input.capture_scopes[1].adopted_root_material.native_lineage")
        self.assertEqual(self.store.read_metadata()["current_project_commit"], before)
        written = self._execute("interpret_material", {**evidence, "capture_scopes": [{**scope, **reference}, own_source]}, binding=researcher)
        self.assertEqual(written["status"], "completed", written)
        saved = read_evidence_meaning(self.store, evidence_id="finite-odd-sum", revision=1)
        helper_source, adopted = saved.sources
        self.assertEqual("capture:" + helper_source.capture_id, reference["captured_material_id"])
        self.assertEqual(helper_source.artifact_ordinal, reference["artifact_ordinal"])
        self.assertEqual(self.store.read_raw_capture(helper_source.capture_id)["record"]["provenance"]["native_lineage"], lineage)
        own_provenance = self.store.read_raw_capture(adopted.capture_id)["record"]["provenance"]
        self.assertEqual(own_provenance["declared_channel"], "shell")
        self.assertNotIn("native_lineage", own_provenance)

    def test_new_queries_advance_but_search_continuation_keeps_original_cut(self):
        sibling = self._assignment("assignment.read.sibling")
        self._candidate("read-a")
        self._candidate("read-b")
        first = self._read("search", query="research-read-page-marker", page_size=1)
        cursor = first["result"]["next_cursor"]
        self.assertIsNotNone(cursor)
        self._candidate("read-c")
        second = self._read("search", query="research-read-page-marker", page_size=3,
                            purpose="Continue this same evidence search.", cursor=cursor)
        self.assertEqual(first["project_commit_cut"], second["project_commit_cut"])
        self.assertIsNone(second["result"]["next_cursor"])
        self.assertNotIn("candidate:read-c@1", [item["id"] for item in second["result"]["items"]])
        fresh = self._read("search", query="research-read-page-marker", page_size=50)
        self.assertGreater(fresh["project_commit_cut"], first["project_commit_cut"])
        self.assertEqual(len(fresh["result"]["items"]), 3)
        with self.assertRaisesRegex(MissionInterfaceError, "continuation"):
            self._read("search", query="research-read-page-marker", page_size=1, cursor=cursor,
                       key={"cursor_mac_key": "ab" * 32})
        with self.assertRaises(MissionInterfaceError):
            self._read("search", query="different question", page_size=1, cursor=cursor)
        for changes, error in ((sibling, MissionInterfaceError),
                               ({"execution_id": "execution.another"}, OrganizationError)):
            with self.subTest(cursor_binding=changes), self.assertRaises(error):
                self._read("search", query="research-read-page-marker", page_size=1, cursor=cursor,
                           binding={**self.binding, **changes})

    def test_disposed_canonical_basis_does_not_hide_unrelated_read_in_same_batch(self):
        from research_core.workspace_store import StaleCommandError, _OrdinarySecurityDispositionError

        def disposed(*args, **kwargs):
            raise StaleCommandError("Evidence unavailable") from _OrdinarySecurityDispositionError("disposed")

        with mock.patch("research_core.canonical_items.canonical_item_read", side_effect=disposed):
            unavailable, unrelated = self._read("read", ids=[
                "canonical:claims/claim.disposed@1", "strategy:strategy.theta.1"
            ])["result"]["items"]
        self.assertEqual(unavailable["status"], "unavailable")
        self.assertEqual(unavailable["reason"], "security_disposed")
        self.assertNotIn("readable_content", unavailable)
        self.assertEqual(unrelated["status"], "readable")

    def test_canonical_inventory_cursor_keeps_its_cut_even_on_an_empty_scan_page(self):
        # The Store's protected Evidence namespace can yield no visible
        # publication on an intermediate scan page. Exercise the actual reader
        # and signer independently of where the Store splits that range.
        ref = {"family": "claims", "identity": "claim.read-page", "revision": 1,
               "payload_sha256": "e" * 64, "handle": "canonical:claims/claim.read-page@1"}
        pages = [{"items": [], "next_after": "first-position"}, {"items": [ref], "next_after": None}]
        with mock.patch("research_core.canonical_items.canonical_item_page", side_effect=pages) as page:
            first = self._read("canonical_items", page_size=1)
            cursor = first["result"]["next_cursor"]
            self.assertEqual(first["result"]["completeness"], "page")
            self.assertEqual(first["result"]["items"], [])
            self.assertTrue(cursor)
            self._candidate("read-after-canonical-inventory")
            second = self._read("canonical_items", cursor=cursor, page_size=10)
        cut = first["project_commit_cut"]
        self.assertEqual(second["project_commit_cut"], cut)
        self.assertEqual(page.call_args_list, [mock.call(self.interface, cut=cut, after=None, limit=1),
                                              mock.call(self.interface, cut=cut, after="first-position", limit=10)])
        self.assertEqual(second["result"]["items"], [ref])
        self.assertIsNone(second["result"]["next_cursor"])
        with self.assertRaises(MissionInterfaceError):
            self._read("canonical_items", cursor=cursor, key={"cursor_mac_key": "ab" * 32})

    def test_exact_historical_revision_does_not_float_with_new_context(self):
        first = self._context("research-history", "The original retained account.")
        original = self._read("read", ids=["context:research-history@1"])
        self._context("research-history", "A later exact fixture account.", previous=first)
        later = self._read("read", ids=["context:research-history@1"])
        self.assertEqual(original["result"]["items"], later["result"]["items"])
        self.assertGreater(later["project_commit_cut"], original["project_commit_cut"])
        current = self._read("read", ids=["context:research-history"])
        self.assertNotEqual(current["result"]["items"][0]["id"], later["result"]["items"][0]["id"])
        self.assertEqual(current["result"]["items"][0]["id"], "context:research-history@2")

    def test_working_note_citation_selection_and_followthrough(self):
        from research_core.mission_retrieval import research_retrieve

        worker = self._assignment("assignment.working-note-reader")
        first = self._context("depth-test", "Depth 47 suffices; the dimension is unevaluated.")
        self._context("local-test", "The local test leaves the derivative open.")
        reasons = ["The comparison now reaches depth 47.", "Local vanishing alone leaves both outcomes open."]
        sources = ["context:depth-test", "context:local-test"]
        filed = self._execute(RECORD_CONTEXT, {
            "context_id": "context:comparison", "subject": "A finite comparison.",
            "question": "Which conclusions can we draw?",
            "material": [{"id": source, "why": reason} for source, reason in zip(sources, reasons)],
            "known_omissions": ["The derivative is still unknown."],
            "restricted_uses": ["Use the specified curve."],
        })
        self.assertEqual(filed["status"], "completed", filed)
        evidence = self._execute("interpret_material", {
            "evidence_id": "evidence:companion-test", "interpretation": "The recorded local test vanishes.",
            "scope": "The finite fixture only.", "strength": "exact_finite_identity",
            "significance": "A distinct finite test.", "limitations": [],
            "capture_scopes": [{"adopted_root_material": {"channel": "shell", "content": "0"},
                                "exact_scope": "The selected local output.", "coverage": "complete_artifact"}],
        }, binding=worker)
        self.assertEqual(evidence["status"], "completed", evidence)
        note = "context:comparison@1"
        ids = [note, "evidence:companion-test@1"]
        before = self._read("read", ids=ids, binding=worker)
        self._context("depth-test", "Depth 42 suffices; the dimension is unevaluated.", previous=first)
        after = self._read("read", ids=ids, binding=worker)
        executive = self._execute("retrieve", {"mode": "read", "purpose": "Compare the cited mathematics.",
                                               "ids": ids}, binding=self.role1)
        self.assertEqual(executive["status"], "completed", executive)
        self.assertEqual(executive["result"]["items"], after["result"]["items"])

        # This is how Role1 selected the grounds at BSD Store cut 37539.
        # The worker saw the strings returned by this JS, not sibling metadata.
        selector = """
const fs = require('node:fs');
const b = JSON.parse(fs.readFileSync(0, 'utf8'));
const p = JSON.parse(b.result.items[0].readable_content);
const visible = [p.question,p.known_omissions,p.restricted_uses,p.indispensable_ground.map(z=>z.why)];
console.log(JSON.stringify(visible));
"""
        def displayed(receipt):
            run = subprocess.run(["node", "-e", selector], input=json.dumps(receipt),
                                 capture_output=True, text=True, check=True)
            return json.loads(run.stdout)

        first_visible = displayed(before)
        last_visible = displayed(after)
        self.assertEqual(first_visible[:3], ["Which conclusions can we draw?",
                                             ["The derivative is still unknown."], ["Use the specified curve."]])
        self.assertEqual(last_visible[:3], first_visible[:3])
        old, new, stable = "context:depth-test@1", "context:depth-test@2", "context:local-test@1"
        self.assertEqual(first_visible[3], [f"{reasons[0]}\n[Cited: {old}]", f"{reasons[1]}\n[Cited: {stable}]"])
        self.assertEqual(last_visible[3], [f"{reasons[0]}\n[Cited: {old} | Newer at this read: {new}]",
                                           first_visible[3][1]])
        handles = [token.rstrip("]") for reason in last_visible[3] for token in reason.split()
                   if token.startswith("context:")]
        followed = self._read("read", ids=handles, binding=worker)["result"]["items"]
        self.assertEqual([item["id"] for item in followed], [old, new, stable])
        self.assertEqual([json.loads(item["readable_content"])["treatments"]["retained"]["account"]
                          for item in followed], ["Depth 47 suffices; the dimension is unevaluated.",
                                                  "Depth 42 suffices; the dimension is unevaluated.",
                                                  "The local test leaves the derivative open."])

        with self.store.direct_recovery_read_scope():
            at_cut, cut = research_retrieve(self.interface, {"mode": "read", "ids": ids,
                "purpose": "Reconstruct the earlier worker view."}, caller={"mission_id": "mission.1", **worker},
                research_query_context=self.key, project_commit_cut=before["project_commit_cut"])
        self.assertEqual(cut, before["project_commit_cut"])
        self.assertEqual(displayed({"result": deep_thaw(at_cut)}), first_visible)
        history = self._read("history_read", ids=[note], include_raw_bodies=False, binding=worker)
        authored = json.loads(history["result"]["items"][0]["readable_content"])
        self.assertEqual([ground["why"] for ground in authored["indispensable_ground"]], reasons)

    def test_shared_reads_do_not_add_write_power_or_accept_wrong_mission_binding(self):
        for request in ({"mode": "record_strategy"}, {"operation": "record_strategy", "input": {}},
                        {"mode": "retrieve", "selection": {"mode": "proof_attention", "purpose": "not a shared read"}}):
            with self.subTest(request=request), self.assertRaises(MissionOperationContractError):
                self.interface.execute_participant_research_read(request, binding=self.binding, participant_query_context=self.key)
        for changes in ({"project_id": "project.other"}, {"mission_id": "mission.other"},
                        {"role": "role1"}, {"executive_epoch_id": "epoch.old"},
                        {"participant_id": "participant.not-bound"},
                        {"execution_id": "execution.other"}, {"native_thread_id": "native.other"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.interface.execute_participant_research_read({"mode": "usage"},
                    binding={**self.binding, **changes}, participant_query_context=self.key)
        with mock.patch.object(self.interface, "_participant_authority_in_snapshot",
                               side_effect=OrganizationError("mission_participant_inactive", "fixture authority retired")), \
             self.assertRaises(OrganizationError):
            self._read("history_inventory", source_families=["branches"])

    def test_selected_context_preserves_qualifications_and_rejects_missing_treatment(self):
        def treatment(account):
            return {"question": "Does this finite interface transfer?", "account": account,
                    "qualifications": ["Finite scope only."], "sources": []}
        document = {
            "schema_version": 3, "kind": "first_class_context", "project_id": "project.rh", "mission_id": "mission.1",
            "context_id": "research-selection", "purpose": "Qualified finite source.", "question": "What transfers?",
            "treatments": {"used": treatment("Exact used mathematics."), "unrelated": treatment("UNRELATED-BODY")},
            "exposed_treatments": [], "known_omissions": ["Uniform control is missing."], "restricted_uses": [],
            "restrictions": ["Assume n >= N."], "independence_treatment": {"treatment": "ordinary integrated judgment"},
        }
        result = self._execute(RECORD_CONTEXT, {"mode": "scientific", "updates": [{
            "context_id": "context:research-selection", "expected_head": None, "create": document, "patch": None,
        }], "exposure_required": []})
        self.assertEqual(result["status"], "completed", result)
        selected = self._read("selected_context", id="context:research-selection@1",
                              selection={"mode": "treatments", "treatment_ids": ["used"]})
        content = json.loads(selected["result"]["items"][0]["readable_content"])
        self.assertEqual(content["treatments"], {"used": document["treatments"]["used"]})
        self.assertEqual(content["context_qualifications"]["restrictions"], ["Assume n >= N."])
        self.assertNotIn("UNRELATED-BODY", json.dumps(content))
        with self.assertRaises(MissionInterfaceError):
            self._read("selected_context", id="context:research-selection@1",
                       selection={"mode": "treatments", "treatment_ids": ["absent"]})


if __name__ == "__main__":
    unittest.main()
