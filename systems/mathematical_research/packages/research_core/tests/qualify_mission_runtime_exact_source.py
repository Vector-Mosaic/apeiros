"""Exact-source proof-neutral qualification for the generic Mission runtime."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[5]
PACKAGE_ROOT = Path(__file__).resolve().parents[1]
WORKSTATION_PACKAGES = REPO_ROOT / "systems" / "workstation_control" / "packages"
TEST_ROOT = Path(__file__).resolve().parent
for value in (PACKAGE_ROOT, WORKSTATION_PACKAGES, TEST_ROOT):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from research_attempt_adapter import (  # noqa: E402
    AttemptJournal,
    FakeAttemptProvider,
    FakeProviderBackend,
    GitSourceVerifier,
    InjectedCrash,
    OutputArtifact,
    ProviderObservation,
    ProviderState,
    ResearchAttemptAdapter,
    sha256_file,
)
from research_core.mission_attempt_runtime import (  # noqa: E402
    MissionAttemptExecutionConfiguration,
    dispatch_prepared_mission_session_attempt,
    prepare_mission_session_attempt,
    reconcile_mission_session_attempt,
)
from research_core.canonical_snapshot import (  # noqa: E402
    load_canonical_snapshot,
)
from research_core.mission_runtime import (  # noqa: E402
    BranchWorkSessionRequest,
    plan_and_activate_branch_work_session,
)
from research_core.mission_model import validate_mission_bundle  # noqa: E402
from research_core.research_projections import (  # noqa: E402
    project_autonomous_context,
)
from research_core.workspace_paths import WorkspacePaths  # noqa: E402
from research_core.workspace_recovery import (  # noqa: E402
    derive_mission_attempt_recovery_readback,
)
from research_core.workspace_schema import IdentityKind, TypedWorkspaceId  # noqa: E402
from research_core.workspace_store import WorkspaceStore  # noqa: E402
from research_core_test_support import (  # noqa: E402
    autonomous_loop_compose_store_context,
    autonomous_loop_fake_provider_input_capability,
    current_attempt_reservations,
    current_single_attempt_policy,
    mission_runtime_bootstrap_document,
)


SCHEMA_VERSION = "mr.mission_runtime_exact_source_qualification.v1"
REMOTE_NAME = "origin"
REMOTE_TRACKING_REF = "refs/remotes/origin/building"
REMOTE_HEAD_REF = "refs/heads/building"
SESSION_ID = "session.1"


class QualificationFailure(RuntimeError):
    """Stable fail-closed error whose detail is not emitted to stdout."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class ExactSource:
    commit: str
    tree_sha256: str


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _git(root: Path, *args: str) -> bytes:
    completed = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        check=False,
        shell=False,
    )
    if completed.returncode != 0:
        raise QualificationFailure(
            "source_git_command_failed",
            "Git could not establish exact source authority.",
        )
    return completed.stdout


def _commit(raw: bytes, label: str) -> str:
    try:
        value = raw.decode("ascii").strip().lower()
    except UnicodeDecodeError as exc:
        raise QualificationFailure(
            "source_commit_invalid",
            f"{label} did not return an ASCII commit.",
        ) from exc
    if len(value) != 40 or any(character not in "0123456789abcdef" for character in value):
        raise QualificationFailure(
            "source_commit_invalid",
            f"{label} did not return one exact SHA-1 commit.",
        )
    return value


