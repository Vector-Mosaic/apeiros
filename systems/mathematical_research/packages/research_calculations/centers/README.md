# Level-90 center calculations

This package evaluates a caller-supplied signed combination of level-90
weight-two forms at one center. It also provides controlled experiments for
coefficient generation, character sums and polynomial evaluation. Build
and test in the provider-free staging guest under the [RH staging rules](../../../../../docs/systems/workstation_control/Operations/remote-host_RH_Staging.md).
No database, live Mission, provider credentials or GPU are needed by the CPU runner.

## Build and check

[Private operational or separate-project material omitted.]

```sh
g++ -O3 -march=native -std=c++20 -fopenmp contract.cpp -lgmp -o "$OUT/contract"
CENTER_CONTRACT="$OUT/contract" CENTER_COMPARATOR="$VM_PERFORMANCE" python3 -B test_centers.py -v
python3 -B test_jet_inputs.py -v
python3 -B test_stream.py -v
python3 -B qualify.py --help
python3 -B stream.py --help
python3 -B qualify.py --binary "$OUT/contract" --out "$OUT/smoke" --profile smoke
```

The smoke run exercises all three routes and the held-out comparison using
513 rows. The tests independently check all HNF signs on complete controls,
a projective chart in every divisor stratum, rounding near ties, empty supports,
long carry chains, rejected wire inputs, actual signal recovery and corruption.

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

```sh
python3 -B qualify.py --profile jet --plan "$PRIVATE_PLAN" \
    --binary "$OUT/contract" --out "$OUT/research" \
    --comparator "$VM_PERFORMANCE" --emit-folded
```

For the installed [managed calculation](../calculate.py), select operation
`level90`, set `samples` to 64512, set `plan` to the relative plan path and
declare its file identity first. Use `compare=true` for a new comparison or
`reuse` with the relative path of an earlier comparison report and its file
identity second. The optional `emitFolded=true` requests the extra tile.
Keep the installed package pin, declared inputs and checked evidence together.

* `center` is the identity-sheet point `z0 = X0 + iY0`. Each coordinate
  is an integer pair [numerator, positive denominator], with `Y0 > 0`.
  The computation uses all 64,512 rows. Omit `--patterns`. The only valid
  explicit `--samples` value here is 64512.
* `n` is an integer greater than one and coprime to 51,128. Each integer
  triple selects `gamma = [[1+bc,b],[c,1]]`, with `c` divisible by 90.
  At each local modulus right-multiply the HNF representative by
  `gamma^-1` before computing the character at `u(ju+nv)`. The independent
  checker starts from the raw HNF rows, uses the inverse wire permutation
  and enumerates quadratic residues to verify every zero and signed index.
* `terms` uses zero-based pattern indices, integer coordinates in −90..90,
  and signs −1 or +1. Every pattern must be referenced. Repetition and
  cancellation are allowed. Both lists must be nonempty. The number of
  terms and 19,680 times the pattern count must each fit unsigned 32 bits.
  Unexpected or duplicate fields, booleans and floating-point inputs fail
  validation.

For an HNF matrix `alpha` and the form `g` in [jet_inputs.py](jet_inputs.py),
the analytic row value is `Y0 (g|_2 alpha)(z0 + Y0 v)`, where
`v = (x+iy)/512` comes from the term. Compute its signed character sum over
all rows for the selected pattern. Multiply that result by the term's
`sign` and sum over the supplied terms. The runner compares exact integer
results across the selected CPU methods, including sorted, fused and folded
routes. It verifies the finite sum independently by monomial moments.
For a single checked CPU route on a declared plan, replace `--comparator`
with `--method sparse-fused` or `--method folded-fused`. The calculation
still checks all character masks, coefficients, evaluations and bounds.

The report identifies `input_kind=level-90-research-center` and
`outer_kind=research-plan`. The exact input bytes determine
`cases[0].plan_sha256`, the checkpoint identity and the measurement key.
Changing the plan requires a new output directory even if only whitespace
changes. The report omits the raw plan. Protect the plan, checked outputs
and saved computation state as research inputs and results.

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

For a direct staging exercise run the same file through the stream runner.

```sh
python3 -B stream.py --batch "$PRIVATE_BATCH" --binary "$OUT/contract" \
    --out "$OUT/stream"
```

