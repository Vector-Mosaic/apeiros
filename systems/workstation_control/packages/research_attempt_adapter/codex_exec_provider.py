"""Noninteractive, read-only Codex Exec provider.

The provider never automates Codex Desktop and never enables the dangerous
approval/sandbox bypass. Prompt bytes are read from the frozen prompt file and
sent on stdin; they are not copied into provider metadata.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
from pathlib import Path
from typing import Mapping

from .errors import ProviderEffectUnknownError, ProviderRejectedError
from .models import (
    OutputArtifact,
    AttemptIntent,
    EnforcementLevel,
    ProviderObservation,
    ProviderState,
    ResourceEnforcementReport,
    SandboxPolicy,
    canonical_json_bytes,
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
        self.executable = executable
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
        final_message = str(Path(request.output_directory) / "final-message.txt")
        return [
            self.executable,
            "exec",
            "-",
            "--json",
            "--ephemeral",
            "--model",
            request.intent.model_profile,
            "--profile",
            request.intent.provider_profile,
            "--sandbox",
            request.intent.sandbox_policy.value,
            "--output-last-message",
            final_message,
            "-C",
            request.intent.working_directory,
        ]

    def enforcement_report(self, intent: AttemptIntent) -> ResourceEnforcementReport:
        return ResourceEnforcementReport(
            provider_id=self.provider_id,
            provider_profile=intent.provider_profile,
            vcpu=EnforcementLevel.UNSUPPORTED,
            memory_mb=EnforcementLevel.UNSUPPORTED,
            disk_mb=EnforcementLevel.UNSUPPORTED,
            timeout_seconds=EnforcementLevel.BEST_EFFORT,
            max_output_bytes=EnforcementLevel.BEST_EFFORT,
            tool_policy=EnforcementLevel.UNSUPPORTED,
            network_policy=EnforcementLevel.UNSUPPORTED,
            sandbox_policy=intent.sandbox_policy,
            sandbox_enforced=intent.sandbox_policy is SandboxPolicy.READ_ONLY,
        )

    def launch(self, request: LaunchRequest) -> ProviderObservation:
        output_directory = Path(request.output_directory)
        process_path = output_directory / "process.json"
        if process_path.exists():
            metadata = self._read_json(process_path)
            self._validate_process_metadata(metadata, request.attempt_id, request.binding_digest)
            return self.reconcile(
                ProviderRequest(
                    attempt_id=request.attempt_id,
                    provider_ref=self._provider_ref(request.attempt_id),
                    binding_digest=request.binding_digest,
                    output_directory=request.output_directory,
                )
            )
        output_directory.mkdir(parents=True, exist_ok=True)
        existing = [path for path in output_directory.iterdir() if path.name != process_path.name]
        if existing:
            raise ProviderRejectedError(
                "codex_output_not_empty",
                "The exact Attempt output directory is not empty.",
            )
        prompt_path = Path(request.intent.prompt_path)
        if not prompt_path.is_file() or sha256_file(prompt_path) != request.intent.prompt_digest:
            raise ProviderRejectedError(
                "codex_prompt_mismatch",
                "The frozen prompt is unavailable or does not match its digest.",
            )
        prompt_bytes = prompt_path.read_bytes()
        argv = self.build_argv(request)
        enforcement = self.enforcement_report(request.intent)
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
                cwd=request.intent.working_directory,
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
                    "schema": "wc.research_attempt_codex_process.v1",
                    "attempt_id": request.attempt_id,
                    "binding_digest": request.binding_digest,
                    "provider_ref": provider_ref,
                    "pid": process.pid,
                    "cwd": request.intent.working_directory,
                    "output_directory": request.output_directory,
                    "argv": argv,
                    "provider_profile": request.intent.provider_profile,
                    "model_profile": request.intent.model_profile,
                    "resource_request": request.intent.resource_request.as_dict(),
                    "resource_enforcement": enforcement.as_dict(),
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
            if launch_request.binding_digest != request.binding_digest:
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
        self._validate_process_metadata(metadata, request.attempt_id, request.binding_digest)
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
                timeout=request.intent.resource_request.timeout_seconds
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
        completion_path = Path(request.output_directory) / "completion.json"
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
        artifacts = self._collect_artifacts(Path(request.output_directory))
        if (
            state is ProviderState.SUCCEEDED
            and sum(artifact.size_bytes for artifact in artifacts)
            > request.intent.resource_request.max_output_bytes
        ):
            state = ProviderState.FAILED
            detail_code = "codex_exec_output_limit_exceeded"
        self._write_json_atomic(
            completion_path,
            {
                "schema": "wc.research_attempt_codex_completion.v1",
                "attempt_id": attempt_id,
                "binding_digest": request.binding_digest,
                "provider_ref": self._provider_ref(attempt_id),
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
            payload.get("schema") != "wc.research_attempt_codex_completion.v1"
            or payload.get("attempt_id") != request.attempt_id
            or payload.get("binding_digest") != request.binding_digest
        ):
            raise ProviderEffectUnknownError(
                "codex_completion_conflict",
                "Codex Exec completion metadata conflicts with the Attempt.",
            )
        try:
            artifacts = tuple(OutputArtifact(**item) for item in payload["artifacts"])
            state = ProviderState(payload["state"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderEffectUnknownError(
                "codex_completion_invalid",
                "Codex Exec completion metadata is invalid.",
            ) from exc
        return ProviderObservation(
            provider_id=self.provider_id,
            provider_ref=payload["provider_ref"],
            state=state,
            detail_code=payload["detail_code"],
            exit_code=payload.get("exit_code"),
            artifacts=artifacts,
        )

    def _validate_process_metadata(
        self,
        payload: Mapping[str, object],
        attempt_id: str,
        binding_digest: str,
    ) -> None:
        if (
            payload.get("schema") != "wc.research_attempt_codex_process.v1"
            or payload.get("attempt_id") != attempt_id
            or payload.get("binding_digest") != binding_digest
        ):
            raise ProviderEffectUnknownError(
                "codex_process_conflict",
                "Codex Exec process metadata conflicts with the Attempt.",
            )

    @staticmethod
    def _collect_artifacts(output_directory: Path) -> tuple[OutputArtifact, ...]:
        names = {
            "codex_jsonl": output_directory / "codex-exec.jsonl",
            "stderr": output_directory / "stderr.log",
            "final_message": output_directory / "final-message.txt",
            "process_record": output_directory / "process.json",
        }
        artifacts: list[OutputArtifact] = []
        for name, path in names.items():
            if path.is_file():
                artifacts.append(
                    OutputArtifact(
                        name=name,
                        path=str(path.resolve()),
                        sha256=sha256_file(path),
                        size_bytes=path.stat().st_size,
                    )
                )
        return tuple(artifacts)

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
