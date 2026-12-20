"""Check actual managed Goal recovery against an isolated loopback Responses provider."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hashlib
import http.server
import importlib.util
import json
import os
from pathlib import Path
import queue
import socket
import subprocess
import tempfile
import threading
import time


source = Path(__file__).with_name("verify_managed_participant_control.py")
spec = importlib.util.spec_from_file_location("managed_control_fixture", source)
native = importlib.util.module_from_spec(spec)
spec.loader.exec_module(native)

GATED_OVERLOAD = "managed_inference_gate"
GATED_COMPACTION = "managed_compaction_gate"
SEED_TOKENS = 120_000
CHECKPOINT = "synthetic-loopback-compact-checkpoint"
CONTINUE = "Continue after the automatic compact."
OVERLOAD = "server_overloaded_retry_after"
CASES = (OVERLOAD, "http_503", "http_503_then_stream_disconnect", "http_503_then_clean_eof", "paused_after_503", "explicit_block_after_503",
         "http_401", "http_400", "http_429", "stream_disconnect")
COOLDOWN = 60
# Exercise both the ordinary stream retry and stronger advice on the final refusal.
OVERLOAD_WAITS = (2, COOLDOWN + 5)
PROVIDER = "goal_recovery_fixture"


class Responses(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def do_GET(self):
        # The built-in provider advertises remote V2 compaction. Like the
        # existing Ultra verifier, keep it on the loopback HTTP transport.
        if self.server.case == GATED_COMPACTION and self.headers.get("Upgrade", "").lower() == "websocket":
            with self.server.lock:
                self.server.websocket_attempts += 1
            self.send_response(426)
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            return
        self.send_error(404)

    def do_POST(self):
        arrived = time.monotonic()
        if self.server.case == GATED_COMPACTION:
            with self.server.lock:
                self.server.posts.append(arrived)
            if self.headers.get("Authorization") is not None:
                self.send_error(400)
                return
        if self.path != "/v1/responses":
            self.send_error(404)
            return
        size = int(self.headers.get("Content-Length", 0))
        if not 0 < size < 2_097_152:
            self.send_error(400)
            return
        payload = self.rfile.read(size)
        with self.server.lock:
            number = len(self.server.requests) + 1
            case = self.server.case
            if case == GATED_COMPACTION:
                items = json.loads(payload)["input"]
                trigger = any(item.get("type") == "compaction_trigger" for item in items)
                checkpoint = any(item.get("type") == "compaction" and item.get("encrypted_content") == CHECKPOINT
                                 for item in items)
                if trigger:
                    reply = "compact"
                elif checkpoint and CONTINUE in json.dumps(items):
                    reply = "continuation"
                else:
                    reply = "seed"
            elif self.server.terminal.is_set():
                reply = "success"
            elif case in ("http_503_then_stream_disconnect", "http_503_then_clean_eof"):
                reply = "http_503" if number == 1 else case.removeprefix("http_503_then_")
            else:
                reply = "http_503" if case in ("paused_after_503", "explicit_block_after_503") else case
            self.server.requests.append((time.monotonic(), reply))
        if reply.startswith("http_"):
            status = int(reply.removeprefix("http_"))
            body = json.dumps({"error": {"message": "Offline fixture HTTP failure", "type": "test_error"}}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
        else:
            response_id = f"fixture-{number}"
            events = [{"type": "response.created", "response": {"id": response_id}}]
            if reply == OVERLOAD:
                # No HTTP gateway error. Only the explicit SSE code identifies this failure.
                seconds = OVERLOAD_WAITS[min(number, len(OVERLOAD_WAITS)) - 1]
                events.append({"type": "response.failed", "response": {"id": response_id, "error": {
                    "code": "server_is_overloaded", "headers": {"Retry-After": str(seconds)}}}})
            elif reply in ("success", "seed", "compact", "continuation"):
                tokens = SEED_TOKENS if reply == "seed" else 1
                event = ({"type": "response.output_item.done", "item": {
                    "type": "compaction", "encrypted_content": CHECKPOINT}} if reply == "compact"
                    else native.final_event("recovered" if reply == "success" else reply))
                events.extend([event, {"type": "response.completed", "response": {
                    "id": response_id, "usage": {"input_tokens": tokens, "output_tokens": 1, "total_tokens": tokens + 1}}}])
            body = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
        content_length = len(body)
        if reply == "stream_disconnect":
            # Premature HTTP body termination is a transport error. An orderly
            # end of a fully delivered SSE entity is a different negative case.
            content_length += 128
            self.send_header("Connection", "close")
            self.close_connection = True
        self.send_header("Content-Length", str(content_length))
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()


def exchange_ticket(gate, rpc, server, thread, managed, receipts, attempt, *,
                    withdraw=False, retry=None, compaction=False, input_tokens=1):
    """Act as the Host for one ticket. No model response is allowed until we grant it."""
    remaining = max(.01, rpc.deadline - time.monotonic())
    gate.settimeout(min(15, remaining) if server.case == GATED_COMPACTION else remaining)
    try:
        connection, _ = gate.accept()
    except TimeoutError as exc:
        raise RuntimeError("no compaction ticket" if compaction else "no inference ticket") from exc
    with connection, connection.makefile("rb") as wire:
        connection.settimeout(min(10, max(.01, rpc.deadline - time.monotonic())))

        def record():
            line = wire.readline(4096)
            native.require(line.endswith(b"\n"), "missing or oversized inference record")
            return json.loads(line)

        request = record()
        turn = request.get("turn")
        native.require(isinstance(turn, str) and turn and request == {
            "op": "request", "thread": thread, "root": thread, "turn": turn,
            "model": "gpt-5.4", "attempt": attempt, **({"compaction": True} if compaction else {})},
            "unexpected compaction ticket" if compaction else "unexpected inference ticket")
        state = managed("read")
        native.require(not state["held"] and state["activeInference"] == 0,
                       "queued inference already admitted locally")
        with server.lock:
            native.require(len(server.requests) == len(receipts), "model reached before grant")
        if withdraw:
            held = managed("hold")
            native.require(held["held"] and held["activeInference"] == 0, "queued hold did not fence inference")
            native.require(wire.readline(4096) == b"", "held ticket not withdrawn cleanly")
            with server.lock:
                native.require(len(server.requests) == len(receipts), "held ticket reached model")
                if compaction:
                    native.require(len(server.posts) == len(receipts), "compaction POST before release")
            native.require(managed("release")["held"] is False, "queued hold release failed")
            return turn

        granted = time.monotonic()
        connection.sendall(b"+")
        start = record()
        if compaction:
            native.require(start == {"op": "start"}, "missing compaction start")
        else:
            native.require(set(start) == {"op", "effort"} and start["op"] == "start" and
                           (start["effort"] is None or isinstance(start["effort"], str)), "missing inference start")
            native.require(record() == {"op": "created"}, "missing provider creation record")
        if retry is None and not compaction:
            usage = record()
            native.require(usage == {"op": "usage", "input": input_tokens, "cached": 0, "output": 1, "reasoning": 0},
                           "incorrect completed inference usage")
        end = record()
        if retry is None:
            native.require(end == {"op": "end", "outcome": "ok", "retryMs": None}, "wrong success receipt")
        else:
            delay = end.get("retryMs")
            native.require(type(delay) is int and 0 < delay <= retry * 1000 and
                           end == {"op": "end", "outcome": "overload", "retryMs": delay},
                           "wrong overload receipt or missing provider delay")
        native.require(wire.readline(4096) == b"", "ticket not released after exactly one inference")
        with server.lock:
            native.require(len(server.requests) == len(receipts) + 1, "expected one model call per grant")
            if server.case == GATED_COMPACTION:
                native.require(len(server.posts) == len(server.requests) and server.posts[-1] >= granted,
                               "provider POST missing or preceded its grant")
        receipts.append({"turn": turn, "attempt": attempt, "effort": start.get("effort"),
                         **({"compaction": True} if compaction else {}),
                         "outcome": end["outcome"], "retry_ms": end["retryMs"]})
        return turn


def automatic_compaction(gate, rpc, server, thread, managed, result):
    """Cross a context threshold on ordinary turns. Never call thread/compact/start."""
    receipts = result["inference_receipts"] = []

    def begin(text):
        return rpc.request("turn/start", {"threadId": thread, "input": [
            {"type": "text", "text": text, "text_elements": []}]})["turn"]["id"]

    def completed(turn):
        terminal = rpc.receive(lambda msg: msg.get("method") == "turn/completed" and
                               msg.get("params", {}).get("threadId") == thread)["params"]["turn"]
        native.require(terminal["id"] == turn and terminal["status"] == "completed", "managed turn did not complete")

    def ticket(turn, **options):
        observed = exchange_ticket(gate, rpc, server, thread, managed, receipts, 1, **options)
        native.require(observed == turn, "ticket belongs to a different managed turn")

    seed = begin("Seed the fixture's context usage.")
    ticket(seed, input_tokens=SEED_TOKENS)
    completed(seed)
    continuation = begin(CONTINUE)
    native.require(seed != continuation, "continuation did not start a new turn")
    ticket(continuation, compaction=True, withdraw=True)
    result["queued_hold_withdrawn"] = True
    ticket(continuation, compaction=True)
    ticket(continuation)
    completed(continuation)
    state = managed("read")
    native.require(not state["held"] and state["activeInference"] == 0 and
                   state["custodyId"] == result["custody_id"], "inference did not drain under original custody")
    result.update(status="passed", seed_turn_id=seed, continuation_turn_id=continuation,
                  route="automatic_pre_turn_remote_compaction_v2")


def run_case(binary, root, case, expected_version):
    directory = root / case
    directory.mkdir()
    home, workspace, profile, tmp = (directory / name for name in ("codex", "workspace", "home", "tmp"))
    for path in (home, workspace, profile, tmp):
        path.mkdir()
    result = {"case": case, "status": "failed"}
    gated = case in (GATED_OVERLOAD, GATED_COMPACTION)
    if case == GATED_OVERLOAD:
        case = OVERLOAD
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Responses)
    server.daemon_threads = True
    server.case, server.requests = case, []
    server.posts = []
    server.websocket_attempts = 0
    server.lock, server.terminal = threading.Lock(), threading.Event()
    listener = threading.Thread(target=server.serve_forever, daemon=True)
    listener.start()
    process = rpc = None
    resources = ExitStack()
    try:
        gate_env = {}
        if gated:
            # Keep the private AF_UNIX path short regardless of staging work-root length.
            private = resources.enter_context(tempfile.TemporaryDirectory(dir="/tmp", prefix="rh-gate-"))
            address = str(Path(private) / "admit")
            gate = resources.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
            gate.bind(address)
            gate.listen()
            gate_env["CODEX_RH_INFERENCE_SOCKET"] = address
        stream_retries = int(case in (OVERLOAD, "http_503_then_stream_disconnect", "http_503_then_clean_eof"))
        provider = "openai" if case == GATED_COMPACTION else PROVIDER
        loopback = f"http://127.0.0.1:{server.server_port}/v1"
        # Match the built-in provider's actual V2 compaction protocol, with
        # a private transport, synthetic token usage and a fresh empty home.
        compact_config = (f'openai_base_url = "{loopback}"\nmodel_auto_compact_token_limit = 60000\n'
                          'model_post_turn_compact_threshold_percent = 0\n' if case == GATED_COMPACTION else "")
        provider_config = (
            f'[model_providers.{PROVIDER}]\nname = "Loopback recovery"\n'
            f'base_url = "{loopback}"\n'
            'wire_api = "responses"\nrequires_openai_auth = false\nsupports_websockets = false\n'
            f'request_max_retries = 0\nstream_max_retries = {stream_retries}\n' if provider == PROVIDER else "")
        (home / "config.toml").write_text(
            f'model = "gpt-5.4"\nmodel_provider = "{provider}"\napproval_policy = "never"\n{compact_config}'
            'sandbox_mode = "workspace-write"\ncli_auth_credentials_store = "file"\nproject_root_markers = []\n'
            '[features]\ngoals = true\nplugins = false\nremote_plugin = false\n[apps._default]\nenabled = false\n'
            + provider_config, encoding="utf-8")
        process = subprocess.Popen([str(binary), "app-server", "--stdio", "--strict-config"], cwd=workspace,
            env={"CODEX_HOME": str(home), "HOME": str(profile), "TMPDIR": str(tmp), "PATH": "/usr/bin:/bin",
                 "USER": "fixture", **gate_env}, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", bufsize=1)
        rpc = native.RPC(process, queue.Queue(), time.monotonic() + 105)
        hello = rpc.request("initialize", {"clientInfo": {"name": "offline_goal_recovery", "version": "1"},
                           "capabilities": {"experimentalApi": True}})
        native.transport.require_native_version(hello, expected_version)
        native.require(Path(hello["codexHome"]).resolve() == home, "wrong native home")
        rpc.send({"method": "initialized"})
        thread = rpc.request("thread/start", {"model": "gpt-5.4", "modelProvider": provider, "cwd": str(workspace),
                             "approvalPolicy": "never", "sandbox": "workspace-write"})["thread"]["id"]
        control = {"threadId": thread, "executionId": f"goal-fixture-{case}"}

        def managed(action):
            return rpc.request("thread/managed/control", {**control, "action": action})

        bound = managed("bind")
        native.require(bound["held"] and not bound.get("unsupportedReason"), "native managed bind failed")
        native.require(managed("release")["held"] is False, "native managed release failed")
        if case == GATED_COMPACTION:
            result.update(thread_id=thread, custody_id=bound["custodyId"])
            automatic_compaction(gate, rpc, server, thread, managed, result)
            return result
        objective = f"Exercise the offline native Goal boundary for {case}."
        initial = rpc.request("thread/goal/set", {"threadId": thread, "objective": objective, "status": "active"})["goal"]

        def get_goal():
            goal = rpc.request("thread/goal/get", {"threadId": thread})["goal"]
            native.require(all(initial[k] == goal[k] for k in ("threadId", "objective", "createdAt", "tokenBudget")),
                           "Goal identity, objective or budget changed")
            return goal

        def terminal_turn():
            message = rpc.receive(lambda e: e.get("method") == "turn/completed" and
                                  e.get("params", {}).get("threadId") == thread)
            return message["params"]["turn"]

        if gated:
            receipts = result["inference_receipts"] = []

            def ticket(attempt, **options):
                return exchange_ticket(gate, rpc, server, thread, managed, receipts, attempt, **options)

            withdrawn = ticket(1, withdraw=True)
            result["queued_hold_withdrawn"] = True
            for attempt, retry in enumerate(OVERLOAD_WAITS, 1):
                native.require(ticket(attempt, retry=retry) == withdrawn, "changed turn after release or retry")
        first = terminal_turn()
        if gated:
            native.require(withdrawn == first["id"], "overload ticket belongs to another turn")
        native.require(first["status"] == "failed" and first.get("error"), "expected a real failed model turn")
        with server.lock:
            failed_at = server.requests[-1][0]
            failures = [x[1] for x in server.requests]
            server.terminal.set()
        error_type = first["error"]["codexErrorInfo"]
        result.update(thread_id=thread, custody_id=bound["custodyId"], first_turn_id=first["id"],
                      initial_errors=failures, failed_turn_error_type=error_type,
                      failed_turn_message=first["error"]["message"])
        if case in ("http_503", "paused_after_503", "explicit_block_after_503"):
            native.require(isinstance(error_type, dict) and any(
                isinstance(value, dict) and value.get("httpStatusCode") == 503 for value in error_type.values()),
                "failed turn did not report a typed HTTP 503")
        if case in ("http_503_then_stream_disconnect", "http_503_then_clean_eof"):
            native.require(failures == ["http_503", case.removeprefix("http_503_then_")],
                           "did not exercise the requested two responses")
        if case == OVERLOAD:
            native.require(error_type == "serverOverloaded", "expected typed native overload")
            native.require(failures == [OVERLOAD, OVERLOAD], "stream retry budget did not exhaust exactly once")
            with server.lock:
                retry_delay = failed_at - server.requests[0][0]
            native.require(retry_delay >= OVERLOAD_WAITS[0], "stream retry preceded Retry-After")
            result.update(stream_retry_seconds=round(retry_delay, 3), advised_seconds=OVERLOAD_WAITS)
        if case in (OVERLOAD, "http_503", "http_503_then_stream_disconnect"):
            native.require(get_goal()["status"] == "active", "provider failure changed active Goal status")
            if gated:
                resumed = ticket(1)
            second = terminal_turn()
            if gated:
                native.require(resumed == second["id"], "completion ticket belongs to another turn")
            native.require(second["id"] != first["id"] and second["status"] == "completed", "Goal did not resume its own work")
            with server.lock:
                delay = next(t for t, reply in server.requests if reply == "success") - failed_at
            native.require(delay >= COOLDOWN - 1, "provider retry bypassed native cooldown")
            if case == OVERLOAD:
                native.require(delay >= OVERLOAD_WAITS[-1], "new Goal turn preceded terminal Retry-After")
            result.update(recovered_turn_id=second["id"], cooldown_observed_seconds=round(delay, 3),
                          recovered_goal_status=get_goal()["status"])
            rpc.request("thread/goal/set", {"threadId": thread, "status": "paused"})
        else:
            selected_status = {"paused_after_503": "paused", "explicit_block_after_503": "blocked"}.get(case)
            if selected_status is not None:
                rpc.request("thread/goal/set", {"threadId": thread, "status": selected_status})
            time.sleep(max(0, failed_at + COOLDOWN + 3 - time.monotonic()))
            status = get_goal()["status"]
            expected = (selected_status,) if selected_status else ("blocked", "usageLimited")
            native.require(status in expected, f"unexpected post-failure Goal status {status}")
            with server.lock:
                native.require(all(reply != "success" for _, reply in server.requests), "unexpected provider retry")
            result["retained_goal_status"] = status
        result["status"] = "passed"
    except Exception as exc:
        result["error"] = str(exc)
    finally:
        try:
            native.cleanup(directory, process, rpc, server, listener, result)
        finally:
            resources.close()
        # Only the selected native facts belong in the receipt.
        result.pop("stderr_tail", None)
        result["request_count"] = len(server.requests)
        if case == GATED_COMPACTION:
            result["provider_post_count"] = len(server.posts)
            result["rejected_websocket_upgrades"] = server.websocket_attempts
            result["provider_sequence"] = [reply for _, reply in server.requests]
            if len(server.posts) != 3 or result["provider_sequence"] != ["seed", "compact", "continuation"]:
                result.setdefault("error", "unexpected POST count, missing V2 trigger or missing checkpoint in continuation")
                result["status"] = "failed"
            else:
                result["continued_from_checkpoint"] = True
        native.fresh_result(directory / "result.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", type=Path, required=True)
    parser.add_argument("--work-root", type=Path, required=True)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--expected-version", required=True)
    parser.add_argument("--case", action="append", choices=(*CASES, GATED_OVERLOAD, GATED_COMPACTION))
    args = parser.parse_args()
    native.require(os.getuid() != 0 and not args.result.exists(), "use an unprivileged fresh staging fixture")
    root = args.work_root.resolve()
    root.mkdir()
    binary = args.codex.resolve(strict=True)
    cases = args.case or list(CASES)
    with ThreadPoolExecutor(max_workers=len(cases)) as pool:
        results = list(pool.map(lambda case: run_case(binary, root, case, args.expected_version), cases))
    with binary.open("rb") as executable:
        sha = hashlib.file_digest(executable, "sha256").hexdigest()
    passed = all(case["status"] == "passed" and case["cleanup_complete"] for case in results)
    native.fresh_result(args.result, {"status": "passed" if passed else "failed", "binary_sha256": sha,
                        "cases": results, "external_provider": False})
    print(json.dumps({"status": "passed" if passed else "failed",
                     "cases": {case["case"]: case["status"] for case in results}}), flush=True)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
