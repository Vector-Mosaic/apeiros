"""Independent arithmetic checks, scaled GPU vectors and high-window timings."""
from __future__ import annotations

from array import array
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import struct
import time

from native import (Curve, Native, SCALE, STRIDE, Table, bins, curves_from, direct, gp_check,
                    hash_bytes, require)


def fixtures(root: Path) -> tuple[Path, Path, Path]:
    # y^2+y=x^3-x and its fundamental quadratic twist by 101.
    # 101 mod 37 is a square, so the nonsplit trace at 37 is unchanged.
    # Both signs and conductors must also pass the independent GP check.
    models = root / "models.txt"
    bad = root / "bad.txt"
    rescue = root / "fallback.txt"
    models.write_text("1 0 0 1 -1 0 37 37 37\n101 0 0 1 -10201 257575 377437 3 3\n")
    bad.write_text("1 37 -1\n101 37 -1\n101 101 0\n")
    rescue.write_text("1 4096\n101 4096\n")
    return models, bad, rescue


def reference_moments(values: array, lo: int, degree: int) -> bytes:
    # Intentionally independent of native integer widths and bin iteration.
    # Below 65536, every bin has just one element. Pack its signed
    # extension and mass directly, leaving the positive powers of 0 zero.
    index = max(0, min(len(values), 65536-lo))
    record = bytearray(index * STRIDE[degree])
    if index:
        one = struct.Struct("<qq48xQ" if degree == 3 else "<qqq192xQ")
        for k in range(index):
            x = values[k]
            if degree == 3:
                one.pack_into(record, k*one.size, x, x >> 63, abs(x))
            else:
                one.pack_into(record, k*one.size, x, x >> 63, x >> 63, abs(x))
    while index < len(values):
        width = max(1, min(1 << 15, (index+lo) >> 15))
        row = values[index:index+width]
        if len(row) == 1:
            sums = [row[0]] + [0]*degree
        else:
            sums = [0]*(degree+1)
            for t, value in enumerate(row):
                if value == 0:
                    continue
                term = value
                for j in range(degree+1):
                    sums[j] += term
                    term *= t
        for x in sums:
            record.extend(x.to_bytes(16 if degree == 3 else 24, "little", signed=True))
        record.extend(sum(map(abs, row)).to_bytes(8, "little"))
        index += width
    return bytes(record)


def finite_check(curve: Curve, values: array, lo: int, endpoints: tuple[int, int]):
    from flint import arb, ctx
    with ctx.workprec(256):
        c = 2 * arb.pi() / arb(curve.conductor).sqrt()
        direct_sum = sum((-2*a * (-c*n).ei()/n for n, a in enumerate(values, lo) if a), arb(0))
        # Require overlap with a direct coefficient-by-coefficient,
        # higher-precision evaluation. This check is separate from both
        # interpolants and cannot by itself certify a global derivative.
        require(not (direct_sum*SCALE < endpoints[0] or direct_sum*SCALE > endpoints[1]),
                "finite direct evaluation conflicts with the reported enclosure")


def gpu_files(directory: Path, coeffs: bytes, lo: int, degree: int, records: bytes, suffix: str):
    offsets = array("I", [0])
    size = len(coeffs)//8
    offsets.extend(end-lo for _, end in bins(lo, lo+size))
    require((len(offsets)-1)*STRIDE[degree] == len(records), "fixture row mismatch")
    name = f"gpu-observation-{degree}{suffix}"
    with (directory / (name + ".in")).open("xb") as f:
        f.write(struct.pack("<8sIIII", b"RHMATH01", 1 if degree == 3 else 2, len(offsets)-1, size, 0))
        offsets.tofile(f)
        f.write(coeffs)
    with (directory / (name + ".out")).open("xb") as f:
        f.write(records)


