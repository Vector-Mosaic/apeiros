# Level-90 center calculations

Use `level90` to evaluate a **finite signed sum** of specified level-90
weight-two form evaluations. You can supply one plan or an ordered batch.
Each plan uses all 64,512 Hermite normal form (HNF) rows. The reported
bound covers arithmetic error and the remaining Taylor tail for the supplied
terms. Other centers, outer quadrature, discretization and any complete
derivative or nonvanishing claim require their own evidence.

Use the [installed program, captured files and verified package pin](../README.md#retain-the-program-and-inputs).
Start from the entrypoint's `managed.level90` or `managed.level90Batch`,
then add `calculationPackage`. The input files below belong in the private
calculation directory.

| Task | Parameters before adding the pin | Declared inputs in order |
|---|---|---|
| One supplied center | `{"operation":"level90","samples":64512,"plan":"center.json"}` | `center.json` |
| Compare CPU methods | Add `"compare":true` to the single-center parameters | The same plan |
| Reuse a checked CPU comparison | Add `"reuse":"previous.json"` to the original single-center parameters | Plan, then the original paired report saved as `previous.json` |
| Sum several plans | `{"operation":"level90","batch":"centers.json"}` | `centers.json` only |
| Use Cartesian Fourier charts | Add `"jetMethod":"chart-fixed"` to a supplied plan or batch on a package with this capability | The same declared inputs |
| Check just the signed total and error for one dense plan | Add `"jetMethod":"chart-fixed","contraction":"projected"` if the installed usage offers it | The same plan |
| Keep every polynomial for many patterns | Add `"jetMethod":"chart-fixed","contraction":"tensor-fused"` to the single-center parameters | The same plan |
| Measure a generated control | `{"operation":"level90","samples":256}` | None |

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

## Ordered sums over several centers

For an installed calculation select `level90` with `batch` set to a private
relative path, declare that one file and supply the package pin. The batch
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

The [stream runner](stream.py) uses the sparse fused CPU method for
fewer than 256 patterns, then folded fused. An unpaired `chart-fixed`
batch uses compact `tensor-fused` from 1,024 patterns. The count applies
to each center, including repeats. The
managed batch takes `operation`, `batch`, `calculationPackage` and the
optional `jetMethod` and `parallelCenters`. The jet method generates the rows. The heuristic
selects the subsequent integer contraction independently.
To compare methods on an individual center, use a separate single-center
calculation.

In `report.json`, `schema=level90-sum.v1` identifies the sum of the supplied
analytic evaluations. The integer `outer.real` and `outer.imag` numerators
share denominator `2^879`. The absolute error numerators, including the
finite and Taylor components, use `2^192`. Add these bounds even across
opposite signs. `center_results` contains the ordered, checked contributions.
The reported `batch_sha256` binds the exact supplied bytes and each
`plan_sha256` binds a canonical encoding of one embedded object.

The runner durably commits a compact checked contribution in
`partial/center-<zero-based-index>.json` before removing the active
center's working files. It verifies hashes and rebuilds the sum from
exactly one receipt per index. A transient `commit.json` records a cleanup
in progress. Unexpected files, links, changed payloads, missing coverage
or conflicting receipts stop processing. Preserve the reported directory
for diagnosis.

The sum report's `max_active_allocated_bytes_before_release` is the largest
guest allocation observed among active-center files at these commit points.
Earlier temporary work can require more space. Shared backing storage and
guest file allocations measure different quantities.

### Parallel centers

If `usage` lists `managed.level90Parallel`, a single calculation can
check independent centers at the same time. Add the package pin to
these parameters and declare the batch as the only input.

~~~json
{"operation":"level90","batch":"centers.json","jetMethod":"chart-fixed","parallelCenters":true}
~~~

Use [this method's processor requirements](#optional-cartesian-fourier-charts).
First pass the parameters on standard input to the installed launcher's
`estimate` in the directory containing `centers.json`. Check
`initialCenters`, `initialMemoryBytes`, `initialScratchBytes` and
`limitingResource`. The estimates use the full row dimensions, a
measured working set, pattern counts and the supplied schedules. Scratch
includes room for active rows and either request data or a transfer
archive. Check physical space independently, including other workers,
retained files and transfers. Estimates describe the current guest.
They reserve no resources and actual peaks depend on the inputs and
machine. Compare elapsed time through verification and peak memory on a
representative batch with and without parallel centers.

The [coordinator](parallel_stream.py) admits a prefix of pending centers
using current memory and guest space, accounting for active work. It
reconsiders pending work as participants advance or finish. Each plan has
its own stream under `part-<zero-based-index>`. The result retains
every input index, including repeats. Completion order cannot change
the signed sum or cancel the absolute errors. A part keeps its own
`binding.json`, `partial/center-0.json` after commit, and `active/`
while computing. The report binds each contribution to its part.
The largest single allocation reported at commit does not measure the
combined disk peak.

The report's `parallel` object counts launches, centers recovered
already complete, peak simultaneous participants and waits for capacity
in this invocation. Private progress also gives active and pending
counts. If the next center cannot fit even after active work drains,
expect `memory_estimate_exceeds_available` or `storage_full`. For
insufficient estimated scratch, the private detail is
`disk_estimate_exceeds_available`. When new work was saved and the
archive fits, resume from the saved receipt after resolving pressure.
Without a saved receipt preserve any earlier checkpoint.

Stop and resume through the [same Host route](#recovery-and-evidence).
All active streams drain on a requested stop. A forced interruption
can repeat uncommitted work in **each** active stream. Keep the parallel
selection fixed. The available resources and number of simultaneous
centers can change on resume. Use the sequential default to minimize
simultaneous scratch or to use the literal method.

## Compare and reuse CPU methods

The single-center runner uses the [shared paired selector](../choice.py)
when you request `compare=true` or give a `reuse` path. Choose at most one.
The default single-center run checks one round of the applicable methods
and reports descriptive measurements. The selected method and timings of
a fresh checked dispatch appear under `cases[0].executed` only when using
comparison or reuse.

* **Compare.** Eight balanced rounds compare complete calls on one prepared
  input and the same exact control. Timing includes process startup, file
  reads, output synchronization and checking. The runner verifies a fresh
  invocation of the selected method. An inconclusive comparison retains
  `sparse-fused`. Preparation and the independent control have separate
  timings. Retain the complete paired `report.json`.
* **Reuse.** Put the trusted paired report at the declared private path.
  Match the original input bytes and parameters affecting the work.
  Declare the report after the plan if there is one. The runner recomputes
  the input and exact control. It evaluates `comparison.measured` afresh,
  ignoring the saved winner. Its key covers input, implementation and
  checker versions, host and boot, affinity, storage device, reader and
  candidate set. The specific output path, prior report and measurement
  count are outside that key. Stale evidence falls back to `sparse-fused`.
  A malformed report fails validation. In every case that runs, the
  returned coefficients and signed sum must match the fresh control.
  A replay has `reuse.report_sha256`, an empty `trials` array and one checked
  dispatch. Keep the original paired report for later replays.

`dispatch_seconds` includes selection and verification. On a fresh run,
`generation.cold_input_seconds` covers partitioning, generation, durable
partial results and reassembly. Each trial's `cold_through_check_seconds`
adds preparation, the exact control and that checked invocation.
`executed.cold_through_check_seconds` covers this work for the dispatch,
excluding earlier measurement rounds or later exports. Cold times are
unavailable when blocks were recovered. `aggregate_shard_seconds` sums
durations across workers generating and quantizing chart blocks. This
can exceed elapsed time and does not measure CPU seconds.

## Generated controls and scale

Without `plan` or `batch`, `level90` evaluates an actual weight-two form at
the fixed center in [jet_inputs.py](jet_inputs.py) using synthetic character
parameters and dyadic points. The control takes `samples` from 8 to 64,512.
A shorter sample visits all eight HNF strata but bounds no missing rows.
Even at full size these generated terms cannot establish a result about
a caller's lattice. The control excludes the Taylor tail above degree 105,
outer quadrature and discretization.

The default control uses eight patterns with 512 repeated labels. On a
complete orbit, setting `patterns` selects distinct signed character tensors
up to sign, with one record per pattern. Choose a positive power of two such
that 19,680 times the count fits a 32-bit unsigned offset. The distinct
comparison includes the folded CPU method. Controls also accept `compare`
or `reuse`. For a control with `reuse` the only declared input is the report.

The literal computation groups rows by exact reduced sheet and rational
chart coordinates. Each worker reuses its chart table. Reassembly restores
the declared wire order. The balanced-radix checker consumes the same rows
in the original layout. Independent processes can contract disjoint ranges
of patterns using arbitrary-precision integers. The parent then checks the
finite evaluation by summing monomial moments.

Keep aggregate physical pressure and shared-volume availability visible while
timing. Guest allocated blocks measure only the local file. They do not measure
the host's sparse-image growth or the SSD's physical writes. Each active full
input includes 328,237,056 matrix bytes plus selectors and offsets. The
working set includes the checking path, native workers and private scratch.
For an analytic center each checked block is also retained for resume.
The 1,024-pattern request occupies 408,850,460 bytes with a 5,210,112-byte
answer. The folded variant temporarily holds both the full input and half
as many precomputed rows, plus compact selectors.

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

### Optional Cartesian Fourier charts

For a complete supplied plan or a batch, omit `jetMethod` or select
`"jetMethod":"literal"` for the original method. A package with
`chart-fixed` can instead generate the same 106 normalized coefficients
at every HNF using [shared Cartesian charts](chart_driver.py). For example,
add the package pin to the following parameters and declare `center.json`.

~~~json
{"operation":"level90","samples":64512,"plan":"center.json","jetMethod":"chart-fixed"}
~~~

The package supplies the library. Never include a library path in a plan
or a managed request. One selection applies throughout the run, including
all centers in a batch. Generated controls keep their literal producer.
Use the Cartesian option on an x86-64-v4 target with AVX-512 IFMA.
An unsupported input, missing capability, failed geometry or arithmetic
check, or mismatched binding stops the calculation. To try the literal
method use a new calculation. No partials cross the two methods.

The Cartesian path checks the HNF permutation and the exact reduced
coordinates, including the period and column of each secondary chart.
The six homogeneous numerators and common denominator must each fit a
signed 512-bit integer. The 216 sheets have
[16 translation orbits](sheet_orbits.py). A
320-bit enclosing Fourier calculation shares a cusp expansion across the
heights and horizontal positions in each orbit. The [fixed-point
transport](chart_fixed.py) uses eight lanes, checks component magnitudes
and conversion errors, then evaluates the polynomial recurrences in Q180.
The worker charges `2^-146` per row for propagation and adds each component's
actual Q144 rounding residual. The two producers can give different
rounded integers. Compare their enclosures when testing agreement.
Contraction methods on the same input must still agree exactly.

The [model certificate](chart_driver.py) uses two Cauchy circles for the
Cartesian route. Write the normalized transformed row as
`J(s) = A(s) H(B(s))`, where `A(s) = λ/(1+μs)²` and
`B(s) = β+λs/(1+μs)`. Exact geometry enforces `|β|² ≤ 2/81`,
`|λ| ≤ 10/9` and `|μ| ≤ 1`. Let `P` retain degrees 0 through 179
and `H_F` be the finite Fourier approximation to the true secondary
chart `H`. Split the chart discrepancy into `P(H−H_F) + (I−P)H`.

* On `|s| = 1/4` the image has radius below 0.528 and
  `|A| ≤ 160/81`. The [Fourier estimate](chart_fourier.py) bounds
  `H−H_F` by `E` on the entire 0.528 disk. Cauchy bounds `P(H−H_F)`
  there by `180E`. Extracting the first 106 coefficients of the
  transformed discrepancy and weighting each by `4^-j` costs at most
  `106 × (160/81) × 180E`.
* For the true secondary tail use `|s| = 1/8`. Then
  `|B| ≤ √2/9 + 10/63 < 0.316` and `|A| ≤ 640/441`. The invariant
  form bound gives `|H| ≤ 90³ × 200` on the 0.995 circle. Cauchy
  bounds the secondary tail by the geometric series starting with
  `(316/995)^180`. The 106 coefficient weights on this smaller
  extraction circle sum to `2^106−1`. The resulting contribution is at
  most `(2^106−1) × (640/441) × 90³ × 200 × (316/995)^180 × 995/679`.

The exact rational sum is below `6.46e-50`. The driver replaces the
standalone experiment's original analytic charge with this allowance,
rounded up to Q192, once per row. Arithmetic radii remain intact. The
outer control charges the result per contributing occurrence and adds
the original, point-specific Taylor bound above degree 105. The smaller
circle changes only the coefficient estimate. The supplied evaluations
retain the full domain `|4v| ≤ 1`.

Read `generation.method` on a single report or `jet_method` on a batch.
Both bindings include the selected method, its model, Python producers
and the compiled library digest when selected. A fixed run's
`generation.chart_invocation` counts only newly generated physical rows,
with geometry, native phase and checkpoint timings when work was needed.
`numerical_seconds` includes native phases, loading, conversion and
arithmetic checks. The elapsed generation time also includes coordinating
the child and reading the committed manifests. Shared native work has no
individual shard durations, so `aggregate_shard_seconds` is null.
After partial recovery `distinct_charts` is null because separate layouts
can share charts. `collect_seconds` includes reading all checked rows back
in wire order.

### Compact character products

A chart-fixed single plan may select `"contraction":"tensor-fused"`.
Use `managed.level90Tensor` from `usage` and add the pin. To measure
against expanded support on the same plan use `sparse-fused` or
`folded-fused` when its counts fit. A single explicit contraction
performs one checked calculation. Omit `compare`, `reuse` and
`emitFolded` for this call. The existing paired comparison, selection
and tile export use the expanded format.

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

For a compact plan the native writer evaluates the complete matrix and
then releases anonymous pages in groups of 2,048 rows as it writes the
private file on workstation. After sync, the GMP control independently generates
each group of 53 components and compares all 1,272 bytes directly with
the saved matrix. The verifier never writes to those coefficients.
After every group agrees, the independent moment calculation uses
the checked rows. The only writer has exited. Check the file identity
and listen for ordinary writes and replacement with Linux inotify,
including same-size writes within a single timestamp. The private
workspace and single writer matter. Other processes must never have a
writable mapping of the matrix. The [inotify API](https://man7.org/linux/man-pages/man7/inotify.7.html)
cannot detect every change through memory mappings.
The response digest covers the matrix. Extend the same hash with the
signed sum to obtain the checked digest. Move the verified file into
place and sync the directory. Recheck
the published files on completion or recovery. The managed adapter must
match the report, binding and payloads to the digests in the actual
receipt. A changed file invalidates the result.

The compact plan reports dispatch through native output in
`measured_call_seconds`. Its `oracle_seconds` includes independent
coefficient, schedule and error checking and the overlapping response
digest. Compare complete calls through verification when comparing with
other encodings. They place the coefficient comparison in different
timing intervals.

### Signed projection

Use this method only when `usage` lists `managed.level90Projected` and
the final sum and error for one complete plan are the deliverable. If the
method is absent, use the [compact character products](#compact-character-products)
for the full polynomials and their signed sum. Check the mathematical fit first.
The projection
uses the 106 coefficients on the identity sheet, the transformations
above and the specified dyadic points. A calculation on another sheet
or with other phases, coordinates or weights needs its own derivation.
Conductor 90 alone is insufficient.

Copy `managed.level90Projected` from the installed entrypoint's `usage`,
set the relative plan name and add the whole package pin. For example,
the parameters before adding the pin are

```json
{"operation":"level90","samples":64512,"plan":"center.json","jetMethod":"chart-fixed","contraction":"projected"}
```

Declare only the plan as input. Omit `compare`, `reuse`, `emitFolded`
and batch options. Use the [ordinary trial and launch procedure](../README.md#format-a-first-stop-and-resume-trial).
The optional `projected.py` runner checks the original labels, the order and
multiplicity of the terms and the complete 64,512-row matrix. It groups
terms by common signed local factors, evaluates them at their own points
and reduces up to 256 consecutive occurrences in that grouped order.
An independent calculation uses the original physical HNF rows and
monomial arithmetic. It must agree on every block, including an incomplete
last block. Every occurrence carries its full positive error charge even
when signed contributions cancel.

Read the final result in `cases[0].outer` as above. The case also records
`patterns` (declared characters), `records` (occurrences), the plan digest
and `projection` with the block count, ordering and error identities.
`center.expected` contains one 256-byte block per group. Its signed
little-endian 128-byte real and imaginary numerators both use denominator
2^879. These blocks do not give individual polynomials. Use
`tensor-fused` for those. Compare totals and errors on the same plan
when choosing between them. For sparse plans or many repetitions per
character, measure both through the final receipt.

Allow room for the plan, chart files, scratch, temporary verification
data and the complete request even when the answer is small. With N
occurrences, H distinct first pairs of local factors and G three-factor
groups, the operation 5 request takes 24 + 328,237,056 + 16(H+G) + 32N
bytes. The count and request must fit the checked wire format. Keep a
representative plan to measure peak RAM and storage. The chart checkpoints
are reusable on a matching resume. A stop during projection can require
repeating the entire projection and independent check for this center.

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

## Recovery and evidence

Parallel literal chart, jet and control work uses forked workers with a private
pair of pipes per worker. This works in a Goal with read-only `/dev/shm`.
The coordinator admits at most one active block to each worker, verifies
the returned index and collects blocks ready together. It writes the
data files concurrently, synchronizes their directory, then does the
same for the checked manifests. A worker can start its next block after
the group is durable. The count advances for each committed block in
the phase log. The latest snapshot covers the whole group. On reopening,
only a valid manifest counts, and reassembly checks the data against its
digest. The active batch can recompute an unpublished block after
interruption between the data and manifest writes. It gives no credit
to a data file alone. The block must have its declared name and exact
size and pass the regular-file checks. A missing acknowledged manifest,
evidence of later center evaluation or unexpected scratch files stop
recovery for inspection. Ordered reductions use
the original input order regardless of completion order. An unexpected
worker exit or publication failure aborts the run. Inspect the committed
material before continuing.

With `chart-fixed`, each complete plan has 31 consecutive blocks of
2,048 rows and a last block of 1,024. Grouping these contiguous writes
reduces the time spent saving a complete matrix. Each block still has
its own manifest and digest. Recovery rebuilds the layout for exactly
the missing wires.
The coefficient generator shares one set of Fourier expansions across
those wires. It can recompute shared intermediate charts while skipping
every previously committed output row. Only an isolated child loads
OpenMP or starts checkpoint threads. It commits successive groups with
the same payload and manifest barriers as the literal path. The parent
waits for the child to exit before starting independent checking workers.

A stop observed after geometry and before native dispatch leaves that
layout to recompute. Once dispatched, the native call and the write of
its checked groups drain before a requested stop returns. A forced
interruption can repeat **all uncommitted wires in that one center**,
up to 64,512 on a new plan. The 2,048-row file size is a recovery
granularity. The native call covers all missing rows together.

Use the [Host's progress and continuation route](../README.md#launch-check-and-share).
Read `center_steps` in the context of the operation. A single center counts
committed chart blocks and a checked comparison. A batch counts 64,512
saved jets and one committed contribution per center. Private
`progress.json` and `progress.jsonl` give the latest observation and
phase history. The batch keeps quarter-center milestones and lifecycle
events. Jet counts show analytic work completed. Measure the cost of the
remaining comparisons separately.

On a requested stop the coordinator drains active chart blocks, synchronizes
checked partials and can return a saved receipt with exit 75. A verified
`checkpoint.tar` carries the binding and saved jet blocks. For a batch it
also carries committed center contributions and any active center's binding
and checked jets. Resume with the same inputs, program, package and parameters
and fresh receipt and progress paths. The runner checks source, executable,
sample order and record digests. A committed center contributes exactly once.
On the literal path, each uncommitted block can repeat up to 64 rows. An interrupted
contraction or comparison can repeat in full, including its paired rounds,
while reusing saved rows. Reconcile ownership and the checkpoint before
cleaning up any private scratch after an abrupt interruption.

A completed receipt lists `binding.json` and `report.json`. A single center
also returns `center.request` and `center.expected`. Match the receipt's
digests, the report's binding and inputs, the reported scope and bounds.
A batch retains its checked contributions in the report.
