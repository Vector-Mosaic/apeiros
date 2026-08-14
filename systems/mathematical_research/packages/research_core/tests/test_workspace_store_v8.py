from __future__ import annotations

import hashlib
import sys
import tempfile
import unittest
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
WORKSTATION_PACKAGES = REPO_ROOT / "systems" / "workstation_control" / "packages"
for value in (PACKAGE_ROOT, WORKSTATION_PACKAGES, Path(__file__).resolve().parent):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from research_attempt_adapter import (  # noqa: E402
    AttemptIntent,
    AttemptJournal,
    CancellationPolicy,
    EnforcementLevel,
    ExecutionFence,
    ExecutionPolicyRequirements,
    FakeAttemptProvider,
    FakeProviderBackend,
    FakeSourceVerifier,
    NetworkPolicy,
    ResearchAttemptAdapter,
    ResourceRequest,
    SandboxPolicy,
    sha256_file,
)
from research_core.attempt_contract import PreparedAttemptBinding  # noqa: E402
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.mission_model import derive_current_attempt_allocation  # noqa: E402
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.workspace_store import (  # noqa: E402
    AuxiliaryTable,
    _attempt_auxiliary_projection,
)


def _digest(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


class WorkspaceStoreV8ProjectionTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        work = root / "work"
        work.mkdir()
        prompt = root / "prompt.txt"
        prompt.write_bytes(b"workspace-v8 projection fixture\n")

        provider = FakeAttemptProvider(FakeProviderBackend())
        capability = provider.input_capability(
            "fake-provider.v1",
            "fake-model.v1",
        )
        adapter = ResearchAttemptAdapter(
            AttemptJournal(root / "attempts.sqlite"),
            [provider],
            source_verifier=FakeSourceVerifier(),
        )
        resource_request = ResourceRequest(
            vcpu=1,
            memory_mb=512,
            disk_mb=1024,
            timeout_seconds=60,
            max_output_bytes=1024,
        )
        intent = AttemptIntent(
            intent_id="intent.workspace-v8.1",
            intent_digest=_digest("workspace-v8.intent"),
            project_id="project.workspace-v8",
            project_digest=_digest("workspace-v8.project"),
            mission_id="mission.workspace-v8",
            mission_digest=_digest("workspace-v8.mission"),
            branch_id="branch.workspace-v8",
            branch_digest=_digest("workspace-v8.branch"),
            strategy_id="strategy.workspace-v8",
            strategy_digest=_digest("workspace-v8.strategy"),
            session_id="session.workspace-v8",
            session_digest=_digest("workspace-v8.session"),
            context_id="context.workspace-v8",
            context_digest=_digest("workspace-v8.context"),
            semantic_work_unit_id="unit.workspace-v8",
            semantic_work_unit_digest=_digest("workspace-v8.unit"),
            configuration_id="configuration.workspace-v8",
            configuration_digest=_digest("workspace-v8.configuration"),
            coordination_id="coordination.workspace-v8",
            coordination_digest=_digest("workspace-v8.coordination"),
            authorization_id="authorization.workspace-v8",
            authorization_digest=_digest("workspace-v8.authorization"),
            source_commit="c" * 40,
            source_digest=_digest("workspace-v8.source"),
            provider_id="fake_provider",
            provider_profile="fake-provider.v1",
            model_profile="fake-model.v1",
            reasoning_effort="not_applicable",
            sandbox_policy=SandboxPolicy.READ_ONLY,
            resource_request=resource_request,
            allowed_tools=("python",),
            network_policy=NetworkPolicy.DENIED,
            network_allowlist=(),
            cancellation_policy=CancellationPolicy(),
            execution_policy_requirements=ExecutionPolicyRequirements(
                resource_minimum=EnforcementLevel.HARD,
                tool_minimum=EnforcementLevel.HARD,
                network_minimum=EnforcementLevel.HARD,
                sandbox_minimum=EnforcementLevel.HARD,
            ),
            execution_policy_sha256=_digest("workspace-v8.execution-policy"),
            context_composition_policy_sha256=_digest(
                "workspace-v8.context-policy"
            ),
            provider_input_capability_sha256=capability.digest,
            source_attachments=(),
            working_directory=str(work),
            prompt_path=str(prompt),
            prompt_digest=sha256_file(prompt),
            output_root=str(root / "output"),
        )
        fence = ExecutionFence(
            fence_id="fence.workspace-v8.1",
            provider_id=intent.provider_id,
            coordination_id=intent.coordination_id,
            coordination_digest=intent.coordination_digest,
            authorization_id=intent.authorization_id,
            authorization_digest=intent.authorization_digest,
            source_commit=intent.source_commit,
            source_digest=intent.source_digest,
        )
        adapter.install_fence(fence)
        record = adapter.prepare(intent, fence_id=fence.fence_id)
        self.receipt = adapter.issue_prepared_attempt_receipt(record.attempt_id)

        attempt_policy = {
            "schema_version": 1,
            "max_attempts": 1,
            "retryable_termination_classes": [],
        }
        resource_envelope = {
            "vcpu": resource_request.vcpu,
            "memory_mb": resource_request.memory_mb,
            "disk_mb": resource_request.disk_mb,
            "timeout_seconds": resource_request.timeout_seconds,
            "max_output_bytes": resource_request.max_output_bytes,
        }
        reservation_vector = deep_thaw(
            derive_current_attempt_allocation(
                attempt_policy,
                **resource_envelope,
            )
        )
        resource_enforcement = {
            "sandbox_policy": intent.sandbox_policy.value,
            "allowed_tools": list(intent.allowed_tools),
            "network_policy": intent.network_policy.value,
            "network_allowlist": list(intent.network_allowlist),
            "execution_policy_requirements": {
                "resource_minimum": "hard",
                "tool_minimum": "hard",
                "network_minimum": "hard",
                "sandbox_minimum": "hard",
            },
            "execution_policy_sha256": intent.execution_policy_sha256,
            "provider_input_capability_sha256": (
                intent.provider_input_capability_sha256
            ),
        }
        allocation_body = {
            "allocation_id": f"allocation.{intent.session_id}",
            "allocation_contract_version": 1,
            "intent_id": intent.intent_id,
            "session_id": intent.session_id,
            "session_revision": 1,
            "planned_session_digest": _digest("workspace-v8.session-plan"),
            "attempt_policy": attempt_policy,
            "attempt_policy_sha256": hashlib.sha256(
                canonical_json_bytes(attempt_policy)
            ).hexdigest(),
            "authorization_id": intent.authorization_id,
            "authorization_sha256": intent.authorization_digest,
            "reservation_vector": reservation_vector,
            "reservation_vector_sha256": hashlib.sha256(
                canonical_json_bytes(reservation_vector)
            ).hexdigest(),
            "resource_envelope": resource_envelope,
            "resource_envelope_sha256": hashlib.sha256(
                canonical_json_bytes(resource_envelope)
            ).hexdigest(),
            "resource_enforcement": resource_enforcement,
            "resource_enforcement_sha256": hashlib.sha256(
                canonical_json_bytes(resource_enforcement)
            ).hexdigest(),
        }
        allocation_sha256 = hashlib.sha256(
            canonical_json_bytes(allocation_body)
        ).hexdigest()
        self.allocation = {
            **allocation_body,
            "allocation_sha256": allocation_sha256,
        }
        self.binding = PreparedAttemptBinding(
            contract_version=2,
            binding_id=f"attempt-binding.{record.attempt_id}",
            intent_id=intent.intent_id,
            intent_digest=intent.intent_digest,
            project_id=intent.project_id,
            mission_id=intent.mission_id,
            session_id=intent.session_id,
            session_revision=1,
            attempt_id=self.receipt.attempt_id,
            attempt_chain_id=self.receipt.chain_id,
            attempt_sequence=self.receipt.attempt_sequence,
            previous_attempt_id=self.receipt.previous_attempt_id,
            allocation_id=allocation_body["allocation_id"],
            allocation_sha256=allocation_sha256,
            fence_id=fence.fence_id,
            fence_digest=fence.binding_digest,
            intent_binding_digest=self.receipt.intent_binding_digest,
            journal_record_sha256=self.receipt.journal_record_sha256,
            staged_inventory_sha256=self.receipt.staged_inventory_sha256,
            prepared_receipt_sha256=self.receipt.digest,
            coordination_id=intent.coordination_id,
            coordination_digest=intent.coordination_digest,
            authorization_id=intent.authorization_id,
            authorization_digest=intent.authorization_digest,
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
