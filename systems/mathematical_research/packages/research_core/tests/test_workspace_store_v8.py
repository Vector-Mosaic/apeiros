from __future__ import annotations

import sys
import unittest
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
WORKSTATION_PACKAGES = REPO_ROOT / "systems" / "workstation_control" / "packages"
for value in (PACKAGE_ROOT, WORKSTATION_PACKAGES, Path(__file__).resolve().parent):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from research_core.mission_attempt_runtime import _prepared_material  # noqa: E402
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.workspace_store import (  # noqa: E402
    AuxiliaryTable,
    _attempt_auxiliary_projection,
)
from test_mission_model import MissionModelTests  # noqa: E402


class WorkspaceStoreV8ProjectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture_owner = MissionModelTests()
        self.addCleanup(self.fixture_owner.doCleanups)
        fixture = self.fixture_owner.prepared_current_attempt_fixture()
        fence, _active = fixture["adapter"].journal.get_fence(
            fixture["intent"].document["provider_fence_id"]
        )
        self.binding, self.receipt, self.allocation = _prepared_material(
            fixture["intent"],
            fence,
            fixture["record"],
            mission_bundle=fixture["mission"],
            adapter=fixture["adapter"],
        )

    def test_current_prepared_attempt_projects_exact_atomic_three_row_contract(self) -> None:
        projection = _attempt_auxiliary_projection(
            self.binding,
            command_id="workspace-v8.projection",
            prepared_receipt=self.receipt,
            allocation=self.allocation,
        )
        self.assertEqual(
            {table for table, _identity in projection},
            {
                AuxiliaryTable.SESSION_ATTEMPT_ALLOCATION,
                AuxiliaryTable.SESSION_ATTEMPT_BINDING,
                AuxiliaryTable.PREPARED_ATTEMPT_RECEIPT,
            },
        )
        binding = projection[
            (AuxiliaryTable.SESSION_ATTEMPT_BINDING, self.binding.binding_id)
        ]
        receipt = projection[
            (AuxiliaryTable.PREPARED_ATTEMPT_RECEIPT, self.binding.attempt_id)
        ]
        allocation = projection[
            (AuxiliaryTable.SESSION_ATTEMPT_ALLOCATION, self.binding.allocation_id)
        ]
        self.assertEqual(binding["binding_contract_version"], 8)
        self.assertEqual(binding["workstation_journal_schema_version"], 6)
        self.assertEqual(receipt["receipt_contract_version"], 2)
        self.assertEqual(receipt["receipt_sha256"], self.binding.prepared_receipt_sha256)
        self.assertEqual(allocation["allocation_sha256"], self.binding.allocation_sha256)

    def test_current_prepared_attempt_rejects_allocation_digest_drift(self) -> None:
        allocation = deep_thaw(self.allocation)
        allocation["resource_envelope"]["memory_mb"] += 1
        with self.assertRaisesRegex(ValueError, "resource_envelope digest"):
            _attempt_auxiliary_projection(
                self.binding,
                command_id="workspace-v8.drift",
                prepared_receipt=self.receipt,
                allocation=allocation,
            )


if __name__ == "__main__":
    unittest.main()
