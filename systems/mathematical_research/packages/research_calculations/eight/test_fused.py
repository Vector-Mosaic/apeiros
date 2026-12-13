"""Staging checks and paired Table timings for the native coefficient-to-moment path."""
from __future__ import annotations

import argparse
from array import array
from bisect import bisect_left
from contextlib import closing, contextmanager
import ctypes as ct
from dataclasses import replace
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
import unittest

from controls import fixtures, reference_moments
from native import LIMIT, STRIDE, Native, Table, curves_from, gp_check, hash_bytes
from test_coefficients import BAD, LAYOUTS, fill, index, oracle, primes, trace


LIBRARY: Path
ALL = (*LAYOUTS, "view")
BOUND = (1 << 18)-1


@contextmanager
def synthetic(native, layout, bound=BOUND):
    """Same synthetic target on every layout, including a sign-changing view."""
    if layout != "view":
        with closing(fill(native, layout, bound, BAD)) as table:
            yield table
        return
    span = 1 << 18
    with closing(index(native, "packed", bound, BAD, span)) as donor, closing(
            Table(native, donor.curve, "packed", span, source=donor)) as table:
        labels = primes(bound)
        at = 0
        for lo in range(2, bound+1, span):
            end = min(lo+span, bound+1)
            stop = bisect_left(labels, end, at)
            block = labels[at:stop]
            target = array("i", (trace(p, BAD) for p in block))
            source = array("i", (-v if p % 8 in (3, 5) and p not in BAD else v
                                 for p, v in zip(block, target, strict=True)))
            donor.insert(lo, end, source.tobytes())
            table.insert(lo, end, target.tobytes())
            at = stop
        yield table


def separate(table, lo, end, degree):
    return table.native.moment_bytes(table.coefficients(lo, end), lo, end, degree)


