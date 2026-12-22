# Collatz research project

The Mission seeks a correct, independently checkable proof or disproof of
the Collatz conjecture. The [participant brief](AGENTS.md) gives working
guidance. The [project record](research_state.json) identifies
`claim.COLLATZ` in `project.collatz`.

This document includes mathematical reductions and suggested questions.
The [participant brief](AGENTS.md) gives the target and proof requirements
without requiring those starting points. If forming an initial view first,
you can return here when you want to compare approaches.

## The exact question

For positive integers define

$$
T(n)=
\begin{cases}
n/2 & n\text{ even},\\
3n+1 & n\text{ odd}.
\end{cases}
$$

Is it true that

$$
\forall n\in\mathbb Z_{>0}\quad\exists k\in\mathbb Z_{\ge 0}
\quad T^k(n)=1\;?
$$

Here $T^0(n)=n$, so 1 qualifies at time zero. Subsequent iterates go around
$1\to4\to2\to1$. In this project “convergence” means **reaching 1**.
Zero, negative integers and nonintegral starting values lie outside the
claim. See [Tao, §1.1, Conjecture 1.1](https://arxiv.org/abs/1909.03562v7).

## What would settle it

A proof must cover every positive integer. For example, it suffices to
prove that every $n>1$ has an iterate strictly smaller than $n$. Strong
induction gives convergence from that iterate. Conversely, reaching 1
gives the required drop. The time to descend can depend on $n$.

A disproof must show that **some** positive integer never reaches 1.
An indirect existence proof suffices. If an exceptional orbit ever repeats
a value, determinism gives a cycle avoiding 1. If it never repeats, each
finite interval contains only finitely many terms, so the orbit tends to
infinity. Either behavior would disprove the conjecture. A proof excluding
one behavior leaves the other to decide. The least exceptional start would
be odd, since an even exception halves to a smaller one. Every later iterate
would itself be exceptional and at least as large as that starting value.

A finite argument can resolve the question. For example, one can check a
cycle exactly, or prove a reduction of universal descent to an exhaustive
set of checkable cases. Retain the reduction, exact inputs, coverage and
certificates needed for independent reconstruction. State unproved
assumptions and the actual range of any partial conclusion.

## Some ways into the mathematics

### Following a single orbit

For an odd integer $a_i>0$ write $r_i=v_2(3a_i+1)$ and
$a_{i+1}=(3a_i+1)/2^{r_i}$. One such step takes $1+r_i$ ordinary steps.
Set $S_0=0$ and $S_j=r_0+\cdots+r_{j-1}$. Iterating the identity
$2^{r_i}a_{i+1}=3a_i+1$ gives

$$
2^{S_j}a_j
=3^j a_0+\sum_{i=0}^{j-1}3^{j-1-i}2^{S_i}.
$$

For example, $a_0>1$ with $a_0\equiv1\pmod4$ has $r_0\ge2$, and
$(3a_0+1)/4<a_0$ already guarantees descent. What constrains long
sequences of exponents compatible with *no* descent from one fixed
positive integer? The additive term matters near equality. For a proposed
cycle, put $a_j=a_0$ with $j>0$, check positivity, integrality and each
exact valuation, then check the cycle directly under $T$. For an infinite
pattern, compatibility modulo each power of two can produce a 2-adic
limit without producing a positive integer.

### Counting orbits that reach a fixed target

A complementary question concerns the predecessors of a hypothetical
exception. After dividing out powers of two and taking one odd step, an
exception would give a fixed exception $a$ coprime to 3. Every start
reaching $a$ would also be exceptional, since the orbit of 1 returns to 1.

[Mazur's predecessor result and Lean artifacts](https://www.proofatlas.ai/formalizations/positive-lower-density-collatz-predecessors/)
report positive lower natural density for the predecessors of each fixed
positive $a$ coprime to 3. The constants may depend on $a$. With that
result, it suffices to show that the **upper natural density of starts
reaching 1 is one**. Indeed, a single exception would force a positive
fraction of distinct exceptions below every sufficiently large cutoff.
A sequence of growing cutoffs along which the fraction reaching 1 tends
to one would contradict that conclusion.

What could force this density statement? [Tao's Theorem 1.3](https://arxiv.org/abs/1909.03562v7)
uses logarithmic density and a threshold tending to infinity. [Mazur's
natural-density descent](https://www.proofatlas.ai/formalizations/natural-density-log-time-collatz/)
retains a growing threshold. Even an arbitrarily slowly growing threshold
eventually exceeds any fixed exceptional minimum. Transferring a descent
estimate to a fixed target needs a further argument. Verify the hypotheses,
iteration convention and quantifiers of any outside result used.
[Discovery](Discovery.md) describes how to search the
[source catalog](discovery_sources.json) and the wider library.

These examples motivate investigations. Role1 can choose, combine or
replace them as the mathematical evidence warrants.

## Run a local installation

See [reproduction](../../../../docs/reproducing.md) for the offline path and [operations](../../../../docs/operators.md) for a separate installation on your own account. Pass `--project project.collatz` to `tools/apeiros.py init` on a sealed installation to open a fresh Collatz workspace. The catalog contains bibliographic metadata and does not include the source PDFs.
