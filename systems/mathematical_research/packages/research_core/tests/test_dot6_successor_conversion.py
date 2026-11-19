from __future__ import annotations

import ast
import copy
import hashlib
import importlib
import inspect
import json
import os
import sqlite3
import sys
import time
import unittest
from dataclasses import fields, replace
from pathlib import Path
from unittest import mock


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

import research_core.dot6_successor_conversion as conversion_module  # noqa: E402
from research_core.mission_frontier import StrategyRevision  # noqa: E402
from research_core.mission_owner import LEGACY_MISSION_PURPOSE, successor_mission_contract  # noqa: E402


SOURCE_RELEASE = "a" * 40
TARGET_RELEASE = "b" * 40
REPO_ROOT = Path(__file__).resolve().parents[5]
REAL_DOT6_SEED_MISSION = json.loads(
    (
        REPO_ROOT
        / "systems/mathematical_research/contracts/"
        "rh_autonomous_mission_seed.v1.json"
    ).read_text(encoding="utf-8")
)["mission"]


def _digest(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def _payload_digest(payload: object) -> str:
    return hashlib.sha256(conversion_module.canonical_json_bytes(payload)).hexdigest()


def _ref(kind: str, object_id: str, revision: int) -> conversion_module.OwnerRevisionRef:
    return conversion_module.OwnerRevisionRef(
        kind,
        object_id,
        revision,
        _digest(f"{kind}:{object_id}:{revision}"),
    )


def _mission_payload() -> dict[str, object]:
    mission = copy.deepcopy(REAL_DOT6_SEED_MISSION)
    mission["purpose"] = conversion_module._thaw_json(LEGACY_MISSION_PURPOSE)
    return mission


def _source(*, reverse: bool = False) -> conversion_module.SuccessorSourceState:
    mission_payload = _mission_payload()
    mission_revision = int(mission_payload["revision"])
    refs = [
        conversion_module.OwnerRevisionRef(
            "mission",
            conversion_module.DOT6_MISSION_ID,
            mission_revision,
            _payload_digest(mission_payload),
        ),
        _ref("branch", conversion_module.DOT6_OBSOLETE_BRANCH_ID, 2),
        _ref("branch", "branch.substantive.retained", 1),
        _ref("strategy", conversion_module.DOT6_OBSOLETE_STRATEGY_ID, 4),
        _ref("context", "context.retained.1", 1),
        _ref("session", "session.retained.1", 1),
        _ref("candidate", "candidate.retained.1", 2),
        _ref("evidence", "evidence.retained.1", 3),
    ]
    return conversion_module.SuccessorSourceState(
        source_contract=conversion_module.DOT6_SOURCE_CONTRACT,
        source_release=SOURCE_RELEASE,
        project_id=conversion_module.DOT6_PROJECT_ID,
        mission_id=conversion_module.DOT6_MISSION_ID,
        source_root_digest=_digest("source-root"),
        owner_heads=tuple(reversed(refs)) if reverse else tuple(refs),
        occupied_strategy_ids=(conversion_module.DOT6_OBSOLETE_STRATEGY_ID,),
        mission_payload=mission_payload,
    )


def _target(
    source: conversion_module.SuccessorSourceState,
) -> conversion_module.SuccessorTargetSpec:
    heads = {item.identity: item for item in source.owner_heads}
    return conversion_module.SuccessorTargetSpec(
        target_release=TARGET_RELEASE,
        expected_source_digest=source.digest_sha256,
        obsolete_heads=(
            heads[("branch", conversion_module.DOT6_OBSOLETE_BRANCH_ID)],
            heads[("strategy", conversion_module.DOT6_OBSOLETE_STRATEGY_ID)],
        ),
    )


class Dot6SuccessorConversionTests(unittest.TestCase):
    def test_conversion_is_deterministic_order_independent_and_immutable(self) -> None:
        source = _source()
        reordered = _source(reverse=True)
        first = conversion_module.convert_dot6_successor(source, _target(source))
        second = conversion_module.convert_dot6_successor(reordered, _target(reordered))

        self.assertEqual(source.digest_sha256, reordered.digest_sha256)
        self.assertEqual(first.to_payload(), second.to_payload())
        with self.assertRaises(TypeError):
            first.projection["project_id"] = "changed"
        with self.assertRaises(TypeError):
            first.appended_revisions[0].payload["revision"] = 99

    def test_real_seed_gains_mission_contract_and_one_genuine_opening_strategy(
        self,
    ) -> None:
        source = _source()
        result = conversion_module.convert_dot6_successor(source, _target(source))

        self.assertEqual(
            [(item.kind, item.object_id) for item in result.appended_revisions],
            [
                ("mission", conversion_module.DOT6_MISSION_ID),
                ("strategy", conversion_module.DOT6_SUCCESSOR_STRATEGY_ID),
            ],
        )
        source_mission = source.body_payload()["mission_payload"]
        successor_mission = result.appended_revisions[0].to_payload()["payload"]
        for key, value in source_mission.items():
            if key not in {"revision", "strategy_ids"}:
                self.assertEqual(successor_mission[key], value)
        self.assertEqual(successor_mission["revision"], source_mission["revision"] + 1)
        self.assertEqual(
            successor_mission["strategy_ids"],
            [conversion_module.DOT6_SUCCESSOR_STRATEGY_ID],
        )
        expected_contract = conversion_module._thaw_json(successor_mission_contract())
        self.assertEqual(_payload_digest(source_mission["purpose"]),
                         "65c8f12a96ee9a30dac996daab89957e2b40189211647429fe18faea42595902")
        self.assertEqual(
            source_mission["execution_policy"],
            expected_contract["execution_policy"],
        )
        self.assertEqual(successor_mission["purpose"], source_mission["purpose"])
        self.assertEqual(
            successor_mission["execution_policy"],
            expected_contract["execution_policy"],
        )
        strategy = result.appended_revisions[1].to_payload()["payload"]
        self.assertEqual(
            strategy,
            {
                "schema_version": 1,
                "kind": "mission_strategy",
                "project_id": conversion_module.DOT6_PROJECT_ID,
                "strategy_id": conversion_module.DOT6_SUCCESSOR_STRATEGY_ID,
                "mission_id": conversion_module.DOT6_MISSION_ID,
                "mission_continuation": "continue",
                "integrated_comparison": (
                    conversion_module.NEUTRAL_STRATEGY_INTEGRATED_COMPARISON
                ),
                "causal_inputs": [],
                "serious_opportunities": [],
                "selected_bets": [
                    {
                        "bet": conversion_module.OPENING_SMOKE_SELECTED_BET,
                        "discriminator": (
                            conversion_module.OPENING_SMOKE_DISCRIMINATOR
                        ),
                        "owner_refs": [],
                    }
                ],
                "attention_actions": [],
                "context_treatment": [],
                "creativity_treatment": [],
                "reconsideration_conditions": [
                    {
                        "condition": conversion_module.OPENING_RESEARCH_HANDOFF_CONDITION,
                        "owner_refs": [],
                    }
                ],
                "reversal_conditions": [],
                "revival_conditions": [],
                "owner_refs": [],
            },
        )
        normalized = StrategyRevision(strategy, _payload_digest(strategy))
        self.assertEqual(
            conversion_module.canonical_json_bytes(normalized.document),
            conversion_module.canonical_json_bytes(strategy),
        )
        opening_text = conversion_module.canonical_json_bytes(strategy).decode(
            "utf-8"
        )
        for required_meaning in (
            "real public",
            "deterministic computation",
            "independent delegated check",
            "interpret",
            "synthesize",
            "mission_continuation=continue",
            "checkpoint",
            "changes neither the mathematical bet nor Strategy",
            "do not control runtime pause or suspension",
            "collaboration wait timeout",
            "currently unfinished worker",
            "not a Strategy reconsideration fact",
        ):
            self.assertIn(required_meaning, opening_text)
        for ambiguous_shortcut in (
            "opening smoke",
            "cannot be completed",
        ):
            self.assertNotIn(ambiguous_shortcut, opening_text)
        for forbidden_ceiling in (
            "token budget",
            "time budget",
            "epoch budget",
            "worker budget",
            "maximum workers",
            "deadline",
        ):
            self.assertNotIn(forbidden_ceiling, opening_text)
        resulting = {item.identity for item in result.resulting_heads}
        self.assertNotIn(
            ("branch", conversion_module.DOT6_OBSOLETE_BRANCH_ID), resulting
        )
        self.assertNotIn(
            ("strategy", conversion_module.DOT6_OBSOLETE_STRATEGY_ID), resulting
        )
        for retained in (
            ("branch", "branch.substantive.retained"),
            ("context", "context.retained.1"),
            ("session", "session.retained.1"),
            ("candidate", "candidate.retained.1"),
            ("evidence", "evidence.retained.1"),
        ):
            self.assertIn(retained, resulting)
        self.assertNotIn("preserved_records", result.to_payload())
        self.assertNotIn("preserved_owner_revisions", result.to_payload())

    def test_rejects_collision_and_extra_current_strategy(self) -> None:
        source = _source()
        collision_source = replace(
            source,
            occupied_strategy_ids=(
                conversion_module.DOT6_OBSOLETE_STRATEGY_ID,
                conversion_module.DOT6_SUCCESSOR_STRATEGY_ID,
            ),
        )
        with self.assertRaises(conversion_module.SuccessorConversionError) as collision:
            conversion_module.convert_dot6_successor(
                collision_source,
                _target(collision_source),
            )
        self.assertEqual(collision.exception.code, "target_strategy_collision")

        extra = _ref("strategy", "strategy.unclassified.extra", 1)
        with self.assertRaises(conversion_module.SuccessorConversionError) as ambiguity:
            replace(
                source,
                owner_heads=source.owner_heads + (extra,),
                occupied_strategy_ids=source.occupied_strategy_ids + (extra.object_id,),
            )
        self.assertEqual(ambiguity.exception.code, "source_strategy_ambiguous")

    def test_rejects_changed_source_and_obsolete_head_bindings(self) -> None:
        source = _source()
        target = _target(source)
        changed_source = replace(source, source_root_digest=_digest("changed-root"))
        with self.assertRaises(conversion_module.SuccessorConversionError) as changed:
            conversion_module.convert_dot6_successor(changed_source, target)
        self.assertEqual(changed.exception.code, "source_binding_changed")

        stale_head = replace(target.obsolete_heads[0], payload_digest=_digest("stale"))
        stale_target = replace(
            target,
            obsolete_heads=(stale_head, target.obsolete_heads[1]),
        )
        with self.assertRaises(conversion_module.SuccessorConversionError) as stale:
            conversion_module.convert_dot6_successor(source, stale_target)
        self.assertEqual(stale.exception.code, "obsolete_head_binding_changed")

    def test_rejects_inexact_ids_contracts_releases_and_source_bindings(self) -> None:
        source = _source()
        for field_name, value, code in (
            ("source_contract", "arbitrary.source", "source_contract_invalid"),
            ("source_release", "A" * 40, "git_sha_invalid"),
            ("project_id", "project.other", "source_project_invalid"),
            ("mission_id", "mission.other", "source_mission_invalid"),
        ):
            with self.subTest(field=field_name):
                with self.assertRaises(conversion_module.SuccessorConversionError) as error:
                    replace(source, **{field_name: value})
                self.assertEqual(error.exception.code, code)

        changed_payload = source.body_payload()["mission_payload"]
        changed_payload["strategy_ids"] = ["strategy.other"]
        with self.assertRaises(conversion_module.SuccessorConversionError) as strategy:
            replace(source, mission_payload=changed_payload)
        self.assertEqual(strategy.exception.code, "source_mission_payload_invalid")

        with self.assertRaises(conversion_module.SuccessorConversionError) as target_release:
            replace(_target(source), target_release="short")
        self.assertEqual(target_release.exception.code, "git_sha_invalid")
        self.assertEqual(_target(source).target_contract, conversion_module.DOT6_TARGET_CONTRACT)

    def test_rejects_source_mission_payload_digest_mismatch(self) -> None:
        source = _source()
        changed_payload = source.body_payload()["mission_payload"]
        changed_payload["objective"] = "Invented replacement objective"
        with self.assertRaises(conversion_module.SuccessorConversionError) as mismatch:
            replace(source, mission_payload=changed_payload)
        self.assertEqual(
            mismatch.exception.code,
            "source_mission_payload_digest_mismatch",
        )

    def test_substantive_head_retirement_and_target_content_are_impossible(self) -> None:
        source = _source()
        target = _target(source)
        heads = {item.identity: item for item in source.owner_heads}
        with self.assertRaises(conversion_module.SuccessorConversionError) as retirement:
            replace(
                target,
                obsolete_heads=(
                    heads[("branch", "branch.substantive.retained")],
                    heads[("strategy", conversion_module.DOT6_OBSOLETE_STRATEGY_ID)],
                ),
            )
        self.assertEqual(retirement.exception.code, "obsolete_head_set_invalid")

        self.assertEqual(
            {item.name for item in fields(conversion_module.SuccessorTargetSpec)},
            {
                "target_release",
                "expected_source_digest",
                "obsolete_heads",
                "target_contract",
                "digest_sha256",
            },
        )
        with self.assertRaises(TypeError):
            conversion_module.SuccessorTargetSpec(
                target_release=TARGET_RELEASE,
                expected_source_digest=source.digest_sha256,
                obsolete_heads=target.obsolete_heads,
                mission_payload={"selected_bets": ["invented"]},
            )
        self.assertNotIn("TargetMissionSpec", conversion_module.__all__)
        self.assertNotIn("TargetStrategySpec", conversion_module.__all__)

    def test_z_module_import_and_conversion_have_no_runtime_dependency(self) -> None:
        module_source = inspect.getsource(conversion_module)
        tree = ast.parse(module_source)
        imports = {
            node.module
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module is not None
        }
        imports.update(
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        )
        self.assertEqual(
            imports,
            {
                "__future__",
                "dataclasses",
                "hashlib",
                "types",
                "typing",
                "json_support",
                "mission_owner",
            },
        )
        for forbidden in (
            "sqlite3",
            "WorkspaceStore",
            "EvidenceCAS",
            "WriterLease",
            "research_model",
            "datetime",
            "pathlib",
            "subprocess",
            "socket",
            "open(",
            "os.urandom",
        ):
            self.assertNotIn(forbidden, module_source)
        self.assertFalse(
            any(
                token in name.casefold()
                for name in conversion_module.__all__
                for token in ("commit", "write", "apply", "persist", "install")
            )
        )

        with (
            mock.patch("builtins.open", side_effect=AssertionError("filesystem access")),
            mock.patch.object(sqlite3, "connect", side_effect=AssertionError("database access")),
            mock.patch.object(time, "time", side_effect=AssertionError("clock access")),
            mock.patch.object(os, "urandom", side_effect=AssertionError("entropy access")),
        ):
            reloaded = importlib.reload(conversion_module)
            source = _source()
            result = reloaded.convert_dot6_successor(source, _target(source))
        self.assertEqual(len(result.appended_revisions), 2)


if __name__ == "__main__":
    unittest.main()
