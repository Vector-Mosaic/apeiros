//! Ordered RunFiles transport for retained construction. This is an adapter of
//! the existing SQLite workspace, not a second persistence or commit owner.
//! Native callbacks flush queue offsets/output and their reducer cursor in the
//! same caller-owned transaction. Immutable residency never replaces that state.
use crate::bulk_assembly::{MAX_WORK_KEY, MAX_WORK_VALUE, Result, WorkRow, prefix_end};
use crate::sql::{Bind, Db};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::{BTreeMap, VecDeque};
use std::ops::Bound::{Included, Unbounded};
use std::sync::{Arc, Mutex};

pub const MAX_BATCH: usize = 64 * 1024 * 1024;
pub type Shared = Arc<Mutex<Assembly>>;

// Generic cursors retain their strict JSON Value-tree charge. Compact merge
// cursors reserve their complete bounded frontier once, using direct typed
// strings rather than a per-byte Value tree. Neither charge scales with corpus.
const CURSOR_JSON_FACTOR: usize = 64;
const COMPACT_CURSOR_FACTOR: usize = 8;
const BINDING_JSON_LIMIT: usize = 8 * MAX_WORK_KEY + 1024;

fn base_workspace(max_batch: usize) -> Result<usize> {
    max_batch
        .checked_mul(3)
        .ok_or("packed workspace overflow".into())
}

fn cursor_bytes_charge(raw_bytes: usize, max_batch: usize, limit: usize) -> Result<usize> {
    if raw_bytes == 0 || raw_bytes > MAX_BATCH {
        return Err("packed cursor JSON exceeds closed document envelope".into());
    }
    let charged = raw_bytes
        .checked_mul(CURSOR_JSON_FACTOR)
        .ok_or("packed cursor memory overflow")?;
    let required = base_workspace(max_batch)?
        .checked_add(charged)
        .ok_or("packed cursor aggregate memory overflow")?;
    if required > limit {
        return Err(format!(
            "packed cursor memory admission required_bytes={required} callback_limit_bytes={limit} raw_cursor_bytes={raw_bytes}"
        ));
    }
    Ok(charged)
}

/// Call before read_cursor: SQLite reports the BLOB length without copying the
/// document into Rust or expanding its JSON. PackedIo repeats the same admission
/// so the retained cursor and later input/output windows share one callback cap.
pub fn cursor_charge(db: Db, scope: &[u8], assembly: &Shared) -> Result<usize> {
    let mut q = db.prepare(
        "SELECT length(state),typeof(state) FROM main.rhx_bulk_cursor WHERE scope=?",
        &[Bind::Blob(scope)],
    )?;
    if !q.step()? || q.text(1)? != "blob" {
        return Err("packed callback cursor is absent or not a BLOB".into());
    }
    let raw_bytes = usize::try_from(q.integer(0)?).map_err(|_| "packed cursor extent overflow")?;
    if q.step()? {
        return Err("duplicate packed callback cursor".into());
    }
    drop(q);
    // Gate even SQLite's header extraction before it can materialize a corrupt
    // oversized BLOB. Every supported codec reserves at least this lower bound;
    // the exact native frontier/header check follows without trusting its claim.
    let payload = raw_bytes
        .checked_sub(crate::bulk_assembly::CURSOR_HEADER_BYTES)
        .filter(|n| *n > 0)
        .ok_or("packed cursor frame is truncated")?;
    {
        let a = assembly.lock().map_err(|_| "packed residency poisoned")?;
        let minimum = payload
            .checked_mul(COMPACT_CURSOR_FACTOR)
            .and_then(|n| base_workspace(a.max_batch_bytes).ok()?.checked_add(n))
            .ok_or("packed cursor minimum reservation overflow")?;
        if minimum > a.memory_bytes - a.cache_bytes {
            return Err("packed cursor extent exceeds callback reservation".into());
        }
    }
    let mut q = db.prepare(
        "SELECT substr(state,1,24) FROM main.rhx_bulk_cursor WHERE scope=?",
        &[Bind::Blob(scope)],
    )?;
    if !q.step()? {
        return Err("packed callback cursor disappeared".into());
    }
    let header = crate::bulk_assembly::cursor_header(&q.blob(0)?, raw_bytes)?;
    if q.step()? {
        return Err("duplicate packed callback cursor".into());
    }
    admit_continuation(db, scope, header, assembly)
}

fn cursor_reservation(
    header: crate::bulk_assembly::CursorHeader,
    max_batch: usize,
    limit: usize,
) -> Result<usize> {
    if !header.compact_merge {
        return cursor_bytes_charge(header.payload_bytes, max_batch, limit);
    }
    // The closed MergeMany codec contains bounded scalar lists and hex strings,
    // not a Value tree per byte. Reserve the entire native-derived legal frontier
    // once, including decode/encode buffers, typed keys, heap and key copies.
    let charged = header
        .reserved_payload_bytes
        .checked_mul(COMPACT_CURSOR_FACTOR)
        .ok_or("compact cursor reservation overflow")?;
    if base_workspace(max_batch)?
        .checked_add(charged)
        .is_none_or(|n| n > limit)
    {
        return Err("compact cursor frontier exceeds callback reservation".into());
    }
    Ok(charged)
}

fn window_reservation(bytes: usize, records: u64, first: usize, last: usize) -> Result<usize> {
    let index = usize::try_from(records)
        .ok()
        .and_then(|n| n.checked_add(1))
        .and_then(|n| n.checked_mul(std::mem::size_of::<u32>()))
        .ok_or("packed window index reservation overflow")?;
    bytes
        .checked_add(index)
        .and_then(|n| n.checked_add(first))
        .and_then(|n| n.checked_add(last))
        .and_then(|n| n.checked_add(4096))
        .ok_or("packed window reservation overflow".into())
}

/// One allocation owner for persisted continuation and next callback. Reads
/// only fixed extents/counters; immutable body authentication remains in load().
/// Native admission binds max_key_bytes to the verified body, and load rechecks
/// that independent binding before returning any key to a reducer.
pub fn admit_continuation(
    db: Db,
    scope: &[u8],
    header: crate::bulk_assembly::CursorHeader,
    assembly: &Shared,
) -> Result<usize> {
    let (batch, limit) = {
        let a = assembly.lock().map_err(|_| "packed residency poisoned")?;
        (a.max_batch_bytes, a.memory_bytes - a.cache_bytes)
    };
    let mut required = base_workspace(batch)?
        .checked_add(cursor_reservation(header, batch, limit)?)
        .ok_or("packed continuation reservation overflow")?;
    let mut add = |bytes: usize| -> Result<()> {
        required = required
            .checked_add(bytes)
            .ok_or("packed continuation reservation overflow")?;
        if required > limit {
            return Err(format!(
                "packed continuation memory admission required_bytes={required} callback_limit_bytes={limit}"
            ));
        }
        Ok(())
    };
    let mut q = db.prepare("SELECT length(s.stream),coalesce(length(s.last_key),0),coalesce(length(s.batch_binding),0),s.batch_binding IS NOT NULL,i.byte_count,i.record_count,length(i.first_key),length(i.last_key),length(i.body),i.max_key_bytes,typeof(i.byte_count) FROM main.rhx_bulk_packed_state s LEFT JOIN main.rhx_bulk_packed_input i ON i.scope=s.scope AND i.stream=s.stream AND i.ordinal=s.read_ordinal WHERE s.scope=? ORDER BY s.stream", &[Bind::Blob(scope)])?;
    while q.step()? {
        let number = |index| {
            q.integer(index)
                .and_then(|n| usize::try_from(n).map_err(|_| "packed extent overflow".into()))
        };
        let prefix = number(0)?;
        let last = number(1)?;
        if prefix == 0 || prefix.checked_add(last).is_none_or(|n| n > MAX_WORK_KEY) {
            return Err("packed continuation namespace/boundary differs".into());
        }
        add(prefix + last + 1024)?;
        if q.integer(3)? == 0 {
            if q.text(10)? != "null" {
                return Err("packed unbound input window is present".into());
            }
            continue;
        }
        if q.text(10)? != "integer" {
            return Err("packed committed window is absent".into());
        }
        let bytes = number(4)?;
        let records = q.integer(5)?;
        let first = number(6)?;
        let last = number(7)?;
        let maximum = number(9)?;
        if bytes == 0
            || bytes > batch
            || number(8)? != bytes
            || records == 0
            || records > (bytes / 16) as u64
            || first > maximum
            || last > maximum
            || prefix.checked_add(maximum).is_none_or(|n| n > MAX_WORK_KEY)
        {
            return Err("packed continuation window envelope differs".into());
        }
        add(binding_bytes_charge(number(2)?)?)?;
        add(first + last + 256)?;
        add(window_reservation(bytes, records, first, last)?)?;
        if !header.compact_merge {
            add(future_key_charge(prefix, maximum)?)?;
        }
    }
    let mut q = db.prepare(
        "SELECT length(stream) FROM main.rhx_bulk_packed_modes WHERE scope=? AND direction=1",
        &[Bind::Blob(scope)],
    )?;
    while q.step()? {
        let prefix =
            usize::try_from(q.integer(0)?).map_err(|_| "packed output namespace overflow")?;
        if prefix == 0 || prefix > MAX_WORK_KEY {
            return Err("packed output namespace differs".into());
        }
        // One complete next output buffer plus first/prior/replacement keys.
        // This is reserved on persistence too, before that buffer exists.
        add(prefix + 1024 + 3 * MAX_WORK_KEY + batch)?;
    }
    Ok(required)
}

