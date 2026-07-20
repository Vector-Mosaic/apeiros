[Private operational or separate-project material omitted.]

# Mathematical Research Behavior

## Authority and relationships

| Relation category | Target | Edge | Grounding role | Significance / reason |
|---|---|---|---|---|
| Owning system index | `docs/systems/mathematical_research/INDEX.md` | node_listed_in_index | scope_authority | Routes current behavior through the canonical system docs. |
| Machine state | `systems/mathematical_research/projects/riemann_hypothesis/research_state.json` | constrained_by | current_truth | The state document is the input consumed by current validation behavior. |
| Campaign slot | `docs/systems/mathematical_research/Operations/RH_Active_Research_Campaign.md` | constrained_by | current_truth | The stable slot controls one current native campaign or records explicitly that no campaign is active, without owning proof state. |
| CLI implementation | `scripts/tools/validate_mathematical_research.py`; `systems/mathematical_research/packages/research_core/research_core/validator.py`; `systems/mathematical_research/packages/research_core/research_core/campaign_validator.py`; `systems/mathematical_research/packages/research_core/research_core/campaign_discovery_validator.py` | evidence_for | current_truth | The wrapper and package implement the observable state and campaign validation behavior; the historically named helper now validates research context and construction posture as an internal split of the same validator mechanism. |
| Contracts | `docs/systems/mathematical_research/Contracts.md`; `systems/mathematical_research/contracts/schemas/research_state.schema.json` | constrained_by | current_truth | Contracts define accepted state and result semantics. |
| Testing | `docs/systems/mathematical_research/Testing.md`; `systems/mathematical_research/verification.manifest.json` | evidence_for | current_truth | Tests and targets prove the described read-only behavior. |

## Current interfaces

The stable entrypoint is:

```text
python scripts/tools/validate_mathematical_research.py
python scripts/tools/validate_mathematical_research.py usage --format json
python scripts/tools/validate_mathematical_research.py validate --root .
```

No arguments and `usage` return a zero-risk usage contract. By default,
`validate` loads the RH research-state JSON document and the stable campaign
slot, then returns text or a standard JSON result envelope. `--scope
state|campaign|all`, `--state`, and `--campaign` support targeted review without
creating another validation entrypoint.

## Validation behavior

The validator checks:

- required top-level state families and globally unique IDs
- status vocabulary and reference integrity
- exactly one first dependency-gap edge and one active immediate target
- active, unproved `B0` and `B1` obligations
- prohibited source-side proof inputs
- all-order exclusions for finite/numerical evidence
- candidate-bridge implications and blocked dependency propagation
- SHA-256 syntax and audit receipt references
- Research State v2 proof-carrying false verdicts, scoped counterexample gates,
  paused-record revival triggers, and structured campaign closeout dispositions
- active-campaign target/gap/obligation reference agreement
- frozen state/protocol hashes and lifecycle fields
- artifact-only worker paths, unique lane routing, and serial promotion authority
- fixed outcome/evidence vocabularies, no-inference search failure, and survivor review gates
- Campaign Contract v4 active-or-idle union, with exact idle-field exclusion
- active-campaign research posture/context shape and stable semantic branch identity
- construction-program composition, verified anchors, audit basis, finite
  topological lemma ladder, and unique current milestone
- exact one-time transfer coverage for selected claims and every active
  counterexample, with nonempty manual bases
- role-compatible lane inputs and structured prediction assignments
- prediction/no-prediction XOR, canonical prediction dependencies, distinct
  outcome branches, and the fixed neutral inconclusive result
- the complete closeout table and nested prohibition on proof-state authority
- route dispositions that keep pause/no-result/invalid work non-refuting and
  require exact proof scope before exclusion

Failures are accumulated so one run exposes the full deterministic defect set.
The tool performs no network access and writes no file.

## Campaign behavior

The coordinator updates the single slot only between waves, validates and
commits it, then freezes one revision before dispatch. Before that freeze, the
coordinator manually audits how each selected claim and every active
counterexample applies to the exact branch, declares discovery or construction
posture, and either states a prospective prediction with three outcomes or
records why no honest prediction exists.
Native workers receive one lane ID, record the dispatch commit and packet
SHA-256, consume only role-compatible canonical inputs, and write one discovery
card under the lane's ignored artifact path. They do not edit state, docs,
receipts, commits, transfer roles, or verdicts.

After discovery, the coordinator applies cheap gates serially. A concrete
survivor is frozen in a new revision for blind rederivation, analytic-legality,
both-channel, and falsification review. Synthesis may recommend a promotion but
cannot mutate canonical truth without a separate independent audit.
Campaign completion creates a tracked closeout receipt with explicit scoped
continue, pause, exclude, or supersede decisions and atomically replaces the
active variant with either one exact successor campaign or the idle variant;
there is no persistent `complete` packet status. Idle authorizes no lanes or
dispatch and requires a nonempty reason and activation rule. It is not itself a
campaign, branch disposition, or mathematical inference.
Neither validation success nor a worker's transfer, prediction, or knowledge
delta field mutates canonical truth.

## Research-check behavior

The full verification target can run pinned exact symbolic and numerical RH
checks. Exact checks establish only their displayed finite identities.
Numerical checks print their approximation regime and disclaim all-order or RH
conclusions. Neither route mutates canonical state.

## Failure and recovery

- Invalid JSON, missing state, unresolved references, or violated epistemic
  gates return nonzero.
- Missing campaign control, baseline hash drift, incomplete transfer coverage,
  prediction/closeout incoherence, lane path escape, or campaign contract drift
  returns nonzero before worker dispatch.
- Missing SymPy, mpmath, NumPy, or python-flint affects only the optional full
  research target; install the pinned requirements in an ignored environment.
- A failing research calculation must be investigated and audited before any
  state verdict is changed.
