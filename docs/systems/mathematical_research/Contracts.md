[Private operational or separate-project material omitted.]

# Mathematical Research Contracts

## Navigation

- `docs/systems/mathematical_research/INDEX.md` — Routes contract truth through the system entrypoint.
- `docs/systems/mathematical_research/Vocabulary.md` — Owns the canonical
  system meanings specialized by these state, Admission, Evidence, Campaign,
  and research-workspace contracts.
- `systems/mathematical_research/contracts/schemas/research_state.schema.json` — JSON Schema defines the portable structural contract.
- `systems/mathematical_research/packages/research_core/research_core/validator.py` — Code enforces cross-record and epistemic invariants.
- `systems/mathematical_research/projects/riemann_hypothesis/research_state.json` — The RH state is the first contract-conforming instance.
- `docs/systems/mathematical_research/Operations/Research_Protocol.md` — Protocol defines mathematical falsification, role-separated review, and Admission rules.
- `docs/systems/mathematical_research/Operations/RH_Active_Research_Campaign.md` — The stable slot contains either one current campaign or an explicit idle boundary and cannot define claims or verdicts.
- `docs/systems/mathematical_research/Testing.md`; `systems/mathematical_research/packages/research_core/tests/test_validator.py`; `systems/mathematical_research/packages/research_core/tests/test_campaign_validator.py` — Tests exercise valid and adversarial state and campaign mutations.

- `docs/instructions/engineering_standards/interface_readiness_standard_v1.md`;
  `systems/mathematical_research/system.manifest.json`;
  `systems/mathematical_research/verification.manifest.json` - The standard
  owns Interface Readiness meaning while the manifests own the current
  report-only declarations and exact aggregate commands.
- [Local stdio MCP ADR](../../adr/20260810_mathematical_research_local_stdio_mcp.md)
  owns the accepted first-slice contract, partition, exclusions, and reversal
  rationale.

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
The current schema version and `schema_version` value are `2`.
Research State v2 fixes every core verdict, claim-type, DAG-role, lifecycle,
RH-chain, counterexample-kind, route-effect, route-decision, receipt-kind, and
prohibited-input vocabulary exactly. Adding a value or authority-bearing field
requires an explicit future schema migration; unknown top-level families and
record-level authority aliases are rejected.

## Read-only reference-model qualification contract

`contracts/schemas/research_workbench.schema.json` defines the Read-Only
Reference-Model Gate A synthetic
workbench. It is structurally closed with `additionalProperties = false` and
keeps the `branch.*`, `strategy.*`, `context.*`, `session.*`, and `candidate.*`
namespaces distinct. Candidate-local domains, objects, hypotheses, statements,
edges, obligations, and conclusions are always `candidate_only`, have no
canonical effect, and are not admitted.

The package contract has four one-way boundaries:

1. exact canonical/Campaign/protocol bytes become deeply immutable snapshots;
2. snapshots produce deterministic `derived_read_only` views only;
3. a `synthetic_fixture` workbench can undergo pure revision-checked in-memory
   transitions but has no persistence or canonical write method; and
4. authored context and historical replay return proof-neutral operation
   envelopes only.

The authority vector binds canonical, Campaign, protocol, schema, validation,
current-doc, workbench, record-revision, and renderer contracts as applicable.
The workbench self-digest normalizes every embedded `workbench_sha256` to null
before hashing, avoiding self-reference while preserving exact staleness. A
different path cannot be laundered into `live_canonical`; historical and
synthetic inputs remain explicitly non-authoritative.

The public synthetic binder and validator accept only the initial fixture:
document revision one, empty revision history and alias map, and revision-one
records with no predecessor. A derived snapshot is valid only when its parent
is valid and replaying the recorded transition kind and exact arguments
reproduces the current bytes. Callers therefore cannot manufacture revision
history, predecessor hashes, or a later snapshot and have it accepted as an
initial fixture.

Session authorization is not free text: it declares
`authority_class = non_authoritative`, `write_authority = none`, chooses only
from the closed Read-Only Reference-Model Gate A action vocabulary, and
contains the complete mandatory
prohibition set. Candidate-local identities are owned by exactly one candidate;
cross-candidate references and cycles in either a candidate or the aggregate
candidate graph are invalid. `construction_eligibility.status = eligible`
requires a reviewer, evidence references, and explicit non-inferences.

