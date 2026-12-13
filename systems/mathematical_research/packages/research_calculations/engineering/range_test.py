"""Provider-free range checks for the staging guest, optionally against an installed package."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from math import gcd, isqrt
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from uuid import uuid4

INSTALLED = os.environ.get("VM_RH_CALCULATION_ROOT")
ROOT = Path(INSTALLED) if INSTALLED else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import managed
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
        if INSTALLED:
            check = subprocess.check_output(["/usr/bin/python3", "-I", "-B", str(ROOT / "calculate.py"), "check"])
            cls.pin = json.loads(check)["calculationPackage"]
        else:
            cls.pin = {"packageId": "range-fixture", "identity": _sha(b"fixture")}

    def setUp(self):
        area = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(area.cleanup)
        self.work = Path(area.name)
        self.params = dict(operation="range", calculationPackage=self.pin, range=dict(start=-7, stop=14, span=5))
        self.callback = "def compute(lo, hi, options, inputs): return sum(i*i for i in range(lo, hi))"

    def _state(self, workspace=None, prior=None, delivery=None):
        workspace = workspace or self.work
        token = uuid4().hex
        # Source mode substitutes only the unavailable sealed installation.
        # The installed case loads solely from the selected package.
        install = "" if INSTALLED else f"import calculate\ncalculate.installed = lambda: ({self.pin!r}, {{}})\n"
        self.program = ("exec /usr/bin/python3 -I -B - <<'PY'\nimport sys\n"
                        f"sys.path.insert(0, {str(ROOT)!r})\n{install}"
                        "from engineering.range import run\n"
                        f"{self.callback}\nraise SystemExit(run(compute))\nPY")
        inputs = [dict(reference="fixture-" + name, identity=identity(workspace / name))
                  for name in self.params.get("inputPaths", [])]
        return dict(calculationId="range-" + token, runToken=token, sourceIdentity=_sha(self.program.encode()),
                    parameters=deepcopy(self.params), inputs=inputs,
                    progress=dict(identity=managed.PROGRESS, reference=str(workspace / (token + ".progress"))),
                    stateReceiptPath=str(workspace / (token + ".receipt")),
                    resumeFrom=prior, resumeMaterials=delivery)

    def _invoke(self, state, *, code=0, stop=None):
        receipt = Path(state["stateReceiptPath"])
        progress = Path(state["progress"]["reference"])
        workspace = receipt.parent
        with subprocess.Popen(["/bin/sh", "-c", self.program], cwd=workspace, start_new_session=True,
                              env=dict(os.environ, RH_CALCULATION_STATE=json.dumps(state)),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                if stop:
                    deadline = time.monotonic() + 15
                    while process.poll() is None and time.monotonic() < deadline:
                        if progress.exists():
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


if __name__ == "__main__":
    unittest.main()
