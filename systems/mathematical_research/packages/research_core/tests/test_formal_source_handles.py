"""Exact scientific reads from formal Evidence handoffs and discovery on a fresh BSD Store."""
import json
import os
import socket
import subprocess
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import test_bsd_mission_genesis_cli as genesis
import test_bsd_opening_science as opening
from current_participant_admission_fixture import _assign_formal, _evidence_ref
from research_core.discovery_feed import advance_feed
from research_core.mission_evidence import CaptureScope, commit_evidence_meaning, prepare_evidence_meaning
from research_core.mission_retrieval import _exact_read
from test_current_intermediate_admission import IntermediateAdmissionHarness


@unittest.skipUnless(os.environ.get("RH_NATIVE_INDEX_LIBRARY") and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the staging-admitted native Store")
class FormalSourceHandleTests(unittest.TestCase):
    setUp = genesis.BSDMissionGenesisCliTests.setUp
    run_genesis = genesis.BSDMissionGenesisCliTests.run_genesis
    candidate = IntermediateAdmissionHarness.candidate

    def review_fixture(self):
        self.interface, self.h = genesis.BSDMissionGenesisCliTests.open_organization(self)
        opening.BSDOpeningScienceTests.initialize(self)
        self.interface.admit_participant_runtime()
        self.h.lease = self.interface._writer_lease()
        self.h.role1 = self.h.bootstrap()
        self.h.investigation(self.h.role1, identity="investigation.admission-fixture")
        self.author = self.h.assignment(self.h.role1, responsibility_id="investigation.admission-fixture",
                                        identity="assignment.handle-author", role="researcher")
        candidate = self.candidate("sum", "A real square is nonnegative.", "Use the ordering of the real field.")
        before = self.h.store.read_metadata()["current_project_commit"]
        opened = self.interface.open_participant_admission_case({"candidate_ref": candidate, "intermediate": {
            "claim_id": "claim.nonnegative-square", "expected_head": None, "dependencies": [],
            "change_basis": "Record the sign criterion."}}, binding=self.h.role1, operation_id="open-handle-case")
        context = self.h.store.read_context_revision("context.bsd.scientific")
        case = _evidence_ref(opened["case_ref"])
        target = {"kind": "evidence", "identity": case.evidence_id, "revision": case.revision,
                  "payload_sha256": case.payload_sha256}
        context_ref = {"id": "context:context.bsd.scientific", "revision": context["revision"],
                       "payload_sha256": context["payload_digest"]}
        reviewer, grant = _assign_formal(self.h, self.interface, context_ref, "admission_reviewer",
                                         target, name="handle-reviewer")
        usage = self.interface.execute_participant_formal({"mode": "usage"}, grant=grant, binding=reviewer)
        self.assertEqual(usage["target_retrieval_handle"], opened["retrieval_handle"])
        case_item, = self.items({"mode": "read", "purpose": "Read the assigned Case.",
                                 "ids": [usage["target_retrieval_handle"]]})
        self.assertEqual(json.loads(case_item["readable_content"])["subject"]["claim_id"], "claim.nonnegative-square")
        review = self.interface.execute_participant_formal({"mode": "submit", "disposition": "no_material_objection",
            "review_finding": "The square is zero or positive by the order axioms.",
            "second_judgment_reason": "Check the dependence on the real ordering before reusing this inequality."},
            grant=grant, binding=reviewer, operation_id="review-handle-case")
        admitter, grant = _assign_formal(self.h, self.interface, context_ref, "admitter", target, name="handle-admitter")
        usage = self.interface.execute_participant_formal({"mode": "usage"}, grant=grant, binding=admitter)
        self.assertEqual(usage["review_retrieval_handle"], review["retrieval_handle"])
        decision = self.interface.execute_participant_formal({"mode": "submit", "disposition": "authorize_exact_delta",
            "decision_basis": "The fixed inequality follows in the ordered real field."},
            grant=grant, binding=admitter, operation_id="decide-handle-case")
        decision_item, = self.items({"mode": "read", "purpose": "Read the independent decision.",
                                     "ids": [decision["retrieval_handle"]]})
        self.assertEqual(json.loads(decision_item["readable_content"])["subject"]["disposition"], "authorize_exact_delta")
        return before, review

    def items(self, selection):
        return self.interface.execute_participant_research_read({"mode": "retrieve", "selection": selection},
            binding=self.h.role1, participant_query_context={"cursor_mac_key": "da" * 32})["result"]["items"]

    def test_exact_handle_correction_respects_cut_revision_and_competing_identity(self):
        before, review = self.review_fixture()
        ref = _evidence_ref(review["record_ref"])
        short = ref.evidence_id + "@1"
        handle = review["retrieval_handle"]
        wrong_revision = ref.evidence_id + "@2"
        absent, old, present = self.items({"mode": "read", "purpose": "Read a specific formal finding.",
                                           "ids": [short, wrong_revision, handle]})
        self.assertEqual(absent["status"], "not_found")
        self.assertIn(handle, absent["correction"])
        self.assertEqual(old["status"], "not_found")
        self.assertNotIn(ref.evidence_id, old["correction"])
        self.assertEqual(present["id"], handle)
        self.assertIn("order axioms", json.loads(present["readable_content"])["subject"]["review_finding"])
        with self.h.store.direct_recovery_read_scope():
            early = _exact_read(self.interface, short, source_project_commit=before, canonical_cut=before)
        self.assertEqual(early["status"], "not_found")
        self.assertNotIn(ref.evidence_id, early["correction"])

        # Both are legal identities. A formal Evidence prefix cannot redirect
        # a typed lookup for an independently existing ordinary Evidence item.
        observed = self.interface.capture_participant_material_observation({
            "observation_id": "formal-handle-collision-source", "material_kind": "output",
            "content": "An ordinary working observation."}, binding=self.author)
        record = prepare_evidence_meaning(authority=self.interface._participant_authority(self.author),
            evidence_id=ref.evidence_id.removeprefix("evidence:"), statement="An ordinary working observation.",
            exact_scope="Fixture curve.", strength="conditional", semantic_role="result",
            authority_basis="The author's original capture records this observation.",
            sources=(CaptureScope(observed["material_id"].removeprefix("capture:"), 0, "Entire observation."),),
            non_inferences=("The observation does not adjudicate the formal Case.",))
        commit_evidence_meaning(self.h.store, record=record, lease=self.h.lease, actor="ordinary-evidence")
        ordinary, formal = self.items({"mode": "read", "purpose": "Read both exact records.", "ids": [short, handle]})
        self.assertEqual((ordinary["id"], formal["id"]), (short, handle))
        self.assertIn("An ordinary working observation.", ordinary["readable_content"])
        self.assertEqual(formal["readable_content"], present["readable_content"])

    @unittest.skipUnless(os.environ.get("RH_DISCOVERY_ENGINE_BINARY"), "requires the staging Rust discovery reader")
    def test_compact_discovery_hit_opens_actual_formal_review(self):
        _, review = self.review_fixture()
        ref = _evidence_ref(review["record_ref"])
        reader, admin = self.directory / "read.sock", self.directory / "admin.sock"
        with (self.directory / "engine.log").open("wb") as log:
            engine = subprocess.Popen([os.environ["RH_DISCOVERY_ENGINE_BINARY"], "serve", "--database",
                                       str(self.directory / "index.sqlite"), "--socket", str(reader),
                                       "--writable", "--admin-socket", str(admin)], stdout=log, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 10
                while not admin.exists() or not reader.exists():
                    if engine.poll() is not None or time.monotonic() >= deadline:
                        self.fail((self.directory / "engine.log").read_text())
                    time.sleep(.02)

                def sink(request):
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
                        conn.settimeout(10)
                        conn.connect(str(admin))
                        conn.sendall(json.dumps(request).encode() + b"\n")
                        with conn.makefile("rb") as stream:
                            return json.loads(stream.readline())

                for _ in range(100):
                    if advance_feed(self.interface, state_path=self.directory / "feed.json", sink=sink,
                                    page_size=64)["complete"]:
                        break
                else:
                    self.fail("The fixture feed did not complete.")
                with patch.dict(os.environ, {"RH_RESEARCH_DISCOVERY_SOCKET": str(reader)}):
                    hits = self.items({"mode": "discover", "query": "The square is zero or positive by the order axioms.",
                                       "matching": "literal", "purpose": "Find the review by its mathematical finding."})
                    hit = next(x for x in hits if x["source"]["title"] == ref.evidence_id)
                    selection = hit["complete_record_read"]
                    self.assertEqual(selection["ids"], [review["retrieval_handle"]])
                    original, = self.items(selection)
                    self.assertEqual(original["id"], review["retrieval_handle"])
                    self.assertEqual(json.loads(original["readable_content"])["subject"]["review_finding"],
                                     "The square is zero or positive by the order axioms.")
            finally:
                engine.terminate()
                engine.wait(timeout=10)