Approved contexts must carry the exact current workbench, record-revision, and
renderer binding. Revoked contexts retain the same canonical base and only
prior revisions of their exact referenced records; they cannot render. A
generic workbench transition never silently refreshes them. Regeneration is an
explicit revision-checked context transition. The bounded complete-applicable
universe, construction-eligibility result, and literal-duplicate alias are all
closed schema records with no canonical effect.

Literal duplicate normalization changes exact typed `id` fields only; it never
rewrites arbitrary semantic strings. Alias-aware lookup is used for future
authored contexts after a merge, while historical contexts keep their original
reference and revision binding. Before projections consume a captured Campaign
snapshot, the package rereads current authority, re-extracts Campaign control
from the exact Markdown bytes, reruns Campaign validation against the bound
canonical state and protocol, and verifies the normalized snapshot digest.

The reference-model package APIs do not replace the stable validator command,
Campaign Contract v4, or the whole-document canonical admission transaction.
The Workbench Activation, Admission Pilot, and Orchestration Cutover gates
(historical Migration Gates B through D) remain deferred.

## Research Workspace contract

The Research Workspace extends `research_core`; it is not a second service,
scheduler, writer, provider owner, or source of mathematical truth. Its
persistent identities and Evidence remain non-authoritative until an exact
Admission Decision is applied by the canonical writer.

### Foundation contract

One fenced SQLite writer owns immutable revisions, heads, project commits,
writer epochs, command idempotency, auxiliary records, reservations, and
exactly-once settlement. Typed domain layers do not receive direct SQL
authority. Stale writers, revisions, controls, authority vectors, and
workspace-root identities fail closed.

Evidence installation and Evidence availability are distinct. Availability
requires committed metadata and closure plus a store-issued verified-read
handle revalidated against the same nonempty authorization mapping. Direct CAS
reads, caller-created handles, missing closure, and missing, changed, corrupt,
deleted, or quarantined blobs fail closed. Deduplication never merges
provenance or independence.

Backup and recovery bind the database, Evidence closure, canonical authority
vector, schema/migration history, exact source, and external reconciliation
state. Restore is side-by-side and read-only until an explicit takeover. It
never auto-resumes a Mission or launches an Attempt.

### Mission authority contract

Mission schema v6 requires:

- `coordination_mode = bounded_autonomous_control`;
- one stable `authority_source_ref`;
- one authority mode from `owner_root`, `system_root`,
  `owner_expansion`, `system_expansion`, or
  `restrictive_descendant`;
- finite objective, resource ceilings, expiry, providers, tools, network,
  filesystem, interruption, and closeout fields; and
- exact source and schema compatibility bindings.

Owner-root and system-root authority may establish an envelope. Owner-expansion
and system-expansion authority may expand only from an exact valid ancestor.
A restrictive descendant may narrow but cannot add or restore rights.
Autonomous mathematical work inside the effective envelope requires no
case-by-case owner approval.

Mission authorization is operational, not mathematical. It cannot admit,
promote, refute, publish, mutate canonical state, or rank a Candidate as true.

### Session and Attempt contract

Mathematical Research owns the closed versioned
`research_session_execution_intent.v5` and
`research_attempt_result_envelope.v5` semantic contracts. Workstation
Control owns concrete Attempt identity, transport, provider lifecycle, raw
telemetry, cancellation, timeout, retry, reconciliation, and output sealing.

The canonical `rh_cognitive_execution_policy.v1` contract is the sole model
policy for RH cognition. Its closed current projection binds provider
`openai`, model `gpt-5.6-sol`, Codex session reasoning effort `ultra`, pinned
App Server and native multi-agent versions, and a forbidden native spawn
override policy. Mission authorization profiles, Session intents, Attempt
bindings, provider-safe specs, process receipts, and Goal model attestations
must bind the same policy. Provider-wire effort `max` is derived from the
pinned Codex policy and is recorded as not runtime-observed.

Before provider effect, one Attempt must bind:

- exact Mission revision and effective `authority_source_ref`;
- Session id, semantic work unit, role, question, and output contract;
- exact source revision and working location;
- provider, model profile, and reasoning effort;
- tool, network, filesystem, and resource policy;
- input artifact identities and digests;
- retry lineage and provider fence.

