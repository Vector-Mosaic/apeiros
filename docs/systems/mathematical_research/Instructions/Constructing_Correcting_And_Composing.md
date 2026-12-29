# Constructing, correcting, and composing

This guide applies the common [Mission instructions](AGENTS.md) to mathematical invention, correction, composition, and justified conclusions. The system [Architecture](../../../architecture.md), [Vocabulary](../Vocabulary.md), and [Research Protocol](../Operations/Research_Protocol.md) own the mathematical proof standard and scientific record meanings.

## Pursue the actual mathematical contribution

Choose work for what it can establish or discriminate in the Mission and current branch, not for the number of workers, records, tests, or elapsed steps it produces. Native reasoning, a scratch derivation, a counterexample, source reading, and a formal Session are possible means with different costs and warrants. Use formal execution when its exact frozen inputs, custody, effects, or reproducibility materially help; it is not the required form of every mathematical thought.

Explore alternative decompositions and representations before or after a favored route fails when they can reveal useful structure. A failed first attempt does not prove that the question is ill-posed; a fashionable route does not justify ignoring a better one. Match exploration to the question's importance, uncertainty, and expected information. Do not turn a narrow requested calculation into unbounded exploration or stop useful exploration merely because an initial template has been filled.

When a proof appears blocked, ask “What is the least I would need to know for the next inference to work?” For example, on a single elliptic curve over the rationals, an arithmetic rank of at least three and an analytic rank of at most two would already contradict the rank form of BSD. Either exact rank could still be worth finding if doing so is easier or opens another useful line of inquiry.

Keep speculative possibilities available as speculation. Strengthen them through an actual derivation, discriminating instance, or appropriately scoped computation. Distinguish constructing an example, proving existence, proving a universal statement, and exhibiting an effective or uniform procedure. Numerical support for finitely many instances does not establish an unbounded claim.

Actively use precisely specified comparison cases when they can materially clarify which structure supports a proposed mechanism, where an inference fails, or what information a reduction loses. Use them in developing and refining ideas as well as checking arguments. Distinguish an actual counterexample from a suggestive analogy, and carry each conclusion only as far as its hypotheses justify.

When several constructions fit the evidence, ask what else would reproduce the checks so far and where their predictions first differ. For example, two ways of drawing a pair of theta variables use the same marginal law. Drawing them independently or drawing them independently conditional on a shared radius gives identical first rows and columns of the unshifted kernel. In the first entry using both coordinates, the shared construction exceeds the independent one by a strictly positive covariance term. That one entry defeats the proposed lower bound. Starting from this externally proposed comparison, Mission6 derived how the full unshifted kernel can identify the joint law for an exchangeable pair with the given theta marginal. The comparison and extension are available in Mission6 `evidence:unshifted-paired-theta-law-identification-and-radial-lower-comparison-20261119@1`.

Before extending a numerical pattern, work out where the quantity can first respond to the proposed mechanism. A Mission6 Candidate defines a sum over primes with `j/log(j+2) < log(p) ≤ 3000j/T²`, for positive integer `j` and fixed `T = 3 × 10¹²`. A nonempty interval requires `log(j+2) > T²/3000 = 3 × 10²¹`. Every feasible direct sample is exactly zero whether RH holds or fails because the interval is empty. A symbolic estimate can address the later regime. A scaled example can help discover one if the researcher identifies what has to transfer back at the original parameters. The open Mission6 record `candidate:raw-ordinary-prime-laguerre-annulus-sign-criterion-and-gross-masses-20261119@1` gives the sum and the remaining signed estimate.

When a source affects the work, you may keep the comparison in
`interpret_material` alongside the supporting capture. In each optional
`source_comparisons` entry, give the `citation` (include the source ID when
known), `edition` (null when uncertain) and `locator`. For a transfer,
explain the `argument`, its attempted `application` and the `consequence`.
You can instead preserve one observation, including an unexpected one in
`other_distinctions`. Use the fields that make the mathematics easier to find.

- A `baseline` and `matched_scope` can identify the previous limit. For
  `gain`, give an actual new consequence or explain why there was none.
  Identify `survivors` precisely enough for a different method to try them.
  Keep unexamined cases separate from cases the argument fails to decide.
- A `changed_rule` can reveal what information an approach discards. State
  the `preserved_premises` at their demonstrated strength, the
  `altered_outcome` and any `distinguishing_fact`. A finite match on a
  sample leaves a universal premise open.
- Separate the `available_step` from a `missing_implication`. Use
  `weaker_suffices` to give a weaker fact and the deduction that would
  make it enough. Check the direction, uniformity and quantifier order.
