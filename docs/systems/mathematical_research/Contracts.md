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
- `docs/systems/mathematical_research/Operations/Research_Protocol.md` — Protocol defines the human proof-audit rules behind machine gates.
- `docs/systems/mathematical_research/Operations/RH_Active_Research_Campaign.md` — The stable slot contains either one current campaign or an explicit idle boundary and cannot define claims or verdicts.
- `docs/systems/mathematical_research/Testing.md`; `systems/mathematical_research/packages/research_core/tests/test_validator.py`; `systems/mathematical_research/packages/research_core/tests/test_campaign_validator.py` — Tests exercise valid and adversarial state and campaign mutations.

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

`contracts/schemas/research_workbench.schema.json` defines the Gate A synthetic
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
from the closed Gate A action vocabulary, and contains the complete mandatory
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

## Inactive Research Workspace package contract

Research Workspace Cards 1-10 extend the existing `research_core` package; they
do not create another service, scheduler, writer, or source of mathematical
truth. Every stateful API requires an explicit caller-supplied disposable
`WorkspacePaths` root. No public CLI, default live root, provider adapter, or
activation route is part of this contract.

The SQLite contract permits one fenced writer epoch and snapshot readers.
Immutable identity revisions, heads, project commits, transition journals,
command results, reservations, settlements, alerts, holds, inactive inbox/
outbox records, and Admission preparations pass through that writer boundary.
Mission and operator layers submit typed values; they do not receive direct SQL
authority. Duplicate commands replay only the same normalized result, and stale
writers, revisions, views, controls, or authority vectors fail closed.
Every issued revision-command authority additionally seals one exact physical
workspace-root identity, which the store verifies before replay or mutation.

Mission and Attempt transitions additionally bind one append-only, store-owned
complete Mission-bundle snapshot. The initial topology and every accepted
transition append the exact canonical bundle document and digest in the same
transaction as its projected identities and auxiliary rows. A sealed command
must name the exact current before snapshot and complete after snapshot; the
store verifies row integrity, full-bundle validity, current Reservation parity,
and project-root binding before accepting it. Six matching identity heads do
not substitute for this check because they omit authorization and accounting
source meaning.

The Evidence contract separates physical installation from semantic
availability. A content-addressed blob may be durably
`installed_pending_metadata` before the metadata transaction completes. It is
not ordinarily readable at that state. Availability requires one committed
Evidence revision and verified closure loaded from the workspace store; only an
exact store-issued `VerifiedEvidenceReadHandle`, revalidated by the store at
read time with the same required nonempty authorization mapping, authorizes CAS
bytes. Deduplication never merges provenance or independence records. The
package seals and checks exact authorization replay; it does not authenticate a
live external principal, which remains a later activation boundary.

`research_session_execution_intent.schema.json` and
`research_attempt_result_envelope.schema.json` are closed, versioned contracts
for the inactive Workstation boundary. Workstation Control retains Attempt,
transport, retry, cancellation, provider lifecycle, and raw telemetry
ownership. The Mathematical Research package validates intent/result bindings,
late and unknown effects, retry identity, and exactly-once semantic settlement;
it cannot launch a provider attempt. Contract-valid envelope construction is
not proof of Workstation origin; Cards 1-10 contain no native Attempt adapter or
externally authenticated receipt lane.

Mission/Campaign/Admission and operator contracts remain proof-neutral. Campaign
v4 is observed and replayed one way and cannot be mutated. Admission preparation
can preview an allowlisted delta in a disposable canonical copy and rebind an
incumbent decision, but cannot decide or apply Admission. Commands use a closed
kind/payload/role vocabulary and expose no `admit`, `promote`, `publish`, or
mathematical `refute` capability. Alerts, holds, acknowledgement, handoff, and
resolution remain distinct, and safe presentations contain typed allowlisted
summaries or sensitive handles rather than proof bytes.

[Private operational or separate-project material omitted.]

P11-A through P11-G are an additive package-contract version, not a new owner.
Mission schema v2 remains readable and schema v3 adds the progressive Strategy
capsule, ready-unit digest, positive unresolved-bundle ceiling, closed Session
topology/function vocabulary, and exact requirement binding. The closed
requirement kinds are normalization, collision, source, review, synthesis, and
strategy, each mapped to its allowed mission-support function.

