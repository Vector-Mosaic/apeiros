"""Real Linux fork-parent tests; run in an isolated temporary directory.

The dispatch fixture owns only private temporary files and short-lived children.
It exercises the production supervisor, pipes, fork and waitpid, not an RH
scientific dispatch or native-library load/algorithm qualification.
"""
from __future__ import annotations

from contextvars import ContextVar
import ctypes
import hashlib
import json
import os
from pathlib import Path
import select
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
import weakref

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))
if sys.platform == "linux":
    import fcntl
    from research_core import mission_bridge_worker as worker

_MUTABLE = []
_CONTEXT = ContextVar("fork_fixture_context", default="fresh")
_ENV = "RH_BRIDGE_FIXTURE_MUTATION"
_SCHEMA_SETUP = {"opened": 0, "open": set()}
_HINT_PINS = []
_STORE_OWNERS = ("workspace_paths", "workspace_store", "workspace_recovery")
_VERIFIERS = ("native_schema13_introduction", "schema13_index_transition",
              "schema13_journal_origin", "owner_content_pages")
TIMEOUT = 10


def _private_json(path, value):
    raw = json.dumps(value).encode()
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        view = memoryview(raw)
        while view:
            view = view[os.write(descriptor, view):]
    finally:
        os.close(descriptor)


def _await_file(path):
    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        if path.exists():
            try:
                return json.loads(path.read_text())
            except json.JSONDecodeError:
                pass
        time.sleep(0.01)
    raise AssertionError(f"fixture child did not publish {path.name}")


def _dispatch(argv):
    request = Path(argv[argv.index("--request") + 1])
    response = Path(argv[argv.index("--response") + 1])
    value = json.loads(request.read_text())
    snapshot = {"pid": os.getpid(), "parent": os.getppid(),
                "prior": list(_MUTABLE), "context": _CONTEXT.get(),
                "environment": os.environ.get(_ENV),
                "has_pack_gate": worker.pack_admission_gate() is not None}
    if value.get("action") == "schema_cache":
        from research_core import native_store_profile as profile
        from research_core.native_store import _REQUEST_LIBRARY_ADMISSION
        from research_core.workspace_schema import (
            _expected_schema_object_digest_for_version, registered_schema_contract,
        )
        before = profile.expected_schema_objects.cache_info()
        declarations = [profile.expected_schema_objects(version) for version in (12, 13)]
        after = profile.expected_schema_objects.cache_info()
        historical_before = _expected_schema_object_digest_for_version.cache_info()
        originals = [registered_schema_contract(version) for version in (12, 13)]
        historical_after = _expected_schema_object_digest_for_version.cache_info()
        snapshot["schema_cache"] = {
            "preloaded": [name for name in _STORE_OWNERS + _VERIFIERS
                          if "research_core." + name in sys.modules],
            "before": before._asdict(), "after": after._asdict(),
            "historical_misses": historical_after.misses - historical_before.misses,
            "historical_hits": historical_after.hits - historical_before.hits,
            "originals": originals,
            "digests": [hashlib.sha256(json.dumps(declaration, sort_keys=True).encode()).hexdigest()
                        for declaration in declarations],
            "library_admission": _REQUEST_LIBRARY_ADMISSION.get() is not None,
            "hint_pins": [(pid, pin() is not None) for pid, pin in _HINT_PINS],
            "read_proofs": profile._DIRECT_READ_PROOFS.get() is not None,
            "writer_proofs": profile._WRITER_VERIFICATION_PROOFS.get() is not None,
            "setup_connections_opened": _SCHEMA_SETUP["opened"],
            "setup_connections_still_open": len(_SCHEMA_SETUP["open"]),
        }
        if "workspace_paths" in snapshot["schema_cache"]["preloaded"]:
            from research_core import workspace_paths
            principal = workspace_paths.attest_current_principal()
            workspace_paths.verify_principal_attestation(principal)
            snapshot["attested_pid"] = principal.process_id
        # This deliberately corrupts only a disposable child's inherited value.
        # The pristine parent and a later sibling must retain the original bytes.
        declarations[1][0].append({"fixture_child_mutation": value["tag"]})
    _MUTABLE.append(value["tag"])
    _CONTEXT.set(value["tag"])
    os.environ[_ENV] = value["tag"]
    _private_json(request.with_suffix(".entered"), snapshot)
    # Application stdout must never become a private Host control frame.
    os.write(1, b'{"type":"injected-child-stdout"}\n')
    diagnostic = value.get("stderr", "").encode()
    while diagnostic:
        diagnostic = diagnostic[os.write(2, diagnostic):]
    if value.get("action") == "partial_child_control":
        # After the production fork setup, the only nonstdio writable pipe is
        # the private child-control channel. Inject an incomplete frame and
        # exit so the real supervisor must reject EOF and still reap siblings.
        channels = []
        for name in os.listdir("/proc/self/fd"):
            descriptor = int(name)
            if descriptor <= 2:
                continue
            try:
                if (stat.S_ISFIFO(os.fstat(descriptor).st_mode)
                        and fcntl.fcntl(descriptor, fcntl.F_GETFL) & os.O_ACCMODE == os.O_WRONLY):
                    channels.append(descriptor)
            except OSError:
                pass  # The transient /proc directory descriptor is already closed.
        if len(channels) != 1:
            raise AssertionError("child private control descriptor isolation differs")
        os.write(channels[0], b'{"type":')
        return 0
    if value.get("action") == "admission_failure":
        from research_core.native_store import admitted_library, _request_native_library_admission
        with _request_native_library_admission():
            admitted_library(binding=(value["library"], "0" * 64))
        raise AssertionError("invalid native binding was admitted")
    if value.get("action") == "early":
        _private_json(response, snapshot)
        notify = worker.checkpoint_response_notifier()
        progress = worker.checkpoint_progress_notifier()
        if notify is None or progress is None:
            raise AssertionError("request child lacks its milestone capability")
        notify()
        progress("copy", 1, 2)
    if value.get("action") in {"pack", "pack_wait"}:
        gate = worker.pack_admission_gate()
        if gate is None:
            raise AssertionError("missing private pack gate")
        with tempfile.TemporaryDirectory(prefix=request.name + "-", dir=request.parent) as private:
            Path(private, "sealed").write_bytes(b"private pack")
            snapshot["allowed"] = gate()
        try:
            worker.pack_admission_gate()()
        except RuntimeError:
            pass
        else:
            raise AssertionError("file pack admission was reusable")
    if value.get("action") in {"wait", "early", "pack_wait"}:
        release = request.with_suffix(".release")
        deadline = time.monotonic() + 30
        while not release.exists():
            if time.monotonic() >= deadline:
                raise AssertionError("fixture release did not arrive")
            time.sleep(0.01)
    if not response.exists():
        _private_json(response, snapshot)
    return 0


