[Private operational or separate-project material omitted.]

# Mathematical Research Contracts

## Authority and relationships

| Relation category | Target | Edge | Grounding role | Significance / reason |
|---|---|---|---|---|
| Owning system index | `docs/systems/mathematical_research/INDEX.md` | node_listed_in_index | scope_authority | Routes contract truth through the system entrypoint. |
| Schema | `systems/mathematical_research/contracts/schemas/research_state.schema.json` | evidence_for | current_truth | JSON Schema defines the portable structural contract. |
| Semantic validator | `systems/mathematical_research/packages/research_core/research_core/validator.py` | evidence_for | current_truth | Code enforces cross-record and epistemic invariants. |
| Canonical instance | `systems/mathematical_research/projects/riemann_hypothesis/research_state.json` | constrained_by | current_truth | The RH state is the first contract-conforming instance. |
| Research protocol | `docs/systems/mathematical_research/Operations/Research_Protocol.md` | constrained_by | policy_authority | Protocol defines the human proof-audit rules behind machine gates. |
| Testing | `docs/systems/mathematical_research/Testing.md`; `systems/mathematical_research/packages/research_core/tests/test_validator.py` | evidence_for | current_truth | Tests exercise valid and adversarial state mutations. |

## Canonical state contract

Each project state is one JSON object with:

- project identity and proof status
- declared status vocabularies and prohibited inputs
- canonical mathematical objects
- active proof obligations
- theorem DAG nodes, edges, first gap, and immediate target
- claim records
- counterexample/route-disposition records
- literature and artifact sources
- audit receipts

Stable IDs are globally unique. References use those IDs, not prose labels.
The current schema version and `schema_version` value are `1`.

## Claim contract

Every claim records:

- exact statement and hypotheses
- lifecycle `status`
- `claim_type` (mathematical evidence class)
- `audit_verdict`
- `dag_role`
- `rh_chain_status`
- dependencies and implications
- citation and evidence references
- proof-use restrictions

These dimensions are intentionally independent. For example, an exact identity
can be verified while remaining conditional-only after an earlier RH-facing
gap. `duplicate_downstream_only` means a statement rewrites a desired
conclusion but does not prove it.

## RH canonical objects and target

The canonical RH objects are:

```text
h(x) = xi(1/2 + sqrt(x)) / xi(1/2)
L(x) = h'(x) / h(x)
m_n = (-1)^n [x^n] L(x)
```

The Stieltjes target requires both `obligation.B0` and `obligation.B1`. A
candidate bridge that supplies only one is not a full target bridge.

## CLI contract

- no args or `usage`: read-only usage handshake, exit zero
- `validate --root <path>`: validate the default state
- `--state <path>`: select another state document
- `--format text|json` and `--json`: stable output formats
- validation failure: nonzero with all deterministic findings

No command writes repo state, accesses the network, or promotes a claim.
