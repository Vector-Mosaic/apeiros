from __future__ import annotations

import hashlib
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.qualification_controller import (  # noqa: E402
    package_purported_complete_route,
)
from research_core.workspace_paths import WorkspacePaths  # noqa: E402
from research_core.workspace_store import (  # noqa: E402
    WorkspaceIntegrityError,
    WorkspaceStore,
    _research_control_a1_intakes,
)


def _digest(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def _json(value: object) -> str:
    return canonical_json_bytes(value).decode("utf-8")


class PreCard11CompleteRouteIntakeTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = WorkspaceStore.initialize(
            WorkspacePaths.from_root(Path(temporary.name) / "workspace"),
            project_id="project.rh",
            canonical_authority={
                "source_class": "synthetic_fixture",
                "canonical_state_sha256": "a" * 64,
                "canonical_schema_version": 2,
            },
            actor="pre-card11-a1-fixture",
        )

    def _insert_incomplete_route(
        self,
        *,
        evidence_id: str,
        subject: dict[str, object],
        availability_state: str,
    ) -> sqlite3.Connection:
        connection = sqlite3.connect(self.store.paths.database)
        connection.row_factory = sqlite3.Row
        self.addCleanup(connection.close)
        payload_digest = _digest(f"payload:{evidence_id}:{availability_state}")
        connection.execute(
            "INSERT INTO evidence_item_revision("
            "evidence_id, revision, subtype, subject_json, exact_scope_json, rigor, "
            "limitations_json, non_inferences_json, security_json, retention_json, "
            "availability_state, canonical_effect, payload_digest, created_at) "
            "VALUES (?, 1, 'purported_complete_route', ?, ?, 'unverified_claim', "
            "?, ?, ?, ?, ?, 'none', ?, ?)",
            (
                evidence_id,
                _json(subject),
                _json({"scope": "pre-card11-invalid-fixture"}),
                _json(["not independently reviewed"]),
                _json(["does not establish RH"]),
                _json({"classification": "sensitive"}),
                _json({"policy": "retain"}),
                availability_state,
                payload_digest,
                "2026-08-06T00:00:00+00:00",
            ),
        )
        connection.execute(
            "INSERT INTO evidence_item_head("
            "evidence_id, revision, payload_digest, project_commit_no) "
            "VALUES (?, 1, ?, 0)",
            (evidence_id, payload_digest),
        )
        connection.commit()
        return connection

    def _package(self):
        return package_purported_complete_route(
            project_id="project.rh",
            canonical_authority_digest=_digest("canonical"),
            artifact_digest=_digest("artifact"),
            artifact_byte_length=4096,
            media_type="text/markdown",
            claimed_scope=("scope.rh",),
            candidate_id="candidate.rh.001",
            uncertainty_code="unverified_candidate",
        )

    def test_pending_route_evidence_never_projects_as_a_valid_intake(self) -> None:
        package = self._package()
        connection = self._insert_incomplete_route(
            evidence_id=package.ids.evidence_id,
            subject=dict(package.evidence_subject()),
            availability_state="pending_closure",
        )

        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "not one verified proof-neutral revision",
        ):
            _research_control_a1_intakes(connection)

    def test_mismatched_subject_never_projects_as_a_valid_intake(self) -> None:
        package = self._package()
        subject = dict(package.evidence_subject())
        subject["expected_hold_id"] = "hold:wrong"
        connection = self._insert_incomplete_route(
            evidence_id=package.ids.evidence_id,
            subject=subject,
            availability_state="verified_available",
        )

        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "does not bind canonical route IDs",
        ):
            _research_control_a1_intakes(connection)

    def test_noncanonical_route_evidence_id_is_fail_closed(self) -> None:
        package = self._package()
        connection = self._insert_incomplete_route(
            evidence_id="evidence:purported-complete:not-a-digest",
            subject=dict(package.evidence_subject()),
            availability_state="verified_available",
        )

        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "has no package SHA-256",
        ):
            _research_control_a1_intakes(connection)


if __name__ == "__main__":
    unittest.main()
