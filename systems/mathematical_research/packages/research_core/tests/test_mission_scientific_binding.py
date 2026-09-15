"""Exact inactive Mission-to-scientific-Context binding in disposable Stores."""

from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

TEST_ROOT = Path(__file__).resolve().parent
if str(TEST_ROOT) not in sys.path:
    sys.path.insert(0, str(TEST_ROOT))

import test_mission_interface_direct as fixtures  # noqa: E402
import test_mission_model_migration as migration  # noqa: E402
from research_core.context_revision import (  # noqa: E402
    commit_context_revision,
    issue_context_revision,
    issue_context_revision_v3,
    prepare_scientific_context_update,
    read_context_revision,
)
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.workspace_paths import attest_current_principal  # noqa: E402
from research_core.workspace_schema import (  # noqa: E402
    IdentityKind,
    TypedWorkspaceId,
    canonical_payload,
)
from research_core.workspace_store import (  # noqa: E402
    CommandConflictError,
    StaleCommandError,
    StaleWriterError,
    WorkspaceIntegrityError,
    _issue_writer_lease,
)


class MissionScientificBindingTests(unittest.TestCase):
    setUpClass = classmethod(migration.MissionModelMigrationTests.setUpClass.__func__)
    _authorize = fixtures.DirectMissionInterfaceTests._authorize
    _tables = migration.MissionModelMigrationTests._tables
    _fail = migration.MissionModelMigrationTests._fail

    def setUp(self) -> None:
        fixtures.DirectMissionInterfaceTests.setUp(self)
        self.mission_id = TypedWorkspaceId(IdentityKind.MISSION, "mission.1")
        self.context_id = TypedWorkspaceId(IdentityKind.CONTEXT, "science.rh")
        epoch_id = self._authorize()
        self._bind(epoch_id)
        self.before_context = self._publish_context(epoch_id)
        self._fail(epoch_id)
        self.before_mission = self.store.get_head(self.mission_id)
        assert self.before_mission is not None
        self.arguments = {
            "mission_id": "mission.1",
            "expected_head_revision": self.before_mission.reference.revision,
            "expected_head_payload_digest": self.before_mission.payload_digest,
            "context_id": self.context_id.value,
            "expected_context_revision": self.before_context.reference.revision,
            "expected_context_payload_digest": self.before_context.payload_digest,
            "expected_canonical_authority_digest": self.store.read_metadata()[
                "canonical_authority_digest"
            ],
            "lease": self.store.reissue_writer_lease(attest_current_principal()),
            "command_id": "owner-scientific-context-binding:test",
            "actor": "owner-scientific-context-binding-test",
        }

    def _bind(self, epoch_id: str) -> None:
        # Successor Epochs must not reuse a prior Epoch's Goal identity.
        self.goal_thread_id = f"goal-thread:scientific-binding:{epoch_id}"
        fixtures.DirectMissionInterfaceTests._bind(self, epoch_id)

    def _publish_context(self, epoch_id, *, replace_existing=False):
        authority = self.interface._direct_epoch_authority(epoch_id)
        treatment = {
            "question": "Can the surviving contour estimate support a wider construction?",
            "account": (
                "The compact-domain estimate survives the normalization correction."
                if not replace_existing else
                "The estimate survives, with an additional endpoint qualification."
            ),
            "qualifications": ["Compact domain only; the full Jensen implication is open."],
            "sources": [],
        }
        if replace_existing:
            previous = read_context_revision(self.store, context_id=self.context_id.value)
            update = {
                "context_id": self.context_id.key,
                "expected_head": {
                    "kind": "context", "identity": self.context_id.value,
                    "revision": previous.revision, "payload_sha256": previous.payload_digest,
                },
                "create": None,
                "patch": {
                    "insert": {}, "replace": {"surviving-contour": treatment},
                    "remove": [], "exposure_add": [], "exposure_remove": [],
                    "metadata_replace": {},
                },
            }
        else:
            previous = None
            record = issue_context_revision_v3(
                authority=authority,
                context_id=self.context_id.value,
                purpose="Keep the parent program and qualified surviving results visible.",
                question="Which available constructions can now advance the parent program?",
                treatments={"surviving-contour": treatment},
                exposed_treatments=(), known_omissions=(),
                restricted_uses=("Not canonical mathematical authority.",),
                independence_treatment={"method": "exact qualified source comparison"},
                restrictions=(),
            )
            update = {
                "context_id": self.context_id.key, "expected_head": None,
                "create": deep_thaw(record.document), "patch": None,
            }
        prepared = prepare_scientific_context_update(
            authority=authority, update=update, previous=previous,
        )
        request_digest = canonical_payload(update).sha256
        self.store.commit_scientific_context_publication(
            executive_epoch_id=epoch_id, mission_id="mission.1", updates=(prepared,),
            exposure_required=(), request_sha256=request_digest,
            lease=self.store.reissue_writer_lease(attest_current_principal()),
            command_id=f"binding-fixture-context:{request_digest}",
            actor="scientific-binding-fixture",
            expected_canonical_authority_digest=authority.canonical_authority_digest,
        )
        result = self.store.get_head(self.context_id)
        assert result is not None
        return result

    def _bind_science(self, **overrides):
        return self.store.bind_mission_scientific_context(**{**self.arguments, **overrides})

    def test_binding_appends_only_mission_relationship_and_preserves_all_science(self):
        before = self._tables()
        metadata = self.store.read_metadata()
        result = self._bind_science()
        after = self._tables()
        current = self.store.get_head(self.mission_id)
        expected = deep_thaw(self.before_mission.payload)
        expected.update(
            scientific_context_id="science.rh",
            control_revision=expected["control_revision"] + 1,
        )
        self.assertEqual(deep_thaw(current.payload), expected)
        self.assertEqual(current.reference.revision, self.before_mission.reference.revision + 1)
        self.assertEqual(result.changed_heads, (current.reference,))
        self.assertEqual(result.project_commit, metadata["current_project_commit"] + 1)
        self.assertEqual(result.result["canonical_effect"], "none")
        self.assertEqual(result.result["auxiliary_write_count"], 0)
        self.assertEqual(self.store.get_revision(self.before_mission.reference), self.before_mission)
        self.assertEqual(self.store.get_head(self.context_id), self.before_context)
        # Derived root/index tables can change; retained science and Epoch rows cannot.
        owner_prefixes = ("context_", "strategy_", "branch_", "candidate_", "evidence_",
                          "raw_capture", "capture_", "session_", "executive_epoch")
        for name, rows in before.items():
            if name.startswith(owner_prefixes):
                self.assertEqual(after[name], rows, name)
        self.assertEqual(self.store.read_metadata()["canonical_authority_digest"],
                         metadata["canonical_authority_digest"])
        self.store.verify_integrity()

    def test_authorized_and_bound_epochs_reject_without_writes(self):
        epoch_id = self._authorize()
        for bound in (False, True):
            with self.subTest(bound=bound):
                if bound:
                    self._bind(epoch_id)
                before = self._tables()
                with self.assertRaisesRegex(StaleCommandError, "authorized or bound"):
                    self._bind_science()
                self.assertEqual(self._tables(), before)

    def test_epoch_authorized_after_preparation_is_rejected_inside_transaction(self):
        apply_command = self.store._apply_successor_storage_command
        after_authorization = None

        def authorize_before_transaction(**kwargs):
            nonlocal after_authorization
            if kwargs["command_kind"] == "bind_mission_scientific_context":
                self._authorize()
                after_authorization = self._tables()
            return apply_command(**kwargs)

        with mock.patch.object(self.store, "_apply_successor_storage_command",
                               side_effect=authorize_before_transaction):
            with self.assertRaisesRegex(StaleCommandError, "authorized or bound"):
                self._bind_science()
        self.assertIsNotNone(after_authorization)
        self.assertEqual(self._tables(), after_authorization)

    def test_stale_mission_context_authority_and_writer_reject_without_writes(self):
        before = self._tables()
        bad_lease = _issue_writer_lease(
            project_id=self.store.project_id, epoch=self.arguments["lease"].epoch + 1,
            owner=self.arguments["lease"].owner,
        )
        for overrides, error in (
            ({"expected_head_payload_digest": "0" * 64}, StaleCommandError),
            ({"expected_head_revision": 999}, StaleCommandError),
            ({"expected_context_payload_digest": "0" * 64}, StaleCommandError),
            ({"expected_context_revision": 999}, StaleCommandError),
            ({"context_id": "science.absent"}, StaleCommandError),
            ({"expected_canonical_authority_digest": "f" * 64}, StaleCommandError),
            ({"lease": bad_lease}, StaleWriterError),
        ):
            with self.subTest(overrides=tuple(overrides)):
                with self.assertRaises(error):
                    self._bind_science(**overrides)
                self.assertEqual(self._tables(), before)

    def test_wrong_scope_exact_context_projection_rejects_before_transaction(self):
        before = self._tables()
        get_revision = self.store.get_revision
        # The normal writer cannot create these cross-scope targets. Exercise
        # the binding owner's independent rejection without modifying Store rows.
        for field, value in (
            ("project_id", "project.other"),
            ("mission_id", "mission.other"),
            ("context_id", "science.other"),
        ):
            with self.subTest(field=field):
                payload = deep_thaw(self.before_context.payload)
                payload[field] = value
                digest = canonical_payload(payload).sha256
                target = replace(self.before_context, payload=payload, payload_digest=digest)

                def selected_revision(reference):
                    if reference == self.before_context.reference:
                        return target
                    return get_revision(reference)

                with mock.patch.object(self.store, "get_revision", side_effect=selected_revision), \
                     mock.patch.object(
                         self.store, "_apply_successor_storage_command",
                         side_effect=AssertionError("wrong-scope target must not enter transaction"),
                     ) as apply_command:
                    with self.assertRaisesRegex(WorkspaceIntegrityError, "same-scope v3"):
                        self._bind_science(expected_context_payload_digest=digest)
                apply_command.assert_not_called()
                self.assertEqual(self._tables(), before)

    def test_exact_context_revision_must_still_be_current_for_a_new_command(self):
        epoch_id = self._authorize()
        self._bind(epoch_id)
        latest = self._publish_context(epoch_id, replace_existing=True)
        self._fail(epoch_id)
        before = self._tables()
        with self.assertRaises(StaleCommandError):
            self._bind_science()
        self.assertEqual(self._tables(), before)
        result = self._bind_science(
            expected_context_revision=latest.reference.revision,
            expected_context_payload_digest=latest.payload_digest,
        )
        self.assertFalse(result.replayed)
        self.assertEqual(self.store.get_head(self.context_id), latest)

    def test_legacy_context_is_readable_but_not_an_implicit_scientific_binding(self):
        epoch_id = self._authorize()
        self._bind(epoch_id)
        authority = self.interface._direct_epoch_authority(epoch_id)
        mission_ref = deep_thaw(authority.mission_root)
        record = issue_context_revision(
            authority=authority, context_id="context.legacy",
            purpose="Retain an ordinary historical Context.", question="What was known?",
            indispensable_ground=({
                "reference": mission_ref,
                "why": "The exact Mission root defines this historical Context's research purpose.",
            },),
            owner_source_references=({
                "reference": mission_ref,
                "retrieval": "Direct current Mission owner revision.",
                "provenance": "Active Executive Epoch Mission root.",
            },),
            known_omissions=(),
            restricted_uses=(), independence_treatment={"method": "ordinary authoring"},
            restrictions=(), invalidation_conditions=(),
        )
        commit_context_revision(
            self.store, authority=authority, record=record,
            lease=self.store.reissue_writer_lease(attest_current_principal()),
            actor="scientific-binding-fixture",
        )
        self._fail(epoch_id)
        legacy = self.store.get_head(TypedWorkspaceId(IdentityKind.CONTEXT, "context.legacy"))
        before = self._tables()
        with self.assertRaisesRegex(WorkspaceIntegrityError, "same-scope v3"):
            self._bind_science(
                context_id="context.legacy", expected_context_revision=legacy.reference.revision,
                expected_context_payload_digest=legacy.payload_digest,
            )
        self.assertEqual(self._tables(), before)
        self.assertEqual(read_context_revision(self.store, context_id="context.legacy").record, record)

    def test_replay_returns_original_effect_after_context_and_mission_heads_advance(self):
        first = self._bind_science()
        epoch_id = self._authorize()
        self._bind(epoch_id)
        latest_context = self._publish_context(epoch_id, replace_existing=True)
        self._fail(epoch_id)
        first_mission = self.store.get_head(self.mission_id)
        self._bind_science(
            command_id="owner-scientific-context-binding:later", context_id="science.rh",
            expected_head_revision=first_mission.reference.revision,
            expected_head_payload_digest=first_mission.payload_digest,
            expected_context_revision=latest_context.reference.revision,
            expected_context_payload_digest=latest_context.payload_digest,
        )
        latest_mission = self.store.get_head(self.mission_id)
        self.assertGreater(latest_mission.reference.revision, first.changed_heads[0].revision)
        next_epoch = self._authorize()
        self._bind(next_epoch)
        before = self._tables()
        replay = self._bind_science()
        self.assertTrue(replay.replayed)
        self.assertEqual(replay.changed_heads, first.changed_heads)
        self.assertEqual(replay.project_commit, first.project_commit)
        self.assertEqual(self._tables(), before)
        with self.assertRaises(CommandConflictError):
            self._bind_science(expected_canonical_authority_digest="f" * 64)
        self.assertEqual(self._tables(), before)
        self.assertEqual(self.store.get_head(self.mission_id), latest_mission)
        self.assertEqual(self.store.get_head(self.context_id), latest_context)
        self.store.verify_integrity()


if __name__ == "__main__":
    unittest.main()
