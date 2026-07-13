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
| Active campaign | `docs/systems/mathematical_research/Operations/RH_Active_Research_Campaign.md` | constrained_by | current_truth | The packet is the sole current campaign instance and cannot define claims or verdicts. |
| Testing | `docs/systems/mathematical_research/Testing.md`; `systems/mathematical_research/packages/research_core/tests/test_validator.py`; `systems/mathematical_research/packages/research_core/tests/test_campaign_validator.py` | evidence_for | current_truth | Tests exercise valid and adversarial state and campaign mutations. |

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

## Active campaign packet contract

There is exactly one active RH campaign packet, updated in place. Its embedded
`campaign-control` JSON object has `campaign_schema_version: 2` and owns only:

- campaign ID, revision, lifecycle, and wave;
- byte-exact state/protocol baseline and their canonical paths;
- references to the sole gap, target, both obligations, supporting claims, and
  permanent counterexample gates;
- one run-specific discovery context containing an exact branch scope, a
  manual transfer audit, prospective predictions or an explicit no-prediction
  reason, and a complete closeout decision table;
- allowed/prohibited inputs and artifact-only worker scope;
- unique method lanes, lane-specific required/suggestive canonical inputs,
  budgets, stop conditions, and output paths; and
- outcome/evidence vocabularies, cheap gates, review trigger, and card fields.

The active lifecycle is `draft`, `frozen`, `running`, or `synthesis`; every
status remains bound to the declared hashes. Completion is an atomic transition,
not a persistent packet state: create the closeout receipt, apply any audited
state promotion, and replace the packet with the next campaign in one change.
The mathematical `research_state.json` schema remains version 1. The campaign
packet must not contain claim, DAG, proof-status, audit-verdict, canonical
verdict, or RH-chain authority.

Transfer-audit entries use exactly one role: `mandatory_input`,
`mandatory_gate`, `suggestive_only`, `not_applicable_to_branch`, or
`no_inference`. Their references resolve to canonical state, and their basis is
nonempty. Every selected supporting claim and every active counterexample is
classified exactly once. The classification controls campaign context only; it
does not mutate the referenced record.

The branch ID is a stable semantic route identifier: campaigns reuse it only
when their exact mathematical objects and hypotheses match. It is not a
canonical claim, DAG node, or separate branch registry. A claim may be a
mandatory input or gate only when canonical state marks it active, audited as
verified or verified-with-conditions, and usable. Unproved or blocking claims
cannot become derivation inputs through campaign metadata.

`supporting_claim_refs` is the retained field name for claims selected for
transfer review; membership alone does not assert that a claim supports the
current branch. Its transfer role supplies that campaign-relative judgment.

Prospective predictions identify their canonical basis, decisive
discriminator, and confirming, disconfirming, and inconclusive outcomes. Zero
predictions requires an explicit reason, and the reason must be null when a
prediction exists. Each lane assigns a structured test role to a prediction or
uses null when the campaign has none. The closeout table maps all seven existing
outcome IDs to route decisions. A survivor triggers review, an exact partial
result requires an audited composition hook, a structural obstruction triggers
meta-synthesis, a counterexample receives scope classification during serial
synthesis, invalid or circular work is rejected, and duplicate or
target-restating work cannot advance the route. No-result is always
`no_mathematical_inference`.

## Discovery-card contract

Workers write one ignored card at their assigned path. The card binds itself to
the committed frozen packet using its SHA-256 and dispatch commit. Outcome class
and evidence grade are independent. Every atomic result records an exact
statement, domain/hypotheses, derivation or gap, circularity map, the complete
active-counterexample matrix, separate `B0`/`B1` effects, proof boundary,
composition hooks, transfer-audit compliance, prediction result, exact
knowledge delta, smallest next falsifier, reproduction evidence, and proposed
disposition.

The last three fields are worker assertions. They cannot change a transfer
classification, create a canonical claim, supply a proof verdict, or promote
mathematical truth without the ordinary serial synthesis and independent-audit
path.

`no_result_within_budget` has no mathematical content. A
`structural_obstruction` requires a general proof over a mechanism class defined
before testing. `candidate_survives_initial_gates` requires independent review
and is not a proof grade.

## CLI contract

- no args or `usage`: read-only usage handshake, exit zero
- `validate --root <path>`: validate the default state and active campaign
- `--scope all|state|campaign`: choose the validation surface; default `all`
- `--state <path>`: select another state document
- `--campaign <path>`: select another campaign packet
- `--format text|json` and `--json`: stable output formats
- validation failure: nonzero with all deterministic findings

No command writes repo state, accesses the network, or promotes a claim.
