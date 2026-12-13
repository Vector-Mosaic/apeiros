# Reading residual primes in order

The [fused coefficient and moment loop](prime.cpp) can read consecutive
prime traces from the [packed table](packed.md). It decodes each trace
by rank, paying for the wheel, membership mask and population count only
on the first visit to a block for each multiplier. The separate
coefficient path retains direct lookup for independent comparison.
Dense tables, sparse tables and packed sign views also use direct lookup.

## Which primes are read

For one contiguous call write \(U=\mathrm{end}-1\) and
\(R=\lfloor\sqrt{U}\rfloor\). The range check \(U<(P+1)^2\) guarantees
\(R\le P\). After stripping all powers of primes through \(R\), any
residual \(q>1\) is prime. Two remaining factors would have product
at least \((R+1)^2>U\). Write \(n=kq\). Since \(q>R\), we have
\(1\le k\le R<q\). The sieve has formed \(a_k\), and \(a_n=a_k a_q\).

For each fixed \(k\in[1,R]\), the primes read in the final loop are
exactly those in

\[
  \left[\max\left(R+1,\left\lceil\frac{\mathrm{lo}}k\right\rceil\right),
        \min\left(P,\left\lfloor\frac Uk\right\rfloor\right)\right].
\]

Every prime in this interval gives an index \(n=kq\) in the call.
All prime factors of \(k\) strip out, leaving exactly \(q\). Conversely,
each included residual satisfies these bounds. Increasing \(n\) visits
these primes once each in order, even as the loop interleaves different
multipliers. Clipping at \(P\) only removes a suffix of each sequence.
Terms beyond it contribute zero to the finite sum. Within the sequence,
**even a zero coefficient consumes its rank**. Skipping the lookup would
hide missing data and assign the wrong traces to later terms.

The [reader](residual.hpp) keeps one cursor per multiplier across all
tiles. A new call starts fresh, including after resume. A visit to a new
block checks membership and finds the first prime's rank by direct
lookup. Later visits advance the rank and check it against the block
count. Installation validates complete ordered prime coverage, Euler
bounds and exact stream length for each immutable block. A missing block
fails on first use. Keep the root and prime cutoff fixed and process all
terms in order within a call.

## Finding the multiplier

The supported \(U<2^{36}\) gives \(k\le R<2^{18}\). In every eligible
call \(R\ge2\), so \(q\) is odd. Recover \(k\) exactly from
\(nq^{-1}\bmod 2^{18}\). A 1 KiB table holds an inverse for each odd
residue modulo \(2^{10}\). One Newton correction \(x(2-qx)\) squares
the error \(1-qx\), giving at least 20 correct bits. Unsigned 32-bit
arithmetic preserves all required low bits even for 36-bit inputs.

## Cursor size and block changes

For trace span \(1\le s\le2^{24}\), take \(w=1+\lfloor\log_2 s\rfloor\).
Each cursor is one 32-bit word. The low \(w\) bits hold the next rank,
at most the number of positions \(s\). Zero denotes an uninitialized
cursor. The remaining bits hold the block number modulo \(2^{32-w}\).
XOR with the current block tag leaves just the next rank on a match.
A high bit or a zero result requires a fresh membership lookup.

Distinct blocks with equal tags have starts at least
\(s2^{32-w}\ge2^{31}\) apart. Even allowing the first hit to be at the
end of its block, the separation exceeds \(2^{24}\). For fixed \(k\),
the difference of two prime arguments is at most the difference of
their term indices. The checked call length is at most \(2^{24}\),
so a tag cannot alias within a sequence. The first hit may be anywhere
in a block. A clipped last block uses its own count.

An eligible call allocates \(4(R+1)\) bytes once, at most 1 MiB.
At \(U=41{,}226{,}470{,}353\) that is 812,176 bytes per worker.
Calls shorter than \(\max(32768,R+1)\) or with \(P\le R\) use direct
lookup to avoid the setup cost.

## Checking the traversal

The [paired moment comparisons](test_fused.py) cover both degrees.
Compare the fused records byte for byte with direct coefficient lookup
followed by moment reduction. Exercise partial blocks, non-power-of-two
spans, zero factors, clipped prime coverage and terms near \(2^{36}\).
The short synthetic timing uses \(P=2^{24}\) in its high windows.
For timing with full prime coverage, use the populated table and include
cursor setup and the complete fused loop at the intended concurrency.
