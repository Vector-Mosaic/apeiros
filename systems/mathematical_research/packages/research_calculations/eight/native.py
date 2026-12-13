"""Typed access to the numerical kernels and physical input checks."""

from __future__ import annotations

from array import array
import ctypes as ct
from dataclasses import dataclass
import hashlib
import json
from math import isqrt
import mmap
from pathlib import Path
import re
import subprocess
import sys
from typing import Iterator


LIMIT = 1 << 36
SCALE = 1 << 192
STRIDE = {3: 72, 8: 224}
TRACE_ENCODING = "hasse-width-v1"
if sys.byteorder != "little" or array("i").itemsize != 4 or array("q").itemsize != 8:
    raise RuntimeError("the native replay format needs LE int32 and int64")


def require(test, message: str) -> None:
    if not test:
        raise ValueError(message)


def read_rows(filename: Path, size: int) -> Iterator[tuple[int, ...]]:
    for line_no, line in enumerate(filename.read_text(encoding="ascii").splitlines(), 1):
        fields = line.split()
        require(len(fields) == size, f"wrong field count on line {line_no}")
        yield tuple(int(item) for item in fields)


def direct(ap: tuple[int, ...], p: int) -> int:
    """Count the actual generalized Weierstrass curve, including singular reductions."""
    a1, a2, a3, a4, a6 = ap
    if p == 2:
        return p - sum((y*y + a1*x*y + a3*y - x**3 - a2*x*x - a4*x - a6) % p == 0
                       for x in range(p) for y in range(p))
    chi = [0] * p
    for y in range(p):
        chi[y*y % p] += 1
    return p - sum(chi[((a1*x + a3)**2 + 4*(((x+a2)*x+a4)*x+a6)) % p] for x in range(p))


