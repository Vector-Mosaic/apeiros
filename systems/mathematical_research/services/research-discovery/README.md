# Shared mathematical-source discovery engine

[Private operational or separate-project material omitted.]

[Private operational or separate-project material omitted.]

## Execution and ownership

`rh-research-discovery usage --format json` is the safe handshake. A private
administrative stdio session is:

```text
rh-research-discovery serve --database /private/discovery.sqlite --writable
```

The persistent daemon has distinct read and administrative sockets:

```text
rh-research-discovery serve --database /private/discovery.sqlite \
  --socket /private/discovery-reader.sock --writable \
  --admin-socket /private/discovery-administration.sock \
  --source-config /private/source-roots.json \
  --embedding-config /private/embedding-runtime.json
```

The read socket accepts only `usage`, `status`, `search`, `read`, `render_page`.
The separate administrative socket accepts `usage`, `status`, `has_source`,
`ingest_source`, `put_embeddings`, `embed_pending`, `set_source_state`,
`set_source_current`, `set_coverage`, `prepare_original`, `prewarm`. Administrative requests
are not forwarded by the model-facing Core reader. Each request and response is
one UTF-8 JSON line, with an optional echoed `id`. Success is `status:"ok"`;
failure is `status:"error",error:{code,message}`. Errors do not expose source
bodies or provider credentials. Socket paths must be absent, absolute and in a
private owner-only directory; an occupied path is never unlinked speculatively.

[Private operational or separate-project material omitted.]

Concurrent connections use separate SQLite connections. Ingestion commits a
bounded source or embedding batch; inference happens outside database write
transactions. The one configured embedding subprocess is shared and serializes
its actual model batches, while unrelated reads can continue. No query reloads
the model or parses the original collection. `SIGTERM`/`SIGINT` stops admission
of new work and preserves committed index transactions. An interrupted embedding
batch has no partially committed vectors; its uncompleted texts remain pending.
Indexing callers must log batch acknowledgments and useful remaining work before
corpus-scale operations. Signal timing, recovery bounds and scale performance
require their actual staging qualification.

### Fork a completed derived index for an independent deployment

`fork-index` is a local operator command, never a reader/admin-socket request:

```text
rh-research-discovery fork-index \
  --source /private/current/discovery.sqlite \
  --destination /private/selected-deployment/discovery.sqlite \
  --progress-log /private/selected-deployment/fork.jsonl \
  --expected-index-id EXACT_OBSERVED_INDEX_ID \
  --expected-generation EXACT_OBSERVED_GENERATION --format json
```

The source opens read-only and holds a single SQLite snapshot. Online backup
copies its committed main/WAL view while subsequent source writers may proceed.
The destination, its `.fork-partial` sibling and the progress log must all be
absent, with exact absolute private parent directories. Existing files or
sidecars are never overwritten. The fork preserves source records, vectors,
notices, coverage and historical computation records, then assigns a fresh
index incarnation and records its parent index/generation and page extent in
`meta` under `fork_provenance:<new-index-id>`. Exact source handles survive;
earlier index-bound cursors fail. Inherited completion records are retained
evidence of the original computation, not a claim that inference ran again.

Only the finalized standalone index is linked atomically at the destination,
without replacing an intervening file. Its copied connection is closed and
has no WAL dependency before publication. A future writable daemon may select
WAL normally. This does not transfer or configure originals, Core state, feed
cursors, service selection or GPU models. Enroll exact originals separately and
start a new root/index-bound internal feed; never relabel the staging feed as
production coverage.

Progress JSONL is file-synced at each SQLite copy step and reports total,
copied and remaining pages, elapsed time and terminal publication state.
`--pages-per-step` defaults to `4096`; it selects a progress/interruption work
unit, not a rate limit. SIGTERM/SIGINT is checked between steps and before final
publication. An interrupted or failed unpublished partial is **not usable or
resumable**. Its recovery is an explicit fresh full pass after reconciling the
exact partial/log; at most the selected source page extent repeats. Preserve
needed evidence and never treat a leftover partial as completion. A failure
after publication reports `published:true`; inspect the completed target and
its provenance before considering any retry.

