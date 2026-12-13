# Packed temporary prime index

Use this [eight](README.md) layout when the memory needed by dense or
sparse indexing limits the number of curves or the prime frontier. The
[implementation](packed.hpp) consumes the same signed int32 trace stream
and returns the same trace and bad-prime flag as the other layouts.
Packing affects the temporary index only. A
[separate reuse decision](twists.md) can also avoid repeated trace
computation and reconstruct a covered payload from its source checkpoint.

## Addressing and exactness

Reserve slots for 2, 3, 5, 7 and 11. All remaining primes lie among the
480 residues coprime to 2,310 in each period, excluding the integer 1.
A prefix table gives the number of candidate slots before an integer.
Subtracting the count at the start of a block makes every index local to
that block, even when a checkpoint starts or ends inside a wheel period.

Every 256 candidates use four 64-bit masks and one 64-bit header. The
header holds the count of earlier primes in this block and four byte
counts of earlier primes within the group before each mask. These local
counts cannot exceed 192. One population count on the selected mask
gives the remaining offset. A missing bit or block is an error.

Since \(p<2^{36}\), \(|a_p|\le2\sqrt p<2^{19}\). The low 20 bits store
\(a_p+2^{19}\) and bit 20 records bad reduction. Three entries fit in
63 bits. Matching the prime order and checking each trace against Hasse
and the bad-prime bound precede publication of the complete block.
Installation order is arbitrary. A second installation fails, even for a
block with no prime. As in the sparse path, readers start after restoration.

## Space estimate

For \(h_i\) candidate positions and \(n_i\) actual primes in a checkpoint,
the exact requested directory and data bytes are
\[
24 + 40\max(1,\lceil h_i/256\rceil) + 8\lceil n_i/3\rceil.
\]
Write \(B=\lceil(P-1)/\mathrm{span}\rceil\). An upper bound for total
candidate slots is \(H=480\lfloor P/2310\rfloor+\min(480,P\bmod2310)+4\).
Use \(U\) equal to the smaller of \(H\) and the
[existing prime-count upper bound](footprint.py). Summing the per-block
rounding allowances gives
\[
24B+40\lfloor(H+256B)/256\rfloor+8\lfloor(U+2B)/3\rfloor.
\]
At \(P=41{,}226{,}470{,}353\) and span 262,144 this gives at most
7,085,282,344 bytes per index, about 13.2 GiB for two. Table objects,
allocator overhead, job metadata, numerical buffers and other workloads
also use memory. Run the estimate with the actual rows and schedule.
Even when memory fits, compare elapsed time through audit before selecting
a layout for speed.

## One shared index for related curves

In a simultaneous packed batch with automatic reuse, each proven
quadratic-twist family can use one covering table and a sign array per
additional curve. The covering table must have at least the target's P
and the same trace span. A view always points to a full table. The
covering blocks finish first and remain immutable through the last
dependent read. Close the views before closing their source.

Installation still validates the complete target trace stream. Outside
2, 3 and the union of the bad-prime sets, both curves must have good
reduction and the target trace must equal the source trace or its negative.
One bit records that choice. A zero trace needs no sign change. At an
exception, store the target's actual trace and its own reduction flag.
Thus the target's Euler recurrence remains valid even where a prime
changes from good to bad or conversely. The storage comparison proves
lossless recovery. The exact model relation, character computation and
checks on the authenticated inputs establish which signs are correct.

The source rank is local to a checkpoint, so clipping the target's final
block preserves the index of every included prime. Only blocks with
exceptions get a 64-bit filter keyed by rank modulo 64. A positive
filter hit requires an exact rank match. A missing block, a truncated or
extra trace, an invalid magnitude or a repeated installation fails.

With \(e_i\) exceptions and \(n_i\) primes, each target block requests
\[
16 + 8\max(1,\lceil n_i/64\rceil)
   + 8(e_i+\mathbf{1}_{e_i>0})\quad\text{bytes}.
\]
For a sorted list of \(n\) exceptional primes, add \(8n\) bytes once for
the list. The view costs at most \(24B+8\lfloor U/64\rfloor+24n\)
bytes. At the large frontier above this is at most 272,642,688 bytes
plus \(24n\) for each additional family member, about 260 MiB per
member before overhead and working memory. The source table still
counts once per simultaneously resident family.

## Using the index

Use `estimate` with the complete proposed calculation and read
`batches[].packedBytesUpper` alongside the worker buffers and metadata.
The batch bound accounts for any subset of the declared fallbacks. A
different covering row can become the largest when other rows already
have decisive signs. Check `packedViews` in the actual result for the
rows that ultimately shared an index. A view cannot outlive its source.
A later batch rebuilds its own index from the durable trace records.
