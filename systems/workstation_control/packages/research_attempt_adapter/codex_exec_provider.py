"""Noninteractive, read-only Codex Exec provider.

The provider never automates Codex Desktop and never enables the dangerous
approval/sandbox bypass. The adapter supplies already-verified immutable prompt
bytes for stdin; source paths and prompt bodies never enter provider metadata.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import threading
from pathlib import Path
from typing import Mapping

from .errors import ProviderEffectUnknownError, ProviderRejectedError
from .models import (
    OutputArtifact,
    EnforcementLevel,
    ProviderExecutionSpec,
    PromptInputAssessment,
    PromptMeasurementProfile,
    PromptTransport,
    ProviderObservation,
    ProviderState,
    ProviderInputCapability,
    ResourceEnforcementReport,
    SandboxPolicy,
    canonical_json_bytes,
    measure_prompt_units,
    sha256_bytes,
    sha256_file,
)
from .provider import LaunchRequest, ProviderRequest


_ENV_ALLOWLIST = {
    "APPDATA",
    "CODEX_HOME",
    "COMSPEC",
    "HOME",
    "LANG",
    "LC_ALL",
    "LOCALAPPDATA",
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "TEMP",
    "TERM",
    "TMP",
    "USERPROFILE",
    "WINDIR",
}
_CODEX_PROVIDER_PROFILE = "codex-provider.v1"
_CODEX_MAX_PROMPT_BYTES = 262_144
_CODEX_MODEL_PROVIDER = "openai"
_CODEX_MODEL = "gpt-5.6-sol"
_CODEX_REASONING_EFFORT = "ultra"
_CODEX_DISABLED_MULTI_AGENT_FEATURES = ("multi_agent", "multi_agent_v2")
_CODEX_RUNTIME_POLICY_FAILURE_DETAILS = frozenset(
    {
        "codex_exec_model_reroute_forbidden",
        "codex_exec_multi_agent_event_forbidden",
        "codex_exec_runtime_error_event_forbidden",
    }
)
_MULTI_AGENT_EVENT_NAMES = frozenset(
    {
        "assign_agent_task",
        "close_agent",
        "collab_tool_call",
        "followup_task",
        "interrupt_agent",
        "resume_agent",
        "send_input",
        "send_message",
        "spawn_agent",
        "wait",
        "wait_agent",
    }
)
_MULTI_AGENT_IDENTITY_KEYS = frozenset(
    {
        "child_thread_id",
        "parent_thread_id",
        "receiver_agent_id",
        "subagent_id",
        "target_agent_id",
    }
)


def _require_codex_cognitive_policy(
    *,
    model_profile: str,
    reasoning_effort: str,
) -> None:
    if (
        model_profile != _CODEX_MODEL
        or reasoning_effort != _CODEX_REASONING_EFFORT
    ):
        raise ProviderRejectedError(
            "codex_cognitive_policy_mismatch",
            "Codex Exec requires the exact openai/gpt-5.6-sol/ultra policy.",
        )


class CodexExecProvider:
    """One-process-per-Attempt provider with conservative restart semantics."""

    provider_id = "codex_exec"

    def __init__(
        self,
        *,
        executable: str = "codex",
        environment: Mapping[str, str] | None = None,
        popen_factory=None,
    ) -> None:
        self.executable = self._resolve_executable(executable)
        base_environment = dict(os.environ if environment is None else environment)
        self._environment = {
            key: value
            for key, value in base_environment.items()
            if key.upper() in _ENV_ALLOWLIST
        }
        self._popen = popen_factory or subprocess.Popen
        self._processes: dict[str, subprocess.Popen[bytes]] = {}
        self._requests: dict[str, LaunchRequest] = {}
        self._cancelled: set[str] = set()
        self._lock = threading.RLock()

    def build_argv(self, request: LaunchRequest) -> list[str]:
        spec = request.execution_spec
        self._require_execution_spec_policy(spec)
        final_message = str(Path(spec.output_directory) / "final-message.txt")
        argv = [
            self.executable,
            "exec",
            "-",
            "--json",
            "--ephemeral",
            "--strict-config",
            "--ignore-user-config",
            "--ignore-rules",
            "--model",
            spec.model_profile,
            "--config",
            f'model_provider="{_CODEX_MODEL_PROVIDER}"',
            "--config",
            f'model_reasoning_effort="{spec.reasoning_effort}"',
            "--disable",
            "multi_agent",
            "--disable",
            "multi_agent_v2",
            "--sandbox",
            spec.sandbox_policy.value,
        ]
        argv.extend(
            [
            "--output-last-message",
            final_message,
            "-C",
            spec.working_directory,
            ]
        )
        return argv

    def enforcement_report(
        self,
        execution_spec: ProviderExecutionSpec,
    ) -> ResourceEnforcementReport:
        return ResourceEnforcementReport(
            provider_id=self.provider_id,
            provider_profile=execution_spec.provider_profile,
            vcpu=EnforcementLevel.UNSUPPORTED,
            memory_mb=EnforcementLevel.UNSUPPORTED,
            disk_mb=EnforcementLevel.UNSUPPORTED,
            timeout_seconds=EnforcementLevel.BEST_EFFORT,
            max_output_bytes=EnforcementLevel.BEST_EFFORT,
            tool_policy=EnforcementLevel.UNSUPPORTED,
            network_policy=EnforcementLevel.UNSUPPORTED,
            sandbox_policy=execution_spec.sandbox_policy,
            sandbox_enforced=(
                execution_spec.sandbox_policy is SandboxPolicy.READ_ONLY
            ),
        )

    def input_capability(
        self,
        provider_profile: str,
        model_profile: str,
    ) -> ProviderInputCapability:
        if provider_profile != _CODEX_PROVIDER_PROFILE:
            raise ProviderRejectedError(
                "codex_provider_profile_unsupported",
                "Codex Exec supports only its closed code-owned provider profile.",
            )
        _require_codex_cognitive_policy(
            model_profile=model_profile,
            reasoning_effort=_CODEX_REASONING_EFFORT,
        )
        return ProviderInputCapability(
            provider_id=self.provider_id,
            provider_profile=provider_profile,
            model_profile=model_profile,
            reasoning_effort=_CODEX_REASONING_EFFORT,
            prompt_transport=PromptTransport.STDIN_PROMPT,
            max_prompt_bytes=_CODEX_MAX_PROMPT_BYTES,
            prompt_measurement_profile=PromptMeasurementProfile.UTF8_BYTES_V1,
            max_prompt_units=_CODEX_MAX_PROMPT_BYTES,
            qualification_receipt_sha256=None,
            max_attachment_count=0,
            max_attachment_bytes=0,
            supported_media_types=(
                "application/json",
                "application/x-ndjson",
                "text/plain",
            ),
            supported_encodings=("utf-8",),
            binary_encoding_supported=False,
            staged_input_supported=False,
        )

    def assess_prompt(
        self,
        provider_profile: str,
        model_profile: str,
        prompt_digest: str,
        prompt_bytes: bytes,
    ) -> PromptInputAssessment:
        capability = self.input_capability(provider_profile, model_profile)
        if type(prompt_bytes) is not bytes or sha256_bytes(prompt_bytes) != prompt_digest:
            raise ProviderRejectedError(
                "codex_prompt_mismatch",
                "The Codex prompt bytes do not match their exact digest.",
            )
        measured_units = measure_prompt_units(
            capability.prompt_measurement_profile,
            prompt_bytes,
        )
        return PromptInputAssessment(
            provider_id=self.provider_id,
            provider_profile=provider_profile,
            model_profile=model_profile,
            reasoning_effort=capability.reasoning_effort,
            provider_input_capability_sha256=capability.digest,
            prompt_digest=prompt_digest,
            prompt_byte_length=len(prompt_bytes),
            prompt_transport=capability.prompt_transport,
            prompt_measurement_profile=capability.prompt_measurement_profile,
            measured_units=measured_units,
            fits=(
                len(prompt_bytes) <= capability.max_prompt_bytes
                and measured_units <= capability.max_prompt_units
            ),
        )

    def launch(self, request: LaunchRequest) -> ProviderObservation:
        spec = request.execution_spec
        self._require_execution_spec_policy(spec)
        capability = self.input_capability(
            spec.provider_profile,
            spec.model_profile,
        )
        if (
            spec.provider_id != self.provider_id
            or capability.digest
            != spec.provider_input_capability_sha256
            or spec.staged_attachments
        ):
            raise ProviderRejectedError(
                "codex_input_capability_mismatch",
                "The launch request exceeds the fixed Codex input capability.",
            )
        issued_assessment = self.assess_prompt(
            spec.provider_profile,
            spec.model_profile,
            request.prompt_digest,
            request.prompt_bytes,
        )
        if issued_assessment != request.prompt_input_assessment:
            raise ProviderRejectedError(
                "codex_prompt_assessment_mismatch",
                "The prompt assessment differs from fixed Codex provider truth.",
            )
        if not issued_assessment.fits:
            raise ProviderRejectedError(
                "codex_prompt_limit_exceeded",
                "The exact prompt exceeds the fixed Codex input capability.",
            )
        output_directory = Path(spec.output_directory)
        process_path = output_directory / "process.json"
        if process_path.exists():
            metadata = self._read_json(process_path)
            self._validate_process_metadata(metadata, request)
            return self.reconcile(
                ProviderRequest(
                    attempt_id=request.attempt_id,
                    provider_ref=self._provider_ref(request.attempt_id),
                    binding_digest=spec.binding_digest,
                    provider_execution_spec_sha256=spec.digest,
                    prompt_digest=request.prompt_digest,
                    prompt_byte_length=request.prompt_byte_length,
                    prompt_input_assessment_sha256=(
                        request.prompt_input_assessment.digest
                    ),
                    output_directory=spec.output_directory,
                    input_staging_root=spec.input_staging_root,
                    staged_attachments=spec.staged_attachments,
                )
            )
        output_directory.mkdir(parents=True, exist_ok=True)
        existing = [path for path in output_directory.iterdir() if path.name != process_path.name]
        if existing:
            raise ProviderRejectedError(
                "codex_output_not_empty",
                "The exact Attempt output directory is not empty.",
            )
        prompt_bytes = request.prompt_bytes
        self._verify_staged_inputs(request)
        argv = self.build_argv(request)
        enforcement = self.enforcement_report(spec)
        jsonl_path = output_directory / "codex-exec.jsonl"
        stderr_path = output_directory / "stderr.log"
        stdout_handle = jsonl_path.open("wb")
        stderr_handle = stderr_path.open("wb")
        creationflags = 0
        if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
            creationflags = subprocess.CREATE_NO_WINDOW
        try:
            process = self._popen(
                argv,
                cwd=spec.working_directory,
                stdin=subprocess.PIPE,
                stdout=stdout_handle,
                stderr=stderr_handle,
                env=self._environment,
                shell=False,
                creationflags=creationflags,
            )
        except (FileNotFoundError, PermissionError, OSError) as exc:
            stdout_handle.close()
            stderr_handle.close()
            raise ProviderRejectedError(
                "codex_process_not_started",
                "Codex Exec could not be started.",
            ) from exc
        stdout_handle.close()
        stderr_handle.close()
        provider_ref = self._provider_ref(request.attempt_id)
        with self._lock:
            self._processes[request.attempt_id] = process
            self._requests[request.attempt_id] = request
        try:
            self._write_json_atomic(
                process_path,
                {
                    "schema": "wc.research_attempt_codex_process.v4",
                    "attempt_id": request.attempt_id,
                    "binding_digest": spec.binding_digest,
                    "provider_execution_spec_sha256": spec.digest,
                    "prompt_digest": request.prompt_digest,
                    "prompt_byte_length": request.prompt_byte_length,
                    "prompt_input_assessment_sha256": (
                        request.prompt_input_assessment.digest
                    ),
                    "provider_ref": provider_ref,
                    "pid": process.pid,
                    "cwd": spec.working_directory,
                    "output_directory": spec.output_directory,
                    "argv": argv,
                    "provider_profile": spec.provider_profile,
                    "model_profile": spec.model_profile,
                    "model_provider": _CODEX_MODEL_PROVIDER,
                    "reasoning_effort": spec.reasoning_effort,
                    "multi_agent_enabled": False,
                    "resource_request": spec.resource_request.as_dict(),
                    "resource_enforcement": enforcement.as_dict(),
                    "input_staging_root": spec.input_staging_root,
                    "staged_attachments": [
                        item.as_dict() for item in spec.staged_attachments
                    ],
                },
            )
            monitor = threading.Thread(
                target=self._monitor,
                args=(request.attempt_id,),
                name=f"research-attempt-{request.attempt_id}",
                daemon=True,
            )
            monitor.start()
            if process.stdin is None:
                raise BrokenPipeError("Codex Exec stdin was unavailable.")
            process.stdin.write(prompt_bytes)
            process.stdin.close()
        except Exception as exc:
            try:
                process.terminate()
            except Exception:
                pass
            raise ProviderEffectUnknownError(
                "codex_launch_effect_unknown",
                "Codex Exec started, but launch completion could not be proven.",
            ) from exc
        return ProviderObservation(
            provider_id=self.provider_id,
            provider_ref=provider_ref,
            state=ProviderState.RUNNING,
            detail_code="codex_exec_running",
        )

    def cancel(self, request: ProviderRequest) -> ProviderObservation:
        completion = self._completion_observation(request)
        if completion is not None:
            return completion
        with self._lock:
            process = self._processes.get(request.attempt_id)
            launch_request = self._requests.get(request.attempt_id)
            if process is None or launch_request is None:
                raise ProviderEffectUnknownError(
                    "codex_cancel_process_unowned",
                    "The process is not owned by this provider instance.",
                )
            if (
                launch_request.execution_spec.binding_digest
                != request.binding_digest
                or launch_request.execution_spec.digest
                != request.provider_execution_spec_sha256
            ):
                raise ProviderRejectedError(
                    "codex_attempt_conflict",
                    "The Attempt binding conflicts with the owned process.",
                )
            self._cancelled.add(request.attempt_id)
        try:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            self._finalize(request.attempt_id, process.returncode)
        except Exception as exc:
            raise ProviderEffectUnknownError(
                "codex_cancel_effect_unknown",
                "Codex Exec cancellation could not be proven.",
            ) from exc
        observation = self._completion_observation(request)
        if observation is None:
            raise ProviderEffectUnknownError(
                "codex_cancel_effect_unknown",
                "Codex Exec cancellation evidence is unavailable.",
            )
        return observation

    def reconcile(self, request: ProviderRequest) -> ProviderObservation:
        completion = self._completion_observation(request)
        if completion is not None:
            return completion
        process_path = Path(request.output_directory) / "process.json"
        if not process_path.is_file():
            return ProviderObservation(
                provider_id=self.provider_id,
                provider_ref=request.provider_ref or self._provider_ref(request.attempt_id),
                state=ProviderState.NOT_FOUND,
                detail_code="codex_exec_not_found",
            )
        metadata = self._read_json(process_path)
        self._validate_process_metadata(metadata, request)
        with self._lock:
            process = self._processes.get(request.attempt_id)
        if process is None:
            # PID alone is insufficient after restart because it may have been
            # reused. Never claim running or relaunch from this condition.
            return ProviderObservation(
                provider_id=self.provider_id,
                provider_ref=metadata["provider_ref"],
                state=ProviderState.UNKNOWN,
                detail_code="codex_exec_restart_unknown",
            )
        exit_code = process.poll()
        if exit_code is None:
            return ProviderObservation(
                provider_id=self.provider_id,
                provider_ref=metadata["provider_ref"],
                state=ProviderState.RUNNING,
                detail_code="codex_exec_running",
            )
        self._finalize(request.attempt_id, exit_code)
        completion = self._completion_observation(request)
        if completion is None:
            return ProviderObservation(
                provider_id=self.provider_id,
                provider_ref=metadata["provider_ref"],
                state=ProviderState.UNKNOWN,
                detail_code="codex_exec_completion_unknown",
            )
        return completion

    def _monitor(self, attempt_id: str) -> None:
        with self._lock:
            process = self._processes.get(attempt_id)
            request = self._requests.get(attempt_id)
        if process is None or request is None:
            return
        try:
            exit_code = process.wait(
                timeout=request.execution_spec.resource_request.timeout_seconds
            )
        except subprocess.TimeoutExpired:
            try:
                process.kill()
                exit_code = process.wait(timeout=5)
            except Exception:
                exit_code = -1
            self._finalize(attempt_id, exit_code, timed_out=True)
        except Exception:
            self._finalize(attempt_id, -1, effect_unknown=True)
        else:
            self._finalize(attempt_id, exit_code)

    def _finalize(
        self,
        attempt_id: str,
        exit_code: int | None,
        *,
        timed_out: bool = False,
        effect_unknown: bool = False,
    ) -> None:
        with self._lock:
            request = self._requests.get(attempt_id)
            cancelled = attempt_id in self._cancelled
        if request is None:
            return
        spec = request.execution_spec
        completion_path = Path(spec.output_directory) / "completion.json"
        if completion_path.exists():
            return
        if effect_unknown:
            state = ProviderState.UNKNOWN
            detail_code = "codex_exec_completion_unknown"
        elif cancelled:
            state = ProviderState.CANCELLED
            detail_code = "codex_exec_cancelled"
        elif timed_out:
            state = ProviderState.FAILED
            detail_code = "codex_exec_timeout"
        elif exit_code == 0:
            state = ProviderState.SUCCEEDED
            detail_code = "codex_exec_succeeded"
        else:
            state = ProviderState.FAILED
            detail_code = "codex_exec_failed"
        multi_agent_event_count = 0
        model_reroute_event_count = 0
        runtime_error_event_count = 0
        try:
            (
                multi_agent_event_count,
                model_reroute_event_count,
                runtime_error_event_count,
            ) = self._jsonl_policy_event_counts(
                Path(spec.output_directory) / "codex-exec.jsonl",
            )
            policy_failure_detail = self._runtime_policy_failure_detail(
                multi_agent_event_count=multi_agent_event_count,
                model_reroute_event_count=model_reroute_event_count,
                runtime_error_event_count=runtime_error_event_count,
            )
            if policy_failure_detail is not None:
                state = ProviderState.FAILED
                detail_code = policy_failure_detail
            artifacts = self._collect_artifacts(Path(spec.output_directory))
        except ProviderEffectUnknownError as exc:
            state = ProviderState.UNKNOWN
            detail_code = exc.code
            artifacts = ()
        if (
            state is ProviderState.SUCCEEDED
            and sum(artifact.size_bytes for artifact in artifacts)
            > spec.resource_request.max_output_bytes
        ):
            state = ProviderState.FAILED
            detail_code = "codex_exec_output_limit_exceeded"
        self._write_json_atomic(
            completion_path,
            {
                "schema": "wc.research_attempt_codex_completion.v4",
                "attempt_id": attempt_id,
                "binding_digest": spec.binding_digest,
                "provider_execution_spec_sha256": spec.digest,
                "provider_ref": self._provider_ref(attempt_id),
                "model_provider": _CODEX_MODEL_PROVIDER,
                "model_profile": spec.model_profile,
                "reasoning_effort": spec.reasoning_effort,
                "multi_agent_enabled": False,
                "multi_agent_event_count": multi_agent_event_count,
                "model_reroute_event_count": model_reroute_event_count,
                "runtime_error_event_count": runtime_error_event_count,
                "state": state.value,
                "detail_code": detail_code,
                "exit_code": exit_code,
                "artifacts": [artifact.as_dict() for artifact in artifacts],
            },
        )

    def _completion_observation(
        self,
        request: ProviderRequest,
    ) -> ProviderObservation | None:
        path = Path(request.output_directory) / "completion.json"
        if not path.is_file():
            return None
        payload = self._read_json(path)
        if (
            payload.get("schema") != "wc.research_attempt_codex_completion.v4"
            or payload.get("attempt_id") != request.attempt_id
            or payload.get("binding_digest") != request.binding_digest
            or payload.get("provider_execution_spec_sha256")
            != request.provider_execution_spec_sha256
            or payload.get("model_provider") != _CODEX_MODEL_PROVIDER
            or payload.get("model_profile") != _CODEX_MODEL
            or payload.get("reasoning_effort") != _CODEX_REASONING_EFFORT
            or payload.get("multi_agent_enabled") is not False
        ):
            raise ProviderEffectUnknownError(
                "codex_completion_conflict",
                "Codex Exec completion metadata conflicts with the Attempt.",
            )
        try:
            artifacts = tuple(OutputArtifact(**item) for item in payload["artifacts"])
            state = ProviderState(payload["state"])
            multi_agent_event_count = payload["multi_agent_event_count"]
            model_reroute_event_count = payload["model_reroute_event_count"]
            runtime_error_event_count = payload["runtime_error_event_count"]
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderEffectUnknownError(
                "codex_completion_invalid",
                "Codex Exec completion metadata is invalid.",
            ) from exc
        event_counts = (
            multi_agent_event_count,
            model_reroute_event_count,
            runtime_error_event_count,
        )
        policy_failure_detail = self._runtime_policy_failure_detail(
            multi_agent_event_count=multi_agent_event_count,
            model_reroute_event_count=model_reroute_event_count,
            runtime_error_event_count=runtime_error_event_count,
        )
        if any(
            isinstance(count, bool) or not isinstance(count, int) or count < 0
            for count in event_counts
        ) or (
            policy_failure_detail is not None
            and (
                state is not ProviderState.FAILED
                or payload.get("detail_code") != policy_failure_detail
            )
        ) or (
            policy_failure_detail is None
            and payload.get("detail_code") in _CODEX_RUNTIME_POLICY_FAILURE_DETAILS
        ):
            raise ProviderEffectUnknownError(
                "codex_completion_invalid",
                "Codex Exec completion has invalid runtime-policy evidence.",
            )
        observed_event_counts = self._jsonl_policy_event_counts(
            Path(request.output_directory) / "codex-exec.jsonl"
        )
        if event_counts != observed_event_counts:
            raise ProviderEffectUnknownError(
                "codex_completion_runtime_evidence_conflict",
                "Codex Exec completion runtime-policy counts conflict with JSONL.",
            )
        return ProviderObservation(
            provider_id=self.provider_id,
            provider_ref=payload["provider_ref"],
            state=state,
            detail_code=payload["detail_code"],
            exit_code=payload.get("exit_code"),
            artifacts=artifacts,
        )

    @classmethod
    def _verify_staged_inputs(cls, request: LaunchRequest) -> None:
        spec = request.execution_spec
        root = Path(spec.input_staging_root)
        try:
            root_details = root.lstat()
        except OSError as exc:
            raise ProviderRejectedError(
                "codex_input_stage_unavailable",
                "The exact staged input root is unavailable.",
            ) from exc
        if cls._is_link_or_reparse(root_details) or not stat.S_ISDIR(
            root_details.st_mode
        ):
            raise ProviderRejectedError(
                "codex_input_stage_unsafe",
                "The exact staged input root is not a safe directory.",
            )
        expected = {Path(item.staged_path) for item in spec.staged_attachments}
        observed: set[Path] = set()
        for current_name, directory_names, file_names in os.walk(
            root,
            topdown=True,
            followlinks=False,
        ):
            current = Path(current_name)
            for name in directory_names:
                details = (current / name).lstat()
                if cls._is_link_or_reparse(details) or not stat.S_ISDIR(
                    details.st_mode
                ):
                    raise ProviderRejectedError(
                        "codex_input_stage_unsafe",
                        "The staged input layout contains an unsafe directory.",
                    )
            observed.update(current / name for name in file_names)
        if observed != expected:
            raise ProviderRejectedError(
                "codex_input_stage_conflict",
                "The staged input layout differs from the exact provider request.",
            )
        for item in spec.staged_attachments:
            path = Path(item.staged_path)
            try:
                before = path.lstat()
            except OSError as exc:
                raise ProviderRejectedError(
                    "codex_input_stage_unavailable",
                    "An exact staged input is unavailable.",
                ) from exc
            if (
                cls._is_link_or_reparse(before)
                or not stat.S_ISREG(before.st_mode)
                or before.st_nlink != 1
                or before.st_size != item.byte_length
            ):
                raise ProviderRejectedError(
                    "codex_input_stage_unsafe",
                    "An exact staged input has unsafe or conflicting identity.",
                )
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(
                os,
                "O_NOFOLLOW",
                0,
            )
            try:
                descriptor = os.open(path, flags)
            except OSError as exc:
                raise ProviderRejectedError(
                    "codex_input_stage_unavailable",
                    "An exact staged input could not be opened safely.",
                ) from exc
            digest = hashlib.sha256()
            try:
                with os.fdopen(descriptor, "rb") as stream:
                    descriptor = -1
                    opened = os.fstat(stream.fileno())
                    if (
                        cls._is_link_or_reparse(opened)
                        or not stat.S_ISREG(opened.st_mode)
                        or opened.st_nlink != 1
                        or not cls._same_file_identity(before, opened)
                    ):
                        raise ProviderRejectedError(
                            "codex_input_stage_changed",
                            "An exact staged input changed during validation.",
                        )
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(chunk)
            finally:
                if descriptor >= 0:
                    os.close(descriptor)
            try:
                after = path.lstat()
            except OSError as exc:
                raise ProviderRejectedError(
                    "codex_input_stage_changed",
                    "An exact staged input changed during validation.",
                ) from exc
            if (
                not cls._same_file_identity(opened, after)
                or digest.hexdigest() != item.sha256
            ):
                raise ProviderRejectedError(
                    "codex_input_stage_changed",
                    "An exact staged input changed during validation.",
                )

    @staticmethod
    def _is_link_or_reparse(details: os.stat_result) -> bool:
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        file_attributes = getattr(details, "st_file_attributes", 0)
        return stat.S_ISLNK(details.st_mode) or bool(file_attributes & reparse_flag)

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

    def _validate_process_metadata(
        self,
        payload: Mapping[str, object],
        request: LaunchRequest | ProviderRequest,
    ) -> None:
        if isinstance(request, LaunchRequest):
            self._require_execution_spec_policy(request.execution_spec)
            binding_digest = request.execution_spec.binding_digest
            execution_spec_digest = request.execution_spec.digest
            input_staging_root = request.execution_spec.input_staging_root
            staged_attachments = request.execution_spec.staged_attachments
            prompt_binding_conflict = (
                payload.get("prompt_digest") != request.prompt_digest
                or payload.get("prompt_byte_length") != request.prompt_byte_length
                or payload.get("prompt_input_assessment_sha256")
                != request.prompt_input_assessment.digest
            )
        else:
            binding_digest = request.binding_digest
            execution_spec_digest = request.provider_execution_spec_sha256
            input_staging_root = request.input_staging_root
            staged_attachments = request.staged_attachments
            prompt_binding_conflict = (
                payload.get("prompt_digest") != request.prompt_digest
                or payload.get("prompt_byte_length") != request.prompt_byte_length
                or payload.get("prompt_input_assessment_sha256")
                != request.prompt_input_assessment_sha256
            )
        if (
            payload.get("schema") != "wc.research_attempt_codex_process.v4"
            or payload.get("attempt_id") != request.attempt_id
            or payload.get("binding_digest") != binding_digest
            or payload.get("provider_execution_spec_sha256")
            != execution_spec_digest
            or payload.get("input_staging_root") != input_staging_root
            or payload.get("staged_attachments")
            != [item.as_dict() for item in staged_attachments]
            or prompt_binding_conflict
            or payload.get("model_provider") != _CODEX_MODEL_PROVIDER
            or payload.get("model_profile") != _CODEX_MODEL
            or payload.get("reasoning_effort") != _CODEX_REASONING_EFFORT
            or payload.get("multi_agent_enabled") is not False
            or not self._argv_has_exact_cognitive_policy(payload.get("argv"))
        ):
            raise ProviderEffectUnknownError(
                "codex_process_conflict",
                "Codex Exec process metadata conflicts with the Attempt.",
            )

    @staticmethod
    def _require_execution_spec_policy(spec: ProviderExecutionSpec) -> None:
        if spec.provider_id != CodexExecProvider.provider_id:
            raise ProviderRejectedError(
                "codex_cognitive_policy_mismatch",
                "Codex Exec requires its exact provider identity.",
            )
        _require_codex_cognitive_policy(
            model_profile=spec.model_profile,
            reasoning_effort=spec.reasoning_effort,
        )

    @staticmethod
    def _argv_has_exact_cognitive_policy(argv: object) -> bool:
        if not isinstance(argv, list) or any(not isinstance(item, str) for item in argv):
            return False
        required_flags = ("--strict-config", "--ignore-user-config", "--ignore-rules")
        if any(argv.count(flag) != 1 for flag in required_flags):
            return False
        if any(
            forbidden in argv
            for forbidden in (
                "--profile",
                "--oss",
                "--local-provider",
                "--dangerously-bypass-approvals-and-sandbox",
            )
        ):
            return False
        disable_values = [
            argv[index + 1]
            for index, value in enumerate(argv[:-1])
            if value == "--disable"
        ]
        if (
            argv.count("--disable") != len(_CODEX_DISABLED_MULTI_AGENT_FEATURES)
            or disable_values != list(_CODEX_DISABLED_MULTI_AGENT_FEATURES)
        ):
            return False
        try:
            model_index = argv.index("--model")
        except ValueError:
            return False
        if argv.count("--model") != 1 or model_index + 1 >= len(argv):
            return False
        if argv[model_index + 1] != _CODEX_MODEL:
            return False
        config_values = [
            argv[index + 1]
            for index, value in enumerate(argv[:-1])
            if value == "--config"
        ]
        return (
            argv.count("--config") == 2
            and config_values
            == [
                f'model_provider="{_CODEX_MODEL_PROVIDER}"',
                f'model_reasoning_effort="{_CODEX_REASONING_EFFORT}"',
            ]
        )

    @classmethod
    def _jsonl_policy_event_counts(cls, path: Path) -> tuple[int, int, int]:
        if not path.is_file():
            return (0, 0, 0)
        try:
            lines = path.read_text(encoding="utf-8", errors="strict").splitlines()
        except (OSError, UnicodeDecodeError) as exc:
            raise ProviderEffectUnknownError(
                "codex_jsonl_invalid",
                "Codex Exec JSONL could not be checked for runtime-policy events.",
            ) from exc
        multi_agent_event_count = 0
        model_reroute_event_count = 0
        runtime_error_event_count = 0
        for line in lines:
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ProviderEffectUnknownError(
                    "codex_jsonl_invalid",
                    "Codex Exec JSONL could not be checked for runtime-policy events.",
                ) from exc
            if not isinstance(payload, dict):
                raise ProviderEffectUnknownError(
                    "codex_jsonl_invalid",
                    "Codex Exec JSONL events must be objects.",
                )
            if cls._contains_multi_agent_event(payload):
                multi_agent_event_count += 1
            if cls._is_model_reroute_event(payload):
                model_reroute_event_count += 1
            if cls._is_runtime_error_event(payload):
                runtime_error_event_count += 1
        return (
            multi_agent_event_count,
            model_reroute_event_count,
            runtime_error_event_count,
        )

    @staticmethod
    def _is_model_reroute_event(payload: dict[str, object]) -> bool:
        """Match only stable structured Codex reroute envelopes, never text."""

        if payload.get("method") == "model/rerouted":
            return True
        if payload.get("type") == "model_reroute":
            return True
        nested = payload.get("payload")
        return (
            payload.get("type") == "event_msg"
            and isinstance(nested, dict)
            and nested.get("type") == "model_reroute"
        )

    @staticmethod
    def _is_runtime_error_event(payload: dict[str, object]) -> bool:
        """Conservatively cover Codex Exec 0.144.1's lossy reroute projection.

        That release converts the structured app-server ``model/rerouted``
        notification into a generic completed ``error`` item. Its human message
        is the only remaining discriminator, so every such item is forbidden
        instead of treating mutable message text as model evidence.
        """

        item = payload.get("item")
        return (
            payload.get("type") == "item.completed"
            and isinstance(item, dict)
            and item.get("type") == "error"
        )

    @staticmethod
    def _runtime_policy_failure_detail(
        *,
        multi_agent_event_count: object,
        model_reroute_event_count: object,
        runtime_error_event_count: object,
    ) -> str | None:
        counts = (
            multi_agent_event_count,
            model_reroute_event_count,
            runtime_error_event_count,
        )
        if any(
            isinstance(count, bool) or not isinstance(count, int) or count < 0
            for count in counts
        ):
            return None
        if model_reroute_event_count:
            return "codex_exec_model_reroute_forbidden"
        if multi_agent_event_count:
            return "codex_exec_multi_agent_event_forbidden"
        if runtime_error_event_count:
            return "codex_exec_runtime_error_event_forbidden"
        return None

    @classmethod
    def _contains_multi_agent_event(cls, value: object) -> bool:
        if isinstance(value, dict):
            for key, item in value.items():
                if (
                    key in {"type", "kind", "name", "tool", "tool_name", "action"}
                    and isinstance(item, str)
                    and item in _MULTI_AGENT_EVENT_NAMES
                ):
                    return True
                if key in _MULTI_AGENT_IDENTITY_KEYS and item not in (None, ""):
                    return True
                if (
                    key in {"session_source", "thread_source"}
                    and item == "subagent"
                ):
                    return True
                if cls._contains_multi_agent_event(item):
                    return True
            return False
        if isinstance(value, list):
            return any(cls._contains_multi_agent_event(item) for item in value)
        return False

    @staticmethod
    def _resolve_executable(executable: str) -> str:
        if executable != "codex":
            return executable
        candidates = ("codex.cmd", "codex.exe") if os.name == "nt" else ("codex",)
        for candidate in candidates:
            resolved = shutil.which(candidate)
            if resolved:
                return resolved
        return candidates[0]

    @staticmethod
    def _collect_artifacts(output_directory: Path) -> tuple[OutputArtifact, ...]:
        names = {
            "codex_jsonl": (
                output_directory / "codex-exec.jsonl",
                "application/x-ndjson",
                "utf-8",
            ),
            "stderr": (output_directory / "stderr.log", "text/plain", "utf-8"),
            "final_message": (
                output_directory / "final-message.txt",
                "text/plain",
                "utf-8",
            ),
            "process_record": (
                output_directory / "process.json",
                "application/json",
                "utf-8",
            ),
        }
        artifacts: list[OutputArtifact] = []
        for name, (path, media_type, encoding) in names.items():
            if path.is_file():
                CodexExecProvider._validate_artifact_payload(
                    path,
                    media_type=media_type,
                )
                artifacts.append(
                    OutputArtifact(
                        name=name,
                        path=str(path.resolve()),
                        sha256=sha256_file(path),
                        size_bytes=path.stat().st_size,
                        media_type=media_type,
                        encoding=encoding,
                    )
                )
        return tuple(artifacts)

    @staticmethod
    def _validate_artifact_payload(path: Path, *, media_type: str) -> None:
        try:
            text = path.read_text(encoding="utf-8", errors="strict")
        except (OSError, UnicodeError) as exc:
            raise ProviderEffectUnknownError(
                "codex_artifact_encoding_invalid",
                "A Codex output artifact is not valid UTF-8.",
            ) from exc
        try:
            if media_type == "application/json":
                if not isinstance(json.loads(text), dict):
                    raise ValueError("JSON artifact must be one object")
            elif media_type == "application/x-ndjson":
                for line in text.splitlines():
                    if not line or not isinstance(json.loads(line), dict):
                        raise ValueError("JSONL rows must be objects")
        except (json.JSONDecodeError, ValueError) as exc:
            raise ProviderEffectUnknownError(
                "codex_artifact_shape_invalid",
                "A structured Codex output artifact has invalid shape.",
            ) from exc

    @staticmethod
    def _provider_ref(attempt_id: str) -> str:
        return f"codex-exec:{attempt_id}"

    @staticmethod
    def _read_json(path: Path) -> dict[str, object]:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ProviderEffectUnknownError(
                "codex_metadata_unreadable",
                "Codex Exec metadata is unreadable.",
            ) from exc
        if not isinstance(payload, dict):
            raise ProviderEffectUnknownError(
                "codex_metadata_invalid",
                "Codex Exec metadata is invalid.",
            )
        return payload

    @staticmethod
    def _write_json_atomic(path: Path, payload: Mapping[str, object]) -> None:
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_bytes(canonical_json_bytes(payload))
        temporary.replace(path)