Establish credible sub-hour end-to-end copy/transfer feasibility from actual
scale and throughput before launching a substantial fork. This command does
not provide durable mid-copy resume and must not be used for an operation
expected to exceed one hour. A long held snapshot can retain subsequent WAL
growth; include concurrent writes and available storage in that judgment.
Original data, shared state and independent workload lifetimes remain protected.
This deployment operation creates no backup schedule or disk-failure policy.

The trusted source configuration is:

```json
{
  "external_library_root": "/private/acquired-literature",
  "output_root": "/private/derived-page-and-extraction-work",
  "internal_roots": [
    {"project_id":"exact-project","mission_id":"exact-mission",
     "root_identity":"exact-Core-root","root":"/private/exact-workspace"}
  ]
}
```

Original paths in source manifests are relative to these enrolled roots.
`render_page` verifies the selected original digest and returns a real rendered
page image. It does not accept a caller-provided filesystem root or publication
URL. Internal roots additionally match project, Mission and physical Core root
identity. `prepare_original` is an administrative operation using the same source
bindings and the ingestion module's qualified PDF/TeX/OCR extraction.

Embedding configuration supplies `argv` (absolute local executable first),
absolute `cwd`, exact `recipe_id`, and `dimensions`. The subprocess must implement
the repository `research_embeddings` JSONL protocol. Local-only environment
settings are enforced; no remote URL, downloaded model or alternative provider
is chosen by a search request. Missing runtime, wrong recipe/dimensions,
truncation or invalid vectors fail the description/combined request. A caller
may deliberately select text or literal search independently of that runtime.

The optional daemon flag `--prewarm` prepares the existing signature cache and
selected model asynchronously after binding the sockets. It requires an explicit
embedding configuration and leaves text/status reads available while loading.
The administrative `{"operation":"prewarm"}` performs the same preparation;
it reports actual `warm` or capacity-`deferred` state, cache preparation timing
and unchanged index generation. It creates neither vectors nor index records.
This is service preparation, not Mission activation or a scheduled indexing job.

The selected host lifecycle may reclaim the idle model under shared capacity
pressure without closing the discovery daemon or its cache. While that exact
pressure transition is unresolved, semantic requests fail explicitly with
`embedding_pressure_deferred`; the healthy connection is retained. Text search
remains available. No semantic request silently becomes a text query,
changes numerical recipe, or bypasses the host's release/resume ownership.

## Source and ingestion protocol

`ingest_source` takes a `source` object:

```json
{
  "source_id":"stable-exact-source-identity",
  "work_id":"bibliographic-or-internal-identity",
  "version":"the-exact-known-version",
  "title":"Identified original",
  "corpus":"external",
  "original":{"sha256":"64-hex-byte-digest","media_type":"application/pdf",
              "relative_path":"papers/identified-original.pdf","locator":"exact-source-route"},
  "availability":"available",
  "metadata":{},
  "qualifications":[],
  "relations":[],
  "passages":[{"passage_id":"page-7","ordinal":7,"text":"actual extracted text",
               "representation":"pdf_text","location":{"pdf_page":7},
               "extraction_recipe":"exact-derived-recipe","qualifications":[]}]
}
```

The immutable `record_id` hashes the full canonical source payload, including
passages. Replaying identical input returns `unchanged:true` without a new
generation. Changed extraction or source metadata produces another record; exact
handles retain the old one. `original.sha256` identifies original acquired bytes,
not a mathematical claim. Dataset manifestations retain their exact table/row
and dataset revision; they must not claim a full original publication was obtained.

Internal sources additionally require `mission_id`, nonnegative `source_commit`,
and `metadata.project_id` plus `metadata.source_handle`. Captures also retain
`capture_handle`, physical `root_identity`, and exact raw-byte digest. Semantic
owner projections retain their original owner payload digest separately from the
exact authorized projected-text digest. The feed's completed watermark is
recorded by `set_coverage`; a generation increment alone does not establish a
complete internal feed.

