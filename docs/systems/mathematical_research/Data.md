[Private operational or separate-project material omitted.]

# Mathematical Research Data

## Navigation

- [Contracts](Contracts.md) defines the meaning of every current data owner.
- [Architecture](Architecture.md) defines authority and preservation policy.
- [Research Workspace Architecture](Subsystems/research_workspace/Architecture.md)
  defines the physical noncanonical Store and Evidence CAS.
- `research_state.json` is the tracked canonical RH instance.
- `workspace_schema.py` and `migrations/**` own the current SQLite shape and its
  upgrade history.

## Data classes

Mathematical Research keeps four classes distinct:

1. **canonical mathematics** — tracked RH objects, claims, scoped
   counterexamples, theorem dependencies, proof status, and sources;
2. **noncanonical Mission meaning** — current owner revisions for purpose,
   Context, Evidence interpretation, Candidates, Branches, Strategy, Sessions,
   and checkpoints;
3. **source bytes, derived access data and operational facts** — external
   originals and source-linked discovery representations, Evidence CAS objects,
   raw capture metadata, Attempt journals, process facts and backup manifests; and
4. **historical provenance** — earlier schemas, rows, receipts, Campaigns,
   aggregate bundles, raw outputs, Git commits, and ADRs.

Moving data between these classes never changes its authority by implication.
In particular, captured output is not Evidence meaning, Evidence is not an
admitted theorem, and a historical receipt is not current research policy.

## Canonical RH state

The canonical project instance is:

```text
systems/mathematical_research/projects/riemann_hypothesis/research_state.json
```

Its schema version is `2`. It contains project/proof status, vocabularies,
prohibited inputs, canonical mathematical objects, obligations, theorem DAG,
claims, scoped counterexamples and route dispositions, sources, and historical
audit references. The tracked JSON and Git history are authoritative for what
was accepted. The current instance remains `incomplete` with `active_target`.
The same schema now accepts exactly one symmetric terminal form: `proof_status`
is `proved` or `disproved`, `active_target` is absent, and one closed
`admitted_result` binds the exact theorem/counterexample claim, Candidate
revision, and Admission Decision. Validation reads but does not rewrite it.

## Successor Mission Store

