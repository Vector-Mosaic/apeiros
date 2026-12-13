# Ask a helper to make a calculation feasible

As a researcher or investigation executive, use a direct organic helper
when engineering work can proceed alongside your own investigation. Give
the helper the decision the computation would change, exact mathematical
inputs and a way to tell a better answer from a faster wrong one. Include
actual limiting measurements if you have them. A short request can refer
to a stable file, a shared Capture or a particular Evidence revision.
Preserve the question and indispensable ground in the applicable scientific
Context before relying on targeted work.

You choose what to use. Your helper works under your assignment in your
private workspace. Agree on separate output names. An organic helper
needing help returns that question to its parent. Role1 assigns a
calculation to a research worker. Its own helpers assist with strategy.

## A request with a checkable answer

Suppose the cost of the next stage of a point search depends on the number
of surviving integers. The following example uses only the Python 3.10+
standard library on Linux. Start in the private workspace. The first command creates
a reference and checks a small interval.

```sh
set -eu
mkdir sieve
cd sieve
cat > reference.py <<'PY'
PRIMES = (43, 47, 53)
LIMIT = 10_000_000_019

def direct(n):
    squares = {p: {y*y % p for y in range(p)} for p in PRIMES}
    for x in range(n):
        value = x**3 - x
        yield all(value % p in squares[p] for p in PRIMES)

if __name__ == "__main__":
    if list(direct(5)) != [True, True, True, True, False]:
        raise ValueError("small interval failed")
    print("four of the first five survive")
PY
python3 -B reference.py
sha256sum reference.py
```

For \(x=0,1\) the value is zero. For \(x=2\) it is 6, with roots
7, 10 and 18 modulo 43, 47 and 53 respectively. Doubling the roots
works for \(x=3\). For \(x=4\), 60 reduces to 13 modulo 47 and
\(13^{23}\equiv -1\pmod{47}\).

For this example use the native `collaboration.spawn_agent` tool with
the following arguments. The inherited history includes the reference
digest. Use your own question and constraints in a real request.

```json
{
  "task_name": "local_sieve",
  "fork_turns": "all",
  "message": "You are my direct organic helper at depth 1. One generation only. Do not delegate further. I am pricing the next stage of a point search. Count integers 0 <= x < 10000000019 for which x^3 - x is a square, including zero, modulo each of 43, 47 and 53. Count each x once. The independently checked sieve/reference.py gives four hits below 5. Keep it unchanged. A byte per candidate would need over 10 GB and I need only the exact count. Compare ways to remove that cost, check full coverage and the last partial interval, and return replayable source, checks, costs and limitations in a shared Capture. Work in sieve/ in this workspace. Stop at the count. I will decide whether to expand the search."
}
```

## What the helper can return

Here the congruences repeat every \(M=43\cdot47\cdot53=107113\).
For \(n=qM+r\), each valid residue contributes \(q\) integers and
one more if it is below \(r\). One method intersects three repeating
byte masks with a native integer AND. The other streams the valid
triples through the Chinese remainder theorem. Each basis element
\((M/p)(M/p)^{-1}_{\bmod p}\) selects one coordinate, so the triples
cover the valid residues exactly once.

This is a possible helper implementation. Run from the workspace root.

