"""Differential and paired arithmetic controls for the unprivileged RH staging builder.

Run from private scratch space. Supply an extracted math usr prefix for source
checks, or the installed native.py for SDK checks and paired timings.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from fractions import Fraction
import json
from math import gcd
from pathlib import Path
import random
import shlex
import shutil
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import arithmetic_oracle as oracle


def checked(command, *, cwd=None, data=b"", error=None):
    p = subprocess.run(command, cwd=cwd, input=data, capture_output=True, timeout=300)
    if ((error is None and p.returncode) or
            (error is not None and (p.returncode != 1 or error.encode() not in p.stderr))):
        raise RuntimeError(f"{command} returned {p.returncode}, stdout={p.stdout[:800]!r}, "
                           f"stderr={p.stderr[-3000:]!r}, expected error={error}")
    return p


def build(work, native, prefix, name):
    source = work / f"arithmetic_{name}.cpp"
    shutil.copyfile(HERE / source.name, source)
    out = work / name
    if native:
        args = [sys.executable, "-IB", native, "build", source, "--out", out]
        try:
            checked(args + (["--math"] if name != "characters" else []), cwd=work)
        except RuntimeError:
            log = out / "compiler.log"
            if log.is_file():
                print(log.read_text(errors="replace")[-4000:], file=sys.stderr)
            raise
    else:
        out.mkdir()
        includes = prefix / "include"
        libs = prefix / "lib/x86_64-linux-gnu"
        flags = ["-std=c++20", "-O3", "-march=native", "-ffp-contract=off", "-fopenmp",
                 "-pthread", "-Wall", "-Wextra", "-I", HERE]
        if name != "characters":
            flags.extend(["-isystem", includes, "-isystem", includes / "x86_64-linux-gnu"])
        link = [] if name == "characters" else [
            libs / "libgmpxx.a", libs / "libgmp.so.10", f"-Wl,-rpath,{libs}"]
        checked(["g++", *flags, source, *link, "-o", out / "program"], cwd=work)
    return out / "program"


def run(program, *args, **kwargs):
    return checked([program, *map(str, args)], **kwargs)


def equal(actual, expected, label):
    if actual != expected:
        raise AssertionError(f"{label}: got {str(actual)[:450]}, expected {str(expected)[:450]}")


def encode(rows):
    return "".join(" ".join(map(str, row)) + "\n" for row in rows).encode()


def check_primitives(probe):
    random_values = random.Random(41)
    requests, expected = [], []
    for m in (2, 3, 4, 5, 9, 64, 257, 65537, 2**31-1, 2**31+1, 2**32-5, 2**32-1):
        cases = [(0, 0, 0, 0, 0), (m-1, m-1, -2**63, 2**64-1, 2**64-1),
                 (2**32-1, 2**32-1, 2**63-1, 2**63+1, 17)]
        for _ in range(50):
            cases.append((random_values.getrandbits(32), random_values.getrandbits(32),
                          random_values.getrandbits(64)-2**63, random_values.getrandbits(64),
                          random_values.getrandbits(64)))
        for a, b, x, u, e in cases:
            requests.append((m, a, b, x, u, e))
            expected.append((x % m, u % m, (a+b) % m, (a-b) % m, a*b % m,
                             pow(a, e, m), pow(a, -1, m) if gcd(a, m) == 1 else -1))
    equal(run(probe, "mod", data=encode(requests)).stdout, encode(expected), "modular operations")
    for p in (2, 3, 65537, 4294967291):
        equal(int(run(probe, "field", p).stdout), p, ("prime", p))
    for p in (4, 341, 561, 65521**2, 2**32-1):
        run(probe, "field", p, error="composite")
    for p in (0, 1, 2**32):
        run(probe, "field", p, error="modulus outside")
    for lo, hi in ((0, 0), (1, 2), (0, 3), (2, 131081), (65534, 65549), (2**32-173, 2**32)):
        equal(list(map(int, run(probe, "primes", lo, hi).stdout.split())),
              list(oracle.primes(lo, hi)), ("prime coverage", lo, hi))
    run(probe, "primes", 3, 2, error="prime interval")
    run(probe, "primes", 0, 2**32+1, error="prime interval")
    for n in (0, 1, 1025):
        values = list(map(int, run(probe, "divisors", n).stdout.split()))
        equal(values, [sum(i for i in range(1, k+1) if k % i == 0) for k in range(n+1)],
              "multiplicative coefficients")
    run(probe, "overflow", error="exceeds int64")
    for a, b in ((0, -5), (9, -4), (18, 8), (-147, -12), (1, 2), (2, 1),
                 ((2**401+29)**2, (2**199-3)**2), ((2**400+1)**2 - 1, 1)):
        root = oracle.root(Fraction(a, b))
        result = b"none\n" if root is None else encode([(root.numerator, root.denominator)])
        equal(run(probe, "root", a, b).stdout, result, ("root", a, b))
    run(probe, "root", 1, 0, error="zero rational denominator")
    for lo, length in ((-2**63, 115), (-131, 259), (0, 0), (1, 1), (31, 63),
                       (-64, 64), (-77, 65), (2**63-132, 131)):
        hi = lo + length
        actual = list(map(int, run(probe, "masks", lo, hi).stdout.split()))
        equal(actual, [x for x in range(lo, hi) if x % 3 != 1 and (x % 70 < 39 or x % 70 == 69)],
              ("mask coverage", lo, hi))
        for m in (2, 64, 101, 2**32-5):
            expected = [(-1 - 2**63*x + 19*x**2 + (2**63-1)*x**4) % m for x in range(lo, hi)]
            equal(list(map(int, run(probe, "scan", m, lo, length).stdout.split())), expected,
                  ("polynomial scan", m, lo, hi))
    run(probe, "masks", 1, 0, error="reversed")
    return len(requests)


def counters(p):
    return {key: int(value) for key, value in (item.split(b"=") for item in p.stderr.split())}


def check_characters(program, probe):
    cases = [(3, 4, [0]), (14, 17, [-1]), (3, 503, [7, -5, 1, 0, -11, 2]),
             (97, 347, [-2**63, 2**63-1, -1]), (3, 199, [0, 0, 1])]
    for first, end, c in cases:
        rows = list(oracle.characters(first, end, c))
        for method in ("horner", "differences"):
            p = run(program, method, first, end, *c)
            equal(p.stdout, encode(rows), ("character sums", method, c))
            counts = counters(p)
            equal((counts[b"primes"], counts[b"evaluations"]),
                  (len(rows), sum(q for q, _ in rows)), "character coverage")
            loaded = run(probe, "reload", first, end, data=p.stdout)
            equal(list(map(int, loaded.stdout.split())), [v for _, v in rows], "table transfer")
    pieces = [run(program, "differences", a, b, 4, -1, 2).stdout
              for a, b in ((3, 101), (101, 300))]
    equal(b"".join(pieces), encode(oracle.characters(3, 300, [4, -1, 2])), "adjacent prime ranges")
    for bad in (b"3 7", b"5 7 3 2", b"3 7 3 2", b"3 7 7 2", b"3 7 5 2 1"):
        run(probe, "reload", 3, 7, data=bad, error="coefficient")
    run(probe, "reload", 3, 7, data=b"3 7 5 9223372036854775808", error="decimal")
    run(program, "horner", 2, 100, 7, error="interval")
    run(program, "unknown", 3, 5, 1, error="unknown")
    run(program, "differences", 3, 5, 2**63, error="decimal")
    return len(cases)


def check_squares(program):
    cases = [(-67, 70, 1, 69, 3, [3, -4, 5, 7]),
             (-176, 175, 1, 37, 1, [0, -1, 0, 1]),
             (-65, 64, 1, 42, 6, [6, -12, 6]),
             (-9, 16, 1, 9, 4, [1, 0, 2, 0, 1]),
             (-20, 17, 1, 8, 2, [0]), (0, 3, 1, 2, 1, [-4]),
             (-15, 37, 2, 18, 10, [4, -4, 1, 3, -9, 13, 7]),
             (-40, 40, 1, 68, 1, [0, 1]),
             (-2**63, -2**63+67, 1, 4, 1, [(2**318+9)**2, 2*(2**318+9), 1]),
             (2**63-68, 2**63-1, 2**64-3, 2**64-1, 1, [0, 0, 1])]
    rejected = 0
    for lo, hi, begin, end, scale, c in cases:
        rows = list(oracle.squares(lo, hi, begin, end, scale, c))
        for method in ("direct", "small", "sieve"):
            p = run(program, method, lo, hi, begin, end, scale, *c)
            equal(p.stdout, encode(rows), ("square witnesses", method, lo, hi, c))
            counts = counters(p)
            pairs = (hi-lo)*(end-begin)
            equal((counts[b"pairs"], counts[b"hits"]), (pairs, len(rows)), "search coverage")
            if not len(rows) <= counts[b"tested"] <= counts[b"candidates"] <= pairs:
                raise AssertionError(f"inconsistent square counts {counts}")
            if method == "direct":
                equal(counts[b"candidates"], pairs, "direct coverage")
                equal(counts[b"tested"], sum(gcd(a,b) == 1 for a in range(lo,hi) for b in range(begin,end)),
                      "reduced coverage")
            else:
                rejected += pairs - counts[b"candidates"]
    if not rejected:
        raise AssertionError("no candidates filtered")
    pieces = [run(program, "sieve", -80, 81, a, b, 1, 0, 1).stdout for a, b in ((1, 9), (9, 22))]
    equal(b"".join(pieces), encode(oracle.squares(-80, 81, 1, 22, 1, [0, 1])), "adjacent denominators")
    for args, error in [
            (["sieve", -10, 10, 0, 2, 1, 1], "rectangle"),
            (["small", -10, -10, 1, 2, 1, 1], "rectangle"),
            (["direct", -2**63, 2**63-1, 1, 3, 1, 1], "rectangle"),
            (["sieve", -9, 9, 1, 2, -1, 1], "positive"),
            (["sieve", -9, 9, 1, 2, 1, 1, 0], "leading"),
            (["sieve", -9, 9, 1, 2, 1, "0x2"], "decimal"),
            (["unknown", -9, 9, 1, 2, 1, 1], "unknown")]:
        run(program, *args, error=error)
    return len(cases)


def compare(work, native, name, arguments, methods, shape):
    # Use the installed harness so the same input, result and timing checks
    # apply when a researcher substitutes their own executable.
    reference = [native.parent / "arithmetic_oracle.py", "--parallel", name, *arguments]
    candidates = [["./" + name + "/program", method, *arguments] for method in methods]
    out = work / f"{name}-timings"
    command = [sys.executable, "-IB", native, "compare", "--out", out, "--rounds", "8",
               "--shape", shape, "--reference", shlex.join(map(str, reference)),
               *(shlex.join(map(str, invocation)) for invocation in candidates)]
    result = json.loads(checked(command, cwd=work).stdout)
    equal(result["checked"], 8 * len(methods), "paired runs")
    report = json.loads((out / "report.json").read_text())
    series = json.loads((out / "paired.json").read_text())["measured"]["evidence"]["series"]
    times, diagnostics = {}, {}
    for method, invocation in zip(methods, candidates):
        key = shlex.join(map(str, invocation))
        item, = (item for item in series if item["name"] == key)
        times[method] = statistics.median(item["samples_ns"]) / 1e6
        sample = next(s for s in report["samples"] if s["program"] == key)
        diagnostics[method] = (out / (sample["label"] + ".err")).read_text().strip()
    return dict(shape=shape, medianCheckedMs=times, diagnostics=diagnostics,
                oracleSeconds=report["samples"][0]["elapsedNs"] / 1e9,
                selection=result["selection"], report=result["report"])


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--gmp-prefix", type=Path, help="extracted usr with include and lib/x86_64-linux-gnu")
    source.add_argument("--native", type=Path, help="installed engineering/native.py")
    parser.add_argument("--compare", type=Path,
                        help="new directory for retained paired comparisons. Requires --native")
    args = parser.parse_args()
    native = args.native.resolve(strict=True) if args.native else None
    prefix = args.gmp_prefix.resolve(strict=True) if args.gmp_prefix else None
    if args.compare and not native:
        parser.error("--compare requires --native")
    if native:
        for name in ("arithmetic.hpp", "arithmetic_exact.hpp", "arithmetic_characters.cpp",
                     "arithmetic_squares.cpp", "arithmetic_oracle.py"):
            equal((native.parent / name).read_bytes(), (HERE / name).read_bytes(), name)
    with ExitStack() as stack:
        if args.compare:
            work = args.compare.absolute()
            if work != work.resolve() or not work.is_relative_to(Path.cwd()):
                parser.error("select a new physical directory under the current scratch directory")
            work.mkdir(mode=0o700)
        else:
            work = Path(stack.enter_context(TemporaryDirectory(dir=Path.cwd())))
        with ThreadPoolExecutor() as pool:
            tasks = [pool.submit(build, work, native, prefix, name)
                     for name in ("probe", "characters", "squares")]
            probe, characters, squares = (task.result() for task in tasks)
        counts = dict(modularCases=check_primitives(probe),
                      characterCases=check_characters(characters, probe),
                      squareCases=check_squares(squares))
        print(json.dumps(dict(checked=counts)), flush=True)
        if args.compare:
            for name, arguments, methods, shape in (
                ("squares", [-4096, 4096, 1, 2049, 1, 1, 6, -9, 10, -14, 7],
                 ["direct", "small", "sieve"], "16777216 fraction pairs, degree 5, exact reduced witnesses"),
                ("characters", [3, 50000, -7, 2, 11, -13, 17, 3, 29, -5],
                 ["horner", "differences"], "all odd primes below 50000, degree 7, full character sums"),
            ):
                print(json.dumps(compare(work, native, name, arguments, methods, shape)), flush=True)


if __name__ == "__main__":
    main()