def _preflight(repo_root: Path) -> ExactSource:
    """Establish clean, live pushed authority before any provider is built."""

    root = repo_root.resolve(strict=True)
    status = _git(root, "status", "--porcelain=v1", "--untracked-files=all")
    if status:
        raise QualificationFailure(
            "source_checkout_dirty",
            "Exact-source qualification requires a completely clean checkout.",
        )
    head = _commit(
        _git(root, "rev-parse", "--verify", "HEAD^{commit}"),
        "HEAD",
    )
    local_remote = _commit(
        _git(root, "rev-parse", "--verify", f"{REMOTE_TRACKING_REF}^{{commit}}"),
        "local origin/building",
    )
    advertised = _git(
        root,
        "ls-remote",
        "--exit-code",
        REMOTE_NAME,
        REMOTE_HEAD_REF,
    )
    lines = [line for line in advertised.splitlines() if line.strip()]
    if len(lines) != 1:
        raise QualificationFailure(
            "source_remote_ref_ambiguous",
            "The live building ref did not advertise exactly once.",
        )
    parts = lines[0].split()
    if len(parts) != 2 or parts[1] != REMOTE_HEAD_REF.encode("ascii"):
        raise QualificationFailure(
            "source_remote_ref_invalid",
            "The live building ref advertisement was malformed.",
        )
    live_remote = _commit(parts[0], "live origin/building")
    if len({head, local_remote, live_remote}) != 1:
        raise QualificationFailure(
            "source_commit_not_exact_remote",
            "HEAD, local origin/building, and live origin/building differ.",
        )
    raw_tree = _git(root, "ls-tree", "-r", "-z", "--full-tree", "HEAD")
    if not raw_tree:
        raise QualificationFailure(
            "source_tree_empty",
            "The exact committed source tree is empty.",
        )
    return ExactSource(commit=head, tree_sha256=_sha256(raw_tree))


def _require(condition: bool, code: str, message: str) -> None:
    if not condition:
        raise QualificationFailure(code, message)


def _preconditions(store: WorkspaceStore) -> dict[str, Any]:
    metadata = store.read_metadata()
    return {
        "expected_project_commit": int(metadata["current_project_commit"]),
        "expected_root_digest": str(metadata["current_root_digest"]),
        "expected_canonical_authority_digest": str(
            metadata["canonical_authority_digest"]
        ),
    }


def _outside_repo(path: Path, repo_root: Path) -> bool:
    try:
        path.resolve().relative_to(repo_root.resolve())
    except ValueError:
        return True
    return False