`resolution_requirement` is a typed Evidence relation with structured scope;
only a later distinct Evidence resolver using the exact relation and target can
satisfy it. The sole `WorkspaceStore` issues the pinned shared research-control
snapshot consumed by v3 Session creation, inactive Attempt admission, operator
presentation, and recovery. Custody modes, collision identities, arm seals,
case barriers, and metadata-only reveal permits are closed proof-neutral
contracts. Strict-external custody requires external attestation. Complete-
route intake derives canonical Evidence/closure/alert/hold/delivery IDs,
requires verified Evidence preservation before A1 planning, preserves the
candidate and exact claimed scope in the Evidence subject, and requires the
writer to rederive the exact complete task-only A1 scope before composing with
the existing inactive alert owner.

Cards 1-10 carry no live activation or mathematical authority. Cards 11 and
later require their separate human gates; P11 does not weaken that boundary.

## Card 13 A-F package contract

C13-A adds closed schemas for Discovery-Fitness configuration, manifest,
custody attestation, qualification receipt, and version-two research Session
intent and Attempt-result envelopes. The original version-one intent/result
schemas remain unchanged. Configuration and manifest digests are recomputed
from canonical JSON and frozen together; every process-relevant change creates
a successor configuration rather than a retry.

The corpus contract requires exactly eight cases: one historical and one
blinded case for each of the four decision classes, with at least three non-RH
families across the blinded cases, at least two plausible actions per case, and
one immutable reserve order. `corpus_content_digest` binds the configuration-
independent content/index; `corpus_digest` additionally binds the exact
configuration. Historical as-of and later-outcome material have separate
digests. Packet and role/exposure validation prevent restricted-master,
identity-locator, secret, and incompatible-role leakage.

C13-B's concrete provider and Attempt journal remain owned by Workstation
Control. The Mathematical Research `Card13AttemptBridge` validates exact
configuration, manifest, semantic intent, arm, packet-file, source, resource,
network, runtime, and provider-fence bindings before submitting an Attempt. The
bridge currently accepts only `QualificationScope.NONSECRET`; `RESTRICTED` is a
hard refusal, not a supported mode or a configuration flag.

C13-C and C13-D provide one front-loaded, expiring authorization; separate
Campaign and shadow-qualification coordination epochs; restrictive descendant
capabilities; a canonical WorkspaceStore-backed lifecycle; exact replay;
provider-fence reconciliation; complete-arm submission; monotone canonical
qualification seals; and separate categorical readback dimensions. One
integrated run must expose exactly 48 arm-stage Evidence references--three
revisions for each of 16 arms--plus eight case-barrier Evidence references.
Terminal Attempt admission must match the Workstation-sealed output-card and
worker-evidence artifact identities, digests, and sizes. These contracts cannot
activate Mission, select a successor, mutate Strategy, admit, promote, refute,
publish, or write canonical mathematics.

Restrictive lifecycle control composes with the existing OPERATOR rows rather
than defining a Card-13 alert mechanism. Class D records the durable restrictive
diagnostic and owns no hold. Nonclear reconciliation uses the existing A2 alert,
inert task-only delivery intent, and exact hold; only a clear current-fence
reconciliation may resolve it. The paired operator builder accepts only exact
store-issued research-control and operator-control snapshots whose project,
commit, root, canonical authority, current writer, and writer high-water fields
all agree. It renders only task-local Now and Attention and has no external-
delivery, Mission, proof, or public authority.

Custody-attestation schema validation proves document shape only. Authenticity
requires an injected external verifier, and reveal/adjudication additionally
bind the exact barrier and canonical payload digest. A verifier's boolean claim
cannot float free of those bindings. The ordinary C13-F fake source verifier
leaves operational qualification inconclusive; its valid terminal contract is
`card13_status = inconclusive`, `decision = remain_inconclusive_same_scale`,
custody/blinded capability unavailable, Mission inactive, and every effect
`none`. This contract does not satisfy C13-G, and no accepted A-F result can
widen it. The exact-source target replaces only the fake
source verifier with the Git-tree verifier after proving one clean pushed
`origin/building` commit; its provider and custody remain fake and
unauthenticated. That target passed operational verification at exact source
`0000000000000000000000000000000000000000`; the
[receipt](Operations/Receipts/Research_Workspace_Card13_Nonsecret_Qualification_2026-08-08.md)
records `software_qualified_restricted_blocked` for finite A-F software
composition only and leaves this C13-G refusal unchanged.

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
  manual transfer audit, prospective predictions or an explicit no-prediction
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

## CLI contract

- no args or `usage`: read-only usage handshake, exit zero
- `validate --root <path>`: validate the default state and campaign slot
- `--scope all|state|campaign`: choose the validation surface; default `all`
- `--state <path>`: select another state document
- `--campaign <path>`: select another campaign-slot document
- `--format text|json` and `--json`: stable output formats
- validation failure: nonzero with all deterministic findings

No command writes repo state, accesses the network, or promotes a claim.