def compare(curve: Curve, scalar: Native, fast: Native, prefix: int, windows,
            gpu_directory: Path | None):
    current = replace(curve, P=prefix, T=prefix)
    table = Table(fast, current)
    control = Table(scalar, current)
    gp_start = time.perf_counter()
    expected, *window_traces = gp_check(curve, prefix, windows)
    gp_seconds = time.perf_counter() - gp_start
    started = time.perf_counter()
    data, retries, ifma_count = table.traces(2, prefix+1)
    elapsed = time.perf_counter() - started
    require(len(data)//4 == fast.pi(prefix), "incomplete prime coverage")
    table.insert(2, prefix+1, data)
    coeffs = table.coefficients(1, prefix+1)
    require(coeffs == array("q", expected).tobytes(), "PARI coefficient comparison failed")
    started = time.perf_counter()
    require(control.traces(2, prefix+1)[0] == data, "scalar and accelerated traces differ")
    serial_time = time.perf_counter() - started
    checks = []
    for (lo, end), gp in zip(windows, window_traces, strict=True):
        t = time.perf_counter()
        high, extra, count = table.traces(lo, end)
        secs = time.perf_counter() - t
        require(high == array("i", gp).tobytes(), "high-window trace comparison failed")
        require(control.traces(lo, end)[0] == high, "high-window scalar mismatch")
        checks.append(dict(lo=lo, end=end, primes=len(gp), seconds=secs,
                           additionalProbes=extra, vectorized=count))
    for p in range(2, min(601, prefix+1)):
        if all(p % q for q in range(2, int(p**0.5)+1)):
            require(expected[p-1] == direct(curve.model, p), "direct point count mismatch")
    control.close()

    for degree in (3, 8):
        moments = fast.moment_bytes(coeffs, 1, prefix+1, degree)
        require(moments == reference_moments(array("q", expected), 1, degree),
                "arbitrary precision moment comparison failed")
        # Verify actual grouped bins and the prefix at a higher precision.
        for lo, end in [(1, min(4097, prefix+1)), (65536, min(66048, prefix+1))]:
            if lo >= end:
                continue
            segment = coeffs[8*(lo-1):8*(end-1)]
            small = fast.moment_bytes(segment, lo, end, degree)
            limits = fast.weighted(current, lo, end, degree, small)
            finite_check(current, array("q", segment), lo, limits)
        if gpu_directory:
            gpu_files(gpu_directory, coeffs, 1, degree, moments, "")

    if gpu_directory:
        require(prefix >= 98304, "wide GPU fixture requires at least 98304 prime coverage")
        # A real P-smooth window: all terms with a prime larger than P
        # are set to zero only within this explicitly truncated subproblem.
        lo = 1 << 30
        end = lo + (128 << 15)
        block = table.coefficients(lo, end)
        for degree in (3, 8):
            data = fast.moment_bytes(block, lo, end, degree)
            require(data == reference_moments(array("q", block), lo, degree),
                    "wide signed multiword accumulation mismatch")
            gpu_files(gpu_directory, block, lo, degree, data, "-wide")
    table.close()
    return dict(label=curve.d, gpSeconds=gp_seconds, primes=fast.pi(prefix),
                prefix=prefix, scalarSeconds=serial_time, selectedSeconds=elapsed, vectorized=ifma_count,
                additionalProbes=retries, coefficientSha256=hash_bytes(coeffs), windows=checks)


def verify_prefix(table: Table, prefix: int):
    """Independent sample used by the full run before accepting a curve."""
    reference = gp_check(table.curve, prefix)[0]
    data = table.coefficients(1, prefix+1)
    require(data == array("q", reference).tobytes(), "independent coefficient prefix mismatch")
    return hash_bytes(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lib", required=True, type=Path)
    parser.add_argument("--curves", type=Path)
    parser.add_argument("--bad", type=Path)
    parser.add_argument("--gpu-fixtures", type=Path)
    parser.add_argument("--prefix", type=int, default=98304)
    parser.add_argument("--window", type=int, default=8192)
    args = parser.parse_args()
    from flint import ctx
    ctx.prec = 256
    require(3 <= args.prefix <= 1 << 21 and 16 <= args.window <= 1 << 20, "pilot outside control domain")
    if args.gpu_fixtures:
        args.gpu_fixtures.mkdir(parents=True, exist_ok=True)
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        if args.curves is None and args.bad is None:
            rows, bad, _ = fixtures(Path(tmp))
        else:
            require(args.curves and args.bad, "provide both inputs")
            rows, bad = args.curves, args.bad
        curves = curves_from(rows, bad)
        k = args.window
        # The second interval reaches the largest proposed fallback cutoff.
        windows = [(2**30, 2**30+k), (41226470354-k, 41226470354)]
        fast, scalar = Native(args.lib, "auto"), Native(args.lib, "scalar")
        start = time.monotonic()
        with ThreadPoolExecutor(max_workers=len(curves)) as pool:
            futures = [pool.submit(compare, c, scalar, fast, args.prefix, windows,
                                   args.gpu_fixtures if i == 0 else None)
                       for i, c in enumerate(curves)]
            result = [f.result() for f in futures]
        print(json.dumps(dict(mode=fast.mode, seconds=time.monotonic()-start, checks=result)))


if __name__ == "__main__":
    main()
