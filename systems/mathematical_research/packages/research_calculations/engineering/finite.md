# Compare finite methods and challenge implications

Use [the local calculation kit](../README.md)
in a private program. The Python library accepts your own predicates and
also compares packed results from native programs. It has no device,
compiler or special launcher requirement. In the examples, pass the
verified absolute directory containing `calculate.py` as the first argument
to your script and run it with `/usr/bin/python3 -ISB`.

## Would a single witness settle it?

Try cheap candidates before estimating an exhaustive run. Suppose a
nonnegative integer below a billion with square congruent to −1 modulo
13 would suffice. Try small residues first. Check the proposed witness
by substituting it in the original condition, including its domain.

```python
import sys
sys.path.insert(0, sys.argv[1])
from engineering import finite

hit = finite.find_witness(
    range(10**9), lambda x: x % 13 in (5, 8),
    verify=lambda x: 0 <= x < 10**9 and (x*x + 1) % 13 == 0,
)
print(hit.value, hit.visited, hit.unknown, hit.decided)
```

The answer is 5 after six probes. `find_witness` needs no monotonicity.
It stops at the first proposed hit and raises an error if the check
fails or is undecided. Supply pure functions and make the check
independent. The library cannot establish independence. Predicates must
return exactly `True`, `False` or `None` (undecided).

Use `hit.position is not None` to detect a verified hit. An earlier
unknown still permits an existence proof. Minimality needs a separate
argument. When no hit is found, `decided` is true only if every supplied
case was a definite miss. An exclusion still needs full domain coverage
and a proof that the search cannot discard a valid case. A generator
of promising inputs can stop early without covering the domain.

## When does a condition first hold?

Suppose the cost of evaluating a sum increases with the upper endpoint.
Can the smallest admissible endpoint settle the question? If the predicate
can only change from false to true, test from that end before evaluating
a large interior sum. For example, find the least positive integer whose
triangular number is at least three. Here the closed form also gives a
cheap independent check.

```python
import sys
sys.path.insert(0, sys.argv[1])
from engineering import finite

result = finite.first_true(1, 10**9 + 1, lambda n: n * (n + 1) // 2 >= 3)
print(result.first, result.decided, result.evaluations)
```

The answer is 2 after testing just 1 and 2. `first_true(start, stop, predicate)`
uses the half-open integer interval `[start, stop)`. It tries offsets
0, 1, 2, 4, 8 and so on, clipping at the last available case. Once it
finds a hit it bisects the remaining bracket. `evaluations` records every
probe and outcome in order. Each probe must return exactly `True`,
`False` or `None`. An unknown stops the search with `decided=False`,
even when a later hit is known. If `decided=True` and `first` is `None`,
the interval has no hit.

Establish monotonicity separately, for instance by proving that every
added summand is nonnegative. A decreasing contribution, a changing
filter or a numerical sign uncertainty can invalidate the argument.
The search can still reach the last case. Count the inner work per
probe and test the cost on a small domain before scaling.

## Count the inner work before running it

Write down which inputs each loop actually visits. For two Python ranges,
`pair_visits(left, right)` computes the Cartesian product size.
`increasing=True` counts only pairs with left **value** strictly below
right **value**, even for reversed ranges. It uses integer division and
Euclidean reduction on the strides, so no ranges are expanded. Sum
disjoint pieces and multiply by the work repeated per pair. Keep setup
and other phases separate. Use decimal strings for large forecast counts
in [assessments](../assess.py).

For example, count pairs of integers in 1 through 8, smaller odd and
larger even. Starting the outer loop at an odd number and stepping by
one, with partners at odd distance, also visits even-then-odd pairs.
Compare both readings before scaling. Multiply either count by the
number of updates if a nested loop recalculates a trajectory per pair.

```python
import sys
sys.path.insert(0, sys.argv[1])
from engineering import finite

odd, even = range(1, 9, 2), range(2, 9, 2)
wanted = finite.pair_visits(odd, even, increasing=True)
extra = finite.pair_visits(even, odd, increasing=True)
print(wanted, wanted + extra)
print(finite.pair_visits(range(5**8), range(5**8)))
```

The intended loop visits 10 pairs and the other loop visits 16. The
unrestricted product in the last line takes 152,587,890,625 pair visits.
When only an equality of keys matters, can each key be computed once?

## How many ordered pairs match?