@dataclass(frozen=True)
class Curve:
    d: int
    model: tuple[int, ...]
    conductor: int
    P: int
    T: int
    bad: tuple[tuple[int, int], ...]

    def validate(self):
        require(3 <= self.P <= self.T < LIMIT and (self.P+1)**2 > self.T,
                "require 3 <= P <= T < 2^36 and (P+1)^2 > T")
        a1, a2, a3, a4, a6 = self.model
        b2, b4, b6 = a1*a1 + 4*a2, 2*a4 + a1*a3, a3*a3 + 4*a6
        disc = -b2*b2*((b2*b6-b4*b4)//4) - 8*b4**3 - 27*b6**2 + 9*b2*b4*b6
        require(self.conductor > 1 and disc, "invalid conductor or singular equation")
        n = self.conductor
        c4, c6 = self.invariants()
        from flint import fmpz
        for p, a in self.bad:
            require(2 <= p < 1 << 64 and fmpz(p).is_prime() and n % p == disc % p == 0,
                    "bad-prime factors disagree with the model or conductor")
            if p < 5:
                expected = direct(self.model, p)
            elif c4 % p == 0:
                expected = 0
            else:
                expected = 1 if pow(-c6, (p-1)//2, p) == 1 else -1
            require(a == expected, "bad-prime Euler factor mismatch")
            while n % p == 0:
                n //= p
            while disc % p == 0:
                disc //= p
        require(n == 1 and abs(disc) == 1, "incomplete bad-prime list")

    def invariants(self):
        a1, a2, a3, a4, a6 = self.model
        b2, b4, b6 = a1*a1 + 4*a2, 2*a4 + a1*a3, a3*a3 + 4*a6
        return b2*b2 - 24*b4, -b2**3 + 36*b2*b4 - 216*b6


def curves_from(rows: Path, bad: Path) -> list[Curve]:
    raw = list(read_rows(rows, 9))
    bad_rows = list(read_rows(bad, 3))
    labels = {row[0] for row in raw}
    require(bool(raw) and len(raw) == len(labels), "empty or duplicate input")
    require(all(d in labels for d, _, _ in bad_rows), "unknown bad-prime label")
    result = []
    for d, *row in raw:
        curve = Curve(d, tuple(row[:5]), *row[5:],
                      tuple(sorted((p, a) for key, p, a in bad_rows if key == d)))
        curve.validate()
        result.append(curve)
    return result


class GPInterrupted(InterruptedError):
    """GP caught a group interrupt and discarded a command."""


def gp_check(curve: Curve, prefix: int, windows: list[tuple[int, int]] | None = None):
    """A separate algorithm checks the complete model and selected coefficient streams."""
    # Only typed integers from parsed rows reach gp. No input scripts are evaluated.
    bad = [p for p, _ in curve.bad]
    commands = [
        f"e=ellinit({list(curve.model)});",
        "m=ellminimalmodel(e);",
        f"print([ellglobalred(e)[1],ellrootno(e),e.disc==m.disc,apply(t->ellap(e,t),{bad})])",
        f"print(ellan(e,{prefix}))",
    ]
    for lo, end in windows or []:
        commands += [f"print(apply(t->ellap(e,t),primes([{lo},{end-1}])))"]
    commands += ["quit"]
    result = subprocess.run(["gp", "-fq", "-s", "64000000"], input="\n".join(commands) + "\n",
                            text=True, capture_output=True, check=True)
    # GP can catch SIGINT, continue with 'quit' and return zero. Never
    # accept that output. A replay can save only on its own stop request.
    if re.fullmatch(r"(?:\s*\*\*\*\s+at top-level:[^\n]*\n\s*\*\*\*\s+\^[-]*\n)?"
                    r"\s*\*\*\*\s+(?:\w+: )?user interrupt after [^\n]+\s*", result.stderr):
        raise GPInterrupted("GP check interrupted")
    require(not result.stderr.strip(), "unexpected GP diagnostics")
    rows = [json.loads(s) for s in result.stdout.splitlines()]
    require(len(rows) == 2+len(windows or []) and rows[0][:2] == [curve.conductor, -1],
            "PARI conductor or root number check failed")
    require(rows[0][2] == 1, "PARI found a nonminimal physical model")
    require(rows[0][3] == [a for _, a in curve.bad], "PARI bad Euler factor mismatch")
    require(len(rows[1]) == prefix, "incomplete PARI coefficient stream")
    return rows[1:]


def width(n: int) -> int:
    return min(32768, max(1, n // 32768))


def bins(lo: int, end: int):
    while lo < end:
        following = min(lo + width(lo), end)
        yield lo, following
        lo = following


def bin_runs(lo: int, end: int) -> Iterator[tuple[int, int, int, int]]:
    """Maximal runs (start, stop, actual width, count) of consecutive bins."""
    while lo < end:
        w = width(lo)
        count = (end-lo)//w
        if not count:
            yield lo, end, end-lo, 1
            return
        if w < 32768:
            # Width changes at the first *start* at or beyond this
            # threshold. The preceding bin can straddle it.
            distance = (w+1)*32768 - lo
            count = min(count, (distance+w-1)//w)
        stop = lo + count*w
        if end-stop == w:
            # The next width increases, but the last bin clips back to w.
            count += 1
            stop = end
        yield lo, stop, w, count
        lo = stop


def bin_count(lo: int, end: int) -> int:
    """Count the records without enumerating individual bin boundaries."""
    if lo >= end:
        return 0
    if end <= 65536:
        return end-lo
    if lo >= 1 << 30:
        return (end-lo+32767)//32768
    return sum(n for _, _, _, n in bin_runs(lo, end))


def block_bins(lo: int, end: int, term_span: int) -> Iterator[tuple[int, int, int]]:
    """Close each block on the first bin reaching the span or 2048 records."""
    start, count = lo, 0
    term_span = max(1, term_span)
    for pos, _, w, remaining in bin_runs(lo, end):
        while remaining:
            # A block may continue across several successive width changes.
            take = min(remaining, 2048-count, (start+term_span-pos+w-1)//w)
            pos += take*w
            count += take
            remaining -= take
            if pos-start >= term_span or count == 2048 or pos == end:
                yield start, pos, count
                start, count = pos, 0


def last_complete(lo: int, end: int, cutoff_exclusive: int) -> int:
    """Exclusive end of the last original bin wholly inside the prefix."""
    if end <= lo or cutoff_exclusive <= lo:
        return lo
    if cutoff_exclusive >= end:
        return end
    for start, stop, w, _ in bin_runs(lo, end):
        if cutoff_exclusive <= stop:
            return start + (cutoff_exclusive-start)//w*w
    raise AssertionError("incomplete bin coverage")


def ptr(data) -> int:
    return ct.addressof(ct.c_char.from_buffer(data))


def hash_bytes(data) -> str:
    return hashlib.sha256(data).hexdigest()


def hash_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def trace_capacity(span: int) -> int:
    # Every 2310 consecutive integers have 480 residues coprime to
    # 2*3*5*7*11. Only those five primes can occur outside the wheel.
    return min((span+1)//2+1, 480*((span+2309)//2310)+5)


def trace_width(end: int) -> int:
    return isqrt(4*(end-1)).bit_length() + 1


def trace_bytes(lo: int, end: int, count: int) -> int:
    require(2 <= lo < end <= LIMIT and end-lo <= 1 << 24 and
            type(count) is int and 0 <= count <= trace_capacity(end-lo),
            "invalid trace checkpoint shape")
    return (trace_width(end)*count+7)//8


class Native:
    def __init__(self, filename: Path, selected: str):
        self.lib = ct.CDLL(str(filename.resolve(strict=True)))
        ffi = self.lib
        ffi.eight_error.restype = ct.c_char_p
        ffi.eight_error.argtypes = []
        ffi.eight_has_ifma.argtypes = []
        ffi.eight_has_ifma.restype = ct.c_int
        self.ifma = bool(ffi.eight_has_ifma()) and selected != "scalar"
        require(selected != "ifma" or self.ifma, "IFMA kernel unavailable")
        self.mode = "ifma" if self.ifma else "scalar"
        u, i, p, s = ct.c_uint64, ct.c_int, ct.c_void_p, ct.c_char_p
        routines = {
            "pi": [u],
            "traces": [s,s,p,p,u,u,u,i,p,u,p],
            "index": [p,u,p,u,u,u,p,u],
            "coefficients": [p,u,u,u,u,p],
            "moments": [p,u,u,i,p,u],
            "contract": [s,u,u,i,p,u,p],
            "count": [u,u],
            "tail": [s,u,p],
            "missing": [s,u,u,u,u,p,u,p],
        }
        # Old completed checkpoints can still be audited with their own
        # numerical library. Bind only the layouts it supports.
        if hasattr(ffi, "eight_fused"):
            routines["fused"] = [p,u,u,u,u,i,p,u]
        if hasattr(ffi, "eight_omission_block"):
            routines["omission_block"] = [s,u,u,u,p,u,p]
        if hasattr(ffi, "eight_pack_traces"):
            routines["pack_traces"] = [p,u,u,p,u]
            routines["unpack_traces"] = [p,u,u,p,u]
        for layout in ("sparse", "packed", "view"):
            found = hasattr(ffi, "eight_" + layout + "_create")
            setattr(self, layout, found)
            if found:
                routines[layout + "_create"] = [p,u,u,p,u,p] if layout == "view" else [u,u,p]
                routines[layout + "_drop"] = [p]
                routines[layout + "_install"] = [p,p,u,p,u,u,u]
                routines[layout + "_coefficients"] = [p,u,u,p]
                if hasattr(ffi, "eight_" + layout + "_fused"):
                    routines[layout + "_fused"] = [p,u,u,i,p,u]
        for call, types in routines.items():
            fn = getattr(ffi, "eight_" + call)
            fn.argtypes = types
            fn.restype = ct.c_int64
            fn.errcheck = self._check
            setattr(self, call, fn)

    def _check(self, result, _func, _args):
        if result < 0:
            raise ValueError(self.lib.eight_error().decode("ascii"))
        return result

    def encode_traces(self, lo, end, data):
        count, partial = divmod(len(data), 4)
        require(not partial, "partial trace value")
        size = trace_bytes(lo, end, count)
        out = ct.create_string_buffer(size)
        require(self.pack_traces(data, count, end, out, size) == count, "incomplete trace packing")
        return out.raw

    def decode_traces(self, lo, end, count, payload):
        require(len(payload) == trace_bytes(lo, end, count), "invalid packed trace length")
        out = ct.create_string_buffer(count*4)
        require(self.unpack_traces(payload, len(payload), end, out, count) == count,
                "incomplete trace unpacking")
        return out.raw

    def moment_bytes(self, coeffs, lo, end, degree):
        require(len(coeffs) == (end - lo) * 8, "wrong coefficient count")
        size = bin_count(lo, end) * STRIDE[degree]
        out = ct.create_string_buffer(size)
        rows = self.moments(coeffs, lo, end, degree, out, size)
        require(rows * STRIDE[degree] == size, "incomplete moment output")
        return out.raw

    @staticmethod
    def interval(call, *args) -> tuple[int, int]:
        buf = ct.create_string_buffer(512)
        call(*args, buf)
        lo, hi = map(int, buf.value.split())
        require(lo <= hi, "reversed enclosure")
        return lo, hi

    def weighted(self, c: Curve, lo: int, end: int, degree: int, data: bytes) -> tuple[int, int]:
        expected = bin_count(lo, end) * STRIDE[degree]
        require(len(data) == expected, "wrong moment count")
        return self.interval(self.contract, str(c.conductor).encode(), lo, end, degree, data, len(data))

    def remainder(self, c: Curve) -> int:
        return self.interval(self.tail, str(c.conductor).encode(), c.T)[1]

    def omitted(self, c: Curve, lo: int, end: int, prefix: bytes) -> tuple[int, int]:
        n = self.count(lo, end)
        if not n:
            return 0, 0
        _, hi = self.interval(self.missing, str(c.conductor).encode(), lo, end, c.T, n,
                              prefix, len(prefix)//8)
        require(hi >= 0, "negative missing-prime bound")
        return n, hi

    def omitted_block(self, c: Curve, lo: int, end: int, prefix: bytes) -> tuple[int, int]:
        require(len(prefix) % 8 == 0, "partial missing-prime coefficient")
        out = ct.create_string_buffer(512)
        count = self.omission_block(str(c.conductor).encode(), lo, end, c.T,
                                    prefix, len(prefix)//8, out)
        return count, int(out.value)


def index_cells(p: int) -> int:
    return 1 + p // 2


class Table:
    """Private anonymous lookup, reconstructed from checksummed trace blocks."""
    def __init__(self, native: Native, curve: Curve, layout="dense", trace_span=1 << 18, *, source=None):
        self.native = native
        self.curve = curve
        self.layout = layout
        self.source = source
        self.views = 0
        self.span = trace_span
        self.length = index_cells(curve.P)
        self.map = None
        self.handle = ct.c_void_p()
        self.bad = array("Q", (p for p, _ in curve.bad))
        c4, c6 = curve.invariants()
        self.a, self.b = str(-27*c4).encode(), str(-54*c6).encode()
        special = {2: direct(curve.model, 2), 3: direct(curve.model, 3), **dict(curve.bad)}
        self.special = array("Q", sorted(special))
        self.values = array("i", (special[p] for p in self.special))
        if source is not None:
            require(layout == source.layout == "packed" and native.view and
                    source.native is native and source.handle and source.source is None and
                    source.curve.P >= curve.P and source.span == trace_span,
                    "incompatible packed source")
            exceptions = array("Q", sorted(set(source.special) | set(self.special)))
            self._install = native.view_install
            self._coefficients = native.view_coefficients
            self._drop = native.view_drop
            native.view_create(source.handle, curve.P, trace_span, ptr(exceptions),
                               len(exceptions), ct.byref(self.handle))
            source.views += 1
            return
        if layout == "dense":
            self.map = mmap.mmap(-1, self.length * 4, flags=mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS)
            self.addr = ptr(self.map)
        else:
            require(layout in ("sparse", "packed") and getattr(native, layout),
                    "unsupported trace layout")
            self._install = getattr(native, layout + "_install")
            self._coefficients = getattr(native, layout + "_coefficients")
            self._drop = getattr(native, layout + "_drop")
            getattr(native, layout + "_create")(curve.P, trace_span, ct.byref(self.handle))

    def traces(self, lo, end):
        cap = trace_capacity(end-lo)
        out = ct.create_string_buffer(cap*4)
        stats = (ct.c_uint64*2)()
        n = self.native.traces(self.a, self.b, ptr(self.special), ptr(self.values), len(self.special),
                               lo, end, self.native.ifma, out, cap, stats)
        require(0 <= n <= cap, "invalid trace count")
        return ct.string_at(out, 4*n), int(stats[0]), int(stats[1])

    def insert(self, lo, end, data):
        require(2 <= lo < end <= self.curve.P+1 and len(data)%4 == 0, "wrong trace range")
        inputs = data, len(data)//4, ptr(self.bad), len(self.bad), lo, end
        if self.handle:
            return self._install(self.handle, *inputs)
        require(self.map is not None, "closed trace index")
        return self.native.index(*inputs, self.addr, self.length)

    def coefficients(self, lo: int, end: int) -> bytes:
        require(1 <= lo < end <= LIMIT and end-lo <= 1<<24, "invalid coefficient range")
        out = ct.create_string_buffer((end-lo)*8)
        if self.handle:
            self._coefficients(self.handle, lo, end, out)
        else:
            require(self.map is not None, "closed trace index")
            self.native.coefficients(self.addr, self.length, self.curve.P, lo, end, out)
        return out.raw

    def fused(self, lo: int, end: int, degree: int) -> bytes:
        """Exact signed moments, without an intermediate full block of coefficients."""
        require(1 <= lo < end <= LIMIT and end-lo <= 1<<24, "invalid coefficient range")
        size = bin_count(lo, end) * STRIDE[degree]
        out = ct.create_string_buffer(size)
        if self.handle:
            layout = "view" if self.source is not None else self.layout
            fn = getattr(self.native, layout + "_fused")
            rows = fn(self.handle, lo, end, degree, out, size)
        else:
            require(self.map is not None, "closed trace index")
            rows = self.native.fused(self.addr, self.length, self.curve.P, lo, end, degree, out, size)
        require(rows * STRIDE[degree] == size, "incomplete fused moments")
        return out.raw

    def close(self):
        if self.handle:
            require(self.views == 0, "packed source still in use")
            self._drop(self.handle)
            self.handle = ct.c_void_p()
            if self.source is not None:
                self.source.views -= 1
                self.source = None
        if self.map is not None:
            self.map.close()
            self.map = None
