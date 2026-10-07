//! Normalize one bounded producer queue batch before immutable run publication.
//!
//! Core suspends the source producer until this captured batch is consumed. The
//! caller supplies BulkIo bound to `destination_scope` on the SAME connection and
//! transaction as `db`, and commits the updated cursor with all effects. On error
//! discard that transaction and the in-memory cursor. This is not logical EOF:
//! it never calls finish_stream and cannot replace the cross-run merge.
//!
//! The source queue retains the pending value. Only key/hash/length/sequence are
//! checkpointed, not a potentially multi-megabyte value expanded into JSON.
//! The named (scope,stream,key,seq) index is a required preparation dependency;
//! a missing index fails instead of re-sorting the whole batch for every row.
//! The producer/driver must enforce the bounded queue before Cursor::new: its
//! capture scan verifies an already bounded batch, not an arbitrary corpus.
//! Resource admission additionally accounts for SQLite row/index overhead.
use crate::bulk_assembly::{BulkIo, MAX_WORK_KEY, MAX_WORK_VALUE, Result};
use crate::bulk_merge::DuplicatePolicy;
use crate::sql::{Bind, Db, Statement};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::cmp::Ordering;

const PROFILE: &str = "rhx-native-output-batch-normalization-v1";
const MAX_BATCH_BYTES: u64 = 64 * 1024 * 1024;
const NEXT_SQL: &str = "SELECT seq,key,value,length(key),length(value) FROM main.rhx_bulk_output INDEXED BY rhx_bulk_output_normalize WHERE scope=? AND stream=? AND seq<=? AND seq<>? ORDER BY key,seq LIMIT 1";
const HELD_SQL: &str = "SELECT seq,key,value,length(key),length(value) FROM main.rhx_bulk_output WHERE scope=? AND stream=? AND seq=?";
const REMOVE_SQL: &str = "DELETE FROM main.rhx_bulk_output WHERE scope=? AND stream=? AND seq=?";
const LATER_SQL: &str =
    "SELECT seq FROM main.rhx_bulk_output WHERE scope=? AND stream=? AND seq>? LIMIT 1";
const REMAINING_SQL: &str = "SELECT 1 FROM main.rhx_bulk_output INDEXED BY rhx_bulk_output_scope WHERE scope=? AND stream=? AND seq<=? LIMIT 1";

