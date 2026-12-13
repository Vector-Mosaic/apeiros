"""Small complete controls for the arithmetic C++ examples. Uses Python only."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from fractions import Fraction
from itertools import repeat
from math import isqrt
import os


def primes(first, end):
    """Trial division, including both interval boundaries in the domain check."""
    if not 0 <= first <= end <= 2**32:
        raise ValueError("bad prime interval")
    for p in range(max(first, 2), end):
        if all(p % i for i in range(2, isqrt(p) + 1)):
            yield p


def character_sum(p, coefficients):
    # Euler's criterion. No native residue table or polynomial recurrence.
    total = 0
    for x in range(p):
        value = sum(c * x**j for j, c in enumerate(coefficients))
        symbol = pow(value, (p-1)//2, p)
        total += -1 if symbol == p-1 else symbol
    return total


def character_row(p, coefficients):
    return [(p, character_sum(p, coefficients))]


def rows(function, labels, extra, parallel):
    if not parallel:
        for label in labels:
            yield from function(label, *extra)
        return
    labels = list(labels)
    if not labels:
        return
    workers = min(len(os.sched_getaffinity(0)), len(labels))
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for batch in pool.map(function, labels, *(repeat(arg) for arg in extra)):
            yield from batch


def characters(first, end, coefficients, parallel=False):
    if not 3 <= first < end or not coefficients or any(not -2**63 <= c < 2**63 for c in coefficients):
        raise ValueError("expected odd-prime interval and signed 64-bit polynomial")
    yield from rows(character_row, primes(first, end), (coefficients,), parallel)


def root(q):
    if q < 0:
        return None
    r = Fraction(isqrt(q.numerator), isqrt(q.denominator))
    return r if r*r == q else None


def square_row(b, first, end, scale, coefficients):
    hits = []
    for a in range(first, end):
        x = Fraction(a, b)
        if x.denominator != b:
            continue
        q = sum((c * x**j for j, c in enumerate(coefficients)), Fraction()) / scale
        y = root(q)
        if y is not None:
            hits.append((a, b, y.numerator, y.denominator))
    return hits


def squares(first, end, b_first, b_end, scale, coefficients, parallel=False):
    if (not -2**63 <= first < end < 2**63 or not 1 <= b_first < b_end < 2**64
            or (end-first) * (b_end-b_first) >= 2**64 or scale <= 0
            or not coefficients or (len(coefficients) > 1 and not coefficients[-1])):
        raise ValueError("bad fraction rectangle, scale or polynomial")
    yield from rows(square_row, range(b_first, b_end), (first, end, scale, coefficients), parallel)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--parallel", action="store_true", help="evaluate independent rows across available CPUs")
    commands = parser.add_subparsers(dest="operation", required=True)
    for name in ("characters", "squares"):
        command = commands.add_parser(name)
        command.add_argument("first", type=int)
        command.add_argument("end", type=int)
        if name == "squares":
            for key in ("b_first", "b_end", "scale"):
                command.add_argument(key, type=int)
        command.add_argument("coefficients", nargs="+", type=int)
    args = vars(parser.parse_args())
    generate = squares if args.pop("operation") == "squares" else characters
    for row in generate(**args):
        print(*row)


if __name__ == "__main__":
    main()
