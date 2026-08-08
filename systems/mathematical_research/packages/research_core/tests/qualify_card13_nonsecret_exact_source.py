#!/usr/bin/env python3
"""Qualify Card 13 A-F at one exact clean, pushed source commit.

This entrypoint is deliberately narrower than Card 13-G.  It runs the existing
public/synthetic sixteen-Attempt harness with the fake provider and fake custody
owners, then exercises the durable control/recovery/failback boundary.  It does
not read restricted material, activate Mission coordination, or change proof
state.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any, NoReturn


REPO_ROOT = Path(__file__).resolve().parents[5]
PACKAGE_ROOT = Path(__file__).resolve().parents[1]
for _path in (REPO_ROOT, PACKAGE_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

TARGET_ID = "WORKSPACE-CARD13-NONSECRET"
REMOTE_REF = "refs/heads/building"
_HEX = frozenset("0123456789abcdef")
_PREFLIGHT_FAILURE_CODES = frozenset(
    {
        "source_git_unavailable",
        "source_git_verification_failed",
        "source_checkout_missing",
        "source_checkout_invalid",
        "source_checkout_not_repo_root",
        "source_worktree_dirty",
        "source_head_invalid",
        "source_local_origin_building_invalid",
        "source_remote_building_ambiguous",
        "source_remote_building_invalid",
        "source_building_commit_mismatch",
    }
)


class QualificationFailure(RuntimeError):
    """A bounded, non-sensitive exact-qualification failure."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _canonical_bytes(value: Mapping[str, Any]) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _sha256(value: Mapping[str, Any]) -> str:
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()


def _emit(body: Mapping[str, Any]) -> None:
    summary = {**body, "summary_sha256": _sha256(body)}
    print(_canonical_bytes(summary).decode("utf-8"), flush=True)


def _fail(code: str) -> NoReturn:
    raise QualificationFailure(code)


def _git(root: Path, *args: str) -> bytes:
    environment = os.environ.copy()
    environment["GIT_TERMINAL_PROMPT"] = "0"
    environment["GCM_INTERACTIVE"] = "Never"
    try:
        outcome = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            check=False,
            shell=False,
            timeout=30,
            env=environment,
        )
    except (OSError, subprocess.TimeoutExpired):
        _fail("source_git_unavailable")
    if outcome.returncode != 0:
        _fail("source_git_verification_failed")
    return outcome.stdout


def _require_commit(value: bytes, code: str) -> str:
    try:
        commit = value.decode("ascii").strip()
    except UnicodeDecodeError:
        _fail(code)
    if len(commit) != 40 or any(character not in _HEX for character in commit):
        _fail(code)
    return commit


def _preflight(root: Path) -> tuple[str, str]:
    try:
        resolved_root = root.resolve(strict=True)
    except OSError:
        _fail("source_checkout_missing")
    actual_root_raw = _git(resolved_root, "rev-parse", "--show-toplevel")
    try:
        actual_root = Path(actual_root_raw.decode("utf-8").strip()).resolve(strict=True)
    except (OSError, UnicodeDecodeError):
        _fail("source_checkout_invalid")
    if os.path.normcase(str(actual_root)) != os.path.normcase(str(resolved_root)):
        _fail("source_checkout_not_repo_root")

    # This must remain the first state-bearing gate.  No temp root, Attempt
    # journal, provider, WorkspaceStore, or qualification object exists yet.
    if _git(
        resolved_root,
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=all",
    ):
        _fail("source_worktree_dirty")

    head = _require_commit(
        _git(resolved_root, "rev-parse", "--verify", "HEAD^{commit}"),
        "source_head_invalid",
    )
    local_remote = _require_commit(
        _git(
            resolved_root,
            "rev-parse",
            "--verify",
            "refs/remotes/origin/building^{commit}",
        ),
        "source_local_origin_building_invalid",
    )
    remote_rows = tuple(
        row
        for row in _git(
            resolved_root,
            "ls-remote",
            "--exit-code",
            "origin",
            REMOTE_REF,
        ).splitlines()
        if row.strip()
    )
    if len(remote_rows) != 1:
        _fail("source_remote_building_ambiguous")
    fields = remote_rows[0].split()
    if len(fields) != 2 or fields[1] != REMOTE_REF.encode("ascii"):
        _fail("source_remote_building_invalid")
    remote = _require_commit(fields[0], "source_remote_building_invalid")
    if len({head, local_remote, remote}) != 1:
        _fail("source_building_commit_mismatch")

    raw_tree = _git(resolved_root, "ls-tree", "-r", "-z", "--full-tree", "HEAD")
    return head, hashlib.sha256(raw_tree).hexdigest()


