"""Concrete Attempt lifecycle coordinator over the append-only journal."""

from __future__ import annotations

import hashlib
import os
import stat
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Callable, Iterable

from .errors import (
    AttemptBlockedError,
    ContractError,
    ProviderEffectUnknownError,
    ProviderRejectedError,
)
from .journal import AttemptJournal
from .models import (
    AttemptIntent,
    AttemptRecord,
    AttemptState,
    ExecutionFence,
    OutputArtifact,
    ProviderObservation,
    ProviderState,
    QualificationScope,
    TERMINAL_STATES,
    canonical_json_bytes,
    sha256_bytes,
    sha256_file,
)
from .provider import AttemptProvider, LaunchRequest, ProviderRequest
from .source_verifier import SourceVerifier


FailureInjector = Callable[[str, AttemptRecord], None]
_ARTIFACT_STORE_SUFFIX = ".research-attempt-artifacts"


class ResearchAttemptAdapter:
    """Own concrete Attempt effects without owning research policy."""

    def __init__(
        self,
        journal: AttemptJournal,
        providers: Iterable[AttemptProvider],
        *,
        source_verifier: SourceVerifier,
        failure_injector: FailureInjector | None = None,
    ) -> None:
        self.journal = journal
        self._providers: dict[str, AttemptProvider] = {}
        for provider in providers:
            if provider.provider_id in self._providers:
                raise ContractError(
                    "duplicate_provider",
                    "A provider ID may be registered only once.",
                )
            self._providers[provider.provider_id] = provider
        self._failure_injector = failure_injector
        self._source_verifier = source_verifier
        journal_parent_path = self.journal.path.parent
        self._require_directory_without_reparse(
            journal_parent_path,
            unavailable_code="artifact_store_unavailable",
        )
        journal_parent = journal_parent_path.resolve(strict=True)
        self._artifact_store_root = (
            journal_parent / f".{self.journal.path.name}{_ARTIFACT_STORE_SUFFIX}"
        )
        self._ensure_sealed_directory(self._artifact_store_root)

    def _inject(self, point: str, record: AttemptRecord) -> None:
        if self._failure_injector is not None:
            self._failure_injector(point, record)

    def _provider(self, provider_id: str) -> AttemptProvider:
        try:
            return self._providers[provider_id]
        except KeyError as exc:
            raise AttemptBlockedError(
                "provider_unavailable",
                "The Attempt provider is not registered.",
            ) from exc

    @staticmethod
    def output_directory(record: AttemptRecord) -> str:
        return str(
            (Path(record.intent.output_root) / record.attempt_id).resolve(strict=False)
        )

    @property
    def artifact_store_root(self) -> str:
        """Return the adapter-owned artifact-store root; providers never receive it."""
        return str(self._artifact_store_root)

    def verify_sealed_artifacts(
        self,
        attempt_id: str,
        artifacts: Iterable[OutputArtifact],
    ) -> tuple[OutputArtifact, ...]:
        """Re-open and verify exact adapter-owned bytes before semantic admission."""
        record = self.journal.get_attempt(attempt_id)
        artifact_tuple = tuple(artifacts)
        if not artifact_tuple:
            return artifact_tuple
        if not any(
            event.artifacts == artifact_tuple
            for event in self.journal.events(attempt_id)
        ):
            raise ContractError(
                "artifact_not_recorded",
                "The artifact set is not an exact journal-recorded Attempt artifact set.",
            )

        sealed_directory = self._sealed_directory(record)
        self._require_safe_artifact_boundaries(record, sealed_directory)
        for artifact in artifact_tuple:
            expected_path = sealed_directory / f"sha256-{artifact.sha256}.artifact"
            if Path(artifact.path) != expected_path:
                raise ContractError(
                    "artifact_seal_path_mismatch",
                    "A recorded artifact does not identify its canonical adapter-owned seal.",
                )
            self._verify_artifact_content(
                expected_path,
                artifact.size_bytes,
                artifact.sha256,
                require_single_link=True,
                seal=True,
            )
        return artifact_tuple

    def install_fence(self, fence: ExecutionFence) -> ExecutionFence:
        self._provider(fence.provider_id)
        return self.journal.install_fence(fence)

    def prepare(self, intent: AttemptIntent, *, fence_id: str) -> AttemptRecord:
        self._provider(intent.provider_id)
        return self.journal.prepare(intent, fence_id)

    def dispatch(self, attempt_id: str) -> AttemptRecord:
        record = self.journal.get_attempt(attempt_id)
        if record.state is not AttemptState.PREPARED:
            # Idempotent reads never create another provider effect.
            return record
        self.journal.require_active_fence(record.fence_id, record.intent)
        self._verify_launch_inputs(record)
        verification = self._source_verifier.verify(record.intent)
        if (
            verification.source_commit != record.intent.source_commit
            or verification.source_digest != record.intent.source_digest
        ):
            raise AttemptBlockedError(
                "source_verification_mismatch",
                "The source verifier did not bind the exact frozen source.",
            )
        self.journal.append_event(
            attempt_id=record.attempt_id,
            operation_key="source_verified",
            event_type="source_verified",
            state=AttemptState.PREPARED,
            detail_code="source_verified." + verification.verifier_id,
        )
        provider = self._provider(record.intent.provider_id)
        enforcement = provider.enforcement_report(record.intent)
        if (
            enforcement.provider_id != record.intent.provider_id
            or enforcement.provider_profile != record.intent.provider_profile
            or enforcement.sandbox_policy is not record.intent.sandbox_policy
            or not enforcement.sandbox_enforced
        ):
            raise AttemptBlockedError(
                "provider_enforcement_mismatch",
                "The provider cannot enforce the frozen provider/sandbox profile.",
            )
        if (
            record.intent.qualification_scope is QualificationScope.RESTRICTED
            and not enforcement.hard_qualification_ready
        ):
            raise AttemptBlockedError(
                "restricted_hard_limits_unavailable",
                "Restricted qualification requires hard enforcement of every resource ceiling.",
            )
        self.journal.append_event(
            attempt_id=record.attempt_id,
            operation_key="resource_enforcement_checked",
            event_type="resource_enforcement_checked",
            state=AttemptState.PREPARED,
            detail_code="resource_enforcement." + enforcement.digest,
        )
        output_directory = self.output_directory(record)
        Path(output_directory).mkdir(parents=True, exist_ok=True)
        self._require_provider_output_disjoint(record, require_output=True)
        self.journal.append_event(
            attempt_id=record.attempt_id,
            operation_key="launch_requested",
            event_type="launch_requested",
            state=AttemptState.LAUNCH_REQUESTED,
            detail_code="provider_launch_requested",
        )
        record = self.journal.get_attempt(attempt_id)
        self._inject("after_launch_persisted_before_provider", record)
        request = LaunchRequest(
            attempt_id=record.attempt_id,
            chain_id=record.chain_id,
            attempt_sequence=record.attempt_sequence,
            fence_id=record.fence_id,
            binding_digest=record.intent.binding_digest,
            intent=record.intent,
            output_directory=output_directory,
        )
        try:
            observation = provider.launch(request)
        except ProviderRejectedError as exc:
            self.journal.append_event(
                attempt_id=attempt_id,
                operation_key="launch_rejected",
                event_type="launch_rejected",
                state=AttemptState.FAILED,
                detail_code=exc.code,
            )
            return self.journal.get_attempt(attempt_id)
        except ProviderEffectUnknownError as exc:
            return self._record_unknown(record, exc.code, "launch_unknown")
        except Exception:
            return self._record_unknown(
                record,
                "provider_launch_exception",
                "launch_unknown",
            )
        self._inject("after_provider_launch_before_result_persisted", record)
        return self._apply_observation(record, observation, source="launch")

    def _verify_launch_inputs(self, record: AttemptRecord) -> None:
        working_directory = Path(record.intent.working_directory)
        if not working_directory.is_dir():
            raise AttemptBlockedError(
                "working_directory_unavailable",
                "The exact working directory is unavailable.",
            )
        prompt_path = Path(record.intent.prompt_path)
        if not prompt_path.is_file():
            raise AttemptBlockedError(
                "prompt_unavailable",
                "The exact prompt file is unavailable.",
            )
        if sha256_file(prompt_path) != record.intent.prompt_digest:
            raise AttemptBlockedError(
                "prompt_digest_mismatch",
                "The prompt file no longer matches its frozen digest.",
            )

    def cancel(self, attempt_id: str) -> AttemptRecord:
        record = self.journal.get_attempt(attempt_id)
        if record.state is AttemptState.PREPARED:
            self.journal.append_event(
                attempt_id=attempt_id,
                operation_key="cancelled_before_launch",
                event_type="cancelled",
                state=AttemptState.CANCELLED,
                detail_code="cancelled_before_launch",
            )
            return self.journal.get_attempt(attempt_id)
        if (
            record.state in TERMINAL_STATES
            or record.state is AttemptState.CANCEL_REQUESTED
        ):
            return record
        self.journal.append_event(
            attempt_id=attempt_id,
            operation_key="cancel_requested",
            event_type="cancel_requested",
            state=AttemptState.CANCEL_REQUESTED,
            detail_code="provider_cancel_requested",
            provider_ref=record.provider_ref,
        )
        record = self.journal.get_attempt(attempt_id)
        self._inject("after_cancel_persisted_before_provider", record)
        provider = self._provider(record.intent.provider_id)
        try:
            observation = provider.cancel(self._provider_request(record))
        except ProviderEffectUnknownError as exc:
            return self._record_unknown(record, exc.code, "cancel_unknown")
        except ProviderRejectedError:
            return self._record_unknown(
                record,
                "provider_cancel_rejected",
                "cancel_unknown",
            )
        except Exception:
            return self._record_unknown(
                record,
                "provider_cancel_exception",
                "cancel_unknown",
            )
        self._inject("after_provider_cancel_before_result_persisted", record)
        return self._apply_observation(record, observation, source="cancel")

    def reconcile(self, attempt_id: str) -> AttemptRecord:
        record = self.journal.get_attempt(attempt_id)
        if record.state is AttemptState.PREPARED:
            return record
        if record.state in TERMINAL_STATES and record.state is not AttemptState.UNKNOWN:
            return record
        provider = self._provider(record.intent.provider_id)
        try:
            observation = provider.reconcile(self._provider_request(record))
        except ProviderEffectUnknownError as exc:
            return self._record_unknown(record, exc.code, "reconcile_unknown")
        except Exception:
            # A failed observation creates no new provider effect. Preserve the
            # already durable state rather than inventing a transition.
            return record
        return self._apply_observation(record, observation, source="reconcile")

    def ingest_observation(
        self,
        attempt_id: str,
        observation: ProviderObservation,
    ) -> AttemptRecord:
        """Persist a provider-pushed observation under the same late-result rules."""
        record = self.journal.get_attempt(attempt_id)
        return self._apply_observation(record, observation, source="ingress")

    def recover(self) -> list[AttemptRecord]:
        """Reconcile durable nonfinal work; never call provider.launch."""
        recovered: list[AttemptRecord] = []
        for record in self.journal.list_recoverable():
            recovered.append(self.reconcile(record.attempt_id))
        return recovered

    def retry(self, previous_attempt_id: str) -> AttemptRecord:
        previous = self.journal.get_attempt(previous_attempt_id)
        self.journal.require_active_fence(previous.fence_id, previous.intent)
        return self.journal.retry(previous_attempt_id)

    def revoke_fence(self, fence_id: str) -> list[AttemptRecord]:
        """Fence future launch first, then best-effort stop active descendants."""
        self.journal.revoke_fence(fence_id)
        results: list[AttemptRecord] = []
        for record in self.journal.list_for_fence(fence_id):
            if record.state is AttemptState.PREPARED:
                self.journal.append_event(
                    attempt_id=record.attempt_id,
                    operation_key="fenced_before_launch",
                    event_type="fenced",
                    state=AttemptState.FENCED,
                    detail_code="provider_fence_revoked",
                    evidence_only=True,
                )
            elif record.state not in TERMINAL_STATES:
                self.journal.append_event(
                    attempt_id=record.attempt_id,
                    operation_key="fence_cancel_requested",
                    event_type="cancel_requested",
                    state=AttemptState.CANCEL_REQUESTED,
                    detail_code="fence_cancel_requested",
                    provider_ref=record.provider_ref,
                )
                current = self.journal.get_attempt(record.attempt_id)
                try:
                    observation = self._provider(current.intent.provider_id).cancel(
                        self._provider_request(current)
                    )
                except Exception:
                    self._record_unknown(
                        current,
                        "fence_cancel_unknown",
                        "fence_cancel_unknown",
                    )
                else:
                    if not self._observation_identity_matches(current, observation):
                        self._record_unknown(
                            current,
                            "provider_identity_mismatch",
                            "fence_cancel_unknown",
                        )
                    elif observation.state in {
                        ProviderState.CANCELLED,
                        ProviderState.SUCCEEDED,
                        ProviderState.FAILED,
                    }:
                        observation = self._seal_observation_artifacts(
                            current,
                            observation,
                        )
                        self.journal.append_event(
                            attempt_id=current.attempt_id,
                            operation_key=(
                                "fenced_terminal_"
                                + self._observation_digest(observation)
                            ),
                            event_type="fenced",
                            state=AttemptState.FENCED,
                            detail_code="provider_fence_revoked",
                            provider_ref=observation.provider_ref,
                            provider_state=observation.state,
                            evidence_only=True,
                            exit_code=observation.exit_code,
                            artifacts=observation.artifacts,
                        )
                    else:
                        self._record_unknown(
                            current,
                            "fence_cancel_unconfirmed",
                            "fence_cancel_unknown",
                        )
            results.append(self.journal.get_attempt(record.attempt_id))
        return results

    def _provider_request(self, record: AttemptRecord) -> ProviderRequest:
        return ProviderRequest(
            attempt_id=record.attempt_id,
            provider_ref=record.provider_ref,
            binding_digest=record.intent.binding_digest,
            output_directory=self.output_directory(record),
        )

    def _record_unknown(
        self,
        record: AttemptRecord,
        detail_code: str,
        event_type: str,
    ) -> AttemptRecord:
        self.journal.append_event(
            attempt_id=record.attempt_id,
            operation_key=event_type,
            event_type=event_type,
            state=AttemptState.UNKNOWN,
            detail_code=detail_code,
            provider_ref=record.provider_ref,
            evidence_only=True,
        )
        return self.journal.get_attempt(record.attempt_id)

    def _apply_observation(
        self,
        record: AttemptRecord,
        observation: ProviderObservation,
        *,
        source: str,
    ) -> AttemptRecord:
        if not self._observation_identity_matches(record, observation):
            return self._record_unknown(
                record,
                "provider_identity_mismatch",
                source + "_unknown",
            )
        current = self.journal.get_attempt(record.attempt_id)
        _, fence_active = self.journal.get_fence(current.fence_id)
        if current.state in TERMINAL_STATES or not fence_active:
            observation_digest = self._observation_digest(observation)
            recorded = self._matching_recorded_observation(
                current,
                observation,
                observation_digest,
            )
            if recorded is not None:
                self.verify_sealed_artifacts(current.attempt_id, recorded.artifacts)
                return current
            observation = self._seal_observation_artifacts(current, observation)
            self.journal.append_event(
                attempt_id=current.attempt_id,
                operation_key="late_" + observation_digest,
                event_type="late_result",
                state=current.state,
                detail_code="late_provider_observation",
                provider_ref=observation.provider_ref,
                provider_state=observation.state,
                evidence_only=True,
                exit_code=observation.exit_code,
                artifacts=observation.artifacts,
            )
            return self.journal.get_attempt(current.attempt_id)
        if observation.state in {ProviderState.NOT_FOUND, ProviderState.UNKNOWN}:
            return self._record_unknown(
                current,
                "provider_effect_unknown",
                source + "_unknown",
            )
        observation = self._seal_observation_artifacts(current, observation)
        state = {
            ProviderState.RUNNING: AttemptState.RUNNING,
            ProviderState.SUCCEEDED: AttemptState.SUCCEEDED,
            ProviderState.FAILED: AttemptState.FAILED,
            ProviderState.CANCELLED: AttemptState.CANCELLED,
        }[observation.state]
        operation_key = source + "_observed_" + observation.state.value
        self.journal.append_event(
            attempt_id=current.attempt_id,
            operation_key=operation_key,
            event_type="provider_observation",
            state=state,
            detail_code=observation.detail_code,
            provider_ref=observation.provider_ref,
            provider_state=observation.state,
            evidence_only=False,
            exit_code=observation.exit_code,
            artifacts=observation.artifacts,
        )
        return self.journal.get_attempt(current.attempt_id)

    @staticmethod
    def _observation_identity_matches(
        record: AttemptRecord,
        observation: ProviderObservation,
    ) -> bool:
        return (
            observation.provider_id == record.intent.provider_id
            and (
                record.provider_ref is None
                or observation.provider_ref == record.provider_ref
            )
        )

    def _matching_recorded_observation(
        self,
        record: AttemptRecord,
        observation: ProviderObservation,
        observation_digest: str,
    ):
        digest_keys = {
            "late_" + observation_digest,
            "fenced_terminal_" + observation_digest,
        }
        for event in self.journal.events(record.attempt_id):
            if event.operation_key in digest_keys:
                return event
            if (
                event.event_type == "provider_observation"
                and event.provider_ref is not None
                and event.provider_state is not None
                and self._observation_digest_fields(
                    provider_id=record.intent.provider_id,
                    provider_ref=event.provider_ref,
                    state=event.provider_state,
                    detail_code=event.detail_code,
                    exit_code=event.exit_code,
                    artifacts=event.artifacts,
                )
                == observation_digest
            ):
                return event
        return None

    def _seal_observation_artifacts(
        self,
        record: AttemptRecord,
        observation: ProviderObservation,
    ) -> ProviderObservation:
        if not observation.artifacts:
            return observation
        output_root = Path(record.intent.output_root)
        output_directory = output_root / record.attempt_id
        self._require_directory_without_reparse(
            output_root,
            unavailable_code="artifact_output_unavailable",
        )
        self._require_directory_without_reparse(
            output_directory,
            unavailable_code="artifact_output_unavailable",
        )
        sealed_directory = self._sealed_directory(record)
        self._ensure_sealed_directory(sealed_directory)
        resolved_output = self._require_safe_artifact_boundaries(
            record,
            sealed_directory,
            require_output=True,
        )
        sealed_artifacts: list[OutputArtifact] = []
        for artifact in observation.artifacts:
            path = Path(artifact.path)
            try:
                relative = path.relative_to(output_directory)
            except ValueError as exc:
                raise ContractError(
                    "artifact_outside_attempt",
                    "A provider artifact path is outside the exact Attempt output directory.",
                ) from exc
            if not relative.parts:
                raise ContractError(
                    "artifact_not_regular_file",
                    "A provider artifact must identify one regular file.",
                )
            current = output_directory
            for index, component in enumerate(relative.parts):
                current /= component
                details = self._lstat_artifact_path(current)
                if self._is_link_or_reparse(details):
                    raise ContractError(
                        "artifact_link_unsupported",
                        "Provider artifacts cannot traverse a symlink or reparse point.",
                    )
                is_final = index == len(relative.parts) - 1
                if is_final and not stat.S_ISREG(details.st_mode):
                    raise ContractError(
                        "artifact_not_regular_file",
                        "A provider artifact must identify one regular file.",
                    )
                if not is_final and not stat.S_ISDIR(details.st_mode):
                    raise ContractError(
                        "artifact_unavailable",
                        "A provider artifact path component is unavailable.",
                    )
            try:
                path.resolve(strict=True).relative_to(resolved_output)
            except ValueError as exc:
                raise ContractError(
                    "artifact_outside_attempt",
                    "A provider artifact resolves outside the exact Attempt output directory.",
                ) from exc
            except (OSError, RuntimeError) as exc:
                raise ContractError(
                    "artifact_unavailable",
                    "A provider artifact is unavailable.",
                ) from exc
            sealed_path = self._seal_artifact(
                path,
                sealed_directory,
                expected_size=artifact.size_bytes,
                expected_digest=artifact.sha256,
            )
            sealed_artifacts.append(
                OutputArtifact(
                    name=artifact.name,
                    path=str(sealed_path),
                    sha256=artifact.sha256,
                    size_bytes=artifact.size_bytes,
                )
            )
        return replace(observation, artifacts=tuple(sealed_artifacts))

    def _sealed_directory(self, record: AttemptRecord) -> Path:
        return self._artifact_store_root / record.attempt_id

    def _require_safe_artifact_boundaries(
        self,
        record: AttemptRecord,
        sealed_directory: Path,
        *,
        require_output: bool = False,
    ) -> Path:
        resolved_output = self._require_provider_output_disjoint(
            record,
            require_output=require_output,
        )
        self._require_directory_without_reparse(
            sealed_directory,
            unavailable_code="artifact_seal_unavailable",
        )
        try:
            resolved_store = self._artifact_store_root.resolve(strict=True)
            resolved_sealed = sealed_directory.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ContractError(
                "artifact_seal_unavailable",
                "The adapter-owned artifact seal directory is unavailable.",
            ) from exc
        if resolved_sealed.parent != resolved_store:
            raise ContractError(
                "artifact_seal_path_mismatch",
                "The Attempt seal directory is outside the adapter-owned artifact store.",
            )

        return resolved_output

    def _require_provider_output_disjoint(
        self,
        record: AttemptRecord,
        *,
        require_output: bool,
    ) -> Path:
        self._require_directory_without_reparse(
            self._artifact_store_root,
            unavailable_code="artifact_seal_unavailable",
        )
        output_root = Path(record.intent.output_root)
        output_directory = output_root / record.attempt_id
        if require_output:
            self._require_directory_without_reparse(
                output_root,
                unavailable_code="artifact_output_unavailable",
            )
            self._require_directory_without_reparse(
                output_directory,
                unavailable_code="artifact_output_unavailable",
            )
        try:
            resolved_output = output_directory.resolve(strict=require_output)
        except (OSError, RuntimeError) as exc:
            raise ContractError(
                "artifact_output_unavailable",
                "The exact Attempt output directory is unavailable.",
            ) from exc
        try:
            resolved_store = self._artifact_store_root.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ContractError(
                "artifact_seal_unavailable",
                "The adapter-owned artifact store is unavailable.",
            ) from exc
        if self._paths_overlap(resolved_output, resolved_store):
            raise ContractError(
                "artifact_boundary_overlap",
                "Provider output and the adapter-owned artifact store must be disjoint.",
            )
        return resolved_output

    @staticmethod
    def _paths_overlap(first: Path, second: Path) -> bool:
        try:
            first.relative_to(second)
        except ValueError:
            pass
        else:
            return True
        try:
            second.relative_to(first)
        except ValueError:
            return False
        return True

    @classmethod
    def _ensure_sealed_directory(cls, path: Path) -> None:
        try:
            path.mkdir(mode=0o700, exist_ok=True)
        except OSError as exc:
            raise ContractError(
                "artifact_seal_unavailable",
                "The adapter-owned artifact seal directory is unavailable.",
            ) from exc
        try:
            cls._require_directory_without_reparse(
                path,
                unavailable_code="artifact_seal_unavailable",
            )
        except ContractError as exc:
            if exc.code == "artifact_link_unsupported":
                raise ContractError(
                    "artifact_seal_collision",
                    "The adapter-owned artifact seal path is not a safe directory.",
                ) from exc
            raise

    @classmethod
    def _seal_artifact(
        cls,
        source: Path,
        sealed_directory: Path,
        *,
        expected_size: int,
        expected_digest: str,
    ) -> Path:
        final_path = sealed_directory / f"sha256-{expected_digest}.artifact"
        try:
            temporary_descriptor, temporary_name = tempfile.mkstemp(
                prefix=".sealing-",
                suffix=".tmp",
                dir=sealed_directory,
            )
        except OSError as exc:
            raise ContractError(
                "artifact_seal_unavailable",
                "A temporary artifact seal could not be created.",
            ) from exc
        temporary_path = Path(temporary_name)
        try:
            owned_descriptor = temporary_descriptor
            temporary_descriptor = -1
            cls._copy_verified_artifact(
                source,
                owned_descriptor,
                expected_size=expected_size,
                expected_digest=expected_digest,
            )
            try:
                os.link(temporary_path, final_path)
            except FileExistsError:
                cls._verify_existing_seal(
                    final_path,
                    expected_size=expected_size,
                    expected_digest=expected_digest,
                )
            except OSError as exc:
                raise ContractError(
                    "artifact_seal_publication_failed",
                    "The verified artifact seal could not be published atomically.",
                ) from exc
            else:
                try:
                    temporary_path.unlink()
                except OSError as exc:
                    try:
                        final_path.unlink()
                    except OSError:
                        pass
                    raise ContractError(
                        "artifact_seal_cleanup_failed",
                        "The published seal could not be detached from its temporary name.",
                    ) from exc
                try:
                    cls._verify_artifact_content(
                        final_path,
                        expected_size,
                        expected_digest,
                        require_single_link=True,
                        seal=True,
                    )
                except ContractError as exc:
                    try:
                        final_path.unlink()
                    except OSError:
                        pass
                    raise ContractError(
                        "artifact_seal_publication_failed",
                        "The published artifact seal failed verification.",
                    ) from exc
            return final_path
        finally:
            if temporary_descriptor >= 0:
                os.close(temporary_descriptor)
            try:
                temporary_path.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise ContractError(
                    "artifact_seal_cleanup_failed",
                    "A temporary artifact seal could not be removed.",
                ) from exc

    @classmethod
    def _copy_verified_artifact(
        cls,
        source: Path,
        temporary_descriptor: int,
        *,
        expected_size: int,
        expected_digest: str,
    ) -> None:
        with os.fdopen(temporary_descriptor, "wb") as sealed_stream:
            before = cls._lstat_artifact_path(source)
            if cls._is_link_or_reparse(before):
                raise ContractError(
                    "artifact_link_unsupported",
                    "Provider artifacts cannot be symlinks or reparse points.",
                )
            if not stat.S_ISREG(before.st_mode):
                raise ContractError(
                    "artifact_not_regular_file",
                    "A provider artifact must identify one regular file.",
                )
            if before.st_nlink != 1:
                raise ContractError(
                    "artifact_link_unsupported",
                    "Provider artifacts cannot have multiple hard-link names.",
                )

            flags = (
                os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
            )
            try:
                source_descriptor = os.open(source, flags)
            except OSError as exc:
                raise ContractError(
                    "artifact_unavailable",
                    "A provider artifact could not be opened safely.",
                ) from exc
            with os.fdopen(source_descriptor, "rb") as source_stream:
                opened = os.fstat(source_stream.fileno())
                if cls._is_link_or_reparse(opened) or not stat.S_ISREG(opened.st_mode):
                    raise ContractError(
                        "artifact_not_regular_file",
                        "A provider artifact must remain one regular file.",
                    )
                if opened.st_nlink != 1:
                    raise ContractError(
                        "artifact_link_unsupported",
                        "Provider artifacts cannot have multiple hard-link names.",
                    )
                if not cls._same_file_identity(before, opened):
                    raise ContractError(
                        "artifact_changed_during_validation",
                        "A provider artifact changed while it was being validated.",
                    )
                if opened.st_size != expected_size:
                    raise ContractError(
                        "artifact_size_mismatch",
                        "A provider artifact size does not match its declared metadata.",
                    )
                digest = hashlib.sha256()
                copied_size = 0
                for chunk in iter(lambda: source_stream.read(1024 * 1024), b""):
                    digest.update(chunk)
                    sealed_stream.write(chunk)
                    copied_size += len(chunk)
                sealed_stream.flush()
                os.fsync(sealed_stream.fileno())

        after = cls._lstat_artifact_path(source)
        if (
            cls._is_link_or_reparse(after)
            or not stat.S_ISREG(after.st_mode)
            or not cls._same_file_identity(opened, after)
            or copied_size != expected_size
            or after.st_nlink != 1
        ):
            raise ContractError(
                "artifact_changed_during_validation",
                "A provider artifact changed while it was being validated.",
            )
        if digest.hexdigest() != expected_digest:
            raise ContractError(
                "artifact_digest_mismatch",
                "A provider artifact digest does not match its declared metadata.",
            )

    @classmethod
    def _verify_existing_seal(
        cls,
        path: Path,
        *,
        expected_size: int,
        expected_digest: str,
    ) -> None:
        try:
            cls._verify_artifact_content(
                path,
                expected_size,
                expected_digest,
                require_single_link=True,
                seal=True,
            )
        except ContractError as exc:
            raise ContractError(
                "artifact_seal_collision",
                "Existing content conflicts with the content-addressed artifact seal.",
            ) from exc

    @classmethod
    def _require_directory_without_reparse(
        cls,
        path: Path,
        *,
        unavailable_code: str,
    ) -> None:
        try:
            details = path.lstat()
        except OSError as exc:
            raise ContractError(
                unavailable_code,
                "The exact Attempt output directory is unavailable.",
            ) from exc
        if cls._is_link_or_reparse(details):
            raise ContractError(
                "artifact_link_unsupported",
                "The Attempt output boundary cannot be a symlink or reparse point.",
            )
        if not stat.S_ISDIR(details.st_mode):
            raise ContractError(
                unavailable_code,
                "The exact Attempt output directory is unavailable.",
            )

    @staticmethod
    def _lstat_artifact_path(path: Path) -> os.stat_result:
        try:
            return path.lstat()
        except OSError as exc:
            raise ContractError(
                "artifact_unavailable",
                "A provider artifact is unavailable.",
            ) from exc

    @staticmethod
    def _is_link_or_reparse(details: os.stat_result) -> bool:
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        file_attributes = getattr(details, "st_file_attributes", 0)
        return stat.S_ISLNK(details.st_mode) or bool(file_attributes & reparse_flag)

    @classmethod
    def _verify_artifact_content(
        cls,
        path: Path,
        expected_size: int,
        expected_digest: str,
        *,
        require_single_link: bool = False,
        seal: bool = False,
    ) -> None:
        before = cls._lstat_artifact_path(path)
        if cls._is_link_or_reparse(before):
            raise ContractError(
                "artifact_link_unsupported",
                "Provider artifacts cannot be symlinks or reparse points.",
            )
        if not stat.S_ISREG(before.st_mode):
            raise ContractError(
                "artifact_not_regular_file",
                "A provider artifact must identify one regular file.",
            )
        if require_single_link and before.st_nlink != 1:
            raise ContractError(
                "artifact_seal_link_unsupported"
                if seal
                else "artifact_link_unsupported",
                "An artifact seal cannot have multiple hard-link names."
                if seal
                else "Provider artifacts cannot have multiple hard-link names.",
            )

        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(path, flags)
        except OSError as exc:
            raise ContractError(
                "artifact_unavailable",
                "A provider artifact could not be opened safely.",
            ) from exc
        try:
            with os.fdopen(descriptor, "rb") as stream:
                descriptor = -1
                opened = os.fstat(stream.fileno())
                if cls._is_link_or_reparse(opened) or not stat.S_ISREG(opened.st_mode):
                    raise ContractError(
                        "artifact_not_regular_file",
                        "A provider artifact must remain one regular file.",
                    )
                if require_single_link and opened.st_nlink != 1:
                    raise ContractError(
                        "artifact_seal_link_unsupported"
                        if seal
                        else "artifact_link_unsupported",
                        "An artifact seal cannot have multiple hard-link names."
                        if seal
                        else "Provider artifacts cannot have multiple hard-link names.",
                    )
                if not cls._same_file_identity(before, opened):
                    raise ContractError(
                        "artifact_changed_during_validation",
                        "A provider artifact changed while it was being validated.",
                    )
                if opened.st_size != expected_size:
                    raise ContractError(
                        "artifact_size_mismatch",
                        "A provider artifact size does not match its declared metadata.",
                    )
                digest = hashlib.sha256()
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
        finally:
            if descriptor >= 0:
                os.close(descriptor)

        after = cls._lstat_artifact_path(path)
        if (
            cls._is_link_or_reparse(after)
            or not stat.S_ISREG(after.st_mode)
            or not cls._same_file_identity(opened, after)
            or after.st_size != expected_size
            or (require_single_link and after.st_nlink != 1)
        ):
            raise ContractError(
                "artifact_changed_during_validation",
                "A provider artifact changed while it was being validated.",
            )
        if digest.hexdigest() != expected_digest:
            raise ContractError(
                "artifact_digest_mismatch",
                "A provider artifact digest does not match its declared metadata.",
            )

    @staticmethod
    def _same_file_identity(first: os.stat_result, second: os.stat_result) -> bool:
        return (
            first.st_dev,
            first.st_ino,
            first.st_size,
            first.st_mtime_ns,
        ) == (
            second.st_dev,
            second.st_ino,
            second.st_size,
            second.st_mtime_ns,
        )

    @classmethod
    def _observation_digest(cls, observation: ProviderObservation) -> str:
        return cls._observation_digest_fields(
            provider_id=observation.provider_id,
            provider_ref=observation.provider_ref,
            state=observation.state,
            detail_code=observation.detail_code,
            exit_code=observation.exit_code,
            artifacts=observation.artifacts,
        )

    @staticmethod
    def _observation_digest_fields(
        *,
        provider_id: str,
        provider_ref: str,
        state: ProviderState,
        detail_code: str,
        exit_code: int | None,
        artifacts: Iterable[OutputArtifact],
    ) -> str:
        return sha256_bytes(
            canonical_json_bytes(
                {
                    "provider_id": provider_id,
                    "provider_ref": provider_ref,
                    "state": state.value,
                    "detail_code": detail_code,
                    "exit_code": exit_code,
                    "artifacts": [
                        {
                            "name": artifact.name,
                            "sha256": artifact.sha256,
                            "size_bytes": artifact.size_bytes,
                        }
                        for artifact in artifacts
                    ],
                }
            )
        )