The result envelope must bind the same identities, terminal state, effect
certainty, sealed output artifacts, resource use, and provider receipt.
Contract-valid bytes do not prove provider origin; Workstation Control's
journal, source verifier, fence, and seal provide that operational evidence.

Unknown, late, mismatched, or unverifiable output is Evidence at most. It
cannot settle a Session, clear a hold, authorize retry, or enter Admission as
accepted output. Recovery never launches. Retry creates a new Attempt identity
for the same byte-identical Session intent; a semantic change creates a new
Session.

### Strategy, Context, synthesis, and Admission contract

Strategy autonomously owns Branch attention and continuation inside the
Mission envelope. Native Context is a lossless access relationship to the
authorized corpus through role-optimal active views. It records consequential
grounding, restrictions, materially known omissions, exact access paths, and
dependency-local invalidation; it does not require exhaustive inclusion,
omission, lookup, or consumption accounting. Retrieval that deepens the same
assignment is ordinary autonomous cognition inside effective authority.
Selection limits require a specific relevance, independence, finite-attention,
security, licensing, privacy, cost, provider, or effect basis.

Session settlement records Evidence at its actual strength. Collision and
synthesis may update a Candidate, Discovery Branch, open question, Exact
Refutation proposal, No-Result, or next Strategy decision. None of those
records writes canonical mathematics.

Admission requires an exact case and role-separated autonomous review. The
Candidate author cannot admit that Candidate. The case binds the Candidate,
Evidence, objections, assumptions, dependencies, claimed scope, proposed
canonical delta, and review record. Only the independent Admission Decision and
successful canonical transaction may change mathematical truth.

### Current Mission operation contract boundary

`research_core.mission_operation_contract` is the single Mathematical
Research-owned machine-readable Mission operation contract at the application
boundary. Its current schema identity is
`mathematical_research.mission_operation_contract.v1`, with experimental
preactivation stability. It composes existing
Mission, Executive Epoch, Strategy, Context, Evidence, Candidate, transition,
and writer invariants rather than cloning their internal schemas. The
model-facing and CLI surfaces are authorized projections of this one contract;
filtering may remove capabilities but cannot redefine operation meaning,
preconditions, effect class, owner-fact injection, or property-strength error
meaning.

The corresponding semantic console exposes six distinct executive judgments:
orient, retrieve, record Strategy, record Context judgment, interpret already
preserved material, and checkpoint with a continuation disposition. Opening and
binding an epoch, exact native-material capture, identities, current revisions,
clocks, hashes, encodings, custody handles, observed model facts, resource
measurements, emergency fencing, and concrete stopping remain owner-derived
mechanics rather than model-authored semantic input.

Every explicit native assignment and output crossing the controlled boundary
is preserved before executive classification through one Evidence-owned
lineage. Capture establishes exact observed material and mechanically known
provenance only. Append-only executive interpretation establishes scoped
subject, strength, limitations, omissions, dependencies, objections,
non-inferences, and Mission use without overwriting the material or creating a
second ledger.

No-effect request rejection is call-local. A materially changed correction may
proceed when it addresses the cause and authority and limits remain valid;
unchanged cause remains blocked. Systemic interface defects stop the affected
operation, Goal-local failure terminates that Goal while preserving committed
and captured state, and Mission fencing is reserved for shared or uncertain
effect, authority, identity, writer, credential, security, or containment risk.
Recovery never interprets, fabricates a checkpoint, inherits authority, or
dispatches.

