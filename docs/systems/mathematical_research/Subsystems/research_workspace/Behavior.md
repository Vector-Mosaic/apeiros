[Private operational or separate-project material omitted.]

# Research Workspace Behavior

## Scope

This document describes the package behavior implemented for inactive Research
Workspace Cards 1-10, the separately versioned pre-Card-11 prerequisites
P11-A through P11-G, Card 11's disposable-root path, and the completed bounded
C11-H observer bootstrap, plus Card 13 A-F's dedicated disposable/nonsecret
qualification mode. Every qualification target uses caller-supplied disposable
roots; the separate C11-H operation resolved and retained its deterministic live
root internally. Cards 1-11 dispatch no Attempt and contact no provider. Card 13
A-F dispatches only proof-neutral nonsecret Attempts through the Workstation-
owned adapter and current fake provider. None of these paths activates Mission
coordination, mutates Campaign v4 or `research_state.json`, decides Admission,
publishes, or changes mathematical status.

Cards 1-10 are
[qualified only at the inactive, disposable-root scope](../../Operations/Receipts/Research_Workspace_Cards_1_10_Qualification_2026-08-05.md)
at exact pushed commit `0000000000000000000000000000000000000000`.
That receipt remains limited to Cards 1-10. P11 is implemented separately and
is
[qualified only at the inactive, disposable-root scope](../../Operations/Receipts/Research_Workspace_Pre_Card_11_Inactive_Qualification_2026-08-06.md)
at exact pushed commit `0000000000000000000000000000000000000000`.
This does not extend the Cards 1-10 receipt or create a live root, Mission,
Strategy transition, provider or dispatch effect, active Attempt adapter,
Campaign or canonical mutation, Admission decision, benchmark corpus/master or
result, authenticated external custody, public or publication path, or
mathematical effect. That inactive qualification did not authorize Card 11
live effect or Cards 12-16;
`B0`, `B1`, `T-001`, the
theta/Fourier-to-Stieltjes bridge, and RH remain open, with no theorem-DAG edge
moved. C11-G's exact clean-commit replicas, lower-assurance task-explicit parent
authorization, strict-descendant fourth run, and independent closeout are
accepted only for disposable zero-effect scope at
`0000000000000000000000000000000000000000`; native assurance remains
unqualified. C11-H separately completed its sole task-explicit, zero-retry live
operation at exact pushed source
`0000000000000000000000000000000000000000` after fresh exact-source C11-G
qualification. The retained root is quiesced, authority is consumed, and Cards
12-16 receive no C11-H authority. Card 13 A-F is implemented separately; it
does not widen any earlier receipt or authorize C13-G or Card 14.

## State and writer behavior

`WorkspacePaths` validates an explicit root and rejects Git worktrees,
synchronized or network-like locations, `artifacts/**`, path escape, symlinks,
and reparse points. Tests create disposable roots; no default RH workspace is
opened.

`WorkspaceStore` is the sole SQLite mutation boundary. It owns writer epochs,
immutable identity revisions and heads, project commits and root digests,
transition-journal rows, auxiliary rows, and command-result replay. A command
ID with the same actor and normalized request replays its original result; the
same ID with different content is an integrity conflict. Expected project
commit, physical workspace-root identity, root digest, revision, authority,
and writer-epoch bindings reject stale or cross-root work. The physical-root
binding is sealed into every issued writer authority and checked before replay
or mutation.

Every initial topology and accepted Mission or Attempt transition appends a
complete Mission-source snapshot. That store-owned snapshot retains
authorization and accounting meaning that identity heads alone cannot
reconstruct. Its digest participates in project-root and recovery validation.

## Mission revision behavior

Mission authority has two distinct revision axes:

- `authorization_revision` identifies the human root or expansion, or a
  machine-checked restrictive descendant. It changes only when authority
  changes.
- `control_revision` is the Mission's monotone operational head. The
  authorization's `control_revision` is an issuance floor, not a permanently
  equal value.

