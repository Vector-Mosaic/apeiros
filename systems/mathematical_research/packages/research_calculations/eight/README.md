# Eight-curve signed derivative replay

This CPU operation reconstructs the coefficients of elliptic curves over
the rationals. It checks a finite computation for the sign of the first
derivative `L'(E,1)` under the input model, conductor and odd functional
equation. The polynomial degree controls approximation accuracy. A question
about the third derivative requires another method. This operation does not
publish a Mission result, infer a rank, or certify zero when an interval
contains zero. The historical Mission inputs stay outside the repository.

## Invocation

Read [the RH staging procedure](../../../../../docs/systems/workstation_control/Operations/remote-host_RH_Staging.md#focused-development-verification-and-explicit-full-qualification).
Compile and test on the selected staging guest, under the unprivileged build
account. Use read-only source and input files, a private writable directory
per job, provider-free network isolation, and staged versions of the actual
dependencies. Set `E` to this source directory, `S` to the writable job directory and
`D` to the private fixture directory. Use the configured Python 3.11+ interpreter
with python-flint, PARI/GP on PATH, a C++20 compiler, FLINT 3, GMP and MPFR
development files. C++ directly accesses IFMA instructions and FLINT's
outward-rounded real arithmetic. Python owns durable tasks, multiprecision
control calculations and the separate PARI interpreter.

```sh
python3 "$E/replay.py" --help
python3 "$E/replay.py" run --help
make -j4 -C "$E" OUT="$S/libeight.so"
python3 "$E/test_eight.py" --lib "$S/libeight.so" -v
python3 "$E/controls.py" --lib "$S/libeight.so"
```

The last two commands have self-contained controls based on
\(y^2+y=x^3-x\) and its twist by 101. The input files consist entirely of
whitespace-separated decimal integers, one row per line, without headers.

| File | Fields | Meaning |
|---|---|---|
| models | d a1 a2 a3 a4 a6 N P T | A unique integer label, the minimal **physical** Weierstrass equation, its conductor, included prime frontier and maximum coefficient index. Supply the twist itself, with no further character to apply. |
| bad | d p a_p | Every prime dividing N and its bad Euler trace, including zero. |
| fallback | d M | Optional full coefficient and prime cutoff for a stronger check if the previous enclosure includes zero. |

The arithmetic domain is \(3\le P\le T<2^{36}\), \(T<(P+1)^2\).
The optional fallback frontier must be at least T. Input order defines the
priority batch. Verify input custody separately. The numerical controls check
the equation, minimality, conductor, root number, every bad local factor
and sampled prime traces against [PARI/GP](https://pari.math.u-bordeaux.fr/dochtml/html/Elliptic_curves.html#ellminimalmodel).
They cannot identify whether the caller supplied the intended twist.

```sh
python3 "$E/controls.py" --lib "$S/libeight.so" \
  --curves "$D/models" --bad "$D/bad" --gpu-fixtures "$S/vectors"
python3 "$E/replay.py" estimate --curves "$D/models" --bad "$D/bad" \
  --workers 64 --schedule dynamic --pilot-divisor 32
python3 "$E/replay.py" run --lib "$S/libeight.so" \
  --curves "$D/models" --bad "$D/bad" --state "$S/probe" \
  --workers 64 --schedule dynamic --pilot-divisor 32
python3 "$E/replay.py" status --state "$S/probe"
```

The pilot reduces both real cutoffs, leaving the conductor unchanged. Its
decision has the scope of its own bounds. To exercise the exact 192-bit
branch use a fresh state path and replace the pilot selector with
`--degree 8 --prefix 98304`. A prefix control sets both cutoffs equal.
Degree eight always includes every prime through its selected T. The
optional fallback file applies during a degree-three run. The later stage
only starts for a listed row whose first enclosure includes zero.

For a separate earlier-stopping experiment supply a fresh directory,
`--fraction 7/8 --tail wheel30` and the original models. The program takes
the floor of each scaled P and T, keeps the physical conductor, and
recomputes the complete omitted-prime and tail bounds at that scope. Choose
a positive fraction less than one. The ratio is a candidate to test on
these inputs, selected after inspecting the original margins. It has no
universal significance. A weaker endpoint that excludes zero still settles
the requested sign. If the result is inconclusive, the original or stronger
frontier is a separate way to proceed.

Each fresh state directory represents one choice of inputs and schedule.
Compare like numerical scopes. The serial schedule runs one curve at a time
with as many as `--lanes` numerical threads. The groups schedule assigns
curves in descending P order to fixed teams of that size. The dynamic
schedule lets available lanes take independent trace or coefficient blocks
across the ready curves in their current phase. The first two rows precede
the others unless `--priority` changes that order. The reference comparisons
use sixteen lanes per fixed team. This is a benchmark setting. Choose workers
from actual available resources. Dynamic defaults to the guest affinity set.
The two CPU implementations share the Hasse search, with a portable scalar
path and an eight-prime AVX-512 IFMA path selected at runtime where supported.

## Memory, storage and scale

Use `estimate` with the same numerical flags as `run` and omit the
library, progress and state paths. For Python callers,
`replay.preview(argv)` accepts those flags as a sequence of strings.
The estimate reads model data and memory availability, without generating
trace blocks. It includes every declared fallback even if a stronger
early sign might avoid it. It reports the two layouts, the selected
schedule, the serial alternative, per-row costs, candidate batches and
the current fit decision. For a large fallback, use the actual per-row
selector or a prefix with degree eight to examine the all-prime shape.

The default `--layout auto` prefers the dense index if it fits. Otherwise
it selects the smaller footprint. Set `--layout sparse` or `--layout dense`
for comparisons. The durable identity records the chosen layout. Resuming
in auto mode retains that choice. The calculation refuses an estimated
overcommit before materializing the job lists and tables. The estimate
includes major in-flight buffers, an allowance based on the interpreter's
actual checkpoint object sizes and the active index sets. It uses Linux
available memory, visible cgroup v2 limits and a finite process address
space limit when present. This is a point-in-time estimate. Operating
system changes, allocator overhead and competing workloads can change
whether a job fits. Check actual pressure and recovery on a representative
pilot before increasing scale.

The dense temporary index uses `4 * (1 + floor(P/2))` bytes per concurrent
curve. The sparse index holds a directory of 32 bytes per trace block,
a 64-bit mask and a 32-bit rank per 64 candidate slots, and one 32-bit
code per prime. Slot zero represents 2 and the others represent odd
candidates. A lookup adds the rank of all earlier words in the block to
the population count of the bits before the requested prime in this word.
Ranks restart per block, allowing independent insertion and restoration
in arbitrary block order. A missing prime, absent block or repeated
installation is an error. The coefficient sieve and saved prime stream
are the same for both layouts.

For a memory estimate without constructing any prime list, bound
\(\pi(P)\) by the smaller of the slot count and
\(\left\lfloor126P/(69\lfloor\log_2 P\rfloor)\right\rfloor\).
This follows from [Rosser and Schoenfeld, equation 3.6](https://projecteuclid.org/journals/illinois-journal-of-mathematics/volume-6/issue-1/Approximate-formulas-for-some-functions-of-prime-numbers/10.1215/ijm/1255631807.pdf#page=6)
and \(\log 2>0.69\). For a single P of 41,226,470,353 and a trace
span of 262,144 positions the dense array needs 82,452,940,708 bytes.
The sparse arrays and directory need at most 12,473,811,464 bytes before
allocator overhead. These numbers describe index storage. The full
replay also needs the other estimated working memory, CPU time and
checkpoint storage. The high-window controls do not run this full job.

A degree-three bin consumes 72 bytes on disk, a degree-eight bin
224 bytes and each covered prime four bytes, plus framing and filesystem
allocation. Check space on both guest and physical volume. Removing the
pilot selector requests all original bounds. A full run can consume billions
of coefficient positions. The numerical code does not authorize a substantial
operation, resource-policy change or production data transfer.

## Recovery and observations

The command emits JSON. Durable state contains the source/input identity in
`run.json`, one checksummed checkpoint file per completed numerical block
under `blocks/`, an append-only progress log in `events.jsonl`, the latest
atomic `progress.json`, and a successful `result.json`. The progress mirror
option requires a separate job-owned destination. A checkpoint digest detects
damage and binds the run and range. Trust still depends on ownership of
the directory and its producer.

Each status includes a phase, timestamp, total planned and completed block
counts, recovered block count, and covered integer positions in each phase.
Trace positions, coefficient indices and omitted-prime positions have
different costs. Use their separate rates and actual timings. A fallback
adds specifically selected work to the plan. Status is the latest recorded
observation. Check live process ownership independently.

Use SIGTERM or SIGINT to stop cleanly. No additional work is admitted after
a stop is observed. At most one active block per numerical lane can still
finish, plus pending short independent checks. Exit 75 means saved, 0 means
the computation completed and other nonzero exits require inspection. To
continue, run the same command against the private state directory with
the original executable, dependencies and inputs. The invocation verifies
the run identity, block hashes and ranges, reconstructs the temporary index,
rechecks coverage, and computes absent blocks. An interrupted unpublished
block can be repeated. Preserve both the run identity and all committed
blocks for continuation. A missing checkpoint after unclean interruption
is recomputed from the exact plan. A mismatched identity, duplicate
contribution or corrupt block fails closed. Do not overwrite suspect state.

To audit a completed state, supply its original native library and fixtures
to `audit.py --state DIR --lib LIB --curves MODELS --bad BAD`. Include the
same fallback file when applicable. The audit takes a shared lock. It checks
every committed block and the ordering of all intervals, repeats the
contractions and error calculations, and repeats the final decision with
integer endpoints. It also compares the recorded trace stream in a high
window ending at each actual P against PARI, and the recorded moment prefix
against PARI coefficients and unbounded integer arithmetic. The full
recontraction uses the original native mathematics. The independent checks
cover the selected windows. The read-only audit can examine a completed
run from a previous Python driver. This does not enable resuming a run
under different program bytes. A repeated execution against a complete,
matching state preserves the original timing record.

For live audit readback add `--progress-file NEW_PRIVATE_PATH`. Select
a new job-owned file outside the entire evidence directory and separate
from the inputs. The atomic JSON record starts at zero and counts
`audited_curves` after each fully checked result row, including any
fallback rows. It includes `completed`, `total`, `elapsedSeconds` and
`status`. A final `completed` status follows the aggregate checks. An
error during the audit produces `failed` where the mirror remains
writable. A hard interruption can leave the last `running` observation.
An existing mirror is never reused for another invocation.

The decision uses signed integer endpoints over \(2^{192}\). Decimal values
are an approximate display. The result includes the finite, omitted-prime
and tail contributions, exact output digests and the time in parallel lanes.
Lane seconds can exceed wall time. For end-to-end comparisons include launch,
setup, independent checks and collection.

## Arithmetic and controls

For good odd primes above 3 the program uses the isomorphic short model
with coefficients \(-27c_4,-54c_6\). For each selected x with
\(r=x^3+Ax+B\ne0\), the point \((rx,r^2)\) lies on the quadratic twist
with coefficient pair \((r^2 A,r^3 B)\). Its group order is
\(p+1-\chi(r)a_p\). Partition the entire Hasse interval into disjoint windows
of width \(2m+1\). An order N annihilates the point exactly when the center
multiple equals a signed baby multiple within the window. Equal x-coordinates
require a y check, with a separate infinity case. A degenerate baby table
discards that probe. Intersect possible traces from further points until
one remains. Direct counts handle small characteristics. An unresolved
large ambiguity stops the computation.

For \(n\le T\), strip small prime powers and apply multiplicativity. At a
good p the recurrence is \(a_{p^j}=a_p a_{p^{j-1}}-p a_{p^{j-2}}\), while
at bad p the local factor is linear. After sieving, every remaining factor
is prime or one. A prime exceeding P excludes exactly that coefficient
from the finite sum. A separate counting recurrence verifies the prime
counts at both boundaries. PARI independently checks the prefix.

For a bin starting at b use width \(\max(1,\min(32768,\lfloor b/32768\rfloor))\).
The final bin ends at T. For \(0\le j\le 3\) or \(0\le j\le 8\), store
\(\sum a_n(n-b)^j\) over the included terms and their absolute mass.
Hasse and multiplicativity give \(|a_n|\le d(n)\sqrt n\le 2n\), where
\(d(n)\) counts divisors. Even degree eight needs fewer than 173 magnitude
bits in the supported range. Degree three uses signed 128-bit arithmetic.
Degree eight uses three little-endian limbs with explicit carries.

In the odd functional equation put \(c=2\pi/\sqrt N\) and
\(f(x)=2E_1(cx)/x\). Contract each bin with the degree-three or degree-eight
Taylor polynomial at its left endpoint. Complete monotonicity follows
from the Laplace integral for \(E_1\) and that of \(1/x\). The first omitted
derivative at b times the corresponding distance power divided by its
factorial bounds the pointwise remainder. Multiply this by the absolute
mass and intersect with a separate chord enclosure using
\(f''(b)(w-1)^2/8\) per unit mass. FLINT ball arithmetic encloses evaluation
and accumulation error. The sum over blocks uses exact integer endpoints
rounded outward onto a common denominator.

Any omitted term up to T has a unique prime \(q>P\) and cofactor \(k<q\).
For a slab \([l,h]\) with constant \(\lfloor T/q\rfloor\), enclose the
signed sum \(H(q)=\sum_{k\le T/q}a_k E_1(ckq)/k\) by monotonicity.
The total missing magnitude on the slab is at most
\(4(\pi(h)-\pi(l-1))\max|H|/\sqrt l\).
For the infinite tail, \(S_j=\sum_{T<n\le T+j}d(n)\) is at most
\(2\sqrt T+(2+\log T+1/\sqrt T)j+j^2/T\) by counting divisor pairs up to
\(\sqrt{T+j}\). Use \(E_1(cn)\le e^{-cn}/(cn)\) and sum this upper bound
by parts against the geometric weights. A strictly positive lower endpoint
or strictly negative upper endpoint settles the sign. Otherwise the program
reports inconclusive.

### Optional sharper tail

The unrestricted divisor bound remains available for every run. With
`--tail wheel30` the driver also evaluates the following bound using
224-bit real balls and uses the smaller of the two outward upper endpoints.
This improves the bound when the local factors at small primes force a
large fraction of the coefficients to be zero or small.

Write \(n=sm\), with \(s\) supported on \(2,3,5\) and \(m\) coprime to 30.
Set \(b_s=|a_s|/\sqrt{s}\), \(R=\sum_s b_s/s\) and \(V=\sum_s b_s/\sqrt{s}\).
The count \(A(x)\) of positive integers at most \(x\) coprime to 30
has \(|A(x)-\rho x|\le\delta\) for \(\rho=4/15,\delta=14/15\). This
follows by checking the one-sided limits at the eight jumps of one period.
For \(x\ge1\), partial summation gives
\(\sum_{k\le x,(k,30)=1}1/k\le \rho(1+\log x)+\delta\).

For \(T<n\le T+j\), the normalized weight is bounded by
\(|a_n|/\sqrt n\le b_s d(m)\). Count divisor pairs \(m=kt\) with
\(k\le x=\sqrt{(T+j)/s}\) and double. For each such coprime k there are
at most \(\rho j/(sk)+2\delta\) possible coprime t. Summing over k, using
the harmonic bound for the first term and at most x choices in the second,
then extending the positive s sums to infinity gives

\[
\sum_{T<n\le T+j}\frac{|a_n|}{\sqrt n}
\le 4\delta V\sqrt{T+j}
+Rj\left(2\rho(\rho+\delta)+\rho^2\log(T+j)\right).
\]

Use \(\sqrt{T+j}\le\sqrt T+j/(2\sqrt T)\) and
\(\log(T+j)\le\log T+j/T\) to obtain \(A+Bj+Cj^2\). With \(q=e^{-c}\),
the absolute tail of the derivative is bounded by

\[
\frac{2q^T}{cT\sqrt T}
\left(Aq+B\,\frac{q}{1-q}+C\,\frac{q(1+q)}{(1-q)^2}\right).
\]

Each local factor of R and V uses direct small-prime point counts and the
Euler recurrence through exponent 32. For a good prime the omitted terms
are bounded by \(\sum_{i>32}(i+1)r^i\), with \(r=1/p\) for R and
\(r=1/\sqrt p\) for V. A bad prime uses its exact geometric series.
The finite tests check the wheel discrepancy, direct weighted samples
and the saved decision independently of the choice of cutoff.

`controls.py` checks the first 98,304 coefficients against GP by default,
all their bin moments against unbounded integers, direct point counts through
600, selected direct finite sums, and independent scalar, IFMA where available,
and GP traces on high windows. Its optional GPU export writes raw request
and expected response files for both precisions. The wide case uses 128
bins of width 32,768 beginning at \(2^{30}\). These are P-smooth subproblem
values. Every term with a larger prime factor contributes zero to this
particular stream. Neither these controls nor the optional vector export
executes any GPU code.

For a paired CPU comparison supply the existing qualified comparator.

```sh
python3 "$E/paired.py" --curves "$D/models" --bad "$D/bad" \
  --lib "$S/libeight.so" --comparator "$COMPARATOR" --evidence "$S/trial.json"
```

The eight balanced rounds measure trace generation, lookup reconstruction,
prefix coefficients, two high windows, stream assembly and comparison with
a separately prepared GP oracle. The GP preparation is outside the paired
timing. Substitute `--reuse` for `--evidence` to dispatch from a retained,
matching comparison and repeat the byte check. This trial establishes
nothing about the unmeasured cost of full signed contractions.
