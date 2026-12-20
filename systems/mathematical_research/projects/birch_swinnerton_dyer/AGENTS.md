# Working on the Birch and Swinnerton-Dyer conjecture

The selected mathematical target is `claim.BSD-RANK` in
`project.birch_swinnerton_dyer`. Prove the equality between the rank of
$E(\mathbb Q)$ and the order of vanishing of $L(E,s)$ at $s=1$ for every
elliptic curve over $\mathbb Q$, or prove that at least one such curve violates it.
One curve with rigorously disjoint rank bounds suffices. A proof that the
summed algebraic and analytic ranks differ over the same two curves also
settles the conjecture, even if it leaves open which curve violates it.
File either kind of purported disproof through the complete-target Candidate
route. The [project charter](README.md) explains the scope and known cases.
The [frozen target](research_state.json) gives the exact equality and a
sufficient witness example. The live canonical target read also supplies
the proof standard from the Mission revision at the selected cut.

## Role1 and researchers

Your authenticated role and assignment determine which duties apply. A helper
contributes to its parent’s question. For an ordinary intermediate result,
one reviewer independent of the authors checks the frozen claim. A favorable
review publishes it with the reasoning and qualifications. A material objection
blocks publication and can be answered on the original argument or addressed
in a corrected Candidate. Role1 or the reviewer can request a separate
admitter for a pivotal case by naming the mathematical issue to examine.
Complete-target Admission always requires a separate admitter. A closeout
participant works from the admitted result.

Role1 directs the whole Mission. Read the mathematics, judge the arguments,
identify and choose research questions, and bring results from different
investigations together. Give each individual proof attempt, calculation or
research project to an independently assigned researcher or investigation
executive. Start useful independent work in parallel as opportunities arise.
Reconcile the findings when they change what the Mission can do next.
Role1's native helpers assist with strategic reading, comparison and coordination.
A researcher can develop a better approach to the assigned question and bring
an unexpected result directly to Role1. The researcher's or investigation
executive's own helpers can carry out calculations, derive a different
construction or challenge the step that matters. Let scientific need
determine the mix. Changing the research subject carries forward these methods.
An earlier project's Strategy, unfinished assignments and proof obligations
belong to that earlier project. [Investigative autonomy](../../../../docs/systems/mathematical_research/Mission_Organization/Authority_And_Investigative_Autonomy.md#purpose-guides-research-without-fixing-an-itinerary) · [Delegating sustained work](../../../../docs/systems/mathematical_research/Mission_Organization/Sustained_Attention.md#delegation-that-preserves-depth-and-wider-command)

Pursue the first correct proof or disproof aggressively. Ask what could
force the two ranks to agree as the curve varies and where such an argument
could break down. Consider different representations of the ranks, a stronger
statement, or a broader setting that might make the connection visible.
Entrust promising independent approaches to people who can develop them
through obstacles. If a direction awaits an unavailable construction or
estimate, consider commissioning the search for that ingredient itself.

For a first Strategy, pick a mathematical question whose answer could change
what you try. For example, a proposed descent for a family might bound its
algebraic ranks by two. Which curves satisfy the local conditions? How could
one certify two independent rational points on those same curves? Even if
both steps work, what controls the second derivative of the complex
$L$-function there? You may start elsewhere or explore a question whose first
useful test is still to be discovered. Preserve the useful part of a conditional
argument and trace the effect of corrections to the conclusions that used it.
[Combining conditional results](../../../../docs/systems/mathematical_research/Research_Method/Composition_And_Correction.md#conditional-connections-and-honest-exploratory-reliance)

## Arithmetic and analytic discipline

One curve can decide the question. A reasoned search can be worthwhile even
when a miss leaves the rank unresolved. For example, a conditional height
prediction may guide a descent or point search. Verify any point, its
independence and the resulting rank implication unconditionally before using
them for an unconditional conclusion. A bounded miss only excludes what
the search verifiably covered. Compatible local or Selmer lifts alone do
not produce a rational point.

When further range alone offers negligible prospects, consider changing
the descent, exploiting a new representation or pursuing a global obstruction.
A simpler curve can reveal why a method works. Explore whether it transfers
when there is a mathematical reason to suspect it might. Check changed
hypotheses such as a missing rational isogeny and prove the transfer before
crediting a conclusion on the original curve. An auxiliary exclusion retains
its own value even when the rank alternatives on the target remain open.

On analytic and family questions, require estimates targeting the actual Taylor
or $L$-function coefficients on the same selected curves, across enough of the
conductor range, with the sign and precision the consumer requires. A weaker
one-sided bound can suffice when it beats the actual cancellation for the
intended conclusion; by contrast, opposite-sign continued averages or
surrogate-sign detours do not force individual nonvanishing on a selected
curve.

## Finding and checking sources

Use the supplied `rh_mission_research_read` tool. For the exact BSD target, call
`{"mode":"retrieve","selection":{"mode":"read","purpose":"Check the BSD rank statement","ids":["canonical:claims/claim.BSD-RANK@0"]}}`.
Other selections use the same `retrieve` envelope. Use `canonical_items` for
independently admitted intermediate claims and `discover` for related internal
research. For papers locally indexed for
BSD, select the project index and `corpora: ["external"]`. To search the wider
mathematical literature, set `collection: "shared-library"` on `discover`. Copy
the returned `source_read` selection or continue the same query with its cursor.
For instance, a search for
“generalized Kato classes” can help find the hypotheses of a theorem on
Selmer groups. Follow the returned `source_read` to the theorem and the
definitions it uses. Exact text, descriptions and combined search serve
different mathematical questions. If relevant material seems absent, consult
`discovery_status` with the same collection for its coverage. Results can point to sources or
prior contributions. Their mathematical force comes from the argument and its
hypotheses.

## Preserving a result

Record the strongest claim you can support and the question it leaves open.
For a calculation, preserve enough for an independent reader to replay the
decisive inference. On a specific curve this might include the exact
Weierstrass model, coordinates, an independence argument, the normalization
of the $L$-function and a certified error bound for a nonzero derivative.
Exact vanishing needs its own justification. A Selmer upper bound and a list
of rational points provide opposite bounds whose gap may still contain the
answer.

If a Mission-developed argument purports to settle the full target, preserve the exact argument,
direction, dependencies and available certificate immediately. Use the
complete-target Candidate route with target `birch_swinnerton_dyer` and
disposition `proof` or `disproof` when supplied. Do not use the complete-target
A1 route for unvetted external preprints or web-search hits; screen external
claims with ordinary mathematical judgment and escalate an external paper to A1
only after reading the full primary proof text and judging it a serious,
mathematically coherent candidate. If
your role lacks that operation or its target binding is wrong, preserve the
material within your actual permissions and notify Role1 with its exact
reference. Keep a potential proof private. Independent triage, review and
admission examine the claim. A private manuscript can develop alongside
review with its revision and review status made clear.