def _fixture_main():
    mode, runtime = sys.argv[1:3]
    if mode == "--host-fixture":
        child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()),
            "--worker-fixture", runtime, str(os.getpid())])
        _private_json(Path(runtime) / "host.json",
                      {"owner": os.getpid(), "worker": child.pid})
        # A real separate Host lifetime: its SIGKILL must reach the worker via
        # PR_SET_PDEATHSIG, not through test-driven worker cancellation.
        while True:
            signal.pause()
    warm = mode in {"--warm-worker-fixture", "--warm-host-worker-fixture"}
    if mode == "--warm-host-worker-fixture":
        # Match the real CLI imports before starting the pristine supervisor.
        from importlib import import_module
        for name in _STORE_OWNERS:
            import_module("research_core." + name)
        # Spy on pin lifetime without loading any native code in this fixture.
        class Pin:
            pass
        def prepare():
            handle = Pin()
            _HINT_PINS.append((os.getpid(), weakref.ref(handle)))
            return handle
        worker._prepare_run_hints = prepare
    if warm:
        import sqlite3
        original_connect = sqlite3.connect
        class SetupConnection(sqlite3.Connection):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                _SCHEMA_SETUP["opened"] += 1
                _SCHEMA_SETUP["open"].add(id(self))
            def close(self):
                try:
                    super().close()
                finally:
                    _SCHEMA_SETUP["open"].discard(id(self))
            def load_extension(self, *args, **kwargs):
                raise AssertionError("immutable setup must not load the native extension")
        def setup_connect(database, *args, **kwargs):
            if database != ":memory:":
                raise AssertionError("immutable setup must not open a workspace")
            return original_connect(database, *args, factory=SetupConnection, **kwargs)
        sqlite3.connect = setup_connect
    _CONTEXT.set("preloader-context-must-not-leak")
    os.environ.pop(_ENV, None)
    return worker.run_worker(_dispatch, workspace_root=runtime,
        project_id="project.fixture", mission_id="mission.fixture",
        runtime_dir=runtime, parent_pid=int(sys.argv[3]), warm=warm)


