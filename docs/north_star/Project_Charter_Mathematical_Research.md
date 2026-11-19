[Private operational or separate-project material omitted.]

# Mathematical Research Project Charter

## Navigation

- `docs/north_star/INDEX.md` — Routes this charter through the canonical intent index.
- `docs/systems/mathematical_research/INDEX.md` — The system docs implement this research and epistemic boundary.
- `docs/systems/mathematical_research/Status.md`; `systems/mathematical_research/projects/riemann_hypothesis/research_state.json` — Status and tracked state record what has and has not been proved.
- `docs/instructions/practice/verifying_work.md` — The verification standard governs executable verification.
- `docs/north_star/Project_Charter_Vector_Mosaic_Company.md` — Mathematical Research is an internal research system in the Vector Mosaic portfolio.

## Intent

Create a durable environment for serious mathematical research in which every
claim is independently auditable, its dependencies are explicit, failed routes
remain visible and literature hypotheses are pinned. The mathematical reach
of a computation depends on its reduction, error control and independently
checkable results.

[Private operational or separate-project material omitted.]

The first and currently only implemented project is the Riemann Hypothesis.
The system boundary is general enough to host another theorem project, but no
generic proof engine or cross-project abstraction is claimed until a second
real project establishes that need.

## Success definition

- The ultimate outcome is a correct proof or disproof of RH whose exact
  statement, dependencies, derivation, assumptions, and verification package
  can withstand independent reconstruction. No architecture or software gate
  makes that outcome likely or claims it has occurred.
- The system preserves the strongest mathematical reach warranted by the
  evidence in both directions. It may neither promote unsupported mathematics
  nor suppress a complete proof or disproof because of significance, surprise,
  incomplete review preparation, or generalized caution.
- A future researcher can identify the first open dependency without rereading
  assistant-generated working notes.
- Exact statements, hypotheses, verdicts, citations, and downstream usability
  belong to one mathematical authority. A researcher can recover the precise
  version an argument used and determine whether a later correction affects it.
- Counterexamples and route exclusions are permanent gates unless a later
  audited result explicitly supersedes them.
- Exact symbolic checks and numerical diagnostics are reproducible and labeled
  with their actual proof strength.
- Raw prompts, model drafts, virtual environments, and run logs never become
  mathematical authority merely because they are archived.
- One durable Mission can survive replacement of a Codex task or transcript
  through its scientific records and continuing responsibilities. A handoff
  preserves results, qualifications and unfinished questions for the next
  holder, who can revise or abandon the inherited Strategy.

## Non-goals

[Private operational or separate-project material omitted.]

## Epistemic invariants

1. The RH-facing dependency chain stops at the first false or unjustified edge.
2. Independently correct downstream algebra may remain recorded, but only as
   conditional or supporting work.
3. A source-side RH proof may not assume RH, a zeta-zero expansion requiring
   RH, or an equivalent target conclusion.
4. For the canonical xi-derived moments, proving positive semidefiniteness
   of every finite block in either one fixed Hankel ladder suffices for RH.
   A certified negative quadratic form on an actual block would disprove RH.
   Finite positive tests leave the all-order question open. The
   [single-ladder criterion](../systems/mathematical_research/Scientific_Results.md#single-ladder-criterion)
   gives the hypotheses and proof.
5. Literature citations must record exact theorem or proposition locators and
   hypotheses before they are used as proof inputs.
6. Candidate A1 is a high-recall preservation and owner-attention boundary;
   Admission is the high-specificity truth boundary. Proof-readiness defects
   may affect verification but cannot suppress preservation of a structurally
   valid complete-target Candidate.
