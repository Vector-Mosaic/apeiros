# Reusing prime traces between quadratic twists

Use this [eight calculation](README.md) optimization when several **physical
models** have a provable quadratic-twist relation and overlapping prime
ranges. Each row keeps its own conductor, coefficients, interval and
decision. It saves independent Hasse searches. It does not accelerate the
unrelated-curve case or make a derivative sign more decisive at the same
cutoffs.

## Eligibility

The two [Weierstrass models](native.py) must pass the ordinary input
checks, including complete bad-prime support. Retain the independent
GP checks for minimality, conductor, root number and local traces. The row
label is never an algebraic input.

[family_key](twists.py) groups candidates by the rational number
\(c_4^3/(c_4^3-c_6^2)=j/1728\). For source invariants \(a,b\) and target
invariants \(c,d\), require an exact nonzero rational \(v\) satisfying
\[
 c=v^2 a,\qquad d=v^3 b.
\]
When all are nonzero, the only possible value is \(v=da/(bc)\). At
\(j=1728\), require a **positive rational square** \(c/a\) and use its
positive square root. Either sign gives the same short model. At \(j=0\),
require a **signed rational cube** \(d/b\). Integer roots of the reduced
numerator and denominator give candidates. In every case verify both
identities by exact arithmetic. This rejects unrelated quartic or sextic
twists at otherwise matching j.

The discriminant scales by \(v^6\), so all prime divisors of the numerator
or denominator occur among the bad primes of at least one model. At a
common good prime \(p>3\), \(v\) is a unit. The source short equation is
\(y^2=f(x)=x^3-27ax-54b\). The target polynomial satisfies
\(f_{\rm target}(vx)=v^3 f(x)\). Since \(x\mapsto vx\) is bijective,
the quadratic character sum for the trace gives
\[
 a_p(\mathrm{target})=\left(\frac{v}{p}\right)a_p(\mathrm{source}).
\]
This includes zero traces. Since multiplying by a square has no effect
on the character of a unit, use the product of numerator and denominator
and drop all even powers. The [native transform](twists.cpp) folds the
minus sign, powers of two and reciprocity corrections into a table modulo
eight. For each odd prime factor \(q\), it uses \((p/q)\) from a residue
table or binary Jacobi reduction. The table uses at most 64 KiB per
prepared pair. A large product of factors need never fit one machine word.

## Block handling

* Use `prepare(source, target, native)` once per pair. No relation or an
  older library without the transform returns `None`. Compute the target
  directly in those cases and beyond the available overlap.
* Before reusing stored bytes, verify the source run, model, degree, exact
  job and block and payload digests. The same count and Hasse bounds can
  occur for different source slices. The transform assumes an authenticated
  source, or direct output from that model in the same trusted run.
* `plan.apply(lo, end, source_bytes, source_end=source_end)` accepts a
  complete little-endian signed int32 trace for every prime in
  \([\mathrm{lo},\mathrm{source\_end})\), ascending. Both ranges start
  at the same integer. The target end may be smaller. The source slice
  must fit its source frontier and at most \(2^{24}\) positions. Any
  mismatch in size, Hasse bounds or known exceptional source values,
  including in a clipped suffix, fails the calculation.
* At 2 and 3 use direct target counts. At every target bad prime use
  its validated local trace. At every other source bad prime inside
  the overlap solve the target model directly once. There is no division
  by a zero character or extrapolation of a bad Euler factor.
* Preserve the target's own coefficients, bad set and moment rows. A source
  with additive reduction can have \(a_{p^2}=0\) where the target requires
  \(a_{p^2}=a_p^2-p\). The [packed layout](packed.md) can use a shared
  in-memory table only after validating the complete target stream.
  RAM sharing and saved trace sharing have separate lifetimes.

## Checkpoint reconstruction

`traceStorage="one-hop-v1"` preserves the ascending signed int32 stream of
every source that could be read later. For a fully covered target its
small checkpoint instead records the source job and payload identity,
its own count, and the hash of its complete logical trace bytes. The run
identity covers the models, program and numerical parameters. The
reader computes the source job from those inputs. It cannot follow a
filename from the checkpoint. Recovery and audit reconstruct each
omitted payload and check its digest before use. A partially covered
target stores all its traces, including its direct suffix. It can then
serve as a larger source without dependence on recursive reconstruction.

`traceEncoding="hasse-width-v1"` stores each materialized block in
[signed fields of one width](README.md#memory-storage-and-scale) derived
from its exclusive endpoint. Two's complement fields follow increasing
primes, least significant bit first, with zero padding in the last byte.
The outer checksum covers the header, newline and physical bytes. The
payload digest and source pins still refer to little-endian signed int32
values. A reader rejects malformed shapes, extra bytes, nonzero padding
and values outside the block bound. Replay also checks every prime as it
installs the decoded values. Audit can read older unencoded runs using the
original numerical library. Resume requires the original program and
library for either format.

Each queue can use materialized sources from earlier priority and
fallback groups. Fixed teams never rely on each other. For automatic
and dynamic execution, the largest eligible P is considered first.
That choice is deterministic even if the automatic schedule splits a
group on a later resume. Two overlapping rows always use their own
conductor, interval, tail and sign check. The report's `sharedPrimes`
counts labels through the overlap, including local and exceptional
calculations. It does not count saved point searches.