fn binding_bytes_charge(raw_bytes: usize) -> Result<usize> {
    if raw_bytes == 0 || raw_bytes > BINDING_JSON_LIMIT {
        return Err("packed binding JSON exceeds legal descriptor envelope".into());
    }
    raw_bytes
        .checked_mul(4)
        .and_then(|bytes| bytes.checked_add(512))
        .ok_or("packed binding memory overflow".into())
}

fn decode_binding(raw: &[u8], limit: usize) -> Result<BatchBinding> {
    binding_bytes_charge(raw.len())?;
    // This closed struct contains only integer/string/byte-vector fields. Direct
    // typed decoding rejects duplicate/unknown fields and avoids a Value per
    // key byte; the generic strict JSON owner remains unchanged.
    let binding: BatchBinding = serde_json::from_slice(raw)
        .map_err(|_| "packed binding has a different closed JSON shape")?;
    binding.check(limit)?;
    if binding.max_key_bytes.is_none() {
        return Err("packed binding lacks native maximum-key admission".into());
    }
    Ok(binding)
}

fn future_key_charge(prefix_bytes: usize, max_key_bytes: usize) -> Result<usize> {
    let full = prefix_bytes
        .checked_add(max_key_bytes)
        .filter(|bytes| *bytes <= MAX_WORK_KEY)
        .ok_or("packed input prefixed key exceeds legal work envelope")?;
    // A newly encountered long key can replace both cursor head and consumed
    // boundary, plus the last output key. Reserve their maximum byte-array JSON
    // expansion before returning any row, as well as native heap/WorkRow/key
    // copies. Fixed head/digest/progress fields also grow on the first callback.
    // This bound uses this verified window's maximum, never MAX_WORK_KEY for
    // every input, and remains charged after the window has been consumed.
    full.checked_mul(4)
        .and_then(|bytes| bytes.checked_add(2))
        .and_then(|bytes| bytes.checked_mul(3))
        .and_then(|bytes| bytes.checked_add(1024))
        .and_then(|bytes| bytes.checked_mul(CURSOR_JSON_FACTOR))
        .and_then(|bytes| full.checked_mul(8).and_then(|keys| bytes.checked_add(keys)))
        .ok_or("packed future head memory overflow".into())
}

fn legal_record_bytes() -> Result<usize> {
    MAX_WORK_KEY
        .checked_add(MAX_WORK_VALUE)
        .and_then(|bytes| bytes.checked_add(16))
        .ok_or("packed legal record memory overflow".into())
}

