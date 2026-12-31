"""Stage both the source and the installed finite comparison guide and library."""

from __future__ import annotations

import itertools
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from engineering import finite


class Witnesses(unittest.TestCase):
    def test_existence_even_with_unknowns_and_no_visit_after_hit(self):
        def candidates():
            yield 1
            yield 2
            yield 5
            self.fail("continued after a verified hit")

        seen = []

        def check(x):
            seen.append(x)
            return (x*x + 1) % 13 == 0

        result = finite.find_witness(candidates(), lambda x: None if x == 2 else x % 13 in (5, 8),
                                     verify=check)
        self.assertEqual((result.position, result.value, result.visited, result.unknown), (2, 5, 3, 1))
        self.assertTrue(result.decided)
        self.assertEqual(seen, [5])

    def test_only_complete_misses_settle_exclusion(self):
        for cases in ([], [False], [None, False], [None, None]):
            result = finite.find_witness(cases, lambda x: x, verify=self.fail)
            self.assertIsNone(result.position)
            self.assertEqual(result.visited, len(cases))
            self.assertEqual(result.unknown, cases.count(None))
            self.assertEqual(result.decided, None not in cases)
        # A position can itself be zero or the matched value None.
        result = finite.find_witness([None], lambda x: True, verify=lambda x: x is None)
        self.assertEqual((result.position, result.value), (0, None))
        self.assertTrue(result.decided)

    def test_unconfirmed_candidate_is_an_error(self):
        for rejected in (None, False):
            with self.assertRaisesRegex(ValueError, "position 1"):
                finite.find_witness([3, 5], lambda x: x == 5, verify=lambda x: rejected)
        for search, check in [(None, bool), (bool, None), (lambda _: 1, bool), (bool, lambda _: 1)]:
            with self.assertRaises(TypeError):
                finite.find_witness([5], search, verify=check)


