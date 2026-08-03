from __future__ import annotations

import hashlib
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
    CANONICAL_CAMPAIGN_REPO_PATH,
    CANONICAL_PROTOCOL_REPO_PATH,
    CANONICAL_STATE_REPO_PATH,
    VALIDATION_CONTRACT_REPO_PATHS,
    load_canonical_snapshot,
    load_legacy_campaign_snapshot,
    normalized_state_digest,
    validation_contract_digest,
    verify_snapshot_current,
)
from research_core.research_model import SourceClass, TypedReference, deep_thaw  # noqa: E402


class CanonicalSnapshotTests(unittest.TestCase):
    def test_live_snapshot_is_exact_authorized_and_deeply_immutable(self) -> None:
        result = load_canonical_snapshot(REPO_ROOT)
        self.assertTrue(result.ok, result.failure)
        snapshot = result.value
        assert snapshot is not None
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

    def test_recomputed_forged_snapshot_meaning_cannot_launder_live_authority(self) -> None:
        loaded = load_canonical_snapshot(REPO_ROOT)
        self.assertTrue(loaded.ok, loaded.failure)
        document = deep_thaw(loaded.value.state)
        document["project"]["proof_status"] = "proved"
        forged = replace(
            loaded.value,
            state=document,
            normalized_digest=normalized_state_digest(document),
        )
        failure = verify_snapshot_current(forged)
        self.assertIsNotNone(failure)
        self.assertEqual(failure.code, "canonical_snapshot_mutated")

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
