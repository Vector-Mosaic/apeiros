from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.mission_owner import (  # noqa: E402
    CURRENT_MISSION_PURPOSE,
    FINITE_EVIDENCE_MISSION_PURPOSE,
    LEGACY_MISSION_PURPOSE,
    MissionFenceReason,
    MissionOwnerError,
    direct_mission_astra_successor,
    direct_mission_fence_successor,
    direct_mission_model_policy_successor,
    direct_mission_purpose_successor,
    direct_mission_reauthorization_successor,
    direct_mission_scientific_context_successor,
    successor_mission_contract,
)
from research_core.research_model import deep_thaw  # noqa: E402


class MissionOwnerTests(unittest.TestCase):
    def test_contract_has_fixed_model_and_no_repository_research_ceiling(self) -> None:
        contract = deep_thaw(successor_mission_contract())

        self.assertEqual(contract["execution_policy"]["model"], "gpt-6-astra")
        self.assertEqual(contract["execution_policy"]["reasoning_effort"], "ultra")
        self.assertNotIn("schema_version", contract["execution_policy"])
        self.assertFalse(contract["execution_policy"]["model_fallback"])
        self.assertEqual(
            contract["execution_policy"]["baseline_capabilities"],
            ["rh_mission", "shell", "web_search", "native_delegation"],
        )
        serialized = repr(contract).lower()
        for forbidden in (
            "token_budget",
            "timeout_seconds",
            "max_attempts",
            "max_concurrent",
            "resource_ceiling",
        ):
            self.assertNotIn(forbidden, serialized)

    def test_purpose_revision_preserves_exact_history_and_other_mission_fields(self) -> None:
        seed = PACKAGE_ROOT.parents[1] / "contracts" / "rh_autonomous_mission_seed.v1.json"
        mission = json.loads(seed.read_text(encoding="utf-8"))["mission"]
        self.assertEqual(mission["purpose"], deep_thaw(CURRENT_MISSION_PURPOSE))
        self.assertEqual(mission["purpose"], deep_thaw(successor_mission_contract())["purpose"])
        self.assertIn("certified finite violation", mission["purpose"]["proof_standard"])
        self.assertNotIn("Continuation Checkpoint", mission["purpose"]["objective"])

        old = {**mission, "purpose": deep_thaw(LEGACY_MISSION_PURPOSE)}
        predecessor = {**mission, "purpose": deep_thaw(FINITE_EVIDENCE_MISSION_PURPOSE)}
        for original in (old, predecessor, mission):
            contract = {"purpose": original["purpose"], "execution_policy": original["execution_policy"]}
            self.assertEqual(deep_thaw(successor_mission_contract(contract)), contract)

        historical = deep_thaw(direct_mission_purpose_successor(old))
        self.assertEqual(historical, {**predecessor, "control_revision": old["control_revision"] + 1})
        revised = deep_thaw(direct_mission_purpose_successor(historical))
        self.assertEqual(revised, {**mission, "control_revision": historical["control_revision"] + 1})
        self.assertEqual(revised["purpose"], {
            **predecessor["purpose"],
            "objective": predecessor["purpose"]["objective"].replace(
                "Pursue a correct", "Aim to be the first to produce a correct", 1),
            "proof_standard": predecessor["purpose"]["proof_standard"].replace("novel, ", "", 1),
        })
        self.assertIn("Continuation Checkpoint", old["purpose"]["objective"])
        with self.assertRaisesRegex(MissionOwnerError, "already has"):
            direct_mission_purpose_successor(revised)
        with self.assertRaisesRegex(MissionOwnerError, "unfenced"):
            direct_mission_purpose_successor(direct_mission_fence_successor(old, fenced_at="2026-11-18T00:00:00Z"))
        for field in ("objective", "proof_standard", "non_goals"):
            mixed = {**old, "purpose": {**old["purpose"], field: mission["purpose"][field]}}
            with self.subTest(field=field), self.assertRaises(MissionOwnerError):
                direct_mission_purpose_successor(mixed)

        for before, other in ((predecessor, mission), (mission, predecessor)):
            mixed = {**before, "purpose": {**before["purpose"], "proof_standard": other["purpose"]["proof_standard"]}}
            with self.subTest(objective=before["purpose"]["objective"]), self.assertRaises(MissionOwnerError):
                direct_mission_purpose_successor(mixed)

    def test_selected_capabilities_are_exact_and_secretless(self) -> None:
        contract = successor_mission_contract(
            selected_capabilities={
                "local_roots": [
                    {
                        "kind": "skill",
                        "id": "proof-library",
                        "release_relative_path": "skills/proof-library",
                    }
                ],
                "mcp_servers": [
                    {"server_id": "arxiv", "enabled_tools": ["search", "read"]}
                ],
                "apps": [{"app_id": "wolfram", "enabled_tools": ["evaluate"]}],
                "browser": "isolated_ephemeral_unauthenticated",
            }
        )

        self.assertEqual(successor_mission_contract(contract), contract)
        self.assertTrue(contract["execution_policy"]["network"]["secretless"])
        self.assertFalse(
            contract["execution_policy"]["network"]["credential_inheritance"]
        )
        with self.assertRaises(MissionOwnerError):
            successor_mission_contract(
                selected_capabilities={
                    "local_roots": [],
                    "mcp_servers": [],
                    "apps": [],
                    "browser": "signed_in_personal_profile",
                }
            )

    def test_historical_contract_is_validated_without_rewriting_it(self) -> None:
        historical = deep_thaw(successor_mission_contract())
        historical["execution_policy"]["model"] = "gpt-5.6-sol"
        self.assertEqual(deep_thaw(successor_mission_contract(historical)), historical)
        for field, value in (
            ("model", "latest"),
            ("reasoning_effort", "high"),
            ("model_fallback", True),
            ("automatic_installation", True),
        ):
            with self.subTest(field=field):
                invalid = deep_thaw(historical)
                invalid["execution_policy"][field] = value
                with self.assertRaises(MissionOwnerError):
                    successor_mission_contract(invalid)

    def test_astra_successor_changes_only_model_and_control_revision(self) -> None:
        mission = {
            "mission_id": "mission.rh",
            "revision": 1,
            "project_id": "project.rh",
            "coordination_epoch": "epoch.rh",
            "authorization_id": "authorization.rh",
            "control_revision": 3,
            "lifecycle": "active",
            "fence_reason": None,
            "fenced_at": None,
            "autonomous": True,
            "effective": True,
            "strategy_ids": ["strategy.rh"],
            **deep_thaw(successor_mission_contract()),
        }
        mission["execution_policy"]["model"] = "gpt-5.6-sol"
        migrated = deep_thaw(direct_mission_astra_successor(mission))
        expected = deep_thaw(mission)
        expected["execution_policy"]["model"] = "gpt-6-astra"
        expected["control_revision"] += 1
        expected["scientific_context_id"] = None
        self.assertEqual(migrated, expected)
        self.assertEqual(mission["execution_policy"]["model"], "gpt-5.6-sol")
        with self.assertRaises(MissionOwnerError):
            direct_mission_astra_successor(migrated)
        with self.assertRaises(MissionOwnerError):
            direct_mission_astra_successor(
                direct_mission_fence_successor(mission, fenced_at="2026-09-04T12:00:00Z")
            )

    def test_fence_is_one_field_only_direct_successor(self) -> None:
        mission = {
            "mission_id": "mission.rh",
            "revision": 1,
            "project_id": "project.rh",
            "coordination_epoch": "epoch.rh",
            "authorization_id": "authorization.rh",
            "control_revision": 3,
            "lifecycle": "active",
            "fence_reason": None,
            "fenced_at": None,
            "autonomous": True,
            "effective": True,
            "strategy_ids": ["strategy.rh"],
            **deep_thaw(successor_mission_contract()),
        }

        fenced = deep_thaw(
            direct_mission_fence_successor(
                mission, fenced_at="2026-08-24T12:00:00+00:00"
            )
        )

        self.assertEqual(fenced["fence_reason"], MissionFenceReason.REVOKED.value)
        self.assertEqual(fenced["lifecycle"], "held")
        self.assertFalse(fenced["effective"])
        self.assertEqual(fenced["control_revision"], 4)
        self.assertEqual(fenced["purpose"], mission["purpose"])
        self.assertEqual(fenced["execution_policy"], mission["execution_policy"])
        self.assertIsNone(fenced["scientific_context_id"])
        self.assertNotIn("scientific_context_id", mission)

        historical = {**mission, "unresolved_decision_bundle_ceiling": 16}
        historical["execution_policy"] = {
            **historical["execution_policy"], "model": "gpt-5.6-sol"
        }
        historical_fence = direct_mission_fence_successor(
            historical, fenced_at="2026-08-24T12:00:00+00:00"
        )
        reauthorized = direct_mission_reauthorization_successor(historical_fence)
        migrated = direct_mission_astra_successor(reauthorized)
        for successor in (historical_fence, reauthorized, migrated):
            self.assertEqual(successor["unresolved_decision_bundle_ceiling"], 16)
            self.assertNotIn("unresolved_decision_bundle_ceiling", successor["execution_policy"])
            self.assertNotIn("unresolved_decision_bundle_ceiling", successor["purpose"])
        self.assertEqual(historical["execution_policy"]["model"], "gpt-5.6-sol")

        for derive, source in (
            (lambda value: direct_mission_fence_successor(value, fenced_at="2026-08-24T12:00:00Z"), historical),
            (direct_mission_reauthorization_successor, historical_fence),
            (direct_mission_astra_successor, reauthorized),
        ):
            with self.subTest(derive=derive.__name__), self.assertRaises(MissionOwnerError):
                derive({**source, "unrecognized_history": 16})


