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
 "layout":"auto","schedule":"auto","tail":"wheel30","traceReuse":"auto"}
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

The first `priority` input rows run before the rest, including their
triggered fallbacks. The default is two. Within that order, `schedule`
controls which curves can run together.

| Schedule | Work assignment |
|---|---|
| `auto` (default) | Share the selected workers among ready blocks. If a whole group exceeds observed RAM, split it into fitting batches. Process the largest prime frontiers first within each group, keeping related rows together where possible. This preserves the requested mathematical scope. |
| `dynamic` | Use the same worker pool and require the whole group to fit. |
| `serial` | Process one curve at a time. |
| `groups` | Balance rows by descending P among fixed teams. |

`workers` defaults to the current affinity set. `lanes` selects the team
size in `serial` and `groups`, default 16, bounded by `workers`. A result
lists the actual `automaticBatches` in automatic mode. Output rows retain
declaration order. After a stop, different available RAM can change the
batches. It cannot change the covering trace source, row cutoffs or saved
block identities.

`traceReuse="auto"` derives overlapping prime traces only when the
[physical equations prove a quadratic twist](twists.md). No other curve
is needed. A lone or unrelated curve takes the direct path. The weaker
of two frontiers limits reuse. A longer target continues with a direct
search. Check `traceSource` and `sharedPrimes` on each affected result.
That count includes the exceptional primes evaluated separately within
the shared prefix. Set `traceReuse="direct"` for a matching direct control.

`backend="auto"` selects the eight-prime AVX-512 IFMA trace search where
supported. `"scalar"` selects its portable implementation. `"ifma"`
requires processor support. The moment reducers independently use the
available arithmetic instructions.

`traceSpan` is the maximum number of prime positions per checkpoint.
By default choose the largest power of two at most the largest selected
prime cutoff divided by twice the number of lanes on the job or team.
Include declared fallback cutoffs. Clamp this choice between 16,384 and
4,194,304 positions. `termSpan` defaults to 8,388,608 coefficient
positions before bin alignment, with at most 2,048 bins per checkpoint.
Explicit sizes must be positive and at most \(2^{24}\) and
\(2^{24}-32768\) respectively. Use identical sizes for byte comparisons.
Regrouping complete bins can alter the last digits of an outward-rounded
enclosure. Compare the underlying moment stream and check both bounds in
that case.

## Memory, storage and scale

Use the same parameters and actual files in the calculation directory.
Set `entry` to the absolute CPU entrypoint returned by the Host.

```sh
/usr/bin/python3 -I -B "$entry" estimate < eight-parameters.json
```

The estimate reads the models, cutoffs and visible memory limits without
generating prime lists or allocating the tables. Compare `estimatedPeakBytes`
with `availableBytes` and inspect `fits`. Use `rows` for the per-curve
cost, `byLayoutBytes` for the original groups, `serialByLayoutBytes` for
single-curve alternatives and `batches` for the selected execution.
The estimate includes all declared fallbacks, even when an actual sign
test may skip them. `packedSources` shows which indices could share space
if all the listed rows need that batch.

`layout="auto"` prefers dense lookup for small tables that fit inside
the working-buffer estimate. For larger tables it favors [packed storage](packed.md)
when related curves can share a table or the long coefficient runs can
advance [residual primes in order](residual.md). Otherwise it tries sparse first.
It tries fitting layouts before splitting. The explicit choices `dense`,
`sparse` and `packed` select a particular index. Auto keeps the recorded
layout on resume. If even one required batch is too large, the runner
reports `memory_estimate_exceeds_available` before materializing all the
jobs or allocating the tables.

The estimate includes the large per-worker buffers, a checkpoint metadata
allowance based on object sizes, and active indices. It uses Linux available
memory, visible cgroup v2 limits and any finite process address space limit.
Memory remains unreserved. Allocator overhead and competing work can change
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
The sparse arrays and directory need at most 12,473,811,464 bytes,
and the packed version at most 7,085,282,344 bytes, before allocator
overhead. These figures cover the index only. Packed lookup ranks primes
among residues of a wheel modulo 2310. Three trace codes and their bad
reduction flags fit in a single 64-bit word. Where a covering packed
table for the same twist family is resident, the additional curve can
keep just one sign bit per ordinary prime and its own exceptional codes.
See [the exact formula](packed.md). The result lists these `packedViews`
separately from which saved traces were reused.

