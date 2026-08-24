"""Detached durable worker which owns one Codex App Server Attempt."""

from __future__ import annotations

import argparse
import base64
import ctypes
import json
import math
import os
import queue
import signal
import stat
import subprocess
import threading
from pathlib import Path
from typing import Mapping

from .durable_supervisor import (
    collect_complete_artifacts,
    process_identity,
    read_json_object,
    require_no_link_components,
    write_json_atomic,
    write_json_once,
)
from .models import (
    ProviderExecutionSpec,
    ProviderObservation,
    ProviderState,
    canonical_json_bytes,
    sha256_bytes,
    sha256_file,
    staged_attachment_path,
)


_PERMISSION_ID = "wc_formal_attempt"


class _RpcFailure(RuntimeError):
    pass


class _TopLevelFacts:
    def __init__(self) -> None:
        self.thread_id: str | None = None
        self.turn_id: str | None = None
        self.turn_status: str | None = None
        self.failure_detail: str | None = None
        self.final_messages: list[str] = []
        self.multi_agent_events = 0

    def observe(self, message: Mapping[str, object]) -> None:
        method = message.get("method")
        if not isinstance(method, str):
            return
        params = message.get("params")
        if not isinstance(params, dict):
            params = {}
        if method == "model/rerouted":
            self.failure_detail = "codex_model_reroute_forbidden"
            return
        if method == "thread/settings/updated":
            settings = params.get("threadSettings")
            if isinstance(settings, dict):
                model = settings.get("model")
                provider = settings.get("modelProvider")
                effort = settings.get("reasoningEffort")
                if (
                    (model is not None and model != "gpt-5.6-sol")
                    or (provider is not None and provider != "openai")
                    or (effort is not None and effort != "ultra")
                ):
                    self.failure_detail = "codex_model_reroute_forbidden"
            return
        if method == "error":
            self.failure_detail = "codex_top_level_error"
            return
        if method == "turn/started":
            thread_id = params.get("threadId")
            turn = params.get("turn")
            turn_id = turn.get("id") if isinstance(turn, dict) else params.get("turnId")
            if isinstance(thread_id, str):
                self.thread_id = thread_id
            if isinstance(turn_id, str):
                self.turn_id = turn_id
            return
        if method == "turn/completed":
            thread_id = params.get("threadId")
            turn = params.get("turn")
            if isinstance(thread_id, str):
                self.thread_id = thread_id
            if isinstance(turn, dict):
                turn_id = turn.get("id")
                status = turn.get("status")
                if isinstance(turn_id, str):
                    self.turn_id = turn_id
                if isinstance(status, str):
                    self.turn_status = status
            return
        if method == "item/completed":
            item = params.get("item")
            if not isinstance(item, dict):
                return
            if item.get("type") == "collabAgentToolCall":
                self.multi_agent_events += 1
            if item.get("type") == "agentMessage" and isinstance(item.get("text"), str):
                phase = item.get("phase")
                if phase in {None, "final_answer"}:
                    self.final_messages.append(str(item["text"]))


