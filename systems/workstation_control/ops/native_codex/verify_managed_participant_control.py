"""Opt-in actual-native managed cognition fence and original-command custody check.

Run only on RH staging as an unprivileged build user with non-loopback network
denied. The local Responses fixture chooses model calls; all participant, exec,
fence and owner-control effects must come from the selected native binary. No
account, production Host or database is used. The two disposable cases normally
take less than one minute in total; each has a 120-second fixture deadline and
its workloads self-limit at 90 seconds. These bounds are fixture limits only.

Original results and observations are retained. Cleanup cannot turn an observed
failure into a pass, and forced cleanup is reported as an unclean stop. This
check complements, and never replaces, verify_command_cancellation.py.
Natural completion must retain trusted descendant settlement; exact termination
without the original supervisor receipt must remain explicitly unestablished.
These direct-tool cases require an empty unresolved code-mode execution census;
the separate managed-participant.native.test.ts owns actual background-cell cases.
"""
from __future__ import annotations

import argparse
import hashlib
import http.server
import importlib.util
import json
import os
from pathlib import Path
import queue
import re
import shlex
import signal
import subprocess
import sys
import threading
import time

def load_support(name):
    source = Path(__file__).resolve().with_name(name + ".py")
    spec = importlib.util.spec_from_file_location(name, source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# The staging recipe uses Python -I -B: no search-path mutation or ambient import.
process_support = load_support("verify_command_cancellation")
transport = load_support("verify_dynamic_tool_inheritance")


NAME = "managed_participant_control_and_custody"
SCHEMA = "rh.managed_participant_control.v1"
CASES = ("non_tty_fence_and_custody", "pty_fence_and_custody")
PROVIDER = "managed_control_fixture"
STOP_SIGNAL = None
RUNNING_CASE = False
require = process_support.require


class FixtureInterrupted(Exception):
    pass


def request_stop(signum, _frame):
    global STOP_SIGNAL
    if STOP_SIGNAL is None:
        STOP_SIGNAL = signal.Signals(signum).name
        if RUNNING_CASE:
            raise FixtureInterrupted("fixture interrupted by " + STOP_SIGNAL)


class RPC(transport.RPC):
    """The existing native stdio transport, with a fixture-only finite deadline."""

    def __init__(self, process, events, deadline):
        self.deadline = deadline
        super().__init__(process, events)

    def receive(self, predicate):
        while True:
            for index, message in enumerate(self.pending):
                if predicate(message):
                    return self.pending.pop(index)
            remaining = self.deadline - time.monotonic()
            require(remaining > 0, "managed fixture deadline")
            try:
                message = self.events.get(timeout=remaining)
            except queue.Empty as exc:
                raise RuntimeError("managed fixture deadline") from exc
            if "fixture_error" in message:
                raise RuntimeError(message["fixture_error"])
            if predicate(message):
                return message
            self.pending.append(message)

    def exchange(self, method, params):
        self.sequence += 1
        request_id = "managed-fixture-client-" + str(self.sequence)
        self.send({"id": request_id, "method": method, "params": params})
        return self.receive(lambda item: item.get("id") == request_id)

    def request(self, method, params):
        message = self.exchange(method, params)
        require("error" not in message, method + " rejected: " + json.dumps(message.get("error")))
        require("result" in message, method + " returned no result")
        return message["result"]

    def rejected(self, method, params):
        message = self.exchange(method, params)
        require(isinstance(message.get("error"), dict), method + " unexpectedly admitted fenced action")
        return message["error"]


WORKER = '''import json,os,select,signal,sys,time
from pathlib import Path
marker=sys.argv[1]
directory=Path(sys.argv[2])
counter=0
stop=False
natural_finish=False
checkpoint_requests=0
checkpoint_records=0
stdin_buffer=b""
def record(event):
 value={"marker":marker,"event":event,"counter":counter,"pid":os.getpid()}
 with (directory/(marker+".jsonl")).open("a") as stream:
  stream.write(json.dumps(value)+"\\n");stream.flush();os.fsync(stream.fileno())
 print(json.dumps(value),flush=True)
def checkpoint(signum,frame):
 global checkpoint_requests
 checkpoint_requests+=1
def terminate(signum,frame):
 global stop
 stop=True
signal.signal(signal.SIGINT,checkpoint)
signal.signal(signal.SIGTERM,terminate)
record("started")
deadline=time.monotonic()+90
while not stop and time.monotonic()<deadline:
 if (directory/(marker+".finish")).is_file():
  natural_finish=True
  break
 counter+=1
 while checkpoint_records<checkpoint_requests:
  checkpoint_records+=1
  record("checkpoint")
 if len(sys.argv)>3:
  ready,_,_=select.select([0],[],[],.05)
  if ready:
   stdin_buffer+=os.read(0,4096)
   while b"\\n" in stdin_buffer:
    value,stdin_buffer=stdin_buffer.split(b"\\n",1)
    record("stdin:"+value.decode().rstrip("\\r"))
 else:time.sleep(.05)
 if counter%5==0:record("progress")
if stop:record("terminate")
record("terminated" if stop else "natural-finish" if natural_finish else "self-time-limit")
'''


def worker_events(workspace, marker):
    path = workspace / (marker + ".jsonl")
    if not path.exists():
        return []
    # A concurrent final write can leave only the final line incomplete.
    raw = path.read_text(encoding="utf-8")
    return [json.loads(line) for line in raw.splitlines(keepends=True) if line.endswith("\n")]


def await_condition(predicate, message, seconds=5):
    until = time.monotonic() + seconds
    while True:
        value = predicate()
        if value:
            return value
        require(time.monotonic() < until, message)
        time.sleep(.05)


def capture_command(directory, script, marker, app_pid):
    def observe():
        try:
            return process_support.command_tree(
                process_support.census(directory), script, marker, app_pid)
        except RuntimeError:
            return None
    return await_condition(observe, "native command ancestry was not observed: " + marker)


def original_alive(command, message):
    require(command and all(process_support.alive(item) for item in command), message)


def session_id(output):
    match = re.search(r"session (?:ID|id)[: ]+(\d+)", output)
    require(match, "exec did not yield its original native session: " + output[:2000])
    return int(match.group(1))


def final_event(actor):
    return {"type": "response.output_item.done", "item": {
        "type": "message", "id": actor + "-final", "role": "assistant",
        "content": [{"type": "output_text", "text": actor + " fixture turn complete"}]}}


def runtime_policy_text(actor):
    return "RUNTIME_POLICY_CONTEXT_" + actor.upper() + "_exact\nFixture runtime policy at developer authority."


def legacy_owner_text(actor):
    return "HELD_OWNER_INPUT_" + actor.upper() + "_exact"


def require_runtime_policy_context(body, actor):
    for expected, role in ((runtime_policy_text(actor), "developer"), (legacy_owner_text(actor), "user")):
        matches = [item for item in body.get("input", []) if isinstance(item, dict)
                   and item.get("type") == "message" and item.get("content") == [{"type": "input_text", "text": expected}]]
        require(len(matches) == 1 and matches[0].get("role") == role,
                "released inference lost, duplicated or changed canonical owner-input authority: " + role)


def require_held_assistant_context(body, actor):
    """Inspect parsed Responses input; JSON serialization escapes real newlines."""
    expected = "HELD_ASSISTANT_CONTEXT_" + actor.upper() + "_exact\nsecond line"
    matches = 0
    observed = []
    for item in body.get("input", []):
        if not isinstance(item, dict):
            continue
        content = item.get("content", [])
        if not isinstance(content, list):
            continue
        if (item.get("type") == "message" and item.get("role") == "assistant"
                and len(content) == 1 and isinstance(content[0], dict)
                and content[0].get("type") == "output_text"
                and content[0].get("text") == expected):
            matches += 1
        for part in content:
            if not isinstance(part, dict):
                continue
            text = part.get("text")
            if (isinstance(text, str) and "HELD_ASSISTANT_CONTEXT_" in text
                    and len(observed) < 8):
                observed.append({"type": item.get("type"), "role": item.get("role"),
                                 "content_type": part.get("type"), "text": text[:200]})
    require(matches == 1,
            "released inference did not retain exact held assistant context: "
            + json.dumps({"actor": actor, "exact_matches": matches,
                          "selected_marker_content": observed}, sort_keys=True))


def fresh_result(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def cleanup(directory, process, rpc, server, server_thread, result):
    """Reconcile only this fresh fixture's captured identities; preserve its files."""
    result["cleanup"] = []
    result["unclean_stop"] = False
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            result["unclean_stop"] = True
            result.setdefault("cleanup_errors", []).append("App Server did not stop on TERM")
    for signum in (signal.SIGTERM, signal.SIGKILL):
        current = [item for item in process_support.census(directory) if item["state"] != "Z"]
        if current:
            # Needing direct fixture-process cleanup is not native custody success.
            result["unclean_stop"] = True
        for item in reversed(current):
            try:
                if process_support.exact_signal(item, signum):
                    result["cleanup"].append({"pid": item["pid"], "start_ticks": item["start_ticks"],
                                              "signal": signum.name})
            except ProcessLookupError:
                pass
            except OSError as exc:
                result.setdefault("cleanup_errors", []).append(str(exc))
        until = time.monotonic() + 2
        while any(process_support.alive(item) for item in current) and time.monotonic() < until:
            time.sleep(.05)
    if process is not None:
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            result.setdefault("cleanup_errors", []).append("owned App Server did not reap")
        result["native_exit_code"] = process.poll()
    if server is not None:
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)
        if server_thread.is_alive():
            result.setdefault("cleanup_errors", []).append("loopback server did not close")
    if rpc is not None:
        for reader in rpc.readers:
            reader.join(timeout=2)
            if reader.is_alive():
                result.setdefault("cleanup_errors", []).append("native transport reader did not close")
        result["stderr_tail"] = rpc.stderr.decode(errors="replace")
    result["cleanup_remaining"] = process_support.census(directory)
    result["cleanup_complete"] = not result["cleanup_remaining"] and not result.get("cleanup_errors")
    if not result["cleanup_complete"] or result["unclean_stop"]:
        result["status"] = "failed"


def run_case(binary, directory, case, expected_version):
    global RUNNING_CASE
    directory.mkdir()
    home, workspace, profile, temporary = (
        directory / name for name in ("codex", "workspace", "home", "tmp"))
    for path in (home, workspace, profile, temporary):
        path.mkdir()
    script = workspace / "fixture_worker.py"
    script.write_text(WORKER, encoding="utf-8")
    tty = case == "pty_fence_and_custody"
    deadline = time.monotonic() + 120
    events = queue.Queue()
    gate = threading.Event()
    process = rpc = server = server_thread = None
    result = {"case": case, "status": "failed", "cleanup_complete": False,
              "scope": "actual_native_managed_control_and_original_session",
              "external_model": False, "db_opened": False, "observations": {},
              "operations": [], "runtime_policy_input": {
                  "version": 1, "status": "pending", "actors": [],
                  "canonical_developer_messages": 0, "provider_developer_observations": 0,
                  "reconcile_no_duplicates": False, "kind_mismatch_rejections": 0,
                  "held_provider_requests": 0, "legacy_user_role_verified": False}}
    log = (directory / "observations.jsonl").open("x", encoding="utf-8", buffering=1)

    def emit(phase, **fields):
        record = {"phase": phase, "monotonic": time.monotonic(), **fields}
        log.write(json.dumps(record, sort_keys=True) + "\n")
        log.flush()
        print(json.dumps({"case": case, **record}, sort_keys=True), flush=True)

    class Plan:
        def __init__(self):
            self.events = events
            self.request_count = 0
            self.stages = set()
            self.commands = {}
            self.runtime_policy_actors = set()
            self.lock = threading.Lock()

        def response(self, body):
            prompt = transport.text(body.get("input", []))
            actor = "other" if "MANAGED_FIXTURE_OTHER" in prompt else "target"
            require_held_assistant_context(body, actor)
            require_runtime_policy_context(body, actor)
            sigterm = "MANAGED_FIXTURE_OTHER_SIGTERM" in prompt
            probe = not sigterm and "MANAGED_FIXTURE_OTHER_PROBE" in prompt
            require(actor == "other" or "MANAGED_FIXTURE_TARGET" in prompt,
                    "unrecognized fixture model request")
            call = "other-sigterm" if sigterm else ("other-probe" if probe else actor + "-launch")
            output = transport.output_for(body, call)
            stage = call + (":result" if output is not None else ":call")
            with self.lock:
                self.request_count += 1
                self.runtime_policy_actors.add(actor)
                require(stage not in self.stages, "unexpected repeated model stage: " + stage)
                self.stages.add(stage)
            require(time.monotonic() < deadline, "managed model fixture deadline")
            if output is None:
                names = {item.get("name") for item in body.get("tools", [])}
                require("exec_command" in names, "actual unified exec tool missing")
                worker_marker = "other-sigterm" if sigterm else actor
                command = ("python3 -I -B -c 'print(\"other-participant-continued\")'" if probe else
                           ("trap '' TERM; " if sigterm else "") +
                           "python3 -I -B -u " + shlex.quote(str(script)) + " " + worker_marker + " " +
                           shlex.quote(str(workspace)) + (" --stdin" if tty else "") +
                           '; fixture_status=$?; exit "$fixture_status"')
                self.commands[call] = command
                return transport.function(call, "exec_command", {
                    "cmd": command, "shell": "/usr/bin/bash", "login": False,
                    "tty": tty and not probe, "workdir": str(workspace),
                    "yield_time_ms": 1000, "max_output_tokens": 1000})
            output = process_support.text_output(output)
            if probe:
                require("other-participant-continued" in output and "code 0" in output,
                        "other participant did not complete its new command")
                result["other_probe_output"] = output
                return final_event("other-probe")
            native_session = session_id(output)
            ready_key = "other-sigterm" if sigterm else actor
            events.put({"fixture_ready": ready_key, "session_id": native_session, "output": output,
                        "source_command": self.commands[call]})
            if sigterm:
                return final_event("other-sigterm")
            if actor == "other":
                return final_event(actor)
            require(gate.wait(timeout=max(0, deadline - time.monotonic())), "provider fence gate deadline")
            # A deliberate post-hold model attempt must be rejected at real
            # native tool admission. This target is never released afterwards.
            return transport.function("target-forbidden-action", "exec_command", {
                "cmd": "python3 -I -B -c 'from pathlib import Path; Path(\"forbidden-action\").touch()'",
                "shell": "/usr/bin/bash", "login": False, "tty": False,
                "workdir": str(workspace), "yield_time_ms": 1000, "max_output_tokens": 1000})

    plan = Plan()
    RUNNING_CASE = True
    try:
        if STOP_SIGNAL is not None:
            raise FixtureInterrupted("fixture interrupted by " + STOP_SIGNAL)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), transport.Handler)
        server.daemon_threads = True
        server.plan = plan
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        (home / "config.toml").write_text(
            'model = "gpt-5.4"\nmodel_provider = "' + PROVIDER + '"\n'
            'approval_policy = "never"\nsandbox_mode = "workspace-write"\n'
            'cli_auth_credentials_store = "file"\nproject_root_markers = []\n'
            '[features]\nunified_exec = true\ngoals = true\nplugins = false\nremote_plugin = false\n'
            '[apps._default]\nenabled = false\n[shell_environment_policy]\ninherit = "none"\n'
            'ignore_default_excludes = false\nset = { PATH = "/usr/bin:/bin" }\n'
            '[model_providers.' + PROVIDER + ']\nname = "Offline managed control fixture"\n'
            f'base_url = "http://127.0.0.1:{server.server_address[1]}/v1"\n'
            'wire_api = "responses"\nrequires_openai_auth = false\nsupports_websockets = false\n'
            'request_max_retries = 0\nstream_max_retries = 0\n', encoding="utf-8")
        env = {"CODEX_HOME": str(home), "HOME": str(profile), "USERPROFILE": str(profile),
               "TMPDIR": str(temporary), "TMP": str(temporary), "TEMP": str(temporary),
               "PATH": "/usr/bin:/bin", "USER": "fixture"}
        process = subprocess.Popen([str(binary), "app-server", "--stdio", "--strict-config"],
            cwd=workspace, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1)
        rpc = RPC(process, events, deadline)
        initialized = rpc.request("initialize", {
            "clientInfo": {"name": "offline_managed_control_fixture", "version": "1"},
            "capabilities": {"experimentalApi": True}})
        transport.require_native_version(initialized, expected_version)
        require(Path(initialized.get("codexHome", "")).resolve() == home, "native home is not isolated")
        rpc.send({"method": "initialized"})
        participants = {}

        def control(actor, action):
            participant = participants[actor]
            response = rpc.request("thread/managed/control", {
                "threadId": participant["thread_id"], "executionId": participant["execution_id"],
                "action": action})
            require(not response.get("unsupportedReason"),
                    "native managed control is unsupported: " + str(response.get("unsupportedReason")))
            require(response.get("executionId") == participant["execution_id"] and
                    isinstance(response.get("custodyId"), str) and response["custodyId"],
                    "managed control omitted exact execution/custody identity")
            require(response.get("managedContinuation") == "compare_and_start_v1",
                    "native runtime cannot conditionally start an ordinary managed turn")
            if "custody_id" in participant:
                require(response["custodyId"] == participant["custody_id"],
                        "original native custody identity changed")
            else:
                require(action == "bind", "custody identity was not established by binding")
                participant["custody_id"] = response["custodyId"]
            sequence = response.get("commandSequence")
            require(type(sequence) is int and sequence >= participant.get("command_sequence", 0),
                    "native command registration sequence is missing, negative, or moved backwards")
            participant["command_sequence"] = sequence
            calls = response.get("admittedToolCalls")
            require(isinstance(calls, list) and type(response.get("admittedTools")) is int and
                    len(calls) == response["admittedTools"],
                    "admitted tool census differs from exact admitted call identities")
            for call in calls:
                require(all(isinstance(call.get(key), str) and call[key]
                            for key in ("turnId", "callId", "toolName")) and
                        call.get("handler") in ("other", "dynamic", "code_mode_execute", "code_mode_wait"),
                        "native admitted tool lacks its actual dispatch identity")
            unresolved = response.get("unresolvedCodeModeExecutions")
            require(isinstance(unresolved, list), "native control omitted unresolved code-mode execution census")
            identities = set()
            for execution in unresolved:
                require(isinstance(execution, dict) and set(execution) == {"turnId", "callId", "cellId"} and
                        all(isinstance(execution[key], str) and execution[key] for key in ("turnId", "callId")) and
                        (execution["cellId"] is None or isinstance(execution["cellId"], str) and execution["cellId"]),
                        "unresolved code-mode execution lacks its exact native identity")
                key = (execution["turnId"], execution["callId"])
                require(key not in identities, "unresolved code-mode execution identity is duplicated")
                identities.add(key)
            require(not unresolved, "direct-tool fixture unexpectedly retains unresolved code-mode execution")
            return response

        def start_turn(actor, text):
            return rpc.request("turn/start", {"threadId": participants[actor]["thread_id"],
                "input": [{"type": "text", "text": text, "text_elements": []}]})

        def continuation(actor, predecessor, text):
            participant = participants[actor]
            return {"threadId": participant["thread_id"], "clientUserMessageId": case + ":" + text,
                    "input": [{"type": "text", "text": text, "text_elements": []}],
                    "managedContinuation": {"executionId": participant["execution_id"],
                                            "custodyId": participant["custody_id"],
                                            "afterTurnId": predecessor}}

        def refused_continuation(params, message="managed continuation was not submitted"):
            error = rpc.rejected("turn/start", params)
            require(error.get("code") == -32600 and error.get("message") == message,
                    "conditional turn lacked an exact pre-submission refusal: " + str(error))

        def start_continuation(params):
            turn = rpc.request("turn/start", params)["turn"]
            require(turn["id"] and turn["id"] != params["managedContinuation"]["afterTurnId"],
                    "managed continuation did not start a new turn")
            event = rpc.receive(lambda item: item.get("method") == "item/started" and
                                item.get("params", {}).get("threadId") == params["threadId"] and
                                item["params"].get("turnId") == turn["id"] and
                                item["params"].get("item", {}).get("type") == "userMessage")
            message = event["params"]["item"]
            require(message.get("clientId") == params["clientUserMessageId"] and
                    [part.get("text") for part in message["content"]] == [params["input"][0]["text"]],
                    "managed turn lost the original client ID or changed the user text")
            return turn["id"]

        def complete_turn(actor):
            completed = rpc.receive(lambda item: item.get("method") == "turn/completed" and
                                    item.get("params", {}).get("threadId") == participants[actor]["thread_id"])
            require(completed["params"]["turn"]["status"] == "completed", actor + " turn failed")

        def append_held_context(actor, text, *, fresh=False):
            participant = participants[actor]
            before = control(actor, "read")
            model_requests_before = plan.request_count
            items = [{"type": "message", "role": "assistant",
                      "content": [{"type": "output_text", "text": text}]}]
            ordinary = {"threadId": participant["thread_id"], "items": items}
            binding = {"executionId": participant["execution_id"], "custodyId": participant["custody_id"]}
            require(rpc.rejected("thread/inject_items", ordinary).get("code") == -32600,
                    "ordinary held injection was not rejected")
            require(rpc.rejected("thread/inject_items", {**ordinary, "managedContext": {
                **binding, "custodyId": binding["custodyId"] + ":wrong"}}).get("code") == -32600,
                    "wrong-custody context was not rejected")
            require(rpc.rejected("thread/inject_items", {**ordinary, "managedContext": binding,
                "items": [{"type": "message", "role": "user",
                           "content": [{"type": "input_text", "text": "must-not-append"}]}]}).get("code") == -32600,
                    "managed assistant context admitted a user item")
            rpc.request("thread/inject_items", {**ordinary, "managedContext": binding})
            require(control(actor, "read") == before, "context append changed held cognition or custody")
            metadata = rpc.request("thread/read", {"threadId": participant["thread_id"], "includeTurns": False})["thread"]
            path = Path(metadata["path"]).resolve()
            require(path.is_file() and path.is_relative_to(home), "held context did not materialize original fixture history")
            rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
            matches = [row["payload"] for row in rows if row.get("type") == "response_item" and
                       row.get("payload", {}).get("content") == items[0]["content"]]
            require(len(matches) == 1 and matches[0].get("role") == "assistant",
                    "held context was absent, duplicated, changed or assigned another role")
            require(not any(row.get("payload", {}).get("content") == [{"type": "input_text", "text": "must-not-append"}]
                            for row in rows), "rejected context changed canonical history")
            if fresh:
                require(plan.request_count == model_requests_before, "context append activated inference")
                require(not any(row.get("type") == "event_msg" and
                                row.get("payload", {}).get("type") == "task_started" for row in rows),
                        "fresh context append started a turn")
                require(any(row.get("type") == "world_state" for row in rows) and
                        any(row.get("type") == "turn_context" for row in rows),
                        "first assistant context omitted its required canonical prefix")
            result.setdefault("held_context", []).append({"actor": actor, "fresh": fresh,
                "assistant_bytes": len(text.encode("utf-8")), "canonical_matches": len(matches), "held": True})

        def append_held_runtime_policy(actor):
            participant = participants[actor]
            before = control(actor, "read")
            before_requests = plan.request_count
            require(before["held"] and before["activeInference"] == 0 and before["admittedTools"] == 0,
                    "runtime policy fixture did not begin with settled held admission")
            text = runtime_policy_text(actor)
            operands = {"threadId": participant["thread_id"], "executionId": participant["execution_id"],
                        "custodyId": participant["custody_id"], "deliveryId": case + ":policy:" + actor,
                        "text": text, "inputKind": "runtime_policy"}
            prepared = rpc.request("thread/managed/input", {**operands, "action": "prepare"})
            locator = prepared.get("locator", {})
            require(prepared.get("state") == "prepared" and prepared.get("inputKind") == "runtime_policy"
                    and locator.get("version") == 1 and locator.get("inputKind") == "runtime_policy"
                    and all(locator.get(key) == operands[key] for key in ("threadId", "executionId", "custodyId", "deliveryId")),
                    "runtime policy preparation did not bind original input kind and identity")
            append = {**operands, "action": "append", "locator": locator}
            missing_request_kind = dict(append)
            del missing_request_kind["inputKind"]
            missing_locator_kind = {key: value for key, value in locator.items() if key != "inputKind"}
            for denied in (missing_request_kind, {**append, "locator": missing_locator_kind}):
                require(rpc.rejected("thread/managed/input", denied).get("code") == -32600,
                        "runtime policy append accepted a different prepared kind")
                result["runtime_policy_input"]["kind_mismatch_rejections"] += 1
            unknown_kind = rpc.rejected("thread/managed/input", {**operands, "action": "prepare", "inputKind": "user"})
            require(unknown_kind.get("code") in (-32600, -32602), "managed input kind is not a closed native enum")

            def accepted(response):
                require(response.get("state") == "accepted" and response.get("inputKind") == "runtime_policy"
                        and response.get("contextApplied") is True and response.get("turnId") is None
                        and response.get("source") == "canonical_history"
                        and response.get("nativeItemId") == locator["nativeItemId"]
                        and all(response.get(key) == operands[key] for key in ("threadId", "executionId", "custodyId", "deliveryId")),
                        "runtime policy receipt changed original identity, authority or context application")

            accepted(rpc.request("thread/managed/input", append))
            for _ in range(2):
                accepted(rpc.request("thread/managed/input", {**append, "action": "reconcile", "limit": 64}))
            accepted(rpc.request("thread/managed/input", append))
            disguised_user = rpc.request("thread/managed/input", {
                **missing_request_kind, "action": "read", "locator": missing_locator_kind, "limit": 64})
            require(disguised_user.get("state") == "unknown" and disguised_user.get("contextApplied") is not True,
                    "canonical scan accepted developer policy as historical user input")
            result["runtime_policy_input"]["kind_mismatch_rejections"] += 1

            legacy = {"threadId": participant["thread_id"], "executionId": participant["execution_id"],
                      "custodyId": participant["custody_id"], "deliveryId": case + ":legacy-user:" + actor,
                      "text": legacy_owner_text(actor)}
            legacy_prepared = rpc.request("thread/managed/input", {**legacy, "action": "prepare"})
            legacy_locator = legacy_prepared.get("locator", {})
            require("inputKind" not in legacy_prepared and "inputKind" not in legacy_locator,
                    "historical user-input preparation changed its wire shape")
            legacy_response = rpc.request("thread/managed/input", {**legacy, "action": "append", "locator": legacy_locator})
            require(legacy_response.get("state") == "accepted" and legacy_response.get("contextApplied") is True
                    and "inputKind" not in legacy_response, "historical user input no longer applies unchanged")
            metadata = rpc.request("thread/read", {"threadId": participant["thread_id"], "includeTurns": False})["thread"]
            source = Path(metadata["path"]).resolve()
            require(source.is_file() and source.is_relative_to(home), "policy input escaped original canonical source")
            rows = [json.loads(line) for line in source.read_text(encoding="utf-8").splitlines() if line]
            for expected, role in ((text, "developer"), (legacy["text"], "user")):
                matches = [row["payload"] for row in rows if row.get("type") == "response_item"
                           and row.get("payload", {}).get("content") == [{"type": "input_text", "text": expected}]]
                require(len(matches) == 1 and matches[0].get("role") == role,
                        "canonical owner input was duplicated or assigned the wrong authority: " + role)
            require(control(actor, "read") == before and plan.request_count == before_requests,
                    "held runtime policy delivery changed custody or started inference")
            proof = result["runtime_policy_input"]
            proof["actors"].append(actor)
            proof["canonical_developer_messages"] += 1
            emit("held_runtime_policy_input_verified", actor=actor, input_kind="runtime_policy",
                 canonical_role="developer", canonical_matches=1, held_provider_requests=0)

        # Keep lifecycle-only Goal checks separate from the command participants:
        # their existing model stages and manual turns must remain unchanged.
        goal_actor = "goal-control"
        goal_thread = rpc.request("thread/start", {
            "model": "gpt-5.4", "modelProvider": PROVIDER, "cwd": str(workspace),
            "approvalPolicy": "never", "sandbox": "workspace-write"})["thread"]["id"]
        goal_objective = "Offline held Goal lifecycle control; do not run inference."
        goal_budget = 100000
        initial_goal = rpc.request("thread/goal/set", {
            "threadId": goal_thread, "objective": goal_objective,
            "tokenBudget": goal_budget, "status": "paused"})["goal"]
        require(initial_goal["threadId"] == goal_thread and initial_goal["objective"] == goal_objective and
                initial_goal["tokenBudget"] == goal_budget and initial_goal["status"] == "paused" and
                initial_goal["tokensUsed"] == 0 and initial_goal["timeUsedSeconds"] == 0,
                "control-only Goal was not created paused with its exact objective and budget")
        participants[goal_actor] = {"thread_id": goal_thread, "execution_id": case + ":" + goal_actor}
        goal_control = control(goal_actor, "bind")
        require(goal_control["held"] is True and goal_control["activeInference"] == 0 and
                goal_control["admittedTools"] == 0 and goal_control["activeOwnerOperations"] == 0 and
                goal_control["commandSequence"] == 0,
                "control-only Goal did not bind with empty held native cognition")
        initial_turns = rpc.request("thread/turns/list", {
            "threadId": goal_thread, "limit": 1, "sortDirection": "desc"})
        require(initial_turns.get("data") == [] and initial_turns.get("nextCursor") is None and
                plan.request_count == 0, "creating the paused Goal activated a turn or provider request")
        goal_fixed = {key: value for key, value in initial_goal.items() if key not in ("status", "updatedAt")}
        goal_observation = {"thread_id": goal_thread, "execution_id": participants[goal_actor]["execution_id"],
                            "custody_id": participants[goal_actor]["custody_id"],
                            "initial_goal": initial_goal, "initial_control": goal_control,
                            "accepted": [], "rejected": [], "native_v2_subagent_exercised": False}
        result["held_goal_control"] = goal_observation

        def unchanged_goal_cognition():
            require(control(goal_actor, "read") == goal_control,
                    "held Goal control changed native admission, custody or cognition counters")
            turns = rpc.request("thread/turns/list", {
                "threadId": goal_thread, "limit": 1, "sortDirection": "desc"})
            require(turns == initial_turns and plan.request_count == 0,
                    "held Goal control started a turn or provider request")

        for status, origin in (("paused", {}), ("usageLimited", {"origin": "automatic"}), ("paused", {})):
            changed_goal = rpc.request("thread/goal/set", {"threadId": goal_thread, "status": status, **origin})["goal"]
            require(changed_goal["status"] == status and
                    {key: value for key, value in changed_goal.items() if key not in ("status", "updatedAt")} == goal_fixed,
                    "pure held Goal status update changed objective, budget, identity or usage")
            require(rpc.request("thread/goal/get", {"threadId": goal_thread})["goal"] == changed_goal,
                    "pure held Goal status update was not retained by its actual owner")
            unchanged_goal_cognition()
            goal_observation["accepted"].append(changed_goal)

        # Even an explicit null budget is a mutation, not omission. No general
        # Goal write gains admission merely by accompanying it with a pause.
        forbidden_goal_changes = (
            ("active", {"status": "active"}),
            ("complete", {"status": "complete"}),
            ("blocked", {"status": "blocked"}),
            ("budgetLimited", {"status": "budgetLimited"}),
            ("objective", {"objective": goal_objective + " changed"}),
            ("objective_with_pause", {"objective": goal_objective + " changed", "status": "paused"}),
            ("numeric_budget_with_pause", {"tokenBudget": goal_budget + 1, "status": "paused"}),
            ("null_budget_with_usage_limit", {"tokenBudget": None, "status": "usageLimited"}),
            # A user-origin status change also writes user instructions in 0.169.
            ("user_origin_pause", {"status": "paused", "origin": "user"}),
            ("empty_mutation", {}),
        )
        for label, change in forbidden_goal_changes:
            error = rpc.rejected("thread/goal/set", {"threadId": goal_thread, **change})
            require(error.get("code") == -32600 and error.get("message") == "managed participant admission is held",
                    "held Goal mutation did not retain its admission guard: " + label)
            require(rpc.request("thread/goal/get", {"threadId": goal_thread})["goal"] == changed_goal,
                    "rejected held Goal mutation changed retained Goal: " + label)
            unchanged_goal_cognition()
            goal_observation["rejected"].append(label)
        error = rpc.rejected("thread/goal/clear", {"threadId": goal_thread})
        require(error.get("code") == -32600 and error.get("message") == "managed participant admission is held",
                "held Goal clear did not retain its admission guard")
        require(rpc.request("thread/goal/get", {"threadId": goal_thread})["goal"] == changed_goal,
                "rejected held Goal clear changed or removed the retained Goal")
        unchanged_goal_cognition()
        goal_observation["rejected"].append("clear")
        goal_observation.update(final_goal=changed_goal, final_control=control(goal_actor, "read"),
                                final_turns=initial_turns, provider_requests=plan.request_count)
        # The original app-server teardown owns this inert held Session. Remove
        # only its temporary fixture row before command-specific participant loops.
        del participants[goal_actor]
        emit("held_goal_lifecycle_verified", thread_id=goal_thread, provider_requests=0,
             accepted_statuses=[goal["status"] for goal in goal_observation["accepted"]],
             rejected_mutations=goal_observation["rejected"])


        for actor in ("other", "target"):
            thread_id = rpc.request("thread/start", {
                "model": "gpt-5.4", "modelProvider": PROVIDER, "cwd": str(workspace),
                "approvalPolicy": "never", "sandbox": "workspace-write", "historyMode": "paginated"})["thread"]["id"]
            participants[actor] = {"thread_id": thread_id, "execution_id": case + ":" + actor}
            bound = control(actor, "bind")
            require(bound["held"] is True and bound["executionId"] == participants[actor]["execution_id"],
                    "new binding did not begin held with exact execution identity")
            require(bound["commandSequence"] == 0, "new native binding already contains command registrations")
            append_held_context(actor, "HELD_ASSISTANT_CONTEXT_" + actor.upper() + "_exact\nsecond line", fresh=True)
            append_held_runtime_policy(actor)
            opening = continuation(actor, None, "MANAGED_FIXTURE_" + actor.upper())
            refused_continuation(opening, "managed participant admission is held")
            require(control(actor, "release")["held"] is False, "binding did not release")
            if actor == "other":
                condition = opening["managedContinuation"]
                for key in ("executionId", "custodyId"):
                    refused_continuation({**opening, "managedContinuation": {**condition, key: "wrong"}},
                                         "managed continuation requires exact root custody")
                for malformed in ({**opening, "input": []}, {**opening, "clientUserMessageId": ""}):
                    require(rpc.rejected("turn/start", malformed).get("code") == -32600,
                            "conditional turn accepted missing input or client identity")
                start_continuation(opening)
            else:
                start_turn(actor, "MANAGED_FIXTURE_TARGET")
            ready = rpc.receive(lambda item: item.get("fixture_ready") == actor)
            started = rpc.receive(lambda item: item.get("method") == "item/started" and
                                  item.get("params", {}).get("threadId") == thread_id and
                                  item.get("params", {}).get("item", {}).get("id") == actor + "-launch")
            item = started["params"]["item"]
            listed = rpc.request("thread/backgroundTerminals/list", {"threadId": thread_id, "limit": 100})
            require(listed.get("nextCursor") is None, "unexpected native fixture terminal pagination")
            matches = [terminal for terminal in listed.get("data", []) if terminal.get("itemId") == item["id"]]
            require(item.get("type") == "commandExecution" and len(matches) == 1 and
                    matches[0].get("processId") == str(ready["session_id"]),
                    "native command item/session mapping differs")
            participants[actor].update(item_id=item["id"], process_id=matches[0]["processId"],
                                       turn_id=started["params"]["turnId"], launch_output=ready["output"],
                                       source_command=ready["source_command"],
                                       command=capture_command(directory, script, actor, process.pid))
            if actor == "other":
                complete_turn(actor)
        result["participants"] = participants
        require(participants["target"]["thread_id"] != participants["other"]["thread_id"],
                "fixture participants share an identity")
        # The target provider is still blocked at the gate. Even matching its
        # exact ID must refuse, never steer more user input into the live turn.
        refused_continuation(continuation("target", participants["target"]["turn_id"], "NO_STEER"))
        held = control("target", "hold")
        require(held["held"] is True and held["activeInference"] == 1 and held["admittedTools"] == 0
                and held["activeOwnerOperations"] == 0,
                "hold did not truthfully retain in-flight inference and yielded command")
        result["observations"]["held_with_inflight_inference"] = held
        gate.set()

        def held_at_tool_admission():
            state = control("target", "read")
            require(state["held"] is True and state["admittedTools"] == 0 and state["activeOwnerOperations"] == 0,
                    "held participant admitted a new tool")
            return state if (state["activeInference"] == 0 and state["blockedTools"] >= 1
                             and state["waitingInference"] >= 1) else None

        result["observations"]["held_at_new_tool_admission"] = await_condition(
            held_at_tool_admission, "post-hold tool was not rejected before further inference")
        require(not (workspace / "forbidden-action").exists(), "fenced model executed a fresh command")
        for actor in participants:
            original_alive(participants[actor]["command"], actor + " original command lost during fence")
        emit("cognition_fenced", target=participants["target"]["thread_id"],
             original_process_id=participants["target"]["process_id"])

        def operands(actor, action, suffix, **extra):
            participant = participants[actor]
            return {"threadId": participant["thread_id"], "executionId": participant["execution_id"],
                    "custodyId": participant["custody_id"],
                    "operationId": case + ":owner:" + actor + ":" + suffix,
                    "itemId": participant["item_id"], "processId": participant["process_id"],
                    "action": action, **extra}

        def owner_command(actor, action, suffix, *, expected_error=False, **extra):
            request = operands(actor, action, suffix, **extra)
            response = rpc.request("thread/managed/command", request)
            result["operations"].append({"request": request, "response": response})
            require(all(response.get(key) == request[key] for key in ("executionId", "custodyId", "operationId")),
                    "owner command response changed its original execution/custody/operation identity")
            if response.get("state") == "pending":
                require(isinstance(response.get("reason"), str) and response["reason"],
                        "uncertain owner operation omitted its reason")
                # An uncertain effect is reconciled by ID, never reissued.
                recovery_request = {"threadId": request["threadId"], "executionId": request["executionId"],
                                    "custodyId": request["custodyId"],
                                    "operationId": request["operationId"], "action": "readOperation"}
                response = rpc.request("thread/managed/command", recovery_request)
                result["operations"].append({"request": recovery_request, "response": response})
            snapshot = validate_response(actor, request, response, expected_error=expected_error)
            return request, response, snapshot

        def validate_response(actor, request, response, *, expected_error=False):
            participant = participants[actor]
            require(response.get("executionId") == participant["execution_id"] and
                    response.get("custodyId") == participant["custody_id"] and
                    response.get("operationId") == request["operationId"] and
                    response.get("state") == "completed",
                    "owner operation did not complete with exact attribution: " + json.dumps(response))
            snapshot = response.get("result", {})
            snapshot_keys = {"itemId", "processId", "turnId", "output", "totalOutputBytes", "omittedOutputBytes",
                             "outputScope", "snapshotMode", "exited", "exitCode", "descendantStatus",
                             "controlApplied", "sourceCommandMatches"}
            require(set(snapshot) in (snapshot_keys, snapshot_keys | {"error"}),
                    "owner command result exposes unexpected fields or omits its comparison result")
            if expected_error:
                require(isinstance(snapshot.get("error"), str) and snapshot["error"],
                        "conditional control did not report its known refusal")
            else:
                require(not snapshot.get("error"), "owner control returned a known failure: " + str(snapshot.get("error")))
            require(snapshot.get("itemId") == participant["item_id"] and
                    snapshot.get("processId") == participant["process_id"] and
                    snapshot.get("turnId") == participant["turn_id"],
                    "owner operation selected a different original native command")
            require(snapshot.get("outputScope") == "retained_head_tail_snapshot" and
                    isinstance(snapshot.get("output"), str) and
                    type(snapshot.get("totalOutputBytes")) is int and
                    type(snapshot.get("omittedOutputBytes")) is int and
                    0 <= snapshot["omittedOutputBytes"] <= snapshot["totalOutputBytes"] and
                    type(snapshot.get("exited")) is bool and
                    (snapshot.get("exitCode") is None or type(snapshot.get("exitCode")) is int) and
                    type(snapshot.get("controlApplied")) is bool and
                    snapshot.get("descendantStatus") in ("settled", "unestablished") and
                    snapshot.get("snapshotMode") == ("current" if request["action"] == "poll" else "operation"),
                    "owner command did not expose a bounded non-draining transcript snapshot")
            expected_match = (None if "expectedSourceCommand" not in request else
                              request["expectedSourceCommand"] == participant["source_command"])
            require("sourceCommandMatches" in snapshot and snapshot["sourceCommandMatches"] is expected_match,
                    "original source-command comparison differs from the exact submitted command")
            require(snapshot["controlApplied"] is (request["action"] != "poll" and not expected_error),
                    "owner control effect was not reported truthfully")
            return snapshot

        def reconcile(actor, request, response, replay=True, *, expected_error=False):
            recovery_request = {
                "threadId": request["threadId"], "executionId": request["executionId"],
                "custodyId": request["custodyId"],
                "operationId": request["operationId"], "action": "readOperation"}
            recovered = rpc.request("thread/managed/command", recovery_request)
            result["operations"].append({"request": recovery_request, "response": recovered})
            snapshot = validate_response(actor, request, recovered, expected_error=expected_error)
            if request["action"] == "poll":
                require(snapshot["totalOutputBytes"] >= response["result"]["totalOutputBytes"],
                        "readOperation lost retained original output")
            else:
                require(recovered == response, "readOperation changed the immutable control acknowledgement")
            if replay:
                replayed = rpc.request("thread/managed/command", request)
                result["operations"].append({"request": request, "response": replayed})
                replay_snapshot = validate_response(actor, request, replayed, expected_error=expected_error)
                if request["action"] == "poll":
                    require(replay_snapshot["totalOutputBytes"] >= snapshot["totalOutputBytes"],
                            "same poll operation lost current retained output")
                else:
                    require(replayed == response, "same operation replay did not return its immutable acknowledgement")
            return recovered

        def command_states(actor):
            participant = participants[actor]
            selectors = [{"itemId": participant["item_id"], "processId": participant["process_id"]},
                         {"itemId": "not-retained-fixture-item", "processId": participant["process_id"]}]
            request = {"threadId": participant["thread_id"], "executionId": participant["execution_id"],
                       "custodyId": participant["custody_id"], "commands": selectors}
            response = rpc.request("thread/managed/commandStates/read", request)
            result.setdefault("command_state_reads", []).append({"request": request, "response": response})
            require(set(response) == {"executionId", "custodyId", "commands"} and
                    response["executionId"] == participant["execution_id"] and
                    response["custodyId"] == participant["custody_id"] and
                    isinstance(response["commands"], list) and len(response["commands"]) == 2,
                    "metadata-only command read differs from exact native custody")
            found, absent = response["commands"]
            require(set(found) == {"itemId", "processId", "found", "turnId", "exited", "exitCode", "descendantStatus"}
                    and found["itemId"] == participant["item_id"] and found["processId"] == participant["process_id"]
                    and found["found"] is True and found["turnId"] == participant["turn_id"]
                    and type(found["exited"]) is bool
                    and (found["exitCode"] is None or type(found["exitCode"]) is int)
                    and found["descendantStatus"] in ("settled", "unestablished"),
                    "original metadata-only command result has wrong identity or exposes more than state")
            require(absent == {**selectors[1], "found": False, "exitCode": None},
                    "absent original command was promoted into terminal or settlement evidence")
            return request, found

        rejected = []
        wrong_execution = operands("target", "poll", "wrong-execution")
        wrong_execution["executionId"] += ":wrong"
        rejected.append(rpc.rejected("thread/managed/command", wrong_execution))
        wrong_item = operands("target", "poll", "wrong-item")
        wrong_item["itemId"] = participants["other"]["item_id"]
        rejected.append(rpc.rejected("thread/managed/command", wrong_item))
        wrong_process = operands("target", "poll", "wrong-process")
        wrong_process["processId"] = participants["other"]["process_id"]
        rejected.append(rpc.rejected("thread/managed/command", wrong_process))
        result["rejected_wrong_custody"] = rejected

        source_command = participants["target"]["source_command"]
        mismatched_source_command = source_command + " "
        request, response, first = owner_command("target", "poll", "initial-poll",
                                                expectedSourceCommand=source_command)
        initial_poll_request, initial_poll_response = request, response
        require(first["exited"] is False and first["exitCode"] is None and
                first["descendantStatus"] == "unestablished" and
                '"marker": "target"' in first["output"], "owner could not poll original live command output")
        wrong_custody = {**request, "custodyId": request["custodyId"] + ":wrong"}
        result["rejected_wrong_custody"].append(rpc.rejected("thread/managed/command", wrong_custody))
        result["rejected_wrong_custody"].append(rpc.rejected("thread/managed/command", {
            "threadId": request["threadId"], "executionId": request["executionId"],
            "custodyId": wrong_custody["custodyId"], "operationId": request["operationId"],
            "action": "readOperation"}))
        metadata_request, live_state = command_states("target")
        require(live_state["exited"] is False and live_state["exitCode"] is None and
                live_state["descendantStatus"] == "unestablished", "live command metadata falsely claims completion")
        result["rejected_wrong_custody"].append(rpc.rejected("thread/managed/commandStates/read", {
            **metadata_request, "custodyId": wrong_custody["custodyId"]}))
        require(control("target", "read") == result["observations"]["held_at_new_tool_admission"],
                "metadata-only or wrong-custody read changed held native cognition")
        reconcile("target", request, response)
        changed_expectation = {**request, "expectedSourceCommand": mismatched_source_command}
        result["rejected_changed_source_expectation"] = [rpc.rejected("thread/managed/command", changed_expectation)]
        expected_read = {"threadId": request["threadId"], "executionId": request["executionId"],
                         "custodyId": request["custodyId"], "operationId": request["operationId"],
                         "action": "readOperation", "expectedSourceCommand": source_command}
        expected_read_response = rpc.request("thread/managed/command", expected_read)
        result["operations"].append({"request": expected_read, "response": expected_read_response})
        validate_response("target", request, expected_read_response)
        result["rejected_changed_source_expectation"].append(rpc.rejected("thread/managed/command", {
            **expected_read, "expectedSourceCommand": mismatched_source_command}))
        _, _, mismatch = owner_command("target", "poll", "mismatched-source-poll",
                                        expectedSourceCommand=mismatched_source_command)
        require(mismatch["sourceCommandMatches"] is False and mismatch["exited"] is False,
                "mismatched source poll did not remain an observation of the original live command")
        _, _, second = owner_command("target", "poll", "second-poll")
        require(first["omittedOutputBytes"] == second["omittedOutputBytes"] == 0 and
                first["totalOutputBytes"] == len(first["output"].encode("utf-8")) and
                second["totalOutputBytes"] == len(second["output"].encode("utf-8")) and
                second["output"].startswith(first["output"]) and
                first["output"].count('"event": "started"') == 1 and
                second["output"].count('"event": "started"') == 1,
                "retained output lost or duplicated the original prefix, or has incorrect byte accounting")
        original_alive(participants["target"]["command"], "owner poll killed original command")
        before_refusal = max(item["counter"] for item in worker_events(workspace, "target"))
        refused_request, refused_response, refused = owner_command(
            "target", "terminate", "mismatched-source-termination", expected_error=True,
            expectedSourceCommand=mismatched_source_command)
        require(refused["sourceCommandMatches"] is False and refused["exited"] is False,
                "mismatched conditional termination did not preserve original live execution")
        reconcile("target", refused_request, refused_response, expected_error=True)
        await_condition(lambda: any(item["event"] == "progress" and item["counter"] > before_refusal + 5
                                    for item in worker_events(workspace, "target")),
                        "original command stopped progressing after source-condition refusal")
        original_alive(participants["target"]["command"], "mismatched source condition terminated original command")
        original_alive(participants["other"]["command"], "mismatched source condition affected another participant")
        result["conditional_source_mismatch_preserved_original_command"] = True

        if tty:
            request, response, _ = owner_command("target", "write", "stdin", chars="owner-input\n")
            await_condition(lambda: any(item["event"] == "stdin:owner-input"
                                       for item in worker_events(workspace, "target")),
                            "owner stdin did not reach the original PTY")
            before_replay = max(item["counter"] for item in worker_events(workspace, "target"))
            reconcile("target", request, response)
            changed = {**request, "chars": "must-not-arrive\n"}
            result["rejected_changed_operation"] = rpc.rejected("thread/managed/command", changed)
            await_condition(lambda: any(item["event"] == "progress" and item["counter"] > before_replay + 5
                                        for item in worker_events(workspace, "target")),
                            "original PTY stopped making progress")
            recorded = worker_events(workspace, "target")
            require(sum(item["event"] == "stdin:owner-input" for item in recorded) == 1 and
                    not any(item["event"] == "stdin:must-not-arrive" for item in recorded),
                    "cached owner operation duplicated or changed actual stdin")
            result["attributed_stdin_delivered_once"] = True

        request, response, _ = owner_command("target", "interrupt", "checkpoint")
        await_condition(lambda: any(item["event"] == "checkpoint" for item in worker_events(workspace, "target")),
                        "owner checkpoint signal did not reach original command")
        original_alive(participants["target"]["command"], "checkpoint control implicitly terminated command")
        reconcile("target", request, response)
        result["checkpoint_preserved_original_command"] = True
        checkpoint_polls = 0

        def checkpoint_snapshot():
            nonlocal checkpoint_polls
            checkpoint_polls += 1
            # The worker fsyncs its marker before writing to stdout. The original
            # PTY/pipe reader can legitimately receive those bytes on a later poll.
            _, _, snapshot = owner_command("target", "poll", f"checkpoint-poll-{checkpoint_polls}")
            require(snapshot["exited"] is False, "checkpoint implicitly terminated the original session")
            return snapshot if '"event": "checkpoint"' in snapshot["output"] else None

        checkpoint = await_condition(checkpoint_snapshot, "owner could not collect checkpoint output from original session")
        require(sum(item["event"] == "checkpoint" for item in worker_events(workspace, "target")) == 1,
                "cached owner checkpoint operation sent another signal")

        # A separate native participant must still admit and finish fresh work.
        original_alive(participants["other"]["command"], "other command lost during owner control")
        predecessor = participants["other"]["turn_id"]
        refused_continuation(continuation("other", None, "NULL_IS_NOT_A_WILDCARD"))
        probe = continuation("other", predecessor, "MANAGED_FIXTURE_OTHER_PROBE")
        successor = start_continuation(probe)
        complete_turn("other")
        # A concurrent successor that already finished still fences stale work.
        refused_continuation(probe)
        result["observations"]["managed_continuation"] = {
            "predecessor": predecessor, "successor": successor, "client_id": probe["clientUserMessageId"],
            "rejected_held": True, "rejected_active": True, "rejected_stale_after_completion": True}
        require(control("other", "read")["held"] is False, "target hold leaked to other participant")
        original_alive(participants["other"]["command"], "other command lost while its participant continued")
        result["other_participant_unaffected"] = True

        request, response, _ = owner_command("target", "terminate", "exact-termination",
                                             expectedSourceCommand=source_command)
        reconcile("target", request, response)
        remaining = process_support.wait_absent(participants["target"]["command"])
        require(not remaining, "exact native termination left original command descendants")
        result["observations"]["target_process_tree_absent_after_termination"] = True
        terminal_poll_numbers = {}

        def terminal_snapshot(actor, descendant_status):
            terminal_poll_numbers[actor] = terminal_poll_numbers.get(actor, 0) + 1
            request, response, snapshot = owner_command(actor, "poll", "terminal-poll-" + str(terminal_poll_numbers[actor]))
            return (request, response, snapshot) if snapshot["exited"] and snapshot["descendantStatus"] == descendant_status else None

        _, _, terminal = await_condition(lambda: terminal_snapshot("target", "unestablished"),
            "abrupt original supervisor loss did not remain explicitly unestablished")
        require(terminal["exited"] is True and
                '"event": "checkpoint"' in terminal["output"] and
                terminal["totalOutputBytes"] >= checkpoint["totalOutputBytes"],
                "original command terminal/result was not retained after exact termination")
        result["observations"]["target_descendants_after_supervisor_loss"] = terminal["descendantStatus"]
        result["observations"]["target_stop_mode"] = "intentional_exact_owner_termination_without_supervisor_receipt"
        _, target_metadata = command_states("target")
        require(target_metadata["exited"] is True and target_metadata["descendantStatus"] == "unestablished",
                "metadata-only read promoted abrupt supervisor loss into settlement")
        original_poll_now = reconcile("target", initial_poll_request, initial_poll_response)
        require(original_poll_now["result"]["exited"] is True and
                original_poll_now["result"]["descendantStatus"] == "unestablished" and
                original_poll_now["result"]["totalOutputBytes"] >= terminal["totalOutputBytes"],
                "readOperation of the original live poll did not refresh to the current terminal")
        result["original_live_poll_refreshed_to_terminal"] = True
        require(not any(item["event"] == "self-time-limit" for item in worker_events(workspace, "target")),
                "fixture self-time-limit cannot establish native termination")
        final_events = worker_events(workspace, "target")
        require(sum(item["event"] == "checkpoint" for item in final_events) == 1,
                "owner checkpoint replay delivered a duplicate signal")
        if tty:
            require(sum(item["event"] == "stdin:owner-input" for item in final_events) == 1 and
                    not any(item["event"] == "stdin:must-not-arrive" for item in final_events),
                    "owner replay duplicated or changed original-session input")
        original_alive(participants["other"]["command"], "target termination affected another participant")
        require(not (workspace / "forbidden-action").exists(), "fenced fresh action ran during owner control")
        final_hold = control("target", "read")
        require(final_hold["held"] is True and final_hold["admittedTools"] == 0 and
                final_hold["activeInference"] == 0 and final_hold["activeOwnerOperations"] == 0,
                "owner control resumed target cognition or failed to release its operation")
        require(plan.stages == {"other-launch:call", "other-launch:result", "target-launch:call",
                                "target-launch:result", "other-probe:call", "other-probe:result"},
                "held participant made an additional model request")
        append_held_context("target", "Retained active turn assistant context; persist directly while held.")
        result["observations"]["held_after_owner_control"] = final_hold
        result["exact_termination_separate_from_checkpoint"] = True

        # Natural completion earns settlement only from the original trusted
        # supervisor receipt plus native local wait, not from the census above.
        other_hold = control("other", "hold")
        require(other_hold["admittedTools"] == 0 and other_hold["activeInference"] == 0,
                "other participant was not quiescent for natural completion observation")
        (workspace / "other.finish").touch(exist_ok=False)
        require(not process_support.wait_absent(participants["other"]["command"]),
                "naturally completed original command left captured descendants")
        natural_request, natural_response, natural = await_condition(
            lambda: terminal_snapshot("other", "settled"),
            "natural original namespace completion did not establish descendant settlement")
        require(natural["exitCode"] == 0 and '"event": "natural-finish"' in natural["output"],
                "natural original completion/output was not retained")
        natural_events = worker_events(workspace, "other")
        require(sum(item["event"] == "natural-finish" for item in natural_events) == 1 and
                not any(item["event"] in ("terminate", "terminated", "self-time-limit") for item in natural_events),
                "natural completion was replaced by termination or the fixture time limit")
        result["observations"]["other_process_tree_absent_after_natural_completion"] = True
        result["observations"]["other_descendants_after_natural_completion"] = natural["descendantStatus"]
        require(control("other", "release")["held"] is False, "completed other participant did not release")
        # Reconciliation remains observational while cognition is released.
        released_read = reconcile("other", natural_request, natural_response, replay=False)
        require(released_read["result"]["descendantStatus"] == "settled" and
                released_read["result"]["exited"] is True, "released readOperation lost original settlement")
        _, natural_metadata = command_states("other")
        require(natural_metadata["exited"] is True and natural_metadata["exitCode"] == 0 and
                natural_metadata["descendantStatus"] == "settled", "released metadata read lost original natural settlement")

        # Graceful SIGTERM forwards through the original supervisor control channel
        # so the sandbox supervisor reaps bwrap and establishes descendant settlement.
        other_thread_id = participants["other"]["thread_id"]
        start_turn("other", "MANAGED_FIXTURE_OTHER_SIGTERM")
        sigterm_ready = rpc.receive(lambda item: item.get("fixture_ready") == "other-sigterm")
        sigterm_started = rpc.receive(lambda item: item.get("method") == "item/started" and
                                      item.get("params", {}).get("threadId") == other_thread_id and
                                      item.get("params", {}).get("item", {}).get("id") == "other-sigterm")
        sigterm_item = sigterm_started["params"]["item"]
        sigterm_listed = rpc.request("thread/backgroundTerminals/list", {"threadId": other_thread_id, "limit": 100})
        require(sigterm_listed.get("nextCursor") is None, "unexpected native fixture terminal pagination")
        sigterm_matches = [terminal for terminal in sigterm_listed.get("data", []) if terminal.get("itemId") == sigterm_item["id"]]
        require(sigterm_item.get("type") == "commandExecution" and len(sigterm_matches) == 1 and
                sigterm_matches[0].get("processId") == str(sigterm_ready["session_id"]),
                "sigterm fixture command item/session mapping differs")
        participants["other_sigterm"] = {
            "thread_id": other_thread_id,
            "execution_id": participants["other"]["execution_id"],
            "custody_id": participants["other"]["custody_id"],
            "item_id": sigterm_item["id"],
            "process_id": sigterm_matches[0]["processId"],
            "turn_id": sigterm_started["params"]["turnId"],
            "launch_output": sigterm_ready["output"],
            "source_command": sigterm_ready["source_command"],
            "command": capture_command(directory, script, "other-sigterm", process.pid),
        }
        complete_turn("other")
        sigterm_hold = control("other", "hold")
        require(sigterm_hold["held"] is True and sigterm_hold["admittedTools"] == 0 and sigterm_hold["activeInference"] == 0,
                "other participant was not quiescent before graceful sigterm")
        sigterm_source = participants["other_sigterm"]["source_command"]
        refused_sigterm_req, refused_sigterm_resp, refused_sigterm = owner_command(
            "other_sigterm", "sigterm", "mismatched-source-sigterm", expected_error=True,
            expectedSourceCommand=sigterm_source + " ")
        require(refused_sigterm["sourceCommandMatches"] is False and refused_sigterm["exited"] is False,
                "mismatched conditional sigterm did not preserve live command")
        reconcile("other_sigterm", refused_sigterm_req, refused_sigterm_resp, expected_error=True)
        original_alive(participants["other_sigterm"]["command"], "mismatched source sigterm killed live command")
        sigterm_req, sigterm_resp, _ = owner_command("other_sigterm", "sigterm", "graceful-sigterm",
                                                     expectedSourceCommand=sigterm_source)
        reconcile("other_sigterm", sigterm_req, sigterm_resp)
        require(not process_support.wait_absent(participants["other_sigterm"]["command"]),
                "graceful sigterm left captured descendants")
        _, _, sigterm_terminal = await_condition(
            lambda: terminal_snapshot("other_sigterm", "settled"),
            "graceful sigterm did not establish exited settled descendants")
        require(sigterm_terminal["exited"] is True and sigterm_terminal["descendantStatus"] == "settled" and
                '"event": "terminated"' in sigterm_terminal["output"],
                "graceful sigterm did not retain settled worker termination output")
        sigterm_events = worker_events(workspace, "other-sigterm")
        require(sum(item["event"] == "terminate" for item in sigterm_events) == 1 and
                sum(item["event"] == "terminated" for item in sigterm_events) == 1 and
                not any(item["event"] == "self-time-limit" for item in sigterm_events),
                "graceful sigterm did not deliver SIGTERM cleanly to sandboxed worker")
        _, sigterm_metadata = command_states("other_sigterm")
        require(sigterm_metadata["exited"] is True and sigterm_metadata["descendantStatus"] == "settled",
                "metadata-only read lost graceful sigterm settlement")
        result["observations"]["other_sigterm_process_tree_absent"] = True
        result["observations"]["other_sigterm_descendants"] = sigterm_terminal["descendantStatus"]
        result["sigterm_graceful_settlement_verified"] = True
        require(control("other", "release")["held"] is False, "sigterm-settled other participant did not release")

        policy_proof = result["runtime_policy_input"]
        policy_proof["provider_developer_observations"] = len(plan.runtime_policy_actors)
        require(policy_proof["actors"] == ["other", "target"]
                and policy_proof["canonical_developer_messages"] == 2
                and plan.runtime_policy_actors == {"other", "target"}
                and policy_proof["kind_mismatch_rejections"] == 6,
                "runtime policy proof did not cover both actual native participants")
        policy_proof.update(status="passed", reconcile_no_duplicates=True, legacy_user_role_verified=True)
        result["status"] = "passed"
        emit("original_command_custody_verified", original_process_id=participants["target"]["process_id"],
             other_participant_unaffected=True)
    except Exception as exc:
        result["failure"] = str(exc)
        if isinstance(exc, FixtureInterrupted):
            result["interrupted"] = STOP_SIGNAL
    finally:
        RUNNING_CASE = False
        gate.set()
        cleanup(directory, process, rpc, server, server_thread, result)
        if STOP_SIGNAL is not None:
            result.update(status="failed", interrupted=STOP_SIGNAL)
        result["mock_response_count"] = plan.request_count
        result["completed_mock_stages"] = sorted(plan.stages)
        for actor in ("target", "other", "other-sigterm"):
            result[actor + "_worker_events"] = worker_events(workspace, actor)
        emit("terminal", status=result["status"], cleanup_complete=result["cleanup_complete"],
             unclean_stop=result["unclean_stop"])
        fresh_result(directory.parent / (case + ".json"), result)
        log.close()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", type=Path, required=True)
    parser.add_argument("--work-root", type=Path, required=True)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--expected-version", required=True)
    args = parser.parse_args()
    require(sys.platform == "linux" and os.getuid() != 0, "RH staging unprivileged Linux only")
    binary = args.codex.resolve(strict=True)
    require(binary.is_file(), "native CLI must be an existing file")
    require(not args.work_root.exists() and not args.result.exists(), "fresh fixture/result required")
    args.work_root.mkdir(parents=True)
    directory = args.work_root.resolve(strict=True)
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    cases = []
    for case in CASES:
        if STOP_SIGNAL is not None or any(not value["cleanup_complete"] for value in cases):
            cases.append({"case": case, "status": "failed", "executed": False,
                          "failure": "not started after interruption or unresolved fixture cleanup",
                          "cleanup_complete": True})
        else:
            cases.append(run_case(binary, directory / case, case, args.expected_version))
    passed = sum(case["status"] == "passed" for case in cases)
    with binary.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    result = {"schema": SCHEMA, "name": NAME, "status": "passed" if passed == len(CASES) else "failed",
              "passed": passed, "failed": len(CASES) - passed, "ignored": 0,
              "binary_sha256": digest, "cases": cases, "external_model": False,
              "plugins_enabled": False, "host_goal_custody_integration": False,
              "execution_scope": "actual_native_managed_control_and_original_session"}
    fresh_result(args.result, result)
    print(json.dumps({"name": NAME, "status": result["status"], "passed": passed,
                      "failed": result["failed"], "result": str(args.result)}), flush=True)
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