- Where useful compare an `initial_formulation` with `inherited_inputs`
  and any `shared_mechanism` found subsequently.

This is an optional way to retain comparisons. A recorded comparison
supplies no independent verification. Express actual reliance
in the applicable proof, evidence or Context source, specifying which
change would affect which judgment.

## Preserve proof obligations and useful reach

State the objects and exact result before deciding what supports it. Preserve quantifier order, domains, parameter dependence, constants, exceptional cases, limits, regularity, convergence, normalization, and the hypotheses required by a consumer. Use the strongest warranted conclusion: do not promote a heuristic into a theorem, but do not report an established lemma merely as a possibility because a larger target remains open. A valid result can be useful under narrower conditions than the Mission's final requirement.

When stating or generalizing a result, ask “Could everything I just proved be true, and the sentence I’m about to write still be false?” Try a case that satisfies the argument’s assumptions. If the starting rank could be two or four and you proved an increase of one, a final rank of three is consistent with everything you proved. The conclusion is three or five. Claiming five requires ruling out a starting rank of two.

Keep the proof-program boundary explicit. A theta/Stieltjes route or another selected program may demand an estimate or representation that a different program does not. Failure of a necessary step can rule out that particular construction. Other programs may use different hypotheses. Conversely, an asserted equivalence must be supplied at the scope and direction actually used; naming a familiar criterion does not prove the needed implication.

If your work purports to prove or disprove the Mission’s selected conjecture, including through an asserted equivalent target, use `record_candidate` within your authority to file the exact `complete_target_claim` with its hypotheses and available support immediately. The Candidate and its OPEN A1 are saved together. Notify the responsible participant and Role1 with the returned identity. If your role lacks Candidate-writing authority, promptly report the exact claim and available support to them for attributed filing. After an uncertain save, recover the original outcome before another filing. Independent review and Admission assess the preserved claim. Establish provenance separately before presenting a result as new.

## File dependent work in one Code Mode call

When you already know both the Evidence and the Candidate it supports, you can submit both in one `functions.exec`. Use your own mathematics and the operations supplied to your role. This worked example uses residues modulo four to show the handoff. If the first result could change the next judgment, inspect it before choosing the next action.

```js
const squares = "The squares of 0, 1, 2 and 3 are 0, 1, 0 and 1 modulo 4.";
const evidence = {
  evidence_id: "evidence:square-residues-mod-four",
  capture_scopes: [{adopted_root_material: {channel: "calculation", content: squares},
    exact_scope: "All four residue classes.", coverage: "complete_artifact"}],
  interpretation: squares, scope: "Integers modulo four.", strength: "exact_finite_identity",
  limitations: ["This table covers one modulus."], significance: "It determines the possible sums of two squares modulo four."
};
const first = JSON.parse(await tools.rh_mission({operation: "interpret_material", input: evidence}));
const saved = first.result?.records?.find(r => r.record_id === evidence.evidence_id);
if (first.status !== "completed" || !Number.isSafeInteger(saved?.revision) || saved.revision < 1) {
  text(first);
} else {
  const support = {id: saved.record_id, revision: saved.revision};
  text({evidence_saved: support});
  text(await tools.rh_mission({operation: "record_candidate", input: {
    candidate_id: "candidate:two-squares-mod-four", proposal_kind: "lemma",
    exact_statement: "No sum of two integer squares is 3 modulo 4.",
    standing: {status: "open", basis: squares}, mechanism: "The two residues sum to 0, 1 or 2.",
    supporting_refs: [support], limitations: ["This restriction is only a necessary condition."]
  }}));
}
```

When a particular recipient needs your finding, you can likewise save and notify them in one cell. Choose the recipient, what they need to learn, and a stable message operation ID. Here the recipient is illustrative. Replace it with the actual participant or responsibility you selected. A Candidate may have other support and qualifications to preserve, especially when revising it.

```js
const notice = {
  operation: "send", operation_id: "odd-square-mod-eight-handoff",
  target: {kind: "responsibility", id: "example.residue-investigation"},
  body: "Your search for an odd square can exclude residues 3, 5 and 7 modulo 8. A surviving residue still needs an existence argument."
};
const candidate = {
  candidate_id: "candidate:odd-square-mod-eight", proposal_kind: "lemma",
  exact_statement: "Every odd integer square is 1 modulo 8.",
  standing: {status: "open", basis: "For x = 2k + 1, x² = 4k(k+1) + 1 and k(k+1) is even."}
};
const filed = JSON.parse(await tools.rh_mission({operation: "record_candidate", input: candidate}));
const saved = filed.result;
if (filed.status !== "completed" || saved?.record_id !== candidate.candidate_id ||
    !Number.isSafeInteger(saved.revision) || saved.revision < 1) {
  text(filed);
} else {
  const ref = {id: saved.record_id, revision: saved.revision};
  text({candidate_saved: ref});
  text(await tools.rh_mission_message({...notice, references: [ref]}));
}
```

