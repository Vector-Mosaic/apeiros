# Finite level-90 sums

A calculation checks a specified signed sum, including arithmetic and Taylor
error for the supplied terms. Additional centers, outer quadrature,
discretization and any derivative or nonvanishing claim need their own
evidence. The controls below use generated inputs and convey no research
conclusion.

## Build and test

From this directory on Linux with C++20, GMP and OpenMP, use a fresh working
directory. The first control covers 513 rows in three cases and checks the
native arithmetic against an independent exact calculation.

```sh
set -eu
out="$(mktemp -d)"
g++ -O3 -march=native -std=c++20 -fopenmp contract.cpp -lgmp -o "$out/contract"
python3 -B qualify.py --binary "$out/contract" --out "$out/control" --profile smoke
```

To exercise the analytic inputs, add python-flint 0.8.0. The following
eight-row sample covers only a small part of the 64,512-row orbit.
The finite controls check signed supports, schedules, rounding, carries,
input rejection and interrupted work. The optional external-comparator case
in `test_centers` is skipped when no separate comparator is supplied.

```sh
python3 -B qualify.py --binary "$out/contract" --out "$out/jet" --profile jet --samples 8
export CENTER_CONTRACT="$out/contract"
python3 -B -m unittest -v test_schedule test_tensor_inputs test_tensor_contract \
  test_center_capacity test_jet_inputs test_stream test_parallel_stream test_centers
```

For a full supplied center, pass `--profile jet --plan center.json` instead
of `--profile jet --samples 8`. The full calculation is substantially larger.
Review `qualify.py --help` and measure a representative pilot first.
[stream.py](stream.py) handles an ordered batch with one center active at a
time. Check the output's `report.json`, input and executable bindings,
signed terms and scope of the error. Keep the directory intact. After a
saved exit 75, rerun the same command with the same inputs and output
directory. The separate `vm-performance` selector is optional and is not
included in this source distribution. The examples use no selector.

## Optional vectorized transport

On an x86-64-v4 CPU with AVX-512 IFMA only, add the development headers for
FLINT 3 and MPFR and compile the fixed-point transport. It includes the
[Fourier implementation](chart_fourier.cpp). This step is independent of
the basic arithmetic checks. Use the original inputs, compare the exact
sum and verify the error budget before reusing a result for a new question.

```sh
g++ -std=c++20 -O3 -march=x86-64-v4 -mavx512ifma -Wall -Wextra -Werror \
    -fopenmp -fPIC -shared -Wl,-z,defs chart_fixed.cpp -lflint -lmpfr -lgmp -o "$out/libchart_fixed.so"
export CHART_FIXED_LIBRARY="$out/libchart_fixed.so"
python3 -B -m unittest -v test_chart_fixed test_chart_driver test_tensor_oracle
```

## A researcher-supplied calculation

Supply one private UTF-8 JSON file with the following exact shape. The example
uses two character transformations and evaluates the second one twice.

```json
{
  "schema": "level90-plan.v1",
  "center": {"x": [-2, 7], "y": [4, 3]},
  "n": 1009,
  "characters": [
    {"j": 37, "b": -5, "c": 180},
    {"j": -7, "b": 8, "c": -90}
  ],
  "terms": [
    {"pattern": 1, "x": 90, "y": -90, "sign": -1},
    {"pattern": 0, "x": 0, "y": 0, "sign": 1},
    {"pattern": 1, "x": -3, "y": 4, "sign": 1}
  ]
}
```

* `center` is the identity-sheet point `z0 = X0 + iY0`. Each coordinate
  is an integer pair [numerator, positive denominator], with `Y0 > 0`.
  The computation uses all 64,512 rows. Omit `patterns` and set
  `samples` to 64512.
