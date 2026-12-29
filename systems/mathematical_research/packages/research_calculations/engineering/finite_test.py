"""Stage both the source and the installed finite comparison guide and library."""

from __future__ import annotations

import itertools
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest

ROOT = Path(os.environ.get("VM_RH_CALCULATION_ROOT", Path(__file__).resolve().parents[1])).resolve()
sys.path.insert(0, str(ROOT))
from engineering import finite


class Comparisons(unittest.TestCase):
    def test_installation_and_executable_guide(self):
        self.assertEqual(Path(finite.__file__).resolve(), ROOT / "engineering/finite.py")
        guide = (ROOT / "engineering/finite.md").read_text(encoding="utf-8")
        examples = re.findall(r"```python\n(.*?)\n```", guide, flags=re.S)
        self.assertEqual(len(examples), 2)
        first, second = [subprocess.check_output(
            [sys.executable, "-ISB", "-", str(ROOT)], input=program, text=True,
        ).splitlines() for program in examples]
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
