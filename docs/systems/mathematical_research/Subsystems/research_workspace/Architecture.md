[Private operational or separate-project material omitted.]

# Research Workspace Implementation Blueprint

## Navigation and authority

[Private operational or separate-project material omitted.]

## 1. Intended outcome

Extend the existing `research_core` package into one crash-conservative,
project-owned, non-authoritative RH research workspace that can eventually:

1. persist the nine accepted identities without copying mathematical truth;
2. run finite, human-authorized Missions composed of exact bounded Sessions;
3. preserve and classify Evidence with immutable byte custody and provenance;
4. integrate concrete execution through Workstation Control Attempts;
5. expose one comprehensible Codex-task operator surface with typed controls;
6. prepare, but never self-decide, exact Admission Cases;
7. recover without auto-resuming work or losing holds, accounting, or Evidence;
8. preserve Campaign-v4 history and behavior until exclusive cutover; and
9. support day-long or multi-day research only after staged qualification.

Inactive Tranches 2 and 3 now have a package implementation: persistence,
Evidence, Mission semantics, operator semantics, compatibility, recovery, and
tests against disposable state roots. Cards 1-10 are qualified only for
caller-supplied disposable roots at exact pushed implementation commit
`0000000000000000000000000000000000000000`. Nothing in this blueprint,
implementation, or qualification authorizes a live workbench, Mission,
provider dispatch, canonical write, or publication. Cards 11 and later remain
separate human authorization gates.

The separate pre-Card-11 prerequisites P11-A through P11-G are
[qualified only as inactive package contracts](../../Operations/Receipts/Research_Workspace_Pre_Card_11_Inactive_Qualification_2026-08-06.md)
on caller-supplied disposable roots at exact pushed implementation commit
`0000000000000000000000000000000000000000`. This does not extend the frozen
Cards 1-10 receipt, activate any Card 11-16 capability, or create a live root,
Mission or Strategy transition, provider action or dispatch, active Attempt
adapter, Campaign or canonical mutation, Admission decision, benchmark
corpus/master or result, authenticated external custody, public or publication
path, or mathematical effect. `B0`, `B1`, `T-001`, the
theta/Fourier-to-Stieltjes bridge, and RH remain open; no RH-facing theorem-DAG
edge moved.

## 2. Present truth and non-goals

Present truth at blueprint acceptance:

- the Reference Qualification Gate is implemented in `research_core`;
- its workbench is synthetic, immutable, in-memory, and non-authoritative;
- `research_state.json` is the sole mathematical authority;
- Campaign Contract v4 is the sole live coordination slot and is idle;
- no live workspace database, CAS, writer, Mission Controller, alert path,
  Admission Case writer, or operator command path exists;
- no Protocol Runner RH discovery fanout is authorized; and
- RH, the theta/Fourier-to-Stieltjes bridge, `B0`, and `B1` remain open.

This build must not create a new system, top-level directory, package, service,
public CLI, generic scheduler, proof ledger, canonical writer, automatic
context selector, distributed database, public-release workflow, or provider.
It must not bulk-import `artifacts/**` or convert historical Campaigns into
Branches by inference.

## 3. Ownership and dependency trace

[Private operational or separate-project material omitted.]

### Do-not-drop inventory

Preserve all current public package exports, stable validator commands,
Campaign Contract v4 schema and idle/active union, canonical paths and schema,
Gate-A fixtures and scenario results, exact remote profiles/selectors, proof
strength vocabulary, historical receipts, counterexample non-exclusions,
dormancy/revival semantics, and full distinction among false, invalid,
unproved, dormant, superseded, duplicate, and no-result.

## 4. Physical topology and configuration

### State root

Use one explicit `WorkspacePaths` configuration object. Its displayed default
root is:

