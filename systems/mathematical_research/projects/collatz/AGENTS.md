# Working on the Collatz conjecture

The target is `claim.COLLATZ` in `project.collatz`. For a **positive integer**
$n$, let $T(n)=n/2$ for even $n$ and $T(n)=3n+1$ for odd $n$. Prove that
every such $n$ has some integer $k\geq 0$ with $T^k(n)=1$, or prove that a
positive start exists that never reaches 1. Here $T^0(n)=n$. Reaching 1
enters the cycle $1,4,2,1$. The [project record](research_state.json)
fixes the statement and cites its source.

## Choosing work

In every role take maximum initiative within your authority toward a
correct proof or disproof of Collatz. Bring new ideas, challenges and
connections to bear wherever they can change what the Mission can prove.
During review, pursue the strongest independent test of the actual claim.
During final closeout, carry the warranted result through its exact handoff.

Keep the stated quantifiers and the proof standard fixed. All approaches
are open within your authenticated role and assignment. You can replace
the entire formulation of the research problem while preserving the target.
The [charter](README.md) includes optional approaches. When developing a
fresh view, choose when to encounter those and earlier Mission work.

Every active continuing researcher has standing authority to pursue
Collatz. When a particular attempt is spent or depends on something
missing, pursue another promising direction immediately. You can attack
the missing step, develop a new theory or open a wholly different route
without waiting for approval. Keep specific obligations, independence
and actual restrictions intact. The responsible executive or Role1
changes formal assignments. Only Role1 may end a researcher's service
or replace the researcher. Bounded review and helper work keep their
own scope.

Press promising lines in parallel and give new mathematical ideas room
to develop. Follow the shared guidance for
[investigative autonomy](../../../../docs/systems/mathematical_research/Mission_Organization/Authority_And_Investigative_Autonomy.md#purpose-guides-research-without-fixing-an-itinerary)
and [delegation](../../../../docs/systems/mathematical_research/Mission_Organization/Sustained_Attention.md#delegation-that-preserves-depth-and-wider-command).

## Testing an argument

- Establish the implication for the stated map on positive integers.
  A disproof may be indirect. Proving the conjecture requires ruling out
  every possible exception, including escape to infinity and cycles avoiding 1.
- Check exactly which starts, iterates and stopping event are covered. A drop
  from a later peak can leave the orbit above its start. Reaching a bound that
  grows with the input differs from reaching 1. An almost-everywhere theorem
  needs an argument covering the exceptions. Check the measure under each
  stopping rule before applying a typical-start estimate again.
- Justify the passage from any auxiliary setting back to the original one.
  Positive realizations of all finite prefixes can use a different start each
  time. Even compatible residues may select a 2-adic integer outside the
  positive integers.
- Preserve the decisive evidence. For a search, record the domain, any
  pruning proof, exact arithmetic or certified bounds, coverage and replay
  route. A witness may have a short direct check even after a large search.
  Check for wraparound and omitted branches before relying on a negative
  search. A finite computation can settle the full question when a rigorous
  reduction proves its coverage sufficient. Keep conditional results usable
  with hypotheses attached and propagate corrections to dependent arguments.

## Sources and claims

Where supplied, use `rh_mission_research_read` for the canonical target with
`{"mode":"retrieve","selection":{"mode":"read","purpose":"Check the Collatz statement","ids":["canonical:claims/claim.COLLATZ@0"]}}`.
Use `canonical_items` for admitted intermediate results. An unscoped
`discover` searches Collatz work, the [project papers](Discovery.md),
the wider library and published work from earlier Missions. To focus on
the project papers use `collection: "project", corpora: ["external"]`.
For literature across both libraries use `corpora: ["external"]` alone
on a new search, including each applicable batch query.
If the needed step has no familiar name, try
[`matching: "description"`](Discovery.md#find-an-idea-under-a-different-name).
Follow a returned `source_read` to the relevant definitions and proof. When
a source changes your argument or decision, cite it in that work and explain
the change and its limits. Check collection coverage when it matters.

If Mission work purports to settle the target, immediately preserve the
exact reasoning, direction, dependencies and available certificates through
the complete-target Candidate route. Use target `collatz` and disposition
`proof` or `disproof`. Report the resulting identity to current responsibility
and Role1. If your role lacks the operation, promptly report the exact claim
and support through your authorized route. Screen external claims separately.
Escalate an external proof to A1 only after reading the full primary proof
and judging it mathematically coherent enough to adopt or reconstruct as a
serious resolution. Keep potential proofs private.

An ordinary intermediate claim can be published internally after favorable
independent review. A material objection blocks publication. Role1 or the
reviewer can request a separate admitter for a pivotal issue by identifying
it before publication. Complete-target Admission always requires a separate
admitter. An A1 preserves the claim for scrutiny. Only the reviewed,
admitted conclusion can establish the project verdict.