* `n` is an integer greater than one and coprime to 51,128. Each integer
  triple selects `gamma = [[1+bc,b],[c,1]]`, with `c` divisible by 90.
  At each local modulus right-multiply the HNF representative by
  `gamma^-1` before computing the character at `u(ju+nv)`. The independent
  checker uses the inverse wire permutation and enumerates quadratic
  residues. It verifies every zero and signed index from the raw HNF
  rows or verifies the full factors on the [compact path](#compact-character-products).
* `terms` uses zero-based pattern indices, integer coordinates in −90..90,
  and signs −1 or +1. Every pattern must be referenced. Repetition and
  cancellation are allowed. Both lists must be nonempty. The number of
  terms and pattern count must each fit unsigned 32 bits. For expanded
  selectors, 19,680 times the pattern count must also fit in 32 bits.
  For more than 218,240 patterns, use the compact path.
  Unexpected or duplicate fields, booleans and floating-point inputs fail
  validation.

For an HNF matrix `alpha` and the form `g` in [jet_inputs.py](jet_inputs.py),
the analytic row value is `Y0 (g|_2 alpha)(z0 + Y0 v)`, where
`v = (x+iy)/512` comes from the term. Compute its signed character sum over
all rows for the selected pattern. Multiply that result by the term's
`sign` and sum over the supplied terms. The runner compares exact integer
results across the selected CPU methods, including sorted, fused and folded
routes. It verifies the finite sum independently by monomial moments.

The report identifies `input_kind=level-90-research-center` and
`outer_kind=research-plan`. The exact input bytes determine
`cases[0].plan_sha256`, the checkpoint identity and the measurement key.
Changing the plan, even just the whitespace, requires a fresh calculation.
The report omits the raw plan. Protect the plan, checked outputs and saved
computation state as research inputs and results.

Read `cases[0].outer` as a complex numerator `real + i imag` over
`2^denominator_bits`. Its absolute error bound is
`error_numerator / 2^error_denominator_bits`. For a supplied plan this
includes the omitted Taylor tail. Take a rational upward bound on each
`|4v|` by rounding the square root of `x²+y²` up to multiples of `2^-32`
and dividing by 128. Charge the Cauchy bound from
[taylor_tail](jet_inputs.py) once per contributing HNF, including repeated
occurrences, then round each equal-radius group upward. The finite bound
and added tail are shown separately in `outer.error_scope` in the same
units. This controls only the supplied sum. No other centers, outer
quadrature, derivative, nonvanishing or global research claim is inferred.

## Ordered batches

The batch
contains a nonempty ordered list of complete plan objects. Each plan can use
a different rational point, character list and term schedule. Intentional
repetitions contribute once per occurrence. Keep the supplied plan descriptions
within available memory. The parser validates the entire input document at
startup. Large studies can supply separate ordered batches, retaining their
coverage and signed contributions. The working set for *computed coefficients*
is one center regardless of the number of plans.

```json
{
  "schema": "level90-batch.v1",
  "plans": [
    {
      "schema": "level90-plan.v1",
      "center": {"x": [1, 8], "y": [3897, 3200]},
      "n": 1009,
      "characters": [{"j": 4, "b": 0, "c": 0}],
      "terms": [{"pattern": 0, "x": 13, "y": -7, "sign": 1}]
    },
    {
      "schema": "level90-plan.v1",
      "center": {"x": [-2, 7], "y": [4, 3]},
      "n": 1009,
      "characters": [{"j": 37, "b": -5, "c": 180}],
      "terms": [{"pattern": 0, "x": -3, "y": 4, "sign": -1}]
    }
  ]
}
```

## Arithmetic and control

For each positive divisor `m` of 6,391 and `0 ≤ k < 51128/m`, take the Hermite
normal form with rows `(m,k)` and `(0,51128/m)`. Generate the orbit in a
permutation that interleaves the strata. Each sign is the product of the
quadratic characters at 7, 11 and 83 and the character of discriminant −8.
For the transformed row `(u,v)` the character argument is `u(ju+nv)`.
Multiplying either representative by an invertible scalar multiplies the
argument by a square. A full support has 4 × 6 × 10 × 82 = 19,680 nonzero
positions. Tests recompute signs using the original rows and sets of squares.

The two primitive outputs are the normalized real and imaginary coefficients
through degree 105. Divide term j by `4^j` and scale each component by
`2^144`. The literal path uses 320-bit enclosing arithmetic to charge the absolute distance
from the actual quantized integer, including input radius and rounding.
Add the analytic model allowance once per contributing jet and round the
sum outward to units of `2^-192`. On the evaluation disk `|4v| ≤ 1`,
the triangle inequality gives the bound for the finite polynomial. Retain
the exact complex numerator and bound numerator as decimal strings in each
case's `outer`.

For the level-90 form, the literal 180-point chart uses a separate
`1.93e-39` allowance for truncation and aliasing in the first 106 transported
coefficients, weighted at radius 1/4. This is a per-jet allowance, applied
at every occurrence. For 1,024 unit-weight labels on a full orbit the
20,152,320 contributing jets use a total chart allowance of `3.88939776e-32`.
`outer.error_scope` separates this allowance from a bound on the remaining
arithmetic and rounding errors. The latter is rounded upward in units of
`2^-192` by subtracting the floor of the chart charge from the finite
bound. Use `outer.error_numerator` and `outer.error_denominator_bits` for
the combined bound. The chart charge covers no terms beyond degree 105.

### Compact character products

The [compact input](tensor_inputs.py) uses operation 4 of the same
`RHMATH01` header with 64,512 rows and 212 columns. It stores
112 signed bytes per pattern followed by the same matrix. These are the
four local functions in coordinate order 8, 7, 11, 83. The odd
coordinates include infinity. The functions contain 4, 6, 10 and 82
nonzero signs. Their product encodes exactly 19,680 signed physical rows.
The response still occupies 5,088 bytes per pattern. Allow for the
entire matrix, response, generated rows, private scratch and the signed
schedule. Keep the plan itself in the calculation inputs.

The [native contraction](tensor_contract.hpp) enumerates every HNF
once and checks that the map to local coordinates is bijective. Merge
patterns only on complete signed prefixes. Normalize the first three
factors by carrying their overall sign into the fourth. Group first by
the dyadic and 7 factors, then by 11. Apply the 83 factor for each
original occurrence and keep its index. Each of the four radix-2^48
digits accumulates in a signed 64-bit lane. Even with carry the absolute
load is bounded by 19,680 times 2^48, below 2^63. Normalize modulo
2^192. The magnitude bound 19,680 times 2^174 is below 2^189.

The independent check uses different projective representatives, direct
quadratic residues and a CRT inverse to recover the physical rows. With
`U=X-cY`, the local input is `n U (Y + (j/n-b) U)`. Invert `n`
separately in each local ring. Multiplying a representative by a unit
introduces an invertible square, which also equals one modulo 8.
Check every local value and full support count. The [GMP calculation](tensor_oracle.hpp)
uses the dyadic and 11 factors together, then 7, then 83. It checks
four groups of 53 components by balanced radix-2^192 arithmetic.
Separately add every selected physical error with positive weight.
Each charge is below 2^64, so the sum is below 2^79 in Q192 units.
Compare every response byte and the exact outer value. Expect the same
response digest, signed result and error terms as the expanded control
on identical rows. The request digests differ by encoding.

### Integer contraction and evaluation

The expanded CPU input (`center.request`) begins with `RHMATH01`,
followed by four little-endian unsigned 32-bit integers for operation 3,
pattern count, row count and 212 columns. For `p` patterns, the next `p + 1`
unsigned 32-bit offsets start at zero and delimit the signed 32-bit selectors.
A selector's sign is its weight and its magnitude is a one-based row number.
Within each support the row numbers increase strictly. The row-major matrix
follows the selectors. Columns alternate real and imaginary signed 192-bit
little-endian integers for degrees 0 through 105. `center.expected` holds
the independently checked coefficient sums by pattern and column.

Input magnitudes stay below `2^174` with fewer than `2^16` additions. Every
intermediate sum is smaller than `2^190` in magnitude. The dense method
carries at every addition. The sparse method accumulates signed 32-bit
digits into 64-bit lanes and carries only at the end of each block. The
independent checker evaluates all the real-jet columns as one balanced-radix
integer.

The distinct-label and plan comparisons add a fourth candidate,
`folded-fused`. Group by
`(m, k mod (6391/m))`, leaving eight rows indexed by `t = k/m mod 8`.
Here `c` is even, so replacing `t` by `t+4` leaves the transformed first
coordinate unchanged modulo 8 and adds four to the second. The odd
character factors remain identical. The dyadic factor vanishes on one
parity and reverses sign across the four-step shift on the other parity.
The kernel checks the actual signed input for that structure and rejects
incompatible patterns. For each group compute `D_t = A_t - A_(t+4)` and
the four possibilities `D_t ± D_(t+2)` for `t` equal to 0 or 1. Every active
group now contributes one signed precomputed row. This reduces the per-pattern
count from 19,680 to 4,920 without changing the error charge or wire data.
`contract_seconds` includes `fold_seconds` for sign checks, precomputation
and remapping. Compare complete checked calls to assess the benefit.

The sorted variant writes actual 32-byte records to the requested scratch
filesystem, synchronizes and verifies the stream, then sorts in memory and
evaluates it. The fused variant takes each dyadic label directly when
consumed. A caller plan uses a separately validated 16-byte input schedule
per term in both paths. This cost appears in `schedule_bytes`. The sorted
route also materializes the full 32-byte scratch records.
Both perform exact Horner evaluation at `(x+iy)/128` with integer
components in −90 through 90. With expanded support and repeated labels
the evaluator reuses decoded coefficients. With one term per pattern
or compact support it decodes into private scratch during Horner evaluation.
The independent control accumulates signed monomial moments. For a large
schedule it charges every occurrence before combining repeated signed
coordinates. The 181 by 181 possible points fit in 15 bits. Partition
occupied points across CPUs, allowing parts of one heavy pattern to be
checked independently. Sum exact integer subtotals before applying the
common denominator. Even a completely cancelling schedule retains its
full absolute error and Taylor charge.

The checker verifies both components with common denominator
`2^(144+7×105)`. This comparison includes routing and evaluation within a
center and excludes a global external sort or a new lattice generation method.