def _run_qualification(repo_root: Path, source: ExactSource) -> dict[str, Any]:
    canonical_path = (
        repo_root
        / "systems"
        / "mathematical_research"
        / "projects"
        / "riemann_hypothesis"
        / "research_state.json"
    )
    canonical_before = _sha256(canonical_path.read_bytes())
    loaded_canonical = load_canonical_snapshot(repo_root)
    _require(
        loaded_canonical.ok and loaded_canonical.value is not None,
        "canonical_snapshot_invalid",
        "The exact source cannot issue its canonical mathematical snapshot.",
    )
    canonical_snapshot = loaded_canonical.value
    authority_vector = canonical_snapshot.authority_vector
    canonical_authority = {
        "source_class": authority_vector.source_class.value,
        "canonical_state_sha256": authority_vector.canonical_state_sha256,
        "canonical_schema_version": authority_vector.canonical_schema_version,
    }
    _require(
        canonical_authority["canonical_state_sha256"] == canonical_before,
        "canonical_snapshot_source_mismatch",
        "The issued canonical snapshot differs from the exact source bytes.",
    )
    projected = project_autonomous_context(canonical_snapshot)
    _require(
        projected.ok and projected.value is not None,
        "autonomous_projection_invalid",
        "The exact canonical snapshot cannot issue autonomous projections.",
    )
    projections = projected.value

    with tempfile.TemporaryDirectory(prefix="mr-mission-runtime-") as raw_root:
        external_root = Path(raw_root).resolve()
        _require(
            _outside_repo(external_root, repo_root),
            "qualification_root_not_external",
            "The qualification root must be outside the source checkout.",
        )
        paths = WorkspacePaths.from_root(external_root / "workspace")
        store = WorkspaceStore.initialize_mission_runtime(
            paths,
            project_id="project.rh",
            canonical_snapshot=canonical_snapshot,
            actor="mission-runtime-qualifier",
        )
        lease = store.claim_writer(
            owner="mission-runtime-qualifier",
            creation_basis="exact-source-runtime-qualification",
            **_preconditions(store),
        )

        document = mission_runtime_bootstrap_document()
        document["contexts"] = []
        document["sessions"] = []
        document["reservations"] = []
        validated = validate_mission_bundle(document)
        _require(
            validated.ok and validated.value is not None,
            "mission_fixture_invalid",
            "The caller-authored autonomous Mission is invalid.",
        )
        store.persist_mission_runtime_bundle(
            validated.value,
            lease=lease,
            command_id="mission-runtime-qualification.bootstrap",
            actor="mission-runtime-qualifier",
            **_preconditions(store),
        )
        capability = autonomous_loop_fake_provider_input_capability()
        output_root = external_root / "provider-output"
        journal_path = external_root / "workstation-attempts.sqlite"
        backend = FakeProviderBackend()
        provider = FakeAttemptProvider(backend, input_capability=capability)
        planning_adapter = ResearchAttemptAdapter(
            AttemptJournal(external_root / "planning-attempts.sqlite"),
            [provider],
            source_verifier=GitSourceVerifier(),
        )
        composed_context = autonomous_loop_compose_store_context(
            store=store,
            canonical_snapshot=canonical_snapshot,
            projections=projections,
            topology="branch_work",
            session_id=SESSION_ID,
            context_id="context.exact-source.1",
            semantic_output_kind="research_synthesis_outcome",
            strategy_id="strategy.theta.1",
            program_revision="program.theta@1",
            provider_input_capability=capability,
            repo_root=repo_root,
        )
        plan_and_activate_branch_work_session(
            store,
            adapter=planning_adapter,
            lease=lease,
            canonical_snapshot=canonical_snapshot,
            projections=projections,
            request=BranchWorkSessionRequest(
                composed_context=composed_context,
                resource_reservations=current_attempt_reservations(
                    identity_prefix="reservation.exact-source.1",
                ),
                attempt_policy=current_single_attempt_policy(),
            ),
            actor="mission-runtime-qualifier",
        )
        mission = store.read_mission_runtime_snapshot().mission_bundle
        mission_digest_before = mission.digest_sha256
        strategy_id = str(mission.document["strategies"][0]["strategy_id"])
        strategy_key = TypedWorkspaceId(IdentityKind.STRATEGY, strategy_id)
        strategy_before = store.get_head(strategy_key)
        _require(
            strategy_before is not None,
            "strategy_head_missing",
            "The caller-authored Strategy head was not persisted.",
        )

        configuration = MissionAttemptExecutionConfiguration(
            configuration_id="configuration.exact-source.1",
            source_commit=source.commit,
            source_tree_sha256=source.tree_sha256,
            provider_id="fake_provider",
            provider_profile="fake-provider.v1",
            model_profile="fake-model.v1",
            reasoning_effort="not_applicable",
            sandbox_policy="read-only",
            resource_request={
                "vcpu": 4,
                "memory_mb": 8192,
                "disk_mb": 20480,
                "timeout_seconds": 3600,
                "max_output_bytes": 1024 * 1024,
            },
            allowed_tools=("python",),
            network_policy="denied",
            network_allowlist=(),
            cancellation_policy={
                "authorization_bound": True,
                "coordination_bound": True,
                "on_pause": "request_cancel",
                "on_revoke": "request_cancel",
                "retry_on_unknown": False,
            },
            execution_policy_requirements={
                "resource_minimum": "hard",
                "tool_minimum": "hard",
                "network_minimum": "hard",
                "sandbox_minimum": "hard",
            },
            working_directory=str(repo_root),
            output_root=str(output_root),
            created_at="2026-08-09T12:00:00Z",
        )

        def complete(request: Any) -> None:
            output = Path(request.execution_spec.output_directory) / "result.txt"
            output.write_text("exact bounded provider result\n", encoding="utf-8")
            backend.observations[request.attempt_id] = ProviderObservation(
                provider_id=provider.provider_id,
                provider_ref=f"fake:{request.attempt_id}",
                state=ProviderState.SUCCEEDED,
                detail_code="fake_succeeded",
                exit_code=0,
                artifacts=(
                    OutputArtifact(
                        name="result",
                        path=str(output),
                        sha256=sha256_file(output),
                        size_bytes=output.stat().st_size,
                        media_type="text/plain",
                        encoding="utf-8",
                    ),
                ),
            )

        backend.on_launch = complete

        def crash_after_launch(point: str, _record: Any) -> None:
            if point == "after_provider_launch_before_result_persisted":
                raise InjectedCrash()

        journal = AttemptJournal(journal_path)
        crashing_adapter = ResearchAttemptAdapter(
            journal,
            [provider],
            source_verifier=GitSourceVerifier(),
            failure_injector=crash_after_launch,
        )
        try:
            prepare_mission_session_attempt(
                store=store,
                lease=lease,
                adapter=crashing_adapter,
                mission_bundle=mission,
                session_id=SESSION_ID,
                configuration=configuration,
                repo_root=repo_root,
                actor="mission-runtime-qualifier",
            )
            dispatch_prepared_mission_session_attempt(
                store=store,
                lease=lease,
                adapter=crashing_adapter,
                mission_bundle=mission,
                session_id=SESSION_ID,
                repo_root=repo_root,
                actor="mission-runtime-qualifier",
            )
        except InjectedCrash:
            pass
        else:
            raise QualificationFailure(
                "lost_reply_seam_not_reached",
                "The exact post-launch lost-reply seam was not exercised.",
            )

        pending = derive_mission_attempt_recovery_readback(
            store,
            session_id=SESSION_ID,
            workstation_journal=journal,
        )
        _require(
            pending.classification == "result_persistence_pending"
            and pending.next_action == "reconcile_without_dispatch"
            and not pending.blind_relaunch_permitted,
            "lost_reply_readback_invalid",
            "Recovery did not prohibit blind relaunch after the lost reply.",
        )

        reopened_paths = WorkspacePaths.from_root(paths.root)
        reopened = WorkspaceStore.open(
            reopened_paths,
            expected_project_id="project.rh",
            expected_canonical_authority=canonical_authority,
        )
        reopened_journal = AttemptJournal(journal_path)
        reopened_adapter = ResearchAttemptAdapter(
            reopened_journal,
            [FakeAttemptProvider(backend, input_capability=capability)],
            source_verifier=GitSourceVerifier(),
        )
        outcome = reconcile_mission_session_attempt(
            store=reopened,
            lease=lease,
            adapter=reopened_adapter,
            mission_bundle=mission,
            session_id=SESSION_ID,
            repo_root=repo_root,
            actor="mission-runtime-qualifier",
        )
        _require(
            outcome.status == "settled" and not outcome.provider_launch_performed,
            "reconcile_did_not_settle",
            "Reopen/reconcile did not settle without dispatch.",
        )
        _require(
            backend.launch_calls == 1 and backend.reconcile_calls == 1,
            "provider_effect_count_invalid",
            "Reopen/reconcile performed an unexpected provider effect.",
        )
        snapshot = reopened.read_mission_attempt_snapshot(session_id=SESSION_ID)
        _require(
            snapshot.intent is not None
            and snapshot.prepared_binding is not None
            and len(snapshot.result_receipts) == 1
            and snapshot.attempt_reference is not None
            and snapshot.evidence_binding is not None
            and snapshot.settlement is not None,
            "mission_attempt_chain_incomplete",
            "The persisted Mission/Attempt/Evidence/settlement chain is incomplete.",
        )
        _require(
            snapshot.settlement["evidence_binding_id"]
            == snapshot.evidence_binding["binding_id"]
            and snapshot.evidence_binding["result_digest"]
            == snapshot.result_receipts[0]["envelope_digest"],
            "evidence_settlement_binding_invalid",
            "Settlement is not bound to the exact verified Evidence result.",
        )
        recovery = derive_mission_attempt_recovery_readback(
            reopened,
            session_id=SESSION_ID,
            workstation_journal=reopened_journal,
        )
        _require(
            recovery.classification == "settled"
            and recovery.next_action == "none"
            and not recovery.blind_relaunch_permitted,
            "settled_recovery_readback_invalid",
            "Settled recovery readback is not final and relaunch-free.",
        )
        reopened.verify_integrity()

        strategy_after = reopened.get_head(strategy_key)
        _require(
            strategy_after is not None
            and strategy_after.payload_digest == strategy_before.payload_digest,
            "strategy_effect_detected",
            "The concrete Attempt changed the caller-authored Strategy.",
        )
        _require(
            mission.digest_sha256 == mission_digest_before
            and outcome.canonical_effect == "none"
            and outcome.mathematical_effect == "none"
            and outcome.strategy_effect == "none"
            and snapshot.canonical_effect == "none"
            and recovery.canonical_effect == "none",
            "proof_neutrality_invalid",
            "The runtime outcome or readback was not proof-neutral.",
        )
        _require(
            _sha256(canonical_path.read_bytes()) == canonical_before,
            "canonical_state_changed",
            "The qualification changed canonical mathematical state.",
        )
        source_after = _preflight(repo_root)
        _require(
            source_after == source,
            "source_authority_changed",
            "Source authority changed during qualification.",
        )

        required_digests = (
            outcome.result_digest,
            outcome.evidence_binding_digest,
            outcome.settlement_transition_digest,
        )
        _require(
            all(value is not None for value in required_digests),
            "qualification_digest_missing",
            "The settled result omitted a required digest.",
        )
        return {
            "schema_version": SCHEMA_VERSION,
            "status": "passed",
            "source_commit": source.commit,
            "source_tree_sha256": source.tree_sha256,
            "canonical_state_sha256": canonical_before,
            "mission_bundle_sha256": mission_digest_before,
            "strategy_head_sha256": strategy_before.payload_digest,
            "session_id_sha256": _sha256(SESSION_ID.encode("utf-8")),
            "intent_sha256": outcome.intent_digest,
            "attempt_id_sha256": _sha256(outcome.attempt_id.encode("utf-8")),
            "prepared_binding_sha256": outcome.prepared_binding_digest,
            "result_sha256": outcome.result_digest,
            "evidence_binding_sha256": outcome.evidence_binding_digest,
            "settlement_transition_sha256": outcome.settlement_transition_digest,
            "final_root_sha256": outcome.root_digest,
            "recovery_readback_sha256": recovery.digest_sha256,
            "provider_launch_count": backend.launch_calls,
            "provider_reconcile_count": backend.reconcile_calls,
            "blind_relaunch_permitted": recovery.blind_relaunch_permitted,
            "canonical_effect": "none",
            "mathematical_effect": "none",
            "strategy_effect": "none",
            "public_effect": "none",
        }


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, sort_keys=True, separators=(",", ":")))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Qualify the exact-source generic Mission runtime."
    )
    parser.add_argument("--repo-root", default=str(REPO_ROOT))
    args = parser.parse_args(argv)
    try:
        root = Path(args.repo_root).resolve(strict=True)
        source = _preflight(root)
        payload = _run_qualification(root, source)
    except QualificationFailure as exc:
        _emit(
            {
                "schema_version": SCHEMA_VERSION,
                "status": "failed",
                "failure_code": exc.code,
            }
        )
        return 1
    except Exception:
        _emit(
            {
                "schema_version": SCHEMA_VERSION,
                "status": "failed",
                "failure_code": "qualification_unexpected_failure",
            }
        )
        return 1
    _emit(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
