from __future__ import annotations

import hashlib
import subprocess
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.context_revision import (  # noqa: E402
    ContextRevisionRecord,
    commit_context_revision,
    issue_context_revision,
    issue_context_revision_v2,
    read_context_revision,
)
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.mission_executive import (  # noqa: E402
    DirectExecutiveEpochAuthority,
    OwnerRevisionRef,
    prepare_direct_executive_epoch_authorized_event,
    prepare_direct_executive_epoch_bound_event,
    reissue_direct_executive_epoch_authority,
)
from research_core.research_model import deep_thaw  # noqa: E402


MISSION_ID = "mission.context"
CONTEXT_ID = "context.direct"


def _digest(value: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _authority(
    *,
    epoch_id: str = "epoch.context.1",
    canonical_authority_digest: str = "c" * 64,
) -> DirectExecutiveEpochAuthority:
    authorized = prepare_direct_executive_epoch_authorized_event(
        executive_epoch_id=epoch_id,
        mission_root=OwnerRevisionRef(
            "mission",
            MISSION_ID,
            1,
            "1" * 64,
        ),
        predecessor_checkpoint=None,
    )
    bound = prepare_direct_executive_epoch_bound_event(
        executive_epoch_id=epoch_id,
        mission_id=MISSION_ID,
        goal_thread_id=f"thread:{epoch_id}",
        workspace_root="C:/work/rh",
    )

    def readback(
        event: Any,
        ordinal: int,
        predecessor: Any,
    ) -> Mapping[str, Any]:
        return {
            "executive_epoch_id": event.executive_epoch_id,
            "event_ordinal": ordinal,
            "mission_id": event.mission_id,
            "project_commit_no": ordinal,
            "event_kind": event.event_kind,
            "event": deep_thaw(event.document),
            "event_digest": event.digest_sha256,
            "predecessor_event_ordinal": None if predecessor is None else 1,
            "predecessor_event_digest": (
                None if predecessor is None else predecessor.digest_sha256
            ),
            "created_actor": "coordinating-codex",
            "created_at": f"2026-08-24T12:00:0{ordinal}Z",
            "row_digest": str(ordinal) * 64,
        }

    return reissue_direct_executive_epoch_authority(
        event_readbacks=(
            readback(authorized, 1, None),
            readback(bound, 2, authorized),
        ),
        project_id="project.rh",
        root_identity="root.rh",
        canonical_authority_digest=canonical_authority_digest,
    )


def _record(
    authority: DirectExecutiveEpochAuthority,
    *,
    purpose: str = "Freeze the exact direct research ground.",
) -> ContextRevisionRecord:
    mission_ref = deep_thaw(authority.mission_root)
    return issue_context_revision(
        authority=authority,
        context_id=CONTEXT_ID,
        purpose=purpose,
        question="Which exact source constrains the current research decision?",
        indispensable_ground=(
            {
                "reference": mission_ref,
                "why": "it is the current Mission semantic root",
            },
        ),
        owner_source_references=(
            {
                "reference": mission_ref,
                "retrieval": "direct current Mission owner revision",
                "provenance": "active Executive Epoch Mission root",
            },
        ),
        known_omissions=("unrelated proof programs",),
        restricted_uses=("do not infer RH from operational completion",),
        independence_treatment={"method": "direct source comparison"},
        restrictions=("raw output has no mathematical authority",),
        invalidation_conditions=(
            {
                "reference": mission_ref,
                "condition": "the current Mission root changes",
            },
        ),
    )


def _stored(
    record: ContextRevisionRecord,
    *,
    revision: int,
) -> Mapping[str, Any]:
    return {
        "context_id": CONTEXT_ID,
        "revision": revision,
        "payload": deep_thaw(record.document),
        "payload_digest": record.digest_sha256,
        "predecessor_revision": None if revision == 1 else revision - 1,
        "created_actor": "coordinating-codex",
        "created_at": f"context-revision-{revision}",
    }


class _ContextStore:
    def __init__(
        self,
        *,
        current_authority: DirectExecutiveEpochAuthority,
        history: tuple[ContextRevisionRecord, ...] = (),
    ) -> None:
        self.current_authority = current_authority
        self.history = history
        self.commit_kwargs: Mapping[str, Any] | None = None

    def commit_context_revision(self, **kwargs: Any) -> str:
        if (
            kwargs["executive_epoch_id"] != self.current_authority.executive_epoch_id
            or kwargs["expected_canonical_authority_digest"]
            != self.current_authority.canonical_authority_digest
        ):
            raise ValueError("Context commit authority is not current")
        self.commit_kwargs = kwargs
        return "committed"

    def read_context_revision(
        self,
        context_id: str,
        revision: int | None = None,
    ) -> Mapping[str, Any]:
        if context_id != CONTEXT_ID or not self.history:
            raise ValueError("Context revision is absent")
        selected_revision = len(self.history) if revision is None else revision
        return _stored(
            self.history[selected_revision - 1],
            revision=selected_revision,
        )


class DirectContextRevisionTests(unittest.TestCase):
    def test_v2_retains_advisory_history_without_new_mutable_head_guards(self) -> None:
        authority = _authority()
        mission_ref = deep_thaw(authority.mission_root)
        historical_ref = {
            "kind": "branch",
            "identity": "branch.retained",
            "revision": 2,
            "payload_sha256": "2" * 64,
        }
        record = issue_context_revision_v2(
            authority=authority,
            context_id=CONTEXT_ID,
            purpose="Search retained work for an overlooked bridge.",
            question="Can retained branch residue discharge the current premise?",
            indispensable_ground=(
                {"reference": mission_ref, "why": "current Mission root"},
            ),
            owner_source_references=(
                {
                    "reference": mission_ref,
                    "retrieval": "direct current Mission owner",
                    "provenance": "active Executive Epoch",
                },
            ),
            known_omissions=("external literature",),
            restricted_uses=("advisory only",),
            independence_treatment={"method": "independent retained-history search"},
            restrictions=("does not change Strategy",),
            invalidation_conditions=(),
            immutable_historical_references=(
                {
                    "reference": historical_ref,
                    "why": "the retained estimate may compose with the current route",
                },
            ),
            untrusted_material_locators=(
                {
                    "id": "capture:raw-capture:" + ("a" * 48),
                    "why": "inspect the exact observation if needed",
                    "treatment": "untrusted_mathematical_material",
                },
            ),
            historical_advisory_scope={
                "assignment_mode": "historical_opportunity_scout",
                "search_lens": "Find an exact retained estimate for the premise.",
                "source_families": ("branches", "strategies"),
                "known_omissions": ("external literature",),
                "coverage_limits": ("retained Mission history only",),
            },
        )

        self.assertEqual(record.document["schema_version"], 2)
        self.assertEqual(
            record.document["immutable_historical_references"][0]["reference"],
            historical_ref,
        )
        self.assertEqual(record.dependency_heads, (mission_ref,))

        store = _ContextStore(current_authority=authority, history=(record,))
        self.assertEqual(
            commit_context_revision(
                store,
                authority=authority,
                record=record,
                lease=object(),
                actor="coordinating-codex",
            ),
            "committed",
        )
        assert store.commit_kwargs is not None
        self.assertEqual(
            store.commit_kwargs["dependency_heads"],
            {f"mission:{MISSION_ID}": (1, "1" * 64)},
        )
        self.assertEqual(
            read_context_revision(store, context_id=CONTEXT_ID).record.document,
            record.document,
        )

    def test_record_rejects_content_digest_and_dependency_head_tampering(self) -> None:
        record = _record(_authority())
        self.assertEqual(
            set(record.__dataclass_fields__),
            {"document", "digest_sha256", "dependency_heads"},
        )

        changed_document = deep_thaw(record.document)
        changed_document["question"] = "A different question."
        with self.assertRaisesRegex(ValueError, "digest is stale"):
            replace(record, document=changed_document)
        with self.assertRaisesRegex(ValueError, "digest is stale"):
            replace(record, digest_sha256="0" * 64)
        with self.assertRaisesRegex(ValueError, "dependency heads are stale"):
            replace(record, dependency_heads=())

        open_document = deep_thaw(record.document)
        open_document["receipt"] = "forbidden"
        with self.assertRaisesRegex(ValueError, "wrong closed shape"):
            ContextRevisionRecord(
                document=open_document,
                digest_sha256=_digest(open_document),
                dependency_heads=record.dependency_heads,
            )

    def test_issue_and_commit_require_exact_direct_current_authority(self) -> None:
        authority = _authority()
        record = _record(authority)
        store = _ContextStore(current_authority=authority)

        mission_ref = deep_thaw(authority.mission_root)
        with self.assertRaisesRegex(TypeError, "direct Executive Epoch authority"):
            issue_context_revision(
                authority=object(),  # type: ignore[arg-type]
                context_id=CONTEXT_ID,
                purpose="Exact Context meaning.",
                question="Which source constrains this decision?",
                indispensable_ground=(
                    {"reference": mission_ref, "why": "current Mission root"},
                ),
                owner_source_references=(
                    {
                        "reference": mission_ref,
                        "retrieval": "direct owner read",
                        "provenance": "current Mission root",
                    },
                ),
                known_omissions=(),
                restricted_uses=(),
                independence_treatment={"method": "direct"},
                restrictions=(),
                invalidation_conditions=(),
            )
        with self.assertRaisesRegex(TypeError, "direct Executive Epoch authority"):
            commit_context_revision(
                store,
                authority=object(),  # type: ignore[arg-type]
                record=record,
                lease=object(),
                actor="coordinating-codex",
            )

        result = commit_context_revision(
            store,
            authority=authority,
            record=record,
            lease=object(),
            actor="coordinating-codex",
        )
        self.assertEqual(result, "committed")
        assert store.commit_kwargs is not None
        self.assertEqual(
            store.commit_kwargs["executive_epoch_id"],
            authority.executive_epoch_id,
        )
        self.assertEqual(
            store.commit_kwargs["expected_canonical_authority_digest"],
            authority.canonical_authority_digest,
        )

        stale_authority = _authority(epoch_id="epoch.context.stale")
        with self.assertRaisesRegex(ValueError, "not current"):
            commit_context_revision(
                store,
                authority=stale_authority,
                record=record,
                lease=object(),
                actor="coordinating-codex",
            )

    def test_historical_read_reconstructs_and_marks_noncurrent_revision(self) -> None:
        authority = _authority()
        first = _record(authority, purpose="First exact Context meaning.")
        second = _record(authority, purpose="Revised exact Context meaning.")
        store = _ContextStore(
            current_authority=authority,
            history=(first, second),
        )

        historical = read_context_revision(
            store,
            context_id=CONTEXT_ID,
            revision=1,
        )
        current = read_context_revision(store, context_id=CONTEXT_ID)

        self.assertEqual(historical.record.document, first.document)
        self.assertEqual(historical.payload_digest, first.digest_sha256)
        self.assertFalse(historical.is_current_head)
        self.assertEqual(current.record.document, second.document)
        self.assertTrue(current.is_current_head)

    def test_direct_imports_do_not_load_aggregate_context_or_campaign(self) -> None:
        script = """
import importlib
import sys
from pathlib import Path

package_root = Path(sys.argv[1]).resolve(strict=True)
sys.path.insert(0, str(package_root))

for module in ("mission_interface", "formal_session"):
    importlib.import_module(f"research_core.{module}")

for forbidden in (
    "context_catalog",
    "context_projection",
    "research_projections",
    "campaign_contract",
    "campaign_validator",
    "campaign_discovery_validator",
    "campaign_compatibility",
):
    qualified = f"research_core.{forbidden}"
    if qualified in sys.modules:
        raise AssertionError(f"unexpected transitive import: {qualified}")
"""
        completed = subprocess.run(
            [sys.executable, "-P", "-c", script, str(PACKAGE_ROOT)],
            cwd=PACKAGE_ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(
            completed.returncode,
            0,
            completed.stdout + completed.stderr,
        )


if __name__ == "__main__":
    unittest.main()
