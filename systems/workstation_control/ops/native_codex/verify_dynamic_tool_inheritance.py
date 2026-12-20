"""One offline, actual-binary check of fresh child/helper dynamic-tool delivery.

The mock provider supplies deterministic function calls, not mathematical work.
No account, existing Codex home, production Host, or external model is used.
There is no elapsed-work timeout or automatic retry. Only this fixture's process
and temporary directory are closed when the case completes or fails.
"""

from __future__ import annotations

import argparse
import hashlib
import http.server
import json
import os
from pathlib import Path
import queue
import subprocess
import tempfile
import threading


NAME = "fresh_child_helper_dynamic_tool_inheritance"
ROOT_PROMPT = "ROOT_HISTORY_MUST_NOT_BE_COPIED"
CHILD_PROMPT = "CHILD_READ_THEN_DELEGATE"
HELPER_PROMPT = "HELPER_READ_INDEPENDENTLY"
ROLES = {"child": "catalog_researcher", "helper": "catalog_helper"}
CALLS = {"child": "child-research-read", "helper": "helper-research-read"}
SCHEMA = {
    "type": "object",
    "properties": {"caller": {"type": "string"}},
    "required": ["caller"],
    "additionalProperties": False,
}
TOOLS = [
    {"type": "function", "name": "research_read", "description": "Synthetic read",
     "inputSchema": SCHEMA},
    {"type": "namespace", "name": "research", "description": "Synthetic research",
     "tools": [{"type": "function", "name": "read", "description": "Synthetic read",
                "inputSchema": SCHEMA}]},
]


class FixtureError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise FixtureError(message)


def require_native_version(initialized, expected):
    user_agent = initialized.get("userAgent", "")
    version = user_agent.partition(" (")[0].rpartition("/")[2]
    require(version == expected, f"unexpected native version {version!r}, expected {expected!r}")
    return version


def text(value):
    return json.dumps(value, sort_keys=True)


def output_for(body, call_id):
    return next((item.get("output") for item in body.get("input", [])
                 if item.get("type") == "function_call_output"
                 and item.get("call_id") == call_id), None)


def function(call_id, name, arguments, namespace=None):
    item = {"type": "function_call", "call_id": call_id,
            "name": name, "arguments": json.dumps(arguments)}
    if namespace is not None:
        item["namespace"] = namespace
    return {"type": "response.output_item.done", "item": item}


