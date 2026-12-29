# Compare finite methods and challenge implications

Use [the local calculation kit](../README.md)
in a private program. The Python library accepts your own predicates and
also compares packed results from native programs. It has no device,
compiler or special launcher requirement. In the examples, pass the
verified absolute directory containing `calculate.py` as the first argument
to your script and run it with `/usr/bin/python3 -ISB`.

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
