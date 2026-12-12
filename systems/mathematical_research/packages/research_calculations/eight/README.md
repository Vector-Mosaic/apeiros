# First derivative sign for elliptic curves

The `eight` CPU operation accepts **one or more** elliptic curves over the
rationals. It encloses `L'(E,1)` for the supplied physical model, conductor and
odd functional equation (root number −1). Degree 3 or 8 selects a Taylor
polynomial. Second and third derivatives require a different computation.
An interval containing zero leaves the sign inconclusive. This calculation
establishes no rank and publishes no Mission result.

Use the [installed launcher and calculation plan](../README.md). The
entrypoint's `usage` gives `managed.eight`, `managed.eightRows` and
`managed.eightExampleFiles`. The example below uses a public curve and
does not require historical Mission materials.

## Input files

Write one row of whitespace-separated ASCII decimal integers per line,
without headers. Declare captures for `curves`, `bad` and optional
`fallback` in that order. Keep file paths relative to the private
calculation directory.

| File | Fields | Meaning |
|---|---|---|
| models | d a1 a2 a3 a4 a6 N P T | A unique integer label, the minimal **physical** Weierstrass equation, its conductor, included prime frontier and maximum coefficient index. Supply the twist itself, with no further character to apply. |
| bad | d p a_p | Every prime dividing N and its bad Euler trace, including zero. |
| fallback | d M | Optional full coefficient and prime cutoff for a stronger check if the previous enclosure includes zero. |

For the public curve \(y^2+y=x^3-x\), put the following row in `models.txt`.

```text
1 0 0 1 -1 0 37 98304 98304
```

Put this row in `bad.txt`.

```text
1 37 -1
```

A corresponding `eight-parameters.json` for the read-only estimate is

```json
{"operation":"eight","curves":"models.txt","bad":"bad.txt","priority":2,
 "layout":"sparse","schedule":"dynamic","tail":"wheel30"}
```