Atomic Context/Session/Reservation creation binds the Session to the
pre-transition Mission control head `N`, commits the three records together,
and advances the Mission control head to `N + 1`. Context does not duplicate a
control revision. A Session remains valid when its bound control revision is at
least the authorization floor and no greater than the current Mission control
head. Unrelated later control advances therefore do not silently retarget or
invalidate its frozen intent.

Fencing and settlement each advance the affected Mission control head once.
An Attempt already held by a pre-fence Session may be settled against that
original Mission after a successor Mission exists; settlement advances the
original held Mission, not the successor. Activation and closeout do not invent
extra control increments.

Mission expiration, revocation, and supersession create reasoned inactive
fences. They do not refute, archive, make dormant, or supersede a Branch or
Candidate; those dispositions remain separately owned.

## Evidence behavior

Evidence ingestion stages bytes on the same volume, hashes and validates them,
and installs them atomically in a SHA-256 CAS. A physical install that loses
its metadata commit is classified `installed_pending_metadata` and remains
unavailable to ordinary readers until store-derived reconciliation succeeds.

[Private operational or separate-project material omitted.]

## Operator behavior

The store reads operator state inside one explicit SQLite snapshot transaction
and issues an exact typed snapshot sealed by the process. The snapshot binds:

- project identity;
- project commit and project-root digest;
- canonical-authority digest;
- current writer epoch and writer-epoch high-water mark; and
- alert, delivery-intent, acknowledgement, hold, and resolution rows.

The presentation adapter accepts only the exact store-issued type, verifies its
seal, and requires its project, commit, root, authority, writer epoch, and proof
status to match the supplied source binding. It then produces deterministic,
redacted task-only views. These bindings prevent a structurally similar or
stale object from being presented as current authority. They do not authenticate
an external operator and cannot authorize a mutation.

Mutation authorization is deliberately a separate step. From the exact
current control snapshot, Mission snapshot, and deterministic first-screen
presentation, the store issues a process-sealed `OperatorCommandCapability`
for one current target. It carries the complete current target and hold set,
the authorization issuance floor, current Mission control head, writer epoch,
project/commit/root/canonical bindings, and task-view digest. A command may be
evaluated purely against caller-supplied state for diagnostics, but that result
has no capability digest and is rejected by persistence. The writer accepts
only the exact command, capability-bound validation, and capability triple,
binds it to the outer project and actor, and rechecks current preconditions and
writer lease before committing. Exact replay remains idempotent; any changed
request or later non-replay commit fails closed. This process seal still does
not authenticate an external operator or itself grant writer authority.

Typed commands distinguish acknowledgement from control. Alert origination is
one `persist_alert_bundle` transaction bound to the exact issued bundle. A1,
A2, and B alerts persist their event, scoped hold, closure binding, and delivery
intent before any later notification attempt. A later acknowledgement appends
one immutable `alert_acknowledgement` row and does not resolve the hold. Hold
resolution is a separate transaction whose writer rechecks persisted
class/event/scope/closure/target, open lifecycle, remaining holds, and A2-over-A1
precedence rather than trusting a caller-supplied state snapshot. No external
delivery transport exists in this slice.

The alert constructor enforces the exact accepted alert-class/summary-code
pair. It does not inspect a Candidate or proof and decide its mathematical
strength. Automatic A1 strength classification remains deferred.

## Recovery and migration behavior

Backups bind the SQLite image, schema/migration history, project commit and
root, canonical authority, writer history, required CAS closure, and external
reconciliation state. A backup captured while a writer is active is classified
`inspection_only_active_writer`; it can support inspection but cannot enter a
takeover path.

A quiesced backup may be restored side-by-side and verified read-only. Recovery
never selects a live root or resumes a Mission. It may prepare a takeover plan
only after internal verification, external-effect reconciliation, and a
persisted writer-fence Evidence binding. Cards 1-10 still cannot prove that the
old root is externally unable to write, so explicit confirmation always fails
with `takeover_external_fence_unavailable` and no `TakeoverPermit` is issued.

