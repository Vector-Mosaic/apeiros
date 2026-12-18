# Birch and Swinnerton-Dyer research project

[Private operational or separate-project material omitted.]

Role1 and researchers can use the [participant opening](AGENTS.md) to choose a
first question, apply the project's
[arithmetic and analytic discipline](AGENTS.md#arithmetic-and-analytic-discipline),
find original sources through Discovery and preserve a result.

## Mission objective

Resolve the rank form of the Birch and Swinnerton-Dyer conjecture. For every
elliptic curve $E$ over $\mathbb Q$, the conjecture asserts

$$
\operatorname{rank}_{\mathbb Z} E(\mathbb Q) = \operatorname{ord}_{s=1}L(E,s).
$$

The left side is the maximum number of independent rational points modulo
torsion. The right side is the order of vanishing of the complex Hasse–Weil
$L$-function in the normalization with central point $s=1$. The stronger formula for the first
nonzero Taylor coefficient can provide a route to the rank equality. Proving
that equality for all such curves suffices. [Wiles, official Clay problem description, p. 2](https://www.claymath.org/wp-content/uploads/2022/05/birchswin.pdf#page=2)

## What would settle the question

A proof must cover every rational elliptic curve, either directly or by a
proved reduction. A disproof must establish that at least one such curve
has unequal ranks. One-sided bounds on an individual curve can suffice,
for example three independent rational points on a curve whose analytic
rank is proved at most two. A disproof can also establish existence indirectly.
If the algebraic ranks of two rational curves have sum at least five and the
analytic ranks of those same curves have sum at most four, at least one
equality fails. Identifying which curve fails is a further question. In
either approach the bounds and their connection to the stated ranks must
have unconditional proofs.
Rigorous computer-assisted arguments are admissible at the scope of their
certificates. A decimal close to zero leaves exact vanishing open. Preserve
the argument, the curves or hypotheses it uses, and any computational certificate so an
independent reviewer can check the inference. Carry unproved assumptions into
the stated result. The sources below are external references. Admission of a
Mission result requires mathematical review. The [frozen project record](research_state.json)
preserves the target equality and its single-curve witness example. The
canonical target read shows the governing proof standard from the Mission
revision at the requested cut alongside that original record.

## Where to begin

For every elliptic curve over $\mathbb Q$ of **analytic rank zero or one**,
the rank equality is a theorem. By contraposition, two independent rational
points force analytic rank at least two. The general case starting at analytic
rank two is open. [Wiles, p. 4](https://www.claymath.org/wp-content/uploads/2022/05/birchswin.pdf#page=4)

One opening question is which parts of a rank calculation survive in a family.
The curve $y^2+y=x^3+x^2-2x$ has both ranks equal to two. Its independent
rational points already force the first two Taylor coefficients to vanish by
the theorem above. To extend this argument to a family, what would certify
independence, rule out a third rational direction, and prove that the second
derivative stays nonzero? A method for any one of these steps can be a useful
intermediate result. [Curve 389.a1](https://www.lmfdb.org/EllipticCurve/Q/389/a/1) · [LMFDB's account of rigor](https://www.lmfdb.org/knowledge/show/rcs.rigor.ec.q)

An alternative is to start from the analytic side and try to construct points.
For example, when a higher-rank argument gives a two-dimensional $p$-adic
Selmer group, the exact sequence for this group identifies a specific
obstacle. Proving that both dimensions come from rational points requires
controlling the contribution from the Tate–Shafarevich group. Keep any
assumption on that group explicit. Role1 can choose either opening, a different
rank or family, or a direct argument at all ranks as the evidence warrants.
[Castella and Hsieh, introduction and Selmer exact sequence](https://web.math.ucsb.edu/~castella/Kato.pdf#page=2)

## Sources for Discovery

Start with Wiles for the target and the analytic-rank zero and one theorem.
Gross and Zagier relate a central derivative to the height of a Heegner point.
Wei Zhang studies the derived Heegner classes that control a Selmer group.
Skinner gives hypotheses under which algebraic rank one implies analytic rank
one. For explicit computations, Creutz and Miller use second isogeny descent
to complete a proof of the refined formula for curves below a given conductor
and of analytic rank at most one. Bhargava, Skinner, and Zhang treat families
ordered by height. Castella and Hsieh study a rank-two Selmer criterion.
The [external source catalog](discovery_sources.json) lists the exact editions,
page locators and scope of each result.

## Prepare or inspect the Mission

From the selected source checkout, use the full Git commit that contains
the scientific target. The first command creates an independent offline Store
for `mission.example.bsd.fixture1`. The second reads the same binding in a new
process. Repeating preparation checks the original Store.

[Private operational or separate-project material omitted.]

The prepared Store records the project, Mission ID, target, source digest and
objective for inspection. For autonomous research, the
[fresh Mission procedure](../../../../docs/systems/workstation_control/Operations/remote-host_RH_Mission_Host.md#fresh-bsd-mission)
creates a separate writable Store and its opening scientific Context. The Host
opens a new Role1 thread on that Store. Its private index follows research
written under this Mission. An A1 names the rank conjecture and its proposed
direction. Filing starts independent review and alerts the operator. A final
verdict requires the reviewed proof or counterexample. RH's Store and its
operator pause retain their own identities across the changeover.

[Search the BSD collection and the shared mathematical library](Discovery.md) by exact text or mathematical description.