This is the current source contract. `MissionInterface` owns
`execute_semantic_operation` and `preview_semantic_operation`; the CLI,
bootstrap qualifier, runner, and Host consume exact owner projections. The
internal Host bridge exposes `mission_projection` and `reconstruct` as distinct
closed owner reads. `mission_projection` supplies launch-significant Mission,
authorization-runtime, bundle, and expected-state facts; `reconstruct` retains
its canonical nested frontier shape without flat aliases. Runner readiness must
cross-bind both reads to the exact bootstrap root and current Strategy/Branch
references before provider-free probes. Cross-domain predecessor handoff maps
the successful semantic Evidence handle to the current Continuation Checkpoint
by kind, identity, and revision, passes that handle unchanged, and leaves the
authoritative Evidence payload-digest comparison to successor epoch-open.
`contracts/rh_gate_a_pristine_launch_seed_profile.v1.json` is the one
qualification-specific owner of the pristine launch-seed meaning shared by the
software qualifier, bootstrap, and terminal runner check. It requires the
fresh active Mission, restrictive Sol/Ultra authorization ancestry, one dormant
no-unit Strategy and Branch, an empty Strategy Evidence basis, and empty
pre-research collections. The general Mission bundle contract remains broader;
a generally valid dormant Strategy may carry Evidence in ordinary Mission
state. A Gate-A seed outside this narrower profile fails provider-free software
qualification and direct bootstrap before a receipt or Mission root is created.
The software receipt's `source_sha256` object is an open, additive inventory of
named qualification sources rather than a closed public vocabulary. Its
`gate_a_launch_profile` entry records the SHA-256 of the exact raw profile bytes
validated by Phase1; adding a named source preserves the v2 receipt schema and
all existing source entries. Bootstrap carries that same validated profile
document and raw-byte identity through initialization and its projection
postcondition, while the terminal runner loads the same canonical profile path.
No existing digest field is redefined and the closed bootstrap and runner
schemas remain unchanged.
The contract is exercised by the focused provider-free Gate-A source target, but
that target does not establish an exact pushed-building full-system `SYS-CI`
qualification. The contract remains `preactivation_only`: it does not establish
a fresh v12 source-bound Host bundle or protected preflight, pass Gate A,
authorize a real Mission, or enable canonical/public effects.

### Card 11 assurance boundary

[Private operational or separate-project material omitted.]

### Current implementation boundary

Schema and package presence do not prove the complete autonomous loop. Current
implementation and verification are reported in [Status](Status.md) and
[Testing](Testing.md). The Mission operation contract, semantic console,
role-optimal Context route, automatic preserve-first native Evidence, and
property-local failure and salvage semantics are current preactivation source
behavior covered by the focused provider-free Gate-A source target.
Provider-backed executive
judgment, a real Mission, broad multi-Session scheduling, role-separated
Admission, canonical mutation, and public effect remain unavailable.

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

Any claim with `audit_verdict: false` must carry a structured refutation naming
the exact statement and scope, either an exact counterexample or a valid proof
of negation, evidence references, and explicit non-exclusions. A paused claim
must carry a nonempty revival trigger. `scoped_method_counterexample` is the
claim type for a proved method-level obstruction; the former ambiguous
`counterexample_failed_route` label is not part of schema version 2.

Every counterexample record states its kind, exact scope, proof or witness
basis, route effect, explicit non-exclusions, and any revival trigger. Only an
active, independently audited exact counterexample or mechanism exclusion may
have `exclude_within_scope` route effect. Paused, superseded, archived, and
historical non-gates have `no_inference` route effect.
Direct self-reference is not proof evidence. False refutations and active gates
may cite only canonical proof-evidence records; raw objects, obligations, and
DAG bookkeeping cannot by themselves certify a refutation. Every active gate
must anchor directly in a mathematical audit/target/campaign receipt or an
independently audited claim. Raw/local artifacts and primary sources may
supplement but cannot self-audit the gate. Process-only receipts and other
counterexample labels cannot bootstrap gate validity.

Campaign closeout receipts carry structured route dispositions. Each names
`continue`, `pause`, `exclude`, or `supersede`, its scope, canonical
`evidence_refs`, basis, truth effect, non-inferences, and any revival trigger.
Pause requires a trigger and has no truth effect. Exclude must cite an active
audited scoped gate or a false claim with a valid refutation; no-result,
invalid derivation, or the containing receipt itself cannot supply that basis.

## RH canonical objects and target

The canonical RH objects are:

```text
h(x) = xi(1/2 + sqrt(x)) / xi(1/2)
L(x) = h'(x) / h(x)
m_n = (-1)^n [x^n] L(x)
```

The Stieltjes target requires both `obligation.B0` and `obligation.B1`. A
candidate bridge that supplies only one is not a full target bridge.

## Campaign slot contract

There is exactly one tracked RH campaign coordination slot, updated in place.
Campaign Contract v4 is a tagged union. Its embedded `campaign-control` JSON
object has `campaign_schema_version: 4`,
`kind: mathematical_research_campaign_slot`, and is either active or idle.

The active variant uses status `draft`, `frozen`, `running`, or `synthesis` and
owns only:

