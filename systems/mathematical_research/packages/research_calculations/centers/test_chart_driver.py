"""Check the opt-in managed producer, enclosure transfer and selective recovery."""

from __future__ import annotations

from contextlib import redirect_stderr
from fractions import Fraction as F
from io import StringIO
import math
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

if __package__:
    from . import chart_driver as driver, stream
else:
    import chart_driver as driver
    import stream

cf = driver.cf
q, geo = cf.q, cf.geo
CENTER = (F(-2, 7), F(4, 3))
FLOOR = 1 << 46


class Driver(unittest.TestCase):
    def test_rational_bound_and_outward_charge(self):
        first, tail = driver.certificate()
        self.assertTrue(F("1.005e-50") < first < F("1.006e-50"))
        self.assertTrue(F("5.446e-50") < tail < F("5.447e-50"))
        self.assertLess(first + tail, F("6.4529e-50"))
        self.assertEqual(driver.MODEL, math.ceil(F("6.46e-50") * (1 << 192)))
        residuals = [FLOOR, FLOOR + (7 << 12), FLOOR + (106 << 48)]
        self.assertEqual(driver.replace_model([cf.MODEL + x for x in residuals]),
                         [driver.MODEL + x for x in residuals])
        for bad in (FLOOR, 2 * cf.MODEL + FLOOR, cf.MODEL, cf.MODEL + FLOOR + 1,
                    cf.MODEL + FLOOR + (107 << 48)):
            with self.assertRaisesRegex(ArithmeticError, "arithmetic allowance"):
                driver.replace_model([bad])
        with patch.object(driver, "MODEL_ERROR", "6.45e-50"):
            with self.assertRaisesRegex(ArithmeticError, "certificate"):
                driver.certificate()

    def test_finite_and_true_taylor_charges_do_not_cancel(self):
        # Both signs at the boundary of the supplied square, plus a zero-radius term.
        terms = ((0, 90, -90, 1), (0, 90, -90, -1), (0, 0, 0, -1))
        count = geo.SUPPORT * len(terms)
        allowance = (driver.MODEL + FLOOR) * count
        outer = {"error_numerator": str(allowance), "error_denominator_bits": geo.ERROR_BITS}
        scope = q.analytic_error([range(geo.SUPPORT)], len(terms), 1, False, outer, terms,
                                 producer={"model": driver.MODEL_ERROR, "method": driver.METHOD})
        self.assertEqual(scope["charged_jet_occurrences"], count)
        self.assertEqual(F(scope["model_allowance_total"]), F(driver.MODEL_ERROR) * count)
        self.assertEqual(scope["finite_error_numerator"], str(allowance))
        r = F(math.isqrt((90**2 * 2) << 64)+1, 128 << 32)
        tail = math.ceil(cf.form.taylor_tail(r) * cf.U * geo.SUPPORT * 2)
        self.assertGreater(tail, 0)
        self.assertEqual(scope["taylor_tail_upper_numerator"], str(tail))
        self.assertEqual(outer["error_numerator"], str(allowance + tail))
        with self.assertRaisesRegex(ArithmeticError, "model allowance"):
            q.analytic_error([range(geo.SUPPORT)], len(terms), 1, False,
                             {"error_numerator": str(allowance), "error_denominator_bits": 192}, terms)

    def test_periods_and_shifts(self):
        # Find each period by the actual divisibility test, independently
        # of the gcd formula. Check every position against its root sheet.
        lookup = cf.sheet_orbits.sheets()
        self.assertEqual(len(lookup), 216)
        self.assertEqual(len({c.matrix for c in lookup.values()}), 16)
        for (u, v), (matrix, period, shift) in lookup.items():
            a, b, c, d = matrix
            self.assertEqual(a*d-b*c, 1)
            self.assertEqual(period, next(j for j in range(1, 91) if (j*c*c) % 90 == 0))
            self.assertTrue(0 <= shift < period)
            self.assertEqual((u*(d+c*shift)-v*c) % 90, 0)

    def test_order_and_coverage(self):
        driver.check_orbit()
        blocks = driver.partition()
        self.assertEqual([len(ids) for ids in blocks.values()], [2048]*31 + [1024])
        self.assertEqual([i for ids in blocks.values() for i in ids], list(range(64512)))
        broken = list(geo.orbit())
        broken[0] = broken[-1]
        with patch.object(geo, "orbit", return_value=tuple(broken)):
            with self.assertRaisesRegex(ArithmeticError, "HNF orbit"):
                driver.check_orbit()

    def test_library_binding_and_reuse_are_method_specific(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            library = folder / "test.so"
            library.write_bytes(b"identity fixture only")
            sig = q.jet_binding(library)
            self.assertEqual(set(sig["sources"]), {
                "qualify.py", "geometry.py", "jet_inputs.py", "chart_driver.py",
                "chart_fixed.py", "chart_fourier.py", "sheet_orbits.py"})
            self.assertEqual(sig["library_sha256"], q.file_sha(library))
            self.assertEqual(sig["method"], driver.METHOD)
            args = SimpleNamespace(jet_library=library, binary=Path(sys.executable), comparator=None)
            first = stream.identity(args, b"batch")
            self.assertEqual(first["jet"], sig)
            def checkpoint(path, jet):
                path.mkdir(exist_ok=True)
                return q.Checkpoints(path, {"blocks": {}, "jet": jet}, ["jets"])
            state = checkpoint(folder / "original", sig)
            library.write_bytes(b"different")
            self.assertNotEqual(stream.identity(args, b"batch"), first)
            for changed in (q.jet_binding(None), q.jet_binding(library)):
                with self.assertRaisesRegex(ValueError, "differs from checkpoint"):
                    checkpoint(folder / "original", changed)
                self.assertNotEqual(checkpoint(folder / changed["method"], changed).trial_binding,
                                    state.trial_binding)

    def test_no_generated_or_partial_chart_option(self):
        command = ["qualify.py", "--binary", sys.executable, "--out", "unused",
                   "--profile", "jet", "--jet-library", "unused.so"]
        for argv, reason in ((command, "requires --plan"),
                             ([*command, "--patterns", "8"], "requires --plan"),
                             ([*command, "--plan", "unused", "--samples", "8"], "requires a full jet")):
            with patch.object(sys, "argv", argv), redirect_stderr(StringIO()) as log:
                with self.assertRaises(SystemExit) as error:
                    q.main()
            self.assertEqual(error.exception.code, 2)
            self.assertIn(reason, log.getvalue())

    def test_changed_library_aborts_before_loading_or_saving(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = Path(tmp) / "test.so"
            library.write_bytes(b"identity fixture only")
            sig = q.jet_binding(library)
            library.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "changed Cartesian library"):
                driver._compute(None, [], None, library, sig)

    def test_real_noncontiguous_missing_rows_and_corrupt_replay(self):
        # Start clean even when another test has already used OpenMP.
        if __name__ != "__main__":
            import subprocess
            subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()),
                            "Driver." + self._testMethodName], check=True, timeout=120)
            return
        # Bound this wiring test to three groups. Only the test cardinality
        # is patched. Every coordinate, chart, byte and radius is physical.
        width = driver.BLOCK
        n = 2*width + 2
        library = Path(os.environ["CHART_FIXED_LIBRARY"])
        signature = q.jet_binding(library)
        data = cf.layout(CENTER, list(range(n)))

        def control(_):
            return driver.fixed.Fixed(library).generate(data)[0]

        (full,) = geo.ordered_blocks([None], control)
        matrix, errors = full
        radii = driver.replace_model(errors)
        # Also compare the first physical row of each stratum with literal jets.
        literal, rec = q.jet_part(range(8), CENTER)
        for i in range(8):
            row = slice(i*cf.STRIDE, (i+1)*cf.STRIDE)
            distance, _ = cf.distance(literal[row], matrix[row])
            self.assertLessEqual(distance, int(rec["errors"][i]) + radii[i])
        with tempfile.TemporaryDirectory() as tmp, patch.object(geo, "ROWS", n), \
                patch.object(driver, "check_orbit"):
            root = Path(tmp)
            blocks = driver.partition()
            def open_state():
                return q.Checkpoints(root, {"blocks": blocks, "jet": signature}, [*blocks, "jets"])

            state = open_state()
            middle = matrix[width*cf.STRIDE:2*width*cf.STRIDE]
            old = state.parts / "jet-1.q144"
            q.publish(old, middle)
            state.save("jet-1", {"sha256": q.sha(middle), "errors": list(map(str, radii[width:2*width]))})
            stat = old.stat()
            state = open_state()
            with patch.object(cf, "layout", wraps=cf.layout) as layout:
                def generate(stop=False):
                    return driver.generate(state, blocks, CENTER, library, signature, lambda: stop)
                self.assertEqual(generate(True), {"rows": 0})
                layout.assert_not_called()
                report = generate()
                self.assertEqual(report["rows"], width + 2)
                layout.assert_called_once_with(CENTER, [*range(width), 2*width, 2*width + 1])
                self.assertEqual(state.finished_jets, n)
                state = open_state()
                self.assertEqual(generate(), {"rows": 0})
                self.assertEqual(layout.call_count, 1)
            self.assertEqual(old.stat().st_ino, stat.st_ino)
            self.assertEqual(old.stat().st_ctime_ns, stat.st_ctime_ns)
            self.assertEqual(q.collect_jets(state, blocks, contiguous=True), (matrix, radii))
            bad = bytearray(middle)
            bad[0] ^= 1
            old.write_bytes(bad)
            with self.assertRaisesRegex(ValueError, "incorrect orbit sample"):
                q.collect_jets(open_state(), blocks, contiguous=True)


if __name__ == "__main__":
    unittest.main()
