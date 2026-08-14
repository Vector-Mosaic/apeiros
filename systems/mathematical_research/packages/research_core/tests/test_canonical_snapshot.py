from __future__ import annotations

import copy
import hashlib
import pickle
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

import research_core.canonical_snapshot as snapshot_module  # noqa: E402
from research_core.canonical_snapshot import (  # noqa: E402
    AUTHORITY_DOCUMENT_PATHS,
    CANONICAL_CAMPAIGN_REPO_PATH,
    CANONICAL_PROTOCOL_REPO_PATH,
    CANONICAL_STATE_REPO_PATH,
    STATE_SCHEMA_REPO_PATH,
    VALIDATION_CONTRACT_REPO_PATHS,
    WORKBENCH_SCHEMA_REPO_PATH,
    load_canonical_snapshot,
    load_legacy_campaign_snapshot,
    load_legacy_campaign_snapshot_from_git_commit,
    normalized_state_digest,
    validation_contract_digest,
    verify_snapshot_current,
)
from research_core.research_model import (  # noqa: E402
    AuthorityVector,
    CanonicalStateSnapshot,
    SourceClass,
    TypedReference,
    deep_freeze,
    deep_thaw,
)
from research_core.validator import Finding, ValidationResult  # noqa: E402


def _git(root: Path, *arguments: str) -> bytes:
    completed = subprocess.run(
        ["git", "-C", str(root), *arguments],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if completed.returncode != 0:
        raise AssertionError(
            f"git {' '.join(arguments)} failed: "
            f"{completed.stderr.decode('utf-8', errors='replace')}"
        )
    return completed.stdout


def _required_historical_paths() -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            (
                CANONICAL_STATE_REPO_PATH,
                CANONICAL_CAMPAIGN_REPO_PATH,
                CANONICAL_PROTOCOL_REPO_PATH,
                STATE_SCHEMA_REPO_PATH,
                WORKBENCH_SCHEMA_REPO_PATH,
                *VALIDATION_CONTRACT_REPO_PATHS,
                *AUTHORITY_DOCUMENT_PATHS.values(),
            )
        )
    )


def _seed_exact_commit_repository(root: Path) -> str:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "--quiet")
    _git(root, "config", "user.name", "Canonical Snapshot Test")
    _git(root, "config", "user.email", "canonical-snapshot@example.invalid")
    _git(root, "config", "core.autocrlf", "false")
    source_commit = _git(REPO_ROOT, "rev-parse", "HEAD").decode("ascii").strip()
    for repo_path in _required_historical_paths():
        destination = root / repo_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(_git(REPO_ROOT, "show", f"{source_commit}:{repo_path}"))
    _git(root, "add", "--", ".")
    _git(root, "commit", "--quiet", "-m", "exact canonical snapshot fixture")
    return _git(root, "rev-parse", "HEAD").decode("ascii").strip()