fn fail(reason: &str) -> String {
    format!("output batch normalization: {reason}")
}
fn plus(a: u64, b: u64) -> Result<u64> {
    a.checked_add(b).ok_or_else(|| fail("counter overflow"))
}
fn hash_value(value: &[u8]) -> [u8; 32] {
    let mut hash = Sha256::new();
    hash.update(b"rhx.output-normalization-held-value.v1\0");
    hash.update(value);
    hash.finalize().into()
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Held {
    seq: u64,
    key: Vec<u8>,
    value_hash: [u8; 32],
    value_bytes: usize,
}
struct Row {
    seq: u64,
    key: Vec<u8>,
    value: Vec<u8>,
}
impl Row {
    fn held(&self) -> Held {
        Held {
            seq: self.seq,
            key: self.key.clone(),
            value_hash: hash_value(&self.value),
            value_bytes: self.value.len(),
        }
    }
    fn bytes(&self, stream: &[u8]) -> Result<u64> {
        plus(
            plus(stream.len() as u64, self.key.len() as u64)?,
            self.value.len() as u64,
        )
    }
    fn check(&self, maximum: u64) -> Result<()> {
        if self.seq == 0
            || self.seq > maximum
            || self.key.len() > MAX_WORK_KEY
            || self.value.len() > MAX_WORK_VALUE
        {
            return Err(fail("source row envelope differs"));
        }
        Ok(())
    }
}
impl Held {
    fn authenticate(&self, row: &Row) -> Result<()> {
        if self.seq != row.seq
            || self.key != row.key
            || self.value_bytes != row.value.len()
            || self.value_hash != hash_value(&row.value)
        {
            return Err(fail(
                "pending source row changed or differs from checkpoint",
            ));
        }
        Ok(())
    }
}

struct Queries {
    db: Db,
    next: Statement,
    held: Statement,
    remove: Statement,
    later: Statement,
    remaining: Statement,
}
impl Queries {
    fn new(db: Db) -> Result<Self> {
        Ok(Self {
            db,
            next: db.prepare_unbound(NEXT_SQL)?,
            held: db.prepare_unbound(HELD_SQL)?,
            remove: db.prepare_unbound(REMOVE_SQL)?,
            later: db.prepare_unbound(LATER_SQL)?,
            remaining: db.prepare_unbound(REMAINING_SQL)?,
        })
    }
}
/// Statements are callback/connection-local. A cloned or deserialized cursor
/// gets an empty cache; the callback drops its cursor before releasing `db`.
#[derive(Default)]
struct QueryCache(Option<Queries>);
impl Clone for QueryCache {
    fn clone(&self) -> Self {
        Self::default()
    }
}
impl std::fmt::Debug for QueryCache {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("QueryCache")
            .field("initialized", &self.0.is_some())
            .finish()
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Cursor {
    profile: String,
    source_scope: Vec<u8>,
    destination_scope: Vec<u8>,
    stream: Vec<u8>,
    policy: DuplicatePolicy,
    pub captured_max_seq: u64,
    pub total_rows: u64,
    pub total_bytes: u64,
    pending: Option<Held>,
    last_output_key: Option<Vec<u8>>,
    pub rows_removed: u64,
    pub bytes_removed: u64,
    pub rows_written: u64,
    pub bytes_written: u64,
    pub duplicates_collapsed: u64,
    pub complete: bool,
    #[serde(skip)]
    cache: QueryCache,
}

impl Cursor {
    pub fn new(
        db: Db,
        source_scope: Vec<u8>,
        destination_scope: &[u8],
        stream: Vec<u8>,
        duplicate_policy: DuplicatePolicy,
    ) -> Result<Self> {
        if !db.in_transaction() {
            return Err(fail("caller transaction required"));
        }
        check_names(&source_scope, destination_scope, &stream)?;
        // This exact destination is a new run batch, not a continuation into a
        // prior queue whose ordering or output may already have been drained.
        let mut occupied = db.prepare(
            "SELECT 1 FROM main.rhx_bulk_output WHERE scope=? LIMIT 1",
            &[Bind::Blob(destination_scope)],
        )?;
        if occupied.step()? {
            return Err(fail("destination output scope is not empty"));
        }
        let mut closed=db.prepare("SELECT 1 FROM main.rhx_bulk_streams WHERE scope=? AND stream=? AND output_closed<>0 LIMIT 1",&[Bind::Blob(destination_scope),Bind::Blob(&stream)])?;
        if closed.step()? {
            return Err(fail("destination output stream is closed"));
        }
        let mut capture=db.prepare("SELECT COALESCE(MAX(seq),0),COUNT(*),COALESCE(SUM(length(stream)+length(key)+length(value)),0) FROM main.rhx_bulk_output WHERE scope=? AND stream=?",&[Bind::Blob(&source_scope),Bind::Blob(&stream)])?;
        if !capture.step()? {
            return Err(fail("batch capture returned no row"));
        }
        let maximum = capture.integer(0)?;
        let rows = capture.integer(1)?;
        let bytes = capture.integer(2)?;
        if capture.step()? {
            return Err(fail("batch capture returned multiple rows"));
        }
        if bytes > MAX_BATCH_BYTES
            || rows > MAX_BATCH_BYTES
            || (rows == 0) != (maximum == 0)
            || (rows == 0) != (bytes == 0)
        {
            return Err(fail("source batch exceeds bounded queue envelope"));
        }
        let cursor = Self {
            profile: PROFILE.into(),
            source_scope,
            destination_scope: destination_scope.to_vec(),
            stream,
            policy: duplicate_policy,
            captured_max_seq: maximum,
            total_rows: rows,
            total_bytes: bytes,
            pending: None,
            last_output_key: None,
            rows_removed: 0,
            bytes_removed: 0,
            rows_written: 0,
            bytes_written: 0,
            duplicates_collapsed: 0,
            complete: false,
            cache: QueryCache(Some(Queries::new(db)?)),
        };
        cursor.check()?;
        Ok(cursor)
    }
    pub fn destination_scope(&self) -> &[u8] {
        &self.destination_scope
    }
    pub fn source_scope(&self) -> &[u8] {
        &self.source_scope
    }
    pub fn stream(&self) -> &[u8] {
        &self.stream
    }
    pub fn progress(&self) -> serde_json::Value {
        serde_json::json!({"complete":self.complete,"captured_max_seq":self.captured_max_seq,
            "rows_total":self.total_rows,"rows_removed":self.rows_removed,
            "rows_remaining":self.total_rows.saturating_sub(self.rows_removed),
            "bytes_total":self.total_bytes,"bytes_removed":self.bytes_removed,
            "bytes_remaining":self.total_bytes.saturating_sub(self.bytes_removed),
            "rows_written":self.rows_written,"bytes_written":self.bytes_written,
            "duplicates_collapsed":self.duplicates_collapsed,"pending":self.pending.is_some()})
    }
    fn check(&self) -> Result<()> {
        check_names(&self.source_scope, &self.destination_scope, &self.stream)?;
        if self.profile != PROFILE
            || self.total_bytes > MAX_BATCH_BYTES
            || self.total_rows > MAX_BATCH_BYTES
            || (self.total_rows == 0) != (self.captured_max_seq == 0)
            || (self.total_rows == 0) != (self.total_bytes == 0)
            || self.captured_max_seq > i64::MAX as u64
            || self.rows_removed > self.total_rows
            || self.bytes_removed > self.total_bytes
            || self.rows_written > self.rows_removed
            || self.bytes_written > self.bytes_removed
            || plus(self.rows_written, self.duplicates_collapsed)? != self.rows_removed
            || (self.rows_written == 0) != self.last_output_key.is_none()
            || self
                .last_output_key
                .as_ref()
                .is_some_and(|k| k.len() > MAX_WORK_KEY)
            || (self.complete
                && (self.pending.is_some()
                    || self.rows_removed != self.total_rows
                    || self.bytes_removed != self.total_bytes))
        {
            return Err(fail("cursor counters or completion differ"));
        }
        if let Some(pending) = &self.pending {
            if pending.seq == 0
                || pending.seq > self.captured_max_seq
                || pending.key.len() > MAX_WORK_KEY
                || pending.value_bytes > MAX_WORK_VALUE
                || self.rows_removed == self.total_rows
                || self
                    .last_output_key
                    .as_ref()
                    .is_some_and(|prior| prior >= &pending.key)
            {
                return Err(fail("pending row cursor envelope differs"));
            }
        }
        Ok(())
    }
}
fn check_names(source: &[u8], destination: &[u8], stream: &[u8]) -> Result<()> {
    if source.is_empty()
        || source.len() > 128
        || destination.is_empty()
        || destination.len() > 128
        || source == destination
        || stream.is_empty()
        || stream.len() > MAX_WORK_KEY
    {
        return Err(fail("source/destination scope or stream differs"));
    }
    Ok(())
}
fn read(statement: &mut Statement, bindings: &[Bind<'_>], maximum: u64) -> Result<Option<Row>> {
    statement.rebind(bindings)?;
    if !statement.step()? {
        return Ok(None);
    }
    // Check lengths before copying either opaque BLOB into native memory.
    if statement.integer(3)? > MAX_WORK_KEY as u64 || statement.integer(4)? > MAX_WORK_VALUE as u64
    {
        return Err(fail("source row exceeds bounded copy envelope"));
    }
    let row = Row {
        seq: statement.integer(0)?,
        key: statement.blob(1)?,
        value: statement.blob(2)?,
    };
    if statement.step()? {
        return Err(fail("one-row query returned multiple rows"));
    }
    row.check(maximum)?;
    Ok(Some(row))
}
fn duplicate(policy: DuplicatePolicy, held: &Row, next: &Row) -> Result<bool> {
    match next.key.cmp(&held.key) {
        Ordering::Less => Err(fail("source key order regressed")),
        Ordering::Greater => Ok(false),
        Ordering::Equal => {
            if next.seq <= held.seq {
                return Err(fail("equal-key source sequence regressed"));
            }
            if policy == DuplicatePolicy::Reject {
                return Err(fail(&format!(
                    "duplicate source key forbidden by stream policy; pending_seq={} next_seq={}",
                    held.seq, next.seq
                )));
            }
            if held.value != next.value {
                return Err(fail(&format!(
                    "duplicate source key has conflicting bytes; pending_seq={} next_seq={} pending_bytes={} next_bytes={}",
                    held.seq,
                    next.seq,
                    held.value.len(),
                    next.value.len()
                )));
            }
            Ok(true)
        }
    }
}

/// Advance one held-row admission, duplicate consumption, or distinct-row emit.
/// At most two bounded values are resident. Completed batches leave the logical
/// stream open; Core separately publishes this normalized immutable run segment.
pub fn step<I: BulkIo + ?Sized>(db: Db, io: &mut I, cursor: &mut Cursor) -> Result<bool> {
    if !db.in_transaction() {
        return Err(fail("caller transaction required"));
    }
    cursor.check()?;
    if io.canceled() {
        return Ok(false);
    }
    if cursor.cache.0.is_none() {
        cursor.cache.0 = Some(Queries::new(db)?);
    }
    let queries = cursor.cache.0.as_mut().unwrap();
    if queries.db.0 != db.0 {
        return Err(fail("statement cache belongs to another connection"));
    }
    if cursor.complete {
        queries.remaining.rebind(&[
            Bind::Blob(&cursor.source_scope),
            Bind::Blob(&cursor.stream),
            Bind::Int(cursor.captured_max_seq),
        ])?;
        if queries.remaining.step()? {
            return Err(fail("completed batch has source rows"));
        }
        return Ok(true);
    }
    if !cursor.complete {
        queries.later.rebind(&[
            Bind::Blob(&cursor.source_scope),
            Bind::Blob(&cursor.stream),
            Bind::Int(cursor.captured_max_seq),
        ])?;
        if queries.later.step()? {
            return Err(fail(
                "source producer appended during captured batch normalization",
            ));
        }
    }
    let next = read(
        &mut queries.next,
        &[
            Bind::Blob(&cursor.source_scope),
            Bind::Blob(&cursor.stream),
            Bind::Int(cursor.captured_max_seq),
            Bind::Int(cursor.pending.as_ref().map_or(0, |p| p.seq)),
        ],
        cursor.captured_max_seq,
    )?;
    let Some(pending) = &cursor.pending else {
        return match next {
            Some(row) => {
                if cursor
                    .last_output_key
                    .as_ref()
                    .is_some_and(|prior| prior >= &row.key)
                {
                    return Err(fail("source key repeated or regressed after output"));
                }
                cursor.pending = Some(row.held());
                cursor.check()?;
                Ok(false)
            }
            None => {
                if cursor.rows_removed != cursor.total_rows
                    || cursor.bytes_removed != cursor.total_bytes
                {
                    return Err(fail(
                        "captured source rows disappeared before normalization",
                    ));
                }
                cursor.complete = true;
                Ok(true)
            }
        };
    };
    let held = read(
        &mut queries.held,
        &[
            Bind::Blob(&cursor.source_scope),
            Bind::Blob(&cursor.stream),
            Bind::Int(pending.seq),
        ],
        cursor.captured_max_seq,
    )?
    .ok_or_else(|| fail("pending source row disappeared"))?;
    pending.authenticate(&held)?;
    if let Some(row) = &next {
        if duplicate(cursor.policy, &held, row)? {
            queries.remove.execute_exact(
                &[
                    Bind::Blob(&cursor.source_scope),
                    Bind::Blob(&cursor.stream),
                    Bind::Int(row.seq),
                ],
                1,
            )?;
            cursor.rows_removed = plus(cursor.rows_removed, 1)?;
            cursor.bytes_removed = plus(cursor.bytes_removed, row.bytes(&cursor.stream)?)?;
            cursor.duplicates_collapsed = plus(cursor.duplicates_collapsed, 1)?;
            cursor.check()?;
            return Ok(false);
        }
    }
    io.emit_stream(&cursor.stream, &held.key, &held.value)?;
    queries.remove.execute_exact(
        &[
            Bind::Blob(&cursor.source_scope),
            Bind::Blob(&cursor.stream),
            Bind::Int(held.seq),
        ],
        1,
    )?;
    let bytes = held.bytes(&cursor.stream)?;
    cursor.rows_removed = plus(cursor.rows_removed, 1)?;
    cursor.bytes_removed = plus(cursor.bytes_removed, bytes)?;
    cursor.rows_written = plus(cursor.rows_written, 1)?;
    cursor.bytes_written = plus(cursor.bytes_written, bytes)?;
    cursor.last_output_key = Some(held.key);
    cursor.pending = next.map(|row| row.held());
    if cursor.pending.is_none() {
        if cursor.rows_removed != cursor.total_rows || cursor.bytes_removed != cursor.total_bytes {
            return Err(fail(
                "captured source rows disappeared before normalization",
            ));
        }
        cursor.complete = true;
    }
    cursor.check()?;
    Ok(cursor.complete)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn row(seq: u64, key: &[u8], value: &[u8]) -> Row {
        Row {
            seq,
            key: key.to_vec(),
            value: value.to_vec(),
        }
    }
    fn cursor() -> Cursor {
        Cursor {
            profile: PROFILE.into(),
            source_scope: b"producer".to_vec(),
            destination_scope: b"run".to_vec(),
            stream: b"grams/".to_vec(),
            policy: DuplicatePolicy::RequireIdentical,
            captured_max_seq: 9,
            total_rows: 3,
            total_bytes: 32,
            pending: None,
            last_output_key: None,
            rows_removed: 0,
            bytes_removed: 0,
            rows_written: 0,
            bytes_written: 0,
            duplicates_collapsed: 0,
            complete: false,
            cache: QueryCache::default(),
        }
    }
    #[test]
    fn only_literal_equal_bytes_collapse_and_reject_policy_rejects_any_duplicate() {
        let first = row(2, b"key", b"payload");
        assert!(
            duplicate(
                DuplicatePolicy::RequireIdentical,
                &first,
                &row(8, b"key", b"payload")
            )
            .unwrap()
        );
        for value in [b"other".as_slice(), b"payload\0".as_slice(), b"".as_slice()] {
            assert!(
                duplicate(
                    DuplicatePolicy::RequireIdentical,
                    &first,
                    &row(8, b"key", value)
                )
                .is_err()
            );
        }
        assert!(duplicate(DuplicatePolicy::Reject, &first, &row(8, b"key", b"payload")).is_err());
        assert!(
            !duplicate(
                DuplicatePolicy::Reject,
                &first,
                &row(1, b"later", b"payload")
            )
            .unwrap()
        );
        assert!(
            duplicate(
                DuplicatePolicy::RequireIdentical,
                &first,
                &row(1, b"key", b"payload")
            )
            .is_err()
        );
        assert!(
            duplicate(
                DuplicatePolicy::RequireIdentical,
                &first,
                &row(3, b"earlier", b"payload")
            )
            .is_err()
        );
    }
    #[test]
    fn pending_value_stays_in_source_and_checkpoint_authenticates_every_component() {
        let first = row(4, b"key", &vec![129; MAX_WORK_VALUE]);
        let held = first.held();
        let encoded = serde_json::to_vec(&held).unwrap();
        assert!(encoded.len() < 1024);
        let reopened: Held = serde_json::from_slice(&encoded).unwrap();
        reopened.authenticate(&first).unwrap();
        for changed in [
            row(5, &first.key, &first.value),
            row(4, b"other", &first.value),
            row(4, &first.key, &first.value[..first.value.len() - 1]),
        ] {
            assert!(reopened.authenticate(&changed).is_err());
        }
        let mut changed = row(4, &first.key, &first.value);
        changed.value[0] ^= 1;
        assert!(reopened.authenticate(&changed).is_err());
    }
    #[test]
    fn scoped_batch_and_progress_counters_survive_small_cursor_roundtrip() {
        let mut state = cursor();
        state.pending = Some(row(4, b"key", b"value").held());
        state.check().unwrap();
        let bytes = serde_json::to_vec(&state).unwrap();
        let reopened: Cursor = serde_json::from_slice(&bytes).unwrap();
        reopened.check().unwrap();
        assert!(reopened.cache.0.is_none());
        assert_eq!(reopened.source_scope(), b"producer");
        assert_eq!(reopened.destination_scope(), b"run");
        assert_eq!(reopened.stream(), b"grams/");
        assert_eq!(reopened.progress()["rows_remaining"], 3);
        assert_eq!(reopened.progress()["pending"], true);
        let mut bad = state.clone();
        bad.rows_removed = 1;
        assert!(bad.check().is_err());
        let mut bad = state.clone();
        bad.complete = true;
        assert!(bad.check().is_err());
        let mut bad = state.clone();
        bad.pending.as_mut().unwrap().seq = 10;
        assert!(bad.check().is_err());
        let mut bad = state.clone();
        bad.source_scope = bad.destination_scope.clone();
        assert!(bad.check().is_err());
    }
    #[test]
    fn strict_unsigned_blob_order_and_envelopes() {
        for (first, next) in [
            (b"".as_slice(), b"\0".as_slice()),
            (b"\0".as_slice(), b"\0\0".as_slice()),
            (b"\x7f".as_slice(), b"\x80".as_slice()),
            (b"\xfe".as_slice(), b"\xff".as_slice()),
        ] {
            assert!(
                !duplicate(
                    DuplicatePolicy::RequireIdentical,
                    &row(9, first, b""),
                    &row(1, next, b"")
                )
                .unwrap()
            );
        }
        row(1, b"", b"").check(1).unwrap();
        assert!(row(0, b"", b"").check(1).is_err());
        assert!(row(2, b"", b"").check(1).is_err());
        assert!(row(1, &vec![0; MAX_WORK_KEY + 1], b"").check(1).is_err());
        assert_eq!(row(1, b"abc", b"defg").bytes(b"s/").unwrap(), 9);
        assert!(check_names(b"source", b"source", b"s/").is_err());
        assert!(check_names(b"source", b"dest", b"").is_err());
    }
    #[test]
    fn completion_accounts_for_deleted_duplicates_and_emitted_rows_without_closing_stream() {
        let mut state = cursor();
        state.rows_removed = 3;
        state.rows_written = 2;
        state.duplicates_collapsed = 1;
        state.bytes_removed = 32;
        state.bytes_written = 24;
        state.last_output_key = Some(b"z".to_vec());
        state.complete = true;
        state.check().unwrap();
        assert_eq!(state.progress()["rows_remaining"], 0);
        assert_eq!(state.progress()["bytes_remaining"], 0);
        let mut bad = state.clone();
        bad.bytes_removed = 31;
        assert!(bad.check().is_err());
        let mut bad = state;
        bad.pending = Some(row(3, b"z", b"").held());
        assert!(bad.check().is_err());
        // SQL transaction/failure/EOF behavior is qualified through Core's real
        // SQLite adapter on staging, not inferred from these pure helper tests.
    }
}
