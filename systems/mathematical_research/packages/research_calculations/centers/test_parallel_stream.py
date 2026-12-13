"""Exercise the real singleton commits and coordinator using a two-wire numerical fixture."""

from __future__ import annotations

from contextlib import redirect_stdout
import errno
import io
import multiprocessing
import os
from pathlib import Path
import shutil
import signal
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

if __package__:
    from . import parallel_stream as parallel
else:
    import parallel_stream as parallel

s, q = parallel.stream, parallel.q
JET = {"method": "chart-fixed", "model": "6.46e-50", "library_sha256": "c"*64}


def plan(sign):
    return {"schema": "level90-plan.v1", "n": 1009, "center": {"x": [1, 8], "y": [1, 1]},
            "characters": [{"j": 4, "b": 0, "c": 0}],
            "terms": [{"pattern": 0, "x": 3, "y": 2, "sign": sign}]}


def wait_until(ready):
    deadline = time.monotonic() + 15
    while not ready():
        if time.monotonic() > deadline:
            raise TimeoutError("test participant did not make progress")
        time.sleep(0.005)


class Parallel(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.args = SimpleNamespace(out=self.root / "out", batch=self.root / "batch",
                                    binary=Path(sys.executable), jet_library=Path(sys.executable),
                                    comparator=None)
        self.raw = q.canonical({"schema": "level90-batch.v1", "plans": [plan(1), plan(-1), plan(1)]})
        self.args.batch.write_bytes(self.raw)
        self.enterContext(patch.object(s.geo, "ROWS", 2))
        self.enterContext(patch.object(s, "STEPS", 3))
        self.enterContext(patch.object(s, "stopping", False))
        self.enterContext(patch.object(s, "invoke", self.numerical))
        self.enterContext(patch.object(q, "jet_binding", return_value=JET))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.pause = self.failing_index = None
        self.barrier = self.await_stop = False

    def test_read_replaced_progress_and_refuse_shared_or_linked_files(self):
        path = self.root / "progress.json"
        self.assertIsNone(parallel.live_progress(path))
        path.write_bytes(b'{"completed":0}')
        original = os.fstat

        def supersede(fd):
            replacement = self.root / "progress.new"
            replacement.write_bytes(b'{"completed":1}')
            os.replace(replacement, path)
            return original(fd)

        with patch.object(os, "fstat", side_effect=supersede):
            self.assertIsNone(parallel.live_progress(path))
        self.assertEqual(parallel.live_progress(path), {"completed": 1})
        link = self.root / "shared"
        link.hardlink_to(path)
        with self.assertRaises(ValueError):
            parallel.live_progress(path)
        link.unlink()
        link.symlink_to(path)
        with self.assertRaises(OSError):
            parallel.live_progress(link)

    def numerical(self, args, index, spec, progress):
        """Only numerical evaluation is simulated. Use the actual on-disk center protocol."""
        self.assertEqual(index, 0)
        i = int(args.out.name.split("-")[1])
        self.assertEqual(spec[0], q.canonical(plan(-1 if i == 1 else 1)))
        active = args.out / "active"
        active.mkdir(exist_ok=True)
        blocks = {"jet-0": [0], "jet-1": [1]}
        case = dict(plan_sha256=spec[1], rows=2, labels="plan", patterns=1, records=1)
        state = q.Checkpoints(active, {"cases": [case], "blocks": blocks, "jet": JET},
                              [*blocks, "jets"])
        with (self.root / f"calls-{i}").open("a") as calls:
            calls.write(str(state.finished_jets) + "\n")
        payload = bytes(s.geo.WIDTH*s.geo.COLUMNS)
        for key in blocks:
            if key in state.done:
                continue
            q.publish(state.parts / (key+".q144"), payload)
            state.save(key, {"errors": ["0"], "sha256": q.sha(payload)})
            progress.publish(state.finished_jets, "rows")
            if self.failing_index == i:
                raise SystemExit(7)
            if self.barrier and i < 2:
                wait_until(lambda: s.stopping or (self.root / "admission").exists())
                if i == 0:
                    wait_until(lambda: s.stopping or (self.root / "second").exists())
            if self.await_stop:
                (self.root / f"ready-{i}").touch()
                wait_until(lambda: s.stopping)
            if s.stopping or self.pause == i:
                return None
        for name in ("center.request", "center.expected"):
            q.publish(active / name, payload)
        sign = -1 if i == 1 else 1
        scope = dict(finite_error_numerator="17", taylor_tail_upper_numerator="2",
                     model_allowance_per_jet=JET["model"], charged_jet_occurrences=s.geo.SUPPORT)
        result = dict(case, input_sha256=q.sha(payload), response_sha256=q.sha(payload),
                      executed={"method": "sparse-fused", "sha256": "d"*64},
                      outer=dict(real=str(sign*(2**215 + 3)), imag=str(-9*sign),
                                 denominator_bits=879, error_denominator_bits=192,
                                 error_numerator="19", error_scope=scope))
        state.save("jets", result)
        generation = dict(method=JET["method"], model_error_per_jet=JET["model"],
                          library_sha256=JET["library_sha256"])
        raw = q.canonical(dict(cases=[result], binding_sha256=state.identity, generation=generation,
                               input_kind="level-90-research-center", outer_kind="research-plan"))
        q.publish(active / "report.json", raw)
        state.progress("completed")
        if i == 1:
            (self.root / "second").touch()
        return {"status": "completed", "verified_cases": 1, "sha256": q.sha(raw)}

    def run_with(self, capacity):
        with parallel.locked(self.args.out), patch.object(parallel.center_capacity, "capacity", capacity):
            return parallel.run(self.args)

    def test_concurrent_order_duplicates_and_pressure(self):
        self.barrier = True

        def capacity(plans, active, out):
            self.assertEqual(out, self.args.out)
            self.assertTrue(all(type(p[0]) is bytes and p[2:] == (1, 1) for p in plans))
            if len(active) == 2:
                self.assertEqual(set(active), {0, 1})
                self.assertEqual(active[1][0], q.canonical(plan(-1)))
                (self.root / "admission").touch()
            return 2 - len(active)

        self.assertEqual(self.run_with(capacity), 0)
        out = self.args.out
        report = s.read(out / "report.json")
        self.assertEqual(report["parallel"], dict(peak_active=2, launched=3,
                                                   recovered_centers=0, capacity_waits=1))
        self.assertEqual(report["jet_method"], "chart-fixed")
        self.assertEqual(report["records"], 3)
        self.assertEqual(report["outer"]["real"], str(2**215 + 3))
        self.assertEqual(report["outer"]["imag"], "-9")
        self.assertEqual(report["outer"]["error_numerator"], "57")
        self.assertEqual([e["index"] for e in report["center_results"]], [0, 1, 2])
        for i, entry in enumerate(report["center_results"]):
            self.assertEqual(entry["run"], report["binding_sha256"])
            self.assertEqual(entry["part_binding_sha256"], q.file_sha(out / f"part-{i}/binding.json"))
            self.assertEqual((self.root / f"calls-{i}").read_text(), "0\n")
        self.assertEqual(self.run_with(lambda *_: self.fail_unexpected()), 0)
        self.assertEqual(s.read(out / "report.json"), report)
        self.assertEqual(s.read(out / "progress.json")["initialCompleted"], 9)

    def fail_unexpected(self):
        raise AssertionError("completed center was rescheduled")

    def test_singleton_uses_inherited_plan_and_exact_canonical_binding(self):
        parse = s.parse_batch
        coordinator = os.getpid()

        def once(raw, *, compact):
            self.assertEqual(os.getpid(), coordinator, "participant decoded an inherited plan")
            return parse(raw, compact=compact)

        self.args.batch.write_bytes(self.raw + b"\n")
        with patch.object(s, "parse_batch", side_effect=once) as decode:
            self.assertEqual(self.run_with(lambda *_: 3), 0)
            decode.assert_called_once_with(self.raw + b"\n", compact=True)
        root = s.read(self.args.out / "binding.json")
        self.assertEqual(root["stream"]["batch_sha256"], q.sha(self.raw + b"\n"))
        for i, sign in enumerate((1, -1, 1)):
            single = q.canonical({"schema": "level90-batch.v1", "plans": [plan(sign)]})
            path = self.args.out / f"part-{i}/binding.json"
            self.assertEqual(s.read(path)["batch_sha256"], q.sha(single))
            self.assertEqual(root["parts"][i], [i, q.sha(q.canonical(plan(sign))), q.file_sha(path)])

    def test_participant_checks_plan_and_runtime_against_slot_before_launch(self):
        plans = s.parse_batch(self.raw, compact=True)
        binding = parallel.identity(self.args, self.raw, plans)
        run = binding["parts"][0][2]
        with patch.object(parallel.os, "setsid"), patch.object(parallel.signal, "signal"):
            with self.assertRaisesRegex(ValueError, "singleton binding"):
                parallel.participant(self.args, 0, plans[1], run)
            self.args.binary = self.args.batch
            with self.assertRaisesRegex(ValueError, "singleton binding"):
                parallel.participant(self.args, 0, plans[0], run)
        self.assertFalse((self.root / "calls-0").exists())
        self.assertFalse((self.args.out / "part-0/binding.json").exists())

    def test_saved_transfer_rebuilds_only_missing_rows(self):
        self.pause = 1
        self.assertEqual(self.run_with(lambda _, active, out: 1-len(active)), 75)
        old = self.args.out
        self.assertEqual(s.read(old / "progress.json")["completed"], 4)
        self.args.out = out = self.root / "restored"
        out.mkdir()
        # Copy exactly the allowed managed transfer set, with no progress or reports.
        for name in ("binding.json", "part-0/binding.json", "part-0/partial/center-0.json",
                     "part-1/binding.json", "part-1/active/binding.json",
                     "part-1/active/partial/jet-0.json", "part-1/active/partial/jet-0.q144"):
            (out / name).parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(old / name, out / name)
        (out / "part-1/partial").mkdir()
        self.pause = None
        s.stopping = False
        block = out / "part-1/active/partial/jet-0.q144"
        saved = block.read_bytes()
        block.write_bytes(b"\x01"+saved[1:])
        with self.assertRaisesRegex(ValueError, "chart data differs"):
            self.run_with(lambda *_: 2)
        block.write_bytes(saved)
        self.assertEqual(self.run_with(lambda *_: 2), 0)
        snap = s.read(out / "progress.json")
        self.assertEqual((snap["initialCompleted"], snap["completed"], snap["total"]), (4, 9, 9))
        self.assertEqual((self.root / "calls-0").read_bytes(), b"0\n")
        self.assertEqual((self.root / "calls-1").read_bytes(), b"0\n1\n")
        self.assertEqual((self.root / "calls-2").read_bytes(), b"0\n")
        self.assertEqual(s.read(out / "report.json")["parallel"]["recovered_centers"], 1)

    def test_noncanonical_slot_index_input_and_receipt_rejected(self):
        self.assertEqual(self.run_with(lambda *_: 3), 0)
        out = self.args.out
        self.args.batch.write_bytes(self.raw+b"\n")
        with self.assertRaisesRegex(ValueError, "batch differs"):
            self.run_with(lambda *_: 3)
        self.args.batch.write_bytes(self.raw)
        for name in ("part-00", "part-3", "partial"):
            (out / name).mkdir()
            with self.assertRaisesRegex(ValueError, "unexpected parallel part"):
                self.run_with(lambda *_: 3)
            (out / name).rmdir()
        part = out / "part-0/partial/center-0.json"
        entry = s.unpack(part)
        part.write_bytes(q.canonical(s.envelope(dict(entry, index=1))))
        with self.assertRaisesRegex(ValueError, "coverage mismatch"):
            self.run_with(lambda *_: 3)

    def test_idle_unsafe_capacity_never_launches(self):
        def full_disk(*_):
            raise OSError(errno.ENOSPC, "test pressure")

        for capacity, code, issue in ((lambda *_: 0, 78, "memory"), (full_disk, 79, "disk")):
            self.assertEqual(self.run_with(capacity), code)
            snap = s.read(self.args.out / "progress.json")
            self.assertEqual(snap["failureCode"], issue+"_estimate_exceeds_available")
            self.assertEqual(snap["parallel"]["launched"], 0)
            self.assertEqual(list(self.args.out.glob("part-*")), [])

    def test_failure_drains_other_children(self):
        self.failing_index = 0
        self.await_stop = True
        before = {p.pid for p in multiprocessing.active_children()}
        with self.assertRaisesRegex(RuntimeError, "failed with exit 7"):
            self.run_with(lambda *_: 2)
        self.assertEqual({p.pid for p in multiprocessing.active_children()}, before)
        self.assertEqual(s.read(self.args.out / "progress.json")["phase"], "failed")
        self.assertFalse((self.args.out / "report.json").exists())

    def test_group_stop_drains_and_releases_locks(self):
        self.await_stop = True
        for sig in (signal.SIGINT, signal.SIGTERM):
            self.args.out = self.root / f"signal-{sig}"
            for i in range(2):
                (self.root / f"ready-{i}").unlink(missing_ok=True)

            def supervisor():
                # Own a separate session. No signal can reach the test runner.
                os.setsid()
                signal.signal(signal.SIGTERM, s.request_stop)
                signal.signal(signal.SIGINT, s.request_stop)

                def capacity(plans, active, out):
                    if not active:
                        return 2
                    wait_until(lambda: all((self.root / f"ready-{i}").exists() for i in range(2)))
                    os.killpg(os.getpid(), sig)
                    return 0

                raise SystemExit(self.run_with(capacity))

            proc = multiprocessing.get_context("fork").Process(target=supervisor)
            proc.start()
            proc.join()
            self.assertEqual(proc.exitcode, 75)
            proc.close()
            with parallel.locked(self.args.out):
                snap = s.read(self.args.out / "progress.json")
                self.assertEqual((snap["completed"], snap["phase"]), (2, "saved"))
                self.assertEqual(snap["parallel"]["active"], 0)
                self.assertFalse((self.args.out / "part-2").exists())


if __name__ == "__main__":
    unittest.main()
