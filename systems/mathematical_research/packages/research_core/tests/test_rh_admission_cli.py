from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[5]
PACKAGE_ROOT = (
    REPO_ROOT / "systems" / "mathematical_research" / "packages" / "research_core"
)
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.candidate_a1_triage import CandidateA1Ref  # noqa: E402
from research_core.complete_claim_admission import (  # noqa: E402
    ADMISSION_ADMITTER_ROLE,
    ADMISSION_DECISION_AUTHORIZE,
    ADMISSION_REVIEWER_ROLE,
    ADMISSION_REVIEW_MATERIAL_OBJECTION,
    ADMISSION_REVIEW_NO_MATERIAL_OBJECTION,
    AdmissionActorProvenance,
    AdmissionEvidenceRef,
    AdmissionMaterialObjection,
    AdmissionObjectionResolution,
    AdmissionOwnerRevisionRef,
    prepare_admission_case,
    prepare_admission_decision,
    prepare_admission_review,
)
from research_core.evidence_store import EvidenceItemRevision  # noqa: E402
from research_core.json_support import canonical_json_bytes  # noqa: E402

SCRIPT = REPO_ROOT / "scripts" / "tools" / "rh_admission.py"
SPEC = importlib.util.spec_from_file_location("rh_admission_tool", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
TOOL = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = TOOL
SPEC.loader.exec_module(TOOL)


MISSION_ID = "mission.rh.autonomous.test"
DECISION_ID = "evidence:complete-claim-admission-decision:test"
DECISION_DIGEST = "a" * 64
SOURCE_DIGEST = "b" * 64
TARGET_DIGEST = "c" * 64
RELEASE_SHA = "d" * 40


def _digest(value: object) -> str:
    import hashlib

    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _actor(
    role: str, thread: str, *, root_thread: str = "thread:root"
) -> AdmissionActorProvenance:
    return AdmissionActorProvenance(
        role=role,
        identity=f"{role}:{thread}",
        thread_id=thread,
        root_thread_id=root_thread,
        parent_thread_id=root_thread,
        assignment_id=f"assignment:{thread}",
        context_id=f"context:{thread}",
        context_revision=1,
        context_digest_sha256="9" * 64,
        grant_id=f"grant:{thread}",
        grant_digest_sha256="8" * 64,
    )


def _evidence_readback(record: EvidenceItemRevision, digest: str) -> dict[str, object]:
    return {
        "retrieval_handle": f"evidence:{record.evidence_id}@{record.revision}",
        "readback_kind": "current_owner_document",
        "current_reference": {
            "kind": "evidence",
            "identity": record.evidence_id,
            "revision": record.revision,
            "payload_sha256": digest,
        },
        "document": record.to_payload(),
    }


def _authorizing_fetch(
    *,
    candidate_readback_kind: str = "current_owner_document",
    prior_reviewer_thread: str | None = None,
) -> tuple[dict[str, object], object]:
    exact_claim = (
        "Every nontrivial zero of the Riemann zeta function has real part 1/2."
    )
    candidate_document = {
        "schema_version": 4,
        "exact_statement": exact_claim,
        "complete_target_claim": {
            "target": "riemann_hypothesis",
            "disposition": "proof",
        },
    }
    candidate = CandidateA1Ref(
        mission_id=MISSION_ID,
        candidate_id="candidate.rh.proof.readback",
        revision=1,
        digest_sha256=_digest(candidate_document),
    )
    triage = EvidenceItemRevision(
        evidence_id="evidence:candidate-a1-triage:readback",
        revision=1,
        subtype="candidate_a1_triage",
        subject={"mission_id": MISSION_ID, "disposition": "admission_ready"},
        exact_scope="exact Candidate A1 triage",
        rigor="independent_candidate_a1_triage",
        limitations=(),
        non_inferences=("does not change canonical RH truth",),
        security_classification="workspace_internal",
        retention="mission_candidate_a1_triage",
        blob_roles=(),
        availability_state="verified_available",
    )
    triage_digest = _digest(triage.to_payload())
    case = prepare_admission_case(
        project_id=TOOL.PROJECT_ID,
        candidate_ref=candidate,
        triage_ref=AdmissionEvidenceRef(
            triage.evidence_id, triage.revision, triage_digest
        ),
        candidate_disposition="proof",
        exact_claim=exact_claim,
        candidate_author_thread_id="thread:author",
        triage_reviewer_thread_id="thread:triage",
        source_closure=(),
    )
    case_ref = AdmissionEvidenceRef(
        case.evidence.evidence_id, 1, case.payload_digest
    )
    prior_review = None
    resolutions = ()
    if prior_reviewer_thread is not None:
        prior_review = prepare_admission_review(
            candidate_ref=candidate, case_ref=case_ref,
            reviewer=_actor(ADMISSION_REVIEWER_ROLE, prior_reviewer_thread),
            disposition=ADMISSION_REVIEW_MATERIAL_OBJECTION,
            review_finding="The reviewer objects to the stated domain.",
            objections=(AdmissionMaterialObjection(
                "Trivial zeros appear to be included.", "Domain of zeros",
                "Including a trivial zero would contradict the statement.",
            ),),
        )
        resolutions = (AdmissionObjectionResolution(
            0, "The frozen statement explicitly restricts the domain to nontrivial zeros.",
            (AdmissionOwnerRevisionRef(
                "candidate", candidate.candidate_id, candidate.revision, candidate.digest_sha256
            ),),
        ),)
    review = prepare_admission_review(
        candidate_ref=candidate,
        case_ref=case_ref,
        reviewer=_actor(ADMISSION_REVIEWER_ROLE, "thread:review"),
        disposition=ADMISSION_REVIEW_NO_MATERIAL_OBJECTION,
        review_finding="The exact frozen proof has no remaining material objection.",
        prior_review_ref=None if prior_review is None else prior_review.ref,
        objection_resolutions=resolutions,
    )
    review_ref = AdmissionEvidenceRef(
        review.evidence.evidence_id, 1, review.payload_digest
    )
    decision = prepare_admission_decision(
        candidate_ref=candidate,
        case_ref=case_ref,
        review_ref=review_ref,
        admitter=_actor(
            ADMISSION_ADMITTER_ROLE,
            "thread:admit",
            root_thread="thread:successor-root",
        ),
        disposition=ADMISSION_DECISION_AUTHORIZE,
        decision_basis="The exact role-disjoint review supports the exact delta.",
        candidate_disposition="proof",
        exact_claim=exact_claim,
    )
    candidate_reference = {
        "kind": "candidate",
        "identity": candidate.candidate_id,
        "revision": candidate.revision,
        "payload_sha256": candidate.digest_sha256,
    }
    selected = [
        _evidence_readback(triage, triage_digest),
        _evidence_readback(case.evidence, case.payload_digest),
        _evidence_readback(review.evidence, review.payload_digest),
        _evidence_readback(decision.evidence, decision.payload_digest),
        {
            "retrieval_handle": (
                f"candidate:{candidate.candidate_id}@{candidate.revision}"
            ),
            "readback_kind": candidate_readback_kind,
            "current_reference": candidate_reference,
            "document": candidate_document,
            "candidate_a1": {
                "candidate_ref": candidate_reference,
                "retrieval_handle": (
                    f"candidate:{candidate.candidate_id}@{candidate.revision}"
                ),
                "classification": "purported_complete_rh_proof_or_disproof",
                "disposition": "proof",
                "hold_lifecycle": "open",
                "canonical_effect": "none",
                "mathematical_effect": "none",
                "triage": {
                    "disposition": "admission_ready",
                    "evidence_ref": {
                        "kind": "evidence",
                        "identity": triage.evidence_id,
                        "revision": 1,
                        "payload_sha256": triage_digest,
                    },
                    "retrieval_handle": f"evidence:{triage.evidence_id}@1",
                },
            },
        },
    ]
    if prior_review is not None:
        selected.append(_evidence_readback(prior_review.evidence, prior_review.payload_digest))
    payload = {
        "schema": TOOL.FETCH_SCHEMA,
        "mission_id": MISSION_ID,
        "release_sha": RELEASE_SHA,
        "binding": {
            "schema": TOOL.FETCH_BINDING_SCHEMA,
            "mission_id": MISSION_ID,
            "release_sha": RELEASE_SHA,
        },
        "systemd": {
            "ActiveState": "inactive",
            "SubState": "dead",
            "MainPID": 0,
            "UnitFileState": "disabled",
        },
        "offline_transition": {
            "service_quiesced": True,
            "runtime_lock_present": False,
            "pending": False,
            "transition": None,
            "binding_matches_selected": True,
            "host_state_schema_version": "workstation_control.rh_mission_host_state.v7",
            "inactive_fetch_eligible": True,
        },
        "host_state": {
            "schemaVersion": "workstation_control.rh_mission_host_state.v7",
            "missionId": MISSION_ID,
            "activeGoal": None,
            "captureRecoveryRequired": [],
            "updatedAt": "2026-08-29T00:00:00Z",
        },
        "mission_reconstruction": {
            "schema_version": TOOL.RECONSTRUCTION_SCHEMA,
            "project_id": TOOL.PROJECT_ID,
            "mission_id": MISSION_ID,
            "observed_project_commit": 42,
            "latest_executive_epoch": {
                "executive_epoch_id": "epoch:checkpointed",
                "state": "checkpointed",
            },
            "recovery_opening": {
                "cut": {"reference": {"checkpoint_id": "checkpoint:latest"}},
                "admitted_result": None,
            },
            "selected_readback": selected,
        },
    }
    return payload, decision


class _Store:
    def __init__(self) -> None:
        self.read_refs: list[object] = []
        self.rebind_calls: list[dict[str, object]] = []
        self.decision = SimpleNamespace(
            candidate_ref=SimpleNamespace(mission_id=MISSION_ID),
            disposition=TOOL.ADMISSION_DECISION_AUTHORIZE,
        )

    def read_complete_claim_admission_decision(self, reference: object) -> object:
        self.read_refs.append(reference)
        return self.decision

    def rebind_admitted_result(
        self, **kwargs: object
    ) -> TOOL.AdmittedResultRebindResult:
        self.rebind_calls.append(kwargs)
        return TOOL.AdmittedResultRebindResult(
            mission_id=MISSION_ID,
            project_id=TOOL.PROJECT_ID,
            workspace_root=str(kwargs.pop("workspace_root", "C:/workspace")),
            selected_release_sha=RELEASE_SHA,
            admission_decision_id=DECISION_ID,
            admission_decision_digest=DECISION_DIGEST,
            source_canonical_authority_digest=SOURCE_DIGEST,
            target_canonical_authority_digest=TARGET_DIGEST,
            predecessor_checkpoint_ref="checkpoint:test",
            project_commit=42,
            root_digest="e" * 64,
            transition_digest="f" * 64,
            idempotent=False,
        )


def _request(workspace_root: str) -> dict[str, object]:
    return {
        "schema_version": TOOL.REBIND_REQUEST_SCHEMA,
        "mission_id": MISSION_ID,
        "project_id": TOOL.PROJECT_ID,
        "workspace_root": workspace_root,
        "selected_release_sha": RELEASE_SHA,
        "admission_decision_ref": {
            "id": DECISION_ID,
            "digest_sha256": DECISION_DIGEST,
        },
        "source_canonical_authority_digest": SOURCE_DIGEST,
        "require_latest_durable_checkpoint_predecessor": True,
        "require_no_admitted_successor": True,
    }


class RhAdmissionCliTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("RH_NATIVE_INDEX_LIBRARY") and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                         "requires the staging-admitted native Store")
    def test_bsd_terminal_readback_drives_the_clean_git_writer(self):
        import hashlib
        from current_participant_admission_fixture import finish_complete_case, open_complete_case
        from test_bsd_opening_science import BSDOpeningScienceTests
        from research_core.mission_interface import MissionInterface
        from research_core.mission_preparation import MISSION_ID as bsd_mission
        from test_workspace_organization_store import StoreOrganizationHarness
        from research_core.workspace_schema import IdentityKind, TypedWorkspaceId
        from research_core.canonical_snapshot import canonical_state_path_for_project, load_canonical_snapshot
        from research_core.research_model import deep_thaw
        from research_core.scientific_target import BSD
        from research_core.workspace_paths import attest_current_principal

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "science"
            relative = canonical_state_path_for_project(BSD.project_id)
            state = root / relative
            state.parent.mkdir(parents=True)
            initial = (REPO_ROOT / relative).read_bytes()
            state.write_bytes(initial)
            git = ["git", "-C", str(root), "-c", "user.name=Fixture", "-c", "user.email=fixture@invalid"]
            for operation in (["init", "--quiet"], ["add", "--", relative], ["commit", "--quiet", "-m", "fixture input"]):
                subprocess.run([*git, *operation], check=True)
            source = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
            genesis = BSDOpeningScienceTests()
            genesis.setUp()
            self.addCleanup(genesis.doCleanups)
            genesis.release = source
            release_record = json.loads(genesis.release_record.read_bytes())
            genesis.release_record.write_text(json.dumps({**release_record, "release_sha": source}))
            code, result = genesis.run_genesis()
            self.assertEqual(code, 0, result)
            genesis.initialize()
            owner = MissionInterface.open(genesis.workspace, BSD.project_id, bsd_mission, canonical_repo_root=REPO_ROOT)
            owner.admit_participant_runtime()
            store = owner._store
            harness = StoreOrganizationHarness(SimpleNamespace(store=store, mission_id=owner.mission_id,
                authority_digest=store.read_metadata()["canonical_authority_digest"], lease=owner._writer_lease()))
            harness.role1 = harness.bootstrap()
            harness.investigation(harness.role1, identity="investigation.admission-fixture")
            mission_record = store.get_head(TypedWorkspaceId(IdentityKind.MISSION, owner.mission_id))
            context_id = mission_record.payload["scientific_context_id"]
            context = store.read_context_revision(context_id)
            context_ref = {"id": "context:" + context_id, "revision": context["revision"],
                           "payload_sha256": context["payload_digest"]}
            case = finish_complete_case(self, open_complete_case(self, harness, owner, context_ref,
                                                                  label="operator-git-writer"))
            store, mission = case.store, case.harness.mission_id
            metadata = store.read_metadata()
            store.prepare_inactive_participant(mission_id=mission, principal_attestation=attest_current_principal(),
                 expected_project_commit=metadata["current_project_commit"], expected_root_digest=metadata["current_root_digest"],
                 expected_canonical_authority_digest=metadata["canonical_authority_digest"])
            cut = store.read_participant_admission(mission_id=mission, admission_decision_ref=case.decision_ref)
            # The physical unit observations are a fixture; the Store's frozen
            # Candidate, triage, Review and Decision come from their four actual owners.
            systemd = {"Id": "vector-mosaic-fixture-mission.service", "LoadState": "loaded",
                       "UnitFileState": "disabled", "ActiveState": "inactive", "SubState": "dead",
                       "MainPID": "0", "ControlPID": "0", "TasksCurrent": "0"}
            receipt = {"schema": TOOL.PARTICIPANT_READBACK_SCHEMA, "deployment_id": "fixture",
                       "host_id": "fixture-host", "source_release_sha": source, "quiescence_sha256": "a"*64,
                       "binding": {"schema": TOOL.FETCH_BINDING_SCHEMA, "mission_id": mission, "release_sha": source,
                                   "workspace_root": str(store.paths.root), "runtime_dir": "/fixture/runtime"},
                       "systemd": systemd, "observed_under_host_lease": True, "source_dependencies_settled": True,
                       "participant_admission": deep_thaw(cut)}
            path = Path(directory) / "readback.json"
            request = SimpleNamespace(project_id=BSD.project_id, mission_id=mission, source_commit=source,
                      expected_prestate_sha256=hashlib.sha256(initial).hexdigest(), admission_readback=str(path),
                      admission_decision_id=case.decision_ref.evidence_id,
                      admission_decision_digest=case.decision_ref.payload_sha256)
            # A distinct unit is identified positively even when a standard unit
            # exists alongside it. The fixture binding has no installed counterpart.
            registered = patch("systems.workstation_control.ops.rh_deployment.bindings", return_value={
                "fixture": {"host_id": "fixture-host", "service_unit": systemd["Id"]},
            })
            registered.start()
            self.addCleanup(registered.stop)
            for foreign in ({"systemd": {**systemd, "Id": "vector-mosaic-rh-mission.service"}},
                            {"systemd": {**systemd, "Id": "vector-mosaic-fixture-rehearsal.service"}},
                            {"systemd": {k: v for k, v in systemd.items() if k != "Id"}},
                            {"host_id": "worker.example.invalid"}, {"deployment_id": "unknown"}):
                path.write_text(json.dumps({**receipt, **foreign}))
                with self.assertRaisesRegex(TOOL.AdmissionToolError, "different Host or service"):
                    TOOL._write_canonical_result(request, root, dry_run=False)
                self.assertEqual(state.read_bytes(), initial)
            path.write_text(json.dumps(receipt))
            preview = TOOL._write_canonical_result(request, root, dry_run=True)
            self.assertEqual(state.read_bytes(), initial)
            actual = TOOL._write_canonical_result(request, root, dry_run=False)
            self.assertEqual(actual["poststate_sha256"], preview["poststate_sha256"])
            self.assertEqual(hashlib.sha256(state.read_bytes()).hexdigest(), actual["poststate_sha256"])
            self.assertEqual(json.loads(state.read_bytes())["project"]["admitted_result"]["target"], BSD.selector)
            self.assertEqual(subprocess.check_output([*git, "diff", "--name-only"], text=True).splitlines(), [relative])
            subprocess.run([*git, "commit", "--quiet", "-am", "fixture authorized result"], check=True)
            target_sha = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
            target = load_canonical_snapshot(root, source_commit=target_sha, project_id=BSD.project_id)
            self.assertTrue(target.ok, target.failure)
            stopped = dict(store.read_metadata())
            rebind = dict(mission_id=mission, admission_decision_ref=case.decision_ref,
                          source_canonical_authority_digest=case.canonical_authority_digest,
                          target_canonical_snapshot=target.value, selected_release_sha=target_sha,
                          predecessor_cut=cut["cut"])
            store.rebind_admitted_result(**rebind, dry_run=True)
            self.assertEqual(dict(store.read_metadata()), stopped)
            rebound = store.rebind_admitted_result(**rebind)
            self.assertEqual(rebound.project_commit, stopped["current_project_commit"] + 1)
            self.assertTrue(store.rebind_admitted_result(**rebind).idempotent)
            self.assertEqual(store.read_admitted_result(mission)["target"], BSD.selector)
            self.assertIsNone(store.read_metadata()["current_writer_epoch"])

    def test_direct_entrypoint_supplies_its_actual_core_adapter_dependency(self) -> None:
        program = "import runpy,sys; runpy.run_path(sys.argv[1], run_name='rh_admission_dependency_fixture'); from research_core.mission_attempt_runtime import installed_release_source_digest; print('dependency_ready')"
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, "-B", "-c", program, str(SCRIPT)],
                cwd=directory, env={"PATH":os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE":"1"},
                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "dependency_ready")

    def test_prepare_inactive_routes_preview_and_refuses_alternate_source(self) -> None:
        arguments = ["prepare-inactive", "--deployment-id", "research-guest",
            "--project-id", "project.riemann_hypothesis", "--mission-id", MISSION_ID, "--format", "json"]
        with patch.object(TOOL, "_prepare_inactive", return_value={"preparation":{"status":"validated"}}) as prepare:
            with redirect_stdout(io.StringIO()) as stream:
                self.assertEqual(TOOL.main([*arguments, "--dry-run"]), 0)
            payload = json.loads(stream.getvalue())
            self.assertEqual(payload["verb"], "prepare-inactive")
            self.assertEqual(payload["data"]["expected_canonical_effect"], "none")
            self.assertEqual(payload["data"]["canonical_effect"], "none")
            self.assertTrue(prepare.call_args.kwargs["dry_run"])
            self.assertEqual(prepare.call_args.args[0].deployment_id, "research-guest")
            prepare.reset_mock()
            with redirect_stdout(io.StringIO()):
                self.assertEqual(TOOL.main([*arguments, "--root", str(REPO_ROOT)]), 2)
            prepare.assert_not_called()

    def _run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_safe_no_arg_and_json_usage_expose_closed_operator_boundary(self) -> None:
        no_arg = self._run()
        self.assertEqual(no_arg.returncode, 0, no_arg.stderr)
        self.assertIn(
            "verbs: usage, prepare-inactive, read-inactive, write-canonical-result, rebind-canonical-result",
            no_arg.stdout,
        )

        usage = self._run("--format", "json", "usage")
        self.assertEqual(usage.returncode, 0, usage.stderr)
        self.assertEqual(usage.stderr, "")
        payload = json.loads(usage.stdout)
        self.assertEqual(payload["tool_id"], TOOL.TOOL_ID)
        self.assertEqual(
            [item["name"] for item in payload["verbs"]],
            ["usage", "prepare-inactive", "read-inactive", "write-canonical-result", "rebind-canonical-result"],
        )
        self.assertFalse(payload["authority_boundary"]["decides_mathematics"])
        self.assertFalse(payload["authority_boundary"]["admits_successor"])
        self.assertEqual(payload["authority_boundary"]["public_effect"], "none")
        self.assertTrue(payload["side_effects"]["supports_dry_run"])
        self.assertIn(
            "--dry-run", {item["name"] for item in payload["selectors"]}
        )

    def test_write_dry_run_uses_pure_preview_and_reports_zero_effect(self) -> None:
        store = _Store()
        expected = TOOL.CanonicalAdmissionWriteResult(
            state_path=(
                "systems/mathematical_research/projects/riemann_hypothesis/"
                "research_state.json"
            ),
            source_commit=RELEASE_SHA,
            decision_id=DECISION_ID,
            decision_digest=DECISION_DIGEST,
            disposition="proved",
            prestate_sha256="1" * 64,
            poststate_sha256="2" * 64,
            replayed=False,
        )
        stream = io.StringIO()
        with (
            patch.object(
                TOOL,
                "_read_authorizing_decision_from_readback",
                return_value=store.decision,
            ),
            patch.object(
                TOOL, "preview_admitted_result", return_value=expected
            ) as preview,
            patch.object(TOOL, "write_admitted_result") as writer,
            redirect_stdout(stream),
        ):
            exit_code = TOOL.main(
                [
                    "--dry-run",
                    "write-canonical-result",
                    "--root",
                    str(REPO_ROOT),
                    "--admission-readback",
                    "C:/readback/latest.json",
                    "--project-id",
                    TOOL.PROJECT_ID,
                    "--mission-id",
                    MISSION_ID,
                    "--admission-decision-id",
                    DECISION_ID,
                    "--admission-decision-digest",
                    DECISION_DIGEST,
                    "--source-commit",
                    RELEASE_SHA,
                    "--expected-prestate-sha256",
                    "1" * 64,
                    "--format",
                    "json",
                ]
            )
        self.assertEqual(exit_code, 0)
        payload = json.loads(stream.getvalue())
        self.assertTrue(payload["data"]["dry_run"])
        self.assertEqual(payload["data"]["canonical_effect"], "none")
        self.assertEqual(
            payload["data"]["expected_canonical_effect"],
            "exact_authorized_delta",
        )
        self.assertEqual(payload["data"]["poststate_sha256"], "2" * 64)
        preview.assert_called_once()
        writer.assert_not_called()

    def test_write_exact_reads_fetch_then_calls_only_canonical_writer(self) -> None:
        store = _Store()
        expected = TOOL.CanonicalAdmissionWriteResult(
            state_path=(
                "systems/mathematical_research/projects/riemann_hypothesis/"
                "research_state.json"
            ),
            source_commit=RELEASE_SHA,
            decision_id=DECISION_ID,
            decision_digest=DECISION_DIGEST,
            disposition="proved",
            prestate_sha256="1" * 64,
            poststate_sha256="2" * 64,
            replayed=False,
        )
        stream = io.StringIO()
        with (
            patch.object(
                TOOL,
                "_read_authorizing_decision_from_readback",
                return_value=store.decision,
            ) as readback,
            patch.object(
                TOOL, "write_admitted_result", return_value=expected
            ) as writer,
            redirect_stdout(stream),
        ):
            exit_code = TOOL.main(
                [
                    "write-canonical-result",
                    "--root",
                    str(REPO_ROOT),
                    "--admission-readback",
                    "C:/readback/latest.json",
                    "--project-id",
                    TOOL.PROJECT_ID,
                    "--mission-id",
                    MISSION_ID,
                    "--admission-decision-id",
                    DECISION_ID,
                    "--admission-decision-digest",
                    DECISION_DIGEST,
                    "--source-commit",
                    RELEASE_SHA,
                    "--expected-prestate-sha256",
                    "1" * 64,
                    "--format",
                    "json",
                ]
            )
        self.assertEqual(exit_code, 0)
        payload = json.loads(stream.getvalue())
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["verb"], "write-canonical-result")
        self.assertEqual(payload["data"], expected.to_payload())
        readback.assert_called_once()
        call = readback.call_args
        self.assertEqual(call.args, ("C:/readback/latest.json",))
        self.assertEqual(call.kwargs["project_id"], TOOL.PROJECT_ID)
        self.assertEqual(call.kwargs["mission_id"], MISSION_ID)
        self.assertEqual(call.kwargs["source_commit"], RELEASE_SHA)
        reference = call.kwargs["decision_ref"]
        self.assertEqual(reference.evidence_id, DECISION_ID)
        self.assertEqual(reference.revision, 1)
        self.assertEqual(reference.payload_sha256, DECISION_DIGEST)
        writer.assert_called_once_with(
            REPO_ROOT.resolve(),
            source_commit=RELEASE_SHA,
            expected_prestate_sha256="1" * 64,
            decision=store.decision,
        )

    def test_rebind_verifies_exact_inputs_and_calls_store_seam_once(self) -> None:
        store = _Store()
        target_snapshot = object()
        with tempfile.TemporaryDirectory() as directory:
            workspace_root = str(Path(directory, "workspace").resolve())
            request_path = Path(directory, "request.json")
            request_path.write_text(
                json.dumps(_request(workspace_root)), encoding="utf-8"
            )
            expected = TOOL.AdmittedResultRebindResult(
                mission_id=MISSION_ID,
                project_id=TOOL.PROJECT_ID,
                workspace_root=workspace_root,
                selected_release_sha=RELEASE_SHA,
                admission_decision_id=DECISION_ID,
                admission_decision_digest=DECISION_DIGEST,
                source_canonical_authority_digest=SOURCE_DIGEST,
                target_canonical_authority_digest=TARGET_DIGEST,
                predecessor_checkpoint_ref="checkpoint:test",
                project_commit=42,
                root_digest="e" * 64,
                transition_digest="f" * 64,
                idempotent=False,
            )
            store.rebind_admitted_result = unittest.mock.Mock(return_value=expected)
            stream = io.StringIO()
            with (
                patch.object(
                    TOOL, "_verify_selected_release", return_value=target_snapshot
                ) as verify_release,
                patch.object(TOOL, "_open_store", return_value=store) as open_store,
                redirect_stdout(stream),
            ):
                exit_code = TOOL.main(
                    [
                        "rebind-canonical-result",
                        "--request",
                        str(request_path),
                        "--workspace-root",
                        workspace_root,
                        "--project-id",
                        TOOL.PROJECT_ID,
                        "--mission-id",
                        MISSION_ID,
                        "--format",
                        "json",
                    ]
                )
        self.assertEqual(exit_code, 0)
        payload = json.loads(stream.getvalue())
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["data"], dict(expected.to_mapping()))
        verify_release.assert_called_once_with(REPO_ROOT, RELEASE_SHA, project_id=TOOL.PROJECT_ID)
        open_store.assert_called_once_with(workspace_root, TOOL.PROJECT_ID)
        self.assertEqual(len(store.read_refs), 1)
        reference = store.read_refs[0]
        store.rebind_admitted_result.assert_called_once_with(
            mission_id=MISSION_ID,
            admission_decision_ref=reference,
            source_canonical_authority_digest=SOURCE_DIGEST,
            target_canonical_snapshot=target_snapshot,
            selected_release_sha=RELEASE_SHA,
            dry_run=False,
        )

    def test_rebind_dry_run_uses_store_rollback_mode_and_reports_zero_effect(
        self,
    ) -> None:
        store = _Store()
        target_snapshot = object()
        with tempfile.TemporaryDirectory() as directory:
            workspace_root = str(Path(directory, "workspace").resolve())
            request_path = Path(directory, "request.json")
            request_path.write_text(
                json.dumps(_request(workspace_root)), encoding="utf-8"
            )
            expected = TOOL.AdmittedResultRebindResult(
                mission_id=MISSION_ID,
                project_id=TOOL.PROJECT_ID,
                workspace_root=workspace_root,
                selected_release_sha=RELEASE_SHA,
                admission_decision_id=DECISION_ID,
                admission_decision_digest=DECISION_DIGEST,
                source_canonical_authority_digest=SOURCE_DIGEST,
                target_canonical_authority_digest=TARGET_DIGEST,
                predecessor_checkpoint_ref="checkpoint:test",
                project_commit=42,
                root_digest="e" * 64,
                transition_digest="f" * 64,
                idempotent=False,
            )
            store.rebind_admitted_result = unittest.mock.Mock(return_value=expected)
            stream = io.StringIO()
            with (
                patch.object(
                    TOOL, "_verify_selected_release", return_value=target_snapshot
                ),
                patch.object(TOOL, "_open_store", return_value=store),
                redirect_stdout(stream),
            ):
                exit_code = TOOL.main(
                    [
                        "rebind-canonical-result",
                        "--request",
                        str(request_path),
                        "--workspace-root",
                        workspace_root,
                        "--project-id",
                        TOOL.PROJECT_ID,
                        "--mission-id",
                        MISSION_ID,
                        "--dry-run",
                        "--format",
                        "json",
                    ]
                )
        self.assertEqual(exit_code, 0)
        payload = json.loads(stream.getvalue())
        self.assertTrue(payload["data"]["dry_run"])
        self.assertEqual(payload["data"]["canonical_effect"], "none")
        self.assertEqual(payload["data"]["workspace_effect"], "none")
        store.rebind_admitted_result.assert_called_once()
        self.assertTrue(store.rebind_admitted_result.call_args.kwargs["dry_run"])

    def test_rebind_rejects_mismatched_command_binding_before_read_or_write(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            workspace_root = str(Path(directory, "workspace").resolve())
            request = _request(workspace_root)
            request["mission_id"] = "mission.rh.other"
            request_path = Path(directory, "request.json")
            request_path.write_text(json.dumps(request), encoding="utf-8")
            stream = io.StringIO()
            with (
                patch.object(TOOL, "_verify_selected_release") as verify_release,
                patch.object(TOOL, "_open_store") as open_store,
                redirect_stdout(stream),
            ):
                exit_code = TOOL.main(
                    [
                        "rebind-canonical-result",
                        "--request",
                        str(request_path),
                        "--workspace-root",
                        workspace_root,
                        "--project-id",
                        TOOL.PROJECT_ID,
                        "--mission-id",
                        MISSION_ID,
                        "--format",
                        "json",
                    ]
                )
        self.assertEqual(exit_code, 2)
        payload = json.loads(stream.getvalue())
        self.assertEqual(payload["status"], "error")
        self.assertEqual(payload["data"]["canonical_effect"], "none")
        verify_release.assert_not_called()
        open_store.assert_not_called()

    def test_selected_release_record_and_snapshot_are_both_verified(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / TOOL.RELEASE_RECORD_RELATIVE_PATH).write_text(
                json.dumps(
                    {
                        "schema_version": TOOL.RELEASE_RECORD_SCHEMA,
                        "release_sha": RELEASE_SHA,
                    }
                ),
                encoding="utf-8",
            )
            sentinel = object()
            loaded = SimpleNamespace(ok=True, value=sentinel)
            with (
                patch.object(TOOL, "CanonicalStateSnapshot", object),
                patch.object(
                    TOOL, "load_canonical_snapshot", return_value=loaded
                ) as load_snapshot,
                patch.object(
                    TOOL, "verify_snapshot_integrity", return_value=True
                ) as verify_snapshot,
            ):
                result = TOOL._verify_selected_release(root, RELEASE_SHA)
        self.assertIs(result, sentinel)
        load_snapshot.assert_called_once_with(root, source_commit=RELEASE_SHA, project_id=TOOL.PROJECT_ID)
        verify_snapshot.assert_called_once_with(sentinel)

    def test_inactive_fetch_reconstructs_exact_authorizing_chain_without_sqlite(
        self,
    ) -> None:
        payload, expected = _authorizing_fetch()
        payload["mission_reconstruction"]["selected_readback"].append(
            {
                "retrieval_handle": "evidence:unrelated@1",
                "readback_kind": "current_owner_document",
                "current_reference": {
                    "kind": "evidence",
                    "identity": "unrelated",
                    "revision": 1,
                    "payload_sha256": "7" * 64,
                },
                "document": {"unrelated": True},
            }
        )
        with tempfile.TemporaryDirectory() as directory:
            snapshot = Path(directory, "latest.json")
            snapshot.write_text(json.dumps(payload), encoding="utf-8")
            actual = TOOL._read_authorizing_decision_from_readback(
                str(snapshot),
                decision_ref=AdmissionEvidenceRef(
                    expected.evidence.evidence_id,
                    1,
                    expected.payload_digest,
                ),
                project_id=TOOL.PROJECT_ID,
                mission_id=MISSION_ID,
                source_commit=RELEASE_SHA,
            )
        self.assertEqual(actual, expected)

    def test_inactive_fetch_requires_original_objection_and_independent_admitter(self) -> None:
        def consume(payload, decision):
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory, "readback.json")
                path.write_text(json.dumps(payload), encoding="utf-8")
                return TOOL._read_authorizing_decision_from_readback(
                    str(path),
                    decision_ref=AdmissionEvidenceRef(
                        decision.evidence.evidence_id, 1, decision.payload_digest
                    ),
                    project_id=TOOL.PROJECT_ID, mission_id=MISSION_ID, source_commit=RELEASE_SHA,
                )

        payload, decision = _authorizing_fetch(prior_reviewer_thread="thread:original-review")
        self.assertEqual(consume(payload, decision), decision)
        selected = payload["mission_reconstruction"]["selected_readback"]
        selected[:] = [item for item in selected
                       if item["document"].get("subject", {}).get("disposition")
                       != ADMISSION_REVIEW_MATERIAL_OBJECTION]
        with self.assertRaises(TOOL.AdmissionToolError) as missing:
            consume(payload, decision)
        self.assertEqual(missing.exception.code, "admission_readback_invalid")

        payload, decision = _authorizing_fetch(prior_reviewer_thread="thread:admit")
        with self.assertRaises(TOOL.AdmissionToolError) as conflict:
            consume(payload, decision)
        self.assertEqual(conflict.exception.code, "admission_decision_invalid")

    def test_inactive_fetch_accepts_frozen_open_a1_after_owner_advances(
        self,
    ) -> None:
        payload, expected = _authorizing_fetch(
            candidate_readback_kind="open_candidate_a1_document"
        )
        with tempfile.TemporaryDirectory() as directory:
            snapshot = Path(directory, "latest.json")
            snapshot.write_text(json.dumps(payload), encoding="utf-8")
            actual = TOOL._read_authorizing_decision_from_readback(
                str(snapshot),
                decision_ref=AdmissionEvidenceRef(
                    expected.evidence.evidence_id,
                    1,
                    expected.payload_digest,
                ),
                project_id=TOOL.PROJECT_ID,
                mission_id=MISSION_ID,
                source_commit=RELEASE_SHA,
            )
        self.assertEqual(actual, expected)

    def test_readback_missing_chain_member_or_quiescence_has_no_route(self) -> None:
        payload, decision = _authorizing_fetch()
        selected = payload["mission_reconstruction"]["selected_readback"]
        payload["mission_reconstruction"]["selected_readback"] = [
            item
            for item in selected
            if item.get("current_reference", {}).get("identity")
            != decision.review_ref.evidence_id
        ]
        with tempfile.TemporaryDirectory() as directory:
            snapshot = Path(directory, "latest.json")
            snapshot.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(TOOL.AdmissionToolError) as missing:
                TOOL._read_authorizing_decision_from_readback(
                    str(snapshot),
                    decision_ref=AdmissionEvidenceRef(
                        decision.evidence.evidence_id,
                        1,
                        decision.payload_digest,
                    ),
                    project_id=TOOL.PROJECT_ID,
                    mission_id=MISSION_ID,
                    source_commit=RELEASE_SHA,
                )
            self.assertEqual(missing.exception.code, "admission_readback_invalid")

            payload, decision = _authorizing_fetch()
            payload["offline_transition"]["runtime_lock_present"] = True
            snapshot.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(TOOL.AdmissionToolError) as active:
                TOOL._read_authorizing_decision_from_readback(
                    str(snapshot),
                    decision_ref=AdmissionEvidenceRef(
                        decision.evidence.evidence_id,
                        1,
                        decision.payload_digest,
                    ),
                    project_id=TOOL.PROJECT_ID,
                    mission_id=MISSION_ID,
                    source_commit=RELEASE_SHA,
                )
            self.assertEqual(active.exception.code, "admission_readback_invalid")


if __name__ == "__main__":
    unittest.main()