Offline migration executes only from an explicit verified backup and plan. A
stable process/kernel lease excludes concurrent migration attempts. Each
attempt writes durable start/outcome state around a side-by-side database copy
and records a `migration_execution` marker in the migrated database. Restart
reconciliation accepts only an exact source state or exact committed target
state; it rolls forward a uniquely determined completion and refuses ambiguous
artifacts. It never migrates at startup, selects a live root, downgrades, or
auto-resumes work.

## Pre-Card-11 research-control behavior

Mission schema v2 remains readable unchanged. Schema v3 adds one progressive
Strategy capsule, an exact ready-unit digest, a positive unresolved-bundle
ceiling, and closed `branch_work` and `mission_support` Session topologies.
Mission-support Sessions own no Branch, Strategy, or ready unit; their closed
function must match any exact `resolution_requirement` they are assigned.

Resolution requirements are immutable Evidence relations from one settled
Session-output Evidence item to one typed requirement Evidence item. A later
distinct resolver may satisfy the requirement only through an exact use edge
to that target and relation ID. Resolution, occupancy, and backpressure are
derived; there is no mutable resolved flag, decision queue, or bundle object.
At the positive Mission ceiling, unbound work is ineligible.

`WorkspaceStore.read_research_control_snapshot()` is the sole pinned source for
the shared research-control projection. Atomic v3 Context/Session creation,
inactive Attempt admission, operator presentation, and recovery consume that
same store-issued snapshot. Stale Contexts, active holds, incomplete A1
intake, ambiguity, and recovery without explicit resume remain zero-launch.

Collision Evidence keeps literal duplication separate from suspected
equivalence and target restatement. Only a literal duplicate can issue a merge
permit. Immutable qualification-custody values carry only digests, opaque
attestation references, role/exposure bindings, and excluded horizons; the
qualification controller owns no storage and validates no external
authenticity. Actual authenticated-external or human custody is established
outside the package. Arm stages are monotone, all arms must close before the
case barrier closes, and the resulting permit exposes metadata only; it never
reveals a restricted master.

Purported-complete-route intake is preservation first. One command commits an
exact Evidence closure; only a store-issued closure read handle can produce the
typed A1 plan. The plan composes with the existing task-only A1 alert, delivery
intent, and hold owner. Its Evidence subject retains the exact candidate and
claimed scope; the writer reconstructs the complete task-only A1 scope from
that subject and rejects any missing, extra, or substituted scope member. If
the Evidence commit exists without its matching hold, the projection derives
`a1_intake_incomplete` and blocks launch so a restart can finish the second
command deterministically. Quarantined bytes cannot enter this ordinary route,
and no component classifies proof strength.

## Disposable Card 11 behavior

`resolve_disposable_card11_workspace_paths()` retains the caller-owned
disposable-base requirement while binding the trusted base, direct parent,
workspace root, and parent-scope activation-control directory by physical and
logical identity. The live default-root resolver has no override, but this
implementation never calls it for a disposable operation.

Migration 0004 adds `pre_cutover_observer` mode, stronger root-digest binding,
immutable Card 11 activation records, exact Campaign observation/binding rows,
and capability-consumption rows. The same generalized kernel-lease owner used
by migration serializes the complete Card 11 operation. A module-issued current
OS principal attestation and Workstation-issued approval-checkpoint capability
must bind the exact safe plan before Mathematical Research can issue one finite,
single-use permit. That permit can create one append-only parent `started`
receipt, one grant, one provisioning capability, and one genesis transaction
only under the same held lease. Store-issued one-command capabilities are
one-use and lease-, root-, mode-, epoch-, source-, and operation-bound.

The closed Card 11 mutation family permits one writer claim, one
`activate_campaign_observer` command, constrained quiesced release, and exact
fail-closed transition. The observer command accepts exactly eight auxiliary
rows through the existing Blob, Evidence, provenance, independence, closure,
and Campaign-compatibility owners. It creates no Mission, Strategy, Branch,
Context, Session, Candidate, Attempt, reservation, inbox, or outbox. The one
shared research-control projection uses `coordination_owner = campaign_v4`, no
Mission, empty eligibility/topology, and mandatory zero-launch reasons.