`set_source_current` takes `source_id`, exact `project_commit`, and boolean
`current`. It records known head/retirement membership without deleting retained
mathematics. Core remains authoritative, including where historical membership
was not fully reconstructible. `set_source_state` takes `source_id`,
`availability` (`available`, `partial`, `unavailable`, `quarantined`, `disposed`)
and explicit `notices`. Reingestion never silently clears a current security
disposition. `set_coverage` takes a stable `scope` and a truthful `coverage`
object. Exact replay is idempotent. `has_source` checks an exact `record_id` for
resumable acquisition acknowledgments.

`put_embeddings` takes `recipe_id`, `dimensions`, and
`items:[{text_sha256,vector}]`. It requires already indexed text, finite nonzero
vectors and consistent recipe dimensions. One transaction commits a batch.
Vectors are reused by exact text digest and recipe; changed text remains pending.
`embed_pending` takes `recipe_id` and an explicit fitting `batch_size`, uses the
shared local model, and returns `completed`, `remaining` and generation. Initial
recipe enrollment populates a durable pending queue once; later source ingestion
adds only newly needed text. Batch progress does not repeatedly scan all history.

## Search and exact reads

`search` accepts `query`, `matching` (`text` by default, or explicit `literal`,
`description`, `combined`),
`corpora` (default both `internal`, `external`), and `revision_scope` (default
`retained`, optionally `current`). Internal selection requires `project_id`,
`mission_id`, `root_identity` and `project_commit_cut`. Optional `source_ids` narrows exact source
identities. `snapshot` and `index_id` pin the separate derived index; the first
query may omit them. Pagination uses `offset` and `limit` (default 25). Core seals
these fields and the full query in its caller-bound continuation.

Text matching uses whitespace-separated casefolded literal terms and
double-quoted literal phrases. `text_mode` is `all` (default) or `any`; `exclude`
contains literal phrases that disqualify a passage. Search syntax does not infer
synonyms, stemming or mathematical equivalence. Bibliographic narrowing selects
recorded `title`, `author`, `year_from`, `year_to` and `identifier` under
`bibliography`; missing metadata does not satisfy a filter.

The existing trigram index discovers candidate text and exact matching checks
the selected clauses. Text ranking uses matched-clause count, shortest covering
span, earliest match and immutable passage ID. It is independent of changing
corpus frequencies, preserving an old query's ordering after ingestion. Exact
matched-passage counts accompany results; unrelated total passage counts are
explicitly not counted on this fast path. Text and literal matching never invoke
embedding inference. Core additionally exposes independent text/literal first
pages through `discover_batch`, sharing one scientific/library cut and returning
ordinary per-query continuations.

Literal matching is Unicode full casefolded substring of the identified text
representation. SQLite FTS5 trigrams select candidates for three-or-more-character
queries, followed by an actual substring check. Short literal queries inspect
selected derived text. Literal pagination exhausts its exact selected scope.

Description matching uses the exact configured local recipe, or an explicitly
selected previously qualified recipe and supplied query vector in administrative
qualification. Recipe identity is returned and pinned on continuation. Binary
signatures select candidates; exact cosine similarities score their full vectors.
An explicitly selected `legacy_cosine_v1` ranking profile retains that original
procedure for paired qualification and older signed continuations. Without a
configured reranker it is also the available semantic procedure.

With an exact `reranker_recipe_id` in the protected embedding configuration,
new semantic queries select provenance-pool joint ranking. One shared signature
scan keeps independent candidate heaps for internal research, acquired
publications, dataset records and other external sources; the existing
`candidate_limit` selects the signature candidate count in each pool (default
4096). Exact cosine orders each pool's candidates before selection of distinct
recorded items. `rerank_candidates_per_pool` selects the joint ranking extent
(initially 128). These are explicit retrieval algorithm parameters, not process
resource limits or a forced source quota in the final results.

Dataset statement/description passages group only by their same record and
theorem identity. The joint ranker receives their labeled text and source title,
and hits retain each contributing exact handle. Other passages retain their own
identity; lossless fragments may group by their recorded parent and expose the
actual winning fragment. The configured local model ranks question and passage
together. Its exact model, input construction and candidate procedure define a
returned `ranking_profile`; supplying a changed profile fails before inference.
The unchanged embedding recipe and existing vectors are not relabeled.

