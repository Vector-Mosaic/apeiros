"""Staging controls for exact reuse, including unrelated curves at equal j."""
from __future__ import annotations

import argparse
from array import array
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from fractions import Fraction
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest

from controls import reference_moments
from native import Curve, LIMIT, Native, Table, direct, gp_check
from replay import cut
from twists import family_key, prepare, relation


HERE = Path(__file__).resolve().parent
LIBRARY = Path(os.environ.get("RH_EIGHT_LIB", HERE / "libeight.so")).resolve()


def public(d=1, primes=(), front=98304):
    # Squarefree fundamental d = 1 mod 4, coprime to 37. Completing
    # the square twists y^2+y=x^3-x. Deliberately unrelated row label.
    model = (0, 0, 1, -d*d, (d**3-1)//4)
    bad = [(37, direct(model, 37)), *((p, 0) for p in primes)]
    return Curve(42, model, 37*d*d, front, front, tuple(sorted(bad)))


def short(a, b, front=1024):
    # Special j examples may have even root number. Get their physical
    # input data and independent arithmetic from GP for trace tests only.
    model = (0, 0, 0, a, b)
    commands = [
        f"e=ellinit({list(model)});",
        "m=ellminimalmodel(e);",
        "n=ellglobalred(e)[1];",
        "ps=Vec(factor(n)[,1]);",
        f"print([e.disc==m.disc,n,ps,apply(p->ellap(e,p),ps),ellan(e,{front})])",
        "quit",
    ]
    result = subprocess.run(["gp", "-fq"], input="\n".join(commands) + "\n",
                            text=True, capture_output=True, check=True)
    if result.stderr.strip():
        raise AssertionError(result.stderr)
    minimal, n, bad, ap, coeffs = json.loads(result.stdout)
    if minimal != 1:
        raise AssertionError("expected a minimal short equation")
    return Curve(42, model, n, front, front, tuple(zip(bad, ap, strict=True))), coeffs


class TwistTests(unittest.TestCase):
    def setUp(self):
        self.native = Native(LIBRARY, "auto")

    def table(self, c, span=1 << 18):
        table = Table(self.native, c, "sparse", span)
        self.addCleanup(table.close)
        return table

    def test_full_target_recovery_and_prime_powers(self):
        # At 65537 one route must compute a fresh good trace. At 101 the
        # opposite transition uses the target's additive factor instead.
        source = public(65537, (65537,), 105003)
        target = public(101, (101,))
        self.assertEqual(family_key(source), family_key(target))
        plan = prepare(source, target, self.native)
        self.assertEqual(plan.factor, Fraction(101, 65537))
        span = 8191
        before, after = self.table(source, span), self.table(target, span)
        expected = gp_check(target, target.P)[0]
        jobs = list(cut(2, source.P+1, span))

        def run(job):
            lo, source_end = job
            end = min(source_end, target.P+1)
            raw = before.traces(lo, source_end)[0]
            before.insert(lo, source_end, raw)
            if lo < end:
                replay = plan.apply(lo, end, raw, source_end=source_end)
                self.assertEqual(replay, after.traces(lo, end)[0])
                self.assertEqual(after.insert(lo, end, replay), self.native.count(lo, end))

        with ThreadPoolExecutor(max_workers=min(len(jobs), len(os.sched_getaffinity(0)))) as pool:
            list(pool.map(run, reversed(jobs)))
        self.assertEqual(array("q", before.coefficients(1, source.P+1)).tolist(), gp_check(source, source.P)[0])
        self.assertEqual(after.coefficients(1, target.P+1), array("q", expected).tobytes())
        for degree in (3, 8):
            raw = after.coefficients(1, target.P+1)
            self.assertEqual(self.native.moment_bytes(raw, 1, target.P+1, degree),
                             reference_moments(array("q", expected), 1, degree))

    def test_negative_twist_and_nontrivial_denominator_at_high_frontiers(self):
        source = public(101, (101,), LIMIT-1)
        target = public(-19, (19,), LIMIT-1)
        spans = [(2, 8193), (2**30-101, 2**30+103),
                 (41226470354-4096, 41226470354), (LIMIT-2048, LIMIT)]
        before = self.table(source, 1 << 24)
        after = self.table(target, 1 << 24)
        forward = prepare(source, target, self.native)
        reverse = prepare(target, source, self.native)
        self.assertEqual(forward.factor, Fraction(-19, 101))
        _, *windows = gp_check(target, 512, spans)
        for (lo, end), expected in zip(spans, windows, strict=True):
            raw = before.traces(lo, end)[0]
            got = forward.apply(lo, end, raw)
            self.assertEqual(got, array("i", expected).tobytes())
            self.assertEqual(got, after.traces(lo, end)[0])
            self.assertEqual(reverse.apply(lo, end, got), raw)

    def test_special_j_needs_rational_square_or_cube(self):
        for s, valid, rejected, factor in [
            ((-1, 0), (-4, 0), [(-2, 0), (1, 0)], 2),
            ((0, 1), (0, -8), [(0, 2), (0, -2)], -2),
        ]:
            with self.subTest(s=s):
                source, _ = short(*s)
                target, coeffs = short(*valid)
                self.assertEqual(family_key(source), family_key(target))
                plan = prepare(source, target, self.native)
                self.assertEqual(plan.factor, factor)
                inverse = prepare(target, source, self.native)
                self.assertEqual(inverse.factor, Fraction(1, factor))
                before, after = self.table(source), self.table(target)
                raw = before.traces(2, source.P+1)[0]
                changed = plan.apply(2, target.P+1, raw)
                self.assertEqual(inverse.apply(2, source.P+1, changed), raw)
                after.insert(2, target.P+1, changed)
                self.assertEqual(array("q", after.coefficients(1, target.P+1)).tolist(), coeffs)
                for a, b in rejected:
                    other, _ = short(a, b)
                    self.assertEqual(family_key(source), family_key(other))
                    self.assertIsNone(relation(source, other))
                    self.assertIsNone(prepare(source, other, self.native))
                self.assertIsNone(prepare(source, public(), self.native))

    def test_bad_primes_at_both_ends_and_multiword_character(self):
        # Larger than a machine word, with several factors too large
        # for lookup. Check by direct point counts on both physical models.
        factors = (5, 65537, 2**31-1, 2**61-1)
        d = 5 * 65537 * (2**31-1) * (2**61-1)
        source, target = public(-19, (19,)), public(d, factors)
        plan = prepare(source, target, self.native)
        self.assertEqual(plan.factor, Fraction(-d, 19))
        self.assertGreater(abs(plan.factor.numerator).bit_length(), 64)
        # Independent prime enumeration, avoiding the native sieve.
        primes = [p for p in range(2, 601) if all(p % q for q in range(2, p))]
        src = array("i", (direct(source.model, p) for p in primes)).tobytes()
        expected = array("i", (direct(target.model, p) for p in primes)).tobytes()
        self.assertEqual(plan.apply(2, 601, src), expected)

    def test_model_translation_labels_and_old_library(self):
        source = public()
        translated = replace(source, d=-987, model=(0, 3, 1, 2, 0))
        self.assertEqual(relation(source, translated), 1)
        plan = prepare(source, translated, self.native)
        raw = self.table(source).traces(2, 500)[0]
        self.assertEqual(plan.apply(2, 500, raw), raw)
        self.assertIsNone(prepare(source, translated, SimpleNamespace(lib=object())))
        with self.assertRaisesRegex(ValueError, "bad-prime"):
            prepare(source, replace(translated, bad=((37, 1),)), self.native)
        with self.assertRaisesRegex(ValueError, "singular"):
            family_key(replace(source, model=(0,)*5))

    def test_clipped_slice_rejects_corruption_and_incomplete_coverage(self):
        source = public(101, (101,), 201)
        target = public(front=97)
        plan = prepare(source, target, self.native)
        self.assertEqual(plan.apply(8, 11, b""), b"")
        block = self.table(source).traces(2, 202)[0]
        expected = self.table(target).traces(2, 98)[0]
        self.assertEqual(plan.apply(2, 98, block, source_end=202), expected)
        for damaged in (block[:-1], block[:-4], block+b"\0"*4):
            with self.assertRaises(ValueError):
                plan.apply(2, 98, damaged, source_end=202)
        for p, value, diagnostic in [(2, 0, "exceptional"), (37, 0, "exceptional"),
                                     (101, 1, "exceptional"), (199, -2**31, "Hasse")]:
            with self.subTest(p=p):
                damaged = array("i", block)
                damaged[self.native.pi(p)-1] = value
                with self.assertRaisesRegex(ValueError, diagnostic):
                    plan.apply(2, 98, damaged.tobytes(), source_end=202)
        for lo, end, stop in [(1, 98, 202), (2, 99, 202), (2, 98, 97),
                              (2, 98, 203), (8, 8, 11), (2, 98, 2**64+202)]:
            with self.assertRaisesRegex(ValueError, "interval"):
                plan.apply(lo, end, block, source_end=stop)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lib", default=LIBRARY, type=Path)
    selected, remaining = parser.parse_known_args()
    LIBRARY = selected.lib.resolve(strict=True)
    unittest.main(argv=[sys.argv[0], *remaining])