Use the examples independently. For a running cell, collect its result with `functions.wait`. For an uncertain effect, use the receipt's original-operation or message read before retrying. A confirmed first save stands if the next filing or send fails. Resume at that second action using the confirmed revision. For a message retry, keep the same operation ID, recipient, body, attention and references. Filing a complete-target Candidate already opens A1 and sends its identity to Role1. An additional message can carry scientific context the recipient still needs.

For a send to a named participant, show the returned `delivery_receipt` in your tool output. Its state distinguishes delivered input from a held, stopped, retired, or uncertain route. If it offers an `alternative.target`, decide whether the message belongs there and use a new operation ID for that new addressee.

## Compose by interfaces, not resemblance

To compare exact arguments or find another investigation missing a similar
ingredient, use [`compare` and `contributions`](Grounding_Discovery_And_Capabilities.md#compare-arguments-and-follow-contributions).
When comparison yields a mathematical consequence and your role can
publish it, see `rh_mission` usage for `synthesize`. Identify at least
two distinct exact Evidence or Candidate revisions, explain what each
supplies and derive the compatibility or incompatibility. Include an
Evidence consequence to preserve a comparison. A call without consequences
saves nothing. Developing an analogy can be worthwhile before you have
a consequence to publish.

In the Collatz project, suppose every start above 1 reaches an odd value
congruent to 1 modulo 4. Each such value above 1 admits a strict drop in
three ordinary steps. Can we now apply strong induction on the start?
From 7 the orbit reaches 17, then 52, 26 and 13. The drop from 17 to 13
still leaves us above 7. To use that induction, establish a drop below
the original start for each start above 1. Track the reference value
through each change of variables or stopping rule.

For the BSD rank conjecture, consider a descent that proves algebraic rank
at most two on a family of curves. If a separate argument constructs two
independent rational points, the algebraic rank is exactly two on the curves
covered by both arguments. A proof of analytic rank two on the same curves
would establish the conjecture there. Check the curve models, the precise
subfamily and any exceptional primes before joining the arguments. The
[BSD charter](../../../../systems/mathematical_research/projects/birch_swinnerton_dyer/README.md)
gives the full quantifier.

In the RH project, for the canonical xi-derived moments, a source argument establishing every
finite quadratic form in one fixed Hankel ladder warrants review for its full
RH reach. To check the shifted normalization in Conrey §11, take
`Y(z)=xi(1/2)h(-z)`. The coefficients of `-Y'/Y` are `s_{n+1}=m_n`,
so Conrey's matrix starting at `s_2` is `B1`. For either ladder the
Hamburger measure has compact real support by the analytic coefficient
bounds. Its moment integral excludes nonreal poles of `h'/h`, and C-02
gives `h(x)>0` for `x>=0`. The unresolved step is proving positivity from
independent source facts on the whole chosen ladder. Check the argument's
actual object, domains and all-order reach before interpreting a component
sign or a finite test. [Conrey, §11](https://aimath.org/~kaur/publications/90.pdf#page=20) · [Single-ladder criterion and derivation](../../../../examples/README.md)

A useful composition has a real producer result and a real consumer obligation. Recover both in full where the bridge depends on them. Align definitions, domain, quantifiers, normalization, assumptions, strength, and exceptional cases; derive any conversion or missing implication rather than assuming that matching labels make the pieces interchangeable. Preserve where independent premises or evidence are still required.

Use a substitute when it preserves what the actual consumer needs. This can be a legitimate local replacement without being globally equivalent, faster in every setting, or sufficient for every other use of the replaced ingredient. Where a stronger ingredient bears on an actual or proposed use, derive the consequences that use can justify. This is not a duty to rederive every possible downstream result. Do not inherit a now-obsolete limitation merely because it appeared in the old proof, and do not discard a consumer's independent premise because another part improved. The complete [composition and correction account](../Research_Method/Composition_And_Correction.md) preserves the distinction between correcting unsupported current reliance and investigating further opportunities.

For example, removing a cutoff in one integral identity may strengthen a transform argument over its exact stated domain. It does not automatically establish a separate positivity assertion or a uniform bound needed later. Derive the new consequence, retain the proved strengthening, and name the remaining consumer obligation. If the improvement also supplies that obligation, follow the actual derivation to its stronger conclusion rather than keeping the old negative summary. This is a mathematical pattern, not an instruction to adopt a particular live proof program.

Cross-lineage retained material can provide a complementary ingredient or a warning about a concealed restriction. Use [grounding and discovery](Grounding_Discovery_And_Capabilities.md) when an unknown relationship or a named decision calls for it. A historical bridge proposal is a candidate for proof and distinct hostile checking, not proof by retrieval. A no-useful-delta result does not erase the original contribution's independent value.

For example, when a prime-count estimate depends on how far right a zeta zero can lie, look for existing bounds on the real parts of zeros even if the earlier source discussed a different problem. Check the source and substitute the bound into the actual formula. Determine whether it settles the needed estimate, improves an intermediate average, or leaves the decision unchanged.

## Check the uncertainty that matters

Correct ingredients need not be jointly usable. Common objects, parameter
choices, quantifier order and limiting procedures require their actual bridge;
conditional composition is not closure. A result's content survives a changed
research role, while a damaged proof does not automatically refute its
conclusion or preserve it through merely possible alternative support. Follow
actual dependence as far as its consequences reach, neither farther through
association nor only to the nearest recorded task. The
[research-method chapters](../Research_Method.md#the-complete-connected-account)
develop these relationships and the exploration that can discover them without
requiring a known full proof architecture before work begins.

Choose a check for the actual reliance, consequences, and uncertainty. Resolve an uncertain foundation early when it determines which work is worth doing; otherwise finish a coherent argument before checking the result that will be relied on. Reuse unaffected valid evidence. A useful hostile check attacks an actual possible gap or reconstructs the critical implication. Do not add review rounds, computations, or evidence receipts merely to prove that prior checks occurred.

Preserve the distinction between independent derivation and common-cause repetition. Several workers can repeat the same mistaken premise, proof fragment, software bug, data selection, or source interpretation. Agreement increases warrant only to the degree its actual dependence permits. Conversely, a worker's access to shared definitions does not make every separately derived argument valueless; describe the genuine exposure and independence rather than using an all-or-nothing label.

Computational or certificate-based evidence must preserve its actual encoded statement, coverage, assumptions, arithmetic/error treatment where material, and checking basis. Successful execution proves only what that execution and its trusted checker establish. A tool error, timeout, inaccessible package, or failed Session is not a mathematical defect in the conjecture. Diagnose whether the failure is in reasoning, representation, code, environment, evidence access, or operation before widening its consequence.

## Correct the actual dependency

When an obstacle recurs, distinguish a failed attempt, a false inference
and a proved limitation of a tactic. Preserve the exact reason and which
change might make another attempt worthwhile. Where a Discovery Branch
fits, see `record_branch` usage for `scoped_failures`, `non_exclusions`,
`retained_residue`, `composition_interfaces`, `recombination_interfaces`
and `revival_conditions`. Use the fields that carry actual mathematics.
Keep an emerging question in scientific Context or share it with its
maintainer when you cannot yet state a Branch's target connection.

Identify the exact failed premise or inference, the conclusion it supported, and the downstream uses that depend on it. Preserve unaffected lemmas, useful residue, and valid custody. Correct or supersede the competent scientific owner and communicate the changed meaning to participants still relying on it. A caveat in a new message is insufficient if an active worker or Strategy continues to treat the old claim as established; an unrelated result needs no downgrade.

An Exact Refutation needs an exact witness satisfying the refuted statement's hypotheses or a valid proof of the relevant negation. Failure to construct a witness, repeated no-results, or failure of a method is not such a refutation. Preserve a scoped No-Result honestly, including reusable structure and what remains unexcluded. A materially changed question calls for a successor branch or the actual supported owner transition, not a silent rewrite of the old question's identity.

Learning includes recognizing when an old restriction, source summary, or mechanism is no longer useful. Revise the current useful understanding rather than growing an append-only timeline of every intermediate thought. Retain explanations, failed-route residues, and exact provenance when they can still change future decisions; remove superseded duplication only through the appropriate owner without erasing needed proof or custody. Researchers may identify an instruction or implementation defect and report it; that does not grant source-edit or operational authority.

Before consequential handoff, recognize the strongest combined target-relevant reach actually available, including historical ingredients made applicable by new work. This is ordinary scientific judgment. A materially uncertain complete reach, or a consequential negative judgment that may lose established reach, can warrant a bounded fresh-context review. Nothing here requires a review for every Candidate, negative result, Strategy change, or checkpoint. Preserve both the positive result and the exact unfinished obligation, and continue the work those facts genuinely support.