class _Harness:
    def __init__(self, case, *, proxy=False, warm=False, warm_host=False):
        self.case = case
        self.temporary = tempfile.TemporaryDirectory(prefix="rh-fork-parent-")
        self.runtime = Path(self.temporary.name).resolve()
        self.runtime.chmod(0o700)
        if proxy and (warm or warm_host):
            raise ValueError("warm fixture uses direct supervisor ownership")
        mode = "--host-fixture" if proxy else ("--warm-worker-fixture" if warm else "--worker-fixture")
        if warm_host:
            mode = "--warm-host-worker-fixture"
        self.process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()),
            mode, str(self.runtime), str(os.getpid())], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        self.buffer = bytearray()
        self.child_pids = []
        self.ordinal = 0
        self.ordinals = {}
        self.proxy = proxy
        case.addCleanup(self.close)
        if proxy:
            binding = _await_file(self.runtime / "host.json")
            self.owner_pid, self.worker_pid = binding["owner"], binding["worker"]
        else:
            self.owner_pid, self.worker_pid = os.getpid(), self.process.pid
        case.assertEqual(self.frame(), {"type": "ready"})

    def raw(self, data):
        self.process.stdin.write(data)
        self.process.stdin.flush()

    def send(self, value):
        self.raw(json.dumps(value, separators=(",", ":")).encode() + b"\n")

    def frame(self):
        deadline = time.monotonic() + TIMEOUT
        while b"\n" not in self.buffer:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.process.stdout], [], [], remaining)[0]:
                raise AssertionError("worker frame timed out")
            part = os.read(self.process.stdout.fileno(), 65536)
            if not part:
                raise AssertionError("worker EOF before expected frame")
            self.buffer.extend(part)
            if len(self.buffer) > 2 * worker.MAX_FRAME:
                raise AssertionError("worker output exceeded bounded fixture envelope")
        line, _, remaining = self.buffer.partition(b"\n")
        self.buffer[:] = remaining
        self.case.assertLessEqual(len(line) + 1, worker.MAX_FRAME)
        return json.loads(line.decode("utf-8", errors="strict"))

    def invoke(self, tag, *, defer_pack=False, **payload):
        identity = str(uuid.uuid4())
        self.ordinal += 1
        self.ordinals[identity] = self.ordinal
        request = self.runtime / f"mission-bridge-request.{self.owner_pid}.{identity}.json"
        response = self.runtime / f"mission-bridge-response.{self.owner_pid}.{identity}.json"
        _private_json(request, {"tag": tag, **payload})
        frame = {"type": "invoke", "id": identity, "ordinal": self.ordinal,
                 "requestPath": str(request), "responsePath": str(response)}
        if defer_pack:
            frame["deferPack"] = True
        self.send(frame)
        return identity, request, response, frame

    def waiting_pack(self, tag, action="pack"):
        invocation = self.invoke(tag, action=action, defer_pack=True)
        child = self.entered(invocation)
        self.case.assertTrue(child["has_pack_gate"])
        self.case.assertEqual(self.frame(), {"type": "pack_ready", "id": invocation[0],
                                             "ordinal": self.ordinal})
        self.case.assertFalse(invocation[2].exists())
        self.case.assertEqual(len(list(self.runtime.glob(invocation[1].name + "-*/sealed"))), 1)
        return invocation, child["pid"]

    def entered(self, invocation):
        value = _await_file(invocation[1].with_suffix(".entered"))
        self.child_pids.append(value["pid"])
        self.case.assertEqual(value["parent"], self.worker_pid)
        return value

    def released(self, invocation):
        invocation[1].with_suffix(".release").touch()

    def complete(self, identity, *, code=0, signame=None):
        frame = self.frame()
        self.case.assertEqual((frame["type"], frame["id"], frame["ordinal"]),
                              ("complete", identity, self.ordinals[identity]))
        self.case.assertEqual((frame["code"], frame["signal"]), (code, signame))
        self.case.assertEqual(frame["stdout"], "")
        return frame

    def assert_reaped(self, pid):
        # Complete is emitted after waitpid, not merely after a response file.
        self.case.assertFalse(Path(f"/proc/{pid}").exists(), f"unreaped child {pid}")

    def shutdown(self):
        self.send({"type": "close"})
        self.case.assertEqual(self.process.wait(timeout=TIMEOUT), 0)

    def close(self):
        if self.process.stdin and not self.process.stdin.closed:
            self.process.stdin.close()
        if self.process.poll() is None:
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                # Test-only rescue of this exact isolated process group. This
                # is never production cancellation or a passing cleanup result.
                os.killpg(self.process.pid, signal.SIGKILL)
                self.process.wait(timeout=TIMEOUT)
        for stream in (self.process.stdout, self.process.stderr):
            stream.close()
        self.temporary.cleanup()