The [shared retrieval vocabulary](Vocabulary.md#research-storage-and-retrieval-names)
names this working research database the **Mission Store** and its existing
current/historical text-search routes **Mission search**.

This inventory describes implemented records and their actual compatibility
contracts. The selected [Mission organization](Mission_Organization.md) retains
one shared Mission and scientific Store/CAS; independent investigations and
participant contexts do not create per-investigation database copies. Its
distinctions between continuing investigation, mandate, current holder,
historical authorship and execution are accepted meanings, not claims that new
tables, schemas or transfer records already exist. A current Discovery Branch
record is not an appointment of investigative responsibility. Concrete storage
representation remains with the implementing owner and must preserve those
meanings without replacing the existing scientific owners.

Each Mission workspace has one SQLite database and one Evidence CAS. The
inherited asymptotic foundation introduces schema `10` / root-digest `6`.
Cumulative-research integration now selects schema `12` while retaining
root-digest `6`; its accepted storage contract and verification limits are
[described below](#schema12-compact-content-index-integration). Exact
schema9/root5 and schema10/root6 histories remain distinct supported contracts;
schema11 is not a supported source for this transition. This selected design
does not establish completed integration or production migration; [Status](Status.md)
owns deployed and verified state. The Store contains:

- workspace identity, canonical authority binding, schema/migration history,
  project commits, and writer ownership;
- immutable Mission and Executive Epoch revisions/events;
- Context, raw capture, Evidence meaning/annotation, Candidate, Discovery
  Branch, Strategy, Continuation Checkpoint, and formal Session revisions;
- exact current heads, source bindings, command idempotency, and recovery
  facts; and
- CAS metadata, closure, availability, quarantine, and Candidate A1 hold state.

Complete-claim Admission reuses immutable Evidence revisions, raw submission
capture, exact owner references, project commits, command idempotency, and the
existing transition journal. It adds no Admission table, queue, ledger, review
round, or second canonical state.

The owner APIs derive IDs, revisions, timestamps, digests, and storage order.
Model-authored data is readable mathematical content plus simple owner
references. Storage mechanics are not model fields and are not research
receipts.

Mission, Context, Evidence, Candidate, Branch, Strategy, and Session heads are
independent. An unchanged owner does not receive a synthetic revision merely
because another owner advanced. Read-only panoramas and opportunity portfolios
are regenerated from current heads and are not persisted as authority.

Mission's `scientific_context_id` binds one existing Context identity
independently of Strategy. Context v3 keeps keyed scientific treatments, their
exact role-aware sources, explicit deeper exposure selections and its own
qualification metadata in the existing immutable Context owner. It is not a
parallel memory database, coverage ledger or an inventory of every owner.
Candidate v4 adds exact Context-treatment selection to its supporting-reference
and argument-authority uses. Historical owner bytes and their version-specific
interpretations are not rewritten by those new logical forms.

Executive orientation is likewise an unpersisted read projection, not a new
owner or index. The source-integrated same-snapshot `mission_host_snapshot.v4` wrapper
contains a closed four-field Store authorization cut, bounded
`mission_host_current_state.v2`, and `executive_orientation.v3` with independent
scientific Context exposure and complete Strategy meaning, without automatic
body expansion of Strategy references. The cut is the
existing project commit, current-root digest, transition-head digest, and
canonical-authority digest; it is not a new persisted authority.
Complete `direct_mission_reconstruction.v4` remains a separate explicit
fetch/forensic result and is not built for routine current, launch, or resume.
Root collection pages reuse retained revision/journal
history for an exact first-page cut; transient Host-owned cursor signing keys
are transport mechanics and are neither Store state nor model authority.

Root6 is a domain-separated incremental commitment with only its format/version,
project identity, `mission_runtime` mode, target schema version and registered
migration-set/schema-object digests, current project-commit number, current
canonical-authority digest, predecessor commit number/root digest, and
predecessor/current transition-head digests. Predecessor fields and the
transition head are null at genesis. There is no owner, Evidence, revision,
auxiliary, capture, lifecycle, retained-head, or CAS inventory in this body.
Its exact formula is `SHA256(ASCII("mathematical_research.workspace_root.v6")
|| 0x00 || canonical_json_bytes(body))`, where `body` has exactly the ten keys
`root_digest_version=6`, `project_id`, `operating_mode="mission_runtime"`,
`schema_contract`, `project_commit_no`, `canonical_authority_digest`,
`predecessor_project_commit_no`, `predecessor_root_digest`,
`predecessor_transition_head_digest`, and `transition_head_digest`.
`schema_contract` has exactly `schema_version`, `migration_set_digest`, and
`schema_object_digest`, bound to the authenticated generation: schema10 cuts
retain `schema_version=10`; the selected schema12 generation uses `12` with its
own registered digests.
The separator is one NUL byte and canonical JSON fixes member ordering and
encoding. A schema12 transition does not alter old root formulas or journal
digest meanings.
The current transition digest binds the request, changed-head references,
auxiliary and Evidence-head deltas, the command's canonical semantic-result
digest, authorization, writer, command, canonical effect, predecessor
transition, and timestamp. The complete replay envelope contains the resulting
root and transition digests, so only its inner semantic result is bound here to
avoid a cycle. Root6 commits that one current transition and its predecessor
chain, not a serialization of accumulated history. The current-dependency and
Capture-artifact coverage roots/counts enter through the transition-head digest
rather than direct root fields. Only the complete audit establishes that all
retained rows still match the chain.

For root6 transitions, the existing journal also stores canonical
`changed_head_rows_json`: the ordered changed revision references and their
payload and full-row digests. Its digest participates in the transition body.
This binds typed bytes to the commitment even if an altered row's local
checksums and head projection are rewritten together. Historical journals keep
this new column null and retain their original digest meaning; an empty root6
delta binds `[]`. The adjacent nullable `result_payload_digest` is populated
only for root6 transitions and authenticates the exact canonical value under
the replay envelope's `result` key. Public changed-head/result envelopes remain
unchanged.

For a native root6 Branch, Strategy, Candidate, or Context revision,
`changed_head_rows_json` also nests two fixed-size revision-local search-index
commitments: `hook_item` and `strategy_connection`. Each binds a root digest and
entry count; `hook_item` additionally binds exact counts for every supported
authored hook field. The changed-head digest therefore binds these summaries
through the existing transition head and root6 chain without adding a root6
body field or another journal. Migrated root5 history has no such nested
binding, including later writes on that migrated compatibility route.

`root_hook_index_node` stores immutable content-addressed balanced Merkle search
nodes. Every node digest binds project ID, exact owner reference and payload
digest, family, canonical key, value digest, child summaries, height, and
subtree cardinality. `hook_item` keys are
`(hook_class, semantic_field, item_index)` and values are the exact authored
items except for Candidate genealogy. There, only authored
`relation == "recombines"` entries are eligible, `item_index` is the dense
eligible ordinal, and the value is
`{"source_item_index": <original genealogy index>, "authored_value": <exact authored relation>}`.
The bound genealogy field count is the eligible recombination count, and
retrieval unwraps the authored value while emitting
`/genealogy/<source_item_index>`. `strategy_connection` keys are exact owner revision references and
values are their authored Strategy connection pointers and roles; this family
is nonempty only for a Strategy revision. Empty-family
roots are domain-separated by project, owner reference, and family. The first
encounter of each owner validates its exact row and nested origin-transition
commitment; later pages validate that origin again, and each hook-item or
Strategy-connection lookup traverses at most one keyed path. The opaque cursor
transports only authenticated index descriptors and seek positions, never an
owner body, query result, or cache. Full
`verify_integrity()` independently rederives both families once for every
native hook-capable revision and requires exact node-union and journal-binding
equality. The table is a derived read projection, not owner meaning, a query
result cache, or cursor-session state.

The journal additionally binds `current_dependency_root_digest` and
`current_dependency_entry_count` for one private Store-owned authenticated
current projection. Historical pre-root6 journals keep both columns null.
Fresh root6 genesis uses the domain-separated empty root and zero entries; each
ordinary root6 command advances the projection's project-commit binding in the
same transaction, even when no member changes. The projection has no command,
journal, lifecycle, semantic authority, or independently advancing writer.

`current_dependency_node` is an AVL search tree keyed by SHA-256 of
`mathematical_research.current_dependency.key.v1\0` plus canonical JSON of
`project_id`, closed family, and exact scope. A state digest is SHA-256 of its
canonical JSON. Each node hashes
`mathematical_research.current_dependency.node.v1\0` plus canonical JSON of
project ID, key, family, scope, state digest, height, and its nullable left/right
`(scope_key, digest, height)` summaries. The empty root is SHA-256 of
`mathematical_research.current_dependency.empty.v1\0`. Its closed families
are:

- `a2_scope`: one scope ID to the sorted open-A2 hold descriptors and exact
  hold/alert row digests;
- `security_evidence`: one permanently disposed exact Evidence revision to the
  sorted tombstone IDs that govern it;
- `security_blob`: one Blob digest to sorted tombstone IDs only while the
  governing directive remains active;
- `security_tombstone`: one tombstone ID to its exact directive, tombstone,
  unavailable Evidence revision, and ordered Blob-link row digests; and
- `candidate_a1`: one exact Mission/Candidate/revision/digest scope to the
  Candidate row, package, alert, and hold identities and row digests;
- `candidate_a1_mission`: one always-present Mission scope to its exact count of
  currently OPEN Candidate-A1 routes; and
- `mission_continuity`: one Mission ID to the latest Executive-Epoch tail,
  active Epoch identity when any, and latest checkpoint anchor; and
- `inherited_current_head`: one migrated typed owner identity to the exact
  immutable source-frontier member while it remains the selected current head.

Routine membership and nonmembership traverse only a keyed authenticated path.
A positive result then validates the exact durable rows named by that state; a
negative result is accepted only when the committed path reaches an empty child.
The verified schema9/root5→schema10/root6 migration derives the complete initial
set once, including every operative A1 route and one Mission count. Current
supported root6 writers update touched Mission continuity and Candidate-A1
route/count members in the same transaction as their authoritative writes;
they also remove an inherited-head marker when its root6 successor advances.
Retained legacy A2 and security state has no new writer route. Full
`verify_integrity()` validates the complete tree and independently rederives the
closed set from durable rows, rejecting missing, extra, duplicate, altered, or
wrongly resolved members.

The same journal row separately binds `capture_coverage_root_digest` and
`capture_coverage_entry_count`. Historical pre-root6 rows keep both fields
null. `capture_artifact_coverage_node` is an append-only, content-addressed AVL
whose logical key is SHA-256 of
`mathematical_research.capture_coverage.key.v1\0` plus canonical JSON of
`project_id`, `mission_id`, `capture_id`, and nonnegative `artifact_ordinal`.
Each node binds that key and exact identity, a nonnegative distinct-current-
coverer count, nullable child digests with their heights and entry counts, and
its own height/subtree cardinality. Its digest is SHA-256 of
`mathematical_research.capture_coverage.node.v1\0` plus canonical JSON of those
fields and `project_id`; the empty root is SHA-256 of
`mathematical_research.capture_coverage.empty.v1\0` plus the project ID.

At each committed root, every raw artifact present by that cut has exactly one
logical entry. Count zero means pending, a positive count means covered, and a
Capture is fully covered only when every artifact count is positive. Distinct
complete-artifact sources in the current revision of one Evidence owner
contribute at most one count per artifact even if a source repeats. A current
annotation head is another coverer only when active and its exact scope names
an existing artifact ordinal and declares complete-artifact coverage; removed
annotations and superseded Evidence source sets
subtract only their exact prior contribution. Raw artifact creation,
Evidence-head advance, annotation revision, path-copy nodes, journal
root/count, project root, and command result share one writer transaction.
Unrelated or semantic no-delta writes reuse the same coverage root and add no
nodes. Prior immutable roots remain addressable at their exact project-commit
cut, so authenticated absence means corrupt or missing projection data rather
than pending status.

[Private operational or separate-project material omitted.]

Typed heads current at the schema9 source cut use the immutable
`workspace_root_transition_retained_head` child of the existing schema10 root
transition. Verified offline9→10 migration captures the complete frontier at
each head's actual revision and source project commit; its existing journal authorization commits
`retained_head_root` and `retained_head_count`. Each child binds transition ID,
kind, object ID, revision, source project commit, payload digest, full
revision-row digest, zero-based ordinal, and canonical proof JSON.
The composite primary key is `(transition_id, kind, object_id)`; transition and
ordinal are also unique. There is no ordinary writer route for this projection.

The authenticated set sorts by `(kind, object_id)`. A leaf is SHA-256 of
`mathematical_research.retained_head.leaf.v1\0` followed by canonical JSON of
the seven bound leaf fields (`transition_id`, `kind`, `object_id`, `revision`,
`source_project_commit`, `payload_digest`, `revision_row_digest`) plus
`project_id`, preventing cross-project reuse. Internal nodes hash
`mathematical_research.retained_head.node.v1\0` followed by the raw left and
right 32-byte hashes. Odd levels duplicate their last node. The empty root is
SHA-256 of `mathematical_research.retained_head.empty.v1\0`. Proof JSON is
`{"siblings":["<sha256>",...]}` in canonical encoding. Direction and depth
are derived from ordinal/count rather than repeated in each proof; duplicated
odd-level siblings must equal the current hash.

Routine target/dependency checks authenticate the current
`inherited_current_head` AVL member, select its immutable binding, validate the
existing transition with direct indexed lookups, and verify one proof in
`O(log N_current_dependency) + O(log R_migration)` work plus indexed point
lookups, independent of later retained-history cardinality `H`. Advancing the
typed head removes only the current marker; the
immutable migration frontier remains. Full audit reconstructs
the authenticated root5 source once, derives its inherited current-head set,
and requires exact equality of every child field and proof, including bindings
whose heads subsequently advanced. Native root6 has no transition, witness, or
root/count authorization and cannot authenticate a forged commit-zero head.
The empty-root constant applies only when a verified brownfield migration has
no inherited current heads. Explicit historical revision reads
retain the existing complete source derivation when needed.

Migration `0010` adds the private current-dependency tables, the persistent
Capture-artifact coverage node table, the revision-local
`root_hook_index_node` table, nullable coverage root/count journal bindings,
root-hook summaries nested in changed-head journal entries, and exact
project-commit lookup indexes on
`transition_journal(project_commit_no)` and
`command_result(project_commit_no)`, exact migration-execution lookup on
`migration_execution(target_schema_version, execution_id)`, plus current canonical-target, capture-origin,
Capture Mission/rowid seek, exact Candidate-revision origin, Executive-Epoch
boundary, prior-checkpoint, Candidate/artifact, Candidate-A1 Mission-route,
closure-root, and Evidence security dependency selectors at those existing
owners. The one schema9/root5→schema10/root6
transition uses `workspace_root_contract_transition`; prior migrations and
historical mathematical bytes remain unchanged. No second journal, transition
registry, audit cache, freshness record, or periodic audit owner is added. The
[Store trust boundary](Subsystems/research_workspace/Architecture.md#store-current-trust-and-complete-audit)
defines routine open, exact operation access, and complete audit separately.

The schema10 route is closed. Native root6 requires zero target-schema10 root-
transition rows, zero target-schema10 migration-execution witnesses, no
migrated retained-head children, and the authentic commit-zero root6 formula.
The migrated compatibility route requires exactly one target-schema10
transition and exactly one linked execution with identical execution/attempt
identity. Extra, orphaned, stale, mismatched, or deleted provenance fails;
deleting a migrated transition/execution cannot reclassify the database as
native. A pre-root6 full audit rejects any target-schema10 witness, and offline
reconciliation examines every execution for its target schema so extras are
ambiguous rather than silently ignored.

[Private operational or separate-project material omitted.]

## Schema12 compact content-index integration

The [compact-index decision](../../adr/20260917_rh_compact_owner_content_index.md)
selects the compact page design implemented in the ordinary Store. This section
specifies its data contract; [Status](Status.md)
owns retained preparation, deployment and remaining acceptance facts. The prior
schema11
AVL target is displaced; no schema11 source compatibility engine is retained.

Direct schema10/root6-to-schema12/root6 migration applies the registered
`0011_owner_content_index.sql` and `0012_owner_content_pages.sql` suffix in one
existing offline transaction, but builds only the final index. `0011` and
earlier migration bytes/digests remain unchanged. The resulting
`owner_content_index_node` table carries immutable authenticated page/source/
position-vector objects; `transition_journal.owner_content_index_json` binds
their descriptor to the existing root6 chain. Immutable object identity does
not require permanent physical retention of superseded index graphs. In the
application-v3 storage generation, only objects reachable from the current
content-index descriptor remain necessary; retained research history is held
within that current index. Old journal descriptors remain immutable commitment
metadata, not promises that their former physical graphs remain traversable.
Pre-introduction journals retain null and their original meaning. Source
schema11 is refused rather than opened with a fallback or relabeled as schema10.

`owner_content_projection.py` owns the digest-bound profile v2 for unchanged
root/delegated strings and exact matching, plus the selected index codec and
typed Capture membership. `owner_content_index.py` and `owner_content_pages.py`
own the single authenticated compact engine; `owner_content_access.py` connects
already-authenticated source revisions to the Store. Runtime never imports the
test candidate. The closed descriptor has exactly `contract_version:2`,
`projection_profile_digest` and `root`; the root has exactly `digest`, `kind`,
`count`, `first`, `last`, `height`, `used_bytes`. Its count is five manifest
role entries (`current`, `events`, `heads`, `occurrences`, `ordinary`), not a
posting or directory cardinality. No consumer may reinterpret that count as
total source or lexical membership.

Copy-on-write multiway pages use byte-bounded physical payloads and authenticated
tuple-prefix compact keys. Immutable source facts and field-position maps are
factored from occurrence, current-head and historical-presence event trees;
overflow and position-vector objects preserve large qualified values. Position
vectors retain exact positions or JSON delta/run-length data
`{first,count,gaps:[[gap,repetitions]]}`; this is not a binary varint codec. Digests,
canonical bytes, profile/domain, scope, ordering, fences, counts, child summaries
and exact positions remain checked. Missing or corrupt objects reachable from
the serving descriptor are integrity errors, not empty query results. Absence
of an obsolete graph named only by an older journal descriptor is not such an
error. Ordinary inventory and checkpoint field presence stay derived access,
not a second FTS database, relevance service,
raw-body index, scientific status table or query-session authority.

Within an occurrence's owner-local field map, the writer may use the existing
delta/run-length form for a short repetitive vector as well as an oversized
one, but only when its complete encoded value is smaller. Tiny and irregular
vectors retain exact positions. An unchanged existing map value is reused in
its original encoding; ordinary updates do not compact or rewrite historical
pages merely because a cheaper representation is now available. This encoding
rule does not require keeping physical pages made unreachable by replacement.
When comparing a previous compact vector for reuse, validate it against that
previous occurrence's field length, not a replacement field's length. A shorter
valid revision may have different positions; that is a changed value, not corrupt
old research. New positions remain qualified by the new field, and malformed
previous vectors remain errors.
The ordinary posting path keeps its existing inline-versus-external-vector boundary. This
writer choice changes neither the digest-bound profile nor the reader grammar,
Unicode offsets, search matches, retained cuts or source qualifications. It
reduces eligible new material, not the size of already retained pages; measured
costs and deployment state belong in Testing and Status.

Physical storage is independent of those authenticated logical page bytes.
`owner_content_storage.py` can store a page as canonical UTF-8 TEXT or as a
versioned `VMRHOCI\x01` BLOB with an eight-byte big-endian uncompressed length
and a zlib stream. The writer uses level 1 only for pages of at least 256 bytes
whose complete frame is smaller than the plaintext. The reader rejects an
incomplete, extra or length-mismatched stream, then applies the unchanged
canonical-JSON, digest, profile and domain checks to the recovered bytes.
Digests, historical journal descriptors, source qualifications and matching are
unaffected; cache accounting charges the uncompressed canonical representation.

The existing `workspace_metadata.application_version` is the compatibility
boundary. `research-workspace-mission-runtime-v2` introduced mixed plaintext and
compressed pages. `research-workspace-mission-runtime-v3` additionally admits
physical lifetime metadata and reclamation of obsolete content-index objects.
New Stores use v3; retained v1/v2 Stores remain readable for their required
backup and explicit conversion paths. Opening a retained Store does not convert
it. Canonical schema12 command writes require v3 lifetime accounting and refuse
v1/v2 until explicit stopped conversion; they do not continue accumulating
obsolete roots in a legacy write mode. Genesis and offline migration initialize
that accounting before admitting v3. A root rebind that leaves the index
unchanged does not allocate or release index objects. Software without the
selected application-version support must refuse that marker, not interpret it
as the older physical layout or assume every historical
descriptor is still materialized. This changes neither schema12, root6, the
projection profile, journal entries nor the registered SQL migration files.

`WorkspaceStore.maintain_owner_content_storage` is the explicit physical
conversion and reclamation owner for an exact stopped schema12/root6 cut. It
accepts either offline/quiesced custody with no active writer or an explicitly authenticated
same-principal active writer lease whose executing processes the Host has
excluded. The latter preserves a paused Goal's writer epoch and full writer row;
it does not release, replace or claim ownership. Ordinary same-Epoch resume must
remain usable. Without an authenticated lease, active writer custody is refused.
Under the existing checkpoint-source lease, initial v3 adoption traces the
current descriptor once, removes objects not reachable from it and initializes
physical incoming-reference counts for its graph. The physical framing,
reachability prune, reference initialization and v3 marker commit atomically;
SQLite compaction is a separate subsequent operation. This stopped operation is
where the previously accumulated obsolete blocks are permanently deleted. It
also retains the lossless page-conversion behavior. Canonical bytes and digests
of retained objects, scientific rows, journal entries, source qualifications,
CAS, logical historical cuts and the paused writer identity do not change.
Final SQLite `VACUUM` returns freed database pages to the file system; deleting
rows alone does not imply that the file has shrunk. Protected BackupSets are
not reclamation targets. A partially completed physical operation must keep its
truthful application marker and be reconciled through this owner, not relabeled
as an older generation. The typed result distinguishes committed physical
effects, conversion, reclamation, compaction, a preserved logical cut and an
unknown outcome, including retained/deleted node counts and whether lifetime
accounting was initialized.
The [stopped Host operation](../workstation_control/Operations/remote-host_RH_Mission_Host.md#stopped-owner-content-storage-maintenance)
owns production selection and process containment. Opening or installing software
does not perform this operation; it is not a logical index rebuild or semantic
audit. Actual size and runtime evidence retain their measured scope.

Bootstrap consumes authenticated `SourceProjection` streams directly, with
private file-backed SQLite ordering scratch and bounded page-construction tails;
it does not first construct an expanded all-history Posting relation. Ordinary
updates consume `OwnerContentDelta`, check exact old source/field preimages and
maintain affected pages under the existing writer transaction and caller
rollback. In v3, that same transaction activates the new content-index graph
before releasing the prior active root. Incoming-reference counts reclaim
objects only after their last reachable reference is released, including
temporary copy-on-write objects that do not survive the update. Shared objects
still reachable from the new graph remain. Rollback restores the prior graph
and its lifetime accounting together with the logical writer operation. Ordinary
writes do not repeat the whole-graph initial sweep, keep each historical physical
root alive, or create a separate garbage-collection service. Independent complete
audit freshly derives sources and field grams, then checks the full graph,
ordinary inventories, occurrences, current heads and
presence events. The actual index never supplies its own expected source oracle.
Scratch is separately connected, not attached to the Store or kept as another
query database, and closes on success/failure.

The one operation-local cache admits at most 1,024 entries and 8 MiB of accounted
raw/decoded canonical views and validation flags. Oversized views may be returned
uncached; this is not an RSS, aggregate-cgroup or transient-allocation guarantee.
For an authenticated strict-decoded compact page, the expanded view's exact
canonical byte charge is derived from the authenticated physical byte length,
removed codec fields, named row fields and repeated typed key prefix. This avoids
serializing the complete expanded view only to count it. Payload-size, hash,
scope, summary, key and child checks remain unchanged; staged/domain values keep
full canonical encoding. This changes neither cache admission nor stored bytes.
Largest source fields/maps/vectors, explicit deltas, source-history inventories,
disk scratch and genuine affected-owner fanout retain their real costs.

The typed `capture_epoch_kind` directory is exactly
`(namespace, project, mission, current_at_cut, root, capture, epoch_tag, epoch_value, capture_kind)`.
The two Epoch forms are `("none", "")` and `("epoch", nonempty_id)`; Capture
kind is `assignment` or `output`. It is current-only, independently source-audited
and separate from lexical matching. It allows the existing observer to select
one exact Mission/Epoch/kind page without scanning unrelated Capture history or
refilling a bounded response. Checkpoint field presence still optimizes only
Candidate `obligations`, `gaps`, `objections`, `circularity_risks` and Context
`known_omissions`, with the exact existing truthiness predicate.

If B is the verified source cut, the single introduction commit M=B+1 binds the
final bootstrap. In v3, the current authenticated index serves both current and
older logical cuts through its retained source origins, head-selection/retirement
events and dynamic Capture occurrences. A requested cut C filters those exact
facts; it does not require the old physical graph whose descriptor was sealed at
C. Cuts C<=B retain truthful introduction/origin disclosure and never claim an
index existed at C. Historical journal descriptors remain available as unchanged
metadata, while only the current serving graph must remain physically reachable.
Existing root5/root6 and schema9/10 verification formulas remain unchanged.

The registered lexical contract preserves 1/2/3-character grams and ordered
Unicode-codepoint positions after casefold, with exact query/field/cut
validation. Its postings bind exact source identity/revision, digest and
origin. Explicit bootstrap also derives exact journal-selected head and
retirement facts: Evidence creation origin need not be head-selection time.
`selected_at_commit` and `retired_at_commit` distinguish current-at-old-cut
membership from retained history without rewalking every old journal on an
ordinary page. They are derived access facts, not new semantic events.

Bootstrap also encounters predecessor Strategy provenance preserved by the
inactive successor upgrade. Recognized authenticated predecessor data shapes
keep their existing readable projections and exact identity/revision/digest;
they gain no modern formal-request selector or writer meaning. Current-format
`mission_strategy` revisions, including historical revisions, still pass their
strict owner parser and retain the same derived formal selectors. Unknown or
malformed current forms are not silently reclassified as historical data.
This is retained-data projection, not an old execution engine or payload rewrite.

[Private operational or separate-project material omitted.]

Root Capture projections are occurrences of the full native dynamic descriptor
at relevant cuts, not just one immutable creation row. Checkpoint intervals,
epoch-terminal membership and exact covered-artifact dependencies define
affected sets; a first checkpoint can genuinely affect earlier
`no_checkpoint` descriptors. Explicit bootstrap must reconstruct those
historical occurrences, while ordinary updates must not silently reindex all
retained captures. Retained-history replay yields each occurrence without
keeping an unused latest full projection per Capture. Only the current-at-cut
pass retains those latest projections; both passes preserve the same custody,
descriptor, coverage and event inventories and exact occurrence derivation.
This removes redundant retention, not the cost of those necessary inventories
or a proven whole-corpus bottleneck. This unchanged-contract mechanism is accepted at source-fit
level; integration, exact defaults/fields/cuts, actual fanout and all-page costs
remain to be verified. Delegated Capture/artifact fields stay their existing
metadata-only readable projections. [Contracts](Contracts.md#authenticated-content-search)
specifies all nine root kinds and eight delegated families.

Scientific Context access has an independent cost boundary. Reading or changing
one treatment still authenticates/validates the selected or affected complete
immutable Context and can hash/write that whole owner. Source-change exposure
authenticates exact cited and current source records, preserving selected
treatments and enclosing qualification metadata; truly whole use may expose
the full semantic Context. Retained source closure, CAS availability/security,
source-sized decoding and indexing work remain real costs. Measure preparation,
bootstrap, owner maintenance, index maintenance, ordinary/interrupt succession,
initial provider request, children and all-page retrieval. No strict delta-local
cost or fixed-size faithful opening for arbitrarily growing independent science
is claimed.

## Historical advisory Context and fixed-cut reads

Historical research uses the same shared worker reader and existing Store as
current research. The historical-only alias and read-grant envelope are retired;
no replacement permission table or automatic grant is stored. The [historical
materiality decision](../../adr/20260831_mathematical_research_historical_advisory_materiality_obligation.md)
retains its scientific decision-local action obligation, without creating a
relevance record, no-trigger receipt, checkpoint field, queue or mutable owner.

Historical-advisory Context retains its version-dispatched logical v2 contract
beside scientific Context v3; historical v1 remains readable. The advisory v2
form distinguishes:

- current head-sensitive dependencies;
- immutable exact historical owner references;
- untrusted capture and source locators;
- semantic discovery lens and source families of interest, not permissions; and
- known omissions and coverage limits.

Only current dependencies become mutable Store dependency-head guards. Each
new query derives its own coherent project-commit cut after the Context exists;
Context need not contain the commit that creates itself. Query continuation
retains that cut independently of later writes.

The implementation reuses the existing Store, immutable revisions, CAS facts,
owner references, and authoritative journal origins. Each delegated read opens
a short verified Store snapshot and exposes only records whose authenticated
origin is at or before the query cut. The inherited native root6 inventory and
search implementation uses v2
retained-key seek continuation with a shared examination quantum `Q=256`.
One response consumes at most 256 candidate positions and may pull one
additional unconsumed lookahead solely to prove continuation. `page_size`
limits returned matches, not examined candidates; a sparse filter may therefore
return `items=[]`, `state=none`, `completeness=page`, and a non-null cursor.
Only `completeness=exhausted` with `next_cursor=null` proves the fixed cut is
exhausted. Continuation resumes after the last consumed position, so the
lookahead is replayed and neither skipped nor duplicated. Exact versioned reads authenticate only selected rows and
origins. Traversal authenticates, materializes, and sorts its complete selected
one-hop target set before slicing pages and emits its native v1 integer
continuation. Revisionless selectors, schema9/root5, migrated root5 historical
rows, and explicit legacy compatibility routes retain exhaustive fallback; an
integer cursor by itself does not select that fallback.
Later owner writes remain invisible to that continuation but are visible
to a later fresh query. Results carry exact handles, trust and match/edge
provenance, cut and scope, continuation, omissions, and bounded coverage
meaning.

The fixed-cut result is not persisted as another Mathematical Research owner,
but any model-visible tool result becomes part of the specialist's protected
Codex/App Server thread history under Workstation Control custody. Ending a
caller/Epoch under the current implementation stops its live reads, not existing
conversation history. All workers may request source bodies; protected thread
retention and no-public-disclosure handling remain unchanged.

Migration `0010` adds ordinary indexes for these existing authoritative rows;
they are not another historical witness or query-state owner. The implementation
adds no second Store, historical service, FTS database, vector index, global graph, all-pairs scan, queue, ledger, or
persisted advisory-role entity. That schema10 generation changes through
migration `0010`'s root-contract widening, retained-head, current-dependency,
Capture-coverage, and revision-local root-hook projections, journal commitment columns, nullable
Evidence-origin field, and
ordinary indexes; owner authority remains unchanged. Deployment and live
activation remain separate decisions.

## Literature sources and derived discovery data

The **discovery index** is derived access data supporting **discovery text
search** and **discovery vector search**, with explicit **combined discovery
search** available where implemented. These
[shared names](Vocabulary.md#research-storage-and-retrieval-names) distinguish
search methods within the same discovery capability from Mission search.

[Private operational or separate-project material omitted.]

The accepted discovery representation preserves these different identities and
relationships without requiring an agent to author metadata for every hit:

- The intellectual work, its exact publication edition/version and the acquired
  manifestation are distinct. Exact bytes, digest, local custody, source URL
  and actual acquisition/version/rights qualifications remain bound together.
  An author manuscript, electronic reprint, published original, excerpt and
  print-saved web/PDF document are not silently interchangeable.
- Original text/Markdown, TeX or source-bundle material, text PDFs and scanned
  PDFs remain available as originals. Source bundles are data, not permission
  to execute TeX, scripts or acquired code.
- Extraction, OCR, notation normalization, passages, vectors and generated
  descriptions are derived access data. Each retains its source manifestation,
  extraction/recipe identity and usable source location. Preserve page and
  article boundaries, including covers and adjacent articles in one acquired
  file. Formula loss, uncertain OCR and unavailable extraction remain explicit;
  normalized text must not replace original mathematical notation silently.
- A passage can expand to neighboring text, definitions, hypotheses, proof
  context and the exact original page image. Page rendering retains source
  digest and page location; transport delivery is qualified separately from
  file creation. A complete captured/extracted artifact is not necessarily a
  complete paper.
- Identified errata, withdrawals and newer versions retain their own exact
  sources and scoped relationships. Preserve the cited older manifestation.
  A version relationship is not automatically a correction, and a correction
  record does not establish its mathematical effect on a Mission result.
- Index source membership, available representations, omissions and extraction
  failures identify the actual searched snapshot. Recipe identity includes
  model revision, query/document instructions, dimensions, precision, pooling
  and normalization where applicable; changed recipes cannot relabel old
  vectors or exact passage handles.

The pinned permissive TheoremSearch tables supply original LaTeX statements,
paper metadata and generated retrieval descriptions under their recorded
license. They are not a full-paper collection or a ready operational embedding
index. Preserve dataset release/record identity and the mapping to a publication
when established; unresolved exact-original/version mappings remain visible.
Generated descriptions and extracted dependency/equivalence suggestions remain
discovery aids, never scientific owner revisions or proof authority.

Confirmed derived-representation defects belong to the source's existing
versioned notice state. An exclusion notice binds the observed source record,
passage identity and text digest, with a factual reason, source evidence and
review attribution. A sparse passage/digest projection accelerates selection;
it is rebuildable access data, not a second correction authority. Repeated
occurrences of those same defective bytes in that source remain excluded while
valid siblings and changed text retain their own eligibility. The original
notice generations, source records, passages and vectors remain preserved;
current notices accompany exact historical reads even when ordinary discovery
excludes the affected passage.

Joint semantic ranking can read a dataset theorem's statement and generated
descriptions together through the existing exact record and theorem identity.
Their independent passage handles, representation labels and qualifications
remain available. Candidate pools use recorded corpus/original-kind provenance and authenticated
canonical-record authority,
not title heuristics or inferred mathematical categories. Pooling and grouping
are derived query behavior; they neither merge scientific records nor require
replacing the existing vectors. The exact ranking profile identifies its model,
input assembly and candidate-selection configuration independently of the
unchanged embedding recipe.

Internal discovery sources distinguish stable work identity, exact scientific
revision or canonical authority identity, and derived extraction identity.
Canonical records retain the authenticated project-state digest and their exact
record location; Mission cut metadata describes availability, not invented
authorship. Their independent authority vector, record-family/identity and JSON
pointer remain in source metadata. The readable record's digest authenticates
that exact deterministic JSON projection; it is distinct from the byte digest
of the entire canonical state file. Canonical availability remains fixed while
that authority is unchanged, so an ordinary feed catch-up does not create
duplicate canonical sources at each Mission commit. Referenced source/proof
paths remain navigation, not evidence that their bodies entered the index.
Structured internal passages preserve authored fields and complete
mathematical units with source locations and content digests. Large units may
have explicitly linked fragments without claiming that a fragment contains the
whole argument. Linked units retain enclosing owner fields once as their own complete context
unit. Each authored entry or exposure-navigation unit names that exact context
unit and digest; no context fields or inherited restrictions are discarded.
Their independent text digests permit identical-vector reuse, while occurrence
identity includes the context reference so changed conditions cannot coalesce. Originals
remain unchanged and readable through the returned complete-record selection.

An exact occurrence group stores no new scientific result: it presents repeated
eligible text within one work, with each contributing immutable source and its
qualifications. Complete-unit identity prevents equal fragments of different
arguments from being mistaken for identical units. A marked-complete successor
extraction may become the discovery representation for the same original;
older extraction records and vectors remain useful for pinned reads. Vector
reuse requires identical text and the unchanged embedding recipe, independently
of occurrence grouping or joint-ranking score reuse.
The complete-unit grouping key additionally binds the source record,
representation, semantic-unit ordinal and full-unit digest. Its different
fragments retain separate passage identities and source order; it is distinct
from the shared-text key used for retained revision occurrences.

The internal feed retains completed predecessor bindings, canonical checkpoints
and cumulative counters under `prior_extraction` during an explicitly selected
v1/v2-to-v3 recipe transition. Its
canonical availability binding and source identities are separate from the
resumable page cursor. The finite internal vector population pins the resulting
index generation and latest-complete structured selection; its completion describes those
distinct text/recipe inputs, not all research artifacts or semantic recall.

An explicitly selected source-checked transcription supplies a named single-page
scope, clean mathematical page or complete mathematical unit alongside raw
extraction. It records the exact original digest, physical anchor page,
transcribed scope, kind and reviewer/method/date provenance. A cross-page unit
retains every supporting physical page and reviewed image digest as well as
its anchor, keeping its definitions and hypotheses source-bound. The ingestion
owner verifies original identity and all page extents; the recorded comparison
and unit completeness remain attributed review, not machine verification of
the mathematics.
Raw extraction and original images remain available. A changed transcription
creates a distinct derived source record and passage identity; older exact
handles remain readable. A clean page preserves its on-page mathematical and
proof content without claiming to complete a proof continued elsewhere. A
mathematical unit identifies its exact statement/definition scope without
claiming to transcribe the complete source pages or proof. Neither selection
changes the embedding recipe or makes shorter passages universally preferable.

Derived indexing reuses unchanged fingerprints, extracted sources, locations
and applicable vectors. Source/recipe changes update their actual dependents;
querying or an unrelated Mission write must not rescan all history. Derived
representations remain replaceable without changing originals or scientific
meaning. Disposition, deletion, quarantine and access changes must reach derived
read/search surfaces so a stale index cannot disclose restricted source bodies.
Keep private bodies and queries local to the selected matching runtime; do not
create a remote fallback or another scientific Store to simplify indexing.

Actual scientific use continues through the
[existing selective Evidence custody contract](Contracts.md#scientific-use-retains-existing-custody).
No automatic source-per-Capture or search-hit interpretation follows. Extraction
and search formats are accepted design; actual schema, selected implementation,
qualification and installation remain separately recorded by their owners.

## Raw capture and Evidence CAS

The Epoch/root/lineage bindings below are the current custody contract. Target
continuity and current supervision are distinct from original creation and
authorship; they do not rewrite provenance or by themselves add access to
uncaptured predecessor plaintext. Any new cross-context custody route must
establish its actual authority and exact material rather than infer either
from a successor's appointment.

A raw capture contains factual provenance and one or more readable artifacts.
Artifact bytes are content-addressed. A digest deduplicates bytes only; it does
not merge provenance, authorship, independence, interpretation, or Candidate
genealogy.

`executive_epoch_id` may be null for retained compatible facts. When non-null,
the exact Capture must resolve to one authenticated same-Mission event chain
with exactly one `bound` event: authorization precedes binding, and binding
strictly precedes the Capture's project-commit origin. The chain may later be
terminal, so authentic output arriving after failure remains capturable. Writer,
semantic no-op, exact replay, exact read, discovery, changes-since-checkpoint,
reconstruction, and full audit fail closed if this bounded lineage or the exact
Capture/artifact origin is absent or corrupt.

Explicitly adopted root material uses this same owner and CAS. Its raw-capture
identity binds the Mission, Executive Epoch, bound root thread, declared
nonempty channel label, and exact text. Evidence scope and interpretation do
not alter that factual identity, so an exact retry after a later Evidence
failure reuses the already committed capture. No exhaustive tool-output or
transcript inventory is stored.

Preparing a Capture from in-memory bytes derives descriptors and identity
locally. File-backed preparation first checks for durable custody so a replay
can proceed after the producer file disappears. Commit checks existing custody
in both cases. Adoption passes the Capture ID forward only after a successful
commit or authenticated replay. The Evidence transaction separately verifies
the Capture origin, exact artifact ordinal, access and Blob contents. A failed
interpretation can leave the factual Capture committed for a later retry.

Native assignment/output delivery returns one custody outcome for the exact
observation identity. Success names the committed capture reference. An
ordinary owner rejection instead retains a content-free
`capture_recovery_required` outcome with the owner code, exact
root/parent/child lineage, and the existing
`interpret_material.capture_scopes[].adopted_root_material` route. The notice
does not copy the assignment/output: the exact plaintext remains in the Codex
thread until same-root recovery adopts those already-visible bytes into this
Raw Capture/CAS owner. The Host attempts to persist the notice; successful
persistence makes it restart-stable, while persistence failure emits a local
content-free warning and retains the in-process outcome when possible.
Successful direct capture or exact matching-lineage adoption establishes
custody and requests durable clearing. A failed clear leaves custody valid and
the notice unresolved for exact replay. Independently sourced material without
exact matching lineage remains ordinary adopted-root material and does not
clear the notice. A successor may preserve/report an unresolved predecessor
notice, but has no authority to claim or retrieve predecessor plaintext, use
that observation as support, or clear it; that cross-thread custody route
requires a separate security/authority decision.

Unrelated owner state does not depend on notice resolution. A Candidate or
Admission case binds only exact material it actually relies upon, so additional
unresolved notices do not enlarge that case or its readiness obligations.

Availability requires committed metadata, a complete closure, verified
readback, and absence of a governing security disposition. Missing, corrupt,
deleted, quarantined, or security-disposed content remains represented but
cannot be used as ordinary Evidence. Closing a directive releases an otherwise
valid shared Blob while its exact Evidence tombstone remains permanent. Repair
or replacement creates new facts; it does not silently change historical bytes.

Recovery readback is compact by default. An exact retrieval handle emitted by
that reconstruction can select a complete current owner document or one
complete raw-capture artifact. Selected artifact readback carries the Capture
document, logical and media metadata, byte length, and a reversible text or
base64 representation of every committed byte; it does not add Evidence
meaning or an output-size acceptance threshold.

Interpretation is stored separately as an Evidence meaning revision or a
complete-artifact no-current-delta annotation. This separation lets later
executives reinterpret preserved material without rewriting the original
capture.

## Candidate A1 data

A purported complete proof or disproof Candidate and its A1 protection are
committed atomically. The hold survives restart, checkpoint, backup/restore,
and author claims of completeness. No old complete-route, Campaign, aggregate
Mission, formal-result, or operator record can clear it.

Independent Admission and any later disclosure review reference the exact
Candidate revision and supporting Evidence while leaving the preserved
noncanonical record intact.

The source-side Candidate A1 triage path reuses the existing Raw Capture/CAS,
Evidence, and A1-resolution owners rather than adding a triage table or ledger.
One exact direct-child submission is the sole Raw Capture source for one
deterministically identified reserved triage Evidence revision. The Evidence
binds the frozen Candidate identity, revision, and digest; reviewer and grant
provenance; disposition; finding; exact concrete defects when invalidated;
optional exact cited Evidence; limitations; and non-inferences. Optional cited
Evidence must be a valid exact reference but need not occur in the Candidate-
authored transitive mathematical closure. Other sources actually used may be
identified in the existing finding prose. A newly discovered concrete defect does not need a preexisting
Evidence object because the captured review submission itself supplies the
source for the reserved Evidence.

`invalidated` creates one immutable exact-A1 resolution while preserving the
Candidate and A1 history. `admission_ready` persists the triage Evidence but
leaves that A1 OPEN. Author withdrawal, uncertainty, and missing confirmation
do not create either terminal disposition. Neither record is an Admission Case
or canonical/public result. Additional related Workspace material cannot
enlarge a later Admission Case beyond the exact Candidate and the transitive
mathematical basis that claim actually relies upon.

## Complete-claim Admission data

An Admission Case is one reserved immutable Evidence revision. It binds the
exact OPEN `admission_ready` Candidate and triage Evidence, proof/disproof
disposition, exact claim, Candidate-author and triage-reviewer provenance, and
only the sorted transitive owner-revision closure the Candidate actually relies
on. The closure supports Evidence, Context, Branch, and Candidate revisions;
unrelated heads, captures, formal output, or Workspace neighbors never enter by
association.

A same-case objection correction has the existing Admission Review subtype and
a new immutable Evidence identity derived from the Case and original Review.
Its `prior_review_ref` preserves the exact predecessor. Each
`objection_resolutions` row binds one original objection index to its mathematical
resolution and exact cited owner revisions. An ordinary Review retains its
original payload and identity. The effective Review and its predecessor, when
present, travel with the exact authorizing Decision in inactive readback.

The independent Admission Review and Admission Decision are separate reserved
immutable Evidence revisions. Each carries exact Case/Candidate references,
direct-child role and Context/grant provenance, its captured submission,
disposition, findings or decision basis, limitations, and non-inferences. A
Review may be `material_objection` only with one or more concrete preserved
material mathematical objections, or `no_material_objection`. A Decision may be
`reject` after either Review disposition, but it must carry the admitter's own
one or more concrete preserved objections sufficient to defeat the exact frozen
claim and exact cited sources actually used, including sources outside the
Candidate-authored Case basis. A Decision may be
`authorize_exact_delta` only from exact `no_material_objection` and with no
Decision objections. Generic uncertainty, incomplete review, or operational
readiness produces neither a rejecting Decision nor an A1 resolution. The
admitter is disjoint from the root, Candidate author, A1 triage reviewer, and
Admission reviewer. These three Evidence records remain proof-neutral and
create no canonical, Strategy, Mission, or public effect.

Committing a valid `reject` atomically appends the independently invalidated
resolution for only that exact A1. The earlier `admission_ready` triage Evidence
and its disposition remain immutable and exact-readable alongside the rejecting
Decision, Decision-authored objections, exact cited source basis, Candidate, and
prior OPEN history. The resolution
is not a canonical RH result and grants no public effect. Case, Review, and an
authorizing Decision do not resolve A1.

The canonical admitted result is not another Admission record. It is the closed
project-level `admitted_result` inside tracked `research_state.json`, with
`target`, symmetric `proved` or `disproved` disposition, exact theorem or
counterexample claim, exact Candidate reference, and exact Admission Decision
reference. The canonical writer changes only that project terminal form.

After the canonical delta is committed into an exact selected release, the
inactive Workspace rebind records one idempotent transition-journal command and
updates the canonical authority binding without changing mathematical owner
heads or admitting a successor. Recovery v4 projects the exact admitted result.
The matching exact A1 becomes terminally resolved by that canonical binding,
while its Candidate, triage, Case, Review, Decision, and prior OPEN history
remain exact-readable. A subsequent closeout-only epoch records ordinary
Strategy/checkpoint owners; those downstream records do not alter the admitted
result.

### Intermediate claims at a Mission cut

For intermediate claims the Store and the release have complementary roles.
The authenticated release supplies revision zero for claims already present.
The Store retains the protected publication and its predecessor when a live
admission succeeds. A claim introduced during research begins with its first
publication. Its dependencies identify exact records. A historical read
preserves those selections even after a premise changes.

The publication and the finding authorizing it belong to one atomic Store
operation. For an ordinary BSD case the authority is the exact Review.
Where a separate admitter is required, the authorizing Decision binds the
Review. Readers can retrieve the actual evidence for either path, including
the reasoning and qualifications, separately from the published item.
Two publications about the same claim must
respect the current predecessor. A superseding publication does not rewrite
old Cases, Evidence, or the release file. The Store cut identifies which
publication a reader may use. A discovery index can lag that cut, so its
passages must resolve back to the effective item before current reliance.

## Formal Session and Attempt data

A formal Session is a deterministic Mathematical Research record bound to one
current Strategy-selected bet and one exact Context revision. It exists before
provider effect. Workstation Control separately stores the concrete Attempt,
provider source, staged Context/CAS material, journal, process identity,
terminal or unknown effect state, output, scratch custody, cancellation, and
force-stop facts.

When a terminal Session names output custody, its exact raw Capture retains the
same Mission, Session assignment, Attempt/result identity, producer-derived
observation and provenance, Session-genesis digest, terminal state, and
provider-effect certainty. The Capture's authenticated origin must fall
strictly after Session genesis and before the terminal Session revision. These
are existing owner facts and journal/CAS bindings, not a second result ledger.

No cumulative research-budget record or repository deadline controls these
records. A corrected retry is a new Attempt with an explicit correction basis;
the original Attempt and its unknown or terminal state remain immutable.

## Backup, restore, and recovery data

Backup binds a copied SQLite snapshot, every committed CAS object represented
by that snapshot, the canonical authority binding, schema/migration history,
exact source workspace, and external reconciliation facts. A repeated rebackup
after a crash retains one stable operation-owner identity and exact abandoned
lease history.

The accepted ASR-0A checkpoint-source owner acts only after the Continuation
Checkpoint has committed. It first attempts the existing source-operation lease
nonblockingly. Before releasing the writer it retains the existing logical-image
(`page_count * page_size`, including committed WAL pages) and destination-capacity
admission, including the 2 GiB reserve without credit for deleting latest/claimed
sources. This is an observation, not a reservation against concurrent filesystem
use or a bound on later growth or duration. On the callback-enabled Host path,
the existing checkpoint child
quiesces the writer, authenticates the exact committed cut in a pinned SQLite
read transaction, and uses the ordinary successor claim to reacquire writer
authority. Both that custody and the durable unpublished intent precede the
private acquired callback's normal semantic checkpoint result. The same child
keeps the source lease and copies/finalizes outside the ordered-write FIFO while the successor
may write. Acquisition is not source publication or backup success. CAS traversal,
BackupSet creation, transfer, compression, and exact copy/identity/protection
verification occur later against the frozen copy; routine claimed schema12
backup does not rederive the complete semantic/history/index audit. The source
finalizer, not the callback's writer handoff, carries database-sized copy and
readback work. Callers without the private callback may use the existing
synchronous handoff through the same source owner.

The pinned read transaction binds the authenticated quiesced project/root/
authority/checkpoint cut, not an arbitrary snapshot of a running writer. Native
SQLite backup copies it in bounded steps through an FD-only destination VFS.
The exclusive/no-follow stage descriptor is never reopened writable by pathname.
A separate witness descriptor records the expected SHA-256 for every 4096-byte
destination block from actual successful writes, replacing the witness when a
block is rewritten. Before each bounded step, available space must cover the
remaining destination and witness requirements plus the existing 2 GiB reserve.
Low space or cancellation aborts this source attempt and releases the anchor;
there is no automatic retry or added scientific/WAL-size cap.

SQLite backup must reach `DONE` and finish successfully. The read anchor is
released immediately afterward, before independent destination readback checks
every block witness and computes the whole-file SHA-256. Standalone validation,
file `fsync`, mode `0400` and closure of the writable descriptor precede atomic
publication. A read-only descriptor is retained across rename and directory
`fsync`; reuse of the verified digest requires proof of that exact same protected
object, not merely a matching pathname or length. With that proof there is no
second full published-file rehash. Unsafe or nonempty `-wal`, `-shm`, or
`-journal` sidecars still fail a standalone source. In-memory buffers are bounded;
the block witnesses occupy a separate temporary file rather than a database-
sized in-memory digest list.

If acquisition-phase source-operation contention, unavailable database/capacity
measurement, insufficient capture capacity, or a failed writer release occurs,
the snapshot is skipped only
when one zero-wait SQLite writer-exclusion transaction proves the same original
writer and checkpoint cut while exact marker checks reject incomplete takeover.
That result carries the preserved original lease. This handoff creates,
replaces, or deletes no source; any concurrent source operation remains
authoritative for its own slot effect. The acquired callback already has proven
successor custody; published and post-release capture-failed source outcomes
carry that safely reacquired successor lease. The callback itself retains the
normal semantic result rather than adding a public source-result status.
The insufficient-capacity warning carries the observed required, available and
reserve byte counts through the existing Core/CLI/Host warning boundary; it does
not report a capture attempt, change source retention, or erase checkpoint success.
Exactly one of those active-writer proofs exists. Unsafe or unverified ownership
remains an operational error, but never changes the fact that the checkpoint
already committed or turns it into a mathematical rejection. Exact current
checkpoint replay re-proves the same-principal active writer and checkpoint in
one zero-wait transaction; historical replay does not acquire writer authority.
An operation-lease teardown failure after a complete source outcome retains that
outcome only after exact active-writer proof; one bounded warning names the
teardown and original outcome without claiming source-lock release. After the
acquired callback, finalization permits later successor commits while one pinned
read transaction authenticates current writer/authority and the original historical
checkpoint cut. This is not a demand to freeze the live project at the old cut.

The source owner retains at most one replaceable newest unclaimed database copy
and one immutable claimed copy bound to the existing single ASR pending
transaction. Claiming consumes the selected newest source identity; later
checkpoints may replace only the unclaimed copy. Exact finalization releases the
claimed copy. The last good latest/claimed pair and ordinary keep-two protection
are unchanged by acquisition or unfinished verification. One durable unpublished
intent binds the in-flight source attempt; it is not a snapshot, BackupSet,
backup receipt or resumable saved cut. After a crash its exact partial bytes are
discarded, never reopened as the old cut or promoted. There is no checkpoint
queue, source-history ledger or freshness state. A SQLite backup of an arbitrary
active-writer cut remains inspection-only; the selected route instead pins and
authenticates its exact quiesced cut before successor reacquisition. Neither
kind of internal coherence proves future source-incarnation exclusion.

The ordinary root-bound BackupSet is derived from the claimed copied database.
It selects the completed checkpoint and unambiguous current-head journaled
closure from that image, keeps the persisted canonical source commit distinct
from the executing release SHA, and creates no writer lease or Mission,
lifecycle, Host, or provider effect. The database cut establishes internal
coherence only. Activating a restore additionally requires an exact trusted
operational fence that binds and affirmatively excludes the source writer
incarnation; mere unreachability is insufficient, and checkpoint creation does
not manufacture mathematical Evidence for that later operational act.

A new claimed schema12 image records `integrity_result=checkpoint_copy_verified`
and `restore.sqlite_integrity=not_run`. Its binding projection authenticates
metadata, checkpoint and closure identities and counts; its digest is not a
claim that all retained semantics or indices were independently audited. Image
digest/extent, complete committed CAS, read-only tree and successful exact copy
receipt remain required. An independently pinned inspection returns both full
audit flags false for this basis. Legacy `integrity_result=passed` generations
retain their actual audited meaning. The explicit full portable verifier may
establish a new full-audit result for an operation; it does not rewrite an
immutable copy receipt or create an automatic recurring audit requirement.

`inspect_installed_current_backup` verifies an existing exact source-bound cut
without creation, overwrite, or a writer claim. Its source/release facts do not
establish the Workstation pending transaction by themselves. The private
`owner-create-asr0a-backup` and `owner-inspect-asr0a-backup` commands retain
their fixed installed-release request boundary alongside the newer private
preflight, claim, and source-finalization commands for their existing prepared
and pending consumers. Ordinary claimed-checkpoint backup instead uses
`prepare_claimed_checkpoint_export` and `PortableBackupReceiver`: one immutable
source offer identifies the claimed image and full committed CAS without another
source-sized BackupSet or restore-test copy. The native-free off-host receiver
verifies file hashes, fsynced byte readback, deletion fence and protected restored
closure. Its genuine copy proof completes the canonical manifest, with
`checkpoint_copy_verified` and SQLite integrity `not_run`; it does not open
SQLite, load native code or manufacture full-audit evidence. Exact receiver
acceptance binds that manifest and original source export before the claim can
be finalized. The temporary raw receive becomes the same canonical BackupSet
for compressed custody, not a second retained backup format or science owner.

A separate portable verifier may verify an exact read-only moved copy; it
relaxes only materialized-root equality, retains the manifest-to-SQLite
source-root provenance check, and returns scalar facts with no recovery or
writer capability. Before reading payloads, portable verification requires a
plain root and tree: no symlinks or junctions, only directories and single-link
regular files. Its exact closure includes directory entries as well as files,
rejecting unbound directories and case-folded path collisions. Verification
observes protection without creating probe files or changing ACLs, payloads,
or membership. Copied histories retain their original source-root-bound journal
and command provenance; a portable move does not rewrite those identities.

`prepare_portable_side_by_side_restore` is the same Recovery owner's trust
transition for an already materialized portable BackupSet. It re-verifies that
copy, checks live canonical authority, and creates one verified read-only
side-by-side restore under an explicit existing parent without consulting the
vanished source paths. This process-local primitive does not decrypt an ASR
`payload.gpg`, expose a Host/CLI recovery operation, acquire trusted operational
readback, issue a source-incarnation fence, or authorize takeover.

`import_portable_backup_to_staging` is the narrower disposable-staging trust
transition. It accepts only an exactly authenticated direct Mission
generation at schema9/root5, schema10/root6 or the selected schema12/root6 target,
an independent physical target
of the form `research-staging/workspaces/<Mission>`, and an installed source release
whose immutable canonical archive authenticates the BackupSet. That source
release identity is distinct from the importer release executing the function.
The operation copies the BackupSet, rebinds only its physical root identity,
appends one staging-principal writer epoch, and ends quiesced. Mission revisions,
project commit/root, canonical authority, checkpoint, CAS, and all mathematical
meaning remain exact; the source is reverified unchanged. The scalar report
retains the selected source's actual full-audit flags rather than promoting a
checkpoint-copy receipt to an audited one, and grants no writer capability.
Prepared migration source/target admission still requires audited receipts;
ordinary external staging import remains schema9/10 only. This import is not schema migration, takeover,
selection, start, source-writer exclusion, or production effect.

The initial accepted remote staging materialization used generation
`checkpoint-5161-82acbf0cebc7d0b97e67fe33eeab3ae4d87d120f07d0b4aa914e040f383aed0f`,
manifest `bab6dbcbf5c6c9724356365bae5eb57ecaf4998de9ad0cb3e38ae979d7a90c70`,
source release `0000000000000000000000000000000000000000`, and importer release
`0000000000000000000000000000000000000000`. Its authenticated
schema10/root6, quiesced, no-current-writer source took `direct_schema10`; no
migration evidence was published. Source and selected BackupSet trees remained
separate, contained, frozen, and equal at tree digest
`fe9e58a3eccdb01b7df34b252450b0f19bb9f63bbc127b8a957fad1ea7c84e5e`
while only the staging physical/writer state was rebound. This is accepted
staging data-path evidence, not production migration, takeover, canonical
change, or mathematical progress.

The same `migrate_portable_backup_to_staging` owner admits exactly two
side-by-side transitions: schema9/root5 to schema10/root6 and direct schema10/root6
to schema12/root6. The latter supports retained-source observer verification
without changing the protected source generation. The source/executor-bound
operation identity explicitly distinguishes the pairs: the default schema9
identity and report v2 remain byte-compatible, while explicit schema10 uses
operation v3 and report v4 for the schema12 target. The old prepared-schema11
operation/report is not reinterpreted or retained as a fallback. There is no
caller-selected target schema or
general portable-migration exception. The process-issued verification scope
binds the source pair, exact operation root, source BackupSet and migrated
successor; ordinary source-location checks remain unchanged outside that scope.

Portable migration closeout fully verifies both immutable trees once for their
semantic reports. Before describing either result, it freshly rechecks the
physical tree, bytes and protection and requires equality with the verified
BackupSet, including changes that might occur during the other tree's audit.
Report construction does not repeat complete Store semantics. The standalone
public portable verifier still performs full verification; neither report
grants authority or caches verification across operations.

[Private operational or separate-project material omitted.]

[Private operational or separate-project material omitted.]

[Private operational or separate-project material omitted.]

[Private operational or separate-project material omitted.]

Restore is side-by-side and read-only until an explicit takeover. It never
auto-starts a Host, relaunches an Attempt, fabricates a checkpoint, or changes
canonical state. Recovery reads current successor owner heads and exact
in-flight Attempt facts; old aggregate recovery projections are not current
writer authority.

Schema6/root3, schema7–8/root4, and schema9/root5 snapshots retain their exact
historical verification contracts. In particular, the existing schema9/root5
BackupSet manifest remains valid without conversion or resealing, including
generation `prod-20260906-01`, manifest SHA-256
`9142661c46957764f39400703fd10b5eca12b2565ce5f8b10b59c295873fecdd`.
This is a compatibility requirement, not evidence of inspecting that production
copy in the local tranche.

[Private operational or separate-project material omitted.]

The public stopped `prepare-store-root6-prerequisites` owner composes the
existing backup/migration owners without adding state: it quiesces the exact
current writer, checkpoints and normalizes the live SQLite source to DELETE
journal mode, creates or revalidates the exact source BackupSet, performs or
reissues the exact offline migration, and creates or revalidates the target
BackupSet. The same source, migration, and target identities are required on
replay. The live database physical identity, selected/bound source release,
Host state, provider, and canonical state remain unchanged.

[Private operational or separate-project material omitted.]

Selecting that migrated database for production is a separate stopped
transaction. With exclusive access to the affected database, release and binding,
one fixed transition marker binds source and target BackupSets, migration,
database identities, selected
release, environment, and Mission binding. Native Linux
`renameat2(RENAME_EXCHANGE)` exchanges the fixed live database and one fixed
same-filesystem slot without replacement; replay derives progress from the two
physical/logical database identities and the three configuration identities.
Every start or activation path rejects an incomplete transition. A completely
selected but still-stopped target retains one paired rollback window: rollback
restores the predecessor database together with its release, environment, and
binding. Start first validates target-release compatibility with the exact
stopped Host state and performs provider preflight. The durable `start`
direction then permanently closes that window before Store/runtime readiness.
After runtime opening, a durable `launch` direction precedes service start;
replay binds the source exchange and target physical identities while allowing
the target's logical bytes to contain accepted writes. Any later failure is
forward-only, and no post-start write is rolled back by this mechanism.

## Inactive predecessor upgrade

The `.6` successor conversion is an exact inactive transition. It reads the
retained predecessor, constructs all successor owner revisions and schema
changes, validates the complete result, and only then replaces the inactive
workspace under the migration owner. It preserves historical rows, raw output,
CAS objects, backups, and prior receipts for provenance while retiring their
old writer/coordinator meaning.

The successor Strategy begins launchable and selects one genuine opening
investigation: a real public source lookup, a useful deterministic computation,
and an independent delegated check must be interpreted and synthesized. Its
immutable successor-v1 handoff text remains retained only for exact migration
and replay. Every current ordinary Strategy handoff records
`mission_continuation=continue`, including redirect or no presently productive
route; only the exact admitted-result reaction may record `closeout`. This is
part of the research bet's continuation meaning, not a token, time, epoch,
worker, or activity budget.

Conversion, inactive upgrade, deployment, and runtime start are separate
actions. A successful local conversion test neither changes a remote workspace
nor starts research.

Before upgrade selection, the read-only owner preflight strongly reverifies a
candidate BackupSet and returns it only when its source release, inactive
schema8/root4 envelope, current owner heads, complete logical database, and
referenced CAS bytes still equal the live Workspace. It acquires no migration
lease and writes nothing; the mutating upgrade repeats its own fenced checks.

## Historical and finite-computation data

Historical Campaign controls, Card 11 artifacts, qualification profiles,
aggregate receipts, old Mission bundles, and earlier workbench snapshots remain
where retention or Git history requires them. Current code may read only the
minimum needed for migration, recovery, or evidence interpretation. It must not
revive their old coordinator, approval, quota, retry, or acceptance semantics.

Remote exact/numerical execution receipts are finite-computation evidence.
Their process telemetry and collection records are operational facts, not
Mission Strategy, proof status, or autonomous-research limits.

## Native development MCP data

The native developer source under
`systems/mathematical_research/services/native-development-mcp/` composes existing
source, research and staging evidence. This section describes that source's data
handling; [Status](Status.md) owns installation and demonstrated behavior.
The [contract](Contracts.md#native-development-mcp-contract) and
[operating owner](Operations/Native_Development_MCP.md) retain the distinction
between navigation, substantive grounding and evidence for a particular claim.

`src/source.rs` returns source-file handles binding the explicit Git worktree,
resolved commit or `worktree` selection, checkout HEAD, relative path, content
SHA256, source kind and tracked status. Current file hashes describe the selected
dirty bytes; HEAD alone does not. Mutable search continuation binds its query,
inventory metadata and pending-file hash, but is not an atomic multi-file cut.
Use an immutable commit when that consistency is needed. Default inventory is
tracked source; an explicitly selected eligible new file can be read, while
ignored/private/generated data retains its separate evidence owner. Missing or
excluded files are not evidence of absence from the whole system.

`src/research.rs` uses the private Core operator reader, not a second database.
Research handles/cursors retain the original project, Mission, root incarnation,
project commit, root, transition-head and canonical-authority bindings. The
`research_query` branch in `mission_observation.py` reuses `mission_retrieval.py`
at that fixed cut. Its process-private signing context is separate from live
participant/Epoch identity and creates no Store row or cursor ledger.

Large selected research results have one transient presentation slot in the MCP
process. Its handle binds the complete serialized result digest; pages retain
that digest, original source bindings, byte extent, page digest and continuation.
The slot expires when another large research result replaces it or the process
ends. Expiry is explicit, not an empty or exhausted result; reissue the exact
bound selection when still available. This slot is not a research Store, durable
checkpoint or replacement documentation cache. Content already returned to the
native conversation keeps that conversation's existing custody. Core reads and
serializes the complete selected result before presentation paging, and existing
selected-artifact integrity work retains its full cost; small output is not a
claim of cheap source execution.

[Private operational or separate-project material omitted.]

## Documentation and generated data

Current durable intent lives under `docs/systems/mathematical_research/**`.
Operations receipts and historical ADRs preserve what happened. Generated
maps, packs, manifests, interface snapshots, and test reports support
navigation or verification but do not own mathematical truth.

## Retention, privacy, and secrets

- Preserve canonical state and Git history.
- Preserve raw mathematical output and exact failure explanations when they may
  improve future research.
- Preserve historical receipts as provenance without requiring new receipt
  production.
- Never store provider credentials, personal browser sessions, or inherited
  secret environment values in a Mission workspace, CAS object, result,
  checkpoint, log, backup, or documentation artifact.
- Ordinary research bytes are not rejected, rewritten or quarantined by a
  speculative secret-looking-text classifier. Credential isolation and explicit
  restricted-file/quarantine dispositions remain the protection owners; existing
  quarantined material is not reclassified by this change.
- Redaction removes sensitive data only; it must not rewrite mathematical
  meaning or manufacture completeness.
