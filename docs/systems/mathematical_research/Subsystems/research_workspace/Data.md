[Private operational or separate-project material omitted.]

# Research Workspace Data

## Authority boundary

Workspace data is noncanonical. It preserves research meaning and operational
facts but cannot change accepted RH truth or authorize disclosure. Workstation
Control owns concrete Attempt/process/provider data. Mathematical Research owns
semantic owner revisions and their links to captured material.

## Physical layout

One workspace root contains:

- one SQLite database owned by one fenced writer;
- one Evidence content-addressed store with staging and quarantine;
- task-owned backup, restore, migration, and recovery material; and
- exact references to Workstation-owned Attempt journals and artifacts.

Paths are canonicalized and bound to workspace identity. Protected, tracked,
network-like, escaping, symlinked, or reparse-point roots are rejected under
the owning path policy.

## Current owner families

The selected schema12/root6 Store integration preserves the independent
immutable revisions and current heads for:

- Mission and Executive Epoch;
- Context;
- raw capture and Evidence meaning/annotation, including the reserved
  Candidate A1 triage and complete-claim Admission Evidence subtypes;
- Candidate and Candidate A1 protection;
- Discovery Branch and Mission-wide Strategy;
- Continuation Checkpoint; and
- optional formal Session.

Project commits, writer leases, command idempotency, source bindings, CAS
availability, backup/restore, migration, and recovery facts support these
owners. They do not become additional semantic owner families.