class ModelPolicySelectionTests(unittest.TestCase):
    @staticmethod
    def _mission():
        return {
            "mission_id": "mission.rh",
            "revision": 2,
            "project_id": "project.rh",
            "coordination_epoch": "epoch.rh",
            "authorization_id": "authorization.rh",
            "control_revision": 3,
            "lifecycle": "active",
            "fence_reason": None,
            "fenced_at": None,
            "autonomous": True,
            "effective": True,
            "strategy_ids": ["strategy.rh"],
            "scientific_context_id": "science.rh",
            **deep_thaw(successor_mission_contract()),
        }

    def test_v2_preserves_explicit_selection_without_catalog_or_default_rewrite(self):
        contract = deep_thaw(successor_mission_contract())
        contract["execution_policy"].update({
            "schema_version": 2, "model": "fixture-model-a", "reasoning_effort": "fixture-effort",
        })
        contract["execution_policy"]["selected_capabilities"]["mcp_servers"] = [
            {"server_id": "fixture-source", "enabled_tools": ["read"]}
        ]
        self.assertEqual(deep_thaw(successor_mission_contract(contract)), contract)
        default = deep_thaw(successor_mission_contract())["execution_policy"]
        self.assertNotIn("schema_version", default)
        self.assertEqual((default["model"], default["reasoning_effort"]), ("gpt-6-astra", "ultra"))

    def test_v2_still_requires_exact_provider_containment_and_closed_policy(self):
        contract = deep_thaw(successor_mission_contract())
        contract["execution_policy"].update({"schema_version": 2, "model": "fixture-model-a"})
        for field, value in (
            ("provider", "another-provider"), ("model_fallback", True),
            ("automatic_installation", True), ("new_selection_field", "unknown"),
            ("network", {**contract["execution_policy"]["network"], "secretless": False}),
            ("filesystem", {**contract["execution_policy"]["filesystem"], "release_access": "writable"}),
        ):
            with self.subTest(field=field), self.assertRaises(MissionOwnerError):
                invalid = deep_thaw(contract)
                invalid["execution_policy"][field] = value
                successor_mission_contract(invalid)
        for version in (None, True, 1, 2.0, "2", 3):
            with self.subTest(version=version), self.assertRaises(MissionOwnerError):
                invalid = deep_thaw(contract)
                invalid["execution_policy"]["schema_version"] = version
                successor_mission_contract(invalid)

    def test_selection_strings_are_exact_nonempty_and_control_free(self):
        for field in ("model", "reasoning_effort"):
            for value in (None, True, 2, [], {}, "", " ", " padded", "padded ",
                          "bad\tname", "bad\nname", "bad\x00name", "bad\x7fname", "bad\x80name", "bad\x9fname"):
                with self.subTest(field=field, value=value):
                    contract = deep_thaw(successor_mission_contract())
                    contract["execution_policy"].update({"schema_version": 2, field: value})
                    with self.assertRaises(MissionOwnerError):
                        successor_mission_contract(contract)
                    target = {"model": "fixture-model-a", "reasoning_effort": "ultra", field: value}
                    with self.assertRaises(MissionOwnerError):
                        direct_mission_model_policy_successor(self._mission(), target_selection=target)

    def test_model_switch_changes_only_version_model_and_control_revision(self):
        for source_model in ("gpt-5.6-sol", "gpt-6-astra"):
            with self.subTest(source_model=source_model):
                mission = self._mission()
                mission["execution_policy"]["model"] = source_model
                mission["unresolved_decision_bundle_ceiling"] = 16
                mission["execution_policy"]["selected_capabilities"]["mcp_servers"] = [
                    {"server_id": "fixture-source", "enabled_tools": ["read"]}
                ]
                before = deep_thaw(mission)
                selected = direct_mission_model_policy_successor(
                    mission, target_selection={"model": "fixture-model-a", "reasoning_effort": "ultra"}
                )
                expected = deep_thaw(before)
                expected["execution_policy"].update({"schema_version": 2, "model": "fixture-model-a"})
                expected["control_revision"] += 1
                self.assertEqual(deep_thaw(selected), expected)
                self.assertEqual(mission, before)
                self.assertEqual(deep_thaw(successor_mission_contract({
                    "purpose": selected["purpose"], "execution_policy": selected["execution_policy"],
                })), {"purpose": expected["purpose"], "execution_policy": expected["execution_policy"]})

    def test_switch_preserves_effort_and_rejects_unchanged_tuple_in_both_formats(self):
        for version in (None, 2):
            mission = self._mission()
            if version is not None:
                mission["execution_policy"]["schema_version"] = version
            with self.subTest(version=version):
                with self.assertRaisesRegex(MissionOwnerError, "different selection"):
                    direct_mission_model_policy_successor(mission, target_selection={
                        "model": "gpt-6-astra", "reasoning_effort": "ultra",
                    })
                with self.assertRaisesRegex(MissionOwnerError, "preserve.*reasoning effort"):
                    direct_mission_model_policy_successor(mission, target_selection={
                        "model": "fixture-model-a", "reasoning_effort": "high",
                    })
        mission = self._mission()
        mission["execution_policy"].update({"schema_version": 2, "reasoning_effort": "fixture-effort"})
        selected = direct_mission_model_policy_successor(mission, target_selection={
            "model": "fixture-model-a", "reasoning_effort": "fixture-effort",
        })
        self.assertEqual(selected["execution_policy"]["reasoning_effort"], "fixture-effort")

    def test_model_switch_normalizes_absent_context_without_inventing_a_binding(self):
        mission = self._mission()
        del mission["scientific_context_id"]
        before = deep_thaw(mission)
        selected = direct_mission_model_policy_successor(mission, target_selection={
            "model": "fixture-model-a", "reasoning_effort": "ultra",
        })
        expected = deep_thaw(before)
        expected["scientific_context_id"] = None
        expected["execution_policy"].update({"schema_version": 2, "model": "fixture-model-a"})
        expected["control_revision"] += 1
        self.assertEqual(deep_thaw(selected), expected)
        self.assertEqual(mission, before)
        self.assertNotIn("scientific_context_id", mission)
        self.assertIsNone(selected["scientific_context_id"])

    def test_switch_requires_exact_target_and_effective_unfenced_mission(self):
        target = {"model": "fixture-model-a", "reasoning_effort": "ultra"}
        for invalid in (None, [], {}, {"model": "fixture-model-a"},
                        {**target, "provider": "openai"}, {**target, "schema_version": 2}):
            with self.subTest(target=invalid), self.assertRaises(MissionOwnerError):
                direct_mission_model_policy_successor(self._mission(), target_selection=invalid)
        for field, value in (("lifecycle", "held"), ("effective", False), ("effective", 1),
                             ("fence_reason", "revoked"), ("fenced_at", "2026-11-10T00:00:00Z")):
            with self.subTest(field=field), self.assertRaises(MissionOwnerError):
                mission = self._mission()
                mission[field] = value
                direct_mission_model_policy_successor(mission, target_selection=target)

    def test_v2_lifecycle_preserves_policy_and_cannot_enter_historical_astra_migration(self):
        mission = self._mission()
        mission["execution_policy"].update({
            "schema_version": 2, "model": "gpt-5.6-sol", "reasoning_effort": "fixture-effort",
        })
        fenced = direct_mission_fence_successor(mission, fenced_at="2026-11-10T00:00:00Z")
        reauthorized = direct_mission_reauthorization_successor(fenced)
        self.assertEqual(deep_thaw(reauthorized["execution_policy"]), mission["execution_policy"])
        for effort in ("ultra", "fixture-effort"):
            with self.subTest(effort=effort), self.assertRaises(MissionOwnerError):
                source = deep_thaw(mission)
                source["execution_policy"]["reasoning_effort"] = effort
                direct_mission_astra_successor(source)

    def test_v3_preserves_explicit_root_and_helper_without_catalog_reinterpretation(self):
        contract = deep_thaw(successor_mission_contract())
        contract["execution_policy"].update(schema_version=3, model="fixture-model",
            reasoning_effort="fixture-root-effort", helper_reasoning_effort="fixture-helper-effort")
        self.assertEqual(deep_thaw(successor_mission_contract(contract)), contract)
        for invalid in (None, "", " padded", "bad\nname"):
            with self.subTest(helper=invalid), self.assertRaises(MissionOwnerError):
                wrong = deep_thaw(contract)
                wrong["execution_policy"]["helper_reasoning_effort"] = invalid
                successor_mission_contract(wrong)
        for version in (None, 2):
            with self.subTest(version=version), self.assertRaises(MissionOwnerError):
                wrong = deep_thaw(contract)
                if version is None:
                    del wrong["execution_policy"]["schema_version"]
                else:
                    wrong["execution_policy"]["schema_version"] = version
                successor_mission_contract(wrong)

    def test_explicit_reasoning_tuple_changes_only_selected_policy_and_control(self):
        for root_effort, helper_effort in (("ultra", "max"), ("max", "ultra"), ("max", "max")):
            with self.subTest(root=root_effort, helper=helper_effort):
                mission = self._mission()
                before = deep_thaw(mission)
                target = {"model": mission["execution_policy"]["model"],
                          "reasoning_effort": root_effort, "helper_reasoning_effort": helper_effort}
                selected = direct_mission_model_policy_successor(mission, target_selection=target)
                expected = deep_thaw(before)
                expected["execution_policy"].update(schema_version=3, **target)
                expected["control_revision"] += 1
                self.assertEqual(deep_thaw(selected), expected)
                self.assertEqual(mission, before)
                successor_mission_contract({"purpose": selected["purpose"],
                                            "execution_policy": selected["execution_policy"]})

    def test_explicit_reasoning_selection_rejects_format_only_and_injected_authority(self):
        target = {"model": "gpt-6-astra", "reasoning_effort": "ultra", "helper_reasoning_effort": "ultra"}
        for version in (None, 2, 3):
            mission = self._mission()
            if version is not None:
                mission["execution_policy"]["schema_version"] = version
            if version == 3:
                mission["execution_policy"]["helper_reasoning_effort"] = "ultra"
            with self.subTest(version=version), self.assertRaisesRegex(MissionOwnerError, "different selection"):
                direct_mission_model_policy_successor(mission, target_selection=target)
        for extra in ({"provider": "another"}, {"model_fallback": True}, {"schema_version": 3}):
            with self.subTest(extra=extra), self.assertRaises(MissionOwnerError):
                direct_mission_model_policy_successor(self._mission(), target_selection={**target,
                    "helper_reasoning_effort": "max", **extra})

    def test_model_only_switch_preserves_v3_helper_and_cannot_lower_root(self):
        mission = self._mission()
        mission["execution_policy"].update(schema_version=3, helper_reasoning_effort="max")
        selected = direct_mission_model_policy_successor(mission, target_selection={
            "model": "fixture-next-model", "reasoning_effort": "ultra"})
        expected = deep_thaw(mission)
        expected["execution_policy"]["model"] = "fixture-next-model"
        expected["control_revision"] += 1
        self.assertEqual(deep_thaw(selected), expected)
        with self.assertRaisesRegex(MissionOwnerError, "preserve.*reasoning effort"):
            direct_mission_model_policy_successor(mission, target_selection={
                "model": "fixture-next-model", "reasoning_effort": "medium"})
        fenced = direct_mission_fence_successor(mission, fenced_at="2026-11-10T00:00:00Z")
        reauthorized = direct_mission_reauthorization_successor(fenced)
        self.assertEqual(deep_thaw(reauthorized["execution_policy"]), mission["execution_policy"])


