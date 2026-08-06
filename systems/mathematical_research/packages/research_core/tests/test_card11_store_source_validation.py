from __future__ import annotations

import hashlib
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.workspace_store import (  # noqa: E402
    AuxiliaryTable,
    AuxiliaryWrite,
    EvidenceHeadAdvance,
    RevisionCommandFamily,
    _validate_source_to_writes,
    _validate_typed_source_command_binding,
)


class _Capability:
    command_id = "card11.command.1"
    project_id = "riemann_hypothesis"
    root_identity = "1" * 64
    expected_project_commit = 0
    expected_root_digest = "2" * 64
    canonical_authority_digest = "3" * 64
    operation_id = "card11.operation.1"

    def verify_issued(self) -> None:
        return None


class _Member:
    def __init__(self, kind: str, member_id: str, revision: int | None) -> None:
        self.kind = kind
        self.member_id = member_id
        self.revision = revision

    def to_payload(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "member_id": self.member_id,
            "revision": self.revision,
        }


class _Evidence:
    evidence_id = "evidence.card11.campaign"
    revision = 1
    subtype = "administrative_import"
    subject = {"kind": "campaign_v4"}
    exact_scope = "current Campaign slot"
    rigor = "administrative"
    limitations = ("proof-neutral",)
    non_inferences = ("does not establish RH",)
    security_classification = "internal"
    retention = "card11-qualification"

    def to_payload(self) -> dict[str, object]:
        return {
            "evidence_id": self.evidence_id,
            "revision": self.revision,
            "subtype": self.subtype,
            "subject": self.subject,
            "exact_scope": self.exact_scope,
        }


class _Observation:
    compatibility_version = 2
    campaign_sha256 = "4" * 64
    protocol_sha256 = "5" * 64
    digest_sha256 = "6" * 64
    card11_binding = {
        "campaign_source_path": "docs/systems/mathematical_research/Campaign.json",
        "protocol_source_path": "docs/systems/mathematical_research/Protocol.md",
        "pushed_commit": "7" * 40,
        "campaign_schema_version": 4,
        "campaign_status": "idle",
        "canonical_authority_digest": "3" * 64,
        "canonical_project_ref": "project.riemann_hypothesis",
        "source_blob_sha256": "8" * 64,
        "administrative_evidence_ref": "evidence.card11.campaign@1",
        "administrative_closure_ref": "closure.card11.campaign",
        "administrative_closure_sha256": "9" * 64,
    }

    def to_mapping(self) -> dict[str, object]:
        return {
            "compatibility_version": self.compatibility_version,
            "digest_sha256": self.digest_sha256,
        }


def _source() -> SimpleNamespace:
    evidence = _Evidence()
    blob = SimpleNamespace(
        sha256="8" * 64,
        length=17,
        media_type="application/json",
        encoding="utf-8",
        logical_path="cas/88/" + "8" * 62,
        first_verified_at="2026-08-06T00:00:00Z",
        last_verified_at="2026-08-06T00:00:00Z",
    )
    closure = SimpleNamespace(
        closure_id="closure.card11.campaign",
        manifest_sha256="9" * 64,
        root=SimpleNamespace(target_kind="campaign_observation"),
        members=(
            _Member("blob", blob.sha256, None),
            _Member("evidence", evidence.evidence_id, evidence.revision),
        ),
        to_payload=lambda: {
            "closure_id": "closure.card11.campaign",
            "root": {"target_kind": "campaign_observation"},
        },
    )
    return SimpleNamespace(
        operation_id="card11.operation.1",
        activation_plan_digest="a" * 64,
        observation=_Observation(),
        closure=closure,
        evidence=evidence,
        blob=blob,
        provenance={
            "provenance_id": "provenance.card11.1",
            "evidence_id": evidence.evidence_id,
        },
        independence={
            "disclosure_id": "independence.card11.1",
            "evidence_id": evidence.evidence_id,
        },
        import_manifest_digest="b" * 64,
        capability=_Capability(),
    )


