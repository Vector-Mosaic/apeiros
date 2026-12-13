"""Author, replay and check the finite recurrence32 numerical contract.

Everything here runs in the researcher's workspace. A serialized Job is
numeric data. No submission, code loading or hardware access is provided.
"""

from __future__ import annotations

from array import array
from bisect import bisect_left
from dataclasses import dataclass, field
from hashlib import sha256
import re
from struct import Struct
import sys


_HEADER = Struct("<8s8I")
_QUAD = Struct("<4I")
_WORD = Struct("<I")
_WIDTH = 1 << 32
# Number of reference operands, excluding the literal in tag zero.
_ARITY = (0, 2, 2, 2, 2, 2, 3, 2, 2, 2, 2, 2, 1, 2)


def _check(ok, reason):
    if not ok:
        raise ValueError(reason)


def _u32(n):
    _check(type(n) is int and 0 <= n < _WIDTH, "expected an unsigned 32-bit integer")
    return n


def _dimensions(lanes, rounds, modulus):
    _check(_u32(lanes) > 0 and 1 <= _u32(rounds) <= 65535, "invalid lane or round count")
    _check(_u32(modulus) == 0 or 2 <= modulus < 2**31, "modulus must be 0 or in [2, 2**31)")


def _graph(columns, modulus, x, y, nodes):
    base = 8 + columns
    _check(1 <= len(nodes) <= 255, "expected 1 to 255 nodes")
    for i, (tag, u, v, w) in enumerate(nodes, base):
        _check(0 <= tag < len(_ARITY) and (tag < 7 or not modulus), "invalid node tag")
        if tag == 0:
            _check(u < (modulus or _WIDTH) and not (v or w), "invalid constant")
        else:
            args, n = (u, v, w), _ARITY[tag]
            _check(max(args[:n]) < i and not any(args[n:]), "invalid operand or nonzero padding")
    _check(max(x, y) < base + len(nodes), "invalid output reference")


def _extent(a, b, c, batches, mode):
    prefix = 16*(1 + b) + 4*a*c
    size = 40 + prefix + 16*batches
    _check(size <= 28 + 12*(_WIDTH - 1) and 10*(4*a + 512)*batches < 2**64
           and (mode or 24 + batches*(prefix + 16) < 2**64), "job exceeds the transport extent")
    return size


def _parse(prefix, input_bytes):
    _check(type(prefix) is bytes and type(input_bytes) is int and 56 <= len(prefix) <= input_bytes,
           "expected a recurrence32 byte string and its total extent")
    magic, op, a, b, c, batches, entries, invariant, mode = _HEADER.unpack_from(prefix)
    _check(magic == b"RHMATH02" and op == 6 and a and 1 <= b <= 255 and c <= 32 and batches
           and entries == b and invariant == 1 and mode in (0, 1), "invalid recurrence32 header")
    start = 56 + 16*b
    _check(len(prefix) >= start and input_bytes == _extent(a, b, c, batches, mode),
           "invalid recurrence32 length")
    modulus, rounds, x, y = _QUAD.unpack_from(prefix, 40)
    nodes = tuple(_QUAD.iter_unpack(prefix[56:start]))
    return a, c, batches, mode, modulus, rounds, x, y, nodes


def output_size(prefix: bytes, input_bytes: int) -> int:
    """Validate a request with its first 4136 bytes (or all if shorter) and true size.

    Every possible pattern of bits in a static column or parameter is valid.
    """
    a, c, batches, _, modulus, rounds, x, y, nodes = _parse(prefix, input_bytes)
    _dimensions(a, rounds, modulus)
    _graph(c, modulus, x, y, nodes)
    return 4*a*batches


def _column(words, lanes):
    # Avoid a second Python pass over a native unsigned word column.
    if isinstance(words, array) and words.typecode == "I" and sys.byteorder == "little":
        values = words
    else:
        values = array("I", map(_u32, words))
        if sys.byteorder != "little":
            values.byteswap()
    _check(values.itemsize == 4 and len(values) == lanes, "expected one u32 per lane")
    return values.tobytes()