A degree-three bin uses 72 bytes on disk and a degree-eight bin 224 bytes.
For a materialized trace block ending just before `end`, set
`w = 1 + bit_length(isqrt(4*(end-1)))`. Its payload uses
`ceil(w * prime_count / 8)` bytes. Allow for framing and filesystem
allocation separately. This is at most 20 bits per trace before padding.
It is independent of the chosen in-memory index. Each signed trace fits by
the Hasse bound, including the special values at bad primes. The
[checkpoint reader](twists.md#checkpoint-reconstruction) restores the
original signed integers and checks their digest.

The managed default `checkpoints="grouped"` lets workers whose results
are waiting at the same time publish those blocks together. Choose
`checkpoints="files"` to save each logical block separately. The
standalone `replay.py` defaults to individual files. Pass
`--checkpoints grouped` there to match a managed run. Keep the
selection fixed during recovery.
A worker receives its next block only after publication. A stop drains
current blocks and can repeat at most one unpublished block per active
worker after an abrupt loss. Each pack contains a digest-bound directory
of names, offsets and lengths followed by the original blocks. Each
block retains its checksums and job identity, including the donor if
applicable. The completed count always refers to logical blocks.
`checkpointFiles` counts the physical files in the block directory.
Pack membership can change from run to run. Both the original run
and the audit require the same block coverage and mathematical checks.

`checkpointPayloadBytesUpper` bounds the combined trace and moment
payloads before framing. It counts all declared rows, including fallbacks,
at their respective maximum widths without credit for shared traces.
Inspect `tracePayloadBytesUpper` and `momentPayloadBytesUpper` per row.
Estimate the additional framing, metadata and file allocation on the
target volume from a pilot with the selected block sizes.

A fully covered twist target stores the identity of the source
block and the digest of its complete transformed stream in place of a
duplicate prime payload. Partial overlaps retain full target blocks.
Check free space on both guest and physical volume. Removing a pilot
selector requests the original declared bounds. Confirm those bounds and
the cost through verification before committing substantial resources.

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
computes missing blocks. It repeats the independent prefix check even
if GP returned a partial response at the stop. An unpublished block may repeat. If stopped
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
integer endpoints. It divides the selected workers among independent
curves when memory permits. The parent publishes progress as curves
finish and returns checks in result order. A stop releases all readers
before checkpointing. It compares the recorded trace stream in a high window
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
\(p+1-\chi(r)a_p\). For long searches, determine the order of this twist
[modulo four](order_four.md) and, for larger primes, [modulo three](order_three.md).
The two residues together leave one possible class modulo twelve. Partition
the candidates in the Hasse interval into disjoint windows of \(2m+1\)
consecutive members of the chosen class. The [point search](hasse.md)
retains the full interval as a fallback. An integer N annihilates the
probe exactly when its window center multiple equals a signed baby multiple.
Equal x-coordinates require a y check, with a separate infinity case.
A degenerate baby table discards that probe. Intersect possible traces
from further points until one remains. Direct counts handle small
characteristics. An unresolved large ambiguity stops the computation.

For \(n\le T\), strip small prime powers and apply multiplicativity. At a
good p the recurrence is \(a_{p^j}=a_p a_{p^{j-1}}-p a_{p^{j-2}}\), while
at bad p the local factor is linear. After sieving, every remaining factor
is prime or one. A prime exceeding P excludes exactly that coefficient
from the finite sum. A separate counting recurrence verifies the prime
counts at both boundaries. PARI independently checks the prefix. Long
packed passes [read residual primes in order](residual.md) within each
cofactor stream, retaining at most one MiB of cursors per active call.

The coefficient sieve strips powers of two at initialization. It advances
odd prime multiples across tiles and divides exactly using the inverse
modulo 2⁶⁴ together with a quotient bound. A multiple of p remains a
multiple after removal of smaller primes. For each further division the
modular quotient is exact precisely when multiplying it by p fits in a
word. Feed at most 32,768 terms into the moment calculation at a time,
ending each internal tile on a bin boundary. The full checkpoint never
needs a second array of all its coefficients.

For a bin starting at b use width \(\max(1,\min(32768,\lfloor b/32768\rfloor))\).
The final bin ends at T. For \(0\le j\le 3\) or \(0\le j\le 8\), store
\(\sum a_n(n-b)^j\) over the included terms and their absolute mass.
Hasse and multiplicativity give \(|a_n|\le d(n)\sqrt n\le 2n\), where
\(d(n)\) counts divisors. Even degree eight needs fewer than 173 magnitude
bits in the supported range. Degree three uses signed 128-bit arithmetic.
Degree eight uses three little-endian limbs with explicit carries.

The [moment calculation](moments.cpp) forms local sums with offsets
starting at zero. It translates each sum to the original bin by the
binomial theorem. Within 128 terms the largest cubic absolute sum is
below 2³⁷ × (127 × 128 / 2)² < 2⁶³. Within 512 terms the largest
degree-eight absolute sum is below 2¹¹⁸. On supported CPUs the narrower
steps use AVX-512DQ for cubics and AVX-512 IFMA for degree eight. The
latter adds 2³⁷ to each signed coefficient to use unsigned 52-bit
products, then removes the exact power sums of that bias. Portable
reducers and vector tails preserve the same output format.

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
The native calculation handles all slabs of one block together, rounding
each upper endpoint outward to a numerator over \(2^{192}\) before
summing. The audit walks the slabs separately with GP prefix coefficients
and checks both the prime count and the exact sum of those numerators.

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