def _request(source: SimpleNamespace) -> dict[str, object]:
    return {
        "operation_id": source.operation_id,
        "activation_plan_digest": source.activation_plan_digest,
        "observation_digest": source.observation.digest_sha256,
        "closure_id": source.closure.closure_id,
        "closure_digest": source.closure.manifest_sha256,
        "evidence_id": source.evidence.evidence_id,
        "evidence_revision": source.evidence.revision,
        "source_blob_sha256": source.blob.sha256,
        "import_manifest_digest": source.import_manifest_digest,
        "canonical_effect": "none",
        "coordination_effect": "none",
        "mathematical_effect": "none",
    }


def _rows(source: SimpleNamespace) -> tuple[AuxiliaryWrite, ...]:
    evidence_digest = hashlib.sha256(
        canonical_json_bytes(source.evidence.to_payload())
    ).hexdigest()
    binding = source.observation.card11_binding
    return (
        AuxiliaryWrite(
            AuxiliaryTable.BLOB,
            {
                "sha256": source.blob.sha256,
                "byte_length": source.blob.length,
                "media_type": source.blob.media_type,
                "encoding": source.blob.encoding,
                "integrity_state": "verified",
                "availability_state": "verified_available",
                "logical_cas_path": source.blob.logical_path,
                "first_verified_at": source.blob.first_verified_at,
                "last_verified_at": source.blob.last_verified_at,
                "quarantine_state": "clear",
            },
        ),
        AuxiliaryWrite(
            AuxiliaryTable.EVIDENCE_ITEM_REVISION,
            {
                "evidence_id": source.evidence.evidence_id,
                "revision": source.evidence.revision,
                "subtype": source.evidence.subtype,
                "subject_json": source.evidence.subject,
                "exact_scope_json": {"scope": source.evidence.exact_scope},
                "rigor": source.evidence.rigor,
                "limitations_json": list(source.evidence.limitations),
                "non_inferences_json": list(source.evidence.non_inferences),
                "security_json": {
                    "classification": source.evidence.security_classification
                },
                "retention_json": {"policy": source.evidence.retention},
                "availability_state": "verified_available",
                "payload_digest": evidence_digest,
            },
        ),
        AuxiliaryWrite(
            AuxiliaryTable.EVIDENCE_BLOB,
            {
                "evidence_id": source.evidence.evidence_id,
                "evidence_revision": source.evidence.revision,
                "ordinal": 0,
                "role": "primary",
                "blob_sha256": source.blob.sha256,
            },
        ),
        AuxiliaryWrite(AuxiliaryTable.PROVENANCE_EVENT, source.provenance),
        AuxiliaryWrite(AuxiliaryTable.INDEPENDENCE_DISCLOSURE, source.independence),
        AuxiliaryWrite(
            AuxiliaryTable.CLOSURE_MANIFEST,
            {
                "closure_id": source.closure.closure_id,
                "root_kind": source.closure.root.target_kind,
                "root_digest": source.closure.manifest_sha256,
                "members_json": [member.to_payload() for member in source.closure.members],
                "contract_json": source.closure.to_payload(),
            },
        ),
        AuxiliaryWrite(
            AuxiliaryTable.CARD11_ACTIVATION_BINDING,
            {
                "operation_id": source.operation_id,
                "activation_plan_digest": source.activation_plan_digest,
                "observation_digest": source.observation.digest_sha256,
                "closure_id": source.closure.closure_id,
                "closure_digest": source.closure.manifest_sha256,
                "import_manifest_digest": source.import_manifest_digest,
                "source_blob_sha256": source.blob.sha256,
            },
        ),
        AuxiliaryWrite(
            AuxiliaryTable.CARD11_CAMPAIGN_OBSERVATION,
            {
                "operation_id": source.operation_id,
                "compatibility_version": source.observation.compatibility_version,
                "source_path": binding["campaign_source_path"],
                "source_commit": binding["pushed_commit"],
                "campaign_sha256": source.observation.campaign_sha256,
                "campaign_schema_version": binding["campaign_schema_version"],
                "campaign_status": binding["campaign_status"],
                "protocol_path": binding["protocol_source_path"],
                "protocol_sha256": source.observation.protocol_sha256,
                "canonical_authority_digest": binding["canonical_authority_digest"],
                "project_ref": binding["canonical_project_ref"],
                "observation_json": source.observation.to_mapping(),
                "observation_digest": source.observation.digest_sha256,
                "closure_id": source.closure.closure_id,
                "source_blob_sha256": source.blob.sha256,
            },
        ),
    )