fn check_output_limit(target: usize, limit: usize) -> Result<()> {
    if limit > MAX_BATCH
        || target
            .checked_add(legal_record_bytes()?)
            .is_none_or(|bytes| bytes > limit)
    {
        return Err("packed output budget cannot hold target plus one legal record".into());
    }
    Ok(())
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct BatchBinding {
    sha256: String,
    byte_count: usize,
    record_count: u64,
    #[serde(with = "crate::bulk_merge_many::compact_bytes")]
    first_key: Vec<u8>,
    #[serde(with = "crate::bulk_merge_many::compact_bytes")]
    last_key: Vec<u8>,
    max_key_bytes: Option<usize>,
}

impl BatchBinding {
    fn check(&self, limit: usize) -> Result<()> {
        if self.sha256.len() != 64
            || !self
                .sha256
                .bytes()
                .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
            || self.byte_count == 0
            || self.byte_count > limit
            || self.record_count == 0
            || self.record_count > (self.byte_count / 16) as u64
            || self.first_key.len() > MAX_WORK_KEY
            || self.last_key.len() > MAX_WORK_KEY
            || self.first_key > self.last_key
            || self.max_key_bytes.is_some_and(|n| {
                n > MAX_WORK_KEY || n < self.first_key.len() || n < self.last_key.len()
            })
        {
            return Err("packed batch binding exceeds its legal envelope".into());
        }
        Ok(())
    }
    fn resident_bytes(&self) -> usize {
        self.sha256.capacity() + self.first_key.capacity() + self.last_key.capacity() + 128
    }
    fn metadata(&self) -> Value {
        json!({"sha256":self.sha256,"byte_count":self.byte_count,"record_count":self.record_count,
            "first_key":self.first_key,"last_key":self.last_key,"strict":true})
    }
}

/// The boundary table belongs to these exact authenticated immutable bytes.
/// It includes both zero and the final end, so a durable record ordinal and
/// byte offset can be compared directly without rescanning a consumed prefix.
struct VerifiedRun {
    bytes: Vec<u8>,
    offsets: Vec<u32>,
    binding: BatchBinding,
    max_key_bytes: usize,
}

impl VerifiedRun {
    fn resident_bytes(&self) -> usize {
        self.bytes.capacity()
            + self.offsets.capacity() * std::mem::size_of::<u32>()
            + self.binding.resident_bytes()
            + 128
    }
    fn continuation(&self, records: u64, offset: usize) -> Result<()> {
        let index = usize::try_from(records).map_err(|_| "packed continuation ordinal overflow")?;
        if records >= self.binding.record_count
            || self.offsets.get(index).copied().map(|value| value as usize) != Some(offset)
        {
            return Err("packed continuation is not a record boundary".into());
        }
        Ok(())
    }
    fn check_binding(&self, expected: &BatchBinding) -> Result<()> {
        if &self.binding != expected {
            return Err("packed immutable cached descriptor differs".into());
        }
        Ok(())
    }
}

#[derive(Clone)]
enum Resident {
    Bytes(Arc<VerifiedRun>),
    Text(crate::rebuild_fields::PreparedFrame),
    Block(crate::native_blocks::VerifiedBlock),
}

pub struct Assembly {
    pub memory_bytes: usize,
    pub cache_bytes: usize,
    pub packed_target_bytes: usize,
    pub max_batch_bytes: usize,
    resident_bytes: usize,
    entries: BTreeMap<(u8, String), (Resident, usize)>,
    order: VecDeque<(u8, String)>,
    pub authenticated_bytes: u64,
    pub decoded_bytes: u64,
    pub admitted_records: u64,
    pub emitted_records: u64,
}

impl Assembly {
    pub fn new(
        memory_bytes: usize,
        cache_bytes: usize,
        packed_target_bytes: usize,
        max_batch_bytes: usize,
    ) -> Result<Self> {
        // One legal existing work record may exceed the tuning target. Reserve
        // its entire key/value/framing plus an independent output and SQL copy.
        let legal = legal_record_bytes()?;
        if cache_bytes > memory_bytes / 2
            || packed_target_bytes == 0
            || packed_target_bytes
                .checked_add(legal)
                .is_none_or(|bytes| bytes > max_batch_bytes)
            || max_batch_bytes > MAX_BATCH
            || max_batch_bytes < legal
            || memory_bytes.saturating_sub(cache_bytes) < max_batch_bytes.saturating_mul(4)
        {
            return Err("packed aggregate native memory envelope cannot hold legal work".into());
        }
        Ok(Self {
            memory_bytes,
            cache_bytes,
            packed_target_bytes,
            max_batch_bytes,
            resident_bytes: 0,
            entries: BTreeMap::new(),
            order: VecDeque::new(),
            authenticated_bytes: 0,
            decoded_bytes: 0,
            admitted_records: 0,
            emitted_records: 0,
        })
    }
    pub fn discard(&mut self) {
        self.entries.clear();
        self.order.clear();
        self.resident_bytes = 0;
    }
    pub fn status(&self) -> Value {
        json!({"memory_bytes":self.memory_bytes,"cache_limit_bytes":self.cache_bytes,
            "resident_bytes":self.resident_bytes,"callback_limit_bytes":self.memory_bytes-self.cache_bytes,
            "packed_target_bytes":self.packed_target_bytes,"max_batch_bytes":self.max_batch_bytes,
            "authenticated_bytes":self.authenticated_bytes,"decoded_bytes":self.decoded_bytes,
            "admitted_records":self.admitted_records,"emitted_records":self.emitted_records})
    }
    fn insert(&mut self, kind: u8, digest: &str, value: Resident, bytes: usize) {
        // Key/map overhead is charged as well as the immutable body's allocation.
        let Some(bytes) = bytes.checked_add(256) else {
            return;
        };
        if bytes > self.cache_bytes {
            return;
        }
        let key = (kind, digest.to_owned());
        if self.entries.contains_key(&key) {
            return;
        }
        while bytes > self.cache_bytes - self.resident_bytes {
            let Some(old) = self.order.pop_front() else {
                return;
            };
            if let Some((_, size)) = self.entries.remove(&old) {
                self.resident_bytes -= size;
            }
        }
        self.resident_bytes += bytes;
        self.order.push_back(key.clone());
        self.entries.insert(key, (value, bytes));
    }
    pub fn text(&self, digest: &str) -> Option<crate::rebuild_fields::PreparedFrame> {
        match self.entries.get(&(1, digest.to_owned())) {
            Some((Resident::Text(value), _)) => Some(value.clone()),
            _ => None,
        }
    }
    pub fn retain_text(&mut self, digest: &str, value: crate::rebuild_fields::PreparedFrame) {
        let bytes = value.chunk.folded_utf8.capacity()
            + value.chunk.first_key.capacity()
            + value.chunk.last_key.capacity()
            + 512;
        self.insert(1, digest, Resident::Text(value), bytes);
    }
    pub fn block(&self, digest: &str) -> Option<crate::native_blocks::VerifiedBlock> {
        match self.entries.get(&(2, digest.to_owned())) {
            Some((Resident::Block(value), _)) => Some(value.clone()),
            _ => None,
        }
    }
    pub fn retain_block(&mut self, digest: &str, value: crate::native_blocks::VerifiedBlock) {
        let bytes = value.resident_bytes();
        self.insert(2, digest, Resident::Block(value), bytes);
    }
    fn bytes(&self, digest: &str) -> Option<Arc<VerifiedRun>> {
        match self.entries.get(&(0, digest.to_owned())) {
            Some((Resident::Bytes(value), _)) => Some(Arc::clone(value)),
            _ => None,
        }
    }
    fn retain_bytes(&mut self, digest: &str, value: Arc<VerifiedRun>) {
        let n = value.resident_bytes();
        self.insert(0, digest, Resident::Bytes(value), n);
    }
}

pub fn prepare(db: Db) -> Result<()> {
    db.execute("CREATE TABLE IF NOT EXISTS main.rhx_bulk_packed_input(scope BLOB NOT NULL,stream BLOB NOT NULL,ordinal INTEGER NOT NULL,sha256 TEXT NOT NULL,byte_count INTEGER NOT NULL,record_count INTEGER NOT NULL,first_key BLOB NOT NULL,last_key BLOB NOT NULL,body BLOB NOT NULL,max_key_bytes INTEGER NOT NULL,PRIMARY KEY(scope,stream,ordinal)) WITHOUT ROWID", &[])?;
    db.execute("CREATE TABLE IF NOT EXISTS main.rhx_bulk_packed_state(scope BLOB NOT NULL,stream BLOB NOT NULL,next_ordinal INTEGER NOT NULL,total_records INTEGER NOT NULL,read_ordinal INTEGER NOT NULL,read_offset INTEGER NOT NULL,read_records INTEGER NOT NULL,consumed_records INTEGER NOT NULL,last_key BLOB,closed INTEGER NOT NULL,batch_binding BLOB,PRIMARY KEY(scope,stream)) WITHOUT ROWID", &[])?;
    db.execute("CREATE TABLE IF NOT EXISTS main.rhx_bulk_packed_output(seq INTEGER PRIMARY KEY AUTOINCREMENT,scope BLOB NOT NULL,stream BLOB NOT NULL,sha256 TEXT NOT NULL,byte_count INTEGER NOT NULL,record_count INTEGER NOT NULL,first_key BLOB NOT NULL,last_key BLOB NOT NULL,body BLOB NOT NULL)", &[])?;
    db.execute("CREATE INDEX IF NOT EXISTS main.rhx_bulk_packed_output_scope ON rhx_bulk_packed_output(scope,seq)", &[])?;
    db.execute("CREATE TABLE IF NOT EXISTS main.rhx_bulk_packed_modes(scope BLOB NOT NULL,stream BLOB NOT NULL,direction INTEGER NOT NULL CHECK(direction IN(0,1)),last_key BLOB,PRIMARY KEY(scope,stream,direction)) WITHOUT ROWID", &[])
}

fn named(scope: &[u8], stream: &[u8]) -> Result<()> {
    if scope.is_empty()
        || scope.len() > MAX_WORK_KEY
        || stream.is_empty()
        || stream.len() > MAX_WORK_KEY
        || prefix_end(stream).is_none()
    {
        return Err("packed stream namespace exceeds closed envelope".into());
    }
    Ok(())
}

pub fn output_mode(db: Db, scope: &[u8], stream: &[u8]) -> Result<()> {
    if !db.in_transaction() {
        return Err("packed output selection requires owning transaction".into());
    }
    named(scope, stream)?;
    db.execute_exact("INSERT INTO main.rhx_bulk_packed_modes(scope,stream,direction,last_key) VALUES(?,?,1,NULL)", &[Bind::Blob(scope),Bind::Blob(stream)],1)
}

fn output_extent(prefix: usize, key: usize, value: usize, limit: usize) -> Result<usize> {
    if key > MAX_WORK_KEY
        || value > MAX_WORK_VALUE
        || prefix.checked_add(key).is_none_or(|n| n > MAX_WORK_KEY)
    {
        return Err("packed output record exceeds legal work envelope".into());
    }
    let required = 16usize
        .checked_add(key)
        .and_then(|n| n.checked_add(value))
        .ok_or("packed output overflow")?;
    if required > limit {
        return Err("packed output record exceeds configured legal unit".into());
    }
    Ok(required)
}

fn output_capacity(
    length: usize,
    capacity: usize,
    additional: usize,
    limit: usize,
) -> Result<usize> {
    let needed = length
        .checked_add(additional)
        .ok_or("packed output buffer overflow")?;
    if needed > limit {
        return Err("packed output requires bounded callback yield".into());
    }
    if needed <= capacity {
        return Ok(capacity);
    }
    Ok(needed
        .checked_next_power_of_two()
        .unwrap_or(limit)
        .min(limit))
}

/// Mechanical framing only; native producers/reducers own semantic keys/values.
pub fn record(raw: &[u8], offset: usize) -> Result<(&[u8], &[u8], usize)> {
    let header = raw
        .get(offset..offset.checked_add(16).ok_or("packed offset overflow")?)
        .ok_or("truncated packed record header")?;
    let key = usize::try_from(u64::from_le_bytes(header[..8].try_into().unwrap()))
        .map_err(|_| "packed key length overflow")?;
    let value = usize::try_from(u64::from_le_bytes(header[8..].try_into().unwrap()))
        .map_err(|_| "packed value length overflow")?;
    if key > MAX_WORK_KEY || value > MAX_WORK_VALUE {
        return Err("packed record exceeds legal work envelope".into());
    }
    let middle = offset
        .checked_add(16)
        .and_then(|n| n.checked_add(key))
        .ok_or("packed record overflow")?;
    let end = middle.checked_add(value).ok_or("packed record overflow")?;
    Ok((
        raw.get(offset + 16..middle).ok_or("truncated packed key")?,
        raw.get(middle..end).ok_or("truncated packed value")?,
        end,
    ))
}

fn verify(raw: Vec<u8>, mut binding: BatchBinding, limit: usize) -> Result<VerifiedRun> {
    binding.check(limit)?;
    if raw.len() != binding.byte_count || crate::model::digest(&raw) != binding.sha256 {
        return Err("packed admitted hash/extent differs".into());
    }
    let capacity = usize::try_from(binding.record_count)
        .ok()
        .and_then(|n| n.checked_add(1))
        .ok_or("packed boundary table overflow")?;
    let mut offsets = Vec::new();
    offsets
        .try_reserve_exact(capacity)
        .map_err(|_| "cannot reserve packed record boundaries")?;
    offsets.push(0);
    let mut offset = 0;
    let mut count = 0u64;
    let mut max_key_bytes = 0;
    let mut last: Option<&[u8]> = None;
    while offset < raw.len() {
        if count >= binding.record_count {
            return Err("packed admitted count differs".into());
        }
        let (key, _, end) = record(&raw, offset)?;
        if (count == 0 && key != binding.first_key.as_slice())
            || last.is_some_and(|previous| previous >= key)
        {
            return Err("packed run is not strict or first boundary differs".into());
        }
        last = Some(key);
        max_key_bytes = max_key_bytes.max(key.len());
        offset = end;
        count = count.checked_add(1).ok_or("packed count overflow")?;
        offsets.push(
            u32::try_from(end).map_err(|_| "packed boundary exceeds physical batch envelope")?,
        );
    }
    if count != binding.record_count || last != Some(binding.last_key.as_slice()) {
        return Err("packed admitted count/last boundary differs".into());
    }
    if binding
        .max_key_bytes
        .is_some_and(|expected| expected != max_key_bytes)
    {
        return Err("packed native maximum key differs from authenticated body".into());
    }
    binding.max_key_bytes = Some(max_key_bytes);
    Ok(VerifiedRun {
        bytes: raw,
        offsets,
        binding,
        max_key_bytes,
    })
}

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "snake_case", deny_unknown_fields)]
enum Request {
    Inspect {
        sha256: String,
        records: u64,
        first_key: Vec<u8>,
        last_key: Vec<u8>,
    },
    Admit {
        scope: Vec<u8>,
        stream: Vec<u8>,
        ordinal: u64,
        sha256: String,
        records: u64,
        first_key: Vec<u8>,
        last_key: Vec<u8>,
    },
    Close {
        scope: Vec<u8>,
        stream: Vec<u8>,
        ordinal: u64,
        records: u64,
    },
}

