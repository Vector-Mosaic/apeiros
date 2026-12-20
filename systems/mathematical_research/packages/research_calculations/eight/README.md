# Audit a first-derivative enclosure

[replay.py](replay.py) computes an enclosure for `L′(E,1)` on supplied
minimal elliptic curves with root number −1. An interval containing zero
leaves the sign open. Polynomial degrees 3 and 8 are approximation settings.
The calculation establishes no higher derivative, rank or general theorem.

## Run a public control

On x86-64 Linux install GNU Make, a C++20 compiler, development headers and
libraries for FLINT 3, GMP and MPFR, PARI/GP on PATH, Python 3.11+ and
python-flint 0.8.0. From this directory build into fresh scratch space.
The input is the public curve `y² + y = x³ − x`.

```sh
set -eu
src="$PWD"
work="$(mktemp -d)"
make -j"$(nproc)" OUT="$work/libeight.so"
cd "$work"
printf '%s\n' '1 0 0 1 -1 0 37 98304 98304' > models.txt
printf '%s\n' '1 37 -1' > bad.txt
python3 -B "$src/replay.py" estimate --curves models.txt --bad bad.txt > estimate.json
cat estimate.json
python3 -B "$src/replay.py" run --curves models.txt --bad bad.txt \
    --lib "$work/libeight.so" --state "$work/state" > result.json
python3 -B "$src/audit.py" --curves models.txt --bad bad.txt \
    --lib "$work/libeight.so" --state "$work/state" > audit.json
python3 -B - <<'PY'
import json
from pathlib import Path
r, a = [json.loads(Path(name).read_bytes()) for name in ("result.json", "audit.json")]
if not (r["status"] == "completed" and a["status"] == "checked" and
        r["run"] == a["run"] and a["samePythonDriver"] and
        r["completed"] == r["total"] == a["blocks"] and
        len(a["checks"]) == len(r["results"]) == 1 and
        r["results"][0]["decision"] == a["checks"][0]["decision"] == "positive"):
    raise ValueError("public curve check failed")
print("positive on the public curve", a["blocks"], "blocks checked")
PY
```

[The audit](audit.py) checks committed blocks and coverage, recomputes
the enclosure and verifies the decision. The control above covers 98,304
coefficients. [controls.py](controls.py) supplies additional direct and
PARI/GP comparisons. Keep the implementation, inputs and entire state directory
together. After a graceful stop, repeat the identical run against that
directory, then repeat the audit. A changed bound or function needs new state.

## Input and scale

Use one line of ASCII decimal integers per row, without headers.

| File | Fields |
|---|---|
| `--curves` | Unique integer label, `a1 a2 a3 a4 a6` of the minimal model, conductor `N`, prime cutoff `P` and coefficient cutoff `T` |
| `--bad` | Label, prime dividing `N`, bad Euler trace, with every bad prime present including zero traces |
| `--fallback` | Optional label and full stronger cutoff `M` used as `P=T=M` on an inconclusive result |

Use the actual twisted model if applicable. Require `3 ≤ P ≤ T < 2^36`
and `T < (P+1)²`. Review `replay.py run --help` for scale, packing,
batching and recovery options. Examine the estimate and available resources
before committing to a larger calculation. Changing inputs calls for new
arithmetic checks. Check the conductor, sign and omitted terms separately.

## Memory, storage and scale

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