Combined search retains its explicitly selected literal contribution and
reciprocal-rank fusion with constant 60. Neither combined nor vector matching
changes the independent text matcher. Agents choose text, vector or both for the
mathematical need, in any useful order. The text default is not a text-first
prerequisite; use vector search when a mathematical description or a possible
cross-wording connection makes it promising, without requiring either route on
every inquiry. All procedures return discovery
leads, not probabilities of mathematical applicability, proof or complete
recall. Coverage reports indexed and represented passages separately; missing
vectors are not silently treated as completed semantic coverage. A configured
ranker's unavailability or incomplete response fails the request without
silently returning legacy ranking or text results.

A result has `index_id`, `snapshot`, `recipe_id`, `items`, `next_offset`,
`coverage`, and `candidate_scope`. Each hit has exact `source`, `record_id`,
`source_id`, `passage`, `handle`, `match_basis`, current `known_notices` and its
`notices_generation`, plus a `read` selection. Candidate order is snapshot-bound;
current security is separately rechecked before delivery, so a later quarantine
cannot expose stale text or shift pagination past unrelated results.

`set_source_state` also accepts a precisely reviewed
`derived_representation_defect` notice. Its closed shape is
`{kind,schema,record_id,passage_id,text_sha256,effect,reason,evidence,checked_by,checked_at}`,
with schema `rh.source_fidelity_notice.v1` and effect `exclude_discovery`.
`record_id` and `text_sha256` are lowercase SHA-256 values; the existing exact
passage must belong to the selected source and match that digest. `evidence`
is a nonempty array of source references and `reason` states the observed
fidelity defect. Preserve the complete existing notice array and availability
when adding a notice. A notice is not an automatic theorem-falsity decision.

The source-state transaction maintains an additive sparse
`source_passage_fidelity` projection. Writable administrative open initializes
or backfills that projection from existing notices without changing source or
vector generations; perform it before selecting new readonly readers on an old
index. The latest notice state at the candidate snapshot excludes exact matching
passages before candidate limits. Current notice checks also suppress those
passages from cached/pinned discovery delivery without shifting offsets. Valid
siblings and corrected bytes are not excluded. Exact reads remain available
with the current notice, and neither original bytes nor historical records are
rewritten. Explicit notice removal changes fresh discovery, while earlier
notice state remains part of pinned candidate selection.

Known relation notices include `target_resolution`, observed against the current
index separately from the pinned search generation. When the target identity has
one original byte identity and a readable indexed extraction, its resolution
supplies an exact `read` handle. Missing targets, unavailable targets, absent
passages and ambiguous differing originals are explicit. No target body is copied
into a notice; Core still authorizes the actual follow-up read. A link does not
establish the correction's mathematical applicability.

`read` accepts `handle:"rd1:<record-sha256>:<passage-id>"`, optional pinned
`index_id`/`snapshot`, and neighboring ordinal counts `before`/`after`.
It returns exact source metadata and `passages`, without substituting current
edition/head. `render_page` accepts that handle plus one-based `page_number`,
optional `context_id` and `dpi` (default 150). Its private image wrapper is consumed
by the actual Host/native MCP transport. A JSON base64 string alone is not proof
of model-visible image delivery.

## Engineering selection and evidence

Status and query coverage expose external collection coverage and only the exact
requested project/Mission/physical-root feed coverage. An unbound status request
does not enumerate internal feeds. Feed watermarks remain distinct from index
generations and mathematical completeness.

The index, ranking, source binding, progress and service lifecycle are owned Rust.
Signature scanning uses covering indexes so full float-vector and passage-body
payloads are fetched only where needed. Candidate selection does not sort the
entire corpus; its deterministic heap and final score/id ordering retain the same
candidate semantics. Pending embedding work is indexed by exact UTF-8 byte
length, then text digest, to reduce avoidable batch padding. Length is a scheduling
proxy; the selected tokenizer still determines actual limits and no text is
truncated. The writable admin opener upgrades predeployment queue metadata
atomically; read-only requests neither migrate nor scan the queue.

