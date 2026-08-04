from __future__ import annotations

import copy
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

import research_core.historical_replay as historical_replay_module  # noqa: E402
from research_core.historical_replay import (  # noqa: E402
    DEFAULT_REPLAY_MANIFEST_REPO_PATH,
    check_shadow_transition,
    compare_json_pointer_delta,
    replay_historical_case,
    replay_historical_fixtures,
    replay_shadow_admission,
    resolve_json_pointer,
)
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.research_model import (  # noqa: E402
    AuthorityVector,
    OperationResult,
    SourceClass,
)


FIXTURE_DIR = (REPO_ROOT / DEFAULT_REPLAY_MANIFEST_REPO_PATH).parent
MANIFEST_PATH = FIXTURE_DIR / "historical_replay_manifest.json"
STATE_PATH = (
    REPO_ROOT
    / "systems"
    / "mathematical_research"
    / "projects"
    / "riemann_hypothesis"
    / "research_state.json"
)


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _slice(payload: dict, slice_id: str) -> dict:
    return next(item for item in payload["slices"] if item["slice_id"] == slice_id)


def _refresh_slice_digest(item: dict) -> None:
    if item["digest_kind"] == "canonical_json_utf8_sha256":
        raw = canonical_json_bytes(item["value"])
    else:
        raw = item["value"].encode("utf-8")
    item["slice_sha256"] = hashlib.sha256(raw).hexdigest()


def _git_objects_are_available(root: Path) -> bool:
    """Return whether this checkout can independently read bound Git objects."""

    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--is-inside-work-tree"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and result.stdout.strip() == b"true"


class HistoricalReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.manifest = _load_json(MANIFEST_PATH)
        cls.git_objects_available = _git_objects_are_available(REPO_ROOT)
        cls.before_raw = (FIXTURE_DIR / "campaign_015_pre_state.json").read_bytes()
        cls.after_raw = (FIXTURE_DIR / "campaign_015_post_state.json").read_bytes()
        cls.before = json.loads(cls.before_raw.decode("utf-8"))
        cls.after = json.loads(cls.after_raw.decode("utf-8"))

    def _run_mutated_case(self, filename: str, mutate) -> object:
        payload = _load_json(FIXTURE_DIR / filename)
        mutate(payload)
        with tempfile.TemporaryDirectory(dir=REPO_ROOT / "artifacts") as directory:
            path = Path(directory) / filename
            path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            return replay_historical_case(REPO_ROOT, path)

    def test_all_six_cases_and_shadow_admission_replay_deterministically(self) -> None:
        before_live = STATE_PATH.read_bytes()
        first = replay_historical_fixtures(REPO_ROOT)
        second = replay_historical_fixtures(REPO_ROOT)
        self.assertTrue(first.ok, first.failure)
        self.assertTrue(second.ok, second.failure)
        self.assertEqual(before_live, STATE_PATH.read_bytes())
        self.assertEqual(first.value.digest_sha256, second.value.digest_sha256)
        self.assertEqual(first.value.source_class, SourceClass.HISTORICAL_FIXTURE)
        self.assertEqual(
            first.authority_vector.source_class, SourceClass.HISTORICAL_FIXTURE
        )
        self.assertEqual(
            tuple(first.value.cases),
            (
                "claim_c05_supporting_lemma",
                "scoped_counterexample_gates",
                "dormant_superseded_archived_paused_non_gates",
                "polson_ggc_invalid_derivation",
                "campaign_020_no_result_pause",
                "schema_v1_missing_metadata",
            ),
        )
        self.assertEqual(first.metrics["case_count"], 6)
        self.assertEqual(first.metrics["slice_count"], 22)
        self.assertEqual(
            first.metrics["git_objects_checked"],
            11 if self.git_objects_available else 0,
        )
        self.assertEqual(first.mathematical_effect, "none")
        for result in first.value.cases.values():
            self.assertEqual(result.source_class, SourceClass.HISTORICAL_FIXTURE)
            self.assertTrue(result.missing_metadata_disclosures)

    def test_exact_source_archive_without_git_objects_uses_bound_fixture_bytes(
        self,
    ) -> None:
        before_live = STATE_PATH.read_bytes()
        with patch.object(historical_replay_module, "_git_blob", return_value=None):
            operation = replay_historical_fixtures(REPO_ROOT)
        self.assertTrue(operation.ok, operation.failure)
        self.assertEqual(operation.metrics["git_objects_checked"], 0)
        self.assertEqual(before_live, STATE_PATH.read_bytes())
        self.assertEqual(operation.mathematical_effect, "none")

    def test_case_projections_preserve_exact_scopes_and_non_inferences(self) -> None:
        operation = replay_historical_fixtures(REPO_ROOT)
        self.assertTrue(operation.ok, operation.failure)
        cases = operation.value.cases

        c05 = cases["claim_c05_supporting_lemma"].projection
        self.assertEqual(c05["audit_verdict"], "verified_with_conditions")
        self.assertEqual(
            c05["conditional_composition_refs"],
            ("obligation.B0", "obligation.B1"),
        )
        self.assertTrue(c05["missing_theta_feature_construction"])

        gates = cases["scoped_counterexample_gates"].projection["classifications"]
        self.assertEqual(
            gates["counterexample.CE-006"]["record_kind"], "mechanism_exclusion"
        )
        self.assertEqual(
            gates["counterexample.CE-006"]["route_effect"], "exclude_within_scope"
        )
        self.assertIn(
            "A different operator realization.",
            gates["counterexample.CE-006"]["does_not_exclude"],
        )

        lifecycle = cases[
            "dormant_superseded_archived_paused_non_gates"
        ].projection
        self.assertEqual(lifecycle["claim.C-13"]["lifecycle"], "paused")
        self.assertFalse(lifecycle["claim.C-13"]["gate"])
        self.assertEqual(
            lifecycle["counterexample.CE-007"]["route_effect"], "no_inference"
        )
        self.assertFalse(lifecycle["counterexample.CE-008"]["gate"])

        polson = cases["polson_ggc_invalid_derivation"].projection
        self.assertEqual(polson["polson_derivation"], "invalid_derivation_only")
        self.assertFalse(polson["canonical_refutation_of_broad_GGC_route"])
        self.assertEqual(polson["route_lifecycle"], "dormant")
        self.assertEqual(polson["route_wide_inference"], "none")

        campaign = cases["campaign_020_no_result_pause"].projection
        self.assertEqual(campaign["truth_effect"], "none")
        self.assertEqual(campaign["subtree_decision"], "pause")
        self.assertEqual(campaign["dag_effect"], "unchanged")
        self.assertEqual(
            campaign["obligation_effect"],
            {
                "obligation.B0": "unchanged_unproved",
                "obligation.B1": "unchanged_unproved",
            },
        )

    def test_schema_v1_gaps_remain_unavailable_and_are_not_backfilled(self) -> None:
        operation = replay_historical_case(
            REPO_ROOT, FIXTURE_DIR / "replay_case_schema_v1.json"
        )
        self.assertTrue(operation.ok, operation.failure)
        projection = operation.value.projection
        self.assertEqual(projection["source_schema_version"], 1)
        self.assertTrue(projection["must_not_backfill"])
        self.assertEqual(
            projection["claim.C-13_missing_fields"], ("revival_trigger",)
        )
        self.assertEqual(
            projection["counterexample.CE-001_missing_fields"],
            (
                "record_kind",
                "exact_scope",
                "basis",
                "route_effect",
                "does_not_exclude",
                "revival_trigger",
            ),
        )
        self.assertEqual(
            projection["status_model_missing_vocabularies"],
            (
                "counterexample_record_kinds",
                "route_effects",
                "route_decisions",
                "receipt_kinds",
            ),
        )
        self.assertIn(
            "No later reviewer, authorization, applicability, or workbench metadata",
            operation.value.missing_metadata_disclosures[-1],
        )

    def test_json_pointer_id_selector_and_whole_state_delta_are_exact(self) -> None:
        c05 = resolve_json_pointer(self.after, "/claims/@id=claim.C-05")
        self.assertEqual(c05["id"], "claim.C-05")
        deltas = compare_json_pointer_delta(self.before, self.after)
        self.assertEqual(
            tuple(item.pointer for item in deltas),
            (
                "/audit_receipts/@id=receipt.native_campaign_015_2026_07_15",
                "/claims/@id=claim.C-44",
                "/claims/@id=claim.T-001/hypotheses",
                "/claims/@id=claim.T-001/statement",
                "/project/as_of",
            ),
        )
        checked = check_shadow_transition(
            self.before, self.after, self.manifest["shadow_admission"]
        )
        self.assertTrue(checked.ok, checked.failure)
        self.assertEqual(
            checked.value.added_identities,
            ("claim.C-44", "receipt.native_campaign_015_2026_07_15"),
        )
        self.assertEqual(
            checked.value.modified_identities,
            ("claim.T-001", "project.riemann_hypothesis"),
        )
        self.assertEqual(
            checked.value.required_unchanged_pointers, ("/obligations", "/dag")
        )

        duplicate = {"claims": [{"id": "claim.X"}, {"id": "claim.X"}]}
        with self.assertRaises(ValueError):
            resolve_json_pointer(duplicate, "/claims/@id=claim.X")

    def test_source_digest_and_schema_mutations_fail(self) -> None:
        digest = self._run_mutated_case(
            "replay_case_c05.json",
            lambda payload: payload["source_bindings"]["current_state"].update(
                {"whole_source_sha256": "0" * 64}
            ),
        )
        self.assertFalse(digest.ok)
        self.assertEqual(digest.failure.code, "historical_source_digest_mismatch")

        schema = self._run_mutated_case(
            "replay_case_c05.json",
            lambda payload: payload["source_bindings"]["current_state"].update(
                {"source_schema_version": 1}
            ),
        )
        self.assertFalse(schema.ok)
        self.assertEqual(schema.failure.code, "historical_source_schema_mismatch")

    def test_declared_git_objects_and_exact_provenance_are_enforced(self) -> None:
        if not self.git_objects_available:
            self.skipTest(
                "exact-source archives use committed byte-bound fixtures without Git objects"
            )
        nonexistent_commit = self._run_mutated_case(
            "replay_case_c05.json",
            lambda payload: payload["source_bindings"]["current_state"].update(
                {"source_commit": "0" * 40}
            ),
        )
        self.assertFalse(nonexistent_commit.ok)
        self.assertEqual(
            nonexistent_commit.failure.code, "historical_git_object_invalid"
        )

        missing_path = self._run_mutated_case(
            "replay_case_c05.json",
            lambda payload: payload["source_bindings"]["current_state"].update(
                {"original_source_path": "systems/mathematical_research/missing.json"}
            ),
        )
        self.assertFalse(missing_path.ok)
        self.assertEqual(missing_path.failure.code, "historical_git_object_invalid")

        wrong_shadow_commit = copy.deepcopy(self.manifest["shadow_admission"])
        wrong_shadow_commit["before"]["source_commit"] = (
            "0000000000000000000000000000000000000000"
        )
        shadow = replay_shadow_admission(
            REPO_ROOT,
            wrong_shadow_commit,
            fixture_base=FIXTURE_DIR,
        )
        self.assertFalse(shadow.ok)
        self.assertEqual(shadow.failure.code, "shadow_admission_invalid")

        manifest = copy.deepcopy(self.manifest)
        manifest["schema_v1_source"]["source_commit"] = (
            "0000000000000000000000000000000000000000"
        )
        with tempfile.TemporaryDirectory(dir=REPO_ROOT / "artifacts") as directory:
            path = Path(directory) / "manifest.json"
            path.write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            schema_provenance = replay_historical_fixtures(
                REPO_ROOT, manifest_path=path
            )
        self.assertFalse(schema_provenance.ok)
        self.assertEqual(
            schema_provenance.failure.code, "historical_fixture_invalid"
        )

    def test_shadow_admission_rejects_caller_supplied_authority(self) -> None:
        forged = AuthorityVector(
            source_class=SourceClass.LIVE_CANONICAL,
            canonical_state_path="forged.json",
            canonical_state_sha256="0" * 64,
            canonical_schema_version=2,
            validation_contract_sha256="0" * 64,
        )
        with self.assertRaises(TypeError):
            replay_shadow_admission(
                REPO_ROOT,
                self.manifest["shadow_admission"],
                authority_vector=forged,
                fixture_base=FIXTURE_DIR,
            )

    def test_final_authority_reread_rejects_mid_operation_change(self) -> None:
        baseline = historical_replay_module._historical_authority(REPO_ROOT)
        self.assertTrue(baseline.ok, baseline.failure)
        self.assertIsNotNone(baseline.value)
        changed_vector = replace(
            baseline.value,
            canonical_state_sha256="0" * 64,
        )
        changed = OperationResult(
            value=changed_vector,
            authority_vector=changed_vector,
            metrics={"canonical_state_sha256": "0" * 64},
        )

        for label, operation in (
            (
                "standalone",
                lambda: replay_historical_case(
                    REPO_ROOT, FIXTURE_DIR / "replay_case_c05.json"
                ),
            ),
            ("suite", lambda: replay_historical_fixtures(REPO_ROOT)),
        ):
            with self.subTest(label=label), patch.object(
                historical_replay_module,
                "_historical_authority",
                side_effect=(baseline, changed),
            ):
                result = operation()
            self.assertFalse(result.ok)
            self.assertEqual(result.failure.code, "authority_surface_changed")

    def test_scope_lifecycle_verdict_and_dependency_mutations_fail(self) -> None:
        mutations = (
            (
                "scope",
                "replay_case_gates.json",
                "counterexample.CE-001",
                lambda value: value.update({"exact_scope": "broadened without source"}),
            ),
            (
                "lifecycle",
                "replay_case_lifecycle.json",
                "claim.C-13",
                lambda value: value.update({"status": "active"}),
            ),
            (
                "verdict",
                "replay_case_c05.json",
                "claim.C-05",
                lambda value: value.update({"audit_verdict": "verified"}),
            ),
            (
                "dependency",
                "replay_case_c05.json",
                "claim.C-05",
                lambda value: value.update({"depends_on": []}),
            ),
        )
        for label, filename, slice_id, mutate_value in mutations:
            with self.subTest(label=label):
                def mutate(payload, sid=slice_id, fn=mutate_value):
                    item = _slice(payload, sid)
                    fn(item["value"])
                    _refresh_slice_digest(item)

                operation = self._run_mutated_case(filename, mutate)
                self.assertFalse(operation.ok)
                self.assertEqual(
                    operation.failure.code, "historical_slice_source_mismatch"
                )

    def test_t001_project_date_and_dag_mutations_fail_shadow_admission(self) -> None:
        # T-001 statement and project.as_of are allowlisted pointers, so their
        # exact fixture byte bindings—not pointer names alone—must reject a
        # different value.
        for label, mutate_after in (
            (
                "T-001",
                lambda state: next(
                    item for item in state["claims"] if item["id"] == "claim.T-001"
                ).update({"statement": "different allowlisted value"}),
            ),
            (
                "project date",
                lambda state: state["project"].update({"as_of": "2099-01-01"}),
            ),
        ):
            with self.subTest(label=label):
                mutated = copy.deepcopy(self.after)
                mutate_after(mutated)
                with tempfile.TemporaryDirectory(
                    dir=REPO_ROOT / "artifacts"
                ) as directory:
                    root = Path(directory)
                    before_path = root / "before.json"
                    after_path = root / "after.json"
                    before_path.write_bytes(self.before_raw)
                    after_path.write_text(
                        json.dumps(mutated, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8",
                    )
                    spec = copy.deepcopy(self.manifest["shadow_admission"])
                    spec["before"]["fixture_path"] = str(before_path)
                    spec["after"]["fixture_path"] = str(after_path)
                    operation = replay_shadow_admission(
                        REPO_ROOT, spec, verify_git=False, fixture_base=root
                    )
                self.assertFalse(operation.ok)
                self.assertEqual(
                    operation.failure.code, "historical_source_digest_mismatch"
                )

        # An attacker who rewrites the digest as well still cannot introduce
        # an unallowlisted DAG change.
        mutated = copy.deepcopy(self.after)
        mutated["dag"]["nodes"][0]["status"] = "closed"
        with tempfile.TemporaryDirectory(dir=REPO_ROOT / "artifacts") as directory:
            root = Path(directory)
            before_path = root / "before.json"
            after_path = root / "after.json"
            before_path.write_bytes(self.before_raw)
            after_raw = (json.dumps(mutated, ensure_ascii=False, indent=2) + "\n").encode(
                "utf-8"
            )
            after_path.write_bytes(after_raw)
            spec = copy.deepcopy(self.manifest["shadow_admission"])
            spec["before"]["fixture_path"] = str(before_path)
            spec["after"]["fixture_path"] = str(after_path)
            spec["after"]["whole_source_sha256"] = hashlib.sha256(after_raw).hexdigest()
            spec["after"]["fixture_byte_sha256"] = hashlib.sha256(after_raw).hexdigest()
            spec["after"]["canonical_document_sha256"] = hashlib.sha256(
                canonical_json_bytes(mutated)
            ).hexdigest()
            operation = replay_shadow_admission(
                REPO_ROOT, spec, verify_git=False, fixture_base=root
            )
        self.assertFalse(operation.ok)
        self.assertEqual(operation.failure.code, "shadow_admission_delta_mismatch")

    def test_selected_field_only_shadow_reconstruction_is_rejected(self) -> None:
        def selected(document: dict) -> dict:
            reduced = copy.deepcopy(document)
            for key in ("status_model", "canonical_objects", "counterexamples", "sources"):
                reduced.pop(key)
            reduced["claims"] = [
                item
                for item in reduced["claims"]
                if item["id"] in {"claim.T-001", "claim.C-44"}
            ]
            reduced["audit_receipts"] = [
                item
                for item in reduced["audit_receipts"]
                if item["id"] == "receipt.native_campaign_015_2026_07_15"
            ]
            return reduced

        before = selected(self.before)
        after = selected(self.after)
        direct = check_shadow_transition(
            before, before if before == after else after, self.manifest["shadow_admission"]
        )
        self.assertFalse(direct.ok)
        self.assertEqual(direct.failure.code, "shadow_admission_incomplete_state")

        with tempfile.TemporaryDirectory(dir=REPO_ROOT / "artifacts") as directory:
            root = Path(directory)
            before_path = root / "before.json"
            after_path = root / "after.json"
            before_raw = (json.dumps(before, ensure_ascii=False, indent=2) + "\n").encode(
                "utf-8"
            )
            after_raw = (json.dumps(after, ensure_ascii=False, indent=2) + "\n").encode(
                "utf-8"
            )
            before_path.write_bytes(before_raw)
            after_path.write_bytes(after_raw)
            spec = copy.deepcopy(self.manifest["shadow_admission"])
            for side, path, raw in (
                ("before", before_path, before_raw),
                ("after", after_path, after_raw),
            ):
                spec[side]["fixture_path"] = str(path)
                spec[side]["whole_source_sha256"] = hashlib.sha256(raw).hexdigest()
                spec[side]["fixture_byte_sha256"] = hashlib.sha256(raw).hexdigest()
            replay = replay_shadow_admission(
                REPO_ROOT, spec, verify_git=False, fixture_base=root
            )
        self.assertFalse(replay.ok)
        self.assertEqual(replay.failure.code, "shadow_admission_incomplete_state")

    def test_validator_valid_abridged_shadow_is_rejected_by_document_digest(self) -> None:
        before = copy.deepcopy(self.before)
        after = copy.deepcopy(self.after)
        removed_id = "receipt.process_semantics_hardening_2026_07_14"
        for document in (before, after):
            document["audit_receipts"] = [
                item for item in document["audit_receipts"] if item["id"] != removed_id
            ]
        operation = check_shadow_transition(
            before, after, self.manifest["shadow_admission"]
        )
        self.assertFalse(operation.ok)
        self.assertEqual(operation.failure.code, "shadow_admission_source_mismatch")

    def test_duplicate_and_nonfinite_case_json_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            duplicate = Path(directory) / "duplicate.json"
            duplicate.write_bytes(b'{"fixture_schema_version":1,"fixture_schema_version":1}')
            result = replay_historical_case(REPO_ROOT, duplicate)
            self.assertFalse(result.ok)
            self.assertEqual(result.failure.code, "historical_fixture_invalid")

            nonfinite = Path(directory) / "nonfinite.json"
            nonfinite.write_bytes(b'{"fixture_schema_version":NaN}')
            result = replay_historical_case(REPO_ROOT, nonfinite)
            self.assertFalse(result.ok)
            self.assertEqual(result.failure.code, "historical_fixture_invalid")


if __name__ == "__main__":
    unittest.main()
