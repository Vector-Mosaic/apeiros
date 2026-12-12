"""Estimate staging memory before allocating trace indexes or materializing jobs."""

from __future__ import annotations

from dataclasses import replace
import os
from pathlib import Path
import resource
import sys

from native import STRIDE, index_cells, require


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
    return dict(denseBytes=dense, sparseBytesUpper=sparse, traceBlocks=blocks,
                maskWordsUpper=words, primeCountUpper=primes)


def record_bytes(job_type):
    # Sizes from this interpreter. The numerical result is a small dictionary
    # retained alongside each job in addition to the lists of references.
    item = job_type(1, 8, "coefficients", 2**35, 2**35+1, 2048)
    fields = dict(left=2**200, right=2**200, payload="a"*64)
    size = sys.getsizeof
    return (size(item) + size(vars(item)) + sum(size(x) for x in vars(item).values())
            + size(fields) + sum(size(x) for x in fields.values())
            + size({item: fields}) - size({}) + size([item]) - size([]))


def row(c, degree, args, record_size):
    shape = index_shape(c.P, args.trace_span)
    # First 65535 bins have width one. From 2^16 through 2^30 each
    # doubling interval contains at most 32768 starts, then width is 32768.
    bins = min(c.T, 65535 + 14*32768 + ceildiv(c.T, 32768))
    blocks = (shape["traceBlocks"] + ceildiv(c.T-c.P, 4 << 20)
              + c.T//args.term_span + bins//2048 + 1)
    return dict(label=c.d, degree=degree, P=c.P, T=c.T, **shape,
                checkpointRecordsUpper=blocks, estimatedMetadataBytes=blocks*record_size)


def batch(rows, schedule, args):
    team = min(args.lanes, args.workers)
    if schedule == "dynamic":
        simultaneous = len(rows)
        threads = args.workers
        gp = 1
    elif schedule == "groups":
        simultaneous = min(len(rows), args.workers // team)
        threads = team * simultaneous
        gp = simultaneous
    else:
        simultaneous, threads, gp = 1, team, 1
    dense = sum(sorted((r["denseBytes"] for r in rows), reverse=True)[:simultaneous])
    sparse = sum(sorted((r["sparseBytesUpper"] for r in rows), reverse=True)[:simultaneous])
    # Coefficient/residual int64 arrays or the return copy, plus the
    # moment byte buffers. Trace output, raw copy and payload may coexist.
    chunk = min(max(r["T"] for r in rows), args.term_span+32767)
    trace = min(max(r["P"] for r in rows), args.trace_span)
    moments = min(chunk, 2048)*STRIDE[rows[0]["degree"]]
    buffers = max(16*chunk, 8*chunk + 3*moments, 6*trace)
    # Thread-local scalar and eight-lane Jacobian/PRE arrays in hasse.hpp.
    scratch = 1500 * 4 * 8 * (1+8)
    working = max(gp*64000000, threads*(buffers+scratch))
    return dict(labels=[r["label"] for r in rows], degree=rows[0]["degree"],
                simultaneous=simultaneous, lanes=threads, workingBytes=working,
                denseBytes=dense, sparseBytesUpper=sparse)


def forecast(curves, fallback, args, job_type, observed=None):
    """Resident data estimate for primary and every requested fallback together."""
    observations = limits() if observed is None else observed
    available = min(observations.values())
    record_size = record_bytes(job_type)
    groups = []
    for group in [curves[:args.priority], curves[args.priority:]]:
        if group:
            groups.append([row(c, args.degree, args, record_size) for c in group])
        rescue = [replace(c, P=fallback[c.d], T=fallback[c.d]) for c in group if c.d in fallback]
        if rescue:
            groups.append([row(c, 8, args, record_size) for c in rescue])
    rows = [r for group in groups for r in group]
    meta = sum(r["estimatedMetadataBytes"] for r in rows)
    def projection(schedule):
        batches = [batch(group, schedule, args) for group in groups]
        peaks = {}
        for layout, field in [("dense", "denseBytes"), ("sparse", "sparseBytesUpper")]:
            peaks[layout] = meta + max(s[field]+s["workingBytes"] for s in batches)
        return batches, peaks
    batches, peaks = projection(args.schedule)
    if args.layout == "auto":
        chosen = "dense" if peaks["dense"] <= available else min(peaks, key=peaks.get)
    else:
        chosen = args.layout
    return dict(availableBytes=available, observed=observations, estimatedPeakBytes=peaks[chosen],
                fits=peaks[chosen] <= available, layout=chosen, schedule=args.schedule,
                byLayoutBytes=peaks, serialByLayoutBytes=projection("serial")[1],
                estimatedMetadataBytes=meta, batches=batches, rows=rows)


def check_memory(plan):
    require(plan["fits"],
            f"{plan['layout']} {plan['schedule']} needs an estimated {plan['estimatedPeakBytes']} bytes, "
            f"{plan['availableBytes']} currently available. See estimate for serial and sparse alternatives.")
