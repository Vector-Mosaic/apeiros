"""Independent projections and point evaluations for staged level-90 rows."""

from __future__ import annotations

from fractions import Fraction
import json
import statistics
import sys
import time
import unittest

from flint import acb, arb, ctx

if __package__:
    from . import jet_inputs as source
else:
    import jet_inputs as source


def _cases():
    # Include a high reduced image at the usual input and additional higher
    # input grid rows. k near zero and small m exercise very different charts.
    center = source.X0, source.Y0
    for m in source.DIVISORS_M:
        yield m, (m*191 + 13947) % (source.L // m), center
    yield 1, 0, center
    for shift, k in ((8, 611), (40, 11982)):
        yield 1, k, (Fraction(0), source.Y0 * Fraction(5, 4)**shift)


def _direct_projection(m: int, k: int, center: source.Center) -> list[acb]:
    """512 evaluations of the original HNF slash, bypassing the entire atlas."""
    sample_count = 512
    y = source._real(center[1])
    z = acb(source._real(center[0]), y)
    steps = [acb(arb(2*i)/sample_count).exp_pi_i() for i in range(sample_count)]
    height = source.L // m
    samples = [
        y * m / height * source._newform((m * (z + y*3/8 * step) + k) / height)
        for step in steps
    ]
    # The input circle has radius 3/8. Output coefficients carry (1/4)^j.
    spectrum = acb.dft(samples)
    return [
        spectrum[j] / sample_count * (arb(2)/3)**j
        for j in range(source.ORDER + 1)
    ]


def _comparison(values, reference, recipe):
    # At radius 1/2 the normalized slash is bounded by 2*90^3. Sampling
    # at 3/8 aliases terms j+512t into j. After weighting at radius 1/4
    # the geometric sum in j costs at most 2.
    ratio = (arb(3)/4)**512
    alias = 4 * source.LEVEL**3 * ratio / (1 - ratio)
    if len(values) != 106 or len(reference) != 106:
        raise ArithmeticError("incomplete comparison")
    discrepancy = sum(
        (v / 4**j - ref).abs_upper()
        for j, (v, ref) in enumerate(zip(values, reference))
    )
    if not discrepancy < arb(recipe.budget) + alias:
        raise ArithmeticError(f"independent projection mismatch {discrepancy}")
    return discrepancy


class JetInputs(unittest.TestCase):
    def test_orbit(self):
        self.assertEqual([m for m in range(1, 6392) if 6391 % m == 0], list(source.DIVISORS_M))
        first = 0
        for m in source.DIVISORS_M:
            self.assertEqual(source.FIRST[m], first)
            first += source.L // m
        self.assertEqual(first, 64512)
        for bad in [(1, 1, 0), (-1, 1, -1), (0, 2, 0), (0, 1, True), (64512, 6391, 8)]:
            with self.assertRaises(ValueError):
                source.jet(*bad)

    def test_exact_centers(self):
        point = source.validate_center([0, 1])
        self.assertEqual(point, (Fraction(0), Fraction(1)))
        self.assertTrue(all(type(x) is Fraction for x in point))
        for bad in (None, "01", (), (0,), (0, 1, 2), (True, 1), (0, False),
                    (0.0, 1), (0, 0.1), ("1/5", 1), (0, 0), (0, Fraction(-1, 7))):
            with self.subTest(center=bad), self.assertRaises(ValueError):
                source.jet(0, 1, 0, center=bad)
        m, k = 77, 123
        x, y = Fraction(-2, 7), Fraction(13, 19)
        # Translating x by (L/m)/m translates the argument of g by 1.
        # The large multiple would erase the real part in a 320-bit ball
        # if taken before the exact rational reduction and cancellation.
        shift = Fraction(source.L // m, m) * 10**120
        with ctx.workprec(352):
            direct = _direct_projection(m, k, (x, y))
            for center in ((x, y), [x + shift, y]):
                values = source.jet(source.FIRST[m] + k, m, k, center=center)
                _comparison(values, direct, source.COMPACT)

    def test_curve_and_cusp_checks(self):
        source._check_form(source.ETA_EXPONENTS)
        with self.assertRaises(ArithmeticError):
            source._check_form(source.ETA_EXPONENTS[:-1])
        with self.assertRaises(ValueError):
            source._check_form(((0,) * 12,))
        with self.assertRaises(ValueError):
            source._check_form(((4,) + (0,) * 11,))

    def test_error_envelope(self):
        r = source.COMPACT
        # Independent exact upper bounds for the compact chart tail and
        # aliases, with the geometric remainder retained in each case.
        self.assertLess(Fraction(2, 81), (r.image - Fraction(10, 27))**2)
        a = (r.radius / r.outer)**180
        t = (r.image / r.outer)**180
        M = 90**3 / (1-r.outer) / (1-r.image/r.outer)
        self.assertLess(2 * 106 * M * (t + a/(1-a)), Fraction(source.MODEL_ERROR))
        with self.assertRaises(ArithmeticError):
            source._check_bound(r._replace(image=Fraction(".527")))
        with self.assertRaises(ArithmeticError):
            source._check_bound(r._replace(degree=160))
        with self.assertRaises(ValueError):
            source._check_bound(r._replace(degree=180))

    def test_taylor_tail(self):
        self.assertEqual(source.taylor_tail(0), 0)
        self.assertEqual(source.TAYLOR_TAIL, source.taylor_tail(1))
        self.assertLess(source.TAYLOR_TAIL, Fraction(source.TAIL_ERROR))
        self.assertLess(source.TAYLOR_TAIL, Fraction("4.29e-56"))
        for bad in (True, 0.5, "1", Fraction(-1, 7), Fraction(21, 20)):
            with self.subTest(radius=bad), self.assertRaises(ValueError):
                source.taylor_tail(bad)
        for radius in (Fraction(1, 3), Fraction(1, 2), Fraction(1)):
            q = radius * Fraction(107, 424)
            omitted = sum(q**j for j in range(106, 160)) + q**160 / (1-q)
            self.assertEqual(source.taylor_tail(radius), 90**3 * 107 * omitted)

        # Test the analytic tail apart from the larger chart budget. Compare
        # direct eta values to a 512-sample DFT of the original slash. At
        # R=3/4 the sample-to-outer ratio is 1/2 and the evaluation-to-outer
        # ratio is <= 1/3. Include all finite-coefficient aliases explicitly.
        m, k = 77, 123
        center = Fraction(-2, 7), Fraction(13, 19)
        with ctx.workprec(512):
            finite = _direct_projection(m, k, center)
            self.assertGreater(abs(finite[0]), arb("1e-15"))
            alias = source._real(Fraction(6 * 90**3, 2**512 - 1))
            y = source._real(center[1])
            z = acb(source._real(center[0]), y)
            height = source.L // m
            for radius in (Fraction(1, 2), Fraction(1)):
                u = acb(3, -4) * source._real(radius) / 5
                approx = acb(0)
                for value in reversed(finite):
                    approx = approx * u + value
                actual = y * m / height * source._newform((m*(z + y*u/4) + k) / height)
                self.assertLess((actual - approx).abs_upper() + alias,
                                source._real(source.taylor_tail(radius)))

    def test_transport(self):
        with ctx.workprec(352):
            nontrivial = False
            for m, k, center in _cases():
                with self.subTest(m=m, k=k, center=center):
                    direct = _direct_projection(m, k, center)
                    for recipe in (source.COMPACT, source.BASELINE):
                        if recipe == source.COMPACT:
                            values = source.jet(source.FIRST[m] + k, m, k, center=center)
                        else:
                            with ctx.workprec(source.PRECISION):
                                values = source._transport(m, k, recipe, center)
                        self.assertEqual(ctx.prec, 352)
                        _comparison(values, direct, recipe)
                        nontrivial |= bool(abs(values[0]) > arb("1e-10"))
                    values[-1] += 4**105
                    with self.assertRaises(ArithmeticError):
                        _comparison(values, direct, recipe)
            self.assertTrue(nontrivial)


def benchmark():
    """Paired atlas timings, excluding independent direct control and any sums."""
    rows = []
    for i, (m, k, center) in enumerate(_cases()):
        with ctx.workprec(352):
            direct = _direct_projection(m, k, center)
        row = {"m": m, "k": k, "height": float(center[1])}
        recipes = [("baseline", source.BASELINE), ("compact", source.COMPACT)]
        if i % 2:
            recipes.reverse()
        for label, recipe in recipes:
            source._chart.cache_clear()
            times = []
            maximum = 0.
            for _ in range(6):
                start = time.perf_counter_ns()
                with ctx.workprec(source.PRECISION):
                    values = source._transport(m, k, recipe, center)
                times.append((time.perf_counter_ns() - start) / 1_000_000)
                with ctx.workprec(352):
                    maximum = max(maximum, float(_comparison(values, direct, recipe)))
            row[label] = {"cold_ms": times[0], "warm_ms": statistics.median(times[1:]),
                          "model_budget": recipe.budget, "max_discrepancy": maximum}
        rows.append(row)
    summary = {}
    for key in ("cold_ms", "warm_ms"):
        totals = {
            label: sum(row[label][key] for row in rows)
            for label in ("baseline", "compact")
        }
        summary[key] = {
            **totals, "ratio": totals["baseline"] / totals["compact"],
            "compact_wins": sum(row["baseline"][key] > row["compact"][key] for row in rows),
        }
    print(json.dumps({"scope": "per-row atlas only, one cold and median of five warm",
                      "rows": rows, "totals": summary}, allow_nan=False))


if __name__ == "__main__":
    if sys.argv[1:] == ["--benchmark"]:
        benchmark()
    else:
        unittest.main()