- Windows: `%LOCALAPPDATA%\VectorMosaic\mathematical_research\projects\riemann_hypothesis\`
- Linux: `${XDG_STATE_HOME:-~/.local/state}/vector_mosaic/mathematical_research/projects/riemann_hypothesis/`

Tests always provide a disposable temporary root. A future cataloged operator
tool may supply an explicit root only for preview and disposable qualification;
live activation resolves the Windows path through the trusted Known Folder API,
not caller-supplied environment text, and accepts no override. The live permit
binds the Known Folder base's physical identity, the exact relative parent/root
suffix, the direct parent's identity or expected absence, and expected root
absence. Under the held activation lease, provisioning creates any missing
direct parent, re-resolves and binds its physical identity, and still proves the
root absent before initialization. No code infers a root from the current
working directory. Startup rejects roots inside a Git worktree, OneDrive,
Dropbox, known sync/network locations, or `artifacts/**`. Persisted records use
logical relative paths and typed IDs, never host-specific absolute paths.

The same trusted Known Folder base contains one operational control directory:

```text
VectorMosaic/.control/mathematical_research/riemann_hypothesis/
  activation.lock
  operations/<operation-id>/started.json
  operations/<operation-id>/closeout.json
```

This directory belongs to the shared kernel-lease and backup/recovery owners.
It is not a workspace root, root registry, coordinator, or authority source;
its append-only safe-metadata receipts only reconcile one exact activation.

The root contains:

```text
workspace.sqlite3
cas/sha256/<first-two-hex>/<remaining-sixty-two-hex>
staging/<ingestion-id>/
backups/<backup-id>/
recovery/<readback-id>/
```

SQLite, WAL, and SHM remain together. CAS staging and final installation must
share the volume. No path is tracked in Git.

Strict qualification masters and decryption material do not live under this
state root. They remain outside every worker-readable repository, workspace,
CAS mount, inherited transcript, and tool horizon under a separate authenticated
custody boundary. Before authorized case-level reveal, the workspace stores only
the required digests, exposure provenance, and proof-neutral Evidence handles.
If that custody boundary is unavailable, the trial is recorded as
`prompt_withheld` or unblinded and cannot satisfy a blinded capability gate.

### SQLite profile

On every connection enforce `foreign_keys=ON`. Live writes use WAL,
`synchronous=FULL`, a bounded busy timeout, short explicit `BEGIN IMMEDIATE`
transactions, and snapshot readers. Application startup verifies schema,
application version, foreign keys, integrity policy, writer epoch, head/journal
consistency, and current canonical binding before offering any mutation.

No transaction performs a model call, network action, operator wait, provider
launch, file upload, notification delivery, or canonical write. Migrations use
an exclusive offline boundary and never run opportunistically at startup.

## 5. Schema and record families

The implementation uses versioned SQL migrations owned by `research_core`.
The following logical tables and constraints remain the accepted model.

### Store and authority

- `schema_migration` - ordered applied migration and digest.
- `workspace_metadata` - project identity, application/schema version, active
  root identity, lifecycle, and exact current canonical authority vector.
- `writer_epoch` - monotone fencing epoch, owner, lifecycle, creation basis,
  predecessor, and takeover evidence.
- `project_commit` - monotone workbench commit, ordered current-head root
  digest, canonical baseline, transition head, and creation metadata.
- `transition_journal` - digest-linked command, changed heads, authorization,
  proof-neutral effect, and predecessor.
- `command_result` - unique command ID, actor, normalized request digest,
  epoch, result digest, and exact replay result.

### Immutable workbench identities

Use one revision table plus one current-head table per identity initially:

- `mission_revision`, `mission_head`;
- `branch_revision`, `branch_head`;
- `strategy_revision`, `strategy_head`;
- `context_revision`, `context_head`;
- `session_revision`, `session_head`;
- `candidate_revision`, `candidate_head`.

Every revision has a stable typed ID, positive monotone revision, canonical
serialized payload and digest, predecessor/successor provenance, creation
actor/Session/Evidence where applicable, authorization binding, and immutable
terminal history. Head changes occur only in the same project commit as their
transition row.

A target Strategy revision owns one progressive decision capsule containing the
selected action, exact next-unit reference or exact no-unit reason, concise
rationale, Evidence basis, decisive discriminator, expected decision
consequence, stop or reconsideration condition, output contract, and exact
Branch fingerprint. A redirect additionally names the exact successor target
and changed leverage. Ordinary continuation authors only the selected unit;
material alternatives and rejection bases are required only for qualification,
portfolio rebalance, contested decisions, cursor change, or otherwise
unreconstructable rationale. No-unit, qualification, rebalance, or contested
decisions additionally author a bounded eligibility frontier. Context and
Session bind the capsule digest. There is no WorkUnit identity or table.

Mission owns an unresolved-decision-bundle ceiling. A Session uses exactly one
closed function value: `branch_generation`, `construction`, `falsification`,
`normalization`, `collision`, `source_work`, `review`, `recombination`,
`synthesis`, `strategy_work`, `admission_preparation`, `qualification`, or
`calibration`.
`branch_work` and `mission_support` are mutually exclusive topologies, not
Session functions.

Retain every historical Mission, but enforce at most one effective active
autonomous Mission for one project and coordination epoch. Draft, shadow,
paused, closed, and historical Missions may coexist; none is another live
coordinator. One Mission may authorize multiple proof programs, Branches, and
Sessions within its exact scope. Each Strategy revision binds exactly one
Branch revision, and each Branch has one current project Strategy head and
disposition; competing current dispositions fail atomically.

Every `branch_work` Context binds the exact project baseline, proof-program,
Branch, Strategy, Mission, planned-Session, and ready-unit revisions/digests.
Its Session binds the same tuple, the Context revision, and either every frozen
Candidate revision under review or an explicit no-Candidate value. Every
`mission_support` Context and Session instead binds the exact project baseline,
Mission, support-function, and planned-Session revisions/digests plus explicit
absent proof-program/Branch/Strategy/ready-unit owners. It may bind exact
proof-program, Branch, or Candidate input references for source, review, or
recombination work without making them owners. The
project baseline includes the canonical revision/digest. A
head advance in any bound identity makes the old pair historical or stale
according to its declared invalidation rule; it never silently retargets it.

Mission may authorize Branch or Candidate creation but never owns or deletes
those identities. They survive Mission closeout. Closing, expiring, revoking,
or superseding a Mission cannot by itself refute, archive, make dormant, or
supersede a Branch; only Strategy or Admission may perform its separately
authorized disposition or mathematical transition.

[Private operational or separate-project material omitted.]

### Evidence

- `blob` - SHA-256, length, media/encoding, integrity/availability, logical CAS
  path, first/last verification, and quarantine state; no mathematical grade.
- `evidence_item_revision`, `evidence_item_head` - one evidentiary act/package,
  subtype, subject, exact scope, rigor, limitations, non-inferences, security,
  retention, and canonical effect `none`.
- `evidence_blob` - ordered role binding from Evidence revision to Blob.
- `provenance_event` - origin/activity/agent/tool/input/transformation/custody.
- `independence_disclosure` - model, prompt/Context exposure, method, sources,
  implementation, environment, and shared-intermediate correlation.
- `evidence_relation` - successor, correction, reproduction, review,
  duplication, dispute, resolution requirement, and consumer-owned use edges.
- `closure_manifest` - typed root digest and exact transitive member set.
- `deletion_directive` and `evidence_tombstone` - separately authorized
  security/legal deletion; inactive in the initial build except validation.

Distinct reviews or executions may be distinct Evidence items sharing one
Blob. Copying the same bytes between Git and CAS does not create another item.

Target qualification subtypes use these same Evidence owners for immutable
preregistration, counterfactual Strategy proposals, `as_of_decision_key`,
`later_outcome_key`, answer-key verification, collision findings, independent
review, exposure provenance, and qualification readback. Post-settlement
resolution requirements are typed Evidence relations whose mathematical
trigger is authored and whose mechanical status is derived. Qualification keys
remain benchmark-local and have canonical effect `none`.

### Session accounting and cross-boundary records

- `reservation` - worst-case Mission resource reservation and lifecycle.
- `session_settlement` - exactly-once semantic aggregate, Attempt references,
  charge basis, release/conversion, and command binding.
- `attempt_reference` - Workstation-owned Attempt ID, intent/result envelope
  digests, observed lifecycle, and settlement state; not copied raw telemetry.
- `outbox_intent` and `inbox_receipt` - inactive, typed, idempotent boundary
  records that become effective only at Orchestration Cutover.

### Alerts and Admission preparation

- `alert_event`, `alert_scope`, `alert_delivery_intent`,
  `alert_acknowledgement`, `hold`, and `hold_resolution` - append-only
  proof-neutral control state. Delivery Attempts remain Workstation-owned.
- `admission_case_preparation`, `admission_objection`,
  `admission_review_binding`, and `admission_decision_binding` - procedural
  preparation and exact Evidence/delta digests. A final binding is a projection
  of the incumbent canonical decision, never another verdict.

No mutable status field may overwrite the immutable history needed to
reconstruct authorization, Evidence, accounting, correction, or Admission.

## 6. Package and API design

Cards 1-10 extend
`systems/mathematical_research/packages/research_core/research_core/` without
creating another package or service. Implemented inactive modules are:

- `workspace_paths.py` - root validation and logical path containment;
- `workspace_schema.py` - migrations, schema digest, and connection profile;
- `workspace_store.py` - read models, writer epoch, transaction boundary,
  project commits, idempotency, and integrity verification;
- `workspace_commands.py` - closed typed commands and semantic validation;
- `mission_model.py` - Mission authorization/control, subset proofs, Strategy,
  Session, Context, Candidate, holds, and accounting domain rules;
- `evidence_store.py` - staging, CAS installation, Evidence records, closure,
  quarantine, scrub, and selected compatibility import;
- `workspace_recovery.py` - backup, restore, reconciliation, takeover, and
  verified-read-only recovery;
- `migration_executor.py` - exclusive side-by-side offline migration,
  durable attempt receipts, and exact-source/exact-commit crash
  reconciliation;
- `admission_preparation.py` - exact case preparation and canonical decision
  rebind with no canonical writer;
- `campaign_compatibility.py` - one-way Campaign-v4 observation/replay and
  post-cutover read-only projection;
- `attempt_contract.py` - inactive Workstation intent/result envelopes, retry,
  late/unknown-effect, and semantic-settlement validation; and
- `operator_views.py` - deterministic Now, Attention, Digest, Closeout, and
  drill-down projections; and
- `observability.py` - closed safe event/metric catalogs and an injected
  observer boundary whose failure cannot influence workspace authority.

Existing pure Gate-A functions remain reusable and source-class aware. The
live schema is versioned separately from the immutable synthetic fixture; the
fixture is not silently upgraded in place.

The target adds one proof-neutral qualification controller inside the existing
package boundary. It composes Mission, Context, Session, Evidence, Attempt, and
writer APIs and binds configuration, manifest, arm, packet, exposure, custody,
stage, eligible-set, and case-barrier digests. It is not a service, scheduler,
truth ledger, Strategy owner, or separate validator entrypoint. A typed
collision-Evidence constructor validates the closed identity values
`literal_duplicate`, `suspected_nontrivial_equivalence`,
`known_variant_within_declared_horizon`,
`materially_distinct_within_declared_horizon`, and `unresolved`, while keeping
`target_restatement` on the separate composition/circularity axis. Only
`literal_duplicate` may enter the existing identity-resolution path.

The target also adds one pure research-control projection reused by dispatch
gating, operator views, and recovery, plus a typed
`purported_complete_route` intake. That intake first preserves the artifact and
then atomically persists the existing A1 hold; it validates packaging, not
mathematical truth, and missing clerical enrichment cannot delay preservation.

The first API is a Python package API used by tests and the coordinating Codex
task. A public CLI, HTTP service, daemon, or GUI is not authorized. If an
operator tool later becomes necessary, it must follow the repo tool handshake,
reuse these APIs, and receive separate activation review.

### Command envelope

Every mutation includes:

- stable command ID and authenticated actor/role;
- exact command kind and normalized request digest;
- project and writer epoch;
- exact physical workspace-root identity;
- Mission and authorization/control revision where applicable;
- expected object revisions and expected project commit/root digest;
- exact canonical authority vector;
- requested effect and explicit `canonical_effect = none`; and
- for restrictive commands, monotone permission reduction data.

[Private operational or separate-project material omitted.]

Same ID, actor, and digest returns the original result. Same ID with changed
content or actor is an integrity conflict. Stale expansive commands fail.
Restrictive pause, stop, A1, A2, and B commands must win before any later launch
permit can commit.

## 7. Mission, Context, Session, and Attempt semantics

### Context and Session creation

Preallocate the Session ID and freeze its planned contract. Before reservation,
validate the closed Session function, topology, selected ready-unit digest when
`branch_work`, explicit absent owners when `mission_support`, and the derived
unresolved-bundle ceiling. Broad generation fails closed at the ceiling while
exact debt-clearing work remains eligible. In one transaction:

1. validate Mission authorization and the topology-specific Strategy/Branch or
   support-function scope;
2. reserve worst-case Mission budget;
3. validate the exact project baseline and the topology-specific proof-program
   revision or explicit no-program owner plus any exact input references;
4. create the exact Context revision bound to the planned Session digest and
   its topology-specific Mission/Strategy/Branch/project/program/ready-unit or
   explicit-absence revisions;
5. create the initial Session revision bound to that Context and the identical
   revision tuple;
6. advance Mission control and the project commit; and
7. record the transition and idempotent result.

Neither Context nor Session may become live with a dangling or floating peer.
One Session has one role, one question, one Context, one output contract, one
authorization, and one disposition. A pass, wave, or campaign display is a
derived grouping of sibling Sessions. Synthesis or recombination is a successor
Session when its role, question, Context, or output contract differs.

Historical replay, known-mathematics qualification, and Card-13 shadow trials
use `mission_support`. Any proposed Strategy choice is counterfactual Evidence,
not a live transition. Each arm seals a pre-output next-unit selection before
Attempt dispatch and a separate post-output disposition after that arm's output
but before cross-arm comparison or master reveal. Card 14 may observe an actual
Branch Strategy, but the qualification controller cannot copy or apply it.

### Execution envelope

Before Mission cutover, live work remains Campaign-v4-coordinated and may only
be observed or replayed in the workbench. Mission cannot create an effective
execution intent.

The cutover-capable interface is a typed, digest-bound
`ResearchSessionExecutionIntent` containing Session/Context/Mission revisions,
exact source/code baselines, role/question/output contract, allowed tools and
network/provider scope, resource ceiling, cancellation semantics, and result
schema. Workstation Control returns a typed `ResearchAttemptResultEnvelope`
with Attempt identity, lifecycle, exact input/output/receipt digests, raw
measurement references, and unknown-effect flags.

Workstation Control is the sole owner of Attempt state. Mathematical Research
records only references and semantic settlement. Multiple retries remain one
Session only when the semantic contract is byte-identical. Unknown launch or
cancellation state remains fully reserved and blocks blind retry. Late output
may become Evidence but cannot advance Strategy.

Native Codex subagents are the default future workers, but no current
interactive call is fabricated as a recoverable Attempt. A Workstation-owned
Attempt adapter must exist and pass recovery/cancellation/settlement tests
before autonomous Mission cutover.

## 8. Evidence ingestion, closure, and retention

Evidence ingestion is a two-boundary protocol, not a distributed transaction:

1. create an isolated same-volume staging directory;
2. stream bytes while computing SHA-256 and byte length;
3. validate size, path, media, provenance, security, and quarantine rules;
4. flush and atomically install without overwrite under the digest path;
5. verify any already-existing digest object byte-for-byte;
6. commit Blob, Evidence, provenance, and relation metadata in SQLite; and
7. make the Evidence revision `verified_available` only after closure checks.

Crash before install leaves removable staging. Crash after install but before
metadata may leave a safe orphan. A committed visible reference to an absent
blob is forbidden. Same digest path with different bytes is an A2 integrity
freeze.

A frozen closure manifest binds exact Candidate, Mission, Session, Context,
Evidence revisions and blobs, dependencies and composition, source/circularity
audits, reviews and objections, correlation disclosures, code/environment,
omissions, conflicts, and canonical pre-state. Completeness is only for the
declared contract and never means correctness.

Initial retention deletes no committed research Evidence automatically.
Quarantined or secret-bearing material cannot enter ordinary CAS retrieval,
Contexts, worker prompts, Admission, views, or normal backups. `artifacts/**`
is never bulk imported. Historical sources/receipts are projected first and
only explicitly selected, provenance-checked bytes may be sealed.

For a strict qualification case, every arm is dispatched before the coordinator
sees semantic output. Every arm's pre-output next-unit selection is already
sealed; after execution, every arm seals worker output and a distinct post-output
disposition before the coordinator, another arm, or the reviewer receives any
result or master content. Master reveal is a later authorized disclosure event
after the case-level barrier. Early reveal, cross-arm contamination, or
unrecorded exposure invalidates the protocol for that configuration.

## 9. Operator controls and alerts

The primary Codex task is the sole normal semantic control surface. The writer
accepts closed typed commands for read, preview, pause-after-checkpoint,
drain-then-pause, stop-now, narrow-scope, resume, exact hold resolution, B-option
selection, authorization revision, and closeout. `Okay`, `seen`, reactions, and
generic `continue` are acknowledgement only.

[Private operational or separate-project material omitted.]

For a mutation, the store also reconstructs the exact deterministic first-screen
task presentation and current Mission snapshot and issues a sealed
`OperatorCommandCapability`. The capability carries the authorization
`control_revision` as its issuance floor and the Mission `control_revision` as
the current head; the floor may be lower but never higher. A pure command
validation made from caller-created state cannot cross the persistence
boundary. The writer accepts only a capability-bound validation and rechecks
its project, actor, root, writer epoch, commit/root/canonical preconditions,
Mission and revisions, exact current authorization, target, task-view digest,
and complete open-hold state. Any intervening non-replay commit makes the
capability stale.

Derived operator views are:

- **Now:** Mission, objective, current question, active Session functions,
  selected ready unit and rationale, meaningful change, unresolved-bundle
  occupancy/ceiling, alert state, consumption/ceiling, checkpoint, and exact RH
  proof status;
- **Attention:** open A1/A2/B before unbatched C;
- **Digest:** daily and closeout survivor/falsifier/dormancy/no-inference and
  resource summary with exactly one recommended next action;
- **Drill-down:** Branch/Strategy, Candidate genealogy, Session/Attempt,
  Evidence/independence, budget/provider, recovery, and mathematical audit.

Every view declares `authority_class = derived_read_only`, exact source
revisions, generated time, redaction class, and freshness. There is no RH proof
probability or completion percentage.

The same projection distinguishes `ready_unallocated`, dormant, superseded,
Mission hold, Session stop, and No-Result. `redirect` is presentation only: it
resolves to continuation/reallocation for a stable Branch fingerprint or to the
existing successor/supersession transition for a material change. It is never a
stored lifecycle state.

Alert types remain A1, A2, B, C, and D. For A1/A2/B, the source transaction
persists the trigger, hold/fence, frozen closure, and immutable delivery intent
before any notification Attempt. Notification failure leaves the scope safely
held. A2 scope is dependency-based rather than automatically global. A1 shows
safe identity/digest/scope/uncertainty first; full proof bytes require an exact
sensitive Context authorization. The command is `resolve A1 hold`, never
`release A1`.

Alert origination is its own `persist_alert_bundle` transaction bound to the
exact issued bundle. A later acknowledgement writes one immutable
`alert_acknowledgement` row and does not resolve the hold. A hold resolution is
a different transaction: inside the writer transaction the store rechecks the
persisted alert class, event, scope, closure, target, open lifecycle, remaining
hold set, and A2-over-A1 precedence. A caller-supplied control snapshot cannot
substitute for that persisted state. The package enforces exact class/summary
pairing, but Cards 1-10 do not derive A1 mathematical strength automatically
from Candidate or proof content.

[Private operational or separate-project material omitted.]

## 10. Admission preparation and canonical rebind

The workspace may prepare a draft case containing exact Candidate/Evidence
versions, statement/hypotheses/domain/normalization, dependency composition,
circularity and prohibited-input audit, applicable counterexamples, source
maps, independent reviews, objections, non-inferences, and an allowlisted
canonical delta preview.

The Admission decision owner is separately authorized and cannot be the sole
author/reviewer. Mechanical validators, worker votes, Mission, Strategy,
Session, Evidence volume, or publication status cannot decide truth. A full RH
proof/disproof case always stops for the human discussion boundary before any
canonical commit.

The incumbent whole-document transaction commits independently. After success,
the workspace verifies the exact post-state and appends a rebind transition.
If rebind fails, canonical state wins and affected workspace objects remain
stale and blocked. Admission is not rerun. If live bytes match neither expected
pre-state nor post-state, recovery enters `reconciliation_required`.

## 11. Recovery, backup, and migration

Writer lifecycle is:

```text
offline -> recovering -> verified_read_only -> takeover_pending
        -> active(writer_epoch) -> draining -> quiesced -> offline
```

Any integrity, capacity, or reconciliation failure enters
`blocked_read_only`. Recovery never jumps directly to active and never resumes
a Mission automatically.

Startup verifies schema/migrations, SQLite integrity and foreign keys,
revisions/heads/journal/root digest, canonical bindings, active/frozen Evidence
closure, nonterminal Sessions, Attempts, reservations, spending, alerts, and
inactive inbox/outbox records. It rebuilds views and requires explicit
activation. Writer takeover requires proof that the old writer cannot still
write and creates a new fencing epoch. An online backup taken while a writer is
active is permanently classified inspection-only. A quiesced restore may
prepare a takeover plan after internal checks and persisted fence Evidence, but
Cards 1-10 have no independently verified external fence. Their confirmation
path therefore fails with `takeover_external_fence_unavailable` and cannot mint
a `TakeoverPermit`.

One backup is a bound set: SQLite online-backup image, schema/application and
writer epoch, project commit and transition head, canonical path/commit/digest,
required Evidence inventory/root, verified blob copy, integrity result, and
restore-test result. Restore is side-by-side, verified read-only, re-applies
security deletion directives, reconciles external effects, and selects the new
root atomically only after explicit takeover. Keep multiple generations and
never prune the last complete restore-tested set.

Migrations are versioned exclusive pre-start work with a verified backup,
stable cross-process lease, durable attempt receipts, database-owned
`migration_execution` marker, fail-closed checks, empty-to-head and
supported-old-to-head tests, and coherent rollback or forward fix. Restart
reconciliation accepts only exact source or exact committed-target state,
finishes a uniquely determined commit, and refuses ambiguity. There is no
startup auto-migration, live-root selection, dual write, or automatic downgrade.

## 12. Observability and security

Structured events include command accepted/rejected/replayed; project commit;
writer epoch/lifecycle; SQLite busy/checkpoint/integrity; CAS stage/install/
verify/quarantine/scrub; Evidence closure; reservation/settlement; Attempt
reference/reconciliation; Context staleness; alert/hold/delivery intent;
backup/restore/migration; and compatibility divergence.

Metrics include transaction latency/conflict/busy counts, WAL size and oldest
reader age, CAS bytes/orphans/corruption, Evidence closure failures, reservation
utilization, unsettled/unknown Attempts, stale Context counts, open urgent
holds, recovery duration, backup age/coverage, and projection freshness.

The inactive implementation supplies these through an injected observer. Its
default sink is no-op and qualification may use an in-memory capture sink.
Attributes use a closed safe allowlist; arbitrary prose, proof bytes, prompts,
worker outputs, credentials, and nested payloads are rejected. Observer failure
cannot change the owning operation. No persistent sink, exporter, daemon, or
external alert transport is configured in Cards 1-10.

Logs never contain proof bytes, prompts, worker outputs, credentials, secret
values, restricted sources, or raw personal data. IDs, digests, safe reason
codes, classifications, and logical paths provide correlation. Sensitive
Evidence requires least-disclosure Context authorization and safe local
readback. An unknown-visibility remote cannot receive sensitive canonical or
Evidence material.

Qualification custody additionally records curator, key verifier, decision-key
reviewer, worker, coordinator, and adjudicator exposure relationships. No actor
or Context may occupy incompatible roles for one case. Only master digests enter
ordinary workspace closure before reveal; restricted bytes remain in the
separate authenticated custody owner.

## 13. Compatibility and cutover

### Before Workbench Activation

All work uses disposable roots and synthetic/historical fixtures. No live
project state is created.

### After Workbench Activation but before Orchestration Cutover

Immediately after Card 11, Campaign v4 remains the sole coordinator and the
`pre_cutover_observer` workspace contains only its activation binding, one
Campaign compatibility observation, and the exact administrative closure. It
contains no Branch, Strategy, Candidate, Context, Session, Attempt,
reservation, inbox, or outbox record and cannot dispatch.

Only a later separately authorized pre-cutover operating mode may record the
broader Branch, Strategy, Candidate, ordinary Evidence, or operator families.
It still cannot create effective Mission-authorized Sessions, write outbox
launch intents, dispatch, or copy Campaign fields into the Mission ontology.

Card-13 qualification may use disposable or shadow `mission_support` Sessions
and counterfactual Strategy Evidence before cutover. Those Sessions have no
effective Mission launch authority and cannot become Mission coordination. The
primary qualification coordinator may submit only the fully preregistered arm
set through the single Workstation-owned Attempt adapter on behalf of those
Sessions. It cannot select successors, revise the arm set after semantic output,
or create live Strategy. Nonsecret mechanics and dry runs complete before
one-shot restricted holdouts are exposed.

### Admission Pilot

Use one honest Candidate only. The pilot must prove frozen closure, independent
review, objection disposition, allowlisted delta, explicit authorization,
canonical transaction behavior, exact post-state, and rebind/stale handling.
No candidate means the gate waits.

### Orchestration Cutover

Require Campaign idle/quiesced, restore-tested recovery, Campaign epoch fenced,
one Mission writer epoch, native Attempt adapter, complete accounting and alert
semantics, task-only operator usability, and explicit approval. Run one small
Mission first. Failback is explicit: fence Mission, reconcile every Attempt,
then reactivate Campaign under a new exclusive epoch.

Historical Campaigns become immutable Evidence references and derived
compatibility views, not automatic Branches. Protocol Runner remains optional
until a later comparative qualification.

## 14. Build cards

Every card uses disposable state roots unless its gate explicitly says
otherwise. Each card must update current-truth docs only for behavior that
actually exists and must preserve unrelated worktree changes.

### Card 0 - Promotion and trace baseline

- **Outcome:** durable parent architecture, ADR, protocol/qualification names,
  subsystem blueprint, dependency matrix, and exact present-truth boundary.
- **Owned surfaces:** documentation only.
- **Acceptance:** semantic-obligation forward/reverse review, docs validators,
  no code/runtime/math/provider changes.
- **Stop:** any conflict with the sole canonical state, Campaign incumbent, or
  Reference Qualification evidence.

### Card 1 - Paths, schemas, and immutable domain model

- **Outcome:** `WorkspacePaths`, closed live schemas, typed IDs/revisions,
  canonical serialization, schema digests, and disposable-root fixtures.
- **Dependencies:** existing strict JSON, authority vectors, Gate-A domain
  types, repo path/security standards.
- **Acceptance:** Windows/Linux containment attacks, no sync/Git/artifact root,
  schema parity, round-trip determinism, no public command or live root.
- **Non-goal:** persistence mutations or identity migration.

### Card 2 - SQLite writer, commits, fencing, and idempotency

- **Outcome:** connection profile, migrations, sole writer API, immutable
  revisions/heads, project commits/root digests, transition journal,
  command-result replay, writer lifecycle/epochs.
- **Acceptance:** duplicate/stale commands, two-writer fencing, crash before/
  during/after commit, long-reader WAL pressure, disk-full, integrity mismatch,
  and proof that canonical bytes never change.
- **Stop:** any need for network DB, multiple semantic writers, or direct SQL
  from controller/UI/worker.

### Card 3 - Evidence CAS, provenance, closure, and quarantine

- **Outcome:** staging/install/verify pipeline, Blob/Evidence/provenance/
  independence/use records, closure manifests, scrub, quarantine, selected
  compatibility projection.
- **Acceptance:** pre/post-install crashes, same-digest conflict, orphan
  recovery, missing/corrupt blobs, dedup without provenance collapse, secret/
  traversal/archive attacks, no bulk artifact import, no canonical effect.
- **Stop:** ordinary CAS availability cannot precede the same-command committed
  metadata and closure, or Evidence identity would duplicate canonical sources/
  receipts. A digest-verified physical install may persist safely as
  `installed_pending_metadata` for store-derived orphan reconciliation; it is
  not ordinarily readable or available Evidence.

### Card 4 - Mission, Strategy, Context, Session, Candidate, and accounting

- **Outcome:** six workbench identity repositories, human root/expansion and
  restrictive-descendant authorization, control revisions, atomic Context/
  Session creation, reservations, settlement, holds, anti-loop dispositions.
- **Acceptance:** one Session cardinality, subset proofs, no ceiling reset,
  at most one effective autonomous Mission per project/epoch, exactly one
  Branch per Strategy and one current project disposition per Branch, one
  Mission spanning only its authorized programs/Branches/Sessions, exact
  Context/Session Mission/Strategy/Branch/project/program/planned-Session and
  frozen-Candidate-or-explicit-none topology, Branch/Candidate survival after closeout,
  restrictive control wins, stale Context blocks, retry identity rules,
  terminal immutability, exactly-once settlement, no provider/Attempt cloning.
- **Non-goal:** live Mission dispatch.

### Card 5 - Operator views, commands, alerts, and safe presentation

- **Outcome:** deterministic Now/Attention/Digest/Closeout/drill-down views;
  typed read/restrictive/expansive commands; A1/A2/B/C/D events and holds;
  task-only presentation packets.
- **Acceptance:** freeze-before-notify, acknowledgement is not resolution,
  scoped A2, A1 safe summary and sensitive-handle behavior, stale views cannot
  command, anti-spam/dedupe, no `admit`/`promote`/`publish`/math `refute` command.
- **Non-goal:** external notification transport, publication, or automatic
  mathematical-strength classification of A1 Candidates.

### Card 6 - Backup, restore, recovery, and migrations

- **Outcome:** bound backup sets, side-by-side restore, CAS closure inventory,
  verified-read-only recovery, Attempt/reservation reconciliation, explicit
  writer-fence planning, fail-closed takeover confirmation pending a future
  external fence, and crash-reconcilable offline migrations.
- **Acceptance:** unclean reboot, stale/corrupt/incomplete backup, newer
  canonical state, old-writer ambiguity, late results, unknown cancellation,
  no auto-resume, restore cannot change canonical truth.
- **Stop:** no proven fencing or complete restore-tested Evidence set.

### Card 7 - Campaign compatibility and shadow operation

- **Outcome:** one-way Campaign-v4 observation/replay, exact identity mapping,
  compatibility projections, digest-bound historical-v4 fixture replay,
  divergence diagnostics, and read-only shadow Mission rendering.
- **Acceptance:** 100 percent mapped incumbent fields and meanings, no Campaign
  mutation, no Mission launch, no inferred Branch creation, historical replay
  parity, Reference Qualification remains inert.
- **Stop:** unexplained semantic loss or any dual coordinator/write path.

### Card 8 - Admission preparation and canonical rebind simulation

- **Outcome:** procedural case preparation, Evidence/objection/review bindings,
  allowlisted delta preview, incumbent transaction adapter in simulation, and
  post-state rebind/stale behavior.
- **Acceptance:** failed case changes zero canonical bytes; successful fixture
  changes only the expected historical delta in a disposable copy; rebind
  failure preserves canonical result and blocks workspace; Mission cannot own
  the decision.
- **Non-goal:** live Admission Pilot or the full Lock-8 semantic Admission gate;
  this card prepares and simulates a case but does not classify mathematical
  completeness or decide a verdict.

### Card 9 - Workstation Attempt contract and inactive adapters

- **Outcome:** `ResearchSessionExecutionIntent` and
  `ResearchAttemptResultEnvelope` schemas, Workstation owner mapping,
  cancellation/late/unknown/retry/settlement fixtures, and inactive inbox/
  outbox persistence.
- **Acceptance:** no provider launch, raw telemetry stays Workstation-owned,
  retries preserve semantic identity, unknown effects block, late Evidence
  cannot advance Strategy, existing remote profiles remain unchanged.
- **Stop:** adapter would become a second scheduler or current native calls
  would need fabricated Attempt state.

### Card 10 - Inactive integrated qualification

[Private operational or separate-project material omitted.]

### Cards 1-10 implementation status

The inactive package implementation now exists inside `research_core`, including
`attempt_contract.py`, `migration_executor.py`, `observability.py`, and
`test_inactive_workspace_integration.py`, whose disposable-root scenario
repeats three times. The sole writer retains a
digest-bound complete Mission source snapshot so authorization and auxiliary
transition inputs remain store-owned rather than caller-reconstructed. It has
no configured live root or public command and cannot launch a Mission, mutate
Campaign v4 or canonical mathematics, contact a provider, or publish.
Operator presentation requires a store-issued, source-bound snapshot; active
writer backups are inspection-only; and the recovery seam cannot issue a
takeover permit until a later gate supplies independent external fencing.
Alert origination, acknowledgement, and resolution are separate transactions;
historical Campaign replay accepts only strict digest-bound v4 fixtures; and
Card 8 remains procedural preparation rather than semantic Admission authority.
Automatic A1 mathematical-strength classification is deferred, so this package
must not be described as making Locks 1-9 fully operational.
`WORKSPACE-INACTIVE` remains the repeatable qualification boundary. Its
[recorded pass](../../Operations/Receipts/Research_Workspace_Cards_1_10_Qualification_2026-08-05.md)
applies only to the executable inactive scope at commit `0000000…`; deferred
live clauses and Cards 11 and later are not qualified.

### Pre-Card-11 inactive discovery-fitness prerequisites

This is a new inactive/disposable checkpoint and does not retroactively extend
Cards 1-10 or their receipt.

- **Outcome:** implement the progressive Strategy/ready-unit schema,
  topology-specific Context/Session binding, closed Session functions,
  resolution-requirement Evidence, derived decision-bundle backpressure,
  qualification and collision validation, shared research-control projection,
  custody and case-barrier mechanism, representative operator/recovery goldens,
  and typed A1 route intake.
- **Corpus boundary:** freeze the corpus contract, selection rule, feasibility
  checks, exposure provenance, and custody mechanism here. Actual restricted
  masters freeze only immediately before Card 13 consumes them.
- **Acceptance:** disposable roots only; migration parity; no live root,
  Mission coordination, provider action, Campaign mutation, canonical effect,
  benchmark result, or proof claim.
- **Decision:** return a separate inactive qualification readback. Do not cross
  Card 11 automatically.

#### Implementation blueprint

The checkpoint is one versioned extension of the existing `research_core`
package and its sole `WorkspaceStore` writer. It does not create another
service, scheduler, queue, validator entrypoint, truth store, Evidence store,
or WorkUnit identity.

Compatibility is explicit. Mission documents using schema v2 remain readable
under their exact Cards-1-to-10 contract. The discovery-fitness model uses
Mission schema v3. The immutable Gate-A synthetic workbench fixture remains a
separate schema-v1 artifact and is not rewritten. SQLite advances to schema v3
only because the existing `evidence_relation` constraint must admit the typed
`resolution_requirement` relation; Strategy, Context, and Session continue to
use the existing immutable JSON revision tables.

Resolution-requirement scope is structured canonical JSON. The relation runs
from exact settled-Session output Evidence to exact typed requirement Evidence
and records the Session identity, one closed requirement kind, the authored
trigger basis, and exact subject scope. A later exact satisfaction use-edge
targets that requirement. Resolution status is derived from those immutable
relations; no mutable `resolved` flag, decision-bundle object, or debt queue is
stored. The closed requirement-to-Session-function map is:

- normalization -> `normalization`;
- collision -> `collision`;
- source -> `source_work`;
- review -> `review`;
- synthesis -> `recombination` or `synthesis`; and
- strategy -> `strategy_work`.

At the Mission unresolved-bundle ceiling, `branch_generation` and every other
unbound assignment are ineligible. Only a Session that binds an exact current
unresolved requirement and matches this map may clear debt. This is a
mechanical dispatch constraint, not a mathematical prioritization judgment.

Qualification custody is metadata-only in this checkpoint. Closed custody
modes are `strict_external`, `prompt_withheld`, and `unblinded`.
`strict_external` requires a separately authenticated or human external
attestation; package-local process seals cannot establish it. Stored material
is limited to digests, opaque attestation references, role/exposure bindings,
and excluded worker horizons. Restricted masters, answer keys, decryption
material, credentials, paths, URLs, and secret-bearing free text remain
outside the repository, workspace, CAS, inherited transcript, and worker tool
horizon. Pre-Card-11 validates the stage and case barrier but never reveals a
master.

Typed `purported_complete_route` intake reuses the existing two-owner path. It
first installs and commits a minimal exact Evidence closure, then derives and
persists the existing A1 alert, task-only delivery intent, and hold. The shared
research-control projection derives `a1_intake_incomplete` and zero-launch when
the Evidence commit exists without its matching hold, allowing deterministic
recovery without pretending the two command families are one transaction.
Quarantined bytes remain quarantined and cannot be described as ordinary
committed Evidence.

The build order is:

1. **P11-A - versioned domain contract.** Add Mission schema v3, the progressive
   Strategy decision capsule and digest, the explicit Mission unresolved-bundle
   ceiling, the two Session topologies, the accepted closed Session functions,
   and exact ready-unit binding while preserving explicit v2 reads.
2. **P11-B - resolution Evidence and migration.** Add the typed relation and
   structured scope constructors, SQLite migration 0003, exact preservation of
   existing rows, and derived satisfaction semantics.
3. **P11-C - shared research control.** Build one immutable projection over a
   pinned source snapshot, deriving Strategy/ready state, Context freshness,
   unresolved bundles, ceiling/backpressure, exact debt eligibility, holds,
   reservations, A1 completeness, and ambiguity.
4. **P11-D - control consumers.** Bind atomic Context/Session creation and
   inactive Attempt validation to the projection; make operator presentation
   and recovery consume the same projection and retain zero-launch recovery.
5. **P11-E - collision and qualification.** Add the typed collision Evidence
   constructor/merge gate and the proof-neutral qualification manifest,
   custody, arm-seal, stage, and case-barrier contracts.
6. **P11-F - complete-route intake.** Compose existing CAS/Evidence and A1
   mechanisms with deterministic replay and crash-window reconciliation; do
   not invoke Admission or classify mathematical strength.
7. **P11-G - inactive qualification.** Run focused migration, writer, CAS,
   projection, operator, recovery, custody, collision, intake, and three-replica
   disposable integration tests, then attest zero live-root, Mission,
   provider, Campaign, canonical, benchmark, and proof effect.

Qualified-inactive readback as of 2026-08-06: P11-A through P11-G exist inside
`research_core` and are qualified under the separate
`WORKSPACE-PRE-CARD11-INACTIVE` target at exact pushed commit
`0000000000000000000000000000000000000000`. Mission v2 remains readable,
migration 0003 is additive, and the Cards 1-10 target and frozen receipt remain
unchanged. The separate
[pre-Card-11 receipt](../../Operations/Receipts/Research_Workspace_Pre_Card_11_Inactive_Qualification_2026-08-06.md)
is inactive software evidence only; it does not cross Card 11, authorize Cards
11-16, or alter any mathematical authority.

Each card updates present-truth documentation only after its behavior exists.
The final readback remains a separate pre-Card-11 receipt and verification
target; it neither edits nor extends the Cards-1-to-10 qualification receipt.

### Card 11 - Workbench Activation Gate, separately authorized

- **Outcome:** create exactly one live project-owned workspace in
  `pre_cutover_observer` mode. The workspace is writable only through its sole
  writer, while canonical mathematics is read-only and Campaign v4 remains the
  sole coordinator. Import only the exact approved compatibility observation,
  use one bounded writer epoch, and close that epoch quiesced. Recovery's
  `verified_read_only` lifecycle remains a distinct sealed-restore state and is
  never reused as the live-writer mode.
- **Acceptance:** explicit reviewed plan/readback, restore point, no Mission
  dispatch, no outbox launch, `strategy_record_count = 0`, exact canonical
  program/portfolio source projection, collision-horizon and decision-bundle
  views, clean and ambiguous restart behavior, operator comprehension, and
  rollback proven.
- **Stop:** any drift, unexplained import, competing writer, or authorization
  ambiguity.

#### Card 11 authority and mode contract

Card 11 changes storage availability, not mathematical or coordination
authority. The three independent axes are:

1. `research_state.json`, the Campaign-v4 slot, and the Research Protocol are
   read-only, digest-bound source inputs reverified before and after activation;
2. Campaign v4 remains the sole semantic coordinator and the workbench cannot
   create an effective Mission-authorized Session or execution intent; and
3. after provisioning initializes the store, authoritative source SQLite/CAS
   application state may change only through one writer whose persisted,
   integrity-bound operating mode is `pre_cutover_observer`.

The operating mode is part of the workspace metadata, command authority,
project-root digest, backup binding, restart verification, and activation
readback. It is checked inside every authoritative transaction. A caller-side
check, missing Attempt adapter, empty outbox, or package convention is not an
acceptable substitute.

Provisioning is one closed authorized operation under the activation lease.
After initialization, the active Card-11 writer admits exactly three named
commands: one research-data mutation, `activate_campaign_observer`; constrained
`release_writer(lifecycle = quiesced)` after complete invariant checks; and
`fail_card11_activation`, whose table ceiling is only writer/capability lifecycle
and the failed/incomplete operation binding. The failure command cannot touch a
research entity, Evidence/CAS byte, reservation, Attempt, inbox, or outbox.

`activate_campaign_observer` deterministically derives the activation binding,
one exact Campaign-v4 compatibility observation, and the minimum complete
administrative closure from the sealed plan and source, and rejects any extra
or missing member. It reuses the existing typed
`CampaignObservation`, Evidence/CAS installation, provenance, and
`ClosureManifest` owners; it does not add a second closure or direct-CAS path.

No general Recovery command family is admitted. After quiescence, the existing
backup/recovery owner may create and verify bound artifacts only; it cannot
mutate the source store, select or resume a restore, or mint another writer.
Mission, Branch, Strategy, Context, Session, Candidate, ordinary Evidence,
Attempt, reservation, Admission, mutating operator, inbox/outbox, provider,
publication, Campaign, and canonical command families are rejected. Ordinary
Evidence reads and all sensitive bytes remain disabled; the sole imported
source is the approved, tracked, pushed, nonsecret Campaign slot. Later cards
must add a new explicit mode and authorization rather than silently widening
this one.

[Private operational or separate-project material omitted.]

The live Card-11 root is the deterministic platform default from Section 4.
An explicit root override remains test-only. No live-root registry or second
selection mechanism is added. The first Windows activation is therefore bound
to:

```text
%LOCALAPPDATA%\VectorMosaic\mathematical_research\projects\riemann_hypothesis\
```

Mathematical Research owns the SQLite/CAS data and the `WorkspaceStore` writer
transaction. The coordinating Codex task owns semantic preparation and human
readback. Workstation Control remains the future owner of Attempts and provider
transport; Card 11 invokes neither.

[Private operational or separate-project material omitted.]

Workstation Control issues or verifies one approval-checkpoint capability bound
to the exact Section-17 pre-activation packet. A raw or caller-authored approval
reference is never proof. The Mathematical Research Card-11 activation
authorizer validates that capability and the principal attestation, then issues
the sole single-use, finite-expiry `Card11ActivationPermit`. The permit binds
actor and role; host and trusted Known Folder base physical identities; exact
relative parent/root suffix; direct-parent identity or expected absence; expected
root absence; exact pushed source commit; canonical, Campaign, and protocol
digests; approved command; compatibility-import manifest; retention and capacity
policy; activation-plan digest; safe assurance-labeled approval checkpoint reference; and
expiry. Replay or cross-host, cross-path, cross-parent, cross-commit, stale,
caller-created, or unapproved use fails. Persist only safe
identity and approval references, never raw credentials, raw OS tokens, secret
values, or approval content. `Card11ActivationPermit` and recovery's
`TakeoverPermit` are non-substitutable.

Cross-process exclusion reuses the kernel-backed lease primitive already owned
by workspace migration execution. Generalize it once into a stable project,
trusted-base-physical-identity, and logical-root-suffix keyed activation lease;
do not add a second lock implementation or retain the migration-ID lock name.
File existence is never authority. The lease is acquired before absent-root
validation, is held through initialization, the one writer epoch,
backup/restore verification, fresh-process restart, final readback, and post-
effect recapture, and is released only after the activation operation has a
terminal outcome.

Before the store exists, atomic creation of the parent-scope `started` receipt
consumes the verified `Card11ActivationPermit` and seals exactly one opaque,
digest-bound provisioning grant. The grant binds the exact module-issued
`HeldActivationLease` proof tied to the live locked descriptor, not a lease-ID
string. It cannot be reminted from the consumed permit. During the same
uninterrupted held-lease operation, the provisioning owner exchanges that grant
exactly once for a one-use `ProvisioningCapability`; a crash or lease loss makes
the grant unusable and leaves the operation incomplete pending a separately
approved recovery/disposition plan. Under the lease, provisioning first creates
or verifies the direct parent and binds its physical identity. The capability
then binds the trusted base, logical root suffix, direct parent, expected root
absence, project, operation, source digests, and expiry. Initialization consumes
it, re-resolves `WorkspacePaths` after root creation, persists the newly created
root's physical identity in the genesis transaction, and returns no generic
writer authority.

After initialization, the store issues one-command/one-use opaque capabilities
only from the exact matching consumed-permit/grant/genesis chain, exact held-
lease proof, created physical-root identity, operating mode, epoch, current
lifecycle, source digests, and expiry.
Their nonces are uniqueness-fenced against replay. Writer claim, each permitted
source mutation, release, and fail-closed transition require the corresponding
capability. A caller-created `WriterLease`, capability, approval reference, or
lease-ID string cannot satisfy the store. The kernel lease serializes the whole
operation; the store capabilities, epoch, and mode are the semantic fence.

#### Crash-reconcilable activation records

The backup/recovery owner uses the single parent-scope activation-control
directory defined in Section 4; it is not a root registry or authority source.
Under the held lease, atomic creation of the unique append-only `started`
receipt consumes the permit ID and seals its sole one-use provisioning grant
before root initialization. Store initialization then performs one genesis
transaction that seals the same project, operation, permit, grant, parent
identity, and newly created physical-root identity. These are ordered, crash-
reconcilable writes, not a false cross-owner atomic transaction.

Restart classifies every bootstrap pair exactly:

- `started` with no root: incomplete and blocked; its grant cannot be exchanged
  after process or lease loss and the permit cannot mint another;
- a partial root: incomplete and blocked;
- an initialized root with no exact genesis seal: incomplete and blocked;
- exact matching `started` and genesis seal: eligible to continue only while
  the same activation lease and permit chain remain valid; and
- any mismatch or extra root: ambiguous and blocked.

The final writer transaction appends an immutable `source_quiesced` record and
releases epoch 1 to `quiesced` atomically. After backup, restore, fresh-process
snapshot, and readback-body verification, the external backup/recovery owner
atomically creates one terminal closeout receipt bound to that source record,
snapshot, backup/restore set, and readback-body digest. Startup acceptance
requires the exact genesis, `source_quiesced`, and `completed` closeout chain.
Missing, `failed`, `incomplete`, or inconsistent closeout means blocked read-
only. A crash never auto-retries, claims a writer, or treats a present root as
accepted; a failed first root requires a fresh separately approved recovery/
disposition plan.

#### Approved compatibility observation and mapping

Card 11 does not convert historical Campaigns into Branches and does not invent
a live Strategy merely to populate a portfolio. One append-only,
digest-bound Campaign observation records:

- the exact repo-relative Campaign-v4 logical source path, pushed commit,
  whole-file digest, schema, and status;
- the exact Research Protocol path and digest;
- the canonical authority-vector digest and project reference;
- the complete field-disposition map, with every Campaign field classified as
  projected, reference-only, or inapplicable in the idle variant;
- the approved source-blob and administrative Evidence-closure bindings; and
- `canonical_effect = none`, `coordination_effect = none`, and
  `mathematical_effect = none`.

The activation import set is exactly the current Campaign-slot source. The
canonical state is bound by authority vector and is not copied into the CAS.
No receipt directory, artifact tree, historical Campaign packet, restricted
master, or unapproved source enters the live workspace.

The initial mapping is exact and zero-inference:
`strategy_record_count = 0`. The idle Campaign creates zero Branch, Strategy,
Candidate, Context, Session, Attempt, reservation, inbox, and outbox records.
Canonical proof programs and the active target remain read-only source
projections with a program/portfolio digest, not workspace Strategy.
The collision horizon and unresolved decision-bundle projection are rendered
explicitly, including honest empty values, without storing a collision ledger,
bundle, or queue.

#### Activation, restart, backup, and rollback choreography

Before any live mutation, freeze one qualification template at one exact clean
pushed commit. The template fixes the plan schema and purpose, approved command,
project and source commit, Campaign/Research-Protocol/canonical-authority/import
bindings, relative suffixes, retention and capacity policies, and every
no-effect/no-live-authority assertion. Instantiate that template as three
distinct exact root-specific activation plans for three distinct fresh
disposable bases. Whole activation plans are not expected to be byte-identical:
each plan and its execution chain have their own operation ID, physical
base/root binding, current principal attestation, creation/expiry times,
review-packet and plan digests, approval subject/request/nonce, and one-use
permit, grant, lease, provisioning, and store-capability identities.

Run those three plans sequentially at the same commit with no retry, retain all
three roots and their control, backup, restore, inspection, readback, and
closeout evidence, and obtain independent review. A failed plan remains
retained failure evidence and fails that cohort; it is not replaced by
rerunning the same root or relabeling another target pass.

The assurance-bound C11-G boundary uses a separate fourth disposable base and
one Card-11-specific parent preauthorization. Mathematical Research freezes the
complete finite, non-executable parent envelope before work. The explicitly
selected mode is either the unchanged native Windows Approve/Reject surface or
lower-assurance task-explicit evidence bound to the same exact parent. The
task-explicit task record stores no raw task content or task-supplied identity
data; the general parent/operation evidence retains the required local host,
principal, SID, root, and absolute-path bindings. The mode explicitly records
that native display, task-author OS identity, and independent task-author review
were not established. The
later `qualify` call
cannot prompt, infer consent, or carry a reusable root token: it fresh-attests
the current process, module-issues the proof that one exact root-specific plan
is a genuinely narrower use of the sole parent slot, rechecks the exact current
parent/subject/proof/plan lineage, and consumes one short-lived capability bound
to the parent checkpoint and descendant proof. Reconstructed proof evidence is
not authority. Any equality, widening, revocation, expiry, replay,
source/principal/path drift, or cross-C11-H use fails before root effect. The
separate cataloged `revoke` command authenticates the token-free parent
reference and asks Workstation Control to write its immutable revocation
checkpoint without a root effect; the broker permits this after expiry but not
after prior revocation or child consumption. This assurance-bound run is not
one of the three software replicas.

[Private operational or separate-project material omitted.]

Workstation Control anchors each live parent with one authenticated global task
claim and one authenticated per-request lifecycle record, then requires exact
authenticated issue/consume/revoke lineage. Missing, duplicated, partially
deleted, tampered, or mismatched state blocks both restart and effect. This
local integrity set does not prevent privileged coherent rollback of the entire
authenticated set to an earlier mutually valid snapshot; that stronger
guarantee needs an external monotonic witness and is not claimed here.

The software cohort and fourth assurance-bound run are closed, non-substitutable
roles. Software plans name only an internal one-shot package harness and use a
package-private issuer fenced to visibly software-test permits. The assurance-
bound parent names only planned `authorize`; its sole strict descendant names the
cataloged `qualify` operator, and the Workstation-backed approval authorizer is
the sole checkpoint/capability/revocation owner for that path. `revoke` is an
owner lifecycle transition, not a second descendant operation or local
revocation assertion. One module-issued preregistration
freezes the manifest's three ordered software slots before execution and
create-exclusive writes an external, fsynced, module-authenticated hash-chain
journal outside every disposable root. The internal execute-next wrapper derives the next slot from
that journal; it accepts no caller attempt or slot selector. Before any software
root effect, the qualification boundary consumes a one-use start capability
bound to the exact journal event, plan, permit, operation, and root. A dangling
start, failure, or terminal cohort blocks every later start in that cohort. The
retained validator reopens the journal and physical roots and their existing
operation, store, control, backup, restore, readback, and closeout owners. Its
retention conclusion is point-in-time evidence, not a permanent filesystem
claim, and its output leaves both C11-G qualification and C11-H authority false.

The live operation is one bounded activation operation containing exactly one
writer epoch:

1. acquire the stable parent-scope activation lease;
2. verify without consuming the approved `Card11ActivationPermit`, pushed
   source, canonical authority vector, Campaign-v4 idle source, Research
   Protocol, trusted absent default root, capacity policy, plan digest, and
   import manifest;
3. atomically create the unique parent-scope `started` receipt, consuming the
   permit ID and sealing exactly one provisioning grant;
4. exchange that grant once under the same live held lease, consume the
   resulting `ProvisioningCapability`, initialize the root, and seal the
   matching grant/genesis record in the bootstrap transaction;
5. claim writer epoch 1 with its store-issued one-use capability in
   `pre_cutover_observer` mode;
6. run `activate_campaign_observer` and persist only the activation binding,
   exact compatibility observation, and required administrative closure;
7. derive the shared Campaign-owned zero-Mission research-control and operator
   projections and prove every forbidden/launch-capable family has count zero;
8. append `source_quiesced` and release epoch 1 to `quiesced` in the final
   writer transaction;
9. create and verify a bound backup and a side-by-side recovery
   restore in the distinct `verified_read_only` lifecycle, and prove the
   restore is neither selected nor resumed;
10. reopen the source root from a fresh process, capture its atomic store
    snapshot, and prove that snapshot is identical after another fresh-process
    reopen;
11. recapture canonical, Campaign, protocol, proof-status, provider, public,
    and mathematical-effect evidence and compose the sealed activation-readback
    body from all component digests; and
12. atomically create the terminal `completed` closeout bound to that body,
    assemble the final envelope from the exact body and terminal receipt,
    release the activation lease, return the post-activation closeout packet,
    and stop.

Here, restart means a fresh process reopening persisted state; Card 11 creates
no daemon or service. Ambiguous restart and rollback fault injection run only
against disposable clones of the exact plan. The accepted live root is never
deliberately corrupted to prove a test. A clean completed restart remains
quiesced and zero-launch. An active, incomplete, stale, mismatched, or ambiguous
restart enters blocked read-only state and requires a fresh separately
authorized recovery decision; Card 11-H never retries or repairs itself.

There is no watcher, continuous synchronization, or automatic second epoch.
Any later canonical, Campaign, protocol, pushed-commit, or plan-digest drift
makes the observation and readback stale and blocks current use until a
separately authorized mode/epoch decision.

During an active epoch, Card-11 failure rejects new commands, revokes the
capability through `fail_card11_activation`, drains to blocked read-only when
safe, records the failed/incomplete operation, and never claims successful
quiescence. Expiry blocks ordinary mutation but cannot block that exact
fail-closed lifecycle command. After accepted quiescence no
epoch exists to revoke: rollback fences the operator, verifies the source and
artifact bindings, and preserves the root and complete restore-tested backup.
Campaign v4 remains continuously authoritative. Rollback never deletes the
root, selects a restored root, resumes work, calls takeover, or mints another
writer. Restored-root selection and Campaign/Mission failback remain later
separately authorized work.

#### Retention and operator readback

Card 11 performs no automatic Evidence deletion, physical CAS deletion, backup
pruning, external replication, or provider storage. It retains the activation
source, administrative closure, live root, parent-scope control receipts, and
the complete restore-tested activation generation. Card 11 creates the first complete
generation; the inherited multiple-generation invariant applies as future
generations are separately authorized, and the last complete restore-tested set
is never pruned. Any later retention or deletion capability requires its own
authenticated authority and gate.

The pre-activation packet authorizes an exact maximum root byte count, minimum
free-space floor, and worst-case staging-plus-backup footprint. Capacity is
checked before initialization and again before backup. Failure stops and records
an incomplete operation; it never prunes, deletes, or silently weakens the bound.

The store, not a direct SQL reader, issues one atomic workspace snapshot. It
contains schema, mode, lifecycle, project commit/root/journal, created physical-
root identity, writer current and high-water epochs, compatibility observation and closure digests,
`strategy_record_count`, record counts for every launch-capable family, holds,
alerts, and zero-launch reasons. The single shared control projection gains a
Campaign-owned zero-Mission variant with `coordination_owner = campaign_v4`,
`mission = none`, empty eligibility/topology, and mandatory zero-launch reasons;
no second control projection or inert Mission is created.

The existing `research_core` operator composition produces and seals one Card-11
activation-readback body only after verifying that exact store snapshot together
with typed source, principal/approval/permit, parent `started`, genesis, and
`source_quiesced` records,
program/portfolio, collision-horizon, decision-bundle, bound-backup/restore,
filesystem capacity/byte-count, and external-effect attestations. The body binds
every component digest and states exact canonical, Campaign, provider, public,
and mathematical effects. The terminal `completed` closeout receipt then binds
the body digest and quiesced source snapshot, and the final envelope contains
both without a circular self-digest. It uses no direct SQL and has no scalar
score.

#### Card 11 implementation and qualification cards

All cards below remain inactive on caller-supplied disposable roots until the
last separately approved live-effect card:

[Private operational or separate-project material omitted.]

Card 11 fails if any forbidden family can write; compatibility persistence is
not real; Campaign data becomes Mission/Branch/Strategy authority; canonical,
Campaign, or protocol bytes change; principal, Workstation approval,
`Card11ActivationPermit`, provisioning capability, held-lease proof, or store
capability is forged, stale, reusable, unapproved, caller-created, or misbound;
a consumed permit can mint another provisioning grant, or a grant survives
process/lease loss or exchanges more than once;
a mutating package call without its exact issued capability succeeds; a second
root/writer succeeds; a bootstrap pair or closeout is absent, incomplete, or
inconsistent; source drift remains unblocked; a capacity bound is exceeded or
weakened; restart claims or resumes automatically; recovery
`verified_read_only`, `TakeoverPermit`, and Card-11 activation authority are
conflated; the writer cannot quiesce; the backup/restore set is incomplete; the
operator cannot explain the readback; or any provider, public, Admission, or
mathematical effect occurs.

### Card 12 - Admission Pilot Gate, separately authorized and candidate-driven

- **Outcome:** one honest bounded case through independent review and the
  incumbent canonical transaction.
- **Acceptance:** exact closure/delta/authorization/post-state/rebind; every
  objection resolved or blocking; full-proof cases stop for human discussion.
- **Stop:** no honest Candidate, incomplete closure, conflict, stale baseline,
  or non-allowlisted effect.
- **Ordering:** this optional candidate-driven gate waits or is skipped when no
  honest Candidate exists. It does not block Card 13.

### Card 13 - Orchestration and Discovery-Fitness qualification

[Private operational or separate-project material omitted.]

#### Card 13 implementation blueprint

Card 13 is one staged qualification with seven non-substitutable build cards.
Cards C13-A through C13-F may run only against caller-supplied disposable or
shadow roots and nonsecret fixtures. C13-G is the sole restricted one-shot
qualification and cannot begin until its external-custody preconditions are
independently verified. A passing earlier card cannot compensate for a failed or
unavailable later card.

[Private operational or separate-project material omitted.]

The initial concrete provider for C13-B is `codex exec`, not an automation of
the Codex Desktop UI and not a claim that an interactive native subagent call is
a recoverable Attempt. A later supported native-subagent provider may implement
the same Workstation adapter contract after separate compatibility and recovery
qualification. Changing provider, model, prompt, Context, source, budget,
question, output contract, arm set, reserve order, or custody mechanism changes
the configuration and requires a successor qualification; it is not a retry.

C13-G is unavailable when actual restricted masters or a separate authenticated
custodian do not exist. In that state the correct closeout is
`implemented_through_nonsecret_qualification; restricted_one_shot_blocked`, not
a synthetic blinded-capability claim, a prompt-withheld substitute, or an
automatic transition to Card 14.

### Card 14 - One bounded clean-room RH Mission, separately authorized

[Private operational or separate-project material omitted.]

### Card 15 - Post-activation expansion gates, separately authorized

- **Outcome:** permit only stepwise increases whose exact scope, concurrency,
  duration, provider, and ceilings are each covered by a fresh or still-valid
  human authorization and preceding readback.
- **Acceptance:** six noncompensating gates pass: operational qualification;
  no hard epistemic-safety failure; mandatory blinded capability; reviewed live
  bootstrap utility; no unresolved decision-reversing objection; and current
  human authorization. The exact Card-13/14 configuration remains unchanged,
  every expansion has a rollback/failback boundary, and no mathematical,
  Evidence, security, or alert invariant weakens.
- **Stop:** no automatic progression. Pause on any qualitative mechanism change,
  cost/retention uncertainty, control failure, or need for a new provider.

### Card 16 - Optional Protocol Runner qualification

- **Outcome:** only if justified, compare native subagents with preregistered
  materially different Runner search conditions and frozen output cards.
- **Acceptance:** exact Session projection, sealed output ingestion, restart
  fencing by Mission epoch, no mathematical authority, no duplicate scheduler,
  and one preregistered, independently reviewed, decision-relevant artifact
  absent from the matched native comparator rather than worker count, output
  volume, or agreement.
- **Non-goal:** required Mission path or same-prompt fanout.

## 15. Coherence and acceptance matrix

The integrated implementation must prove at least:

[Private operational or separate-project material omitted.]

## 16. Verification strategy

Each implementation card adds focused unit/property/fault tests to the existing
`research_core` test tree and registers appropriate Mathematical Research
verification targets rather than creating an alternate runner. Required
layers are:

- schema and pure domain tests;
- transactional/idempotency/concurrency/fencing tests;
- filesystem/CAS/path/security fault tests;
- recovery/backup/restore/migration tests;
- Campaign compatibility and historical replay tests;
- operator semantics and redaction tests;
- Workstation contract tests with fake/inactive adapters;
- integrated disposable-root scenario tests;
- qualification custody, case-barrier, early-reveal, leakage, cross-arm,
  unmatched-arm, omitted-no-result, holdout-replacement, configuration-drift,
  always-pause, decision-usefulness, and Cards-13/14 identity tests;
- decision-bundle saturation, shared projection, zero-launch recovery, and A1
  intake tests;
- existing `SYS-CI` and `SYS-FULL` preservation; and
- explicit canonical-byte, Campaign-state, provider-effect, and proof-status
  non-mutation attestations.

Finite tests qualify software behavior only. They cannot establish an all-order
mathematical statement, move an RH dependency edge, or establish RH.

## 17. Activation readback

Before each named activation gate, return one concise human-readable packet:

- exact gate and requested action;
- implementation commit and source bindings;
- current and proposed coordinator/writer epochs;
- owned resources and cost/retention effects;
- verification and independent-review results;
- backup/restore/failback evidence;
- unresolved risks and non-goals;
- exact process-configuration hash plus separate protocol-validity, custody and
  exposure, historical-regression, blinded-capability, matched-arm
  interpretation, hard-safety, live-bootstrap-utility, and unresolved-objection
  findings, with no scalar rollup;
- exact mathematical and public effect (`none` unless an independently
  authorized Admission is the subject); and
- safe no-action default.

No gate is crossed by documentation acceptance, green tests, elapsed time,
worker agreement, a generic `continue`, or the mere existence of an honest
Candidate.

## 18. Deferred decisions and reassessment triggers

Deferred until their trigger: numeric busy/checkpoint/retention limits;
general workspace encryption/key management; external notification transport; public operator
CLI/UI/service; automatic context selection; distributed storage; PostgreSQL;
bulk historical ingestion; automatic Evidence deletion; physical canonical
state migration; publication machinery; and Protocol Runner fanout.

Reassess the architecture if more than one semantic writer or independently
deployed writer host is required, live state must use a sync/network root,
SQLite bounds fail under measured load, an external effect must occur inside a
database transaction, Campaign and Mission must overlap, Workstation Control
cannot own concrete Attempts, or any feature needs a second mathematical or
Evidence authority.

General workspace encryption remains deferred, but the separate authenticated
or human custody required for strict blinded Card-13 use is a mandatory
precondition, not a deferred convenience. Without it, blinded capability
qualification is unavailable.