class _AppServer:
    def __init__(
        self,
        *,
        argv: list[str],
        cwd: str,
        output_root: Path,
        polling_cadence_seconds: float,
        state_directory: Path,
        launch_binding_sha256: str,
        attempt_id: str,
    ) -> None:
        self.output_root = output_root
        self.polling_cadence_seconds = polling_cadence_seconds
        self.state_directory = state_directory
        self.launch_binding_sha256 = launch_binding_sha256
        self.attempt_id = attempt_id
        self.messages: queue.Queue[dict[str, object] | None] = queue.Queue()
        self.stdin_lock = threading.Lock()
        self.facts = _TopLevelFacts()
        self.next_request_id = 1
        self.force_requested = threading.Event()
        self.cancel_requested = threading.Event()
        self.stop_controls = threading.Event()
        self.job_handle = None
        self.events_handle = None
        self.stderr_handle = None
        kwargs: dict[str, object] = {
            "args": argv,
            "cwd": cwd,
            "env": dict(os.environ),
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "shell": False,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200
            )
        else:
            kwargs["start_new_session"] = True
        self.process = subprocess.Popen(**kwargs)
        try:
            if os.name == "nt":
                self.job_handle = self._assign_windows_job()
            app_identity = process_identity(int(self.process.pid))
            if app_identity is None:
                raise _RpcFailure("App Server process identity is unavailable")
            write_json_once(
                state_directory / "app-server-owner.json",
                {
                    "schema": "wc.codex_attempt_app_server_owner.v1",
                    "attempt_id": attempt_id,
                    "launch_binding_sha256": launch_binding_sha256,
                    "process_identity": app_identity,
                },
            )
            self.events_handle = (output_root / "app-server-events.jsonl").open("xb")
            self.stderr_handle = (output_root / "app-server-stderr.log").open("xb")
            self.stdout_thread = threading.Thread(target=self._read_stdout, daemon=True)
            self.stderr_thread = threading.Thread(target=self._read_stderr, daemon=True)
            self.control_thread = threading.Thread(
                target=self._monitor_controls, daemon=True
            )
            self.stdout_thread.start()
            self.stderr_thread.start()
            self.control_thread.start()
        except BaseException:
            self._abort_initialization()
            raise

    def _abort_initialization(self) -> None:
        try:
            if self.process.poll() is None:
                if os.name == "nt" and self.job_handle is None:
                    self.process.kill()
                else:
                    self.force_tree()
            self.process.wait()
        finally:
            for handle_name in ("events_handle", "stderr_handle"):
                handle = getattr(self, handle_name, None)
                if handle is not None:
                    handle.close()
            for stream_name in ("stdin", "stdout", "stderr"):
                stream = getattr(self.process, stream_name, None)
                if stream is not None:
                    stream.close()
            if self.job_handle is not None:
                ctypes.windll.kernel32.CloseHandle(self.job_handle)
                self.job_handle = None

    def _assign_windows_job(self):
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel32.SetInformationJobObject.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        name = "wc-rh-attempt-" + self.launch_binding_sha256
        job = kernel32.CreateJobObjectW(None, name)
        if not job:
            raise _RpcFailure("Could not create the exact App Server Job Object")

        class _BasicLimitInformation(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32),
            ]

        class _IoCounters(ctypes.Structure):
            _fields_ = [(f"value{index}", ctypes.c_ulonglong) for index in range(6)]

        class _ExtendedLimitInformation(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BasicLimitInformation),
                ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        information = _ExtendedLimitInformation()
        information.BasicLimitInformation.LimitFlags = 0x00002000
        if not kernel32.SetInformationJobObject(
            job,
            9,
            ctypes.byref(information),
            ctypes.sizeof(information),
        ) or not kernel32.AssignProcessToJobObject(
            job, ctypes.c_void_p(int(self.process._handle))
        ):
            kernel32.CloseHandle(job)
            raise _RpcFailure("Could not bind App Server to its exact Job Object")
        return job

    def _read_stdout(self) -> None:
        assert self.process.stdout is not None
        assert self.events_handle is not None
        try:
            for line in iter(self.process.stdout.readline, b""):
                self.events_handle.write(line)
                self.events_handle.flush()
                try:
                    decoded = json.loads(line.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self.messages.put(
                        {
                            "method": "error",
                            "params": {"source": "invalid_app_server_envelope"},
                        }
                    )
                    continue
                if isinstance(decoded, dict):
                    self.messages.put(decoded)
                else:
                    self.messages.put(
                        {
                            "method": "error",
                            "params": {"source": "non_object_app_server_envelope"},
                        }
                    )
        finally:
            self.messages.put(None)

    def _read_stderr(self) -> None:
        assert self.process.stderr is not None
        assert self.stderr_handle is not None
        for chunk in iter(lambda: self.process.stderr.read(1024 * 1024), b""):
            self.stderr_handle.write(chunk)
            self.stderr_handle.flush()

    def _send(self, payload: Mapping[str, object]) -> None:
        encoded = canonical_json_bytes(payload) + b"\n"
        with self.stdin_lock:
            if self.process.stdin is None:
                raise _RpcFailure("App Server stdin is unavailable")
            self.process.stdin.write(encoded)
            self.process.stdin.flush()

    def request(self, method: str, params: Mapping[str, object]) -> object:
        request_id = f"attempt-{self.next_request_id}"
        self.next_request_id += 1
        self._send(
            {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        )
        while True:
            message = self.messages.get()
            if message is None:
                raise _RpcFailure("App Server exited before replying")
            self._observe(message)
            if message.get("id") != request_id:
                continue
            if "error" in message:
                self.facts.failure_detail = "codex_top_level_error"
                raise _RpcFailure(f"App Server {method} returned a top-level error")
            return message.get("result")

    def _observe(self, message: dict[str, object]) -> None:
        self.facts.observe(message)
        if "id" in message and isinstance(message.get("method"), str):
            self._send(
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "error": {
                        "code": -32601,
                        "message": "Interactive server requests are unavailable for this Attempt.",
                    },
                }
            )

    def wait_for_terminal(self) -> None:
        while self.facts.turn_status is None:
            message = self.messages.get()
            if message is None:
                return
            self._observe(message)

    def _control_payload(self, action: str) -> dict[str, object] | None:
        path = self.state_directory / f"{action}.request.json"
        if not path.exists():
            return None
        payload = read_json_object(path)
        expected = {
            "schema": "wc.codex_attempt_control.v1",
            "attempt_id": self.attempt_id,
            "launch_binding_sha256": self.launch_binding_sha256,
            "action": action,
        }
        if any(payload.get(key) != value for key, value in expected.items()):
            raise _RpcFailure("Attempt control request has an invalid binding")
        return payload

    def _monitor_controls(self) -> None:
        cancel_sent = False
        while not self.stop_controls.wait(self.polling_cadence_seconds):
            try:
                if self._control_payload("force_stop") is not None:
                    self.force_requested.set()
                    self.force_tree()
                    return
                if self._control_payload("cancel") is not None:
                    self.cancel_requested.set()
                    if (
                        not cancel_sent
                        and self.facts.thread_id is not None
                        and self.facts.turn_id is not None
                        and self.process.poll() is None
                    ):
                        self._send(
                            {
                                "jsonrpc": "2.0",
                                "id": "attempt-cancel",
                                "method": "turn/interrupt",
                                "params": {
                                    "threadId": self.facts.thread_id,
                                    "turnId": self.facts.turn_id,
                                },
                            }
                        )
                        cancel_sent = True
            except BaseException:
                self.force_requested.set()
                self.force_tree()
                return

    def force_tree(self) -> None:
        if self.process.poll() is not None:
            return
        if os.name == "nt":
            if self.job_handle is None or not ctypes.windll.kernel32.TerminateJobObject(
                self.job_handle, 0xC000013A
            ):
                raise _RpcFailure("Exact App Server Job Object termination failed")
        else:
            os.killpg(int(self.process.pid), signal.SIGKILL)

    def close_after_terminal(self) -> int:
        self.stop_controls.set()
        if self.process.poll() is None:
            if self.process.stdin is not None:
                with self.stdin_lock:
                    self.process.stdin.close()
            self.process.terminate()
        exit_code = int(self.process.wait())
        self.stdout_thread.join()
        self.stderr_thread.join()
        self.control_thread.join()
        assert self.events_handle is not None
        assert self.stderr_handle is not None
        self.events_handle.close()
        self.stderr_handle.close()
        if self.job_handle is not None:
            ctypes.windll.kernel32.CloseHandle(self.job_handle)
        return exit_code

    def close_after_exit(self) -> int:
        self.stop_controls.set()
        exit_code = int(self.process.wait())
        self.stdout_thread.join()
        self.stderr_thread.join()
        self.control_thread.join()
        assert self.events_handle is not None
        assert self.stderr_handle is not None
        self.events_handle.close()
        self.stderr_handle.close()
        if self.job_handle is not None:
            ctypes.windll.kernel32.CloseHandle(self.job_handle)
        return exit_code


def _result_object(value: object, key: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise _RpcFailure(f"App Server {key} response is not an object")
    nested = value.get(key)
    if isinstance(nested, dict):
        return nested
    return value


def _verify_staged_inputs(spec: ProviderExecutionSpec) -> None:
    root = Path(spec.input_staging_root)
    require_no_link_components(root, "worker_input_staging_root")
    details = root.lstat()
    if not stat.S_ISDIR(details.st_mode):
        raise _RpcFailure("Worker input staging root is not a directory")
    expected = {str(Path(spec.bootstrap_manifest_path).absolute()).casefold()}
    manifest = Path(spec.bootstrap_manifest_path)
    manifest_details = manifest.lstat()
    if (
        not stat.S_ISREG(manifest_details.st_mode)
        or manifest_details.st_nlink != 1
        or sha256_file(manifest) != spec.bootstrap_manifest_sha256
    ):
        raise _RpcFailure("Worker bootstrap manifest custody drifted")
    for item in spec.staged_attachments:
        path = Path(staged_attachment_path(str(root), item.logical_name))
        require_no_link_components(path, "worker_staged_attachment")
        item_details = path.lstat()
        if (
            path != Path(item.staged_path)
            or not stat.S_ISREG(item_details.st_mode)
            or item_details.st_nlink != 1
            or item_details.st_size != item.byte_length
            or sha256_file(path) != item.sha256
        ):
            raise _RpcFailure("Worker staged attachment custody drifted")
        expected.add(str(path.absolute()).casefold())
    actual: set[str] = set()
    for directory, directories, files in os.walk(root, followlinks=False):
        for name in directories:
            path = Path(directory) / name
            require_no_link_components(path, "worker_staged_directory")
            if not stat.S_ISDIR(path.lstat().st_mode):
                raise _RpcFailure("Worker staged directory custody drifted")
        for name in files:
            actual.add(str((Path(directory) / name).absolute()).casefold())
    if actual != expected:
        raise _RpcFailure("Worker staged input inventory drifted")


def _terminal_observation(
    *,
    app_server: _AppServer,
    provider_ref: str,
    exit_code: int,
    output_root: Path,
    scratch_root: Path,
) -> ProviderObservation:
    status = app_server.facts.turn_status
    detail = app_server.facts.failure_detail
    if app_server.force_requested.is_set():
        state = ProviderState.FORCE_STOPPED
        detail = "codex_force_stopped"
    elif app_server.cancel_requested.is_set() and status in {None, "interrupted"}:
        state = ProviderState.CANCELLED
        detail = "codex_cancelled"
    elif detail is not None:
        state = ProviderState.FAILED
    elif status == "completed":
        state = ProviderState.SUCCEEDED
        detail = "codex_succeeded"
    elif status == "failed":
        state = ProviderState.FAILED
        detail = "codex_turn_failed"
    elif status == "interrupted":
        state = ProviderState.FAILED
        detail = "codex_unrequested_interruption"
    elif exit_code != 0:
        state = ProviderState.FAILED
        detail = "codex_app_server_nonzero_exit"
    else:
        state = ProviderState.FAILED
        detail = "codex_app_server_exit_without_turn_terminal"
    if app_server.facts.final_messages:
        final_path = output_root / "provider-final-message.txt"
        if final_path.exists():
            raise _RpcFailure("Provider final-message path was unexpectedly occupied")
        final_path.write_text(app_server.facts.final_messages[-1], encoding="utf-8")
    artifacts = collect_complete_artifacts(output_root, scratch_root)
    return ProviderObservation(
        provider_id="codex_exec",
        provider_ref=provider_ref,
        state=state,
        detail_code=str(detail),
        exit_code=exit_code,
        artifacts=artifacts,
        resource_facts={
            "exit_code": exit_code,
            "artifact_count": len(artifacts),
            "output_bytes": sum(item.size_bytes for item in artifacts),
            "multi_agent_events": app_server.facts.multi_agent_events,
        },
    )


def _write_failed_completion(
    *,
    state_directory: Path,
    attempt_id: str,
    launch_sha256: str,
    spec: ProviderExecutionSpec,
    provider_ref: str,
    detail_code: str,
    exit_code: int | None,
    output_root: Path,
    scratch_root: Path,
    multi_agent_events: int = 0,
) -> None:
    artifacts = collect_complete_artifacts(output_root, scratch_root)
    observation = ProviderObservation(
        provider_id="codex_exec",
        provider_ref=provider_ref,
        state=ProviderState.FAILED,
        detail_code=detail_code,
        exit_code=exit_code,
        artifacts=artifacts,
        resource_facts={
            "exit_code": exit_code,
            "artifact_count": len(artifacts),
            "output_bytes": sum(item.size_bytes for item in artifacts),
            "multi_agent_events": multi_agent_events,
        },
    )
    write_json_once(
        state_directory / "completion.json",
        {
            "schema": "wc.codex_attempt_completion.v3",
            "attempt_id": attempt_id,
            "execution_spec_sha256": spec.digest,
            "launch_binding_sha256": launch_sha256,
            "observation": observation.as_dict(),
        },
    )


def run_worker(state_directory: Path) -> None:
    require_no_link_components(state_directory, "worker_state_directory")
    request_path = state_directory / "worker-request.json"
    launch_path = state_directory / "launch.json"
    request = read_json_object(request_path)
    launch = read_json_object(launch_path)
    launch_sha256 = sha256_bytes(canonical_json_bytes(launch))
    if (
        request.get("schema") != "wc.codex_attempt_worker_request.v1"
        or launch.get("schema") != "wc.codex_attempt_launch.v3"
        or launch.get("worker_request_sha256") != sha256_file(request_path)
        or request.get("attempt_id") != launch.get("attempt_id")
        or request.get("session_id") != launch.get("session_id")
        or request.get("provider_ref") != launch.get("provider_ref")
        or request.get("execution_spec_sha256")
        != launch.get("execution_spec_sha256")
    ):
        raise _RpcFailure("Worker request does not match its immutable launch binding")
    attempt_id = str(request["attempt_id"])
    identity = process_identity(os.getpid())
    if identity is None:
        raise _RpcFailure("Worker cannot establish its process-birth identity")
    if os.name != "nt" and identity.get("process_group") != os.getpid():
        raise _RpcFailure("Worker does not own its exact POSIX process group")
    write_json_once(
        state_directory / "worker-owner.json",
        {
            "schema": "wc.codex_attempt_worker_owner.v1",
            "attempt_id": attempt_id,
            "launch_binding_sha256": launch_sha256,
            "process_identity": identity,
        },
    )
    spec_raw = request.get("execution_spec")
    if not isinstance(spec_raw, dict):
        raise _RpcFailure("Worker execution specification is absent")
    spec = ProviderExecutionSpec.from_dict(spec_raw)
    if spec.digest != request.get("execution_spec_sha256"):
        raise _RpcFailure("Worker execution specification digest drifted")
    _verify_staged_inputs(spec)
    try:
        bootstrap = base64.b64decode(str(request["bootstrap_base64"]), validate=True)
    except (ValueError, KeyError) as exc:
        raise _RpcFailure("Worker bootstrap is invalid") from exc
    if sha256_bytes(bootstrap) != request.get("bootstrap_sha256"):
        raise _RpcFailure("Worker bootstrap digest drifted")
    argv = request.get("app_server_argv")
    thread_params = request.get("thread_start_params")
    cadence = request.get("polling_cadence_seconds")
    if (
        not isinstance(argv, list)
        or not argv
        or any(not isinstance(item, str) for item in argv)
        or not isinstance(thread_params, dict)
        or not isinstance(cadence, (int, float))
        or isinstance(cadence, bool)
        or not math.isfinite(float(cadence))
        or cadence <= 0
    ):
        raise _RpcFailure("Worker operational request is invalid")
    output_root = Path(spec.output_directory)
    scratch_root = Path(spec.scratch_directory)
    try:
        app_server = _AppServer(
            argv=list(argv),
            cwd=spec.scratch_directory,
            output_root=output_root,
            polling_cadence_seconds=float(cadence),
            state_directory=state_directory,
            launch_binding_sha256=launch_sha256,
            attempt_id=attempt_id,
        )
    except BaseException as exc:
        try:
            _write_failed_completion(
                state_directory=state_directory,
                attempt_id=attempt_id,
                launch_sha256=launch_sha256,
                spec=spec,
                provider_ref=str(request["provider_ref"]),
                detail_code="codex_app_server_start_failed",
                exit_code=None,
                output_root=output_root,
                scratch_root=scratch_root,
            )
        except BaseException:
            write_json_atomic(
                state_directory / "worker-error.json",
                {
                    "schema": "wc.codex_attempt_worker_error.v1",
                    "attempt_id": attempt_id,
                    "launch_binding_sha256": launch_sha256,
                    "error_type": type(exc).__name__,
                },
            )
            raise
        return
    try:
        app_server.request(
            "initialize",
            {
                "clientInfo": {
                    "name": "wc-formal-attempt-worker",
                    "title": "Workstation Formal Attempt Worker",
                    "version": "1.0.0",
                },
                "capabilities": {"experimentalApi": True},
            },
        )
        started = _result_object(
            app_server.request("thread/start", thread_params), "thread"
        )
        thread_id = started.get("id")
        if not isinstance(thread_id, str):
            raise _RpcFailure("thread/start returned no exact thread identity")
        app_server.facts.thread_id = thread_id
        prompt = bootstrap.decode("utf-8", errors="strict")
        turn = _result_object(
            app_server.request(
                "turn/start",
                {
                    "threadId": thread_id,
                    "cwd": spec.scratch_directory,
                    "approvalPolicy": "never",
                    "effort": "ultra",
                    "model": "gpt-5.6-sol",
                    "permissions": _PERMISSION_ID,
                    "runtimeWorkspaceRoots": list(
                        thread_params["runtimeWorkspaceRoots"]
                    ),
                    "environments": list(thread_params["environments"]),
                    "input": [
                        {"type": "text", "text": prompt, "text_elements": []}
                    ],
                },
            ),
            "turn",
        )
        turn_id = turn.get("id")
        if not isinstance(turn_id, str):
            raise _RpcFailure("turn/start returned no exact turn identity")
        app_server.facts.turn_id = turn_id
        app_server.wait_for_terminal()
        if app_server.process.poll() is None:
            exit_code = app_server.close_after_terminal()
        else:
            exit_code = app_server.close_after_exit()
        observation = _terminal_observation(
            app_server=app_server,
            provider_ref=str(request["provider_ref"]),
            exit_code=exit_code,
            output_root=output_root,
            scratch_root=scratch_root,
        )
        completion = {
            "schema": "wc.codex_attempt_completion.v3",
            "attempt_id": attempt_id,
            "execution_spec_sha256": spec.digest,
            "launch_binding_sha256": launch_sha256,
            "observation": observation.as_dict(),
        }
        write_json_once(state_directory / "completion.json", completion)
    except BaseException as exc:
        try:
            app_server.force_tree()
            exit_code = app_server.close_after_exit()
        except BaseException:
            write_json_atomic(
                state_directory / "worker-error.json",
                {
                    "schema": "wc.codex_attempt_worker_error.v1",
                    "attempt_id": attempt_id,
                    "launch_binding_sha256": launch_sha256,
                    "error_type": type(exc).__name__,
                },
            )
            raise
        try:
            _write_failed_completion(
                state_directory=state_directory,
                attempt_id=attempt_id,
                launch_sha256=launch_sha256,
                spec=spec,
                provider_ref=str(request["provider_ref"]),
                detail_code=(
                    app_server.facts.failure_detail
                    or "codex_app_server_protocol_failure"
                ),
                exit_code=exit_code,
                output_root=output_root,
                scratch_root=scratch_root,
                multi_agent_events=app_server.facts.multi_agent_events,
            )
        except BaseException:
            write_json_atomic(
                state_directory / "worker-error.json",
                {
                    "schema": "wc.codex_attempt_worker_error.v1",
                    "attempt_id": attempt_id,
                    "launch_binding_sha256": launch_sha256,
                    "error_type": type(exc).__name__,
                },
            )
            raise


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--state-directory", required=True)
    arguments = parser.parse_args()
    run_worker(Path(arguments.state_directory).absolute())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