Semantic queries retain one shared, replaceable packed-signature corpus and one
source-eligibility selection across daemon connections. Corpus reuse binds the
logical index, physical database file, exact recipe/dimensions and append high-water
marks for passages and vectors. Source eligibility binds the complete snapshot,
cut and selection predicate. Immutable signatures may be reused across source-state
changes; candidate filtering still applies the requested vector generation and
source scope, and delivery rereads current security and notices.

Cold broad queries build the disposable cache from covering indexes. Warm broad
queries scan its packed bytes rather than repeat SQLite joins and row allocations;
only admitted heap candidates allocate a digest string. Explicit source selections
and sufficiently small scopes probe sources directly without initializing a broad
cache or counting every recipe vector. Both paths visit every eligible represented
passage and apply the selected profile's signature heaps and exact cosine ordering.
The signature/source caches contain no query vectors or rankings. New
vectors/passages invalidate the signature corpus; independent database files and
numerical recipes cannot share its contents.

The selected joint-ranking profile also retains complete ordered semantic
results before pagination. This separate part of the same process-local cache
binds logical/physical index identity, the resolved snapshot and complete source/
scientific scope, exact query, embedding recipe/dimensions, any explicitly supplied
query vector, matching mode, candidate extent and ranking profile. Offset, page
size and request ID are not ranking inputs. The retained payload contains ordered
passage IDs, immutable match bases, pinned-scope counts and computation timings;
it does not retain source bodies, query vectors or current disclosure decisions.
Every page still reads current source availability, notices and target resolution,
then Core applies current authorization. Later ingestion or security/correction
updates do not discard a pinned ordering or shift its pagination offsets.
An eligible cached page can therefore remain readable while GPU inference yields
capacity. This reuses the selected ordering; it is not a fallback or evidence that
the models remain loaded. An uncached semantic request still needs inference and
retains its normal pressure-deferral behavior.

Concurrent identical requests share one computation. Different keys do not hold
the cache lock during inference, and completed pages read immutable configuration
identities without waiting for an unrelated numerical request. Failed or abandoned
computations wake their waiters with a typed failure and are not retained; a later
independent request can compute again. There is no automatic retry or fallback.

Completed-result retention is initially 128 MiB of serialized payload, with
least-recently-used eviction. This is disposable-cache retention, not reserved RAM
or a query, admission, concurrency or candidate limit. Oversized results still
complete; in-flight computations and active readers retain their own references.
Reported payload bytes exclude allocator overhead and active/in-flight work.
Eviction or daemon exit causes ordinary recomputation of the same pinned
procedure, not a new cursor invalidation or a new persistent/scientific authority.
The text matcher and explicit legacy-cosine procedure are unchanged.

Private engine search responses include a `timings` object for operator diagnosis.
`timings.semantic_result_cache` reports hits, shared in-flight work, retained and
entry payload bytes, the retention limit, lookup/wait time and actual build time.
A reused page leaves inference/candidate-computation timings null rather than
reporting the earlier inference as newly executed work.
It separates source selection, query embedding (including existing numerical
runtime metrics), semantic candidate scanning and exact scoring, result delivery
and coverage. `engine_search_seconds` excludes Engine opening, JSON serialization
and transport; component totals overlap their explicitly named subphases. Core's
normal result projection does not expose this diagnostic object as scientific
content. Compare cold and warm requests, and distinguish saved-query-vector
search time from actual query embedding and the complete native-tool route.
Diagnostics contain durations and counts, not a copy of the query text.

The small SQLite binding uses the system's existing transactional SQLite
foundation; no separate database service is introduced. Unicode casefolding uses
the repository's existing pinned Unicode casefold library so mathematical text is
not silently reduced to ASCII or lowercase-only behavior. Parquet/compression
libraries serve the concrete acquired data formats; they are not a scientific
representation authority. Original PDF/OCR and local Qwen inference retain their
separate specialized boundaries.

