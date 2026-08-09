from __future__ import annotations

import copy
import hashlib
import os
import re
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Iterator
from unittest.mock import patch

from research_core.admission_preparation import (
    INCUMBENT_ADMISSION_ADAPTER_ID,
    INCUMBENT_ADMISSION_ADAPTER_SHA256,
    INCUMBENT_ADMISSION_ADAPTER_VERSION,
)
from research_core.attempt_contract import session_semantic_intent_digest
from research_core.historical_replay import compare_json_pointer_delta
from research_core.json_support import canonical_json_bytes, loads_strict_json_bytes
from research_core.mission_model import session_plan_digest
from research_core.workspace_commands import (
    AlertClass,
    AuthenticatedPrincipal,
    CommandClass,
    CommandEnvelope,
    CommandKind,
    CommandTarget,
    OpenHold,
    OperatorRole,
    OperatorStateSnapshot,
)


SHA = "a" * 64
DIGEST_A = "a" * 64
DIGEST_B = "b" * 64
DIGEST_C = "c" * 64
DIGEST_D = "d" * 64
TARGET = CommandTarget("mission", "mission:M1", 4)
_SOURCE_COMMIT_RE = re.compile(r"^[0-9a-f]{40,64}$")


class TestSourceBindingError(RuntimeError):
    """Raised when neither Git nor the sealed worker source bundle proves identity."""


def resolve_verified_test_source_commit(repo_root: Path | str) -> tuple[str, bool]:
    """Return ``(commit, archive_bound)`` for a checkout or sealed worker archive."""

    root = Path(repo_root).resolve()
    result = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    checkout_commit = result.stdout.strip().lower()
    if result.returncode == 0 and _SOURCE_COMMIT_RE.fullmatch(checkout_commit):
        return checkout_commit, False

    request_path = root.parent / "request.json"
    manifest_path = root.parent / "source-manifest.json"
    try:
        request_raw = request_path.read_bytes()
        manifest_raw = manifest_path.read_bytes()
        request = loads_strict_json_bytes(request_raw)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise TestSourceBindingError(
            "source identity is unavailable from Git or a sealed worker bundle"
        ) from exc
    if not isinstance(request, Mapping):
        raise TestSourceBindingError("worker request must be a JSON object")
    commit = request.get("source_commit")
    expected_manifest_digest = request.get("source_tree_manifest_sha256")
    if (
        not isinstance(commit, str)
        or _SOURCE_COMMIT_RE.fullmatch(commit) is None
        or request.get("source_delivery") != "exact_pushed_commit_archive"
        or request.get("controller_worktree_included") is not False
        or not isinstance(expected_manifest_digest, str)
        or hashlib.sha256(manifest_raw).hexdigest() != expected_manifest_digest
    ):
        raise TestSourceBindingError("worker request does not bind an exact source archive")

    repository_root = Path(__file__).resolve().parents[5]
    remote_compute_packages = (
        repository_root
        / "systems"
        / "workstation_control"
        / "packages"
    )
    verifier_environment = {
        key: value
        for key in (
            "HOME",
            "LANG",
            "LC_ALL",
            "PATH",
            "SYSTEMROOT",
            "TEMP",
            "TMP",
            "TMPDIR",
            "WINDIR",
        )
        if (value := os.environ.get(key)) is not None
    }
    verifier_environment["PYTHONPATH"] = os.pathsep.join(
        (str(repository_root), str(remote_compute_packages))
    )
    verifier_environment["PYTHONSAFEPATH"] = "1"
    verifier_environment["PYTHONDONTWRITEBYTECODE"] = "1"
    verifier_code = (
        "import json,sys;"
        "from pathlib import Path;"
        "from remote_compute.source import verify_source_tree;"
        "print(json.dumps(verify_source_tree(Path(sys.argv[1]),Path(sys.argv[2])),"
        "sort_keys=True,separators=(',',':')))"
    )
    try:
        verification = subprocess.run(
            [sys.executable, "-c", verifier_code, str(root), str(manifest_path)],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=verifier_environment,
            timeout=120,
        )
        verified = loads_strict_json_bytes(verification.stdout.encode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError, subprocess.TimeoutExpired) as exc:
        raise TestSourceBindingError("worker source tree verification failed") from exc
    if verification.returncode != 0 or not isinstance(verified, Mapping):
        raise TestSourceBindingError("worker source tree verification failed")
    if (
        verified.get("clean") is not True
        or verified.get("source_commit") != commit
        or verified.get("manifest_sha256") != expected_manifest_digest
    ):
        raise TestSourceBindingError("worker source tree identity does not match its request")
    return commit, True


