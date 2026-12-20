"""Run scripted research roles against a fresh, disposable real Core store.

No model is contacted. The actors and review texts are authored for this example.
The numerical work, Store writes, authority checks and research reads run here.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile

from research_core.canonical_snapshot import load_canonical_snapshot
from research_core.json_support import loads_strict_json_object
from research_core.mission_interface import MissionInterface, MissionInterfaceError
from research_core.mission_operation_contract import MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION
from research_core.mission_owner import owner_genesis_command_id
from research_core.mission_preparation import MISSION_ID, PROJECT_ID
from research_core.native_store_readiness import read_native_index_readiness
from research_core.opening_science import initialize_fresh_opening_science
from research_core.research_model import deep_thaw
from research_core.workspace_store import WorkspaceStore


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/cube-collisions"
SEED = ROOT / "systems/mathematical_research/contracts/bsd_autonomous_mission_seed.v1.json"
CLAIM = "claim.demo-cube-collisions"
INVESTIGATION = "investigation.cube-collisions"


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def initialize(workspace, source_commit):
    """Use the actual owner genesis and scientific opening, with no live service."""
    loaded = load_canonical_snapshot(ROOT, project_id=PROJECT_ID, source_commit=source_commit)
    if not loaded.ok:
        raise RuntimeError(f"Cannot load the checkout's project charter: {loaded.failure}")
    seed = WorkspaceStore.validate_direct_mission_genesis_seed(
        loads_strict_json_object(SEED.read_bytes()), project_id=PROJECT_ID, mission_id=MISSION_ID,
    )
    interface = MissionInterface.initialize_from_owner(
        workspace, project_id=PROJECT_ID, mission_id=MISSION_ID,
        canonical_snapshot=loaded.value, genesis_seed=seed,
        owner_command_id=owner_genesis_command_id(source_commit, MISSION_ID, None),
    )
    readiness = read_native_index_readiness(interface._store)
    opened = initialize_fresh_opening_science(
        repo_root=ROOT, workspace_root=workspace, source_commit=source_commit,
    )
    require(opened["status"] == "initialized", "Unexpected opening status")
    api = MissionInterface.open(workspace, PROJECT_ID, MISSION_ID, canonical_repo_root=ROOT)
    api.admit_participant_runtime()
    return api, readiness


class Scenario:
    def __init__(self, api: MissionInterface):
        self.api = api
        self.store = api._store
        self.steps = []

    def step(self, event, **facts):
        commit = self.store.read_metadata()["current_project_commit"]
        self.steps.append({"project_commit": commit, "event": event, **facts})

    def organization(self, operation, name, data, *, actor=None):
        outcome = self.api.execute_organization_operation({
            "operation_id": f"demo.{name}.{operation}", "operation": operation, "input": data,
        }, binding=actor, host_action=(actor is None))
        require(outcome["status"] == "completed", f"{operation} failed")
        return outcome["result"]

    def launch(self, name, operation, data, *, actor=None):
        # Only the model transport is simulated. Core checks the same launch,
        # dispatch, materialization and role identities as a participant service.
        launch = f"launch.{name}"
        self.organization(operation, name, {
            **data, "participant_id": f"participant.{name}", "launch_id": launch,
        }, actor=actor)
        current = self.store.read_mission_organization_record(MISSION_ID, "launch", launch)
        self.organization("authorize_dispatch", name, {
            "launch_id": launch, "dispatch_id": f"dispatch.{name}",
            "expected_revision": current["revision"], "expected_payload_digest": current["payload_digest"],
        })
        identity = self.organization("bind_materialization", name, {
            "launch_id": launch, "dispatch_id": f"dispatch.{name}",
            "execution_id": f"execution.{name}", "native_thread_id": f"scripted.{name}",
        })
        binding = {k: identity[k] for k in ("participant_id", "execution_id", "native_thread_id")}
        self.organization("report_execution", name, {**binding, "execution_state": "running"})
        return binding

    def assign(self, name, instructions, *, scope=None):
        return self.launch(name, "assign_work", {
            "assignment_id": f"assignment.{name}", "responsibility_id": INVESTIGATION,
            "parent_assignment_id": None, "role": "researcher" if not scope else "admission_reviewer",
            "instructions": instructions, "routine_succession": True,
            **({"formal_scope": scope} if scope else {}),
        }, actor=self.lead)

    def begin(self):
        self.lead = self.launch("lead", "bootstrap", {"maintenance_scopes": []})
        self.launch("investigator", "establish_investigation", {
            "investigation_id": INVESTIGATION, "maintenance_scopes": [], "routine_succession": True,
            "mandate": "Use a finite example to test how a changed hypothesis affects a calculation.",
        }, actor=self.lead)
        self.author = self.assign("author", "Find the least equal sum satisfying the stronger condition.")
        self.step("Assigned the finite investigation", roles=["lead", "investigator", "author"])

    def propose(self, name, statement, reasoning):
        identity = f"candidate.cubes-{name}"
        request = {
            "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
            "operation": "record_candidate",
            "input": {
                "candidate_id": "candidate:" + identity, "proposal_kind": "lemma",
                "exact_statement": statement, "mechanism": reasoning,
                "scope_and_reach": "Two distinct pairs of unequal positive bases with all four bases pairwise coprime.",
                "standing": {"status": "open", "basis": "Requires a separate check."},
                "non_inferences": ["Offline engineering demonstration only. No implication for BSD."],
            },
        }
        reply = self.api.execute_participant_semantic_operation(
            request, binding=self.author, operation_id=f"demo.{name}.file",
        )
        require(reply["status"] == "completed", "Core declined a candidate")
        revision = self.store.read_candidate_revision(mission_id=MISSION_ID, candidate_id=identity)
        candidate = {"id": "candidate:" + identity, "revision": revision["revision"],
                     "payload_sha256": revision["payload_digest"]}
        opened = self.api.open_participant_admission_case({
            "candidate_ref": candidate, "intermediate": {
                "claim_id": CLAIM, "expected_head": None, "dependencies": [],
                "change_basis": "Check the claimed least sum against all six coprimality conditions.",
            },
        }, binding=self.lead, operation_id=f"demo.{name}.open")
        require(opened["canonical_effect"] == "none", "Opening a case admitted the claim prematurely")
        self.step("Filed a candidate for review", statement=statement, candidate=candidate)
        return candidate, opened["case_ref"]

    def review(self, name, case, submission):
        candidate, frozen = case
        context = self.store.read_context_revision("context.bsd.scientific")
        review = self.assign(name, "Verify the exact filed statement. Check all six gcds.", scope={
            "role": "admission_reviewer",
            "target": {"kind": "evidence", "identity": frozen["id"].removeprefix("evidence:"),
                       "revision": frozen["revision"], "payload_sha256": frozen["payload_sha256"]},
            "context": {"id": "context:context.bsd.scientific", "revision": context["revision"],
                        "payload_sha256": context["payload_digest"]},
        })
        assignment = self.store.read_mission_organization_record(MISSION_ID, "assignment", f"assignment.{name}")
        grant = self.api.issue_participant_formal_grant({
            "participant_id": review["participant_id"], "assignment_revision": assignment["revision"],
        }, binding=self.lead)
        require(grant["candidate_ref"]["payload_sha256"] == candidate["payload_sha256"],
                "Review targeted a different candidate")
        packet = self.api.execute_participant_formal({"mode": "retrieve"}, binding=review, grant=grant)
        require(packet["case_ref"] == frozen, "Review packet changed")
        try:
            self.api.execute_participant_formal({"mode": "retrieve"}, binding=self.author, grant=grant)
        except MissionInterfaceError as exc:
            require(exc.code == "participant_formal_permission_denied", "Review failed for the wrong reason")
            self.step("Core rejected the author using the reviewer's grant", reason=exc.code)
        else:
            raise RuntimeError("Author unexpectedly used another participant's formal grant")
        outcome = self.api.execute_participant_formal({"mode": "submit", **submission},
            binding=review, grant=grant, operation_id=f"demo.{name}.review")
        self.step("Recorded the review", reviewer=review["participant_id"],
                  finding=submission["review_finding"], effect=outcome["canonical_effect"])
        return outcome

    def investigate(self, report, digest):
        self.begin()
        rejected = self.review("first-review", self.propose(
            "original", "The least such sum is 1729.",
            "1³ + 12³ = 9³ + 10³ = 1729. Each pair has coprime bases.",
        ), {
            "disposition": "material_objection",
            "review_finding": "1729 works for the original question. The stronger condition fails.",
            "objections": [{
                "exact_objection": "gcd(9,12)=3 and gcd(10,12)=2.",
                "affected_scope": "Pairwise coprimality across the representations.",
                "materiality_basis": "Coprimality within the two pairs does not imply joint eligibility.",
            }],
        })
        require(rejected["canonical_effect"] == "none"
                and self.store.read_intermediate_publication(MISSION_ID, CLAIM) is None,
                "An objected-to claim entered the intermediate index")
        answer = report["pairwise_coprime"]
        coverage = report["coverage"]
        require(answer["sum"] == 4342914 and coverage["searches_agree_on_all_pairings"],
                "The checked result differs from this scripted scenario")
        statement = "The least such sum is 4,342,914 = 23³ + 163³ = 121³ + 137³."
        published = self.review("second-review", self.propose(
            "corrected", statement,
            f"Group all {coverage['positive_pairs_with_smaller_base_first']} positive pairs a < b with "
            f"a³ + b³ ≤ {coverage['max_sum_inclusive']}. Compare all distinct representations in each group, "
            f"testing all six gcds. Reconstruct the fourth base independently. "
            f"See examples/cube-collisions/check.py and checker-output.json, SHA-256 {digest}.",
        ), {
            "disposition": "no_material_objection",
            "review_finding": f"Both enumerations agree on all {coverage['equal_sum_pairings']} collisions "
                              "and their eligibility. Every smaller positive sum is covered.",
            "limitations": ["A scripted demonstration of internal review. No external review or BSD inference."],
        })
        require(published["canonical_effect"] == "published_intermediate_claim"
                and published["candidate_a1_effect"] == "none" and published["public_effect"] == "none",
                "Publication exceeded its bounded internal scope")
        require(self.store.read_admitted_result(MISSION_ID) is None, "Unexpected complete result")
        return deep_thaw(published["published_claim"])

    def close(self):
        metadata = self.store.read_metadata()
        self.store.release_writer(self.api._writer_lease(),
            expected_project_commit=metadata["current_project_commit"],
            expected_root_digest=metadata["current_root_digest"],
            expected_canonical_authority_digest=metadata["canonical_authority_digest"])


def run(source_commit, *, parent=None, discovery=None):
    raw = subprocess.check_output([sys.executable, "-IB", str(EXAMPLE / "check.py"), "--json"])
    require(raw == (EXAMPLE / "checker-output.json").read_bytes(), "Checker output changed")
    arithmetic = loads_strict_json_object(raw)
    digest = hashlib.sha256(raw).hexdigest()
    with tempfile.TemporaryDirectory(prefix="apeiros-demo-", dir=parent) as directory:
        workspace = Path(directory).resolve() / "store"
        api, readiness = initialize(workspace, source_commit)
        scenario = Scenario(api)
        try:
            claim = scenario.investigate(arithmetic, digest)
        finally:
            scenario.close()
        restored = MissionInterface.open(workspace, PROJECT_ID, MISSION_ID, canonical_repo_root=ROOT)
        restored.admit_participant_runtime()
        reader = Scenario(restored)
        reader.lead = scenario.lead
        try:
            binding = reader.assign("reader", "Read the corrected statement after reopening the Store.")
            handle = f"canonical:claims/{CLAIM}@1"
            result = restored.execute_participant_research_read({
                "mode": "retrieve", "selection": {"mode": "read", "purpose": "Check the reviewed result.", "ids": [handle]},
            }, binding=binding, participant_query_context={"cursor_mac_key": secrets.token_hex(32)})
            item, = result["result"]["items"]
            record = json.loads(item["readable_content"])
            require(claim == record["current_ref"], "Reader did not receive the reviewed revision")
            reader.step("A new reader recovered the same reviewed claim after reopening", handle=handle,
                        claim_sha256=claim["payload_sha256"])
            if discovery:
                from local_discovery import discover
                page = discover(restored, binding, discovery, handle, parent)
                reader.step("Discovery returned the same revision in a private index", **page)
        finally:
            reader.close()
    return {
        "schema": "apeiros.offline-demo.v1", "source_commit": source_commit, "status": "passed",
        "native_index": deep_thaw(readiness), "arithmetic": arithmetic, "arithmetic_sha256": digest,
        "steps": scenario.steps + reader.steps,
        "limits": "Scripted participants. Temporary Store removed. No provider, external publication or BSD conclusion.",
    }