class Plan:
    def __init__(self, events):
        self.events = events
        self.lock = threading.Lock()
        self.stages = set()
        self.catalogs = {}
        self.request_count = 0
        self.spawned = {}
        self.returned = set()
        self.wait_calls = {}
        self.closed = set()

    def record_stage(self, actor, stage):
        key = actor + ":" + stage
        require(key not in self.stages, "unexpected repeated model stage: " + key)
        self.stages.add(key)

    def initial(self, actor, body):
        catalog = {item.get("name"): item for item in body.get("tools", [])
                   if item.get("name") in ("research_read", "research")}
        require(set(catalog) == {"research_read", "research"},
                actor + " missing standalone or namespaced dynamic tool")
        require(catalog["research_read"].get("type") == "function"
                and catalog["research"].get("type") == "namespace",
                actor + " dynamic catalog has wrong kinds")
        self.catalogs[actor] = catalog
        if actor != "root":
            require(catalog == self.catalogs["root"], actor + " catalog differs from root")
            developer = text([item for item in body.get("input", [])
                              if item.get("role") == "developer"])
            require("ROLE_SENTINEL_" + ROLES[actor] in developer,
                    actor + " custom role instructions missing")
            require(all("ROLE_SENTINEL_" + role not in developer
                        for name, role in ROLES.items() if name != actor),
                    actor + " has another role's instructions")

    def final(self, actor):
        self.record_stage(actor, "final")
        return {"type": "response.output_item.done", "item": {
            "type": "message", "id": actor + "-final", "role": "assistant",
            "content": [{"type": "output_text", "text": actor + " finished"}]}}

    def accept_spawn(self, body, call_id, actor):
        value = output_for(body, call_id)
        if isinstance(value, str):
            value = json.loads(value)
        require(isinstance(value, dict) and isinstance(value.get("agent_id"), str),
                actor + " spawn did not return an agent id")
        self.spawned[actor] = value["agent_id"]

    def finish_after_child(self, actor, child, body):
        close_id = "close-" + child
        closed = output_for(body, close_id)
        if closed is not None:
            if isinstance(closed, str):
                closed = json.loads(closed)
            require(isinstance(closed, dict)
                    and child + " finished" in text(closed.get("previous_status")),
                    child + " was not completed before closing")
            self.closed.add(child)
            return self.final(actor)
        wait_id = self.wait_calls.get(actor)
        if wait_id is not None:
            waited = output_for(body, wait_id)
            if isinstance(waited, str):
                waited = json.loads(waited)
            require(isinstance(waited, dict), "missing native wait result")
            if waited.get("timed_out") is not True:
                require(child + " finished" in text(waited.get("status")),
                        child + " did not complete successfully")
                self.record_stage(actor, "close-child")
                return function(close_id, "close_agent", {"target": self.spawned[child]},
                                "multi_agent_v1")
            require(waited.get("status") == {}, "timed-out wait had unexpected status")
        # Native wait expiry only resumes observation of the same child; it never
        # retries a spawn, read, test case, or failed/uncertain execution.
        wait_id = "wait-" + actor + "-" + str(self.request_count)
        self.record_stage(actor, wait_id)
        self.wait_calls[actor] = wait_id
        return function(wait_id, "wait_agent", {
            "targets": [self.spawned[child]], "timeout_ms": 3_600_000}, "multi_agent_v1")

    def response(self, body):
        with self.lock:
            self.request_count += 1
            prompt = text(body.get("input", []))
            if ROOT_PROMPT in prompt:
                if output_for(body, "spawn-child") is not None:
                    self.accept_spawn(body, "spawn-child", "child")
                    return self.finish_after_child("root", "child", body)
                self.record_stage("root", "initial")
                self.initial("root", body)
                return function("spawn-child", "spawn_agent", {
                    "agent_type": ROLES["child"], "message": CHILD_PROMPT,
                    "fork_context": False}, "multi_agent_v1")
            if CHILD_PROMPT in prompt:
                require(ROOT_PROMPT not in prompt, "child inherited parent conversation")
                if output_for(body, "spawn-helper") is not None:
                    self.accept_spawn(body, "spawn-helper", "helper")
                    return self.finish_after_child("child", "helper", body)
                if output_for(body, CALLS["child"]) is not None:
                    require("child-read-ok" in text(output_for(body, CALLS["child"])),
                            "child did not receive its Host tool response")
                    self.returned.add("child")
                    self.record_stage("child", "spawn-helper")
                    return function("spawn-helper", "spawn_agent", {
                        "agent_type": ROLES["helper"], "message": HELPER_PROMPT,
                        "fork_context": False}, "multi_agent_v1")
                self.record_stage("child", "initial")
                self.initial("child", body)
                return function(CALLS["child"], "research_read", {"caller": "child"})
            require(HELPER_PROMPT in prompt, "unexpected mock provider request")
            require(ROOT_PROMPT not in prompt and CHILD_PROMPT not in prompt,
                    "helper inherited parent conversation")
            if output_for(body, CALLS["helper"]) is not None:
                require("helper-read-ok" in text(output_for(body, CALLS["helper"])),
                        "helper did not receive its Host tool response")
                self.returned.add("helper")
                return self.final("helper")
            self.record_stage("helper", "initial")
            self.initial("helper", body)
            return function(CALLS["helper"], "read", {"caller": "helper"}, "research")


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def do_GET(self):
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            require(self.path == "/v1/responses" and 0 < length < 2_097_152,
                    "unexpected mock request boundary")
            require(self.headers.get("Content-Encoding") in (None, "identity"),
                    "unsupported mock request encoding")
            event = self.server.plan.response(json.loads(self.rfile.read(length)))
            response_id = "fixture-response-" + str(self.server.plan.request_count)
            events = [
                {"type": "response.created", "response": {"id": response_id}}, event,
                {"type": "response.completed", "response": {"id": response_id,
                    "usage": {"input_tokens": 0, "input_tokens_details": None,
                              "output_tokens": 0, "output_tokens_details": None,
                              "total_tokens": 0}}},
            ]
            payload = "".join("event: " + item["type"] + "\ndata: " + json.dumps(item)
                              + "\n\n" for item in events).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            self.wfile.flush()
        except Exception as exc:
            self.server.plan.events.put({"fixture_error": str(exc)})
            self.send_response(500)
            self.send_header("Content-Length", "0")
            self.end_headers()


