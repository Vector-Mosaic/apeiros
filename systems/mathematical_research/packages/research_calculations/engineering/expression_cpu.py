"""Generate a private C++20 calculation from a validated recurrence32 request.

Use the companion native.py to build and inspect the emitted source. The
executable reads one request on stdin and writes only raw answers on stdout.
"""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import stat
import struct
import sys

HERE = Path(__file__).resolve().parent
if __package__:
    from .expression import Job, output_size
else:
    sys.path.insert(0, str(HERE.parent))
    from engineering.expression import Job, output_size


_OPS = ("number", "add", "sub", "mul", "equal", "less", "choose", "band", "bxor",
        "bor", "shl", "shr", "pop", "high")
_PREFIX = struct.Struct("<8s8I4I")
_MAX_PREFIX = _PREFIX.size + 16*255


def _fused_add(index, pair, ops, uses, dynamic):
    """Fold one single-use product into up to two adds in the same loop."""
    def private(ref, op):
        return (ref in ops and ops[ref][0] == op and uses[ref] == 1 and
                (ref in dynamic) == (index in dynamic))

    for subtotal, last in (pair, pair[::-1]):
        if private(subtotal, "add"):
            terms = ops[subtotal][1]
            for product, extra in (terms, terms[::-1]):
                if private(product, "mul"):
                    return "madd", (*ops[product][1], extra, last)
    for product, extra in (pair, pair[::-1]):
        if private(product, "mul"):
            return "madd", (*ops[product][1], extra)
    return "add", pair


def _rotation(pair, ops, literals):
    for left, right in (pair, pair[::-1]):
        if (left in ops and right in ops and
                ops[left][0] == "shl" and ops[right][0] == "shr"):
            a, n = ops[left][1]
            b, m = ops[right][1]
            if a == b and n in literals and m in literals and (literals[n]+literals[m]) % 32 == 0:
                return f"rotate<{literals[n] % 32}>", (a,)
    return "bor", pair


def _bilinear(base, ops, literals, dynamic, uses):
    """Move coefficients of monic bilinear forms out of the round loop.

    Each monomial is a mask of its variables (x=1, y=2). Stop at
    higher powers, non-arithmetic operations and shared dynamic inputs.
    Coefficients are references to invariant nodes, not expanded values.
    """
    extra, known, replacements = {}, {}, {}
    start = base + len(ops)
    zero, one = start, start+1
    for ref, value in ((zero, 0), (one, 1)):
        extra[ref] = ("number", ())
        literals[ref] = value

    def invariant(op, a, b=None):
        if op == "add":
            if a == zero: return b
            if b == zero: return a
        if op == "sub":
            if a == b: return zero
            if b == zero: return a
        if op == "mul":
            if zero in (a,b): return zero
            if a == one: return b
            if b == one: return a
        if op in ("add", "mul") and a > b:
            a, b = b, a
        key = (op, (a,) if b is None else (a,b))
        if key not in known:
            index = start + len(extra)
            extra[index] = key
            known[key] = index
        return known[key]

    forms = {2: ({1: one}, 0), 3: ({2: one}, 0)}
    for i, (op, args) in ops.items():
        if i not in dynamic:
            continue
        if op not in ("add", "sub", "mul") or any(
                r in dynamic and (r not in forms or (r >= base and uses[r] != 1)) for r in args):
            continue
        (left, n), (right, m) = (forms.get(r, ({0: r}, 0)) for r in args)
        coefficients = {}
        if op == "mul":
            if any(u & v for u in left for v in right):
                continue
            for u, a in left.items():
                for v, b in right.items():
                    c = coefficients.get(u|v, zero)
                    coefficients[u|v] = invariant("add", c, invariant("mul", a, b))
        else:
            for mask in left.keys() | right.keys():
                coefficients[mask] = invariant(op, left.get(mask, zero), right.get(mask, zero))
        products = n + m + (op == "mul")
        forms[i] = coefficients, products
        # xy + Ax + By + C = (x+B)(y+A) + (C-AB), in every ring.
        # Require a strict saving in products that depend on the state.
        if products > 1 and coefficients.get(3) == one:
            a, b, c = (coefficients.get(k, zero) for k in (1, 2, 0))
            bias = invariant("sub", c, invariant("mul", a, b))
            replacements[i] = ("factor", (2, 3, a, b, invariant("bias", bias)))
    ops.update(extra)
    ops.update(replacements)


