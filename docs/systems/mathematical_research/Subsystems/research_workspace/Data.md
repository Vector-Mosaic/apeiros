[Private operational or separate-project material omitted.]

# Research Workspace Data

## Authority boundary

`systems/mathematical_research/projects/riemann_hypothesis/research_state.json`
remains the sole mathematical authority. Campaign Contract v4 remains the sole
live coordination slot. Research Workspace data is non-authoritative
operational and evidentiary data and cannot change claims, verdicts, theorem-DAG
edges, proof programs, the Campaign slot, or RH status.

Cards 1-10 and P11-A through P11-G create data only below caller-supplied
disposable roots. C11-H created one deterministic live-root/control-path
generation at exact source `0000000000000000000000000000000000000000`.
That generation is quiesced with no current writer, Mission, Strategy, or
launch-capable records. Its bound backup, verified-read-only restore, and
terminally consumed authority remain retained. No provider-owned store exists.
Card 13 A-F creates only a caller-owned disposable qualification WorkspaceStore
plus a Workstation-owned disposable Attempt journal and sealed provider output
files. No Card-13 A-F run or receipt is retained as accepted qualification
evidence yet.

## Physical layout

One validated workspace root contains:

```text
workspace.sqlite3
cas/sha256/<two-hex>/<sixty-two-hex>
staging/<ingestion-id>/
backups/<backup-id>/
recovery/<readback-or-migration-id>/
```

SQLite WAL and SHM files remain beside the database while it is open. CAS
staging and final paths remain on the same volume. Persisted records use logical
paths and typed IDs, not host-specific absolute paths.

## SQLite ownership

Schema migrations are digest-bound and recorded in `schema_migration`.
`workspace_metadata`, `writer_epoch`, `project_commit`, `transition_journal`,
and `command_result` bind one project, one physical writer epoch, the immutable
head set, and idempotent command results.

Every process-issued `RevisionCommandAuthority` also seals the exact physical
workspace-root identity. The store checks that identity before replay or
mutation, so two disposable roots with otherwise identical logical state
cannot exchange command authority.

Each of Mission, Branch, Strategy, Context, Session, and Candidate uses
append-only revision rows plus a current-head row. The complete Mission-source
snapshot is separately append-only and participates in the project-root digest
so authorization and auxiliary transition meaning cannot be reconstructed or
substituted by a caller.

The two Mission revision axes have different meanings:

| Field | Meaning | Change rule |
|---|---|---|
| `authorization_revision` | Exact human authority or restrictive descendant | Changes only with an authority revision. |
| authorization `control_revision` | Minimum control head at issuance | It is a floor; later operational changes do not rewrite it. |
| Mission `control_revision` | Current monotone operational head | Advances on atomic Session creation, fencing, and settlement according to the closed transition model. |
| Session `control_revision` | Frozen pre-transition head | Remains attached to the Session and is valid within the authorization-floor/current-head interval. |

Context does not carry a control revision. Its stable identity, planned Session
digest, Mission/Branch/Strategy revisions, program binding, canonical baseline,
and Candidate bindings provide its frozen meaning.

Mission v2 rows remain readable under their prior contract. Mission v3 stores
the progressive Strategy capsule, ready-unit digest, positive unresolved-bundle
ceiling, Session topology/function, and exact requirement binding in the
existing append-only JSON revision rows. SQLite schema v3 adds only migration
`0003_resolution_requirement.sql`, which admits the typed relation while
preserving every existing v2 row exactly.

## Evidence and CAS data

SQLite owns Blob metadata, Evidence revisions/heads, Blob roles, provenance,
independence disclosures, relations, closure manifests, quarantine, deletion
directives, and tombstones. The CAS owns verified bytes addressed by SHA-256.
Shared bytes do not collapse distinct evidentiary acts or their provenance.

An installed object without committed metadata is an unavailable orphan. A
committed Evidence reference without its required Blob is an integrity failure.
Ordinary reads use store-issued, authorization-bound closure handles and cannot
bypass the store through the CAS path.

