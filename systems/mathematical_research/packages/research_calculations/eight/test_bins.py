"""Staging regression against the original one-bin-at-a-time replay and audit."""
from bisect import bisect_right
from random import Random
import unittest

from native import LIMIT, bin_count, bin_runs, bins, block_bins, last_complete


def original_blocks(lo, end, term_span):
    start, count = lo, 0
    for _, stop in bins(lo, end):
        count += 1
        if stop-start >= term_span or count >= 2048 or stop == end:
            yield start, stop, count
            start, count = stop, 0


class BinTests(unittest.TestCase):
    def compare(self, lo, end, spans):
        original = list(bins(lo, end))
        self.assertEqual(bin_count(lo, end), len(original))
        expanded = []
        previous = None
        for start, stop, w, n in bin_runs(lo, end):
            self.assertGreater(w, 0)
            self.assertGreater(n, 0)
            self.assertNotEqual(w, previous)
            self.assertEqual(stop-start, w*n)
            expanded.extend((x, x+w) for x in range(start, stop, w))
            previous = w
        self.assertEqual(expanded, original)
        for span in spans:
            self.assertEqual(list(block_bins(lo, end, span)),
                             list(original_blocks(lo, end, span)))

        stops = [lo, *(s for _, s in original)]
        for position in [lo, (lo+end)//2, end, stops[len(stops)//2], stops[-2] if original else lo]:
            for cutoff in (position-1, position, position+1):
                valid = bisect_right(stops, cutoff)
                self.assertEqual(last_complete(lo, end, cutoff), stops[max(0, valid-1)])

    def test_low_terms_and_first_transitions(self):
        self.assertEqual(list(bin_runs(1, 98305)),
                         [(1, 65536, 1, 65535), (65536, 98304, 2, 16384),
                          (98304, 98305, 1, 1)])
        for lo, end in [(1, 1), (3, 1), (1, 2), (1, 32768), (1, 65536),
                        (1, 98305), (65533, 65537), (98301, 98308)]:
            with self.subTest(lo=lo, end=end):
                self.compare(lo, end, (127, 2048, 2049, 65537))

    def test_straddling_and_clipping(self):
        # Width two at 98303 crosses the threshold at 98304. The next
        # nominal width is three but only two positions remain.
        self.assertEqual(list(bin_runs(98303, 98307)), [(98303, 98307, 2, 2)])
        self.assertEqual(last_complete(98303, 98307, 98304), 98303)
        self.assertEqual(last_complete(98303, 98307, 98306), 98305)
        self.assertEqual(last_complete(98303, 98307, 98307), 98307)
        for w in (1, 2, 3, 7, 16, 255, 1023, 16384, 32766, 32767):
            boundary = (w+1)*32768
            for start in (boundary-w, boundary-1, boundary):
                for clip in (1, w, w+1, 2*w+1):
                    self.compare(start, boundary+clip, (1, w, w+1, 2048))

    def test_pilot_and_high_ranges(self):
        high = 1 << 30
        self.assertEqual(list(bin_runs(high, LIMIT)), [(high, LIMIT, 32768, (LIMIT-high)//32768)])
        for lo, end in [(high-3*32768-15, high+3*32768+13),
                        (high+1, high+11), (high+31, high+(1 << 27)+95),
                        (41226470354-700001, 41226470354),
                        (LIMIT-(1 << 24)-9, LIMIT)]:
            self.compare(lo, end, (32767, 32768, 32769, 1 << 20, (1 << 24)-32768, 1 << 28))
        # Count against the actual pilot size. Check every block of a
        # complete sweep including the saturated-width region, streaming
        # the original schedule so the test never stores millions of bins.
        end = 16777216+1
        self.assertEqual(bin_count(1, end), sum(1 for _ in bins(1, end)))
        span = (1 << 24)-32768
        expected = original_blocks(1, LIMIT, span)
        actual = block_bins(1, LIMIT, span)
        records = 0
        for old, new in zip(expected, actual, strict=True):
            self.assertEqual(new, old)
            records += old[2]
        self.assertEqual(bin_count(1, LIMIT), records)

    def test_mixed_spans_and_audit_prefix(self):
        random = Random(32768)
        for _ in range(150):
            w = random.randrange(2, 32769)
            start = w*32768 - random.randrange(1, 32768)
            end = start + random.randrange(1, 1 << 20)
            self.compare(start, end, (random.randrange(1, 1 << 18), 1 << 20))
        # The audit often stops at the first prefix of a much larger
        # target, where clipping the original end to the prefix is wrong.
        for cutoff in (1, 65535, 65536, 65537, 98303, 98304, 98305, 98307, 262144):
            old = 1
            for _, stop in bins(1, LIMIT):
                if stop > cutoff:
                    break
                old = stop
            self.assertEqual(last_complete(1, LIMIT, cutoff), old)


if __name__ == "__main__":
    unittest.main()
