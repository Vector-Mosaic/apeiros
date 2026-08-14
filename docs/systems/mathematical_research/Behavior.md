[Private operational or separate-project material omitted.]

# Mathematical Research Behavior

## Navigation

- `docs/systems/mathematical_research/INDEX.md` — Routes current behavior through the canonical system docs.
- `systems/mathematical_research/projects/riemann_hypothesis/research_state.json` — The state document is the input consumed by current validation behavior.
- `docs/systems/mathematical_research/Operations/RH_Active_Research_Campaign.md` — The stable slot controls one current native campaign or records explicitly that no campaign is active, without owning proof state.
- `scripts/tools/validate_mathematical_research.py`; `systems/mathematical_research/packages/research_core/research_core/validator.py`; `systems/mathematical_research/packages/research_core/research_core/campaign_validator.py`; `systems/mathematical_research/packages/research_core/research_core/campaign_discovery_validator.py` — The wrapper and package implement the observable state and campaign validation behavior; the historically named helper now validates research context and construction posture as an internal split of the same validator mechanism.
- `docs/systems/mathematical_research/Contracts.md`; `systems/mathematical_research/contracts/schemas/research_state.schema.json` — Contracts define accepted state and result semantics.
- `docs/systems/mathematical_research/Testing.md`; `systems/mathematical_research/verification.manifest.json` — Tests and targets prove the described read-only behavior.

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
  counterexample, with nonempty explicit bases
- role-compatible lane inputs and structured prediction assignments
- prediction/no-prediction XOR, canonical prediction dependencies, distinct
  outcome branches, and the fixed neutral inconclusive result
- the complete closeout table and nested prohibition on proof-state authority
- route dispositions that keep pause/no-result/invalid work non-refuting and
  require exact proof scope before exclusion

Failures are accumulated so one run exposes the full deterministic defect set.
The tool performs no network access and writes no file.

## Read-only reference-model qualification behavior

The existing `research_core` package now also implements the Read-Only
Reference-Model Gate A
qualification slice defined by `Reference_Model_Qualification.md`. Package APIs
strictly capture the one authorized canonical state and Campaign/protocol
buffers, recursively freeze them, bind all derived output to a complete
authority vector, and reread live inputs before returning current views.

Pure projections produce the eight accepted plane-separated views, including a
complete 557-row preservation ledger. The refutation view copies exact scopes
and non-exclusions and reports unknown applicability where no admitted relation
exists. A complete synthetic workbench can carry branch, strategy, context,
session, and candidate-local proof mathematics, including a purported RH
conclusion, while enforcing `canonical_effect = none` and
`admission_state = not_admitted`.

Only an initial revision-one, empty-history synthetic fixture may be bound
directly. Every later workbench snapshot must be produced by, and is
revalidated by replaying, its exact pure record transition or literal-duplicate
merge chain. Candidate-local references cannot cross candidate ownership, the
combined candidate graph must remain acyclic, and an `eligible` construction
record requires an independent reviewer, evidence references, and explicit
non-inferences. Session authorization is a closed Read-Only Reference-Model
Gate A vocabulary with no
write authority and with every canonical-write, mathematical-admission,
campaign-dispatch, provider-mutation, and public-proof action prohibited.

Context rendering resolves only manifest-authored typed inclusions, omissions, and
restrictions. It renders deterministic `minimal`, `theta_route`, and
`complete_applicable` packets, fails on stale authority or revision vectors and
over-budget content, and never selects relevance, infers applicability, or
silently truncates. Historical replay verifies six byte-bound cases and the
complete five-pointer Campaign 015 admission delta. Every operation is
read-only and reports `mathematical_effect = none`.

That renderer and its exact partition are current reference-model behavior for
frozen packets; they are not the accepted ordinary native executive Context
path. The target native route uses role-optimal active views and lossless
retrieval without requiring every available item to be classified.