`resolution_requirement` relations store structured canonical scope: Session,
closed requirement kind, authored trigger basis, and exact subject. A later
distinct consumer-use edge targets the same requirement Evidence and relation
ID. Resolved state, Mission occupancy, and backpressure are projections of
those immutable rows; no resolved flag, decision-bundle row, or debt queue is
stored.

## Accounting, Attempt, alert, and Admission data

Reservations are worst-case Mission allocations. Session settlement is a
single semantic aggregate and is exactly-once even when Workstation Control has
multiple operational Attempts. `attempt_reference` retains only typed IDs,
digests, observed lifecycle, and reconciliation/settlement state; raw provider
telemetry remains Workstation-owned.

Alerts, scopes, delivery intents, alert acknowledgements, holds, and hold
resolutions are append-only proof-neutral control records. Alert origination,
acknowledgement, and resolution have separate command identities and rows. An
acknowledgement retains the alert, principal, and command-request digest and
does not mutate or resolve a hold. Delivery intents are inert; no notification
transport is configured. Admission preparation and decision bindings are
procedural records or projections of the incumbent canonical decision, never a
second truth verdict or mathematical-strength classifier.

## Operator snapshot data

`OperatorControlSnapshot` is an immutable, store-issued value derived from
one pinned SQLite snapshot. It binds project ID, project commit, project-root
digest, canonical-authority digest, writer epoch/high-water mark, and the exact
safe control rows used for presentation. Its hidden issuance tag is not stored
as authority and is not an external identity credential.

`OperatorCommandCapability` is a second immutable, store-issued value used
only at the pre-writer mutation boundary. It binds the exact control snapshot,
current complete Mission snapshot, deterministic task-presentation digest,
project/root/canonical vector, writer epoch, current target universe, complete
open-hold set, one exact requested target, exact current authorization,
authorization control floor, and Mission control head. Its digest is sealed into the accepted validation and
the writer authority envelope. It is not persisted as a reusable credential,
does not authenticate a person, and becomes stale after any non-replay project
commit or writer-epoch change.

Operator views are deterministic derived values. They declare their exact
source revisions and freshness and are not persisted as another decision or
proof store.

`ResearchControlStoreSnapshot` adds no second truth store. It is a store-issued
readback over one SQLite transaction, current complete Mission snapshot,
relation rows, holds, reservations, A1 intake, canonical binding, and writer
state. Consumers retain only its exact snapshot/projection digests.

Qualification-custody package values carry metadata-only digests, opaque
attestation references, role/exposure bindings, excluded horizons, arm seals,
case barriers, and reveal-permit readback. The qualification controller owns no
store or persistence, authenticates no attestation, and establishes no external
or human custody; actual restricted masters and answer keys remain outside it.
Complete-route intake stores the ordinary CAS/Evidence closure plus the existing
alert, inert task-only delivery intent, and hold rows; the incomplete crash
window is derived rather than stored separately.

## Card 13 qualification data

The dedicated `card13_nonsecret_qualification` mode adds a canonical lifecycle
transition chain to the existing WorkspaceStore rather than introducing another
database or control ledger. The head binds the operation, authorization,
posture, coordination epoch, allowed arms, provider fence generation, Attempt
bindings, restrictive-alert marker, and state sequence. Exact replay returns the
stored transition; a divergent replay or stale predecessor is rejected.

The frozen Card-13 configuration, manifest, corpus, packets, role exposures,
custody metadata, execution intents, and categorical result values are immutable
digest-bound package values. The corpus content digest identifies the
configuration-independent eight-case index and reserve order; the corpus
instance digest additionally binds the exact configuration. Public/synthetic
fixtures contain no restricted master, answer key, key material, or authenticated
custody credential.

Each of 16 arms uses one Evidence identity under the existing owner, with three
canonical revisions: preselection, output, and post-disposition. Each of eight
cases uses one barrier Evidence identity. The resulting 48 plus eight versioned
references bind the exact canonical qualification seals. The Workstation
journal separately owns the 16 Attempt records and terminal sealed artifact
metadata. Each terminal
set contains exactly one output card and one worker-evidence artifact; admission
rereads and rehashes their path, digest, and size. Raw provider telemetry and
artifact files do not become Mathematical Research state.