class Card11StoreSourceValidationTests(unittest.TestCase):
    def test_command_binding_reaches_the_exact_card11_branch(self) -> None:
        source = _source()
        _validate_typed_source_command_binding(
            family=RevisionCommandFamily.CARD11,
            source=source,
            source_digest="c" * 64,
            project_id="riemann_hypothesis",
            root_identity="1" * 64,
            actor="fixture",
            expected_project_commit=0,
            expected_root_digest="2" * 64,
            expected_canonical_authority_digest="3" * 64,
            command_id="card11.command.1",
            command_kind="activate_campaign_observer",
            request=_request(source),
            authorization=None,
        )

        changed = _request(source)
        changed["mathematical_effect"] = "claim_promoted"
        with self.assertRaisesRegex(ValueError, "exact activation source"):
            _validate_typed_source_command_binding(
                family=RevisionCommandFamily.CARD11,
                source=source,
                source_digest="c" * 64,
                project_id="riemann_hypothesis",
                root_identity="1" * 64,
                actor="fixture",
                expected_project_commit=0,
                expected_root_digest="2" * 64,
                expected_canonical_authority_digest="3" * 64,
                command_id="card11.command.1",
                command_kind="activate_campaign_observer",
                request=changed,
                authorization=None,
            )

    def test_source_projection_validates_six_evidence_rows_and_two_bindings(self) -> None:
        source = _source()
        rows = _rows(source)
        advance = EvidenceHeadAdvance(
            evidence_id=source.evidence.evidence_id,
            target_revision=1,
            target_payload_digest="d" * 64,
        )
        with patch(
            "research_core.workspace_store._validate_evidence_source_writes"
        ) as evidence_validator:
            _validate_source_to_writes(
                family=RevisionCommandFamily.CARD11,
                source=source,
                command_id="card11.command.1",
                command_kind="activate_campaign_observer",
                writes=(),
                auxiliary_writes=rows,
                evidence_head_advances=(advance,),
            )
        evidence_validator.assert_called_once()
        evidence_arguments = evidence_validator.call_args.args
        self.assertIs(evidence_arguments[0], source.closure)
        self.assertEqual(len(evidence_arguments[1]), 6)
        self.assertEqual(
            {item.table for item in evidence_arguments[1]},
            {
                AuxiliaryTable.BLOB,
                AuxiliaryTable.EVIDENCE_ITEM_REVISION,
                AuxiliaryTable.EVIDENCE_BLOB,
                AuxiliaryTable.PROVENANCE_EVENT,
                AuxiliaryTable.INDEPENDENCE_DISCLOSURE,
                AuxiliaryTable.CLOSURE_MANIFEST,
            },
        )
        self.assertEqual(evidence_arguments[2], (advance,))

        with patch("research_core.workspace_store._validate_evidence_source_writes"):
            with self.assertRaisesRegex(ValueError, "duplicate row"):
                _validate_source_to_writes(
                    family=RevisionCommandFamily.CARD11,
                    source=source,
                    command_id="card11.command.1",
                    command_kind="activate_campaign_observer",
                    writes=(),
                    auxiliary_writes=rows + (rows[-1],),
                    evidence_head_advances=(advance,),
                )


if __name__ == "__main__":
    unittest.main()