The runner validates the full batch first and runs the checked analytic
calculation on one center at a time. The default uses the sparse fused CPU
method for fewer than 256 patterns and the folded fused method from 256.
This is a dispatch heuristic from the staged comparisons. To compare the
local alternatives afresh at each center, add `--comparator "$VM_PERFORMANCE"`
to the direct command. This increases cost by the paired measurement rounds.

In `report.json`, `schema=level90-sum.v1` identifies the sum of the supplied
analytic evaluations. The integer `outer.real` and `outer.imag` numerators
share denominator `2^879`. The absolute error numerators, including the
finite and Taylor components, use `2^192`. Add these bounds even across
opposite signs. `center_results` contains the ordered, checked contributions.
The reported `batch_sha256` binds the exact supplied bytes and each
`plan_sha256` binds a canonical encoding of one embedded object.

The active working storage includes one center's jet blocks, its term
schedule and its operation 3 tile. The runner retains compact partials
under `partial/center-<zero-based-index>.json` and rebuilds the sum from
exactly one receipt per index. Before removing the active center it verifies
the expected files and hashes and commits that partial durably. A transient
`commit.json` lets the next invocation finish a disrupted cleanup. Unexpected
files, links, changed payloads, missing coverage and conflicting receipts
stop processing. Inspect the reported directory before any manual recovery.
Use the single-center route to retain tiles for GPU comparison.
The sum report's `max_active_allocated_bytes_before_release` is the largest
guest allocation observed among active-center files at these commit points.
Temporary work during an earlier stage can require more space, and host
storage accounting differs from guest file blocks.

Read `progress.json` for the current count and `progress.jsonl` for compact
quarter-center milestones and lifecycle events. Each center accounts for
64,512 saved jets and one committed
sum. Send SIGINT or SIGTERM for a saved exit 75. Active chart blocks finish
before stop. An interrupted contraction can repeat that center's finite
check while reusing its saved rows. A completed center is never recomputed
on ordinary resume. Repeat the same invocation to continue in place.
Managed transfer carries the batch binding, committed partials, and the
active center binding and checked jet blocks when present. The same batch,
source, runtime and binary are required.

## Representative work

```sh
python3 -B qualify.py --binary "$OUT/contract" --out "$OUT/scale" \
    --profile benchmark --reader compare --comparator "$VM_PERFORMANCE"
python3 -B qualify.py --binary "$OUT/contract" --out "$OUT/distinct" \
    --profile diversity --comparator "$VM_PERFORMANCE"
python3 -B qualify.py --binary "$OUT/contract" --out "$OUT/analytic" \
    --profile jet --samples 256
python3 -B qualify.py --binary "$OUT/contract" --out "$OUT/full" \
    --profile jet --samples 64512 --patterns 1024 --emit-folded \
    --comparator "$VM_PERFORMANCE"
python3 -B qualify.py --binary "$OUT/contract" --out "$OUT/replay" \
    --profile jet --patterns 1024 --comparator "$VM_PERFORMANCE" \
    --reuse "$OUT/full/report.json"
```

* **benchmark** uses three independently seeded full-orbit analytic controls.
  The normalized finite series comes from a geometric function with pole at
  radius two. The three centers have 3, 24 and 48 active character patterns
  and 512, 8,192 and 32,768 outer records respectively. Production of these
  exact controls is intentionally different from constructing modular forms.
  The first two predict the third before its generation. The report separates
  contraction, the complete native call including output validation, and
  preparation through independent checking. The forecast varies pattern and
  record counts at a fixed orbit size, with a separate sort cost. Relative
  error is predicted / observed minus one. An unobserved change of cache,
  contention, occupancy or I/O regime may invalidate any extrapolation.
* **diversity** uses independently seeded geometric inputs and 64, 256 and
  1,024 character patterns. Every outer record uses a different pattern.
  The last center is held out using the same forecasting procedure. The
  four local character vectors determine a signed tensor on the entire
  Chinese remainder product. Normalize each by its first nonzero sign to
  select genuinely distinct tensors up to sign, then permute the record
  assignment bijectively. The original chart indices are in `chart_ids`.
  Disjoint pattern ranges are generated by child processes and reassembled
  in wire order. The independent Python checker distributes pole sums over
  the same ranges with exact integer arithmetic. `support_seconds` measures
  character setup within `prepare_seconds`. Both timings include the
  relevant worker startup and result collection costs.
  This measures an extreme with no repetition of full patterns inside
  a center. It does not estimate how frequently such centers occur.
