"""Read-only audit of completed staged blocks and the independent GP frontier."""

from __future__ import annotations

import argparse
from array import array
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
import fcntl
import hashlib
import json
import mmap
import multiprocessing
from multiprocessing.connection import wait
import os
from pathlib import Path
import signal
import tempfile
import threading
import time

from block_groups import BlockGroups
from controls import reference_moments
from footprint import limits, record_bytes, row as footprint_row
from native import (Native, SCALE, STRIDE, TRACE_ENCODING, curves_from, gp_check, hash_bytes, hash_file,
                    last_complete, read_rows, require)
from replay import (PROGRAM, Job, canonical, plan, private_read, publish, source_pin, stream_hash,
                    teams, trace_links, trace_origin, trace_summary)
from tail import wheel_bound


class Progress:
    """A single new, job-owned mirror outside the read-only evidence."""

    def __init__(self, args, tick, total):
        self.path = getattr(args, "progress_file", None)
        self.started, self.total, self.completed = tick, total, 0
        self.previous = None
        if self.path is not None:
            destination = self.path.resolve()
            require(self.path.parent.is_dir() and not self.path.is_symlink() and
                    not destination.is_relative_to(args.state.resolve()) and
                    destination not in {p.resolve() for p in
                                        (args.lib, args.curves, args.bad, args.fallback) if p},
                    "audit progress aliases a protected path")
            self.path = destination
            self.write("running")

    def write(self, status):
        if self.path is None:
            return
        data = canonical(dict(unit="audited_curves", completed=self.completed, total=self.total,
                              elapsedSeconds=round(time.monotonic()-self.started, 6),
                              status=status)) + b"\n"
        if self.previous is None:
            # Publish the complete first record exclusively. A prior file,
            # including another audit's progress, must never be replaced.
            with tempfile.NamedTemporaryFile(dir=self.path.parent) as tmp:
                tmp.write(data)
                tmp.flush()
                os.fsync(tmp.fileno())
                os.link(tmp.name, self.path)
        else:
            require(private_read(self.path, 65536) == self.previous, "audit progress path changed")
            publish(self.path, data)
        self.previous = data

    def row(self):
        self.completed += 1
        self.write("running")


def member(state, identity, job, *, decoder, compact=False):
    data = state.read(job.name) if isinstance(state, BlockGroups) else private_read(state / "blocks" / job.name)
    require(data[:32] == hashlib.sha256(memoryview(data)[32:]).digest(), "corrupt block digest")
    split = data.index(b"\n", 32)
    record = json.loads(data[32:split])
    payload = data[split+1:]
    require(record["job"] == asdict(job) and record["run"] == identity, "block identity mismatch")
    if compact:
        require(not payload, "unexpected copy of covered trace data")
    else:
        if decoder is not None and job.phase == "primes":
            payload = decoder.decode_traces(job.lo, job.end, record["result"]["count"], payload)
        require(hash_bytes(payload) == record["result"]["payload"], "block payload mismatch")
    return record["result"], payload


def ordered(pool, compare, items, workers):
    # Keep a bounded set of futures even for a multi-billion-term
    # calculation. Return each result in its original numerical order.
    if workers == 1:
        yield from map(compare, items)
        return
    it = iter(items)
    pending = deque()
    for _ in range(workers):
        item = next(it, None)
        if item is None:
            break
        pending.append(pool.submit(compare, item))
    while pending:
        result = pending.popleft().result()
        item = next(it, None)
        if item is not None:
            pending.append(pool.submit(compare, item))
        yield result