Successful disposable qualification quiesces writer epoch 1, creates and
verifies one bound backup and side-by-side `verified_read_only` restore, obtains
two agreeing source snapshots from fixed fresh-process code, recaptures every
external/proof boundary, and writes one terminal parent closeout receipt. The
classifier accepts only the exact started/genesis/source-quiesced/snapshot/
backup/restore/readback chain. Orphan operation directories, partial roots,
missing or mismatched seals, lost leases, stale source, and incomplete or
tampered closeout remain blocked or ambiguous and never retry automatically.

`scripts/tools/rh_workspace_card11.py` is the single internal operator surface.
It preserves `usage`, read-only `preview` and `inspect`, assurance-mode-explicit
C11-G `authorize`, bounded owner-backed `revoke`, and preauthorization-bound
noninteractive disposable `qualify`, and adds distinct C11-H `authorize-live`,
`revoke-live`, `activate`, and read-only `verify-live-closeout` verbs. The live
path accepts no caller-selected
root, performs no later prompt, permits no retry, and cannot continue to Card
12+. The noninteractive
`WORKSPACE-CARD11-DISPOSABLE` target validates this machinery but does not
provide C11-G's frozen-template cohort evidence or its separate later real-
world assurance-bound execution evidence.

For the C11-G assurance boundary, Mathematical Research preserves the complete
finite parent envelope and verifies its canonical SHA-256 before sending it.
Workstation Control verifies that digest, persists and rereads the exact body,
and records the explicitly selected assurance mode. Native mode displays the
complete body in the Windows Approve/Reject surface. Task-explicit mode binds a
safe task reference and directive digest while storing no raw task content or
task-supplied identity data. The general parent/operation evidence retains the
required pre-existing local host, OS-principal, SID, root, and absolute-path
bindings while recording that native display, task-author OS identity, and
independent task-author review were not established. The later `qualify` call
fresh-checks the parent and proves
one exact Section-17 plan is its genuinely narrower child; Workstation Control
binds that proof and parent checkpoint into one revocable, short-lived,
single-use leaf. A failed setup removes partial request artifacts. The eventual
assurance-bound run must exercise this parent/child path and cannot count as one of
the three root-specific replicas; owner tests alone do not qualify C11-G.

The C11-H `authorize-live` process writes immutable
`preauthorization-reference.json` before root effect, retaining the exact
task-explicit parent and plan needed by the later process. `activate` reloads
rather than reconstructs those values, fresh-attests source/principal/root,
proves one strict descendant, consumes one `wcap3` and one Math permit, and
writes separate `authorization-reference.json` after capability binding. Its
independent verifier then reopens both references, canonical/Git/Research-
Protocol sources, the released lease, workspace, bound backup, read-only
restore, readback, and closeout. Any partial, tampered, deleted, mismatched, or
ambiguous chain is retained and blocked with no automatic repair or retry.
After creation, `verify-live-closeout` resolves the fixed current paths,
reconstructs only the immutable historical pre-effect absence observation,
loads every canonical authority and validation surface from the exact retained
local Git commit, and delegates to the canonical verifier. It contacts no
broker and performs no write, repair, retry, revocation, or later-card
transition.

Software replicas and the assurance-bound dry run are non-substitutable execution
roles. Software plans name only the internal package harness and can receive
only visibly software-test permits from the package-private issuer. Assurance-bound
plans name `qualify` and can receive a permit only through the Workstation
approval client. Module-issued preregistration freezes the cohort manifest's
three ordered slots and one-attempt budget before execution and
create-exclusive writes an external, fsynced, authenticated event journal
outside the disposable roots.
Only the internal execute-next wrapper can derive the next slot and issue the
one-use start capability required by the software effect boundary. A failed or
dangling start prevents another start in the same cohort. Closeout validation
reconstructs that exact journal plus the actual retained roots and operation
files; it does not trust caller-written attempt, receipt, snapshot, or retention
claims.

## Card 13 A-F nonsecret behavior