@dataclass(frozen=True)
class VerifiedTestSourceBinding:
    """One exact test-source identity without granting Card-11 runtime authority."""

    repo_root: Path
    source_commit: str
    provenance_kind: str
    request_sha256: str | None = None
    manifest_sha256: str | None = None
    manifest_entries: Mapping[str, str] = MappingProxyType({})

    @property
    def archive_bound(self) -> bool:
        return self.provenance_kind == "sealed_worker_archive"

    def _verify_selected_archive(
        self,
        selected_root: Path | str,
        *,
        source_commit: str,
        relative_paths: tuple[str, ...],
    ) -> None:
        if not self.archive_bound:
            raise TestSourceBindingError("test source is not a sealed worker archive")
        selected = Path(selected_root).resolve()
        try:
            same_root = os.path.samefile(selected, self.repo_root)
        except OSError as exc:
            raise TestSourceBindingError(
                "Card11 test source root could not be compared"
            ) from exc
        if not same_root or source_commit != self.source_commit:
            raise TestSourceBindingError(
                "Card11 test source does not match the verified worker archive"
            )

        request_path = self.repo_root.parent / "request.json"
        manifest_path = self.repo_root.parent / "source-manifest.json"
        try:
            request_raw = request_path.read_bytes()
            manifest_raw = manifest_path.read_bytes()
            request = loads_strict_json_bytes(request_raw)
            manifest = loads_strict_json_bytes(manifest_raw)
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise TestSourceBindingError(
                "Card11 worker source metadata is unavailable"
            ) from exc
        if (
            not isinstance(request, Mapping)
            or not isinstance(manifest, Mapping)
            or hashlib.sha256(request_raw).hexdigest() != self.request_sha256
            or hashlib.sha256(manifest_raw).hexdigest() != self.manifest_sha256
            or request.get("source_commit") != self.source_commit
            or manifest.get("source_commit") != self.source_commit
            or request.get("source_delivery") != "exact_pushed_commit_archive"
            or request.get("controller_worktree_included") is not False
            or request.get("source_tree_manifest_sha256") != self.manifest_sha256
        ):
            raise TestSourceBindingError(
                "Card11 worker source metadata changed after verification"
            )

        for relative in relative_paths:
            if not isinstance(relative, str) or not relative:
                raise TestSourceBindingError("Card11 source path is invalid")
            normalized = Path(*relative.replace("\\", "/").split("/"))
            path = (self.repo_root / normalized).resolve()
            try:
                path.relative_to(self.repo_root)
            except ValueError as exc:
                raise TestSourceBindingError("Card11 source path escaped the archive") from exc
            expected_sha256 = self.manifest_entries.get(normalized.as_posix())
            if (
                expected_sha256 is None
                or not path.is_file()
                or path.is_symlink()
                or hashlib.sha256(path.read_bytes()).hexdigest() != expected_sha256
            ):
                raise TestSourceBindingError(
                    f"Card11 source path is not exact archive content: {relative}"
                )

    def verify_card11_source(
        self,
        selected_root: Path | str,
        *,
        source_commit: str,
        relative_paths: tuple[str, ...],
    ) -> None:
        """Test-only side effect replacing the checkout-specific production gate."""

        self._verify_selected_archive(
            selected_root,
            source_commit=source_commit,
            relative_paths=relative_paths,
        )

    def verified_archive_head(self, selected_root: Path | str) -> str:
        """Supply recovery tests the commit already bound by the sealed archive."""

        self._verify_selected_archive(
            selected_root,
            source_commit=self.source_commit,
            relative_paths=(),
        )
        return self.source_commit


def resolve_verified_test_source_binding(
    repo_root: Path | str,
) -> VerifiedTestSourceBinding:
    """Resolve a typed Git-checkout or sealed-worker test-source binding."""

    root = Path(repo_root).resolve()
    commit, archive_bound = resolve_verified_test_source_commit(root)
    if not archive_bound:
        return VerifiedTestSourceBinding(
            repo_root=root,
            source_commit=commit,
            provenance_kind="git_checkout",
        )

    executing_root = Path(__file__).resolve().parents[5]
    try:
        same_root = os.path.samefile(root, executing_root)
    except OSError as exc:
        raise TestSourceBindingError(
            "sealed Card11 tests are not executing from their selected source root"
        ) from exc
    if not same_root:
        raise TestSourceBindingError(
            "sealed Card11 tests selected a different executing source root"
        )

    request_raw = (root.parent / "request.json").read_bytes()
    manifest_raw = (root.parent / "source-manifest.json").read_bytes()
    manifest = loads_strict_json_bytes(manifest_raw)
    if not isinstance(manifest, Mapping) or not isinstance(
        manifest.get("entries"), list
    ):
        raise TestSourceBindingError("worker source manifest has no entry inventory")
    entries: dict[str, str] = {}
    for raw_entry in manifest["entries"]:
        if not isinstance(raw_entry, Mapping):
            raise TestSourceBindingError("worker source manifest entry is malformed")
        relative = raw_entry.get("path")
        digest = raw_entry.get("sha256")
        if not isinstance(relative, str) or not isinstance(digest, str):
            raise TestSourceBindingError("worker source manifest entry is malformed")
        entries[relative] = digest
    return VerifiedTestSourceBinding(
        repo_root=root,
        source_commit=commit,
        provenance_kind="sealed_worker_archive",
        request_sha256=hashlib.sha256(request_raw).hexdigest(),
        manifest_sha256=hashlib.sha256(manifest_raw).hexdigest(),
        manifest_entries=MappingProxyType(entries),
    )


@contextmanager
def bind_verified_card11_test_source(
    repo_root: Path | str,
) -> Iterator[VerifiedTestSourceBinding]:
    """Adapt only Card-11 tests to an already verified exact worker archive."""

    binding = resolve_verified_test_source_binding(repo_root)
    if not binding.archive_bound:
        yield binding
        return
    with (
        patch(
            "research_core.card11_qualification._verify_exact_pushed_source",
            side_effect=binding.verify_card11_source,
        ),
        patch(
            "research_core.workspace_recovery._git_head",
            side_effect=binding.verified_archive_head,
        ),
    ):
        yield binding