- campaign ID, revision, lifecycle, and wave;
- byte-exact state/protocol baseline and their canonical paths;
- references to the sole gap, target, both obligations, supporting claims, and
  permanent counterexample gates;
- one declared `research_posture` (`discovery` or `construction`) and, only for
  construction, an audited conditional architecture with a finite lemma ladder;
- one run-specific research context containing an exact branch scope, a
  exact transfer audit, prospective predictions or an explicit no-prediction
  reason, a complete closeout decision table, and exact route-disposition
  semantics;
- allowed/prohibited inputs and artifact-only worker scope;
- unique method lanes, lane-specific required/suggestive canonical inputs,
  budgets, stop conditions, and output paths; and
- outcome/evidence vocabularies, cheap gates, review trigger, and research-card
  fields.

The lane objects bind mathematical methods only for one frozen revision. The
functional evidence obligations are stable, but lane count, titles, and method
classes may change in a successor revision after serial synthesis. A discovery
revision may therefore freeze candidate formation itself: it needs one exact
acceptance contract, materially distinct source-construction lanes, and the
required audit and falsification roles, but it does not need to pretend that a
theorem candidate has already survived.

Lane transitions reuse the existing fields and outcome vocabulary; they do not
create Campaign Contract v5. Retention requires a surviving candidate, an exact
partial result with an audited composition hook, or continuation of the same
frozen method against a concrete unresolved discriminator within its accepted
scope and budget. Every materially distinct attack is a replacement or
addition and requires new source leverage, a non-overlap boundary, a smallest
discriminator, and a finite budget. Duplicate or circular work is merged or
stopped. A scoped counterexample or structural obstruction affects only its
audited scope. An all-lane `no_result_within_budget` closeout cannot generate
another wave unless a new source input or materially distinct mechanism is
identified.

The acceptance-contract text fixes a campaign-wide maximum wave count and
cumulative compute, elapsed-time, and cost ceilings. Existing
`campaign_revision` and `campaign_wave` identify progress, while every lane's
`work_budget` states both its current allocation and the remaining cumulative
envelope. Successor revisions consume rather than reset that envelope. These
fields authorize research jobs only; they never authorize provider
provisioning, resizing, credential or firewall mutation, new spending
authority, or deletion.

Every active status remains bound to the declared hashes. The idle variant has
status `idle` and contains only the common project/path/target references plus a
nonempty `idle_reason` and `activation_rule`. It must contain no campaign id,
revision, baseline hashes, branch, transfer audit, prediction, construction
program, lanes, worker paths, or dispatch authority.

Completion is an atomic transition, not a persistent `complete` packet state:
create the closeout receipt, apply any audited state promotion, and replace the
active variant with either the next exact campaign or the idle variant in one
change. An idle slot is absence of campaign coordination, not a dormant
mathematical branch or a truth inference.
The mathematical `research_state.json` schema is version 2. The campaign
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

## Research-card contract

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

`no_result_within_budget` and `invalid_or_circular` have no refuting content. A
`structural_obstruction` requires a general proof over a mechanism class defined
before testing. `candidate_survives_initial_gates` requires independent review
and is not a proof grade.

Construction posture is accepted only when the packet identifies an exact
conditional architecture, canonical target and composition, noncircularity
basis, active audited usable anchors, audit receipts supporting entry, a finite
topologically ordered lemma ladder, and exactly one current milestone. Every
lemma states its discriminator and why it is not target-equivalent. Discovery
posture must not smuggle in a construction program.

The construction target equals the campaign's canonical immediate target.
Every anchor is selected in `supporting_claim_refs` and classified
`mandatory_input` by the transfer audit. A verified ladder item cites at least
one active audited mathematical result: an eligible claim or scoped
counterexample. Receipts may supplement that result; raw objects, obligations,
sources, and DAG records do not establish lemma completion.

The exact `construction_program` fields are `conditional_architecture`,
`target_ref`, `composition_derivation`, `noncircularity_basis`,
`verified_anchor_refs`, `entry_audit_refs`, `lemma_ladder`, and
`current_milestone_id`. Each ladder item has `lemma_id`, `statement`, `status`,
`depends_on`, `not_target_equivalent_basis`, `discriminator`, and
`completion_evidence`. Dependencies point only to earlier ladder items, exactly
one item is `current`, and every `verified` item has eligible canonical
mathematical completion evidence. The validator checks these structural
obligations but cannot decide
whether the architecture or composition is mathematically correct.