`complete_applicable` is complete only for an explicitly attested bounded
materiality universe. Every member is classified exactly once as included or
intentionally omitted, and every target-strength guard must belong to that
universe. A non-context transition explicitly revokes approved contexts while
preserving their historical authority bindings. Only a separate authored
context revision can regenerate and approve a current binding. Literal
workbench duplicates may merge through an exact same-kind alias operation;
nontrivial equivalence is never inferred. Future authored context resolution
follows the surviving exact alias, while already-issued contexts retain their
historical binding and cannot silently regenerate. Projection consumers also
re-extract and revalidate the captured Campaign control against its exact
Campaign, protocol, and canonical-state buffers before deriving a view.

This behavior has no public CLI and creates no live workbench. The historical
Migration Gate B is now named the Workbench Activation Gate; it, the Admission
Pilot Gate, exclusive coordination cutover, canonical admission, and
mathematical promotion remain separately unauthorized. Exclusive coordination
cutover is an owner-authorized action after the Noncanonical Research
Activation Gate passes, not another activation gate.

## Research Workspace behavior

The current workspace foundation is non-authoritative. It preserves immutable
Mission-related identities, one SQLite writer, project commits, compare-and-
swap heads, append-only transition records, Evidence staging and
content-addressed closure, resource accounting, typed controls, recovery,
backup, restore, and compatibility projections. A caller-selected disposable
root cannot become a live root by implication.

Path validation rejects Git worktrees, synchronized or network-like locations,
`artifacts/**`, path escape, symlinks, and reparse points. Evidence is
available only after committed metadata and closure plus a store-issued
verified-read handle. Direct CAS reads, caller-created handles, changed
authorization replay, or missing, corrupt, deleted, or quarantined blobs fail
closed.

[Private operational or separate-project material omitted.]

The replacement route uses Mission schema v6. An effective Mission has
`coordination_mode = bounded_autonomous_control`, a stable
`authority_source_ref`, and one of `owner_root`, `system_root`,
`owner_expansion`, `system_expansion`, or
`restrictive_descendant`. Owner-root or system-root authority establishes or
expands the cost/effects envelope. A restrictive descendant may narrow but
cannot restore rights. Autonomous Strategy may make ordinary mathematical
decisions inside the effective envelope.

The generic Session-to-Attempt route is being integrated through versioned
`research_session_execution_intent` and
`research_attempt_result_envelope` contracts, the Mathematical
Research `mission_attempt_runtime`, and Workstation Control's existing
Research Attempt owner. Mathematical Research binds semantic intent and
settles Evidence; Workstation Control persists the Attempt before provider
effect and owns source, provider, tool, network, resource, journal, cancellation,
result sealing, recovery, and reconciliation behavior.

Unknown, late, mismatched, or unverifiable output remains Evidence at most. It
cannot settle a Session, clear a hold, cause automatic retry, or enter
Admission as accepted output. A retry requires a new Attempt identity linked to
the same byte-identical Session; a changed semantic assignment requires a new
Session.

The experimental preactivation source now exposes one Mathematical
Research-owned operation contract through a thin six-operation semantic
console. It provides an organized Mission panorama, role-optimal lossless
retrieval, consequential Context judgments, automatic preservation of explicit
native assignment/output material before interpretation, append-only scoped
interpretation, current-head causal correction, property-local call/Goal/
Mission/qualification consequences, and fresh-successor disposition of a
failed epoch's committed or captured interval. Owner facts and direct mutation
remain behind the Host bridge; direct CLI mutation is preview-only.

This source behavior is covered by the focused provider-free Gate-A source
target only; it is not a full Mathematical Research `SYS-CI` qualification.
Gate-A activation artifacts v1 through v8 and the previously installed bundle
are immutable non-replay evidence. No fresh redesigned bundle or protected
preflight exists, and no provider-backed Goal, real RH Mission, role-separated
Admission, canonical mutation, or public effect is active.

## Campaign behavior