Card 13 A-F creates one dedicated
`card13_nonsecret_qualification` WorkspaceStore only on a caller-owned
disposable root. It freezes one exact source/configuration/manifest/corpus/arm
set, then uses a front-loaded authorization and restrictive descendants to move
from the incumbent Campaign premise into a shadow-qualification epoch. The
canonical store-backed lifecycle is restart-durable, accepts exact replay,
rejects stale or divergent transitions, and never creates Mission
authorization or a Strategy transition.

The Mathematical Research `Card13AttemptBridge` validates each `mission_support`
arm against its exact intent, source, configuration, manifest, packet, runtime,
provider profile, and fence before calling the Workstation-owned adapter. The
adapter owns the append-only journal, stable Attempt identity, source
verification, provider calls, terminal artifact sealing, rehash readback,
cancellation, and raw lifecycle. The bridge accepts only `NONSECRET`; the
integrated run uses 16 Attempts and admits one sealed output card and one sealed
worker-evidence artifact from each.

The coordinator persists canonical qualification Evidence through the existing
owner: preselection, output, and post-disposition are revisions one through
three for each of 16 arm Evidence identities, and each of eight cases has one
barrier Evidence identity. The resulting 48 plus eight references are the
complete arm/barrier set. The coordinator returns separate categorical
findings; hard safety cannot compensate for missing mandatory capability, and
there is no score, winner, successor selection, Strategy mutation, or proof
effect.

Restrictive pause/stop/narrow/revoke first persists a zero-launch lifecycle head
and the existing OPERATOR class-D diagnostic before provider fencing. A
nonclear current-fence reconciliation persists the existing A2 alert, inert
task-only delivery intent, and hold. Restart restores the exact head; a clear
reconciliation resolves A2 durably; recovery finalization does not repeat a
provider effect; and explicit failback establishes a new Campaign epoch without
auto-resume. The paired operator builder accepts exact same-revision research-
control and operator-control snapshots, exposes lifecycle state in Now, filters
class D from Attention, shows unresolved A2 as urgent, removes resolved A2, and
authorizes no external delivery.

The ordinary C13-F harness uses public/synthetic cases, fake source/provider/
custody surfaces, and therefore ends with historical, mandatory-capability, and
operational findings inconclusive and decision
`remain_inconclusive_same_scale`. The implemented eight-step
`WORKSPACE-CARD13-NONSECRET` target first requires a
clean checkout whose HEAD, local `origin/building`, and remote building ref are
one commit, then uses Git-tree source verification for all 16 fake-provider
Attempts. It retains unauthenticated fake custody and all effects `none`. The
target passed operational verification at exact pushed source
`0000000000000000000000000000000000000000`; the
[A-F receipt](../../Operations/Receipts/Research_Workspace_Card13_Nonsecret_Qualification_2026-08-08.md)
records `software_qualified_restricted_blocked` while preserving the
fake-provider, unauthenticated-custody, and no-effect limits. C13-G is blocked,
and Card 14 is unauthorized.

## Observability behavior

Workspace operations may receive an injected `WorkspaceObserver`. The default
is no-op and tests may use an in-memory capture sink. Events and metrics use
closed catalogs and an allowlist of opaque IDs, digests, codes, bounded numbers,
and normalized logical paths. Arbitrary prose, proof bytes, prompts, worker
outputs, credentials, and nested payloads are rejected.

Observer failures cannot change the authoritative operation's result. This
slice has no persistent log sink, exporter, daemon, alert transport, or remote
runtime.

## Compatibility and proof boundary

Campaign-v4 compatibility is one-way observation/replay. Historical replay
accepts strict UTF-8 v4 fixtures only through a caller-supplied whole-corpus
SHA-256 binding; it rejects raw historical input through the synthetic or live
entrypoints. The fixture corpus has no live compatibility or coordination
authority.

Admission preparation validates and simulates a source-bound incumbent delta
on a disposable copy and can rebind the resulting expected digest. It is not a
verdict, does not implement the full semantic Admission gate, and does not
classify mathematical completeness. Attempt envelopes are typed but are not
authenticated Workstation Control receipts. Every workspace, Evidence,
migration, recovery, view, and test result has `mathematical_effect = none`.