* Without `--plan`, **jet** evaluates an actual weight-two curve form at the fixed center in
  [jet_inputs.py](jet_inputs.py). With the staged controls, change the sample
  count to `--samples 64512` for one complete center. The replay groups selected
  rows by the exact reduced sheet and rational chart coordinates. Each process
  reuses its expensive chart table while processing its group. Reassembly puts
  the rows back in the declared wire order. The independent balanced-radix
  checker consumes those same bytes. A shorter sample visits all eight
  HNF strata and contracts only the selected rows. It supplies no numerical
  bound on the contribution from missing rows. These controls use synthetic
  character parameters and synthetic dyadic evaluation points. In particular
  these trials do not sum a target lattice, establish nonvanishing or evaluate
  a complete derivative. The sum bounds do not include the remaining Taylor
  tail of the actual form, outer quadrature or discretization error.
* On the **jet** control, omitting `--patterns` keeps eight character patterns with
  512 repeated labels. Supplying it selects the distinct-label comparison
  on a complete center, including the folded CPU method. Use a positive
  power of two for the bijection and ensure the total number of signed
  indices fits a 32-bit unsigned offset. Here `--samples` defaults to 64,512.
  The analytic oracle reuses the checked rows in their original full layout.
  Independent processes each contract disjoint ranges of patterns using
  arbitrary-precision integer arithmetic, then the parent checks the signed
  finite evaluation by summing monomial moments.
* Supply the staged `vm-performance` executable via `--comparator` for the
  [shared paired selector](../choice.py). The default is eight balanced rounds.
  It compares complete calls on one prepared input and the exact oracle,
  including process startup, file reads, output sync and checking. Each fresh
  dispatch rechecks the result. An inconclusive comparison retains the
  sparse fused baseline. The separate preparation and oracle measurements
  expose the shared cost before those calls. Without the comparator the
  report is descriptive. The benchmark and diversity profiles default
  to three rounds, the others to one. `--rounds` adjusts the measurement design.
* Use **reuse** on a single jet case with an earlier paired report from
  a trusted calculation. Supply the same staged comparator and a new output
  directory. The runner recomputes the input and independent oracle and
  passes only the previous `comparison.measured` to the shared selector.
  It ignores the saved winner. Matching evidence is evaluated again, and
  stale evidence falls back to the sparse fused baseline. The application
  always compares the returned coefficients and signed sum to the fresh
  exact control. No paired rounds are run, so omit `--rounds`. A malformed
  report fails validation. Use the original paired report for later replays.
  The report digest binds the replay checkpoint. The performance key covers
  the input, implementation and checker versions, host, affinity, storage
  device, reader and candidate set. The specific output path, prior report,
  measurement count and optional subsequent tile export are outside that key.
* The default `--reader parallel` copies disjoint file regions into private
  memory with positional reads for signed selectors and complete rows.
  `--reader serial` uses one stream read path.
  Both validate the entire input and check for file changes. The optional
  `--reader compare` measures the serial reader on the same sparse fused
  implementation alongside the three default paths.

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
`2^144`. Use 320-bit enclosing arithmetic to charge the absolute distance
from the actual quantized integer, including input radius and rounding.
Add the analytic model allowance once per contributing jet and round the
sum outward to units of `2^-192`. The geometric fixtures instead account for
their whole remaining geometric tail. On the evaluation disk `|4v| ≤ 1`
these are valid bounds by the triangle inequality. Retain the exact complex
numerator and bound numerator as decimal strings in each case's `outer`.

For the level-90 form, the compact 180-point chart uses a separate
`1.93e-39` allowance for truncation and aliasing in the first 106 transported
coefficients, weighted at radius 1/4. This is a per-jet allowance, applied
at every occurrence. For 1,024 unit-weight labels on a full orbit the
20,152,320 contributing jets use a total chart allowance of `3.88939776e-32`.
`outer.error_scope` separates this allowance from a bound on the remaining
arithmetic and rounding errors. The latter is rounded upward in units of
`2^-192` by subtracting the floor of the chart charge from the finite
bound. Use `outer.error_numerator` and `outer.error_denominator_bits` for
the combined bound. The chart charge covers no terms beyond degree 105.

