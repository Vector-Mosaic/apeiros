"""Interrupt, recover and challenge local CPU range calculations."""
from __future__ import annotations

from contextlib import chdir
from copy import deepcopy
import hashlib
import inspect
import json
from math import gcd, isqrt
import os
from pathlib import Path
import shutil
import signal
import shlex
import subprocess
import sys
import tempfile
from textwrap import dedent
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import managed
import calculate
from choice import encode, identity
from engineering import range as ranges
from engineering.range_example import forms


def _reference(d):
    """Factor ac for each |b|, generating signs only off the identified edges."""
    answer = []
    for b in range(isqrt(-d // 3) + 1):
        product, residue = divmod(b*b - d, 4)
        if residue:
            continue
        for a in range(max(1, b), isqrt(product) + 1):
            c, remainder = divmod(product, a)
            if not remainder and gcd(gcd(a, b), c) == 1:
                answer.append([a, b, c])
                if 0 < b < a < c:
                    answer.append([a, -b, c])
    return sorted(answer)


def _sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


class RangeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pin = calculate.source_pin()

    def setUp(self):
        area = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(area.cleanup)
        self.work = Path(area.name)
        self.params = dict(operation="range", calculationPackage=self.pin, range=dict(start=-7, stop=14, span=5))
        self.callback = "def compute(lo, hi, options, inputs): return sum(i*i for i in range(lo, hi))"

    def _state(self, workspace=None, prior=None, delivery=None):
        workspace = workspace or self.work
        token = uuid4().hex
        self.program = (f"exec {shlex.quote(sys.executable)} -I -B - <<'PY'\nimport json, os, sys\n"
                        f"sys.path.insert(0, {str(ROOT)!r})\n"
                        "from engineering.range import run\n"
                        f"{self.callback}\n"
                        "raise SystemExit(run(compute, json.loads(os.environ['TEST_REQUEST'])))\nPY")
        inputs = [dict(reference="fixture-" + name, identity=identity(workspace / name))
                  for name in self.params.get("inputPaths", [])]
        return dict(calculationId="range-" + token, runToken=token, sourceIdentity=_sha(self.program.encode()),
                    parameters=deepcopy(self.params), inputs=inputs,
                    progress=dict(identity=managed.PROGRESS, reference=str(workspace / (token + ".progress"))),
                    stateReceiptPath=str(workspace / (token + ".receipt")),
                    resumeFrom=prior, resumeMaterials=delivery)

    def _invoke(self, state, *, code=0, stop=None, ready=()):
        receipt = Path(state["stateReceiptPath"])
        progress = Path(state["progress"]["reference"])
        workspace = receipt.parent
        with subprocess.Popen(["/bin/sh", "-c", self.program], cwd=workspace, start_new_session=True,
                              env=dict(os.environ, TEST_REQUEST=json.dumps(state)),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                if stop:
                    deadline = time.monotonic() + 15
                    while process.poll() is None and time.monotonic() < deadline:
                        if progress.exists() and all((workspace / name).exists() for name in ready):
                            row = json.loads(progress.read_bytes())
                            if row["unit"] == "range_shards" and row["initialCompleted"] < row["completed"] < row["total"]:
                                os.killpg(process.pid, stop)
                                (workspace / "hold").unlink()
                                break
                        time.sleep(0.005)
                stdout, stderr = process.communicate(timeout=30)
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
        self.assertEqual(process.returncode, code, stderr[-1500:].decode(errors="replace"))
        row = json.loads(progress.read_bytes())
        self.assertEqual(row["runToken"], state["runToken"])
        if code not in (0, 75):
            self.assertFalse(receipt.exists())
            return row["failureCode"]
        original = json.loads(receipt.read_bytes())
        self.assertEqual(original["files"], json.loads(stdout)["files"])
        self.assertEqual(original["resumedFrom"], state["resumeFrom"])
        self.assertEqual(original["resumedMaterials"], state["resumeMaterials"])
        self.assertEqual(original["progress"]["mathematicalScope"], ranges.SCOPE)
        self.assertEqual(original["disposition"], "saved" if code else "completed")
        file, = original["files"]
        path = Path(file["path"])
        self.assertEqual(managed.file_row(path), file)
        history = (path.parent / "progress.jsonl").read_bytes().splitlines()
        self.assertEqual(json.loads(history[-1])["completed"], row["completed"])
        return original, path

    def test_reduced_forms_against_factorization_including_imprimitive_and_edges(self):
        for d in (-3, -4, -12, -20, -23, -84, -160, -1000032):
            with self.subTest(d=d):
                self.assertEqual(forms(1, isqrt(-d // 3) + 1, dict(discriminant=d), ()), _reference(d))
        d = -10000003
        self.callback = "from engineering.range_example import forms as compute"
        self.params.update(options=dict(discriminant=d), range=dict(start=1, stop=isqrt(-d // 3) + 1, span=79))
        receipt, path = self._invoke(self._state())
        rows = ranges.verify(path, receipt)
        self.assertEqual([triple for _, _, values in rows for triple in values], _reference(d))

    def _pilot(self, compute, left=-2, right=14, **options):
        options.setdefault("source_identity", _sha(b"pilot fixture"))
        with chdir(self.work):
            return ranges.pilot(compute, self.params, sample_start=left, sample_stop=right, **options)

    def test_pilot_measures_only_sample_and_keeps_first_shard(self):
        (self.work / "constant").write_bytes(b"73")
        self.params.update(inputPaths=["constant"], options={"power": 3}, workers=2)
        state = self._state()

        def compute(lo, hi, options, inputs):
            # Test-only invocation trace. Exactly one sample control pass and
            # one interrupted+resumed pass must account for every invocation.
            with Path(str(lo) + ".calls").open("ab") as f:
                f.write(b"x")
            return sum(x**options["power"] for x in range(lo, hi)) + int(inputs[0].read_bytes())

        report = self._pilot(compute, inputs=state["inputs"], source_identity=state["sourceIdentity"])
        self.assertEqual(report["planned"]["binding"], managed.binding(state))
        self.assertNotEqual(report["sample"]["binding"], report["planned"]["binding"])
        self.assertEqual(report["planned"]["shards"], 5)
        self.assertEqual(report["sample"]["shards"], 4)
        self.assertEqual(report["rows"], [[str(lo), str(hi), sum(x**3 for x in range(lo, hi)) + 73]
                                          for lo, hi in ((-2, 3), (3, 8), (8, 13), (13, 14))])
        self.assertEqual(report["recovery"]["savedShards"], 1)
        self.assertEqual(report["recovery"]["resumedShards"], 3)
        self.assertEqual({int(p.stem): p.read_bytes() for p in self.work.glob("*.calls")},
                         {-2: b"xx", 3: b"xx", 8: b"xx", 13: b"xx"})
        projection = report["design"]["projection"]
        elapsed = projection["pilots"][0]["elapsedMs"]
        self.assertGreater(elapsed, 0)
        self.assertEqual(projection, dict(unit="range_shards", targetUnits="5",
                                          pilots=[dict(units="4", elapsedMs=elapsed)]))
        self.assertEqual(report["forecast"]["linearMs"], str((elapsed * 5 + 3) // 4))
        self.assertEqual(report["forecast"]["byElementMs"], str((elapsed * 21 + 15) // 16))
        self.assertTrue(report["forecast"]["includesLastShard"])
        self.assertEqual(report["sample"]["lastShardElements"], "1")
        self.assertEqual(report["sample"]["elements"], "16")
        self.assertIsNone(report["smallerSample"])
        self.assertIsNone(report["reference"])
        self.assertFalse(list(self.work.glob("rh-range-pilot-*")))
        self.assertFalse(Path(state["stateReceiptPath"]).exists())
        self.assertFalse(Path(state["progress"]["reference"]).exists())

    def test_larger_window_tail_and_host_units_agree_with_real_calculation(self):
        (self.work / "constant").write_bytes(b"19")
        self.params.update(inputPaths=["constant"], options=dict(power=2))

        def compute(lo, hi, options, inputs):
            return sum(i**options["power"] for i in range(lo, hi)) + int(inputs[0].read_bytes())

        def squares(end):
            return end * (end - 1) * (2 * end - 1) // 6

        def reference(lo, hi, options, inputs):
            return squares(hi) - squares(lo) + int(inputs[0].read_bytes())

        self.callback = dedent(inspect.getsource(compute))
        state = self._state()
        report = self._pilot(compute, 3, 13, larger_sample=(-2, 14), reference=reference,
                             source_identity=state["sourceIdentity"], inputs=state["inputs"])
        receipt, path = self._invoke(state)
        self.assertEqual(report["rows"], [[str(a), str(b), v] for a, b, v in ranges.verify(path, receipt) if a >= -2])
        self.assertEqual(report["reference"]["checkedShards"], 4)
        projection = report["design"]["projection"]
        self.assertEqual(projection["unit"], receipt["progress"]["unit"])
        self.assertEqual(projection["targetUnits"], str(receipt["progress"]["total"]))
        self.assertEqual(report["planned"]["binding"], receipt["progress"]["calculationBinding"])
        first, last = report["smallerSample"], report["sample"]
        self.assertEqual([first["lastShardElements"], last["lastShardElements"]], ["5", "1"])
        self.assertEqual(projection["pilots"], [dict(units="2", elapsedMs=first["elapsedMs"]),
                                                dict(units="4", elapsedMs=last["elapsedMs"])])
        for window in first, last:
            self.assertGreaterEqual(window["workers"], 1)
            self.assertLessEqual(window["workers"], window["shards"])
            slow = window["slowestDispatch"]
            self.assertIn((slow["start"], slow["stop"]),
                          [(lo, hi) for lo, hi, _ in report["rows"] if int(window["start"]) <= int(lo)
                           and int(hi) <= int(window["stop"])])
            self.assertTrue(1 <= slow["elapsedMs"] <= window["elapsedMs"])

    def test_pilot_rejects_altered_overlap_and_wrong_reference(self):
        def changes(lo, hi, options, inputs):
            marker = Path(str(lo))
            if marker.exists():
                return False
            marker.touch()
            return 0

        with self.assertRaisesRegex(ValueError, "changed shared results"):
            self._pilot(changes, 3, 13, larger_sample=(-2, 14))
        with self.assertRaisesRegex(ValueError, r"reference differs on \[13, 14\)"):
            self._pilot(lambda a, b, *_: b - a, reference=lambda a, b, *_: 5)
        self.assertFalse(list(self.work.glob("rh-range-pilot-*")))

    def test_pilot_rejects_unbounded_misaligned_or_unbound_samples_before_dispatch(self):
        with patch.object(ranges, "_dispatch", side_effect=AssertionError("work started")):
            for left, right in ((-7, 14), (-12, 3), (-7, 18), (-7, 5), (0, 8), (8, 13), (3, 3),
                                (3, -2), (False, 13), ("-02", 13)):
                with self.subTest(left=left, right=right), self.assertRaises(ValueError):
                    self._pilot(forms, left, right)
            for sample in (True, (), (1, 2, 3), (3, 13), (-7, 14), (-7, 8), (0, 14), (True, 14)):
                with self.subTest(sample=sample), self.assertRaises(ValueError):
                    self._pilot(forms, 3, 13, larger_sample=sample)
            with self.assertRaises(ValueError):
                self._pilot(forms, reference=True)
            with self.assertRaisesRegex(ValueError, "program identity"):
                self._pilot(forms, source_identity="not a digest")
            self.params["calculationPackage"] = dict(self.pin, identity=_sha(b"stale"))
            with self.assertRaisesRegex(ValueError, "package changed"):
                self._pilot(forms)
            self.params.update(calculationPackage=self.pin, inputPaths=["input"])
            (self.work / "input").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "input bytes differ"):
                self._pilot(forms, inputs=[dict(identity=_sha(b"original"), reference="fixture")])

    def test_pilot_compares_exact_rows_not_numeric_equality_or_aggregate(self):
        def changed(lo, hi, options, inputs):
            marker = Path(str(lo))
            if marker.exists():
                return True
            marker.touch()
            return 1

        with self.assertRaisesRegex(ValueError, "contributions differ"):
            self._pilot(changed)

    def test_pilot_rejects_altered_checkpoint_and_input_between_runs(self):
        original = ranges._pilot_run

        def run(*args, **kwargs):
            if saved := kwargs.get("saved"):
                if variation == "checkpoint":
                    path = Path(saved["files"][0]["path"])
                    path.write_bytes(path.read_bytes().replace(b',73]', b',71]'))
                elif variation == "input":
                    (self.work / "input").write_bytes(b"71")
                else:
                    saved["sourceIdentity"] = _sha(b"other")
            return original(*args, **kwargs)

        self.params.update(inputPaths=["input"])
        for variation, error in (("checkpoint", "identity differs"), ("input", "input bytes differ"),
                                 ("source", "unexpected predecessor")):
            (self.work / "input").write_bytes(b"73")
            with self.subTest(variation=variation), patch.object(ranges, "_pilot_run", run), self.assertRaisesRegex(
                    ValueError, error):
                self._pilot(lambda lo, hi, options, paths: int(paths[0].read_bytes()),
                            inputs=[dict(identity=_sha(b"73"), reference="fixture")])

    def test_pilot_exact_counts_beyond_machine_integers(self):
        start, span = 10**30, 10**20
        self.params["range"] = dict(start=str(start), stop=str(start + 4 * span + 1), span=str(span))
        report = self._pilot(lambda lo, hi, options, inputs: str(hi - lo), str(start), str(start + 2 * span))
        self.assertEqual(report["planned"]["elements"], str(4 * span + 1))
        self.assertEqual(report["sample"]["elements"], str(2 * span))
        self.assertEqual(report["planned"]["lastShardElements"], "1")
        self.assertEqual(report["sample"]["lastShardElements"], str(span))
        self.assertFalse(report["forecast"]["includesLastShard"])
        self.assertEqual(report["design"]["projection"]["targetUnits"], "5")
        self.assertEqual(report["design"]["projection"]["pilots"][0]["units"], "2")
        elapsed = report["sample"]["elapsedMs"]
        self.assertEqual(report["forecast"]["byElementMs"], str(2 * elapsed + 1))
        self.assertEqual(report["rows"], [[str(start), str(start + span), str(span)],
                                          [str(start + span), str(start + 2 * span), str(span)]])

    def test_cannot_omit_duplicate_overlap_rebind_or_edit_shards(self):
        receipt, path = self._invoke(self._state())
        rows = ranges.verify(path, receipt)
        self.assertEqual([(lo, hi) for lo, hi, _ in rows], [(-7, -2), (-2, 3), (3, 8), (8, 13), (13, 14)])
        self.assertEqual(sum(row[-1] for row in rows), sum(i*i for i in range(-7, 14)))
        header, *raw = path.read_bytes().splitlines(keepends=True)
        data = sorted(map(json.loads, raw), key=lambda row: int(row[0]))
        other = self.work / "copy.jsonl"
        shutil.copyfile(path, other)
        self.assertEqual(ranges.verify(other, receipt), rows)
        changed = deepcopy(receipt)
        changed["parameters"]["options"] = {"new": True}
        with self.assertRaises(ValueError):
            ranges.verify(other, changed)
        other.write_bytes(header + b"".join(raw).replace(b',169]', b',168]', 1))
        with self.assertRaisesRegex(ValueError, "identity differs"):
            ranges.verify(other, receipt)
        a, b, c, d, e = data
        for records in ([a, b, c, d], [a, b, c, d, d], [a, b, c, d, ["12", "14", e[2]]],
                        [a, b, c, d, ["13", "15", e[2]]], [a, b, [3, 8, 0], d, e], [a, b, c, d, []]):
            # Rebind the fixture file hash so geometry must stand on its own.
            other.write_bytes(header + b"".join(encode(row) + b"\n" for row in records))
            fixture = dict(receipt, files=[managed.file_row(other)])
            with self.subTest(records=records), self.assertRaises(ValueError):
                ranges.verify(other, fixture)

    def test_stop_resume_same_goal_and_verified_delivery(self):
        # Each callback records its use for this test only. The hold exercises
        # process-group signal delivery with work in flight, without timing the math.
        self.callback = """
from pathlib import Path
import time
def compute(lo, hi, options, inputs):
    with Path(str(lo) + ".called").open("xb") as f:
        f.write(b"1")
    deadline = time.monotonic() + 20
    try:
        free = Path("hold").read_text() == str(lo)
    except FileNotFoundError:
        free = True
    while not free and Path("hold").exists():
        if time.monotonic() > deadline:
            raise RuntimeError("test stop not observed")
        time.sleep(.005)
    return str(sum(i**options["power"] for i in range(lo, hi)) + int(inputs[0].read_bytes()))
"""
        start = 10**27 + 3
        self.params.update(range=dict(start=str(start), stop=str(start + 121), span="5"), workers=2,
                           options=dict(power=3), inputPaths=["constant"])
        (self.work / "constant").write_bytes(b"7")
        prior = None
        count = 0
        for signum in (signal.SIGINT, signal.SIGTERM):
            (self.work / "hold").write_text(str(start + 5*count))
            receipt, path = self._invoke(self._state(prior=prior), code=75, stop=signum)
            progress = receipt["progress"]
            self.assertEqual(progress["initialCompleted"], count)
            self.assertGreater(progress["completed"], count)
            self.assertLess(progress["completed"], progress["total"])
            count = progress["completed"]
            self.assertEqual(len(list(self.work.glob("*.called"))), count)
            with self.assertRaises(ValueError):
                ranges.verify(path, receipt)
            # Structural fixture only. Actual trials obtain this from trialResume.
            prior = {key: receipt[key] for key in ("calculationId", "runToken", "sourceIdentity", "files", "progress")}
            prior.update(executionId="fixture-owner", receiptDigest=_sha(encode(receipt)))

        recipient = self.work / "receiver"
        recipient.mkdir()
        local = recipient / "delivered"
        shutil.copyfile(path, local)
        shutil.copyfile(self.work / "constant", recipient / "constant")
        delivery = dict(deliveryId="fixture", recipientExecutionId="receiver",
                        files=[dict(managed.file_row(local), sourcePath=str(path))])
        for variation in ("options", "source", "file", "delivery", "count", "input"):
            state = deepcopy(self._state(recipient, prior, delivery))
            if variation == "options":
                state["parameters"]["options"]["power"] = 2
            elif variation == "source":
                state["resumeFrom"]["sourceIdentity"] = _sha(b"other")
            elif variation == "file":
                local.write_bytes(local.read_bytes()[:-1] + b"!")
            elif variation == "delivery":
                state["resumeMaterials"]["files"][0]["sourcePath"] = str(local)
            elif variation == "count":
                state["resumeFrom"]["progress"]["completed"] -= 1
            else:
                (recipient / "constant").write_bytes(b"8")
            with self.subTest(variation=variation):
                self._invoke(state, code=1)
            shutil.copyfile(path, local)
            shutil.copyfile(self.work / "constant", recipient / "constant")
        receipt, path = self._invoke(self._state(recipient, prior, delivery))
        self.assertEqual(receipt["progress"]["initialCompleted"], count)
        rows = ranges.verify(path, receipt)
        self.assertEqual(len(rows), 25)
        self.assertEqual(sum(int(value) - 7 for _, _, value in rows), sum(i**3 for i in range(start, start + 121)))
        called = [int(p.stem) for p in self.work.rglob("*.called")]
        self.assertEqual(sorted(called), list(range(start, start + 121, 5)))

    def test_bad_geometry_pin_and_failed_worker_do_not_yield_receipts(self):
        state = self._state()
        for change in (dict(span=False), dict(stop=-7), dict(start="-0"), dict(span=0),
                       dict(stop=2**53), dict(stop=str(2**58)), dict(start=" 0")):
            trial = deepcopy(state)
            trial["parameters"]["range"].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                ranges._layout(trial)
        state["parameters"]["calculationPackage"]["identity"] = _sha(b"stale")
        self.assertEqual(self._invoke(state, code=1), "dependency_mismatch")
        self.callback = "def compute(lo, hi, options, inputs): return float('nan')"
        self.assertEqual(self._invoke(self._state(), code=1), "check_failed")

    def test_group_stop_preserves_other_intervals_when_native_child_is_interrupted(self):
        # The native child exits on SIGTERM. Its incomplete interval is
        # retried only after resumption, even if later intervals finished.
        self.params.update(workers=2)
        self.callback = """
from pathlib import Path
import subprocess
def compute(lo, hi, options, inputs):
    with Path(str(lo) + ".calls").open("ab") as f:
        f.write(b"x")
    if lo == -2 and Path("hold").exists():
        with subprocess.Popen(["/bin/sleep", "20"]) as child:
            Path("native.ready").touch()
            status = child.wait()
            if status:
                raise subprocess.CalledProcessError(status, child.args)
            raise RuntimeError("signal never reached the child")
    return sum(i**2 for i in range(lo, hi))
"""
        (self.work / "hold").touch()
        ready = ["native.ready"]
        if len(os.sched_getaffinity(0)) > 1:
            ready.append("3.calls")
        saved, path = self._invoke(self._state(), code=75, stop=signal.SIGTERM, ready=ready)
        positions = {int(json.loads(row)[0]) for row in path.read_bytes().splitlines()[1:]}
        self.assertNotIn(-2, positions)
        self.assertIn(-7, positions)
        if len(ready) > 1:
            self.assertIn(3, positions)
        self.assertEqual(saved["progress"]["completed"], len(positions))
        prior = {key: saved[key] for key in ("calculationId", "runToken", "sourceIdentity", "files", "progress")}
        prior.update(executionId="fixture-owner", receiptDigest=_sha(encode(saved)))
        receipt, path = self._invoke(self._state(prior=prior))
        self.assertEqual(receipt["progress"]["initialCompleted"], len(positions))
        self.assertEqual(sum(v for _, _, v in ranges.verify(path, receipt)), sum(i**2 for i in range(-7, 14)))
        self.assertEqual({int(p.stem): p.read_bytes() for p in self.work.glob("*.calls")},
                         {-7: b"x", -2: b"xx", 3: b"x", 8: b"x", 13: b"x"})

    def test_native_signal_without_coordinator_drain_is_a_real_failure(self):
        self.params.update(workers=1)
        self.callback = """
import subprocess
def compute(lo, hi, options, inputs):
    subprocess.run(["/bin/sh", "-c", "kill -TERM $$"], check=True)
"""
        self.assertEqual(self._invoke(self._state(), code=1), "check_failed")


if __name__ == "__main__":
    unittest.main()