The tests exercise Unicode literal fidelity, exact old-source/context access,
independent Mission/index cuts, current security after a pinned query, recipe and
dimension enforcement, explicit partial semantic coverage, pagination and
read-only ownership. Synthetic vectors test engine mechanics, not the quality of
the actual embedding model. Actual model retrieval, image delivery, corpus-scale
index/query cost and interrupted long-job recovery remain separate qualification
claims at their canonical Testing/Status owners.

`rh-discovery-scale populate|query|both ABSOLUTE_DATABASE TARGET_PASSAGES
BATCH_PASSAGES QUERY_REPEATS` measures the real search path, including source
scope counts, against a clearly marked synthetic index. It refuses a populated
non-fixture index. Synthetic 4096-dimensional normalized sign vectors measure
storage and candidate/reranking cost only; they are never a retrieval fallback or
evidence of mathematical relevance. Population streams fixed-size transactions,
logs committed progress and an observed completion estimate, and resumes from an
atomic cursor. SIGINT/SIGTERM rolls back only the current uncommitted batch.
Calibrate duration/storage and demonstrate stop/resume before a substantial run;
query measurements exclude model inference and do not flush shared OS caches.

## Source-checked clean pages and mathematical passages

`rh-literature-ingest prepare` accepts an optional absolute
`transcription_manifest` path in its ordinary configuration. This is an explicit
administrative input for selected source-checked mathematical text, not an OCR
fallback or a model-generated claim accepted as original material. Keep the
manifest in derived custody outside the acquired-original tree, and retain it
in the source preparation configuration for subsequent preparations. Limit
`source_ids` to the actual selected cohort and set `include_dataset:false` for
a bounded repair; preparation performs no embedding inference.

The closed JSON shape is:

```json
{
  "schema": "rh.source_checked_transcriptions.v1",
  "sources": [{
    "source_id": "exact-acquired-source-id",
    "original_sha256": "64-hex-original-digest",
    "checked_by": "actual-reviewer-identity",
    "checked_at": "actual-review-date",
    "review_method": "original_page_comparison",
    "passages": [{
      "pdf_page": 2,
      "kind": "mathematical_unit",
      "scope": "complete named theorem with definitions from page 1; proof excluded",
      "text": "Source-checked definitions, hypotheses and theorem with faithful notation",
      "reviewed_page_image_sha256": "64-hex-reviewed-image-digest",
      "supporting_pages": [{
        "pdf_page": 1,
        "reviewed_page_image_sha256": "64-hex-reviewed-image-digest"
      }]
    }]
  }]
}
```

`kind` is optional and defaults to `scope`, preserving existing single-page
transcription inputs. The closed choices are:

- `scope`: the named portion of one page, with no whole-page or proof claim.
- `clean_page`: the page's mathematical content, including its on-page proof
  text where present. Formatting and headers may be normalized; a proof
  continued on other pages is not thereby complete.
- `mathematical_unit`: a complete named mathematical passage with the
  definitions and hypotheses needed to read its statement. It can assemble
  material across explicitly reviewed pages; it is not an authored summary or
  a claim to reproduce every source page or its complete proof.

`pdf_page` anchors placement and original-image navigation. Optional
`supporting_pages` supplies each additional physical page and its reviewed image
digest; it is allowed only for `mathematical_unit`. Do not repeat the anchor or
another supporting page. The adapter verifies exact original bytes through
existing custody and rejects a mismatched source/digest, out-of-range page,
empty text/scope, missing review provenance or duplicate source/page-scope entry.
Every supporting page receives the same extent and digest-shape checks as the
anchor. Declared comparison and unit completeness are attributed review, not
machine-verified mathematical correctness. Review the actual originals and
identify precisely the included statement, definitions and proof scope.

Each `source_checked_transcription` passage records the input digest, review
provenance, implementation identity, scope and original PDF page. Its location
also exposes `transcription_kind` and `reviewed_pages`, listing the anchor and
all supporting pages in physical order with their image digests. It is placed
after the anchor page's raw extraction, preserving useful neighboring text and
native original-image access to every referenced page. All raw passages remain
present. Changed source records
are new immutable records, so old exact handles and source text remain readable.
Administrative re-extraction of an already selected original also retains its
existing transcription supplements. Text search can use the new passages
immediately after ingestion; semantic coverage remains partial until separately
selected incremental embedding work covers their new text digests. Neither
transcription nor indexing writes scientific Evidence or validates a proof.