If the whole condition amounts to equality between one key from each
side, count occurrences of the right keys and look up one key per left
row. For example, count pairs with `y = x + 1`, keeping the first three
positions as witnesses.

```python
import sys
sys.path.insert(0, sys.argv[1])
from engineering import finite

left = [0, 1, 2, 0]
right = [1, 2, 1]
result = finite.indexed_pairs(left, right, left_key=lambda x: x + 1, witnesses=3)
print(result.count, result.witnesses)
print(result.cartesian, result.indexed, result.probed)
```

The two zeros on the left each match both ones on the right. The one
on the left adds another pair. The count is five, including all repeats.
`witnesses` gives zero-based position pairs in left-outer, right-inner
order. The default of zero requests just the count. For this example
`cartesian` is 12 possible pairs. The implementation indexes three right
rows and probes four left rows. These are row counts. The cost also
depends on key computation, hashing, collisions and output size. Even
`witnesses=1` computes the full count. For existence alone, consider
`find_witness` over promising candidates with a direct check.

Use separate iterators or a repeatable sequence. Both `left_key` and
`right_key` default to the item itself. Use exact, hashable keys with
stable Python equality, such as tuples of integers. Reject unresolved
fields before forming a key. The library rejects `None` and nonreflexive
values such as NaN, also inside tuples and frozensets. For custom keys
check the fields yourself. Python treats equal numbers such as `1`,
`1.0` and `True` as the same key. Tag the types if they matter.
Prove that key equality exactly characterizes a match. If additional
conditions remain, the count describes candidate pairs only.

For a count alone, allow memory for `distinct_keys` right keys and
their multiplicities. Requesting `k` witnesses also stores up to `k`
right positions per distinct key and returns up to `k` pairs overall.
Measure key size, memory and time on representative inputs. Check against
the direct product on a small case. Neither helper keeps a checkpoint
by itself. For a substantial calculation, consider [restartable
intervals](range.py), accounting for the cost of rebuilding or sharing
an index. Combining disjoint left intervals preserves the total count
if each interval uses the complete right side.

## What if the match must come later?

For one ordered stream, `forward_pairs` counts matches with left
**position** strictly before right **position**. In the example above,
require equal grades, here residues modulo three. Stream the inputs in
strictly increasing order, computing each grade just once. Return
`finite.SKIP` for a row excluded from one side. On a small domain compare
the exact pairs as well as the total with an independent direct loop.

```python
import sys
sys.path.insert(0, sys.argv[1])
from engineering import finite

rows = ((x, x % 3) for x in range(1, 9))
result = finite.forward_pairs(
    rows, left_key=lambda r: r[1] if r[0] % 2 else finite.SKIP,
    right_key=lambda r: finite.SKIP if r[0] % 2 else r[1], witnesses=10,
)
direct = [(x, y) for y in range(2, 9, 2) for x in range(1, y, 2)
          if (y - x) % 3 == 0]
assert [(i + 1, j + 1) for i, j in result.witnesses] == direct
assert result.count == len(direct)
print(result.rows, result.eligible, result.count, direct)
```

The 8 rows give 10 eligible pairs before the equality check. Three
match. At each right row the index contains only earlier left keys.
Each match contributes its multiplicity. Witness positions are zero-based,
in right-then-left order, including skipped rows in the numbering.
Equal-valued rows at different positions can match. If the condition
requires strict value order, handle ties separately. For large jobs,
measure the distinct keys and optional witness storage as above. Adding
counts from independent chunks omits matches across chunk boundaries.
Carry the earlier index forward or account for cross terms explicitly.

## What did another method actually resolve?

Use one index per case under a common decision. Give the population a
scope identifying the hypotheses, ordering, units and any input version.
For example, ask which amounts can be paid using identical coupons of
denomination 2, 3, 4 or 5. The current methods try 2 and 3. A new one
tries 4 and 5.

```python
import sys
sys.path.insert(0, sys.argv[1])
from engineering import finite

p = finite.Population("identical coupons from {2,3,4,5}, amount in cents", 1, 13)
old = p.scan(lambda n: n % 2 == 0) | p.scan(lambda n: n % 3 == 0)
proposal = p.scan(lambda n: n % 4 == 0 or n % 5 == 0)
delta = finite.compare(old, proposal)
print(delta.counts())
print(list(p.indices(delta.new_only)), list(p.indices(delta.survivors)))
```

