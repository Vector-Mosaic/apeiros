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

The current preactivation Context path records an exhaustive included/omitted
catalog partition and expansion metadata. That behavior is code-backed but is
not the accepted ordinary-exploration contract: it is too broad for creative
attention and has not been behavior-qualified. The accepted target instead
distinguishes material available to retrieve, actively supplied, actually
inspected, and depended on, with lossless retrieval and only consequential
known omissions or invalidation facts persisted. That target is not yet
implemented.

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

The current Goal boundary records native-delegation identity and digests, while
the coordinating model later resubmits assignment/output bytes and semantic
classification through the Mission interface. It does not yet automatically
preserve exact readable native material before classification. The accepted
preserve-first handoff and append-only later interpretation remain target
behavior.

After settlement, collision and synthesis may:

- update a Candidate;
- update or create a Discovery Branch;
- record an Exact Refutation proposal or No-Result;
- expose a new open question;
- choose another Strategy action.

These operations are target behavior until current tests establish the full
autonomous continuation loop.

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

Mission/Attempt replacement mechanics do not establish the complete autonomous
loop. The current preactivation Mission interface, CLI, qualification runner,
and Host consumer also carry parallel operation catalogs, fixed qualification
choreography, and a shared ordinary-rejection quota. They are experimental and
are not a durable supported Mission-operation contract. The installed bundle
that contains this behavior is not launch-authoritative after the accepted
redesign. Strategy selection, the role-optimal Context path, automatic native
material custody, property-local correction and failure, mathematical
synthesis, role-separated Admission, canonical mutation, and public effect
remain unavailable until current tests prove them. No real RH Mission is
active.
