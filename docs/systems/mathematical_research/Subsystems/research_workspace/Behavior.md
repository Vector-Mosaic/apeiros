[Private operational or separate-project material omitted.]

# Research Workspace Behavior

## Scope

The workspace persists and reconciles non-authoritative autonomous research
state. It does not prove RH, decide mathematical truth, launch through a second
provider path, or write canonical state directly.

## State and writer behavior

One fenced SQLite writer owns immutable revisions, current heads, project
commits, writer epochs, command idempotency, resource reservations, settlements,
alerts, holds, and transition journals. Every mutation compares the expected
workspace-root identity, writer epoch, project commit, canonical authority
vector, and current heads. Stale or mismatched writes fail closed.

Initial topology and accepted transitions append a complete store-owned source
snapshot in the same transaction as projections and auxiliary rows. Matching
heads cannot substitute for that snapshot when authorization or accounting
meaning is absent.

A new Mission-runtime Store can be created only from an exact loader-issued
`LIVE_CANONICAL` snapshot. The Store verifies the snapshot's issuer binding and
re-reads every bound live authority surface before any filesystem effect, then
repeats that verification immediately before the genesis commit. It persists
the complete authority vector under fixed `mission_runtime` and root-digest-v3
semantics. The operational Store `project_id` remains an explicit independent
identity; callers cannot supply a substitute authority mapping or select the
operating mode or root-digest version.

Snapshot readers are read-only. Derived views are regenerated from owning
records and never become a second source of truth.

## Mission authority behavior

Mission schema v6 binds
`coordination_mode = bounded_autonomous_control`, a stable
`authority_source_ref`, and one of:

- `owner_root`;
- `system_root`;
- `owner_expansion`;
- `system_expansion`;
- `restrictive_descendant`.

Owner-root or system-root authority establishes an operational envelope.
Expansion requires an exact valid ancestor and may add only the recorded
rights. A restrictive descendant may remove rights but cannot add or restore
them. Revocation, expiry, source drift, or invalid ancestry blocks affected
work.

Inside an effective envelope, Strategy may autonomously select, continue,
pause, revive, split, merge, or close mathematical work. A new authority
revision is required only when cost or external effects would exceed the
effective envelope.

## Context and Session behavior

The preactivation native Context path distinguishes material available to
retrieve, actively supplied, actually inspected, and depended on. It provides
an organized Mission panorama and exact lossless retrieval by stable handle;
only consequential Context judgments, known omissions, independence treatment,
and dependency-local invalidation are persisted. It does not require an
exhaustive included/omitted partition. The separate frozen formal-Attempt
Context contract retains its exact complete/no-truncation behavior.

A Research Session is one semantic assignment. Its intent binds the exact
Mission revision, authority source, Strategy/Branch/Candidate references as
applicable, Context revision, question, role, expected output, resource
request, invalidation rules, and retry semantics.

Session settlement occurs exactly once. Repeated operational attempts remain
one Session only when the semantic intent is byte-identical. A changed question
or output contract creates a new Session.

## Attempt behavior

Mathematical Research submits only the versioned
`research_session_execution_intent` to Workstation Control. Workstation
Control:

1. validates exact source, provider/model, tool, network, filesystem,
   resources, working location, inputs, and output contract;
2. persists a concrete Attempt before provider effect;
3. launches only through its fenced provider adapter;
4. journals lifecycle and raw telemetry;
5. seals terminal artifacts; and
6. returns a versioned
   `research_attempt_result_envelope`.

Mathematical Research verifies the returned identities and artifacts before
staging the Session/Attempt/Evidence binding. Unknown, late, mismatched, or
unverifiable output cannot settle the Session, clear a hold, or cause automatic
retry.

Cancellation and timeout do not erase possible effects. Reconciliation reads
the durable journal and provider fence. Recovery never launches. An accepted
retry receives a new Attempt identity and preserves lineage.

## Evidence and synthesis behavior

Evidence bytes stage into a content-addressed store. Ordinary availability
requires committed metadata and closure plus a store-issued verified-read
handle. Missing, changed, corrupt, deleted, quarantined, or directly addressed
content fails closed.

Evidence retains actual strength, provenance, independence disclosures,
limitations, and non-inferences. Process success, repetition, scale, or worker
agreement cannot upgrade that strength.

The generic Goal boundary observes exact native assignment and output bytes,
identity, order, model, and custody facts and invokes the configured
Mathematical Research observer before cleanup. The Evidence owner installs one
captured-material identity and CAS lineage. Replayed identical observations are
idempotent; divergent bytes fail closed. The executive later appends one-lineage
interpretations at their actual strength without replacing the captured
material or fabricating a formal Session/Attempt chain.

The current Gate-A console can record a resulting Strategy decision,
interpretation, and Continuation Checkpoint. It does not expose a second
automatic synthesis owner or direct Candidate/Admission/canonical mutation
path. Any Candidate, Exact Refutation, or canonical effect remains subject to
its existing role-separated owner.

## Admission behavior

Admission preparation seals the Candidate, Evidence, objections, assumptions,
dependencies, claimed scope, and proposed canonical delta. Reviewer roles are
separate from the Candidate author. Applicable deterministic or formal checks
attach Evidence; they do not decide mathematical truth by themselves.

Only an independently grounded Admission Decision may authorize the exact
canonical transaction. The workspace never applies an alternate verdict. A
failed, rejected, stale, or unapplied case changes nothing canonical.

A purported complete proof or disproof creates a preservation-first A1 hold
and fresh-context adversarial review. It does not automatically publish,
promote, or mutate state.

## Control, recovery, and migration behavior

Research controls change semantic work state. Operator controls cancel or
contain physical execution. Their identities and audit records remain
distinct.

Restart reconstructs Mission, Session, Attempt, Evidence, and control state
from durable records. It never infers success from process exit or silence.
Backup and restore bind database, Evidence closure, exact source, canonical
authority vector, schema/migration history, and reconciliation state. Restore
is side-by-side and read-only before explicit takeover.

Obsolete parallel data is migrated only when a real retained consumer is
proved. Otherwise it is deleted with its schema, code, tests, targets,
artifacts, caches, and generated routing. No fallback selects it.

## Card 11 behavior retained

[Private operational or separate-project material omitted.]

## Current limitation

The integrated source route remains experimental and preactivation-only. Its
single owner contract, role-optimal Context, automatic native material custody,
causal correction, scoped failure, runner, reviewer manifest, and Host v4
closure are covered by the focused provider-free Gate-A source target; they do
not establish full Mathematical Research `SYS-CI` or useful provider-backed
executive judgment. Activation artifacts v1 through v8 and the
previously installed bundle are immutable non-replay evidence. No fresh
redesigned bundle or protected preflight exists, and no provider-backed Gate-A
cohort, real RH Mission, role-separated Admission, canonical mutation, or
public effect is active.
