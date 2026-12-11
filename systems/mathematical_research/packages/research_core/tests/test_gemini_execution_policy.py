"""Unit tests for execution_policy v4 (Antigravity/Gemini & Role1 collaboration)."""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
for root in (PACKAGE_ROOT, REPO_ROOT):
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.mission_interface import MissionInterface  # noqa: E402
from research_core.mission_owner import (  # noqa: E402
    BSD_MISSION_PURPOSE,
    CURRENT_MISSION_PURPOSE,
    MissionOwnerError,
    SUPPORTED_EXECUTION_PROVIDERS,
    direct_mission_astra_successor,
    direct_mission_fence_successor,
    direct_mission_model_policy_successor,
    direct_mission_reauthorization_successor,
    direct_mission_scientific_context_successor,
    successor_mission_contract,
    validate_role1_collaboration,
)
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.scientific_target import BSD  # noqa: E402
from research_core.workspace_schema import IdentityKind, RevisionRef, TypedWorkspaceId  # noqa: E402
from research_core.workspace_store import WorkspaceStore  # noqa: E402


SPEC = importlib.util.spec_from_file_location(
    "rh_mission_gemini_policy_tool", REPO_ROOT / "scripts/tools/rh_mission.py"
)
assert SPEC is not None and SPEC.loader is not None
TOOL = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = TOOL
SPEC.loader.exec_module(TOOL)

RELEASE = "a" * 40
PROFILE_DIGEST = "f" * 64
OWNER_SCHEMA = "mathematical_research.mission_model_policy_transition_owner_request.v1"
TRANSITION_SCHEMA = "mathematical_research.mission_model_policy_transition.v1"

PAIRED_GEMINI_COLLAB = {
    "mode": "paired",
    "peer_provider": "antigravity",
    "peer_runtime": "agy_acp",
    "peer_model": "gemini-3.5-pro",
    "peer_reasoning_effort": "high",
    "max_rounds": 3,
    "on_peer_unavailable": "pause_role1",
}

PAIRED_CODEX_COLLAB = {
    "mode": "paired",
    "peer_provider": "openai",
    "peer_runtime": "codex",
    "peer_model": "gpt-6.2-astra",
    "peer_reasoning_effort": "ultra",
    "max_rounds": 2,
    "on_peer_unavailable": "degrade_to_solo_with_notice",
}


def _mission_record(
    *,
    project_id: str = "project.riemann_hypothesis",
    execution_policy_selection: dict | None = None,
) -> dict:
    contract = deep_thaw(
        successor_mission_contract(
            project_id=project_id,
            execution_policy_selection=execution_policy_selection,
        )
    )
    return {
        "mission_id": "mission.example.bsd.fixture1" if project_id == BSD.project_id else "mission.rh",
        "revision": 2,
        "project_id": project_id,
        "coordination_epoch": "epoch.test",
        "authorization_id": "authorization.test",
        "control_revision": 3,
        "lifecycle": "active",
        "fence_reason": None,
        "fenced_at": None,
        "autonomous": True,
        "effective": True,
        "strategy_ids": ["strategy.test"],
        "scientific_context_id": "science.test",
        **contract,
    }


def _v3_openai_profile_read(root: Path, *, with_peer: bool = True) -> dict:
    host = root / "systems/workstation_control/services/rh-mission-host"
    catalog_rel = "systems/workstation_control/services/rh-mission-host/assets/codex-model-catalog.0.153.4.json"
    profile: dict = {
        "schema_version": "workstation_control.rh_model_runtime_profile.v3",
        "provider": "openai",
        "runtime": "codex",
        "model": "gpt-6.2-astra",
        "reasoning_effort": "ultra",
        "helper_reasoning_effort": "ultra",
        "native_cli_version": "0.153.4",
        "catalog_relative_path": catalog_rel,
        "catalog_sha256": "e" * 64,
    }
    if with_peer:
        profile["peer_runtime"] = {
            "provider": "antigravity",
            "runtime": "agy_acp",
            "model": "gemini-3.5-pro",
            "reasoning_effort": "high",
            "native_cli_version": "0.4.2",
            "agy_cli_relative_path": "systems/workstation_control/services/rh-mission-host/runtime/agy",
            "agy_cli_sha256": "c" * 64,
        }
    return {
        "schema_version": "workstation_control.rh_model_runtime_profile_read.v1",
        "release_root": str(root),
        "release_sha": RELEASE,
        "profile_path": str(host / "assets/model-runtime-profile.v3.json"),
        "profile_sha256": PROFILE_DIGEST,
        "profile": profile,
        "catalog": {"path": str(root / catalog_rel), "sha256": "e" * 64},
        "native_runtime": {
            "cli_path": str(host / "runtime/codex"),
            "version": "0.153.4",
            "receipt_path": str(host / "runtime/runtime-identity.json"),
            "receipt_sha256": "d" * 64,
        },
        "scope": "immutable_release_inputs_and_runtime_receipt_not_model_acceptance",
    }


def _v3_antigravity_profile_read(
    root: Path, *, include_null_catalog: bool = True, with_peer: bool = False
) -> dict:
    host = root / "systems/workstation_control/services/rh-mission-host"
    agy_rel = "systems/workstation_control/services/rh-mission-host/runtime/agy"
    profile: dict = {
        "schema_version": "workstation_control.rh_model_runtime_profile.v3",
        "provider": "antigravity",
        "runtime": "agy_acp",
        "model": "gemini-3.5-pro",
        "reasoning_effort": "high",
        "helper_reasoning_effort": "medium",
        "native_cli_version": "0.4.2",
        "agy_cli_relative_path": agy_rel,
        "agy_cli_sha256": "c" * 64,
    }
    if with_peer:
        profile["peer_runtime"] = {
            "provider": "openai",
            "runtime": "codex",
            "model": "gpt-6.2-astra",
            "reasoning_effort": "ultra",
            "native_cli_version": "0.153.4",
            "catalog_relative_path": "systems/workstation_control/services/rh-mission-host/assets/codex-model-catalog.0.153.4.json",
            "catalog_sha256": "e" * 64,
        }
    envelope: dict = {
        "schema_version": "workstation_control.rh_model_runtime_profile_read.v1",
        "release_root": str(root),
        "release_sha": RELEASE,
        "profile_path": str(host / "assets/model-runtime-profile.v3.json"),
        "profile_sha256": PROFILE_DIGEST,
        "profile": profile,
        "native_runtime": {
            "cli_path": str(root / agy_rel),
            "version": "0.4.2",
            "receipt_path": str(host / "runtime/runtime-identity.json"),
            "receipt_sha256": "d" * 64,
        },
        "scope": "immutable_release_inputs_and_runtime_receipt_not_model_acceptance",
    }
    if include_null_catalog:
        envelope["catalog"] = None
    return envelope