@dataclass(frozen=True, slots=True, eq=False)
class _Value:
    owner: Program
    index: int

    def __bool__(self):
        raise TypeError("symbolic truth value, use program.choose(condition, yes, no)")

    def __add__(self, other): return self.owner._node(1, self, other)
    def __sub__(self, other): return self.owner._node(2, self, other)
    def __rsub__(self, other): return self.owner._node(2, other, self)
    def __mul__(self, other): return self.owner._node(3, self, other)
    def __eq__(self, other): return self.owner._node(4, self, other)
    def __lt__(self, other): return self.owner._node(5, self, other)
    def __gt__(self, other): return self.owner._node(5, other, self)
    def __and__(self, other): return self.owner._node(7, self, other)
    def __xor__(self, other): return self.owner._node(8, self, other)
    def __or__(self, other): return self.owner._node(9, self, other)
    def __lshift__(self, other): return self.owner._node(10, self, other)
    def __rlshift__(self, other): return self.owner._node(10, other, self)
    def __rshift__(self, other): return self.owner._node(11, self, other)
    def __rrshift__(self, other): return self.owner._node(11, other, self)
    def __neg__(self): return 0 - self

    __radd__ = __add__
    __rmul__ = __mul__
    __rand__ = __and__
    __rxor__ = __xor__
    __ror__ = __or__


class Program:
    """Describe simultaneous updates of x and y in terms of old values."""

    def __init__(self, *, lanes, rounds, modulus=0, columns=()):
        _dimensions(lanes, rounds, modulus)
        self._lanes, self._rounds, self._modulus = lanes, rounds, modulus
        self._columns = tuple(_column(column, lanes) for column in columns)
        _check(len(self._columns) <= 32, "at most 32 columns")
        self._base = 8 + len(self._columns)
        inputs = tuple(_Value(self, i) for i in range(self._base))
        self.lane, self.step, self.x, self.y = inputs[:4]
        self.s, self.columns = inputs[4:8], inputs[8:]
        self._nodes = []
        self._known = {}

    def _intern(self, node):
        if node not in self._known:
            self._known[node] = _Value(self, self._base + len(self._nodes))
            self._nodes.append(node)
        return self._known[node]

    def _ref(self, value):
        if type(value) is int:
            return self._intern((0, value % (self._modulus or _WIDTH), 0, 0)).index
        _check(isinstance(value, _Value) and value.owner is self,
               "expected an integer or an expression from this program")
        return value.index

    def _node(self, tag, *args):
        _check(tag < 7 or self._modulus == 0, "word operations require modulus zero")
        return self._intern((tag, *map(self._ref, args), *((0,) * (3 - len(args)))))

    def choose(self, condition, yes, no):
        """Select yes on any nonzero residue, no on zero."""
        return self._node(6, condition, yes, no)

    def popcount(self, value):
        return self._node(12, value)

    def mulhi(self, left, right):
        return self._node(13, left, right)

    def finish(self, next_x, next_y):
        """Freeze the reachable graph and columns for reuse with different parameters."""
        x, y = self._ref(next_x), self._ref(next_y)
        # Walk backwards once. Earlier experiments with the same builder
        # consume neither the device graph budget nor arithmetic time.
        needed = {x, y}
        for i in reversed(range(len(self._nodes))):
            if self._base + i in needed:
                tag, *args = self._nodes[i]
                needed.update(args[:_ARITY[tag]])
        remap = {i: i for i in range(self._base)}
        nodes = []
        for i, (tag, *args) in enumerate(self._nodes, self._base):
            if i in needed:
                remap[i] = self._base + len(nodes)
                for j in range(_ARITY[tag]):
                    args[j] = remap[args[j]]
                nodes.append((tag, *args))
        # The protocol requires a nonempty graph even for a pure state swap.
        return _Formula(self._lanes, self._rounds, self._modulus, remap[x], remap[y],
                        tuple(nodes) or ((0, 0, 0, 0),), self._columns)


