"""Provider-free root/helper reasoning proof through the real formal Attempt worker.

Select the actual qualified CLI, catalog, source identity and a new fixture
parent with RH_FORMAL_NATIVE_CODEX, RH_FORMAL_NATIVE_MODEL_CATALOG,
RH_FORMAL_NATIVE_SOURCE_REF and RH_FORMAL_NATIVE_FIXTURE_ROOT. Run in a private
loopback-only network namespace as the staging build principal. The optional
RH_FORMAL_NATIVE_LEGACY_CODEX exercises rejection of an actual pre-repair binary.
These tests retain their private fixture files for source-bound collection;
they neither select a release nor prove any external account's model access.
Mixed reasoning cases are synthetic qualification inputs. The selected live
policy remains Ultra for both roots and helpers.
"""

from __future__ import annotations

import http.server
import json
import os
import socket
import subprocess
import tempfile
import threading
import unittest
import uuid
from pathlib import Path

from systems.workstation_control.packages.research_attempt_adapter import (
    CodexExecProvider,
    CodexReleaseModelBinding,
    NetworkPolicy,
    ProviderExecutionSpec,
    ProviderRequest,
    ProviderRejectedError,
    ProviderState,
    ResourceRequest,
    SandboxPolicy,
    canonical_json_bytes,
    sha256_bytes,
)
from systems.workstation_control.packages.research_attempt_adapter.provider import LaunchRequest


ASSETS = Path(__file__).resolve().parents[3] / "services/rh-mission-host/assets"
LEGACY_MODEL = "gpt-6-astra"
ROOT_MARKER = "FORMAL_REASONING_FIXTURE_ROOT"
CHILD_MARKER = "FORMAL_REASONING_FIXTURE_CHILD"
CHILD_FINAL = "FORMAL_REASONING_CHILD_COMPLETE"
NATIVE_DELEGATION_TOOLS = frozenset({"spawn_agent", "send_message", "followup_task",
    "wait_agent", "interrupt_agent", "list_agents", "send_input", "resume_agent", "close_agent"})


def _final(actor: str) -> dict[str, object]:
    return {"type": "response.output_item.done", "item": {
        "type": "message", "id": "formal-fixture-" + actor + "-final", "role": "assistant",
        "content": [{"type": "output_text", "text": CHILD_FINAL if actor == "child"
                     else "FORMAL_ULTRA_FIXTURE_COMPLETE"}],
    }}


def _call(call_id: str, name: str, arguments: dict[str, object], namespace: str | None = None):
    item = {"type": "function_call", "call_id": call_id, "name": name,
            "arguments": json.dumps(arguments)}
    if namespace is not None:
        item["namespace"] = namespace
    return {"type": "response.output_item.done", "item": item}


def _output(body, call_id):
    for item in body.get("input", []):
        if item.get("type") == "function_call_output" and item.get("call_id") == call_id:
            output = item.get("output")
            if isinstance(output, str):
                try:
                    return json.loads(output)
                except ValueError:
                    return output
            return output
    return None


def _offered_functions(body):
    """Read actual standard/Responses-Lite offers without inventing a namespace."""
    tools = body.get("tools") or []
    if not isinstance(tools, list):
        raise ValueError("Native tool offer is not a list")
    tools = list(tools)
    for item in body.get("input", []):
        if item.get("type") == "additional_tools":
            additional = item.get("tools")
            if not isinstance(additional, list):
                raise ValueError("Native additional_tools omitted its tool list")
            tools.extend(additional)
    functions = {}
    names = []
    for tool in tools:
        namespace = tool.get("name") if tool.get("type") == "namespace" else None
        members = tool.get("tools") if tool.get("type") == "namespace" else [tool]
        if not isinstance(members, list) or (namespace is not None and not isinstance(namespace, str)):
            raise ValueError("Malformed native tool namespace")
        for member in members:
            name, kind = member.get("name"), member.get("type")
            names.append({"namespace": namespace, "name": name, "type": kind})
            if len(names) > 256:
                raise ValueError("Unexpected native tool offer size")
            if kind != "function" or name not in ("spawn_agent", "list_agents", "wait_agent"):
                continue
            parameters = member.get("parameters")
            if (not isinstance(parameters, dict) or parameters.get("type") != "object"
                    or not isinstance(parameters.get("properties"), dict)
                    or len(canonical_json_bytes(parameters)) > 64 * 1024):
                raise ValueError("Unsupported native delegation parameter schema")
            key = (namespace, name)
            if key in functions and functions[key] != parameters:
                raise ValueError("Conflicting native delegation offers")
            functions[key] = parameters
    evidence = {"names": names, "delegation_schemas": [
        {"namespace": namespace, "name": name, "parameters": parameters}
        for (namespace, name), parameters in functions.items()]}
    return functions, evidence