class ExecutionPolicyV4ContractTests(unittest.TestCase):
    def test_supported_execution_providers_registry_is_closed_and_read_only(self) -> None:
        self.assertEqual(dict(SUPPORTED_EXECUTION_PROVIDERS), {"openai": "codex", "antigravity": "agy_acp"})
        with self.assertRaises(TypeError):
            SUPPORTED_EXECUTION_PROVIDERS["other"] = "runtime"  # type: ignore[index]

    def test_v4_standalone_antigravity_contract_for_rh_and_bsd_charters(self) -> None:
        for project_id, expected_purpose in (
            ("project.riemann_hypothesis", CURRENT_MISSION_PURPOSE),
            (BSD.project_id, BSD_MISSION_PURPOSE),
        ):
            with self.subTest(project_id=project_id):
                contract = successor_mission_contract(
                    project_id=project_id,
                    execution_policy_selection={
                        "provider": "antigravity",
                        "model": "gemini-3.5-pro",
                        "reasoning_effort": "high",
                    },
                )
                self.assertEqual(deep_thaw(contract["purpose"]), deep_thaw(expected_purpose))
                policy = contract["execution_policy"]
                self.assertEqual(policy["schema_version"], 4)
                self.assertEqual(policy["provider"], "antigravity")
                self.assertEqual(policy["runtime"], "agy_acp")
                self.assertEqual(policy["model"], "gemini-3.5-pro")
                self.assertEqual(policy["reasoning_effort"], "high")
                self.assertEqual(policy["helper_reasoning_effort"], "high")
                self.assertEqual(deep_thaw(policy["role1_collaboration"]), {"mode": "solo"})
                self.assertFalse(policy["model_fallback"])
                self.assertFalse(policy["automatic_installation"])
                self.assertEqual(successor_mission_contract(contract, project_id=project_id), contract)

    def test_v4_openai_and_antigravity_with_paired_role1_collaboration(self) -> None:
        openai_paired = successor_mission_contract(
            project_id=BSD.project_id,
            execution_policy_selection={
                "provider": "openai",
                "runtime": "codex",
                "model": "gpt-6.2-astra",
                "reasoning_effort": "ultra",
                "helper_reasoning_effort": "max",
                "role1_collaboration": PAIRED_GEMINI_COLLAB,
            },
        )
        policy = openai_paired["execution_policy"]
        self.assertEqual(policy["schema_version"], 4)
        self.assertEqual(policy["provider"], "openai")
        self.assertEqual(policy["runtime"], "codex")
        self.assertEqual(policy["helper_reasoning_effort"], "max")
        self.assertEqual(deep_thaw(policy["role1_collaboration"]), PAIRED_GEMINI_COLLAB)
        self.assertEqual(successor_mission_contract(openai_paired, project_id=BSD.project_id), openai_paired)

        gemini_paired = successor_mission_contract(
            project_id="project.riemann_hypothesis",
            execution_policy_selection={
                "provider": "antigravity",
                "model": "gemini-3.5-pro",
                "reasoning_effort": "high",
                "helper_reasoning_effort": "medium",
                "role1_collaboration": PAIRED_CODEX_COLLAB,
            },
        )
        self.assertEqual(deep_thaw(gemini_paired["execution_policy"]["role1_collaboration"]), PAIRED_CODEX_COLLAB)
        self.assertEqual(successor_mission_contract(gemini_paired), gemini_paired)

    def test_cannot_override_execution_policy_while_validating_persisted_contract(self) -> None:
        persisted = successor_mission_contract()
        with self.assertRaises(MissionOwnerError) as caught:
            successor_mission_contract(
                persisted,
                execution_policy_selection={
                    "provider": "antigravity",
                    "model": "gemini-3.5-pro",
                    "reasoning_effort": "high",
                },
            )
        self.assertEqual(caught.exception.code, "successor_mission_contract_invalid")
        self.assertEqual(caught.exception.location, "execution_policy_selection")

    def test_invalid_provider_runtime_and_v2_v3_isolation(self) -> None:
        for selection in (
            {"provider": "unknown", "model": "m", "reasoning_effort": "high"},
            {"provider": "openai", "runtime": "agy_acp", "model": "m", "reasoning_effort": "ultra"},
            {"provider": "antigravity", "runtime": "codex", "model": "m", "reasoning_effort": "high"},
            {"provider": "antigravity", "model": "m"},
            {"provider": "antigravity", "model": "m", "reasoning_effort": "high", "extra": 1},
            {"provider": "antigravity", "runtime": None, "model": "m", "reasoning_effort": "high"},
        ):
            with self.subTest(selection=selection), self.assertRaises(MissionOwnerError):
                successor_mission_contract(execution_policy_selection=selection)

        v4 = deep_thaw(
            successor_mission_contract(
                execution_policy_selection={
                    "provider": "antigravity",
                    "model": "gemini-3.5-pro",
                    "reasoning_effort": "high",
                }
            )
        )
        for field, value in (
            ("provider", "other"),
            ("runtime", "codex"),
            ("schema_version", 5),
            ("schema_version", True),
            ("model_fallback", True),
        ):
            bad = copy.deepcopy(v4)
            bad["execution_policy"][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(MissionOwnerError):
                successor_mission_contract(bad)

        # Persisted v2 and v3 remain strictly openai with no runtime or role1_collaboration.
        for version in (2, 3):
            legacy = deep_thaw(successor_mission_contract())
            legacy["execution_policy"]["schema_version"] = version
            if version == 3:
                legacy["execution_policy"]["helper_reasoning_effort"] = "ultra"
            for mutation in (
                {"provider": "antigravity"},
                {"runtime": "codex"},
                {"role1_collaboration": {"mode": "solo"}},
            ):
                bad = copy.deepcopy(legacy)
                bad["execution_policy"].update(mutation)
                with self.subTest(version=version, mutation=mutation), self.assertRaises(MissionOwnerError):
                    successor_mission_contract(bad)

    def test_validate_role1_collaboration_rules(self) -> None:
        self.assertEqual(validate_role1_collaboration({"mode": "solo"}, "loc"), {"mode": "solo"})
        for rounds in (1, 6):
            valid = {**PAIRED_GEMINI_COLLAB, "max_rounds": rounds}
            self.assertEqual(validate_role1_collaboration(valid, "loc"), valid)

        invalid_cases = [
            None,
            [],
            "solo",
            {},
            {"mode": "dual"},
            {"mode": "solo", "max_rounds": 1},
            {"mode": "solo", "peer_provider": "antigravity"},
            {"mode": "paired"},
            {**PAIRED_GEMINI_COLLAB, "extra": True},
            {k: v for k, v in PAIRED_GEMINI_COLLAB.items() if k != "on_peer_unavailable"},
            {**PAIRED_GEMINI_COLLAB, "peer_provider": "unknown"},
            {**PAIRED_GEMINI_COLLAB, "peer_runtime": "codex"},
            {**PAIRED_GEMINI_COLLAB, "peer_model": ""},
            {**PAIRED_GEMINI_COLLAB, "peer_model": " padded"},
            {**PAIRED_GEMINI_COLLAB, "peer_reasoning_effort": "bad\nline"},
            {**PAIRED_GEMINI_COLLAB, "max_rounds": 0},
            {**PAIRED_GEMINI_COLLAB, "max_rounds": -1},
            {**PAIRED_GEMINI_COLLAB, "max_rounds": 7},
            {**PAIRED_GEMINI_COLLAB, "max_rounds": True},
            {**PAIRED_GEMINI_COLLAB, "max_rounds": False},
            {**PAIRED_GEMINI_COLLAB, "max_rounds": 2.0},
            {**PAIRED_GEMINI_COLLAB, "max_rounds": "2"},
            {**PAIRED_GEMINI_COLLAB, "on_peer_unavailable": "ignore"},
            {**PAIRED_GEMINI_COLLAB, "on_peer_unavailable": None},
        ]
        for bad in invalid_cases:
            with self.subTest(bad=bad), self.assertRaises(MissionOwnerError):
                validate_role1_collaboration(bad, "test.role1_collaboration")

    def test_genesis_seed_validation_accepts_v4_and_preserves_historical_restrictions(self) -> None:
        bsd_seed = json.loads(
            (REPO_ROOT / TOOL.BSD_MISSION_SEED_RELATIVE_PATH).read_text(encoding="utf-8")
        )
        rh_seed = json.loads(
            (REPO_ROOT / TOOL.MISSION_SEED_RELATIVE_PATH).read_text(encoding="utf-8")
        )
        # Historical seeds remain valid untouched.
        WorkspaceStore.validate_direct_mission_genesis_seed(
            bsd_seed, project_id=BSD.project_id, mission_id=TOOL.BSD_MISSION_ID
        )
        WorkspaceStore.validate_direct_mission_genesis_seed(
            rh_seed, project_id=TOOL.DOT6_PROJECT_ID, mission_id=TOOL.DOT6_MISSION_ID
        )

        # v4 antigravity seed works for both BSD and RH.
        bsd_v4 = copy.deepcopy(bsd_seed)
        bsd_v4["mission"]["execution_policy"] = deep_thaw(
            successor_mission_contract(
                project_id=BSD.project_id,
                execution_policy_selection={
                    "provider": "antigravity",
                    "model": "gemini-3.5-pro",
                    "reasoning_effort": "high",
                },
            )["execution_policy"]
        )
        validated_bsd = WorkspaceStore.validate_direct_mission_genesis_seed(
            bsd_v4, project_id=BSD.project_id, mission_id=TOOL.BSD_MISSION_ID
        )
        self.assertEqual(validated_bsd["mission"]["execution_policy"]["schema_version"], 4)
        self.assertEqual(validated_bsd["mission"]["execution_policy"]["provider"], "antigravity")

        rh_v4 = copy.deepcopy(rh_seed)
        rh_v4["mission"]["execution_policy"] = deep_thaw(
            successor_mission_contract(
                project_id=TOOL.DOT6_PROJECT_ID,
                execution_policy_selection={
                    "provider": "antigravity",
                    "model": "gemini-3.5-pro",
                    "reasoning_effort": "high",
                    "role1_collaboration": PAIRED_CODEX_COLLAB,
                },
            )["execution_policy"]
        )
        validated_rh = WorkspaceStore.validate_direct_mission_genesis_seed(
            rh_v4, project_id=TOOL.DOT6_PROJECT_ID, mission_id=TOOL.DOT6_MISSION_ID
        )
        self.assertEqual(validated_rh["mission"]["execution_policy"]["schema_version"], 4)

        # Bare v2/v3 on historical RH genesis remains rejected.
        for bad_version in (2, 3):
            rh_bad = copy.deepcopy(rh_seed)
            rh_bad["mission"]["execution_policy"]["schema_version"] = bad_version
            if bad_version == 3:
                rh_bad["mission"]["execution_policy"]["helper_reasoning_effort"] = "ultra"
            with self.subTest(rh_bad_version=bad_version), self.assertRaises(ValueError):
                WorkspaceStore.validate_direct_mission_genesis_seed(
                    rh_bad, project_id=TOOL.DOT6_PROJECT_ID, mission_id=TOOL.DOT6_MISSION_ID
                )


class ExecutionPolicyV4TransitionTests(unittest.TestCase):
    def test_cross_provider_and_cross_runtime_migration_are_rejected_explicitly(self) -> None:
        openai_v3 = _mission_record(project_id=BSD.project_id)
        antigravity_v4 = _mission_record(
            project_id=BSD.project_id,
            execution_policy_selection={
                "provider": "antigravity",
                "model": "gemini-3.5-pro",
                "reasoning_effort": "high",
            },
        )
        with self.assertRaises(MissionOwnerError) as caught:
            direct_mission_model_policy_successor(
                openai_v3,
                target_selection={
                    "provider": "antigravity",
                    "model": "gemini-3.5-pro",
                    "reasoning_effort": "high",
                },
            )
        self.assertEqual(caught.exception.code, "mission_provider_migration_unsupported")
        self.assertEqual(caught.exception.location, "target_selection.provider")

        with self.assertRaises(MissionOwnerError) as caught:
            direct_mission_model_policy_successor(
                antigravity_v4,
                target_selection={
                    "provider": "openai",
                    "model": "gpt-6.2-astra",
                    "reasoning_effort": "ultra",
                },
            )
        self.assertEqual(caught.exception.code, "mission_provider_migration_unsupported")
        self.assertEqual(caught.exception.location, "target_selection.provider")

        for mission, bad_runtime in ((openai_v3, "agy_acp"), (antigravity_v4, "codex")):
            with self.subTest(bad_runtime=bad_runtime), self.assertRaises(MissionOwnerError) as caught:
                direct_mission_model_policy_successor(
                    mission,
                    target_selection={
                        "runtime": bad_runtime,
                        "model": "next-model",
                        "reasoning_effort": mission["execution_policy"]["reasoning_effort"],
                    },
                )
            self.assertEqual(caught.exception.code, "mission_provider_migration_unsupported")
            self.assertEqual(caught.exception.location, "target_selection.runtime")

        # Same provider passed in target_selection still fails closed key check.
        with self.assertRaises(MissionOwnerError) as caught:
            direct_mission_model_policy_successor(
                antigravity_v4,
                target_selection={
                    "provider": "antigravity",
                    "model": "gemini-3.5-pro-next",
                    "reasoning_effort": "high",
                },
            )
        self.assertEqual(caught.exception.code, "mission_contract_invalid")

    def test_role1_collaboration_toggles_and_noop_rejections(self) -> None:
        v3_mission = _mission_record(project_id=BSD.project_id)
        # v3 -> v4 solo with identical model/effort/helper is a format-only no-op.
        with self.assertRaisesRegex(MissionOwnerError, "different selection"):
            direct_mission_model_policy_successor(
                v3_mission,
                target_selection={
                    "model": "gpt-6.2-astra",
                    "reasoning_effort": "ultra",
                    "helper_reasoning_effort": "ultra",
                    "role1_collaboration": {"mode": "solo"},
                },
            )

        # v3 -> v4 paired succeeds without changing model/effort/helper.
        paired = deep_thaw(
            direct_mission_model_policy_successor(
                v3_mission,
                target_selection={
                    "model": "gpt-6.2-astra",
                    "reasoning_effort": "ultra",
                    "helper_reasoning_effort": "ultra",
                    "role1_collaboration": PAIRED_GEMINI_COLLAB,
                },
            )
        )
        self.assertEqual(paired["execution_policy"]["schema_version"], 4)
        self.assertEqual(paired["execution_policy"]["provider"], "openai")
        self.assertEqual(paired["execution_policy"]["runtime"], "codex")
        self.assertEqual(paired["execution_policy"]["role1_collaboration"], PAIRED_GEMINI_COLLAB)
        self.assertEqual(paired["control_revision"], v3_mission["control_revision"] + 1)

        # v4 paired -> identical v4 paired is a no-op.
        with self.assertRaisesRegex(MissionOwnerError, "different selection"):
            direct_mission_model_policy_successor(
                paired,
                target_selection={
                    "model": "gpt-6.2-astra",
                    "reasoning_effort": "ultra",
                    "helper_reasoning_effort": "ultra",
                    "role1_collaboration": copy.deepcopy(PAIRED_GEMINI_COLLAB),
                },
            )

        # v4 paired -> v4 solo succeeds.
        solo = deep_thaw(
            direct_mission_model_policy_successor(
                paired,
                target_selection={
                    "model": "gpt-6.2-astra",
                    "reasoning_effort": "ultra",
                    "helper_reasoning_effort": "ultra",
                    "role1_collaboration": {"mode": "solo"},
                },
            )
        )
        self.assertEqual(solo["execution_policy"]["schema_version"], 4)
        self.assertEqual(solo["execution_policy"]["runtime"], "codex")
        self.assertEqual(solo["execution_policy"]["role1_collaboration"], {"mode": "solo"})

        # v4 solo -> v4 paired succeeds again.
        re_paired = deep_thaw(
            direct_mission_model_policy_successor(
                solo,
                target_selection={
                    "model": "gpt-6.2-astra",
                    "reasoning_effort": "ultra",
                    "helper_reasoning_effort": "ultra",
                    "role1_collaboration": {**PAIRED_GEMINI_COLLAB, "max_rounds": 5},
                },
            )
        )
        self.assertEqual(re_paired["execution_policy"]["role1_collaboration"]["max_rounds"], 5)

        # Supplying role1_collaboration without helper_reasoning_effort is rejected.
        with self.assertRaises(MissionOwnerError):
            direct_mission_model_policy_successor(
                v3_mission,
                target_selection={
                    "model": "gpt-6.2-astra",
                    "reasoning_effort": "ultra",
                    "role1_collaboration": PAIRED_GEMINI_COLLAB,
                },
            )

    def test_v4_preserves_provider_runtime_and_collaboration_across_switches_and_lifecycle(self) -> None:
        mission = _mission_record(
            project_id=BSD.project_id,
            execution_policy_selection={
                "provider": "antigravity",
                "model": "gemini-3.5-pro",
                "reasoning_effort": "high",
                "helper_reasoning_effort": "medium",
                "role1_collaboration": PAIRED_CODEX_COLLAB,
            },
        )
        # 2-field same-provider model switch preserves v4 fields.
        two_field = deep_thaw(
            direct_mission_model_policy_successor(
                mission,
                target_selection={"model": "gemini-3.6-pro", "reasoning_effort": "high"},
            )
        )
        self.assertEqual(two_field["execution_policy"]["schema_version"], 4)
        self.assertEqual(two_field["execution_policy"]["provider"], "antigravity")
        self.assertEqual(two_field["execution_policy"]["runtime"], "agy_acp")
        self.assertEqual(two_field["execution_policy"]["helper_reasoning_effort"], "medium")
        self.assertEqual(two_field["execution_policy"]["role1_collaboration"], PAIRED_CODEX_COLLAB)

        # 3-field switch preserves v4 provider, runtime, and role1_collaboration.
        three_field = deep_thaw(
            direct_mission_model_policy_successor(
                two_field,
                target_selection={
                    "model": "gemini-3.6-pro",
                    "reasoning_effort": "max",
                    "helper_reasoning_effort": "high",
                },
            )
        )
        self.assertEqual(three_field["execution_policy"]["schema_version"], 4)
        self.assertEqual(three_field["execution_policy"]["provider"], "antigravity")
        self.assertEqual(three_field["execution_policy"]["runtime"], "agy_acp")
        self.assertEqual(three_field["execution_policy"]["reasoning_effort"], "max")
        self.assertEqual(three_field["execution_policy"]["helper_reasoning_effort"], "high")
        self.assertEqual(three_field["execution_policy"]["role1_collaboration"], PAIRED_CODEX_COLLAB)

        # Fence, reauthorization, and context binding preserve exact v4 policy.
        fenced = direct_mission_fence_successor(three_field, fenced_at="2026-12-06T12:00:00Z")
        reauthorized = direct_mission_reauthorization_successor(fenced)
        bound = direct_mission_scientific_context_successor(reauthorized, context_id="science.next")
        for successor in (fenced, reauthorized, bound):
            self.assertEqual(deep_thaw(successor["execution_policy"]), three_field["execution_policy"])

        # Historical Sol->Astra migration rejects v4.
        with self.assertRaises(MissionOwnerError):
            direct_mission_astra_successor(mission)

    def test_mission_interface_v3_transition_envelopes_include_collaboration_and_runtime(self) -> None:
        interface = object.__new__(MissionInterface)
        interface._mission_id = TOOL.BSD_MISSION_ID
        source_mission = _mission_record(project_id=BSD.project_id)
        target_sel = {
            "model": "gpt-6.2-astra",
            "reasoning_effort": "ultra",
            "helper_reasoning_effort": "ultra",
            "role1_collaboration": PAIRED_GEMINI_COLLAB,
        }
        target_mission = deep_thaw(
            direct_mission_model_policy_successor(source_mission, target_selection=target_sel)
        )
        identity = TypedWorkspaceId(IdentityKind.MISSION, TOOL.BSD_MISSION_ID)
        src_ref = RevisionRef(identity, 2)
        tgt_ref = RevisionRef(identity, 3)
        store = Mock(project_id=BSD.project_id)
        store.get_revision.side_effect = lambda ref: (
            SimpleNamespace(reference=src_ref, payload=source_mission, payload_digest="1" * 64)
            if ref == src_ref
            else SimpleNamespace(reference=tgt_ref, payload=target_mission, payload_digest="2" * 64)
        )
        outcome = SimpleNamespace(
            changed_heads=(tgt_ref,),
            command_id="cmd-v3",
            replayed=False,
            project_commit=12,
            root_digest="3" * 64,
            transition_digest="4" * 64,
            writer_epoch=5,
        )
        store.transition_mission_model_policy.return_value = outcome
        store.verify_mission_model_policy_transition.return_value = outcome
        interface._store = store

        args = {
            "expected_mission_revision": 2,
            "expected_mission_payload_sha256": "1" * 64,
            "expected_canonical_authority_digest": "5" * 64,
            "expected_store_cut": {
                "project_commit": 11,
                "current_root_digest": "6" * 64,
                "transition_head_digest": "7" * 64,
                "canonical_authority_digest": "5" * 64,
            },
            "target_selection": target_sel,
        }
        result = interface.transition_model_policy_from_owner(**args)
        self.assertEqual(
            result["schema_version"],
            "mathematical_research.mission_model_policy_transition_result.v3",
        )
        self.assertEqual(result["provider"], "openai")
        self.assertEqual(result["runtime"], "codex")
        self.assertEqual(result["source_selection"]["role1_collaboration"], {"mode": "solo"})
        self.assertEqual(result["target_selection"]["role1_collaboration"], PAIRED_GEMINI_COLLAB)

        verified = interface.verify_model_policy_transition_from_owner(**args)
        self.assertEqual(
            verified["schema_version"],
            "mathematical_research.mission_model_policy_transition_verification.v3",
        )
        self.assertEqual(verified["runtime"], "codex")
        self.assertTrue(verified["current_target_verified"])


class RhMissionGenesisAndProfileCliTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.workspace = self.root / TOOL.BSD_MISSION_ID
        self.request_path = self.root / "request.json"
        self.database = self.root / "workspace.sqlite3"
        self.database.touch()
        self.options = {
            "workspace_root": str(self.workspace),
            "project_id": BSD.project_id,
            "mission_id": TOOL.BSD_MISSION_ID,
            "format": "json",
        }

    def test_owner_genesis_supports_standalone_gemini_and_paired_openai_selections(self) -> None:
        fake_snapshot = SimpleNamespace(ok=True, value=object(), failure=None)
        fake_interface = SimpleNamespace(workspace_root=self.workspace, _store=object())

        gemini_selection = {
            "provider": "antigravity",
            "model": "gemini-3.5-pro",
            "reasoning_effort": "high",
            "helper_reasoning_effort": "medium",
        }
        paired_selection = {
            "provider": "openai",
            "runtime": "codex",
            "model": "gpt-6.2-astra",
            "reasoning_effort": "ultra",
            "helper_reasoning_effort": "ultra",
            "role1_collaboration": PAIRED_GEMINI_COLLAB,
        }

        for label, selection in (
            ("default", None),
            ("standalone_gemini", gemini_selection),
            ("paired_openai", paired_selection),
        ):
            with self.subTest(label=label):
                payload: dict = {
                    "schema_version": TOOL.MISSION_OWNER_GENESIS_REQUEST_SCHEMA_VERSION,
                    "mission_id": TOOL.BSD_MISSION_ID,
                    "workspace_root": str(self.workspace),
                    "source_commit": RELEASE,
                }
                if selection is not None:
                    payload["execution_policy_selection"] = selection
                self.request_path.write_text(json.dumps(payload), encoding="utf-8")
                with patch.object(TOOL, "_read_owner_release_commit", return_value=RELEASE), \
                     patch.object(TOOL, "load_canonical_snapshot", return_value=fake_snapshot), \
                     patch.object(TOOL.MissionInterface, "initialize_from_owner", return_value=fake_interface) as init, \
                     patch("research_core.native_store_readiness.read_native_index_readiness", return_value={"ok": True}):
                    result = TOOL._run_owner_genesis(SimpleNamespace(request=str(self.request_path)), self.options)
                self.assertEqual(result["status"], "initialized")
                init.assert_called_once()
                kwargs = init.call_args.kwargs
                policy = kwargs["genesis_seed"]["mission"]["execution_policy"]
                if selection is None:
                    self.assertEqual(kwargs["owner_command_id"], f"owner-genesis:{RELEASE}:{TOOL.BSD_MISSION_ID}")
                    self.assertEqual(policy["schema_version"], 3)
                    self.assertEqual(policy["provider"], "openai")
                else:
                    expected_digest = hashlib.sha256(canonical_json_bytes(selection)).hexdigest()[:16]
                    self.assertEqual(
                        kwargs["owner_command_id"],
                        f"owner-genesis:{RELEASE}:{TOOL.BSD_MISSION_ID}:{expected_digest}",
                    )
                    self.assertEqual(policy["schema_version"], 4)
                    self.assertEqual(policy["provider"], selection["provider"])
                    if label == "standalone_gemini":
                        self.assertEqual(policy["runtime"], "agy_acp")
                        self.assertEqual(policy["model"], "gemini-3.5-pro")
                        self.assertEqual(policy["helper_reasoning_effort"], "medium")
                        self.assertEqual(deep_thaw(policy["role1_collaboration"]), {"mode": "solo"})
                    else:
                        self.assertEqual(policy["runtime"], "codex")
                        self.assertEqual(deep_thaw(policy["role1_collaboration"]), PAIRED_GEMINI_COLLAB)

    def test_owner_genesis_rejects_invalid_execution_policy_selection(self) -> None:
        fake_snapshot = SimpleNamespace(ok=True, value=object(), failure=None)
        for bad_selection in (
            None,
            "antigravity",
            {"provider": "unknown", "model": "m", "reasoning_effort": "high"},
            {"provider": "antigravity", "runtime": "codex", "model": "m", "reasoning_effort": "high"},
            {"provider": "openai", "model": "gpt-6.2-astra", "reasoning_effort": "ultra", "role1_collaboration": {"mode": "paired"}},
        ):
            payload = {
                "schema_version": TOOL.MISSION_OWNER_GENESIS_REQUEST_SCHEMA_VERSION,
                "mission_id": TOOL.BSD_MISSION_ID,
                "workspace_root": str(self.workspace),
                "source_commit": RELEASE,
                "execution_policy_selection": bad_selection,
            }
            self.request_path.write_text(json.dumps(payload), encoding="utf-8")
            with self.subTest(bad_selection=bad_selection), \
                 patch.object(TOOL, "_read_owner_release_commit", return_value=RELEASE), \
                 patch.object(TOOL, "load_canonical_snapshot", return_value=fake_snapshot), \
                 patch.object(TOOL.MissionInterface, "initialize_from_owner") as init, \
                 self.assertRaises(ValueError):
                TOOL._run_owner_genesis(SimpleNamespace(request=str(self.request_path)), self.options)
            init.assert_not_called()

    def test_v3_profile_reader_supports_antigravity_and_paired_openai_and_rejects_defects(self) -> None:
        for profile_envelope in (
            _v3_openai_profile_read(REPO_ROOT, with_peer=True),
            _v3_openai_profile_read(REPO_ROOT, with_peer=False),
            _v3_antigravity_profile_read(REPO_ROOT, include_null_catalog=True, with_peer=False),
            _v3_antigravity_profile_read(REPO_ROOT, include_null_catalog=False, with_peer=True),
        ):
            completed = SimpleNamespace(returncode=0, stdout=json.dumps(profile_envelope).encode(), stderr=b"")
            with patch.object(TOOL, "_read_owner_release_commit", return_value=RELEASE), \
                 patch.object(TOOL.subprocess, "run", return_value=completed):
                self.assertEqual(TOOL._read_owner_model_profile(), profile_envelope)

        # v3 supports 'minimal' and 'persistent' efforts.
        minimal_agy = _v3_antigravity_profile_read(REPO_ROOT)
        minimal_agy["profile"]["helper_reasoning_effort"] = "minimal"
        completed = SimpleNamespace(returncode=0, stdout=json.dumps(minimal_agy).encode(), stderr=b"")
        with patch.object(TOOL, "_read_owner_release_commit", return_value=RELEASE), \
             patch.object(TOOL.subprocess, "run", return_value=completed):
            self.assertEqual(TOOL._read_owner_model_profile(), minimal_agy)

        persistent_openai = _v3_openai_profile_read(REPO_ROOT, with_peer=True)
        persistent_openai["profile"]["model"] = "gpt-6.3-astra"
        persistent_openai["profile"]["reasoning_effort"] = "persistent"
        persistent_openai["profile"]["helper_reasoning_effort"] = "persistent"
        completed = SimpleNamespace(returncode=0, stdout=json.dumps(persistent_openai).encode(), stderr=b"")
        with patch.object(TOOL, "_read_owner_release_commit", return_value=RELEASE), \
             patch.object(TOOL.subprocess, "run", return_value=completed):
            self.assertEqual(TOOL._read_owner_model_profile(), persistent_openai)

        # Defective v3 profiles are rejected.
        defective = []
        bad_runtime = _v3_antigravity_profile_read(REPO_ROOT)
        bad_runtime["profile"]["runtime"] = "codex"
        defective.append(bad_runtime)

        bad_cli_path = _v3_antigravity_profile_read(REPO_ROOT)
        bad_cli_path["native_runtime"]["cli_path"] = "/usr/bin/agy"
        defective.append(bad_cli_path)

        bad_catalog_on_agy = _v3_antigravity_profile_read(REPO_ROOT)
        bad_catalog_on_agy["catalog"] = {"path": "/tmp/x", "sha256": "e" * 64}
        defective.append(bad_catalog_on_agy)

        bad_rel = _v3_antigravity_profile_read(REPO_ROOT)
        bad_rel["profile"]["agy_cli_relative_path"] = "../outside/agy"
        defective.append(bad_rel)

        bad_peer_runtime = _v3_openai_profile_read(REPO_ROOT, with_peer=True)
        bad_peer_runtime["profile"]["peer_runtime"]["runtime"] = "codex"
        defective.append(bad_peer_runtime)

        bad_peer_effort = _v3_openai_profile_read(REPO_ROOT, with_peer=True)
        bad_peer_effort["profile"]["peer_runtime"]["reasoning_effort"] = "turbo"
        defective.append(bad_peer_effort)

        bad_profile_path = _v3_openai_profile_read(REPO_ROOT, with_peer=False)
        bad_profile_path["profile_path"] = str(
            REPO_ROOT / "systems/workstation_control/services/rh-mission-host/assets/model-runtime-profile.v2.json"
        )
        defective.append(bad_profile_path)

        with patch.object(TOOL, "_read_owner_release_commit", return_value=RELEASE):
            for idx, item in enumerate(defective):
                completed = SimpleNamespace(returncode=0, stdout=json.dumps(item).encode(), stderr=b"")
                with self.subTest(defect=idx), \
                     patch.object(TOOL.subprocess, "run", return_value=completed), \
                     self.assertRaises((ValueError, TOOL.MissionInterfaceError)):
                    TOOL._read_owner_model_profile()

    def test_owner_model_transition_with_v3_profile_collaboration_and_cross_provider_guard(self) -> None:
        physical = lambda path: {"device": path.stat().st_dev, "inode": path.stat().st_ino}
        cut = {
            "project_commit": 10,
            "current_root_digest": "b" * 64,
            "transition_head_digest": "c" * 64,
            "canonical_authority_digest": "d" * 64,
        }
        options = {
            "workspace_root": str(self.root),
            "project_id": BSD.project_id,
            "mission_id": TOOL.BSD_MISSION_ID,
            "format": "json",
        }

        def make_request(target_selection: dict, *, mode: str = "apply_or_verify") -> dict:
            return {
                "schema_version": OWNER_SCHEMA,
                "mode": mode,
                "target_release_sha": RELEASE,
                "runtime_lease": {
                    "path": "/run/fixture-runtime.lock",
                    "identity": [1, 2],
                    "sha256": "2" * 64,
                    "pid": 1234,
                    "start_ticks": 5678,
                    "uid": 997,
                },
                "transition_request": {
                    "schema": TRANSITION_SCHEMA,
                    "project_id": BSD.project_id,
                    "mission_id": TOOL.BSD_MISSION_ID,
                    "workspace_root": str(self.root),
                    "target_release_sha": RELEASE,
                    "workspace_identity": physical(self.root),
                    "database_identity": physical(self.database),
                    "expected_mission_revision": 4,
                    "expected_mission_payload_sha256": "1" * 64,
                    "expected_canonical_authority_digest": "d" * 64,
                    "expected_store_cut": cut,
                    "target_selection": target_selection,
                    "target_profile_sha256": PROFILE_DIGEST,
                },
            }

        def invoke(request: dict, *, profile: dict, source_policy: dict) -> tuple[dict, Mock, Mock]:
            self.request_path.write_text(json.dumps(request), encoding="utf-8")
            source = SimpleNamespace(payload={"execution_policy": source_policy}, payload_digest="1" * 64)
            store = SimpleNamespace(paths=object(), get_revision=Mock(return_value=source))
            lease = SimpleNamespace(uid=997, assert_held=Mock())
            interface = Mock()
            interface.validate_model_policy_transition_from_owner.return_value = {"status": "eligible", "writes": False}
            interface.transition_model_policy_from_owner.return_value = {"replayed": False, "command_id": "cmd"}
            interface.verify_model_policy_transition_from_owner.return_value = {
                "schema_version": "mathematical_research.mission_model_policy_transition_verification.v3",
                "status": "verified",
                "current_target_verified": True,
                "writes": False,
                "command_id": "cmd",
            }
            with patch.object(TOOL, "_read_owner_release_commit", return_value=RELEASE), \
                 patch.object(TOOL, "_read_owner_model_profile", return_value=profile), \
                 patch.object(TOOL, "_stopped_owner_store", return_value=(store, lease)) as stopped, \
                 patch.object(TOOL, "MissionInterface", return_value=interface), \
                 patch.object(TOOL, "EvidenceCAS", return_value=object()), \
                 patch.object(TOOL.os, "geteuid", return_value=997):
                result = dict(TOOL._run_owner_model_transition(SimpleNamespace(request=str(self.request_path)), options))
            return result, interface, stopped

        # 1. OpenAI v3 Mission -> v4 paired succeeds against v3 profile with matching peer_runtime.
        v3_openai_paired_profile = _v3_openai_profile_read(REPO_ROOT, with_peer=True)
        paired_target = {
            "model": "gpt-6.2-astra",
            "reasoning_effort": "ultra",
            "helper_reasoning_effort": "ultra",
            "role1_collaboration": PAIRED_GEMINI_COLLAB,
        }
        result, interface, _ = invoke(
            make_request(paired_target),
            profile=v3_openai_paired_profile,
            source_policy={"schema_version": 3, "provider": "openai", "model": "gpt-6.2-astra",
                           "reasoning_effort": "ultra", "helper_reasoning_effort": "ultra"},
        )
        self.assertTrue(result["current_target_verified"])
        interface.transition_model_policy_from_owner.assert_called_once()

        # 2. v4 paired OpenAI Mission -> v4 solo succeeds even without peer_runtime on profile.
        v3_openai_solo_profile = _v3_openai_profile_read(REPO_ROOT, with_peer=False)
        solo_target = {
            "model": "gpt-6.2-astra",
            "reasoning_effort": "ultra",
            "helper_reasoning_effort": "ultra",
            "role1_collaboration": {"mode": "solo"},
        }
        result, _, _ = invoke(
            make_request(solo_target),
            profile=v3_openai_solo_profile,
            source_policy={"schema_version": 4, "provider": "openai", "runtime": "codex",
                           "model": "gpt-6.2-astra", "reasoning_effort": "ultra",
                           "helper_reasoning_effort": "ultra", "role1_collaboration": PAIRED_GEMINI_COLLAB},
        )
        self.assertTrue(result["current_target_verified"])

        # 3. Antigravity v4 Mission -> same-provider Antigravity v3 profile succeeds.
        v3_agy_profile = _v3_antigravity_profile_read(REPO_ROOT)
        agy_target = {
            "model": "gemini-3.5-pro",
            "reasoning_effort": "high",
            "helper_reasoning_effort": "medium",
        }
        result, _, _ = invoke(
            make_request(agy_target, mode="validate"),
            profile=v3_agy_profile,
            source_policy={"schema_version": 4, "provider": "antigravity", "runtime": "agy_acp",
                           "model": "gemini-3.5-pro-old", "reasoning_effort": "high",
                           "helper_reasoning_effort": "high", "role1_collaboration": {"mode": "solo"}},
        )
        self.assertEqual(result["status"], "eligible")

        # 4. Cross-provider mismatch (openai source vs antigravity profile, and antigravity source vs openai profile).
        with self.assertRaisesRegex(ValueError, "cross-provider migration is unsupported"):
            invoke(
                make_request(agy_target, mode="validate"),
                profile=v3_agy_profile,
                source_policy={"schema_version": 3, "provider": "openai", "model": "gpt-6.2-astra",
                               "reasoning_effort": "ultra", "helper_reasoning_effort": "ultra"},
            )
        with self.assertRaisesRegex(ValueError, "cross-provider migration is unsupported"):
            invoke(
                make_request(solo_target, mode="validate"),
                profile=v3_openai_solo_profile,
                source_policy={"schema_version": 4, "provider": "antigravity", "runtime": "agy_acp",
                               "model": "gemini-3.5-pro", "reasoning_effort": "high",
                               "helper_reasoning_effort": "high", "role1_collaboration": {"mode": "solo"}},
            )

        # 5. Paired collaboration against v2 profile (lacking peer_runtime) fails closed before opening store.
        v2_openai_profile = copy.deepcopy(v3_openai_solo_profile)
        v2_openai_profile["profile"]["schema_version"] = "workstation_control.rh_model_runtime_profile.v2"
        del v2_openai_profile["profile"]["runtime"]
        with self.assertRaisesRegex(ValueError, "v3 release profile with matching peer_runtime"):
            invoke(
                make_request(paired_target, mode="validate"),
                profile=v2_openai_profile,
                source_policy={"schema_version": 3, "provider": "openai", "model": "gpt-6.2-astra",
                               "reasoning_effort": "ultra", "helper_reasoning_effort": "ultra"},
            )

        # 6. Paired collaboration with mismatched peer model fails closed.
        mismatched_peer_target = {
            **paired_target,
            "role1_collaboration": {**PAIRED_GEMINI_COLLAB, "peer_model": "gemini-other"},
        }
        with self.assertRaisesRegex(ValueError, "exact installed release peer_runtime"):
            invoke(
                make_request(mismatched_peer_target, mode="validate"),
                profile=v3_openai_paired_profile,
                source_policy={"schema_version": 3, "provider": "openai", "model": "gpt-6.2-astra",
                               "reasoning_effort": "ultra", "helper_reasoning_effort": "ultra"},
            )

        # 7. 3-field switch on an already-paired v4 Mission fails closed when installed profile lacks matching peer_runtime.
        with self.assertRaisesRegex(ValueError, "preserves paired role1_collaboration"):
            invoke(
                make_request(
                    {"model": "gpt-6.2-astra", "reasoning_effort": "ultra", "helper_reasoning_effort": "ultra"},
                    mode="validate",
                ),
                profile=v3_openai_solo_profile,
                source_policy={"schema_version": 4, "provider": "openai", "runtime": "codex",
                               "model": "gpt-6.2-astra-old", "reasoning_effort": "ultra",
                               "helper_reasoning_effort": "ultra", "role1_collaboration": PAIRED_GEMINI_COLLAB},
            )


if __name__ == "__main__":
    unittest.main()
