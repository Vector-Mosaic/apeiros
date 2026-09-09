from __future__ import annotations

import copy
import hashlib
import json
import subprocess
import unittest
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[5]
FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures" / "reference_model"
MANIFEST_PATH = FIXTURE_ROOT / "historical_replay_manifest.json"


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def _canonical_sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()


def _extract_campaign_control(markdown: str) -> dict[str, Any]:
    fence = "`" * 3
    block = markdown.split(f"{fence}campaign-control", 1)[1].split(fence, 1)[0]
    return json.loads(block)


def _resolve_json_selector(document: Any, selector: str) -> Any:
    if selector == "/":
        return document
    current = document
    for raw_part in selector.strip("/").split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if part.startswith("@id="):
            identity = part[len("@id=") :]
            current = next(item for item in current if item["id"] == identity)
        else:
            current = current[part]
    return current


def _line_slice(source_bytes: bytes, selector: str) -> str:
    bounds = selector.split(":", 1)[1]
    start, end = (int(value) for value in bounds.split("-", 1))
    lines = source_bytes.decode("utf-8").splitlines()
    return "\n".join(lines[start - 1 : end]) + "\n"


def _git_blob(commit: str, path: str) -> bytes | None:
    result = subprocess.run(
        ["git", "show", f"{commit}:{path}"],
        cwd=REPO_ROOT,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    return result.stdout


def _id_aware_changed_pointers(before: Any, after: Any, pointer: str = "") -> set[str]:
    if type(before) is not type(after):
        return {pointer or "/"}
    if isinstance(before, dict):
        changed: set[str] = set()
        for key in sorted(set(before) | set(after)):
            child_pointer = f"{pointer}/{key.replace('~', '~0').replace('/', '~1')}"
            if key not in before or key not in after:
                changed.add(child_pointer)
            else:
                changed.update(
                    _id_aware_changed_pointers(
                        before[key], after[key], child_pointer
                    )
                )
        return changed
    if isinstance(before, list):
        before_is_id_map = all(
            isinstance(item, dict) and isinstance(item.get("id"), str)
            for item in before
        )
        after_is_id_map = all(
            isinstance(item, dict) and isinstance(item.get("id"), str)
            for item in after
        )
        if before_is_id_map and after_is_id_map:
            before_by_id = {item["id"]: item for item in before}
            after_by_id = {item["id"]: item for item in after}
            changed = set()
            for identity in sorted(set(before_by_id) | set(after_by_id)):
                child_pointer = f"{pointer}/@id={identity}"
                if identity not in before_by_id or identity not in after_by_id:
                    changed.add(child_pointer)
                else:
                    changed.update(
                        _id_aware_changed_pointers(
                            before_by_id[identity],
                            after_by_id[identity],
                            child_pointer,
                        )
                    )
            return changed
        return set() if before == after else {pointer or "/"}
    return set() if before == after else {pointer or "/"}


class Card0HistoricalReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        cls.cases = {
            case["case_id"]: case
            for name in cls.manifest["case_files"]
            for case in [json.loads((FIXTURE_ROOT / name).read_text(encoding="utf-8"))]
        }

    @staticmethod
    def _binding_path(binding: dict[str, Any]) -> Path:
        relative = binding.get("fixture_path")
        if relative is None:
            raise AssertionError("source binding has no authoritative fixture_path")
        if len(Path(relative).parts) == 1:
            return FIXTURE_ROOT / relative
        return REPO_ROOT / relative

    def _assert_binding(self, binding: dict[str, Any]) -> bytes:
        source_path = self._binding_path(binding)
        fixture_bytes = source_path.read_bytes()
        git_path = binding.get("original_source_path") or binding.get("source_path")
        blob = None
        if git_path and binding.get("source_commit"):
            blob = _git_blob(binding["source_commit"], git_path)
        source_bytes = fixture_bytes
        self.assertEqual(
            hashlib.sha256(source_bytes).hexdigest(),
            binding["whole_source_sha256"],
        )
        self.assertEqual(
            hashlib.sha256(source_bytes).hexdigest(),
            binding["fixture_byte_sha256"],
        )

        if binding.get("source_schema_version") is not None:
            parsed = json.loads(source_bytes)
            self.assertEqual(
                parsed["schema_version"], binding["source_schema_version"]
            )
        if binding.get("campaign_schema_version") is not None:
            control = _extract_campaign_control(source_bytes.decode("utf-8"))
            self.assertEqual(
                control["campaign_schema_version"],
                binding["campaign_schema_version"],
            )

        if blob is not None:
            self.assertEqual(blob, fixture_bytes)
        return source_bytes

    def _assert_case_sources_and_slices(self, case: dict[str, Any]) -> None:
        source_bytes = {
            binding_id: self._assert_binding(binding)
            for binding_id, binding in case["source_bindings"].items()
        }
        for replay_slice in case["slices"]:
            with self.subTest(
                case=case["case_id"], slice_id=replay_slice["slice_id"]
            ):
                binding_id = replay_slice["source_binding_id"]
                raw_source = source_bytes[binding_id]
                selector = replay_slice["selector"]
                digest_kind = replay_slice["digest_kind"]
                if digest_kind == "canonical_json_utf8_sha256":
                    binding = case["source_bindings"][binding_id]
                    if selector == "markdown:campaign-control":
                        actual = _extract_campaign_control(raw_source.decode("utf-8"))
                    else:
                        self.assertIsNotNone(binding.get("source_schema_version"))
                        actual = _resolve_json_selector(json.loads(raw_source), selector)
                    self.assertEqual(actual, replay_slice["value"])
                    self.assertEqual(
                        _canonical_sha256(actual), replay_slice["slice_sha256"]
                    )
                elif digest_kind == "raw_utf8_line_slice_sha256":
                    self.assertTrue(selector.startswith("line-range:"))
                    actual = _line_slice(raw_source, selector)
                    self.assertEqual(actual, replay_slice["value"])
                    self.assertEqual(
                        hashlib.sha256(actual.encode("utf-8")).hexdigest(),
                        replay_slice["slice_sha256"],
                    )
                else:
                    self.fail(f"unsupported replay digest kind: {digest_kind}")

    def test_manifest_and_all_six_cases_are_closed_and_non_authoritative(self) -> None:
        self.assertEqual(self.manifest["fixture_schema_version"], 1)
        self.assertEqual(
            self.manifest["authority_class"], "qualification_evidence_only"
        )
        self.assertEqual(self.manifest["mathematical_effect"], "none")
        self.assertEqual(
            set(self.cases), set(self.manifest["required_case_ids"])
        )
        self.assertEqual(len(self.cases), 6)
        for case in self.cases.values():
            with self.subTest(case=case["case_id"]):
                self.assertEqual(case["fixture_schema_version"], 1)
                self.assertEqual(
                    case["kind"], "research_reference_model_historical_replay_case"
                )
                self.assertEqual(
                    case["authority_class"], "qualification_evidence_only"
                )
                self.assertEqual(case["mathematical_effect"], "none")
                self.assertEqual(case["expected_projection"]["canonical_effect"], "none")
                self.assertIs(case["no_historical_backfill"], True)
                self.assertTrue(case["missing_metadata_disclosures"])
                for binding in case["source_bindings"].values():
                    self.assertEqual(binding["source_class"], "historical_fixture")
                    self.assertTrue(binding["fixture_path"])
                    self.assertTrue(binding["original_source_path"])
                    self.assertEqual(
                        binding["whole_source_sha256"],
                        binding["fixture_byte_sha256"],
                    )
                self._assert_case_sources_and_slices(case)

    def test_c05_preserves_a_conditional_supporting_lemma_not_a_bridge(self) -> None:
        case = self.cases["claim_c05_supporting_lemma"]
        claim = case["slices"][0]["value"]
        expected = case["expected_projection"]
        self.assertEqual(claim["audit_verdict"], expected["audit_verdict"])
        self.assertEqual(claim["hypotheses"], expected["required_hypotheses"])
        self.assertEqual(claim["implies"], expected["conditional_composition_refs"])
        self.assertEqual(claim["dag_role"], expected["proof_role"])
        self.assertIn(
            "does_not_construct_required_feature_map", claim["proof_restrictions"]
        )
        self.assertIs(expected["missing_theta_feature_construction"], True)

    def test_counterexample_gates_retain_exact_scope_and_non_exclusions(self) -> None:
        case = self.cases["scoped_counterexample_gates"]
        records = {item["slice_id"]: item["value"] for item in case["slices"]}
        expected = case["expected_projection"]["classifications"]
        self.assertEqual(set(records), set(expected))
        for identity, classification in expected.items():
            with self.subTest(identity=identity):
                record = records[identity]
                for key in (
                    "record_kind",
                    "exact_scope",
                    "route_effect",
                    "does_not_exclude",
                ):
                    self.assertEqual(record[key], classification[key])
        self.assertIn(
            "all_order_exclusion",
            records["counterexample.CE-003"]["proof_restrictions"],
        )
        self.assertEqual(
            records["counterexample.CE-006"]["record_kind"],
            "mechanism_exclusion",
        )

    def test_lifecycle_non_gates_stay_paused_superseded_or_archived(self) -> None:
        case = self.cases["dormant_superseded_archived_paused_non_gates"]
        records = {item["slice_id"]: item["value"] for item in case["slices"]}
        expected = case["expected_projection"]
        c13 = records["claim.C-13"]
        self.assertEqual(c13["status"], expected["claim.C-13"]["lifecycle"])
        self.assertEqual(
            c13["audit_verdict"], expected["claim.C-13"]["truth_status"]
        )
        self.assertEqual(
            c13["revival_trigger"], expected["claim.C-13"]["revival_trigger"]
        )
        for identity in (
            "counterexample.CE-004",
            "counterexample.CE-007",
            "counterexample.CE-008",
        ):
            with self.subTest(identity=identity):
                record = records[identity]
                projection = expected[identity]
                self.assertEqual(record["status"], projection["lifecycle"])
                self.assertEqual(record["route_effect"], "no_inference")
                self.assertEqual(record["record_kind"], "historical_non_gate")
                self.assertIs(projection["gate"], False)
                if "revival_trigger" in projection:
                    self.assertEqual(
                        record["revival_trigger"], projection["revival_trigger"]
                    )

    def test_polson_replay_preserves_invalid_derivation_without_broad_refutation(self) -> None:
        case = self.cases["polson_ggc_invalid_derivation"]
        slices = {item["slice_id"]: item["value"] for item in case["slices"]}
        expected = case["expected_projection"]
        invalid_derivation = slices["polson_invalid_derivation_lines_291_321"]
        disposition = slices["polson_disposition_lines_502_504"]
        receipt = slices[
            "receipt.post_c109_orthogonal_target_formation_2026_07_21"
        ]
        ce104 = slices["counterexample.CE-104"]
        self.assertIn(
            "invalid derivation, not a refutation of every GGC route",
            invalid_derivation,
        )
        self.assertIn("Dormant, not false", disposition)
        self.assertIn("no route-wide inference", disposition)
        self.assertIn("invalid derivation", receipt["conclusion"])
        self.assertEqual(
            ce104["exact_scope"], expected["ce104_scope_remains_separate"]
        )
        self.assertEqual(ce104["route_effect"], "exclude_within_scope")
        self.assertIs(expected["canonical_refutation_of_broad_GGC_route"], False)
        self.assertEqual(expected["route_truth_effect"], "none")
        self.assertEqual(expected["route_wide_inference"], "none")

    def test_campaign020_replay_is_a_no_result_pause_with_unchanged_targets(self) -> None:
        case = self.cases["campaign_020_no_result_pause"]
        slices = {item["slice_id"]: item["value"] for item in case["slices"]}
        expected = case["expected_projection"]
        receipt = slices["receipt.native_campaign_020_2026_07_30"]
        paused = next(
            item
            for item in receipt["route_dispositions"]
            if item["decision"] == "pause"
        )
        self.assertEqual(receipt["campaign_id"], expected["campaign_id"])
        self.assertEqual(paused["truth_effect"], expected["truth_effect"])
        self.assertEqual(paused["scope"], expected["subtree_scope"])
        self.assertEqual(paused["revival_trigger"], expected["revival_trigger"])
        self.assertTrue(
            any(
                "dormant, not false" in statement
                for statement in paused["non_inferences"]
            )
        )
        for identity in ("obligation.B0", "obligation.B1"):
            self.assertEqual(slices[identity]["proof_status"], "unproved")
        self.assertEqual(slices["campaign.v4.slot"]["campaign_status"], "idle")
        self.assertEqual(slices["dag"]["first_dependency_gap"], "edge.theta_source_to_stieltjes")
        self.assertIn("theorem DAG remain unchanged", receipt["conclusion"])

    def test_schema_v1_missing_metadata_remains_unavailable(self) -> None:
        case = self.cases["schema_v1_missing_metadata"]
        slices = {item["slice_id"]: item["value"] for item in case["slices"]}
        expected = case["expected_projection"]
        self.assertEqual(expected["source_schema_version"], 1)
        self.assertIs(expected["unsupported_current_fields_are_unavailable"], True)
        self.assertIs(expected["must_not_backfill"], True)
        for field in expected["status_model_missing_vocabularies"]:
            self.assertNotIn(field, slices["status_model"])
        self.assertIn(
            expected["legacy_claim_type_present"],
            slices["status_model"]["claim_types"],
        )
        self.assertNotIn(
            expected["current_claim_type_not_historical"],
            slices["status_model"]["claim_types"],
        )
        for identity in ("claim.C-13", "counterexample.CE-001", "counterexample.CE-007"):
            for field in expected[f"{identity}_missing_fields"]:
                self.assertNotIn(field, slices[identity])

    def test_campaign015_shadow_admission_is_the_exact_five_pointer_delta(self) -> None:
        shadow = self.manifest["shadow_admission"]
        before_bytes = self._assert_binding(shadow["before"])
        after_bytes = self._assert_binding(shadow["after"])
        before = json.loads(before_bytes)
        after = json.loads(after_bytes)
        changed = _id_aware_changed_pointers(before, after)
        self.assertEqual(changed, set(shadow["allowlisted_changed_pointers"]))
        for pointer in shadow["required_unchanged_pointers"]:
            self.assertEqual(
                _resolve_json_selector(before, pointer),
                _resolve_json_selector(after, pointer),
            )
        for identity in shadow["expected_added_identities"]:
            family = "claims" if identity.startswith("claim.") else "audit_receipts"
            before_ids = {item["id"] for item in before[family]}
            after_ids = {item["id"] for item in after[family]}
            self.assertNotIn(identity, before_ids)
            self.assertIn(identity, after_ids)
        self.assertIs(shadow["selected_field_only_reconstruction_allowed"], False)
        self.assertEqual(shadow["unallowlisted_change_policy"], "fail")

    def test_campaign015_shadow_admission_rejects_an_unallowlisted_tamper(self) -> None:
        shadow = self.manifest["shadow_admission"]
        before = json.loads(self._binding_path(shadow["before"]).read_bytes())
        after = json.loads(self._binding_path(shadow["after"]).read_bytes())
        tampered = copy.deepcopy(after)
        tampered["dag"]["nodes"][0]["status"] = "tampered"
        changed = _id_aware_changed_pointers(before, tampered)
        unallowlisted = changed - set(shadow["allowlisted_changed_pointers"])
        self.assertIn("/dag/nodes/@id=node.rh/status", unallowlisted)


if __name__ == "__main__":
    unittest.main()
