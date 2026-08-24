[Private operational or separate-project material omitted.]

# Mathematical Research Behavior

## Navigation

- `docs/systems/mathematical_research/INDEX.md` — Routes current behavior through the canonical system docs.
- `systems/mathematical_research/projects/riemann_hypothesis/research_state.json` — The state document is the input consumed by current validation behavior.
- `docs/systems/mathematical_research/Operations/RH_Active_Research_Campaign.md` — The stable slot controls one current native campaign or records explicitly that no campaign is active, without owning proof state.
- `scripts/tools/validate_mathematical_research.py`; `systems/mathematical_research/packages/research_core/research_core/validator.py`; `systems/mathematical_research/packages/research_core/research_core/campaign_validator.py`; `systems/mathematical_research/packages/research_core/research_core/campaign_discovery_validator.py` — The wrapper and package implement the observable state and campaign validation behavior; the historically named helper now validates research context and construction posture as an internal split of the same validator mechanism.
- `docs/systems/mathematical_research/Contracts.md`; `systems/mathematical_research/contracts/schemas/research_state.schema.json` — Contracts define accepted state and result semantics.
- `docs/systems/mathematical_research/Testing.md`; `systems/mathematical_research/verification.manifest.json` — Tests and targets prove the described read-only behavior.

- [Local stdio MCP ADR](../../adr/20260810_mathematical_research_local_stdio_mcp.md)
  owns the accepted first-slice curation and trust-boundary rationale.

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

## Interface Readiness current behavior

Mathematical Research has exactly four admitted application interfaces in its
current `report_only` Interface Readiness profile:

- `if.mathematical_research.state_validator_cli` projects
  `cap.mathematical_research.canonical_state_validation` through
  `scripts/tools/validate_mathematical_research.py`;
- `if.mathematical_research.rh_remote_qualification_cli` projects
  `cap.mathematical_research.remote_qualification_interpretation` through
  `scripts/tools/rh_remote_qualification.py`;
- `if.mathematical_research.rh_remote_research_verification_cli` projects
  `cap.mathematical_research.remote_research_verification` through
  `scripts/tools/rh_remote_research_verification.py`; and
- `if.mathematical_research.local_operator_mcp` projects the curated
  authority-validation and remote-attempt-validation workflows through
  `systems/mathematical_research/services/mathematical-research-mcp/` on
  contract line `math.mcp.local_operator`.

The three CLI interfaces are active, experimental Tool Handshake v1 contract
lines. Their code-first usage projections and corresponding native-clean tool-
catalog entries describe the existing wrappers; enrollment creates no second
handler, schema, state store, authorization path, or business mechanism. The
MCP line is likewise active and experimental, but its machine-readable contract
is the Math-owned code-first MCP authority and normalized snapshot rather than
Tool Handshake. Tool-catalog `stability: stable` means only that each cataloged
CLI entrypoint is maintained and native-clean under the tool standard. It is
not an Interface Readiness stable-compatibility, named-consumer, support,
readiness, or release claim.

The state validator and routine remote research interpreter are read-only and
network-free. The qualification wrapper may write only canonical ignored
qualification artifacts after the same semantic validation used by its dry-run;
an existing artifact with different bytes is rejected. Workstation Control
continues to own remote Attempts, transport, provider state, collection, raw
telemetry, and operational receipts. Mathematical Research interprets only the
bounded semantic evidence described by its existing contracts.

Mathematical Research exposes no HTTP server. Card 11's outbound loopback
Approval Broker client consumes a Workstation-owned boundary and is not a
Math-owned HTTP surface. The completed Card 11 operator is a bounded
repository-bootstrap and assurance tool under Tool Handshake, not one of the
four admitted application interfaces and not part of current MCP coverage.
Its runbook's retry, reuse, later-Mission, or MCP-host reassessment triggers
remain controlling.

The system assessment classifies the admitted semantic workflows as meaningful
agent capabilities. The curated MCP interface makes the reference set
nonempty and removes only the former empty-reference structural finding.
Remote qualification interpretation remains meaningful but unprojected
semantic MCP debt because it includes canonical ignored artifact writes and
requires a separate safe preview/confirmation/concurrency design. No CLI, MCP
call, Interface Readiness receipt, remote pass, or tool count changes proof
state or establishes support, readiness, compliance, qualification transfer,
a theorem, or RH.

## Local stdio MCP behavior

[Private operational or separate-project material omitted.]

The server registers exactly two tools:

- `mathematical_research.validate_authority` accepts only optional `scope` =
  `all|state|campaign`. It runs the existing canonical validation wrapper over
  fixed repository-derived inputs. A valid invocation returns a minimized
  result containing `valid`, `scope`, bounded finding/error counts, an
  allowlisted subset of authority counts, `mathematical_effect = none`, and
  `may_change_proof_state = false`. Invalid authority is a successful semantic
  result with `valid = false`, not a transport or tool failure.
