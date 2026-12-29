"""Exercise real Code Mode cells against a scripted local Responses provider on staging."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import http.server
import importlib.util
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import threading
import time


def module(name):
    path = Path(__file__).resolve().with_name(name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


native = module("verify_managed_participant_control")
require = native.require
PAGE_CASES = ("page_loop", "page_offset", "page_wait", "page_overlap", "page_progress", "page_unmanaged")
CASES = ("completion", "progress", "failure", "message", "notification", "hold", "independent_work", *PAGE_CASES)
PROVIDER = "wait_fixture"
STEER = "fixture incoming research message"
RUNNING = re.compile(r"^Script running with cell ID ([^\r\n]+)", re.M)
GATE = {"name": "fixture_gate", "description": "Scripted fixture gate",
        "inputSchema": {"type": "object", "properties": {"stage": {"type": "integer"}},
                        "required": ["stage"], "additionalProperties": False}}
PAGE = "rh_mission_page"
READ_PAGE = "rh_mission_research_read_page"
OTHER = "fixture_page"
PAGE_TOOLS = [{"name": tool, "description": "Scripted fixture page",
               "inputSchema": {"type": "object", "properties": {
                   "handle": {"type": "string"}, "offset": {"type": "integer"}}}}
              for tool in (PAGE, READ_PAGE, OTHER)]


def returned(body, call_id):
    for item in body.get("input", []):
        if item.get("call_id") != call_id or item.get("type") not in ("function_call_output", "custom_tool_call_output"):
            continue
        output = item["output"]
        if isinstance(output, str):
            return output
        return "\n".join(part["text"] for part in output if part["type"] == "input_text")
    raise ValueError(f"missing original output for {call_id}")


def code(call_id, script):
    return {"type": "response.output_item.done", "item": {
        "type": "custom_tool_call", "call_id": call_id, "name": "exec", "input": script}}


class Plan:
    def __init__(self, case, events):
        self.case, self.events = case, events
        self.cell = None
        self.request_count = 0
        self.last_call = None
        self.steps = []

    def wait(self, name, short=False):
        args = {"cell_id": self.cell}
        if short:
            args["yield_time_ms"] = 1
        return native.transport.function(name, "wait", args)

    def step(self, name, event):
        self.steps.append(name)
        self.events.put({"fixture_step": name})
        self.last_call = name
        return event

    def response(self, body):
        self.request_count += 1
        if self.last_call is None:
            tools = list(body.get("tools") or [])
            for item in body.get("input", []):
                if item.get("type") == "additional_tools":
                    tools.extend(item["tools"])
            functions = next(t for t in tools if t["name"] == "functions")
            require({"exec", "wait"} <= {t["name"] for t in functions["tools"]}, "actual Code Mode tools missing")
            script = '// @exec: {"yield_time_ms": 1}\nawait tools.fixture_gate({stage:1});\n'
            if self.case == "failure":
                script += 'throw new Error("fixture calculation failed");'
            elif self.case == "notification":
                script += 'notify("fixture attention"); await tools.fixture_gate({stage:2}); text("fixture completed");'
            elif self.case == "progress":
                script += 'text("fixture progress"); await yield_control(); await tools.fixture_gate({stage:2}); text("fixture completed");'
            else:
                script += 'text("fixture completed");'
            return self.step("cell", code("cell", script))
        output = returned(body, self.last_call)
        running = RUNNING.search(output)
        if self.last_call == "cell":
            require(running is not None, "original execution did not yield a running cell")
            self.cell = running.group(1)
            if self.case == "independent_work":
                return self.step("short", self.wait("short", short=True))
            return self.step("wait", self.wait("wait"))
        if self.last_call == "short":
            require(running and running.group(1) == self.cell, "short yield lost original running cell")
            return self.step("independent", code("independent", 'text("independent work finished");'))
        if self.last_call == "independent":
            require("independent work finished" in output, "independent work could not finish")
            return self.step("wait", self.wait("wait"))
        if self.last_call == "wait" and self.case in ("message", "progress", "notification", "hold"):
            require(running and running.group(1) == self.cell, "wake lost original unfinished cell")
            if self.case == "progress":
                require("fixture progress" in output, "progress did not wake the waiting model")
            elif self.case == "notification":
                require(any("fixture attention" in json.dumps(i.get("output", ""))
                            for i in body["input"]), "notification did not reach the provider")
            elif self.case == "message":
                require(any(i.get("role") == "user" and STEER in json.dumps(i.get("content", []))
                            for i in body["input"]), "wait woke before actual steered input")
            return self.step("collect", self.wait("collect"))
        require(running is None, "model called again while nothing actionable had occurred")
        required = "fixture calculation failed" if self.case == "failure" else "fixture completed"
        require(required in output, "original calculation's terminal result was missing")
        return self.step("final", native.final_event(self.case))


class PagePlan(Plan):
    """Script actual nested calls, including loops that swallow every JS error."""

    def __init__(self, case, events):
        super().__init__(case, events)
        self.expected = []
        self.seen = 0
        self.sibling = None
        self.error_code = {"page_wait": "participant_page_already_complete",
                           "page_offset": "participant_page_offset_invalid"}.get(case, "participant_page_request_invalid")

    def script(self):
        # Keep all negative fixtures finite, including on the unpatched binary.
        script = ['// @exec: {"yield_time_ms": 30000}', 'text("page prefix retained");']

        def call(tool, args, count, code="participant_page_request_invalid", success=False, misplaced=False):
            for _ in range(count):
                self.expected.append((tool, args, code, success, misplaced))
            script.append(f'for(let i=0;i<{count};i++) {{ try {{'
                          f' const result=await tools.{tool}({json.dumps(args)});'
                          ' if (JSON.parse(result).status==="read_failed") text("original refusal");'
                          ' } catch (error) {} }')

        if self.case == "page_progress":
            # Same arguments and error across independent attempts cannot be
            # conflated through real intervening progress or a different tool.
            for _ in range(3):
                call(PAGE, {}, 2)
                call(PAGE, {"handle": "same", "offset": 0}, 4, None, True)
            call(PAGE, {}, 2)
            call(OTHER, {}, 5)
            call(PAGE, {}, 2)
            call(PAGE, {}, 5, None)
            call(PAGE, {}, 5, success=True)
            call(PAGE, {}, 5, misplaced=True)
            for offset in range(5):
                call(READ_PAGE, {"handle": "same", "offset": offset}, 1, "participant_page_offset_invalid")
        elif self.case == "page_wait":
            script.insert(1, 'await tools.fixture_gate({stage:2});')
            script[0] = '// @exec: {"yield_time_ms": 1}'
            call(READ_PAGE, {"handle": "done", "offset": 7}, 8, self.error_code)
        elif self.case == "page_overlap":
            script.append('const pending=tools.fixture_gate({stage:1});')
            call(PAGE, {}, 8)
            script.append('text(await pending);')
        elif self.case == "page_offset":
            call(PAGE, {"handle": "original", "offset": -1}, 8, self.error_code)
        else:
            call(PAGE, {}, 8)
        script.append('text("page script returned");')
        return "\n".join(script)

    def reply(self, rpc, msg):
        require(self.seen < len(self.expected), "unexpected extra page request")
        tool, args, code, success, misplaced = self.expected[self.seen]
        self.seen += 1
        require(msg["params"]["tool"] == tool and msg["params"]["arguments"] == args,
                "page request no longer matched the script")
        body = {"status": "read_failed", "operation_id": f"fixture-{self.seen}"}
        if code:
            body.update(error={"code": code, "outcome": "not_executed"},
                        correction={"message": "Use the returned handle and next_offset only while incomplete."})
        elif success:
            body = {"transport": "host_private_json_pages", "encoding": "utf-8", **args,
                    "content": "{}", "next_offset": 2, "total_bytes": 2, "complete": True}
        items = [{"type": "inputText", "text": json.dumps(body)}]
        if misplaced:
            items.insert(0, {"type": "inputText", "text": "{}"})
        rpc.send({"id": msg["id"], "result": {"success": success, "contentItems": items}})

    def response(self, body):
        self.request_count += 1
        if self.last_call is None and self.case == "page_wait":
            return self.step("sibling", code("sibling", '// @exec: {"yield_time_ms": 1}\n'
                'await tools.fixture_gate({stage:1}); text("sibling preserved");'))
        if self.last_call == "sibling":
            pending = RUNNING.search(returned(body, "sibling"))
            require(pending, "sibling did not start")
            self.sibling = pending.group(1)
        if self.last_call in (None, "sibling"):
            return self.step("cell", code("cell", self.script()))
        output = returned(body, self.last_call)
        pending = RUNNING.search(output)
        if self.last_call == "cell" and self.case == "page_wait":
            require(pending and pending.group(1) != self.sibling, "guard fixture did not yield its own cell")
            self.cell = pending.group(1)
            return self.step("wait", self.wait("wait"))
        require(pending is None, "unexpected non-terminal result after the fixture gate")
        if self.last_call in ("cell", "wait"):
            require(output.count("page prefix retained") == 1, "earlier page output lost or duplicated")
            if self.case in ("page_loop", "page_offset", "page_wait"):
                require(self.seen == 3 and "page script returned" not in output,
                        f"expected exactly three identical errors, observed {self.seen}")
                require(output.count("original refusal") == 2, "first two raw page replies were changed")
                require(self.error_code in output and "next_offset" in output,
                        "terminal correction missing from actual model input")
            else:
                require(self.seen == len(self.expected) and "page script returned" in output,
                        "unmanaged, unrelated or progressing reads were stopped")
                if self.case == "page_overlap":
                    require("Gate opened." in output, "nested operation or original result lost")
            if self.sibling:
                self.cell = self.sibling
                return self.step("sibling_result", self.wait("sibling_result"))
            return self.step("followup", code("followup", 'text("new cell preserved");'))
        if self.last_call == "sibling_result":
            require("sibling preserved" in output, "page loop affected another cell")
        else:
            require("new cell preserved" in output, "page loop affected the next execution")
        return self.step("final", native.final_event(self.case))


def run(binary, root, catalog, case, expected_version):
    directory = root / case
    directory.mkdir(mode=0o700)
    home, profile, workspace, tmp = (directory / name for name in ("codex-home", "profile", "workspace", "tmp"))
    for path in (home, profile, workspace, tmp):
        path.mkdir(mode=0o700)
    events = queue.Queue()
    pages = case in PAGE_CASES
    plan = PagePlan(case, events) if pages else Plan(case, events)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), native.transport.Handler)
    server.plan = plan
    listener = threading.Thread(target=server.serve_forever, daemon=True)
    listener.start()
    model = json.loads(catalog.read_text())["models"][0]["slug"]
    (home / "config.toml").write_text(
        f'model = {json.dumps(model)}\nmodel_catalog_json = {json.dumps(str(catalog))}\n'
        'model_reasoning_effort = "ultra"\ncli_auth_credentials_store = "file"\nproject_root_markers = []\n'
        f'model_provider = "{PROVIDER}"\n[model_providers.{PROVIDER}]\nname = "Loopback"\n'
        f'base_url = "http://127.0.0.1:{server.server_port}/v1"\n'
        'wire_api = "responses"\nrequires_openai_auth = false\nsupports_websockets = false\n'
        'request_max_retries = 0\nstream_max_retries = 0\n[features]\nplugins = false\nremote_plugin = false\n'
        '[apps._default]\nenabled = false\n', encoding="utf-8")
    env = {"HOME": str(profile), "CODEX_HOME": str(home), "TMPDIR": str(tmp), "PATH": "/usr/bin:/bin",
           "CODEX_RH_ROOT_REASONING_EFFORT": "ultra", "CODEX_RH_HELPER_REASONING_EFFORT": "ultra"}
    process = None
    result = {"case": case, "status": "failed"}
    try:
        process = subprocess.Popen([str(binary), "app-server", "--stdio", "--strict-config"], cwd=workspace,
            env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", bufsize=1)
        rpc = native.RPC(process, events, time.monotonic() + 45)
        ready = rpc.request("initialize", {"clientInfo": {"name": "wait-fixture", "version": "1"},
                                          "capabilities": {"experimentalApi": True}})
        native.transport.require_native_version(ready, expected_version)
        require(Path(ready["codexHome"]).resolve() == home, "native home binding incorrect")
        require(ready.get("rhReasoningPolicy") == {"rootEffort": "ultra", "helperEffort": "ultra"},
                "native process did not bind the Mission effort policy")
        rpc.send({"method": "initialized"})
        thread = rpc.request("thread/start", {"cwd": str(workspace), "model": model, "modelProvider": PROVIDER,
            "approvalPolicy": "never", "sandbox": "read-only",
            "dynamicTools": [GATE, *PAGE_TOOLS] if pages else [GATE]})["thread"]["id"]
        managed = {"threadId": thread, "executionId": "fixture:" + case}
        if case != "page_unmanaged":
            bound = rpc.request("thread/managed/control", {**managed, "action": "bind"})
            require(bound.get("held") and bound.get("custodyId"), "new Mission family did not bind")
            active = rpc.request("thread/managed/control", {**managed, "action": "release"})
            require(active["held"] is False and active["custodyId"] == bound["custodyId"], "original custody did not resume")
        turn = rpc.request("turn/start", {"threadId": thread, "input": [
            {"type": "text", "text": "Run the scripted offline wait case.", "text_elements": []}]})["turn"]["id"]
        gates = {}

        def release(stage):
            request = gates.pop(stage, None)
            if request is None:
                request = rpc.receive(lambda m: m.get("method") == "item/tool/call" and
                    m.get("params", {}).get("arguments") == {"stage": stage})
            require(request["params"]["threadId"] == thread and request["params"]["turnId"] == turn
                    and request["params"]["tool"] == "fixture_gate", "wrong original gate")
            rpc.send({"id": request["id"], "result": {"success": True,
                "contentItems": [{"type": "inputText", "text": "Gate opened."}]}})

        def observe_wait(held):
            # Inspect the actual admitted call, so steering cannot win a race against dispatch.
            deadline = time.monotonic() + 5
            while True:
                state = rpc.request("thread/managed/control", {**managed, "action": "read"})
                waiting = any(c.get("callId") == "wait" for c in state["admittedToolCalls"])
                if waiting == (not held):
                    require(state["held"] == held and state["activeInference"] == 0,
                            "unexpected inference or change in admission")
                    require(any(c.get("cellId") == plan.cell for c in state["unresolvedCodeModeExecutions"]),
                            "original cell was lost during wait")
                    return
                require(time.monotonic() < deadline, "native wait did not reach expected admission state")
                time.sleep(0.025)

        wake_started = None
        while True:
            msg = rpc.receive(lambda m: "fixture_step" in m or m.get("method") in ("item/tool/call", "turn/completed"))
            step = msg.get("fixture_step")
            if msg.get("method") == "item/tool/call":
                if pages and msg["params"]["tool"] != "fixture_gate":
                    require(msg["params"]["threadId"] == thread and msg["params"]["turnId"] == turn,
                            "page called from an unexpected thread or turn")
                    plan.reply(rpc, msg)
                    if case == "page_overlap" and plan.seen == len(plan.expected):
                        release(1)
                    continue
                stage = msg["params"]["arguments"]["stage"]
                require(stage not in gates, "duplicate gate")
                gates[stage] = msg
            elif msg.get("method") == "turn/completed":
                require(msg["params"]["turn"]["id"] == turn and msg["params"]["turn"]["status"] == "completed"
                        and plan.steps[-1:] == ["final"], "fixture turn ended before reaching expected result")
                break
            elif step == "wait":
                observe_wait(False)
                if case == "completion":
                    # Exceed the original 10 s implicit timeout with a real blocked tool.
                    time.sleep(12)
                    require(plan.request_count == 2, "blocked worker asked model again before release")
                wake_started = time.monotonic()
                if case == "message":
                    rpc.request("turn/steer", {"threadId": thread, "expectedTurnId": turn,
                        "input": [{"type": "text", "text": STEER, "text_elements": []}]})
                elif case == "hold":
                    rpc.request("thread/managed/control", {**managed, "action": "hold"})
                    observe_wait(True)
                    require(plan.request_count == 2, "provider called while held")
                    rpc.request("thread/managed/control", {**managed, "action": "release"})
                elif case == "page_wait":
                    release(2)
                else:
                    release(1)
            elif step == "sibling_result":
                release(1)
            elif step == "collect":
                require(wake_started is not None and time.monotonic() - wake_started < 5,
                        "wake was delayed to a polling timeout")
                release(2 if case in ("progress", "notification") else 1)
        require(not gates, "a fixture operation remained pending")
        if pages:
            result["nested_page_responses"] = plan.seen
            if case != "page_unmanaged":
                state = rpc.request("thread/managed/control", {**managed, "action": "read"})
                require(not state["unresolvedCodeModeExecutions"] and not state["admittedToolCalls"]
                        and state["custodyId"] == bound["custodyId"],
                        "page fixture lost or left pending native custody")
        result["status"] = "passed"
    except Exception as exc:
        result["error"] = str(exc)
    finally:
        if process is not None:
            process.stdin.close()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=5)
        server.shutdown()
        server.server_close()
        listener.join()
        result.update(provider_requests=plan.request_count, steps=plan.steps)
        native.fresh_result(directory / "result.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", type=Path, required=True)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--work-root", type=Path, required=True)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--expected-version", required=True)
    parser.add_argument("--case", action="append", choices=CASES)
    args = parser.parse_args()
    require(os.geteuid() != 0 and not args.result.exists(), "use a fresh unprivileged staging fixture")
    root = args.work_root.resolve()
    root.mkdir(mode=0o700)
    binary, catalog = args.codex.resolve(strict=True), args.catalog.resolve(strict=True)
    cases = args.case or CASES
    with ThreadPoolExecutor(max_workers=len(cases)) as pool:
        results = list(pool.map(lambda case: run(binary, root, catalog, case, args.expected_version), cases))
    def digest(path):
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    status = "passed" if all(result["status"] == "passed" for result in results) else "failed"
    native.fresh_result(args.result, {"schema_version": "rh.event_driven_wait.v1", "status": status,
        "binary_sha256": digest(binary), "companion_sha256": digest(binary.with_name("codex-code-mode-host")),
        "catalog_sha256": digest(catalog), "external_provider": False, "cases": results})
    print(json.dumps({"status": status, "cases": {r["case"]: r["status"] for r in results}}), flush=True)
    return 0 if status == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