```sh
set -euC
cd sieve
cat > methods.py <<'PY'
import hashlib, itertools, json, math, operator, resource, sys, time
from functools import reduce
from pathlib import Path
from reference import PRIMES, LIMIT, direct

M = math.prod(PRIMES)

def valid(p):
    # Euler's criterion for the specified odd primes, including zero.
    return bytes(pow(x**3 - x, (p-1)//2, p) != p-1 for x in range(p))

def masks(n):
    q, r = divmod(n, M)
    rows = (int.from_bytes(valid(p) * (M//p), "little") for p in PRIMES)
    joint = reduce(operator.and_, rows)
    return q * joint.bit_count() + (joint & ((1 << (8*r)) - 1)).bit_count()

def triples(n):
    q, r = divmod(n, M)
    rows = []
    for p in PRIMES:
        basis = (M//p) * pow(M//p, -1, p)
        rows.append([x*basis % M for x, ok in enumerate(valid(p)) if ok])
    tail = sum(sum(xs) % M < r for xs in itertools.product(*rows))
    return q * math.prod(map(len, rows)) + tail

def check(n):
    if n < 0:
        raise ValueError("expected a nonnegative exclusive bound")
    q, r = divmod(n, M)
    start = time.perf_counter()
    count = masks(n)
    second = time.perf_counter()
    other = triples(n)
    third = time.perf_counter()
    whole = bytes(direct(M))
    expected = q * sum(whole) + sum(whole[:r])
    if count != expected or other != expected:
        raise ValueError("different counts")
    for k in (0, 1, 5, M-1, M, M+1):
        control = (k//M) * sum(whole) + sum(whole[:k % M])
        if masks(k) != control or triples(k) != control:
            raise ValueError(f"boundary mismatch at {k}")
    end = time.perf_counter()
    return dict(limit=n, count=count, period=M, per_period=sum(whole),
                tail_length=r, tail_hits=sum(whole[:r]), python=sys.version.split()[0],
                seconds=dict(masks=second-start, triples=third-second,
                             verification=end-third, combined=end-start),
                peak_KiB=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                sha256={p: hashlib.sha256(Path(p).read_bytes()).hexdigest()
                        for p in ("reference.py", "methods.py")})

if __name__ == "__main__":
    print(json.dumps(check(int(sys.argv[1]) if len(sys.argv) > 1 else LIMIT)))
PY
python3 -B methods.py > qualification.json
cat qualification.json
```

The two methods share the local test. The reference independently
enumerates squares, then checks the same complete period and remainder.
The mask uses space proportional to the period. The streaming method
keeps only the local lists, with work proportional to their product.
Neither stores ten billion flags. The report measures one call to each
method, their common verification and peak memory for the whole process.
It excludes interpreter startup and file transfer. A short interrupted
check can be repeated from the beginning. There is no saved checkpoint.

For another workload, compare the approaches that address its actual
cost. A compiled loop, parallel batches, SIMD or an available accelerator
may help when the period or the product itself becomes expensive. Include
preparation, transfers and verification when judging time to a usable
answer. Preserve numerical error bounds where applicable. Follow the
[managed calculation procedure](../README.md#launch-check-and-share)
when relying on preserved work through interruption.

Use `rh_mission_message` to share stable files.

```json
{"operation":"pack_files","paths":["sieve/reference.py","sieve/methods.py","sieve/qualification.json"]}
```

Check for `status=packed` and match the source hashes and paths. Return
the actual `capture_handle`, count, reason the shortcuts work, measured
costs and limitations to the parent. Include the replay command and
dependencies. A useful negative result can explain what still dominates
and when another approach could change the decision.

## Check the return and put it to use

Inspect the received source as data. To replay an exact pack, replace the
example handle in this `rh_mission_message` request.

```json
{"operation":"unpack_files","capture_handle":"capture:<returned-id>","destination":"replay"}
```

Check for `status=unpacked`, verify the original reference digest, and
compare the replay with the report.

```sh
set -eu
cd replay/sieve
sha256sum reference.py methods.py
cat qualification.json
python3 -B methods.py
```

There should be 23, 25 and 21 valid local residues respectively and
12,075 hits per full period. Use the count to size the next search.
A survivor passes three local
conditions. Finding a rational point or establishing rank needs separate
work. When the result matters, use `rh_mission` with `interpret_material`
to preserve the precise supported result and its limits. Credit the helper.
For each file you relied on, a `capture_scopes` entry can use the pack's
`capture_handle` as `captured_material_id` and the integer after `#` in
that file's `artifact_handle` as `artifact_ordinal`. State the `exact_scope`
and whether `coverage` was `complete_artifact` or `partial_artifact`.
For a replay you directly observed, you can also adopt the exact output
as `adopted_root_material` with `channel="shell"`. Keep the actual committed
Evidence ID and revision.

Tell another researcher who can use it via `rh_mission_message` with
`operation=send`, including the handle, Evidence reference, command,
conditions and comparison. The recipient can restore the pack as above.
For example, `python3 -B methods.py 107114` in the restored `sieve`
directory should give one more hit than a full period because zero passes.
Changing the polynomial or moduli requires checking the reduction again.

If interrupted, reconcile messages, native outputs, captures and any
calculation via its original execution and calculation IDs before
repeating work. For `interrupted_helpers`, match the original thread and
turn to what remains useful. Use `followup_task` on that helper or take
over the remaining question. A recovery notice starts no work.