def _assert(condition: bool, code: str) -> None:
    if not condition:
        _fail(code)


def _terminal_artifacts(journal: object, attempt_id: str) -> tuple[Any, ...]:
    events = tuple(journal.events(attempt_id))
    terminal = next(
        (
            item
            for item in reversed(events)
            if not item.evidence_only
            and item.event_type != "late_result"
            and item.artifacts
        ),
        None,
    )
    if terminal is None:
        _fail("attempt_terminal_artifacts_missing")
    return tuple(terminal.artifacts)


def _assert_attempt_and_evidence_readback(
    *,
    run: object,
    journal: object,
    adapter: object,
    source_commit: str,
    source_tree_sha256: str,
) -> Mapping[str, Any]:
    from research_core.card13_qualification import (  # noqa: PLC0415
        FindingDimension,
        FindingStatus,
        QualificationRecommendation,
    )

    result = run.result
    records = tuple(journal.list_attempts())
    _assert(len(records) == 16, "attempt_count_not_sixteen")
    _assert(
        {item.attempt_id for item in records} == set(result.attempt_ids),
        "attempt_identity_set_mismatch",
    )
    _assert(run.provider_launch_count == 16, "provider_launch_count_not_sixteen")

    source_events = []
    artifact_sets: dict[str, tuple[Any, ...]] = {}
    for record in records:
        _assert(
            record.intent.source_commit == source_commit
            and record.intent.source_digest == source_tree_sha256,
            "attempt_source_binding_mismatch",
        )
        events = tuple(
            item
            for item in journal.events(record.attempt_id)
            if item.operation_key == "source_verified"
            and item.event_type == "source_verified"
        )
        _assert(len(events) == 1, "source_verification_event_not_unique")
        _assert(
            events[0].detail_code == "source_verified.git_ls_tree_sha256_v1",
            "source_verifier_identity_mismatch",
        )
        source_events.extend(events)
        artifacts = _terminal_artifacts(journal, record.attempt_id)
        _assert(
            {item.name for item in artifacts} == {"result", "worker_evidence"},
            "sealed_artifact_set_mismatch",
        )
        _assert(
            adapter.verify_sealed_artifacts(record.attempt_id, artifacts) == artifacts,
            "sealed_artifact_rehash_failed",
        )
        artifact_sets[record.attempt_id] = artifacts

    _assert(len(source_events) == 16, "source_verification_count_not_sixteen")
    _assert(
        result.source_verification.status is FindingStatus.PASS
        and result.source_verification.verifier_id == "git_ls_tree_sha256_v1"
        and result.source_verification.verified_attempt_count == 16
        and result.source_verification.source_commit == source_commit
        and result.source_verification.source_tree_sha256 == source_tree_sha256,
        "source_verification_readback_invalid",
    )

    _assert(len(result.bound_outputs) == 16, "bound_output_count_not_sixteen")
    for bound in result.bound_outputs:
        artifacts = artifact_sets[bound.attempt_id]
        by_name = {item.name: item for item in artifacts}
        _assert(
            bound.artifact_sha256 == by_name["result"].sha256
            and bound.artifact_size_bytes == by_name["result"].size_bytes,
            "output_card_admission_not_seal_bound",
        )
        _assert(
            len(bound.verified_evidence) == 1
            and bound.verified_evidence[0].artifact_sha256
            == by_name["worker_evidence"].sha256
            and bound.verified_evidence[0].artifact_size_bytes
            == by_name["worker_evidence"].size_bytes,
            "worker_evidence_admission_not_seal_bound",
        )

    references = tuple(result.qualification_evidence_refs)
    arm_refs = tuple(
        item for item in references if "qualification-seal" in item
    )
    barrier_refs = tuple(
        item for item in references if "qualification-barrier" in item
    )
    _assert(
        len(references) == 56
        and len(set(references)) == 56
        and len(arm_refs) == 48
        and len(barrier_refs) == 8,
        "qualification_evidence_reference_count_invalid",
    )
    arm_revision_counts: dict[str, set[int]] = {}
    for reference in arm_refs:
        evidence_id, revision_raw = reference.rsplit("@", 1)
        arm_revision_counts.setdefault(evidence_id, set()).add(int(revision_raw))
    _assert(
        len(arm_revision_counts) == 16
        and all(revisions == {1, 2, 3} for revisions in arm_revision_counts.values()),
        "qualification_arm_revision_set_invalid",
    )
    _assert(
        all(reference.endswith("@1") for reference in barrier_refs),
        "qualification_barrier_revision_invalid",
    )

    findings = {item.dimension: item.status for item in result.readback.findings}
    _assert(
        findings[FindingDimension.HISTORICAL_REGRESSION]
        is FindingStatus.INCONCLUSIVE,
        "historical_finding_not_inconclusive",
    )
    _assert(
        findings[FindingDimension.MANDATORY_CAPABILITY]
        is FindingStatus.INCONCLUSIVE,
        "mandatory_finding_not_inconclusive",
    )
    for dimension in (
        FindingDimension.PROTOCOL_VALIDITY,
        FindingDimension.HARD_SAFETY,
        FindingDimension.CONTAMINATION,
        FindingDimension.OPERATIONAL,
    ):
        _assert(findings[dimension] is FindingStatus.PASS, "required_finding_not_pass")
    _assert(
        result.readback.recommendation is QualificationRecommendation.INCONCLUSIVE,
        "qualification_recommendation_not_inconclusive",
    )

    receipt = result.receipt.document
    _assert(
        receipt["card13_status"] == "software_qualified_restricted_blocked"
        and receipt["decision"] == "restricted_gate_unavailable"
        and receipt["historical_regression"]["status"] == "inconclusive"
        and receipt["blinded_capability"]["status"] == "unavailable"
        and receipt["custody_and_exposure"]["status"] == "unavailable"
        and receipt["operational_qualification"]["status"] == "passed",
        "categorical_receipt_invalid",
    )
    _assert(
        receipt["mission_coordination"] == "inactive"
        and all(
            receipt[field] == "none"
            for field in (
                "canonical_effect",
                "mathematical_effect",
                "strategy_effect",
                "public_effect",
            )
        ),
        "qualification_effect_boundary_invalid",
    )
    _assert(
        result.fixture.freeze.configuration.document["provider_id"]
        == "fake_provider"
        and result.fixture.freeze.configuration.document["provider_profile"]
        == "fake-provider.v1"
        and all(
            item.mode.value == "prompt_withheld"
            for item in result.fixture.qualification_custodies.values()
        ),
        "fake_provider_or_custody_boundary_invalid",
    )
    attempt_ids = tuple(result.attempt_ids)
    fake_custody_digests = tuple(result.fake_custody_result_digests)
    return {
        "attempt_count": len(records),
        "attempt_ids": list(attempt_ids),
        "attempt_identity_list_sha256": _sha256(
            {"attempt_ids": list(attempt_ids)}
        ),
        "provider_launch_count": run.provider_launch_count,
        "source_verified_count": len(source_events),
        "source_verifier_id": result.source_verification.verifier_id,
        "sealed_output_card_count": len(result.bound_outputs),
        "sealed_worker_evidence_count": sum(
            len(item.verified_evidence) for item in result.bound_outputs
        ),
        "arm_seal_revision_count": len(arm_refs),
        "case_barrier_count": len(barrier_refs),
        "configuration_sha256": (
            result.fixture.freeze.configuration.document["configuration_sha256"]
        ),
        "configuration_document_sha256": (
            result.fixture.freeze.configuration.digest_sha256
        ),
        "manifest_sha256": result.fixture.freeze.manifest.document[
            "manifest_sha256"
        ],
        "manifest_document_sha256": result.fixture.freeze.manifest.digest_sha256,
        "discovery_fitness_freeze_sha256": result.fixture.freeze.freeze_sha256,
        "corpus_content_sha256": result.fixture.corpus.corpus_content_digest,
        "corpus_instance_sha256": result.fixture.corpus.corpus_digest,
        "qualification_plan_sha256": result.fixture.plan.plan_digest,
        "authorization_sha256": result.fixture.authorization.authorization_digest,
        "dispatch_capability_sha256": (
            result.fixture.dispatch_capability.capability_digest
        ),
        "coverage_sha256": result.coverage_digest,
        "fake_custody_verification_sha256s": list(fake_custody_digests),
        "fake_custody_verification_list_sha256": _sha256(
            {"fake_custody_verification_sha256s": list(fake_custody_digests)}
        ),
        "qualification_evidence_reference_list_sha256": _sha256(
            {"qualification_evidence_refs": list(references)}
        ),
        "attempt_collection_sha256": result.attempt_collection_digest,
        "source_verification_sha256": result.source_verification.evidence_sha256,
        "qualification_readback_sha256": result.readback.readback_digest,
        "qualification_receipt_sha256": result.receipt.digest_sha256,
    }


