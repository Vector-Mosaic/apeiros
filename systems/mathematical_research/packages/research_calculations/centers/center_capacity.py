"""Forecast simultaneous full Cartesian centers inside the selected guest."""
from __future__ import annotations

import argparse
import errno
import json
import os
from pathlib import Path
import shutil
import sys

if __package__:
    from .. import guest_capacity
    from . import geometry as geo
else:
    import geometry as geo
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    try:
        import guest_capacity
    finally:
        sys.path.pop(0)

MATRIX = geo.ROWS * geo.COLUMNS * geo.WIDTH
# Observed peak of one active native center on the workstation worker, including
# charged cache. Price additional schedule and pattern storage separately.
SINGLE = 1_470_017_536
SELECTORS = 4 * geo.SUPPORT
ROW = geo.COLUMNS * geo.WIDTH


def cost(plan):
    """Estimates, including live materialization, for one planned contribution."""
    payload, _, patterns, terms = plan
    # Python arrays of selectors, materialized request and native selectors.
    # Include the exact answer and the independent coefficient representation.
    schedule = len(payload) + terms * geo.TERM.size
    if geo.batch_method(patterns, fixed=True) == "tensor-fused":
        # The producer hands off at most one additional 2048-row block
        # to the file cache at a time. The verifier compares that same
        # file, then the moment workers map the requested rows. Masks,
        # radius totals and the parsed schedule are additional memory.
        ram = SINGLE + 2*schedule + terms*2400 + patterns*(ROW + 1024) + min(patterns, 2048)*ROW
        disk = 2*MATRIX + geo.ROWS*128 + patterns*(112 + ROW) + schedule
        return ram, disk
    # The independent checker scatters signed references in each active
    # process. Include the per-wire list heads and the cost of separate
    # interpreters. Allow for pointer arrays and decoded answers per
    # pattern. The coordinator validates the signed JSON. The independent
    # calculation reads it again. The increments include observed transient
    # copies on complete 8,192-pattern and 364,484-term worker runs.
    processes = min(patterns, len(os.sched_getaffinity(0)))
    scratch = processes * (geo.ROWS*64 + (4 << 20))
    per_pattern = 3*SELECTORS + 2*ROW + 10*geo.SUPPORT + (64 << 10)
    ram = SINGLE + scratch + patterns*per_pattern + 2*schedule + terms*2400
    # Each center ultimately occupies a compact receipt. Active work needs
    # checked blocks plus either a contraction request or a transfer archive.
    # Allow for per-row radii, block manifests and the bound permutation.
    disk = 2*MATRIX + geo.ROWS*128 + patterns*(SELECTORS + ROW + 4) + schedule
    return ram, disk


def live_private_bytes():
    """Credit anonymous RAM already in use by this isolated coordinator's children."""
    # Only inspect our own process tree. Shared inherited pages get a
    # proportional charge. Hidden procfs entries cannot confer extra capacity.
    pending = [os.getpid()]
    seen = set(pending)
    size = 0
    while pending:
        pid = pending.pop()
        root = Path("/proc") / str(pid)
        try:
            children = (root / "task" / str(pid) / "children").read_text().split()
            for value in children:
                child = int(value)
                if child not in seen:
                    pending.append(child)
                    seen.add(child)
            if pid != os.getpid():
                with (root / "smaps_rollup").open() as f:
                    for line in f:
                        if line.startswith("Pss_Anon:"):
                            size += int(line.split()[1])*1024
                            break
        except OSError:
            continue
    return size


def headroom(active, out):
    limits = guest_capacity.limits()
    address = limits.pop("addressSpace", None)
    free = min(limits.values())
    space = shutil.disk_usage(out).free
    ram = disk = 0
    for plan in active.values():
        a, b = cost(plan)
        ram += a
        disk += b
    if active:
        ram -= min(ram, live_private_bytes())
    return dict(memoryAvailableBytes=free, guestFreeBytes=space, addressSpaceBytes=address,
                committedMemoryBytes=ram, committedScratchBytes=disk)


def admit(plans, room):
    memory = room["memoryAvailableBytes"] - room["committedMemoryBytes"]
    disk = room["guestFreeBytes"] - room["committedScratchBytes"]
    address = room["addressSpaceBytes"]
    for index, plan in enumerate(plans):
        ram, scratch = cost(plan)
        if disk < scratch:
            return index, "disk"
        if ram > memory or (address is not None and ram > address):
            return index, "memory"
        memory -= ram
        disk -= scratch
    return len(plans), None


def capacity(plans, active, out):
    slots, reason = admit(plans, headroom(active, out))
    if not slots and not active and reason == "disk":
        raise OSError(errno.ENOSPC, "insufficient guest space for a full center")
    return slots


def estimate(plans, out):
    room = headroom({}, out)
    slots, limiting = admit(plans, room)
    sizes = [cost(plan) for plan in plans]
    return dict(**room, centers=len(plans), rowsPerCenter=geo.ROWS, initialCenters=slots,
                limitingResource=limiting, largestCenterMemoryBytes=max(m for m, _ in sizes),
                largestCenterScratchBytes=max(d for _, d in sizes),
                initialMemoryBytes=sum(m for m, _ in sizes[:slots]),
                initialScratchBytes=sum(d for _, d in sizes[:slots]),
                allCentersMemoryBytes=sum(m for m, _ in sizes),
                allCentersScratchBytes=sum(d for _, d in sizes),
                scope="Active centers on this guest. Check retained receipts, unrelated activity and physical backing space separately.")


if __name__ == "__main__":
    import stream
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", type=Path, required=True, help="validated level90-batch.v1 input")
    args = parser.parse_args()
    print(json.dumps(estimate(stream.parse_batch(args.batch.read_bytes(), compact=True), Path.cwd())))