The [system Store data contract](../../Data.md#successor-mission-store) owns
root6's fixed incremental commitment, exact historical-generation support,
and the offline9→10 transition. The
[compact index integration](../../Data.md#schema12-compact-content-index-integration)
selects direct offline10→12/root6 migration and one Store-owned authenticated
compact page engine while retaining schema9/root5 and schema10/root6 history.
The unchanged `0011` plus `0012` DDL suffix builds only the final representation;
schema11 sources and its obsolete AVL content engine are not retained as a
compatibility lane. Its `owner_content_index_node` table and closed v2
journal-bound descriptor are derived access, not another semantic owner or
raw-body index. The root summary counts five manifest roles, not postings.
The application-v3 physical generation keeps only content-index objects
reachable from the current descriptor. That graph preserves exact logical
history for older-cut searches; prior journal descriptors remain immutable
metadata, not retained physical-root obligations. Explicit stopped adoption
prunes obsolete objects and initializes page lifetime accounting; subsequent
writes reclaim newly unreachable objects transactionally. SQLite `VACUUM`
returns freed pages to disk without rewriting scientific history. This does
not reclaim the separate dependency, Capture-coverage or revision-local hook
indexes described below. The system Data owner specifies the exact physical
compatibility and stopped-operation boundary.
Existing root/delegated
search projections, fixed cuts and full dynamic Capture metadata remain
distinct; historical bootstrap, audit and actual maintenance cost are explicit.
No retained mathematical payload or CAS binding is reinterpreted by migration.
This is the accepted storage target; source completion, retained migration and
deployment are separate claims in [Status](Status.md). The system Data owner
also specifies exact typed Capture Epoch/kind membership and the operation-local
1,024-entry/8-MiB cache accounting, which is not a process-memory guarantee.

The private root6 current-dependency projection is derived, replaceable Store
integrity/continuity state. Candidate-A1 entries carry only exact current route
identities and row digests plus one always-present per-Mission OPEN-route count;
they do not copy proof bodies or own Candidate, A1, Admission, or canonical
meaning. Durable revision, Evidence, alert, hold, resolution, and journal rows
remain authoritative and retain exact history after a route leaves the current
projection.

The separate `root_hook_index_node` projection is immutable and revision-local,
not a current-owner map. Native root6 Branch, Strategy, Candidate, and Context
revisions receive `hook_item` and `strategy_connection` Merkle roots/counts
nested in their existing changed-head transition binding; the Strategy-
connection family is nonempty only for Strategy, and hook-item summaries
also bind exact per-field counts. Nodes contain canonical keys and authored
values under the exact project/owner revision and payload digest. The cursor
carries only authenticated index descriptors and seek positions, while the
Store reauthenticates the origin transition on every use and each lookup
traverses at most one keyed path. Migrated root5 compatibility writes retain
the exhaustive owner-derived route and do not populate this table.

Current source persists each private immutable complete-claim Admission Case,
Review, and Decision as a reserved Evidence revision through the existing Raw
Capture/CAS, owner-reference, command, and journal path. It adds no owner table,
queue, or ledger. The retained schema-9 `admission_case`, `admission_review`,
`admission_decision`, `admission_canonical_transaction`, and `hold_resolution`
tables remain historical only; they are neither current owner heads nor
authoritative seeds for the new route.

## Mission and checkpoint data

Mission records purpose, proof standard, non-goals, closeout conditions,
lifecycle, Strategy-head identity, independent `scientific_context_id` binding,
the fixed `gpt-6-astra`/`ultra`/no-fallback
policy, baseline capabilities, deliberate optional selections, secretless
public-egress policy, and protected filesystem/network/credential exclusions.
Historical Sol/ultra revisions remain exact history. The Mission record contains
no repository research budget or hidden expiry.

Executive Epoch events retain authorization, Goal/workspace binding,
checkpointed terminal, or exact failure-before-checkpoint fact. Owner
reconstruction can derive one compact current or historical summary from the
validated event chain selected by its canonical `epoch:<sha256>` id. The
summary contains only lifecycle, Goal thread, last project commit, checkpoint
reference, and stored reconciliation. It does not return a transcript, prompt,
tool output, or mathematical body.

A Continuation Checkpoint v2 persists exactly schema/kind/identity, Mission and
Strategy roots, unresolved pointers, predecessor checkpoint, authoring Epoch,
and project-commit cut. Transitive owner references, Strategy causal pointers,
and pending-capture locators are explicit fixed-cut retrieval views rather than
stored fields. Schema-v1 bodies remain exact-readable. The checkpoint does not
copy owner meaning, a transcript, or an operational receipt inventory.

## Context, capture, Evidence, Candidate, Branch, and Strategy data

Context records subject, question, selected material and why, known omissions,
restrictions, dependent judgments, and optional temporary independence
treatment. Scientific Context v3 stores purpose-local treatments, explicit
deeper exposure and exact role-qualified source selections. Recognition,
reliance, history and observed-current guards have different consumers; old
Context versions retain their original interpretation. The
[Context owner contract](Architecture.md#context) owns the exact schema and
whole-owner patch/replay costs.

Raw capture records observation identity, exact factual provenance, artifact
metadata, CAS digests, and verified byte custody. Evidence meaning separately
records interpretation, capture scope, strength, limitations, and significance.
A complete artifact may instead receive a no-current-delta annotation.

Candidate records exact mathematical content, argument/dependency edges,
Evidence, objections, limitations, nonclaims, status, and genealogy. Candidate
A1 is committed atomically for purported complete RH proof/disproof material.
Candidate v4 can select exact Context treatments or whole use. Frozen Context
containers remain available for integrity and review, but only the selected
genuine reliance expands implicitly into mathematical premises; independently
authored Candidate references and objections remain intact. Retained Candidate
versions are not retroactively reinterpreted.
Current source can bind one exact OPEN A1 to one direct-child reviewer and one
Candidate-authored transitive mathematical closure. The review submission is
captured through the existing Raw Capture/CAS owner and is the sole source for
the deterministic reserved triage Evidence. Optional cited Evidence must
be a valid exact Evidence reference, not necessarily in that closure; a newly
discovered concrete defect requires no
preexisting Evidence because the captured submission supplies its source.
`invalidated` appends one immutable resolution for only that exact A1, while
`admission_ready` leaves it OPEN. No new triage table, ledger, or Mission
operation is introduced.

An Admission Case binds the exact OPEN `admission_ready` Candidate and triage
Evidence, proof/disproof disposition, exact claim, author/reviewer provenance,
and only the transitive Evidence, Context, Branch, or Candidate revisions the
Candidate actually relies on. The independent Review and disjoint Decision are
separate immutable reserved Evidence revisions with exact Case, Candidate,
role/Context/grant, captured-submission, basis, limitation, and non-inference
references. Review is `material_objection` or `no_material_objection`; Decision
is `reject` or `authorize_exact_delta`. A material-objection Review must carry
one or more concrete preserved material mathematical objections. A rejecting
Decision may follow either Review disposition, but must carry the admitter's
own concrete objections sufficient to defeat the exact frozen claim and exact
cited sources actually used, including sources outside the authored Case basis. Its commit atomically appends the independently
invalidated resolution for only the bound A1. The earlier `admission_ready`
triage remains immutable and exact-readable. Generic uncertainty, incomplete
review, confidence, or operational readiness creates neither reject nor
resolution and leaves A1 live. None of these records changes Strategy,
canonical truth, Mission lifecycle, or public state; Case, Review, and authorize
do not resolve A1.

Branch records one research line, its relations and attention, exact failure
scope and non-exclusions, surviving residue, composition hooks, revival
conditions, and genealogy. Strategy records integrated comparison, selected
bets, serious alternatives/complements, creativity treatment, causal learning,
formal requests, reconsideration/reversal/revival conditions, and Mission
continuation.

Read-only panoramas, owner deltas, and opportunity portfolios are regenerated
from current heads. They are not stored as authority.

## Formal Session and Attempt data

A formal Session deterministically binds one current Strategy-selected bet,
one exact Context revision, purpose, and Mission authority. It is persisted
before provider effect and contains no cumulative budget, timeout, output cap,
or retry quota.

Workstation Control separately stores each concrete Attempt identity, exact
staged Context/CAS files, provider source and fence, worker/App Server journal,
process identity, full output and scratch inventory, CAS seal, terminal or
unknown effect state, and cancellation/force-stop facts.

An unknown, late, mismatched, or unverifiable result remains factual raw
material until explicit interpretation. A corrected retry has a new Attempt
identity and explicit correction basis; it does not rewrite the earlier
Attempt.

## Backup, restore, and recovery data

A backup binds the copied database, all committed CAS objects represented by
that snapshot, schema/migration history, source workspace, canonical authority,
and external reconciliation facts. Rebackup after a crash retains the same
operation owner and exact abandoned lease chain.

For ASR-0A, the checkpoint-source owner acts after checkpoint commit and first
tries the existing source-operation lease nonblockingly. The callback-enabled
Host path quiesces the writer, authenticates its exact cut in a pinned SQLite
read transaction, and establishes ordinary successor-writer custody plus a durable
unpublished source intent before returning the normal semantic checkpoint
result through a private acquired callback. The same child retains source custody
and performs bounded native SQLite backup outside the ordered-write FIFO while
the successor may write. Acquisition is not source or backup publication.

The FD-only destination VFS writes the already-open exclusive/no-follow stage,
with a separate expected SHA-256 witness for every 4096-byte block from actual
successful writes. Bounded steps check remaining destination/witness space plus
the existing 2 GiB reserve. `DONE` and successful finish precede immediate release
of the source read anchor, then independent block/whole-file readback. File flush,
`0400` protection and closed write access precede publication. A retained read-only
descriptor binds the same protected object through rename and directory flush,
allowing the verified digest to be reused without another full published scan.
Destination pathname writes and unsafe/nonempty sidecars remain forbidden.
Cancellation or space failure aborts that source attempt, with no automatic retry,
old-cut reopening or added scientific/WAL-size policy. The
[system data owner](../../Data.md#backup-restore-and-recovery-data) carries the
complete source/protection contract; a synchronous no-callback caller retains
the same owner.

Exact acquisition-phase contention, unavailable measurement, or a failed
release is a skipped snapshot only after one zero-wait SQLite writer-exclusion
transaction proves the original writer and checkpoint cut remain current while
exact marker checks reject incomplete takeover; that handoff retains the
original lease and creates, replaces, or deletes no source. A concurrent source
operation remains authoritative. CAS traversal, BackupSet construction,
transfer, encryption, and portable copy verification occur later
outside the handoff. The bounded source state is one
replaceable newest unclaimed copy plus one immutable claimed copy bound to the
existing ASR pending transaction. These last good slots and keep-two protection
remain authoritative until verified publication. The unpublished intent is not
a snapshot or backup; a crash discards its exact partial attempt without resuming
an old cut. The installed current-schema owner selects
the checkpoint and qualifying closure only from the claimed copied database and
emits the existing ordinary BackupSet. For claimed schema12/root6 sources this
uses exact coherent database bytes, committed-CAS hash/extent, manifest identity
and tree protection rather than a complete history/index audit. Its immutable
manifest records `checkpoint_copy_verified`, SQLite audit `not_run`, and false
full structural/semantic-audit flags. Explicit recovery retains complete
verification before reissuing trust; legacy and prepared-migration audits keep
their actual meaning. Portable verification of a moved
read-only copy preserves the original source-root identity as provenance and
returns no store, lease, takeover, or mutation capability. Unsafe ownership
remains an operational error without relabeling the committed checkpoint.
If operation-lease teardown fails after a complete source outcome, the handoff
keeps that outcome only after re-proving its exact active writer and emits one
bounded warning that does not claim source-lock release.

[Private operational or separate-project material omitted.]

[Private operational or separate-project material omitted.]

### Borrowed sources and bounded backup transfer

`workspace_backup_transfer` borrows a protected source instead of creating a
redundant source-side BackupSet or restore-test database. A stopped-Store export
requires a separately pinned, root-custodied source-exclusion admission, exact
directory/database incarnations, a quiesced current writer and a clean main
file. Its canonical manifest retains `checkpoint_source: null` and records
`stopped_copy_verified`; it does not invent a checkpoint claim or a full audit.
A claimed-checkpoint export instead authenticates the actual immutable pending
claim and installed release, retaining the canonical checkpoint-source binding
and `checkpoint_copy_verified`. The live Mission need not stop while that
already-claimed artifact is transferred. Neither export changes scientific
state, grants target writer authority, or completes a BackupSet by itself.

An export binds canonical Store, closure and CAS records to exact source-file
identities, extents and hashes. The transfer owners reuse bounded file copying,
hashing, durable private cursors and exact replay; a successful transport return
alone is not copy completion. Native migration reception creates its protected
BackupSet and the actual intended read-only restore, using that restore as its
test rather than creating a third database copy. Completion preserves the exact
manifest and source/receiver receipts. Cross-principal activation remains a
separate explicitly authorized Recovery operation; physical copying is not
takeover or database/runtime selection.

Stopped-transfer activation can report its existing byte verification through
an optional phase-tagged callback (`backup_verify`, then `target_verify`). The
callback may stop the operation before target unsealing or writer succession;
exact replay rechecks the same grant and protected bytes without recopying them.
Database reads report progress in 1 MiB units, while CAS verification reports
before and after each complete blob. Operators must account for that blob-sized
cancellation latency and the repeated verification cost. These callbacks do not
skip byte checks, grant authority, change the retained verification basis, or
make activation resume the Mission.

The issued stopped-transfer grant also selects exact schema-contract validation
when opening the takeover target, preserving its physical version, registered
schema, native lineage, connection/journal profile, metadata and writer checks.
It does not insert a whole-database SQLite integrity or foreign-key sweep after
byte verification. Other Recovery permits retain their existing full checks;
this is the grant-bound transfer route, not a caller-selected audit bypass.

Resumable file identities retain device, inode, extent, content mtime, one
platform-defined timestamp, mode and link count. On POSIX that timestamp remains
ctime. On Windows it is the explicit integer birth time for both path and open
descriptor observations: Python's path/descriptor ctime representations can
disagree after a write. Missing or noninteger Windows birth time is rejected,
not replaced by a weaker identity. This preserves existing Windows path-derived
pins, exact same-incarnation recovery, and every other identity/custody check;
remote source pins are not rewritten into receiver-local identities.

File publication preserves the successful writable-handle data flush before
read-only protection. On Windows, the protected same-directory part is renamed
with native write-through semantics, without copy or replacement; it is never
reopened writable to repeat a flush through an invalid read-only handle. The
caller-authenticated identity is checked before and after publication. A final
name surviving an uncertain prior call is not itself a publication barrier:
after exact identity, extent, protection and tail reconciliation, the owner
re-earns that barrier by write-through moves back to its existing part name and
forward to the final name. Both cuts retain the same protected file and existing
resume identity. A collision fails without replacing either entry. POSIX retains
file and directory fsync behavior. The caller advances its durable cursor only
after publication and byte readback; this does not promise survival of arbitrary
hardware or filesystem failure.

[Private operational or separate-project material omitted.]

Consecutive complete small files in one portable copy phase share a private
durable batch intent under the existing lease, bounded by 128 files, 64 MiB and
the caller's byte budget. The intent records the exact ordered inventory slice,
starting counters and each precreated file's identity before payload work. It
does not add a second payload or defer the per-file SHA-256, fsync, readback or
protected-publication barriers. One atomic completion cursor records all earned
pins and byte counters. On interruption, already-published files retain their
incarnations and are reconciled within that bounded slice; counters advance only
once. A malformed, substituted, cross-phase or over-budget intent fails before
payload access. Ordinary single-file cursors remain compatible; an older reader
fails closed on a pending new tagged intent, so its partial must remain for a
batch-capable owner. Public progress phases and completed receipt meaning are
unchanged. This metadata batching is not evidence of a measured speedup.

Native copy/hash cursors bound chunk replay; a restarted portable receiver
rehashes only the current copied file prefix in visible bounded steps without
recopying it. Its repeated-hash bound is the largest declared file, not a
64-MiB guarantee; a pending small-file batch has a separate additional bound of
128 files/64 MiB. Source preparation can perform an existing whole-checkpoint
verification, and native final restore/publication verification can repeat full
payload reads; those costs remain explicit in admission and progress instead of
being described as chunk-resumable work. Native final verification reports the
actual payload bytes read, total and remainder for restore, backup and target
subphases through the existing operation progress file. Cooperative stop is
checked between database hash chunks and CAS members; interruption resumes the
durable verification boundary (publication can repeat two payload reads), not
the completed transport or copies. Completed portable payload identities
and closure are rechecked before resumed archive consumption. Capacity admission
must cover the real raw receiver, archive and current protection together; no
compression, sparse allocation or deletion of protected copies is assumed.

## Historical data

Earlier aggregate Mission, Session/result-envelope, Admission, workbench,
ResearchControl, Campaign, Card 11, qualification, receipt, and compatibility
rows/files remain where schema migration, retained backups, raw provenance, or
Git history requires them. Current writers do not accept them as command
sources and current projections do not treat them as owner heads. In
particular, the five retained Admission/A1-resolution tables and the six legacy
Admission JSON schemas are historical provenance, not current write contracts.
Current resolved-A1 reconstruction conditionally reads historical
`hold_resolution` and `admission_decision` rows without making either table a
current writer, owner head, or authoritative seed.

Current implementation preserves those rows, migration-created tables, and
legacy schemas unchanged. Physical deletion, conversion, or archival requires a
later row-aware migration that establishes occupancy, journal and foreign-key
effects, resolved-A1 compatibility, and exact preservation. Migrations `0001`
and `0006` are immutable history; any physical disposition requires a new
migration and corresponding schema/digest update.

The inactive `.6` upgrade preserves those bytes and records while constructing
the complete successor. Retention is not a compatibility lane.

## Retained native rebuild artifacts

[Private operational or separate-project material omitted.]

Run segments retain their SHA-256 content identities and framing independently
of their physical directories. New publications use the sibling
`runs-sharded-v1/<sha[0:2]>/<sha[2:4]>/<sha>.run`; the original `runs/` identity
remains the frozen extraction's bound root. Exact-ID resolution reads existing
flat segments or the sharded location without enumerating either tree. It does
not relocate, rewrite or delete the existing flat payloads. Temporary and pending
publication files for new segments also stay outside the flat directory, whose
filesystem directory index can exhaust before data bytes or inodes do.

[Private operational or separate-project material omitted.]

The target preserves source science and original journal history, records a
truthful native-index introduction at original cut B+1, and uses a distinct closed
destination writer epoch without acquiring live source authority. The public
Store and semantic tools retain their existing meanings; compact native IDs are
physical custody, not new agent-visible owner references. The profile witness
binds the request and authenticated source closure. Normal cold-open validates
the fixed scalar predecessor/introduction boundary, while complete independent
source, timeline, graph, scientific-preservation and CAS checks remain separate.

[Private operational or separate-project material omitted.]

[Private operational or separate-project material omitted.]

A compatible Python repair preserves the immutable request and its digest, the
existing target/source checkpoints and prior attempt evidence. Its root-owned
`executions/<attempt-id>.json` is separate from worker-writable `state/` and binds
the actual prepared execution to the admitted saved state. When such a repaired
execution publishes, the completion's original `release_sha` still identifies
the request's construction binding; an explicit `execution` object identifies
the actual publishing attempt, release and admission-binding digest. It must not
be interpreted as a claim that the original release alone constructed all output.
Legacy completions without that extension keep their original meaning. Reading
an extended completion requires the repaired Python contract; preserving the
unchanged native library alone does not preserve that Python interpretation.

An explicitly admitted compatible read-only native library does not replace the
producer hash in the persisted physical-profile witness, original rebuild request
or introduction journal. Those records remain authenticated together as original
construction provenance. The separately sealed reader-admission record binds the
actual reader to that producer and to the unchanged format and both projection
profiles; it carries the qualifying evidence identity, not newly manufactured
construction evidence. It neither changes persisted bytes nor admits writes.
The [architecture](Architecture.md) owns the read-only compatibility boundary and
the separate exact-target writer admission. A qualified writer record additionally
binds project and workspace/database path-incarnations; it does not rewrite the
original construction records. New ordinary saves retain their actual existing
transaction/publication semantics. Compatible runtime selection is not a new
physical format, conversion, rebuild or permission to mutate the sealed result.

### Compact-page serving-profile adoption

The separate v3 compact-page capability is an explicit physical-profile change,
not an amendment to the original construction witness. Its closed immutable body
is part of the authenticated current native Manifest and is bound by one
eventless `native_compact_page_profile_adoption` journal/result cut. The body
records exact previous cut/descriptor, original witness SHA, old/new formats and
profile digests, qualification and the closed operation/writer identity. No new
table, scientific revision, page rewrite or content copy is part of adoption.
Old journal descriptors and `rhx_store_profile` bytes remain unchanged; only the
new serving profile and temporal latest-cut horizon advance atomically with the
Store's eventless boundary. Subsequent ordinary changes may produce a mixed
RHXMAP02/RHXMAP03 graph under that explicitly admitted profile.

The [compact-page architecture](Architecture.md#explicit-compact-ordinary-page-profile)
owns codec bounds, ordinary-writer refusal before adoption and asymmetric
release admission. Old-format recovery retains its old profile. Adopted backups
retain the complete immutable adoption body, whose original physical target is
historical evidence; restore rebinds current custody through the existing
WorkspacePaths owner, not by rewriting that body. This representation does not
alter BackupSet transport or grant disposal of the last useful resulting-format
recovery.

### Posting-segment serving-profile adoption

`native_posting_segment_profile_adoption` records the transition from a v3
serving root to `rhx-authenticated-posting-segments-v4` in one eventless
schema13/root6 cut. Its authenticated body binds the exact predecessor
descriptor, source cut, original introduction witness, two profile digests,
qualification and closed writer identity. If the Store previously adopted v3
from v2, its earlier adoption body and journal keep their own identity. A Store
commissioned directly in a format begins with its corresponding introduction.
To validate a read, Core follows each recorded transition in order and checks
the format authorized at the requested cut.

The v4 Manifest commits the frozen posting roots and the changes selected by
cut. A search cursor continues from the ordering and mathematical sources visible
at its bound revision, including across the adoption cut. Physical roots for
ongoing merges belong to the retained graph and participate in reclamation.

### Private migration-seed artifact

A retained migration seed is an independently copied staging derivative, not
the sealed build and not an ordinary Mission Store. Its original request,
completion, source-B witness and eventless B+1 introduction stay intact.
The native manifest changes from the exact completed generation 1 at B+1 to
generation 2 at B without rewriting index pages. A separate migration-only
singleton receipt records original and successor descriptors, original producer,
actual executor/qualification, source boundary and exact derivative identity.
Core commits that receipt and normalization together. No scientific history is
renumbered or presented as a new construction.

The receipt table is intentionally outside the ordinary Store physical schema;
ordinary cold opening rejects this private shadow. It is not a schema12/root6
deployment or a replacement for the future caught-up profile witness. Retain it
and its copy/recovery evidence until the migration owner supplies an authorized
disposition. Original sealed build and frozen input remain unchanged.

### Private finite catch-up and migrated profile artifacts

`retained_migration_catchup` adds a second private singleton alongside the seed
receipt. Its closed binding names the exact inspected source BackupSet, original
seed/provenance, target incarnations, scientific/CAS totals, source-cut plans and
original qualified executor. A compatible replacement retains that binding
byte-for-byte. Its explicit continuation names the exact durable cursor, previous
executor/segment digest and current writer-admission digest. On the first actual
committed replacement unit, `execution_json` is added to the same private table;
older exact-layout readers then reject it. The bounded canonical record retains
the origin and contiguous executor segments, their first admission and writer
grant, committed descriptor/cut/unit boundaries and last admission digest.
The final completed result embeds these segments and names its actual final
executor. A failed/rolled-back or no-work attempt does not invent a segment.
Legacy completed receipts remain valid in their original scope.

A later finite source round uses `research_core.retained_migration_catchup.v2`
for its binding/result, with corresponding version-2 preflight and attempt
admission schemas. It does not edit or relabel the version-1 B-to-C receipts.
The added closed `predecessor` envelope contains the previous binding, complete
result and full canonical cursor digest. Its recursive lineage retains original
seed/build provenance and prior actual executor segments; bounded validation
rejects undeclared fields, inconsistent source/target/seed relationships,
nonadvancing descriptors, excessive depth or a binding larger than the existing
1MiB publication bound. The new source interval starts at the predecessor's
completed native cut and ends at the exact newly inspected serial snapshot.
The new round's executor origin is recorded independently; it does not pretend
to have executed the retained predecessor's work.

Atomic round adoption updates the one existing catch-up singleton, retaining
the old receipt in that new binding before replacing its active cursor/result.
The layout gains `round_marker TEXT`, fixed to the version-2 schema, alongside
`execution_json` (nullable until that round actually replaces its executor).
The marker is an older-executor admission fence, not a native format version.
The new cursor begins at `clear`, zero round units and the predecessor's native
descriptor/cut. Only later bounded copy/CAS/native transactions advance it.
The initial version-2 admission starts from the predecessor-envelope digest;
every resume names the new full saved cursor. A source cannot be rebound beneath
an adopted round, and an already-published ordinary Store cannot be adopted as
private C. Restoring the protected C image remains a separate exact-incarnation
operation with its own marker, evidence and recovery coverage.

Per-attempt cost admission is separate: its digest, unit-qualification digest,
admitted seed/predecessor/full-cursor start, native-cut endpoint and post-commit
time ceiling are retained in attempt progress/results, together
with the observed cursor digest. They do not change the immutable import binding
or completed scientific receipt. Its durable cursor and completed receipt are
written in the target transaction, separately from external progress snapshots;
progress JSON is not recovery authority. The preflight ledger is separately
resumable and has no target effects.

Copied scientific tables preserve source rowids and exact typed values, including
in-place lifecycle changes; workspace metadata alone receives the target's
physical root identity. The old synthetic seed introduction is replaced by the
source's actual history while its original witness remains retained evidence.
Native pages are extended from B through C, then from completed C through D for
an admitted later round, rather than reconstructed. Each round re-copies its
complete scientific endpoint using the same bounded row/byte cursors, while its
preflight and native plan chain cover only the newly admitted cuts. Prior
preflight hashes remain evidence for their own immutable source endpoint, not
plans that can be renamed to D. Original sealed build, frozen input and committed
CAS recovery coverage are not cleanup
candidates. CAS publication uses fsynced independent chunks with retained inode
and byte/hash cursors; interrupted publication is reconciled without deleting a
completed payload. The deletion-fence bytes current at each round's start remain
bound before its exact endpoint replacement; a new round must match its
predecessor's completed fence digest.

[Private operational or separate-project material omitted.]

### Private completed-catch-up recovery image

`retained_migration_protection` protects one clean completed private-C boundary
before an authorized staging publication/write rehearsal. The image is opaque
recovery material, not a runnable Store, portable BackupSet or new physical-root
binding. It preserves the database bytes and bounded deletion-fence record;
immutable CAS, source, runtime and provenance remain retained references. The
original sealed B alone does not preserve the expensive B-to-C catch-up work.

Root-issued operation and fresh-attempt admissions bind the exact completed
receipt/cursor/executor, target root/directory/database incarnations, clean
sidecar state, byte source, recovery image and private state. Actual process and
reader containment remains an operator obligation; kernel mutation leases alone
do not exclude an already-open reader. Copy uses the existing bounded byte-copy
and incremental-hash owners, with fsync/readback before each durable byte cursor.
Public progress exposes completed/total bytes and a cursor digest, never hash
state that can contain source bytes. Partial work and failure evidence survive.

Restore targets only the admitted original database incarnation. It is an
in-place, resumable restore, not an atomic replacement or a general clone/rebind.
A durable `.private-c-restore.json` marker blocks ordinary physical revalidation
and profiled database opens until restoration and exact-C verification complete.
Malformed or dangling-symlink markers also block access. The recovery owner
alone reconciles/removes its exact marker after durable completion; old readers
without that guard remain excluded through stopped-process containment. Neither
the retrieval deletion fence nor takeover authority is reused for this purpose.
Unexpected sidecars, identities or recovery evidence reject the operation rather
than being removed or overwritten. Qualification and actual protection receipts,
not the existence of this source capability, establish usable recovery coverage.

## Current boundary

Current implementation and deployment evidence lives in [Status](Status.md)
and [Testing](Testing.md). Schema12/Context-v3/Candidate-v4 integration is
not structural verification, production migration or live use.
Historical-advisory, Candidate-v3, checkpoint-stop,
and capture-recovery data paths were deployed and canaried in exact release
`0000000000000000000000000000000000000000`. Current selected/bound release
`0000000000000000000000000000000000000000` also contains those paths plus
Candidate A1 triage and the complete-claim Admission/rebind route. No inspected
evidence establishes actual use or a dedicated live canary for those later
surfaces, and no workspace record by itself proves a theorem or RH.
