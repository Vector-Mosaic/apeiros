"""Optional v4 inventory reader orchestration, including real Linux bridge forks.

Only the private test supervisor substitutes the native hooks and the Store
reader. No installed release, scientific workspace or native library is used.
"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

for root in Path(__file__).resolve().parents[:2]:
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

from research_core import mission_bridge_worker as bridge
from research_core import mission_inventory_audit as audit
from test_mission_bridge_worker import TIMEOUT, _Harness, _await_file, _dispatch, _private_json


MISSION = "mission.fixture"
PROJECT = "project.fixture"
SCANNING = {"status": "scanning", "done": False}
READY = {"status": "ready", "done": True}
PUBLISHED = {"status": "published", "done": True, "published": True}
LINUX = sys.platform == "linux" and hasattr(os, "fork")


def _state(runtime, **changes):
    return dict({"schema_version": 1, "workspace_root": str(runtime), "mission_id": MISSION,
                 "revision": 1, "pauses": []}, **changes)


class InventoryReaderTests(unittest.TestCase):
    def test_one_bounded_scan_and_one_publication(self):
        reports = [SCANNING, SCANNING, READY, PUBLISHED]
        read, watch = Mock(side_effect=reports), Mock()
        self.assertEqual(audit._snapshot(watch, read, lambda: True), 0)
        op = "audit_ordinary_identity_lineage"
        self.assertEqual(read.call_args_list, [
            call({"op": op, "action": "begin"}),
            call({"op": op, "action": "step", "limit": 262144}),
            call({"op": op, "action": "step", "limit": 262144}),
            call({"op": op, "action": "publish"}),
        ])
        self.assertEqual(watch.call_args_list, [call(report) for report in reports])

    def test_stale_unavailable_covered_or_no_publication_receipt(self):
        stale = {"status": "stale", "published": False}
        for reports, expected in (
            ([{"status": "already_covered"}], 0),
            ([{"status": "unavailable"}], audit._UNAVAILABLE),
            ([SCANNING, stale], audit._RETRY),
            ([SCANNING, READY, stale], audit._RETRY),
            ([READY, dict(PUBLISHED, published=False)], audit._RETRY),
            ([READY, dict(PUBLISHED, published=1)], audit._RETRY),
        ):
            with self.subTest(reports=reports):
                read = Mock(side_effect=reports)
                self.assertEqual(audit._snapshot(Mock(), read, lambda: True), expected)
                self.assertEqual(read.call_count, len(reports))
        for report in (dict(SCANNING, done=0), dict(READY, done=False), PUBLISHED):
            with self.subTest(report=report), self.assertRaises(ValueError):
                audit._snapshot(Mock(), Mock(return_value=report), lambda: True)

    def test_discard_on_hold_before_begin_between_steps_or_before_publish(self):
        for count in range(4):
            with self.subTest(allowed_reads=count):
                read = Mock(side_effect=[SCANNING, SCANNING, READY])
                permit = Mock(side_effect=[True] * count + [False])
                self.assertEqual(audit._snapshot(Mock(), read, permit), audit._HELD)
                self.assertEqual([c.args[0]["action"] for c in read.call_args_list],
                                 ["begin", "step", "step"][:count])

    def test_pinned_reader_closes_on_hold_and_revalidates_before_every_native_call(self):
        from research_core import native_store, parallel_ordinary_owner_census, release_native_runtime
        from research_core.mission_interface import MissionInterface

        binding = native_store.InstalledPostingSegmentUpgrade(
            runtime_native_sha256="1"*64, producer_native_sha256="2"*64,
            format_id=native_store.POSTING_SEGMENT_FORMAT_ID, projection_digest="3"*64,
            projection_profile_digest="4"*64, qualification_sha256="5"*64,
            legacy_format_id=native_store.LEGACY_FORMAT_ID, legacy_projection_profile_digest="6"*64,
            predecessor_format_id=native_store.PREDECESSOR_FORMAT_ID,
            predecessor_projection_profile_digest="7"*64, predecessor_native_sha256="8"*64)
        store = Mock()
        events = []
        active = True

        @contextmanager
        def reader(selected, project):
            self.assertIs(selected, store)
            self.assertEqual(project, PROJECT)
            events.append("opened")

            def read(request):
                nonlocal active
                events.append(request["action"])
                if request["action"] == "begin":
                    return SCANNING
                active = False
                return READY

            try:
                yield (17, b"fixture"), read
            finally:
                events.append("closed")

        def validate(*, require_root, require_database):
            self.assertTrue(require_root and require_database)
            events.append("validated")

        store.paths.revalidate_physical.side_effect = validate
        with (tempfile.TemporaryDirectory() as name,
              patch.object(release_native_runtime, "release_native_environment", return_value=nullcontext()),
              patch.object(MissionInterface, "open", return_value=SimpleNamespace(_store=store)) as opening,
              patch.object(parallel_ordinary_owner_census, "_open_reader", reader),
              patch.dict(os.environ, {}, clear=False)):
            root = Path(name)
            args = (str(root), PROJECT, MISSION, root, root / "release", lambda: active)
            os.environ["RHX_FROZEN_ORDINARY_OWNER_SET_PATH"] = str(root / "fixture")
            slot = native_store._INSTALLED_RUNTIME_COMPATIBILITY
            token = slot.set(None)
            try:
                self.assertEqual(audit._read(*args), audit._UNAVAILABLE)
                slot.set(binding)
                source = os.environ.pop("RHX_FROZEN_ORDINARY_OWNER_SET_PATH")
                self.assertEqual(audit._read(*args), audit._UNAVAILABLE)
                opening.assert_not_called()
                os.environ["RHX_FROZEN_ORDINARY_OWNER_SET_PATH"] = source
                self.assertEqual(audit._read(*args), audit._HELD)
                opening.assert_called_once_with(*args[:3], canonical_repo_root=args[4])
                self.assertEqual(events, ["opened", "validated", "begin", "validated", "step", "closed"])
                path = root / "ordinary-inventory-audit.json"
                self.assertEqual(json.loads(path.read_text())["state"], "interrupted")
                active = True
                store.paths.revalidate_physical.side_effect = OSError("detached")
                events.clear()
                self.assertEqual(audit._read(*args), audit._RETRY)
                self.assertEqual(events, ["opened", "closed"])
                self.assertEqual(json.loads(path.read_text())["state"], "failed")
            finally:
                slot.reset(token)

    @unittest.skipUnless(LINUX, "private runtime permissions")
    def test_status_sample_is_numeric_private_replaceable_and_not_a_receipt(self):
        with tempfile.TemporaryDirectory() as name:
            runtime = Path(name)
            status = runtime / "ordinary-inventory-audit.json"
            watch = audit._Readback(runtime)
            watch(dict(SCANNING, secret="discard", snapshot_cut=4,
                       current={"covered_rows": 11, "pages": True, "content": "discard"},
                       events={"total_rows": 14, "remaining_rows": "discard"}))
            watch(PUBLISHED)
            sample = json.loads(status.read_text())
            self.assertEqual(sample["state"], "published")
            self.assertEqual(sample["snapshot_cut"], 4)
            self.assertEqual(sample["current"], {"covered_rows": 11})
            self.assertEqual(sample["events"], {"total_rows": 14})
            self.assertNotIn("discard", status.read_text())
            self.assertEqual(status.stat().st_mode & 0o077, 0)
            status.unlink()
            target = runtime / "elsewhere"
            target.write_text("untouched")
            status.symlink_to(target)
            read = Mock(side_effect=[SCANNING, READY, PUBLISHED])
            self.assertEqual(audit._snapshot(watch, read, lambda: True), 0)
            self.assertTrue(status.is_symlink())
            self.assertEqual(target.read_text(), "untouched")


@unittest.skipUnless(LINUX, "Linux bridge owner")
class InventoryPauseAndRetryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = root = Path(directory.name).resolve()
        self.file = root / "participant-control" / "state.json"
        self.file.parent.mkdir(mode=0o700)
        self.handle = Mock()
        self.job = audit.InventoryAudit(self.handle, root, PROJECT, MISSION, root, root)
        self.job._launch = Mock()
        self.addCleanup(self.job.close)

    def assert_availability(self, expected):
        args = (self.root, MISSION, str(self.root))
        self.assertIs(bridge._pause_state(*args), expected)
        self.assertIs(bridge._discovery_parked(*args), expected is True)
        self.job.eligible_at = 0
        self.job._launch.reset_mock()
        self.job.poll(work=True)
        self.assertEqual(self.job._launch.call_count, int(expected is False))

    def test_background_requires_a_well_formed_positive_open_hint(self):
        self.assert_availability(None)
        for change in ({"schema_version": True}, {"revision": True}, {"revision": 0},
                       {"mission_id": "other"}, {"workspace_root": "other"}, {"pauses": {}},
                       {"pauses": [{"operation_id": "x", "reason": "unknown"}]},
                       {"pauses": [{"operation_id": "", "reason": "quota"}]}):
            with self.subTest(change=change):
                self.file.write_text(json.dumps(_state(self.root, **change)))
                self.assert_availability(None)
        for reason in ("quota", "operator", "maintenance"):
            self.file.write_text(json.dumps(_state(self.root, pauses=[{"operation_id": "x", "reason": reason}])))
            self.assert_availability(True)
        self.file.write_text(json.dumps(_state(self.root)))
        self.file.chmod(0o600)
        self.assert_availability(False)
        self.file.chmod(0o620)
        self.assert_availability(None)
        self.file.chmod(0o600)
        self.file.parent.chmod(0o720)
        self.assert_availability(None)
        self.file.parent.chmod(0o700)
        real = self.file.rename(self.root / "other.json")
        self.file.symlink_to(real)
        self.assert_availability(None)
        self.file.unlink()
        self.file.write_bytes(b"{" + b" " * bridge.MAX_FRAME + b"}")
        self.assert_availability(None)
        self.file.write_bytes(b"{")
        self.assert_availability(None)

    def test_no_fork_on_idle_missing_hooks_or_until_stale_result_backoff_expires(self):
        _private_json(self.file, _state(self.root))
        for handle in (None, SimpleNamespace()):
            job = audit.InventoryAudit(handle, self.root, PROJECT, MISSION, self.root, self.root)
            job._launch = Mock()
            job.poll(work=True)
            job._launch.assert_not_called()
        self.job.poll(work=False)
        self.job.published = True
        for state in (0, 1, 2, 4):
            self.handle.rhx_lineage_audit_status.return_value = state
            self.job.poll(work=True)
            self.assertTrue(self.job.published)
        self.handle.rhx_lineage_audit_status.return_value = 3
        with patch.object(audit, "time") as clock:
            clock.monotonic.return_value = 100
            self.job.poll(work=True)
            self.assertFalse(self.job.published)
            self.assertGreater(self.job.eligible_at, 100)
            self.job.poll(work=True)
            self.job._launch.assert_not_called()
            clock.monotonic.return_value = self.job.eligible_at
            self.job.poll(work=True)
            self.job._launch.assert_called_once_with()


def _fixture_main():
    runtime = Path(sys.argv[2])
    mode = sys.argv[3]
    supervisor = os.getpid()
    grant = None

    def authorize(pid):
        nonlocal grant
        if os.getpid() != supervisor:
            raise AssertionError("only the parent grants or revokes an audit")
        if pid:
            grant = pid
            _private_json(runtime / f"grant-{pid}", {"parent": supervisor, "pid": pid})
            return int(mode != "reject-parent")
        _private_json(runtime / "revoked", {"pid": grant, "gone": not Path(f"/proc/{grant}").exists()})
        return 1

    def prepare():
        # Do not wait for a file. The actual pipe must order the parent's
        # completed authorization before the child enters this callback.
        pid = os.getpid()
        granted = json.loads((runtime / f"grant-{pid}").read_text())
        _private_json(runtime / "prepared", {"pid": pid, "parent": os.getppid()})
        return int(mode != "reject-child" and granted == {"parent": os.getppid(), "pid": pid})

    def read(workspace, project, mission, directory, release, active):
        os.write(1, b'{"type":"forbidden-audit-frame"}\n')
        os.write(2, b"forbidden-audit-stderr\n")
        _private_json(runtime / "entered", {
            "pid": os.getpid(), "parent": os.getppid(), "active": active(),
            "bound": (workspace, project, mission, directory, release) ==
                     (str(runtime), PROJECT, MISSION, runtime, bridge._RELEASE_ROOT),
            "request_capabilities": any(probe() is not None for probe in (
                bridge.discovery_pause_probe, bridge.checkpoint_response_notifier,
                bridge.checkpoint_progress_notifier, bridge.pack_admission_gate)),
            "extra_fds": [n for n in os.listdir("/proc/self/fd")
                          if int(n) > 2 and os.path.exists(f"/proc/self/fd/{n}")],
        })
        if mode == "stop-before-reset":
            return audit._RETRY  # Evidence of missed cancellation, without a long hang.
        deadline = time.monotonic() + 3 * TIMEOUT
        while time.monotonic() < deadline:
            if not active():
                return audit._HELD
            if (runtime / "release").is_file():
                return 0
            time.sleep(0.01)
        return audit._RETRY

    handle = SimpleNamespace(rhx_authorize_lineage_audit=Mock(side_effect=authorize),
                             rhx_prepare_lineage_audit=Mock(side_effect=prepare),
                             rhx_lineage_audit_status=Mock(return_value=4))
    bridge._prepare_run_hints = lambda: handle
    bridge._warm_immutable_setup = lambda: None
    audit._read = read
    if mode == "stop-before-reset":
        # Make both shutdown calls occur before the child can replace the
        # inherited supervisor handlers. No sleeps or guessed scheduling order.
        child, reap = audit._child, audit.InventoryAudit._reap
        initial = signal.pthread_sigmask(signal.SIG_BLOCK, ())

        def delayed_child(*args, **kwargs):
            mask = signal.pthread_sigmask(signal.SIG_BLOCK, ())
            _private_json(runtime / "forked", {"pid": os.getpid(), "masked": signal.SIGTERM in mask})
            _await_file(runtime / "final-wait")
            return child(*args, **kwargs)

        def observed_reap(self, *, wait=False):
            if wait and self.pid is not None:
                mask = signal.pthread_sigmask(signal.SIG_BLOCK, ())
                _private_json(runtime / "final-wait", {"pid": self.pid, "restored": mask == initial})
            return reap(self, wait=wait)

        audit._child = delayed_child
        audit.InventoryAudit._reap = observed_reap
    return bridge.run_worker(_dispatch, workspace_root=runtime, project_id=PROJECT,
                             mission_id=MISSION, runtime_dir=runtime, parent_pid=int(sys.argv[4]))


class _AuditHarness(_Harness):
    """Reuse the existing Host framing, request fixture and bounded cleanup."""

    def __init__(self, case, mode="allow"):
        self.case = case
        self.temporary = tempfile.TemporaryDirectory(prefix="rh-audit-bridge-")
        self.runtime = Path(self.temporary.name).resolve()
        self.runtime.chmod(0o700)
        (self.runtime / "participant-control").mkdir(mode=0o700)
        _private_json(self.runtime / "participant-control" / "state.json", _state(self.runtime))
        self.owner_pid = os.getpid()
        self.process = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--audit-fixture", str(self.runtime),
             mode, str(self.owner_pid)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, start_new_session=True)
        case.addCleanup(self.close)
        self.worker_pid = self.process.pid
        self.buffer = bytearray()
        self.child_pids = []
        self.ordinal = 0
        self.ordinals = {}
        case.assertEqual(self.frame(), {"type": "ready"})

    def assert_revoked(self):
        revocation = _await_file(self.runtime / "revoked")
        pid = revocation["pid"]
        self.case.assertEqual(list(self.runtime.glob("grant-*")), [self.runtime / f"grant-{pid}"])
        self.case.assertIs(revocation["gone"], True)
        self.assert_reaped(pid)
        return pid


@unittest.skipUnless(LINUX, "Linux fork owner")
class InventoryBridgeLifecycleTests(unittest.TestCase):
    def test_stop_before_child_resets_inherited_handlers_is_not_lost(self):
        host = _AuditHarness(self, "stop-before-reset")
        invocation = host.invoke("waiting", action="wait")
        request_pid = host.entered(invocation)["pid"]
        forked = _await_file(host.runtime / "forked")
        host.send({"type": "close"})
        host.complete(invocation[0], code=None, signame="SIGUSR2")
        self.assertEqual(host.process.wait(timeout=TIMEOUT), 0)
        self.assertEqual(_await_file(host.runtime / "final-wait"),
                         {"pid": forked["pid"], "restored": True})
        self.assertTrue(forked["masked"])
        self.assertFalse((host.runtime / "entered").exists())
        self.assertEqual(host.assert_revoked(), forked["pid"])
        host.assert_reaped(request_pid)

    def test_denied_authorization_or_failed_child_preparation_reap_without_disabling_requests(self):
        for mode in ("reject-parent", "reject-child"):
            with self.subTest(mode=mode):
                host = _AuditHarness(self, mode)
                active = host.invoke("existing", action="wait")
                request_pid = host.entered(active)["pid"]
                pid = host.assert_revoked()
                self.assertNotEqual(request_pid, pid)
                prepared = host.runtime / "prepared"
                if mode == "reject-parent":
                    self.assertFalse(prepared.exists())
                else:
                    self.assertEqual(_await_file(prepared), {"pid": pid, "parent": host.worker_pid})
                self.assertFalse((host.runtime / "entered").exists())
                sibling = host.invoke("after-rejection")
                host.complete(sibling[0])
                self.assertTrue(sibling[2].is_file())
                host.released(active)
                host.complete(active[0])
                host.assert_reaped(request_pid)
                host.shutdown()
                self.assertEqual(host.assert_revoked(), pid)

    def test_audit_completion_is_not_a_request_completion_or_authority_to_release_a_pack(self):
        host = _AuditHarness(self)
        waiting, request_pid = host.waiting_pack("waiting")
        entered = _await_file(host.runtime / "entered")
        self.assertEqual(entered, {"pid": entered["pid"], "parent": host.worker_pid,
                                   "bound": True, "active": True, "request_capabilities": False,
                                   "extra_fds": []})
        self.assertNotEqual(entered["pid"], request_pid)
        self.assertEqual(_await_file(host.runtime / "prepared"),
                         {"pid": entered["pid"], "parent": host.worker_pid})
        # Complete a real request while the audit and deferred pack are outstanding.
        sibling = host.invoke("ordinary")
        self.assertEqual(host.complete(sibling[0])["stderr"], "")
        (host.runtime / "release").touch()
        self.assertEqual(host.assert_revoked(), entered["pid"])
        self.assertFalse(waiting[2].exists())
        host.send({"type": "pack_decision", "id": waiting[0],
                   "ordinal": waiting[3]["ordinal"], "allowed": True})
        host.complete(waiting[0])
        self.assertTrue(json.loads(waiting[2].read_text())["allowed"])
        host.assert_reaped(request_pid)
        host.shutdown()
        host.assert_revoked()
        self.assertEqual(host.process.stdout.read(), b"")
        self.assertEqual(host.process.stderr.read(), b"")

    def test_mid_read_maintenance_hold_discards_only_the_optional_audit(self):
        host = _AuditHarness(self)
        invocation = host.invoke("already-admitted", action="wait")
        request_pid = host.entered(invocation)["pid"]
        audit_pid = _await_file(host.runtime / "entered")["pid"]
        control = host.runtime / "participant-control"
        _private_json(control / "next", _state(host.runtime, revision=2,
                      pauses=[{"operation_id": "held", "reason": "maintenance"}]))
        os.replace(control / "next", control / "state.json")
        self.assertEqual(host.assert_revoked(), audit_pid)
        self.assertTrue(Path(f"/proc/{request_pid}").is_dir())
        self.assertFalse(invocation[2].exists())
        host.released(invocation)
        host.complete(invocation[0])
        host.assert_reaped(request_pid)
        self.assertTrue(invocation[2].is_file())
        host.shutdown()
        self.assertEqual(host.assert_revoked(), audit_pid)

    def test_shutdown_and_invalid_control_reap_both_distinct_children(self):
        for how in ("close", "eof", "forged-audit"):
            with self.subTest(how=how):
                host = _AuditHarness(self)
                invocation, request_pid = host.waiting_pack("pending")
                pid = _await_file(host.runtime / "entered")["pid"]
                self.assertNotEqual(pid, request_pid)
                if how == "close":
                    host.send({"type": "close"})
                elif how == "eof":
                    host.process.stdin.close()
                else:
                    host.send({"type": "audit_ordinary_identity_lineage", "action": "publish"})
                if how != "forged-audit":
                    host.complete(invocation[0], code=None, signame="SIGUSR2")
                self.assertEqual(host.process.wait(timeout=TIMEOUT), int(how == "forged-audit"))
                self.assertEqual(host.assert_revoked(), pid)
                host.assert_reaped(request_pid)
                self.assertFalse(invocation[2].exists())
                self.assertEqual(list(host.runtime.glob(invocation[1].name + "-*/sealed")), [])
                self.assertEqual(host.process.stdout.read(), b"")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--audit-fixture"]:
        raise SystemExit(_fixture_main())
    unittest.main()