@dataclass(frozen=True, slots=True)
class _Formula:
    lanes: int
    rounds: int
    modulus: int
    next_x: int
    next_y: int
    nodes: tuple
    columns: tuple = field(repr=False)

    def __post_init__(self):
        _dimensions(self.lanes, self.rounds, self.modulus)
        _check(len(self.columns) <= 32 and all(len(col) == 4*self.lanes for col in self.columns),
               "invalid columns")
        _graph(len(self.columns), self.modulus, self.next_x, self.next_y, self.nodes)

    def job(self, parameters, *, reuse=True) -> Job:
        """Supply one ordered quadruple of u32 values per batch."""
        rows = bytearray()
        for s0, s1, s2, s3 in parameters:
            rows.extend(_QUAD.pack(_u32(s0), _u32(s1), _u32(s2), _u32(s3)))
        return Job(self, bytes(rows), reuse)


def _evaluate(values, node):
    tag, u, v, w = node
    if tag == 0:
        return u
    a = values[u]
    if tag == 12:
        return a.bit_count()
    b = values[v]
    if tag == 1: return a + b
    if tag == 2: return a - b
    if tag == 3: return a * b
    if tag == 4: return int(a == b)
    if tag == 5: return int(a < b)
    if tag == 6: return b if a else values[w]
    if tag == 7: return a & b
    if tag == 8: return a ^ b
    if tag == 9: return a | b
    if tag == 10: return a << (b & 31)
    if tag == 11: return a >> (b & 31)
    if tag == 13: return (a*b) >> 32
    raise ValueError("unknown node tag")


@dataclass(frozen=True, slots=True)
class _Reference:
    input_sha256: str
    oracle_identity: str
    expected: bytes = field(repr=False)
    expected_sha256: str = field(init=False)

    def __post_init__(self):
        _check(re.fullmatch(r"sha256:[0-9a-f]{64}", self.oracle_identity), "invalid oracle identity")
        object.__setattr__(self, "expected_sha256", sha256(self.expected).hexdigest())


class Mismatch(ArithmeticError):
    """The first differing byte and both complete word values for a disagreement."""

    def __init__(self, job, expected, actual):
        offset = next(i for i, pair in enumerate(zip(expected, actual)) if pair[0] != pair[1])
        index = offset // 4
        self.batch, self.lane = divmod(index, job.formula.lanes)
        self.detail = dict(input_sha256=job.input_sha256, expected_sha256=sha256(expected).hexdigest(),
                           result_sha256=sha256(actual).hexdigest(), first_mismatch=offset,
                           batch=self.batch, lane=self.lane, expected=_WORD.unpack_from(expected, 4*index)[0],
                           actual=_WORD.unpack_from(actual, 4*index)[0])
        super().__init__(f"output mismatch in batch {self.batch}, lane {self.lane}, byte {offset}")


