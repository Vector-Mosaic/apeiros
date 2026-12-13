"""Staging controls and paired timings for direct signed moment reduction."""
from __future__ import annotations

import argparse
from array import array
from contextlib import closing
import ctypes as ct
import json
from pathlib import Path
from random import Random
import statistics
import sys
import time
import unittest

from controls import reference_moments
from native import LIMIT, STRIDE, Native, hash_bytes


LIBRARY: Path


class Moments(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = Native(LIBRARY, "auto")

    def exact(self, lo, values, degree):
        expected = reference_moments(values, lo, degree)
        result = self.native.moment_bytes(values.tobytes(), lo, lo+len(values), degree)
        self.assertEqual(result, expected)
        return result

    def test_upper_limits_and_cancellation(self):
        lo = LIMIT-32768
        for sign in (1, -1, 0):
            values = array("q", (2*n*sign for n in range(lo, LIMIT)))
            for degree, stride in STRIDE.items():
                with self.subTest(sign=sign, degree=degree):
                    row = self.exact(lo, values, degree)
                    word = (stride-8)//(degree+1)
                    top = int.from_bytes(row[-word-8:-8], "little", signed=True)
                    if sign:
                        self.assertGreater(sign*top, 1 << (94 if degree == 3 else 168))
                    else:
                        self.assertFalse(any(row))
        # Keep ordinary mass, with near-cancellation between lanes and
        # between translated pieces. Include both positive and negative ties.
        for period in (1, 8, 128, 512, 16384):
            values = array("q", ((-1 if n//period % 2 else 1)*2*n for n in range(lo, LIMIT)))
            for degree in STRIDE:
                with self.subTest(period=period, degree=degree):
                    self.exact(lo, values, degree)

    def test_every_vector_prefix_and_tail(self):
        # A full first piece forces translation of the partial final piece.
        # Visit every possible number of eight-lane groups and scalar tails.
        rng = Random(32768128)
        lo = LIMIT-1031
        source = array("q", (rng.randint(-2*n, 2*n) for n in range(lo, LIMIT)))
        for degree, chunk in ((3, 128), (8, 512)):
            for end in range(chunk, 2*chunk+8):
                with self.subTest(degree=degree, size=end):
                    self.exact(lo, source[:end], degree)

    def test_bin_transitions_and_guards(self):
        for width in (1, 7, 127, 511, 32767):
            lo = ((width+1) << 15)-3
            count = 2*width+17
            values = array("q", (n*(n%5-2) for n in range(lo, lo+count)))
            # 8-byte alignment suffices for input. Deliberately offset
            # both streams from vector alignment, and guard the last byte.
            data = (ct.c_int64*(count+1))(0, *values)
            for degree, stride in STRIDE.items():
                with self.subTest(width=width, degree=degree):
                    expected = reference_moments(values, lo, degree)
                    size = len(expected)
                    result = ct.create_string_buffer(b"\x5a"*(size+2), size+2)
                    args = ct.byref(data, 8), lo, lo+count, degree, ct.byref(result, 1)
                    with self.assertRaisesRegex(ValueError, "moment result too small"):
                        self.native.moments(*args, size-1)
                    self.assertEqual(result.raw[-1-stride:], b"\x5a"*(stride+1))
                    self.assertEqual(self.native.moments(*args, size), size//stride)
                    self.assertEqual(result.raw, b"\x5a"+expected+b"\x5a")

    def test_out_of_range_in_any_lane_or_tail(self):
        lo = LIMIT-1031
        values = array("q", [0])*1031
        for degree in STRIDE:
            for i in (*range(8), 127, 128, 255, 510, 511, 512, 519, 520, 1023, 1024, 1030):
                bound = 2*(lo+i)
                for a in (bound+1, -bound-1, -(1 << 63), (1 << 63)-1):
                    with self.subTest(degree=degree, i=i, a=a):
                        values[i] = a
                        with self.assertRaisesRegex(ValueError, "invalid signed coefficient"):
                            self.native.moment_bytes(values.tobytes(), lo, LIMIT, degree)
                values[i] = 0


def measure(candidate: Path, baseline: Path | None, rounds: int):
    from test_coefficients import BAD, fill
    libraries = {"candidate": Native(candidate, "auto")}
    if baseline:
        libraries = {"baseline": Native(baseline, "auto"), **libraries}
    pair = tuple(libraries.items())
    width = 1 << 20
    # Reuse one signed coefficient stream per shape. Exclude generation,
    # independent arbitrary-precision arithmetic, and comparison from timing.
    with closing(fill(libraries["candidate"], "dense", (1 << 18)-1, BAD)) as table:
        for lo, end in [(1, 2049), ((1 << 24)-57, (1 << 24)-57+width),
                        (41226470354-width, 41226470354)]:
            data = table.coefficients(lo, end)
            for degree in STRIDE:
                expected = reference_moments(array("q", data), lo, degree)
                for label, native in pair:
                    if native.moment_bytes(data, lo, end, degree) != expected:
                        raise ValueError(f"{label} mismatch against independent arithmetic")
                ns = {k: [] for k in libraries}
                for trial in range(rounds):
                    for label, native in pair[::(-1 if trial%2 else 1)]:
                        start = time.perf_counter_ns()
                        result = native.moment_bytes(data, lo, end, degree)
                        ns[label].append(time.perf_counter_ns()-start)
                        if result != expected:
                            raise ValueError(f"{label} mismatch during measurement")
                        del result
                medians = {k: statistics.median(v)/(end-lo) for k, v in ns.items()}
                print(json.dumps(dict(degree=degree, lo=lo, end=end, sha256=hash_bytes(expected),
                                      ns=ns, medianNsPerTerm=medians,
                                      speedup=medians["baseline"]/medians["candidate"]
                                      if baseline else None)), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lib", type=Path, required=True, help="Staging-built libeight.so")
    parser.add_argument("--measure", action="store_true", help="Time both degrees after warmup")
    parser.add_argument("--baseline", type=Path, help="Previous libeight.so to pair with --lib")
    parser.add_argument("--rounds", type=int, default=6, help="Timed pairs per shape")
    args, remaining = parser.parse_known_args()
    LIBRARY = args.lib.resolve(strict=True)
    if args.measure:
        if remaining or args.rounds < 1:
            parser.error("measurement needs a positive round count and no test selectors")
        measure(LIBRARY, args.baseline, args.rounds)
    else:
        if args.baseline:
            parser.error("--baseline requires --measure")
        unittest.main(argv=[sys.argv[0], *remaining])
