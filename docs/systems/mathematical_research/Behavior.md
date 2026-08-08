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
  counterexample, with nonempty manual bases
- role-compatible lane inputs and structured prediction assignments
- prediction/no-prediction XOR, canonical prediction dependencies, distinct
  outcome branches, and the fixed neutral inconclusive result
- the complete closeout table and nested prohibition on proof-state authority
- route dispositions that keep pause/no-result/invalid work non-refuting and
  require exact proof scope before exclusion

Failures are accumulated so one run exposes the full deterministic defect set.
The tool performs no network access and writes no file.

## Read-only reference-model qualification behavior

The existing `research_core` package now also implements the Gate A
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
non-inferences. Session authorization is a closed Gate A vocabulary with no
write authority and with every canonical-write, mathematical-admission,
campaign-dispatch, provider-mutation, and public-proof action prohibited.

Context rendering resolves only human-authored typed inclusions, omissions, and
restrictions. It renders deterministic `minimal`, `theta_route`, and
`complete_applicable` packets, fails on stale authority or revision vectors and
over-budget content, and never selects relevance, infers applicability, or
silently truncates. Historical replay verifies six byte-bound cases and the
complete five-pointer Campaign 015 admission delta. Every operation is
read-only and reports `mathematical_effect = none`.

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
Pilot Gate, Orchestration Cutover Gate, canonical admission, and mathematical
promotion remain separately unauthorized.

## Inactive Research Workspace behavior

`research_core` now contains the package-only implementation for Research
Workspace Cards 1-10. A caller must supply a disposable state root explicitly;
the package does not select or open a live project root. Path validation rejects
Git worktrees, synchronized or network-like locations, `artifacts/**`, path
escape, symlink, and reparse-point attacks.

[Private operational or separate-project material omitted.]

Backup and recovery bind the database, CAS closure, canonical authority vector,
schema and migration history, and external reconciliation state. Side-by-side
restore is verified read-only and never auto-resumes a Mission. On Windows the
read-only boundary uses a narrowly scoped current-principal `whoami`/`icacls`
write denial, verifies the denial, and removes only its task-owned ACL during
cleanup or an explicitly authorized takeover.

[Private operational or separate-project material omitted.]

The integrated three-repetition disposable-root scenario and focused fault,
security, recovery, and non-mutation tests are registered under
`WORKSPACE-INACTIVE`. Cards 1-10 are
[qualified only at the inactive disposable-root scope](Operations/Receipts/Research_Workspace_Cards_1_10_Qualification_2026-08-05.md)
and exact pushed commit `0000000000000000000000000000000000000000`.
That Cards 1-10 qualification did not authorize live Card 11 or later
activation behavior.

The separate pre-Card-11 inactive slice P11-A through P11-G adds Mission-v3
progressive Strategy/ready-unit and topology contracts, typed immutable
resolution requirements with derived backpressure, and one pinned
research-control projection shared by Session creation, inactive Attempt,
operator presentation, and recovery. It also adds literal-only collision
merging, metadata-only qualification custody/case barriers, and Evidence-first
purported-complete-route intake composed with the existing task-only A1
alert/hold. Mission v2 remains readable; the Cards 1-10 target and receipt do
not change. `WORKSPACE-PRE-CARD11-INACTIVE` exercises only disposable roots and
cannot reveal a restricted master, run a benchmark, dispatch, or authorize
Card 11. P11-A through P11-G are
[qualified inactive at exact commit `0000000000000000000000000000000000000000`](Operations/Receipts/Research_Workspace_Pre_Card_11_Inactive_Qualification_2026-08-06.md).
That separate qualification does not extend Cards 1-10 and establishes no live
workspace, Mission or Strategy coordination, provider action, dispatch,
Attempt adapter, Campaign or canonical mutation, semantic Admission, benchmark
result, authenticated external custody, public delivery, publication, proof,
or mathematical effect. That P11 qualification did not authorize Card 11 live
effect or Cards 12 through 16; `B0`, `B1`,
`T-001`, the source-to-Stieltjes bridge, and RH remain open, and no RH-facing
theorem-DAG edge moved.

The Card 11 implementation includes the disposable-root path and a distinct
C11-H path for the deterministic local `pre_cutover_observer` root.
Schema migration 0004, exact OS-principal and
Workstation approval bindings, one-use activation permit/grant/capability
chains, the generalized parent-scope kernel lease, and store-enforced command
families bound the deterministic root. One bounded writer epoch may persist
only the exact eight-row Campaign observation
and administrative closure, derive a Campaign-owned zero-Mission projection,
quiesce, create and verify a bound backup and side-by-side read-only restore,
and seal two agreeing fresh-process snapshots into a terminal closeout.

