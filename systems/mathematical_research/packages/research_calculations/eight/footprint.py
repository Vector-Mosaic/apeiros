"""Estimate working memory before allocating trace indexes or materializing jobs."""

from __future__ import annotations

from dataclasses import replace
from math import isqrt
import os
from pathlib import Path
import resource
import sys

from native import STRIDE, index_cells, require, trace_capacity, trace_width
from twists import family_key, resident_sources


def ceildiv(n, d):
    return (n + d - 1)//d


def limits() -> dict[str, int]:
    """Guest available RAM, visible cgroup v2 ceilings and finite AS limit."""
    info = Path("/proc/meminfo").read_text().splitlines()
    observations = {"guest": 1024*next(int(v.split()[1]) for v in info if v.startswith("MemAvailable:"))}
    root = Path("/sys/fs/cgroup")
    cg = root
    for line in Path("/proc/self/cgroup").read_text().splitlines():
        if line.startswith("0::/"):
            key = Path(line[4:])
            if not key.is_absolute() and ".." not in key.parts and (root/key).is_dir():
                cg = root/key
            break
    while True:
        try:
            bound = (cg / "memory.max").read_text().strip()
            if bound != "max":
                used = int((cg / "memory.current").read_text())
                stat = dict(line.split() for line in (cg / "memory.stat").read_text().splitlines())
                reclaimable = int(stat.get("inactive_file", 0))
                left = int(bound) - max(0, used-reclaimable)
                observations["cgroup"] = min(max(0, left), observations.get("cgroup", int(bound)))
        except (FileNotFoundError, PermissionError):
            pass
        if cg == root:
            break
        cg = cg.parent
    addr, _ = resource.getrlimit(resource.RLIMIT_AS)
    if addr != resource.RLIM_INFINITY:
        pages = int(Path("/proc/self/statm").read_text().split()[0])
        observations["addressSpace"] = max(0, addr - pages*os.sysconf("SC_PAGE_SIZE"))
    return observations


