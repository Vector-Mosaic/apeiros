"""Installed real Core/Attempt pre-effect cancellation; no provider dispatch.

The staging controller authenticates the installed built-v1 product, supplies its
exact native executable and actual network-denied qualification unit identity,
and allocates an empty output directory. This fixture never qualifies model
execution, child collection, post-launch UNKNOWN, or production network policy.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
import unittest

RELEASE_ROOT = Path(__file__).resolve().parents[5]
for root in (Path(__file__).resolve().parents[1], Path(__file__).resolve().parent,
             RELEASE_ROOT / "systems/workstation_control/packages"):
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

from research_attempt_adapter import AttemptState, ProviderEffectCertainty
from research_core.context_revision import commit_context_revision, issue_context_revision
from research_core.formal_session import discover_formal_requests, read_formal_session_revision
from research_core.mission_attempt_runtime import (
    FormalAttemptControl, FormalAttemptRuntimeFacts, build_formal_attempt_adapter,
    execute_formal_attempt_operation, formal_attempt_original_participant_binding,
    reconcile_and_settle_formal_attempt,
)
from research_core.mission_frontier import (
    commit_strategy_revision, prepare_strategy_revision, read_mission_strategy_head,
)
from research_core.mission_interface import MissionInterface, MissionInterfaceError
from research_core.participant_authority import authority_actor
from research_core.participant_operations import participant_operation_scope
from research_core.research_model import deep_thaw
from research_core.workspace_schema import IdentityKind, TypedWorkspaceId
from research_core.workspace_store import WorkspaceStore
from test_workspace_organization_store import organization_store_fixture


def commission_pre_effect_attempt(output_root: Path, *, source_commit: str,
                                  codex_executable: Path, outer_containment_id: str) -> dict:
    if re.fullmatch(r"[0-9a-f]{40}", source_commit) is None:
        raise ValueError("source_commit must identify the admitted installed product")
    if (not output_root.is_absolute() or output_root != output_root.resolve(strict=True)
            or not output_root.is_dir() or any(output_root.iterdir())):
        raise ValueError("output_root must be an existing empty exact absolute directory")
    if any(os.environ.get(name) for name in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_ACCESS_TOKEN")):
        raise ValueError("provider credentials are forbidden for this fixture")
    check = unittest.TestCase()
    state = output_root / "store"
    state.mkdir()
    codex_home = output_root / "empty-codex-home"
    codex_home.mkdir(mode=0o700)
    runtime = FormalAttemptRuntimeFacts(
        release_root=RELEASE_ROOT, release_commit=source_commit,
        state_root=output_root / "attempt-state", codex_executable=codex_executable,
        codex_home=codex_home, outer_containment_id=outer_containment_id)
    progress = output_root / "progress.log"

    def phase(message):
        with progress.open("a", encoding="utf-8") as stream:
            stream.write(message + "\n")
            stream.flush()

    phase("1/4: actual current participant authority and exact authored formal request")
    try:
        h = organization_store_fixture(check, quiesced=True,
            commissioning_parent=state, commissioning_source_commit=source_commit)
        interface = MissionInterface.open(h.store.paths.root, h.store.project_id, h.mission_id,
            canonical_snapshot=h.fixture.canonical_snapshot)
        interface.admit_participant_runtime()
        h.lease = interface._writer_lease()
        h.fixture.lease = h.lease
        h.role1 = h.bootstrap()
        authority = interface._participant_authority(h.role1)
        # The migration harness's preserved Context is deliberately a thin
        # historical storage fixture, not a first-class formal source. Ground
        # this new formal Context in the actual Mission whose authority and
        # exact source closure the cancellation operation exercises.
        mission = h.store.get_head(TypedWorkspaceId(IdentityKind.MISSION, h.mission_id))
        check.assertIsNotNone(mission)
        mission_ref = {"kind": "mission", "identity": h.mission_id,
            "revision": mission.reference.revision, "payload_sha256": mission.payload_digest}
        context_record = issue_context_revision(authority=authority,
            context_id="context.commissioning.formal-cancel",
            purpose="Fixed custody-only pre-effect cancellation fixture; no research claim.",
            question="Does this Mission retain an exact formal Attempt cancelled before provider effect?",
            indispensable_ground=[{"reference": mission_ref,
                "why": "The actual Mission defines this fixture's authority and execution scope."}],
            owner_source_references=[{"reference": mission_ref,
                "retrieval": "Exact Mission revision through the installed native Store.",
                "provenance": "Current Mission owner in this isolated commissioning Store."}],
            known_omissions=["No mathematical or provider result is requested."],
            restricted_uses=[], restrictions=[], invalidation_conditions=[],
            independence_treatment={"status": "not_independent",
                "treatment": "Fixed engineering fixture using the actual Mission; no mathematical independence claim."})
        with participant_operation_scope(mission_id=h.mission_id,
                operation_id="commissioning.formal.context", binding=h.role1,
                request={"operation": "record_context", "input": deep_thaw(context_record.document)}):
            commit_context_revision(h.store, authority=authority, record=context_record,
                lease=h.lease, actor=authority_actor(authority),
                command_id="commissioning.formal.context")
        context = h.store.read_context_revision("context.commissioning.formal-cancel")
        check.assertIn(context["payload"]["schema_version"], (1, 2))
        strategy = read_mission_strategy_head(h.store, mission_id=h.mission_id)
        prepared = prepare_strategy_revision(h.store, project_id=h.store.project_id,
            mission_id=h.mission_id, strategy_id=strategy.record.document["strategy_id"],
            mission_continuation="continue",
            integrated_comparison="Exercise exact formal custody and cancel before any provider effect.",
            selected_bets=({"bet": "Inspect the fixed fixture proposition only if separately authorized.",
                "discriminator": "A formal output would need independent interpretation; none is requested here.",
                "owner_refs": (), "formal_request": {"purpose": "targeted_falsification",
                    "context_ref": {"kind": "context", "identity": "context.commissioning.formal-cancel",
                        "revision": context["revision"], "payload_sha256": context["payload_digest"]}}},))
        with participant_operation_scope(mission_id=h.mission_id,
                operation_id="commissioning.formal.strategy", binding=h.role1,
                request={"operation": "record_strategy", "input": deep_thaw(prepared.record.document)}):
            commit_strategy_revision(h.store, authority=authority, prepared=prepared,
                lease=h.lease, actor=authority_actor(authority))
        selection = discover_formal_requests(read_mission_strategy_head(h.store, mission_id=h.mission_id))[0]

        phase("2/4: real adapter prepares and durably cancels before provider effect")
        adapter = build_formal_attempt_adapter(cas=interface._cas, runtime=runtime)
        control = FormalAttemptControl()
        control.request_cancel()
        request = {"selected_bet_sha256": selection.selected_bet_sha256, "correction_basis": None}
        result = interface._execute_participant_effect("participant_formal_attempt", request,
            binding=h.role1, operation_id="commissioning.formal.cancel",
            execute=lambda: execute_formal_attempt_operation(h.store, cas=interface._cas,
                authority=authority, adapter=adapter, runtime=runtime,
                selected_bet_sha256=selection.selected_bet_sha256, correction_basis=None,
                lease=h.lease, actor=authority_actor(authority), control=control))
        factual = result.attempt_result
        check.assertEqual(factual.attempt_state, AttemptState.CANCELLED)
        check.assertEqual(factual.provider_effect_certainty, ProviderEffectCertainty.NONE)
        check.assertFalse(result.session_is_terminal)
        check.assertIsNone(result.raw_capture)
        check.assertEqual(factual.artifacts, ())
        check.assertEqual(len(adapter.journal.list_attempts()), 1)
        record = adapter.journal.get_attempt(factual.attempt_id)
        check.assertIsNone(record.provider_ref)
        check.assertEqual(formal_attempt_original_participant_binding(record.intent), h.role1)
        events = adapter.journal.list_events(factual.attempt_id)
        check.assertEqual([event.event_type for event in events], ["prepared", "cancelled_before_effect"])
        check.assertFalse(any((runtime.state_root / "provider").iterdir()))
        check.assertFalse(any(codex_home.iterdir()))

        phase("3/4: duplicate effect is refused; fresh Core and journal reconcile original result")
        before = dict(h.store.read_metadata())
        with check.assertRaises(MissionInterfaceError) as refused:
            interface._execute_participant_effect("participant_formal_attempt", request,
                binding=h.role1, operation_id="commissioning.formal.cancel",
                execute=lambda: check.fail("the original effect must not be executed again"))
        check.assertEqual(refused.exception.code, "mission_operation_unavailable")
        check.assertEqual(dict(h.store.read_metadata()), before)
        reopened = MissionInterface.open(h.store.paths.root, h.store.project_id, h.mission_id,
            canonical_snapshot=h.fixture.canonical_snapshot)
        successor_adapter = build_formal_attempt_adapter(cas=reopened._cas, runtime=runtime)
        with participant_operation_scope(mission_id=h.mission_id,
                operation_id="commissioning.formal.reconcile", binding=h.role1,
                request={"operation": "reconcile_formal_attempt", "input": {"attempt_id": factual.attempt_id}}):
            replay = reconcile_and_settle_formal_attempt(reopened._store, cas=reopened._cas,
                authority=reopened._participant_authority(h.role1), adapter=successor_adapter,
                session_id=factual.session_id, attempt_id=factual.attempt_id,
                lease=reopened._writer_lease(), actor=authority_actor(authority))
        check.assertEqual(replay.attempt_result.result_digest, factual.result_digest)
        check.assertEqual(successor_adapter.journal.list_events(factual.attempt_id), events)
        check.assertEqual(len(successor_adapter.journal.list_attempts()), 1)
        session = read_formal_session_revision(reopened._store, mission_id=h.mission_id,
            session_id=factual.session_id)
        check.assertEqual(session.revision, 1)
        check.assertFalse(replay.session_is_terminal)
        check.assertEqual(dict(reopened._store.read_metadata()), before)
        report = {"status": "passed", "scope": "real Core/Attempt pre-effect cancellation only",
            "controller_admitted_source_commit": source_commit,
            "controller_containment_id": outer_containment_id,
            "workspace_root": str(h.store.paths.root), "attempt_state_root": str(runtime.state_root),
            "session_id": factual.session_id, "attempt_id": factual.attempt_id,
            "result_digest_sha256": factual.result_digest,
            "events": [event.event_type for event in events],
            "provider_effect_certainty": factual.provider_effect_certainty.value,
            "session_terminal": False, "retry": "requires separately authorized material correction",
            "actual_child_dispatch_qualified": False, "child_collection_qualified": False,
            "unknown_after_launch_qualified": False, "production_network_policy_qualified": False,
            "scientific_claim": "none", "production_data": "none"}
    finally:
        check.assertTrue(check.doCleanups(), "fixture close/release failed")
    phase("4/4: original Store, Attempt journal, staged inputs and result retained")
    report["store_lifecycle"] = WorkspaceStore.open(h.store.paths).read_metadata()["lifecycle"]
    check.assertEqual(report["store_lifecycle"], "quiesced")
    (output_root / "report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--codex-executable", type=Path, required=True)
    parser.add_argument("--outer-containment-id", required=True)
    args = parser.parse_args()
    print(json.dumps(commission_pre_effect_attempt(args.output_root, source_commit=args.source_commit,
        codex_executable=args.codex_executable, outer_containment_id=args.outer_containment_id),
        indent=2, sort_keys=True))
