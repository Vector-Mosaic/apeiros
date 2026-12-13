"""Quadratic-twist reuse for authenticated, prime-ordered trace blocks."""
from __future__ import annotations

from array import array
import ctypes as ct
from dataclasses import dataclass
from fractions import Fraction
from math import isqrt

from native import Curve, Native, direct, require


def family_key(curve: Curve) -> Fraction:
    """Exact j/1728 for indexing candidates. It does not establish eligibility."""
    c4, c6 = curve.invariants()
    require(c4**3 != c6**2, "singular equation")
    return Fraction(c4**3, c4**3 - c6**2)


def _cube_root(n: int) -> int:
    """Floor of the real cube root for nonnegative integer n, without floats."""
    if not n:
        return 0
    x = 1 << ((n.bit_length()+2)//3)
    while True:
        y = (2*x + n//(x*x))//3
        if y >= x:
            return x
        x = y


def relation(source: Curve, target: Curve) -> Fraction | None:
    """Prove c4' = v² c4 and c6' = v³ c6 over Q, including j = 0 and 1728."""
    source.validate()
    target.validate()
    a, b = source.invariants()
    c, d = target.invariants()
    if bool(a) != bool(c) or bool(b) != bool(d):
        return None
    if a and b:
        v = Fraction(d*a, b*c)
    elif a:
        # A quartic twist is quadratic exactly when the ratio is a
        # positive rational square. Either square root gives the model.
        r = Fraction(c, a)
        if r < 0:
            return None
        v = Fraction(isqrt(r.numerator), isqrt(r.denominator))
    else:
        # A sextic twist needs a signed rational cube.
        r = Fraction(d, b)
        v = Fraction(_cube_root(abs(r.numerator)), _cube_root(r.denominator))
        if r < 0:
            v = -v
    return v if v and v*v*a == c and v**3*b == d else None


def resident_sources(curves: list[Curve]) -> dict[int, Curve]:
    """Within one simultaneous batch, select a covering index per proven family."""
    leaders = {}
    sources = {}
    for c in sorted(curves, key=lambda c: c.P, reverse=True):
        family = leaders.setdefault(family_key(c), [])
        for src in family:
            if relation(src, c) is not None:
                sources[c.d] = src
                break
        else:
            family.append(c)
    return sources


def _character(factor: Fraction, primes: list[int]) -> tuple[int, bytes, bytes]:
    # v and numerator(v)*denominator(v) have the same quadratic character
    # at units. Since disc' = v^6 disc, primes dividing either component
    # occur among the validated bad primes. No integer factorization needed.
    n = abs(factor.numerator) * factor.denominator
    minus = factor < 0
    two = False
    odd = array("Q")
    table = bytearray()
    for q in primes:
        if n == 1:
            break
        power = 0
        while n % q == 0:
            n //= q
            power += 1
        if power % 2 == 0:
            continue
        if q == 2:
            two = True
            continue
        # (q/p) = (p/q) (-1/p)^((q-1)/2).
        minus ^= q % 4 == 3
        odd.append(q)
        # Large conductors can have very large factors. Use fast direct
        # lookup while the combined table fits in 64 KiB, then the binary
        # Jacobi algorithm for all remaining (larger) factors.
        if len(table) + q <= 65536:
            row = bytearray(b"\1") * q
            row[0] = 2  # unreachable at a common prime of good reduction
            for k in range(1, q//2 + 1):
                row[k*k % q] = 0
            table.extend(row)
    require(n == 1, "twist support missing from the validated model pair")
    mod8 = sum(1 << p for p in (1, 3, 5, 7)
               if (minus and p % 4 == 3) ^ (two and p in (3, 5)))
    return mod8, odd.tobytes(), bytes(table)


def _special(c: Curve) -> dict[int, int]:
    return {2: direct(c.model, 2), 3: direct(c.model, 3), **dict(c.bad)}


def _target_good(native: Native, c: Curve, p: int) -> int:
    # A source-only bad prime has no usable good trace. Resolve the
    # physical target directly without constructing a second trace table.
    c4, c6 = c.invariants()
    values = (ct.c_int32 * 1)()
    stats = (ct.c_uint64 * 2)()
    empty = (ct.c_uint64 * 1)()
    count = native.traces(str(-27*c4).encode(), str(-54*c6).encode(), empty,
                          values, 0, p, p+1, 0, values, 1, stats)
    require(count == 1, "missing target trace at source-only bad prime")
    return values[0]


@dataclass(frozen=True, slots=True)
class Twist:
    """Immutable native inputs shared by all slices of the same pair."""

    source: Curve
    target: Curve
    factor: Fraction
    _apply: object
    _special: tuple
    _character: tuple

    def apply(self, lo: int, end: int, source_bytes: bytes, *, source_end: int | None = None) -> bytes:
        """Map a verified [lo,source_end) payload to [lo,end) in identical prime order."""
        if source_end is None:
            source_end = end
        require(2 <= lo < end <= self.target.P+1 and end <= source_end <= self.source.P+1
                and source_end-lo <= 1 << 24, "wrong twist trace interval")
        require(isinstance(source_bytes, bytes) and len(source_bytes) % 4 == 0
                and len(source_bytes)//4 <= source_end-lo, "invalid source trace bytes")
        buf = ct.create_string_buffer(len(source_bytes))
        n = self._apply(source_bytes, len(source_bytes)//4, lo, end, source_end,
                        *self._special, *self._character, buf)
        require(0 <= 4*n <= len(source_bytes), "invalid twist result size")
        return ct.string_at(buf, 4*n)


def prepare(source: Curve, target: Curve, native: Native) -> Twist | None:
    """Choose direct target computation on no match or an older native library."""
    factor = relation(source, target)
    if factor is None or not hasattr(native.lib, "eight_twist"):
        return None
    # Each handle is configured once before sharing it among worker
    # threads. Other handles to this library may be active concurrently.
    transform = native.lib["eight_twist"]
    u, p = ct.c_uint64, ct.c_void_p
    transform.argtypes = [p, u, u, u, u, p, p, p, u, ct.c_uint, p, u, p, u, p]
    transform.restype = ct.c_int64
    transform.errcheck = native._check

    known, local = _special(source), _special(target)
    primes = sorted(known.keys() | local.keys())
    mod8, odd, bits = _character(factor, primes)
    for q in known.keys() - local.keys():
        if q <= min(source.P, target.P):
            local[q] = _target_good(native, target, q)
    # A sentinel in expected means the source has a good prime that
    # becomes bad in the target. The source value is still Hasse checked.
    # Unavailable replacements can occur only beyond the common frontier.
    missing = 2**31 - 1
    exceptions = array("Q", primes).tobytes()
    expected = array("i", (known.get(q, missing) for q in primes)).tobytes()
    replacement = array("i", (local.get(q, missing) for q in primes)).tobytes()
    return Twist(source, target, factor, transform,
                 (exceptions, expected, replacement, len(primes)),
                 (mod8, odd, len(odd)//8, bits, len(bits)))