class Thresholds(unittest.TestCase):
    def test_every_small_transition_and_empty_domain(self):
        for start in (-7, 0, 5):
            for stop in range(start, start + 42):
                for cut in range(start, stop + 1):
                    seen = []

                    def test(x):
                        self.assertTrue(start <= x < stop)
                        self.assertNotIn(x, seen)
                        seen.append(x)
                        return x >= cut

                    answer = finite.first_true(start, stop, test)
                    self.assertTrue(answer.decided)
                    self.assertEqual(answer.first, cut if cut < stop else None)
                    self.assertEqual(answer.evaluations, tuple((x, x >= cut) for x in seen))
                    if seen:
                        self.assertEqual(seen[0], start)
                    if len(seen) > 1:
                        self.assertEqual(seen[1], start + 1)
                    self.assertLessEqual(len(seen), 2 * (stop - start).bit_length() + 1)

    def test_unknown_in_bracket_and_invalid_probes(self):
        # An unresolved case below an observed hit prevents a minimality claim.
        answer = finite.first_true(0, 100, lambda x: None if x == 3 else x >= 4)
        self.assertEqual(answer.evaluations, ((0, False), (1, False), (2, False), (4, True), (3, None)))
        self.assertFalse(answer.decided)
        self.assertIsNone(answer.first)
        for start, stop in [(True, 2), (2, 1), (0, 2.0)]:
            with self.assertRaises(ValueError):
                finite.first_true(start, stop, lambda x: True)
        with self.assertRaises(TypeError):
            finite.first_true(1, 1, None)
        with self.assertRaises(TypeError):
            finite.first_true(0, 10, lambda x: 0)
        with self.assertRaises(ZeroDivisionError):
            finite.first_true(0, 10, lambda x: 1 // x > 0)


class PairVisits(unittest.TestCase):
    def test_unequal_steps_origins_directions_and_empty_ranges(self):
        domains = [range(start, stop, step) for start in (-10, -1, 0, 5, 10)
                   for stop in (-9, 0, 3, 10) for step in (-6, -2, -1, 1, 3, 5, 8)]
        for a, b in itertools.product(domains, repeat=2):
            self.assertEqual(finite.pair_visits(a, b), len(a) * len(b))
            self.assertEqual(finite.pair_visits(a, b, increasing=True),
                             sum(i < j for i in a for j in b), (a, b))

    def test_beyond_machine_integer_length_and_deep_stride_reduction(self):
        n = 10**100
        a = range(-n, 0)
        b = range(-1, -n - 1, -1)
        self.assertEqual(finite.pair_visits(a, b), n*n)
        self.assertEqual(finite.pair_visits(a, b, increasing=True), n * (n - 1) // 2)
        self.assertEqual(finite.pair_visits(range(-2*n, 0, 2), range(-1, -2*n, -2), increasing=True),
                         n * (n + 1) // 2)
        # For coprime dx and dy, the two grids share only the origin here.
        # Reflection i -> dy-i, j -> dx-j swaps the interior inequalities.
        dx, dy = 1, 1
        for _ in range(300):
            dx, dy = dy, dx + dy
        self.assertEqual(finite.pair_visits(range(0, dx*dy, dx), range(0, dx*dy, dy), increasing=True),
                         dx - 1 + (dy - 1) * (dx - 1) // 2)
        for a, b in (([1], range(2)), (range(2), None)):
            with self.assertRaises(TypeError):
                finite.pair_visits(a, b)
        with self.assertRaises(TypeError):
            finite.pair_visits(range(0), range(0), increasing=1)


class IndexedPairs(unittest.TestCase):
    def test_each_short_word_pair_against_nested_loops(self):
        words = [word for k in range(4) for word in itertools.product((0, 1), repeat=k)]
        for left, right in itertools.product(words, repeat=2):
            direct = tuple((i, j) for i, x in enumerate(left) for j, y in enumerate(right) if x == y)
            for limit in (0, 1, 3, 10):
                pairs = finite.indexed_pairs(iter(left), iter(right), witnesses=limit)
                self.assertEqual(pairs.count, len(direct))
                self.assertEqual(pairs.witnesses, direct[:limit])
                self.assertEqual(pairs.cartesian, len(left) * len(right))
                self.assertEqual((pairs.indexed, pairs.probed, pairs.distinct_keys),
                                 (len(right), len(left), len(set(right))))

    def test_high_multiplicity_and_hash_collisions(self):
        # -1 and -2 collide in CPython but their keys differ.
        pairs = finite.indexed_pairs([-1, -2, -1], [-2, -1], witnesses=3)
        self.assertEqual(pairs.witnesses, ((0, 1), (1, 0), (2, 1)))
        repeated = [7] * 10_000
        pairs = finite.indexed_pairs(repeated, repeated, witnesses=2)
        self.assertEqual(pairs.count, 100_000_000)
        self.assertEqual(pairs.witnesses, ((0, 0), (0, 1)))
        self.assertEqual(pairs.distinct_keys, 1)

    def test_reject_unknown_unusable_and_ambiguous_data(self):
        for n in (-1, True, 1.5):
            with self.assertRaises(ValueError):
                finite.indexed_pairs([], [], witnesses=n)
        with self.assertRaises(TypeError):
            finite.indexed_pairs([[]], [1])
        with self.assertRaises(TypeError):
            finite.indexed_pairs([], [], right_key="invalid")
        for unknown in (None, float("nan"), (1, None), (0, (float("nan"),)), frozenset((None,)),
                        finite.SKIP, (finite.SKIP,)):
            with self.assertRaises(ValueError):
                finite.indexed_pairs([1], [unknown])
            with self.assertRaises(ValueError):
                finite.indexed_pairs([unknown], [1])
        same = iter([0, 1, 2])
        with self.assertRaises(ValueError):
            finite.indexed_pairs(same, same)


class ForwardPairs(unittest.TestCase):
    def test_all_small_filtered_streams_against_direct_pairs(self):
        # Independent of key equality, each row can be eligible on neither,
        # either or both sides. Equal-valued rows have distinct positions.
        alphabet = tuple(itertools.product((finite.SKIP, 1, 2), repeat=2))
        for size in range(5):
            for stream in itertools.product(alphabet, repeat=size):
                eligible = [(i, j) for j in range(size) for i in range(j)
                            if stream[i][0] is not finite.SKIP and stream[j][1] is not finite.SKIP]
                hits = tuple((i, j) for i, j in eligible if stream[i][0] == stream[j][1])
                for limit in (0, 1, 6):
                    result = finite.forward_pairs(iter(stream), left_key=lambda r: r[0], right_key=lambda r: r[1],
                                                  witnesses=limit)
                    self.assertEqual((result.rows, result.eligible, result.count, result.witnesses),
                                     (size, len(eligible), len(hits), hits[:limit]))
                    self.assertEqual(result.distinct_keys, len({x for x, _ in stream if x is not finite.SKIP}))

    def test_single_pass_high_multiplicity_and_key_errors(self):
        hits = finite.forward_pairs(itertools.repeat(3, 100_000), witnesses=3)
        self.assertEqual(hits.count, 100_000 * 99_999 // 2)
        self.assertEqual(hits.witnesses, ((0, 1), (0, 2), (1, 2)))
        self.assertEqual(hits.distinct_keys, 1)
        for key in (None, float("nan"), (None, 1)):
            with self.assertRaises(ValueError):
                finite.forward_pairs([7], left_key=lambda _: key)
            with self.assertRaises(ValueError):
                finite.forward_pairs([7], right_key=lambda _: key)
        with self.assertRaises(ValueError):
            finite.forward_pairs([], witnesses=True)
        with self.assertRaises(TypeError):
            finite.forward_pairs([], left_key=0)


class Comparisons(unittest.TestCase):
    def test_installation_and_executable_guide(self):
        self.assertEqual(Path(finite.__file__).resolve(), ROOT / "engineering/finite.py")
        guide = (ROOT / "engineering/finite.md").read_text(encoding="utf-8")
        examples = re.findall(r"```python\n(.*?)\n```", guide, flags=re.S)
        self.assertEqual(len(examples), 7)
        hit, threshold, visits, matches, stream, first, second = [subprocess.check_output(
            [sys.executable, "-ISB", "-", str(ROOT)], input=program, text=True,
        ).splitlines() for program in examples]
        self.assertEqual(hit, ["5 6 0 True"])
        self.assertEqual(threshold, ["2 True ((1, False), (2, True))"])
        self.assertEqual(visits, ["10 16", "152587890625"])
        self.assertEqual(matches, ["5 ((0, 0), (0, 2), (1, 1))", "12 3 4"])
        self.assertEqual(stream, ["8 10 3 [(1, 4), (3, 6), (5, 8)]"])
        self.assertEqual(first, [
            "{'overlap': 4, 'old_only': 4, 'new_only': 1, 'survivors': 3, 'unknown': 0}",
            "[5] [1, 7, 11]",
        ])
        self.assertEqual(second, ["[12] 12 (('sum of squares 73', True, False),)", "(2, 2, 9)"])

    def test_full_partition_and_combination(self):
        values = False, True, None
        # Every three-way comparison, across several mask bytes and a negative start.
        population = finite.Population("truth table", -15, 12)
        rows = dict(zip(range(-15, 12), itertools.product(values, repeat=3), strict=True))
        a, b, c = [population.scan(lambda i: rows[i][j]) for j in range(3)]
        self.assertEqual((a | b) | c, a | (b | c))
        self.assertEqual(a | a, a)
        baseline = a | b
        delta = finite.compare(baseline, c)
        outcomes = {"old_only": [], "new_only": [], "overlap": [], "survivors": [], "unknown": []}
        for index, (x, y, z) in rows.items():
            if x is True or y is True:
                label = {False: "old_only", True: "overlap", None: "unknown"}[z]
            elif x is False and y is False:
                label = {False: "survivors", True: "new_only", None: "unknown"}[z]
            else:
                label = "unknown"
            outcomes[label].append(index)
        for label, expected in outcomes.items():
            self.assertEqual(list(population.indices(getattr(delta, label))), expected)
        self.assertEqual(delta.counts(), {key: len(v) for key, v in outcomes.items()})
        self.assertEqual((baseline | c).missed, delta.survivors)
        self.assertEqual(list(population.indices((baseline | c).unknown)),
                         [i for i, r in rows.items() if None in r and True not in r])

    def test_only_test_survivors_and_reuse_imported_masks(self):
        p = finite.Population("native result, input v2", 400, 411)
        old = finite.Coverage(p, decided=0x3ff, covered=0x1ff)
        seen = []

        def test(i):
            seen.append(i)
            return True

        partial = p.scan(test, where=old.missed | old.unknown)
        self.assertEqual(seen, [409, 410])
        delta = finite.compare(old, partial)
        self.assertEqual(list(p.indices(delta.new_only)), [409])
        self.assertEqual(delta.unknown.bit_count(), 10)
        self.assertEqual((old | partial).covered, p.all_cases)
        self.assertEqual(p.scan(test, where=0).unknown, p.all_cases)
        self.assertEqual(seen, [409, 410])

    def test_large_sparse_and_empty_masks(self):
        offset = 10**40
        for width in (0, 1, 7, 8, 9, 63, 64, 65, 1_000_001):
            p = finite.Population("long cases", offset, offset + width)
            wanted = sorted(set([0, width // 2, width - 1])) if width else []
            bits = sum(1 << j for j in wanted)
            self.assertEqual(list(p.indices(bits)), [offset + j for j in wanted])
            old = finite.Coverage(p, p.all_cases, p.all_cases ^ bits)
            self.assertEqual(old.missed, bits)
            self.assertEqual(p.scan(lambda i: True, where=bits).covered, bits)
            self.assertEqual(finite.compare(old, old).survivors, bits)

    def test_bad_masks_and_unmatched_populations(self):
        for bad in (("", 1, 1), (" ", 0, 2), ("x", 3, 2), ("x", False, 4), ("x", 2, 4.0)):
            with self.assertRaises(ValueError):
                finite.Population(*bad)
        p = finite.Population("A", 0, 2)
        for mask in (-1, 4, True, 1.0):
            with self.assertRaises(ValueError):
                p.scan(lambda i: True, where=mask)
            with self.assertRaises(ValueError):
                finite.Coverage(p, 3, mask)
            with self.assertRaises(ValueError):
                finite.Coverage(p, mask, 0)
        with self.assertRaises(ValueError):
            finite.Coverage(p, 2, 1)
        known = p.scan(lambda i: True)
        for mismatch in (("B", 0, 2), ("A", 1, 3), ("A", 0, 1)):
            other = finite.Population(*mismatch).scan(lambda i: True)
            with self.assertRaises(ValueError):
                finite.compare(known, other)
            with self.assertRaises(ValueError):
                _ = known | other
        for bad in (0, 1, [True], "fail"):
            with self.assertRaises(TypeError):
                p.scan(lambda i: bad)
        with self.assertRaises(ZeroDivisionError):
            p.scan(lambda i: 1 // (1 - i) == 1)


class Countermodels(unittest.TestCase):
    def test_all_premise_and_conclusion_combinations(self):
        values = True, None, False
        rows = list(itertools.product(values, repeat=3))
        result = finite.countermodels(
            finite.Population("variations", 0, len(rows)), (True, True, None), lambda _, i: rows[i],
            premises={"first": lambda r: r[0], "second": lambda r: r[1]},
            conclusion=lambda r: r[2],
            distinguish={"undecided": lambda r: r[2], "unchanged": lambda r: r[0]},
        )
        self.assertIsNone(result.reference_conclusion)
        self.assertEqual(result.first, 2)
        self.assertEqual(result.premises, ("first", "second"))
        self.assertEqual(result.differences, ())
        hits = result.matches
        self.assertEqual(list(hits.population.indices(hits.covered)), [2])
        self.assertEqual(list(hits.population.indices(hits.missed)),
                         [i for i, (x, y, z) in enumerate(rows) if False in (x, y) or z is True])
        self.assertEqual(hits.unknown.bit_count(), 7)

    def test_early_witness_and_failed_search(self):
        p = finite.Population("x + i", 0, 4)
        positive = {"positive": lambda x: x > 0}
        result = finite.countermodels(
            p, 1, lambda x, i: x + i + 1, premises=positive, conclusion=lambda x: x % 2 == 1,
            distinguish={"even": lambda x: x % 2 == 0, "negative": lambda x: x < 0},
        )
        self.assertEqual(result.first, 0)
        self.assertIs(result.reference_conclusion, True)
        self.assertEqual(result.differences, (("even", False, True),))
        self.assertEqual(list(p.indices(result.matches.covered)), [0, 2])
        for status, missing in ((True, 0), (None, p.all_cases)):
            result = finite.countermodels(p, 1, lambda x, i: x + i, premises=positive,
                                          conclusion=lambda x: status)
            self.assertEqual(result.matches.covered, 0)
            self.assertEqual(result.matches.unknown, missing)
            self.assertIsNone(result.first)

    def test_reject_unestablished_premises_and_inexact_predicates(self):
        p = finite.Population("one", 0, 1)

        def run(**overrides):
            args = dict(premises={"yes": lambda x: True}, conclusion=lambda x: x == 1)
            return finite.countermodels(p, 1, lambda x, i: 2, **(args | overrides))

        for premises in ({}, {"": lambda x: True}, {"p": 1}, {"p": lambda x: False}, {"p": lambda x: None}):
            with self.assertRaises(ValueError):
                run(premises=premises)
        with self.assertRaises(TypeError):
            run(premises=[True])
        with self.assertRaises(TypeError):
            run(premises={"p": lambda x: True if x == 1 else 1})
        with self.assertRaises(TypeError):
            run(conclusion=lambda x: 0)
        with self.assertRaises(TypeError):
            run(distinguish={"unsafe": lambda x: 1})


if __name__ == "__main__":
    unittest.main()