class ScientificContextMissionBindingTests(unittest.TestCase):
    @staticmethod
    def _mission():
        return {
            "mission_id": "mission.rh",
            "revision": 2,
            "project_id": "project.rh",
            "coordination_epoch": "epoch.rh",
            "authorization_id": "authorization.rh",
            "control_revision": 3,
            "lifecycle": "active",
            "fence_reason": None,
            "fenced_at": None,
            "autonomous": True,
            "effective": True,
            "strategy_ids": ["strategy.rh"],
            **deep_thaw(successor_mission_contract()),
        }

    def test_binding_changes_only_selected_relationship_and_control_revision(self):
        historical = self._mission()
        before = deep_thaw(historical)
        bound = deep_thaw(direct_mission_scientific_context_successor(
            historical, context_id="science.rh"
        ))
        expected = {**before, "scientific_context_id": "science.rh", "control_revision": 4}
        self.assertEqual(bound, expected)
        self.assertEqual(historical, before)
        self.assertNotIn("scientific_context_id", historical)

        rebound = deep_thaw(direct_mission_scientific_context_successor(
            bound, context_id="science.alternative"
        ))
        self.assertEqual(rebound, {
            **bound, "scientific_context_id": "science.alternative", "control_revision": 5
        })
        self.assertEqual(bound["scientific_context_id"], "science.rh")

    def test_all_lifecycle_successors_preserve_explicit_binding_and_null(self):
        for context_id in (None, "science.rh"):
            with self.subTest(context_id=context_id):
                mission = self._mission()
                mission["scientific_context_id"] = context_id
                mission["execution_policy"]["model"] = "gpt-5.6-sol"
                fenced = direct_mission_fence_successor(
                    mission, fenced_at="2026-09-14T12:00:00Z"
                )
                reauthorized = direct_mission_reauthorization_successor(fenced)
                migrated = direct_mission_astra_successor(reauthorized)
                for successor in (fenced, reauthorized, migrated):
                    self.assertIn("scientific_context_id", successor)
                    self.assertEqual(successor["scientific_context_id"], context_id)
                    self.assertEqual(successor["strategy_ids"], tuple(mission["strategy_ids"]))
                    self.assertEqual(deep_thaw(successor["purpose"]), mission["purpose"])

    def test_old_effect_reconstruction_is_explicit_and_does_not_rewrite_history(self):
        mission = self._mission()
        mission["execution_policy"]["model"] = "gpt-5.6-sol"
        historical_fence = direct_mission_fence_successor(
            mission, fenced_at="2026-09-14T12:00:00Z", preserve_historical_shape=True
        )
        historical_reauthorization = direct_mission_reauthorization_successor(
            historical_fence, preserve_historical_shape=True
        )
        historical_migration = direct_mission_astra_successor(
            historical_reauthorization, preserve_historical_shape=True
        )
        for retained in (mission, historical_fence, historical_reauthorization, historical_migration):
            self.assertNotIn("scientific_context_id", retained)
        for new_revision in (
            direct_mission_fence_successor(mission, fenced_at="2026-09-14T12:00:00Z"),
            direct_mission_reauthorization_successor(historical_fence),
            direct_mission_astra_successor(historical_reauthorization),
        ):
            self.assertIn("scientific_context_id", new_revision)
            self.assertIsNone(new_revision["scientific_context_id"])

    def test_binding_rejects_reference_revision_path_title_and_nontext_targets(self):
        for invalid in (
            None, "", "context:science.rh", "science.rh@2", "Context title",
            "science/rh", r"C:\science\rh", {"context_id": "science.rh"}, 1,
        ):
            with self.subTest(invalid=invalid), self.assertRaises(MissionOwnerError):
                direct_mission_scientific_context_successor(self._mission(), context_id=invalid)

    def test_new_shape_is_closed_and_invalid_stored_binding_is_not_ignored(self):
        for invalid in ("context:science.rh", "science.rh@2", 1, {}):
            with self.subTest(invalid=invalid), self.assertRaises(MissionOwnerError):
                direct_mission_fence_successor(
                    {**self._mission(), "scientific_context_id": invalid},
                    fenced_at="2026-09-14T12:00:00Z",
                )
        with self.assertRaises(MissionOwnerError):
            direct_mission_scientific_context_successor(
                {**self._mission(), "scientific_context_id": None, "science_title": "latest"},
                context_id="science.rh",
            )

    def test_owner_interface_pins_preimages_and_returns_original_result_on_replay(self):
        from research_core.mission_interface import MissionInterface
        from research_core.workspace_schema import IdentityKind, RevisionRef, TypedWorkspaceId

        interface = object.__new__(MissionInterface)
        interface._mission_id = "mission.rh"
        target_ref = RevisionRef(TypedWorkspaceId(IdentityKind.MISSION, "mission.rh"), 3)
        store = mock.Mock(project_id="project.rh")
        store.bind_mission_scientific_context.return_value = SimpleNamespace(
            changed_heads=(target_ref,), replayed=False, project_commit=7
        )
        store.get_revision.return_value = SimpleNamespace(
            reference=target_ref, payload_digest="d" * 64,
            payload={"scientific_context_id": "science.rh"},
        )
        interface._store = store
        arguments = {
            "expected_mission_revision": 2,
            "expected_mission_payload_sha256": "a" * 64,
            "expected_canonical_authority_digest": "b" * 64,
            "context_id": "science.rh",
            "expected_context_revision": 4,
            "expected_context_payload_sha256": "c" * 64,
        }
        with mock.patch.object(interface, "_writer_lease", return_value="writer"):
            first = interface.bind_scientific_context_from_owner(**arguments)
            first_command = store.bind_mission_scientific_context.call_args.kwargs
            store.bind_mission_scientific_context.return_value.replayed = True
            replay = interface.bind_scientific_context_from_owner(**arguments)
            replay_command = store.bind_mission_scientific_context.call_args.kwargs
        self.assertEqual(first_command, replay_command)
        self.assertEqual(first_command["context_id"], "science.rh")
        self.assertEqual(first_command["expected_context_revision"], 4)
        self.assertEqual(first_command["expected_context_payload_digest"], "c" * 64)
        self.assertEqual(first_command["expected_head_revision"], 2)
        self.assertEqual(first_command["expected_head_payload_digest"], "a" * 64)
        self.assertEqual(first_command["expected_canonical_authority_digest"], "b" * 64)
        self.assertEqual(replay, {**first, "idempotent": True})
        self.assertEqual(replay["target_mission_ref"], {"revision": 3, "payload_sha256": "d" * 64})
        self.assertEqual(replay["scientific_context_ref"]["revision"], 4)
        store.get_revision.assert_called_with(target_ref)
        store.get_head.assert_not_called()


if __name__ == "__main__":
    unittest.main()
