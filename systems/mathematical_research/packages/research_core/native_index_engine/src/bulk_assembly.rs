//! Retained bulk construction's durable ordered workspace.
//!
//! This module never begins/commits/rolls back a transaction. The caller commits
//! completed page bodies, frontier rows, allocation and the authoritative cursor
//! together. A successful callback is not a scientific publication or a seal.
use crate::pages::PageIo;
use crate::{
    pages,
    sql::{Bind, Db, Statement},
};
use serde::{Deserialize, Serialize, de::DeserializeOwned};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

pub type Result<T> = std::result::Result<T, String>;
pub type WorkRow = (Vec<u8>, Vec<u8>);
// A canonical target identity can legally occupy one ordinary value envelope.
// Execution transport must not introduce a narrower scientific identity limit.
pub const MAX_WORK_KEY: usize = 2 * pages::MAX_VALUE_BYTES + 256;
pub const MAX_WORK_VALUE: usize = 8 * 1024 * 1024;

/// All methods access the same transaction and build scope. `next`/`prev` are
/// strict continuations, return at most one row and never materialize a range.
/// Work rows are construction state, not authenticated scientific assertions.
pub trait BulkIo: pages::PageIo {
    fn get_work(&mut self, key: &[u8]) -> Result<Option<Vec<u8>>>;
    fn put_work(&mut self, key: &[u8], value: &[u8]) -> Result<()>;
    fn remove_work(&mut self, key: &[u8]) -> Result<()>;
    fn next_work(&mut self, prefix: &[u8], after: Option<&[u8]>) -> Result<Option<WorkRow>>;
    fn prev_work(&mut self, prefix: &[u8], before: Option<&[u8]>) -> Result<Option<WorkRow>>;
    /// Immutable sorted runs live outside the destination. The SQL adapter
    /// returns false until the owning run pump has delivered the complete run.
    fn stream_finished(&mut self, _prefix: &[u8]) -> Result<bool> {
        Ok(true)
    }
    fn emit_stream(&mut self, prefix: &[u8], key: &[u8], value: &[u8]) -> Result<()> {
        let mut full = prefix.to_vec();
        full.extend(key);
        if self.get_work(&full)?.is_some() {
            return Err("duplicate immutable stream key".into());
        }
        self.put_work(&full, value)
    }
    fn finish_stream(&mut self, _prefix: &[u8]) -> Result<()> {
        Ok(())
    }
    fn request_input(&mut self, _prefix: &[u8]) {}
    fn yield_requested(&self) -> bool {
        false
    }
    fn canceled(&self) -> bool;
}

pub fn encode<T: Serialize>(value: &T) -> Result<Vec<u8>> {
    serde_json::to_vec(value).map_err(|e| format!("bulk state encoding: {e}"))
}
pub fn decode<T: DeserializeOwned>(raw: &[u8]) -> Result<T> {
    serde_json::from_value(crate::strict_json::value(raw)?)
        .map_err(|e| format!("bulk state shape: {e}"))
}