def root_authorization():
    return {
        "authorization_id": "auth.root.1",
        "project_id": "project.rh",
        "coordination_epoch": "epoch.1",
        "authorization_revision": 1,
        "control_revision": 1,
        "mode": "owner_root",
        "parent_authorization_id": None,
        "authority_source_ref": "owner.authorization.research.1",
        "allowed_program_ids": ["program.theta"],
        "allowed_branch_ids": ["branch.theta"],
        "allowed_actions": ["prepare_session", "record_evidence", "execute_session"],
        "allowed_tools": ["python"],
        "allowed_providers": ["remote-host"],
        "allowed_network_scopes": ["none"],
        "resource_ceilings": {
            "session_count": 3,
            "vcpu_hours": 20,
            "vcpu": 16,
            "memory_mb": 32768,
            "disk_mb": 81920,
            "timeout_seconds": 14400,
        },
        "allow_no_program": True,
        "expires_at": "2027-01-01T00:00:00+00:00",
    }


def child_authorization():
    return {
        **root_authorization(),
        "authorization_id": "auth.child.2",
        "authorization_revision": 2,
        "control_revision": 2,
        "mode": "restrictive_descendant",
        "parent_authorization_id": "auth.root.1",
        "authority_source_ref": None,
        "allowed_actions": ["prepare_session", "execute_session"],
        "resource_ceilings": {
            "session_count": 1,
            "vcpu_hours": 10,
            "vcpu": 8,
            "memory_mb": 16384,
            "disk_mb": 40960,
            "timeout_seconds": 7200,
        },
        "allow_no_program": False,
        "expires_at": "2026-12-01T00:00:00+00:00",
    }


def branch_work_decision_capsule():
    ready_unit = {
        "unit_kind": "construction",
        "exact_reference": "candidate.1@1:derive",
        "question": "derive the frozen candidate identity",
        "decisive_discriminator": (
            "the exact identity either closes or leaves a named residual"
        ),
        "expected_decision_consequence": (
            "continue construction or create a scoped falsification unit"
        ),
        "stop_or_reconsideration_condition": (
            "stop at the first unjustified interchange"
        ),
        "output_contract_sha256": "d" * 64,
        "resolution_requirement_ref": None,
    }
    return {
        "decision_class": "ordinary_continuation",
        "attention_transition": "continue",
        "selected_action": "execute the selected construction unit",
        "selected_ready_unit": ready_unit,
        "exact_no_unit_reason": None,
        "concise_rationale": (
            "one exact derivation is the smallest current discriminator"
        ),
        "evidence_basis": ["evidence.baseline@1"],
        "branch_fingerprint_sha256": "e" * 64,
        "eligibility_frontier": [],
        "successor_mapping": None,
    }


def session_and_context():
    ready_unit_digest = hashlib.sha256(
        canonical_json_bytes(branch_work_decision_capsule())
    ).hexdigest()
    session = {
        "session_id": "session.1",
        "revision": 1,
        "context_id": "context.1",
        "project_id": "project.rh",
        "coordination_epoch": "epoch.1",
        "canonical_baseline_sha256": SHA,
        "program_revision": "program.theta@1",
        "explicit_no_program": False,
        "branch_id": "branch.theta",
        "branch_revision": 1,
        "strategy_id": "strategy.theta.1",
        "strategy_revision": 1,
        "mission_id": "mission.1",
        "mission_revision": 1,
        "authorization_id": "auth.child.2",
        "authorization_revision": 2,
        "control_revision": 2,
        "requested_action": "execute_session",
        "role": "independent_derivation",
        "question": "derive the frozen candidate identity",
        "output_contract_sha256": "d" * 64,
        "planned_session_digest": "0" * 64,
        "candidate_revisions": [{"candidate_id": "candidate.1", "revision": 1}],
        "explicit_no_candidate": False,
        "lifecycle": "active",
        "attempt_refs": [],
        "topology": "branch_work",
        "session_function": "construction",
        "ready_unit_digest": ready_unit_digest,
        "support_function": None,
        "input_references": [],
        "resolution_requirement_ref": None,
    }
    session["planned_session_digest"] = session_plan_digest(session)
    context = {
        "context_id": "context.1",
        "revision": 1,
        "project_id": "project.rh",
        "coordination_epoch": "epoch.1",
        "canonical_baseline_sha256": SHA,
        "program_revision": "program.theta@1",
        "explicit_no_program": False,
        "branch_id": "branch.theta",
        "branch_revision": 1,
        "strategy_id": "strategy.theta.1",
        "strategy_revision": 1,
        "mission_id": "mission.1",
        "mission_revision": 1,
        "planned_session_digest": session["planned_session_digest"],
        "topology": "branch_work",
        "session_function": "construction",
        "ready_unit_digest": ready_unit_digest,
        "support_function": None,
        "input_references": [],
        "resolution_requirement_ref": None,
    }
    return session, context


