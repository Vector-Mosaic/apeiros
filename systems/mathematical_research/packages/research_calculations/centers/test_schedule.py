"""Signed plan controls for the independent level-90 moment calculation."""

from __future__ import annotations

from math import comb
from random import Random
import unittest
from unittest.mock import patch

if __package__:
    from . import geometry as geo
else:
    import geometry as geo


def expansion(columns, terms):
    """Gaussian binomial expansion at each point, with no moment recurrence."""
    real = imag = 0
    for p, a, b, sign in terms:
        c = columns[p]
        for j in range(geo.DEGREE + 1):
            x, y = c[2*j:2*j+2]
            if not x and not y:
                continue
            for k in range(j+1):
                weight = (sign * comb(j, k) * a**(j-k) * b**k) << (7*(geo.DEGREE-j))
                u, v = ((x, y), (-y, x), (-x, -y), (y, -x))[k % 4]
                real += u*weight
                imag += v*weight
    return real, imag


class Schedule(unittest.TestCase):
    def test_ordered_singletons_use_index_ranges_and_charge_all_rows(self):
        rng = Random(119)
        size = 521
        columns = [[rng.randrange(-(1 << 188), 1 << 188) for _ in range(geo.COLUMNS)]
                   for _ in range(size)]
        errors = [(1 << 156)+i for i in range(size)]
        terms = [(i, rng.randrange(-90, 91), rng.randrange(-90, 91), (-1)**i) for i in range(size)]
        terms[0], terms[-1] = (0, 0, 0, -1), (size-1, -90, 90, 1)
        reference = geo.direct(columns, errors, size, 1, terms=terms, parallel=False)
        with patch.object(geo, "_schedule_points", side_effect=AssertionError("allocated buckets")), \
                patch.object(geo.os, "sched_getaffinity", return_value={0, 1}), \
                patch.object(geo, "ordered_blocks", wraps=geo.ordered_blocks) as workers:
            got = geo.direct(columns, errors, size, 1, terms=tuple(terms))
            workers.assert_called_once()
            jobs, _ = workers.call_args.args
            self.assertTrue(all(isinstance(job, range) for job in jobs))
            self.assertEqual([i for job in jobs for i in job], list(range(size)))
            self.assertEqual(got, reference)
            self.assertEqual(int(got["error_numerator"]), sum(errors))
            with patch.object(geo.os, "sched_getaffinity", return_value={0}):
                self.assertEqual(geo.direct(columns, errors, size, 1, terms=terms), reference)
                workers.assert_called_once()

    def test_ordered_binomial_and_equal_count_permutations(self):
        columns = [[0]*geo.COLUMNS for _ in range(3)]
        for p, column in enumerate(columns):
            for j in (0, 1, 73, 105):
                column[2*j:2*j+2] = [p-(1 << 188), (-1)**j*(p+15)]
        errors = [1, 7, 23]
        ordered = [(0, 90, -90, -1), (1, 0, 0, 1), (2, -90, -90, 1)]
        for terms in (ordered, ordered[::-1], [ordered[0], ordered[1], (1, 0, 0, -1)]):
            with patch.object(geo, "_schedule_points", wraps=geo._schedule_points) as group:
                out = geo.direct(columns, errors, 3, 7, terms=terms, parallel=True)
                self.assertEqual(group.call_count, int(terms != ordered))
            self.assertEqual((int(out["real"]), int(out["imag"])), expansion(columns, terms))
            self.assertEqual(int(out["error_numerator"]), sum(errors[p] for p, *_ in terms))

    def test_binomial_control_at_boundaries(self):
        columns = [[0]*geo.COLUMNS for _ in range(2)]
        for p, c in enumerate(columns):
            for j in (0, 1, 2, 17, 104, 105):
                c[2*j:2*j+2] = [(-1)**(j+p) * ((1 << 188)-j), j-(1 << (151+p))]
        terms = ((0, -90, -90, -1), (1, 90, 90, 1), (1, 0, 0, -1),
                 (0, 90, -90, 1), (0, 90, -90, -1), (0, 90, 0, 1),
                 (1, -90, 90, -1), (0, 0, -90, -1), (1, 90, 90, 1))
        errors = [17, (1 << 203)+5]
        out = geo.direct(columns, errors, len(terms), 1, terms=terms, parallel=True)
        self.assertEqual((int(out["real"]), int(out["imag"])), expansion(columns, terms))
        self.assertEqual(out["denominator_bits"], 879)
        self.assertEqual(out["error_denominator_bits"], 192)
        self.assertEqual(int(out["error_numerator"]), sum(errors[t[0]] for t in terms))

    def test_cancellation_and_large_signed_multiplicity(self):
        columns = [[0]*geo.COLUMNS for _ in range(2)]
        columns[0][:2] = [5, -3]
        pair = ((1, -90, 90, -1), (1, -90, 90, 1))
        terms = pair*777 + ((0, -90, -90, -1),)*40001
        with patch.object(geo, "ordered_blocks", side_effect=AssertionError("no parallel work")):
            out = geo.direct(columns, [7, 9], len(terms), 1, terms=terms)
            self.assertEqual(int(out["real"]), (-5*40001) << 735)
            self.assertEqual(int(out["imag"]), (3*40001) << 735)
            self.assertEqual(int(out["error_numerator"]), 40001*7 + 2*777*9)
            cancelled = geo.direct(columns, [7, 9], 1554, 1, terms=pair*777)
            self.assertEqual((cancelled["real"], cancelled["imag"]), ("0", "0"))
            self.assertEqual(int(cancelled["error_numerator"]), 2*777*9)

    def test_skewed_interleaving_preserves_every_point_and_charge(self):
        rng = Random(738)
        columns = [[rng.randrange(-(1 << 187), 1 << 187) for _ in range(geo.COLUMNS)]
                   for _ in range(13)]
        errors = [i*i + (1 << 194) for i in range(13)]
        terms = [(0, x-90, y-90, 1 if (x+y) % 5 else -1) for x in range(181) for y in range(10)]
        terms += [(i, i, 90-i, -1) for i in range(1, 13)]
        terms += [(0, 17, 27, 1), (0, 17, 27, -1), (1, 1, 89, 1)]*75
        rng.shuffle(terms)
        buckets, err = geo._schedule_points(columns, errors, terms)
        self.assertEqual(err, sum(errors[p] for p, *_ in terms))
        self.assertEqual(len(buckets[0]), 1810)
        jobs = geo._moment_jobs(buckets, 137)
        self.assertGreater(sum(any(p == 0 for p, _, _ in job) for job in jobs), 1)
        self.assertEqual([(p, j) for job in jobs for p, lo, hi in job for j in range(lo, hi)],
                         [(p, j) for p, group in enumerate(buckets) for j in range(len(group))])
        expected = geo.direct(columns, errors, len(terms), 1, terms=terms, parallel=False)
        self.assertEqual(geo.direct(columns, errors, len(terms), 1, terms=terms), expected)
        terms.reverse()
        with patch.object(geo.os, "sched_getaffinity", return_value={0}):
            self.assertEqual(geo.direct(columns, errors, len(terms), 1, terms=terms), expected)

    def test_single_pattern_can_parallelize_the_outer_sum(self):
        terms = [(0, j % 181 - 90, j//181 - 1, -1 if j % 3 == 1 else 1) for j in range(803)]
        column = [(-1)**j * ((1 << 166)+j) for j in range(geo.COLUMNS)]
        packed = geo.encode(column)
        expected = geo.direct([column], [17], len(terms), 1, terms=terms, parallel=False)
        with patch.object(geo.os, "sched_getaffinity", return_value={0, 1}), \
                patch.object(geo, "ordered_blocks", wraps=geo.ordered_blocks) as workers:
            result = geo.oracle(1, [[1]], len(terms), 1, (packed, [17]), terms=terms)
            self.assertEqual(result, (packed, expected))
            workers.assert_called_once()

    def test_generated_controls_and_short_schedules_stay_literal(self):
        columns = [[1]*geo.COLUMNS, [2]*geo.COLUMNS]
        with patch.object(geo, "_schedule_sum", side_effect=AssertionError("unexpected grouped control")):
            out = geo.direct(columns, [5, 5], 1024, 19)
            self.assertEqual(out["error_numerator"], "5120")
            self.assertEqual(geo.direct(columns, [5, 7], 2, 19, distinct=True)["error_numerator"], "12")
            self.assertEqual(geo.direct(columns, [5, 7], 1, 19,
                                        terms=[(1, 0, 0, 1)])["error_numerator"], "7")

    def test_inconsistent_coverage_and_out_of_grid_rejected(self):
        columns = [[0]*geo.COLUMNS]
        for invalid in ((0, -91, 90, 1), (0, 1, 91, -1), (-1, 0, 0, 1), (0, 0, 0, 2),
                        (False, 0, 0, 1), (0, 0.0, 0, 1), (0, 0, 0, True)):
            with self.assertRaises(ValueError):
                geo.direct(columns, [7], 1, 1, terms=[invalid], parallel=True)
        with self.assertRaises(ValueError):
            geo.direct(columns, [7], 5, 1, terms=[])
        with self.assertRaises(ValueError):
            geo.direct(columns, [7], 1, 1, distinct=True, terms=[(0, 1, 0, 1)])
        with self.assertRaises(ValueError):
            geo.direct(columns, [], 1, 1, terms=[(0, 1, 0, 1)], parallel=True)


if __name__ == "__main__":
    unittest.main()