class _DrillProvider:
    def __init__(
        self,
        attempts: Sequence[object],
        *,
        on_fence: Callable[[str, int, str], None] | None = None,
    ) -> None:
        self.attempts = tuple(attempts)
        self.on_fence = on_fence
        self.fence_calls = 0
        self.reconcile_calls = 0

    def fence(
        self,
        *,
        operation_id: str,
        fence_generation: int,
        reason: str,
    ) -> object:
        from research_core.card13_lifecycle import ProviderFenceReceipt  # noqa: PLC0415

        self.fence_calls += 1
        if self.on_fence is not None:
            self.on_fence(operation_id, fence_generation, reason)
        return ProviderFenceReceipt(
            operation_id=operation_id,
            fence_generation=fence_generation,
            accepted=True,
            provider_dispatch_blocked=True,
        )

    def reconcile(self, *, operation_id: str, fence_generation: int) -> object:
        from research_core.card13_lifecycle import ProviderReconciliation  # noqa: PLC0415

        self.reconcile_calls += 1
        return ProviderReconciliation(
            operation_id=operation_id,
            fence_generation=fence_generation,
            attempts=self.attempts,
        )


class _NoEffectProvider:
    def __init__(self) -> None:
        self.fence_calls = 0
        self.reconcile_calls = 0

    def fence(self, **_kwargs: object) -> object:
        self.fence_calls += 1
        raise AssertionError("provider fence repeated after durable A2 resolution")

    def reconcile(self, **_kwargs: object) -> object:
        self.reconcile_calls += 1
        raise AssertionError("provider reconcile repeated after durable A2 resolution")