@dataclass(frozen=True, slots=True)
class Job:
    """One RHMATH02 job. Construct with formula.job(...) or Job.decode(...)."""

    formula: _Formula
    _parameters: bytes = field(repr=False)
    reuse: bool = True
    _digest: str | None = field(init=False, default=None, repr=False, compare=False)

    def __post_init__(self):
        _check(type(self.reuse) is bool and type(self._parameters) is bytes
               and len(self._parameters) % 16 == 0 and 1 <= self.batches < _WIDTH,
               "expected a boolean reuse mode and one or more parameter batches")
        f = self.formula
        _extent(f.lanes, len(f.nodes), len(f.columns), self.batches, self.reuse)

    @property
    def batches(self):
        return len(self._parameters) // 16

    @property
    def output_bytes(self):
        return 4*self.formula.lanes*self.batches

    def part(self, lo, hi) -> Job:
        """Use exactly parameter rows [lo, hi), preserving all lane numbers."""
        _check(type(lo) is int and type(hi) is int and 0 <= lo < hi <= self.batches, "invalid batch range")
        return Job(self.formula, self._parameters[16*lo:16*hi], self.reuse)

    def _parts(self):
        f = self.formula
        n = len(f.nodes)
        yield _HEADER.pack(b"RHMATH02", 6, f.lanes, n, len(f.columns), self.batches, n, 1, self.reuse)
        yield _QUAD.pack(f.modulus, f.rounds, f.next_x, f.next_y)
        for node in f.nodes:
            yield _QUAD.pack(*node)
        yield from f.columns
        yield self._parameters

    @property
    def input_sha256(self):
        if self._digest is None:
            digest = sha256()
            for part in self._parts():
                digest.update(part)
            object.__setattr__(self, "_digest", digest.hexdigest())
        return self._digest

    def encode(self) -> bytes:
        return b"".join(self._parts())

    @classmethod
    def decode(cls, payload: bytes) -> Job:
        """Parse inert numeric data, checking the complete shape before any evaluation."""
        a, c, _, mode, modulus, rounds, x, y, nodes = _parse(payload, len(payload))
        start, width = 56 + 16*len(nodes), 4*a
        columns = tuple(payload[start + i*width:start + (i+1)*width] for i in range(c))
        return cls(_Formula(a, rounds, modulus, x, y, nodes, columns), payload[start + width*c:], bool(mode))

    def reference(self) -> bytes:
        """Independent direct interpreter with arbitrary precision integer intermediates."""
        f = self.formula
        modulus = f.modulus or _WIDTH
        base = 8 + len(f.columns)
        result = bytearray()
        for row in _QUAD.iter_unpack(self._parameters):
            s = [n % modulus for n in row]
            for lane in range(f.lanes):
                cols = [_WORD.unpack_from(col, 4*lane)[0] % modulus for col in f.columns]
                values = [lane % modulus, 0, s[0], s[1], *s, *cols] + [0]*len(f.nodes)
                for step in range(f.rounds):
                    values[1] = step % modulus
                    for i, node in enumerate(f.nodes, base):
                        values[i] = _evaluate(values, node) % modulus
                    values[2], values[3] = values[f.next_x], values[f.next_y]
                result.extend(_WORD.pack(values[2]))
        return bytes(result)

    def pin(self, expected: bytes, *, oracle_identity: str) -> _Reference:
        """Bind an independently obtained answer and its source identity before dispatch."""
        _check(type(expected) is bytes and len(expected) == self.output_bytes, "wrong reference length")
        if self.formula.modulus:
            words = (memoryview(expected).cast("I") if sys.byteorder == "little"
                     else (value for value, in _WORD.iter_unpack(expected)))
            _check(max(words) < self.formula.modulus, "noncanonical reference value")
        return _Reference(self.input_sha256, oracle_identity, expected)

    def verify(self, output: bytes, *, reference=None):
        """Check every byte. The default interprets the entire request on this CPU."""
        _check(type(output) is bytes and len(output) == self.output_bytes, "wrong output length")
        if reference is None:
            expected = self.reference()
        else:
            _check(isinstance(reference, _Reference) and reference.input_sha256 == self.input_sha256,
                   "reference belongs to another job")
            expected = reference.expected
        if expected != output:
            raise Mismatch(self, expected, output)
        return sha256(output).hexdigest()


def _matches(actual, wanted):
    """Match selected fields including JSON types (in particular true versus 1)."""
    if type(actual) is not type(wanted):
        return False
    if type(wanted) is dict:
        return all(k in actual and _matches(actual[k], v) for k, v in wanted.items())
    return actual == wanted


def _receipt_fields(tile, record, receipt, digest):
    """Bind the release, numerical job and complete durable result.

    The returned subset can be retained without machine details. The caller
    must obtain the authentic receipt and original binding independently.
    """
    phase = receipt.get("host", {}).get("phase")
    _check(phase in ("completed", "ack_pending", "acknowledged"), "unconfirmed operator result")
    job, release, request = record["job"], record["release"], tile.input_sha256
    f = tile.formula
    wanted = dict(
        job=job,
        pin=dict(plan=dict(job=job, release=release), operation=6, input_sha256=request,
                 input_bytes=_extent(f.lanes, len(f.nodes), len(f.columns), tile.batches, tile.reuse),
                 expected_bytes=tile.output_bytes),
        host=dict(schema="rh.math.stage.v1", job=job, release=dict(id=release), phase=phase,
                  request_sha256=request, result_sha256=digest, release_evidence=dict(released=True)),
        guest=dict(durable=True, compared_bytes=tile.output_bytes,
                   logical_slices=tile.batches, first_mismatch=None, first_mismatch_slice=None,
                   result_sha256=digest),
    )
    plan = receipt.get("pin", {}).get("plan", {})
    if "input_sha256" in plan:
        wanted["pin"]["plan"]["input_sha256"] = request
    return wanted