class RPC:
    def __init__(self, process, events):
        self.process, self.events = process, events
        self.pending = []
        self.sequence = 0
        self.stderr = bytearray()
        self.readers = [threading.Thread(target=self.read, daemon=True),
                        threading.Thread(target=self.read_stderr, daemon=True)]
        for reader in self.readers:
            reader.start()

    def read(self):
        for line in self.process.stdout:
            try:
                self.events.put(json.loads(line))
            except json.JSONDecodeError:
                self.events.put({"fixture_error": "native stdout was not JSON"})
        self.events.put({"fixture_error": "native stdout closed before expected result"})

    def read_stderr(self):
        for line in self.process.stderr:
            self.stderr.extend(line.encode())
            del self.stderr[:-16_384]

    def send(self, message):
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        self.process.stdin.flush()

    def receive(self, predicate):
        while True:
            for index, message in enumerate(self.pending):
                if predicate(message):
                    return self.pending.pop(index)
            message = self.events.get()
            if "fixture_error" in message:
                raise FixtureError(message["fixture_error"])
            if predicate(message):
                return message
            self.pending.append(message)

    def request(self, method, params):
        self.sequence += 1
        request_id = "fixture-client-" + str(self.sequence)
        self.send({"id": request_id, "method": method, "params": params})
        message = self.receive(lambda item: item.get("id") == request_id)
        require("error" not in message, method + " rejected: " + text(message.get("error")))
        return message["result"]