// Construction checkpoints only. Serving pages/blocks and external run bytes
// keep their existing formats. A former unframed JSON checkpoint is not v3.
pub(crate) const CURSOR_MAGIC: &[u8; 8] = b"RHXCUR03";
pub(crate) const CURSOR_HEADER_BYTES: usize = 24;
#[derive(Clone, Copy, Debug)]
pub(crate) struct CursorHeader {
    pub compact_merge: bool,
    pub payload_bytes: usize,
    pub reserved_payload_bytes: usize,
}
pub(crate) fn cursor_header(prefix: &[u8], total: usize) -> Result<CursorHeader> {
    if prefix.len() < CURSOR_HEADER_BYTES
        || total <= CURSOR_HEADER_BYTES
        || &prefix[..8] != CURSOR_MAGIC
    {
        return Err(
            "construction cursor format differs; unframed checkpoints cannot resume".into(),
        );
    }
    let kind = u64::from_le_bytes(prefix[8..16].try_into().unwrap());
    let reserved = usize::try_from(u64::from_le_bytes(prefix[16..24].try_into().unwrap()))
        .map_err(|_| "construction cursor reservation overflow")?;
    let payload_bytes = total - CURSOR_HEADER_BYTES;
    if kind > 1 || (kind == 0 && reserved != 0) || (kind == 1 && reserved < payload_bytes) {
        return Err("construction cursor codec/reservation differs".into());
    }
    Ok(CursorHeader {
        compact_merge: kind == 1,
        payload_bytes,
        reserved_payload_bytes: if kind == 1 { reserved } else { payload_bytes },
    })
}
pub(crate) trait CursorState: Serialize + DeserializeOwned {
    fn compact_merge_bound(&self) -> Result<Option<usize>> {
        Ok(None)
    }
    fn decode_compact_merge(_raw: &[u8]) -> Result<Self> {
        Err("compact merge cursor cannot be used by this reducer".into())
    }
}
fn encode_cursor<T: CursorState>(state: &T) -> Result<Vec<u8>> {
    let bound = state.compact_merge_bound()?;
    let payload = encode(state)?;
    if bound.is_some_and(|bound| payload.len() > bound) {
        return Err("compact merge cursor exceeds its native-derived frontier bound".into());
    }
    let mut result = Vec::new();
    result
        .try_reserve_exact(CURSOR_HEADER_BYTES + payload.len())
        .map_err(|_| "cannot reserve construction cursor frame")?;
    result.extend_from_slice(CURSOR_MAGIC);
    result.extend_from_slice(&u64::from(bound.is_some()).to_le_bytes());
    result.extend_from_slice(&(bound.unwrap_or(0) as u64).to_le_bytes());
    result.extend_from_slice(&payload);
    Ok(result)
}
pub fn store<T: Serialize, I: BulkIo + ?Sized>(io: &mut I, key: &[u8], value: &T) -> Result<()> {
    io.put_work(key, &encode(value)?)
}
pub fn load<T: DeserializeOwned, I: BulkIo + ?Sized>(io: &mut I, key: &[u8]) -> Result<T> {
    decode(&io.get_work(key)?.ok_or("bulk durable state absent")?)
}
pub fn insert<T: Serialize, I: BulkIo + ?Sized>(io: &mut I, key: &[u8], value: &T) -> Result<()> {
    if io.get_work(key)?.is_some() {
        return Err("bulk immutable work identity already exists".into());
    }
    store(io, key, value)
}
pub fn prefix_end(prefix: &[u8]) -> Option<Vec<u8>> {
    let mut end = prefix.to_vec();
    while let Some(v) = end.pop() {
        if v < 255 {
            end.push(v + 1);
            return Some(end);
        }
    }
    None
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Budget {
    pub max_units: u64,
    pub max_millis: u64,
    pub max_output_bytes: usize,
}
impl Budget {
    pub fn run<I, F>(&self, io: &mut I, mut step: F) -> Result<StepReport>
    where
        I: BulkIo + ?Sized,
        F: FnMut(&mut I) -> Result<bool>,
    {
        if self.max_output_bytes == 0
            || self.max_output_bytes > 64 * 1024 * 1024
            || self.max_units == 0
            || self.max_millis == 0
            || self.max_millis > 5_000
        {
            return Err("bulk step budget outside closed envelope".into());
        }
        let start = Instant::now();
        let mut completed = false;
        let mut units = 0;
        while units < self.max_units
            && start.elapsed() < Duration::from_millis(self.max_millis)
            && !io.canceled()
            && !io.yield_requested()
        {
            completed = step(io)?;
            units += 1;
            if completed {
                break;
            }
        }
        Ok(StepReport {
            completed,
            units,
            stopped: io.canceled(),
            elapsed_millis: start.elapsed().as_millis() as u64,
        })
    }
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct StepReport {
    pub completed: bool,
    pub units: u64,
    pub stopped: bool,
    pub elapsed_millis: u64,
}

/// Prepare once on the newly admitted destination. This is not an importer and
/// may not be used to reset/reinitialize an existing allocation or build scope.
pub fn prepare(db: Db, first_page: u64) -> Result<()> {
    if !db.in_transaction() || first_page == 0 || first_page > i64::MAX as u64 {
        return Err("bulk preparation requires caller transaction and valid allocator".into());
    }
    crate::bulk_packed::prepare(db)?;
    db.execute("CREATE TABLE IF NOT EXISTS main.rhx_bulk_work(scope BLOB NOT NULL,key BLOB NOT NULL,value BLOB NOT NULL,PRIMARY KEY(scope,key)) WITHOUT ROWID", &[])?;
    db.execute("CREATE TABLE IF NOT EXISTS main.rhx_bulk_cursor(scope BLOB PRIMARY KEY,binding BLOB NOT NULL,state BLOB NOT NULL) WITHOUT ROWID", &[])?;
    db.execute("CREATE TABLE IF NOT EXISTS main.rhx_bulk_output(seq INTEGER PRIMARY KEY AUTOINCREMENT,scope BLOB NOT NULL,stream BLOB NOT NULL,key BLOB NOT NULL,value BLOB NOT NULL)", &[])?;
    db.execute(
        "CREATE INDEX IF NOT EXISTS main.rhx_bulk_output_scope ON rhx_bulk_output(scope,seq)",
        &[],
    )?;
    db.execute("CREATE INDEX IF NOT EXISTS main.rhx_bulk_output_normalize ON rhx_bulk_output(scope,stream,key,seq)", &[])?;
    db.execute("CREATE TABLE IF NOT EXISTS main.rhx_bulk_streams(scope BLOB NOT NULL,stream BLOB NOT NULL,input_closed INTEGER NOT NULL DEFAULT 0,output_closed INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(scope,stream)) WITHOUT ROWID", &[])?;
    db.execute("CREATE TABLE IF NOT EXISTS main.rhx_bulk_allocation(singleton INTEGER PRIMARY KEY CHECK(singleton=1),next_page INTEGER NOT NULL CHECK(next_page>0))", &[])?;
    db.execute_exact(
        "INSERT INTO main.rhx_bulk_allocation(singleton,next_page) VALUES(1,?)",
        &[Bind::Int(first_page)],
        1,
    )
}

/// The binding is the complete owner's digest of source/cut, code/native binary,
/// projection, codec and algorithm parameters. No default binding or reset path.
pub fn initialize_cursor<T: CursorState>(
    db: Db,
    scope: &[u8],
    binding: &[u8; 32],
    state: &T,
    assembly: Option<&crate::bulk_packed::Shared>,
) -> Result<()> {
    if !db.in_transaction() || scope.is_empty() || scope.len() > 128 {
        return Err("bulk cursor initialization requires bound scope and transaction".into());
    }
    let encoded = encode_cursor(state)?;
    if let Some(assembly) = assembly {
        crate::bulk_packed::admit_continuation(
            db,
            scope,
            cursor_header(&encoded, encoded.len())?,
            assembly,
        )?;
    }
    db.execute_exact(
        "INSERT INTO main.rhx_bulk_cursor(scope,binding,state) VALUES(?,?,?)",
        &[Bind::Blob(scope), Bind::Blob(binding), Bind::Blob(&encoded)],
        1,
    )
}
pub fn read_cursor<T: CursorState>(db: Db, scope: &[u8], binding: &[u8; 32]) -> Result<T> {
    let mut q = db.prepare(
        "SELECT binding,state FROM main.rhx_bulk_cursor WHERE scope=?",
        &[Bind::Blob(scope)],
    )?;
    if !q.step()? || q.blob(0)? != binding {
        return Err("bulk input/software/format binding mismatch or absent cursor".into());
    }
    let raw = q.blob(1)?;
    let header = cursor_header(&raw, raw.len())?;
    let result: T = if header.compact_merge {
        T::decode_compact_merge(&raw[CURSOR_HEADER_BYTES..])?
    } else {
        decode(&raw[CURSOR_HEADER_BYTES..])?
    };
    if result.compact_merge_bound()?
        != header
            .compact_merge
            .then_some(header.reserved_payload_bytes)
    {
        return Err(
            "construction cursor reservation differs from its decoded native frontier".into(),
        );
    }
    if q.step()? {
        return Err("duplicate bulk cursor".into());
    }
    Ok(result)
}
pub fn write_cursor<T: CursorState>(
    db: Db,
    scope: &[u8],
    binding: &[u8; 32],
    state: &T,
    assembly: Option<&crate::bulk_packed::Shared>,
) -> Result<()> {
    if !db.in_transaction() {
        return Err("bulk checkpoint requires enclosing transaction".into());
    }
    let encoded = encode_cursor(state)?;
    if let Some(assembly) = assembly {
        crate::bulk_packed::admit_continuation(
            db,
            scope,
            cursor_header(&encoded, encoded.len())?,
            assembly,
        )?;
    }
    db.execute_exact(
        "UPDATE main.rhx_bulk_cursor SET state=? WHERE scope=? AND binding=?",
        &[Bind::Blob(&encoded), Bind::Blob(scope), Bind::Blob(binding)],
        1,
    )
}
pub fn next_page(db: Db) -> Result<u64> {
    let mut q = db.prepare(
        "SELECT next_page FROM main.rhx_bulk_allocation WHERE singleton=1",
        &[],
    )?;
    if !q.step()? {
        return Err("bulk allocator absent".into());
    }
    q.integer(0)
}

/// Prepared statements live only within one SQLite connection/callback. Scope
/// isolation is independent of physical global page allocation.
pub struct SqlBulkIo<'a> {
    db: Db,
    page_format: pages::PageFormat,
    scope: &'a [u8],
    cancel: &'a AtomicBool,
    get: Statement,
    put: Statement,
    remove: Statement,
    forward: Statement,
    backward: Statement,
    allocation: Statement,
    advance: Statement,
    page_put: Statement,
    output: Statement,
    emitted_bytes: usize,
    output_limit: usize,
    pub requested_input: Option<Vec<u8>>,
    packed: Option<crate::bulk_packed::PackedIo>,
}
impl<'a> SqlBulkIo<'a> {
    pub fn with_page_format(mut self, page_format: pages::PageFormat) -> Self {
        self.page_format = page_format;
        self
    }
    pub fn set_output_limit(&mut self, bytes: usize) -> Result<()> {
        if bytes == 0 || bytes > 64 * 1024 * 1024 || self.emitted_bytes != 0 {
            return Err("bulk output allocation outside callback envelope".into());
        }
        if let Some(packed) = &mut self.packed {
            packed.set_output_limit(bytes)?;
        }
        self.output_limit = bytes;
        Ok(())
    }
    pub fn new(db: Db, scope: &'a [u8], cancel: &'a AtomicBool) -> Result<Self> {
        if !db.in_transaction() || scope.is_empty() || scope.len() > 128 {
            return Err("bulk writes require enclosing transaction and scope".into());
        }
        let mut pending = db.prepare(
            "SELECT 1 FROM main.rhx_bulk_output WHERE scope=? LIMIT 1",
            &[Bind::Blob(scope)],
        )?;
        if pending.step()? {
            return Err("bulk output must be durably drained before next callback".into());
        }
        Ok(Self {
            db,page_format:pages::PageFormat::LegacyV2,scope,cancel,emitted_bytes:0,output_limit:8*1024*1024,requested_input:None,packed:None,
            get: db.prepare_unbound("SELECT value FROM main.rhx_bulk_work WHERE scope=? AND key=?")?,
            put: db.prepare_unbound("INSERT INTO main.rhx_bulk_work(scope,key,value) VALUES(?,?,?) ON CONFLICT(scope,key) DO UPDATE SET value=excluded.value")?,
            remove: db.prepare_unbound("DELETE FROM main.rhx_bulk_work WHERE scope=? AND key=?")?,
            forward: db.prepare_unbound("SELECT key,value FROM main.rhx_bulk_work WHERE scope=? AND key>=? AND key<? AND (?=0 OR key>?) ORDER BY key LIMIT 1")?,
            backward: db.prepare_unbound("SELECT key,value FROM main.rhx_bulk_work WHERE scope=? AND key>=? AND key<? ORDER BY key DESC LIMIT 1")?,
            allocation: db.prepare_unbound("SELECT next_page FROM main.rhx_bulk_allocation WHERE singleton=1")?,
            advance: db.prepare_unbound("UPDATE main.rhx_bulk_allocation SET next_page=? WHERE singleton=1 AND next_page=?")?,
            page_put: db.prepare_unbound("INSERT INTO main.rhx_index_pages(id,body) VALUES(?,?)")?,
            output: db.prepare_unbound("INSERT INTO main.rhx_bulk_output(scope,stream,key,value) VALUES(?,?,?,?)")?,
        })
    }
    pub fn with_packed(mut self, assembly: Option<crate::bulk_packed::Shared>) -> Result<Self> {
        if let Some(assembly) = assembly {
            let mut pending = self.db.prepare(
                "SELECT 1 FROM main.rhx_bulk_packed_output WHERE scope=? LIMIT 1",
                &[Bind::Blob(self.scope)],
            )?;
            if pending.step()? {
                return Err("packed output must be durably drained before next callback".into());
            }
            self.packed = Some(crate::bulk_packed::PackedIo::new(
                self.db, self.scope, assembly,
            )?);
        }
        Ok(self)
    }
    pub fn flush_packed(&mut self) -> Result<()> {
        if let Some(packed) = &mut self.packed {
            packed.flush()?;
        }
        Ok(())
    }
    fn check(&self) -> Result<()> {
        if self.db.in_transaction() {
            Ok(())
        } else {
            Err("bulk transaction ended during callback".into())
        }
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DictionaryContext {
    pub compact: crate::compact_dictionary::CompactState,
    pub owner_keys: Option<pages::Root>,
    pub terms: Option<pages::Root>,
    pub targets: Option<pages::Root>,
}
struct DictionaryIo<'a> {
    raw: SqlBulkIo<'a>,
    context: &'a DictionaryContext,
}
impl pages::PageIo for DictionaryIo<'_> {
    fn page_format(&self) -> pages::PageFormat {
        self.raw.page_format()
    }
    fn get(&mut self, id: u64) -> Result<Vec<u8>> {
        self.raw.get(id)
    }
    fn allocate(&mut self) -> Result<u64> {
        self.raw.allocate()
    }
    fn put(&mut self, id: u64, raw: Vec<u8>) -> Result<()> {
        self.raw.put(id, raw)
    }
    fn retire(&mut self, id: u64) -> Result<()> {
        self.raw.retire(id)
    }
}
impl BulkIo for DictionaryIo<'_> {
    fn get_work(&mut self, k: &[u8]) -> Result<Option<Vec<u8>>> {
        self.raw.get_work(k)
    }
    fn put_work(&mut self, k: &[u8], v: &[u8]) -> Result<()> {
        self.raw.put_work(k, v)
    }
    fn remove_work(&mut self, k: &[u8]) -> Result<()> {
        self.raw.remove_work(k)
    }
    fn next_work(&mut self, p: &[u8], a: Option<&[u8]>) -> Result<Option<WorkRow>> {
        self.raw.next_work(p, a)
    }
    fn prev_work(&mut self, p: &[u8], b: Option<&[u8]>) -> Result<Option<WorkRow>> {
        self.raw.prev_work(p, b)
    }
    fn stream_finished(&mut self, p: &[u8]) -> Result<bool> {
        self.raw.stream_finished(p)
    }
    fn finish_stream(&mut self, p: &[u8]) -> Result<()> {
        self.raw.finish_stream(p)
    }
    fn emit_stream(&mut self, p: &[u8], k: &[u8], v: &[u8]) -> Result<()> {
        self.raw.emit_stream(p, k, v)
    }
    fn canceled(&self) -> bool {
        self.raw.canceled()
    }
    fn request_input(&mut self, p: &[u8]) {
        self.raw.request_input(p)
    }
    fn yield_requested(&self) -> bool {
        self.raw.yield_requested()
    }
}
impl crate::temporal_bulk::TemporalIo for DictionaryIo<'_> {
    fn owner_bytes(&mut self, id: crate::temporal_codec::OwnerId) -> Result<Vec<u8>> {
        self.context
            .compact
            .owner_bytes(&mut self.raw, self.context.owner_keys.as_ref(), id)
    }
    fn validate_term(&mut self, term: u64) -> Result<()> {
        self.context
            .compact
            .validate_term(&mut self.raw, self.context.terms.as_ref(), term)
    }
    fn validate_value(&mut self, term: u64, id: crate::temporal_codec::ValueId) -> Result<()> {
        self.context
            .compact
            .value_hash(
                &mut self.raw,
                self.context.terms.as_ref(),
                self.context.targets.as_ref(),
                term,
                id,
            )
            .map(|_| ())
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum State {
    Merge {
        cursor: crate::bulk_merge::MergeCursor,
    },
    MergeMany {
        cursor: crate::bulk_merge_many::MergeManyCursor,
    },
    Ordinary {
        cursor: crate::ordinary_bulk::OrdinaryCursor,
    },
    Temporal {
        context: DictionaryContext,
        cursor: crate::temporal_bulk::Cursor,
        #[serde(default)]
        leaf_ingest: Option<LeafIngest>,
    },
}
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct LeafIngest {
    after: Option<Vec<u8>>,
    rows: u64,
    complete: bool,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Envelope {
    profile: String,
    state: State,
}
// A separate closed struct prevents a compact tag from selecting a generic
// Value-bearing reducer and claiming the lower typed-string allocation charge.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct CompactMergeEnvelope {
    profile: String,
    state: CompactMergeState,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct CompactMergeState {
    kind: CompactMergeKind,
    cursor: crate::bulk_merge_many::MergeManyCursor,
}
#[derive(Deserialize)]
enum CompactMergeKind {
    #[serde(rename = "merge_many")]
    MergeMany,
}
impl CursorState for Envelope {
    fn compact_merge_bound(&self) -> Result<Option<usize>> {
        match &self.state {
            State::MergeMany { cursor } => cursor.admitted_cursor_bytes().map(Some),
            _ => Ok(None),
        }
    }
    fn decode_compact_merge(raw: &[u8]) -> Result<Self> {
        let value: CompactMergeEnvelope = serde_json::from_slice(raw)
            .map_err(|_| "compact construction cursor has a different closed shape")?;
        let CompactMergeKind::MergeMany = value.state.kind;
        Ok(Self {
            profile: value.profile,
            state: State::MergeMany {
                cursor: value.state.cursor,
            },
        })
    }
}
#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum Initialization {
    Merge {
        left_prefix: Vec<u8>,
        right_prefix: Vec<u8>,
        output_prefix: Vec<u8>,
        duplicate_policy: crate::bulk_merge::DuplicatePolicy,
    },
    MergeMany {
        input_prefixes: Vec<Vec<u8>>,
        output_prefix: Vec<u8>,
        duplicate_policy: crate::bulk_merge::DuplicatePolicy,
        max_cursor_bytes: usize,
    },
    Ordinary {
        input_prefix: Vec<u8>,
        output_prefix: Vec<u8>,
    },
    Temporal {
        context: DictionaryContext,
        config: crate::temporal_codec::Config,
        latest_cut: u64,
    },
}
#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "snake_case", deny_unknown_fields)]
enum Request {
    Prepare {
        first_page: u64,
    },
    Initialize {
        scope: Vec<u8>,
        binding: [u8; 32],
        initialization: Initialization,
    },
    Step {
        scope: Vec<u8>,
        binding: [u8; 32],
        budget: Budget,
    },
    LeafStep {
        scope: Vec<u8>,
        binding: [u8; 32],
        budget: Budget,
    },
    Inspect {
        scope: Vec<u8>,
        binding: [u8; 32],
    },
    Intervals {
        scope: Vec<u8>,
        binding: [u8; 32],
        rows: Vec<crate::temporal_codec::Leaf>,
        finished: bool,
        max_output_bytes: usize,
    },
}
fn summary(e: &Envelope) -> serde_json::Value {
    use serde_json::json;
    match &e.state {
        State::MergeMany { cursor } => {
            let mut value = cursor.progress();
            value["kind"] = json!("merge_many");
            value
        }
        State::Merge { cursor } => {
            json!({"kind":"merge","complete":cursor.complete,"rows":cursor.rows_written,"duplicates_collapsed":cursor.duplicates_collapsed,"left_consumed":cursor.left_consumed(),"right_consumed":cursor.right_consumed(),"waiting":cursor.waiting})
        }
        State::Ordinary { cursor } => {
            let mut value = cursor.progress();
            value["kind"] = json!("ordinary");
            value
        }
        State::Temporal { cursor, .. } => {
            let mut value = cursor.progress();
            value["kind"] = json!("temporal");
            value
        }
    }
}

/// Closed small-control native route. Research Core binds the complete source /
/// format request before invoking it; actual configured projection is supplied
/// by the engine, never accepted from caller JSON. Large input bytes stay in
/// bounded frame queues. None of these actions qualifies, compares or publishes.
pub fn dispatch(
    db: Db,
    configured_profile: &str,
    page_format: pages::PageFormat,
    request: serde_json::Value,
    assembly: Option<crate::bulk_packed::Shared>,
) -> Result<serde_json::Value> {
    use serde_json::json;
    let request: Request =
        serde_json::from_value(request).map_err(|e| format!("bulk request: {e}"))?;
    if configured_profile.is_empty() {
        return Err("bulk projection not configured".into());
    }
    match request {
        Request::Prepare { first_page } => {
            prepare(db, first_page)?;
            Ok(json!({"prepared":true}))
        }
        Request::Initialize {
            scope,
            binding,
            initialization,
        } => {
            let state = match initialization {
                Initialization::MergeMany {
                    input_prefixes,
                    output_prefix,
                    duplicate_policy,
                    max_cursor_bytes,
                } => {
                    let shared = assembly
                        .as_ref()
                        .ok_or("merge-many requires configured aggregate assembly budget")?;
                    let a = shared.lock().map_err(|_| "assembly state poisoned")?;
                    if max_cursor_bytes > (a.memory_bytes - a.cache_bytes) / 2 {
                        return Err("merge cursor exceeds assigned assembly budget".into());
                    }
                    drop(a);
                    let cursor = crate::bulk_merge_many::MergeManyCursor::new(
                        input_prefixes,
                        output_prefix.clone(),
                        duplicate_policy,
                        max_cursor_bytes,
                    )?;
                    crate::bulk_packed::output_mode(db, &scope, &output_prefix)?;
                    State::MergeMany { cursor }
                }
                Initialization::Merge {
                    left_prefix,
                    right_prefix,
                    output_prefix,
                    duplicate_policy,
                } => State::Merge {
                    cursor: crate::bulk_merge::MergeCursor::new(
                        left_prefix,
                        right_prefix,
                        output_prefix,
                        duplicate_policy,
                    ),
                },
                Initialization::Ordinary {
                    input_prefix,
                    output_prefix,
                } => State::Ordinary {
                    cursor: crate::ordinary_bulk::OrdinaryCursor::new(input_prefix, output_prefix),
                },
                Initialization::Temporal {
                    context,
                    config,
                    latest_cut,
                } => {
                    context.compact.check()?;
                    State::Temporal {
                        context,
                        cursor: crate::temporal_bulk::Cursor::new(config, latest_cut)?,
                        leaf_ingest: None,
                    }
                }
            };
            let envelope = Envelope {
                profile: configured_profile.into(),
                state,
            };
            initialize_cursor(db, &scope, &binding, &envelope, assembly.as_ref())?;
            Ok(summary(&envelope))
        }
        Request::Step {
            scope,
            binding,
            budget,
        } => {
            if let Some(assembly) = &assembly {
                crate::bulk_packed::cursor_charge(db, &scope, assembly)?;
            }
            let mut envelope: Envelope = read_cursor(db, &scope, &binding)?;
            if envelope.profile != configured_profile {
                return Err("bulk configured projection changed on resume".into());
            }
            let cancel = AtomicBool::new(false);
            let mut raw = SqlBulkIo::new(db, &scope, &cancel)?
                .with_page_format(page_format).with_packed(assembly.clone())?;
            raw.set_output_limit(budget.max_output_bytes)?;
            let (report, needed) = match &mut envelope.state {
                State::MergeMany { cursor } => {
                    let mut session = crate::bulk_merge_many::begin(&mut raw, cursor)?;
                    let result = budget.run(&mut raw, |io| session.step(io))?;
                    raw.flush_packed()?;
                    (result, raw.requested_input)
                }
                State::Merge { cursor } => {
                    let mut io = raw;
                    let result = budget.run(&mut io, |io| crate::bulk_merge::step(io, cursor))?;
                    io.flush_packed()?;
                    (result, io.requested_input)
                }
                State::Ordinary { cursor } => {
                    let mut io = raw;
                    let result =
                        budget.run(&mut io, |io| crate::ordinary_bulk::step(io, cursor))?;
                    io.flush_packed()?;
                    (result, io.requested_input)
                }
                State::Temporal {
                    context,
                    cursor,
                    leaf_ingest,
                } => {
                    if leaf_ingest.as_ref().is_some_and(|c| !c.complete) {
                        return Err("temporal leaf admission is incomplete".into());
                    }
                    let mut io = DictionaryIo { raw, context };
                    let result =
                        budget.run(&mut io, |io| crate::temporal_bulk::step(io, cursor))?;
                    io.raw.flush_packed()?;
                    (result, io.raw.requested_input)
                }
            };
            write_cursor(db, &scope, &binding, &envelope, assembly.as_ref())?;
            Ok(
                json!({"step":report,"input_needed":needed,"state":summary(&envelope),"next_page":next_page(db)?}),
            )
        }
        Request::Inspect { scope, binding } => {
            if let Some(assembly) = &assembly {
                crate::bulk_packed::cursor_charge(db, &scope, assembly)?;
            }
            let envelope: Envelope = read_cursor(db, &scope, &binding)?;
            if envelope.profile != configured_profile {
                return Err("bulk configured projection changed".into());
            }
            Ok(summary(&envelope))
        }
        Request::Intervals {
            scope,
            binding,
            rows,
            finished,
            max_output_bytes,
        } => {
            if rows.len() > 128 || max_output_bytes == 0 || max_output_bytes > 64 * 1024 * 1024 {
                return Err(
                    "bulk interval admission batch exceeds bounded control envelope".into(),
                );
            }
            if let Some(assembly) = &assembly {
                crate::bulk_packed::cursor_charge(db, &scope, assembly)?;
            }
            let envelope: Envelope = read_cursor(db, &scope, &binding)?;
            if envelope.profile != configured_profile {
                return Err("bulk configured projection changed".into());
            }
            let State::Temporal {
                context,
                cursor,
                leaf_ingest,
            } = &envelope.state
            else {
                return Err("interval admission requires temporal cursor".into());
            };
            if leaf_ingest.is_some() {
                return Err("cannot mix inline and queued temporal admission".into());
            }
            if cursor.phase != crate::temporal_bulk::Phase::Begin || cursor.height != 0 {
                return Err("initial interval admission closed after construction started".into());
            }
            let cancel = AtomicBool::new(false);
            let mut raw = SqlBulkIo::new(db, &scope, &cancel)?
                .with_page_format(page_format).with_packed(assembly.clone())?;
            raw.set_output_limit(max_output_bytes)?;
            let mut io = DictionaryIo { raw, context };
            for row in rows {
                crate::temporal_bulk::ingest_leaf(&mut io, row, cursor.latest_cut)?;
            }
            if finished {
                io.finish_stream(&[b'E', 0])?;
            }
            io.raw.flush_packed()?;
            Ok(json!({"admitted":true,"input_output_closed":finished}))
        }
        Request::LeafStep {
            scope,
            binding,
            budget,
        } => {
            if let Some(assembly) = &assembly {
                crate::bulk_packed::cursor_charge(db, &scope, assembly)?;
            }
            let mut envelope: Envelope = read_cursor(db, &scope, &binding)?;
            if envelope.profile != configured_profile {
                return Err("bulk configured projection changed".into());
            }
            let State::Temporal {
                context,
                cursor,
                leaf_ingest,
            } = &mut envelope.state
            else {
                return Err("leaf admission requires temporal cursor".into());
            };
            if cursor.phase != crate::temporal_bulk::Phase::Begin || cursor.height != 0 {
                return Err("leaf admission closed after temporal construction began".into());
            }
            let ingest = leaf_ingest.get_or_insert_with(LeafIngest::default);
            let cancel = AtomicBool::new(false);
            let mut raw = SqlBulkIo::new(db, &scope, &cancel)?
                .with_page_format(page_format).with_packed(assembly.clone())?;
            raw.set_output_limit(budget.max_output_bytes)?;
            let mut io = DictionaryIo { raw, context };
            let report = budget.run(&mut io, |io| {
                if ingest.complete {
                    return Ok(true);
                }
                let Some((key, value)) = io.next_work(b"leaves/", None)? else {
                    if !io.stream_finished(b"leaves/")? {
                        io.request_input(b"leaves/");
                        return Ok(false);
                    }
                    io.finish_stream(&[b'E', 0])?;
                    ingest.complete = true;
                    return Ok(true);
                };
                if ingest.after.as_ref().is_some_and(|p| key <= *p) {
                    return Err("temporal leaf refill replayed a consumed key".into());
                }
                let leaf: crate::temporal_codec::Leaf = decode(&value)?;
                crate::temporal_bulk::ingest_leaf(io, leaf, cursor.latest_cut)?;
                io.remove_work(&key)?;
                ingest.after = Some(key);
                ingest.rows = ingest
                    .rows
                    .checked_add(1)
                    .ok_or("leaf admission counter overflow")?;
                Ok(false)
            })?;
            let needed = io.raw.requested_input.clone();
            io.raw.flush_packed()?;
            drop(io);
            let rows = ingest.rows;
            let complete = ingest.complete;
            write_cursor(db, &scope, &binding, &envelope, assembly.as_ref())?;
            Ok(json!({"step":report,"input_needed":needed,"rows":rows,"complete":complete}))
        }
    }
}
impl pages::PageIo for SqlBulkIo<'_> {
    fn page_format(&self) -> pages::PageFormat {
        self.page_format
    }
    fn get(&mut self, id: u64) -> Result<Vec<u8>> {
        let mut q = self.db.prepare(
            "SELECT body FROM main.rhx_index_pages WHERE id=?",
            &[Bind::Int(id)],
        )?;
        if !q.step()? {
            return Err("bulk page absent".into());
        }
        q.blob(0)
    }
    fn allocate(&mut self) -> Result<u64> {
        self.check()?;
        self.allocation.rebind(&[])?;
        if !self.allocation.step()? {
            return Err("bulk allocator absent".into());
        }
        let id = self.allocation.integer(0)?;
        if self.allocation.step()? || id == 0 || id >= i64::MAX as u64 {
            return Err("bulk page identity exhausted".into());
        }
        self.advance
            .execute_exact(&[Bind::Int(id + 1), Bind::Int(id)], 1)?;
        Ok(id)
    }
    fn put(&mut self, id: u64, raw: Vec<u8>) -> Result<()> {
        self.check()?;
        if id == 0 || raw.len() > pages::MAX_PAGE_BYTES {
            return Err("bulk completed page envelope".into());
        }
        self.page_put
            .execute_exact(&[Bind::Int(id), Bind::Blob(&raw)], 1)
    }
    fn retire(&mut self, _id: u64) -> Result<()> {
        Err("retained bulk construction cannot retire completed pages".into())
    }
}
impl BulkIo for SqlBulkIo<'_> {
    fn get_work(&mut self, key: &[u8]) -> Result<Option<Vec<u8>>> {
        if let Some(packed) = &mut self.packed {
            if let Some(prefix) = packed.input_prefix(key) {
                return Ok(packed
                    .next(&prefix, None)?
                    .filter(|(candidate, _)| candidate == key)
                    .map(|(_, value)| value));
            }
        }
        self.get
            .rebind(&[Bind::Blob(self.scope), Bind::Blob(key)])?;
        if self.get.step()? {
            Ok(Some(self.get.blob(0)?))
        } else {
            Ok(None)
        }
    }
    fn put_work(&mut self, key: &[u8], value: &[u8]) -> Result<()> {
        self.check()?;
        if self
            .packed
            .as_ref()
            .is_some_and(|p| p.input_prefix(key).is_some())
        {
            return Err("cannot randomly replace packed immutable input".into());
        }
        if key.len() > MAX_WORK_KEY || value.len() > MAX_WORK_VALUE {
            return Err("bulk bounded work row envelope".into());
        }
        self.put
            .execute(&[Bind::Blob(self.scope), Bind::Blob(key), Bind::Blob(value)])
    }
    fn remove_work(&mut self, key: &[u8]) -> Result<()> {
        self.check()?;
        if let Some(packed) = &mut self.packed {
            if let Some(prefix) = packed.input_prefix(key) {
                return packed.remove(&prefix, key);
            }
        }
        self.remove
            .execute(&[Bind::Blob(self.scope), Bind::Blob(key)])
    }
    fn next_work(&mut self, prefix: &[u8], after: Option<&[u8]>) -> Result<Option<WorkRow>> {
        if let Some(packed) = &mut self.packed {
            if packed.has_input(prefix) {
                return packed.next(prefix, after);
            }
        }
        let end = prefix_end(prefix).ok_or("bulk namespace requires finite upper bound")?;
        self.forward.rebind(&[
            Bind::Blob(self.scope),
            Bind::Blob(prefix),
            Bind::Blob(&end),
            Bind::Int(u64::from(after.is_some())),
            Bind::Blob(after.unwrap_or(prefix)),
        ])?;
        if self.forward.step()? {
            Ok(Some((self.forward.blob(0)?, self.forward.blob(1)?)))
        } else {
            Ok(None)
        }
    }
    fn prev_work(&mut self, prefix: &[u8], before: Option<&[u8]>) -> Result<Option<WorkRow>> {
        if self.packed.as_ref().is_some_and(|p| p.has_input(prefix)) {
            return Err("packed sequential input has no random backward access".into());
        }
        let end = prefix_end(prefix).ok_or("bulk namespace requires finite upper bound")?;
        let upper = before.map(|v| v.min(end.as_slice())).unwrap_or(&end);
        self.backward.rebind(&[
            Bind::Blob(self.scope),
            Bind::Blob(prefix),
            Bind::Blob(upper),
        ])?;
        if self.backward.step()? {
            Ok(Some((self.backward.blob(0)?, self.backward.blob(1)?)))
        } else {
            Ok(None)
        }
    }
    fn canceled(&self) -> bool {
        self.cancel.load(Ordering::Relaxed)
    }
    fn stream_finished(&mut self, prefix: &[u8]) -> Result<bool> {
        if let Some(packed) = &self.packed {
            if packed.has_input(prefix) {
                return packed.finished(prefix);
            }
        }
        let mut q = self.db.prepare(
            "SELECT input_closed FROM main.rhx_bulk_streams WHERE scope=? AND stream=?",
            &[Bind::Blob(self.scope), Bind::Blob(prefix)],
        )?;
        Ok(q.step()? && q.integer(0)? == 1)
    }
    fn emit_stream(&mut self, prefix: &[u8], key: &[u8], value: &[u8]) -> Result<()> {
        self.check()?;
        if key.len() > MAX_WORK_KEY || value.len() > MAX_WORK_VALUE {
            return Err("bulk stream record exceeds bounded frame envelope".into());
        }
        let required = prefix
            .len()
            .checked_add(key.len())
            .and_then(|v| v.checked_add(value.len()))
            .ok_or("bulk output accounting overflow")?;
        if required > self.output_limit.saturating_sub(self.emitted_bytes) {
            return Err(format!(
                "bulk output capacity required_bytes={required} available_bytes={}; increase execution budget after rollback",
                self.output_limit.saturating_sub(self.emitted_bytes)
            ));
        }
        if let Some(packed) = &mut self.packed {
            if packed.has_output(prefix) {
                packed.emit(prefix, key, value)?;
                self.emitted_bytes += required;
                return Ok(());
            }
        }
        let mut closed = self.db.prepare(
            "SELECT output_closed FROM main.rhx_bulk_streams WHERE scope=? AND stream=?",
            &[Bind::Blob(self.scope), Bind::Blob(prefix)],
        )?;
        if closed.step()? && closed.integer(0)? == 1 {
            return Err("bulk output stream is closed".into());
        }
        self.output.execute_exact(
            &[
                Bind::Blob(self.scope),
                Bind::Blob(prefix),
                Bind::Blob(key),
                Bind::Blob(value),
            ],
            1,
        )?;
        self.emitted_bytes += prefix.len() + key.len() + value.len();
        Ok(())
    }
    fn finish_stream(&mut self, prefix: &[u8]) -> Result<()> {
        self.check()?;
        if let Some(packed) = &mut self.packed {
            packed.close_output(prefix)?;
        }
        self.db.execute("INSERT INTO main.rhx_bulk_streams(scope,stream,output_closed) VALUES(?,?,1) ON CONFLICT(scope,stream) DO UPDATE SET output_closed=1", &[Bind::Blob(self.scope),Bind::Blob(prefix)])
    }
    fn request_input(&mut self, prefix: &[u8]) {
        self.requested_input = Some(prefix.to_vec());
    }
    fn yield_requested(&self) -> bool {
        self.requested_input.is_some()
            || self.packed.as_ref().is_some_and(|p| p.yield_requested())
            || self.emitted_bytes >= (self.output_limit / 2).max(1)
    }
}

