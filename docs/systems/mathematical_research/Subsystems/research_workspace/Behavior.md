[Private operational or separate-project material omitted.]

# Research Workspace Behavior

## Scope

This document describes the package behavior implemented for inactive Research
Workspace Cards 1-10 and the separately versioned pre-Card-11 prerequisites
P11-A through P11-G. Both slices are exercised only against caller-supplied
disposable roots. They do not select a live root, activate a Mission, dispatch
an Attempt, contact a provider, mutate Campaign v4 or `research_state.json`,
run a benchmark, decide Admission, publish, or change mathematical status.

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
mathematical effect. Cards 11-16 remain unauthorized; `B0`, `B1`, `T-001`, the
theta/Fourier-to-Stieltjes bridge, and RH remain open, with no theorem-DAG edge
moved.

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
with `takeover_external_fence_unavailable` and no activation permit is issued.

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