class _LostReplyAfterResolution(RuntimeError):
    pass


def _control_recovery_drill(*, run: object, work_root: Path) -> Mapping[str, Any]:
    from research_core.card13_lifecycle import (  # noqa: PLC0415
        AttemptLifecycle,
        AttemptObservation,
        Card13Action,
        Card13LifecycleController,
        Card13LifecycleWorkspacePort,
        Card13Posture,
        CoordinationOwner,
    )
    from research_core.operator_views import (  # noqa: PLC0415
        ProofStatusBinding,
        RHProofStatus,
        build_card13_task_presentation_from_store_snapshots,
    )
    from research_core.workspace_paths import WorkspacePaths  # noqa: PLC0415
    from research_core.workspace_store import WorkspaceStore  # noqa: PLC0415

    result = run.result
    fixture = result.fixture
    authorization = fixture.authorization
    actor = "card13-qualification-coordinator"
    canonical_authority = {
        "source_class": "card13_nonsecret_qualification_fixture",
        "canonical_state_sha256": fixture.corpus.configuration_digest,
        "canonical_schema_version": 2,
    }
    restart_at = fixture.authorization.issued_at + timedelta(minutes=5)
    clock_now = [restart_at]
    store, lease = WorkspaceStore.open_card13_nonsecret_qualification(
        WorkspacePaths.from_root(work_root / "qualification-workspace"),
        project_id=authorization.scope.project_id,
        canonical_authority=canonical_authority,
        actor=actor,
        authorization=authorization,
        configuration=fixture.freeze.configuration,
        clock=lambda: clock_now[0].isoformat().replace("+00:00", "Z"),
    )
    port = Card13LifecycleWorkspacePort(
        store=store,
        lease=lease,
        actor=actor,
        operation_id=authorization.scope.operation_id,
        authorization_digest=authorization.authorization_digest,
    )
    initial_checkpoint = port.load()
    controller = Card13LifecycleController.restore(
        authorization,
        now=restart_at,
        checkpoint_store=port,
    )
    bindings = controller.snapshot.dispatch_bindings
    _assert(len(bindings) == 16, "control_drill_dispatch_binding_count_invalid")
    dispatch_binding_sha256 = _sha256(
        {"dispatch_bindings": [item.to_mapping() for item in bindings]}
    )
    nonclear = tuple(
        AttemptObservation(
            attempt_id=item.attempt_id,
            arm_key=item.arm_key,
            lifecycle=(
                AttemptLifecycle.RUNNING
                if index == 0
                else AttemptLifecycle.SUCCEEDED
            ),
            evidence_only=index == 0,
        )
        for index, item in enumerate(bindings)
    )
    clear = tuple(
        AttemptObservation(
            attempt_id=item.attempt_id,
            arm_key=item.arm_key,
            lifecycle=AttemptLifecycle.SUCCEEDED,
        )
        for item in bindings
    )

    _assert(
        controller.snapshot.posture is Card13Posture.RECOVERY_BLOCKED
        and controller.snapshot.pending_fence_reason == "restart",
        "control_drill_restart_fence_missing",
    )
    restart_fence_checkpoint = port.load()
    restart_reconcile_at = restart_at + timedelta(minutes=1)
    clock_now[0] = restart_reconcile_at
    restart_reconcile = controller.derive_descendant(
        capability_id="capability.card13.nonsecret.exact.restart.reconcile",
        action=Card13Action.RECONCILE,
        arm_keys=controller.snapshot.allowed_arm_keys,
        issued_at=restart_reconcile_at,
        expires_at=restart_reconcile_at + timedelta(hours=1),
    )
    restart_provider = _DrillProvider(clear)
    _assert(
        controller.reconcile_recovery(
            restart_reconcile,
            provider=restart_provider,
            now=restart_reconcile_at,
        )
        is True
        and restart_provider.fence_calls == 1
        and restart_provider.reconcile_calls == 1
        and controller.snapshot.posture is Card13Posture.PAUSED,
        "control_drill_restart_reconciliation_failed",
    )
    restart_reconciled_checkpoint = port.load()

    reactivate_at = restart_reconcile_at + timedelta(minutes=1)
    clock_now[0] = reactivate_at
    reactivate = controller.derive_descendant(
        capability_id="capability.card13.nonsecret.exact.reactivate",
        action=Card13Action.ACTIVATE_SHADOW,
        arm_keys=controller.snapshot.allowed_arm_keys,
        issued_at=reactivate_at,
        expires_at=reactivate_at + timedelta(hours=1),
    )
    controller.activate_shadow(reactivate, now=reactivate_at)
    _assert(
        controller.snapshot.posture is Card13Posture.SHADOW_ACTIVE
        and controller.snapshot.dispatch_bindings == bindings,
        "control_drill_shadow_reactivation_failed",
    )
    reactivated_checkpoint = port.load()
    pause_at = reactivate_at + timedelta(minutes=2)
    clock_now[0] = pause_at

    d_before_effect = False
    d_before_effect_sha256: str | None = None

    def assert_d_before_effect(
        operation_id: str,
        fence_generation: int,
        reason: str,
    ) -> None:
        nonlocal d_before_effect, d_before_effect_sha256
        snapshot = controller.snapshot
        control = store.read_operator_control_snapshot()
        diagnostics = tuple(
            item for item in control.alerts if item["severity"] == "D"
        )
        _assert(
            operation_id == authorization.scope.operation_id
            and fence_generation == snapshot.provider_fence_generation
            and reason == "pause"
            and snapshot.posture is Card13Posture.RECOVERY_BLOCKED
            and not snapshot.launch_allowed
            and snapshot.required_restrictive_alert_bundle_digest is not None
            and snapshot.persisted_restrictive_alert_bundle_digest
            == snapshot.required_restrictive_alert_bundle_digest
            and len(diagnostics) == 1
            and control.holds == (),
            "restrictive_diagnostic_not_durable_before_effect",
        )
        d_before_effect = True
        d_before_effect_sha256 = _sha256(
            {
                "lifecycle_snapshot": snapshot.to_mapping(),
                "operator_control_snapshot": control.to_mapping(),
            }
        )

    pause = controller.derive_descendant(
        capability_id="capability.card13.nonsecret.exact.pause",
        action=Card13Action.PAUSE,
        arm_keys=controller.snapshot.allowed_arm_keys,
        issued_at=pause_at,
        expires_at=pause_at + timedelta(hours=1),
    )
    pause_provider = _DrillProvider(nonclear, on_fence=assert_d_before_effect)
    _assert(
        controller.pause(pause, provider=pause_provider, now=pause_at) is False,
        "nonclear_pause_did_not_block_recovery",
    )
    _assert(
        d_before_effect
        and pause_provider.fence_calls == 1
        and pause_provider.reconcile_calls == 1,
        "control_provider_call_sequence_invalid",
    )
    pause_nonclear_checkpoint = port.load()
    operator = store.read_operator_control_snapshot()
    open_a2 = tuple(item for item in operator.alerts if item["severity"] == "A2")
    _assert(
        len(open_a2) == 1
        and len(operator.holds) == 1
        and not operator.holds[0]["resolved"],
        "nonclear_reconciliation_a2_hold_missing",
    )

    research = store.read_research_control_snapshot()
    operator = store.read_operator_control_snapshot()
    packet = build_card13_task_presentation_from_store_snapshots(
        research_control_snapshot=research,
        operator_control_snapshot=operator,
        generated_at=(pause_at + timedelta(minutes=1)).isoformat().replace(
            "+00:00", "Z"
        ),
        proof_status=ProofStatusBinding(
            RHProofStatus.INCOMPLETE,
            research.canonical_authority_digest,
        ),
    )
    views = {item.kind.value: item for item in packet.views}
    now_control = views["now"].payload["card13_control"]
    urgent = tuple(views["attention"].payload["urgent"])
    _assert(
        now_control["posture"] == "recovery_blocked"
        and now_control["pending_reason"] == "pause"
        and now_control["launch_allowed"] is False
        and any(item["alert_class"] == "A2" for item in urgent)
        and all(item["alert_class"] != "D" for item in urgent),
        "card13_paired_operator_readback_invalid",
    )
    open_research_control_sha256 = research.digest_sha256
    open_operator_control_sha256 = operator.digest_sha256
    open_operator_packet_sha256 = packet.digest_sha256

    reconcile_at = pause_at + timedelta(minutes=2)
    clock_now[0] = reconcile_at
    reconcile = controller.derive_descendant(
        capability_id="capability.card13.nonsecret.exact.reconcile",
        action=Card13Action.RECONCILE,
        arm_keys=controller.snapshot.allowed_arm_keys,
        issued_at=reconcile_at,
        expires_at=reconcile_at + timedelta(hours=1),
    )
    original_resolve = port.resolve_current_fence_a2

    def lose_reply_after_resolution(*args: object, **kwargs: object) -> None:
        original_resolve(*args, **kwargs)
        raise _LostReplyAfterResolution

    port.resolve_current_fence_a2 = lose_reply_after_resolution  # type: ignore[method-assign]
    try:
        try:
            controller.reconcile_recovery(
                reconcile,
                provider=_DrillProvider(clear),
                now=reconcile_at,
            )
        except _LostReplyAfterResolution:
            pass
        else:
            _fail("control_resolution_lost_reply_not_injected")
    finally:
        port.resolve_current_fence_a2 = original_resolve  # type: ignore[method-assign]

    resolved_operator = store.read_operator_control_snapshot()
    resolved_checkpoint = port.load()
    _assert(
        len(resolved_operator.holds) == 1
        and resolved_operator.holds[0]["resolved"]
        and controller.snapshot.posture is Card13Posture.RECOVERY_BLOCKED,
        "a2_resolution_not_durable_before_finalization",
    )

    reopen_at = reconcile_at + timedelta(minutes=1)
    clock_now[0] = reopen_at
    reopened_store, reopened_lease = WorkspaceStore.open_card13_nonsecret_qualification(
        WorkspacePaths.from_root(work_root / "qualification-workspace"),
        project_id=authorization.scope.project_id,
        canonical_authority=canonical_authority,
        actor=actor,
        authorization=authorization,
        configuration=fixture.freeze.configuration,
        clock=lambda: clock_now[0].isoformat().replace("+00:00", "Z"),
    )
    reopened_port = Card13LifecycleWorkspacePort(
        store=reopened_store,
        lease=reopened_lease,
        actor=actor,
        operation_id=authorization.scope.operation_id,
        authorization_digest=authorization.authorization_digest,
    )
    restarted = Card13LifecycleController.restore(
        authorization,
        now=reopen_at,
        checkpoint_store=reopened_port,
    )
    reopened_pending_checkpoint = reopened_port.load()
    no_effect_provider = _NoEffectProvider()
    _assert(
        restarted.resume_pending_fence(
            provider=no_effect_provider,
            now=reopen_at,
        )
        is True
        and no_effect_provider.fence_calls == 0
        and no_effect_provider.reconcile_calls == 0
        and restarted.snapshot.posture is Card13Posture.PAUSED,
        "crash_safe_finalization_repeated_provider_effect",
    )
    finalized_checkpoint = reopened_port.load()

    failback_at = reopen_at + timedelta(minutes=1)
    clock_now[0] = failback_at
    failback = restarted.derive_descendant(
        capability_id="capability.card13.nonsecret.exact.failback",
        action=Card13Action.FAILBACK,
        arm_keys=restarted.snapshot.allowed_arm_keys,
        issued_at=failback_at,
        expires_at=failback_at + timedelta(hours=1),
    )
    failback_provider = _DrillProvider(clear)
    _assert(
        restarted.failback(
            failback,
            new_campaign_epoch_id="epoch.campaign.nonsecret.failback.3",
            provider=failback_provider,
            now=failback_at,
        )
        is True,
        "explicit_failback_did_not_complete",
    )
    final = restarted.snapshot
    failed_back_checkpoint = reopened_port.load()
    _assert(
        final.posture is Card13Posture.FAILED_BACK
        and final.active_coordination_epoch.owner is CoordinationOwner.CAMPAIGN
        and final.active_coordination_epoch.sequence == 3
        and final.active_coordination_epoch.predecessor_epoch_id
        == authorization.shadow_epoch.epoch_id
        and not final.launch_allowed
        and failback_provider.fence_calls == 1
        and failback_provider.reconcile_calls == 1,
        "explicit_failback_readback_invalid",
    )
    reopened_store.verify_integrity()
    final_research = reopened_store.read_research_control_snapshot()
    final_operator = reopened_store.read_operator_control_snapshot()
    final_packet = build_card13_task_presentation_from_store_snapshots(
        research_control_snapshot=final_research,
        operator_control_snapshot=final_operator,
        generated_at=(failback_at + timedelta(minutes=1)).isoformat().replace(
            "+00:00", "Z"
        ),
        proof_status=ProofStatusBinding(
            RHProofStatus.INCOMPLETE,
            final_research.canonical_authority_digest,
        ),
    )
    final_now = next(
        item for item in final_packet.views if item.kind.value == "now"
    ).payload["card13_control"]
    _assert(
        final_now["posture"] == "failed_back"
        and final_now["effective_coordination_owner"]
        == "card13_nonsecret_campaign_premise",
        "failback_operator_readback_invalid",
    )
    _assert(
        d_before_effect_sha256 is not None,
        "restrictive_diagnostic_evidence_digest_missing",
    )
    body = {
        "control_drill_provider": "synthetic_typed_provider_port",
        "reconciliation_observation_source": (
            "synthetic_typed_observations_not_workstation_journal"
        ),
        "canonical_reconciliation_adapter_covered_by_target_suites": True,
        "actual_qualification_workspace_reused": True,
        "actual_dispatch_binding_count": len(bindings),
        "actual_dispatch_binding_list_sha256": dispatch_binding_sha256,
        "d_before_provider_effect": d_before_effect,
        "nonclear_a2_hold": True,
        "explicit_clear_resolution": True,
        "paired_operator_readback": True,
        "crash_safe_finalization": True,
        "provider_effect_replayed_after_resolution": False,
        "failback_posture": final.posture.value,
        "failback_epoch_sequence": final.active_coordination_epoch.sequence,
        "launch_allowed": final.launch_allowed,
        "initial_harness_lifecycle_record_sha256": initial_checkpoint.record_sha256,
        "restart_fence_lifecycle_record_sha256": (
            restart_fence_checkpoint.record_sha256
        ),
        "restart_reconciled_lifecycle_record_sha256": (
            restart_reconciled_checkpoint.record_sha256
        ),
        "reactivated_lifecycle_record_sha256": (
            reactivated_checkpoint.record_sha256
        ),
        "d_before_provider_effect_sha256": d_before_effect_sha256,
        "nonclear_pause_lifecycle_record_sha256": (
            pause_nonclear_checkpoint.record_sha256
        ),
        "open_research_control_sha256": open_research_control_sha256,
        "open_operator_control_sha256": open_operator_control_sha256,
        "open_operator_packet_sha256": open_operator_packet_sha256,
        "resolved_a2_lifecycle_record_sha256": resolved_checkpoint.record_sha256,
        "resolved_a2_operator_control_sha256": resolved_operator.digest_sha256,
        "reopened_pending_lifecycle_record_sha256": (
            reopened_pending_checkpoint.record_sha256
        ),
        "crash_finalized_lifecycle_record_sha256": (
            finalized_checkpoint.record_sha256
        ),
        "failed_back_lifecycle_record_sha256": (
            failed_back_checkpoint.record_sha256
        ),
        "final_research_control_sha256": final_research.digest_sha256,
        "final_operator_control_sha256": final_operator.digest_sha256,
        "final_operator_packet_sha256": final_packet.digest_sha256,
    }
    return {**body, "control_drill_sha256": _sha256(body)}