class Fused(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = Native(LIBRARY, "scalar")

    def compare(self, table, lo, end, degree, expected):
        self.assertEqual(separate(table, lo, end, degree), expected)
        self.assertEqual(table.fused(lo, end, degree), expected)

    def test_omission_blocks(self):
        # Preserve each slab's exact integer rounding. Include an empty
        # prime interval, changes of quotient, the capped span and T+1.
        with tempfile.TemporaryDirectory() as tmp:
            models, bad, _ = fixtures(Path(tmp))
            base = curves_from(models, bad)[0]
        for lo, end, stop in [(8, 11, 40), (10, 90, 89), (1301, 2409, 15007),
                              (300000001, 304194305, 604194305),
                              (LIMIT-4194304, LIMIT, LIMIT-1)]:
            c = replace(base, P=lo-1, T=stop)
            prefix = array("q", [1, -2, 0, 3] * ((stop//lo+3)//4)).tobytes()
            count = error = 0
            at = lo
            while at < end:
                b = min(end, stop//(stop//at)+1, at+min(262144, max(at//512, 1)))
                n, bound = self.native.omitted(c, at, b, prefix)
                count += n
                error += bound
                at = b
            self.assertEqual(self.native.omitted_block(c, lo, end, prefix), (count, error))
            self.assertEqual(count, self.native.pi(end-1) - self.native.pi(lo-1))
        with self.assertRaisesRegex(ValueError, "slab"):
            self.native.omitted_block(c, lo, end, b"")
        with self.assertRaisesRegex(ValueError, "slab"):
            self.native.omitted_block(replace(c, T=end-2), lo, end, prefix)
        with self.assertRaisesRegex(ValueError, "partial"):
            self.native.omitted_block(c, lo, end, prefix[:-1])

    def test_physical_twist_against_gp(self):
        # GP supplies all coefficients of the actual model independently.
        # Restore only prime entries. The twist has a zero at 101 and a
        # nonzero ramified factor at 37. Cross width changes at 2^16,
        # 3*2^15 and 2^17 and end partway through a bin.
        bound = 131119
        with tempfile.TemporaryDirectory() as tmp:
            models, bad, _ = fixtures(Path(tmp))
            base, twist = (replace(c, P=bound, T=bound) for c in curves_from(models, bad))
        original = gp_check(base, bound)[0]
        expected = gp_check(twist, bound)[0]
        labels = primes(bound)
        source = array("i", (original[p-1] for p in labels)).tobytes()
        target = array("i", (expected[p-1] for p in labels)).tobytes()
        with closing(Table(self.native, base, "packed")) as donor:
            donor.insert(2, bound+1, source)
            for layout in ALL:
                table = (Table(self.native, twist, "packed", source=donor) if layout == "view"
                         else Table(self.native, twist, layout))
                with closing(table):
                    table.insert(2, bound+1, target)
                    for lo, end in ((1, 2), (2, 4), (1, 10204), (65517, bound+1)):
                        values = array("q", expected[lo-1:end-1])
                        for degree in STRIDE:
                            with self.subTest(layout=layout, lo=lo, end=end, degree=degree):
                                self.compare(table, lo, end, degree,
                                             reference_moments(values, lo, degree))

    def test_variable_width_and_wide_signed_carries(self):
        # The short high window uses direct stripping on multiple tiles.
        # Longer ones use a rolling sieve. Check non-divisors of 32768,
        # saturation at 2^30, a clipped last bin, and the upper endpoint.
        ranges = [(123456789, 123456789+196633), ((1 << 30)-42, (1 << 30)+183222),
                  (41226470354-65537, 41226470354), (LIMIT-131077, LIMIT)]
        cases = []
        with synthetic(self.native, "dense") as control:
            for lo, end in ranges:
                values = array("q", control.coefficients(lo, end))
                for i in (0, 1, 32766, 32767, 32768, len(values)-2, len(values)-1):
                    self.assertEqual(values[i], oracle(lo+i, BOUND, BAD))
                for degree, stride in STRIDE.items():
                    expected = reference_moments(values, lo, degree)
                    if end == LIMIT:
                        word = 16 if degree == 3 else 24
                        top = [int.from_bytes(expected[k+stride-8-word:k+stride-8],
                                              "little", signed=True)
                               for k in range(0, len(expected), stride)]
                        self.assertGreater(max(map(abs, top)), 1 << (8*(word-8)))
                    cases.append((lo, end, degree, expected))
        for layout in ALL:
            with synthetic(self.native, layout) as table:
                for lo, end, degree, expected in cases:
                    with self.subTest(layout=layout, lo=lo, end=end, degree=degree):
                        self.compare(table, lo, end, degree, expected)

    def test_packed_streams_across_blocks_and_clipped_prefixes(self):
        bound = (1 << 20) + 113
        # The separate path looks up each residual independently. Force
        # repeated small block changes, zero terms, and clipped endpoints
        # on either side of the cursor sizing thresholds.
        for span in (499, 32768, 65537):
            with closing(fill(self.native, "packed", bound, BAD, span=span)) as table:
                for lo, length in ((31, 32767), (51, 32768), (4, 900019),
                                   (751003, 615001), (16319774, 401289),
                                   ((1 << 31) - 252139, 500800),
                                   (LIMIT - 500063, 500063)):
                    for degree in STRIDE:
                        with self.subTest(span=span, lo=lo, degree=degree):
                            self.assertEqual(table.fused(lo, lo+length, degree),
                                             separate(table, lo, lo+length, degree))

    def test_stream_stops_at_missing_block(self):
        # A long call reaches the cursor path. The k=1 stream changes
        # blocks after many ranks and must check membership again.
        with closing(fill(self.native, "packed", 65537, BAD, 8192, 16386)) as table:
            with self.assertRaisesRegex(ValueError, "missing packed block"):
                table.fused(1, 65538, 3)

    def test_capacity_and_rejections(self):
        for layout in ALL:
            with synthetic(self.native, layout) as table, self.subTest(layout=layout):
                if layout == "dense":
                    call = self.native.fused
                    args = (table.addr, table.length, table.curve.P)
                else:
                    call = getattr(self.native, layout + "_fused")
                    args = (table.handle,)
                for degree, stride in STRIDE.items():
                    # Unaligned destination. Insufficient space for the final
                    # bin must fail before writing into it or the guard.
                    lo, end = LIMIT-32769, LIMIT
                    size = 2*stride
                    guard = b"\x5a" * (size+2)
                    buf = ct.create_string_buffer(guard, len(guard))
                    out = ct.byref(buf, 1)
                    with self.assertRaisesRegex(ValueError, "moment result too small"):
                        call(*args, lo, end, degree, out, size-1)
                    self.assertEqual(buf.raw[1+stride:], guard[1+stride:])
                    self.assertEqual(call(*args, lo, end, degree, out, size), 2)
                    self.assertEqual(buf.raw, guard[:1] + separate(table, lo, end, degree) + guard[-1:])
                with self.assertRaisesRegex(ValueError, "unsupported moment degree"):
                    call(*args, 1, 2, 4, out, size)
                for lo, end in ((0, 1), (7, 7), (LIMIT, LIMIT+1), (1, (1 << 24)+2)):
                    with self.assertRaisesRegex(ValueError, "invalid block range"):
                        call(*args, lo, end, 3, out, size)
        for layout in LAYOUTS:
            with closing(fill(self.native, layout, 65537, BAD, 8192, 8194)) as table:
                with self.assertRaisesRegex(ValueError, "missing"):
                    table.fused(5*10007, 5*10007+1, 3)
                with self.assertRaisesRegex(ValueError, "incomplete cofactor"):
                    table.fused(LIMIT-1, LIMIT, 3)
        fake = (ct.c_int32*2)((1 << 20)+5, 1 << 20)
        with self.assertRaisesRegex(ValueError, "short coefficient"):
            self.native.fused(fake, 1, 3, 2, 3, 3, out, size)
        with self.assertRaisesRegex(ValueError, "exceeded divisor"):
            self.native.fused(fake, 2, 3, 2, 3, 3, out, size)


def measure(lib, layout, degree, rounds):
    width = 1 << 20
    with synthetic(Native(lib, "scalar"), layout, 1 << 24) as table:
        for lo, end in [(1, 2049), (8388627, 8388627+width),
                        (41226470354-width, 41226470354), (LIMIT-width, LIMIT)]:
            expected = separate(table, lo, end, degree)
            if table.fused(lo, end, degree) != expected:
                raise ValueError("warmup mismatch")
            pair = [("separate", separate), ("fused", Table.fused)]
            ns = {key: [] for key, _ in pair}
            for trial in range(rounds):
                for method, call in pair[::(-1 if trial % 2 else 1)]:
                    start = time.perf_counter_ns()
                    result = call(table, lo, end, degree)
                    ns[method].append(time.perf_counter_ns()-start)
                    if result != expected:
                        raise ValueError("moment mismatch in paired timings")
                    del result
            medians = {k: statistics.median(v)/(end-lo) for k, v in ns.items()}
            print(json.dumps(dict(layout=layout, degree=degree, lo=lo, end=end,
                                  sha256=hash_bytes(expected), ns=ns, medianNsPerTerm=medians,
                                  speedup=medians["separate"]/medians["fused"])), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lib", type=Path, required=True, help="Staging-built libeight.so")
    parser.add_argument("--measure", action="store_true", help="Paired timings after warmup")
    parser.add_argument("--layout", choices=ALL, default="packed", help="Layout for --measure")
    parser.add_argument("--degree", type=int, choices=STRIDE, default=3, help="Degree for --measure")
    parser.add_argument("--rounds", type=int, default=6, help="Timed pairs per shape for --measure")
    args, remaining = parser.parse_known_args()
    LIBRARY = args.lib.resolve(strict=True)
    if args.measure:
        if remaining or args.rounds < 1:
            parser.error("measurement needs a positive round count and no test selectors")
        measure(LIBRARY, args.layout, args.degree, args.rounds)
    else:
        unittest.main(argv=[sys.argv[0], *remaining])
