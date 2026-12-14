"""Installed owner entrypoint for the first independent BSD Mission."""

from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
from contextlib import redirect_stdout
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_rh_mission_cli import REPO_ROOT, TOOL
from test_workspace_organization_store import StoreOrganizationHarness
from research_core.candidate_revision import prepare_candidate_revision, read_candidate_revision, validate_candidate_revision_v5
from research_core.mission_operation_contract import MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION
from research_core.mission_owner import BSD_MISSION_PURPOSE
from research_core.project_preparation import BSD_STATE_PATH
from research_core.research_model import deep_thaw


class BSDMissionGenesisCliTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.workspace = self.directory / TOOL.BSD_MISSION_ID
        self.release = "a" * 40
        self.release_record = self.directory / "release.json"
        self.release_record.write_text(json.dumps({
            "schema_version": TOOL.MISSION_RELEASE_RECORD_SCHEMA_VERSION,
            "release_sha": self.release,
        }))

    def run_genesis(self, project=TOOL.BSD_PROJECT_ID, mission=TOOL.BSD_MISSION_ID, *, selection=None):
        request = self.directory / "request.json"
        request.write_text(json.dumps({
            "schema_version": TOOL.MISSION_OWNER_GENESIS_REQUEST_SCHEMA_VERSION,
            "mission_id": mission, "workspace_root": str(self.workspace),
            "source_commit": self.release,
            **({"execution_policy_selection": selection} if selection is not None else {}),
        }))
        output = io.StringIO()
        with patch.object(TOOL, "MISSION_RELEASE_RECORD_PATH", self.release_record), redirect_stdout(output):
            code = TOOL.main([
                "owner-genesis", "--project-id", project, "--mission-id", mission,
                "--workspace-root", str(self.workspace), "--request", str(request), "--format", "json",
            ])
        return code, json.loads(output.getvalue())

    def test_installed_genesis_replay_and_first_role1_authority(self):
        code, first = self.run_genesis()
        self.assertEqual(code, 0, first)
        self.assertEqual(self.run_genesis(), (code, first))
        owner = TOOL.MissionInterface.open(self.workspace, TOOL.BSD_PROJECT_ID, TOOL.BSD_MISSION_ID,
                                           canonical_repo_root=REPO_ROOT)
        snapshot = owner.host_snapshot()
        mission = snapshot["current_state"]["mission"]["summary"]
        self.assertEqual(deep_thaw(mission["purpose"]), deep_thaw(BSD_MISSION_PURPOSE))
        policy = mission["execution_policy"]
        self.assertEqual((policy["model"], policy["reasoning_effort"], policy["helper_reasoning_effort"]),
                         ("gpt-6.2-astra", "ultra", "ultra"))
        self.assertEqual(owner.current_epoch()["state"], "not_opened")
        with owner._store.direct_recovery_read_scope():
            metadata = owner._store.read_metadata()
            self.assertEqual((metadata["project_id"], metadata["current_project_commit"]),
                             (TOOL.BSD_PROJECT_ID, 1))
            authority = json.loads(metadata["canonical_authority_json"])
            self.assertEqual((authority["source_commit"], authority["canonical_state_path"]),
                             (self.release, BSD_STATE_PATH))
            cut = owner._store.read_observation_cut()
            self.assertEqual(cut["route"], "schema12_owner_content")
        self.assertEqual(owner.read_organization({"mode": "list"})["records"], [])
        store = owner._store
        store.release_writer(store.reissue_writer_lease(TOOL.attest_current_principal()),
                             expected_project_commit=metadata["current_project_commit"],
                             expected_root_digest=metadata["current_root_digest"],
                             expected_canonical_authority_digest=metadata["canonical_authority_digest"])
        admission = owner.admit_participant_runtime()
        self.assertEqual(admission["runtime_kind"], "research")
        self.assertGreater(admission["writer_epoch"], metadata["current_writer_epoch"])
        operation = {"operation_id": "first-role1", "operation": "bootstrap", "input": {
            "participant_id": "participant-first-role1", "launch_id": "launch-first-role1",
            "maintenance_scopes": [],
        }}
        boot = owner.execute_organization_operation(operation, host_action=True)
        self.assertEqual(boot["result"]["responsibility_id"], TOOL.BSD_MISSION_ID + ".role1")
        self.assertEqual(boot["result"]["execution_state"], "not_started")

    def test_missing_native_library_leaves_no_store_for_all_enrolled_missions(self):
        from research_core.canonical_snapshot import load_canonical_snapshot
        from research_core.workspace_paths import WorkspacePaths
        from research_core.workspace_store import WorkspaceStore

        missing = self.directory / "missing-index-library.so"
        with patch.dict(os.environ, {"RH_NATIVE_INDEX_LIBRARY": str(missing), "RH_NATIVE_INDEX_SHA256": "0" * 64}):
            for project_id, mission_id in TOOL._ENROLLED_MISSIONS:
                with self.subTest(project_id=project_id):
                    self.workspace = self.directory / mission_id
                    code, reply = self.run_genesis(project=project_id, mission=mission_id)
                    self.assertNotEqual(code, 0, reply)
                    self.assertFalse(self.workspace.exists())
                    snapshot = load_canonical_snapshot(REPO_ROOT, project_id=project_id, source_commit=self.release)
                    self.assertTrue(snapshot.ok, snapshot.failure)
                    with self.assertRaises((ValueError, OSError)):
                        WorkspaceStore.initialize_direct_mission_workspace(WorkspacePaths.from_root(self.workspace),
                            project_id=project_id, canonical_snapshot=snapshot.value, actor="staging")
                    self.assertFalse(self.workspace.exists())

    def test_direct_genesis_on_absent_directory_uses_native_cut_zero(self):
        from research_core.canonical_snapshot import load_canonical_snapshot
        from research_core.native_store_readiness import read_native_index_readiness
        from research_core.workspace_paths import WorkspacePaths
        from research_core.workspace_store import WorkspaceStore

        snapshot = load_canonical_snapshot(REPO_ROOT, project_id=TOOL.BSD_PROJECT_ID, source_commit=self.release)
        store = WorkspaceStore.initialize_direct_mission_workspace(WorkspacePaths.from_root(self.workspace),
            project_id=TOOL.BSD_PROJECT_ID, canonical_snapshot=snapshot.value, actor="staging")
        ready = read_native_index_readiness(store)
        self.assertEqual((ready["witness_version"], ready["current_project_commit"], ready["descriptor"]["generation"]),
                         (4, 0, 1))
        code, denied = self.run_genesis()
        self.assertNotEqual(code, 0)
        self.assertIn("exact interrupted owner genesis", denied["errors"][0]["message"])

    def test_native_genesis_recovery_and_mismatched_owner(self):
        from research_core import mission_interface
        from research_core.workspace_store import WorkspaceIntegrityError, WorkspaceStore

        with patch.object(WorkspaceStore, "claim_writer", side_effect=WorkspaceIntegrityError("interrupted before custody")):
            code, failed = self.run_genesis()
        self.assertNotEqual(code, 0)
        self.assertIn("interrupted before custody", failed["errors"][0]["message"])
        with patch.object(mission_interface, "stable_principal_owner_binding", return_value="another-principal"):
            code, failed = self.run_genesis()
        self.assertNotEqual(code, 0)
        self.assertIn("exact interrupted owner genesis", failed["errors"][0]["message"])
        code, receipt = self.run_genesis()
        self.assertEqual(code, 0, receipt)
        readiness = receipt["data"]["native_index"]
        self.assertEqual((readiness["witness_version"], readiness["current_project_commit"]), (4, 1))
        self.assertEqual(self.run_genesis(), (0, receipt))

    def test_native_genesis_failure_leaves_no_published_store(self):
        from research_core import native_store_genesis
        from research_core.workspace_store import WorkspaceIntegrityError

        with patch.object(native_store_genesis, "initialize", side_effect=WorkspaceIntegrityError("unsupported native constructor")):
            code, failed = self.run_genesis()
        self.assertNotEqual(code, 0)
        self.assertIn("unsupported native constructor", failed["errors"][0]["message"])
        self.assertFalse(self.workspace.exists())
        code, receipt = self.run_genesis()
        self.assertEqual(code, 0, receipt)

    def test_rehashed_genesis_witness_does_not_change_original_authority(self):
        from research_core.workspace_store import canonical_payload
        code, receipt = self.run_genesis()
        self.assertEqual(code, 0, receipt)
        with sqlite3.connect(self.workspace / "workspace.sqlite3") as connection:
            value = json.loads(connection.execute("SELECT witness_json FROM rhx_store_profile").fetchone()[0])
            value["owner_command_id"] = "another-command"
            rewritten = canonical_payload(value)
            connection.execute("UPDATE rhx_store_profile SET witness_json=?,witness_sha256=?",
                               (rewritten.text, rewritten.sha256))
        code, failed = self.run_genesis()
        self.assertNotEqual(code, 0)
        self.assertIn("original scientific root", failed["errors"][0]["message"])

    def test_fresh_native_scientific_saves_and_pinned_search(self):
        from research_core.native_store_readiness import read_native_index_readiness
        from research_core.operation_timing import capture_operation_timing

        mission, organization = self.open_organization()
        actor = organization.bootstrap()
        store = mission._store
        cuts = []
        names = ("algebraic", "analytic")
        for name in names:
            with capture_operation_timing() as timings:
                result = mission.execute_participant_semantic_operation({
                    "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION, "operation": "record_candidate",
                    "input": {"candidate_id": "candidate:" + name, "proposal_kind": "lemma",
                              "exact_statement": "A freshstore fixture for the " + name + " rank.",
                              "standing": {"status": "open", "basis": "Staging calculation."}},
                }, binding=actor, operation_id="save-" + name)
            self.assertEqual(result["status"], "completed", result)
            for stage in ("native_apply", "native_finalize"):
                self.assertGreater(timings.snapshot()[stage]["calls"], 0)
                self.assertEqual(timings.snapshot()[stage]["failed_calls"], 0)
            cuts.append(store.read_metadata()["current_project_commit"])
        reopened = TOOL.MissionInterface.open(self.workspace, TOOL.BSD_PROJECT_ID, TOOL.BSD_MISSION_ID,
                                             canonical_repo_root=REPO_ROOT)._store
        self.assertEqual(read_native_index_readiness(reopened)["witness_version"], 4)
        with reopened.direct_recovery_read_scope():
            for cut in (0, 1, *cuts):
                page = reopened.read_owner_content_search_page(
                    mission_id=TOOL.BSD_MISSION_ID, projection_variant="root", kinds=("candidate",),
                    fields=("content",), query="freshstore", source_project_commit=cut, revision_scope="current_at_cut")
                self.assertEqual(sorted(item["reference"]["identity"] for item in page["items"]),
                                 [name for saved_at, name in zip(cuts, names) if saved_at <= cut])

    def test_cross_project_mission_selector_fails_before_creating_workspace(self):
        code, reply = self.run_genesis(project=TOOL.DOT6_PROJECT_ID)
        self.assertNotEqual(code, 0, reply)
        self.assertIn("no owner genesis seed", reply["errors"][0]["message"])
        self.assertFalse(self.workspace.exists())

    def open_organization(self):
        code, reply = self.run_genesis()
        self.assertEqual(code, 0, reply)
        mission = TOOL.MissionInterface.open(self.workspace, TOOL.BSD_PROJECT_ID, TOOL.BSD_MISSION_ID,
                                              canonical_repo_root=REPO_ROOT)
        store = mission._store
        organization = StoreOrganizationHarness(SimpleNamespace(
            store=store, mission_id=TOOL.BSD_MISSION_ID,
            lease=store.reissue_writer_lease(TOOL.attest_current_principal()),
            authority_digest=store.read_metadata()["canonical_authority_digest"],
        ))
        return mission, organization

    def test_evidence_author_revision_and_explicit_maintenance_grants(self):
        mission, organization = self.open_organization()
        executive = organization.bootstrap()
        worker = organization.assignment(executive, responsibility_id=TOOL.BSD_MISSION_ID + ".role1")
        captured = mission.capture_participant_material_observation({
            "observation_id": "worker-calculation", "material_kind": "output",
            "content": "This test records an initial calculation and a stronger consequence.",
        }, binding=worker)
        def interpret(name, statement, operation, *, caller=worker):
            request = {"schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
                       "operation": "interpret_material", "input": {
                           "evidence_id": "evidence:" + name,
                           "capture_scopes": [{"captured_material_id": captured["material_id"],
                                               "artifact_ordinal": 0, "exact_scope": "Entire calculation.",
                                               "coverage": "complete_artifact"}],
                           "interpretation": statement, "scope": "Fixture only.", "strength": "heuristic",
                           "limitations": ["Further justification required."], "significance": "Direct next test.",
                       }}
            return mission.execute_participant_semantic_operation(request, binding=caller, operation_id=operation)

        self.assertEqual(interpret("calculation", "Initial calculation.", "initial")["status"], "completed")
        corrected = interpret("calculation", "Rechecked calculation.", "author-revision")
        self.assertEqual(corrected["status"], "completed", corrected)
        colleague = organization.assignment(executive, responsibility_id=TOOL.BSD_MISSION_ID + ".role1", identity="colleague")
        denied = interpret("calculation", "Stronger consequence.", "attempt-revision", caller=colleague)
        self.assertEqual(denied["error"]["code"], "mission_operation_not_allowed", denied)
        message = denied["error"]["message"]
        self.assertIn("grant_maintenance", message)
        self.assertIn("new Evidence", message)
        self.assertIn("native helper", message)
        scope, _ = json.JSONDecoder().raw_decode(message.partition("grant_maintenance with scope ")[2])
        self.assertEqual(scope, {"owner_kind": "evidence", "owner_id": "calculation", "treatment_ids": None})
        organization.apply("grant_maintenance", {
            "grant_id": "grant-calculation", "grantee_kind": "participant", "grantee_id": worker["participant_id"],
            "scope": scope,
            "reason": "Maintain the original calculation.",
        }, executive)
        self.assertEqual(interpret("calculation", "Updated calculation.", "granted-revision")["status"], "completed")
        organization.apply("revoke_maintenance", {
            "grant_id": "grant-calculation", **organization.expected("maintenance_grant", "grant-calculation"),
            "reason": "The worker should no longer revise this Evidence.",
        }, executive)
        withheld = interpret("calculation", "Another correction.", "revoked-revision")
        self.assertEqual(withheld["error"]["code"], "mission_operation_not_allowed", withheld)
        organization.apply("grant_maintenance", {
            "grant_id": "grant-colleague", "grantee_kind": "participant", "grantee_id": colleague["participant_id"],
            "scope": scope, "reason": "Assign maintenance to the colleague.",
        }, executive)
        self.assertEqual(interpret("calculation", "Independent correction.", "maintainer-revision", caller=colleague)["status"], "completed")

    @unittest.skipUnless(sys.platform.startswith("linux"), "selected Linux reader admission")
    def test_wal_recovery_during_owner_open_dispatches_one_original_interpretation(self):
        from research_core import native_store_profile

        mission, organization = self.open_organization()
        worker = organization.assignment(organization.bootstrap(), responsibility_id=TOOL.BSD_MISSION_ID + ".role1")
        captured = mission.capture_participant_material_observation({
            "observation_id": "wal-recovery-source", "material_kind": "output", "content": "Exact test output.",
        }, binding=worker)
        stage = {}
        busy = sqlite3.OperationalError("WAL recovery at first physical read")
        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY_RECOVERY
        failed_reads = []
        requires_runtime = native_store_profile.requires_runtime

        def first_read(connection):
            if not failed_reads and stage.get("stage") == "owner_open":
                failed_reads.append(connection)
                raise busy
            return requires_runtime(connection)

        operation_id = "interpret-during-reader-admission"
        request = {"schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION, "operation": "interpret_material", "input": {
            "evidence_id": "evidence:wal-recovery-check",
            "capture_scopes": [{"captured_material_id": captured["material_id"], "artifact_ordinal": 0,
                                "exact_scope": "Entire output.", "coverage": "complete_artifact"}],
            "interpretation": "An exact output was captured.", "scope": "This fixture only.", "strength": "heuristic",
            "limitations": ["No general claim."], "significance": "One recorded interpretation.",
        }}
        with patch.object(native_store_profile, "requires_runtime", first_read), patch.object(
                TOOL.MissionInterface, "execute_participant_semantic_operation", autospec=True,
                side_effect=TOOL.MissionInterface.execute_participant_semantic_operation) as dispatch:
            reply = TOOL._dispatch_host_bridge_attempt(workspace_root=str(self.workspace), project_id=TOOL.BSD_PROJECT_ID,
                mission_id=TOOL.BSD_MISSION_ID, action="execute_participant_semantic_operation", failure_stage=stage,
                payload={"operation_id": operation_id, "binding": worker, "request": request})
        self.assertEqual(reply["status"], "completed", reply)
        dispatch.assert_called_once()
        self.assertEqual(len(failed_reads), 1)
        with self.assertRaises(sqlite3.ProgrammingError):
            failed_reads[0].execute("SELECT 1")
        original = mission._store.read_mission_participant_operation(
            mission_id=TOOL.BSD_MISSION_ID, operation_id=operation_id, host_action=True)
        effect, = original["effects"]
        self.assertEqual(effect["participant_operation"]["command_kind"], "commit_evidence_meaning_revision")
        reference, = effect["participant_operation"]["owner_references"]
        self.assertEqual((reference["kind"], reference["identity"], reference["revision"]),
                         ("evidence", "wal-recovery-check", 1))

    def test_candidate_updates_and_linked_correction_from_bsd_participant(self):
        mission, organization = self.open_organization()
        identity = "finite-polynomial-test"
        candidate_id = "candidate:" + identity
        organization.apply("bootstrap", {
            "participant_id": "p.role1", "launch_id": "l.role1", "maintenance_scopes": [
                {"owner_kind": "candidate", "owner_id": identity, "treatment_ids": None},
            ],
        }, host=True)
        executive = organization.materialize("l.role1")

        def file_candidate(operation_id, fields, *, caller=executive):
            return mission.execute_participant_semantic_operation(
                {"schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
                 "operation": "record_candidate", "input": fields},
                binding=caller, operation_id=operation_id,
            )

        def stored(name):
            return mission._store.read_candidate_revision(mission_id=TOOL.BSD_MISSION_ID, candidate_id=name)

        original = {
            "candidate_id": candidate_id, "proposal_kind": "lemma",
            "exact_statement": "A rational polynomial vanishing at zero has a simple zero there.",
            "mechanism": "Factor a power of the variable out of the polynomial.",
            "standing": {"status": "open", "basis": "Proposed argument for the test."},
        }
        first = file_candidate("file-original", original)
        self.assertEqual(first["status"], "completed", first)
        qualified = {
            **original, "predecessor": {"id": candidate_id, "revision": 1},
            "standing": {"status": "withdrawn", "basis": "The square polynomial has a double zero."},
            "limitations": ["The factorization does not ensure a nonzero first derivative."],
            "supporting_refs": [{"id": "branch:branch.bsd.primary.1", "revision": 1}],
        }
        revised = file_candidate("withdraw-original", qualified)
        self.assertEqual(revised["status"], "completed", revised)
        prior = stored(identity)
        self.assertEqual(prior["revision"], 2)
        self.assertEqual(prior["payload"]["standing"], qualified["standing"])
        self.assertEqual(list(prior["payload"]["limitations"]), qualified["limitations"])
        self.assertEqual(prior["payload"]["supporting_refs"][0]["id"], "branch.bsd.primary.1")
        self.assertEqual(prior["payload"]["exact_statement"], original["exact_statement"])
        stale = file_candidate("stale-withdrawal", {
            **qualified, "limitations": ["An edit prepared from the superseded original."],
        })
        self.assertEqual(stale["status"], "rejected", stale)
        self.assertIn("current head", stale["error"]["message"])

        predecessor = {"id": candidate_id, "revision": 2}
        repair = {
            **original, "predecessor": predecessor,
            "exact_statement": "A rational polynomial vanishing at zero with nonzero derivative has a simple zero.",
            "mechanism": "Its nonzero linear coefficient determines the order of vanishing.",
        }
        rejected = file_candidate("attempt-same-identity", repair)
        self.assertEqual(rejected["status"], "rejected", rejected)
        error = rejected["error"]
        self.assertEqual(error["code"], "mission_candidate_rejected")
        self.assertEqual(error["location"], "$.input.exact_statement")
        for field in ("exact_statement", "mechanism"):
            self.assertIn(field, error["message"])
            self.assertNotIn(repair[field], error["message"])
        self.assertEqual(stored(identity), prior)

        repaired_id = "simple-polynomial-zero"
        researcher = organization.assignment(executive, responsibility_id=TOOL.BSD_MISSION_ID + ".role1")
        repair_fields = {
            **repair, "candidate_id": "candidate:" + repaired_id,
            "genealogy": [{"relation": "repair_of", "candidate": predecessor}],
        }
        # Exercise existing Core clients that preserve the predecessor's actual
        # mathematical ancestry when a different participant files a repair.
        inherited = partial(prepare_candidate_revision, provenance=prior["payload"]["provenance"])
        with patch("research_core.mission_interface.prepare_candidate_revision", inherited):
            accepted = file_candidate("file-linked-repair", repair_fields, caller=researcher)
        self.assertEqual(accepted["status"], "completed", accepted)
        successor = stored(repaired_id)
        self.assertEqual(successor["revision"], 1)
        self.assertEqual(successor["payload"]["exact_statement"], repair["exact_statement"])
        link, = successor["payload"]["genealogy"]
        self.assertEqual(link["relation"], "repair_of")
        self.assertEqual(link["candidate_ref"], {
            "candidate_id": identity, "revision": 2, "digest_sha256": prior["payload_digest"],
        })
        self.assertEqual(stored(identity), prior)
        self.assertEqual(successor["payload"]["provenance"], prior["payload"]["provenance"])
        update = {**repair_fields, "predecessor": {"id": "candidate:" + repaired_id, "revision": 1},
                  "limitations": ["Applies to rational polynomials only."]}
        blocked = file_candidate("ancestor-is-not-filer", update)
        self.assertEqual(blocked["error"]["code"], "mission_operation_not_allowed", blocked)
        own = file_candidate("actual-filer-updates", update, caller=researcher)
        self.assertEqual(own["status"], "completed", own)

    def test_candidate_mechanism_erratum_and_corroboration_use_existing_revision_fields(self):
        mission, organization = self.open_organization()
        role1 = organization.bootstrap()
        investigation = organization.investigation(role1, identity="central-derivatives")
        reference = {"id": "branch:branch.bsd.primary.1", "revision": 1}
        examples = (
            (role1, "divisibility-case", "For squarefree b and prime m, split sf(bm) by divisibility.",
             "If b does not divide m, sf(bm)=bm; if m divides b, sf(bm)=b/m.",
             "If m does not divide b, sf(bm)=bm; if m divides b, sf(bm)=b/m.",
             {"limitations": ["Erratum: the first condition reads m does not divide b."]}),
            (investigation, "conductor-cross-check", "Check the conductor of the proposed rank-two seed.",
             "Determine the conductor from the reduction at bad primes.",
             "Determine the conductor from the reduction at bad primes. An independent calculation corroborates 2601.",
             {"supporting_refs": [reference], "argument_edges": [{
                 "edge_id": "cross-check", "edge_kind": "argument",
                 "premises": ["An independent calculation gives the same conductor."],
                 "conclusion": "This corroborates the conductor calculation.",
                 "authority": {"class": "candidate_only"},
             }]}),
        )
        for writer, identity, statement, mechanism, edited_mechanism, qualification in examples:
            with self.subTest(candidate=identity):
                candidate_id = "candidate:" + identity
                original = {"candidate_id": candidate_id, "proposal_kind": "lemma",
                            "exact_statement": statement, "mechanism": mechanism,
                            "standing": {"status": "open", "basis": "Illustrative test proposal."}}

                def file(action, fields):
                    return mission.execute_participant_semantic_operation({
                        "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
                        "operation": "record_candidate", "input": fields,
                    }, binding=writer, operation_id=identity + "-" + action)

                self.assertEqual(file("create", original)["status"], "completed")
                update = {**original, "predecessor": {"id": candidate_id, "revision": 1},
                          **qualification}
                rejected = file("rewrite-mechanism", {**update, "mechanism": edited_mechanism})
                error = rejected["error"]
                self.assertEqual(error["code"], "mission_candidate_rejected", rejected)
                self.assertEqual(error["location"], "$.input.mechanism")
                for hint in ("limitations", "supporting_refs", "parent", "linked_repair_candidates"):
                    self.assertIn(hint, error["message"])
                link, _ = json.JSONDecoder().raw_decode(error["message"][error["message"].index("{"):])
                self.assertEqual(link, {"predecessor": update["predecessor"],
                                        "genealogy": [{"relation": "repair_of", "candidate": update["predecessor"]}]})

                revised = file("qualify-own-candidate", update)
                self.assertEqual(revised["status"], "completed", revised)
                stored = mission._store.read_candidate_revision(mission_id=TOOL.BSD_MISSION_ID,
                                                                 candidate_id=identity)
                self.assertEqual(stored["revision"], 2)
                self.assertEqual(stored["payload"]["mechanism"], mechanism)
                if "limitations" in qualification:
                    self.assertEqual(list(stored["payload"]["limitations"]), qualification["limitations"])
                else:
                    self.assertEqual(stored["payload"]["supporting_refs"][0]["id"], "branch.bsd.primary.1")
                    self.assertEqual(stored["payload"]["argument_edges"][0]["edge_id"], "cross-check")

    def test_candidate_cites_exact_digit_initial_evidence_and_reads_archived_v5(self):
        mission, organization = self.open_organization()
        actor = organization.bootstrap(scopes=[
            {"owner_kind": "candidate", "owner_id": "389-trace-comparison", "treatment_ids": None},
        ])

        def publish(operation, fields, identity):
            request = {"schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
                       "operation": operation, "input": fields}
            return mission.execute_participant_semantic_operation(request, binding=actor, operation_id=identity)

        def candidate(identity, refs=()):
            return {"candidate_id": "candidate:" + identity, "proposal_kind": "lemma",
                    "exact_statement": "Compare the two conductor-389 trace calculations.",
                    "standing": {"status": "open", "basis": "An intermediate staging fixture."},
                    "supporting_refs": list(refs)}

        # Exercise a real stored revision carrying the exact previous writer's schema digest.
        previous_schema = "86c739fbd83815220a1cfff1519ee8417a4aa5d0a82bafc7a7d2dfbcdb17b44f"
        with patch("research_core.candidate_revision.candidate_schema_digest_v5", return_value=previous_schema):
            older = publish("record_candidate", candidate("historical-traces"), "create-historical-traces")
        self.assertEqual(older["status"], "completed", older)
        def read(identity):
            return read_candidate_revision(mission._store, mission_id=TOOL.BSD_MISSION_ID, candidate_id=identity,
                                           revision=1)
        historical = read("historical-traces")
        self.assertEqual(historical.record.document["contract_schema_sha256"], previous_schema)

        identities = ("389-primitive-genus-point-and-conductor-raising-traces",
                      "389-imprimitive-genus-traces-direct-cm-integrals")
        refs = []
        expected = {}
        for identity in identities:
            capture = mission.capture_participant_material_observation({
                "observation_id": identity, "material_kind": "output", "content": "Staging observation " + identity,
            }, binding=actor)
            evidence = publish("interpret_material", {
                "evidence_id": "evidence:" + identity,
                "capture_scopes": [{"captured_material_id": capture["material_id"], "artifact_ordinal": 0,
                                    "exact_scope": "Entire fixture.", "coverage": "complete_artifact"}],
                "interpretation": "A separate conductor-389 trace calculation.", "scope": "Fixture only.",
                "strength": "heuristic", "limitations": ["No general conclusion."],
                "significance": "Provide an exact dependency for the comparison.",
            }, "create-" + identity)
            self.assertEqual(evidence["status"], "completed", evidence)
            exact = mission._store.read_evidence_meaning_revision(identity, revision=1)
            refs.append({"id": "evidence:" + identity, "revision": 1})
            expected[identity] = exact["payload_digest"]

        filed = publish("record_candidate", candidate("389-trace-comparison", refs), "cite-traces")
        self.assertEqual(filed["status"], "completed", filed)
        record = read("389-trace-comparison").record
        self.assertNotEqual(record.document["contract_schema_sha256"], previous_schema)
        self.assertEqual({(r["kind"], r["id"], r["revision"], r["digest_sha256"])
                          for r in record.document["supporting_refs"]},
                         {("evidence", identity, 1, digest) for identity, digest in expected.items()})
        research = mission.execute_participant_research_read({
            "mode": "retrieve", "selection": {"mode": "read", "purpose": "Inspect the two cited revisions.",
                                              "ids": ["candidate:389-trace-comparison@1", "candidate:historical-traces@1"]},
        }, binding=actor, participant_query_context={"cursor_mac_key": "35" * 32})
        items = {item["id"]: item for item in research["result"]["items"]}
        current_read = items["candidate:389-trace-comparison@1"]
        old_read = items["candidate:historical-traces@1"]
        self.assertEqual((current_read["status"], old_read["status"]), ("readable", "readable"))
        for identity in identities:
            self.assertIn(identity, current_read["readable_content"])
        self.assertEqual(json.loads(old_read["readable_content"])["exact_statement"],
                         historical.record.document["exact_statement"])
        self.assertEqual(read("historical-traces").payload_digest, historical.payload_digest)
        self.assertEqual(read("historical-traces").record.document, historical.record.document)

        # Freeze and re-read an ordinary Candidate filed by the last letter-initial v5 writer.
        archived_digest = "ebe102f1fdeb6ad8c9eb0300e6e385efddc1ef719892228a975b1d1a1e95391d"
        with patch("research_core.candidate_revision.candidate_schema_digest_v5", return_value=archived_digest):
            prior = publish("record_candidate", candidate("earlier-conductor-comparison", refs), "file-earlier")
        self.assertEqual(prior["status"], "completed", prior)
        preserved = read("earlier-conductor-comparison")
        self.assertEqual(preserved.record.document["contract_schema_sha256"], archived_digest)
        invalid_archive = deep_thaw(preserved.record.document)
        invalid_archive["candidate_id"] = "389-trace-comparison"
        self.assertFalse(validate_candidate_revision_v5(invalid_archive).ok)

        predecessor = {"id": "candidate:389-trace-comparison", "revision": 1}
        revised = publish("record_candidate", {**candidate("389-trace-comparison", refs),
                          "predecessor": predecessor,
                          "limitations": ["The comparison is specific to conductor 389."]}, "revise-comparison")
        self.assertEqual(revised["status"], "completed", revised)
        head = {**predecessor, "revision": 2}
        linked = publish("record_candidate", {**candidate("389-trace-successor", [head]),
                         "predecessor": head, "genealogy": [{"relation": "derived_from", "candidate": head}]},
                         "link-comparison")
        self.assertEqual(linked["status"], "completed", linked)
        successor = read("389-trace-successor").record.document
        self.assertEqual(successor["supporting_refs"][0]["id"], "389-trace-comparison")
        self.assertEqual(successor["genealogy"][0]["candidate_ref"]["candidate_id"], "389-trace-comparison")
        self.assertEqual(read("earlier-conductor-comparison").payload_digest, preserved.payload_digest)

        for label, ref in (("missing", {"id": "evidence:389-absent", "revision": 1}),
                           ("wrong-revision", {"id": refs[0]["id"], "revision": 2})):
            with self.subTest(label=label):
                rejected = publish("record_candidate", candidate("unresolved-" + label, [ref]), label)
                self.assertEqual(rejected["status"], "rejected", rejected)
                self.assertEqual(rejected["error"]["code"], "mission_operation_state_conflict")
                self.assertIn("Evidence meaning revision is absent", rejected["error"]["message"])

        # Public selectors take an identity and revision. Only the owner resolves the digest.
        wrong_digest = {**refs[0], "digest_sha256": "0" * 64}
        forged = publish("record_candidate", candidate("bad-digest", [wrong_digest]), "substitute-digest")
        self.assertEqual(forged["status"], "rejected", forged)
        self.assertIn("digest_sha256", forged["error"]["message"])
        wrong_owner = publish("record_candidate", candidate("wrong-trace-owner", [{
            "id": "candidate:" + identities[0], "revision": 1,
        }]), "wrong-owner-kind")
        self.assertEqual(wrong_owner["status"], "rejected", wrong_owner)
        for kind in ("context", "branch"):
            with self.subTest(kind=kind):
                invalid = deep_thaw(record.document)
                invalid["supporting_refs"][0]["kind"] = kind
                self.assertFalse(validate_candidate_revision_v5(invalid).ok)

    def test_offline_usage_respects_project_selector(self):
        for project, mission in ((TOOL.BSD_PROJECT_ID, TOOL.BSD_MISSION_ID),
                                 (TOOL.DOT6_PROJECT_ID, TOOL.DOT6_MISSION_ID)):
            output = io.StringIO()
            with self.subTest(project=project), redirect_stdout(output):
                self.assertEqual(TOOL.main(["usage", "--project-id", project, "--format", "json"]), 0)
                usage = json.loads(output.getvalue())
                self.assertEqual(usage["model_projection_project_id"], project)
                self.assertEqual(usage["model_projection"], deep_thaw(TOOL.project_model_operations(project_id=project)))
                for example in usage["examples"]:
                    self.assertIn(f"--project-id {project} --mission-id {mission}", example["cmd"])
