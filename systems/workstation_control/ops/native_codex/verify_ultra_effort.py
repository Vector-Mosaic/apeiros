"""Qualify actual native Ultra selection against a credentialless loopback provider.

RH staging only, unprivileged, with non-loopback network denied. The positive
cases load the exact supplied release catalog unchanged. Negative cases use
separate deliberately defective fixture catalogs/configurations. No account,
Mission, production database or external model is accessed. Each case has a
180-second fixture deadline; this is not a production reasoning time limit.
Original case files and request observations are retained under --work-root.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import http.server
import importlib.util
import json
import os
from pathlib import Path
import queue
import signal
import subprocess
import sys
import threading
import time


def load_support(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


support = load_support("verify_managed_participant_control")
transport = support.transport
require = support.require
NAME = "ultra_effort_fail_closed"
SCHEMA = "rh.ultra_effort.v1"
POLICY = "explicit_catalog_mapping_no_fallback_v1"
CASES = (
    "valid_catalog_fresh_resume", "valid_catalog_compaction", "inherited_child_helper", "missing_mapping",
    "unsupported_mapping", "missing_ultra_support", "ineligible_none",
    "ineligible_minimal", "ineligible_persistent", "ineligible_ultra", "ineligible_custom",
    "required_turn_override", "required_config_override", "required_model_override",
    "required_child_override", "required_resume_override", "generic_max_unchanged",
    "configured_mixed_child_helper", "mixed_wrong_root", "mixed_wrong_child",
    "required_disabled_delegation", "required_non_v2_delegation", "required_proactive_mode_override",
    "incomplete_process_policy", "invalid_process_policy",
    "valid_persistent_root_and_helper", "missing_persistent_support",
    "persistent_turn_override", "persistent_child_override",
)
PERSISTENT_CASES = frozenset({
    "valid_persistent_root_and_helper",
    "missing_persistent_support",
    "persistent_turn_override",
    "persistent_child_override",
})
PROVIDER = "ultra_offline_fixture"
SENTINELS = {actor: "ULTRA_FIXTURE_ACTOR_" + actor.upper() for actor in ("root", "child", "helper")}
STOP = None


def request_stop(signum, _frame):
    global STOP
    STOP = signal.Signals(signum).name
    raise RuntimeError("Ultra fixture interrupted by " + STOP)


def final_event(actor):
    return {"type": "response.output_item.done", "item": {
        "type": "message", "id": actor + "-final", "role": "assistant",
        "content": [{"type": "output_text", "text": actor + " fixture complete"}]}}


def offered_functions(body):
    # Responses Lite carries the current tools in its rebuilt developer prefix;
    # ordinary Responses uses the top-level tools array. Read the actual wire
    # surface instead of inferring it from a handler's unwrapped Rust name.
    tools = list(body.get("tools") or [])
    for item in body.get("input", []):
        if item.get("type") == "additional_tools":
            tools.extend(item.get("tools", []))
    functions = []
    for tool in tools:
        if tool.get("type") == "function":
            functions.append((None, tool))
        elif tool.get("type") == "namespace":
            functions.extend((tool.get("name"), child) for child in tool.get("tools", [])
                             if child.get("type") == "function")
    return functions


def offered_spawn_call(body, call_id, arguments, observation):
    functions = offered_functions(body)
    matches = [(namespace, tool) for namespace, tool in functions
               if tool.get("name") == "spawn_agent"]
    require(len(matches) == 1,
            "scripted spawn requires exactly one advertised function: " +
            json.dumps(observation["offered_functions"]))
    namespace, tool = matches[0]
    require(namespace == "collaboration",
            "advertised spawn namespace differs from the selected native protocol")
    parameters = tool.get("parameters", {})
    properties = parameters.get("properties", {})
    required = parameters.get("required", [])
    expected_fields = {"task_name", "message", "fork_turns"}
    require(parameters.get("type") == "object" and expected_fields <= properties.keys(),
            "advertised spawn schema differs from the selected native protocol")
    require(arguments.keys() <= properties.keys() and set(required) <= arguments.keys(),
            "scripted spawn arguments are not admitted by the advertised schema")
    for name, value in arguments.items():
        expected_type = "boolean" if isinstance(value, bool) else "string"
        require(properties[name].get("type") == expected_type,
                "scripted spawn argument type differs from advertised " + name)
    observation["spawn_call"] = {"namespace": namespace, "name": tool["name"],
                                  "argument_names": sorted(arguments),
                                  "parameter_names": sorted(properties),
                                  "required": required}
    return transport.function(call_id, tool["name"], arguments, namespace)


class Plan:
    def __init__(self, case, events, mapped, model):
        self.case, self.events, self.mapped, self.model = case, events, mapped, model
        self.lock = threading.Lock()
        self.request_count = 0
        self.http_post_count = 0
        self.observed = []
        self.spawn_outputs = []
        self.failures = []
        self.compacting = False
        self.websocket_attempts = 0

    def response(self, body):
        try:
            return self._response(body)
        except Exception as exc:
            with self.lock:
                self.failures.append(str(exc))
            raise

    def _response(self, body):
        with self.lock:
            self.request_count += 1
            # Classify by the initiating user/native agent message, never spawn
            # arguments or later child notifications in the parent's history.
            actor = None
            actor_message = None
            for item in body.get("input", []):
                if not ((item.get("type") == "message" and item.get("role") == "user") or
                        item.get("type") == "agent_message"):
                    continue
                text = "\n".join(part.get("text", "") for part in item.get("content", [])
                                 if isinstance(part, dict))
                # Native V2 preserves the scripted model's message as an opaque
                # encrypted-content item. These are exact synthetic fixture
                # tokens, not ciphertext that the verifier can decrypt.
                opaque_tokens = [part.get("encrypted_content") for part in item.get("content", [])
                                 if item.get("type") == "agent_message" and isinstance(part, dict)
                                 and part.get("type") == "encrypted_content"]
                matches = [name for name, sentinel in SENTINELS.items()
                           if sentinel in text or sentinel in opaque_tokens]
                if matches:
                    require(len(matches) == 1, "initiating message has ambiguous fixture actors")
                    actor = matches[0]
                    if item.get("type") == "agent_message":
                        require((item.get("author"), item.get("recipient")) == {
                            "child": ("/root", "/root/child"),
                            "helper": ("/root/child", "/root/child/helper"),
                        }.get(actor), "native initiating agent message has wrong lineage")
                    actor_message = {"type": item["type"], "author": item.get("author"),
                                     "recipient": item.get("recipient"),
                                     "fixture_token_kind": "opaque" if SENTINELS[actor] in opaque_tokens else "text"}
                    break
            effort = body.get("reasoning", {}).get("effort")
            self.observed.append({"sequence": self.request_count, "actor": actor,
                                  "model": body.get("model"), "effort": effort,
                                  "phase": "compaction" if self.compacting else "turn",
                                  "actor_message": actor_message,
                                  "offered_functions": sorted(
                                      (namespace or "<default>") + "." + tool.get("name", "")
                                      for namespace, tool in offered_functions(body))})
            require(actor is not None, "request omitted fixture actor")
            require(body.get("model") == self.model, "request silently changed model")
            mixed = self.case.startswith("mixed_") or self.case == "configured_mixed_child_helper"
            expected = (
                "disabled" if self.case in PERSISTENT_CASES
                else "max" if self.case == "generic_max_unchanged" or (mixed and actor != "root")
                else self.mapped
            )
            require(effort == expected,
                    "actual HTTP effort differs from explicit selection/mapping")
            if self.compacting:
                # The built-in OpenAI provider advertises remote V2 compaction.
                # Its Responses stream requires one actual compaction item.
                return {"type": "response.output_item.done", "item": {
                    "type": "compaction", "encrypted_content": "synthetic-loopback-compaction"}}
            if self.case == "valid_catalog_compaction" and self.request_count == 3:
                require(any(item.get("type") == "compaction" and
                            item.get("encrypted_content") == "synthetic-loopback-compaction"
                            for item in body.get("input", [])),
                        "continuation omitted the actual remote compaction output")
            if self.case in ("inherited_child_helper", "required_child_override", "configured_mixed_child_helper",
                             "mixed_wrong_child", "valid_persistent_root_and_helper", "persistent_child_override"):
                require(not (self.case in ("required_child_override", "mixed_wrong_child", "persistent_child_override") and actor != "root"),
                        "downgraded native child reached HTTP")
                child = "child" if actor == "root" else "helper" if actor == "child" else None
                if child:
                    call_id = "ultra-spawn-" + child
                    output = transport.output_for(body, call_id)
                    if output is None:
                        args = {"task_name": child, "message": SENTINELS[child], "fork_turns": "none"}
                        if self.case in ("required_child_override", "persistent_child_override"):
                            args["reasoning_effort"] = "medium"
                        elif self.case == "mixed_wrong_child":
                            args["reasoning_effort"] = "ultra"
                        return offered_spawn_call(body, call_id, args, self.observed[-1])
                    self.spawn_outputs.append({"actor": actor, "output": output})
                    require("unsupported call" not in json.dumps(output),
                            "native router rejected the advertised scripted spawn: " + json.dumps(output))
                    if self.case not in ("required_child_override", "mixed_wrong_child", "persistent_child_override"):
                        spawned = json.loads(output) if isinstance(output, str) else output
                        require(isinstance(spawned, dict) and isinstance(spawned.get("task_name"), str),
                                "scripted spawn did not return a native child identity: " + json.dumps(output))
            return final_event(actor)


class Handler(transport.Handler):
    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def do_POST(self):
        # Count even malformed/path/encoding failures rejected by the shared
        # transport before they can reach Plan.response.
        with self.server.plan.lock:
            self.server.plan.http_post_count += 1
        if self.headers.get("Authorization") is not None:
            with self.server.plan.lock:
                self.server.plan.failures.append("unexpected authentication header in credentialless fixture")
            self.send_response(400)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        super().do_POST()

    def do_GET(self):
        if self.headers.get("Authorization") is not None:
            with self.server.plan.lock:
                self.server.plan.failures.append("unexpected authentication header in credentialless fixture")
        if self.headers.get("Upgrade", "").lower() == "websocket":
            with self.server.plan.lock:
                self.server.plan.websocket_attempts += 1
            self.send_response(426)
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
        else:
            super().do_GET()


def stop_native(process, rpc):
    if process is not None and process.poll() is None:
        process.stdin.close()
        process.wait(timeout=10)
    if rpc is not None:
        for reader in rpc.readers:
            reader.join(timeout=2)
            require(not reader.is_alive(), "native transport reader did not settle")
    require(process is not None and process.returncode == 0, "native App Server did not exit cleanly")


def run_case(binary, directory, case, catalog_bytes, original_model, expected_version):
    directory.mkdir()
    home, workspace, profile, temporary = (directory / name for name in ("codex", "workspace", "profile", "tmp"))
    for path in (home, workspace, profile, temporary):
        path.mkdir()
    result = {"case": case, "status": "failed", "cleanup_complete": False,
              "external_model": False, "auth_seeded": False}
    model = copy.deepcopy(original_model)
    if case == "missing_mapping":
        model.pop("multi_agent_reasoning_effort", None)
    elif case == "unsupported_mapping":
        model["supported_reasoning_levels"] = [level for level in model["supported_reasoning_levels"]
                                                if level["effort"] != model["multi_agent_reasoning_effort"]]
    elif case == "missing_ultra_support":
        model["supported_reasoning_levels"] = [level for level in model["supported_reasoning_levels"]
                                                if level["effort"] != "ultra"]
    elif case == "missing_persistent_support":
        model["supported_reasoning_levels"] = [level for level in model["supported_reasoning_levels"]
                                                if level["effort"] != "persistent"]
    elif case.startswith("ineligible_"):
        mapping = case.removeprefix("ineligible_")
        mapping = "unrecognized_fixture_effort" if mapping == "custom" else mapping
        model["multi_agent_reasoning_effort"] = mapping
        if not any(level["effort"] == mapping for level in model["supported_reasoning_levels"]):
            model["supported_reasoning_levels"].append({"effort": mapping, "description": "Invalid fixture mapping"})
    elif case == "required_non_v2_delegation":
        model["multi_agent_version"] = "v1"
    catalog_path = directory / "catalog.json"
    defective = case in ("missing_mapping", "unsupported_mapping", "missing_ultra_support",
                        "missing_persistent_support", "required_non_v2_delegation") or case.startswith("ineligible_")
    catalog_path.write_bytes(json.dumps({"models": [model]}).encode() if defective else catalog_bytes)
    events = queue.Queue()
    plan = Plan(case, events, original_model["multi_agent_reasoning_effort"], original_model["slug"])
    server = server_thread = process = rpc = None
    required = case != "generic_max_unchanged"
    persistent_case = case in PERSISTENT_CASES
    mixed = case.startswith("mixed_") or case == "configured_mixed_child_helper"
    expected_policy = (
        {"rootEffort": "persistent", "helperEffort": "persistent"} if persistent_case
        else {"rootEffort": "ultra", "helperEffort": "max" if mixed else "ultra"} if required
        else None
    )
    provider = "openai" if case == "valid_catalog_compaction" else PROVIDER
    deadline = time.monotonic() + 180
    initialized_records = []
    try:
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        # server_close joins every accepted request before the final census.
        server.daemon_threads = False
        server.plan = plan
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        provider_config = (
            '[model_providers.' + PROVIDER + ']\nname = "Offline Ultra fixture"\n'
            f'base_url = "http://127.0.0.1:{server.server_address[1]}/v1"\n'
            'wire_api = "responses"\nrequires_openai_auth = false\nsupports_websockets = false\n'
            'request_max_retries = 0\nstream_max_retries = 0\n'
        ) if provider == PROVIDER else ""
        (home / "config.toml").write_text(
            "model = " + json.dumps(original_model["slug"]) + "\n"
            "model_reasoning_effort = " + json.dumps("persistent" if persistent_case else "ultra" if required else "max") + "\n"
            "model_catalog_json = " + json.dumps(str(catalog_path)) + "\n"
            'model_provider = "' + provider + '"\napproval_policy = "never"\nsandbox_mode = "read-only"\n'
            + (f'openai_base_url = "http://127.0.0.1:{server.server_address[1]}/v1"\n' if provider == "openai" else "") +
            'cli_auth_credentials_store = "file"\nproject_root_markers = []\n'
            '[features]\nplugins = false\nremote_plugin = false\n'
            + ('[features.multi_agent_v2]\nmulti_agent_mode_hint_text = "Fixture disables proactive delegation."\n'
               if case == "required_proactive_mode_override" else '') +
            '[agents]\nmax_threads = 9223372036854775807\nmax_depth = 2\n'
            + ('enabled = false\n' if case == "required_disabled_delegation" else '') +
            '[apps._default]\nenabled = false\n[shell_environment_policy]\ninherit = "none"\n'
            + provider_config, encoding="utf-8")
        env = {"CODEX_HOME": str(home), "HOME": str(profile), "USERPROFILE": str(profile),
               "TMPDIR": str(temporary), "TMP": str(temporary), "TEMP": str(temporary),
               "PATH": "/usr/bin:/bin", "USER": "fixture"}
        if required:
            env["CODEX_RH_ROOT_REASONING_EFFORT"] = expected_policy["rootEffort"]
            env["CODEX_RH_HELPER_REASONING_EFFORT"] = expected_policy["helperEffort"]
        if case == "incomplete_process_policy":
            del env["CODEX_RH_HELPER_REASONING_EFFORT"]
        elif case == "invalid_process_policy":
            env["CODEX_RH_HELPER_REASONING_EFFORT"] = "unknown_fixture_effort"

        def launch():
            nonlocal process, rpc, events
            events = queue.Queue()
            plan.events = events
            process = subprocess.Popen([str(binary), "app-server", "--stdio", "--strict-config"],
                cwd=workspace, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1)
            rpc = support.RPC(process, events, deadline)
            initialize_reply = rpc.exchange("initialize", {
                "clientInfo": {"name": "offline_ultra_fixture", "version": "1"},
                "capabilities": {"experimentalApi": True}})
            if case in ("incomplete_process_policy", "invalid_process_policy"):
                require("error" in initialize_reply and
                        "required reasoning policy" in json.dumps(initialize_reply["error"]),
                        "invalid process policy was admitted or rejected for an unrelated reason")
                result["initialize_rejection"] = initialize_reply["error"]
                return False
            require("error" not in initialize_reply, "initialize rejected: " + json.dumps(initialize_reply.get("error")))
            initialized = initialize_reply["result"]
            transport.require_native_version(initialized, expected_version)
            require(initialized.get("rhUltraEffortPolicy") == POLICY, "actual native process lacks Ultra policy")
            require(initialized.get("rhReasoningPolicy") == expected_policy,
                    "actual native process has wrong required reasoning policy")
            require(Path(initialized.get("codexHome", "")).resolve() == home, "native home is not isolated")
            initialized_records.append({"rhUltraEffortPolicy": initialized["rhUltraEffortPolicy"],
                                        "rhReasoningPolicy": initialized["rhReasoningPolicy"]})
            rpc.send({"method": "initialized"})
            return True

        def complete(thread, *, expected="completed", effort=None, model_override=None):
            params = {"threadId": thread, "input": [{"type": "text", "text": SENTINELS["root"], "text_elements": []}]}
            if effort is not None:
                params["effort"] = effort
            if model_override is not None:
                params["model"] = model_override
            started = rpc.exchange("turn/start", params)
            if "error" in started:
                require(expected == "failed", "valid native turn rejected")
                require(any(term in json.dumps(started["error"]) for term in ("Ultra", "Persistent", "required reasoning policy")),
                        "turn rejected for an unrelated reason")
                result.setdefault("rejections", []).append(started["error"])
                return
            completed = rpc.receive(lambda item: item.get("method") == "turn/completed" and
                                    item.get("params", {}).get("threadId") == thread)
            turn = completed["params"]["turn"]
            require(turn.get("status") == expected, "native turn terminal status differs: " + json.dumps(turn))
            if expected == "failed":
                require(any(term in json.dumps(turn.get("error")) for term in ("Ultra", "Persistent", "required reasoning policy")),
                        "turn failed for an unrelated reason")
                result.setdefault("rejections", []).append(turn.get("error"))

        if not launch():
            result.update(status="passed", initialized_processes=[])
            stop_native(process, rpc)
            return result
        start_params = {"model": original_model["slug"], "modelProvider": provider,
                        "cwd": str(workspace), "approvalPolicy": "never", "sandbox": "read-only"}
        if case == "required_config_override":
            start_params["config"] = {"model_reasoning_effort": "medium"}
        root = rpc.request("thread/start", start_params)["thread"]["id"]
        result["root_thread_id"] = root
        if case in ("valid_catalog_fresh_resume", "required_resume_override"):
            complete(root)
            require(plan.request_count == 1, "fresh turn did not issue exactly one request")
            stop_native(process, rpc)
            process = rpc = None
            launch()
            resumed = rpc.request("thread/resume", {"threadId": root, "cwd": str(workspace)})
            require(resumed["thread"]["id"] == root, "resume changed native thread identity")
            complete(root, expected="failed" if case == "required_resume_override" else "completed",
                     effort="medium" if case == "required_resume_override" else None)
            require(plan.request_count == (1 if case == "required_resume_override" else 2),
                    "resume emitted an unexpected request or silently downgraded")
            result["cold_process_resume"] = True
        elif case == "valid_catalog_compaction":
            complete(root)
            plan.compacting = True
            rpc.request("thread/compact/start", {"threadId": root})
            terminal = rpc.receive(lambda item: item.get("method") == "turn/completed" and
                                   item.get("params", {}).get("threadId") == root)
            require(terminal["params"]["turn"]["status"] == "completed", "compaction turn failed")
            require(plan.request_count == 2 and plan.observed[-1]["phase"] == "compaction",
                    "compaction did not issue its intended Ultra request")
            plan.compacting = False
            complete(root)
            result["compaction"] = {"route": "production_default_remote_compaction_v2_responses",
                                    "continued_after_compaction": True}
        elif case in ("inherited_child_helper", "configured_mixed_child_helper", "valid_persistent_root_and_helper"):
            require(original_model.get("multi_agent_version") == "v2", "fixture requires actual catalog V2")
            complete(root)
            expected_children = 2
            children = []
            while len(children) < expected_children:
                event = rpc.receive(lambda item: item.get("method") == "turn/completed" and
                                    item.get("params", {}).get("threadId") != root)
                params = event["params"]
                require(params["turn"]["status"] == ("completed" if expected_children == 2 else "failed"),
                        "child did not honor expected reasoning outcome")
                require(params["threadId"] not in children, "duplicate child terminal event")
                children.append(params["threadId"])
            result["child_thread_ids"] = children
            actors = {item["actor"] for item in plan.observed}
            require(actors == ({"root", "child", "helper"} if expected_children == 2 else {"root"}),
                    "native child/helper inference census differs")
            if expected_children == 2:
                parents = {}
                for child in children:
                    read = rpc.request("thread/read", {"threadId": child, "includeTurns": False})["thread"]
                    parents[child] = read.get("parentThreadId")
                require(list(parents.values()).count(root) == 1 and
                        any(parent in children for parent in parents.values()), "native depth-two lineage differs")
                result["lineage"] = parents
            result["spawn_outputs"] = plan.spawn_outputs
        elif case in ("required_child_override", "mixed_wrong_child", "persistent_child_override"):
            complete(root)
            require(len(plan.spawn_outputs) == 1 and
                    "required reasoning policy" in json.dumps(plan.spawn_outputs[0]["output"]),
                    "incompatible child override was not rejected by the native spawn policy")
        elif case == "generic_max_unchanged":
            complete(root)
            require(plan.request_count == 1, "generic Max request count differs")
        else:
            complete(root, expected="failed", effort=("medium" if case in ("required_turn_override", "persistent_turn_override") else
                                                       "max" if case == "mixed_wrong_root" else None),
                     model_override="unknown-ultra-fixture-model" if case == "required_model_override" else None)
            require(plan.request_count == 0, "invalid Ultra/Persistent configuration reached HTTP")
        result.update(status="passed", initialized_processes=initialized_records)
        stop_native(process, rpc)
    except Exception as exc:
        result["failure"] = str(exc)
    finally:
        support.cleanup(directory, process, rpc, server, server_thread, result)
        # Make the final claim only after native exit and fixture settlement:
        # a late request or failed provider assertion must not disappear behind
        # an already observed turn/completed event.
        try:
            require(not plan.failures, "loopback request validation failed: " + json.dumps(plan.failures))
            require(plan.http_post_count == plan.request_count,
                    "HTTP request rejected before request-body validation")
            expected_counts = {
                "valid_catalog_fresh_resume": {"root": 2},
                "valid_catalog_compaction": {"root": 3},
                "required_resume_override": {"root": 1},
                "generic_max_unchanged": {"root": 1},
                "inherited_child_helper": {"root": 2, "child": 2, "helper": 1},
                "required_child_override": {"root": 2},
                "configured_mixed_child_helper": {"root": 2, "child": 2, "helper": 1},
                "mixed_wrong_child": {"root": 2},
                "valid_persistent_root_and_helper": {"root": 2, "child": 2, "helper": 1},
                "persistent_child_override": {"root": 2},
            }.get(case, {})
            actual_counts = {}
            for item in plan.observed:
                actor = item["actor"]
                actual_counts[actor] = actual_counts.get(actor, 0) + 1
            require(actual_counts == expected_counts, "final settled HTTP request census differs")
        except Exception as exc:
            result["status"] = "failed"
            result.setdefault("failure", str(exc))
            result["final_validation_failure"] = str(exc)
        result["requests"] = plan.observed
        result["request_failures"] = plan.failures
        result["request_count"] = plan.request_count
        result["http_post_count"] = plan.http_post_count
        result["websocket_attempts"] = plan.websocket_attempts
        result["catalog_sha256"] = hashlib.sha256(catalog_path.read_bytes()).hexdigest()
        (directory / "observation.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", type=Path, required=True)
    parser.add_argument("--work-root", type=Path, required=True)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--expected-version", required=True)
    args = parser.parse_args()
    require(sys.platform == "linux" and os.getuid() != 0, "RH staging unprivileged Linux only")
    binary = args.codex.resolve(strict=True)
    require(binary.is_file(), "native CLI must be an existing file")
    require(not args.work_root.exists() and not args.result.exists(), "fresh fixture/result required")
    catalog_bytes = args.catalog.read_bytes()
    catalog = json.loads(catalog_bytes)
    require(len(catalog["models"]) == 1, "qualification needs the exact single-model release catalog")
    original_model = catalog["models"][0]
    require(original_model["multi_agent_reasoning_effort"] == "xhigh", "reviewed catalog mapping changed")
    require(any(level["effort"] == "persistent" for level in original_model["supported_reasoning_levels"]),
            "reviewed catalog missing persistent reasoning effort")
    args.work_root.mkdir(parents=True)
    directory = args.work_root.resolve(strict=True)
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    cases = []
    for case in CASES:
        if STOP is not None or any(item["status"] != "passed" for item in cases):
            cases.append({"case": case, "status": "failed", "executed": False, "cleanup_complete": True,
                          "failure": "not started after interruption or unresolved fixture cleanup"})
        else:
            print(json.dumps({"event": "case_started", "case": case}), flush=True)
            cases.append(run_case(binary, directory / case, case, catalog_bytes, original_model, args.expected_version))
            print(json.dumps({"event": "case_completed", "case": case,
                              "status": cases[-1]["status"]}), flush=True)
    passed = sum(case["status"] == "passed" for case in cases)
    with binary.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    result = {"schema": SCHEMA, "name": NAME, "status": "passed" if passed == len(CASES) else "failed",
              "passed": passed, "failed": len(CASES) - passed, "ignored": 0,
              "rh_ultra_effort_policy": POLICY, "catalog_sha256": hashlib.sha256(catalog_bytes).hexdigest(),
              "binary_sha256": digest, "cases": cases, "external_model": False,
              "execution_scope": "actual_native_catalog_mapping_and_process_required_ultra"}
    support.fresh_result(args.result, result)
    print(json.dumps({"name": NAME, "status": result["status"], "passed": passed,
                      "failed": result["failed"], "result": str(args.result)}), flush=True)
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