The coordinator updates the single slot only between waves, validates and
commits it, then freezes one revision before dispatch. Before that freeze, the
coordinator explicitly audits how each selected claim and every active
counterexample applies to the exact branch, declares discovery or construction
posture, and either states a prospective prediction with three outcomes or
records why no honest prediction exists. A discovery revision may freeze a
candidate-formation acceptance contract before one theorem candidate survives.
That contract fixes the common objects, source requirements, both-channel
composition obligations, smallest falsifiers, finite budget, and transition
rules shared by every lane.

The default candidate-formation portfolio covers four functions: two
materially distinct source-construction attacks, one analytic-legality and
both-channel composition audit, and one adversarial falsification attack. These
are evidence roles, not permanent mathematical methods or a fixed lane quota.
Lane methods and count may change only in a successor revision after serial
synthesis; no worker may change its assignment during a frozen wave.

Native workers receive one lane ID, record the dispatch commit and packet
SHA-256, consume only role-compatible canonical inputs, and write one discovery
card under the lane's ignored artifact path. They do not edit state, docs,
receipts, commits, transfer roles, or verdicts.

After discovery, the coordinator applies cheap gates serially. A concrete
survivor is frozen in a new revision for blind rederivation, analytic-legality,
both-channel, and falsification review. Synthesis may recommend a promotion but
cannot mutate canonical truth without a separate independent audit.

At a wave boundary, serial synthesis applies the frozen transition table:

- retain a lane only for a surviving candidate, an exact partial result with an
  audited composition hook, or continuation of the same frozen method against
  a concrete unresolved discriminator within its accepted scope and budget;
- replace or add a lane only when a new source input, representation,
  composition hook, or falsifier supplies a non-overlap boundary, smallest
  discriminator, and finite budget. Every materially distinct attack uses this
  gate rather than being relabeled as retention;
- merge or stop duplicate, target-restating, or circular work;
- narrow only the exact audited mechanism after a counterexample or structural
  obstruction; and
- treat `no_result_within_budget` as neutral. Another wave then requires a
  materially distinct opportunity, not more budget for the unchanged search.

Within an accepted campaign envelope, the coordinator may validate, freeze,
dispatch, collect, gate, synthesize, and form an eligible successor wave
without requesting approval at each mechanical boundary. The envelope fixes a
maximum wave count and cumulative compute, elapsed-time, and cost ceilings;
successor revisions consume rather than reset those ceilings. It stops for an
independently reviewed promotion candidate, a scoped obstruction that changes
the possibility space, the absence of a qualifying successor, exhaustion of
the cumulative envelope, or an authority or accepted-meaning conflict.

[Private operational or separate-project material omitted.]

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

The Workstation Control executor runs the profile-defined `SYS-CI`, numerical
diagnostics, direct exact suite, and `SYS-FULL` serially on one exact pushed
commit. The Mathematical Research profile
requires the normalized direct-exact and `SYS-FULL` exact streams to match,
records bounded resource telemetry, and rejects any tracked or proof-state
write. Workstation Control owns the operational attempt; Mathematical Research
owns only the aggregate qualification meaning. A green remote receipt changes
no proof verdict or theorem-DAG edge.

Routine remote research verification uses a separate immutable profile and
exactly one of four selectors: `rh_sys_ci`, `rh_numerical_diagnostics`,
`rh_direct_exact`, or `rh_sys_full`. Workstation Control still owns execution
and collection. Mathematical Research's read-only interpreter accepts only the
canonical collected receipt plus collection attestation:

```text
python scripts/tools/rh_remote_research_verification.py validate --attempt-id <rca-id> --format json
```

It exits `0` for valid `passed` evidence, `1` for coherent failed-run evidence,
and `2` for invalid evidence. Every outcome reports
`mathematical_effect=none`. The installed worker transport may use terminal
value `qualified`, but v2 semantic success remains `passed` and never enters
the qualification-set path. An explicit `run_number` creates a deliberate new
identity; no failed attempt is silently retried.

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