def run(binary, directory, expected_version):
    home, workspace, profile = (directory / name for name in ("codex", "workspace", "profile"))
    for path in (home, workspace, profile, directory / "tmp"):
        path.mkdir()
    events = queue.Queue()
    plan = Plan(events)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.plan = plan
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    config = f'''model = "gpt-5.4"
model_provider = "inheritance_fixture"
approval_policy = "never"
sandbox_mode = "read-only"
cli_auth_credentials_store = "file"
project_root_markers = []
[features]
multi_agent = true
[features.multi_agent_v2]
enabled = false
[agents]
max_threads = 8
max_depth = 2
[apps._default]
enabled = false
[shell_environment_policy]
inherit = "none"
[model_providers.inheritance_fixture]
name = "Offline inheritance fixture"
base_url = "http://127.0.0.1:{server.server_address[1]}/v1"
wire_api = "responses"
requires_openai_auth = false
supports_websockets = false
request_max_retries = 0
stream_max_retries = 0
'''
    (home / "config.toml").write_text(config, encoding="utf-8")
    overrides = {}
    for role in ROLES.values():
        carrier = directory / (role + ".toml")
        carrier.write_text('developer_instructions = "ROLE_SENTINEL_' + role + '"\n',
                           encoding="utf-8")
        overrides["agents." + role + ".description"] = "Synthetic fixture role"
        overrides["agents." + role + ".config_file"] = str(carrier)
    env = {"CODEX_HOME": str(home), "HOME": str(profile), "USERPROFILE": str(profile),
           "TEMP": str(directory / "tmp"), "TMP": str(directory / "tmp"),
           "TMPDIR": str(directory / "tmp"), "PATH": "/usr/bin:/bin"}
    for key in ("SYSTEMROOT", "WINDIR", "SystemDrive"):
        if key in os.environ:
            env[key] = os.environ[key]
    result = {"name": NAME, "status": "failed", "passed": 0, "failed": 1, "ignored": 0,
              "details": {"provider": "isolated_loopback", "external_model_provider_configured": False,
                          "auth_seeded": False}}
    process = rpc = None
    try:
        process = subprocess.Popen([str(binary), "app-server", "--stdio", "--strict-config"],
            cwd=workspace, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        rpc = RPC(process, events)
        initialized = rpc.request("initialize", {
            "clientInfo": {"name": "offline_inheritance_fixture", "version": "1"},
            "capabilities": {"experimentalApi": True}})
        result["details"]["binary_version"] = require_native_version(initialized, expected_version)
        require(Path(initialized.get("codexHome", "")).resolve() == home.resolve(),
                "native home is not isolated")
        rpc.send({"method": "initialized"})
        root = rpc.request("thread/start", {
            "model": "gpt-5.4", "modelProvider": "inheritance_fixture", "cwd": str(workspace),
            "approvalPolicy": "never", "sandbox": "read-only", "config": overrides,
            "dynamicTools": TOOLS})["thread"]["id"]
        rpc.request("turn/start", {"threadId": root,
            "input": [{"type": "text", "text": ROOT_PROMPT, "text_elements": []}]})
        callbacks, completed_calls, completed_turns = {}, set(), set()
        while len(completed_turns) < 3 or len(completed_calls) < 2:
            message = rpc.receive(lambda item: "method" in item)
            method, params = message["method"], message.get("params", {})
            if "id" in message:
                require(method == "item/tool/call", "unexpected native server request: " + method)
                actor = next((name for name, call_id in CALLS.items()
                              if call_id == params.get("callId")), None)
                require(actor is not None and actor not in callbacks, "unexpected/duplicate callback")
                require(params.get("threadId") not in (None, "", root)
                        and bool(params.get("turnId")), "callback lacks child/turn identity")
                require(params.get("arguments") == {"caller": actor}, "callback arguments differ")
                require(params.get("namespace") == ("research" if actor == "helper" else None)
                        and params.get("tool") == ("read" if actor == "helper" else "research_read"),
                        "callback tool identity differs")
                callbacks[actor] = params
                rpc.send({"id": message["id"], "result": {
                    "contentItems": [{"type": "inputText", "text": actor + "-read-ok"}],
                    "success": True}})
            elif method == "item/completed" and params.get("item", {}).get("type") == "dynamicToolCall":
                item = params["item"]
                actor = next((name for name, call_id in CALLS.items()
                              if call_id == item.get("id")), None)
                require(actor in callbacks, "completed dynamic call has no callback")
                require(params.get("threadId") == callbacks[actor]["threadId"]
                        and params.get("turnId") == callbacks[actor]["turnId"],
                        "completion routed to wrong child/turn")
                require(item.get("status") == "completed" and item.get("success") is True,
                        "dynamic call did not complete successfully")
                completed_calls.add(actor)
            elif method == "turn/completed":
                require(params.get("turn", {}).get("status") == "completed", "native turn failed")
                completed_turns.add(params["threadId"])
        require(set(callbacks) == set(ROLES) and plan.returned == set(ROLES),
                "child/helper callback or model result missing")
        require(plan.closed == set(ROLES), "parents did not finish closing their completed children")
        child, helper = (callbacks[name]["threadId"] for name in ("child", "helper"))
        require(len({root, child, helper}) == 3, "root/child/helper identities overlap")
        require(completed_turns == {root, child, helper}, "wrong completed turn identities")
        for actor, thread_id, parent_id in (("child", child, root), ("helper", helper, child)):
            require(plan.spawned.get(actor) == thread_id, "spawn and callback identities differ")
            read = rpc.request("thread/read", {"threadId": thread_id, "includeTurns": False})["thread"]
            require(read.get("parentThreadId") == parent_id and read.get("agentRole") == ROLES[actor],
                    actor + " parent/role metadata differs")
        result.update(status="passed", passed=1, failed=0)
        result["details"].update(
            root_thread_id=root, child_thread_id=child, helper_thread_id=helper,
            inherited_catalog_names=sorted(plan.catalogs["root"]),
            custom_role_instructions_preserved=True, no_parent_history_copied=True,
            same_connection_child_and_helper_callbacks=True, callback_results_returned_to_models=True,
            child_and_helper_turns_completed=True, caller_and_turn_identity_preserved=True)
    except Exception as exc:
        result["failure"] = str(exc)
    finally:
        if process is not None:
            if process.poll() is None:
                process.stdin.close()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    # Only close this isolated, task-owned process after the case has ended.
                    process.kill()
                    process.wait()
            if rpc is not None:
                for reader in rpc.readers:
                    reader.join()
                if result["status"] != "passed":
                    result["details"]["native_stderr_tail"] = rpc.stderr.decode(errors="replace")
            result["details"]["owned_process_exited"] = process.poll() is not None
            result["details"]["native_exit_code"] = process.returncode
            process.stdout.close()
            process.stderr.close()
        server.shutdown()
        server.server_close()
        server_thread.join()
        result["details"].update(owned_loopback_closed=True, mock_response_count=plan.request_count,
                                  completed_mock_stages=sorted(plan.stages))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", required=True, type=Path)
    parser.add_argument("--result", required=True, type=Path)
    parser.add_argument("--expected-version", required=True)
    args = parser.parse_args()
    binary = args.codex.resolve(strict=True)
    require(binary.is_file(), "native CLI must be an existing file")
    require(not args.result.exists(), "result already exists; do not overwrite or retry implicitly")
    with tempfile.TemporaryDirectory(prefix="native-tool-inheritance-") as directory:
        result = run(binary, Path(directory), args.expected_version)
    with binary.open("rb") as stream:
        result["details"]["binary_sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
    args.result.parent.mkdir(parents=True, exist_ok=True)
    args.result.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result))
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
