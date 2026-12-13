"""Staging coefficient checks and optional single-worker Table timings.

The synthetic prime traces satisfy the local numeric bounds. They deliberately
exercise the coefficient algebra independently of any physical curve or claim.
"""
from __future__ import annotations

from array import array
import argparse
from bisect import bisect_left
from contextlib import closing
import ctypes as ct
from functools import lru_cache
from itertools import islice
import json
import math
from pathlib import Path
import statistics
import sys
import time
import unittest

from native import Curve, LIMIT, Native, Table, hash_bytes


BAD = {5: 0, 7: -1, 13: 1, 65537: -1}
LAYOUTS = ("dense", "sparse", "packed")
LIBRARY: Path


@lru_cache(maxsize=None)
def primes(bound: int) -> list[int]:
    sieve = bytearray(bound+1)
    for p in range(2, math.isqrt(bound)+1):
        if not sieve[p]:
            sieve[p*p::p] = b"\1" * (1 + (bound-p*p)//p)
    return [p for p in range(2, bound+1) if not sieve[p]]


def trace(p, bad):
    if p in bad:
        return bad[p]
    if p % 19 == 1 or p == 11:
        return 0
    a = math.isqrt(4*p)
    return -a if p % 3 == 1 else a


def index(native, layout, bound, bad, span):
    # Only the trace index is under test. The shell provides the layout
    # and bad-prime flags. All entries come from synthetic data via insert.
    shell = Curve(1, (0, 0, 1, -1, 0), math.prod(bad), bound,
                  min(LIMIT, (bound+1)**2)-1, tuple(sorted(bad.items())))
    return Table(native, shell, layout, span)


def fill(native, layout, bound, bad, span=1 << 18, stop=None):
    table = index(native, layout, bound, bad, span)
    try:
        labels = primes(bound)
        at = 0
        for lo in range(2, stop or bound+1, span):
            end = min(lo+span, bound+1)
            following = bisect_left(labels, end, at)
            block = array("i", (trace(p, bad) for p in labels[at:following]))
            table.insert(lo, end, block.tobytes())
            at = following
        return table
    except BaseException:
        table.close()
        raise


def oracle(n, bound, bad):
    # Independent trial division, then [x^k] (1 - a_p x + e x^2)^-1
    # by binomial expansion in arbitrary-precision integers.
    result = 1
    for p in primes(bound):
        if p*p > n:
            break
        if n % p:
            continue
        k = 0
        while n % p == 0:
            n //= p
            k += 1
        a = trace(p, bad)
        e = 0 if p in bad else p
        result *= sum(math.comb(k-j, j)*(-e)**j*a**(k-2*j) for j in range(k//2+1))
    if n > bound:
        return 0
    if n > 1:
        result *= trace(n, bad)
    return result


class Coefficients(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = Native(LIBRARY, "scalar")

    def exact(self, bound, bad, windows, span=1 << 18):
        for layout in LAYOUTS:
            with closing(fill(self.native, layout, bound, bad, span)) as table:
                for lo, end, expected in windows:
                    with self.subTest(layout=layout, lo=lo, end=end):
                        result = array("q", table.coefficients(lo, end))
                        self.assertEqual(len(result), end-lo)
                        for n, value in expected.items():
                            self.assertEqual(result[n-lo], value, f"n={n}")

    def test_prime_powers_and_omitted(self):
        bound = (1 << 18)-1
        largest = primes(bound)[-1]
        for bad in (BAD, {2: -1, 3: 0, 11: 1}, {2: 0, 3: 1, 11: -1}):
            ranges = [(1, 2), (2, 3), (3, 4), (1, 4099), (bound-63, bound+149),
                      (LIMIT-127, LIMIT), (41226470354-135, 41226470354)]
            for n in (2**35, 3**22, 5**15, 7**12, 11**10, 13**9, 4093**3,
                      largest**2, 2**18*3**11, 65537**2):
                ranges.append((n-2, n+3))
            windows = [(lo, end, {n: oracle(n, bound, bad) for n in range(lo, end)})
                       for lo, end in ranges]
            self.exact(bound, bad, windows, span=65431)

    def test_long_unaligned_segments(self):
        bound = (1 << 18)-1
        windows = []
        for lo in (27, 41226470354-262189, LIMIT-262189):
            end = lo+262189
            # All low terms, and selected high terms on both sides of
            # potential cache boundaries plus a coprime sampling stride.
            indices = set(range(lo, end, 1 if lo == 27 else 1021))
            for i in range(lo, end+1, 8192):
                indices.update(range(max(lo, i-2), min(end, i+3)))
            indices.update((end-2, end-1))
            windows.append((lo, end, {n: oracle(n, bound, BAD) for n in sorted(indices)}))
        self.exact(bound, BAD, windows)

    def test_included_wide_residual(self):
        # Install only the small-prime prefix and a final partial block.
        # Its first three primes use all slots in one packed value word.
        # In the final block below 2^36 both signs reach magnitude 524287.
        span = 1 << 18
        small = primes(span+1)
        prefix = array("i", (trace(p, BAD) for p in small)).tobytes()
        for block, multipliers in ((1 << 16, (1, 2, 3)), (LIMIT//span-1, (1,))):
            lo = 2+block*span
            # Trial division through sqrt(2^36-1) proves primality.
            candidates = (n for n in range(lo+1, min(lo+span, LIMIT), 2)
                          if all(n % p for p in small))
            labels = list(islice(candidates, 3))
            self.assertEqual(len(labels), 3)
            traces = array("i", (s*math.isqrt(4*q)
                                 for s, q in zip((1, -1, 1), labels, strict=True)))
            for layout in ("sparse", "packed"):
                with closing(index(self.native, layout, labels[-1], BAD, span)) as table:
                    table.insert(2, span+2, prefix)
                    table.insert(lo, labels[-1]+1, traces.tobytes())
                    for q, ap in zip(labels, traces, strict=True):
                        for m in multipliers:
                            n = q*m
                            expected = ap*(1 if m == 1 else trace(m, BAD))
                            with self.subTest(layout=layout, n=n):
                                self.assertEqual(array("q", table.coefficients(n, n+1))[0], expected)

    def test_missing_traces_are_still_errors(self):
        for layout in LAYOUTS:
            # A missing small prime must be noticed even when it has no
            # multiple in the selected interval.
            with closing(fill(self.native, layout, 65537, BAD, 128, 130)) as table:
                with self.assertRaisesRegex(ValueError, "missing"):
                    table.coefficients(40000, 40001)
            # a_5=0 cannot excuse a missing residual trace at 10007.
            with closing(fill(self.native, layout, 65537, BAD, 8192, 8194)) as table:
                with self.assertRaisesRegex(ValueError, "missing"):
                    table.coefficients(5*10007, 5*10007+1)

    def test_bounds(self):
        for layout in LAYOUTS:
            with closing(fill(self.native, layout, 101, {5: 0})) as table:
                self.assertEqual(array("q", table.coefficients(102**2-1, 102**2))[0],
                                 oracle(102**2-1, 101, {5: 0}))
                with self.assertRaisesRegex(ValueError, "incomplete cofactor"):
                    table.coefficients(102**2, 102**2+1)
        fake = (ct.c_int32*2)((1 << 20)+5, 1 << 20)
        out = (ct.c_int64*1)()
        with self.assertRaisesRegex(ValueError, "short coefficient"):
            self.native.coefficients(fake, 1, 3, 2, 3, out)
        with self.assertRaisesRegex(ValueError, "exceeded divisor"):
            self.native.coefficients(fake, 2, 3, 2, 3, out)
        for lo, end in ((0, 1), (2, 2), (LIMIT, LIMIT+1), (1, (1 << 24)+2)):
            with self.assertRaisesRegex(ValueError, "invalid block range"):
                self.native.coefficients(fake, 2, 3, lo, end, out)


def measure(lib, layout, rounds):
    native = Native(lib, "scalar")
    width = 1 << 20
    with closing(fill(native, layout, 1 << 24, BAD)) as table:
        for lo, end in [(1, 2049), (8388627, 8388627+width),
                        (41226470354-width, 41226470354), (LIMIT-width, LIMIT)]:
            reference = table.coefficients(lo, end)
            ns = []
            for _ in range(rounds):
                start = time.perf_counter_ns()
                sample = table.coefficients(lo, end)
                ns.append(time.perf_counter_ns()-start)
                if sample != reference:
                    raise ValueError("nondeterministic coefficient stream")
                del sample
            print(json.dumps(dict(layout=layout, lo=lo, end=end, sha256=hash_bytes(reference),
                                  ns=ns, medianNsPerTerm=statistics.median(ns)/(end-lo))), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lib", type=Path, required=True, help="Staging-built libeight.so")
    parser.add_argument("--measure", action="store_true",
                        help="Time one loaded library instead of running correctness checks")
    parser.add_argument("--layout", choices=LAYOUTS, default="dense",
                        help="Trace storage for --measure. Tests cover all layouts.")
    parser.add_argument("--rounds", type=int, default=5, help="Timed calls per shape after warmup")
    args, remaining = parser.parse_known_args()
    LIBRARY = args.lib.resolve(strict=True)
    if args.measure:
        if remaining or args.rounds < 1:
            parser.error("measurement needs a positive round count and no test selectors")
        measure(LIBRARY, args.layout, args.rounds)
    else:
        unittest.main(argv=[sys.argv[0], *remaining])