[Private operational or separate-project material omitted.]

C11-H uses two distinct immutable Mathematical Research references under its
operation control directory: `preauthorization-reference.json` is written
before any root effect and embeds the exact parent and plan; the later
`authorization-reference.json` binds the consumed Workstation capability and
Math permit. The independent closeout verifier reopens both references, the
exact Git/canonical/Research-Protocol source, released operation lease,
workspace, backup, read-only restore, readback, and terminal closeout. Missing,
tampered, partially deleted, or mutually inconsistent evidence remains retained
and blocked. The local authenticated evidence chain does not by itself detect a
privileged coherent rollback of the entire authenticated artifact set to an
earlier mutually valid state; preventing that requires an external monotonic
witness and is not claimed by C11-H.

## Card 13 nonsecret qualification behavior

C13-A through C13-F are implemented as proof-neutral package composition in a
dedicated caller-owned disposable/nonsecret workspace. The Card-13 contract
owner freezes one exact configuration and manifest, validates version-two
Session intent and Attempt-result envelopes, and validates custody and
terminal-receipt shape without authenticating a signature. The canonical
WorkspaceStore-backed lifecycle separates the incumbent Campaign premise from
a bounded shadow-qualification epoch, binds one front-loaded authorization and
restrictive descendants to the frozen arm set, and replays exact persisted
transitions without creating Mission coordination.

The qualification coordinator accepts only the complete preregistered
`mission_support` arm set. It preserves preselection, output, post-disposition,
and case-barrier order as canonical qualification Evidence: three revisions for
each of 16 arms plus one revision for each of eight case barriers, for 56 unique
Evidence references. It admits unknown or late results only at their declared
evidence strength and returns separate categorical findings without a scalar
score or successor selection. The Mathematical Research Attempt bridge binds
each arm to its exact intent, source, configuration, manifest, packet bytes,
runtime directory, provider fence, and Workstation-owned Attempt identity. The
Workstation adapter owns launch, journal, source verification, terminal artifact
sealing, readback, and rehash verification. The bridge accepts
`QualificationScope.NONSECRET` only and rejects restricted scope before
dispatch because the current provider boundary is not qualified to hard-enforce
the restricted contract.

Pause, stop, narrow, and revoke first persist the zero-launch lifecycle head and
existing class-D diagnostic through the OPERATOR owner before a provider effect.
Nonclear reconciliation persists the existing A2 alert and hold. Restart
restores the exact lifecycle head, adopts exact replay, resolves A2 only from a
clear fence-bound reconciliation, and never repeats a provider effect after a
durable resolution. Paired same-revision research-control and operator-control
snapshots render task-only Now plus Attention; class D remains diagnostic-only,
an unresolved A2 is urgent, and a resolved A2 disappears. Explicit failback
creates a new Campaign epoch and remains zero-launch.

The C13-F harness builds the exact eight-case matrix--one public/synthetic
historical and one synthetic prompt-withheld analogue in each of four decision
classes--and two frozen Context arms per case. All 16 Attempts dispatch before
semantic exposure; each terminal Attempt seals one output card and one worker-
evidence artifact; and deterministic arm seals and case barriers close. The
ordinary test harness uses a fake source verifier, fake provider, and fake
custody verifier. Its historical, mandatory-capability, and operational
findings remain inconclusive, so its receipt has status `inconclusive` and
decision `remain_inconclusive_same_scale`; fake custody remains explicitly
unauthenticated.

The `WORKSPACE-CARD13-NONSECRET` target adds a fail-before-launch preflight
requiring a clean repository whose HEAD, local `origin/building`, and remote
`refs/heads/building` are one commit, then uses Git-tree source verification for
all 16 Attempts. It passed at exact pushed source
`0000000000000000000000000000000000000000` while deliberately keeping the fake
provider and unauthenticated fake custody. The
[accepted receipt](Operations/Receipts/Research_Workspace_Card13_Nonsecret_Qualification_2026-08-08.md)
binds its `software_qualified_restricted_blocked` terminal only to that
proof-neutral exact-source software composition. Neither harness creates a
restricted master, authenticated custody, blinded-capability claim, live
Mission, Strategy change, Campaign mutation, canonical write, public effect,
or mathematical inference.

## Campaign behavior

The coordinator updates the single slot only between waves, validates and
commits it, then freezes one revision before dispatch. Before that freeze, the
coordinator manually audits how each selected claim and every active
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