def _chains(active, dynamic, outputs, modulus, needed):
    """Keep a common scale across products or track private subtree scales."""
    operations = {op for ref, (op, _) in active.items() if ref in dynamic}
    if (modulus & 1 and modulus & (modulus+1) and 1 not in needed and operations and
            operations <= {"mul", "factor"}):
        # Encoding X as XR keeps every product on the same scale. Transform
        # invariant operands once, leaving factor offsets to R::bias.
        encode = {4, 5} | (set(outputs) - dynamic)
        for i, (op, args) in active.items():
            if i in dynamic:
                if op == "mul":
                    active[i] = "product", args
                encode.update(set(args[:4]) - dynamic)
        return {}, encode

    uses = Counter(outputs)
    parents = set()
    for op, args in active.values():
        uses.update(args)
        if op == "mul":
            parents.update(args)
    scaled, finish = {}, {}
    for i, (op, args) in active.items():
        if i not in dynamic or op not in ("mul", "factor"):
            continue
        carry = uses[i] == 1 and i in parents
        exponent = 1 + sum(scaled.get(arg, 0) for arg in args)
        if op == "mul":
            if not carry and exponent == 1:
                continue
            active[i] = "product", args
        if carry:
            scaled[i] = exponent
        else:
            finish[i] = exponent
    return finish, set()


def _lower(base, nodes, outputs, modulus):
    ops, literals = {}, {}
    dynamic, uses = {1, 2, 3}, Counter(outputs)
    for ref, (tag, u, v, w) in enumerate(nodes, base):
        if tag == 0:
            literals[ref] = u
            args = ()
        elif tag == 12:
            args = (u,)
        else:
            args = (u, v, w) if tag == 6 else (u, v)
        if not dynamic.isdisjoint(args):
            dynamic.add(ref)
        ops[ref] = (_OPS[tag], args)
        uses.update(args)

    _bilinear(base, ops, literals, dynamic, uses)
    # Emit each subexpression when first needed. This shortens the live
    # intervals of independent factors even on a breadth-first wire graph.
    needed, active = set(), {}

    def visit(ref):
        if ref in needed:
            return
        needed.add(ref)
        if ref not in ops:
            return
        op, args = ops[ref]
        if op == "add" and modulus & (modulus-1):
            op, args = _fused_add(ref, args, ops, uses, dynamic)
        elif op == "bor":
            op, args = _rotation(args, ops, literals)
        for arg in args:
            visit(arg)
        active[ref] = op, args

    for ref in outputs:
        visit(ref)
    finish, encode = _chains(active, dynamic, outputs, modulus, needed)

    # Hide the dependence between successive rounds on several independent
    # packs when the live state is small. Avoid duplicating a large body.
    body = [args for i, (_, args) in active.items() if i in dynamic]
    carried = {arg for args in body for arg in args
               if arg not in dynamic and arg not in literals and not 4 <= arg <= 7}
    if len(body) <= 20 and len(carried) <= 3:
        packs = 4
    elif len(body) <= 48 and len(carried) <= 6:
        packs = 2
    else:
        packs = 1
    return active, needed, dynamic, literals, packs, finish, encode