/// Completed construction, not independent scientific qualification. Consumers
/// obtain these roots only by reading the bound durable native cursor below.
#[derive(Clone, Debug, Serialize)]
pub enum CompletedComponent {
    Ordinary {
        root: Option<pages::Root>,
    },
    Temporal {
        context: DictionaryContext,
        tree: crate::temporal::Tree,
    },
}

/// Bounded closure readback: no graph traversal and no caller-provided roots.
/// Queue probes are indexed existence checks. All main-schema references are
/// explicit so a connection-local TEMP table cannot substitute another build.
pub fn completed(
    db: Db,
    configured_profile: &str,
    scope: &[u8],
    binding: &[u8; 32],
    assembly: Option<&crate::bulk_packed::Shared>,
) -> Result<CompletedComponent> {
    if configured_profile.is_empty() || scope.is_empty() || scope.len() > 128 {
        return Err("completed bulk component requires configured bound scope".into());
    }
    if let Some(assembly) = assembly {
        crate::bulk_packed::cursor_charge(db, scope, assembly)?;
    }
    let envelope: Envelope = read_cursor(db, scope, binding)?;
    if envelope.profile != configured_profile {
        return Err("completed bulk component profile differs".into());
    }
    for sql in [
        "SELECT 1 FROM main.rhx_bulk_output WHERE scope=? LIMIT 1",
        "SELECT 1 FROM main.rhx_bulk_work WHERE scope=? LIMIT 1",
        "SELECT 1 FROM main.rhx_bulk_packed_input WHERE scope=? LIMIT 1",
        "SELECT 1 FROM main.rhx_bulk_packed_output WHERE scope=? LIMIT 1",
    ] {
        let mut pending = db.prepare(sql, &[Bind::Blob(scope)])?;
        if pending.step()? {
            return Err("completed bulk component still has pending output or work".into());
        }
    }
    match envelope.state {
        State::Ordinary { cursor } => {
            if cursor.progress()["complete"] != true
                || cursor.waiting
                || cursor.root.as_ref().map_or(0, |root| root.count) != cursor.rows_read
            {
                return Err("ordinary bulk component is not complete".into());
            }
            if let Some(root) = &cursor.root {
                pages::validate_root(root)?;
            }
            Ok(CompletedComponent::Ordinary { root: cursor.root })
        }
        State::Temporal {
            context, cursor, ..
        } => {
            if cursor.phase != crate::temporal_bulk::Phase::Done {
                return Err("temporal bulk component is not complete".into());
            }
            let tree = cursor.tree.ok_or("completed temporal tree absent")?;
            tree.config.check()?;
            context.compact.check()?;
            if tree.latest_cut != cursor.latest_cut
                || tree.current_root == 0
                || tree.directory.as_ref().map_or(0, |root| root.count) != cursor.emitted_pages
                || tree.roots_at_cut.as_ref().map_or(0, |root| root.count) != cursor.root_runs
            {
                return Err("completed temporal tree differs from construction counters".into());
            }
            for root in [tree.directory.as_ref(), tree.roots_at_cut.as_ref()]
                .into_iter()
                .flatten()
            {
                pages::validate_root(root)?;
            }
            Ok(CompletedComponent::Temporal { context, tree })
        }
        _ => Err("bulk component is not a completed ordinary or temporal tree".into()),
    }
}
