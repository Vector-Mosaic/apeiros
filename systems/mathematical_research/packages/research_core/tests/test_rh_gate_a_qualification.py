from __future__ import annotations

import copy
import hashlib
import importlib.util
import io
import json
import socket
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


REPO_ROOT = Path(__file__).resolve().parents[5]
SCRIPT = REPO_ROOT / "scripts" / "tools" / "rh_gate_a_qualification.py"
SPEC = importlib.util.spec_from_file_location("rh_gate_a_qualification_tool", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
TOOL = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = TOOL
SPEC.loader.exec_module(TOOL)

from systems.mathematical_research.packages.research_core.tests.research_core_test_support import (  # noqa: E402
    mission_runtime_bootstrap_document,
)


def _sha(value: object) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _pristine_launch_seed() -> dict[str, object]:
    seed = mission_runtime_bootstrap_document()
    project_id = "project.rh"
    mission_id = "mission.1"
    coordination_epoch = "epoch.rh.gate-a.pristine"
    root_authorization_id = "authorization.rh.gate-a.root"
    child_authorization_id = "authorization.rh.gate-a.child"
    branch_id = "branch.rh.gate-a.orientation"
    strategy_id = "strategy.rh.gate-a.orientation"
    expiry = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
    execution_profile = {
        "provider_id": "codex_goal",
        "provider_profile": "native_subagent",
        "model_profile": "gpt-5.6-sol",
        "reasoning_effort": "ultra",
    }
    seed.update(
        {
            "project_id": project_id,
            "coordination_epoch": coordination_epoch,
            "evaluated_at": datetime.now(timezone.utc).isoformat(),
            "effective_authorization_id": child_authorization_id,
        }
    )
    root_authorization, child_authorization = seed["authorizations"]
    for authorization in (root_authorization, child_authorization):
        authorization.update(
            {
                "project_id": project_id,
                "coordination_epoch": coordination_epoch,
                "allowed_program_ids": [],
                "allowed_branch_ids": [branch_id],
                "allowed_execution_profiles": [execution_profile],
                "allowed_network_scopes": ["none"],
                "allow_no_program": True,
                "expires_at": expiry,
            }
        )
    root_authorization.update(
        {
            "authorization_id": root_authorization_id,
            "mode": "owner_root",
            "parent_authorization_id": None,
            "authority_source_ref": "owner.authorization.rh.gate-a.test",
        }
    )
    child_authorization.update(
        {
            "authorization_id": child_authorization_id,
            "mode": "restrictive_descendant",
            "parent_authorization_id": root_authorization_id,
            "authority_source_ref": None,
        }
    )
    mission = seed["missions"][0]
    mission.update(
        {
            "mission_id": mission_id,
            "project_id": project_id,
            "coordination_epoch": coordination_epoch,
            "authorization_id": child_authorization_id,
            "strategy_ids": [strategy_id],
        }
    )
    branch = seed["branches"][0]
    branch.update(
        {
            "branch_id": branch_id,
            "project_id": project_id,
            "coordination_epoch": coordination_epoch,
            "current_strategy_id": strategy_id,
            "current_disposition": "pause",
            "disposition_actor_kind": "autonomous_strategy_controller",
            "lifecycle": "dormant",
        }
    )
    capsule = {
        "decision_class": "no_unit",
        "attention_transition": "pause",
        "selected_action": "Orient before selecting mathematical work.",
        "selected_ready_unit": None,
        "exact_no_unit_reason": "Bootstrap intentionally selects no mathematical unit.",
        "concise_rationale": "The first Executive owns the first research judgment.",
        "evidence_basis": [],
        "branch_fingerprint_sha256": hashlib.sha256(
            b"pristine-gate-a-test-branch"
        ).hexdigest(),
        "eligibility_frontier": [
            {
                "unit_kind": "source_work",
                "exact_reference": "orientation.required.gate-a.test",
                "status": "blocked",
                "basis": "No unit is eligible before Mission orientation.",
            }
        ],
        "successor_mapping": None,
    }
    strategy = seed["strategies"][0]
    strategy.update(
        {
            "strategy_id": strategy_id,
            "mission_id": mission_id,
            "branch_id": branch_id,
            "is_current": True,
            "lifecycle": "dormant",
            "branch_revision": branch["revision"],
            "attention_state": "dormant",
            "decision_capsule": capsule,
            "decision_capsule_sha256": hashlib.sha256(
                TOOL.canonical_json_bytes(capsule)
            ).hexdigest(),
        }
    )
    for collection in (
        "contexts",
        "sessions",
        "candidates",
        "reservations",
        "holds",
        "attempt_references",
        "settlements",
    ):
        seed[collection] = []
    return seed


def _plan() -> dict[str, object]:
    return {
        "schema_version": TOOL.PLAN_SCHEMA_VERSION,
        "qualification_id": "gate-a-semantic-contract.test",
        "project_id": "project.rh",
        "mission_id": "mission.1",
        "seed_mission_bundle": _pristine_launch_seed(),
    }


def _copy_launch_profile(repo_root: Path) -> None:
    source = REPO_ROOT / TOOL.GATE_A_LAUNCH_PROFILE_RELATIVE_PATH
    target = repo_root / TOOL.GATE_A_LAUNCH_PROFILE_RELATIVE_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(source.read_bytes())


class _FakeMissionFacade:
    initialized = False

    @staticmethod
    def capabilities():
        value = TOOL.deep_thaw(TOOL.project_operation_capabilities())
        value["owner_operations"] = {
            name: {"available": True, "effect": "read_only"}
            for name in TOOL._BOOTSTRAP_OWNER_OPERATIONS
        }
        value["owner_operations"]["initialize_disposable"]["effect"] = (
            "qualification_only_disposable_genesis"
        )
        return value

    @staticmethod
    def semantic_preview_schema():
        digest = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
        return {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "schema_version": {
                    "const": TOOL.MISSION_SEMANTIC_PREVIEW_SCHEMA_VERSION
                },
                "status": {"const": "validated"},
                "operation": {
                    "type": "string",
                    "enum": [
                        "record_strategy",
                        "record_context",
                        "interpret_material",
                        "checkpoint",
                    ],
                },
                "contract_sha256": {"const": TOOL.mission_operation_contract_sha256()},
                "would_effect": {"type": "string"},
                "semantic_request_sha256": digest,
                "owner_state_sha256": digest,
                "canonical_effect": {"const": "none"},
                "public_effect": {"const": "none"},
                "provider_effect": {"const": "none"},
            },
            "required": sorted(TOOL._PREVIEW_KEYS),
        }

    def execute_semantic_operation(self, request):
        raise AssertionError(f"software qualifier must not execute {request!r}")

    def preview_semantic_operation(self, request):
        raise AssertionError(f"software qualifier must not preview {request!r}")

    @classmethod
    def initialize_disposable(
        cls,
        workspace_root,
        *,
        project_id,
        mission_id,
        canonical_snapshot,
        mission_bundle,
        command_id,
    ):
        del canonical_snapshot, mission_bundle, command_id
        cls.initialized = True
        root = Path(workspace_root)
        root.mkdir(parents=True, exist_ok=False)
        return cls(root, project_id, mission_id)

    def __init__(self, root: Path, project_id: str, mission_id: str) -> None:
        self.root = root
        self.project_id = project_id
        self.mission_id = mission_id
        self.root_identity = hashlib.sha256(str(root).encode()).hexdigest()

    def mission_projection(self):
        profile = TOOL._load_gate_a_launch_profile(REPO_ROOT).document
        mission_profile = profile["mission"]
        authorization_profile = profile["authorization"]
        return {
            "schema_version": "mathematical_research.mission_projection.v1",
            "project_id": self.project_id,
            "mission": {
                "mission_id": self.mission_id,
                "lifecycle": mission_profile["lifecycle"],
                "effective": mission_profile["effective"],
                "autonomous": mission_profile["autonomous"],
                "fence_reason": mission_profile["fence_reason"],
                "fenced_at": mission_profile["fenced_at"],
            },
            "authorization": {
                "mode": authorization_profile["mode"],
                "allowed_network_scopes": authorization_profile[
                    "allowed_network_scopes"
                ],
                "allowed_execution_profiles": authorization_profile[
                    "allowed_execution_profiles"
                ],
            },
            "strategies": [
                {
                    "strategy_id": "strategy.theta.1",
                    "revision": 1,
                    "is_current": True,
                }
            ],
            "expected_state": {
                "project_commit": 1,
                "root_digest": "1" * 64,
                "canonical_authority_digest": "2" * 64,
                "executive_epoch_id": None,
                "executive_epoch_authority_sha256": None,
            },
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }

    def status(self):
        return {
            "schema_version": "mathematical_research.mission_status.v1",
            "store_integrity": {"status": "verified"},
            "mission": {
                "mission_id": self.mission_id,
                "effective": True,
                "fence_reason": "none",
            },
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }

    def current_epoch(self):
        return {
            "state": "not_opened",
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }

    def checkpoint_reference(self, *, kind, identity, revision=None):
        return {
            "schema_version": "mathematical_research.checkpoint_reference_read.v1",
            "reference": {
                "kind": kind,
                "owner": "fake_owner",
                "project_id": self.project_id,
                "root_identity": self.root_identity,
                "identity": identity,
                "revision": revision or 1,
                "digest_sha256": hashlib.sha256(
                    f"{kind}:{identity}:{revision}".encode()
                ).hexdigest(),
                "head_role": "current",
            },
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }


class RhGateASoftwareQualificationTests(unittest.TestCase):
    def setUp(self) -> None:
        _FakeMissionFacade.initialized = False

    def test_v2_plan_is_minimal_closed_and_v1_has_no_compatibility_lane(self) -> None:
        plan = _plan()
        validated = TOOL.validate_plan(plan)
        self.assertEqual(validated.digest_sha256, _sha(plan))
        self.assertFalse(hasattr(validated, "replicas"))

        legacy = copy.deepcopy(plan)
        legacy["schema_version"] = "mathematical_research.rh_gate_a_software_plan.v1"
        legacy["replicas"] = []
        with self.assertRaises(TOOL.QualificationFailure) as raised:
            TOOL.validate_plan(legacy)
        self.assertEqual(raised.exception.code, "qualification_plan_invalid")

        extra = copy.deepcopy(plan)
        extra["storage_operation_sequence"] = []
        with self.assertRaises(TOOL.QualificationFailure):
            TOOL.validate_plan(extra)

    def test_bootstrap_projection_postcondition_uses_the_validated_profile(
        self,
    ) -> None:
        profile = copy.deepcopy(TOOL._load_gate_a_launch_profile(REPO_ROOT).document)
        profile["mission"].update(
            {
                "lifecycle": "profile-lifecycle",
                "effective": False,
                "autonomous": False,
            }
        )
        profile["authorization"].update(
            {
                "mode": "profile-mode",
                "allowed_network_scopes": ["profile-network"],
                "allowed_execution_profiles": [
                    {
                        "provider_id": "profile-provider",
                        "provider_profile": "profile-provider-profile",
                        "model_profile": "profile-model",
                        "reasoning_effort": "profile-effort",
                    }
                ],
            }
        )
        projection = {
            "project_id": "project.rh",
            "mission": {
                "mission_id": "mission.1",
                **{
                    key: profile["mission"][key]
                    for key in (
                        "lifecycle",
                        "effective",
                        "autonomous",
                        "fence_reason",
                        "fenced_at",
                    )
                },
            },
            "authorization": {
                key: profile["authorization"][key]
                for key in (
                    "mode",
                    "allowed_network_scopes",
                    "allowed_execution_profiles",
                )
            },
        }

        TOOL._require_disposable_projection(
            projection,
            project_id="project.rh",
            mission_id="mission.1",
            launch_profile=TOOL.GateALaunchProfile(
                document=profile,
                source_sha256="0" * 64,
            ),
        )
        projection["authorization"]["mode"] = "drifted"
        with self.assertRaises(TOOL.QualificationFailure) as raised:
            TOOL._require_disposable_projection(
                projection,
                project_id="project.rh",
                mission_id="mission.1",
                launch_profile=TOOL.GateALaunchProfile(
                    document=profile,
                    source_sha256="0" * 64,
                ),
            )
        self.assertEqual(
            raised.exception.code, "qualification_projection_boundary_failed"
        )

    def test_run_qualifies_exact_contract_without_initializing_a_root(self) -> None:
        receipt = TOOL.run_software_qualification(
            TOOL.validate_plan(_plan()),
            facade_type=_FakeMissionFacade,
        )

        self.assertFalse(_FakeMissionFacade.initialized)
        self.assertEqual(receipt["status"], "qualified_semantic_contract_software_only")
        self.assertEqual(
            receipt["contract_sha256"], TOOL.mission_operation_contract_sha256()
        )
        self.assertEqual(receipt["schema_runtime"]["operation_count"], 6)
        self.assertEqual(receipt["schema_runtime"]["request_probe_count"], 7)
        self.assertEqual(receipt["schema_runtime"]["result_probe_count"], 6)
        self.assertEqual(
            receipt["schema_runtime"]["caller_mechanic_rejection_count"], 3
        )
        self.assertFalse(
            receipt["schema_runtime"]["readable_results_expose_encoded_mechanics"]
        )
        self.assertTrue(receipt["schema_runtime"]["retrieve_zero_match_is_valid"])
        self.assertEqual(
            receipt["cli_projection"]["verbs"],
            [
                "orient",
                "retrieve",
                "record-strategy",
                "record-context",
                "interpret-material",
                "checkpoint",
            ],
        )
        authority = receipt["cli_projection"]["authority_boundary"]
        self.assertEqual(authority["direct_mutation_rejection_count"], 4)
        self.assertTrue(authority["direct_mutation_requires_host_bridge"])
        self.assertTrue(authority["read_only_mutation_smuggling_rejected"])
        self.assertTrue(authority["host_bridge_missing_root_rejected"])
        self.assertEqual(
            authority["host_bridge_causal_binding_keys"],
            [
                "boundaryEventOrdinal",
                "callId",
                "qualificationId",
                "role",
                "rootThreadId",
                "rootTurnId",
            ],
        )
        self.assertEqual(receipt["mission_effects"]["workspace_root"], "none")
        self.assertEqual(receipt["mission_effects"]["provider"], "none")
        self.assertFalse(
            receipt["interface_dispatch"]["preview_contract"][
                "completed_record_identity"
            ]
        )
        self.assertNotIn("replicas", receipt)
        self.assertNotIn("canonical_before_sha256", receipt)
        self.assertTrue(
            {
                "gate_a_launch_profile",
                "mission_cli",
                "mission_interface",
                "mission_operation_contract",
                "software_qualifier",
            }.issubset(receipt["source_sha256"])
        )
        self.assertEqual(
            receipt["source_sha256"]["gate_a_launch_profile"],
            hashlib.sha256(
                (REPO_ROOT / TOOL.GATE_A_LAUNCH_PROFILE_RELATIVE_PATH).read_bytes()
            ).hexdigest(),
        )
        body = dict(receipt)
        claimed = body.pop("receipt_sha256")
        self.assertEqual(claimed, _sha(body))

    def test_phase1_rejects_future_revival_basis_before_any_facade_probe(self) -> None:
        document = _plan()
        capsule = document["seed_mission_bundle"]["strategies"][0]["decision_capsule"]
        capsule["evidence_basis"] = ["source.rh.gatea.9cd2.8151fa81eb9d40cb.revival"]
        document["seed_mission_bundle"]["strategies"][0]["decision_capsule_sha256"] = (
            hashlib.sha256(TOOL.canonical_json_bytes(capsule)).hexdigest()
        )
        self.assertTrue(
            TOOL.validate_mission_bundle(document["seed_mission_bundle"]).ok
        )

        class MustNotProbe(_FakeMissionFacade):
            @staticmethod
            def capabilities():
                raise AssertionError(
                    "facade must not be probed for an inadmissible seed"
                )

        with self.assertRaises(TOOL.QualificationFailure) as raised:
            TOOL.run_software_qualification(
                TOOL.validate_plan(document),
                facade_type=MustNotProbe,
                cli_loader=lambda _root: (_ for _ in ()).throw(AssertionError()),
            )
        self.assertEqual(raised.exception.code, "qualification_launch_seed_invalid")
        self.assertIn(
            "plan.seed_mission_bundle.strategies[0].decision_capsule.evidence_basis",
            str(raised.exception),
        )
        self.assertIn("must equal []", str(raised.exception))

    def test_direct_bootstrap_rejects_future_revival_basis_before_root_creation(
        self,
    ) -> None:
        document = _plan()
        capsule = document["seed_mission_bundle"]["strategies"][0]["decision_capsule"]
        capsule["evidence_basis"] = ["source.rh.gatea.0c2.future-revival"]
        document["seed_mission_bundle"]["strategies"][0]["decision_capsule_sha256"] = (
            hashlib.sha256(TOOL.canonical_json_bytes(capsule)).hexdigest()
        )
        with tempfile.TemporaryDirectory() as outside_raw:
            root = Path(outside_raw) / "goal-root"
            with self.assertRaises(TOOL.QualificationFailure) as raised:
                TOOL.bootstrap_goal_workspace(
                    TOOL.validate_plan(document),
                    workspace_root=root,
                    facade_type=_FakeMissionFacade,
                    canonical_loader=lambda _root: (_ for _ in ()).throw(
                        AssertionError("canonical state must not load")
                    ),
                )
            self.assertFalse(root.exists())
        self.assertEqual(raised.exception.code, "qualification_launch_seed_invalid")
        self.assertFalse(_FakeMissionFacade.initialized)

    def test_direct_bootstrap_rejects_profile_seed_drift_before_initializer(
        self,
    ) -> None:
        with (
            tempfile.TemporaryDirectory() as repo_raw,
            tempfile.TemporaryDirectory() as outside_raw,
        ):
            repo = Path(repo_raw)
            _copy_launch_profile(repo)
            profile_path = repo / TOOL.GATE_A_LAUNCH_PROFILE_RELATIVE_PATH
            profile = json.loads(profile_path.read_text(encoding="utf-8"))
            profile["mission"]["lifecycle"] = "dormant"
            profile_path.write_text(json.dumps(profile), encoding="utf-8")
            root = Path(outside_raw) / "goal-root"

            with self.assertRaises(TOOL.QualificationFailure) as raised:
                TOOL.bootstrap_goal_workspace(
                    TOOL.validate_plan(_plan()),
                    workspace_root=root,
                    repo_root=repo,
                    facade_type=_FakeMissionFacade,
                    canonical_loader=lambda _root: (_ for _ in ()).throw(
                        AssertionError("canonical state must not load")
                    ),
                )

            self.assertFalse(root.exists())
        self.assertEqual(raised.exception.code, "qualification_launch_seed_invalid")
        self.assertIn(
            "plan.seed_mission_bundle.missions[0].lifecycle", str(raised.exception)
        )
        self.assertFalse(_FakeMissionFacade.initialized)

    def test_interface_projection_or_method_drift_fails_before_cli_loading(
        self,
    ) -> None:
        class Drifted(_FakeMissionFacade):
            @staticmethod
            def capabilities():
                value = copy.deepcopy(_FakeMissionFacade.capabilities())
                value["contract_sha256"] = "0" * 64
                return value

        with self.assertRaises(TOOL.QualificationFailure) as raised:
            TOOL.run_software_qualification(
                TOOL.validate_plan(_plan()),
                facade_type=Drifted,
                cli_loader=lambda _root: (_ for _ in ()).throw(AssertionError()),
            )
        self.assertEqual(raised.exception.code, "qualification_projection_mismatch")

        class MissingPreview(_FakeMissionFacade):
            preview_semantic_operation = None

        with self.assertRaises(TOOL.QualificationFailure) as raised:
            TOOL.run_software_qualification(
                TOOL.validate_plan(_plan()),
                facade_type=MissingPreview,
                cli_loader=lambda _root: (_ for _ in ()).throw(AssertionError()),
            )
        self.assertEqual(
            raised.exception.code, "qualification_public_primitive_unavailable"
        )

        class PreviewInventsRecord(_FakeMissionFacade):
            @staticmethod
            def semantic_preview_schema():
                value = copy.deepcopy(_FakeMissionFacade.semantic_preview_schema())
                value["properties"]["record_handle"] = {"type": "string"}
                value["required"].append("record_handle")
                return value

        with self.assertRaises(TOOL.QualificationFailure) as raised:
            TOOL.run_software_qualification(
                TOOL.validate_plan(_plan()),
                facade_type=PreviewInventsRecord,
                cli_loader=lambda _root: (_ for _ in ()).throw(AssertionError()),
            )
        self.assertEqual(
            raised.exception.code, "qualification_preview_contract_invalid"
        )

    def test_cli_direct_mutation_guard_is_qualification_critical(self) -> None:
        module = TOOL._load_cli_module(REPO_ROOT)
        module._run_domain_command = lambda _arguments, _options: {}
        with self.assertRaises(TOOL.QualificationFailure) as raised:
            TOOL.run_software_qualification(
                TOOL.validate_plan(_plan()),
                facade_type=_FakeMissionFacade,
                cli_loader=lambda _root: module,
            )
        self.assertEqual(
            raised.exception.code,
            "qualification_cli_authority_boundary_invalid",
        )

    def test_capability_probe_denies_network_and_process_effects(self) -> None:
        class Networked(_FakeMissionFacade):
            @staticmethod
            def capabilities():
                socket.socket()
                return _FakeMissionFacade.capabilities()

        with self.assertRaises(TOOL.QualificationFailure) as raised:
            TOOL.run_software_qualification(
                TOOL.validate_plan(_plan()),
                facade_type=Networked,
            )
        self.assertEqual(
            raised.exception.code, "qualification_forbidden_runtime_effect"
        )

    def test_bootstrap_goal_preserves_v1_receipt_and_public_initializer(self) -> None:
        with (
            tempfile.TemporaryDirectory() as repo_raw,
            tempfile.TemporaryDirectory() as outside_raw,
        ):
            repo = Path(repo_raw)
            canonical = (
                repo
                / "systems"
                / "mathematical_research"
                / "projects"
                / "riemann_hypothesis"
                / "research_state.json"
            )
            canonical.parent.mkdir(parents=True)
            canonical.write_bytes(b'{"canonical":"unchanged"}')
            _copy_launch_profile(repo)
            workspace_root = Path(outside_raw) / "goal-root"
            receipt = TOOL.bootstrap_goal_workspace(
                TOOL.validate_plan(_plan()),
                workspace_root=workspace_root,
                repo_root=repo,
                facade_type=_FakeMissionFacade,
                canonical_loader=lambda _root: SimpleNamespace(ok=True, value=object()),
                mission_validator=lambda _seed: SimpleNamespace(
                    ok=True, value=object()
                ),
            )

        self.assertTrue(_FakeMissionFacade.initialized)
        self.assertEqual(
            receipt["schema_version"], TOOL.GOAL_BOOTSTRAP_RECEIPT_SCHEMA_VERSION
        )
        self.assertEqual(receipt["status"], "bootstrapped_not_qualified")
        self.assertEqual(receipt["initial_epoch_state"], "not_opened")
        self.assertEqual(
            receipt["workspace_disposition"],
            "disposable_retained_for_goal_behavior_qualification",
        )
        self.assertEqual(receipt["mission_effects"]["provider"], "none")
        self.assertEqual(
            receipt["canonical_before_sha256"], receipt["canonical_after_sha256"]
        )
        body = dict(receipt)
        claimed = body.pop("receipt_sha256")
        self.assertEqual(claimed, _sha(body))

    def test_bootstrap_requires_separate_owner_capabilities_before_seed(self) -> None:
        class MissingOwnerPrimitive(_FakeMissionFacade):
            @staticmethod
            def capabilities():
                value = copy.deepcopy(_FakeMissionFacade.capabilities())
                value["owner_operations"]["checkpoint_reference"]["available"] = False
                return value

        with tempfile.TemporaryDirectory() as outside_raw:
            with self.assertRaises(TOOL.QualificationFailure) as raised:
                TOOL.bootstrap_goal_workspace(
                    TOOL.validate_plan(_plan()),
                    workspace_root=Path(outside_raw) / "goal-root",
                    facade_type=MissingOwnerPrimitive,
                    canonical_loader=lambda _root: (_ for _ in ()).throw(
                        AssertionError("seed must not load")
                    ),
                )
        self.assertEqual(
            raised.exception.code, "qualification_public_primitive_unavailable"
        )
        self.assertFalse(_FakeMissionFacade.initialized)

    def test_bootstrap_rejects_a_root_inside_the_source_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as repo_raw:
            repo = Path(repo_raw)
            with self.assertRaises(TOOL.QualificationFailure) as raised:
                TOOL._validated_new_disposable_root(
                    repo / "inside-goal-root",
                    repo_root=repo,
                )
        self.assertEqual(raised.exception.code, "qualification_goal_root_invalid")

    def test_main_rejects_receipt_path_before_goal_bootstrap(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            parent = Path(temporary)
            plan_path = parent / "plan.json"
            plan_path.write_text(json.dumps(_plan()), encoding="utf-8")
            workspace_root = parent / "goal-root"
            receipt_path = parent / "outside-ignored-root.json"
            with (
                patch.object(
                    TOOL,
                    "bootstrap_goal_workspace",
                    side_effect=AssertionError("bootstrap must not run"),
                ),
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(
                    TOOL.main(
                        [
                            "bootstrap-goal",
                            "--plan",
                            str(plan_path.resolve()),
                            "--workspace-root",
                            str(workspace_root.resolve()),
                            "--receipt",
                            str(receipt_path.resolve()),
                            "--format",
                            "json",
                        ]
                    ),
                    1,
                )
            self.assertFalse(workspace_root.exists())
            self.assertFalse(receipt_path.exists())

    def test_old_storage_choreography_is_absent_from_new_qualifier(self) -> None:
        source = SCRIPT.read_text(encoding="utf-8")
        for removed in (
            "def _run_replica(",
            "REPLICA_COUNT",
            "assignment_base64",
            "output_base64",
            "ingest_native_evidence",
            "commit_context",
            "commit_strategy",
            "commit_checkpoint",
            "_run_fixed_cli_verifier",
        ):
            with self.subTest(removed=removed):
                self.assertNotIn(removed, source)

    def test_no_arg_usage_is_safe_and_proof_neutral(self) -> None:
        with redirect_stdout(io.StringIO()):
            self.assertEqual(TOOL.main([]), 0)
        usage = TOOL._usage_contract()
        self.assertIn("bootstrap-goal", {item["name"] for item in usage["verbs"]})
        self.assertFalse(
            usage["proof_boundary"]["passes_noncanonical_research_activation_gate"]
        )
        self.assertFalse(usage["proof_boundary"]["establishes_riemann_hypothesis"])
        self.assertEqual(usage["side_effects"]["provider_effect"], "none")
        self.assertFalse(usage["side_effects"]["run_writes_workspace"])
        self.assertFalse(usage["restrictions"]["legacy_replica_plan_accepted"])


if __name__ == "__main__":
    unittest.main()
