from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path
from typing import Any

import sys


REPO_ROOT = Path(__file__).resolve().parents[5]
PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.research_projections import (  # noqa: E402
    build_preservation_parity_rows,
    preservation_parity_contract_digest,
)
FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures" / "reference_model"
STATE_PATH = (
    REPO_ROOT
    / "systems"
    / "mathematical_research"
    / "projects"
    / "riemann_hypothesis"
    / "research_state.json"
)
CAMPAIGN_PATH = (
    REPO_ROOT
    / "docs"
    / "systems"
    / "mathematical_research"
    / "Operations"
    / "RH_Active_Research_Campaign.md"
)
MANIFEST_PATH = FIXTURE_ROOT / "preservation_parity_manifest.json"


SEMANTIC_KEYS = {
    "statement",
    "hypotheses",
    "definition",
    "domain",
    "conjecture",
    "epistemic_rule",
    "status",
    "lifecycle_status",
    "proof_status",
    "audit_verdict",
    "claim_type",
    "dag_role",
    "rh_chain_status",
    "record_kind",
    "route_effect",
    "route_decision",
    "decision",
    "truth_effect",
    "exact_scope",
    "scope",
    "basis",
    "does_not_exclude",
    "non_inferences",
    "proof_restrictions",
    "depends_on",
    "implies",
    "revival_trigger",
    "disposition",
    "relation",
    "blocks_rh_chain",
    "verdict",
    "conclusion",
    "idle_reason",
    "activation_rule",
}


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def _canonical_sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()


def _escape_pointer(value: str) -> str:
    return value.replace("~", "~0").replace("/", "~1")


def _extract_campaign_control(markdown: str) -> dict[str, Any]:
    fence = "`" * 3
    block = markdown.split(f"{fence}campaign-control", 1)[1].split(fence, 1)[0]
    return json.loads(block)


def _resolve_selector(
    state: dict[str, Any],
    control: dict[str, Any],
    selector: str,
) -> Any:
    if selector == "/":
        return state
    if selector == "markdown:campaign-control":
        return control
    current: Any = state
    for raw_part in selector.strip("/").split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if part.startswith("@id="):
            record_id = part[len("@id=") :]
            current = next(item for item in current if item["id"] == record_id)
        else:
            current = current[part]
    return current


def _extract_references(value: Any, pointer: str = "") -> dict[str, Any]:
    result: dict[str, Any] = {}
    if isinstance(value, dict):
        for key, child in value.items():
            child_pointer = f"{pointer}/{_escape_pointer(key)}"
            if key.endswith("_ref") or key.endswith("_refs") or key in {
                "from",
                "to",
                "active_target",
                "first_dependency_gap",
                "immediate_target",
                "depends_on",
                "implies",
            }:
                result[child_pointer] = child
            else:
                result.update(_extract_references(child, child_pointer))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            result.update(_extract_references(child, f"{pointer}/{index}"))
    return result


def _semantic_relation_digests(
    value: Any, pointer: str = ""
) -> dict[str, dict[str, str]]:
    result: dict[str, dict[str, str]] = {}
    if isinstance(value, dict):
        for key, child in value.items():
            child_pointer = f"{pointer}/{_escape_pointer(key)}"
            if key in SEMANTIC_KEYS:
                result[child_pointer] = {
                    "canonical_value_sha256": _canonical_sha256(child),
                    "value_type": type(child).__name__,
                }
            else:
                result.update(_semantic_relation_digests(child, child_pointer))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            result.update(
                _semantic_relation_digests(child, f"{pointer}/{index}")
            )
    return result