def _base_mission_bundle_document():
    session, context = session_and_context()
    return {
        "schema_version": 4,
        "kind": "research_mission_bundle",
        "authority_class": "non_authoritative",
        "coordination_mode": "bounded_autonomous_control",
        "project_id": "project.rh",
        "coordination_epoch": "epoch.1",
        "evaluated_at": "2026-08-04T12:00:00+00:00",
        "effective_authorization_id": "auth.child.2",
        "authorizations": [root_authorization(), child_authorization()],
        "missions": [
            {
                "mission_id": "mission.1",
                "revision": 1,
                "project_id": "project.rh",
                "coordination_epoch": "epoch.1",
                "authorization_id": "auth.child.2",
                "control_revision": 2,
                "lifecycle": "active",
                "fence_reason": None,
                "fenced_at": None,
                "autonomous": True,
                "effective": True,
                "strategy_ids": ["strategy.theta.1"],
            }
        ],
        "branches": [
            {
                "branch_id": "branch.theta",
                "revision": 1,
                "project_id": "project.rh",
                "coordination_epoch": "epoch.1",
                "current_strategy_id": "strategy.theta.1",
                "current_disposition": "continue",
                "disposition_actor_kind": "autonomous_strategy_controller",
                "lifecycle": "active",
            }
        ],
        "strategies": [
            {
                "strategy_id": "strategy.theta.1",
                "revision": 1,
                "mission_id": "mission.1",
                "branch_id": "branch.theta",
                "is_current": True,
                "lifecycle": "active",
            }
        ],
        "contexts": [context],
        "sessions": [session],
        "candidates": [
            {
                "candidate_id": "candidate.1",
                "branch_id": "branch.theta",
                "revision": 1,
                "lifecycle": "active",
            }
        ],
        "reservations": [
            {
                "reservation_id": f"reservation.{resource_kind}",
                "session_id": "session.1",
                "resource_kind": resource_kind,
                "amount": amount,
                "status": "reserved",
                "attempt_id": None,
            }
            for resource_kind, amount in (
                ("vcpu", 4),
                ("memory_mb", 8192),
                ("disk_mb", 20480),
                ("timeout_seconds", 3600),
                ("vcpu_hours", 4),
            )
        ],
        "holds": [],
        "attempt_references": [],
        "settlements": [],
    }


def mission_bundle_document():
    """Return one current progressive branch-work Mission bundle."""

    document = copy.deepcopy(_base_mission_bundle_document())
    document["schema_version"] = 4
    mission = document["missions"][0]
    mission["unresolved_decision_bundle_ceiling"] = 2
    capsule = branch_work_decision_capsule()
    strategy = document["strategies"][0]
    strategy.update(
        {
            "branch_revision": 1,
            "attention_state": "active",
            "decision_capsule": capsule,
            "decision_capsule_sha256": hashlib.sha256(
                canonical_json_bytes(capsule)
            ).hexdigest(),
        }
    )
    session = document["sessions"][0]
    session.update(
        {
            "topology": "branch_work",
            "session_function": "construction",
            "ready_unit_digest": strategy["decision_capsule_sha256"],
            "support_function": None,
            "input_references": [],
            "resolution_requirement_ref": None,
        }
    )
    session["planned_session_digest"] = session_plan_digest(session)
    context = document["contexts"][0]
    context.update(
        {
            "topology": "branch_work",
            "session_function": "construction",
            "ready_unit_digest": strategy["decision_capsule_sha256"],
            "support_function": None,
            "input_references": [],
            "resolution_requirement_ref": None,
            "planned_session_digest": session["planned_session_digest"],
        }
    )
    return document


def mission_support_bundle_document():
    """Return one non-owning source-review Session under the same Mission."""

    document = mission_bundle_document()
    session = document["sessions"][0]
    context = document["contexts"][0]
    document["authorizations"][0]["allow_no_program"] = True
    document["authorizations"][1]["allow_no_program"] = True
    for record in (session, context):
        record.update(
            {
                "topology": "mission_support",
                "session_function": "source_work",
                "program_revision": None,
                "explicit_no_program": True,
                "branch_id": None,
                "branch_revision": None,
                "strategy_id": None,
                "strategy_revision": None,
                "ready_unit_digest": None,
                "support_function": "source_work",
                "input_references": [
                    {"kind": "branch", "identity": "branch.theta", "revision": 1}
                ],
                "resolution_requirement_ref": None,
            }
        )
    session["role"] = "independent_source_review"
    session["question"] = "verify the exact source dependency and its limitations"
    session["candidate_revisions"] = []
    session["explicit_no_candidate"] = True
    session["planned_session_digest"] = session_plan_digest(session)
    context["planned_session_digest"] = session["planned_session_digest"]
    return document