/// Raw transport entry: admit before expanding request byte arrays into typed
/// state, serde's tagged-enum scratch or the returned metadata Value. The C
/// argument envelope is only a transport bound, not native memory admission.
pub fn dispatch_bytes(db: Db, assembly: &Shared, request: &[u8], raw: &[u8]) -> Result<Value> {
    let (limit, callback_limit) = {
        let state = assembly.lock().map_err(|_| "packed residency poisoned")?;
        (
            state.max_batch_bytes,
            state.memory_bytes - state.cache_bytes,
        )
    };
    if request.is_empty() || request.len() > MAX_BATCH || raw.len() > limit {
        return Err("packed request/body exceeds configured transport envelope".into());
    }
    // Three independent body allocations cover transport, verified residency
    // and SQLite's binding copy. Every possible record boundary is admitted
    // separately. One bounded previous-segment key may be read during admission.
    let required = request
        .len()
        .checked_mul(CURSOR_JSON_FACTOR)
        .and_then(|bytes| {
            raw.len()
                .checked_mul(3)
                .and_then(|body| bytes.checked_add(body))
        })
        .and_then(|bytes| {
            (raw.len() / 16)
                .checked_add(1)
                .and_then(|count| count.checked_mul(std::mem::size_of::<u32>()))
                .and_then(|index| bytes.checked_add(index))
        })
        .and_then(|bytes| bytes.checked_add(MAX_WORK_KEY + 4096))
        .ok_or("packed request memory admission overflow")?;
    if required > callback_limit {
        return Err(format!(
            "packed request memory admission required_bytes={required} callback_limit_bytes={callback_limit} raw_request_bytes={}",
            request.len()
        ));
    }
    // All variants and nested fields are closed typed data. This avoids the
    // generic Value parse/clone while retaining duplicate and unknown rejection.
    let request: Request = serde_json::from_slice(request)
        .map_err(|_| "packed request has a different closed JSON shape")?;
    dispatch_request(db, assembly, request, raw, limit)
}

fn dispatch_request(
    db: Db,
    assembly: &Shared,
    request: Request,
    raw: &[u8],
    limit: usize,
) -> Result<Value> {
    match request {
        Request::Inspect {
            sha256,
            records,
            first_key,
            last_key,
        } => {
            let binding = BatchBinding {
                sha256,
                byte_count: raw.len(),
                record_count: records,
                first_key,
                last_key,
                max_key_bytes: None,
            };
            binding.check(limit)?;
            Ok(verify(raw.to_vec(), binding, limit)?.binding.metadata())
        }
        Request::Admit {
            scope,
            stream,
            ordinal,
            sha256,
            records,
            first_key,
            last_key,
        } => {
            if !db.in_transaction() {
                return Err("packed admission requires owning transaction".into());
            }
            named(&scope, &stream)?;
            let binding = BatchBinding {
                sha256: sha256.clone(),
                byte_count: raw.len(),
                record_count: records,
                first_key: first_key.clone(),
                last_key: last_key.clone(),
                max_key_bytes: None,
            };
            binding.check(limit)?;
            let verified = Arc::new(verify(raw.to_vec(), binding, limit)?);
            let binding = &verified.binding;
            if stream
                .len()
                .checked_add(verified.max_key_bytes)
                .is_none_or(|length| length > MAX_WORK_KEY)
            {
                return Err("packed input prefixed key exceeds legal work envelope".into());
            }
            let metadata = binding.metadata();
            let saved_binding = crate::bulk_assembly::encode(&binding)?;
            db.execute(
                "INSERT OR IGNORE INTO main.rhx_bulk_packed_state VALUES(?,?,0,0,0,0,0,0,NULL,0,NULL)",
                &[Bind::Blob(&scope), Bind::Blob(&stream)],
            )?;
            let mut q=db.prepare("SELECT next_ordinal,total_records,closed,last_key,read_ordinal,typeof(batch_binding) FROM main.rhx_bulk_packed_state WHERE scope=? AND stream=?",&[Bind::Blob(&scope),Bind::Blob(&stream)])?;
            if !q.step()? || q.integer(0)? != ordinal || q.integer(2)? != 0 {
                return Err("packed admission ordinal/EOF differs".into());
            }
            let total = q
                .integer(1)?
                .checked_add(records)
                .ok_or("packed admission count overflow")?;
            // At most one complete segment per input is queued. This bounds SQL
            // and callback windows regardless of the number of corpus segments.
            if q.integer(4)? != ordinal || q.text(5)? != "null" {
                return Err("packed input still has an unconsumed segment".into());
            }
            let mut prior=db.prepare("SELECT last_key,length(last_key) FROM main.rhx_bulk_packed_modes WHERE scope=? AND stream=? AND direction=0",&[Bind::Blob(&scope),Bind::Blob(&stream)])?;
            if prior.step()? {
                if prior.integer(1)? > MAX_WORK_KEY as u64 {
                    return Err("packed prior admission boundary exceeds legal envelope".into());
                }
                if prior.blob(0)?.as_slice() >= first_key.as_slice() {
                    return Err("packed admission repeats/regresses previous segment".into());
                }
            }
            db.execute("INSERT INTO main.rhx_bulk_packed_modes(scope,stream,direction,last_key) VALUES(?,?,0,?) ON CONFLICT(scope,stream,direction) DO UPDATE SET last_key=excluded.last_key",&[Bind::Blob(&scope),Bind::Blob(&stream),Bind::Blob(&last_key)])?;
            db.execute_exact(
                "INSERT INTO main.rhx_bulk_packed_input VALUES(?,?,?,?,?,?,?,?,?,?)",
                &[
                    Bind::Blob(&scope),
                    Bind::Blob(&stream),
                    Bind::Int(ordinal),
                    Bind::Text(&sha256),
                    Bind::Int(raw.len() as u64),
                    Bind::Int(records),
                    Bind::Blob(&first_key),
                    Bind::Blob(&last_key),
                    Bind::Blob(raw),
                    Bind::Int(verified.max_key_bytes as u64),
                ],
                1,
            )?;
            db.execute_exact("UPDATE main.rhx_bulk_packed_state SET next_ordinal=?,total_records=?,batch_binding=? WHERE scope=? AND stream=? AND next_ordinal=? AND batch_binding IS NULL",&[Bind::Int(ordinal.checked_add(1).ok_or("packed ordinal overflow")?),Bind::Int(total),Bind::Blob(&saved_binding),Bind::Blob(&scope),Bind::Blob(&stream),Bind::Int(ordinal)],1)?;
            // Feeding a new segment must preserve the same next-callback
            // envelope as writing a reducer checkpoint. Failure rolls back its
            // queue row, binding and caller feed cursor together.
            cursor_charge(db, &scope, assembly)?;
            let mut state = assembly.lock().map_err(|_| "packed residency poisoned")?;
            state.authenticated_bytes = state.authenticated_bytes.saturating_add(raw.len() as u64);
            state.admitted_records = state.admitted_records.saturating_add(records);
            // SQL and caller retain independent copies; the aggregate coordinator
            // reserves them. This cache owns only its own immutable allocation.
            state.retain_bytes(&sha256, verified);
            Ok(metadata)
        }
        Request::Close {
            scope,
            stream,
            ordinal,
            records,
        } => {
            if !db.in_transaction() || !raw.is_empty() {
                return Err("packed close requires transaction and empty body".into());
            }
            named(&scope, &stream)?;
            db.execute(
                "INSERT OR IGNORE INTO main.rhx_bulk_packed_state VALUES(?,?,0,0,0,0,0,0,NULL,0,NULL)",
                &[Bind::Blob(&scope), Bind::Blob(&stream)],
            )?;
            db.execute_exact("UPDATE main.rhx_bulk_packed_state SET closed=1 WHERE scope=? AND stream=? AND next_ordinal=? AND total_records=? AND closed=0",&[Bind::Blob(&scope),Bind::Blob(&stream),Bind::Int(ordinal),Bind::Int(records)],1)?;
            cursor_charge(db, &scope, assembly)?;
            Ok(json!({"closed":true,"batches":ordinal,"records":records}))
        }
    }
}

