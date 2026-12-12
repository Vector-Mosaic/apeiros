"""Provider-free staging controls. Supply the built library through --lib."""
from __future__ import annotations

from array import array
import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from controls import fixtures, reference_moments
from footprint import check_memory, forecast, index_shape
from native import LIMIT, Native, SCALE, Table, curves_from, gp_check
from replay import Job, cut, parser as replay_parser, preview, selected_inputs
from tail import wheel_bound


HERE = Path(__file__).resolve().parent
LIBRARY = Path(os.environ.get("RH_EIGHT_LIB", HERE / "libeight.so")).resolve()


class Cases(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.inputs, self.bad, self.fallback = fixtures(self.base)
        self.curves = curves_from(self.inputs, self.bad)
        self.native = Native(LIBRARY, "auto")

    def command(self, state, *args):
        return [sys.executable, str(HERE / "replay.py"), "run", "--lib", str(LIBRARY),
                "--state", str(state), "--curves", str(self.inputs), "--bad", str(self.bad),
                "--workers", str(min(4, len(os.sched_getaffinity(0)))), *args]

    def invoke(self, state, *args, ok=True):
        result = subprocess.run(self.command(state, *args), text=True, capture_output=True)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        self.assertNotEqual(result.returncode, 0)
        return result.stderr

    def test_prime_coverage_and_bad_inputs(self):
        high = 131072
        composite = bytearray(high)
        composite[:2] = b"\x01\x01"
        for p in range(2, 363):
            if not composite[p]:
                for n in range(p*p, high, p):
                    composite[n] = 1
        for n in [2, 3, 4, 100, 997, 1024, 10007, 65536, 99979, high-1]:
            pi = composite[:n+1].count(0)
            self.assertEqual(self.native.count(2, n+1), pi)
            self.assertEqual(self.native.pi(n), pi)
        curve = replace(self.curves[0], P=100, T=1000)
        table = Table(self.native, curve)
        self.addCleanup(table.close)
        traces, _, _ = table.traces(2, curve.P+1)
        with self.assertRaisesRegex(ValueError, "length"):
            table.insert(2, curve.P+1, traces[:-4])
        with self.assertRaisesRegex(ValueError, "Hasse"):
            table.insert(2, curve.P+1, array("i", [100]).tobytes() + traces[4:])
        with self.assertRaisesRegex(ValueError, "bad-prime"):
            replace(curve, bad=((37, 1),)).validate()
        with self.assertRaisesRegex(ValueError, "bad-prime"):
            replace(curve, bad=()).validate()
        with self.assertRaisesRegex(ValueError, "require"):
            replace(curve, T=101**2).validate()
        with self.assertRaisesRegex(ValueError, "Euler factor"):
            gp_check(replace(curve, bad=((37, 1),)), 32)
        # Scale 37a by 37. All prime divisors of its discriminant already
        # occur in the conductor, but this equation is no longer minimal.
        nonminimal = replace(curve, model=(0, 0, 37**3, -37**4, 0), bad=((37, 0),))
        nonminimal.validate()
        with self.assertRaisesRegex(ValueError, "nonminimal"):
            gp_check(nonminimal, 32)

    def test_sparse_index_order_boundaries_and_clipping(self):
        c = replace(self.curves[1], P=503, T=12000)
        dense = Table(self.native, c)
        self.addCleanup(dense.close)
        dense.insert(2, c.P+1, dense.traces(2, c.P+1)[0])
        expected = dense.coefficients(1, c.T+1)
        self.assertEqual(array("q", expected)[:c.P].tolist(), gp_check(c, c.P)[0])
        self.assertEqual(array("q", expected)[508], 0)  # omitted prime 509
        for span in (1, 2, 63, 126, 127, 128, 129, 257):
            with self.subTest(span=span):
                sparse = Table(self.native, c, "sparse", span)
                try:
                    for lo, end in reversed(list(cut(2, c.P+1, span))):
                        data = dense.traces(lo, end)[0]
                        if lo == 2:
                            with self.assertRaisesRegex(ValueError, "missing sparse"):
                                sparse.coefficients(1, c.P+1)
                        sparse.insert(lo, end, data)
                    with self.assertRaisesRegex(ValueError, "duplicate"):
                        sparse.insert(lo, end, data)
                    with self.assertRaisesRegex(ValueError, "unaligned"):
                        sparse.insert(lo, end+1, data)
                    self.assertEqual(sparse.coefficients(1, c.T+1), expected)
                finally:
                    sparse.close()

    def test_sparse_high_windows_and_exclusive_limit(self):
        from flint import fmpz
        span = 1 << 18
        base = replace(self.curves[0], P=span+1, T=LIMIT-1)
        dense = Table(self.native, base)
        self.addCleanup(dense.close)
        initial = dense.traces(2, span+2)[0]
        dense.insert(2, span+2, initial)
        for p in (41226470353, LIMIT-1):
            c = replace(base, P=p, T=p)
            table = Table(self.native, c, "sparse", span)
            try:
                # Install a final block and the small-prime prefix only.
                # The algorithm will reject any use of a missing block.
                lo = 2 + ((p-2)//span)*span
                table.insert(lo, p+1, table.traces(lo, p+1)[0])
                table.insert(2, span+2, initial)
                primes = [v for v in range(p-256, p+1) if fmpz(v).is_prime()]
                self.assertTrue(primes)
                expected = gp_check(c, 128, [(p-256, p+1)])[1]
                observed = [array("q", table.coefficients(q, q+1))[0] for q in primes]
                self.assertEqual(observed, expected)
                if p == LIMIT-1:
                    # 2^36-1 has no prime divisor outside the small prefix.
                    self.assertEqual(table.coefficients(p, p+1), dense.coefficients(p, p+1))
            finally:
                table.close()

    def test_memory_estimate_and_large_fallback_rejection(self):
        p = 41226470353
        shape = index_shape(p, 1 << 18)
        self.assertEqual(shape["denseBytes"], 4*(1+p//2))
        self.assertLess(shape["sparseBytesUpper"], 13_000_000_000)
        flags = ["--curves", str(self.inputs), "--bad", str(self.bad),
                 "--degree", "8", "--prefix", str(p)]
        self.assertEqual(preview(flags)["rows"][0]["denseBytes"], shape["denseBytes"])
        def estimate(*extra):
            args = replay_parser().parse_args(["estimate", *flags, *extra])
            curves, rescue = selected_inputs(args)
            return forecast(curves, rescue, args, Job, {"guest": 22 << 30})
        with self.assertRaisesRegex(ValueError, "currently available"):
            check_memory(estimate("--schedule", "dynamic"))
        serial = estimate("--schedule", "serial")
        check_memory(serial)
        self.assertEqual(serial["layout"], "sparse")
        with self.assertRaisesRegex(ValueError, "currently available"):
            check_memory(estimate("--schedule", "serial", "--layout", "dense"))
        self.assertFalse(estimate("--schedule", "serial", "--trace-span", "1")["fits"])

    def test_exact_wide_carries_and_missing_records(self):
        # Large positive and negative values force every 64-bit carry
        # at a nonzero moment above signed 128-bit range in degree eight.
        lo = (1 << 35) + 7
        inputs = array("q", [(1 << 35) * (-1 if i % 3 else 1) for i in range(32768)])
        end = lo + len(inputs)
        for degree in [3, 8]:
            raw = self.native.moment_bytes(inputs.tobytes(), lo, end, degree)
            self.assertEqual(raw, reference_moments(inputs, lo, degree))
            if degree == 8:
                self.assertGreater(abs(int.from_bytes(raw[-32:-8], "little", signed=True)), 1 << 127)
            with self.assertRaisesRegex(ValueError, "count"):
                self.native.weighted(self.curves[0], lo, end, degree, raw[:-1])
        with self.assertRaisesRegex(ValueError, "coefficient"):
            self.native.moment_bytes(array("q", [3]).tobytes(), 1, 2, 3)
        with self.assertRaisesRegex(ValueError, "zero bin"):
            self.native.weighted(self.curves[0], 1, 2, 3, b"\1" + b"\0"*71)

    def test_omitted_prime_bound(self):
        from flint import arb, ctx
        c = replace(self.curves[1], P=193, T=2000)
        c.validate()
        table = Table(self.native, c)
        self.addCleanup(table.close)
        data, _, _ = table.traces(2, c.P+1)
        table.insert(2, c.P+1, data)
        reference = gp_check(c, c.T)[0]
        clipped = array("q", table.coefficients(1, c.T+1))
        allowed = [True]*(c.T+1)
        for p in range(c.P+1, c.T+1):
            if all(p % div for div in range(2, int(p**.5)+1)):
                for j in range(p, c.T+1, p):
                    allowed[j] = False
        self.assertEqual(list(clipped), [v if allowed[n] else 0 for n,v in enumerate(reference, 1)])
        self.assertTrue(any(a != b for a, b in zip(clipped, reference)))
        prefix = table.coefficients(1, 1+c.T//(c.P+1))
        total_count = error = 0
        at = c.P+1
        while at <= c.T:
            end = min(c.T//(c.T//at)+1, at+23)
            count, err = self.native.omitted(c, at, end, prefix)
            total_count += count
            error += err
            at = end
        self.assertEqual(total_count, self.native.pi(c.T) - self.native.pi(c.P))
        with ctx.workprec(256):
            rate = 2*arb.pi()/arb(c.conductor).sqrt()
            actual = sum((-2*(a-b)*(-rate*n).ei()/n for n,(a,b) in
                          enumerate(zip(reference, clipped), 1) if a != b), arb(0))
            self.assertTrue(abs(actual)*SCALE < error)
        with self.assertRaisesRegex(ValueError, "slab"):
            self.native.omitted(c, c.P+1, c.T+1, prefix)

    def test_early_sign_and_inconclusive_fallback(self):
        output = self.invoke(self.base / "early")
        self.assertEqual([r["decision"] for r in output["results"]], ["positive", "inconclusive"])
        output = self.invoke(self.base / "rescue", "--fallback", str(self.fallback))
        packed = self.invoke(self.base / "packed", "--fallback", str(self.fallback),
                             "--layout", "sparse")
        self.assertEqual(packed["results"], output["results"])
        self.assertEqual([(r["label"], r["degree"]) for r in output["results"]],
                         [(1, 3), (101, 3), (101, 8)])
        self.assertNotEqual(output["results"][-1]["decision"], "inconclusive")
        self.assertEqual(output["completed"], output["total"])
        # 37a's known positive derivative lies strictly between .30 and .31.
        lo, hi = map(int, output["results"][0]["enclosureNumerators"])
        self.assertGreater(lo*100, 30*SCALE)
        self.assertLess(hi*100, 31*SCALE)

    def test_wheel_and_completed_audit(self):
        from flint import arb, ctx
        import math
        # A(x)-4x/15 has extrema just before or at the eight jumps.
        seen = 0
        for j in range(1, 31):
            self.assertGreaterEqual(15*seen-4*j, -14)
            seen += int(math.gcd(j, 30) == 1)
            self.assertLessEqual(15*seen-4*j, 14)
        for curve in self.curves:
            curve = replace(curve, P=127, T=127)
            allowance = wheel_bound(curve)
            actual = gp_check(curve, 1024)[0]
            with ctx.workprec(256):
                c = 2*arb.pi()/arb(curve.conductor).sqrt()
                observed = sum((-2*abs(a)*(-c*n).ei()/n for n,a in enumerate(actual,1)
                                if n>curve.T and a), arb(0))
                self.assertTrue(observed*SCALE < allowance)
        state = self.base / "wheel"
        result = self.invoke(state, "--prefix", "98304", "--tail", "wheel30")
        for r in result["results"]:
            self.assertEqual(int(r["tailNumerator"]), min(int(r["divisorNumerator"]), int(r["wheelNumerator"])))
        audit = [sys.executable, str(HERE / "audit.py"), "--lib", str(LIBRARY), "--state", str(state),
                 "--curves", str(self.inputs), "--bad", str(self.bad), "--window", "4096"]
        mirror = self.base / "audit-progress.json"
        observe = [*audit, "--progress-file", str(mirror)]
        check = subprocess.run(observe, text=True, capture_output=True)
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertEqual(json.loads(check.stdout)["blocks"], result["completed"])
        progress = mirror.read_bytes()
        snapshot = json.loads(progress)
        self.assertEqual((snapshot["unit"], snapshot["completed"], snapshot["total"], snapshot["status"]),
                         ("audited_curves", 2, 2, "completed"))
        self.assertGreater(snapshot["elapsedSeconds"], 0)
        self.assertNotEqual(subprocess.run(observe, capture_output=True).returncode, 0)
        self.assertEqual(mirror.read_bytes(), progress)
        bad_paths = [state / "would-modify-state", self.inputs, self.bad, LIBRARY]
        for path in bad_paths:
            self.assertNotEqual(subprocess.run([*audit, "--progress-file", str(path)],
                                               capture_output=True).returncode, 0)
        self.assertFalse(bad_paths[0].exists())
        missing = next((state / "blocks").glob("*.coefficients.*"))
        missing.unlink()
        failed = self.base / "failed-audit.json"
        self.assertNotEqual(subprocess.run([*audit, "--progress-file", str(failed)],
                                           capture_output=True).returncode, 0)
        progress = json.loads(failed.read_bytes())
        self.assertEqual(progress["status"], "failed")
        self.assertLess(progress["completed"], progress["total"])

    def test_progress_mirror_and_earlier_cutoffs(self):
        state = self.base / "ratio"
        mirror = self.base / "readback"
        self.inputs.write_text(self.inputs.read_text().replace("37 37 37", "37 2048 4096")
                               .replace("377437 3 3", "377437 1024 3072"))
        args = ("--fraction", "7/8", "--tail", "wheel30", "--progress-file", str(mirror))
        mirror.write_text('{"unrelated":true}')
        self.assertIn("mirror", self.invoke(state, *args, ok=False))
        self.assertEqual(mirror.read_text(), '{"unrelated":true}')
        mirror.unlink()
        run = self.invoke(state, *args)
        self.assertEqual([(r["P"],r["T"]) for r in run["results"]], [(1792,3584), (896,2688)])
        self.assertEqual(json.loads(mirror.read_bytes())["status"], "completed")
        original = (state / "result.json").read_bytes()
        self.assertEqual(self.invoke(state, *args)["results"], run["results"])
        self.assertEqual(original, (state / "result.json").read_bytes())

    def test_equal_schedules_and_recovery_integrity(self):
        shared = ("--prefix", "131072", "--trace-span", "16384", "--term-span", "4096")
        ids = []
        for schedule, kernel in [("serial", "scalar"), ("groups", "auto"), ("dynamic", "auto")]:
            state = self.base / schedule
            params = (*shared, "--schedule", schedule, "--lanes", "2", "--backend", kernel)
            result = self.invoke(state, *params)
            ids.append([(r["decision"], r["enclosureNumerators"], r["blocksSha256"])
                        for r in result["results"]])
        self.assertEqual(ids[0], ids[1])
        self.assertEqual(ids[0], ids[2])
        second = self.invoke(state, *params)
        self.assertEqual(second["recoveredBlocks"], result["completed"])
        self.assertEqual(second["results"], result["results"])
        self.assertIn("different run", self.invoke(state, "--prefix", "1024", ok=False))
        target = next((state / "blocks").glob("*.coefficients.*"))
        bad = bytearray(target.read_bytes())
        bad[-1] ^= 1
        target.write_bytes(bad)
        self.assertIn("corrupt checkpoint", self.invoke(state, *params, ok=False))
        self.assertEqual(json.loads((state / "progress.json").read_bytes())["status"], "failed")

    def test_stop_resume_same_result_as_uninterrupted(self):
        state = self.base / "resume"
        params = ("--prefix", "262144", "--trace-span", "4096", "--term-span", "4096",
                  "--backend", "scalar", "--layout", "sparse")
        with subprocess.Popen(self.command(state, *params), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as job:
            while job.poll() is None:
                try:
                    progress = json.loads((state / "progress.json").read_bytes())
                except FileNotFoundError:
                    progress = {}
                if progress.get("completed", 0) > 0 and progress["status"] == "running":
                    job.send_signal(signal.SIGTERM)
                    break
                time.sleep(.01)
            out, err = job.communicate()
            self.assertEqual(job.returncode, 75, err)
            saved = json.loads(out)
            self.assertEqual(saved["status"], "saved")
            self.assertGreater(saved["completed"], 0)
            self.assertFalse((state / "result.json").exists())
        resumed = self.invoke(state, *params)
        self.assertEqual(resumed["recoveredBlocks"], saved["completed"])
        complete = self.invoke(self.base / "uninterrupted", *params)
        self.assertEqual(resumed["results"], complete["results"])
        self.assertEqual(resumed["completed"], complete["completed"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lib", default=LIBRARY, type=Path)
    selected, remaining = parser.parse_known_args()
    LIBRARY = selected.lib.resolve(strict=True)
    unittest.main(argv=[sys.argv[0], *remaining])
