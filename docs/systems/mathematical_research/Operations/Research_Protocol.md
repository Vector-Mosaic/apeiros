[Private operational or separate-project material omitted.]

# Mathematical Research Protocol

## Authority and relationships

| Relation category | Target | Edge | Grounding role | Significance / reason |
|---|---|---|---|---|
| Owning operations index | `docs/systems/mathematical_research/Operations/INDEX.md` | node_listed_in_index | scope_authority | Routes this operating doctrine through system operations. |
| Upstream charter | `docs/north_star/Project_Charter_Mathematical_Research.md` | constrained_by | policy_authority | The charter defines the enduring epistemic invariants. |
| Canonical state | `systems/mathematical_research/projects/riemann_hypothesis/research_state.json` | constrained_by | current_truth | State records the protocol's current claim, DAG, and counterexample decisions. |
| Semantic enforcement | `systems/mathematical_research/packages/research_core/research_core/validator.py` | evidence_for | current_truth | The validator hard-gates deterministic parts of this protocol. |
| Current status | `docs/systems/mathematical_research/Status.md` | evidence_for | current_truth | Status names the first gap and sole immediate target. |
| Audit receipt | `docs/systems/mathematical_research/Operations/Receipts/RH_Audit_2026-07-10.md` | evidence_for | process_evidence | The initial audit demonstrates this protocol's required output shape. |

## Read order

For RH work, read:

1. this protocol
2. `Status.md`
3. the canonical `research_state.json`
4. the exact claims, literature, or check files needed for the proposed step
5. the initial audit receipt when provenance or the reboot decision matters

Raw artifact working notes are evidence to inspect, never starting authority.

## Claim admission

Every promoted mathematical claim must include:

- an exact statement, domain, and hypotheses
- dependencies and implications using stable IDs
- a result/evidence class
- an independent audit verdict
- its role in the theorem DAG
- whether it is usable in the RH-facing chain
- citations with exact locators where literature is used
- unresolved conditions and proof-use restrictions

Labels supplied by a model or prior note do not count as an audit.

## Verdicts

- `verified`: derivation and hypotheses are complete for the stated scope
- `verified_with_conditions`: correct only under explicit recorded conditions
- `unproved_gap`: the conclusion or required bridge has not been established
- `false`: a counterexample or derivation failure refutes the statement
- `duplicate_downstream_only`: the statement restates a desired downstream
  conclusion without proving the missing implication
- `not_audited`: no independent verdict is available

## Dependency propagation gate

Stop the RH-facing chain at the first false, duplicate, or unproved dependency.
Later algebra may still be audited independently and preserved as
`conditional_only`, but it must not be reported as a valid path to RH until the
earlier gap is repaired and re-audited.

The current first gap is the edge from the audited theta/Fourier source to the
Stieltjes moment property. The current target must discharge both `B0` and
`B1`; shifted-only routes do not cross the gate.

## Counterexample gate

Before promoting a route:

1. Re-run every applicable elementary counterexample.
2. Search the permanent ledger for the route and its weaker variants.
3. If the route is false, retain the smallest clean counterexample.
4. Do not relabel an obstruction as irrelevant without an audited reason and a
   superseding record.
5. Distinguish a counterexample to a proof method from a counterexample to the
   theorem itself.

## Literature gate

Use primary sources for theorem inputs. Record the work, exact theorem or
proposition number, hypotheses, normalization, and how it maps to canonical
objects. A paraphrase is not sufficient when factors, signs, strictness, or
domains matter.

## Computation gate

Exact symbolic computation can verify a displayed finite identity. Numerical
work can diagnose normalization, values, or bounded matrices. Neither licenses
an infinite or all-order inference unless a separate general proof bridges that
scope and is independently audited.

Every finite/numerical record carries `all_order_exclusion`. Green tests do not
promote claims automatically.

## Prohibited source-side inputs

An RH-facing proof from the theta source may not assume:

- the Riemann Hypothesis
- a zeta-zero expansion whose validity or sign uses RH
- an assertion equivalent to the desired Stieltjes/Hankel conclusion

If a proposed lemma uses any of these, mark the route excluded or conditional;
do not conceal the circularity behind a transform or change of notation.

## Choosing the next target

There is exactly one immediate target. Replace it only after either:

- it is proved and independently audited, advancing the first gap; or
- a clean obstruction shows it cannot work, with a replacement target that
  still addresses the same first unresolved dependency.

Target selection should minimize new unproved machinery, expose a falsifiable
intermediate statement, and state how both Hankel obligations are reached.