struct Input {
    next: u64,
    total: u64,
    ordinal: u64,
    offset: usize,
    records: u64,
    consumed: u64,
    last: Option<Vec<u8>>,
    closed: bool,
    binding: Option<BatchBinding>,
    body: Option<Arc<VerifiedRun>>,
    body_records: u64,
    dirty: bool,
    finished_batch: Option<u64>,
}
struct Output {
    last: Option<Vec<u8>>,
    first: Vec<u8>,
    records: u64,
    bytes: Vec<u8>,
    closed: bool,
}

pub struct PackedIo {
    db: Db,
    scope: Vec<u8>,
    shared: Shared,
    inputs: BTreeMap<Vec<u8>, Input>,
    outputs: BTreeMap<Vec<u8>, Output>,
    max_batch: usize,
    target: usize,
    output_limit: usize,
    emitted_output_bytes: usize,
}
impl PackedIo {
    pub fn new(db: Db, scope: &[u8], shared: Shared) -> Result<Self> {
        if !db.in_transaction() || scope.is_empty() || scope.len() > 128 {
            return Err("packed callback requires enclosing transaction and scope".into());
        }
        let (max_batch, target) = {
            let a = shared.lock().map_err(|_| "packed residency poisoned")?;
            (a.max_batch_bytes, a.packed_target_bytes)
        };
        cursor_charge(db, scope, &shared)?;
        let mut io = Self {
            db,
            scope: scope.to_vec(),
            shared,
            inputs: BTreeMap::new(),
            outputs: BTreeMap::new(),
            max_batch,
            target,
            output_limit: MAX_BATCH,
            emitted_output_bytes: 0,
        };
        let mut q=db.prepare("SELECT stream,next_ordinal,total_records,read_ordinal,read_offset,read_records,consumed_records,last_key,closed,typeof(last_key),batch_binding,typeof(batch_binding),length(stream),coalesce(length(last_key),0),coalesce(length(batch_binding),0) FROM main.rhx_bulk_packed_state WHERE scope=? ORDER BY stream",&[Bind::Blob(scope)])?;
        while q.step()? {
            let prefix_bytes = usize::try_from(q.integer(12)?)
                .map_err(|_| "packed input namespace extent overflow")?;
            let last_bytes = usize::try_from(q.integer(13)?)
                .map_err(|_| "packed input boundary extent overflow")?;
            if prefix_bytes == 0
                || prefix_bytes
                    .checked_add(last_bytes)
                    .is_none_or(|bytes| bytes > MAX_WORK_KEY)
            {
                return Err("packed input namespace/boundary exceeds legal envelope".into());
            }
            // Existing boundaries are charged from physical extents before
            // copying. A loaded window separately reserves its future maximum.
            let prefix = q.blob(0)?;
            named(scope, &prefix)?;
            let last = if q.text(9)? == "null" {
                None
            } else {
                Some(q.blob(7)?)
            };
            let binding: Option<BatchBinding> = if q.text(11)? == "null" {
                None
            } else {
                if q.text(11)? != "blob" {
                    return Err("packed binding is not a BLOB".into());
                }
                let raw_bytes = usize::try_from(q.integer(14)?)
                    .map_err(|_| "packed binding extent overflow")?;
                binding_bytes_charge(raw_bytes)?;
                Some(decode_binding(&q.blob(10)?, max_batch)?)
            };
            if q.integer(8)? > 1 {
                return Err("packed EOF flag differs".into());
            }
            let input = Input {
                next: q.integer(1)?,
                total: q.integer(2)?,
                ordinal: q.integer(3)?,
                offset: usize::try_from(q.integer(4)?).map_err(|_| "packed offset overflow")?,
                records: q.integer(5)?,
                consumed: q.integer(6)?,
                last,
                closed: q.integer(8)? == 1,
                binding,
                body: None,
                body_records: 0,
                dirty: false,
                finished_batch: None,
            };
            if input.ordinal > input.next
                || input.next - input.ordinal > 1
                || input.consumed > input.total
                || (input.ordinal == input.next && (input.offset != 0 || input.records != 0))
                || (input.ordinal == input.next) != input.binding.is_none()
                || (input.consumed == 0) != input.last.is_none()
                || input.last.as_ref().is_some_and(|key| {
                    prefix
                        .len()
                        .checked_add(key.len())
                        .is_none_or(|n| n > MAX_WORK_KEY)
                })
                || input
                    .binding
                    .as_ref()
                    .map_or(input.consumed != input.total, |binding| {
                        binding.record_count.checked_sub(input.records)
                            != input.total.checked_sub(input.consumed)
                    })
            {
                return Err("packed continuation counters differ".into());
            }
            io.inputs.insert(prefix, input);
        }
        if io
            .inputs
            .keys()
            .zip(io.inputs.keys().skip(1))
            .any(|(previous, next)| next.starts_with(previous))
        {
            return Err("packed input namespaces overlap".into());
        }
        let mut q=db.prepare("SELECT m.stream,m.last_key,typeof(m.last_key),length(m.stream),coalesce(length(m.last_key),0),coalesce(s.output_closed,0) FROM main.rhx_bulk_packed_modes AS m LEFT JOIN main.rhx_bulk_streams AS s ON s.scope=m.scope AND s.stream=m.stream WHERE m.scope=? AND m.direction=1 ORDER BY m.stream",&[Bind::Blob(scope)])?;
        while q.step()? {
            let prefix_bytes = usize::try_from(q.integer(3)?)
                .map_err(|_| "packed output namespace extent overflow")?;
            let last_bytes = usize::try_from(q.integer(4)?)
                .map_err(|_| "packed output boundary extent overflow")?;
            if prefix_bytes == 0
                || prefix_bytes
                    .checked_add(last_bytes)
                    .is_none_or(|bytes| bytes > MAX_WORK_KEY)
            {
                return Err("packed output namespace/boundary exceeds legal envelope".into());
            }
            let prefix = q.blob(0)?;
            named(scope, &prefix)?;
            let last = if q.text(2)? == "null" {
                None
            } else {
                Some(q.blob(1)?)
            };
            if last.as_ref().is_some_and(|key| {
                prefix
                    .len()
                    .checked_add(key.len())
                    .is_none_or(|n| n > MAX_WORK_KEY)
            }) {
                return Err("packed output boundary exceeds legal key envelope".into());
            }
            let closed = q.integer(5)?;
            if closed > 1 {
                return Err("packed output EOF flag differs".into());
            }
            io.outputs.insert(
                prefix,
                Output {
                    last,
                    first: Vec::new(),
                    records: 0,
                    bytes: Vec::new(),
                    closed: closed == 1,
                },
            );
        }
        Ok(io)
    }
    pub fn set_output_limit(&mut self, limit: usize) -> Result<()> {
        check_output_limit(self.target, limit)?;
        if self.emitted_output_bytes > limit {
            return Err("packed output budget is below already emitted bytes".into());
        }
        self.output_limit = limit;
        Ok(())
    }
    /// The caller persists stream closure in the same transaction. Mirroring it
    /// here rejects any later emit in this callback without a SQL query per row.
    pub fn close_output(&mut self, prefix: &[u8]) -> Result<()> {
        if let Some(output) = self.outputs.get_mut(prefix) {
            output.closed = true;
        }
        Ok(())
    }
    pub fn input_prefix(&self, key: &[u8]) -> Option<Vec<u8>> {
        self.inputs
            .range::<[u8], _>((Unbounded, Included(key)))
            .next_back()
            .filter(|(prefix, _)| key.starts_with(prefix))
            .map(|(prefix, _)| prefix.clone())
    }
    pub fn has_input(&self, prefix: &[u8]) -> bool {
        self.inputs.contains_key(prefix)
    }
    pub fn has_output(&self, prefix: &[u8]) -> bool {
        self.outputs.contains_key(prefix)
    }
    fn load(&mut self, prefix: &[u8]) -> Result<()> {
        let input = self
            .inputs
            .get(prefix)
            .ok_or("packed input not configured")?;
        if input.body.is_some() || input.ordinal == input.next {
            return Ok(());
        }
        let ordinal = input.ordinal;
        let mut q=self.db.prepare("SELECT sha256,byte_count,record_count,first_key,last_key,length(sha256),length(first_key),length(last_key),length(body),typeof(body),max_key_bytes FROM main.rhx_bulk_packed_input WHERE scope=? AND stream=? AND ordinal=?",&[Bind::Blob(&self.scope),Bind::Blob(prefix),Bind::Int(ordinal)])?;
        if !q.step()? {
            return Err("packed unconsumed batch disappeared".into());
        }
        let expected = input
            .binding
            .as_ref()
            .ok_or("packed committed binding absent")?;
        let first_bytes =
            usize::try_from(q.integer(6)?).map_err(|_| "packed first boundary extent overflow")?;
        let last_bytes =
            usize::try_from(q.integer(7)?).map_err(|_| "packed last boundary extent overflow")?;
        if q.integer(5)? != 64
            || first_bytes != expected.first_key.len()
            || last_bytes != expected.last_key.len()
            || q.integer(1)? != expected.byte_count as u64
            || q.integer(2)? != expected.record_count
            || q.integer(8)? != expected.byte_count as u64
            || q.text(9)? != "blob"
            || Some(usize::try_from(q.integer(10)?).map_err(|_| "packed maximum key overflow")?)
                != expected.max_key_bytes
        {
            return Err("packed physical descriptor differs from committed admission".into());
        }
        // All window copies were reserved by the shared continuation admission,
        // including cache hits. Recheck their independent binding before use.
        let binding = BatchBinding {
            sha256: q.text(0)?,
            byte_count: usize::try_from(q.integer(1)?).map_err(|_| "packed extent overflow")?,
            record_count: q.integer(2)?,
            first_key: q.blob(3)?,
            last_key: q.blob(4)?,
            max_key_bytes: Some(
                usize::try_from(q.integer(10)?).map_err(|_| "packed maximum key overflow")?,
            ),
        };
        binding.check(self.max_batch)?;
        if self.inputs.get(prefix).unwrap().binding.as_ref() != Some(&binding) {
            return Err("packed batch row differs from committed admission binding".into());
        }
        let cached = self
            .shared
            .lock()
            .map_err(|_| "packed residency poisoned")?
            .bytes(&binding.sha256);
        // Offset storage is admitted with bytes and boundary keys, including on
        // cache hits: cache eviction cannot make a live callback exceed its share.
        let bound = window_reservation(
            binding.byte_count,
            binding.record_count,
            first_bytes,
            last_bytes,
        )?;
        let body = match cached {
            Some(run) => {
                run.check_binding(&binding)?;
                run
            }
            None => {
                let mut bytes=self.db.prepare("SELECT body,length(body) FROM main.rhx_bulk_packed_input WHERE scope=? AND stream=? AND ordinal=?",&[Bind::Blob(&self.scope),Bind::Blob(prefix),Bind::Int(ordinal)])?;
                if !bytes.step()? {
                    return Err("packed body disappeared".into());
                }
                if bytes.integer(1)? != binding.byte_count as u64 {
                    return Err("packed body extent changed before allocation".into());
                }
                let raw = bytes.blob(0)?;
                let body = Arc::new(verify(raw, binding.clone(), self.max_batch)?);
                let mut state = self
                    .shared
                    .lock()
                    .map_err(|_| "packed residency poisoned")?;
                state.authenticated_bytes = state
                    .authenticated_bytes
                    .saturating_add(binding.byte_count as u64);
                state.retain_bytes(&binding.sha256, Arc::clone(&body));
                body
            }
        };
        if body.resident_bytes() > bound {
            return Err("packed allocation exceeds its admitted resident window".into());
        }
        let input = self.inputs.get_mut(prefix).unwrap();
        body.continuation(input.records, input.offset)?;
        if input.records > 0 {
            let previous = body.offsets[input.records as usize - 1] as usize;
            if input.last.as_deref() != Some(record(&body.bytes, previous)?.0) {
                return Err("packed consumed key differs from indexed boundary".into());
            }
        }
        input.body = Some(body);
        input.body_records = binding.record_count;
        Ok(())
    }
    pub fn next(&mut self, prefix: &[u8], after: Option<&[u8]>) -> Result<Option<WorkRow>> {
        self.load(prefix)?;
        let input = self.inputs.get(prefix).unwrap();
        let Some(body) = &input.body else {
            return Ok(None);
        };
        let (key, value, _) = record(&body.bytes, input.offset)?;
        if input
            .last
            .as_ref()
            .is_some_and(|last| last.as_slice() >= key)
        {
            return Err("packed consumed boundary regressed".into());
        }
        let mut full = prefix.to_vec();
        full.extend_from_slice(key);
        if after.is_some_and(|a| full.as_slice() <= a) {
            return Err("packed sequential consumer skipped/repeated its head".into());
        }
        Ok(Some((full, value.to_vec())))
    }
    pub fn remove(&mut self, prefix: &[u8], key: &[u8]) -> Result<()> {
        self.load(prefix)?;
        let input = self.inputs.get_mut(prefix).unwrap();
        let body = input.body.as_ref().ok_or("packed head absent")?;
        let (logical, _, end) = record(&body.bytes, input.offset)?;
        if key.strip_prefix(prefix) != Some(logical) {
            return Err("packed removal is not current head".into());
        }
        input.last = Some(logical.to_vec());
        input.offset = end;
        input.records = input
            .records
            .checked_add(1)
            .ok_or("packed record count overflow")?;
        input.consumed = input
            .consumed
            .checked_add(1)
            .ok_or("packed consumed count overflow")?;
        input.dirty = true;
        if end == body.bytes.len() {
            if input.records != input.body_records {
                return Err("packed consumed batch count differs".into());
            }
            input.finished_batch = Some(input.ordinal);
            input.ordinal = input
                .ordinal
                .checked_add(1)
                .ok_or("packed ordinal overflow")?;
            input.offset = 0;
            input.records = 0;
            input.body = None;
            input.binding = None;
        }
        Ok(())
    }
    pub fn finished(&self, prefix: &[u8]) -> Result<bool> {
        let i = self.inputs.get(prefix).ok_or("packed input absent")?;
        if i.closed && i.ordinal == i.next && i.consumed != i.total {
            return Err("packed EOF count differs".into());
        }
        Ok(i.closed)
    }
    pub fn emit(&mut self, prefix: &[u8], key: &[u8], value: &[u8]) -> Result<()> {
        let required = output_extent(prefix.len(), key.len(), value.len(), self.max_batch)?;
        let output_bytes = prefix
            .len()
            .checked_add(key.len())
            .and_then(|bytes| bytes.checked_add(value.len()))
            .ok_or("packed output budget accounting overflow")?;
        if output_bytes > self.output_limit.saturating_sub(self.emitted_output_bytes) {
            return Err("packed output exceeds admitted callback byte budget".into());
        }
        let existing = self
            .outputs
            .get(prefix)
            .ok_or("packed output mode absent")?;
        if existing.closed {
            return Err("packed output stream is closed".into());
        }
        let capacity = output_capacity(
            existing.bytes.len(),
            existing.bytes.capacity(),
            required,
            self.max_batch,
        )?;
        let prior_capacity = existing.bytes.capacity();
        // The full per-stream buffer is part of shared continuation admission.
        let output = self
            .outputs
            .get_mut(prefix)
            .ok_or("packed output mode absent")?;
        if output
            .last
            .as_ref()
            .is_some_and(|last| last.as_slice() >= key)
        {
            return Err("packed native output is not strict".into());
        }
        if capacity > prior_capacity {
            output
                .bytes
                .try_reserve_exact(capacity - output.bytes.len())
                .map_err(|_| "cannot reserve packed output")?;
        }
        output
            .bytes
            .extend_from_slice(&(key.len() as u64).to_le_bytes());
        output
            .bytes
            .extend_from_slice(&(value.len() as u64).to_le_bytes());
        output.bytes.extend_from_slice(key);
        output.bytes.extend_from_slice(value);
        if output.records == 0 {
            output.first = key.to_vec();
        }
        output.last = Some(key.to_vec());
        output.records = output
            .records
            .checked_add(1)
            .ok_or("packed output count overflow")?;
        if output.bytes.capacity() > self.max_batch {
            return Err("packed output allocation exceeds admitted buffer".into());
        }
        self.emitted_output_bytes += output_bytes;
        Ok(())
    }
    pub fn yield_requested(&self) -> bool {
        self.outputs.values().any(|o| o.bytes.len() >= self.target)
            // Account like SqlBulkIo, including repeated namespace bytes. The
            // next legal record then fits even for a large stream prefix or a
            // caller output budget smaller than the physical batch limit.
            || self.emitted_output_bytes
                >= self.output_limit.saturating_sub(MAX_WORK_KEY + MAX_WORK_VALUE + 16)
    }
    pub fn flush(&mut self) -> Result<()> {
        if !self.db.in_transaction() {
            return Err("packed flush requires enclosing transaction".into());
        }
        for (prefix, input) in &mut self.inputs {
            if !input.dirty {
                continue;
            }
            if let Some(ordinal) = input.finished_batch {
                self.db.execute_exact("DELETE FROM main.rhx_bulk_packed_input WHERE scope=? AND stream=? AND ordinal=?",&[Bind::Blob(&self.scope),Bind::Blob(prefix),Bind::Int(ordinal)],1)?;
            }
            self.db.execute_exact("UPDATE main.rhx_bulk_packed_state SET read_ordinal=?,read_offset=?,read_records=?,consumed_records=?,last_key=?,batch_binding=CASE WHEN ?=1 THEN NULL ELSE batch_binding END WHERE scope=? AND stream=?",&[Bind::Int(input.ordinal),Bind::Int(input.offset as u64),Bind::Int(input.records),Bind::Int(input.consumed),Bind::Blob(input.last.as_deref().ok_or("packed consumed key absent")?),Bind::Int(u64::from(input.binding.is_none())),Bind::Blob(&self.scope),Bind::Blob(prefix)],1)?;
            input.dirty = false;
            input.finished_batch = None;
        }
        for (prefix, output) in &mut self.outputs {
            if output.records == 0 {
                continue;
            }
            let digest = crate::model::digest(&output.bytes);
            let last = output.last.as_deref().unwrap();
            self.db.execute_exact("INSERT INTO main.rhx_bulk_packed_output(scope,stream,sha256,byte_count,record_count,first_key,last_key,body) VALUES(?,?,?,?,?,?,?,?)",&[Bind::Blob(&self.scope),Bind::Blob(prefix),Bind::Text(&digest),Bind::Int(output.bytes.len() as u64),Bind::Int(output.records),Bind::Blob(&output.first),Bind::Blob(last),Bind::Blob(&output.bytes)],1)?;
            self.db.execute_exact("UPDATE main.rhx_bulk_packed_modes SET last_key=? WHERE scope=? AND stream=? AND direction=1",&[Bind::Blob(last),Bind::Blob(&self.scope),Bind::Blob(prefix)],1)?;
            let mut state = self
                .shared
                .lock()
                .map_err(|_| "packed residency poisoned")?;
            state.emitted_records = state.emitted_records.saturating_add(output.records);
            output.records = 0;
            output.bytes.clear();
            output.first.clear();
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    // These tests exercise only memory methods; no SQLite FFI is called.
    fn output_io(prefix: &[u8], target: usize) -> PackedIo {
        let assembly = Assembly::new(4 * MAX_BATCH, 0, target, MAX_BATCH).unwrap();
        let mut outputs = BTreeMap::new();
        outputs.insert(
            prefix.to_vec(),
            Output {
                last: None,
                first: Vec::new(),
                records: 0,
                bytes: Vec::new(),
                closed: false,
            },
        );
        PackedIo {
            db: Db(std::ptr::null_mut()),
            scope: b"test".to_vec(),
            shared: Arc::new(Mutex::new(assembly)),
            inputs: BTreeMap::new(),
            outputs,
            max_batch: MAX_BATCH,
            target,
            output_limit: MAX_BATCH,
            emitted_output_bytes: 0,
        }
    }

    fn framed(rows: &[(&[u8], &[u8])]) -> (Vec<u8>, BatchBinding) {
        let mut bytes = Vec::new();
        for (key, value) in rows {
            bytes.extend_from_slice(&(key.len() as u64).to_le_bytes());
            bytes.extend_from_slice(&(value.len() as u64).to_le_bytes());
            bytes.extend_from_slice(key);
            bytes.extend_from_slice(value);
        }
        let binding = BatchBinding {
            sha256: crate::model::digest(&bytes),
            byte_count: bytes.len(),
            record_count: rows.len() as u64,
            first_key: rows.first().map_or(&[][..], |row| row.0).to_vec(),
            last_key: rows.last().map_or(&[][..], |row| row.0).to_vec(),
            max_key_bytes: Some(rows.iter().map(|row| row.0.len()).max().unwrap_or(0)),
        };
        (bytes, binding)
    }

    #[test]
    fn cursor_admission_uses_actual_bytes_and_fails_before_document_allocation() {
        let batch = 16 * 1024 * 1024;
        let callback = 128 * 1024 * 1024;
        assert_eq!(
            cursor_bytes_charge(1024, batch, callback).unwrap(),
            64 * 1024
        );
        let boundary = (callback - 3 * batch) / CURSOR_JSON_FACTOR;
        assert!(cursor_bytes_charge(boundary, batch, callback).is_ok());
        assert!(cursor_bytes_charge(boundary + 1, batch, callback).is_err());
        assert!(cursor_bytes_charge(0, batch, callback).is_err());
        assert!(cursor_bytes_charge(MAX_BATCH + 1, batch, usize::MAX).is_err());
        assert!(cursor_bytes_charge(1, usize::MAX, usize::MAX).is_err());
        let short = future_key_charge(8, 12).unwrap();
        let long = future_key_charge(8, MAX_WORK_KEY - 8).unwrap();
        assert!(short < 128 * 1024 && long > callback);
        // Three short-key windows, their worst framing indexes, native scratch,
        // and a small current cursor remain below the intended callback share.
        assert!(3 * batch + 3 * (batch + batch / 4 + short) + 64 * 1024 < callback);
        assert!(future_key_charge(1, MAX_WORK_KEY).is_err());
        assert!(future_key_charge(usize::MAX, 1).is_err());
        assert!(binding_bytes_charge(0).is_err());
        assert!(binding_bytes_charge(BINDING_JSON_LIMIT + 1).is_err());
        assert_eq!(binding_bytes_charge(100).unwrap(), 912);
    }

    #[test]
    fn compact_cursor_reservation_is_identical_before_and_after_frontier_growth() {
        let batch = 64 * 1024 * 1024;
        let callback = 2304 * 1024 * 1024;
        let bound = 84 * 1024 * 1024;
        let header = crate::bulk_assembly::CursorHeader {
            compact_merge: true,
            payload_bytes: 1024,
            reserved_payload_bytes: bound,
        };
        let charged = cursor_reservation(header, batch, callback).unwrap();
        assert_eq!(charged, 8 * bound);
        assert_eq!(
            cursor_reservation(
                crate::bulk_assembly::CursorHeader {
                    payload_bytes: bound,
                    ..header
                },
                batch,
                callback,
            )
            .unwrap(),
            charged,
        );
        assert!(cursor_reservation(header, batch, 3 * batch + charged - 1).is_err());
        assert!(
            cursor_reservation(
                crate::bulk_assembly::CursorHeader {
                    reserved_payload_bytes: usize::MAX,
                    ..header
                },
                batch,
                usize::MAX,
            )
            .is_err()
        );
        let mut frame = b"RHXCUR03".to_vec();
        frame.extend_from_slice(&1u64.to_le_bytes());
        frame.extend_from_slice(&(bound as u64).to_le_bytes());
        assert!(crate::bulk_assembly::cursor_header(&frame, 24 + bound).is_ok());
        assert!(crate::bulk_assembly::cursor_header(&frame, 25 + bound).is_err());
        frame[..8].copy_from_slice(b"RHXCUR02");
        assert!(crate::bulk_assembly::cursor_header(&frame, 24 + bound).is_err());
    }

    #[test]
    fn packed_request_decode_keeps_closed_control_semantics() {
        let valid = r#"{"action":"close","scope":[1],"stream":[2],"ordinal":0,"records":0}"#;
        assert!(serde_json::from_str::<Request>(valid).is_ok());
        for extra in [
            r#""action":"close""#,
            r#""ord\u0069nal":0"#,
            r#""unexpected":0"#,
            r#""$serde_json::private::Number":"0""#,
        ] {
            let changed = format!("{{{extra},{}", &valid[1..]);
            assert!(serde_json::from_str::<Request>(&changed).is_err());
        }
        for value in ["0.0", "-1", "true", "18446744073709551616", "null"] {
            let changed = valid.replace("\"ordinal\":0", &format!("\"ordinal\":{value}"));
            assert!(serde_json::from_str::<Request>(&changed).is_err());
        }
        assert!(serde_json::from_str::<Request>(&format!("{valid} null")).is_err());
    }

    #[test]
    fn direct_binding_decoder_preserves_closed_duplicate_and_numeric_semantics() {
        let (_, binding) = framed(&[(b"a", b"A")]);
        let encoded = String::from_utf8(crate::bulk_assembly::encode(&binding).unwrap()).unwrap();
        assert_eq!(
            decode_binding(encoded.as_bytes(), MAX_BATCH).unwrap(),
            binding
        );
        for extra in [
            "\"record_count\":1",
            "\"record_\\u0063ount\":1",
            "\"unexpected\":0",
            "\"$serde_json::private::Number\":\"1\"",
        ] {
            let changed = format!("{{{extra},{}", &encoded[1..]);
            assert!(decode_binding(changed.as_bytes(), MAX_BATCH).is_err());
        }
        for number in [
            "1.0",
            "1e0",
            "-1",
            "18446744073709551616",
            "\"1\"",
            "null",
            "{\"$serde_json::private::Number\":\"1\"}",
        ] {
            let changed =
                encoded.replace("\"record_count\":1", &format!("\"record_count\":{number}"));
            assert!(decode_binding(changed.as_bytes(), MAX_BATCH).is_err());
        }
        for key in ["[97]", "\"6A\"", "\"6\"", "\"gg\"", "true", "null"] {
            let changed = encoded.replace("\"first_key\":\"61\"", &format!("\"first_key\":{key}"));
            assert!(decode_binding(changed.as_bytes(), MAX_BATCH).is_err());
        }
        assert!(decode_binding(format!("{encoded} null").as_bytes(), MAX_BATCH).is_err());
    }

    #[test]
    fn packed_output_budget_and_closure_are_enforced_in_memory() {
        let prefix = vec![b'p'; 2048];
        let mut io = output_io(&prefix, 1024);
        let needed = 1024 + legal_record_bytes().unwrap();
        assert!(io.set_output_limit(needed - 1).is_err());
        assert!(io.set_output_limit(MAX_BATCH + 1).is_err());
        io.set_output_limit(needed).unwrap();
        assert!(!io.yield_requested());
        io.emit(&prefix, b"a", b"").unwrap();
        assert!(io.outputs[&prefix].bytes.len() < io.target);
        // Repeated namespace accounting, not just framed bytes, leaves one
        // maximum legal output record of slack for the next work unit.
        assert!(io.yield_requested());
        io.close_output(b"not-a-packed-output").unwrap();
        io.close_output(&prefix).unwrap();
        assert!(io.emit(&prefix, b"b", b"B").is_err());
        assert_eq!(io.outputs[&prefix].records, 1);
        assert_eq!(io.emitted_output_bytes, prefix.len() + 1);
    }

    #[test]
    fn verifies_binary_order_and_all_indexed_resume_boundaries() {
        let rows = [
            (b"".as_slice(), b"empty".as_slice()),
            (b"\0".as_slice(), b"one".as_slice()),
            (b"\0\xff".as_slice(), b"two".as_slice()),
            (b"\xff".as_slice(), b"last".as_slice()),
        ];
        let (raw, binding) = framed(&rows);
        let run = verify(raw, binding.clone(), MAX_BATCH).unwrap();
        assert_eq!(run.binding.metadata()["strict"], true);
        assert_eq!(run.offsets.len(), rows.len() + 1);
        assert_eq!(
            run.offsets.last().copied().unwrap() as usize,
            run.bytes.len()
        );
        for (index, expected) in rows.iter().enumerate() {
            let offset = run.offsets[index] as usize;
            run.continuation(index as u64, offset).unwrap();
            let (key, value, end) = record(&run.bytes, offset).unwrap();
            assert_eq!((key, value), *expected);
            assert_eq!(end, run.offsets[index + 1] as usize);
            assert!(run.continuation(index as u64, offset + 1).is_err());
        }
        assert!(
            run.continuation(rows.len() as u64, run.bytes.len())
                .is_err()
        );
        assert!(run.continuation(u64::MAX, usize::MAX).is_err());
        assert!(run.continuation(1, 0).is_err());
        let saved = crate::bulk_assembly::encode(&binding).unwrap();
        let restored: BatchBinding = crate::bulk_assembly::decode(&saved).unwrap();
        run.check_binding(&restored).unwrap();
    }

    #[test]
    fn cached_run_rejects_every_changed_committed_descriptor_component() {
        let (raw, binding) = framed(&[(b"a", b"A"), (b"z", b"Z")]);
        let run = verify(raw, binding.clone(), MAX_BATCH).unwrap();
        for change in 0..5 {
            let mut changed = binding.clone();
            match change {
                0 => changed.sha256.replace_range(0..1, "x"),
                1 => changed.byte_count += 1,
                2 => changed.record_count += 1,
                3 => changed.first_key = b"b".to_vec(),
                _ => changed.last_key = b"y".to_vec(),
            }
            assert!(run.check_binding(&changed).is_err());
        }
    }

    #[test]
    fn framing_rejects_truncation_overflow_and_oversized_lengths_without_allocation() {
        for length in 0..16 {
            assert!(record(&vec![0; length], 0).is_err());
        }
        assert!(record(&[], usize::MAX).is_err());
        let (raw, _) = framed(&[(b"key", b"value")]);
        for length in 16..raw.len() {
            assert!(record(&raw[..length], 0).is_err());
        }
        for (key, value) in [
            (MAX_WORK_KEY as u64 + 1, 0),
            (0, MAX_WORK_VALUE as u64 + 1),
            (u64::MAX, u64::MAX),
        ] {
            let mut header = key.to_le_bytes().to_vec();
            header.extend_from_slice(&value.to_le_bytes());
            assert!(record(&header, 0).is_err());
        }
        assert_eq!(record(&[0; 16], 0).unwrap(), (&[][..], &[][..], 16));
    }

    #[test]
    fn authentication_rejects_corruption_wrong_counts_boundaries_and_order() {
        let (raw, binding) = framed(&[(b"a", b"A"), (b"b", b"B")]);
        let mut corrupt = raw.clone();
        *corrupt.last_mut().unwrap() ^= 1;
        assert!(verify(corrupt, binding.clone(), MAX_BATCH).is_err());
        for change in 0..5 {
            let mut changed = binding.clone();
            match change {
                0 => changed.record_count -= 1,
                1 => changed.record_count += 1,
                2 => changed.first_key = b"0".to_vec(),
                3 => changed.last_key = b"z".to_vec(),
                _ => changed.byte_count += 1,
            }
            assert!(verify(raw.clone(), changed, MAX_BATCH).is_err());
        }
        for rows in [
            vec![
                (b"a".as_slice(), b"A".as_slice()),
                (b"a".as_slice(), b"A".as_slice()),
            ],
            vec![
                (b"b".as_slice(), b"B".as_slice()),
                (b"a".as_slice(), b"A".as_slice()),
            ],
        ] {
            let (raw, binding) = framed(&rows);
            assert!(verify(raw, binding, MAX_BATCH).is_err());
        }
        let (raw, binding) = framed(&[]);
        assert!(verify(raw, binding, MAX_BATCH).is_err());
        let (raw, binding) = framed(&[(b"a", b"A")]);
        assert!(verify(raw, binding, 16).is_err());
    }

    #[test]
    fn legal_large_record_and_near_target_append_fit_admitted_output() {
        let legal = 16 + MAX_WORK_KEY + MAX_WORK_VALUE;
        let target = MAX_BATCH - legal;
        assert!(Assembly::new(5 * MAX_BATCH, MAX_BATCH, target, MAX_BATCH).is_ok());
        assert!(Assembly::new(5 * MAX_BATCH, MAX_BATCH, target + 1, MAX_BATCH).is_err());
        let required = output_extent(2, MAX_WORK_KEY - 2, MAX_WORK_VALUE, MAX_BATCH).unwrap();
        let capacity = output_capacity(target - 1, target - 1, required, MAX_BATCH).unwrap();
        assert!(capacity >= target - 1 + required && capacity <= MAX_BATCH);
        assert!(output_extent(2, MAX_WORK_KEY - 1, 0, MAX_BATCH).is_err());
        assert!(output_extent(0, MAX_WORK_KEY + 1, 0, MAX_BATCH).is_err());
        assert!(output_extent(0, 0, MAX_WORK_VALUE + 1, MAX_BATCH).is_err());
        assert!(output_extent(usize::MAX, 1, 0, MAX_BATCH).is_err());
        let key = vec![255; MAX_WORK_KEY - 2];
        let value = vec![129; MAX_WORK_VALUE];
        let (raw, binding) = framed(&[(&key, &value)]);
        let run = verify(raw, binding, MAX_BATCH).unwrap();
        assert_eq!(run.max_key_bytes, key.len());
        assert_eq!(run.offsets.len(), 2);
    }

    #[test]
    fn buffer_growth_is_geometric_and_never_exceeds_batch_limit() {
        let mut capacity = 0;
        let mut allocations = 0;
        for length in 0..10000 {
            let next = output_capacity(length, capacity, 1, MAX_BATCH).unwrap();
            if next != capacity {
                allocations += 1;
            }
            capacity = next;
        }
        assert!(allocations <= 15);
        assert!(output_capacity(MAX_BATCH, MAX_BATCH, 1, MAX_BATCH).is_err());
        assert!(output_capacity(usize::MAX, 0, 1, MAX_BATCH).is_err());
    }

    #[test]
    fn residency_accounts_for_boundary_index_and_discards_without_owning_progress() {
        let (raw, binding) = framed(&[(b"a", b"A"), (b"z", b"Z")]);
        let run = Arc::new(verify(raw, binding.clone(), MAX_BATCH).unwrap());
        let charged = run.resident_bytes() + 256;
        assert!(charged > run.bytes.capacity() + run.offsets.capacity() * 4);
        let mut assembly = Assembly::new(5 * MAX_BATCH, MAX_BATCH, 1024, MAX_BATCH).unwrap();
        assembly.retain_bytes(&binding.sha256, Arc::clone(&run));
        assert_eq!(assembly.resident_bytes, charged);
        let held = assembly.bytes(&binding.sha256).unwrap();
        assert!(Arc::ptr_eq(&run, &held));
        held.check_binding(&binding).unwrap();
        held.continuation(1, held.offsets[1] as usize).unwrap();
        assembly.discard();
        assert_eq!(assembly.resident_bytes, 0);
        assert!(assembly.bytes(&binding.sha256).is_none());
        // A caller-held immutable proof remains valid when the cache evicts it.
        held.check_binding(&binding).unwrap();
    }
}