class _Loopback(http.server.ThreadingHTTPServer):
    def __init__(self, model: str) -> None:
        super().__init__(("127.0.0.1", 0), _Response)
        self.model = model
        self.requests: list[dict[str, object]] = []
        self.failures: list[str] = []
        self.websocket_attempts = 0
        self.lock = threading.Lock()
        self.root_effort = "ultra"
        self.helper_effort = "ultra"
        self.delegate = False
        self.native_delegation = True
        self.child_override = None
        self.protocol = None
        self.delegation_namespace = None
        self.tool_offers = []
        self.actor_messages = []
        self.child_identity = None
        self.child_completed = False
        self.child_denial = None
        self.last_observation = None
        self.last_observation_kind = None
        self.observation_sequence = 0

    def response(self, body):
        with self.lock:
            # Spawn arguments and descendant messages also contain the child
            # marker in root history. Use the initiating user/native agent
            # message, never retained tool arguments or later notifications.
            actor = None
            for item in body.get("input", []):
                if not ((item.get("type") == "message" and item.get("role") == "user")
                        or item.get("type") == "agent_message"):
                    continue
                parts = [part for part in item.get("content", []) if isinstance(part, dict)]
                text = "\n".join(part.get("text", "") for part in parts)
                # Native V2 preserves the mock's task payload in this opaque
                # field. Match only our exact synthetic marker; do not decrypt
                # arbitrary content or infer identity from retained tool calls.
                opaque_markers = [part.get("encrypted_content") for part in parts
                                  if item.get("type") == "agent_message"
                                  and part.get("type") == "encrypted_content"]
                matches = [label for label, marker in (("root", ROOT_MARKER), ("child", CHILD_MARKER))
                           if marker in text or marker in opaque_markers]
                if matches:
                    if len(matches) != 1:
                        raise ValueError("Ambiguous initiating fixture user message")
                    actor = matches[0]
                    if item.get("type") == "agent_message" and (
                            actor != "child" or item.get("author") != "/root"
                            or item.get("recipient") != "/root/formal_child"):
                        raise ValueError("Native initiating agent message has the wrong lineage")
                    self.actor_messages.append({"sequence": len(self.requests) + 1,
                        "actor": actor, "type": item.get("type"), "role": item.get("role"),
                        "author": item.get("author"), "recipient": item.get("recipient"),
                        "content_types": [part.get("type") for part in parts]})
                    break
            observed = {"actor": actor, "model": body.get("model"),
                        "effort": body.get("reasoning", {}).get("effort")}
            self.requests.append(observed)
            expected = self.root_effort if actor == "root" else self.helper_effort
            if actor is None or observed["model"] != self.model or observed["effort"] != (
                    "xhigh" if expected == "ultra" else expected):
                raise ValueError("Actual request differs from the selected actor/model/reasoning policy")
            if len(self.requests) > 24:
                raise ValueError("Unexpected repeated formal fixture inference")
            functions, offers = _offered_functions(body)
            self.tool_offers.append({"sequence": len(self.requests), "actor": actor, **offers})
            if not self.native_delegation:
                if actor != "root" or any(
                        tool["namespace"] in ("collaboration", "multi_agent_v1")
                        or tool["name"] in NATIVE_DELEGATION_TOOLS for tool in offers["names"]):
                    raise ValueError("Native delegation escaped the absent formal capability grant")
            if actor == "child":
                if self.child_override is not None:
                    raise ValueError("Forbidden helper reasoning reached actual HTTP")
                return _final(actor)
            if not self.delegate:
                return _final(actor)

            spawned = _output(body, "formal-spawn-child")
            if spawned is None:
                spawns = [(namespace, parameters) for (namespace, name), parameters in functions.items()
                          if name == "spawn_agent"]
                if len(spawns) != 1:
                    raise ValueError("Actual native catalog did not expose one unambiguous spawn tool")
                namespace, parameters = spawns[0]
                properties, required = parameters["properties"], parameters.get("required", [])
                if {"task_name", "message"} <= set(required) and "fork_turns" in properties:
                    self.protocol = "v2"
                elif (namespace == "multi_agent_v1" and "message" in required
                      and "fork_context" in properties and "task_name" not in properties):
                    self.protocol = "v1"
                else:
                    raise ValueError("Actual native catalog exposed an unsupported spawn contract")
                self.delegation_namespace = namespace
                arguments = {"message": CHILD_MARKER}
                if self.protocol == "v1":
                    arguments["fork_context"] = False
                else:
                    arguments.update(task_name="formal_child", fork_turns="none")
                if self.child_override is not None:
                    arguments["reasoning_effort"] = self.child_override
                return self.native_call(functions, "formal-spawn-child", "spawn_agent", arguments)
            if self.child_override is not None:
                diagnostic = ("RH required reasoning policy expects " + self.helper_effort
                              + " for native helpers; explicit or role overrides cannot change it")
                if diagnostic not in json.dumps(spawned):
                    raise ValueError("Native helper rejection omitted the exact policy diagnostic")
                self.child_denial = diagnostic
                return _final(actor)
            if not isinstance(spawned, dict):
                raise ValueError("Native spawn did not return an identity")
            self.child_identity = spawned.get("agent_id" if self.protocol == "v1" else "task_name")
            if not isinstance(self.child_identity, str):
                raise ValueError("Native spawn omitted the exact child identity")

            prior = _output(body, self.last_observation) if self.last_observation else None
            if prior is not None:
                if not isinstance(prior, dict):
                    raise ValueError("Native child observation was not structured")
                state = None
                if self.protocol == "v1":
                    state = prior.get("status", {}).get(self.child_identity)
                elif self.last_observation_kind == "list":
                    children = [entry for entry in prior.get("agents", [])
                                if entry.get("agent_name") == self.child_identity]
                    if len(children) != 1:
                        raise ValueError("Native census lost the spawned child")
                    state = children[0].get("agent_status")
                if isinstance(state, dict) and "completed" in state:
                    if CHILD_FINAL not in str(state["completed"]):
                        raise ValueError("Native child completion lost the final message")
                    self.child_completed = True
                    return _final(actor)
                if isinstance(state, dict) and any(key in state for key in ("errored", "failed", "shutdown")):
                    raise ValueError("Native child failed before root completion")

            self.observation_sequence += 1
            if self.protocol == "v1":
                kind = "wait"
                arguments = {"targets": [self.child_identity], "timeout_ms": 10_000}
            else:
                # V2 wait only wakes on activity; list_agents supplies the
                # terminal status. Never finish the root merely after a wake.
                kind = "wait" if self.last_observation_kind == "list" else "list"
                arguments = {"timeout_ms": 10_000} if kind == "wait" else {"path_prefix": self.child_identity}
            call_id = "formal-" + kind + "-" + str(self.observation_sequence)
            self.last_observation, self.last_observation_kind = call_id, kind
            return self.native_call(functions, call_id,
                                    "wait_agent" if kind == "wait" else "list_agents", arguments)

    def native_call(self, functions, call_id, name, arguments):
        parameters = functions.get((self.delegation_namespace, name))
        if parameters is None:
            raise ValueError("Requested native delegation function is not currently offered")
        if (not set(arguments) <= set(parameters["properties"])
                or not set(parameters.get("required", [])) <= set(arguments)):
            raise ValueError("Fixture arguments do not match the actual offered delegation schema")
        return _call(call_id, name, arguments, self.delegation_namespace)