## Remote qualification contract

`contracts/rh_remote_execution_qualification_profile.v1.json` freezes the
single non-sharded four-step RH qualification sequence, exact source/hash
bindings, Python compatibility and package pins, host-resource minimums,
timeouts, telemetry, artifact requirements, repeated-exact comparison,
state-integrity gates, the version-1 no-retry boundary, three fixed replica
identities, and the finite-evidence disclaimer.

`contracts/schemas/rh_remote_execution_qualification_receipt.schema.json`
defines the aggregate Mathematical Research receipt. It references exactly one
hashed Workstation Control batch-attempt receipt containing the four per-step
execution results and requires the Workstation-owned full collection
attestation that revalidates the prepared source, bootstrap, retained
transport, manifest, and receipt evidence. It is not a second operational
receipt and grants no provider or proof-state authority.

`contracts/schemas/rh_remote_execution_qualification_set_receipt.schema.json`
defines the closeout over exactly replicas `1`, `2`, and `3`, all at attempt
`1`. The set opens and validates every Math aggregate and its referenced
Workstation/bootstrap evidence, requires identical source, authority,
environment, isolation, proof-boundary, and normalized exact semantic bindings,
and can be `qualified` only when all three replicas qualify. It does not rerun
work, schedule jobs, or promote mathematical state.

The standard-library semantic validator in
`packages/research_core/research_core/remote_execution_contract.py` rejects
profile drift, unauthorized commands, source/environment mismatch, incomplete
qualified receipts, invalid retries, state changes, or proof-strength
escalation.

## Remote research-verification contract

`contracts/rh_remote_research_verification_profile.v1.json` is the
Mathematical Research authority for routine remote check selection. It permits
exactly `rh_sys_ci`, `rh_numerical_diagnostics`, `rh_direct_exact`, and
`rh_sys_full`. Each selector owns one complete non-shell argv, timeout,
collection surface, environment binding, and proof boundary; a caller cannot
provide or alter those fields.

Workstation Control's version-2 job, receipt, artifact-manifest, and
collection-attestation schemas carry the operational evidence. One request is
bound to one exact pushed commit, one explicit `run_number` from `1` through
`999999`, attempt `1`, no retry, network denial, protected proof state, and the
same root-owned Python/package closure that passed qualification. A package
closure change requires controlled rebootstrap rather than an unrecorded
install.

Version-2 semantic success is `passed`. The existing installed dispatcher may
retain terminal transport status `qualified`, which is recorded separately as
`transport_terminal_status` and has no qualification meaning. Version-1
qualification profile, schemas, stable identities, and evidence remain frozen;
future selector or contract changes require a new version.

No version-2 receipt can promote a claim, change `audit_verdict` or the
RH-facing theorem DAG, infer all-order Hankel positivity or the Stieltjes
property, or prove RH. A campaign-specific checker becomes eligible only by
entering the canonical exact/SYS-FULL closure or a separately reviewed,
versioned profile—not by supplying its file path at runtime.

## Interface Readiness contract inventory

The current system profile admits exactly four logical interfaces. Three have
kind `other_machine_interface`, kind detail `Tool Handshake CLI`, and one Tool
Handshake v1 contract line. The fourth has kind `mcp`, kind detail
`local_child_process_stdio`, and contract line `math.mcp.local_operator`:

| Interface | Contract line | Contract artifact | Provider | Capability | Wrapper |
|---|---|---|---|---|---|
| `if.mathematical_research.state_validator_cli` | `math.cli.state_validator` | `artifact.mathematical_research.cli.state_validator.authority` | `provider.mathematical_research.state_validator_cli` | `cap.mathematical_research.canonical_state_validation` | `scripts/tools/validate_mathematical_research.py` |
| `if.mathematical_research.rh_remote_qualification_cli` | `math.cli.rh_remote_qualification` | `artifact.mathematical_research.cli.rh_remote_qualification.authority` | `provider.mathematical_research.rh_remote_qualification_cli` | `cap.mathematical_research.remote_qualification_interpretation` | `scripts/tools/rh_remote_qualification.py` |
| `if.mathematical_research.rh_remote_research_verification_cli` | `math.cli.rh_remote_research_verification` | `artifact.mathematical_research.cli.rh_remote_research_verification.authority` | `provider.mathematical_research.rh_remote_research_verification_cli` | `cap.mathematical_research.remote_research_verification` | `scripts/tools/rh_remote_research_verification.py` |
| `if.mathematical_research.local_operator_mcp` | `math.mcp.local_operator` | `artifact.mathematical_research.mcp_contract_authority`; `artifact.mathematical_research.mcp_snapshot.local_stdio_os_user` | `provider.mathematical_research.mcp_stdio_service` | `cap.mathematical_research.canonical_state_validation`; `cap.mathematical_research.remote_research_verification` | `systems/mathematical_research/services/mathematical-research-mcp/` |

The corresponding declared consumers are
`consumer.mathematical_research.state_maintainers_and_repo_agents`,
`consumer.mathematical_research.remote_qualification_operators_and_repo_agents`,
and
`consumer.mathematical_research.remote_research_verification_operators_and_repo_agents`.
They identify current consumption classes for dependency selection; they are
not named-host, external-client, or support claims.

The MCP declarations add
`consumer.mathematical_research.approved_local_mcp_hosts` for the bounded local
host class and
`consumer.mathematical_research.mcp_stdio_cli_adapters` for the provider's
fixed existing-CLI composition. These are dependency-selection identities,
not evidence that any named host, client version, workstation build, or
deployment is supported.

The cataloged `scripts/tools/rh_workspace_card11.py` surface is intentionally
absent from this inventory. Its completed one-use live route and disposable
assurance route remain bounded repository-bootstrap maintenance under Tool
Handshake. The Card 11 runbooks, consumed authority, mandatory stop, and
reassessment triggers remain authoritative. Exclusion from this inventory does
not weaken its approval, confirmation, redaction, no-retry, or readback rules.

## Interface Readiness authority and compatibility

The wrappers' code-first `tool_usage.v1` projections and their exact entries in
`scripts/tool_catalog.manifest.json` describe the existing launch grammar and
effects. `research_core` remains the canonical semantic implementation owner;
the wrappers remain adapters. The tool catalog is the maintained discovery
surface, not a second business authority. Each catalog entry receives its own
artifact identity above even though the entries share one catalog file.

All four Interface Readiness contract lines are `experimental`, `active`, and
`report_only`; their support-claim arrays are empty. Tool-catalog
`stability: stable` means the cataloged Tool Handshake entrypoint is maintained
and `native_clean` under the repository tool standard. It does not mean that
the Interface Readiness line has an accepted stable compatibility promise or
current FULL/support evidence. Moving a line to `stable`, adding a named
consumer or support tuple, or declaring release/deployment support requires an
explicit compatibility decision and every applicable `IFACE-FULL` obligation.

The system-level assessments are exact:

- MCP coverage is `meaningful_agent_capability` with one current MCP interface
  reference. Its two-tool read-only projection removes only the former
  empty-reference structural finding. Remote qualification interpretation
  remains meaningful unprojected semantic debt, never a literal-empty or
  supported disposition.
- HTTP posture is `no_http_surface`. The Card 11 wrapper's outbound loopback
  call consumes the Workstation Approval Broker and exposes no Math-owned HTTP
  operation.
- Durable event or message boundary is not applicable because the current
  Session-intent/result-envelope composition is a direct internal package
  adapter, not an independently operated asynchronous boundary.
- Independently operated peer agent is not applicable because no independent
  agent identity or A2A boundary is operated.
- Externally distributed artifact is not applicable because the current
  package and CLI outputs are repository-local and no external release is
  offered.
- Stable external SDK consumer need is not applicable because no named external
  SDK consumer is supported.

Assessment triggers include a new server or transport, distributed or
event-driven Session/Attempt exchange, a real autonomous Mission, reusable
Card 11 or later-workspace operation, MCP-host consumption, an external
release, a named external client, or a stable compatibility/support decision.

