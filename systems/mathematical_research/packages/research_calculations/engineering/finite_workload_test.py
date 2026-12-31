"""Source-only checks against retained research workloads. Keep these out of the kit."""

from __future__ import annotations

import itertools
import os
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from engineering import finite


class ResearchWorkloads(unittest.TestCase):
    def test_even_slice_thresholds(self):
        # The full count increases by nonnegative slices at even B.
        # Only the empty sum and b=2 are needed on these three real inputs.
        terms = 0
        for length, k, target, expected in [
            (97, 61, 97, 957992441323),
            (194, 122, 194, 40536291750704538985566702941),
            (291, 183, 97, 2648443064880559802923462032187871081094441157),
        ]:
            step = 2**length - 3**k
            self.assertGreater(step, 0)

            def reached(bound):
                nonlocal terms
                if bound == 1:
                    return 0 >= target
                self.assertEqual(bound, 2, "never launch a large interior summation")
                count = 0
                for w in range(length + 1):
                    x = 3**w - 2**w
                    y = 2**(length - w) * x
                    d = 3**max(k - w, 0)
                    u = 3**max(w - k, 0) * step * 2**36
                    lower = max(x, -((2**(length + 1) - u) // d))
                    count += max(0, 1 + (y - lower) // step)
                    terms += 1
                self.assertEqual(count, expected)
                return count >= target

            result = finite.first_true(1, 10**9 + 1, reached)
            self.assertEqual(result, finite.FirstTrue(2, True, ((1, False), (2, True))))
        self.assertEqual(terms, 585)

    def test_ordered_gap_words(self):
        def key(word):
            a = c = 0
            for gap in word:
                c = 3 * c + 2**a
                a += gap
            return a, c

        # Leading ones at larger widths leave these lexicographic positions unchanged.
        prefix = ((5, 2), (6, 3), (7, 4), (25, 10), (26, 11), (27, 12), (28, 13),
                  (29, 14), (30, 15), (31, 16))
        for b, expected in enumerate((0, 3, 18, 93, 474, 2400, 12090, 60765), 1):
            def words():
                return itertools.product(range(1, 6), repeat=b)

            def target(word):
                a, c = key(word)
                return a + 1, 2 * c - 3**b

            pairs = finite.indexed_pairs(words(), words(), left_key=target, right_key=key, witnesses=10)
            self.assertEqual(pairs.count, expected)
            self.assertEqual(pairs.witnesses, prefix[:expected])
            self.assertEqual((pairs.indexed, pairs.probed), (5**b, 5**b))
            if b <= 4:
                # Use the closed sum instead of the recurrence for a small independent control.
                rows = [(sum(g), sum(3**(b - i - 1) * 2**sum(g[:i]) for i in range(b))) for g in words()]
                direct = tuple((i, j) for i, (a, c) in enumerate(rows) for j, (aa, cc) in enumerate(rows)
                               if aa == a + 1 and cc == 2 * c - 3**b)
                self.assertEqual((pairs.count, pairs.witnesses), (len(direct), direct[:10]))
        self.assertEqual(pairs.cartesian, 152_587_890_625)

    def test_loop_stride_changes_domain_and_answer(self):
        # The original loop started at an odd x but advanced by one. Both
        # readings require y > x at odd distance. Check the two domains
        # separately, even when their grade counts look close at first.
        updates = 0
        for n, base, width in [(32, 99, 28), (40, 315, 85), (48, 996, 257),
                               (56, 3149, 782), (64, 9954, 2393), (72, 31462, 7356),
                               (80, 99437, 22692), (96, 993251, 217610), (112, 9921315, 2102642)]:
            start, stop = base | 1, base + width
            odd, even = range(start, stop, 2), range(start + 1, stop, 2)
            intended = finite.pair_visits(odd, even, increasing=True)
            actual = intended + finite.pair_visits(even, odd, increasing=True)
            updates += (stop - start + actual) * n
            if n > 64:
                continue  # Test large domains by exact workload counts, never by expansion.

            def grade(x):
                hits = 0
                for _ in range(n):
                    hits += x & 1
                    x = (3*x + 1) // 2 if x & 1 else x // 2
                return hits

            # A direct small control retains the literal loop bounds.
            grades = {x: grade(x) for x in range(start, stop)}
            for stride, expected in ((1, actual), (2, intended)):
                visited = matches = 0
                for x in range(start, stop, stride):
                    for y in range(x + 1, stop, 2):
                        visited += 1
                        matches += grades[x] == grades[y]
                self.assertEqual(visited, expected)
                if stride == 1:
                    result = finite.forward_pairs(grades.items(), left_key=lambda r: (r[0] % 2, r[1]),
                                                  right_key=lambda r: (1 - r[0] % 2, r[1]))
                    both = matches
                else:
                    result = finite.forward_pairs(grades.items(),
                                                  left_key=lambda r: r[1] if r[0] % 2 else finite.SKIP,
                                                  right_key=lambda r: finite.SKIP if r[0] % 2 else r[1])
                    self.assertEqual(result.eligible, intended)
                    self.assertLess(matches, both)
                self.assertEqual(result.count, matches)
                if n == 64:
                    self.assertEqual(matches, 120_726 if stride == 1 else 56_651)
        self.assertEqual((actual, intended), (1_105_275_845_041, 552_638_448_181))
        self.assertEqual(updates, 124_939_025_518_456)


if __name__ == "__main__":
    unittest.main()
