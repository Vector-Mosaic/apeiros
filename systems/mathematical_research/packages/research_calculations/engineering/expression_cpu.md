# Compile an exact recurrence for the CPU

Use this method when a large collection of independent inputs follows the
same arithmetic for a fixed number of rounds. Describe the calculation in
[expression.py](expression.py). Try a small case with a separate mathematical
check. If repeated interpretation costs too much, [emit C++](expression_cpu.py)
and build it with the [native toolkit](native.md). By default the compiled
program distributes batches and lanes across an OpenMP team. You can also
run the same arithmetic directly on one thread.

## Try a polynomial recurrence

Let F₀ = 0, F₁ = 1 and Fₖ₊₁ = d Fₖ + Fₖ₋₁ modulo 101. Lane i uses
d = i + shift. Starting at (1,0), twelve updates give F₁₃. An independent
expansion sums over arrangements of single and double steps across twelve
positions. With j double steps there are binom(12−j,j) arrangements, each
contributing d raised to 12−2j.

Use a fresh private calculation directory. Set `entry` to the absolute
installed launcher from [calculation usage](../README.md#discover-and-verify-the-installation).
Compare the whole package pin from `check` with the one for your work.
Look for the companion identity under `usage.engineering.nativeSdk`.
When the compiler is absent you can still use the Python calculation
if the authoring library is available.

```sh
/usr/bin/python3 -IB "$entry" usage --format text
/usr/bin/python3 -IB "$entry" check
eng="$(dirname "$entry")/engineering"
```

This program forms three parameter rows, checks the interpreted result and
writes the numerical request and independently computed answer.

```sh
/usr/bin/python3 -IB - "$entry" <<'PY'
from math import comb
from pathlib import Path
from struct import pack
import sys

sys.path.insert(0, str(Path(sys.argv[1]).parent))
from engineering.expression import Program

values = list(range(259))
shifts = (0, 17, 0xffffffff)
p = Program(lanes=len(values), rounds=12, modulus=101, columns=(values,))
d = p.columns[0] + p.s[2]
formula = p.finish(d*p.x + p.y, p.x)
job = formula.job((1, 0, shift, 0) for shift in shifts)
result = bytearray()
for shift in shifts:
    for i in values:
        value = sum(comb(12-j, j)*pow(i+shift, 12-2*j, 101) for j in range(7))
        result.extend(pack("<I", value % 101))
expected = bytes(result)
print(job.input_sha256, job.verify(expected))
for path, data in (("recurrence.in", job.encode()), ("recurrence.expected", expected)):
    with open(path, "xb") as output:
        output.write(data)
PY
```

Now build the program. Run from the same private directory and check the
exit status before using any output. Use new source and build paths. Keep
the emitted identities, the included [header](expression_cpu.hpp), build
records, sources and data together for reproduction.

```sh
/usr/bin/python3 -IB "$eng/expression_cpu.py" emit --input recurrence.in --out recurrence.cpp
/usr/bin/python3 -IB "$eng/native.py" build recurrence.cpp --out current --inspect
current/program <recurrence.in >recurrence.out 2>recurrence.stats
/usr/bin/python3 -IB - <<'PY'
from pathlib import Path
import json

stats = json.loads(Path("recurrence.stats").read_bytes())
if not stats["ok"] or Path("recurrence.out").read_bytes() != Path("recurrence.expected").read_bytes():
    raise ValueError("the compiled answer did not match the expansion")
print(stats)
PY
```

See [two other constructions](expression_examples.py) for a determinant
over a composite ring and a periodic binary automaton. Each example has
its own check of the intended mathematics.

## Define another calculation

Pass `Program` a positive lane count, 1 to 65,535 rounds, an optional
modulus and up to 32 fixed columns. Each column contains one unsigned
32-bit word per lane. Set `modulus` to zero or omit it to wrap at 2³².
An explicit nonzero modulus can be any integer from 2 to 2³¹−1.

* `p.lane` and `p.step` start at zero. `p.columns[i]` reads that lane's
  fixed value. Each row of `formula.job(rows)` provides four unsigned
  32-bit values available as `p.s[0]` through `p.s[3]`. Both the lane
  count and the number of rows must fit unsigned 32 bits.
* Every lane in each row starts at (s₀,s₁). Write the next two values
  with `p.finish(next_x, next_y)`. Both expressions read the same old
  `p.x` and `p.y`. Every input, index, integer literal and arithmetic
  result denotes its least nonnegative residue. Signed literals are fine.
* Use `+`, `-`, `*`, `==`, `<` and `>`. Comparisons return 0 or 1.
  Use `p.choose(condition, yes, no)` for a choice. Any nonzero residue
  selects yes. Python control flow cannot test a symbolic expression.
* With modulus zero, `&`, `|`, `^`, `<<` and `>>` work on words. Shifts
  are logical and use only the low five count bits. `p.popcount(a)`
  counts set bits and `p.mulhi(a,b)` gives the upper 32 bits of the
  unsigned 64-bit product.
* The expression may contain up to 255 nodes. Shared terms can be used
  several times. Each lane updates independently. Results are final x
  values, one little-endian 32-bit word per lane, in increasing lane
  order within each successive row. Decode with
  `struct.iter_unpack("<I", result)`.

`job.encode()` gives the complete numerical request. To recover it use
`Job.decode(data)`. The emitter validates the file length and graph from
at most the first 4,136 bytes. All remaining column and row bit patterns
are valid. It emits fixed C++ operations and unsigned integer constants.
No paths, option strings or text from the request enter the source.

### Reuse the executable

Keep the graph, modulus, number of rounds, dimensions and mode fixed.
Change just the column values or the four words in each row. For example,
`formula.job([(1,0,2,0), (1,0,3,0), (1,0,4,0)])` makes a second request
for the polynomial executable. A new column of the same length requires
constructing another `Program` with the same expressions. Compare the
`bindingIdentity` from emission when deciding which executable to use.
It identifies the complete encoded header and graph. Keep each full
input digest separately because the binding excludes the numerical data.

The program checks the entire header and graph byte for byte, reads the
declared data and checks for end of input before computing. A different
ordering of nodes can require a new build even for equivalent mathematics.
A change to `reuse` also changes the binding. Both modes read the same
shared CPU table. Failed input checks produce a diagnostic on stderr and
no answer. Treat any nonzero exit, partial output or missing terminal
record as failure.

## Measure complete work

For a small pilot, compare the available builds against the Python
interpreter. The reference command reads one request on stdin and writes
raw words on stdout. It evaluates every node for every lane and round.
All implementations use the same encoded formula and its definitions.
Agreement can expose a compilation error while missing an incorrect model.
Check the original question separately, as with the expansion above.

```sh
/usr/bin/python3 -IB "$eng/native.py" build recurrence.cpp --out direct --flag=-fno-openmp
/usr/bin/python3 -IB "$eng/native.py" build recurrence.cpp --out portable --portable
/usr/bin/python3 -IB "$eng/native.py" compare --out pilot --input recurrence.in \
  --dependency "$eng/expression.py" --reference "\"$eng/expression_cpu.py\" reference" \
  current/program direct/program portable/program
```

The `direct` build keeps the native CPU target, vector width and packs
per task. It omits the OpenMP runtime and executes every task on the
calling thread. For short calculations, starting and coordinating a team
can outweigh the time saved by sharing the work. Longer recurrences or
larger tables can benefit from more threads. Measure both builds from
the same emitted source under the expected load. Here the default build
is the baseline for 16 paired rounds.

```sh
/usr/bin/python3 -IB "$eng/native.py" compare --out timings --input recurrence.in \
  --rounds 16 --shape '259 lanes x 3 rows, 12 rounds modulo 101' \
  --dependency "$eng/expression.py" --reference "\"$eng/expression_cpu.py\" reference" \
  current/program direct/program
```

Read the [native comparison guide](native.md#measure-checked-work) for
balanced timing and the conditions for reusing measurements. Compare
`throughCheckNs` for launch through output checking. Keep input
preparation, emission, compilation and independent checking costs in
the decision. A small case can be dominated by startup. Test the actual
shape and expected number of repetitions before selecting a method.
Inspect the generated source and the linked instructions when choosing
between alternatives. Rebuild on a changed CPU target or package.

The successful program's stderr record reports `backend`, actual thread
count `threads` (one for the direct build), lanes per vector `width`,
independent `packs` per task, task count, shape and byte counts.
`read_ns` includes the input checks.
`compute_ns` includes allocation of the answer and any OpenMP startup.
`write_ns` runs through flushing stdout. Process startup, durable storage
and independent comparison need separate accounting.

### Arithmetic choices

On AVX-512 targets word and power-of-two rings use 16 lanes per vector.
Other moduli use eight lanes with 64-bit products. For p = 2ᵏ−1, fold the
high bits into the low k bits. A product and up to two additions of
canonical operands give at most p²−1, so one fold and one conditional
subtraction suffice. The emitter can combine such single-use terms
without changing a comparison or another consumer's value.

For other moduli, estimate the quotient using a reciprocal rounded down.
Let j = floor(log₂ p). With IFMA, use s = max(0,j−10), h = floor(x/2ˢ)
and take the high 52 bits of h times floor(2⁵² × 2ˢ / p). For x below
p², h is below 2⁴². The discarded terms lose less than 2ˢ/p + h/2⁵²,
below one. The resulting remainder needs at most one subtraction.
Without IFMA, use s = j and 32 reciprocal bits. Then h is below 2³²
and at most two subtractions suffice. Neither method assumes primality.
The portable build uses unsigned C++ arithmetic and integer remainder.

### Products of many factors

For a bilinear expression with coefficients fixed through the rounds,
the emitter can move work outside the loop. It uses

```text
xy + Ax + By + C = (x + B)(y + A) + (C − AB)
```

This saves repeated products even when the coefficients depend on the
lane or parameter row. The emitter uses the identity when it can remove
state-dependent multiplications without absorbing a shared calculation.
It places intermediate results near their first use. Distinct consumers
still see the same numerical value.

For odd moduli on IFMA targets, multiplication chains can use Montgomery
arithmetic with radix R = 2⁵². To divide ab by R modulo p, choose
m = ab p⁻¹ modulo R. The low digits of ab and mp agree, so subtracting
their high digits gives (ab−mp)/R exactly. Add p to keep the result
positive. This works for odd composites as well. Mersenne moduli keep
their direct fold.

* With `avx512_montgomery`, a chain of k products has accumulated a
  factor R⁻ᵏ. Multiply by R raised to k+1 in one final Montgomery
  operation to restore the ordinary residue. This happens before a
  comparison, a shared use or a state update.
* With `avx512_montgomery_state`, every changing expression is itself a
  product or a bilinear factor, with no dependence on the round index.
  Keep the state and coefficients scaled by R across rounds. Multiplying
  two scaled values and dividing once by R preserves this convention.
  Remove the scale once when returning the last x.

The factor correction is included at the scale of the result. Internally
the state is below 3p and adding a canonical coefficient keeps an operand
below 4p. Thus ab/R is below p even at the largest permitted modulus.
Only the representatives differ. The returned words are canonical.

### Size and recovery

For a lanes, b nodes, c columns and n rows, the request occupies
56 + 16b + 4ac + 16n bytes. The reply occupies 4an bytes. The executable
holds the numerical data and full answer in memory. Include retained
files, the compiler's working set, any Python copies and other processes
when assessing capacity. Work scales with the product of lanes, rows
and rounds, with different costs for different expressions.

A foreground invocation has no internal checkpoint. For longer work
choose measured, recoverable units. `job.part(lo, hi)` preserves lane
numbers and selects a half-open interval of parameter rows. Keep each
interval's original position and verify complete ordered coverage. A
shorter final interval needs its own executable if the row count differs.
Splitting lanes changes `p.lane`. For durable progress, use the
[range library](range.md) and include the native program's own internal
parallelism and interruption cost in the design.