Add the verified `calculationPackage` to the parameters for the managed
run. The [program and input instructions](../README.md#retain-the-program-and-inputs)
show how to bind both files and the source separately.

The arithmetic domain is \(3\le P\le T<2^{36}\), \(T<(P+1)^2\).
Both original rows and selected cutoffs must satisfy it. Check that the
data represent the intended twist. The numerical controls check the equation,
minimality, conductor, root number, every bad local factor and sampled
prime traces against [PARI/GP](https://pari.math.u-bordeaux.fr/dochtml/html/Elliptic_curves.html#ellminimalmodel).
These checks cannot identify which curve the research question intended.

## Choose bounds and execution

Omitting scale selectors requests the supplied cutoffs. Choose at most one
of these changes to the primary calculation. They leave the physical
conductor unchanged.

| Parameter | Effect |
|---|---|
| `prefix` | Override both cutoffs with one integer. For a degree-eight control use `"degree":8,"prefix":98304`. |
| `pilotDivisor` | Divide each cutoff by an integer greater than one, rounding down. Check the resulting range before using a pilot. |
| `fraction` | Multiply both by a positive fraction below one, such as `"7/8"`, rounding down. Choose the fraction for the particular margins under study. |

Degree three is the default. Degree eight raises the selected prime
frontier to the selected T and includes every prime through T. With degree
three, `fallback` can name a file of unique `d M` rows. Each label must occur
in the models. Use \(\text{selected }T \le M < 2^{36}\). A listed curve
gets a second pass with degree eight and `P=T=M` only if its primary
enclosure contains zero. The pilot selectors do **not** shrink M. Check
the resulting fallback cost. A forced degree-eight run takes no fallback file.

Each choice recomputes omitted-prime and tail bounds at its actual scope.
A weaker enclosure that excludes zero still settles the sign. If it is
inconclusive, the original or stronger frontier is a separate calculation.
Preserve the bound and the inputs behind each decision.

The default `schedule="dynamic"` lets available lanes take trace or
coefficient blocks across ready curves in the current phase. `"serial"`
handles one curve at a time. `"groups"` assigns curves in descending P
order to fixed teams. `lanes` is the requested team size for the last two
schedules, default 16, bounded by the selected `workers` count. Workers
default to the guest affinity set. The first `priority` input rows run
before the rest, including their triggered fallbacks. The default is two.

`backend="auto"` selects the eight-prime AVX-512 IFMA path where supported.
`"scalar"` uses the portable path. `"ifma"` requires processor support.
Both use the same Hasse search. `traceSpan` defaults to 262,144 prime
positions per checkpoint and `termSpan` to 1,048,576 coefficient positions
before bin alignment. They must be positive and at most \(2^{24}\)
and \(2^{24}-32768\) respectively. Keep the schedule and choices with
the inputs for recovery. Compare like numerical scopes.

## Memory, storage and scale

Use the same parameters and actual files in the calculation directory.
Set `entry` to the absolute CPU entrypoint returned by the Host.

```sh
/usr/bin/python3 -I -B "$entry" estimate < eight-parameters.json
```

The estimate reads the models and memory availability without generating
trace blocks. It includes every declared fallback. Compare `estimatedPeakBytes`
with `availableBytes`, then inspect `fits`, `byLayoutBytes`,
`serialByLayoutBytes`, `rows` and `batches` to see the alternatives.
A large fallback can dominate the estimate.

`layout="auto"` prefers the dense index if it fits, then the smaller
footprint. `"sparse"` and `"dense"` request a particular layout. On resume
auto retains the recorded layout. A run reporting
`memory_estimate_exceeds_available` declined the projected working set
before constructing the job lists and tables. The estimate includes
major in-flight buffers, an allowance based on the interpreter's actual
checkpoint object sizes and active index sets. It uses Linux available
memory, visible cgroup v2 limits and a finite process address space limit
when present. Allocator overhead and competing workloads can change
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

Read the [managed calculation](../README.md#launch-check-and-share) by its
original identifiers. The computation reports `checked_blocks`. Its total
can grow when an inconclusive primary row activates a declared fallback.
The audit starts a new counter in `audited_curves` including each triggered
fallback. Use the matching unit and elapsed time. A trace block, coefficient
block and omitted-prime block can have very different costs. The latest
sample alone cannot establish liveness or completion.

The private numerical state contains `run.json`, checksummed `blocks/`,
`events.jsonl` and `progress.json`. After a stop request the runner stops
admitting blocks. At most one active block per numerical lane can still
finish, plus pending short checks. A verified saved receipt includes
`checkpoint.tar` with the run binding and committed blocks. Resume through
the Host with the original parameters, code, package and inputs. Recovery
checks identities, hashes and ranges, rebuilds the temporary index and
computes missing blocks. An unpublished block may repeat. If stopped
during the audit, the saved calculation supports repeating the audit.
Investigate mismatches, duplicate contributions or corruption before
attempting to continue. Preserve suspect material.

## Check the result

A completed receipt lists `run.json`, `result.json` and `audit.json`.
Match `run` across result and audit, check `status="completed"` on the result
and `status="checked"` with `samePythonDriver=true` on the audit. Match
`completed` and `total` to the audit's `blocks`. Compare `results` against
`checks` in order by `label`, `degree` and `decision`. Preserve the primary
and any fallback rows and verify the selected P and T against the intended
scope.

The [audit](audit.py) checks every committed block, coverage and order,
repeats contractions and error calculations and repeats the decision using
integer endpoints. It compares the recorded trace stream in a high window
ending at each P with PARI, and the moment prefix with PARI coefficients
and unbounded integer arithmetic. The full recontraction uses the original
native mathematics. The independent checks cover the selected windows
reported as `gpFrontier` and `independentPrefixTerms`.

Use the two signed `enclosureNumerators` over `denominator`, \(2^{192}\).
The decimal `approximate` fields are for display. A strictly positive lower
endpoint certifies a positive sign. A strictly negative upper endpoint
certifies a negative sign. Otherwise the program reports `inconclusive`.
The result retains the finite, omitted-prime and tail contributions, exact
digests and aggregate lane seconds. Lane seconds can exceed elapsed time.
For end-to-end comparisons include launch, setup, audit and collection.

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
`tail="wheel30"` the driver also evaluates the following bound using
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
