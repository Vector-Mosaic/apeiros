#!/usr/bin/env python3
"""Run two source-only CPU examples without an account or a Mission Host."""
from __future__ import annotations

import argparse
import hashlib
import json
from math import gcd, isqrt
from pathlib import Path
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parent
if not __package__:
    sys.path.insert(0, str(ROOT))
    import assess
    import managed
    from choice import encode, identity
else:
    from . import assess, managed
    from .choice import encode, identity


def source_pin():
    """Identify this example's local files. This is not a signed Host package."""
    files = ("calculate.py", "assess.py", "choice.py", "managed.py",
             "engineering/range.py", "engineering/range_example.py")
    sources = {name: identity(ROOT / name) for name in files}
    return {"packageId": "apeiros-local-range",
            "identity": "sha256:" + hashlib.sha256(encode(sources)).hexdigest()}


def parameters(d, span):
    if type(d) is not int or not -2**53 < d < 0 or d % 4 not in (0, 1):
        raise ValueError("expected an integer discriminant in (-2^53,0) congruent to 0 or 1 modulo 4")
    if type(span) is not int or not 0 < span < 2**53:
        raise ValueError("expected a positive integer span below 2^53")
    return dict(operation="range", calculationPackage=source_pin(), options=dict(discriminant=d),
                range=dict(start=1, stop=isqrt(-d // 3)+1, span=span))


def read_receipt(path, disposition):
    row = json.loads(managed.private(path.absolute(), leaf=True).read_bytes())
    if (row["schemaVersion"] != managed.STATE or row["disposition"] != disposition or
            row["exitCode"] != (75 if disposition == "saved" else 0) or row["inputs"] != [] or
            row["sourceIdentity"] != identity(ROOT / "engineering/range_example.py")):
        raise ValueError(f"expected a {disposition} forms receipt from this source")
    params = row["parameters"]
    if params != parameters(params["options"]["discriminant"], params["range"]["span"]):
        raise ValueError("parameters or source differ")
    return row


def run_forms(args):
    if __package__:
        from .engineering.range import run
        from .engineering.range_example import forms
    else:
        from engineering.range import run
        from engineering.range_example import forms

    params = parameters(args.discriminant, args.span)
    prior = None
    if args.resume:
        saved = read_receipt(args.resume, "saved")
        if saved["parameters"] != params:
            raise ValueError("use the same discriminant and span")
        prior = {k: saved[k] for k in ("calculationId", "runToken", "sourceIdentity", "files", "progress")}
    token = uuid4().hex
    request = dict(calculationId="forms-" + token, runToken=token,
                   sourceIdentity=identity(ROOT / "engineering/range_example.py"),
                   parameters=params, inputs=[], resumeFrom=prior, resumeMaterials=None,
                   progress=dict(identity=managed.PROGRESS, reference=str(Path.cwd() / (token + ".progress"))),
                   stateReceiptPath=str(args.receipt.absolute()))
    return run(forms, request)


def verify_forms(path):
    if __package__:
        from .engineering.range import verify
    else:
        from engineering.range import verify

    receipt = read_receipt(path, "completed")
    d = receipt["parameters"]["options"]["discriminant"]
    records = verify(receipt["files"][0]["path"], receipt)
    forms = []
    for lo, hi, rows in records:
        for a, b, c in rows:
            if (any(type(v) is not int for v in (a, b, c)) or not lo <= a < hi or
                    not abs(b) <= a <= c or (b < 0 and (abs(b) == a or a == c)) or
                    b*b-4*a*c != d or gcd(a, b, c) != 1):
                raise ValueError("incorrect representative")
            forms.append((a, b, c))
    if forms != sorted(set(forms)):
        raise ValueError("duplicate or unordered representative")
    return dict(discriminant=d, shards=len(records), forms=forms)


def main():
    command = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = command.add_subparsers(dest="action", required=True)
    sub.add_parser("usage", help="show the assessment input and local range source identity")
    sub.add_parser("assess", help="read a pilot assessment from stdin and write a JSON estimate")
    run = sub.add_parser("forms", help="enumerate reduced forms in the current private directory")
    run.add_argument("--discriminant", type=int, default=-23)
    run.add_argument("--span", type=int, default=1, help="leading coefficients per shard")
    run.add_argument("--resume", type=Path, help="a saved receipt from the same directory")
    run.add_argument("--receipt", type=Path, required=True, help="a fresh filename in this directory")
    check = sub.add_parser("verify", help="verify coverage and witnesses against a local receipt")
    check.add_argument("--receipt", type=Path, required=True)
    args = command.parse_args()
    try:
        if args.action == "forms":
            return run_forms(args)
        if args.action == "verify":
            result = verify_forms(args.receipt)
        elif args.action == "assess":
            result = assess.assess(json.load(sys.stdin))
        else:
            result = dict(scope="local source, no Host authentication", package=source_pin(),
                          assessmentExample=assess.EXAMPLE, commands=command.format_help().splitlines())
        print(json.dumps(result, indent=2, allow_nan=False))
        return 0
    except (IndexError, KeyError, OSError, TypeError, ValueError, OverflowError) as exc:
        print(json.dumps(dict(error=str(exc))), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
