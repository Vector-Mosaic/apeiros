"""Level-90 orbit geometry and independent exact controls for finite sums."""

from __future__ import annotations

import array
import hashlib
import json
import math
import multiprocessing
import os
import struct
import sys
from contextlib import ExitStack
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from multiprocessing.connection import wait

L = 8 * 7 * 11 * 83
DIVISORS = (1, 7, 11, 77, 83, 581, 913, 6391)
MODULI = (8, 7, 11, 83)
ROWS = sum(L // m for m in DIVISORS)
SUPPORT = 4 * 6 * 10 * 82
DEGREE = 105
COLUMNS = 2 * (DEGREE + 1)
WIDTH = 24
Q = 144
ERROR_BITS = 192
MASK = (1 << 64) - 1
TERM = struct.Struct("<Iiii")


def batch_method(patterns, *, fixed):
    if fixed and patterns >= 1024:
        return "tensor-fused"
    return "folded-fused" if patterns >= 256 else "sparse-fused"


@dataclass(frozen=True)
class Plan:
    sha256: str
    center: tuple[Fraction, Fraction]
    n: int
    characters: tuple[tuple[int, int, int], ...]
    terms: tuple[tuple[int, int, int, int], ...]


def parse_plan(data, *, compact=False):
    """Decode one private plan, preserving the exact original byte identity."""
    def unique(items):
        obj = dict(items)
        if len(obj) != len(items):
            raise ValueError("duplicate plan field")
        return obj

    obj = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
    center, n, characters, terms = plan_fields(obj, compact=compact)
    descriptions = tuple((d["j"], d["b"], d["c"]) for d in characters)
    schedule = tuple((t["pattern"], t["x"], t["y"], t["sign"]) for t in terms)
    return Plan(hashlib.sha256(data).hexdigest(), center, n, descriptions, schedule)


def plan_fields(obj, *, compact=False):
    """Validate one duplicate-checked JSON object without copying either large list."""
    def fields(obj, names):
        if type(obj) is not dict or set(obj) != set(names):
            raise ValueError("invalid plan fields")
        return tuple(obj[k] for k in names)

    def fraction(pair):
        if type(pair) is not list or len(pair) != 2:
            raise ValueError("expected rational coordinate pair")
        num, den = pair
        if type(num) is not int or type(den) is not int:
            raise ValueError("expected integer plan fields")
        if den <= 0:
            raise ValueError("nonpositive denominator")
        return Fraction(num, den)

    schema, point, n, characters, terms = fields(obj, ("schema", "center", "n", "characters", "terms"))
    if schema != "level90-plan.v1" or type(n) is not int or n <= 1 or math.gcd(n, L) != 1:
        raise ValueError("invalid center plan schema or character modulus")
    x0, y0 = map(fraction, fields(point, ("x", "y")))
    if y0 <= 0:
        raise ValueError("nonpositive center height")
    if (type(characters) is not list or not 0 < len(characters) < 1 << 32
            or (not compact and len(characters) * SUPPORT >= 1 << 32)
            or type(terms) is not list or not 0 < len(terms) < 1 << 32):
        raise ValueError("invalid plan count or 32-bit coverage")
    # Exact arity plus required integer values excludes both missing and
    # extra fields without a temporary set and tuple per character or term.
    for d in characters:
        if type(d) is not dict or len(d) != 3:
            raise ValueError("invalid plan fields")
        if type(d.get("j")) is not int or type(d.get("b")) is not int or type(d.get("c")) is not int:
            raise ValueError("expected integer plan fields")
        if d["c"] % 90:
            raise ValueError("character transformation outside Gamma0(90)")
    seen = bytearray(len(characters))
    for t in terms:
        if type(t) is not dict or len(t) != 4:
            raise ValueError("invalid plan fields")
        p, x, y, sign = t.get("pattern"), t.get("x"), t.get("y"), t.get("sign")
        if type(p) is not int or type(x) is not int or type(y) is not int or type(sign) is not int:
            raise ValueError("expected integer plan fields")
        if not 0 <= p < len(characters) or abs(x) > 90 or abs(y) > 90 or sign not in (-1, 1):
            raise ValueError("invalid evaluation index, point or sign")
        seen[p] = 1
    if 0 in seen:
        raise ValueError("unreferenced character in plan")
    return (x0, y0), n, characters, terms


@lru_cache(maxsize=1)
def orbit():
    """Wire-order permutation, also sampling thin strata on a prefix replay."""
    base = {}
    total = 0
    for m in DIVISORS:
        base[m] = total
        total += L // m
    rows = []
    for turn in range(L):
        for m in DIVISORS:
            width = L // m
            if turn < width:
                # gcd(13, L) = 1, so every k in each stratum occurs exactly once.
                k = (13 * turn + 5 * m + 3) % width
                rows.append((base[m] + k, m, k))
    return tuple(rows)


def chart(pattern, n):
    # gamma = [[1+bc,b],[c,1]] has determinant 1, c divisible by 90.
    b, c = pattern * pattern + pattern, 90 * pattern
    j = (17 * pattern + 3) % (n - 1) + 1
    return j, b, c


def character(q, value):
    if q == 8:
        return (0, 1, 0, 1, 0, -1, 0, -1)[value % 8]
    x = pow(value, (q - 1) // 2, q)
    return -1 if x == q - 1 else x


def _weights(q, pattern, n):
    return _character_weights(q, chart(pattern, n), n)


def _character_weights(q, description, n):
    j, b, c = (t % q for t in description)
    n %= q
    weights = []
    for x in range(q + (q != 8)):
        # Row line (1,x) or (0,1) at infinity, right multiplied by gamma^-1.
        u, v = (-c, 1 + b*c) if x == q else (1 - c*x, (1 + b*c)*x - b)
        weights.append(character(q, u * (j*u + n*v)))
    return weights


def _chart_indices(n):
    """Skip exact repetitions while the quotient in chart() stays fixed."""
    width = n - 1
    period = math.lcm(L, width // math.gcd(17, width))
    start = 0
    while start < period:
        # Until j wraps, increasing the chart index by L changes j by
        # 17*L and leaves b and c unchanged modulo every local modulus.
        # With large n this avoids millions of redundant pattern probes.
        remaining = width - (17 * start + 3) % width
        end = min(period, start + (remaining + 16) // 17)
        yield from range(start, min(end, start + L))
        start = end


def distinct_charts(count, n):
    """Choose distinct signed tensors even after identifying opposite signs."""
    if count < 1 or n <= 1 or math.gcd(n, L) != 1:
        raise ValueError("invalid chart request")
    ids, seen = [], set()
    # Every factor has a nonempty support. On the complete CRT product the
    # normalized factors can each be recovered by fixing the other coordinates
    # at their first nonzero positions. Thus these keys are exact, up to sign.
    for p in _chart_indices(n):
        key = []
        for q in MODULI:
            vec = _weights(q, p, n)
            sign = next(w for w in vec if w)
            key.append(tuple(sign * w for w in vec))
        if tuple(key) not in seen:
            seen.add(tuple(key))
            ids.append(p)
            if len(ids) == count:
                return ids
    raise ValueError("insufficient distinct character tensors in the chart period")


def _compute_blocks(jobs, operation, commands, results, unused):
    # Close even the inherited command writers for siblings. Loss of the
    # parent must release every idle reader without a shared stop flag.
    for connection in unused:
        connection.close()
    with commands, results:
        while True:
            try:
                index = commands.recv()
            except EOFError:
                return
            try:
                value = operation(jobs[index])
            except Exception as error:
                results.send((index, error, None))
                return
            results.send((index, None, value))
            del value


def process_blocks(jobs, operation, accept, stopping=lambda: False, *, grouped=False):
    """Keep one block per forked worker, using only private anonymous pipes.

    The Goal has read-only /dev/shm. Multiprocessing queues need named
    semaphores there. Fork shares the input matrices and chart data by
    copy-on-write, so only indices and checked results cross the pipes.
    In grouped mode accept a list of all (index, value) pairs ready in
    this poll. No worker in that group is fed again until accept returns.
    """
    context = multiprocessing.get_context("fork")
    active = {}
    workers = []
    endpoints = []
    indices = iter(range(len(jobs)))

    def feed(reader, writer):
        index = None if stopping() else next(indices, None)
        if index is None:
            writer.close()
        else:
            writer.send(index)
            active[reader] = index, writer

    with ExitStack() as stack:
        try:
            for _ in range(min(len(jobs), len(os.sched_getaffinity(0)))):
                if stopping():
                    break
                commands, writer = context.Pipe(duplex=False)
                stack.enter_context(writer)
                with commands:
                    reader, results = context.Pipe(duplex=False)
                    stack.enter_context(reader)
                    endpoints.extend((writer, reader))
                    with results:
                        process = context.Process(target=_compute_blocks,
                                                  args=(jobs, operation, commands, results, endpoints))
                        process.start()
                        workers.append(process)
                feed(reader, writer)
            while active:
                batch = []
                for reader in wait(active):
                    expected, writer = active.pop(reader)
                    try:
                        index, error, value = reader.recv()
                    except EOFError as exc:
                        raise RuntimeError("center worker exited without its block") from exc
                    if index != expected:
                        raise RuntimeError("center worker returned a different block")
                    if error is not None:
                        raise error
                    if grouped:
                        batch.append((reader, writer, index, value))
                    else:
                        accept(index, value)
                        feed(reader, writer)
                if batch:
                    accept([(i, result) for _, _, i, result in batch])
                    for reader, writer, _, _ in batch:
                        feed(reader, writer)
            for process in workers:
                process.join()
                if process.exitcode != 0:
                    raise RuntimeError("center worker failed")
        finally:
            # An operator stop drains all admitted blocks above. Only a
            # failed compute, transport or publication can leave a live child.
            for process in workers:
                if process.is_alive():
                    process.kill()
                process.join()
                process.close()


def ordered_blocks(jobs, operation):
    values = [None] * len(jobs)
    process_blocks(jobs, operation, values.__setitem__)
    return values


def _ranges(operation, ids, inputs, parallel):
    if not parallel:
        return operation(ids, *inputs)
    workers = min(len(ids), len(os.sched_getaffinity(0)))
    jobs = [ids[len(ids)*i//workers:len(ids)*(i+1)//workers] for i in range(workers)]
    blocks = ordered_blocks(jobs, lambda shard: operation(shard, *inputs))
    return [value for block in blocks for value in block]


def _each(ids, operation, inputs):
    return [operation(p, *inputs) for p in ids]


def _support(description, coordinates, n):
    dy, a, b, c = (_character_weights(q, description, n) for q in MODULI)
    indices = array.array("i")
    for i, (x, y, z, u) in enumerate(zip(*coordinates), 1):
        w = dy[x] * a[y] * b[z] * c[u]
        if w:
            indices.append(i * w)
    # Four dyadic positions and q-1 surviving lines for each odd prime.
    if len(coordinates[0]) == ROWS and len(indices) != SUPPORT:
        raise ArithmeticError("incomplete orbit support")
    return indices


def supports(rows, count, n, *, chart_ids=None, characters=None, parallel=False):
    if not 0 < rows <= ROWS or count < 1 or n <= 1 or math.gcd(L, n) != 1:
        raise ValueError("invalid orbit or character parameters")
    if characters is not None:
        if chart_ids is not None or len(characters) != count or rows != ROWS:
            raise ValueError("invalid character plan coverage")
    else:
        if chart_ids is None:
            chart_ids = range(count)
        elif len(chart_ids) != count or rows != ROWS:
            raise ValueError("explicit charts require complete orbit and pattern coverage")
        characters = [chart(p, n) for p in chart_ids]
    # The HNF is [[m,k],[0,L/m]]. When q divides m, use its second row.
    # Otherwise divide its first row by m. This changes the character input
    # only by an invertible square, also 1 modulo 8.
    inverse = {(m, q): pow(m, -1, q) if m % q else 0 for m in DIVISORS for q in MODULI}
    subset = orbit()[:rows]
    coords = tuple(bytes(k * inverse[m, q] % q if m % q else q for _, m, k in subset)
                   for q in MODULI)
    return _ranges(_each, characters, (_support, (coords, n)), parallel)


@lru_cache(maxsize=1)
def _inverse_orbit():
    """Recover wire positions directly from the original HNF coordinates."""
    by_m = {}
    covered = bytearray(ROWS)
    for m in DIVISORS:
        width = L // m
        inv = pow(13, -1, width)
        positions = array.array("I")
        for k in range(width):
            turn = (k - 5*m - 3) * inv % width
            wire = sum(min(turn + (d < m), L // d) for d in DIVISORS)
            if wire >= ROWS or covered[wire]:
                raise ArithmeticError("non-bijective inverse HNF enumeration")
            covered[wire] = 1
            positions.append(wire)
        by_m[m] = positions
    if not all(covered):
        raise ArithmeticError("incomplete inverse HNF enumeration")
    return by_m


@lru_cache(maxsize=1)
def projective_inverse():
    """Independently recover wire positions by CRT, including infinity."""
    by_m = _inverse_orbit()
    indices = [-1]*ROWS
    for m, positions in by_m.items():
        width = L // m
        # In each HNF stratum the infinities are fixed. Precompute the
        # CRT basis once per coordinate, including the slope factor m.
        axes = []
        for q in MODULI:
            if m % q == 0:
                axes.append([(q,0)])
            else:
                basis = m * (width//q) * pow(width//q, -1, q)
                axes.append([(t,basis*t % width) for t in range(q)])
        for a,x in axes[0]:
            for b,y in axes[1]:
                for c,z in axes[2]:
                    first = ((8*a+b)*12+c)*84
                    base = x+y+z
                    for d,u in axes[3]:
                        indices[first+d] = positions[(base+u)%width]
    if -1 in indices or len(set(indices)) != ROWS:
        raise ArithmeticError("CRT coverage")
    return tuple(indices)


def _raw_support(index, plan, masks, positions):
    """Check all zeros and signs without line normalization or Euler's criterion."""
    j, b, c = plan.characters[index]
    signed = array.array("b", [0]) * ROWS
    previous = 0
    for w in masks[index]:
        if not previous < abs(w) <= ROWS:
            raise ArithmeticError("noncanonical HNF support")
        previous = abs(w)
        signed[previous - 1] = 1 if w > 0 else -1
    for m, wires in positions.items():
        vectors = []
        for q in (8, 7, 11, 83):
            positive = {1, 3} if q == 8 else {t*t % q for t in range(1, q)}
            signs = []
            for k in range(q):
                x, y = (m, k) if m % q else (0, L // m)
                u = x - c*y
                v = y - b*u
                r = u * (j*u + plan.n*v) % q
                signs.append(0 if not r or (q == 8 and r % 2 == 0) else 1 if r in positive else -1)
            vectors.append(signs)
        d, a, e, f = vectors
        for k, wire in enumerate(wires):
            if signed[wire] != d[k % 8] * a[k % 7] * e[k % 11] * f[k % 83]:
                raise ArithmeticError("HNF support disagrees with direct character")
    return len(masks[index])


def verify_plan_supports(plan, masks, *, parallel=False):
    if len(masks) != len(plan.characters):
        raise ArithmeticError("incomplete character coverage")
    counts = _ranges(_each, range(len(masks)), (_raw_support, (plan, masks, _inverse_orbit())), parallel)
    if any(n != SUPPORT for n in counts):
        raise ArithmeticError("wrong complete character support size")


def write_header(stream, rows, patterns):
    if sys.byteorder != "little" or array.array("i").itemsize != 4:
        raise RuntimeError("staged wire encoder requires little endian 32-bit int")
    offsets = [0]
    for indices in patterns:
        offsets.append(offsets[-1] + len(indices))
    stream.write(struct.pack("<8s4I", b"RHMATH01", 3, len(patterns), rows, COLUMNS))
    stream.write(struct.pack(f"<{len(offsets)}I", *offsets))
    for indices in patterns:
        stream.write(indices)


def mix(key):
    v = (key ^ (key >> 30)) * 0xBF58476D1CE4E5B9 & MASK
    v = (v ^ (v >> 27)) * 0x94D049BB133111EB & MASK
    return v ^ (v >> 31)


def amplitude(seed, row):
    v = mix((seed << 32) + row)
    offset, mask = 1 << 43, (1 << 44) - 1
    return (v & mask) - offset, (mix(v) & mask) - offset, v >> 62


def _geometric(index, patterns, amplitudes):
    # Independent of the native term-by-term carry/reduction. First coalesce
    # whole geometric functions by pole, then read off the Taylor coefficients.
    real, imag = [0] * 4, [0] * 4
    error = 0
    re, im, phases, radii = amplitudes
    for w in patterns[index]:
        i = abs(w) - 1
        x, y, phase = re[i], im[i], phases[i]
        real[phase] += x if w > 0 else -x
        imag[phase] += y if w > 0 else -y
        # Complete tail after degree 105 for |z| <= 1 and pole radius 2.
        error += radii[i]
    result = []
    for j in range(DEGREE + 1):
        x = y = 0
        for t, (a, b) in enumerate(zip(real, imag)):
            r, s = ((a, b), (-b, a), (-a, -b), (b, -a))[(t * j) % 4]
            x += r
            y += s
        result.extend((x << (Q - 24 - j), y << (Q - 24 - j)))
    return result, error << (ERROR_BITS - 24 - DEGREE), tuple(zip(real, imag))


def _finite_sums(x, y):
    """Compute four geometric sums using exact Gaussian integer division.

    For a = i^t (x+iy), return (256^106-a^106)/(256-a). All four
    numerators follow from one binary power, since i^106 = -1.
    """
    power = DEGREE + 1
    a, b, u, v = x, y, 1, 0
    while power:
        if power & 1:
            u, v = u*a - v*b, u*b + v*a
        power >>= 1
        if power:
            a, b = a*a - b*b, 2*a*b
    result = []
    for _ in range(4):
        r, s = (1 << (8 * (DEGREE + 1))) - u, -v
        # Multiply by the conjugate of the denominator.
        d = 256 - x
        norm = d*d + y*y
        real, rem1 = divmod(r*d - s*y, norm)
        imag, rem2 = divmod(s*d + r*y, norm)
        if rem1 or rem2:
            raise ArithmeticError("nonintegral geometric quotient")
        result.append((real, imag))
        x, y, u, v = -y, x, -u, -v
    return result


def labels(patterns, count, seed, distinct):
    if distinct and (count != patterns or count & (count - 1)):
        raise ValueError("distinct labels require a power-of-two pattern bijection")
    for i in range(count):
        v = mix((seed << 32) + i)
        # An odd multiplier permutes all residues modulo this power of two.
        p = (i*0x9e3779b1 + seed) % count if distinct else v % patterns
        yield p, v


def _geometric_outer(poles, errors, count, seed, distinct):
    # Each distinct dyadic point has one reusable four-pole evaluation.
    cache = {}
    totals = [([0]*4, [0]*4) for _ in poles]
    error = 0
    for p, v in labels(len(poles), count, seed, distinct):
        error += errors[p]
        z = (v >> 24) % 181 - 90, (v >> 40) % 181 - 90
        if z not in cache:
            cache[z] = _finite_sums(*z)
        real, imag = totals[p]
        negative = v >> 63
        for t, (x, y) in enumerate(cache[z]):
            real[t] += -x if negative else x
            imag[t] += -y if negative else y
    a = b = 0
    for amps, (re, im) in zip(poles, totals):
        for (r, s), x, y in zip(amps, re, im):
            a += r*x - s*y
            b += r*y + s*x
    # Denominator 2^24 * 256^105 becomes the native common denominator.
    shift = Q - 24 - DEGREE
    return {"real": str(a << shift), "imag": str(b << shift),
            "denominator_bits": Q + 7 * DEGREE,
            "error_numerator": str(error), "error_denominator_bits": ERROR_BITS}


def quantize(jet, bound):
    """Return signed Q144 digits, plus a rigorous bound for the whole jet.

    The normalized variable z=4v has |z| <= 1. Bound applies to the finite
    series and the supplied model error, excluding any unsupplied analytic tail.
    """
    from flint import arb
    if len(jet) != DEGREE + 1:
        raise ValueError("jet length")
    model = arb(bound)
    if not model.is_finite() or not model >= 0:
        raise ValueError("model error must be finite and nonnegative")
    error = arb(0)
    values = []
    for j, coefficient in enumerate(jet):
        for part in (coefficient.real, coefficient.imag):
            value = part * (1 << Q) / (1 << (2*j))
            if not value.is_finite():
                raise ValueError("nonfinite coefficient")
            q = int((value.mid() + arb(1) / 2).floor().unique_fmpz())
            if abs(q) >= 1 << 174:
                raise OverflowError("coefficient exceeds the Q144 contract")
            # Subtract the actual quantized integer, enclosing roundoff even
            # at ties and when the input itself has substantial uncertainty.
            error += abs(value - q)
            values.append(q)
    units = (model + error / (1 << Q)) * (1 << ERROR_BITS)
    return values, int(units.upper().ceil().unique_fmpz())


def encode(row):
    return b"".join(x.to_bytes(WIDTH, "little", signed=True) for x in row)


def decode(data):
    if len(data) != WIDTH * COLUMNS:
        raise ValueError("truncated jet")
    return [int.from_bytes(data[j:j + WIDTH], "little", signed=True)
            for j in range(0, len(data), WIDTH)]


def _physical(pattern, values, errors):
    result = [0] * COLUMNS
    error = 0
    for w in pattern:
        i = abs(w) - 1
        error += errors[i]
        for k, x in enumerate(values[i]):
            result[k] += x if w > 0 else -x
    return result, error


def _packed_physical(ids, rows, patterns, packed, errors):
    """Exact independent control via balanced radix-2^192 evaluation.

    Treat a row as one unbounded integer with 212 signed digits. Toggle the
    high bit and subtract 2^191 per digit to convert from two's complement
    without per-digit unpacking or a whole-row shift. Every final digit is
    strictly inside [-2^191,2^191), so adding 2^191 at every place produces
    ordinary nonnegative radix digits without spill. Toggle the top bit of
    each digit to recover its signed wire encoding. This avoids creating
    millions of Python integer objects or reproducing the native carry code.
    """
    stride = COLUMNS * WIDTH
    if len(packed) != rows * stride or len(errors) != rows:
        raise ValueError("packed jet coverage mismatch")
    # Partition by patterns to keep the original matrix shared and to return
    # only completed sums. Within each shard every active row is decoded once.
    scatter = [[] for _ in range(rows)]
    for p, index in enumerate(ids, 1):
        negative = -p
        for w in patterns[index]:
            scatter[abs(w)-1].append(p if w > 0 else negative)
    top = sum(1 << (192*j + 191) for j in range(COLUMNS))
    accum = [0] * len(ids)
    radii = [0] * len(ids)
    data = memoryview(packed)
    for i, signed in enumerate(scatter):
        if signed:
            bits = int.from_bytes(data[i*stride:(i+1)*stride], "little")
            value = (bits ^ top) - top
            for w in signed:
                p = abs(w) - 1
                if w > 0:
                    accum[p] += value
                else:
                    accum[p] -= value
                radii[p] += errors[i]
    return [(decode(((value + top) ^ top).to_bytes(stride, "little")), error)
            for value, error in zip(accum, radii)]


def _check_term(p, a, b, sign, patterns):
    if (type(p) is not int or type(a) is not int or type(b) is not int or type(sign) is not int
            or not 0 <= p < patterns or not -90 <= a <= 90 or not -90 <= b <= 90 or sign not in (-1, 1)):
        raise ValueError("invalid signed schedule term")


def _schedule_points(columns, errors, terms):
    """Charge every occurrence, then coalesce signed weights in one pattern at a time."""
    if len(errors) != len(columns):
        raise ValueError("incomplete schedule error coverage")
    buckets = [array.array("h") for _ in range(len(columns))]
    for p, a, b, sign in terms:
        _check_term(p, a, b, sign, len(columns))
        # Both signs of every point fit in a signed short, including (0,0).
        buckets[p].append(sign * (1 + (a+90)*181 + b+90))
    error = 0
    for p, bucket in enumerate(buckets):
        error += len(bucket) * errors[p]
        weights = {}
        for value in bucket:
            cell = abs(value) - 1
            weights[cell] = weights.get(cell, 0) + (1 if value > 0 else -1)
        # There are just 181² < 2^15 cells. A signed multiplicity for any
        # allowed u32-length plan plus the cell index fits one int64.
        buckets[p] = array.array("q", ((w << 15) | cell for cell, w in weights.items() if w))
    return buckets, error


def _moment_jobs(buckets, width):
    """Partition by occupied points. Even one very large pattern can use all workers."""
    jobs, job = [], []
    space = width
    for p, points in enumerate(buckets):
        start = 0
        while start < len(points):
            end = min(start+space, len(points))
            job.append((p, start, end))
            space -= end-start
            start = end
            if not space:
                jobs.append(job)
                job, space = [], width
    if job:
        jobs.append(job)
    return jobs


def _moment_block(job, buckets, columns):
    """Use distributivity across fragments of a pattern, returning only two integers."""
    total_re = total_im = 0
    for p, start, end in job:
        real, imag = [0]*(DEGREE + 1), [0]*(DEGREE + 1)
        for point in memoryview(buckets[p])[start:end]:
            a, b = divmod(point & 32767, 181)
            a -= 90
            b -= 90
            x, y = point >> 15, 0
            for j in range(DEGREE + 1):
                real[j] += x
                imag[j] += y
                x, y = x*a - y*b, x*b + y*a
        column = columns[p]
        for j, (u, v) in enumerate(zip(real, imag)):
            x, y = column[2*j:2*j+2]
            total_re += (x*u - y*v) << (7*(DEGREE - j))
            total_im += (x*v + y*u) << (7*(DEGREE - j))
    return total_re, total_im


def _ordered_schedule(terms, count):
    # The general route also accepts iterables that cannot be revisited.
    if type(terms) not in (tuple, list) or len(terms) != count:
        return False
    for index, (p, a, b, sign) in enumerate(terms):
        if p != index:
            return False
        _check_term(p, a, b, sign, count)
    return True


def _ordered_moment_block(indices, terms, columns):
    """Apply each signed monomial directly to its only coefficient pair."""
    total_re = total_im = 0
    places = [(2*j, 7*(DEGREE-j)) for j in range(DEGREE+1)]
    for p in indices:
        _, a, b, u = terms[p]
        v = 0
        column = columns[p]
        for k, shift in places:
            # (u,v) represents sign * (a + ib)^j. The left shift puts
            # each product over the common denominator 2^(Q + 7*DEGREE).
            x, y = column[k], column[k+1]
            total_re += (x*u - y*v) << shift
            total_im += (x*v + y*u) << shift
            u, v = u*a - v*b, u*b + v*a
    return total_re, total_im


def _schedule_sum(columns, errors, terms):
    ordered = _ordered_schedule(terms, len(columns))
    if ordered:
        # Every pattern occurs once. Charge all radii, then share the
        # original schedule and assign only contiguous ranges to workers.
        if len(errors) != len(columns):
            raise ValueError("incomplete schedule error coverage")
        error = sum(errors)
        occupied = len(columns)
    else:
        buckets, error = _schedule_points(columns, errors, terms)
        occupied = sum(map(len, buckets))
    cpus = len(os.sched_getaffinity(0))
    # Each point takes 106 complex moment steps. Amortize a process and
    # its pipe over useful work, with spare jobs for uneven column costs.
    width = max(128, math.ceil(occupied / (4*cpus)))
    if ordered:
        jobs = [range(i, min(i+width, occupied)) for i in range(0, occupied, width)]

        def evaluate(job):
            return _ordered_moment_block(job, terms, columns)
    else:
        jobs = _moment_jobs(buckets, width)

        def evaluate(job):
            return _moment_block(job, buckets, columns)

    totals = ordered_blocks(jobs, evaluate) if cpus > 1 and len(jobs) > 1 else list(map(evaluate, jobs))
    return (sum(x for x, _ in totals), sum(y for _, y in totals), error)


def _literal_sum(columns, errors, terms):
    moments = [([0]*(DEGREE + 1), [0]*(DEGREE + 1)) for _ in columns]
    error = 0
    for p, a, b, sign in terms:
        error += errors[p]
        real, imag = moments[p]
        x, y = sign, 0
        for j in range(DEGREE + 1):
            real[j] += x
            imag[j] += y
            x, y = x*a - y*b, x*b + y*a
    total_re = total_im = 0
    for column, (real, imag) in zip(columns, moments):
        for j, (u, v) in enumerate(zip(real, imag)):
            x, y = column[2*j:2*j+2]
            total_re += (x*u - y*v) << (7*(DEGREE - j))
            total_im += (x*v + y*u) << (7*(DEGREE - j))
    return total_re, total_im, error


def direct(columns, errors, count, seed, distinct=False, terms=None, *, parallel=None):
    """Independent exact outer control. parallel=False selects the literal reference."""
    if terms is None:
        terms = ((p, (v >> 24) % 181 - 90, (v >> 40) % 181 - 90, 1 - 2 * (v >> 63))
                 for p, v in labels(len(columns), count, seed, distinct))
        parallel = False
    elif distinct or len(terms) != count:
        raise ValueError("inconsistent analytic evaluation coverage")
    elif parallel is None:
        # The caller's pattern-level parallelism can be off even on a very
        # large one-pattern plan. Size the schedule independently.
        parallel = count >= 512
    method = _schedule_sum if parallel else _literal_sum
    total_re, total_im, error = method(columns, errors, terms)
    return {"real": str(total_re), "imag": str(total_im),
            "denominator_bits": Q + DEGREE*7,
            "error_numerator": str(error), "error_denominator_bits": ERROR_BITS}


def oracle(rows, patterns, count, seed, jets=None, *, distinct=False, parallel=False, terms=None):
    if jets is None:
        if terms is not None:
            raise ValueError("private schedules require analytic inputs")
        # Use contiguous inputs so child processes do not dirty pages of
        # per-amplitude Python object headers as they read each scalar.
        re, im, radii = (array.array("q") for _ in range(3))
        phases = bytearray()
        for r in range(rows):
            x, y, phase = amplitude(seed, r)
            re.append(x)
            im.append(y)
            phases.append(phase)
            radii.append(abs(x) + abs(y))
        grouped = _ranges(_each, range(len(patterns)),
                          (_geometric, (patterns, (re, im, phases, radii))), parallel)
        columns, errors, poles = zip(*grouped)
        return b"".join(map(encode, columns)), _geometric_outer(poles, errors, count, seed, distinct)
    if isinstance(jets[0], (bytes, bytearray)):
        calculated = _ranges(_packed_physical, range(len(patterns)), (rows, patterns, *jets), parallel)
    else:
        values, errors = jets
        if len(values) != rows or len(errors) != rows:
            raise ValueError("jet coverage mismatch")
        calculated = [_physical(pattern, values, errors) for pattern in patterns]
    columns, errors = zip(*calculated)
    return b"".join(map(encode, columns)), direct(columns, errors, count, seed, distinct, terms)
