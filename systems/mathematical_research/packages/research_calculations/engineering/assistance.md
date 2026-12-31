# Make a calculation feasible and pass the method on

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

## When the original program cannot finish

Keep the mathematical question open. If the pieces can progress independently,
a researcher might seek a reducing argument while a helper works on a
different algorithm and another checks its largest inputs. A direct proof
can eliminate the expensive part. A counterexample can change the question.
A very fast program for a different quantity can send everyone in the wrong
direction. Preserve that distinction in any return. Share a discovery that
affects someone else's running calculation directly, including what still
needs it. Check with other consumers before abandoning shared work.

The optional [assistance library](assistance.py) works on ordinary data. From the
[local calculation kit](../README.md) directory use the following imports.

```python
import json, sys
from pathlib import Path
from engineering import assistance as aid
```

Each example stands for an optional part of the exchange. The functions
return data for inspection. They cannot invoke tools, read files from a pack,
authenticate a copied response, certify a method or select research. Use the
original tool results. Keep untrusted material as data inside the Mission.
When a direct request is simpler, make it directly.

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

For this example the request begins with a brief. Inherit the history for
the exact reference digest here. For a fresh approach choose `"none"` and
give the helper the question, essential ground and limits in the brief.
Sharing no conversation history alone cannot establish independence.

```json
{
  "task_name": "local_sieve",
  "fork_turns": "all",
  "question": "I am pricing the next stage of a point search. Count integers 0 <= x < 10000000019 for which x^3 - x is a square, including zero, modulo each of 43, 47 and 53. Count each x once. The independently checked sieve/reference.py gives four hits below 5. Keep it unchanged. A byte per candidate would need over 10 GB and I need only the exact count. Compare ways to remove that cost, check full coverage and the last partial interval. Return the files in a shared Capture. Work in sieve/ in this workspace. Stop at the count. I will decide whether to expand the search."
}
```

With the JSON above as `brief`, print the actual arguments for the native
`collaboration.spawn_agent` tool. Inspect and pass the result to that tool.
Only the eligible parent can start a new direct helper. A continued task on
the original helper can use `followup_task` with the original identity.

```python
print(json.dumps(aid.request(**brief)))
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
[local checkpoint example](../README.md)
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
12,075 hits per full period. Check the interval, inclusion of zero,
multiplicities and endpoints before comparing costs. Here `observed` is
your replay's JSON result and `returned` is the original report.

```python
comparison = aid.compare(observed, {"helper": returned},
    fields=["limit", "count", "period", "per_period", "tail_length", "tail_hits", "sha256"])
print(comparison)
```

You can put several named returns beside the reference. Omit `fields` to
compare whole records. Missing or changed fields appear under `differences`.
Include the domain and definition in the comparison wherever they can vary.
Select fields common to different algorithms when sources or witnesses
legitimately differ. Use exact integers or decimal strings, and verify
approximations with their error bounds separately. Exclude timing fields and
compare those separately under the same workload. Check any disagreement
before relying on that part. Agreement on the selected fields says nothing
about independence, untested inputs or a shared mistake.

Use the count to size the next search.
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

For example, if you examined all three artifacts, take the complete
`pack_files` or verified `unpack_files` receipt as `pack` and the original
reference's SHA-256 in bare hexadecimal as `reference_digest`. The helper
maps your selected passages to the actual artifact ordinals. A file
you only consulted in part belongs in `partial` with its precise passage.
Omit any unrelated files.

```python
sources = aid.scopes(pack, expected={"sieve/reference.py": reference_digest},
    complete={"sieve/reference.py": "The exhaustive square test on a full period.",
              "sieve/methods.py": "The counting methods and boundary checks.",
              "sieve/qualification.json": "The input, counts, timings and source hashes."})
```

Use these as the `capture_scopes` in your interpretation, adding any other
sources you relied on. Describe the operation in searchable language. For
this example, explain why counting periodic filter hits over complete blocks
and a remainder avoids materializing the entire interval. Include the
specific Capture handle, replay command, hypotheses, helper attribution,
checks, original computational cost and remaining limitations. Keep a failed
optimization's counterexample or restriction if it can inform a later decision.
A raw pack alone cannot convey this judgment.

Tell another researcher who can use it via `rh_mission_message` with
`operation=send`, including the handle, Evidence reference, command,
conditions and comparison. The recipient can restore the pack as above.
For example, `python3 -B methods.py 107114` in the restored `sieve`
directory should give one more hit than a full period because zero passes.
Changing the polynomial or moduli requires checking the reduction again.

For a direct message, take the completed `interpret_material` response as
`saved`, your actual Evidence ID as `evidence_id`, the recipient ID as
`peer`, a stable operation ID as `op` and your account of the useful method
and limits as `body`. Include the pack handle in that account. This builds
the arguments for `rh_mission_message`, pinned to the saved revision.

```python
notice = aid.handoff(saved, evidence_id, operation_id=op, body=body,
    target={"kind": "participant", "id": peer})
print(json.dumps(notice))
```

Use a responsibility target for its current holder. Use `attention="next_input"`
for a time-sensitive change. Check `delivery_receipt` after a personal send.
A stored message alone cannot establish delivery or use. Reconcile an
uncertain effect before retrying, preserving the original request. Leave
routine results in Evidence. Protect independent openings and review
boundaries.

## Find a reusable method even without a message

A precise Evidence reference in a received message can be used immediately.
Take it from `references`, check that it is the one you need and pass the
following result to `rh_mission_research_read`.

```python
read = aid.revisit(reference, "Check which periods and endpoints the sieve covered.")
print(json.dumps(read))
```

Inspect the argument, sources, limitations and any corrections in the
returned record. To compare that revision with possible transfers, add
`query=` with your own description of the operation you need. This requests
an unscoped comparison. For independent formulation decide when to seek
this exposure.

With only a question, begin with an ordinary unscoped Discovery request.
Choose your own mathematical wording. For example, this asks for the
operation without assuming its name.

```json
{"mode":"retrieve","selection":{"mode":"discover","purpose":"Find a way to count without storing every item.","query":"How can I combine repeating tests on an interval and count exactly through an incomplete last block?"}}
```

Follow promising hits to exact sources. For very recent work use Mission
search as well, for instance with the following request.

```json
{"mode":"retrieve","selection":{"mode":"search","kinds":["evidence"],"query":"masks and CRT","purpose":"Find a method for counting periodic filter hits."}}
```

Follow returned pages as useful. A miss may reflect indexing delay or other
wording. A match alone cannot justify reuse. In another investigation,
recheck the smallest instance that could distinguish the two domains before
scaling. Record the new use, difference or failure in its own scope, with the
original revision and contributor. Optional `source_comparisons` in
`interpret_material` can express the source's argument, your application and
the actual consequence. Preserve any relied-on dependencies in their proper
owner. A method from another collection can inform the mathematics without
granting access to its original files. File unpacking is scoped to the
current Mission.

If interrupted, reconcile messages, native outputs, captures and any
calculation via its original execution and calculation IDs before
repeating work. For `interrupted_helpers`, match the original thread and
turn to what remains useful. Use `followup_task` on that helper or take
over the remaining question. A recovery notice starts no work.
