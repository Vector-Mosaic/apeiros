"""Exercise the installed numerical emitter, native SDK and exact CPU results on staging."""

from __future__ import annotations

import argparse
from hashlib import sha256, shake_256
import json
from math import prod
from pathlib import Path
import shlex
import struct
import subprocess
import sys
import tempfile


MAX = (1 << 32)-1


def check(condition, detail):
    if not condition:
        raise AssertionError(detail)


def trials(Program, examples):
    yield "determinants", *examples.determinants()
    yield "automata", *examples.automata(reuse=False)
    n = 259
    edge = [0, MAX, MAX-1, 1, 2, 31, 32, 33, 63, 64, 2**31-2, 2**31-1, 2**31, 2**31+1]
    first = [edge[i % len(edge)] for i in range(n)]
    second = [edge[(i*3+1) % len(edge)] for i in range(n)]
    rows = [(MAX, MAX, MAX, MAX), (0, 2**31, 0, 1), (2**31-2, 2**31-2, 0, 0)]
    p = Program(lanes=n, rounds=9, columns=(first, second))
    u, v = p.columns
    x, y = p.x, p.y
    z = (x << 39) | (x >> 25)
    t = ((x << u) | (y >> v)) ^ (p.mulhi(x, y) + z)
    a = p.choose(u, p.popcount(t), p.step) ^ (p.lane & (x-y))
    b = p.choose(x < y, x*y + p.s[2], t - p.s[3]) + (u == p.step)
    job = p.finish(a+t, b).job(rows)
    check({node[0] for node in job.formula.nodes} == set(range(14)), "missing word operation")
    yield "words", job, None

    prime = 2**31-1
    p = Program(lanes=n, rounds=31, modulus=prime, columns=(first, second))
    u, v = p.columns[0] + p.s[2], p.columns[1] + p.s[3]
    job = p.finish(p.x*p.x+p.y+u, v+(p.x+p.y*p.y)).job(rows)
    direct = bytearray()
    for a, b, c, d in rows:
        for i, j in zip(first, second, strict=True):
            x, y = a, b
            for _ in range(31):
                x, y = (x*x+y+i+c) % prime, (y*y+x+j+d) % prime
            direct.extend(struct.pack("<I", x))
    yield "quadratic", job, bytes(direct)

    for m in (2, 6, 31, 65536, 2**30+1, 2**31-2):
        p = Program(lanes=n, rounds=13, modulus=m, columns=(first, second))
        x, y = p.x, p.y
        u, v = p.columns
        z = p.choose(u, v+x*x, p.step*y + p.lane)
        # The shared term must survive fusion at another consumer.
        shared = y*y
        a = p.choose(x < y, z+shared, shared+u+v)
        b = p.choose(x == p.step, p.lane, p.s[3]-v) - shared
        yield f"mod-{m}", p.finish(a, b).job(rows, reuse=False), None

    # Distinct signed factors, five leaves, unbalanced trees, and both a
    # branch and a second product using the same intermediate. Compare the
    # expanded polynomial and ordinary integer products independently.
    for m in (0, 9, 31, 2**31-3, 2**31-2):
        modulus = m or 2**32
        values = [first[i:i+73] for i in range(10)]
        p = Program(lanes=73, rounds=11, modulus=m, columns=values)
        x, y = p.x, p.y
        factors = [(x+u)*(y-v) - (p.s[2]+u)*x + y*(v+p.s[3]) + p.lane
                   for u, v in zip(p.columns[:5],p.columns[5:],strict=True)]
        shared = factors[0]*(factors[1]*factors[2])
        alternate = ((x*x)*p.s[2])*(y-p.step)
        formula = p.finish((shared*factors[3])*factors[4],
                           p.choose(shared < factors[4], shared, alternate))
        parameters = [*rows, (modulus-1, modulus-1, MAX, MAX)]
        direct = bytearray()
        persistent = bytearray()
        for a, b, c, d in parameters:
            for lane in range(73):
                pairs = [(values[i][lane],values[i+5][lane]) for i in range(5)]
                def expanded(x, y):
                    return [(x*y-(v+c+u)*x+(u+v+d)*y-u*v+lane) % modulus for u, v in pairs]
                x, y = a, b
                for step in range(11):
                    terms = expanded(x,y)
                    shared = prod(terms[:3]) % modulus
                    next_y = shared if shared < terms[4] else x*x*c*(y-step)
                    x, y = prod(terms) % modulus, next_y % modulus
                direct.extend(struct.pack("<I", x))
                if m == 2**31-3:
                    x, y = a, b
                    for _ in range(11):
                        terms = expanded(x,y)
                        x, y = (lane+c)*prod(terms) % modulus, terms[3]
                    persistent.extend(struct.pack("<I", x))
        yield f"products-{m}", formula.job(parameters), bytes(direct)
        if persistent:
            # One factor feeds both the product and the next y. Also
            # multiply by a lane-dependent invariant in each round.
            q, r, s, t, u = factors
            formula = p.finish((q*u)*(r*s)*t*(p.lane+p.s[2]), t)
            yield "scaled-state", formula.job(parameters), bytes(persistent)

    # A fixed second output with x' = x^2 y. After the first round
    # x is squared and multiplied by the same coefficient at every step.
    p = Program(lanes=n, rounds=8, modulus=9, columns=(first,))
    job = p.finish(p.x*(p.y*p.x), p.columns[0]+p.s[2]).job(rows)
    direct = bytearray()
    for a, b, c, _ in rows:
        for u in first:
            x = pow(a*a*b, 128, 9)*pow(u+c, 127, 9) % 9
            direct.extend(struct.pack("<I", x))
    yield "scaled-input", job, bytes(direct)

    p = Program(lanes=67, rounds=3, modulus=1_000_000_007,
                columns=[first[i:i+67] for i in range(32)])
    x = p.x
    for i in range(127):
        x = (x+p.columns[i%32])*p.y
    job = p.finish(x+p.step, p.x).job(rows)
    check(len(job.formula.nodes) == 255, "lost maximum graph")
    yield "maximum", job, None

    p = Program(lanes=1, rounds=65535, modulus=6)
    yield "swap", p.finish(p.y, p.x).job(rows), struct.pack("<3I", *(row[1]%6 for row in rows))