@unittest.skipUnless(sys.platform == "linux" and hasattr(os, "fork"), "Linux fork owner")
class MissionBridgeForkParentTests(unittest.TestCase):
    def test_pack_gate_is_private_single_use_and_releases_only_the_selected_child(self):
        self.assertIsNone(worker.pack_admission_gate())
        harness = _Harness(self)
        descriptors = Path(f"/proc/{harness.worker_pid}/fd")
        initial = len(list(descriptors.iterdir()))
        first, a = harness.waiting_pack("denied")
        second, b = harness.waiting_pack("allowed")
        reader = harness.invoke("read")
        self.assertFalse(harness.entered(reader)["has_pack_gate"])
        harness.complete(reader[0])
        for invocation, pid, allowed in ((second, b, True), (first, a, False)):
            self.assertFalse(invocation[2].exists())
            harness.send({"type": "pack_decision", "id": invocation[0],
                          "ordinal": invocation[3]["ordinal"], "allowed": allowed})
            harness.complete(invocation[0])
            harness.assert_reaped(pid)
            self.assertEqual(list(harness.runtime.glob(invocation[1].name + "-*")), [])
            self.assertIs(json.loads(invocation[2].read_text())["allowed"], allowed)
        # A rejected request can return before preparing any files.
        early = harness.invoke("rejected", defer_pack=True)
        self.assertTrue(harness.entered(early)["has_pack_gate"])
        harness.complete(early[0])
        self.assertEqual(len(list(descriptors.iterdir())), initial)
        harness.shutdown()

    def test_waiting_pack_can_be_cancelled_and_reaped_without_an_admission_decision(self):
        harness = _Harness(self)
        first, a = harness.waiting_pack("cancelled")
        second, b = harness.waiting_pack("still waiting")
        harness.send({"type": "signal", "id": first[0], "ordinal": 1, "signal": "SIGTERM"})
        harness.complete(first[0], code=None, signame="SIGTERM")
        harness.assert_reaped(a)
        # A stale reply cannot unblock the pending sibling.
        harness.send({"type": "pack_decision", "id": first[0], "ordinal": 1, "allowed": True})
        harness.process.stdin.close()
        harness.complete(second[0], code=None, signame="SIGUSR2")
        harness.assert_reaped(b)
        self.assertEqual(harness.process.wait(timeout=TIMEOUT), 0)
        self.assertFalse(first[2].exists())
        self.assertFalse(second[2].exists())
        for invocation in (first, second):
            self.assertEqual(list(harness.runtime.glob(invocation[1].name + "-*")), [])

    def test_invalid_pack_decisions_close_without_granting_a_waiter(self):
        for fault in ("wrong_ordinal", "not_boolean", "wrong_shape", "premature", "replayed"):
            with self.subTest(fault=fault):
                harness = _Harness(self)
                other, sibling = harness.waiting_pack("other")
                if fault == "premature":
                    invocation = harness.invoke("before ready", defer_pack=True, action="wait")
                    pid = harness.entered(invocation)["pid"]
                else:
                    invocation, pid = harness.waiting_pack(fault, action="pack_wait")
                decision = {"type": "pack_decision", "id": invocation[0], "ordinal": 2, "allowed": True}
                if fault == "wrong_ordinal":
                    decision["ordinal"] = 1
                elif fault == "not_boolean":
                    decision["allowed"] = 1
                elif fault == "wrong_shape":
                    decision["extra"] = 0
                elif fault == "replayed":
                    harness.send({**decision, "allowed": False})
                harness.send(decision)
                self.assertEqual(harness.process.wait(timeout=TIMEOUT), 1)
                for child in (sibling, pid):
                    harness.assert_reaped(child)
                self.assertFalse(other[2].exists())
                self.assertFalse(invocation[2].exists())

    def test_fresh_children_are_concurrent_and_do_not_leak_mutable_request_state(self):
        harness = _Harness(self)
        first = harness.invoke("first", action="wait")
        a = harness.entered(first)
        second = harness.invoke("second", action="wait")
        b = harness.entered(second)
        self.assertNotEqual(a["pid"], b["pid"])
        for value in (a, b):
            self.assertEqual((value["prior"], value["context"], value["environment"]),
                             ([], "fresh", None))
        harness.released(second)
        harness.complete(second[0])
        harness.assert_reaped(b["pid"])
        self.assertFalse(first[2].exists(), "second must finish while first is still gated")
        harness.released(first)
        harness.complete(first[0])
        harness.assert_reaped(a["pid"])
        third = harness.invoke("third")
        c = harness.entered(third)
        harness.complete(third[0])
        self.assertEqual((c["prior"], c["context"], c["environment"]), ([], "fresh", None))
        self.assertNotIn(c["pid"], {a["pid"], b["pid"]})
        harness.assert_reaped(c["pid"])
        harness.shutdown()

    def test_current_and_historical_schema_declarations_are_warm_in_fresh_children(self):
        harness = _Harness(self, warm=True)
        values = []
        for tag in ("first", "second"):
            invocation = harness.invoke(tag, action="schema_cache")
            value = harness.entered(invocation)
            harness.complete(invocation[0])
            harness.assert_reaped(value["pid"])
            values.append(value)
            cached = value["schema_cache"]
            self.assertEqual(cached["preloaded"], [])
            self.assertEqual(cached["before"]["misses"], 2)
            self.assertEqual(cached["before"]["currsize"], 2)
            self.assertEqual(cached["after"]["misses"], cached["before"]["misses"])
            self.assertEqual(cached["after"]["hits"], cached["before"]["hits"] + 2)
            self.assertEqual((cached["historical_hits"], cached["historical_misses"]), (2, 0))
            self.assertEqual([row["schema_version"] for row in cached["originals"]], [12, 13])
            self.assertFalse(cached["library_admission"])
            self.assertFalse(cached["read_proofs"])
            self.assertGreater(cached["setup_connections_opened"], 0)
            self.assertEqual(cached["setup_connections_still_open"], 0)
            self.assertEqual((value["prior"], value["context"], value["environment"]),
                             ([], "fresh", None))
        self.assertEqual(values[0]["schema_cache"]["digests"], values[1]["schema_cache"]["digests"])
        self.assertEqual(values[0]["schema_cache"]["originals"], values[1]["schema_cache"]["originals"])
        self.assertNotEqual(values[0]["pid"], values[1]["pid"])
        harness.shutdown()

    def test_host_warms_verifier_code_but_each_child_attests_its_own_process(self):
        harness = _Harness(self, warm_host=True)
        for tag in ("first", "second"):
            invocation = harness.invoke(tag, action="schema_cache")
            value = harness.entered(invocation)
            harness.complete(invocation[0])
            harness.assert_reaped(value["pid"])
            cached = value["schema_cache"]
            self.assertEqual(cached["preloaded"], list(_STORE_OWNERS + _VERIFIERS))
            self.assertEqual(cached["hint_pins"], [[harness.worker_pid, True]])
            self.assertFalse(cached["library_admission"] or cached["read_proofs"] or cached["writer_proofs"])
            self.assertEqual(cached["setup_connections_still_open"], 0)
            self.assertEqual(value["attested_pid"], value["pid"])
            self.assertNotEqual(value["attested_pid"], harness.worker_pid)
            self.assertEqual((value["prior"], value["context"], value["environment"]), ([], "fresh", None))
        harness.shutdown()

    def test_response_and_progress_are_not_terminal_child_completion(self):
        self.assertIsNone(worker.checkpoint_response_notifier())
        self.assertIsNone(worker.checkpoint_progress_notifier())
        harness = _Harness(self)
        invocation = harness.invoke("checkpoint", action="early")
        entered = harness.entered(invocation)
        self.assertEqual(harness.frame(), {"type": "response", "id": invocation[0],
                                          "ordinal": invocation[3]["ordinal"]})
        self.assertEqual(harness.frame(), {"type": "progress", "id": invocation[0],
                                          "ordinal": invocation[3]["ordinal"], "phase": "copy", "completed": 1, "total": 2})
        self.assertEqual(json.loads(invocation[2].read_text())["pid"], entered["pid"])
        self.assertTrue(Path(f"/proc/{entered['pid']}").exists())
        self.assertFalse(harness.buffer)
        self.assertFalse(select.select([harness.process.stdout], [], [], 0.05)[0])
        harness.released(invocation)
        harness.complete(invocation[0])
        harness.assert_reaped(entered["pid"])
        harness.shutdown()

    def test_signals_target_only_the_live_owned_child_and_ignore_completed_ids(self):
        for signame in ("SIGTERM", "SIGUSR2"):
            with self.subTest(signal=signame):
                harness = _Harness(self)
                first = harness.invoke("cancelled", action="wait")
                a = harness.entered(first)
                other = harness.invoke("survives", action="wait")
                b = harness.entered(other)
                harness.send({"type": "signal", "id": first[0],
                              "ordinal": first[3]["ordinal"], "signal": signame})
                harness.complete(first[0], code=None, signame=signame)
                harness.assert_reaped(a["pid"])
                harness.send({"type": "signal", "id": first[0],
                              "ordinal": first[3]["ordinal"], "signal": signame})
                self.assertTrue(Path(f"/proc/{b['pid']}").exists())
                harness.released(other)
                harness.complete(other[0])
                harness.assert_reaped(b["pid"])
                harness.shutdown()

    def test_private_diagnostics_and_real_admission_failure_are_request_scoped(self):
        harness = _Harness(self)
        library = harness.runtime / "sealed-fixture.so"
        library.write_bytes(b"sealed bytes, deliberately not an executable library")
        library.chmod(0o444)
        rejected = harness.invoke("rejected", action="admission_failure", library=str(library))
        rejected_pid = harness.entered(rejected)["pid"]
        failed = harness.complete(rejected[0], code=1)
        self.assertIn("closed result", failed["stderr"])
        self.assertNotIn(str(library), failed["stderr"])
        self.assertFalse(rejected[2].exists())
        harness.assert_reaped(rejected_pid)
        first = harness.invoke("first", stderr="λ" * 100000 + "FIRST")
        second = harness.invoke("second", stderr="SECOND")
        pids = [harness.entered(item)["pid"] for item in (first, second)]
        frames = [harness.frame(), harness.frame()]
        by_id = {frame["id"]: frame for frame in frames}
        self.assertEqual(set(by_id), {first[0], second[0]})
        for frame in frames:
            self.assertEqual(frame["ordinal"], harness.ordinals[frame["id"]])
            self.assertEqual((frame["type"], frame["code"], frame["signal"], frame["stdout"]),
                             ("complete", 0, None, ""))
        a, b = by_id[first[0]], by_id[second[0]]
        self.assertTrue(a["stderrTruncated"])
        self.assertLessEqual(len(a["stderr"]), worker.TAIL_CHARACTERS)
        self.assertTrue(a["stderr"].endswith("FIRST"))
        self.assertNotIn("SECOND", a["stderr"])
        self.assertEqual((b["stderr"], b["stderrTruncated"]), ("SECOND", False))
        for pid in pids:
            harness.assert_reaped(pid)
        harness.shutdown()

    def test_active_eof_collects_each_owned_child_before_worker_exit(self):
        harness = _Harness(self)
        active = [harness.invoke(name, action="wait") for name in ("first", "second")]
        pids = [harness.entered(item)["pid"] for item in active]
        harness.process.stdin.close()
        frames = [harness.frame(), harness.frame()]
        self.assertEqual({frame["id"] for frame in frames}, {item[0] for item in active})
        for frame in frames:
            self.assertEqual(frame["ordinal"], harness.ordinals[frame["id"]])
            self.assertEqual((frame["type"], frame["code"], frame["signal"]),
                             ("complete", None, "SIGUSR2"))
        self.assertEqual(harness.process.wait(timeout=TIMEOUT), 0)
        for pid in pids:
            harness.assert_reaped(pid)

    def test_bad_control_frames_reject_without_abandoning_active_children(self):
        with self.assertRaises(UnicodeDecodeError):
            worker._decode_frame(b'{"value":"\xff"}')
        cases = ("malformed", "utf8", "duplicate_key", "oversized", "partial_eof",
                 "replayed_ordinal", "duplicate_active_id", "wrong_signal_ordinal",
                 "partial_child_control")
        for fault in cases:
            with self.subTest(fault=fault):
                harness = _Harness(self)
                active = harness.invoke(fault, action="wait")
                pids = [harness.entered(active)["pid"]]
                if fault == "malformed":
                    harness.raw(b"{broken}\n")
                elif fault == "utf8":
                    harness.raw(b"\xff\n")
                elif fault == "duplicate_key":
                    harness.raw(b'{"type":"close","type":"close"}\n')
                elif fault == "oversized":
                    harness.raw(b"x" * worker.MAX_FRAME)
                elif fault == "partial_eof":
                    harness.raw(b'{"type":')
                    harness.process.stdin.close()
                elif fault == "partial_child_control":
                    broken = harness.invoke("partial-child-frame", action="partial_child_control")
                    pids.append(harness.entered(broken)["pid"])
                elif fault == "duplicate_active_id":
                    harness.send({**active[3], "ordinal": active[3]["ordinal"] + 1})
                elif fault == "wrong_signal_ordinal":
                    harness.send({"type": "signal", "id": active[0], "signal": "SIGTERM",
                                  "ordinal": active[3]["ordinal"] + 1})
                else:
                    harness.send(active[3])
                self.assertEqual(harness.process.wait(timeout=TIMEOUT), 1)
                for pid in pids:
                    harness.assert_reaped(pid)
                self.assertFalse(active[2].exists())

    def test_host_parent_death_closes_worker_and_reaps_its_active_child(self):
        # Subreaper status is scoped to this test and restored. It lets the test
        # collect the orphan worker itself instead of depending on PID 1.
        libc = ctypes.CDLL(None, use_errno=True)
        previous = ctypes.c_int()
        self.assertEqual(libc.prctl(37, ctypes.byref(previous), 0, 0, 0), 0)
        self.assertEqual(libc.prctl(36, 1, 0, 0, 0), 0)
        harness = None
        worker_reaped = False
        try:
            harness = _Harness(self, proxy=True)
            active = harness.invoke("parent-death", action="wait")
            pid = harness.entered(active)["pid"]
            os.kill(harness.owner_pid, signal.SIGKILL)
            self.assertEqual(harness.process.wait(timeout=TIMEOUT), -signal.SIGKILL)
            harness.complete(active[0], code=None, signame="SIGUSR2")
            deadline = time.monotonic() + TIMEOUT
            while time.monotonic() < deadline:
                waited, status = os.waitpid(harness.worker_pid, os.WNOHANG)
                if waited:
                    worker_reaped = True
                    self.assertTrue(os.WIFEXITED(status))
                    self.assertEqual(os.WEXITSTATUS(status), 0)
                    break
                time.sleep(0.01)
            self.assertTrue(worker_reaped, "orphan worker was not collected")
            harness.assert_reaped(pid)
        finally:
            if harness is not None and not worker_reaped:
                try:
                    os.kill(harness.worker_pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                try:
                    os.waitpid(harness.worker_pid, 0)
                except ChildProcessError:
                    pass
            self.assertEqual(libc.prctl(36, previous.value, 0, 0, 0), 0)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] in {
        "--worker-fixture", "--warm-worker-fixture", "--warm-host-worker-fixture", "--host-fixture",
    }:
        raise SystemExit(_fixture_main())
    unittest.main()
