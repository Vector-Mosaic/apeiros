"""Staging checks for prime trace checkpoint bytes and packed 21-bit tables."""
from __future__ import annotations

import argparse
from array import array
from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import ctypes as ct
from dataclasses import replace
from math import gcd, isqrt
import os
from pathlib import Path
from random import Random
import sys
import tempfile
import unittest

from controls import fixtures
from footprint import index_shape
from native import LIMIT, Native, Table, curves_from, gp_check, ptr
from replay import cut
from test_coefficients import primes


HERE = Path(__file__).resolve().parent
LIBRARY = Path(os.environ.get("RH_EIGHT_LIB", HERE / "libeight.so")).resolve()
FRONTIER = 41226470353


def high_primes(lo, end):
    """Independent segmented enumeration in a high interval."""
    marks = bytearray(end-lo)
    for p in primes(isqrt(end-1)):
        offset = (-lo) % p
        if offset < len(marks):
            marks[offset::p] = b"\1" * (1 + (len(marks)-1-offset)//p)
    return [lo+i for i, marked in enumerate(marks) if not marked]


def gp_blocks(coeffs, bound, span):
    labels = primes(bound)
    for lo, end in cut(2, bound+1, span):
        first, stop = bisect_left(labels, lo), bisect_left(labels, end)
        yield lo, end, array("i", (coeffs[p-1] for p in labels[first:stop])).tobytes()


class Checkpoints(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = Native(LIBRARY, "scalar")

    @staticmethod
    def oracle(values, bits):
        # One arbitrary-precision base-2^bits integer. Python's remainder
        # supplies the signed digits independently of the native masks.
        base = 1 << bits
        word = 0
        for value in reversed(values):
            word = word*base + value % base
        return word.to_bytes((len(values)*bits+7)//8, "little")

    def test_bytes_and_signed_round_trip(self):
        rng = Random(31209)
        ends = {3, FRONTIER+1, LIMIT}
        for j in range(1, 18):
            ends.update((4**j, 4**j+1))
        widths = set()
        for end in sorted(ends):
            bound = isqrt(4*(end-1))
            bits = bound.bit_length()+1
            widths.add(bits)
            values = [-bound, bound, -1, 1, 0] + [rng.randint(-bound, bound) for _ in range(252)]
            for count in (*range(17), 31, 257):
                with self.subTest(end=end, count=count, bits=bits):
                    src = array("i", values[:count])
                    expected = self.oracle(src, bits)
                    size = len(expected)
                    target = bytearray(b"\xa5"*(size+2))
                    written = self.native.pack_traces(ptr(src) if count else None, count, end,
                                                      ptr(target)+1, size)
                    self.assertEqual(written, count)
                    self.assertEqual(target, b"\xa5"+expected+b"\xa5")
                    guard = 0x45678901
                    back = array("i", [guard])*(count+2)
                    read = self.native.unpack_traces(expected, size, end, ptr(back)+4, count)
                    self.assertEqual(read, count)
                    self.assertEqual(back.tolist(), [guard, *src, guard])
        self.assertEqual(widths, set(range(3, 21)))
        self.assertEqual(self.native.pack_traces(None, 0, 5, None, 0), 0)
        self.assertEqual(self.native.unpack_traces(None, 0, 5, None, 0), 0)

    def test_invalid_words_and_padding(self):
        target = array("i", [0])*8
        for end in (3, 5, 17, 131072, (1 << 34)+1, FRONTIER+1, LIMIT):
            bound = isqrt(4*(end-1))
            bits = bound.bit_length()+1
            for count in range(1, 9):
                valid = self.oracle([-bound]*count, bits)
                tail = count*bits % 8
                if tail:
                    for bit in range(tail, 8):
                        broken = valid[:-1] + bytes([valid[-1] | (1 << bit)])
                        with self.assertRaisesRegex(ValueError, "padding"):
                            self.native.unpack_traces(broken, len(broken), end, ptr(target), count)
            for invalid in (-bound-1, bound+1, -(1 << 31), (1 << 31)-1):
                for values in ([0, invalid, -1], [1, 0, invalid]):
                    src = array("i", values)
                    data = self.oracle(src, bits)
                    with self.assertRaisesRegex(ValueError, "Hasse"):
                        self.native.pack_traces(ptr(src), 3, end, ptr(target), len(data))
                    if abs(invalid) == bound+1:
                        with self.assertRaisesRegex(ValueError, "Hasse"):
                            self.native.unpack_traces(data, len(data), end, ptr(target), 3)

    def test_reject_malformed_shapes_and_buffers(self):
        traces = array("i", [0])*4
        raw = bytearray(16)

        def reject(count, end, size, reason, source=ptr(traces), payload=ptr(raw)):
            with self.assertRaisesRegex(ValueError, reason):
                self.native.pack_traces(source, count, end, payload, size)
            with self.assertRaisesRegex(ValueError, reason):
                self.native.unpack_traces(payload, size, end, source, count)

        for end in (0, 1, 2, LIMIT+1, (1 << 64)-1):
            reject(0, end, 0, "shape")
        # A legal count at the exact span limit reaches pointer checks.
        # Oversized counts fail first, without allocating large buffers.
        reject(1 << 24, LIMIT, 5 << 23, "buffers", None, None)
        reject((1 << 24)+1, LIMIT, (5 << 23)+3, "shape", None, None)
        reject((1 << 64)-1, LIMIT, 0, "shape", None, None)
        for size in (0, 4, 6, (1 << 64)-1):
            reject(2, LIMIT, size, "length")
        reject(0, LIMIT, 1, "length")
        reject(2, LIMIT, 5, "buffers", source=None)
        reject(2, LIMIT, 5, "buffers", payload=None)
        reject(2, LIMIT, 5, "buffers", source=ptr(traces)+1)
        reject(2, LIMIT, 5, "buffers", payload=ptr(traces)+4)
        reject(2, LIMIT, 5, "buffers", source=ptr(raw)+4)


class Packed(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = Native(LIBRARY, "auto")
        with tempfile.TemporaryDirectory() as tmp:
            models, bad, _ = fixtures(Path(tmp))
            base, twist = curves_from(models, bad)
            cls.base = replace(base, P=65537, T=65537)
            cls.curve = replace(twist, P=65537, T=65537)
        # Every prime trace and coefficient below comes from GP on the
        # minimal physical model, independent of the native Hasse route.
        cls.gp = gp_check(cls.curve, cls.curve.P)[0]
        cls.original = gp_check(cls.base, cls.base.P)[0]

    def test_view_both_twist_directions_clipping_and_lifetime(self):
        self.assertTrue(self.native.view)
        # At 101 the first direction adds an additive local factor.
        # Reversing it must recover the ordinary trace and its square.
        for donor, target, src, dst in [(self.base, self.curve, self.original, self.gp),
                                        (self.curve, self.base, self.gp, self.original)]:
            for span, frontier, clipped in [(1, 521, 509), (2311, 65537, 65003)]:
                donor_curve = replace(donor, P=frontier, T=frontier)
                goal = replace(target, P=clipped, T=clipped)
                with self.subTest(donor=donor.d, span=span), closing(
                        Table(self.native, donor_curve, "packed", span)) as source:
                    for block in reversed(list(gp_blocks(src, frontier, span))):
                        source.insert(*block)
                    with closing(Table(self.native, goal, "packed", span, source=source)) as table:
                        self.assertIs(table.source, source)
                        self.assertEqual(source.views, 1)
                        with self.assertRaisesRegex(ValueError, "still in use"):
                            source.close()
                        with self.assertRaisesRegex(ValueError, "incompatible packed source"):
                            Table(self.native, goal, "packed", span, source=table)
                        blocks = list(gp_blocks(dst, clipped, span))
                        for block in reversed(blocks):
                            self.assertEqual(table.insert(*block), len(block[2])//4)
                        self.assertEqual(table.coefficients(1, clipped+1),
                                         array("q", dst[:clipped]).tobytes())
                        for i in (0, 2, -1):  # includes an empty slice at span one
                            with self.assertRaisesRegex(ValueError, "duplicate packed view"):
                                table.insert(*blocks[i])
                    self.assertEqual(source.views, 0)
                    self.assertEqual(source.coefficients(1, frontier+1), array("q", src[:frontier]).tobytes())

    def test_view_exception_filter_collisions(self):
        # Several exceptions have equal ranks modulo 64. The ordinary
        # prime at rank 256 collides with all of them too.
        bound = 4096
        labels = primes(bound)
        special = {2, 3, 5, 7, labels[64], labels[128], labels[192]}
        old = {2: -1, 5: 0, labels[64]: 0, labels[128]: 1}
        new = {3: 1, 7: -1, labels[128]: -1, labels[192]: 0}
        donor = replace(self.curve, P=bound, T=bound**2, bad=tuple(sorted(old.items())))
        goal = replace(donor, bad=tuple(sorted(new.items())))
        raw = array("i", (old.get(p, 0 if i%13 == 0 else isqrt(4*p)) for i, p in enumerate(labels)))
        wanted = array("i", (new.get(p, 2 if p in special else (-v if i%3 else v))
                             for i, (p, v) in enumerate(zip(labels, raw, strict=True))))
        with closing(Table(self.native, donor, "packed", bound)) as source:
            source.insert(2, bound+1, raw.tobytes())
            with closing(Table(self.native, goal, "packed", bound, source=source)) as table:
                table.insert(2, bound+1, wanted.tobytes())
                values = array("q", table.coefficients(1, bound+1))
                self.assertEqual(array("i", (values[p-1] for p in labels)), wanted)
                for p in special:
                    square = array("q", table.coefficients(p*p, p*p+1))[0]
                    self.assertEqual(square, wanted[labels.index(p)]**2 - (0 if p in new else p))

    def test_view_failed_installs_are_atomic(self):
        donor = replace(self.base, P=523, T=523)
        target = replace(self.curve, P=257, T=257)
        span = 128
        with closing(Table(self.native, donor, "packed", span)) as source:
            lo, end, good = next(gp_blocks(self.gp, target.P, span))
            with closing(Table(self.native, target, "packed", span, source=source)) as missing:
                with self.assertRaisesRegex(ValueError, "missing packed source"):
                    missing.insert(lo, end, good)
            for block in gp_blocks(self.original, donor.P, span):
                source.insert(*block)
            with closing(Table(self.native, target, "packed", span, source=source)) as t:
                for damaged in (good[:-4], good+b"\0"*4, good[:-1]):
                    with self.assertRaises(ValueError):
                        t.insert(lo, end, damaged)
                with self.assertRaisesRegex(ValueError, "unaligned"):
                    t.insert(lo, end-1, good)
                for p, value, reason in [(2, 3, "Hasse"), (101, -2, "Euler"),
                                         (127, int(self.gp[126] == 0), "trace magnitude")]:
                    changed = array("i", good)
                    changed[primes(129).index(p)] = value
                    with self.assertRaisesRegex(ValueError, reason):
                        t.insert(lo, end, changed.tobytes())
                with self.assertRaisesRegex(ValueError, "missing packed view block"):
                    t.coefficients(2, 3)
                with ThreadPoolExecutor(max_workers=2) as pool:
                    jobs = [pool.submit(t.insert, lo, end, good) for _ in range(2)]
                    errors = [job.exception() for job in jobs if job.exception()]
                    self.assertEqual(len(errors), 1)
                    self.assertRegex(str(errors[0]), "duplicate packed view")
                self.assertEqual(t.coefficients(1, 130), array("q", self.gp[:129]).tobytes())
                with self.assertRaisesRegex(ValueError, "missing packed view block"):
                    t.coefficients(137, 138)

    def test_view_native_shape_and_exception_contract(self):
        donor = replace(self.base, P=257, T=257)
        with closing(Table(self.native, donor, "packed", 256)) as source:
            source.insert(*next(gp_blocks(self.original, donor.P, 256)))
            handle = ct.c_void_p()
            for p, span, keys in [(258, 256, [2, 3]), (257, 128, [2, 3]), (257, 256, [3]),
                                  (257, 256, [2, 3, 3]), (257, 256, [2, 3, 101, 37])]:
                special = array("Q", keys)
                with self.assertRaises(ValueError):
                    self.native.view_create(source.handle, p, span, ptr(special), len(keys), ct.byref(handle))
                self.assertFalse(handle)
            # Undeclared source or target ramification cannot be encoded
            # as an ordinary sign bit, even if the trace happens to be 0.
            lo, end, raw = next(gp_blocks(self.gp, donor.P, 256))
            for keys in ([2, 3, 101], [2, 3, 37]):
                special = array("Q", keys)
                self.native.view_create(source.handle, donor.P, 256, ptr(special), len(keys), ct.byref(handle))
                try:
                    bad = array("Q", [37, 101])
                    with self.assertRaisesRegex(ValueError, "undeclared packed view"):
                        self.native.view_install(handle, raw, len(raw)//4, ptr(bad), len(bad), lo, end)
                finally:
                    self.native.view_drop(handle)

    def test_reverse_restore_and_random_windows(self):
        self.assertTrue(self.native.packed)
        for bound, spans in [(523, [1, 2, 3, 7, 11, 13, 31, 63, 64, 65, 127]),
                             (65537, [1229, 2309, 2310, 2311, 8192, 65535, 65536])]:
            c = replace(self.curve, P=bound, T=bound)
            labels = primes(bound)
            expected = array("q", self.gp[:bound])
            for span in spans:
                with self.subTest(bound=bound, span=span), closing(Table(self.native, c, "packed", span)) as t:
                    for lo, end in reversed(list(cut(2, bound+1, span))):
                        first, stop = bisect_left(labels, lo), bisect_left(labels, end)
                        block = array("i", (self.gp[p-1] for p in labels[first:stop])).tobytes()
                        self.assertEqual(t.insert(lo, end, block), stop-first)
                    self.assertEqual(t.coefficients(1, bound+1), expected.tobytes())
                    for p in Random(span).sample(labels, 20):
                        stop = min(p+13, bound+1)
                        self.assertEqual(t.coefficients(p, stop), expected[p-1:stop-1].tobytes())

    def test_wheel_primes_bad_and_large_group_rank(self):
        # Synthetic local factors exercise all special slots and packed
        # positions at Hasse extrema. These are data-structure controls.
        bad = {2: -1, 3: 1, 5: 0, 7: -1, 11: 1, 13: 0, 4093: 1, 65537: -1}
        bound = 1 << 20
        c = replace(self.curve, P=bound, T=LIMIT-1, bad=tuple(sorted(bad.items())))
        labels = primes(bound)
        self.assertGreater(len(labels), 65536)
        src = array("i", (bad.get(p, isqrt(4*p) * (1 if i%2 else -1))
                          for i, p in enumerate(labels)))
        with closing(Table(self.native, c, "packed", bound)) as t:
            self.assertEqual(t.insert(2, bound+1, src.tobytes()), len(labels))
            values = array("q", t.coefficients(1, bound+1))
            self.assertEqual(array("i", (values[p-1] for p in labels)), src)
            for p, ap in bad.items():
                n, value = p, ap
                while n < LIMIT:
                    got = array("q", t.coefficients(n, n+1))[0]
                    self.assertEqual(got, value, f"n={n}")
                    n *= p
                    value *= ap

    def test_high_extrema_and_missing_intermediate_blocks(self):
        span = 1 << 18
        small = primes(span+1)
        low = array("i", (0 if p in (37, 101) else 1 for p in small)).tobytes()
        for bound in (FRONTIER, LIMIT-1):
            c = replace(self.curve, P=bound, T=bound)
            lo = 2 + (bound-2)//span * span
            labels = high_primes(lo, bound+1)
            signed = array("i", ((-1 if i%2 else 1)*isqrt(4*p) for i, p in enumerate(labels)))
            if bound == LIMIT-1:
                self.assertEqual((min(signed), max(signed)), (-524287, 524287))
            with self.subTest(bound=bound), closing(Table(self.native, c, "packed", span)) as t:
                self.assertEqual(t.insert(lo, bound+1, signed.tobytes()), len(labels))
                with self.assertRaisesRegex(ValueError, "missing packed block"):
                    t.coefficients(labels[-1], labels[-1]+1)
                t.insert(2, span+2, low)
                for i in [0, 1, 2, -3, -2, -1, *Random(bound).sample(range(len(labels)), 30)]:
                    self.assertEqual(array("q", t.coefficients(labels[i], labels[i]+1))[0], signed[i])
                with self.assertRaisesRegex(ValueError, "missing packed block"):
                    t.coefficients(524287, 524288)  # 2^19-1 is prime

    def test_reject_partial_corrupt_and_duplicate_installs(self):
        c = replace(self.curve, P=257, T=1024)
        raw = array("i", (self.gp[p-1] for p in primes(129)))
        good = raw.tobytes()
        with closing(Table(self.native, c, "packed", 128)) as t:
            for lo, end in [(3, 131), (2, 129), (130, 257)]:
                with self.assertRaisesRegex(ValueError, "unaligned"):
                    t.insert(lo, end, good)
            for damaged in (good[:-1], good[:-4], good+b"\0"*4, b""):
                with self.assertRaises(ValueError):
                    t.insert(2, 130, damaged)
            for p, value, reason in [(2, 3, "Hasse"), (101, 2, "Euler"), (127, -2**31, "Hasse")]:
                changed = raw[:]
                changed[primes(129).index(p)] = value
                with self.assertRaisesRegex(ValueError, reason):
                    t.insert(2, 130, changed.tobytes())
            with self.assertRaisesRegex(ValueError, "missing packed block"):
                t.coefficients(2, 3)
            with ThreadPoolExecutor(max_workers=2) as pool:
                jobs = [pool.submit(t.insert, 2, 130, good) for _ in range(2)]
                errors = [job.exception() for job in jobs if job.exception()]
                self.assertEqual(len(errors), 1)
                self.assertRegex(str(errors[0]), "duplicate packed block")
            self.assertEqual(t.coefficients(1, 130), array("q", self.gp[:129]).tobytes())
        with closing(Table(self.native, c, "packed", 1)) as t:
            # One empty block excludes all residues, one is a composite
            # coprime to 2310. Both must retain installation state.
            for p in (4, 169):
                self.assertEqual(t.insert(p, p+1, b""), 0)
                with self.assertRaisesRegex(ValueError, "duplicate"):
                    t.insert(p, p+1, b"")

    def test_omitted_primes_and_shape_estimate(self):
        bound, maximum = 257, 16384
        c = replace(self.curve, P=bound, T=maximum)
        raw = array("i", (self.gp[p-1] for p in primes(bound)))
        with closing(Table(self.native, c, "packed", 256)) as t:
            t.insert(2, bound+1, raw.tobytes())
            expected = array("q", self.gp[:maximum])
            for p in primes(maximum):
                if p > bound:
                    for n in range(p, maximum+1, p):
                        expected[n-1] = 0
            self.assertEqual(t.coefficients(1, maximum+1), expected.tobytes())

        for p in (3, 13, 2310, 2311, 65537):
            labels = primes(p)
            for span in (1, 127, 1231, 2310, 1 << 18):
                requested = 0
                for lo, end in cut(2, p+1, span):
                    candidates = sum(i in (2,3,5,7,11) or gcd(i,2310) == 1 for i in range(lo, end))
                    n = bisect_left(labels, end) - bisect_left(labels, lo)
                    requested += 24 + 40*max(1, (candidates+255)//256) + 8*((n+2)//3)
                self.assertGreaterEqual(index_shape(p, span)["packedBytesUpper"], requested)
        shape = index_shape(FRONTIER, 1 << 18)
        self.assertLess(2*shape["packedBytesUpper"], 14 << 30)
        self.assertLess(shape["packedBytesUpper"], shape["sparseBytesUpper"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lib", default=LIBRARY, type=Path)
    selected, remaining = parser.parse_known_args()
    LIBRARY = selected.lib.resolve(strict=True)
    unittest.main(argv=[sys.argv[0], *remaining])