## Finite external embedding populations

`rh-discovery-embed usage` describes the independently resumable population
runner. It binds an exact index ID, source generation, recipe and dimensions.
`external_latest_representations` selects the latest extraction of each exact
external source/version/original-byte identity at that generation. Dataset table
origin digests are interpreted within the exact dataset revision, not as new
publication editions. Different original bytes and versions remain separate.
This scope never drops or replaces retained records, never selects internal
research revisions, and never claims all retained extraction history has vectors.
Search continues to report actual vector coverage at its selected generation.

Preparation enumerates stable passage IDs in bounded committed chunks. Unique
texts reuse vectors only under the same exact recipe. Population counters and
vector batches commit together; restart resumes the durable index rather than a
log-derived guess. The external driver keeps an index-wide exclusive lock and a
private scheduler checkpoint; its JSONL log records committed preparation,
throughput, token/padding counts, memory observations, conditional ETA and errors.
`--prepare-only`, `--status` and explicitly bounded `--max-batches` support
qualification. Full execution has no default batch-count or throughput ceiling.
SIGTERM/SIGINT stop the owned transport request and preserve completed batches.
The largest repeatable unit is the in-flight batch, not the corpus.

A configured local client may connect to an enrolled host GPU worker. It must
preserve the existing JSONL identity protocol. GPU recipes differ from CPU
recipes; neither errors nor memory pressure select another recipe, device,
precision or provider. Only a structured, retryable inference OOM allows the
runner deliberately to reduce its batch. Model-load OOM, overlength input,
recipe mismatch and other failures stop with diagnostics. Failed transport calls
remain failures; a later request starts a new owned client and revalidates the
pinned runtime identity before inference. Raw scientific bodies and credentials
are excluded from progress/error records.

Batch usefulness is measured by completed useful tokens per total guest wall
second, including transport, parsing and the durable index commit. Kernel timing
remains diagnostic; it does not substitute for completion throughput. The host
worker exposes its actual configured JSONL extents in trusted response metadata.
The engine checks exact request serialization and a documented finite-number
response envelope before inference. A batch that cannot fit is explicitly
reduced to the transport's fitting size with the same numerical recipe; the
configured extents are not silently raised or treated as GPU budgets.

## Paired vector-retrieval qualification

`rh-discovery-qualify-retrieval usage` describes the read-only qualification
runner. Invoke `--plan /absolute/plan.json --output /absolute/private/output` on
staging. The plan binds admitted source, exact reader socket/index/snapshot,
scientific cut, embedding recipe, frozen needs file and the compared ranking
profiles. `qualification/strong_vector_needs.json` supplies development and
holdout partitions; only each need's query and declared scope reach retrieval.
Assessor source leads and criteria are not query expansion. The legacy control
explicitly selects `legacy_cosine_v1`; the stronger arm uses its separately
pinned ranking profile. Discovery text search is not an arm of this comparison.
One profile is also supported when checking changed retrieval against adequately
retained baseline evidence; the runner need not repeat an unchanged control arm.

The runner alternates arm order, atomically saves complete request/response and
timing evidence per case, and freezes observed profiles. SIGTERM/SIGINT finish
and save the current request, then exit130. Relaunching the identical plan and
output reuses completed results. Changed inputs/profiles and retained failures
refuse automatic replay; diagnose the original effect before a new comparison.
Progress JSONL identifies completed/total searches, current need and profile.
A request queued for capacity is not completed numerical work. Establish actual
representative request duration before committing a long comparison.

Freeze the selected profile before holdout. Assess actual source passages and
their hypotheses, useful conditional/analogy leads, misleading near-matches,
source availability, candidate inclusion and final ordering separately. Preserve
the earlier six-theme cases as historical regressions. Results from this bounded
set do not establish complete recall, mathematical correctness or an RH success
probability. Structural tests and a successful model response do not establish
that the stronger retrieval design is useful.
