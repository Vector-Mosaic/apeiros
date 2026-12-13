"""Run with the staged calculation root and isolated system Python."""

from fractions import Fraction
from math import comb, factorial
import os
from pathlib import Path
import sys
import unittest

ROOT = Path(os.environ.get("VM_RH_CALCULATION_ROOT", Path(__file__).resolve().parents[1])).resolve()
sys.path[:0] = [str(ROOT / "python"), str(ROOT)]

from engineering import enclosure
from flint import acb, arb, arb_series, ctx
import flint


def rational(pair):
    mantissa, exponent = pair
    return mantissa * Fraction(2) ** exponent


class EnclosureTest(unittest.TestCase):
    def check_ball(self, value, *coordinates, width_bits=0):
        parts = enclosure.dyadics(value)
        self.assertEqual(len(parts), len(coordinates))
        for (mid, radius), exact in zip(parts, coordinates):
            midpoint, error = rational(mid), rational(radius)
            self.assertLessEqual(abs(exact - midpoint), error)
            self.assertLessEqual(error, Fraction(1, 1 << width_bits))

    def test_selected_package(self):
        self.assertEqual(Path(enclosure.__file__).resolve(), ROOT / "engineering/enclosure.py")
        if "VM_RH_CALCULATION_ROOT" in os.environ:
            self.assertTrue(Path(flint.__file__).resolve().is_relative_to(ROOT / "python"))

    def test_sign_after_cancellation_and_exact_dyadics(self):
        def expression():
            return (arb(1) / 3) * 3 - 1 + arb((1, -130))

        before = ctx.prec
        low = enclosure.refine(expression, start_bits=48, max_bits=96)
        self.assertEqual(low.status, "inconclusive")
        result = enclosure.refine(expression, start_bits=48, max_bits=149)
        self.assertEqual((result.status, result.bits, ctx.prec), ("positive", 149, before))
        self.check_ball(result.value, Fraction(1, 1 << 130), width_bits=140)
        self.assertEqual(enclosure.refine(lambda: arb(-1)).status, "negative")
        self.assertEqual(enclosure.refine(lambda: arb(0)).status, "zero")
        self.assertEqual(enclosure.refine(lambda: arb(0, 1)).status, "inconclusive")
        self.assertEqual(enclosure.refine(arb.nan).status, "nonfinite")
        with self.assertRaises(ValueError):
            enclosure.dyadics(arb.nan())

    def test_absolute_target_per_component(self):
        result = enclosure.refine(lambda: acb(1, 2) / 7, start_bits=48, abs_bits=180)
        self.assertEqual(result.status, "enclosed")
        self.check_ball(result.value, Fraction(1, 7), Fraction(2, 7), width_bits=180)
        wide = enclosure.refine(lambda: acb(0, arb(0, 1)), abs_bits=30, max_bits=120)
        self.assertEqual(wide.status, "inconclusive")
        with self.assertRaises(TypeError):
            enclosure.refine(lambda: acb(1))
        with self.assertRaises(TypeError):
            enclosure.refine(lambda: 1 / 7)
        with self.assertRaises(ValueError):
            enclosure.refine(lambda: arb(0), start_bits=96, max_bits=95)

    def test_many_linear_combinations_of_two_jets(self):
        before = ctx.cap
        with ctx.workprec(192):
            a = enclosure.jet(lambda x: (x * 2).exp(), arb(0), 24)
            b = enclosure.jet(lambda x: (x * 3).cos(), arb(0), 24)
            for m, n in [(1, 1), (-23, 5), (0, 7), (17, -17)]:
                for k in range(25):
                    derivative = m * 2**k + n * (1, 0, -1, 0)[k % 4] * 3**k
                    self.check_ball(m * a[k] + n * b[k], Fraction(derivative, factorial(k)),
                                    width_bits=145)
        self.assertEqual(ctx.cap, before)

    def test_complex_jet_at_nonzero_center(self):
        coefficients = enclosure.jet(lambda z: z**7, acb(0, 1), 7)
        for k, value in enumerate(coefficients):
            a, b = [(1, 0), (0, 1), (-1, 0), (0, -1)][(7-k) % 4]
            self.check_ball(value, comb(7, k) * a, comb(7, k) * b)

    def test_remainder_and_reuse_on_an_interval(self):
        calls = 0

        def reciprocal(x):
            nonlocal calls
            calls += 1
            return 1 / (2 - x)

        with ctx.workprec(160):
            model = enclosure.Taylor(reciprocal, arb(0), arb(0, "1/4"), 8)
        points = [arb(n) / 64 for n in range(-16, 17)]
        for algorithm in ("iter", "fast"):
            values = model.evaluate(points, algorithm=algorithm)
            self.assertEqual(len(values), len(points))
            for n, value in enumerate(values, -16):
                self.check_ball(value, Fraction(64, 128 - n), width_bits=15)
        for exact in (Fraction(8, 17), Fraction(8, 15)):
            self.check_ball(model(arb(0, "1/8")), exact)
        self.assertEqual(calls, 2)
        with self.assertRaises(ValueError):
            model.evaluate([arb(0), arb(1)])
        with self.assertRaises(ValueError):
            model(arb("1/4", "1/32"))

    def test_complex_remainder(self):
        side = arb(0, "1/8")
        model = enclosure.Taylor(lambda z: 1 / (2 - z), acb(0), acb(side, side), 6)
        values = model.evaluate([acb(0, "1/8"), acb(0, "-1/8")], algorithm="fast")
        self.check_ball(values[0], Fraction(128, 257), Fraction(8, 257), width_bits=12)
        self.check_ball(values[1], Fraction(128, 257), Fraction(-8, 257), width_bits=12)

    def test_reject_missing_coefficients_and_invalid_domains(self):
        before = ctx.cap, ctx.prec
        with self.assertRaises(ValueError):
            enclosure.jet(lambda x: arb_series([1], prec=2), arb(0), 4)
        with self.assertRaises(ValueError):
            enclosure.Taylor(lambda x: x, arb(0), arb(2, "1/8"), 2)
        with self.assertRaises(ArithmeticError):
            enclosure.jet(lambda x: arb_series([arb.nan()]), arb(0), 3)
        with self.assertRaisesRegex(RuntimeError, "callback"):
            def broken(x):
                raise RuntimeError("callback")
            enclosure.refine(lambda: enclosure.jet(broken, arb(0), 21)[0])
        self.assertEqual((ctx.cap, ctx.prec), before)


if __name__ == "__main__":
    unittest.main()