def replacement(raw, offset, value):
    return raw[:offset]+struct.pack("<I", value)+raw[offset+4:]


def exercise(entry, cwd, selected):
    sys.path.insert(0, str(entry.parents[1]))
    from engineering import expression, expression_cpu, expression_examples
    check(Path(expression_cpu.__file__).resolve() == entry, "wrong emitter import")
    for module in (expression, expression_examples):
        check(Path(module.__file__).resolve().parent == entry.parent, "wrong calculation package")
    native = entry.with_name("native.py")

    def invoke(path, *args):
        child = subprocess.run(["/usr/bin/python3", "-IB", path, *args], cwd=cwd, capture_output=True)
        if child.returncode:
            logs = [f.read_text(errors="replace")[-2000:] for f in cwd.glob("*/compiler.log")
                    if not f.with_name("build.json").exists()]
            raise AssertionError((args, child.stdout[-2000:], child.stderr[-2000:], logs))
        result = json.loads(child.stdout)
        check(result["ok"], result)
        return result

    def execute(program, raw, expect=None):
        proc = subprocess.run([program], input=raw, capture_output=True, cwd=cwd)
        check(proc.returncode == int(bool(expect)), (program, proc.returncode, proc.stderr[-1000:]))
        stats = json.loads(proc.stderr)
        if expect:
            check(not proc.stdout and stats == {"ok": False, "error": expect}, stats)
        else:
            check(stats["ok"] and stats["input_bytes"] == len(raw) and
                  stats["output_bytes"] == len(proc.stdout), stats)
            check(1 <= stats["threads"] <= stats["tasks"] and
                  all(stats[key] >= 0 for key in ("read_ns", "compute_ns", "write_ns")), stats)
        return proc.stdout, stats

    summary = {}
    for name, job, direct in trials(expression.Program, expression_examples):
        if selected and name not in selected:
            continue
        raw = job.encode()
        request = cwd/f"{name}.in"
        request.write_bytes(raw)
        source = cwd/f"{name}.cpp"
        emitted = invoke(entry, "emit", "--input", request, "--out", source)
        signature = 56+16*len(job.formula.nodes)
        check(emitted["bindingIdentity"] == "sha256:"+sha256(raw[:signature]).hexdigest(), emitted)
        check(emitted["sourceIdentity"] == "sha256:"+sha256(source.read_bytes()).hexdigest(), emitted)
        check(emitted["outputBytes"] == job.output_bytes, emitted)
        changed = raw[:signature] + shake_256(name.encode()).digest(len(raw)-signature)
        check(source.read_bytes() == expression_cpu.source(changed[:4136],len(changed)),
              "column or row data leaked into source")
        expected = job.reference()
        if direct is not None:
            check(expected == direct, f"{name} disagrees with direct formula")
        alternate = expression.Job.decode(changed).reference()

        if name.startswith("products-"):
            check(b"R::factor(" in source.read_bytes() and b"R::finish<" in source.read_bytes(),
                  "missing factor or conversion coverage")
        if name.startswith("scaled-"):
            check(b"R::encode(" in source.read_bytes() and b"R::decode(" in source.read_bytes(),
                  "missing state conversion coverage")
        variants = {name: []}
        if name == "words":
            # Three rows of 259 lanes exercise a partial final vector on
            # every row. Reuse the same source, data and oracle for both builds.
            variants["words-direct"] = ["--flag=-fno-openmp"]
        if name in ("words", "mod-2147483646", "products-2147483645", "scaled-state"):
            variants[name+"-portable"] = ["--portable"]
            variants[name+"-foundation"] = ["--flag=-mno-avx512ifma", "--flag=-mno-avx512vpopcntdq"]
        for variant, flags in variants.items():
            built = invoke(native, "build", source, "--out", variant, *flags)
            program = Path(built["program"])
            result, info = execute(program,raw)
            second, changed_info = execute(program,changed)
            check(result == expected and second == alternate, (variant,info))
            if variant == "words-direct":
                check(info["threads"] == changed_info["threads"] == 1 and info["tasks"] > 1 and
                      info["backend"] == summary[name]["backend"], (info, changed_info))
            if "--portable" in flags:
                check(info["backend"] == "portable", info)
            m = job.formula.modulus
            width = 1 if info["backend"] == "portable" else (8 if m & (m-1) else 16)
            stride = width*info["packs"]
            check(info["width"] == width and info["packs"] in (1,2,4) and
                  info["tasks"] == job.batches*((job.formula.lanes+stride-1)//stride), info)
            check((info["lanes"],info["batches"],info["nodes"],info["rounds"],info["columns"]) ==
                  (job.formula.lanes, job.batches, len(job.formula.nodes), job.formula.rounds,
                   len(job.formula.columns)), info)
            summary[variant] = dict(backend=info["backend"], threads=info["threads"],
                                    outputs=job.output_bytes//4)
            if variant in ("words", "words-direct"):
                # All are legal jobs. They have a different binding.
                i, value = next((i,u) for i,(tag,u,_,_) in enumerate(job.formula.nodes) if tag == 0)
                for other in (replacement(raw,36,0), replacement(raw,44,10),
                              replacement(raw,48,3), replacement(raw,60+16*i,value^1),
                              job.part(0,1).encode()):
                    expression.Job.decode(other)
                    execute(program, other, "graph_or_shape")
                for other in (raw[:-1], raw+b"x"):
                    execute(program, other, "input_length")
            if variant == "words":
                for invalid in (raw[:55], replacement(raw,56,14), replacement(raw,16,256),
                                replacement(raw,44,0), raw[:-4], raw+b"x"):
                    try:
                        expression_cpu.source(invalid[:4136], len(invalid))
                    except ValueError:
                        continue
                    raise AssertionError("malformed request emitted source")
        if name == "words":
            result = invoke(native, "compare", "--input", request, "--reference",
                            f"{shlex.quote(str(entry))} reference", "--dependency", expression.__file__,
                            "--out", "pilot", *(f"{variant}/program" for variant in variants))
            check(result["checked"] == len(variants) and Path(result["reference"]).read_bytes() == expected,
                  result)

    if selected and set(selected)-summary.keys():
        raise ValueError("unknown test case")
    return dict(ok=True, cases=summary, max_threads=max(row["threads"] for row in summary.values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--entry", type=Path, required=True, help="installed engineering/expression_cpu.py")
    parser.add_argument("--case", action="append", help="restrict to one named fixture, repeatable")
    parser.add_argument("--require-parallel", action="store_true",
                        help="require a checked run using multiple OpenMP threads")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as temp:
        result = exercise(args.entry.resolve(strict=True), Path(temp), args.case)
    if args.require_parallel:
        check(result["max_threads"] > 1, "no multithreaded execution observed")
    print(json.dumps(result, sort_keys=True))