def successor_mission_control_document(fenced_document):
    """Retain a fenced Mission while installing one effective successor."""

    document = copy.deepcopy(fenced_document)
    previous_authorization = next(
        item
        for item in document["authorizations"]
        if item["authorization_id"] == "auth.child.2"
    )
    successor_authorization = copy.deepcopy(previous_authorization)
    successor_authorization.update(
        {
            "authorization_id": "auth.child.3",
            "authorization_revision": 3,
            "control_revision": 3,
            "parent_authorization_id": "auth.child.2",
        }
    )
    document["authorizations"].append(successor_authorization)
    document["effective_authorization_id"] = "auth.child.3"

    previous_strategy = next(
        item
        for item in document["strategies"]
        if item["strategy_id"] == "strategy.theta.1"
    )
    previous_strategy["is_current"] = False
    previous_strategy["lifecycle"] = "dormant"
    previous_strategy["attention_state"] = "dormant"
    previous_strategy["decision_capsule"]["attention_transition"] = "pause"
    previous_strategy["decision_capsule_sha256"] = hashlib.sha256(
        canonical_json_bytes(previous_strategy["decision_capsule"])
    ).hexdigest()
    branch = next(
        item
        for item in document["branches"]
        if item["branch_id"] == "branch.theta"
    )
    branch["revision"] = 2
    branch["current_strategy_id"] = "strategy.theta.2"
    successor_strategy = copy.deepcopy(previous_strategy)
    successor_strategy.update(
        {
            "strategy_id": "strategy.theta.2",
            "revision": 1,
            "mission_id": "mission.2",
            "branch_id": "branch.theta",
            "branch_revision": 2,
            "is_current": True,
            "lifecycle": "active",
            "attention_state": "active",
        }
    )
    successor_strategy["decision_capsule"]["attention_transition"] = "continue"
    successor_strategy["decision_capsule_sha256"] = hashlib.sha256(
        canonical_json_bytes(successor_strategy["decision_capsule"])
    ).hexdigest()
    document["strategies"].append(successor_strategy)
    document["missions"].append(
        {
            "mission_id": "mission.2",
            "revision": 1,
            "project_id": document["project_id"],
            "coordination_epoch": document["coordination_epoch"],
            "authorization_id": "auth.child.3",
            "control_revision": 3,
            "lifecycle": "active",
            "fence_reason": None,
            "fenced_at": None,
            "autonomous": True,
            "effective": True,
            "strategy_ids": ["strategy.theta.2"],
            "unresolved_decision_bundle_ceiling": document["missions"][0][
                "unresolved_decision_bundle_ceiling"
            ],
        }
    )
    return document


def planned_session_creation_payload(
    suffix: str,
    *,
    control_revision: int,
    resource_kind: str = "memory_mb",
    amount: int = 1024,
):
    """Build one planned Session/reservation at an expected Mission control head."""

    session, context = session_and_context()
    session.update(
        {
            "session_id": f"session.{suffix}",
            "context_id": f"context.{suffix}",
            "control_revision": control_revision,
            "lifecycle": "planned",
            "attempt_refs": [],
        }
    )
    context["context_id"] = f"context.{suffix}"
    refresh_pair(session, context)
    return {
        "context": context,
        "session": session,
        "reservation": {
            "reservation_id": f"reservation.{resource_kind}.{suffix}",
            "session_id": session["session_id"],
            "resource_kind": resource_kind,
            "amount": amount,
            "status": "reserved",
            "attempt_id": None,
        },
    }


def multi_scope_mission_bundle_document():
    """One Mission spanning two authorized programs, Branches, and Sessions."""

    document = mission_bundle_document()
    for authorization in document["authorizations"]:
        authorization["allowed_program_ids"].append("program.spectral")
        authorization["allowed_branch_ids"].append("branch.spectral")
    document["authorizations"][1]["resource_ceilings"]["session_count"] = 2

    document["missions"][0]["strategy_ids"].append("strategy.spectral.1")
    document["branches"].append(
        {
            "branch_id": "branch.spectral",
            "revision": 1,
            "project_id": "project.rh",
            "coordination_epoch": "epoch.1",
            "current_strategy_id": "strategy.spectral.1",
            "current_disposition": "continue",
            "disposition_actor_kind": "autonomous_strategy_controller",
            "lifecycle": "active",
        }
    )
    spectral_strategy = copy.deepcopy(document["strategies"][0])
    spectral_strategy.update(
        {
            "strategy_id": "strategy.spectral.1",
            "mission_id": "mission.1",
            "branch_id": "branch.spectral",
        }
    )
    spectral_strategy["decision_capsule"]["selected_ready_unit"].update(
        {
            "unit_kind": "falsification",
            "exact_reference": "candidate.spectral.1@1:falsify",
            "question": "attack the spectral candidate with its smallest falsifier",
        }
    )
    spectral_strategy["decision_capsule"]["branch_fingerprint_sha256"] = "9" * 64
    spectral_strategy["decision_capsule_sha256"] = hashlib.sha256(
        canonical_json_bytes(spectral_strategy["decision_capsule"])
    ).hexdigest()
    document["strategies"].append(spectral_strategy)
    document["candidates"].append(
        {
            "candidate_id": "candidate.spectral.1",
            "branch_id": "branch.spectral",
            "revision": 1,
            "lifecycle": "active",
        }
    )
    second_session = copy.deepcopy(document["sessions"][0])
    second_context = copy.deepcopy(document["contexts"][0])
    second_session.update(
        {
            "session_id": "session.2",
            "context_id": "context.2",
            "program_revision": "program.spectral@1",
            "branch_id": "branch.spectral",
            "strategy_id": "strategy.spectral.1",
            "role": "adversarial_falsification",
            "question": "attack the spectral candidate with its smallest falsifier",
            "session_function": "falsification",
            "ready_unit_digest": spectral_strategy["decision_capsule_sha256"],
            "candidate_revisions": [
                {"candidate_id": "candidate.spectral.1", "revision": 1}
            ],
        }
    )
    second_context.update(
        {
            "context_id": "context.2",
            "program_revision": "program.spectral@1",
            "branch_id": "branch.spectral",
            "strategy_id": "strategy.spectral.1",
            "session_function": "falsification",
            "ready_unit_digest": spectral_strategy["decision_capsule_sha256"],
        }
    )
    refresh_pair(second_session, second_context)
    document["sessions"].append(second_session)
    document["contexts"].append(second_context)
    for reservation in copy.deepcopy(document["reservations"]):
        reservation["reservation_id"] = f"{reservation['reservation_id']}.session2"
        reservation["session_id"] = "session.2"
        document["reservations"].append(reservation)
    document["missions"][0]["control_revision"] = 3
    return document