def references(row, curves, native, window):
    c = replace(curves[row["label"]], P=row["P"], T=row["T"])
    degree = row["degree"]
    require(degree in (3, 8) and (degree == 3 or c.P == c.T), "unsupported frontier")
    c.validate()
    start = max(2, c.P-window+1)
    kmax = c.T//(c.P+1)
    prefix = max(kmax, min(c.P, 98304))
    expected, high = gp_check(c, prefix, [(start, c.P+1)])
    gp_bytes = array("q", expected).tobytes()
    require(row["verifiedPrefix"] == min(98304, c.P) and
            hash_bytes(gp_bytes[:8*row["verifiedPrefix"]]) == row["referenceSha256"],
            "independent GP prefix differs")
    gp_primes = array("i", high).tobytes()
    require(len(high) == native.pi(c.P)-native.pi(start-1), "GP frontier count mismatch")
    last = last_complete(1, c.T+1, prefix+1)
    reference = reference_moments(array("q", expected[:last-1]), 1, degree)
    return c, start, last, gp_bytes, gp_primes, reference


def audit_one(state, manifest, identity, row, ref, native, workers, pool, link, check_stop):
    c, start, last, gp_bytes, gp_primes, reference = ref
    degree = row["degree"]
    jobs = plan(c, degree, manifest["traceSpan"], manifest["termSpan"])
    decoder = native if "traceEncoding" in manifest else None
    sharing = trace_summary(link, native)
    require({k: row[k] for k in ("traceSource", "sharedPrimes") if k in row} == sharing,
            "wrong trace source or frontier")

    def check(job):
        check_stop()
        origin = trace_origin(job, link, manifest["traceSpan"])
        compact = (origin is not None and manifest.get("traceStorage") == "one-hop-v1"
                   and link[1].source.P >= c.P)
        item, raw = member(state, identity, job, decoder=decoder, compact=compact)
        if origin:
            prior, source = member(state, identity, origin, decoder=decoder)
            require(item.get("derivedFrom") == source_pin(origin, prior), "wrong source checkpoint")
            through = min(job.end, origin.end)
            shared = link[1].apply(job.lo, through, source, source_end=origin.end)
            if compact:
                require(hash_bytes(shared) == item["payload"], "reconstructed trace digest differs")
                raw = shared
            else:
                require(raw.startswith(shared) and len(shared) == 4*native.count(job.lo, through),
                        "shared prime prefix mismatch")
        else:
            require("derivedFrom" not in item, "unexpected source checkpoint")
        sample = b""
        if job.phase == "primes":
            count = native.count(job.lo, job.end)
            require(4*count == len(raw) and count == item["count"], "wrong prime block size")
            if job.end > start:
                sample = raw
        elif job.phase == "coefficients":
            require(len(raw) == job.bins * STRIDE[degree], "wrong moment block size")
            bounds = native.weighted(c, job.lo, job.end, degree, raw)
            require(bounds == (item["left"], item["right"]), "moment recontraction mismatch")
            if job.lo < last:
                sample = raw
        else:
            n = bound = 0
            at = job.lo
            while at < job.end:
                end = min(job.end, c.T//(c.T//at)+1, at + min(262144, max(at//512, 1)))
                count, allowance = native.omitted(c, at, end, gp_bytes)
                n += count
                bound += allowance
                at = end
            require(not raw and (n, bound) == (item["count"], item["error"]),
                    "missing-prime bound mismatch")
        return item, sample

    digest = hashlib.sha256()
    positions = {"primes": 2, "coefficients": 1, "omitted": c.P+1}
    trace_window, moment_prefix = bytearray(), bytearray()
    count = omitted = error = left = right = bin_count = vectorized = retries = 0
    for job, (item, sample) in zip(jobs, ordered(pool, check, jobs, workers), strict=True):
        require(job.lo == positions[job.phase] and job.lo < job.end, "gap or duplicate block")
        positions[job.phase] = job.end
        digest.update(canonical([job.phase, job.lo, job.end, item["payload"]]))
        if job.phase == "primes":
            count += item["count"]
            vectorized += item["vectorized"]
            retries += item["additionalProbes"]
            trace_window.extend(sample)
        elif job.phase == "coefficients":
            left += item["left"]
            right += item["right"]
            bin_count += job.bins
            moment_prefix.extend(sample)
        else:
            omitted += item["count"]
            error += item["error"]
    require(positions == {"primes": c.P+1, "coefficients": c.T+1, "omitted": c.T+1},
            "incomplete phase coverage")
    require(count == row["includedPrimes"] == native.pi(c.P) and omitted == row["omittedPrimes"] and
            count + omitted == native.pi(c.T), "prime count discrepancy")
    require(0 <= vectorized == row["vectorizedPrimes"] <= count-sharing.get("sharedPrimes", 0)
            and 0 <= retries == row["additionalProbes"], "wrong direct trace statistics")
    require(len(trace_window) >= len(gp_primes) and
            trace_window[len(trace_window)-len(gp_primes):] == gp_primes, "independent GP frontier disagrees")
    require(moment_prefix[:len(reference)] == reference, "independent GP moment prefix disagrees")
    require(digest.hexdigest() == row["blocksSha256"] and bin_count == row["binCount"],
            "wrong ordered digest or bin count")

    tail = native.remainder(c)
    if manifest.get("tailPolicy", "divisor") == "wheel30":
        wheel = wheel_bound(c)
        require(str(tail) == row["divisorNumerator"] and str(wheel) == row["wheelNumerator"],
                "alternate tail bound mismatch")
        tail = min(tail, wheel)
    lo, hi = left-error-tail, right+error+tail
    expected_decision = "positive" if lo > 0 else "negative" if hi < 0 else "inconclusive"
    require(row["denominator"] == str(SCALE) and row["signedNumerators"] == list(map(str, (left, right))) and
            row["omissionNumerator"] == str(error) and row["tailNumerator"] == str(tail) and
            row["enclosureNumerators"] == list(map(str, (lo, hi))) and row["decision"] == expected_decision,
            "reported enclosure or decision mismatch")
    return dict(label=c.d, blocks=len(jobs), degree=degree, primes=count, momentBins=bin_count, **sharing,
                independentPrefixTerms=last-1, gpFrontier=[start,c.P], gpFrontierPrimes=len(gp_primes)//4,
                decision=expected_decision)


def curve_slots(rows, curves, manifest, workers):
    # Each simultaneous curve has a 64 MB GP stack and its own block
    # plan. The block pools below divide a single worker allowance.
    if workers == 1 or len(rows) == 1 or len(os.listdir("/proc/self/task")) != 1:
        return 1
    spans = argparse.Namespace(trace_span=manifest["traceSpan"], term_span=manifest["termSpan"])
    size = record_bytes(Job)
    plans = (footprint_row(replace(curves[r["label"]], P=r["P"], T=r["T"]),
                           r["degree"], spans, size) for r in rows)
    largest = max(plan["estimatedMetadataBytes"] for plan in plans)
    return min(len(rows), workers, max(1, min(limits().values()) // (64000000 + largest)))


def audit_rows(rows, workers, slots, verify, progress):
    """Keep Python reference arithmetic and FLINT precision local to a curve.

    Fork before starting any threads. Private pipes work in the installed
    Goal with read-only /dev/shm. Only the parent publishes progress, and
    only small summaries cross process boundaries in a successful audit.
    """
    context = multiprocessing.get_context("fork")
    stopped = mmap.mmap(-1, 1)
    running = {}
    result = [None] * len(rows)
    # Start large rows first. Preserve report order independently of
    # completion order, including a fallback for a repeated curve label.
    pending = iter(sorted(range(len(rows)), key=lambda i: rows[i]["T"], reverse=True))

    def request_stop(*_):
        stopped[0] = 1

    def check_stop():
        if stopped[0]:
            raise InterruptedError("audit interrupted")

    def child(out, readers, index, count):
        # Only the parent keeps the reading ends, including for siblings.
        for reader in readers:
            reader.close()
        with out:
            try:
                value = verify(rows[index], count, check_stop)
            except Exception as error:
                message = None, error
            else:
                message = value, None
            if not stopped[0]:
                out.send(message)

    def launch(count):
        check_stop()
        index = next(pending, None)
        if index is None:
            return
        reader, writer = context.Pipe(duplex=False)
        with writer:
            process = context.Process(target=child, args=(writer, [*running, reader], index, count))
            process.start()
        running[reader] = process, index, count

    # The managed launcher may signal the parent alone. Finish an active
    # GP call or bounded checks, then reap every reader before it archives
    # committed numerical state. An interrupted audit always starts afresh.
    handlers = {}
    try:
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM):
                handlers[sig] = signal.signal(sig, request_stop)
        if slots == 1:
            for index, row in enumerate(rows):
                result[index] = verify(row, workers, check_stop)
                check_stop()
                progress.row()
            return result

        base, extra = divmod(workers, slots)
        for i in range(slots):
            launch(base + (i < extra))
        while running:
            for reader in wait(running):
                process, index, count = running[reader]
                try:
                    value, error = reader.recv()
                except EOFError as exc:
                    check_stop()
                    raise RuntimeError("audit child exited without a result") from exc
                process.join()
                require(process.exitcode == 0, "audit child failed")
                del running[reader]
                reader.close()
                process.close()
                check_stop()
                if error is not None:
                    raise error
                result[index] = value
                progress.row()
                launch(count)
        return result
    finally:
        if running:
            request_stop()
            for reader in running:
                reader.close()
            for process, _, _ in running.values():
                process.join()
                process.close()
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
        stopped.close()


def audit(args):
    tick = time.monotonic()
    state = args.state
    require(not state.is_symlink() and not (state / "blocks").is_symlink(), "unexpected state link")
    manifest = json.loads(private_read(state / "run.json"))
    identity = stream_hash(manifest)
    report = json.loads(private_read(state / "result.json"))
    require(manifest["schema"] == "rh.eight.v1" and report["run"] == identity and
            report["status"] == "completed", "expected a completed eight-curve run")
    require(manifest.get("traceStorage", "full") in ("full", "one-hop-v1"),
            "unknown trace storage scheme")
    checkpoints = manifest.get("checkpoints", "files")
    require(checkpoints in ("files", "grouped") and report.get("checkpoints", "files") == checkpoints,
            "unexpected checkpoint representation")
    require(hash_file(args.lib) == manifest["native"], "use the original numerical library")
    require(hash_file(args.curves) == manifest["models"] and hash_file(args.bad) == manifest["localFactors"],
            "different fixture data")
    require((hash_file(args.fallback) if args.fallback else None) == manifest["fallback"],
            "different fallback input")
    fallback = dict(read_rows(args.fallback, 2)) if args.fallback else {}
    curves = {c.d: c for c in curves_from(args.curves, args.bad)}
    selected = {r["label"]: r for r in manifest["curves"]}
    require(len(selected) == len(manifest["curves"]) and set(selected) == set(curves), "different model set")
    primary = {r["label"]: r for r in report["results"] if r["degree"] == manifest["degree"]}
    require(set(primary) == set(selected), "missing primary row")
    needed = {(d,manifest["degree"]):(m["P"],m["T"]) for d,m in selected.items()}
    for d,m in fallback.items():
        if primary[d]["decision"] == "inconclusive":
            needed[d,8] = m,m
    kernel = Native(args.lib, "scalar")
    require("traceEncoding" not in manifest or
            (manifest["traceEncoding"] == TRACE_ENCODING and hasattr(kernel, "unpack_traces")),
            "unsupported trace encoding or numerical library")
    progress = Progress(args, tick, len(needed))
    try:
        # Independently reconstruct donor choices from physical models and
        # verified frontiers. Never follow a filename supplied by a block.
        links, history = {}, []
        order = [replace(curves[d], P=m["P"], T=m["T"]) for d, m in selected.items()]
        first = manifest["priority"]
        for group in (order[:first], order[first:]):
            if not group:
                continue
            rescue = [replace(c, P=fallback[c.d], T=fallback[c.d]) for c in group
                      if c.d in fallback and (c.d, 8) in needed]
            for degree, batch in ((manifest["degree"], group), (8, rescue)):
                if batch:
                    queues = teams(batch, manifest["schedule"], manifest["workers"], manifest["lanes"])
                    links.update(trace_links(queues, degree, history, kernel, manifest["schedule"],
                                             manifest.get("traceReuse", "direct")))
                    for c in batch:
                        choice = links.get((c.d, degree))
                        if (manifest.get("traceStorage") != "one-hop-v1" or not choice
                                or choice[1].source.P < c.P):
                            history.append((c, degree))
        rows = report["results"]
        for row in rows:
            require(needed.pop((row["label"],row["degree"]), None) == (row["P"], row["T"]),
                    "duplicate, missing or unexpected row")
        require(not needed, "missing result rows")

        # Parse each directory only once, before forking. The inherited
        # index locates raw bytes. Each reader still verifies both digests,
        # the independently reconstructed job, run identity and donor.
        groups = None
        if checkpoints == "grouped":
            spans = argparse.Namespace(trace_span=manifest["traceSpan"], term_span=manifest["termSpan"])
            limit = sum(footprint_row(replace(curves[r["label"]], P=r["P"], T=r["T"]),
                                      r["degree"], spans, 0)["checkpointRecordsUpper"] for r in rows)
            groups = BlockGroups(state / "blocks", max_blocks=limit)
            require(len(groups) == report["total"] and groups.packs == report["checkpointFiles"],
                    "incomplete grouped checkpoint coverage")

        def verify(row, count, check_stop):
            check_stop()
            ref = references(row, curves, kernel, args.window)
            check_stop()
            with ThreadPoolExecutor(max_workers=count) as pool:
                return audit_one(groups if groups is not None else state,
                                 manifest, identity, row, ref, kernel, count, pool,
                                 links.get((row["label"], row["degree"])), check_stop)

        slots = curve_slots(rows, curves, manifest, args.workers)
        summary = audit_rows(rows, args.workers, slots, verify, progress)
        n = sum(r["blocks"] for r in summary)
        require(not needed and n == report["total"] == report["completed"], "incomplete result coverage")
        if groups is None:
            with os.scandir(state / "blocks") as files:
                require(sum(e.name.endswith((".block", ".pack")) for e in files) == n,
                        "unexpected checkpoint count")
        else:
            require(len(groups) == n, "unexpected checkpoint count")
        # Old completed results remain auditable with a newer Python reader.
        # This path never authorizes mutation or continuation of that run.
        same = all(manifest["program"].get(name) == hash_file(Path(__file__).with_name(name))
                   for name in PROGRAM)
    except BaseException:
        progress.write("failed")
        raise
    progress.write("completed")
    return dict(run=identity, status="checked", samePythonDriver=same, blocks=n,
                seconds=time.monotonic()-tick, checks=summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--lib", type=Path, required=True)
    parser.add_argument("--curves", type=Path, required=True)
    parser.add_argument("--bad", type=Path, required=True)
    parser.add_argument("--fallback", type=Path)
    parser.add_argument("--progress-file", type=Path,
                        help="Publish atomic progress at a new private path outside the audited state")
    parser.add_argument("--window", type=int, default=131072, help="Number of positions ending at P")
    parser.add_argument("--workers", type=int, default=len(os.sched_getaffinity(0)))
    options = parser.parse_args()
    require(1 <= options.window <= 1 << 20 and 0 < options.workers <= len(os.sched_getaffinity(0)),
            "invalid audit shape")
    lock = os.open(options.state / ".lock", os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        print(json.dumps(audit(options)))
    finally:
        os.close(lock)
