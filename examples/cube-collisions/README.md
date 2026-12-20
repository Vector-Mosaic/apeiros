# Does a sum of two cubes identify its bases?

Consider two positive integers $a < b$. Can a different pair give the
same sum $a^3+b^3$? Would your answer change if **every two of the four
bases** had to be coprime?

Read the [problem without the answers](problem.json) or run both searches
from the repository root with Python 3.12. They use only the standard
library. You can disconnect from the network first.

```sh
python3 examples/cube-collisions/check.py
python3 examples/cube-collisions/check.py --json
```

This is a teaching exercise written for Apeiros. You can inspect the complete
[code](check.py) and [expected report](checker-output.json). Running the
checker makes no model requests and writes no research records. To save the
evidence, revise a claim and reopen the research store, follow the
[Core demonstration](../../docs/reproducing.md).

## One counterexample answers only the first question

$$
1^3 + 12^3 = 1729 = 9^3 + 10^3.
$$

The gcd of 1 and 12 is 1. The gcd of 9 and 10 is also 1. If a checker tests
only the two pairs used in the equation, it will accept this answer to the
stronger question.

There are six pairs to test. Across the equals sign, 9 and 12 share a factor
of 3, and 10 and 12 share a factor of 2. The witness still answers the first
question. The stronger claim needs a new search.

A useful prediction follows even before computation. The two sums have the
same parity, so the number of odd bases among all four must be even. At most
one base can be even, because two even bases would share a factor. Together
these facts force **all four bases to be odd**.

## The first witness that survives

$$
23^3 + 163^3 = 4{,}342{,}914 = 121^3 + 137^3.
$$

All six gcds equal 1. The checker uses exact integers through the inclusive
sum bound of 5,000,000. It examines 12,748 increasing pairs. Among 103 ways
to choose two different pairs with an equal sum, exactly one satisfies the
stronger condition. The checker keeps even bases in both searches, so the
parity argument also gives a separate check on the answer.

## Why the two minima follow

1. **Group by sum.** For each possible smaller base `a`, increase `b` from
   `a + 1` until the sum exceeds the bound. Stop when even the smallest
   next sum exceeds it. Cubes of positive integers increase strictly, so
   every allowed pair appears exactly once. Compare every choice of two
   pairs in a group. Check their six gcds individually.
2. **Recover the fourth base.** Write two distinct representations as
   $c^3 + d^3 = a^3 + b^3$, ordering the larger bases so $b < d$.
   Equal larger bases would force equal smaller bases as well. Subtraction
   gives $c < a$, so $c < a < b < d$. Enumerate $a,b,d$ in that order of
   size and look up $a^3 + b^3 - d^3$ in a table of positive cubes. Any
   possible $d$ has $d^3$ strictly below the bound, since $c$ is positive.
   Test each base against the product of the earlier bases. A common prime
   divisor with that product would be shared by some pair.

The searches must agree on **every match and its eligibility**. Each witness
lies inside the search interval, which contains all smaller positive sums.
That proves minimality without making any assertion about the number of
larger solutions.

For an optional check in another language, the
[Lean example](../../systems/mathematical_research/packages/research_lean/README.md)
checks both displayed equalities, the ordering and coprimality conditions,
and why 1,729 fails the stronger test. The exhaustive Python searches
supply minimality.

The two Python searches share an interpreter and a problem statement. Agreement
checks this finite implementation. It supplies no evidence of independent
model discovery or research novelty.

## Try a different question

Change exactly one restriction. For instance, require all four bases to be
prime. Write down the admissible pairs, the sum bound and what a negative
search would mean before adapting either method. Keep the original report
with its original question. Save the new input, checker and output together
under a separate example name, then record the new claim and its limits in
the [research workflow](../../docs/reproducing.md). A missing witness at a
fixed bound can rule out that range alone.
