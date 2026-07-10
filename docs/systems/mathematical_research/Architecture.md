[Private operational or separate-project material omitted.]

# Mathematical Research Architecture

## Authority and relationships

| Relation category | Target | Edge | Grounding role | Significance / reason |
|---|---|---|---|---|
| Owning system index | `docs/systems/mathematical_research/INDEX.md` | node_listed_in_index | scope_authority | Routes readers to the canonical system docs and implementation. |
| Upstream intent | `docs/north_star/Project_Charter_Mathematical_Research.md` | constrained_by | scope_authority | The charter sets purpose, non-goals, and epistemic invariants. |
| Current implementation | `systems/mathematical_research/system.manifest.json`; `systems/mathematical_research/projects/riemann_hypothesis/research_state.json`; `systems/mathematical_research/packages/research_core/` | evidence_for | current_truth | Tracked manifests, state, and code establish what exists now. |
| Current status / behavior | `docs/systems/mathematical_research/Status.md`; `docs/systems/mathematical_research/Behavior.md` | evidence_for | current_truth | Status and behavior distinguish current implementation from target design. |
| Contracts / data | `docs/systems/mathematical_research/Contracts.md`; `docs/systems/mathematical_research/Data.md`; `systems/mathematical_research/contracts/schemas/research_state.schema.json` | constrained_by | current_truth | Contracts and schema constrain the state plane. |
| Verification | `docs/systems/mathematical_research/Testing.md`; `systems/mathematical_research/verification.manifest.json` | evidence_for | current_truth | Verification targets test structural and epistemic invariants. |

## Purpose and scope

The system makes theorem research durable without confusing recorded work with
proved mathematics. Its architecture separates authority, structured state,
validation, reproducible diagnostics, and disposable provenance artifacts.

## Target architecture

1. **Intent and doctrine plane** - the charter, architecture, and research
   protocol define ownership and epistemic rules.
2. **Canonical state plane** - one versioned project document contains stable
   IDs for definitions, obligations, DAG nodes/edges, claims,
   counterexamples, sources, and audit receipts.
3. **Validation plane** - a standard-library package checks shape,
   cross-references, sole-gap/target invariants, prohibited proof inputs, and
   proof-strength restrictions.
4. **Diagnostic plane** - pinned exact symbolic and high-precision numerical
   checks reproduce bounded calculations. They cannot update claim verdicts.
5. **Artifact plane** - raw bundles, model drafts, environments, logs, and
   generated output stay under ignored artifact roots and are referenced by
   cryptographic hashes only.

The state document is transactional: related changes to a claim, dependency,
source, or counterexample land together and are validated together. Long-form
docs explain system-wide current truth; they do not duplicate every claim.

## Boundary decisions

- The system slug is general because the durable job is mathematical research,
  but only `riemann_hypothesis` is implemented.
- No generic proof engine, automated prover, or cross-project framework is
  claimed. Reusable code is limited to state validation.
- Existing `local_proof` packages remain code/security proof harnesses and are
  not wrapped or shared.
- Repo Reader or Protocol Runner may later consume or execute bounded work, but
  they do not own statements, verdicts, or proof propagation.

## Invariants

- Exactly one first dependency gap and one immediate target are active per
  research state.
- Blocking verdicts cannot be marked usable in the RH-facing chain.
- Both `B0` and `B1` remain active obligations until a general proof is audited.
- Finite certificates and numerical observations require an explicit
  all-order exclusion.
- Candidate bridges must state how they reach the Stieltjes target, directly or
  through both Hankel obligations.
- Source hashes and all semantic references are deterministic and validated.
- Network access is never required to validate canonical local state.

## Current implementation delta

As of 2026-07-10, all five planes have an initial tracked implementation for
the RH project. The remaining architecture delta is mathematical, not software:
no proof object discharges the first dependency gap, and the system has not yet
been exercised by a second theorem project.