def settled_mission_bundle_document():
    document = mission_bundle_document()
    attempt_id = "attempt.1"
    result_digest = "e" * 64
    semantic_digest = "f" * 64
    document["sessions"][0]["attempt_refs"] = [attempt_id]
    document["attempt_references"] = [
        {
            "attempt_id": attempt_id,
            "session_id": "session.1",
            "session_revision": 1,
            "execution_intent_id": "intent.1",
            "intent_sha256": "c" * 64,
            "result_envelope_sha256": result_digest,
            "semantic_intent_sha256": semantic_digest,
            "input_artifact_sha256": "b" * 64,
            "attempt_owner": "workstation_control",
            "observed_lifecycle": "succeeded",
        }
    ]
    reservation_ids = []
    for reservation in document["reservations"]:
        reservation["status"] = "settled"
        reservation["attempt_id"] = attempt_id
        reservation_ids.append(reservation["reservation_id"])
    document["settlements"] = [
        {
            "settlement_id": "settlement.1",
            "session_id": "session.1",
            "reservation_ids": reservation_ids,
            "attempt_id": attempt_id,
            "execution_intent_id": "intent.1",
            "coordination_epoch": "epoch.1",
            "authorization_revision": 2,
            "control_revision": 2,
            "mission_revision": 1,
            "strategy_revision": 1,
            "branch_revision": 1,
            "session_revision": 1,
            "result_envelope_sha256": result_digest,
            "outcome": "succeeded",
            "semantic_intent_sha256": semantic_digest,
        }
    ]
    document["missions"][0]["control_revision"] = 3
    return document


def refresh_pair(session, context):
    session["planned_session_digest"] = session_plan_digest(session)
    context["planned_session_digest"] = session["planned_session_digest"]
    for key in (
        "project_id",
        "coordination_epoch",
        "canonical_baseline_sha256",
        "program_revision",
        "explicit_no_program",
        "branch_id",
        "branch_revision",
        "strategy_id",
        "strategy_revision",
        "mission_id",
        "mission_revision",
    ):
        context[key] = session[key]


def intent_document():
    document = {
        "schema_version": 1,
        "kind": "research_session_execution_intent",
        "adapter_state": "inactive",
        "dispatch_authorized": False,
        "coordination_mode": "campaign_v4_incumbent",
        "intent_id": "intent.1",
        "project_id": "project.rh",
        "coordination_epoch": "epoch.1",
        "mission_id": "mission.1",
        "mission_revision": 1,
        "authorization_revision": 2,
        "control_revision": 2,
        "strategy_id": "strategy.theta.1",
        "strategy_revision": 1,
        "branch_id": "branch.theta",
        "branch_revision": 1,
        "context_id": "context.1",
        "context_revision": 1,
        "session_id": "session.1",
        "session_revision": 1,
        "candidate_revisions": [{"candidate_id": "candidate.1", "revision": 1}],
        "explicit_no_candidate": False,
        "source_commit": "a" * 40,
        "source_tree_sha256": "b" * 64,
        "semantic_intent_sha256": "0" * 64,
        "requested_action": "execute_session",
        "role": "independent_derivation",
        "question": "derive the frozen candidate identity",
        "output_contract_sha256": "d" * 64,
        "allowed_tools": ["python"],
        "network_policy": "denied",
        "network_allowlist": [],
        "provider_profile": "remote-host.rh.research",
        "resource_request": {
            "vcpu": 4,
            "memory_mb": 8192,
            "disk_mb": 20480,
            "timeout_seconds": 3600,
        },
        "cancellation_policy": {
            "authorization_epoch_bound": True,
            "on_mission_pause": "request_cancel",
            "on_authorization_revoke": "request_cancel",
        },
        "result_schema_version": 1,
        "created_at": "2026-08-04T12:00:00Z",
        "mathematical_effect": "none",
    }
    document["semantic_intent_sha256"] = session_semantic_intent_digest(document)
    return document