def index_shape(p, span):
    blocks = ceildiv(p-1, span)
    dense = 4*index_cells(p)
    # Rosser and Schoenfeld (1962), (3.6), pi(p) < 1.25506 p/log(p).
    # 0.69 floor(log2 p) <= log(p). Also only odd slots and 2 are possible.
    primes = min(index_cells(p), 126*p//(69*(p.bit_length()-1)))
    # A block starts at 2+j*span. At most (span+1)//2 odd slots
    # and the special slot for 2. Round each block to 64-bit words.
    words = blocks * ceildiv((span+1)//2, 64) + 1
    sparse = 32*blocks + 12*words + 4*primes
    # 480 units modulo 2310. Bound the partial period by both its
    # length and the full count. Omit 1 and add back up to five primes.
    candidates = 480*(p//2310) + min(480, p%2310) + 4
    # Round per block. Even an empty block has one 40-byte rank group.
    groups = candidates//256 + blocks
    value_words = (min(primes, candidates) + 2*blocks)//3
    packed = 24*blocks + 40*groups + 8*value_words
    return dict(denseBytes=dense, sparseBytesUpper=sparse, traceBlocks=blocks,
                packedBytesUpper=packed, maskWordsUpper=words, primeCountUpper=primes)


def record_bytes(job_type):
    # Sizes from this interpreter. The numerical result is a small dictionary
    # retained alongside each job in addition to the lists of references.
    item = job_type(1, 8, "coefficients", 2**35, 2**35+1, 2048)
    fields = dict(left=2**200, right=2**200, payload="a"*64)
    size = sys.getsizeof
    return (size(item) + size(vars(item)) + sum(size(x) for x in vars(item).values())
            + size(fields) + sum(size(x) for x in fields.values())
            + size({item: fields}) - size({}) + size([item]) - size([]))


def group_entry_bytes():
    # The file name and signature can be shared. Price one per entry so a
    # directory containing only singleton groups also has room to reopen.
    size = sys.getsizeof
    stamp = (1 << 40, 1 << 63, 1 << 62, 1 << 62, 1 << 48)
    location = ("0"*64+".pack", stamp, 1 << 48, 1 << 27)
    return (size({0: 0}) - size({}) + size("0"*255) + size(location)
            + sum(map(size, location)) + sum(map(size, stamp)))


def row(c, degree, args, record_size, related=False):
    shape = index_shape(c.P, args.trace_span)
    # First 65535 bins have width one. From 2^16 through 2^30 each
    # doubling interval contains at most 32768 starts, then width is 32768.
    bins = min(c.T, 65535 + 14*32768 + ceildiv(c.T, 32768))
    blocks = (shape["traceBlocks"] + ceildiv(c.T-c.P, 4 << 20)
              + c.T//args.term_span + bins//2048 + 1)
    # A derived block also retains its source identity. Each active
    # transform has at most 64 KiB of residue bytes. Include earlier
    # transforms retained through a priority or fallback boundary.
    sharing = (shape["traceBlocks"] * sys.getsizeof("a"*64) + 65536) if related else 0
    # Budget every block at the final width, including any that can
    # actually be reconstructed from a donor. Each pads by at most 7 bits.
    trace_bytes = (trace_width(c.P+1)*shape["primeCountUpper"] + 7*shape["traceBlocks"])//8
    return dict(label=c.d, degree=degree, P=c.P, T=c.T, **shape,
                tracePayloadBytesUpper=trace_bytes, momentPayloadBytesUpper=bins*STRIDE[degree],
                checkpointRecordsUpper=blocks, estimatedMetadataBytes=blocks*record_size+sharing)


def packed_peak(curves, rows):
    """Bound all simultaneous families, including any subset admitted to fallback."""
    sources = resident_sources(curves)
    groups = {}
    for c, r in zip(curves, rows, strict=True):
        groups.setdefault(sources.get(c.d, c).d, []).append((c, r))
    total = 0
    for family in groups.values():
        # Any one member might become the largest if others skip fallback.
        # Bound its full table plus all other views, for every possible leader.
        largest_bad = max(len(c.bad) for c, _ in family)
        extra = views = 0
        for c, r in family:
            n = largest_bad + len(c.bad) + 2
            view = 24*r["traceBlocks"] + 8*(r["primeCountUpper"]//64) + 24*n
            views += view
            extra = max(extra, r["packedBytesUpper"]-view)
        total += views + extra
    return total, {k: v.d for k, v in sources.items()}


def batch(curves, rows, schedule, args):
    team = min(args.lanes, args.workers)
    if schedule == "dynamic":
        simultaneous = len(rows)
        threads = args.workers
        gp = min(simultaneous, threads)
    elif schedule == "groups":
        simultaneous = min(len(rows), args.workers // team)
        threads = team * simultaneous
        gp = simultaneous
    else:
        simultaneous, threads, gp = 1, team, 1
    def peak(field):
        return sum(sorted((r[field] for r in rows), reverse=True)[:simultaneous])
    # Fused int64 temporary arrays use at most one 32768-position tile.
    # Each odd prime through 262143 can contribute one 32-byte record.
    # The peak also covers the unfused prefix and verification calls.
    chunk = min(max(r["T"] for r in rows), args.term_span+32767)
    trace = min(max(r["P"] for r in rows), args.trace_span)
    moments = min(chunk, 2048)*STRIDE[rows[0]["degree"]]
    tile = min(16*chunk, 16*32768 + 32*(23000-1))
    # An eligible packed fused call carries one rank per possible
    # residual multiplier, including the unused slot at zero.
    cursors = 4*(isqrt(max(r["T"] for r in rows))+1) if chunk >= 32768 else 0
    # Allow five full int32 arrays for source, transformation, suffix
    # and framing temporaries, plus one byte per odd sieve candidate.
    trace_buffers = 20*trace_capacity(trace) + ceildiv(trace, 2)
    buffers = max(tile + moments + cursors, 3*moments, trace_buffers, 16*(1 << 18))
    # Thread-local scalar and eight-lane Jacobian/PRE arrays in hasse.hpp.
    scratch = 1500 * 4 * 8 * (1+8)
    working = threads*scratch + max(gp*64000000, threads*buffers)
    packed, sources = peak("packedBytesUpper"), {}
    if schedule == "dynamic" and args.trace_reuse == "auto":
        packed, sources = packed_peak(curves, rows)
    return dict(labels=[r["label"] for r in rows], degree=rows[0]["degree"],
                simultaneous=simultaneous, lanes=threads, workingBytes=working,
                denseBytes=peak("denseBytes"), sparseBytesUpper=peak("sparseBytesUpper"),
                packedBytesUpper=packed, packedSources=sources)


INDEX_FIELDS = {"dense": "denseBytes", "sparse": "sparseBytesUpper", "packed": "packedBytesUpper"}


def fit_batches(curves, rows, args, field, budget):
    """Split only when the simultaneous group exceeds observed memory.

    Keep the largest member of each family first so every trace dependency
    is either in the current batch or already committed. No thread is
    reserved for another group. A single oversized row still fails preflight.
    """
    sources = resident_sources(curves) if args.trace_reuse == "auto" else {}
    families = {}
    for c, r in sorted(zip(curves, rows, strict=True), key=lambda x: x[0].P, reverse=True):
        families.setdefault(sources.get(c.d, c).d, []).append((c, r))
    selected, records, current = [], [], None
    for group in families.values():
        for c, r in group:
            candidate = batch(selected + [c], records + [r], "dynamic", args)
            if current and candidate[field] + candidate["workingBytes"] > budget:
                yield current
                selected, records = [], []
                candidate = batch([c], [r], "dynamic", args)
            selected.append(c)
            records.append(r)
            current = candidate
    if current:
        yield current


def forecast(curves, fallback, args, job_type, observed=None):
    """Resident data estimate for primary and every requested fallback together."""
    observations = limits() if observed is None else observed
    available = min(observations.values())
    record_size = record_bytes(job_type)
    if args.checkpoints == "grouped":
        record_size += group_entry_bytes()
    families = {}
    for c in curves:
        key = family_key(c)
        families[key] = families.get(key, 0) + 1
    def related(c, rescue=False):
        return args.trace_reuse == "auto" and (rescue or families[family_key(c)] > 1)
    groups = []
    for group in [curves[:args.priority], curves[args.priority:]]:
        if group:
            groups.append((group, [row(c, args.degree, args, record_size, related(c)) for c in group]))
        rescue = [replace(c, P=fallback[c.d], T=fallback[c.d]) for c in group if c.d in fallback]
        if rescue:
            groups.append((rescue, [row(c, 8, args, record_size, related(c, True)) for c in rescue]))
    rows = [r for _, group in groups for r in group]
    meta = sum(r["estimatedMetadataBytes"] for r in rows)
    def projection(schedule):
        batches = [batch(items, group, schedule, args) for items, group in groups]
        peaks = {}
        for layout, field in INDEX_FIELDS.items():
            peaks[layout] = meta + max(s[field]+s["workingBytes"] for s in batches)
        return batches, peaks
    batches, peaks = projection("dynamic" if args.schedule == "auto" else args.schedule)
    if args.layout == "auto":
        # Dense indexing is fast for small tables. Once the tables dominate
        # the working buffers, use compact lookup to keep room for other
        # curves. In long fused calls a packed table can advance residual
        # prime ranks in order. Twist families can also share one index.
        dense_small = all(s["denseBytes"] <= s["workingBytes"] for s in batches)
        shared = any(s["packedSources"] for s in batches)
        streaming = any(r["P"] > isqrt(r["T"]) and
                        min(r["T"], args.term_span) >= max(32768, isqrt(r["T"])+1) for r in rows)
        compact = ["packed", "sparse"] if shared or streaming else ["sparse", "packed"]
        order = ["dense", *compact] if dense_small else [*compact, "dense"]
        chosen = next((k for k in order if peaks[k] <= available), min(peaks, key=peaks.get))
    else:
        chosen = args.layout
    peak = peaks[chosen]
    if args.schedule == "auto" and peak > available:
        field = INDEX_FIELDS[chosen]
        batches = [part for group, records in groups
                   for part in fit_batches(group, records, args, field, available-meta)]
        peak = meta + max(s[field] + s["workingBytes"] for s in batches)
    return dict(availableBytes=available, observed=observations, estimatedPeakBytes=peak,
                fits=peak <= available, layout=chosen, schedule=args.schedule,
                checkpoints=args.checkpoints,
                traceReuse=args.trace_reuse, traceSpan=args.trace_span, termSpan=args.term_span,
                byLayoutBytes=peaks, serialByLayoutBytes=projection("serial")[1],
                estimatedMetadataBytes=meta, batches=batches, rows=rows,
                checkpointPayloadBytesUpper=sum(r["tracePayloadBytesUpper"] +
                                                r["momentPayloadBytesUpper"] for r in rows))


def check_memory(plan):
    require(plan["fits"],
            f"{plan['layout']} {plan['schedule']} needs an estimated {plan['estimatedPeakBytes']} bytes, "
            f"{plan['availableBytes']} currently available. See estimate for serial and compact alternatives.")
