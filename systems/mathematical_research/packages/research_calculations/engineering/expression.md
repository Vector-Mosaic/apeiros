# Define and check a batch of modular calculations

Use [expression.py](expression.py) for a finite calculation that repeats
the same arithmetic on independent inputs. Supply the two update
expressions, initial conditions, static tables and number of rounds.
The Python library builds a numerical request and can evaluate it on the
CPU. **Device comparisons require an authorized staging operator.** The
library cannot submit jobs or grant access. Keep live data out of staging.
See the [arithmetic and byte layout](../blackwell/expressions.md). When
`managed.guides.expressionCpu` is present, use that guide to generate a
private native CPU implementation of the same formula.

## Try two different calculations

[Check the package](../README.md#discover-and-verify-the-installation)
and use the absolute path of its launcher as `entry`. Compare the whole
`calculationPackage` pin with the one supplied for this work. Use a fresh
private directory. The following prepares two small request and reference
pairs and compares two CPU methods for each. It launches no device job.

```sh
/usr/bin/python3 -I -B - "$entry" <<'PY'
from pathlib import Path
import json, subprocess, sys

entry = Path(sys.argv[1])
check = json.loads(subprocess.check_output([sys.executable, "-I", "-B", str(entry), "check"]))
sys.path.insert(0, str(entry.parent))
from engineering.expression_examples import automata, determinants

print(check["calculationPackage"])
for build in (determinants, automata):
    job, direct = build()
    digest = job.verify(direct)
    for suffix, data in ((".in", job.encode()), (".out", direct)):
        with open(build.__name__ + suffix, "xb") as stream:
            stream.write(data)
    print(build.__name__, job.batches, job.output_bytes, job.input_sha256, digest)
PY
```

The [examples](expression_examples.py) use the same interface.

* For each symmetric tridiagonal matrix with constant diagonal `d` and
  adjacent entry `e`, start with 1 and 0. Update both values to
  `(d*x − e²*y, x)` modulo a composite integer. Eleven steps give the
  determinant of the order-eleven matrix. The direct check expands the
  determinant. Only fixed points and disjoint adjacent swaps can
  contribute. There are `binom(11−k,k)` placements of k such swaps.
  Each contributes `(−1)^k d^(11−2k) e^(2k)`.
* For a periodic binary automaton, encode the occupied sites in a word.
  Update the sites by taking the exclusive OR of two rotated copies.
  Accumulate the population after each update, wrapping at 2³².
  The direct check moves individual site indices and takes the symmetric
  difference of their sets.

## Change the arithmetic

With the same import setup, define a different update and reuse its fixed
data with new batches. Here a column holds a distinct multiplier for each
lane. The other term uses the previous state and the current step.

```python
from engineering.expression import Coverage, Job, Mismatch, Program

p = Program(lanes=4, columns=([0, 3, 17, 128],), rounds=20, modulus=101)
s0, s1, s2, s3 = p.s
term = p.columns[0]*p.x + p.y + p.step
formula = p.finish(p.choose(p.lane < s2, term, term - s3), p.x)
rows = [(0, 1, 2, 11), (1, 0, 3, 5), (9, 7, 1, 2)]
job = formula.job(rows)
more = formula.job([(10, 0, 4, 9)])
control = formula.job(rows, reuse=False)
same = Job.decode(job.encode())
if same != job or control.reference() != job.reference():
    raise ValueError("changed job or reload result")
```

Each batch starts all lanes with `(x, y) = (s0, s1)`. The four parameters
stay available throughout. The two expressions passed to `finish` read
the **old** state and update together. Only final x is returned. Read
the response with `struct.iter_unpack("<I", output)` in batch order,
then lane order starting at zero. Each word is exactly four bytes.

| Ingredient | Meaning |
|---|---|
| `p.lane`, `p.step` | Zero-based indices. Every input, index, literal and intermediate is reduced in the chosen ring. |
| `p.columns` | Up to 32 fixed columns, one unsigned 32-bit word per lane in each. Supply four unsigned 32-bit words per parameter row. |
| `modulus` | Zero or omitted for arithmetic modulo 2³². Otherwise use 2 through 2³¹−1, including composites. Signed Python integer literals are normalized. |
| `+`, `-`, `*`, `==`, `<`, `>` | Arithmetic and comparisons of nonnegative residues. Comparisons return 0 or 1. |
| `p.choose(test, yes, no)` | Any nonzero residue selects yes. Python control flow cannot test a symbolic value. |
| `&`, `^`, `\|`, `<<`, `>>` | Modulus zero only. Logical shifts use the low five bits of the shift count. |
| `p.popcount(x)`, `p.mulhi(x,y)` | Modulus zero only. Count set bits or return the upper 32 bits of the unsigned product. |

Choose 1 through 65,535 rounds. A positive lane count and batch count
must each fit u32. The graph retains at most 255 nodes, sharing identical
terms and discarding unused ones. No lane can read a neighbor or select
an address. All batches in one request share one graph and fixed table.
Mode `reuse=False` repeats the fixed transfer to measure reuse on the
same arithmetic. Separate jobs share no device state.

When any witness satisfying a separately defined arithmetic relation
settles the question, the [positive witness guide](witness.md) shows how
to check a candidate without first calculating the exact answer. The
handoff below uses an independently known result.

## Prepare an operator handoff

Only proceed with a device comparison on staging when the verified
`check.operations` includes `recurrence32` with backend `gpu` and the
operator confirms that exact release. Use the operation's `version` as
`release`. Otherwise the CPU authoring and checking functions, when
present, can still be used on their own.

For a bounded pilot, measure preparation, checking, transfer, execution,
delivery and recovery at the intended shape. Count the full reference and
returned arrays, the original request, each retained part and their
in-memory copies. `job.reference()` interprets every node at every
round in every lane of every batch. For a large case, use a separately
checked calculation of all outputs with independent arithmetic. Retain its
source, dependencies, qualification, input association and output order.
A digest can identify a reference. It cannot establish independence.

For a file-based handoff, [prepare and recover parameter ranges](parts.md).
The library calls below support custom private programs.

Split **parameter rows** at half-open boundaries. Splitting lanes changes
the lane indices. Retain the original full request, authoring source,
mapping from positions to inputs, package pin, release and direct checks.
Use the original job ID supplied by the operator for this particular part.
The example continues in the same Python program with the verified
`check` reply, `release` and that `job_id`.

```python
package = check["calculationPackage"]
coverage = Coverage(job, calculation_package=package, release=release)
lo, hi = 0, 2
part = job.part(lo, hi)
expected = part.reference()
reference = part.pin(expected, oracle_identity=package["identity"])
binding = coverage.bind(lo, hi, job_id=job_id, reference=reference)
for name, data in (("whole.in", job.encode()), ("part.in", part.encode()), ("part.out", expected),
                   ("binding.json", json.dumps(binding).encode())):
    with open(name, "xb") as target:
        target.write(data)
```

For an outside reference supply its original bytes as `expected` and
the verified `sha256:` identity of its producer as `oracle_identity`.
Compare the retained binding with that original association before use.
Keep the binding before dispatch. If offered by the staging launcher,
`tile --input part.in --expected part.out` checks the shape and identifies
the pair for the operator. The operator pins the exact files, keeps the
independent reference on the guest and handles transport. Only the typed
numerical request crosses to the device. Never supply code, paths, flags,
credentials or commands through it.

## Verify, recover and share

Obtain the actual delivered bytes as `output` and the trusted staging
comparison as `receipt`. Keep the original job ID through a lost response
and ask the operator to reconcile its state. A gap in coverage alone
cannot tell you whether a dispatch is still active.

The operator can provide just the following fields from the authenticated
`rh.math.transfer.v1` comparison, retaining the same nesting. Keep machine
paths, commands, access material and unrelated records out of the handoff.

| Object | Fields |
|---|---|
| Top level | `schema`, `job`, `verified` |
| `pin` | `plan.job`, `plan.release`, `operation`, `input_bytes`, `input_sha256`, `expected_bytes`, `expected_sha256` |
| `host` | `schema`, `job`, `release.id`, `phase`, `request_sha256`, `result_sha256`, `release_evidence.released` |
| `guest` | `verified`, `durable`, `compared_bytes`, `logical_slices`, `first_mismatch`, `first_mismatch_slice`, `result_sha256` |

```python
try:
    confirmation = coverage.accept(binding, receipt, output, reference=reference)
except Mismatch as error:
    print(json.dumps(error.detail))
    raise
print(coverage.missing())
```

`accept` checks the original binding, byte-for-byte equality, terminal
device result, released allocation, durable guest comparison and full
byte and batch counts. Keep the returned subset for recovery. The
library cannot authenticate the provenance of a JSON object. An
outstanding operator acknowledgement still belongs to that operator.

For recovery, reconstruct the full job with `Job.decode` from the
original input, check the same package and release and create a fresh
`Coverage`. For each completed range, remake `reference` from the
original independent bytes and producer identity. Read the **retained**
binding and confirmation and call `accept` with the retained result.
A failed range receives no credit, including its matching prefix.
`missing()` lists uncovered intervals. After they are resolved,
`finish()` requires exact coverage and returns ordered
`(lo, hi, job_id)` triples. Consume the checked outputs in this order.
Even identical inputs at two positions need their own coverage.

For CPU-only comparisons, `part.verify(output)` interprets the request.
`part.verify(output, reference=reference)` compares the supplied
reference directly. Both return the output SHA-256 on success. Neither
establishes device execution. For a managed CPU computation of independent
intervals, see [range recovery](range.md). Device jobs stay under operator
control.

For authorized [sharing](../README.md#launch-check-and-share), capture
the authoring source, typed request, mathematical scope, mapping, original
binding, independent reference with its producer, returned bytes and
checked confirmation. For a disagreement include the original diagnostic,
job ID, part interval and both unmodified outputs. The first differing byte,
batch and lane are zero-based **within that part**. Add its lower bound to
the batch number to recover the original position. Unpack into a private
destination, recheck trusted identities and decode the numeric job as data.
Review received source separately. A match covers the finite expressions
on these inputs. The mathematical interpretation and any further claims
remain with the researcher.