class CanonicalSnapshotTests(unittest.TestCase):
    def test_live_snapshot_is_exact_authorized_and_deeply_immutable(self) -> None:
        result = load_canonical_snapshot(REPO_ROOT)
        self.assertTrue(result.ok, result.failure)
        snapshot = result.value
        assert snapshot is not None
        self.assertIs(type(snapshot), CanonicalStateSnapshot)
        snapshot.verify_issued()
        state_path = (REPO_ROOT / CANONICAL_STATE_REPO_PATH).resolve()
        self.assertEqual(snapshot.authorized_path, state_path)
        self.assertEqual(snapshot.raw_sha256, hashlib.sha256(state_path.read_bytes()).hexdigest())
        self.assertEqual(snapshot.schema_version, 2)
        self.assertEqual(snapshot.authority_vector.source_class, SourceClass.LIVE_CANONICAL)
        self.assertEqual(snapshot.validation_contract_sha256, validation_contract_digest(REPO_ROOT))
        self.assertIsInstance(snapshot.state, MappingProxyType)
        self.assertIsInstance(snapshot.state["claims"], tuple)
        self.assertIsInstance(snapshot.state["claims"][0], MappingProxyType)
        with self.assertRaises(TypeError):
            snapshot.state["project"] = {}  # type: ignore[index]
        with self.assertRaises(TypeError):
            snapshot.state["claims"][0]["title"] = "mutated"  # type: ignore[index]
        with self.assertRaises(TypeError):
            snapshot.validation.counts["claims"] = 999  # type: ignore[index]
        self.assertFalse(hasattr(snapshot, "write"))
        self.assertFalse(hasattr(snapshot, "save"))

    def test_snapshot_issuance_rejects_construction_replacement_and_tamper(self) -> None:
        loaded = load_canonical_snapshot(REPO_ROOT)
        self.assertTrue(loaded.ok, loaded.failure)
        snapshot = loaded.value
        assert snapshot is not None
        with self.assertRaisesRegex(ValueError, "issued only by the canonical loader"):
            CanonicalStateSnapshot(
                authority_vector=snapshot.authority_vector,
                authorized_path=snapshot.authorized_path,
                raw_sha256=snapshot.raw_sha256,
                schema_version=snapshot.schema_version,
                validation_contract_sha256=snapshot.validation_contract_sha256,
                state=snapshot.state,
                validation=snapshot.validation,
                normalized_digest=snapshot.normalized_digest,
                repo_root=snapshot.repo_root,
            )

        document = deep_thaw(loaded.value.state)
        document["project"]["proof_status"] = "proved"
        with self.assertRaisesRegex(ValueError, "issued only by the canonical loader"):
            replace(
                loaded.value,
                state=document,
                normalized_digest=normalized_state_digest(document),
            )
        with self.assertRaisesRegex(ValueError, "issued only by the canonical loader"):
            replace(loaded.value)

        object.__setattr__(snapshot, "normalized_digest", "0" * 64)
        with self.assertRaisesRegex(ValueError, "issuer seal is stale"):
            snapshot.verify_issued()
        failure = verify_snapshot_current(snapshot)
        self.assertIsNotNone(failure)
        self.assertEqual(failure.code, "canonical_source_not_authoritative")

    def test_behavioral_lookalikes_fail_before_live_currentness_branching(self) -> None:
        loaded = load_canonical_snapshot(REPO_ROOT)
        self.assertTrue(loaded.ok, loaded.failure)
        snapshot = loaded.value
        assert snapshot is not None

        class ShadowAuthorityVector:
            def __init__(self, original: AuthorityVector) -> None:
                self.original = original

            @property
            def source_class(self) -> SourceClass:
                return SourceClass.SYNTHETIC_FIXTURE

            def __getattr__(self, name: str) -> object:
                return getattr(self.original, name)

            def to_mapping(self) -> dict[str, object]:
                return self.original.to_mapping()

        shadow_vector = ShadowAuthorityVector(snapshot.authority_vector)
        with self.assertRaisesRegex(ValueError, "issued only by the canonical loader"):
            replace(snapshot, authority_vector=shadow_vector)  # type: ignore[arg-type]

        forged_vector = copy.copy(snapshot)
        object.__setattr__(forged_vector, "authority_vector", shadow_vector)
        with self.assertRaisesRegex(TypeError, "exact AuthorityVector"):
            forged_vector.verify_issued()
        vector_failure = verify_snapshot_current(forged_vector)
        self.assertIsNotNone(vector_failure)
        self.assertEqual(vector_failure.code, "canonical_source_not_authoritative")
        self.assertIn("exact AuthorityVector", vector_failure.message)

        class ShadowValidationResult:
            def __init__(self, original: ValidationResult) -> None:
                self.findings = original.findings
                self.counts = original.counts

        shadow_validation = ShadowValidationResult(snapshot.validation)
        with self.assertRaisesRegex(ValueError, "issued only by the canonical loader"):
            replace(snapshot, validation=shadow_validation)

        forged_validation = copy.copy(snapshot)
        object.__setattr__(forged_validation, "validation", shadow_validation)
        with self.assertRaisesRegex(TypeError, "validation is not exact"):
            forged_validation.verify_issued()
        validation_failure = verify_snapshot_current(forged_validation)
        self.assertIsNotNone(validation_failure)
        self.assertEqual(validation_failure.code, "canonical_source_not_authoritative")

    def test_nested_type_mutation_and_copy_cannot_preserve_issuance(self) -> None:
        loaded = load_canonical_snapshot(REPO_ROOT)
        self.assertTrue(loaded.ok, loaded.failure)
        snapshot = loaded.value
        assert snapshot is not None

        class ShadowSourceClass:
            value = SourceClass.LIVE_CANONICAL.value

        vector_copy = replace(snapshot.authority_vector)
        forged_vector = copy.copy(snapshot)
        object.__setattr__(forged_vector, "authority_vector", vector_copy)
        forged_vector.verify_issued()
        object.__setattr__(vector_copy, "source_class", ShadowSourceClass())
        with self.assertRaisesRegex(TypeError, "source class is not exact"):
            forged_vector.verify_issued()
        self.assertIsNotNone(verify_snapshot_current(forged_vector))

        validation_copy = ValidationResult(
            findings=snapshot.validation.findings,
            counts=snapshot.validation.counts,
        )
        forged_validation = copy.copy(snapshot)
        object.__setattr__(forged_validation, "validation", validation_copy)
        forged_validation.verify_issued()
        object.__setattr__(validation_copy, "counts", dict(validation_copy.counts))
        with self.assertRaisesRegex(TypeError, "counts are not immutable"):
            forged_validation.verify_issued()

        class ShadowFinding(Finding):
            pass

        forged_finding = copy.copy(snapshot)
        object.__setattr__(
            forged_finding,
            "validation",
            ValidationResult(
                findings=(ShadowFinding("INFO", "test", "behavioral lookalike"),),
                counts=snapshot.validation.counts,
            ),
        )
        with self.assertRaisesRegex(TypeError, "validation finding is not exact"):
            forged_finding.verify_issued()

        class ShadowText(str):
            pass

        document = deep_thaw(snapshot.state)
        document["project"]["id"] = ShadowText(document["project"]["id"])
        forged_state = copy.copy(snapshot)
        object.__setattr__(forged_state, "state", deep_freeze(document))
        with self.assertRaisesRegex(TypeError, "value is not exact JSON"):
            forged_state.verify_issued()

        forged_mapping = copy.copy(snapshot)
        object.__setattr__(forged_mapping, "state", dict(snapshot.state))
        with self.assertRaisesRegex(TypeError, "state value is not exact JSON"):
            forged_mapping.verify_issued()

    def test_snapshot_copy_and_serialization_do_not_bypass_issuer_checks(self) -> None:
        loaded = load_canonical_snapshot(REPO_ROOT)
        self.assertTrue(loaded.ok, loaded.failure)
        snapshot = loaded.value
        assert snapshot is not None

        shallow_copy = copy.copy(snapshot)
        self.assertIsNot(shallow_copy, snapshot)
        shallow_copy.verify_issued()
        self.assertIsNone(verify_snapshot_current(shallow_copy))
        object.__setattr__(shallow_copy, "raw_sha256", "0" * 64)
        with self.assertRaisesRegex(ValueError, "issuer seal is stale"):
            shallow_copy.verify_issued()
        snapshot.verify_issued()

        with self.assertRaises(TypeError):
            copy.deepcopy(snapshot)
        with self.assertRaises(TypeError):
            pickle.dumps(snapshot)

    def test_live_source_rejects_alternate_path_but_fixture_classes_do_not_launder(self) -> None:
        canonical = (REPO_ROOT / CANONICAL_STATE_REPO_PATH).read_bytes()
        with tempfile.TemporaryDirectory() as directory:
            clone = Path(directory) / "research_state.json"
            clone.write_bytes(canonical)
            live = load_canonical_snapshot(REPO_ROOT, state_path=clone)
            self.assertFalse(live.ok)
            self.assertEqual(live.failure.code, "canonical_source_not_authoritative")

            synthetic = load_canonical_snapshot(
                REPO_ROOT,
                state_path=clone,
                source_class=SourceClass.SYNTHETIC_FIXTURE,
            )
            self.assertTrue(synthetic.ok, synthetic.failure)
            self.assertEqual(
                synthetic.value.authority_vector.source_class,
                SourceClass.SYNTHETIC_FIXTURE,
            )
            self.assertNotEqual(
                synthetic.value.authority_vector.canonical_state_path,
                CANONICAL_STATE_REPO_PATH,
            )
            historical = load_canonical_snapshot(
                REPO_ROOT,
                state_path=clone,
                source_class=SourceClass.HISTORICAL_FIXTURE,
            )
            self.assertTrue(historical.ok, historical.failure)
            self.assertEqual(
                historical.value.authority_vector.source_class,
                SourceClass.HISTORICAL_FIXTURE,
            )

        invalid = load_canonical_snapshot(REPO_ROOT, source_class="invented")
        self.assertFalse(invalid.ok)
        self.assertEqual(invalid.failure.code, "canonical_source_not_authoritative")

    def test_campaign_snapshot_is_same_buffer_bound_and_deeply_immutable(self) -> None:
        result = load_legacy_campaign_snapshot(REPO_ROOT)
        self.assertTrue(result.ok, result.failure)
        snapshot = result.value
        assert snapshot is not None
        state_raw = (REPO_ROOT / CANONICAL_STATE_REPO_PATH).read_bytes()
        campaign_raw = (REPO_ROOT / CANONICAL_CAMPAIGN_REPO_PATH).read_bytes()
        protocol_raw = (REPO_ROOT / CANONICAL_PROTOCOL_REPO_PATH).read_bytes()
        self.assertEqual(snapshot.canonical_snapshot.raw_sha256, hashlib.sha256(state_raw).hexdigest())
        self.assertEqual(snapshot.campaign_sha256, hashlib.sha256(campaign_raw).hexdigest())
        self.assertEqual(snapshot.protocol_sha256, hashlib.sha256(protocol_raw).hexdigest())
        self.assertEqual(snapshot.campaign_bytes, campaign_raw)
        self.assertEqual(snapshot.protocol_bytes, protocol_raw)
        self.assertEqual(
            snapshot.authority_vector.campaign_sha256, snapshot.campaign_sha256
        )
        self.assertEqual(
            snapshot.authority_vector.protocol_sha256, snapshot.protocol_sha256
        )
        with self.assertRaises(TypeError):
            snapshot.control["campaign_status"] = "running"  # type: ignore[index]

    def test_exact_commit_snapshot_ignores_later_worktree_edits_without_mutation(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source_commit = _seed_exact_commit_repository(root)
            source_status = _git(
                root,
                "show",
                f"{source_commit}:{AUTHORITY_DOCUMENT_PATHS['status_sha256']}",
            )
            current_status = root / AUTHORITY_DOCUMENT_PATHS["status_sha256"]
            current_status.write_bytes(source_status + b"\nlater current-truth edit\n")
            before = _git(root, "status", "--porcelain=v1", "-z")

            result = load_legacy_campaign_snapshot_from_git_commit(
                root,
                source_commit,
            )

            after = _git(root, "status", "--porcelain=v1", "-z")
            self.assertTrue(result.ok, result.failure)
            snapshot = result.value
            assert snapshot is not None
            self.assertEqual(before, after)
            self.assertEqual(snapshot.authority_vector.source_commit, source_commit)
            self.assertEqual(
                snapshot.authority_vector.source_class,
                SourceClass.LIVE_CANONICAL,
            )
            self.assertEqual(
                snapshot.authority_vector.status_sha256,
                hashlib.sha256(source_status).hexdigest(),
            )
            self.assertNotEqual(
                snapshot.authority_vector.status_sha256,
                hashlib.sha256(current_status.read_bytes()).hexdigest(),
            )
            self.assertEqual(
                snapshot.authority_vector.canonical_state_path,
                CANONICAL_STATE_REPO_PATH,
            )
            self.assertEqual(
                snapshot.authority_vector.campaign_path,
                CANONICAL_CAMPAIGN_REPO_PATH,
            )
            self.assertEqual(
                snapshot.authority_vector.protocol_path,
                CANONICAL_PROTOCOL_REPO_PATH,
            )

    def test_exact_commit_snapshot_fails_closed_for_commit_blob_and_data_errors(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source_commit = _seed_exact_commit_repository(root)

            missing_commit = load_legacy_campaign_snapshot_from_git_commit(
                root,
                "0" * len(source_commit),
            )
            self.assertFalse(missing_commit.ok)
            self.assertEqual(
                missing_commit.failure.code,
                "historical_commit_invalid",
            )
            non_exact = load_legacy_campaign_snapshot_from_git_commit(root, "HEAD")
            self.assertFalse(non_exact.ok)
            self.assertEqual(non_exact.failure.code, "historical_commit_invalid")

            (root / WORKBENCH_SCHEMA_REPO_PATH).unlink()
            _git(root, "add", "--all", "--", WORKBENCH_SCHEMA_REPO_PATH)
            _git(root, "commit", "--quiet", "-m", "remove required workbench schema")
            missing_blob_commit = _git(root, "rev-parse", "HEAD").decode("ascii").strip()
            missing_blob = load_legacy_campaign_snapshot_from_git_commit(
                root,
                missing_blob_commit,
            )
            self.assertFalse(missing_blob.ok)
            self.assertEqual(missing_blob.failure.code, "historical_blob_missing")
            self.assertEqual(missing_blob.failure.location, WORKBENCH_SCHEMA_REPO_PATH)

            state_path = root / CANONICAL_STATE_REPO_PATH
            state_path.write_bytes(b"{}\n")
            workbench_path = root / WORKBENCH_SCHEMA_REPO_PATH
            workbench_path.parent.mkdir(parents=True, exist_ok=True)
            workbench_path.write_bytes(
                _git(
                    REPO_ROOT,
                    "show",
                    f"HEAD:{WORKBENCH_SCHEMA_REPO_PATH}",
                )
            )
            _git(root, "add", "--", CANONICAL_STATE_REPO_PATH, WORKBENCH_SCHEMA_REPO_PATH)
            _git(root, "commit", "--quiet", "-m", "invalid canonical state")
            invalid_data_commit = _git(root, "rev-parse", "HEAD").decode("ascii").strip()
            invalid_data = load_legacy_campaign_snapshot_from_git_commit(
                root,
                invalid_data_commit,
            )
            self.assertFalse(invalid_data.ok)
            self.assertIn(
                invalid_data.failure.code,
                {"canonical_state_invalid", "canonical_state_schema_invalid"},
            )

    def test_validation_contract_digest_is_ordered_and_content_sensitive(self) -> None:
        captured = snapshot_module._capture_contract_surfaces(REPO_ROOT)
        baseline = snapshot_module._ordered_contract_digest(REPO_ROOT, captured)
        first = (REPO_ROOT / VALIDATION_CONTRACT_REPO_PATHS[0]).resolve()
        changed = dict(captured)
        changed[first] = captured[first] + b"\n# mutation"
        self.assertNotEqual(
            baseline, snapshot_module._ordered_contract_digest(REPO_ROOT, changed)
        )
        self.assertEqual(baseline, validation_contract_digest(REPO_ROOT))

    def test_final_live_readback_failure_is_returned_as_authority_change(self) -> None:
        failure = snapshot_module._failure(
            "authority_surface_changed", "test", "simulated readback drift"
        )
        with patch.object(snapshot_module, "_ensure_unchanged", return_value=failure):
            result = load_canonical_snapshot(REPO_ROOT)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "authority_surface_changed")

    def test_typed_reference_has_stable_namespace_key(self) -> None:
        reference = TypedReference("claim", "claim.C-01")
        self.assertEqual(reference.key, "claim:claim.C-01")
        self.assertEqual(reference.to_mapping(), {"kind": "claim", "id": "claim.C-01"})
        with self.assertRaises(ValueError):
            TypedReference("", "claim.C-01")


if __name__ == "__main__":
    unittest.main()