def _confirmation(tile, record, receipt, digest):
    wanted = _receipt_fields(tile, record, receipt, digest)
    wanted.update(schema="rh.math.transfer.v1", verified=True)
    wanted["pin"].update(expected_sha256=record["expected_sha256"])
    wanted["guest"].update(verified=True)
    plan = receipt.get("pin", {}).get("plan", {})
    if "input_sha256" in plan:
        wanted["pin"]["plan"]["expected_sha256"] = record["expected_sha256"]
    _check(("input_sha256" in plan) == ("expected_sha256" in plan)
           and "witness" not in plan and "predicate" not in plan and "checker" not in plan
           and _matches(receipt, wanted) and "satisfied" not in receipt
           and "witness_sha256" not in receipt["pin"] and "satisfied" not in receipt["guest"],
           "unverified, incomplete or different operator delivery")
    return wanted


class _Ranges:
    """Account for complete, non-overlapping parameter intervals and their unique jobs."""

    def __init__(self, job: Job, *, calculation_package: dict, release: str):
        _check(set(calculation_package) == {"packageId", "identity"}
               and calculation_package["packageId"] == "rh-calculations"
               and re.fullmatch(r"sha256:[0-9a-f]{64}", calculation_package["identity"])
               and re.fullmatch(r"[0-9a-f]{64}", release), "invalid package or device release")
        self._package = calculation_package.copy()
        self._release = release
        self._job = job
        self._ranges = []
        self._used = set()

    def _position(self, lo, hi, job_id):
        i = bisect_left(self._ranges, (lo,))
        _check(job_id not in self._used and (i == 0 or self._ranges[i-1][1] <= lo)
               and (i == len(self._ranges) or hi <= self._ranges[i][0]), "duplicate job or overlapping range")
        return i

    def _record(self, i, lo, hi, job_id):
        self._ranges.insert(i, (lo, hi, job_id))
        self._used.add(job_id)

    def missing(self):
        """List still unverified half-open intervals. Reconcile uncertain jobs separately."""
        gaps, start = [], 0
        for lo, hi, _ in self._ranges:
            if lo != start:
                gaps.append((start, lo))
            start = hi
        if start < self._job.batches:
            gaps.append((start, self._job.batches))
        return gaps

    def finish(self):
        """Return ranges and original job IDs in result order only on full coverage."""
        _check(not self.missing(), "incomplete batch coverage")
        return tuple(self._ranges)


class Coverage(_Ranges):
    """Check complete parameter ranges against original staging handoffs.

    Rebuild in memory from the original binding, reference, receipt and
    result for each completed range. No checkpoint status bit is trusted.
    """

    def _binding(self, tile, lo, hi, job_id, reference):
        _check(re.fullmatch(r"[0-9a-f]{32}", job_id), "expected the original operator job ID")
        _check(isinstance(reference, _Reference) and reference.input_sha256 == tile.input_sha256,
               "reference belongs to another range")
        return dict(schema="recurrence32.range.v1", calculationPackage=self._package.copy(),
                    release=self._release, parent_sha256=self._job.input_sha256, lo=lo, hi=hi,
                    job=job_id, input_sha256=tile.input_sha256, oracle_identity=reference.oracle_identity,
                    expected_sha256=reference.expected_sha256)

    def bind(self, lo, hi, *, job_id, reference):
        """Retain this record with the agreed operator job ID before dispatch."""
        return self._binding(self._job.part(lo, hi), lo, hi, job_id, reference)

    def accept(self, record, receipt, output: bytes, *, reference):
        """Confirm a whole range once. Return only the checked operator fields."""
        lo, hi, job_id = record["lo"], record["hi"], record["job"]
        tile = self._job.part(lo, hi)
        _check(record == self._binding(tile, lo, hi, job_id, reference), "original range binding differs")
        i = self._position(lo, hi, job_id)
        digest = tile.verify(output, reference=reference)
        confirmed = _confirmation(tile, record, receipt, digest)
        self._record(i, lo, hi, job_id)
        return confirmed
