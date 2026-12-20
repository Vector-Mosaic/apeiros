"""Actual Linux/native command cancellation and shutdown regression.

Uses the existing offline inheritance verifier's HTTP and JSON-RPC transport.
Each invocation owns a new fixture directory and only processes whose cwd is
inside it. No production/database/account or external model is used. The staging
runner must deny non-loopback networking. Plugins are disabled independently.
Three cases normally take <30s total; each has a 90s disposable-fixture deadline
and a 60s self-limited workload. Neither deadline changes production semantics.
Only actual native containment passes; later fixture cleanup cannot earn a pass.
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


NAME = "native_command_cancellation_and_shutdown"
CASES = ("non_tty_ctrl_c", "pty_ctrl_c", "non_tty_live_term")


def require(value, message):
    if not value:
        raise RuntimeError(message)


def identity(pid):
    try:
        root = Path("/proc") / str(pid)
        raw = (root / "stat").read_text()
        tail = raw[raw.rfind(")") + 2:].split()
        status = dict(line.split(":", 1) for line in (root / "status").read_text().splitlines()
                      if ":" in line)
        def link(name):
            try:
                return os.readlink(root / name)
            except FileNotFoundError:
                return None
        return {"pid": pid, "name": raw[raw.find("(") + 1:raw.rfind(")")],
                "state": tail[0], "ppid": int(tail[1]), "pgid": int(tail[2]),
                "sid": int(tail[3]), "start_ticks": int(tail[19]),
                "uid": status["Uid"].split()[0],
                "nspid": status.get("NSpid", "").split(),
                "sig_ignore": status.get("SigIgn", "").strip(),
                "sig_catch": status.get("SigCgt", "").strip(),
                "no_new_privs": status.get("NoNewPrivs", "").strip(),
                "cwd": link("cwd"), "exe": link("exe")}
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        return None


def census(directory):
    prefix = str(directory) + "/"
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdecimal():
            continue
        value = identity(int(entry.name))
        if value and value["cwd"] and (value["cwd"] == str(directory) or value["cwd"].startswith(prefix)):
            found.append(value)
    return sorted(found, key=lambda item: item["pid"])


def alive(value):
    current = identity(value["pid"])
    return bool(current and current["start_ticks"] == value["start_ticks"]
                and current["state"] != "Z")


def same_process(value):
    current = identity(value["pid"])
    return current is not None and current["start_ticks"] == value["start_ticks"]


def command_tree(observed, script, marker, app_pid):
    """Identify this command through its exact leaf argv and captured ancestry.

    Plugin or other fixture-home descendants cannot become command survivors.
    No raw command line or environment is retained.
    """
    by_pid = {item["pid"]: item for item in observed}
    leaves = []
    for item in observed:
        if not item["name"].startswith("python") or item["state"] == "Z":
            continue
        try:
            argv = (Path("/proc") / str(item["pid"]) / "cmdline").read_bytes().split(b"\0")
        except FileNotFoundError:
            continue
        if str(script).encode() in argv and marker.encode() in argv:
            leaves.append(item)
    require(len(leaves) == 1, "expected exactly one marked workload process")
    tree, current = [], leaves[0]
    while current["pid"] != app_pid:
        require(current not in tree, "cycle in command ancestry")
        tree.append(current)
        require(current["ppid"] in by_pid, "command ancestry does not reach owned App Server")
        current = by_pid[current["ppid"]]
    require(any(item["name"] == "bash" for item in tree), "shell parent not observed")
    require(any(item["nspid"][-1:] == ["1"] for item in tree),
            "actual Linux sandbox PID namespace not observed")
    return list(reversed(tree))


def wait_absent(processes, seconds=5):
    deadline = time.monotonic() + seconds
    remaining = [item for item in processes if same_process(item)]
    while remaining and time.monotonic() < deadline:
        time.sleep(.05)
        remaining = [item for item in processes if same_process(item)]
    return remaining


def exact_signal(value, signum):
    # pidfd binds the kernel process, then a fresh start-time check excludes reuse.
    fd = os.pidfd_open(value["pid"])
    try:
        current = identity(value["pid"])
        if not current or current["start_ticks"] != value["start_ticks"]:
            return False
        signal.pidfd_send_signal(fd, signum)
        return True
    finally:
        os.close(fd)


def text_output(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(item.get("text", "") for item in value if isinstance(item, dict))
    return json.dumps(value)


def run(args):
    require(sys.platform == "linux" and os.getuid() != 0, "run on staging as confined build user")
    binary = args.codex.resolve(strict=True)
    require(binary.is_file(), "missing native binary")
    require(not args.work_root.exists() and not args.result.exists(), "fresh fixture/result required")
    args.work_root.mkdir(parents=True)
    directory = args.work_root.resolve(strict=True)
    require(args.result.parent.resolve() == directory.parent
            or args.result.parent.resolve() == directory, "result outside fixture parent")
    support_path = Path(__file__).resolve().with_name("verify_dynamic_tool_inheritance.py")
    spec = importlib.util.spec_from_file_location("offline_native_transport", support_path)
    support = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(support)
    log = (directory / "observations.jsonl").open("x", encoding="utf-8", buffering=1)
    def emit(phase, **fields):
        record = {"phase": phase, "monotonic": time.monotonic(), **fields}
        log.write(json.dumps(record, sort_keys=True) + "\n")
        log.flush()
        print(json.dumps(record, sort_keys=True), flush=True)

    home, workspace, profile, temporary, sentinel_cwd = (
        directory / name for name in ("codex", "workspace", "home", "tmp", "sentinel"))
    for path in (home, workspace, profile, temporary, sentinel_cwd):
        path.mkdir()
    script = workspace / "fixture_worker.py"
    script.write_text(
        "import json,os,signal,sys,time\n"
        "print(json.dumps({'marker':sys.argv[1],'pid':os.getpid(),'ppid':os.getppid(),'pgid':os.getpgrp(),"
        "'sid':os.getsid(0)}),flush=True)\n"
        "if len(sys.argv)>2:\n"
        " value=input()\n"
        " if value!='fixture-pty-input':raise SystemExit(91)\n"
        " print('fixture-pty-input-received',flush=True)\n"
        "deadline=time.monotonic()+60\n"
        "try:\n"
        " while time.monotonic()<deadline:\n"
        "  print('fixture-alive',flush=True);time.sleep(.2)\n"
        "except KeyboardInterrupt:\n"
        " print('fixture-interrupted',flush=True);raise SystemExit(130)\n"
        "print('fixture-self-time-limit',flush=True)\n", encoding="utf-8")
    events = queue.Queue()
    process = rpc = server = server_thread = sentinel = None
    sentinel_identity = None
    interrupts = args.case != "non_tty_live_term"
    tty = args.case == "pty_ctrl_c"
    deadline = time.monotonic() + 90
    result = {"schema": "rh.native_command_cancellation_case.v1",
              "case": args.case, "status": "failed", "scope": "actual_unified_exec_offline_provider",
              "external_model": False, "db_opened": False, "observations": {},
              "binary": str(binary), "support": str(support_path),
              "cleanup": []}

    def capture(marker):
        until = time.monotonic() + 5
        while True:
            observed = census(directory)
            try:
                command = command_tree(observed, script, marker, process.pid)
                return observed, command
            except RuntimeError:
                if time.monotonic() >= until:
                    raise
                time.sleep(.05)

    def sentinel_unchanged():
        require(sentinel_identity is not None and alive(sentinel_identity),
                "unrelated sentinel was affected")

    class Plan:
        def __init__(self):
            self.events = events
            self.request_count = 0
            self.stage = 0

        def response(self, body):
            self.request_count += 1
            require(time.monotonic() < deadline, "fixture deadline")
            if self.stage == 0:
                names = {item.get("name") for item in body.get("tools", [])}
                require({"exec_command", "write_stdin"} <= names, "unified exec tools missing")
                self.stage = 1
                return support.function("fixture-launch", "exec_command", {
                    "cmd": "python3 " + shlex.quote(str(script)) + " first"
                           + (" --read-stdin" if tty else "") + " > first.log",
                    "shell": "/usr/bin/bash", "login": True, "tty": tty,
                    "workdir": str(workspace), "yield_time_ms": 1000, "max_output_tokens": 1000})
            if self.stage == 1:
                output = text_output(support.output_for(body, "fixture-launch"))
                result["launch_output"] = output
                match = re.search(r"session (?:ID|id)[: ]+(\d+)", output)
                require(match, "launch did not yield native session: " + output[:2000])
                result["session_id"] = int(match.group(1))
                before, command = capture("first")
                result["first_command"] = command
                result["observations"]["before"] = before
                emit("before_interrupt", command=command)
                sentinel_unchanged()
                if tty:
                    self.stage = 6
                    return support.function("fixture-pty-input", "write_stdin", {
                        "session_id": result["session_id"], "chars": "fixture-pty-input\n",
                        "yield_time_ms": 1000, "max_output_tokens": 1000})
                self.stage = 2
                if interrupts:
                    return support.function("fixture-interrupt", "write_stdin", {
                        "session_id": result["session_id"], "chars": "\u0003",
                        "yield_time_ms": 1000, "max_output_tokens": 1000})
                return self.final()
            if self.stage == 6:
                output = text_output(support.output_for(body, "fixture-pty-input"))
                result["pty_input_output"] = output
                until = time.monotonic() + 5
                while "fixture-pty-input-received" not in (workspace / "first.log").read_text():
                    require(time.monotonic() < until, "PTY stdin was not delivered to workload")
                    time.sleep(.05)
                require(all(alive(item) for item in result["first_command"]),
                        "PTY input delivery unexpectedly ended command")
                result["pty_read_write_verified"] = True
                sentinel_unchanged()
                self.stage = 2
                return support.function("fixture-interrupt", "write_stdin", {
                    "session_id": result["session_id"], "chars": "\u0003",
                    "yield_time_ms": 1000, "max_output_tokens": 1000})
            if self.stage == 2 and interrupts:
                output = text_output(support.output_for(body, "fixture-interrupt"))
                result["interrupt_output"] = output
                after = census(directory)
                result["observations"]["after_interrupt"] = after
                result["interrupt_reported_exit_130"] = bool(
                    re.search(r"(?:exit(?:ed)?(?: with)? code|code)[: ]+130\b", output))
                result["surviving_original_after_interrupt"] = wait_absent(result["first_command"])
                emit("after_interrupt", tool_output=output,
                     command_survivors=result["surviving_original_after_interrupt"])
                sentinel_unchanged()
                require(result["interrupt_reported_exit_130"], "Ctrl-C did not report terminal exit130")
                require(not result["surviving_original_after_interrupt"],
                        "Ctrl-C left original command descendants alive")
                require("fixture-interrupted" in (workspace / "first.log").read_text(),
                        "workload did not receive Ctrl-C")
                self.stage = 3
                return support.function("fixture-replacement", "exec_command", {
                    "cmd": "python3 -c 'print(\"replacement-completed\")'",
                    "shell": "/usr/bin/bash", "login": True, "tty": False,
                    "workdir": str(workspace), "yield_time_ms": 1000, "max_output_tokens": 1000})
            if self.stage == 3 and interrupts:
                output = text_output(support.output_for(body, "fixture-replacement"))
                result["replacement_output"] = output
                require("replacement-completed" in output and "code 0" in output,
                        "replacement did not complete")
                self.stage = 4
                return support.function("fixture-live-at-stop", "exec_command", {
                    "cmd": "python3 " + shlex.quote(str(script)) + " second > second.log",
                    "shell": "/usr/bin/bash", "login": True, "tty": tty,
                    "workdir": str(workspace), "yield_time_ms": 1000, "max_output_tokens": 1000})
            require(self.stage == 4 and interrupts, "unexpected extra provider request")
            output = text_output(support.output_for(body, "fixture-live-at-stop"))
            result["second_launch_output"] = output
            require(re.search(r"session (?:ID|id)[: ]+(\d+)", output),
                    "second workload did not yield native session")
            _, command = capture("second")
            result["second_command"] = command
            self.stage = 5
            return self.final()

        @staticmethod
        def final():
            return {"type": "response.output_item.done", "item": {
                "type": "message", "id": "fixture-final", "role": "assistant",
                "content": [{"type": "output_text", "text": "fixture finished"}]}}

    class RPC(support.RPC):
        def receive(self, predicate):
            while True:
                for index, message in enumerate(self.pending):
                    if predicate(message):
                        return self.pending.pop(index)
                remaining = deadline - time.monotonic()
                require(remaining > 0, "fixture deadline")
                message = self.events.get(timeout=remaining)
                if "fixture_error" in message:
                    raise RuntimeError(message["fixture_error"])
                if predicate(message):
                    return message
                self.pending.append(message)

    try:
        sentinel = subprocess.Popen(
            ["/usr/bin/python3", "-I", "-B", "-c", "import time; time.sleep(180)"],
            cwd=sentinel_cwd, env={"PATH": "/usr/bin:/bin"}, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        sentinel_identity = identity(sentinel.pid)
        sentinel_unchanged()
        result["sentinel"] = sentinel_identity
        plan = Plan()
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), support.Handler)
        server.plan = plan
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        (home / "config.toml").write_text(
            'model = "gpt-5.4"\nmodel_provider = "cancellation_fixture"\n'
            'approval_policy = "never"\nsandbox_mode = "workspace-write"\n'
            'cli_auth_credentials_store = "file"\nproject_root_markers = []\n'
            '[features]\nunified_exec = true\nplugins = false\nremote_plugin = false\n'
            '[apps._default]\nenabled = false\n'
            '[shell_environment_policy]\ninherit = "none"\n'
            'ignore_default_excludes = false\nset = { PATH = "/usr/bin:/bin" }\n'
            '[model_providers.cancellation_fixture]\nname = "Offline cancellation fixture"\n'
            f'base_url = "http://127.0.0.1:{server.server_address[1]}/v1"\n'
            'wire_api = "responses"\nrequires_openai_auth = false\nsupports_websockets = false\n'
            'request_max_retries = 0\nstream_max_retries = 0\n', encoding="utf-8")
        env = {"CODEX_HOME": str(home), "HOME": str(profile), "USERPROFILE": str(profile),
               "TMPDIR": str(temporary), "TMP": str(temporary), "TEMP": str(temporary),
               "PATH": "/usr/bin:/bin", "USER": "fixture"}
        process = subprocess.Popen(
            [str(binary), "app-server", "--stdio", "--strict-config"], cwd=workspace,
            env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", bufsize=1)
        rpc = RPC(process, events)
        initialized = rpc.request("initialize", {
            "clientInfo": {"name": "offline_cancellation_fixture", "version": "1"},
            "capabilities": {"experimentalApi": True}})
        support.require_native_version(initialized, args.expected_version)
        require(Path(initialized["codexHome"]).resolve() == home, "wrong native home")
        rpc.send({"method": "initialized"})
        thread = rpc.request("thread/start", {
            "model": "gpt-5.4", "modelProvider": "cancellation_fixture",
            "cwd": str(workspace), "approvalPolicy": "never", "sandbox": "workspace-write"
        })["thread"]["id"]
        rpc.request("turn/start", {"threadId": thread, "input": [
            {"type": "text", "text": "Execute only this disposable cancellation fixture.",
             "text_elements": []}]})
        completed = rpc.receive(lambda item: item.get("method") == "turn/completed")
        require(completed.get("params", {}).get("turn", {}).get("status") == "completed",
                "native fixture turn failed")
        targeted = result.get("second_command", result["first_command"])
        target_log = workspace / ("second.log" if "second_command" in result else "first.log")
        require(process.poll() is None and all(alive(item) for item in targeted),
                "App Server or targeted command exited before shutdown observation")
        require("fixture-self-time-limit" not in target_log.read_text(),
                "targeted command reached its fixture time limit before shutdown")
        result["observations"]["before_app_server_term"] = census(directory)
        emit("before_app_server_term", processes=result["observations"]["before_app_server_term"])
        process.terminate()
        process.wait(timeout=10)
        result["app_server_exit"] = process.returncode
        result["survivors_after_app_server_term"] = wait_absent(targeted)
        after = census(directory)
        result["observations"]["after_app_server_term"] = after
        sentinel_unchanged()
        result["sentinel_unaffected"] = True
        emit("after_app_server_term", exit=process.returncode,
             command_survivors=result["survivors_after_app_server_term"])
        require(not result["survivors_after_app_server_term"],
                "App Server SIGTERM left command descendants alive")
        require("fixture-self-time-limit" not in target_log.read_text(),
                "targeted command self-timeout cannot establish native shutdown")
        require(all(item["pid"] == sentinel.pid for item in after),
                "unexpected fixture process remained after native shutdown")
        result["status"] = "passed"
    except Exception as exc:
        result["failure"] = str(exc)
    finally:
        # Cleanup is intentionally separate from observed native cancellation.
        for signum in (signal.SIGTERM, signal.SIGKILL):
            current = [item for item in census(directory) if item["state"] != "Z"]
            for item in reversed(current):
                try:
                    if exact_signal(item, signum):
                        result["cleanup"].append({"pid": item["pid"], "start_ticks": item["start_ticks"],
                                                  "signal": signum.name})
                except ProcessLookupError:
                    pass
                except OSError as exc:
                    result.setdefault("cleanup_errors", []).append(
                        {"pid": item["pid"], "signal": signum.name, "error": str(exc)})
            wait_until = time.monotonic() + 2
            while any(alive(item) for item in current) and time.monotonic() < wait_until:
                time.sleep(.05)
        if process is not None:
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                result.setdefault("cleanup_errors", []).append("owned App Server did not reap")
        if sentinel is not None:
            try:
                sentinel.wait(timeout=2)
            except subprocess.TimeoutExpired:
                result.setdefault("cleanup_errors", []).append("owned sentinel did not reap")
        if server is not None:
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=2)
        if rpc is not None:
            for reader in rpc.readers:
                reader.join(timeout=2)
                if reader.is_alive():
                    result.setdefault("cleanup_errors", []).append("native transport reader did not close")
            result["stderr_tail"] = rpc.stderr.decode(errors="replace")
        result["cleanup_remaining"] = census(directory)
        result["cleanup_complete"] = not any(item["state"] != "Z" for item in result["cleanup_remaining"])
        if not result["cleanup_complete"] or result.get("cleanup_errors"):
            result["status"] = "failed"
        for name in ("first.log", "second.log"):
            path = workspace / name
            if path.exists():
                result[name] = path.read_text()[-16384:]
        emit("terminal", status=result["status"], cleanup_complete=result["cleanup_complete"])
        args.result.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        log.close()
    print(json.dumps({"result": str(args.result), "status": result["status"]}), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", type=Path, required=True)
    parser.add_argument("--work-root", type=Path, required=True)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--expected-version", required=True)
    args = parser.parse_args()
    require(sys.platform == "linux" and os.getuid() != 0, "RH staging unprivileged Linux only")
    require(not args.work_root.exists() and not args.result.exists(), "fresh fixture/result required")
    args.work_root.mkdir()
    cases = []
    for case in CASES:
        cases.append(run(argparse.Namespace(
            codex=args.codex, expected_version=args.expected_version,
            case=case, work_root=args.work_root / case,
            result=args.work_root / (case + ".json"))))
    passed = sum(case["status"] == "passed" for case in cases)
    with args.codex.open("rb") as stream:
        binary_sha = hashlib.file_digest(stream, "sha256").hexdigest()
    result = {"schema": "rh.native_command_cancellation.v1",
              "name": NAME, "status": "passed" if passed == len(CASES) else "failed",
              "passed": passed, "failed": len(CASES) - passed, "ignored": 0,
              "cases": cases, "binary_sha256": binary_sha,
              "external_model": False, "plugins_enabled": False,
              "execution_scope": "actual_native_unified_exec_and_app_server_lifetime",
              "host_goal_custody_integration": False}
    args.result.parent.mkdir(parents=True, exist_ok=True)
    args.result.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"name": NAME, "status": result["status"], "passed": passed,
                      "failed": result["failed"], "result": str(args.result)}), flush=True)
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
