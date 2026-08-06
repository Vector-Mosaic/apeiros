from __future__ import annotations

import copy
import hashlib
import sys
import unittest
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.research_control import (  # noqa: E402
    CARD11_RESEARCH_CONTROL_PROJECTION_SCHEMA_VERSION,
    CARD11_RESEARCH_CONTROL_SOURCE_SCHEMA_VERSION,
    bind_research_control_source_snapshot,
    derive_research_control,
)


DIGEST_A = "a" * 64
DIGEST_B = "b" * 64
DIGEST_C = "c" * 64
DIGEST_D = "d" * 64


def sha(value: object) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def source_document() -> dict[str, object]:
    return {
        "schema_version": CARD11_RESEARCH_CONTROL_SOURCE_SCHEMA_VERSION,
        "kind": "research_control_source_snapshot",
        "authority_class": "non_authoritative",
        "mathematical_effect": "none",
        "coordination_owner": "campaign_v4",
        "operating_mode": "pre_cutover_observer",
        "workspace_lifecycle": "quiesced",
        "project_id": "riemann_hypothesis",
        "project_commit": 1,
        "root_digest": DIGEST_A,
        "canonical_authority_digest": DIGEST_B,
        "campaign_observation_sha256": DIGEST_C,
        "administrative_closure_sha256": DIGEST_D,
        "mission": None,
        "strategies": [],
        "contexts": [],
        "sessions": [],
        "settlements": [],
        "resolution_requirements": [],
        "satisfaction_uses": [],
        "holds": [],
        "reservations": [],
        "a1_intakes": [],
        "program_portfolio_source": {
            "program_id": "compatibility.theta_stieltjes",
            "program_kind": "incumbent_compatibility_projection",
            "first_dependency_gap_ref": "T-001",
            "active_target_ref": "T-001",
            "proof_status": "incomplete",
            "source_sha256": DIGEST_B,
        },
        "launch_control": {
            "adapter_state": "inactive",
            "recovery_mode": False,
            "explicit_resume_authorized": False,
        },
    }


def bind(document: dict[str, object]):
    result = bind_research_control_source_snapshot(
        document,
        expected_digest_sha256=sha(document),
    )
    if not result.ok or result.value is None:
        raise AssertionError(result.failure)
    return result.value