The proposal covers five amounts. Four overlap. It adds only 5 cents,
misses four old successes and leaves 1, 7 and 11 unresolved by either.
Check these cases against the original decision. A method missing an
amount means its test failed to resolve it. Proving impossibility needs a
separate argument about the search space.

- Return `True` for coverage, `False` for a definite miss by that method
  and `None` for an undecided case. An error interrupts the scan. Encode
  genuine uncertainty explicitly.
- `overlap`, `old_only`, `new_only`, `survivors` (both missed) and
  `unknown` (either undecided) are disjoint bit masks. Even a success of
  the proposal on an untested baseline case earns no confirmed gain.
  The union `old | proposal` records every known success. Its `missed`
  mask requires both misses. Its `unknown` retains all other unanswered
  cases.
- To focus an expensive method, call `p.scan(test, where=old.missed)`.
  Skipped cases remain unknown. Use `old.missed | old.unknown` to include
  cases where even the baseline is uncertain. Reuse `p.indices(mask)` for
  ordered replay and `mask.bit_count()` for totals.

The interval is half open. Bit zero means `start`, bit one means
`start + 1` and so on up to `stop - 1`. For native data construct
`finite.Coverage(p, decided, covered)` with unsigned integer masks.
`decided` includes both successes and definite misses. For packed bytes
use `int.from_bytes(data, "little")` after checking identity and length.
Set only valid bits. A missing result has its bit clear in both masks.
Each dense mask needs about one byte per eight cases, with additional
space for conversions and comparisons. Large ranges can be split into
[matching checkpointed intervals](range.py). Compare packed masks
directly to avoid per-case callbacks.

The library checks declared population equality, mask bounds and
consistency. The mathematical alignment is yours to establish. When
methods use different quotient spaces or symmetries, first lift both to
the same original cases and prove the lifts. Never treat a repeated
input as an additional case, reuse a raw mask with different indexing
or count an omitted tail as a negative result.

## Which premise is missing?

Do the sum and product determine a sorted triple of positive integers?
Keep the sum of a reference triple fixed. Vary the first two entries
from 1 through 11 and compute the third.

```python
import sys
sys.path.insert(0, sys.argv[1])
from engineering import finite

from math import prod
reference = (1, 6, 6)
def vary(original, index):
    row, column = divmod(index, 11)
    x, y = 1 + row, 1 + column
    return x, y, sum(original) - x - y

grid = finite.Population("first two entries in 1..11, row major, sum 13", 0, 121)
result = finite.countermodels(
    grid, reference, vary,
    premises={"sorted and positive": lambda t: 0 < t[0] <= t[1] <= t[2],
              "sum": lambda t: sum(t) == 13, "product": lambda t: prod(t) == 36},
    conclusion=lambda t: t == reference,
    distinguish={"sum of squares 73": lambda t: sum(i*i for i in t) == 73},
)
print(list(grid.indices(result.matches.covered)), result.first, result.differences)
if result.first is not None:
    print(vary(reference, result.first))
```

Index 12 gives the triple (2, 2, 9). It has the same sum and product,
yet its sum of squares is 89. Can prescribing this additional quantity
settle uniqueness in general? Here it does. Together with the sum, it
determines the sum of pairwise products and hence the missing coefficient
of the monic cubic with those three roots. A changed fact alone need
not explain a changed outcome.

Use pure predicates and a variation function that leaves the reference
intact. `premises` names the exact hypotheses that must hold on the
reference and on each witness. The reference conclusion can be unknown.
Record a change in the conclusion only when `reference_conclusion` was
true. Each case in `matches.covered` has every premise true and a false
conclusion. A false premise or true conclusion rules out a witness at
that index. Otherwise unresolved checks remain in `matches.unknown`.
`first` is the first witness index or `None`. The optional probes in
`distinguish` report only known changes between the reference and that
first witness. Results concern these predicates on this family. A
countermodel to an attempted implication does not refute the original
conjecture. An empty search cannot justify the implication beyond the
demonstrated coverage.

Retain the exact scope, inputs, method implementations, indexing, masks,
variation and witness checks with the program and package pin. Replay
important examples independently. In Evidence identify the baseline,
matched scope, gain and survivors or describe the changed rule, preserved
premises, altered outcome and distinguishing fact. Include any unknown
cases and the missing argument. A bounded exploratory comparison has no
automatic proof status.