def _flatten_reference_values(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        result: list[str] = []
        for item in value:
            result.extend(_flatten_reference_values(item))
        return result
    return []


class Card0PreservationParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.state_bytes = STATE_PATH.read_bytes()
        cls.campaign_bytes = CAMPAIGN_PATH.read_bytes()
        cls.state = json.loads(cls.state_bytes)
        cls.control = _extract_campaign_control(cls.campaign_bytes.decode("utf-8"))
        cls.manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        cls.rows: list[dict[str, Any]] = []
        for row_file in cls.manifest["row_files"]:
            path = FIXTURE_ROOT / row_file
            cls.rows.extend(
                json.loads(line)
                for line in path.read_text(encoding="utf-8").splitlines()
                if line
            )

    def test_source_bindings_and_incumbent_counts_are_exact(self) -> None:
        state_binding = self.manifest["source_bindings"]["canonical_state"]
        campaign_binding = self.manifest["source_bindings"]["campaign_slot"]
        self.assertEqual(
            hashlib.sha256(self.state_bytes).hexdigest(),
            state_binding["whole_source_sha256"],
        )
        self.assertEqual(
            hashlib.sha256(self.campaign_bytes).hexdigest(),
            campaign_binding["whole_source_sha256"],
        )
        self.assertEqual(self.state["schema_version"], 2)
        self.assertEqual(self.control["campaign_schema_version"], 4)
        self.assertEqual(self.control["campaign_status"], "idle")

        expected = self.manifest["expected_counts"]
        self.assertEqual(len(self.state["canonical_objects"]), expected["canonical_objects"])
        self.assertEqual(len(self.state["obligations"]), expected["obligations"])
        self.assertEqual(len(self.state["dag"]["nodes"]), expected["dag_nodes"])
        self.assertEqual(len(self.state["dag"]["edges"]), expected["dag_edges"])
        self.assertEqual(len(self.state["claims"]), expected["claims"])
        self.assertEqual(
            len(self.state["counterexamples"]), expected["counterexamples"]
        )
        self.assertEqual(len(self.state["sources"]), expected["sources"])
        self.assertEqual(
            len(self.state["audit_receipts"]), expected["audit_receipts"]
        )
        self.assertEqual(len(self.rows), expected["total_rows"])
        self.assertEqual(len(self.rows), 557)

    def test_every_incumbent_identity_has_exactly_one_explained_row(self) -> None:
        expected_identities = {
            "canonical_state_document",
            self.state["project"]["id"],
            "status_model",
            "dag.first_dependency_gap",
            "dag.immediate_target",
            "campaign.v4.slot",
        }
        for family in (
            "canonical_objects",
            "obligations",
            "claims",
            "counterexamples",
            "sources",
            "audit_receipts",
        ):
            expected_identities.update(item["id"] for item in self.state[family])
        expected_identities.update(item["id"] for item in self.state["dag"]["nodes"])
        expected_identities.update(item["id"] for item in self.state["dag"]["edges"])

        actual = [row["current_identity"] for row in self.rows]
        self.assertEqual(len(actual), len(set(actual)))
        self.assertEqual(set(actual), expected_identities)
        self.assertTrue(all(row["explained"] is True for row in self.rows))
        self.assertTrue(all(row["preserved_meaning"] for row in self.rows))
        self.assertTrue(
            all(
                row["semantic_review_disposition"]
                == "preserve_exact_incumbent_meaning_no_inference"
                for row in self.rows
            )
        )

    def test_frozen_ledger_is_exact_output_of_the_runtime_parity_builder(self) -> None:
        generated = build_preservation_parity_rows(
            self.state,
            state_binding=self.manifest["source_bindings"]["canonical_state"],
            campaign_control=self.control,
            campaign_binding=self.manifest["source_bindings"]["campaign_slot"],
        )
        frozen = {row["current_identity"]: row for row in self.rows}
        rebuilt = {row["current_identity"]: row for row in generated}
        self.assertEqual(rebuilt, frozen)
        self.assertEqual(
            preservation_parity_contract_digest(generated),
            preservation_parity_contract_digest(self.rows),
        )

    def test_every_row_recomputes_from_its_exact_source_value(self) -> None:
        required_keys = set(self.manifest["row_contract"])
        for row in self.rows:
            with self.subTest(identity=row["current_identity"]):
                self.assertEqual(set(row), required_keys)
                value = _resolve_selector(
                    self.state, self.control, row["current_path"]
                )
                self.assertEqual(
                    row["structural_verification"]["canonical_slice_sha256"],
                    _canonical_sha256(value),
                )
                self.assertEqual(
                    row["structural_verification"]["source_pointer"],
                    row["current_path"],
                )
                self.assertEqual(
                    row["structural_verification"]["status"],
                    "verified_against_source_bytes",
                )
                if row["current_identity"] == "canonical_state_document":
                    self.assertEqual(row["exact_references"], {})
                    self.assertEqual(row["semantic_relation_values"], {})
                elif row["current_identity"] == "dag.first_dependency_gap":
                    self.assertEqual(
                        row["exact_references"], {"/value_ref": value}
                    )
                elif row["current_identity"] == "dag.immediate_target":
                    self.assertEqual(
                        row["exact_references"], {"/value_ref": value}
                    )
                else:
                    self.assertEqual(row["exact_references"], _extract_references(value))
                    self.assertEqual(
                        row["semantic_relation_values"],
                        _semantic_relation_digests(value),
                    )

    def test_every_exact_reference_resolves_without_inferred_applicability(self) -> None:
        universe = {
            self.state["project"]["id"],
            *(item["id"] for item in self.state["canonical_objects"]),
            *(item["id"] for item in self.state["obligations"]),
            *(item["id"] for item in self.state["dag"]["nodes"]),
            *(item["id"] for item in self.state["dag"]["edges"]),
            *(item["id"] for item in self.state["claims"]),
            *(item["id"] for item in self.state["counterexamples"]),
            *(item["id"] for item in self.state["sources"]),
            *(item["id"] for item in self.state["audit_receipts"]),
        }
        unresolved: set[str] = set()
        for row in self.rows:
            self.assertNotIn("applies_to", row)
            self.assertNotIn("excludes_branch", row)
            for value in row["exact_references"].values():
                unresolved.update(
                    item
                    for item in _flatten_reference_values(value)
                    if item not in universe
                )
        self.assertEqual(unresolved, set())

    def test_plane_and_campaign_role_mappings_are_not_authority_smuggling(self) -> None:
        by_id = {row["current_identity"]: row for row in self.rows}
        for source in self.state["sources"]:
            row = by_id[source["id"]]
            self.assertEqual(row["owning_plane"], "evidence")
            self.assertEqual(row["target_logical_identity"], f"evidence:{source['id']}")
        for receipt in self.state["audit_receipts"]:
            row = by_id[receipt["id"]]
            self.assertEqual(row["owning_plane"], "evidence")
            self.assertEqual(row["target_logical_identity"], f"evidence:{receipt['id']}")
        for item in self.state["dag"]["nodes"] + self.state["dag"]["edges"]:
            self.assertEqual(
                by_id[item["id"]]["owning_plane"],
                "theta_program_compatibility",
            )
        campaign = by_id["campaign.v4.slot"]
        self.assertEqual(campaign["owning_plane"], "incumbent_coordination")
        self.assertEqual(
            campaign["target_logical_identity"],
            "incumbent_coordination:campaign.v4.slot",
        )
        self.assertIn("no mathematical authority", campaign["preserved_meaning"])


if __name__ == "__main__":
    unittest.main()
