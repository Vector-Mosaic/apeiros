[Private operational or separate-project material omitted.]

# Mathematical Research Project Charter

## Authority and relationships

| Relation category | Target | Edge | Grounding role | Significance / reason |
|---|---|---|---|---|
| Owning north-star index | `docs/north_star/INDEX.md` | node_listed_in_index | scope_authority | Routes this charter through the canonical intent index. |
| Downstream system | `docs/systems/mathematical_research/INDEX.md` | constrains | scope_authority | The system docs implement this research and epistemic boundary. |
| Current proof / status surface | `docs/systems/mathematical_research/Status.md`; `systems/mathematical_research/projects/riemann_hypothesis/research_state.json` | evidence_for | current_truth | Status and tracked state record what has and has not been proved. |
| Related standards | `docs/instructions/repo_organization/design_to_execution_standard_v1.md`; `docs/instructions/repo_organization/testing_verification_standard_v1.md` | constrained_by | policy_authority | Repo standards control durable proof work and executable verification. |
| Portfolio charter | `docs/north_star/Project_Charter_Vector_Mosaic_Company.md` | fits_into | scope_authority | Mathematical Research is an internal research system in the Vector Mosaic portfolio. |

## Intent

Create a durable environment for serious mathematical research in which every
claim is independently auditable, its dependencies are explicit, failed routes
remain visible, literature hypotheses are pinned, and computation cannot be
mistaken for proof.

The first and currently only implemented project is the Riemann Hypothesis.
The system boundary is general enough to host another theorem project, but no
generic proof engine or cross-project abstraction is claimed until a second
real project establishes that need.

## Success definition

- A future researcher can identify the first open dependency without rereading
  assistant-generated working notes.
- Exact statements, hypotheses, verdicts, citations, and downstream usability
  are kept together in one validated state document.
- Counterexamples and route exclusions are permanent gates unless a later
  audited result explicitly supersedes them.
- Exact symbolic checks and numerical diagnostics are reproducible and labeled
  with their actual proof strength.
- Raw prompts, model drafts, virtual environments, and run logs never become
  mathematical authority merely because they are archived.

## Non-goals

- Claiming a theorem from finite moments, bounded-degree tests, floating-point
  evidence, model agreement, or a green verification target.
- Reusing PatchProof's code-patch semantics or Vulnerability Remediation's
  dependency-security proof harness.
- Owning public answer synthesis, repo retrieval, or Protocol Runner execution.
- Treating the system as an automated theorem prover.

## Epistemic invariants

1. The RH-facing dependency chain stops at the first false or unjustified edge.
2. Independently correct downstream algebra may remain recorded, but only as
   conditional or supporting work.
3. A source-side RH proof may not assume RH, a zeta-zero expansion requiring
   RH, or an equivalent target conclusion.
4. Both unshifted and shifted Hankel obligations must be discharged; proving
   only the shifted ladder is not enough.
5. Literature citations must record exact theorem or proposition locators and
   hypotheses before they are used as proof inputs.