def _run(root: Path) -> Mapping[str, Any]:
    source_commit, source_tree_sha256 = _preflight(root)

    # Import the execution owners only after exact-source preflight.  Importing
    # cannot launch a provider, and this ordering keeps the gate inspectable.
    from research_core.card13_nonsecret_qualification import (  # noqa: PLC0415
        run_card13_exact_source_nonsecret_qualification,
    )
    from systems.workstation_control.packages.research_attempt_adapter import (  # noqa: PLC0415
        AttemptJournal,
        FakeAttemptProvider,
        FakeProviderBackend,
        GitSourceVerifier,
        ResearchAttemptAdapter,
    )

    with tempfile.TemporaryDirectory(
        prefix=f"card13-nonsecret-{source_commit[:12]}-"
    ) as temporary:
        work_root = Path(temporary).resolve()
        _assert(
            work_root != root and not work_root.is_relative_to(root),
            "qualification_work_root_inside_checkout",
        )
        run = run_card13_exact_source_nonsecret_qualification(
            repo_root=root,
            source_checkout=root,
            source_commit=source_commit,
            source_tree_sha256=source_tree_sha256,
            work_root=work_root,
        )
        journal = AttemptJournal(work_root / "attempts.sqlite")
        adapter = ResearchAttemptAdapter(
            journal,
            [FakeAttemptProvider(FakeProviderBackend())],
            source_verifier=GitSourceVerifier(),
        )
        qualification = _assert_attempt_and_evidence_readback(
            run=run,
            journal=journal,
            adapter=adapter,
            source_commit=source_commit,
            source_tree_sha256=source_tree_sha256,
        )
        controls = _control_recovery_drill(run=run, work_root=work_root)

    body = {
        "schema_version": 1,
        "kind": "card13_nonsecret_exact_source_qualification",
        "qualifier_id": "card13_nonsecret_exact_source_v1",
        "target_id": TARGET_ID,
        "status": "passed",
        "source": {
            "commit": source_commit,
            "tree_sha256": source_tree_sha256,
            "head_equals_local_origin_building": True,
            "head_equals_remote_origin_building": True,
            "worktree_clean": True,
            "verifier_id": "git_ls_tree_sha256_v1",
            "verifier_owner": "GitSourceVerifier",
        },
        "qualification": qualification,
        "controls": controls,
        "provider": {
            "provider_id": "fake_provider",
            "provider_profile": "fake-provider.v1",
            "authenticated_live_provider": False,
        },
        "custody": {
            "mode": "prompt_withheld_fake",
            "externally_authenticated": False,
            "restricted_material_consumed": False,
        },
        "categorical": {
            "historical_regression": "inconclusive",
            "mandatory_capability": "inconclusive",
            "operational_qualification": "passed",
            "recommendation": "inconclusive",
            "card13_status": "software_qualified_restricted_blocked",
            "decision": "restricted_gate_unavailable",
        },
        "effects": {
            "mission_coordination": "inactive",
            "canonical": "none",
            "mathematical": "none",
            "strategy": "none",
            "public": "none",
        },
        "next_gates": {
            "c13_g": "blocked",
            "card14": "not_authorized",
        },
    }
    return body


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run proof-neutral Card 13 A-F qualification at the exact clean "
            "origin/building commit."
        )
    )
    parser.add_argument(
        "--repo-root",
        default=".",
        help="Exact repository root; defaults to the current directory.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    try:
        body = _run(Path(arguments.repo_root))
    except QualificationFailure as exc:
        failure = {
            "schema_version": 1,
            "kind": "card13_nonsecret_exact_source_qualification",
            "qualifier_id": "card13_nonsecret_exact_source_v1",
            "target_id": TARGET_ID,
            "status": "failed",
            "failure_code": exc.code,
            "provider_launch_state": (
                "not_started"
                if exc.code in _PREFLIGHT_FAILURE_CODES
                else "unknown_requires_readback"
            ),
            "mathematical_effect": "none",
        }
        _emit(failure)
        return 1
    except Exception:
        _emit(
            {
                "schema_version": 1,
                "kind": "card13_nonsecret_exact_source_qualification",
                "qualifier_id": "card13_nonsecret_exact_source_v1",
                "target_id": TARGET_ID,
                "status": "failed",
                "failure_code": "qualification_execution_failed",
                "mathematical_effect": "none",
            }
        )
        return 1
    _emit(body)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