class _Response(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args) -> None:
        pass

    def do_GET(self) -> None:
        if (self.path == "/v1/responses" and self.headers.get("Upgrade", "").lower() == "websocket"
                and not self.headers.get("Authorization")
                and not self.headers.get("Proxy-Authorization")
                and not self.headers.get("Transfer-Encoding")
                and self.headers.get("Content-Length") in (None, "0")):
            # 0.169 may open transport while validating the turn. This bodyless,
            # credentialless handshake is refused before any frame can be sent;
            # all inference bodies must pass the separately checked SSE handler.
            self.server.websocket_attempts += 1
            self.send_response(426)
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            return
        self.server.failures.append("Unexpected GET request")
        self.send_error(404)

    def do_POST(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if (self.path != "/v1/responses" or not 0 < length < 8 * 1024 * 1024
                    or self.headers.get("Authorization")
                    or self.headers.get("Content-Encoding") not in (None, "identity")):
                raise ValueError("Unexpected or credentialed fixture request")
            body = json.loads(self.rfile.read(length))
            event = self.server.response(body)
            response_id = "formal-ultra-fixture-response-" + uuid.uuid4().hex
            events = [
                {"type": "response.created", "response": {"id": response_id}},
                event,
                {"type": "response.completed", "response": {"id": response_id,
                    "usage": {"input_tokens": 0, "input_tokens_details": None,
                              "output_tokens": 0, "output_tokens_details": None,
                              "total_tokens": 0}}},
            ]
            payload = "".join("event: " + event["type"] + "\ndata: "
                              + json.dumps(event) + "\n\n" for event in events).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            self.wfile.flush()
        except Exception as exc:
            self.server.failures.append(type(exc).__name__ + ": " + str(exc))
            self.send_error(500)


@unittest.skipUnless(os.environ.get("RH_FORMAL_NATIVE_CODEX"),
                     "requires the isolated staging actual-native selector")
class CodexUltraNativeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.assertEqual(socket.gethostname(), "staging.example.invalid")
        self.assertNotEqual(os.getuid(), 0, "candidate runtime must be unprivileged")
        self.assertEqual({name for _, name in socket.if_nameindex()}, {"lo"},
                         "real native fixture requires private loopback-only networking")
        for name in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_ACCESS_TOKEN"):
            self.assertFalse(os.environ.get(name), "fixture inherited credentials")
        self.native = Path(os.environ["RH_FORMAL_NATIVE_CODEX"]).resolve(strict=True)
        self.selected_native = self.native
        self.selected_catalog = None
        self.catalog = Path(os.environ["RH_FORMAL_NATIVE_MODEL_CATALOG"]).resolve(strict=True)
        self.source_ref = os.environ["RH_FORMAL_NATIVE_SOURCE_REF"]
        self.assertRegex(self.source_ref, r"\A[0-9a-f]{40}\Z")
        self.root = Path(tempfile.mkdtemp(prefix=self._testMethodName + "-",
                            dir=Path(os.environ["RH_FORMAL_NATIVE_FIXTURE_ROOT"])))
        self.profile_path = ASSETS / "model-runtime-profile.v2.json"
        self.profile = json.loads(self.profile_path.read_bytes())
        self.source_catalog = self.catalog
        self.assertEqual(self.profile["catalog_sha256"], sha256_bytes(self.catalog.read_bytes()))
        self.server = _Loopback(self.profile["model"])
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()
        self.workers: list[subprocess.Popen] = []
        self.logs = []
        self.provider = None
        self.provider_request = None

    def tearDown(self) -> None:
        # A failed assertion must not leave the exact fixture worker running.
        # The worker's durable force request owns its child-tree cleanup.
        cleanup_errors = []
        for worker in self.workers:
            try:
                if worker.poll() is None:
                    self.provider.force_stop(self.provider_request)
                    worker.wait(timeout=10)
            except Exception as exc:
                cleanup_errors.append("worker cleanup: " + repr(exc))
        app_owner = None
        try:
            from systems.workstation_control.packages.research_attempt_adapter.durable_supervisor import identity_matches
            owner_path = self.root / "state/attempt-native/app-server-owner.json"
            if owner_path.exists():
                app_owner = json.loads(owner_path.read_bytes())
                if identity_matches(app_owner["process_identity"]):
                    cleanup_errors.append("recorded native process still live; owning unit must collect it")
        finally:
            for log in self.logs:
                log.close()
            self.server.shutdown()
            self.server.server_close()
            self.server_thread.join(timeout=5)
            (self.root / "wire-observation.json").write_bytes(canonical_json_bytes({
                "requests": self.server.requests, "failures": self.server.failures,
                "websocket_attempts": self.server.websocket_attempts,
                "root_effort": self.server.root_effort, "helper_effort": self.server.helper_effort,
                "native_delegation_granted": self.server.native_delegation,
                "delegation_protocol": self.server.protocol,
                "delegation_namespace": self.server.delegation_namespace,
                "tool_offers": self.server.tool_offers,
                "actor_messages": self.server.actor_messages,
                "child_identity": self.server.child_identity,
                "child_completed_before_root_final": self.server.child_completed,
                "child_denial": self.server.child_denial,
                "native_path": str(self.selected_native),
                "native_sha256": sha256_bytes(self.selected_native.read_bytes()),
                "catalog_sha256": (sha256_bytes(self.selected_catalog.read_bytes())
                                   if self.selected_catalog is not None else None),
                "qualification_profile_sha256": sha256_bytes(self.profile_path.read_bytes()),
                "source_catalog_sha256": sha256_bytes(self.source_catalog.read_bytes()),
                "source_ref": self.source_ref,
                "worker_exit_codes": [worker.returncode for worker in self.workers],
                "app_server_owner": app_owner, "cleanup_errors": cleanup_errors,
            }))
        self.assertFalse(cleanup_errors, cleanup_errors)

    def _run(self, *, release_bound: bool, invalid_mapping: bool = False,
             native: Path | None = None, root_effort: str = "ultra",
             helper_effort: str = "ultra", delegate: bool = False,
             child_override: str | None = None,
             binding_root_effort: str | None = None,
             native_delegation: bool = True) -> dict[str, object]:
        self.server.root_effort = root_effort
        self.server.helper_effort = helper_effort
        self.server.delegate = delegate
        self.server.native_delegation = native_delegation
        self.server.child_override = child_override
        attempt_id = "attempt-native"
        source = self.root / self.source_ref
        scratch, output, staged = (self.root / name / attempt_id for name in
                                   ("scratch", "output", "staged"))
        codex_home = self.root / "codex-home"
        for path in (source, scratch, output, staged, codex_home):
            path.mkdir(mode=0o700, parents=True)
        if release_bound:
            catalog_source = self.catalog
            model = self.profile["model"]
        else:
            # Immutable v2 Attempts use the original formal model set and catalog.
            catalog_source = ASSETS / "codex-model-catalog.0.153.4.json"
            model = LEGACY_MODEL
        self.server.model = model
        self.source_catalog = catalog_source
        catalog = json.loads(catalog_source.read_bytes())
        selected = [item for item in catalog["models"] if item["slug"] == model]
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0].get("multi_agent_version"), "v2")
        self.assertEqual(selected[0].get("multi_agent_reasoning_effort"), "xhigh")
        self.assertIn("ultra", [item["effort"] for item in selected[0]["supported_reasoning_levels"]])
        self.assertIn("xhigh", [item["effort"] for item in selected[0]["supported_reasoning_levels"]])
        if invalid_mapping:
            selected[0].pop("multi_agent_reasoning_effort")
        catalog_path = source / (self.profile["catalog_relative_path"] if release_bound
                                 else "model-catalog.json")
        catalog_path.parent.mkdir(exist_ok=True, parents=True)
        catalog_path.write_bytes(canonical_json_bytes(catalog) if invalid_mapping
                                 else catalog_source.read_bytes())
        self.selected_catalog = catalog_path
        self.selected_native = native or self.native
        profile_path = catalog_path.with_name(self.profile_path.name)
        if release_bound:
            profile = {**self.profile, "reasoning_effort": binding_root_effort or root_effort,
                       "helper_reasoning_effort": helper_effort,
                       "catalog_sha256": sha256_bytes(catalog_path.read_bytes())}
            profile_path.write_bytes(self.profile_path.read_bytes() if profile == self.profile
                                     else canonical_json_bytes(profile))
        manifest = staged / "bootstrap.manifest.json"
        manifest.write_bytes(b'{"fixture":"formal-native-ultra"}')
        config = f'''cli_auth_credentials_store = "file"
model_provider = "openai"
openai_base_url = "http://127.0.0.1:{self.server.server_address[1]}/v1"
project_root_markers = []
'''
        (codex_home / "config.toml").write_text(config, encoding="utf-8")
        self.assertFalse((codex_home / "auth.json").exists())
        spec = ProviderExecutionSpec(
            attempt_id=attempt_id, session_id="session-native",
            session_digest="1" * 64, fence_id="fence-native", provider_id="codex_exec",
            provider_profile="codex-provider.v3" if release_bound else "codex-provider.v2",
            model_profile=model, reasoning_effort=root_effort,
            helper_reasoning_effort=helper_effort if release_bound else None,
            sandbox_policy=SandboxPolicy.FORMAL_WORKSPACE,
            network_policy=NetworkPolicy.DENIED, outer_containment=None,
            resource_request=ResourceRequest(),
            baseline_capabilities=("shell", "native_delegation") if native_delegation else ("shell",),
            source_working_directory=str(source), scratch_directory=str(scratch),
            output_directory=str(output), input_staging_root=str(staged),
            bootstrap_manifest_path=str(manifest),
            bootstrap_manifest_sha256=sha256_bytes(manifest.read_bytes()),
            staged_attachments=(), protected_root=str(codex_home),
        )
        bootstrap = canonical_json_bytes({
            "schema": "wc.formal_attempt_bootstrap.v2", "attempt_id": spec.attempt_id,
            "session_id": spec.session_id, "manifest_path": str(manifest),
            "output_root": str(output), "scratch_root": str(scratch),
            "instruction": ROOT_MARKER + ": execute the bounded formal reasoning fixture.",
        })
        binding = CodexReleaseModelBinding(
            release_root=str(source), release_commit=self.source_ref,
            profile_path=str(profile_path), profile_sha256=sha256_bytes(profile_path.read_bytes()),
            model=model, reasoning_effort=binding_root_effort or root_effort,
            helper_reasoning_effort=helper_effort,
            catalog_path=str(catalog_path),
            catalog_sha256=sha256_bytes(catalog_path.read_bytes()),
        ) if release_bound else None

        def launch(**kwargs):
            self.assertIs(kwargs["start_new_session"], True)
            log = (self.root / "detached-worker.log").open("xb")
            self.logs.append(log)
            worker = subprocess.Popen(**{**kwargs, "stdout": log, "stderr": subprocess.STDOUT})
            self.workers.append(worker)
            return worker

        provider = CodexExecProvider(
            state_root=self.root / "state", model_catalog_path=catalog_path,
            model_binding=binding, executable=str(native or self.native),
            environment={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(codex_home),
                         "CODEX_HOME": str(codex_home), "LANG": "C.UTF-8"},
            worker_launcher=launch, polling_cadence_seconds=0.02,
        )
        self.provider = provider
        self.provider_request = ProviderRequest(
            attempt_id=spec.attempt_id, session_id=spec.session_id,
            provider_ref="codex:" + spec.attempt_id, execution_spec_sha256=spec.digest,
            output_directory=str(output), scratch_directory=str(scratch),
            input_staging_root=str(staged), bootstrap_manifest_path=str(manifest),
            bootstrap_manifest_sha256=spec.bootstrap_manifest_sha256, staged_attachments=(),
        )
        request = LaunchRequest(attempt_id=spec.attempt_id, session_id=spec.session_id,
                                fence_id=spec.fence_id, execution_spec=spec,
                                bootstrap_bytes=bootstrap, bootstrap_sha256=sha256_bytes(bootstrap))
        initial = provider.launch(request)
        self.assertEqual(initial.state, ProviderState.RUNNING)
        worker = self.workers[0]
        self.assertNotEqual(worker.pid, os.getpid())
        self.assertEqual(os.getpgid(worker.pid), worker.pid)
        worker.wait(timeout=60)
        self.assertEqual(worker.returncode, 0, (self.root / "detached-worker.log").read_text())
        from systems.workstation_control.packages.research_attempt_adapter.durable_supervisor import identity_matches
        app_owner = json.loads((self.root / "state/attempt-native/app-server-owner.json").read_bytes())
        self.assertFalse(identity_matches(app_owner["process_identity"]),
                         "completed worker retained its actual native process")
        completion = json.loads((self.root / "state/attempt-native/completion.json").read_bytes())
        self.assertFalse(self.server.failures, self.server.failures)
        observation = completion["observation"]
        self.assertEqual(completion["execution_spec_sha256"], spec.digest)
        # Reconciliation and replay must recover the same completed Attempt,
        # never another native turn or another detached worker.
        recovered = provider.launch(request)
        self.assertEqual(recovered.state.value, observation["state"])
        self.assertEqual(len(self.workers), 1)
        return observation

    def _assert_native_error(self, expected: str) -> None:
        events = [json.loads(line) for line in
                  (Path(self.provider_request.scratch_directory)
                   / "app-server-events.jsonl").read_text().splitlines()]
        errors = [event for event in events if "error" in event
                  or event.get("method") == "error"
                  or (event.get("method") == "turn/completed"
                      and event.get("params", {}).get("turn", {}).get("status") == "failed")]
        self.assertIn(expected, json.dumps(errors), "missing the actual native policy failure")

    def _assert_missing_mapping_error(self) -> None:
        self._assert_native_error(
            "Ultra requires an explicit supported concrete multi_agent_reasoning_effort; no fallback is permitted")

    def test_v2_detached_worker_uses_explicit_ultra_mapping(self) -> None:
        result = self._run(release_bound=False)
        self.assertEqual(result["state"], "succeeded", result)
        self.assertEqual(self.server.requests, [{"actor": "root", "model": LEGACY_MODEL, "effort": "xhigh"}])

    def test_v3_detached_worker_uses_explicit_ultra_mapping(self) -> None:
        result = self._run(release_bound=True)
        self.assertEqual(result["state"], "succeeded", result)
        self.assertEqual(self.server.requests, [{"actor": "root", "model": self.profile["model"], "effort": "xhigh"}])

    def _assert_completed_delegation(self, result, *, root_wire: str, helper_wire: str) -> None:
        self.assertEqual(result["state"], "succeeded", result)
        self.assertTrue(self.server.child_completed)
        self.assertIsInstance(self.server.child_identity, str)
        roots = [row for row in self.server.requests if row["actor"] == "root"]
        children = [row for row in self.server.requests if row["actor"] == "child"]
        self.assertGreaterEqual(len(roots), 3)
        self.assertTrue(all(row["effort"] == root_wire for row in roots))
        self.assertEqual(children, [{"actor": "child", "model": self.profile["model"], "effort": helper_wire}])
        finals = list(Path(self.provider_request.output_directory).glob("provider-descendant-final-*.txt"))
        self.assertEqual(len(finals), 1, "formal worker lost or duplicated the native descendant result")
        self.assertIn(CHILD_FINAL, finals[0].read_text())

    def test_v3_ultra_root_and_helper_reach_http_with_explicit_mapping(self) -> None:
        result = self._run(release_bound=True, delegate=True)
        self._assert_completed_delegation(result, root_wire="xhigh", helper_wire="xhigh")

    def test_v3_ultra_without_native_delegation_fails_before_inference(self) -> None:
        result = self._run(release_bound=True, native_delegation=False)
        self.assertEqual(result["state"], "failed", result)
        self.assertEqual(self.server.requests, [])
        self.assertEqual(self.server.tool_offers, [])
        self._assert_native_error(
            "RH required reasoning policy: Ultra requires enabled native V2 proactive delegation; no fallback is permitted")
        self.assertIsNone(self.server.protocol)
        self.assertIsNone(self.server.child_identity)
        self.assertFalse(self.server.child_completed)
        self.assertEqual(list(Path(self.provider_request.output_directory).glob("provider-descendant-final-*.txt")), [])

    def test_v3_ultra_root_max_helper_reach_http_with_separate_settings(self) -> None:
        result = self._run(release_bound=True, helper_effort="max", delegate=True)
        self._assert_completed_delegation(result, root_wire="xhigh", helper_wire="max")

    def test_v3_max_root_ultra_helper_reach_http_with_separate_settings(self) -> None:
        result = self._run(release_bound=True, root_effort="max", delegate=True)
        self._assert_completed_delegation(result, root_wire="max", helper_wire="xhigh")

    def test_v3_wrong_helper_override_is_rejected_before_child_http(self) -> None:
        result = self._run(release_bound=True, helper_effort="max", delegate=True, child_override="ultra")
        # The native spawn rejects the incompatible helper before inference.
        # The fixture then deliberately completes the root after that denial.
        self.assertEqual(result["state"], "succeeded", result)
        self.assertEqual(self.server.requests, [
            {"actor": "root", "model": self.profile["model"], "effort": "xhigh"},
            {"actor": "root", "model": self.profile["model"], "effort": "xhigh"},
        ])
        self.assertEqual(self.server.child_denial,
                         "RH required reasoning policy expects max for native helpers; explicit or role overrides cannot change it")
        self.assertFalse(self.server.child_completed)
        self.assertIsNone(self.server.child_identity)
        self.assertEqual(list(Path(self.provider_request.output_directory).glob("provider-descendant-final-*.txt")), [])

    def test_v3_wrong_root_binding_is_rejected_before_worker_or_http(self) -> None:
        with self.assertRaises(ProviderRejectedError) as rejected:
            self._run(release_bound=True, root_effort="max", binding_root_effort="ultra")
        self.assertEqual(rejected.exception.code, "codex_cognitive_policy_mismatch")
        self.assertEqual(self.workers, [])
        self.assertEqual(self.server.requests, [])
        self.assertEqual(self.server.websocket_attempts, 0)

    def test_v2_missing_mapping_fails_before_inference(self) -> None:
        result = self._run(release_bound=False, invalid_mapping=True)
        self.assertEqual(result["state"], "failed", result)
        self.assertEqual(self.server.requests, [])
        self._assert_missing_mapping_error()

    def test_v3_missing_mapping_fails_before_inference(self) -> None:
        result = self._run(release_bound=True, invalid_mapping=True)
        self.assertEqual(result["state"], "failed", result)
        self.assertEqual(self.server.requests, [])
        self._assert_missing_mapping_error()

    @unittest.skipUnless(os.environ.get("RH_FORMAL_NATIVE_LEGACY_CODEX"),
                         "requires the explicit pre-repair actual-binary selector")
    def test_original_native_process_is_rejected_before_http(self) -> None:
        native = Path(os.environ["RH_FORMAL_NATIVE_LEGACY_CODEX"]).resolve(strict=True)
        self.assertNotEqual(sha256_bytes(native.read_bytes()), sha256_bytes(self.native.read_bytes()))
        result = self._run(release_bound=True, native=native)
        self.assertEqual(result["state"], "failed", result)
        self.assertEqual(result["detail_code"], "codex_reasoning_runtime_unqualified")
        self.assertEqual(self.server.requests, [])
        self.assertEqual(self.server.websocket_attempts, 0)


if __name__ == "__main__":
    unittest.main()