Existing OPERATOR tables retain Card-13 class-D diagnostics, A2 alerts, inert
task-only delivery intents, holds, and resolutions. D is raw diagnostic state
and owns no hold. `ResearchControlStoreSnapshot` and `OperatorControlSnapshot`
are issued from the same project/commit/root/canonical/writer revision and are
composed only into a derived task view; lifecycle marker digests are not exposed
in that view.

The ordinary harness records a fake source-verification result. The exact-source
target records Git commit/tree verification for all 16 Attempts only after the
clean-pushed preflight. Both use a fake provider and explicitly unauthenticated
fake custody. No current data value can satisfy the C13-G custody or restricted-
provider gate. The accepted A-F receipt retains only safe counts, digests, and
assertions from the disposed exact-source qualification data.

## Backup, restore, and migration data

A backup manifest binds the database image, schema/application versions and
migration digest, project and transition heads, canonical binding, writer epoch
and high-water mark, required Evidence closure, and integrity/restore evidence.
Active-writer backups carry the immutable classification
`inspection_only_active_writer`. Only a quiesced generation may proceed as far
as takeover planning, and no Cards 1-10 path issues a `TakeoverPermit`.

Restores and migrations are side-by-side recovery artifacts. They remain
verified read-only and never become a selected live root. Migration artifacts
contain durable attempt receipts plus the database-owned
`migration_execution` record. Recovery accepts only exact source or exact
committed-target classifications; ambiguous state remains blocked for human
inspection.

Card 11's software-only qualification cohort has one external JSONL attempt
journal outside every disposable base, workspace root, control root, and
operation root. Module-issued preregistration create-exclusive writes its first
record before effect. Each later record is flushed and fsynced into an
authenticated hash chain binding the cohort, ordered slot, plan, permit,
operation, root, and terminal result. Failure, interruption, or completion
seals that exact cohort against another start. Validation reopens the journal
and retained roots only for a point-in-time conclusion; the journal has no
assurance-boundary, C11-G, C11-H, canonical, coordination, or proof authority.

The separate C11-G parent authorization reference records its exact assurance
mode. Task-explicit mode retains only a safe opaque task reference, the task-
directive digest, exact parent/source/principal/root bindings, expiry, nonce,
and explicit no-effect fields. It stores no raw task content or task-supplied
identity data and cannot be reclassified as native approval. The retained
general parent and operation evidence still contains the pre-existing local OS
principal, SID, root, and absolute-path bindings required by C11-G.

Each C11-H operation has one immutable token-free
`preauthorization-reference.json` written before workspace effect and one
distinct immutable `authorization-reference.json` written after `wcap3` and the
Math permit are bound. Started and terminal receipts are separate again. The
preauthorization reference embeds the exact parent and plan so activation never
reconstructs authority from caller arguments. Closeout binds the two references
to exact source/canonical digests, the released operation lease, the quiesced
writer-epoch-one workspace, one bound backup, and one verified-read-only
side-by-side restore. The local authenticated set detects partial deletion,
tamper, and inconsistent restart state; it does not prevent a privileged
coherent rollback of the entire authenticated artifact set to an earlier
mutually valid snapshot. That stronger property requires an external monotonic
witness and remains outside C11-H.

## Retention and replication

Git remains the source/canonical history and replication mechanism. The CAS is
byte custody for selected Evidence, not a Git replacement. Cards 1-10 perform
no automatic Evidence deletion, backup pruning, external replication, or
canonical-state migration.

Workspace data now consists of disposable qualification evidence plus the one
retained inert C11-H observer generation and its verified backup/restore
closure. Card 13 A-F adds only temporary disposable qualification state; its
exact-source target passed and the accepted receipt retains only safe
point-in-time digests and assertions from the disposed run.
The accepted C11-H operational closeout establishes only its declared software
effect, and no data artifact can itself establish a mathematical claim.

The tracked Campaign-v4 historical replay corpus is a strict, digest-bound test
fixture captured from Git history. It is not workspace state, live coordination
state, or compatibility authority.