def source(prefix: bytes, input_bytes: int) -> bytes:
    """Emit source using only the validated numeric header and graph.

    Supply the first 4136 bytes or the whole request if shorter, and its
    full byte count. There are no constraints on column or parameter bits.
    """
    output_size(prefix, input_bytes)
    _, _, _, count, columns, _, _, _, _, modulus, _, x, y = _PREFIX.unpack_from(prefix)
    header = prefix[:_PREFIX.size+16*count]
    nodes = struct.iter_unpack("<4I", header[_PREFIX.size:])
    ops, needed, dynamic, literals, packs, finish, encode = _lower(8+columns, nodes, (x, y), modulus)

    # Only fixed spellings and validated unsigned integers reach the source.
    lines = ["// Generated by expression_cpu.py for a fixed recurrence32 graph and shape.",
             "#include <expression_cpu.hpp>", "", "namespace {",
             "using namespace research::expression;", "constexpr U32 signature[] = {"]
    for offset in range(0, len(header), 32):
        row = struct.iter_unpack("<I", header[offset:offset+32])
        lines.append("    " + ", ".join(f"{v}u" for v, in row) + ",")
    arithmetic = "Arithmetic<signature[10]>"
    if finish or encode:
        arithmetic = f"Products<signature[10],{'true' if encode else 'false'}>"
    lines.extend(["};", f"using R = {arithmetic};", "using V = R::V;",
                  "constexpr size_t lanes = signature[3];", "",
                  "void tile(const U32 *columns, const U32 *row, size_t first, U32 *out) {"])

    def name(ref, pack, inside=False):
        return f"{'e' if inside and ref in encode else 'n'}{ref}_{pack}"

    def emit_ops(pack, inside):
        indent = "        " if inside else "    "
        for ref, (op, operands) in ops.items():
            if (ref in dynamic) != inside:
                continue
            args = [name(i, pack, inside) for i in operands]
            if op == "number":
                args.append(f"{literals[ref]}u")
            if op == "madd" and len(args) == 3:
                args.append("R::number(0)")
            value = f"R::{op}({', '.join(args)})"
            if ref in finish:
                value = f"R::finish<{finish[ref]}>({value})"
            lines.append(f"{indent}const V {name(ref, pack)} = {value};")

    for k in range(packs):
        lines.append(f"    const size_t start{k} = first + {k}*R::width;")
        if 0 in needed:
            lines.append(f"    const V {name(0,k)} = R::lane(start{k});")
        for i in range(4, 8):
            if i in needed or i < 6:
                lines.append(f"    const V {name(i,k)} = R::number(row[{i-4}]);")
        for i in range(8, 8+columns):
            if i in needed:
                lines.append(f"    const V {name(i,k)} = R::column(columns+{i-8}*lanes,start{k},lanes);")
        emit_ops(k, False)
        for i in sorted(encode):
            lines.append(f"    const V {name(i,k,True)} = R::encode({name(i,k)});")
        lines.append(f"    V {name(2,k)} = {name(4,k,True)}, {name(3,k)} = {name(5,k,True)};")
    lines.append("    for (U32 step = 0; step < signature[11]; ++step) {")
    for k in range(packs):
        if 1 in needed:
            lines.append(f"        const V {name(1,k)} = R::number(step);")
        emit_ops(k, True)
        # Materialize both old-state reads before updating either variable.
        lines.append(f"        const V x{k} = {name(x,k,True)}, y{k} = {name(y,k,True)};")
        lines.append(f"        {name(2,k)} = x{k};")
        lines.append(f"        {name(3,k)} = y{k};")
    lines.append("    }")
    for k in range(packs):
        result = name(2,k)
        if encode:
            result = f"R::decode({result})"
        lines.append(f"    R::store(out,start{k},lanes,{result});")
    lines.extend(["}", "} // namespace", "", "int main(int argc, char **) {",
                  f"    return research::expression::run<R>(argc,signature,{packs},tile);", "}", ""])
    return "\n".join(lines).encode("ascii")


def emit(request: Path, out: Path):
    def identity(data):
        return "sha256:" + hashlib.sha256(data).hexdigest()

    with request.open("rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("expected a regular request file")
        prefix = stream.read(_MAX_PREFIX)
    code = source(prefix, info.st_size)
    _, _, lanes, count, _, batches, *_ = _PREFIX.unpack_from(prefix)
    header = prefix[:_PREFIX.size+16*count]
    if out.suffix != ".cpp" or not out.resolve().is_relative_to(Path.cwd()):
        raise ValueError("use a new .cpp file under the current private directory")
    with out.open("xb") as target:
        target.write(code)
    return dict(ok=True, source=str(out.absolute()), sourceIdentity=identity(code),
                headerIdentity=identity((HERE/"expression_cpu.hpp").read_bytes()),
                bindingIdentity=identity(header), inputBytes=info.st_size, outputBytes=4*lanes*batches)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    generate = commands.add_parser("emit", help="write a new C++ source without building or running it",
                                   allow_abbrev=False)
    generate.add_argument("--input", type=Path, required=True, help="regular recurrence32 request")
    generate.add_argument("--out", type=Path, required=True, help="new .cpp file under the current directory")
    commands.add_parser("reference", help="interpret one small request from stdin, raw words to stdout")
    args = parser.parse_args()
    try:
        if args.action == "reference":
            result = Job.decode(sys.stdin.buffer.read()).reference()
            sys.stdout.buffer.write(result)
            sys.stdout.buffer.flush()
        else:
            print(json.dumps(emit(args.input,args.out), sort_keys=True))
    except (OSError, ValueError) as error:
        print(json.dumps(dict(ok=False, error=str(error))), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