def result_document(
    *,
    lifecycle="succeeded",
    late=False,
    attempt_id="attempt.1",
    retry_of=None,
    attempt_chain_id=None,
    attempt_sequence=None,
):
    terminal = lifecycle in {"succeeded", "failed", "cancelled"}
    if attempt_chain_id is None:
        attempt_chain_id = retry_of or attempt_id
    if attempt_sequence is None:
        attempt_sequence = 2 if retry_of is not None else 1
    return {
        "schema_version": 1,
        "kind": "research_attempt_result_envelope",
        "attempt_owner": "workstation_control",
        "attempt_id": attempt_id,
        "attempt_chain_id": attempt_chain_id,
        "attempt_sequence": attempt_sequence,
        "execution_intent_id": "intent.1",
        "session_id": "session.1",
        "provider_attempt_ref": f"provider/{attempt_id}",
        "lifecycle": lifecycle,
        "terminal": terminal,
        "late": late,
        "unknown_effect": lifecycle == "unknown",
        "input_artifact_sha256": "b" * 64,
        "output_artifact_sha256": "f" * 64 if terminal else None,
        "receipt_sha256": "1" * 64 if terminal else None,
        "raw_measurement_refs": [
            {
                "kind": "telemetry",
                "uri": f"workstation://attempts/{attempt_id}/telemetry",
                "sha256": "2" * 64,
            }
        ],
        "semantic_intent_sha256": intent_document()["semantic_intent_sha256"],
        "retry_of_attempt_id": retry_of,
        "started_at": "2026-08-04T12:01:00Z",
        "finished_at": "2026-08-04T12:02:00Z" if terminal else None,
        "settlement_state": "evidence_only" if late else "eligible" if terminal else "reserved",
        "mathematical_effect": "none",
        "strategy_effect": "none",
    }


def admission_digest(value):
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def admission_ref(kind, identity, revision=1):
    return {"kind": kind, "id": identity, "revision": revision}


def admission_canonical_before():
    return {
        "claims": [{"id": "claim.1", "status": "unproved"}],
        "metadata": {"version": 1},
    }


def admission_case_document():
    before = admission_canonical_before()
    after = copy.deepcopy(before)
    after["claims"][0]["status"] = "verified"
    proposed = [item.to_mapping() for item in compare_json_pointer_delta(before, after)]
    return {
        "case_id": "admission.case.1",
        "candidate_ref": admission_ref("candidate", "candidate.rh.1"),
        "author_ref": admission_ref("author", "person.author.1"),
        "exact_statement": "The frozen candidate establishes both required Hankel ladders.",
        "hypotheses": ["canonical theta normalization", "audited source domain"],
        "domain": "real test polynomials on the named dense core",
        "normalization": "h(x)=xi(1/2+sqrt(x))/xi(1/2)",
        "composition_path": ["candidate", "B0 and B1", "Stieltjes bridge", "RH"],
        "circularity_analysis": "No zero expansion, RH, or target-equivalent premise is used.",
        "prohibited_inputs": ["RH", "zeta-zero expansion"],
        "counterexample_refs": [admission_ref("counterexample", "CE-001")],
        "source_refs": [admission_ref("source", "theta-source")],
        "non_inferences": ["finite diagnostics do not prove all-order positivity"],
        "canonical_baseline_sha256": admission_digest(before),
        "full_rh_case": True,
        "decision_authority_kind": "autonomous_admission_agent",
        "decision_authority_ref": admission_ref(
            "admission_agent", "agent.admission.decision.1"
        ),
        "mission_observer_refs": [admission_ref("mission", "mission.1")],
        "evidence_refs": [admission_ref("evidence", "evidence.derivation.1")],
        "review_bindings": [
            {
                "reviewer_ref": admission_ref("reviewer", "reviewer.independent.1"),
                "role": "blind_rederivation",
                "evidence_refs": [admission_ref("evidence", "evidence.derivation.1")],
                "status": "accepted",
            }
        ],
        "objections": [
            {
                "objection_id": "objection.1",
                "raised_by_ref": admission_ref("reviewer", "reviewer.adversarial.1"),
                "statement": "check normalization",
                "status": "resolved",
                "resolution_ref": "evidence.normalization.1",
            }
        ],
        "allowlisted_delta_pointers": ["/claims/@id=claim.1/status"],
        "proposed_delta": proposed,
        "expected_post_state_sha256": admission_digest(after),
        "simulation_adapter_id": INCUMBENT_ADMISSION_ADAPTER_ID,
        "simulation_adapter_version": INCUMBENT_ADMISSION_ADAPTER_VERSION,
        "simulation_adapter_sha256": INCUMBENT_ADMISSION_ADAPTER_SHA256,
    }


def operator_authorization(*, child: bool = False) -> dict:
    return {
        "authorization_id": "authorization:child" if child else "authorization:root",
        "project_id": "project:riemann_hypothesis",
        "coordination_epoch": "epoch:inactive",
        "authorization_revision": 2 if child else 1,
        "control_revision": 2 if child else 1,
        "mode": "restrictive_descendant" if child else "owner_root",
        "parent_authorization_id": "authorization:root" if child else None,
        "authority_source_ref": (
            None if child else "owner.authorization.operator.1"
        ),
        "allowed_program_ids": ["program:rh"],
        "allowed_branch_ids": ["branch:B1"],
        "allowed_actions": ["derive"],
        "allowed_tools": ["python"],
        "allowed_providers": [] if child else ["provider:local"],
        "allowed_network_scopes": [],
        "resource_ceilings": {"tokens": 50 if child else 100},
        "allow_no_program": False,
        "expires_at": "2026-08-05T00:00:00+00:00",
    }


PRINCIPAL = AuthenticatedPrincipal(
    principal_id="principal:research operator",
    role=OperatorRole.OWNER,
    authentication_context_digest=DIGEST_D,
    permitted_kinds=tuple(CommandKind),
)


