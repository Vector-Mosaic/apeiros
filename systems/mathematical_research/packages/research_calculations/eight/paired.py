"""Pair portable and AVX-512 reconstruction against independently regenerated PARI streams."""

from __future__ import annotations

from array import array
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import os
from pathlib import Path
import struct
import sys
import shutil

from native import Native, Table, curves_from, gp_check, hash_bytes, hash_file, require

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from choice import Trial, encode, identity


def framed(streams):
    return b"".join(struct.pack("<Q", len(x)) + x for x in streams)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--curves", type=Path, required=True, help="Rows d a1 a2 a3 a4 a6 N P T")
    parser.add_argument("--bad", type=Path, required=True, help="Local d p a_p rows")
    parser.add_argument("--lib", type=Path, required=True, help="Staging-built libeight.so")
    parser.add_argument("--comparator", type=Path, required=True, help="Qualified vm-performance binary")
    parser.add_argument("--prefix", type=int, default=98304, help="Number of exact coefficients per model")
    parser.add_argument("--window", type=int, default=131072, help="Positions per independent high-prime window")
    parser.add_argument("--workers", type=int, default=len(os.sched_getaffinity(0)))
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--evidence", type=Path, help="New evidence file for eight balanced rounds")
    mode.add_argument("--reuse", type=Path, help="Read an existing comparison and recheck the dispatched result")
    args = parser.parse_args()
    require(3 <= args.prefix <= 1 << 21 and 16 <= args.window <= 1 << 20, "invalid pilot shape")
    require(0 < args.workers <= len(os.sched_getaffinity(0)), "invalid numerical lane count")
    if args.evidence:
        require(not args.evidence.exists(), "evidence destination already exists")
    windows = [(2**30, 2**30+args.window), (41226470354-args.window, 41226470354)]
    curves = [replace(c, P=args.prefix, T=args.prefix) for c in curves_from(args.curves, args.bad)]
    implementations = {k: Native(args.lib, k) for k in ["scalar", "ifma"]}

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        def independent(curve):
            values, *high = gp_check(curve, args.prefix, windows)
            return [array("q", values).tobytes(), *(array("i", v).tobytes() for v in high)]
        oracle = framed(s for row in pool.map(independent, curves) for s in row)

        def one(native, curve, segment):
            table = Table(native, curve)
            try:
                if segment is None:
                    rows, _, _ = table.traces(2, args.prefix+1)
                    table.insert(2, args.prefix+1, rows)
                    return table.coefficients(1, args.prefix+1)
                return table.traces(*segment)[0]
            finally:
                table.close()

        def execute(native):
            requested = [pool.submit(one, native, c, w) for c in curves for w in [None, *windows]]
            return framed(f.result() for f in requested)

        trial = Trial(
            comparator=args.comparator.resolve(strict=True),
            inputs=encode([hash_file(args.curves), hash_file(args.bad), windows, args.prefix]),
            versions={"library": identity(args.lib), "gp": identity(Path(shutil.which("gp"))),
                      "bindings": identity(HERE / "native.py"), "experiment": identity(Path(__file__)),
                      "selector": identity(HERE.parent / "choice.py"), "interpreter": identity(Path(sys.executable)),
                      "workers": args.workers},
            shape=f"{len(curves)} curves, {args.prefix} coefficients, 2 x {args.window} high positions",
            meaning="Exact LE int64 a_n and LE int32 a_p streams, uint64 LE byte lengths, input order",
            scope="Per-batch trace generation, index, coefficients, high windows, assembly and GP byte check",
            implementations={k: (lambda v=v: execute(v)) for k,v in implementations.items()},
            baseline="scalar", oracle=oracle, verify=lambda stream: stream,
        )
        if args.evidence:
            evidence = trial.compare()
            with args.evidence.open("xb") as file:
                file.write(encode(evidence))
        else:
            evidence = json.loads(args.reuse.read_bytes())
        selected, actual = trial.execute(evidence["measured"])
    # A stale comparison can select the scalar reference instead. Only
    # the implementation actually executed is reported as the dispatch.
    print(json.dumps({"dispatch": selected, "freshTrial": bool(args.evidence),
                      "checkedSha256": hash_bytes(actual), "bytes": len(actual),
                      "trialSelection": evidence["selection"] if args.evidence else None,
                      "trialSeries": evidence["measured"]["evidence"]["series"] if args.evidence else None}))


if __name__ == "__main__":
    main()