- `mathematical_research.validate_remote_attempt` accepts one canonical
  `rca-` attempt identity and runs the existing read-only remote
  research-verification interpreter. Coherent passed or failed finite evidence
  is a successful result with `verification_outcome = passed|failed`,
  `evidence_class = software_and_finite_calculations_only`,
  `mathematical_effect = none`, `may_promote_claim = false`, and
  `may_change_proof_state = false`. A coherent failed run is valid finite
  Evidence and is not a mathematical refutation. Missing, unsafe, changed, or
  contract-invalid evidence is a fixed tool error and is not projected as a
  semantic result.

The adapter launches a fixed Python executable token with `-I` and `-B`,
`shell = false`, a fixed repository working directory, fixed argv suffixes,
and a closed environment. It derives every source path from the repository,
preflights required inputs as bounded regular non-symlink files, binds their
digests before execution, and verifies the same inputs again afterward. It
permits one in-flight call, fails fast when busy, applies a ten-second timeout
and one-mebibyte stdout bound, and performs no retry, fallback, network access,
or file write. Callers cannot select an executable, command, repository root,
path, environment, evidence directory, output, provider, selector, or
qualification operation.

The provider returns only the closed DTOs above. It does not forward child
stdout/stderr, findings, arbitrary exception text, source or Evidence bytes,
proof content, private paths, or operational receipts. Unknown tools and
invalid arguments are rejected before handler dispatch with fixed public error
content. The response envelope still uses the caller's JSON-RPC id for
same-caller protocol correlation, while audit output never records that raw
value.

Remote qualification is deliberately absent. A possible future identifier-
only preview may be reconsidered only after bounded referenced-Evidence
handling is established. Any qualification artifact write would additionally
require canonical digest-bound preview confirmation and proven concurrency
semantics. Card 11 remains excluded from this MCP contract.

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

[Private operational or separate-project material omitted.]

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
expands the action/effects envelope. An empty `resource_ceilings` map means no
repository quota; a restrictive descendant may narrow but
cannot restore rights. Autonomous Strategy may make ordinary mathematical
decisions inside the effective envelope.

That generic authorization remains the authority for generic Session/Attempt
work. The native Codex Goal is a different execution topology governed by the
Host/Core filesystem, network, effect, lifecycle, and operator boundaries.
Accordingly, retained `.6` Session/Attempt ceilings, expiry, tool/network
scope, and unresolved-bundle-ceiling fields are inert historical metadata for
native Goal work. Current seeds use `rh_mission`, `shell`, and `web_search`,
`public_internet`, empty `resource_ceilings`, and a null `expires_at`; they omit
the obsolete `unresolved_decision_bundle_ceiling` and other removed Goal
quota/cap fields. The Goal projection does not expose the generic authorization
runtime, and Research Control no longer applies unresolved-bundle-count
backpressure.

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

The active autonomous route exposes a small Mathematical Research-owned
semantic console. The executive can orient, retrieve relevant material,
interpret preserved worker output, record Strategy, checkpoint the frontier,
and choose successor disposition. The owner derives storage identities and
returns simple record ids; the model supplies mathematical meaning, strength,
limitations, rationale, and next action. The active Mission revision supplies
the objective, proof standard, non-goals,
closeout conditions, and execution policy. Fixed Host code owns only the RH
project bridge identity and polling cadence; no parallel runtime contract,
model-attestation record, receipt field set, or research quota exists.
OpenAI `gpt-5.6-sol` with reasoning effort `ultra` is selected when the Host
launches Codex.

Native assignments and outputs are preserved in readable form before
interpretation. Missing nickname metadata, task-path projection, notification
order, event ordinal, workspace hash, or a per-thread attestation inventory
does not invalidate otherwise attributable material. Public research egress,
provider-hosted web search, and local computation are available without
credential inheritance; protected/private destinations remain denied. Output-
custody loss, duplicate semantic mutation, filesystem/credential escape, or an unauthorized effect still
fails the affected operation. One local invalid or stale material capture is
reported and does not discard unrelated output or checkpoint work; a shared
Store/CAS integrity failure stops the Host.

The Host asks the owner for a concise reconstruction containing the current
frontier, Strategy, selected evidence, open questions, and next reassessment.
A fresh successor opens as undecided, receives that reconstruction without the
predecessor transcript, and expresses `adopt`, `revise`, `redirect`, or `stop`
through ordinary Strategy and checkpoint semantics. There is no separate
disposition tool or first-call gate.
One explicit Host process may continue through checkpointed successor
epochs until semantic stop, operator stop, provider usage exhaustion, or fatal
failure. No repository token, elapsed-time, epoch-count, worker-count,
Session/Attempt, compute-time, output-size, Context-size, objective-length,
tool-count, owner-operation, or App Server request ceiling ends the research.
Ordinary stop waits for cancellation and reconciliation without an automatic
deadline; explicit force-stop is an operator containment decision.

There is no separate provider-free Gate-A qualification prerequisite for
ordinary noncanonical research. The retired Gate-A artifacts and Windows Host
route are historical only. Canonical mutation and public effect remain
separately disabled.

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