def operator_payload(kind: CommandKind) -> dict:
    return {
        CommandKind.READ_NOW: {},
        CommandKind.READ_ATTENTION: {},
        CommandKind.READ_DIGEST: {},
        CommandKind.READ_CLOSEOUT: {},
        CommandKind.READ_DRILLDOWN: {"drilldown_kind": "candidate_genealogy", "target_id": "candidate:C1"},
        CommandKind.ACKNOWLEDGE_ALERT: {"alert_id": "alert:A1:item"},
        CommandKind.HANDOFF_ALERT: {"alert_id": "alert:A1:item", "target_context_id": "context:review", "closure_digest": DIGEST_A, "authorization_digest": DIGEST_B},
        CommandKind.PAUSE_AFTER_CHECKPOINT: {"checkpoint_id": "checkpoint:one", "reason_code": "operator_request"},
        CommandKind.DRAIN_THEN_PAUSE: {"reason_code": "operator_request"},
        CommandKind.STOP_NOW: {"reason_code": "safety_review"},
        CommandKind.NARROW_SCOPE: {"reason_code": "scope_reduction"},
        CommandKind.RESOLVE_A1_HOLD: {"hold_id": "hold:alert:A1:item", "alert_id": "alert:A1:item", "target_scope": ["candidate:C1"], "closure_digest": DIGEST_A, "review_context_id": "context:review", "resolution_authorization_digest": DIGEST_B},
        CommandKind.RESOLVE_A2_HOLD: {"hold_id": "hold:alert:A2:item", "alert_id": "alert:A2:item", "target_scope": ["evidence:E1"], "closure_digest": DIGEST_A, "integrity_reconciliation_digest": DIGEST_C, "resolution_authorization_digest": DIGEST_B},
        CommandKind.RESOLVE_B_HOLD: {"hold_id": "hold:alert:B:item", "alert_id": "alert:B:item", "target_scope": ["mission:M1"], "closure_digest": DIGEST_A, "option_id": "option:one", "resolution_authorization_digest": DIGEST_B},
        CommandKind.RESUME: {"reason_code": "operator_request"},
        CommandKind.SELECT_B_OPTION: {"alert_id": "alert:B:item", "hold_id": "hold:alert:B:item", "option_id": "option:one", "closure_digest": DIGEST_A},
        CommandKind.REVISE_AUTHORIZATION: {"new_authorization_id": "authorization:next", "authorization_digest": DIGEST_B},
        CommandKind.CLOSEOUT: {"disposition": "closed_no_result", "reason_code": "closeout"},
    }[kind]


def operator_command(kind: CommandKind, **overrides) -> CommandEnvelope:
    mutating = kind.mutates_workspace
    payload_value = operator_payload(kind)
    target = TARGET
    if kind in {CommandKind.ACKNOWLEDGE_ALERT, CommandKind.HANDOFF_ALERT}:
        target = CommandTarget("alert", payload_value["alert_id"], 1)
    elif kind.resolves_hold_class is not None:
        target = CommandTarget("hold", payload_value["hold_id"], 1)
    values = {
        "command_id": f"command:{kind.value}",
        "principal": PRINCIPAL,
        "kind": kind,
        "project_id": "project:riemann_hypothesis",
        "writer_epoch": 3,
        "expected_project_commit": 8,
        "expected_root_digest": DIGEST_A,
        "canonical_authority_digest": DIGEST_B,
        "source_view_digest": DIGEST_C if mutating else None,
        "requested_effect": kind.value,
        "mission_id": "mission:M1" if mutating else None,
        "mission_revision": 4 if mutating else None,
        "authorization_revision": 1 if mutating else None,
        "control_revision": 1 if mutating else None,
        "target": target if mutating else None,
        "restrictive_authorization": operator_authorization(child=True) if kind.command_class is CommandClass.RESTRICTIVE else None,
        "payload": payload_value,
    }
    values.update(overrides)
    return CommandEnvelope(**values)


def operator_hold(alert_class: AlertClass, suffix: str, scope: tuple[str, ...]) -> OpenHold:
    hold_id = f"hold:alert:{alert_class.value}:{suffix}"
    return OpenHold(
        hold_id=hold_id,
        alert_id=f"alert:{alert_class.value}:{suffix}",
        alert_class=alert_class,
        target=CommandTarget("hold", hold_id, 1),
        scope=scope,
        closure_digest=DIGEST_A,
    )


def operator_state(*, holds: tuple[OpenHold, ...] = (), **overrides) -> OperatorStateSnapshot:
    values = {
        "project_id": "project:riemann_hypothesis",
        "writer_epoch": 3,
        "project_commit": 8,
        "root_digest": DIGEST_A,
        "canonical_authority_digest": DIGEST_B,
        "mission_id": "mission:M1",
        "mission_revision": 4,
        "authorization_revision": 1,
        "control_revision": 1,
        "current_views": (DIGEST_C,),
        "current_targets": tuple(
            dict.fromkeys(
                (
                    TARGET,
                    CommandTarget("alert", "alert:A1:item", 1),
                    CommandTarget("alert", "alert:A2:item", 1),
                    CommandTarget("alert", "alert:B:item", 1),
                    *(hold.target for hold in holds),
                )
            )
        ),
        "open_holds": holds,
        "current_authorization": operator_authorization(),
    }
    values.update(overrides)
    return OperatorStateSnapshot(**values)