class Card11ResearchControlTests(unittest.TestCase):
    def test_campaign_v4_variant_is_exactly_zero_mission_and_zero_launch(self) -> None:
        source = source_document()
        first = derive_research_control(bind(source))
        second = derive_research_control(bind(copy.deepcopy(source)))

        self.assertTrue(first.ok, first.failure)
        self.assertEqual(first.value.digest_sha256, second.value.digest_sha256)
        projection = first.value
        payload = projection.payload
        self.assertEqual(
            projection.to_mapping()["schema_version"],
            CARD11_RESEARCH_CONTROL_PROJECTION_SCHEMA_VERSION,
        )
        self.assertEqual(payload["coordination_owner"], "campaign_v4")
        self.assertIsNone(payload["mission"])
        self.assertEqual(payload["strategy_record_count"], 0)
        for key in (
            "strategies",
            "selected_ready_units",
            "context_freshness",
            "unresolved_decision_bundles",
            "debt_clearing_eligibility",
            "session_eligibility",
            "holds",
        ):
            self.assertEqual(tuple(payload[key]), (), key)
        self.assertEqual(tuple(payload["reservations"]["records"]), ())
        self.assertEqual(dict(payload["reservations"]["open_totals"]), {})
        self.assertEqual(payload["collision_horizon"]["record_count"], 0)
        self.assertFalse(payload["collision_horizon"]["stored"])
        self.assertEqual(payload["decision_bundle_view"]["record_count"], 0)
        self.assertFalse(payload["decision_bundle_view"]["stored"])
        self.assertEqual(
            set(payload["zero_launch_reasons"]),
            {
                "adapter_not_active",
                "campaign_v4_coordination_only",
                "mission_absent_by_design",
                "no_launch_eligible_session",
                "pre_cutover_observer_mode",
                "writer_quiesced",
            },
        )
        self.assertEqual(first.metrics["strategy_record_count"], 0)
        self.assertEqual(first.metrics["launch_eligible_sessions"], 0)
        self.assertEqual(projection.mathematical_effect, "none")

    def test_blocked_read_only_variant_is_recovery_visible_but_never_resumable(self) -> None:
        source = source_document()
        source["workspace_lifecycle"] = "blocked_read_only"
        source["launch_control"]["recovery_mode"] = True
        payload = derive_research_control(bind(source)).value.payload
        self.assertIn("workspace_blocked_read_only", payload["zero_launch_reasons"])
        self.assertIn("recovery_resume_required", payload["zero_launch_reasons"])
        self.assertEqual(tuple(payload["session_eligibility"]), ())

    def test_program_portfolio_is_derived_and_digest_bound(self) -> None:
        payload = derive_research_control(bind(source_document())).value.payload
        portfolio = payload["program_portfolio"]
        body = {
            key: value
            for key, value in portfolio.items()
            if key != "digest_sha256"
        }
        self.assertEqual(portfolio["digest_sha256"], sha(body))
        self.assertEqual(portfolio["strategy_record_count"], 0)
        self.assertFalse(portfolio["workspace_strategy_records_included"])
        self.assertEqual(
            portfolio["programs"][0]["active_target_ref"],
            "T-001",
        )

    def test_every_launch_capable_collection_and_mission_must_be_empty(self) -> None:
        for key in (
            "strategies",
            "contexts",
            "sessions",
            "settlements",
            "resolution_requirements",
            "satisfaction_uses",
            "holds",
            "reservations",
            "a1_intakes",
        ):
            with self.subTest(key=key):
                source = source_document()
                source[key] = [{"forbidden": True}]
                result = bind_research_control_source_snapshot(
                    source,
                    expected_digest_sha256=sha(source),
                )
                self.assertFalse(result.ok)
                self.assertEqual(result.failure.code, "research_control_source_invalid")

        source = source_document()
        source["mission"] = {"mission_id": "inert-is-still-forbidden"}
        result = bind_research_control_source_snapshot(
            source,
            expected_digest_sha256=sha(source),
        )
        self.assertFalse(result.ok)
        self.assertIn("mission = null", result.failure.message)

    def test_wrong_owner_mode_adapter_or_unknown_field_is_rejected(self) -> None:
        cases = (
            ("coordination_owner", "mission"),
            ("operating_mode", "active"),
            ("workspace_lifecycle", "verified_read_only"),
        )
        for key, value in cases:
            with self.subTest(key=key):
                source = source_document()
                source[key] = value
                result = bind_research_control_source_snapshot(
                    source,
                    expected_digest_sha256=sha(source),
                )
                self.assertFalse(result.ok)

        source = source_document()
        source["launch_control"]["adapter_state"] = "active"
        result = bind_research_control_source_snapshot(
            source,
            expected_digest_sha256=sha(source),
        )
        self.assertFalse(result.ok)

        source = source_document()
        source["unexpected"] = True
        result = bind_research_control_source_snapshot(
            source,
            expected_digest_sha256=sha(source),
        )
        self.assertFalse(result.ok)

    def test_source_and_projection_are_deeply_immutable(self) -> None:
        source = source_document()
        snapshot = bind(source)
        source["program_portfolio_source"]["active_target_ref"] = "changed"
        self.assertEqual(
            snapshot.document["program_portfolio_source"]["active_target_ref"],
            "T-001",
        )
        projection = derive_research_control(snapshot).value
        with self.assertRaises(TypeError):
            projection.payload["source_binding"]["operating_mode"] = "changed"
        expected = sha(projection.to_mapping(include_digest=False))
        self.assertEqual(projection.digest_sha256, expected)


if __name__ == "__main__":
    unittest.main()