`IFACE-FAST` and `IFACE-CI` are report-only evidence aggregates for the exact
four lines. There is no `IFACE-FULL`, stable-support, named-host, deployment,
release, readiness, or compliance claim. A passing local aggregate remains
nonqualifying and cannot promote phase or evidence strength. Current focused
evidence now drives a synthetic source-bound collected-Evidence case through
the real remote research-verification wrapper and canonical core, the child-
process adapter, and the MCP server, while proving a minimized proof-neutral
result and byte-identical disposable inputs. It also negotiates with the built
stdio process through the official SDK, discovers exactly two tools, and calls
fixed canonical authority validation. These local tests close the earlier
positive-wrapper and process-boundary evidence gaps only; historical live
remote acceptance, repeatable qualifying CI, and burn-in remain separate.

## CLI contract

All three admitted wrappers use no arguments or `usage` as a zero-risk usage
handshake and support text or JSON Tool Handshake envelopes.

State validation:

- `validate --root <path>` validates the default state and campaign slot;
- `--scope all|state|campaign` chooses the validation surface, default `all`;
- `--state <path>` and `--campaign <path>` select exact inputs; and
- validation failure is nonzero with all deterministic findings.

Remote qualification interpretation:

- `build-aggregate --workstation-receipt <path>` and `build-set --aggregate
  <path>` build only canonical ignored Math qualification artifacts;
- `--dry-run` fully validates and computes the canonical path and digest without
  writing; and
- `validate --path <path>` revalidates an aggregate or set and its bound
  evidence.

Remote research-verification interpretation:

- `validate --attempt-id <rca-id>` accepts one canonical attempt identity, not
  an arbitrary evidence path; and
- exit `0` means valid `passed` finite evidence, exit `1` means coherent failed
  finite evidence, and exit `2` means invalid evidence.

The state validator and remote research-verification interpreter write no file
and access no network. Qualification writes only its canonical ignored derived
artifacts and accesses no network. No command promotes a claim, changes proof
state, operates a provider, or establishes RH.

## Local stdio MCP contract

[Private operational or separate-project material omitted.]

The discoverable catalog contains exactly:

- `mathematical_research.validate_authority` with optional closed `scope` =
  `all|state|campaign`; and
- `mathematical_research.validate_remote_attempt` with one canonical attempt
  identity matching `rca-` plus twenty lowercase hexadecimal characters.

The first tool delegates only to
`scripts/tools/validate_mathematical_research.py` over fixed repository-derived
authority inputs. Its result is a closed object containing `valid`, `scope`,
`finding_count`, `error_count`, a strict allowlisted `counts` object,
`mathematical_effect = none`, and `may_change_proof_state = false`. Structural
or semantic invalidity in the canonical authority is a successful
`valid = false` result because the validation job completed.

The second tool delegates only to
`scripts/tools/rh_remote_research_verification.py` for already-collected
canonical attempt evidence. A coherent passed or failed run returns a closed
object containing the canonical attempt identity, `valid = true`,
`verification_outcome = passed|failed`,
`evidence_class = software_and_finite_calculations_only`,
`mathematical_effect = none`, `may_promote_claim = false`, and
`may_change_proof_state = false`. Coherent failed evidence is valid finite
Evidence and is not an Exact Refutation. Invalid or unavailable evidence is a
fixed tool error and exposes no underlying path, finding, exception, or child
stream.

Both adapters use the same fixed non-shell isolated-Python launch boundary,
fixed repository working directory and argv, closed environment,
repository-derived bounded regular non-symlink inputs, pre/post input-digest
consistency, one in-flight request, a ten-second timeout, and a one-mebibyte
stdout limit. They perform no retry, fallback, network access, or file write.
No caller-controlled executable, command, path, root, environment, output,
provider, evidence location, selector, or arbitrary CLI argument enters the
child process.

Remote qualification is intentionally not projected. An identifier-only
preview may be reconsidered only after bounded referenced-Evidence handling;
any artifact-producing qualification tool additionally requires a canonical
digest-bound preview confirmation and proven concurrency semantics. Card 11,
provider operation, remote execution, fetch, collection, retry, Admission,
canonical mutation, and proof promotion remain outside the MCP contract.

The normalized committed MCP snapshot at
`systems/mathematical_research/contracts/mcp/mathematical-research-mcp-v1.stdio-2025-11.local-os-user.default.json`
is derived from one code-first contract authority and binds the
source/provenance inputs used by registration. It is contract evidence only.
It does not establish runtime conformance, named-host acceptance, deployment,
support, readiness, compliance, or mathematical truth.