The controlled [operation 3 wire format](../blackwell/README.md#operation-3-signed-sparse-contraction)
uses 212 columns of little-endian signed 192-bit integers. This benchmark
additionally requires increasing unique indices within each support. Check
input magnitudes below `2^174` and fewer than `2^16` additions. Every intermediate
sum is smaller than `2^190` in magnitude. The dense implementation carries
at every addition. The sparse implementation accumulates signed 32-bit
digits into 64-bit lanes and carries only at the end of each block. The
independent checker groups the geometric terms by pole or evaluates all
the real-jet columns as one balanced-radix integer.

The diversity, distinct-label and plan comparisons add a fourth candidate,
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
components in −90 through 90. Repeated labels reuse decoded coefficients.
When each pattern occurs once the evaluator decodes directly into private
scratch while applying Horner's rule. The independent control accumulates signed
monomial moments first for the actual level-90 input. On the geometric
fixtures the four poles allow an exact Gaussian integer division for each
distinct evaluation point. Tests compare these divisions to direct sums.
The checker verifies both components with common denominator
`2^(144+7×105)`. This comparison includes routing and evaluation within a
center and excludes a global external sort or a new lattice generation method.

## Recovery and evidence

Parallel chart, jet and control work uses forked workers with a private
pair of pipes per worker. This works in a Goal with read-only `/dev/shm`.
The coordinator admits at most one active block to each worker, verifies
the returned index and commits completed jet blocks. Ordered reductions use
the original input order regardless of completion order. A worker exit or
publication failure aborts the run. Inspect the committed material before
continuing.

Use a separate output directory per identity and repeat the identical invocation
for resume. Signal the runner with SIGINT or SIGTERM. It stops dispatching new
blocks, finishes active blocks, synchronizes checked partials and exits 75 on
a saved partial run. The next invocation checks source, executable, sample
order and record digests. A committed center is never added again. The
remaining work can include one uncommitted center comparison and interrupted
analytic blocks, each covering at most 64 rows. Partitioning is repeatable.
An abrupt process kill can strand a private scratch directory. Reconcile
ownership and the checkpoint before any cleanup.

For a supervised diversity restart, interrupt after the first checked case
appears in `partial/sparse.json`. Repeat the same command and check
`initialCompleted` in `progress.json` and the unchanged first checkpoint.
The forecast is committed before the held case. An interrupted comparison
restarts that case, including all its paired rounds, so selector comparisons
never combine incomplete pairs.

* `progress.json` and `progress.jsonl` expose completed steps, process time
  and phase. Use the jet counts to assess remaining analytic work. Center
  comparison costs need their own measurements.
* `binding.json` and `partial/` bind the run and its committed work.
* `report.json` contains timings, exact controls, digests and measured
  working storage. The final stdout record identifies the report's SHA-256.
  A replay records `reuse.report_sha256`, an empty `trials` array and
  the one checked dispatch under `executed`. `dispatch_seconds` includes the
  selector and verification. `executed.cold_through_check_seconds` sums
  input generation, preparation, the oracle and that dispatch on a fresh
  invocation. It excludes any preceding paired rounds or subsequent export.
* `center.request` and `center.expected` contain the final checked input and
  all exact contraction output bytes for separate staging GPU qualification.
  Match the retained digests before reuse. A device-only duration covers
  the contraction alone. Include transport and verification for a worker
  comparison.
* With `--emit-folded` the last full orbit is also exported to
  `center.folded.request` and `center.folded.expected`. The smaller ordinary
  operation 3 request has 32,256 rows and 4,920 indices per pattern.
  The 1,024-pattern tile occupies 184,274,972 bytes. The original answer
  remains the independent oracle. Before publication the runner reads
  back the serialized tile and checks its sparse contraction and signed
  evaluation. It also writes the identical answer as a separate regular file.
  If any folded digit has magnitude at least `2^174`, the original tile
  remains available and the folded export records `eligible=false`.
  `folded_export` reports process and native export times separately
  from the complete export through replay and digest checks. Include the
  export cost when judging a smaller GPU transfer. For staging diagnostics,
  `contract fold REQUEST NEW_OUTPUT` performs just the conversion,
  returning exit code 3 on an out-of-bound folded component. This direct
  command omits the independent replay and publication checks.

For a fresh analytic run, `generation.cold_input_seconds` includes partitioning,
generation, durable partials and reassembly. Each trial's `cold_through_check_seconds`
also includes preparation, the exact oracle and that checked invocation. These
cold times are unavailable on resume. `aggregate_shard_seconds` sums the worker
durations of generating and quantizing individual chart blocks. It is neither
elapsed time nor a measurement of process CPU seconds.
