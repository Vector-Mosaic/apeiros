//! Disposable, process-local access data shared by daemon connections. Sources,
//! passages and pinned vectors are append-only under the owning writers. Their
//! generation remains the query boundary; current disclosure is never cached.
use super::Selection;
use crate::reader_turns::ReaderDemand;
use crate::sqlite::Cell;
use crate::{Engine, Error, Result};
use serde_json::{Value, json};
use std::collections::{HashMap, HashSet, VecDeque};
use std::mem::size_of;
use std::sync::{Arc, Condvar, Mutex};
use std::time::Instant;

#[derive(Default)]
pub struct SearchCache {
    corpus: Mutex<Option<Arc<SignatureCorpus>>>,
    sources: Mutex<Option<Arc<SourceSelection>>>,
    prepared_external: Mutex<Option<Arc<SourceSelection>>>,
    pub(super) occurrences: super::occurrences::OccurrenceCache,
    semantic: Mutex<SemanticEntries>,
    pub(super) turns: crate::reader_turns::ReaderTurns,
}

// Disposable completed-payload retention, not reserved memory or a work,
// admission, inference, candidate-count or concurrency limit.
const SEMANTIC_RETENTION_BYTES: usize = 128 * 1024 * 1024;

#[derive(serde::Serialize)]
pub(super) struct SemanticResult {
    pub ranked: Vec<(i64, Value)>,
    pub occurrences: HashMap<i64, Vec<i64>>,
    pub work_groups: HashMap<i64, Vec<(i64, Value)>>,
    pub represented: usize,
    pub indexed: i64,
    pub candidate_scope: Value,
    pub timings: Value,
}

impl SemanticResult {
    fn payload_bytes(&self) -> Result<usize> {
        Ok(serde_json::to_vec(self)?.len())
    }
}

pub(super) struct SemanticReuse {
    pub result: Arc<SemanticResult>,
    pub diagnostics: Value,
}

enum SemanticState {
    Computing,
    Ready(Arc<SemanticResult>, usize),
    Failed(Error),
}

struct SemanticSlot {
    demand: ReaderDemand,
    state: Mutex<SemanticState>,
    changed: Condvar,
}

struct SemanticEntry {
    slot: Arc<SemanticSlot>,
    retained_bytes: Option<usize>,
}

struct SemanticEntries {
    entries: HashMap<String, SemanticEntry>,
    completed_lru: VecDeque<String>,
    retained_bytes: usize,
    retention_limit: usize,
}

impl Default for SemanticEntries {
    fn default() -> Self {
        Self {
            entries: HashMap::new(),
            completed_lru: VecDeque::new(),
            retained_bytes: 0,
            retention_limit: SEMANTIC_RETENTION_BYTES,
        }
    }
}

struct SemanticProducer<'a> {
    cache: &'a SearchCache,
    key: &'a str,
    slot: Arc<SemanticSlot>,
    finished: bool,
}

impl Drop for SemanticProducer<'_> {
    fn drop(&mut self) {
        if self.finished {
            return;
        }
        // Unwinding a connection must not strand identical callers forever.
        if let Ok(mut state) = self.slot.state.lock() {
            *state = SemanticState::Failed(Error::new(
                "semantic_computation_interrupted",
                "The shared semantic computation ended without a complete result",
            ));
        }
        self.slot.changed.notify_all();
        let _ = self.cache.remove_semantic(self.key, &self.slot);
    }
}

pub(super) struct SourceSelection {
    history: Option<super::RetainedHistory>,
    pub reused_internal: usize,
    key: Value,
    pub pools: HashMap<String, usize>,
    // Keep selection order instead of hash order. On extension, affected
    // records come first and unchanged records retain their previous order.
    // Ranking and occurrence ties use passage identities, never this order.
    pub internal: Vec<(String, i64)>,
    pub indexed: i64,
    pub excluded: HashSet<i64>,
}

pub(super) struct ResolvedSources {
    pub selected: Arc<SourceSelection>,
    pub hit: bool,
    pub seconds: f64,
}

pub(super) struct SignatureRow {
    pub id: i64,
    pub source: usize,
    pub generation: i64,
    pub dimensions: i64,
    pub offset: usize,
    pub length: usize,
    pub digest: [u8; 32],
}

pub(super) struct SignatureBlock {
    pub rows: Vec<SignatureRow>,
    pub signatures: Vec<u8>,
    pub sources: Vec<String>,
}

pub(super) struct SignatureCorpus {
    key: Value,
    high_water: (i64, i64),
    pub blocks: Vec<Arc<SignatureBlock>>,
    pub row_count: usize,
    pub retained_rows: usize,
    pub payload_bytes: usize,
}

pub(super) fn cache_error() -> Error {
    Error::new(
        "search_cache_unavailable",
        "Shared discovery access cache is unavailable",
    )
}

fn digest(value: &str) -> Result<[u8; 32]> {
    if value.len() != 64 {
        return Err(Error::new("index_corrupt", "Invalid indexed text digest"));
    }
    let mut result = [0; 32];
    for (i, pair) in value.as_bytes().chunks_exact(2).enumerate() {
        let digit = |v: u8| match v {
            b'0'..=b'9' => Some(v - b'0'),
            b'a'..=b'f' => Some(v - b'a' + 10),
            _ => None,
        };
        result[i] = digit(pair[0])
            .zip(digit(pair[1]))
            .map(|(a, b)| (a << 4) | b)
            .ok_or_else(|| Error::new("index_corrupt", "Invalid indexed text digest"))?;
    }
    Ok(result)
}

const SOURCE_FIELDS: &str = "s.record_id,(SELECT COUNT(*) FROM passages p WHERE p.record_id=s.record_id),s.corpus,json_extract(s.manifest,'$.original.kind'),json_extract(s.manifest,'$.metadata.canonical_record.authority_digest')";

/// Seek every source identity whose internal membership might have changed.
/// A new extraction can displace older records of the same source without
/// changing its availability. Advancing the cut alone can admit old records.
/// Expand every affected identity, run the original predicate at the new
/// binding, and also report the records that must leave the old selection.
/// External membership is always selected afresh when requested.
fn history_delta(
    engine: &Engine,
    selection: &Selection,
    previous: &SourceSelection,
) -> Result<Option<(String, Vec<Cell>)>> {
    let (Some(old), Some(new)) = (&previous.history, &selection.history) else {
        return Ok(None);
    };
    if new.index != old.index
        || new.mission != old.mission
        || new.project != old.project
        || new.root != old.root
        || new.snapshot < old.snapshot
        || new.cut < old.cut
        || engine.db.scalar(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='index' AND name IN ('source_identity','source_cut','internal_source_generation','source_state_changes')",
            &[],
        )? != 4
    {
        return Ok(None);
    }
    let mut sql = format!(
        "WITH changed(source_id) AS (
            SELECT source_id FROM sources INDEXED BY internal_source_generation
             WHERE corpus='internal' AND mission_id=? AND generation>? AND generation<=?
            UNION SELECT source_id FROM sources INDEXED BY source_cut
             WHERE corpus='internal' AND mission_id=? AND source_commit>? AND source_commit<=?
            UNION SELECT source_id FROM source_state INDEXED BY source_state_changes
             WHERE generation>? AND generation<=?)
         SELECT {SOURCE_FIELDS},CASE WHEN {} THEN 1 ELSE 0 END
           FROM changed ch CROSS JOIN sources s INDEXED BY source_identity ON s.source_id=ch.source_id
          WHERE s.corpus='internal' AND s.mission_id=? AND s.generation<=? AND s.source_commit<=?",
        selection.predicate,
    );
    let mission = new.mission.as_str();
    let mut args: Vec<Cell> = vec![
        mission.into(),
        old.snapshot.into(),
        new.snapshot.into(),
        mission.into(),
        old.cut.into(),
        new.cut.into(),
        old.snapshot.into(),
        new.snapshot.into(),
    ];
    args.extend_from_slice(&selection.args);
    args.extend([Cell::from(mission), new.snapshot.into(), new.cut.into()]);
    if new.external {
        sql.push_str(&format!(
             " UNION ALL SELECT {SOURCE_FIELDS},1 FROM sources s INDEXED BY source_cut WHERE s.corpus='external' AND {}",
             selection.predicate
        ));
        args.extend_from_slice(&selection.args);
    }
    Ok(Some((sql, args)))
}

impl SearchCache {
    pub fn with_semantic_retention_bytes(bytes: usize) -> Self {
        Self {
            semantic: Mutex::new(SemanticEntries {
                retention_limit: bytes,
                ..SemanticEntries::default()
            }),
            ..Self::default()
        }
    }

    fn remove_semantic(&self, key: &str, slot: &Arc<SemanticSlot>) -> Result<()> {
        let mut cache = self.semantic.lock().map_err(|_| cache_error())?;
        if cache
            .entries
            .get(key)
            .is_some_and(|entry| Arc::ptr_eq(&entry.slot, slot))
        {
            if let Some(entry) = cache.entries.remove(key) {
                cache.retained_bytes -= entry.retained_bytes.unwrap_or(0);
            }
            cache.completed_lru.retain(|entry| entry != key);
        }
        Ok(())
    }

    pub(super) fn semantic(
        &self,
        key: String,
        peer: Option<&Arc<std::os::unix::net::UnixStream>>,
        defer_unstarted: bool,
        build: impl FnOnce(&ReaderDemand) -> Result<SemanticResult>,
    ) -> Result<SemanticReuse> {
        let started = Instant::now();
        let (slot, producer, joined_pending) = {
            let mut cache = self.semantic.lock().map_err(|_| cache_error())?;
            let joined = cache.entries.get(&key).and_then(|entry| {
                let pending = entry.retained_bytes.is_none();
                (!pending || entry.slot.demand.attach(peer)).then(|| (entry.slot.clone(), pending))
            });
            if let Some((slot, pending)) = joined {
                if !pending {
                    cache.completed_lru.retain(|entry| entry != &key);
                    cache.completed_lru.push_back(key.clone());
                }
                (slot, false, pending)
            } else {
                // A withdrawn producer may still be unwinding. Its cleanup
                // compares slot identity, so it cannot erase this replacement.
                let demand = ReaderDemand::initial(peer, defer_unstarted);
                let slot = Arc::new(SemanticSlot {
                    demand,
                    state: Mutex::new(SemanticState::Computing),
                    changed: Condvar::new(),
                });
                cache.entries.insert(
                    key.clone(),
                    SemanticEntry {
                        slot: slot.clone(),
                        retained_bytes: None,
                    },
                );
                (slot, true, false)
            }
        };
        let lookup_seconds = started.elapsed().as_secs_f64();
        let (result, bytes, shared_inflight, wait_seconds, build_seconds) = if producer {
            let mut guard = SemanticProducer {
                cache: self,
                key: &key,
                slot: slot.clone(),
                finished: false,
            };
            let building = Instant::now();
            match build(&slot.demand) {
                Ok(result) => {
                    let result = Arc::new(result);
                    let bytes = result.payload_bytes()?;
                    // No map, corpus or inference lock is held while building.
                    // Publish only the complete ordering; callers retain an Arc
                    // even if the completed entry is immediately evicted.
                    *slot.state.lock().map_err(|_| cache_error())? =
                        SemanticState::Ready(result.clone(), bytes);
                    {
                        let mut cache = self.semantic.lock().map_err(|_| cache_error())?;
                        if let Some(entry) = cache
                            .entries
                            .get_mut(&key)
                            .filter(|entry| Arc::ptr_eq(&entry.slot, &slot))
                        {
                            entry.retained_bytes = Some(bytes);
                            cache.retained_bytes = cache.retained_bytes.saturating_add(bytes);
                            cache.completed_lru.push_back(key.clone());
                        }
                        while cache.retained_bytes > cache.retention_limit {
                            let Some(oldest) = cache.completed_lru.pop_front() else {
                                break;
                            };
                            if let Some(entry) = cache.entries.remove(&oldest) {
                                cache.retained_bytes -= entry.retained_bytes.unwrap_or(0);
                            }
                        }
                    }
                    guard.finished = true;
                    slot.changed.notify_all();
                    (result, bytes, false, 0.0, building.elapsed().as_secs_f64())
                }
                Err(error) => {
                    *slot.state.lock().map_err(|_| cache_error())? =
                        SemanticState::Failed(error.clone());
                    self.remove_semantic(&key, &slot)?;
                    guard.finished = true;
                    slot.changed.notify_all();
                    return Err(error);
                }
            }
        } else {
            let waiting = Instant::now();
            let mut state = slot.state.lock().map_err(|_| cache_error())?;
            while matches!(*state, SemanticState::Computing) {
                state = slot.changed.wait(state).map_err(|_| cache_error())?;
            }
            match &*state {
                SemanticState::Ready(result, bytes) => (
                    result.clone(),
                    *bytes,
                    joined_pending,
                    waiting.elapsed().as_secs_f64(),
                    0.0,
                ),
                SemanticState::Failed(error) => return Err(error.clone()),
                SemanticState::Computing => unreachable!(),
            }
        };
        let cache = self.semantic.lock().map_err(|_| cache_error())?;
        Ok(SemanticReuse {
            result,
            diagnostics: json!({"hit":!producer,"shared_inflight":shared_inflight,
                "entry_payload_bytes":bytes,"retained_payload_bytes":cache.retained_bytes,
                "retention_limit_bytes":cache.retention_limit,"lookup_seconds":lookup_seconds,
                "wait_seconds":wait_seconds,"build_seconds":build_seconds,
                "meaning":"Disposable completed-order retention; current disclosure is rechecked for every page"}),
        })
    }

    pub(super) fn high_water(engine: &Engine) -> Result<(i64, i64)> {
        Ok((
            engine
                .db
                .scalar("SELECT COALESCE(MAX(id),0) FROM passages", &[])?,
            engine
                .db
                .scalar("SELECT COALESCE(MAX(rowid),0) FROM vectors", &[])?,
        ))
    }
    pub(super) fn resolve_sources(
        &self,
        engine: &Engine,
        selection: &Selection,
    ) -> Result<ResolvedSources> {
        let start = Instant::now();
        let (selected, hit) = self.sources(engine, selection)?;
        Ok(ResolvedSources {
            selected,
            hit,
            seconds: start.elapsed().as_secs_f64(),
        })
    }

    pub(super) fn sources(
        &self,
        engine: &Engine,
        selection: &Selection,
    ) -> Result<(Arc<SourceSelection>, bool)> {
        let key = selection_key(engine, selection);
        // Explicit prewarm can be scanning hundreds of thousands of sources.
        // Readers use their normal demand path immediately if it is busy.
        if !selection.includes_internal
            && !selection.source_narrowed
            && let Ok(slot) = self.prepared_external.try_lock()
            && let Some(prepared) = slot.as_ref().filter(|v| v.key == key)
        {
            return Ok((prepared.clone(), true));
        }
        let mut slot = self.sources.lock().map_err(|_| cache_error())?;
        if let Some(current) = slot.as_ref().filter(|v| v.key == key) {
            return Ok((current.clone(), true));
        }
        let result = Self::load_sources(engine, selection, key, slot.as_deref())?;
        *slot = Some(result.clone());
        Ok((result, false))
    }

    pub(super) fn prewarm_external(
        &self,
        engine: &Engine,
        selection: &Selection,
    ) -> Result<(Arc<SourceSelection>, bool)> {
        let key = selection_key(engine, selection);
        // Keep a separate exact entry so narrow and mixed scopes neither
        // displace the prepared library nor lose their own cached selection.
        let mut slot = self.prepared_external.lock().map_err(|_| cache_error())?;
        if let Some(current) = slot.as_ref().filter(|v| v.key == key) {
            return Ok((current.clone(), true));
        }
        if let Ok(demand) = self.sources.try_lock()
            && let Some(current) = demand.as_ref().filter(|v| v.key == key)
        {
            *slot = Some(current.clone());
            return Ok((current.clone(), true));
        }
        let result = Self::load_sources(engine, selection, key, None)?;
        *slot = Some(result.clone());
        Ok((result, false))
    }

    fn load_sources(
        engine: &Engine,
        selection: &Selection,
        key: Value,
        previous: Option<&SourceSelection>,
    ) -> Result<Arc<SourceSelection>> {
        let delta = match previous {
            Some(old) => history_delta(engine, selection, old)?,
            None => None,
        };
        let base = previous.filter(|_| delta.is_some());
        let (sql, args) = delta.unwrap_or_else(|| {
            (
                format!(
                    "SELECT {SOURCE_FIELDS},1 FROM sources s WHERE {}",
                    selection.predicate
                ),
                selection.args.clone(),
            )
        });
        let mut statement = engine.db.prepare(&sql, &args)?;
        let size = base.map_or(0, |old| old.internal.len());
        let mut pools = HashMap::with_capacity(size);
        let mut internal = Vec::with_capacity(size);
        let mut dropped = HashSet::new();
        let mut indexed = 0;
        while let Some(row) = statement.next()? {
            if crate::STOP_REQUESTED.load(std::sync::atomic::Ordering::Relaxed) {
                return Err(Error::new(
                    "operation_interrupted",
                    "Source selection stopped; committed index is unchanged",
                ));
            }
            let record = row[0].text()?;
            if row[5].integer()? == 0 {
                dropped.insert(record.to_owned());
                continue;
            }
            let count = row[1].integer()?;
            if row[2].text()? == "internal" {
                internal.push((record.to_owned(), count));
            }
            pools.insert(
                record.to_owned(),
                super::ranking::pool(
                    row[2].text()?,
                    row[3].text().ok(),
                    row[4].text().is_ok_and(|v| !v.is_empty()),
                ),
            );
            indexed += count;
        }
        // Keep every pending reader's original view immutable. Only unchanged
        // internal rows cross this boundary. Begin with raw passage counts and
        // charge the complete exclusion set of the new snapshot exactly once.
        let mut reused_internal = 0;
        if let Some(old) = base {
            for (record, count) in &old.internal {
                if dropped.contains(record) || pools.contains_key(record) {
                    continue;
                }
                if crate::STOP_REQUESTED.load(std::sync::atomic::Ordering::Relaxed) {
                    return Err(Error::new(
                        "operation_interrupted",
                        "Source selection stopped; committed index is unchanged",
                    ));
                }
                let pool = *old.pools.get(record).ok_or_else(cache_error)?;
                pools.insert(record.clone(), pool);
                internal.push((record.clone(), *count));
                indexed += *count;
                reused_internal += 1;
            }
        }
        let excluded =
            crate::source_fidelity::excluded_passage_ids(&engine.db, selection.snapshot)?;
        // Sparse exact defects, not a scan/JSON parse over millions of healthy
        // passages. Counts use only exclusions within this source selection.
        for id in &excluded {
            let row = engine
                .db
                .rows("SELECT record_id FROM passages WHERE id=?", &[(*id).into()])?;
            if row
                .first()
                .is_some_and(|r| r[0].text().is_ok_and(|v| pools.contains_key(v)))
            {
                indexed -= 1;
            }
        }
        Ok(Arc::new(SourceSelection {
            history: selection.history.clone(),
            reused_internal,
            key,
            pools,
            internal,
            indexed,
            excluded,
        }))
    }

    pub(super) fn signatures(
        &self,
        engine: &Engine,
        recipe: &str,
        dimensions: usize,
        high_water: (i64, i64),
    ) -> Result<(Arc<SignatureCorpus>, bool)> {
        let key = json!([
            engine.index_id,
            engine.index_file_identity,
            recipe,
            dimensions
        ]);
        let mut slot = self.corpus.lock().map_err(|_| cache_error())?;
        let same = slot.as_ref().filter(|v| v.key == key);
        // A reader may have observed the maxima before another reader published
        // a newer cache. Recheck under the construction lock before rebuilding.
        let covers = |high: (i64, i64), low: (i64, i64)| high.0 >= low.0 && high.1 >= low.1;
        let high_water = if same.is_some_and(|v| !covers(high_water, v.high_water)) {
            Self::high_water(engine)?
        } else {
            high_water
        };
        if let Some(current) = same.filter(|v| v.high_water == high_water) {
            return Ok((current.clone(), true));
        }
        let previous = same.filter(|v| covers(high_water, v.high_water));
        let (passage_high, vector_high) = high_water;
        let mut args = vec![recipe.into(), vector_high.into(), passage_high.into()];
        // The immutable join grows in two disjoint parts. New vectors can
        // represent any passage, including ones awaiting their first vector.
        // New passages can also reuse older vectors. Bound both sides so a
        // racing append is left intact for the next read. Start each arm at the
        // new rowid range, then probe the other table's covering index.
        let sql = if let Some(current) = previous {
            let (old_passage, old_vector) = current.high_water;
            args.extend([Cell::Integer(old_vector), Cell::Integer(old_passage)]);
            "SELECT p.id,v.signature,v.text_sha256,v.dimensions,p.record_id,v.generation
             FROM vectors v NOT INDEXED CROSS JOIN passages p INDEXED BY passage_vector_lookup
             ON p.text_sha256=v.text_sha256
             WHERE v.recipe_id=?1 AND v.rowid>?4 AND v.rowid<=?2 AND p.id<=?3
             UNION ALL
             SELECT p.id,v.signature,v.text_sha256,v.dimensions,p.record_id,v.generation
             FROM passages p NOT INDEXED CROSS JOIN vectors v INDEXED BY vector_signature_lookup
             ON v.text_sha256=p.text_sha256
             WHERE v.recipe_id=?1 AND v.rowid<=?4 AND p.id>?5 AND p.id<=?3"
        } else {
            "SELECT p.id,v.signature,v.text_sha256,v.dimensions,p.record_id,v.generation
             FROM vectors v INDEXED BY vector_signature_lookup CROSS JOIN passages p
             ON p.text_sha256=v.text_sha256
             WHERE v.recipe_id=?1 AND v.rowid<=?2 AND p.id<=?3"
        };
        let mut statement = engine.db.prepare(sql, &args)?;
        let mut rows = Vec::new();
        let mut signatures = Vec::new();
        let mut sources = Vec::new();
        let mut source_ids: HashMap<String, usize> = HashMap::new();
        while let Some(row) = statement.next()? {
            if crate::STOP_REQUESTED.load(std::sync::atomic::Ordering::Relaxed) {
                return Err(Error::new(
                    "operation_interrupted",
                    "Discovery cache preparation stopped; committed index is unchanged",
                ));
            }
            let record = row[4].text()?;
            let source = if let Some(id) = source_ids.get(record) {
                *id
            } else {
                let id = sources.len();
                sources.push(record.to_owned());
                source_ids.insert(record.to_owned(), id);
                id
            };
            let bits = row[1].blob()?;
            rows.push(SignatureRow {
                id: row[0].integer()?,
                source,
                generation: row[5].integer()?,
                dimensions: row[3].integer()?,
                offset: signatures.len(),
                length: bits.len(),
                digest: digest(row[2].text()?)?,
            });
            signatures.extend_from_slice(bits);
        }
        rows.shrink_to_fit();
        signatures.shrink_to_fit();
        sources.shrink_to_fit();
        // Readers of an older cut keep the same allocations. Never copy the
        // original signatures on append or publish a partially loaded block.
        let mut blocks = previous.map(|c| c.blocks.clone()).unwrap_or_default();
        let retained_rows = previous.map_or(0, |c| c.row_count);
        let row_count = retained_rows + rows.len();
        let payload_bytes = previous.map_or(0, |c| c.payload_bytes)
            + rows.capacity() * size_of::<SignatureRow>()
            + signatures.capacity()
            + sources.capacity() * size_of::<String>()
            + sources.iter().map(String::capacity).sum::<usize>();
        if !rows.is_empty() {
            blocks.push(Arc::new(SignatureBlock {
                rows,
                signatures,
                sources,
            }));
        }
        let result = Arc::new(SignatureCorpus {
            key,
            high_water,
            blocks,
            row_count,
            retained_rows,
            payload_bytes,
        });
        *slot = Some(result.clone());
        Ok((result, false))
    }
}

pub(super) fn selection_key(engine: &Engine, selection: &Selection) -> Value {
    // Bind parameter types as well as values. This is immutable source scope,
    // not a cached current disclosure decision.
    let arguments: Vec<Value> = selection
        .args
        .iter()
        .map(|cell| match cell {
            Cell::Text(v) => json!(["text", v]),
            Cell::Integer(v) => json!(["integer", v]),
            Cell::Blob(v) => json!(["blob", v]),
            Cell::Null => json!(["null"]),
        })
        .collect();
    json!([
        engine.index_id,
        engine.index_file_identity,
        selection.predicate,
        arguments
    ])
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::mpsc;
    use std::thread;
    use std::time::Duration;

    fn result() -> SemanticResult {
        SemanticResult {
            ranked: vec![(7, json!([{"channel":"joint_ranking","score":0.7}]))],
            occurrences: HashMap::new(),
            work_groups: HashMap::new(),
            represented: 1,
            indexed: 1,
            candidate_scope: json!({"fixture":true}),
            timings: json!({}),
        }
    }

    #[test]
    fn a_late_resume_replaces_a_withdrawn_slot_before_old_cleanup() {
        let cache = Arc::new(SearchCache::default());
        let busy = cache.turns.enter_for(7, &ReaderDemand::default()).unwrap();
        let (socket, client) = std::os::unix::net::UnixStream::pair().unwrap();
        let socket = Arc::new(socket);
        let (withdrew, observed) = mpsc::channel();
        let (release, released) = mpsc::channel();
        let old = cache.clone();
        drop(client);
        let first = thread::spawn(move || {
            old.semantic("fresh".into(), Some(&socket), true, |demand| {
                let error = old.turns.enter_for(3, demand).err().unwrap();
                withdrew.send(()).unwrap();
                released.recv_timeout(Duration::from_secs(5)).unwrap();
                Err(error)
            })
        });
        observed.recv_timeout(Duration::from_secs(5)).unwrap();
        drop(busy);
        let new = cache
            .semantic("fresh".into(), None, false, |_| Ok(result()))
            .unwrap();
        release.send(()).unwrap();
        assert_eq!(
            first.join().unwrap().err().unwrap().code,
            "disconnected_before_inference"
        );
        let hit = cache
            .semantic("fresh".into(), None, false, |_| panic!("lost replacement"))
            .unwrap();
        assert!(Arc::ptr_eq(&new.result, &hit.result));
    }

    // Require the second call to acquire the existing pending slot before the
    // producer is allowed to finish. This tests actual overlapping computation,
    // not a scheduling-dependent second lookup after a cache has become warm.
    fn overlapping(
        mode: &'static str,
    ) -> (
        Arc<SearchCache>,
        thread::Result<Result<SemanticReuse>>,
        Result<SemanticReuse>,
    ) {
        let cache = Arc::new(SearchCache::default());
        let (started_tx, started_rx) = mpsc::channel();
        let (release_tx, release_rx) = mpsc::channel();
        let first_cache = cache.clone();
        let first = thread::spawn(move || {
            first_cache.semantic("same".into(), None, false, |_| {
                started_tx.send(()).unwrap();
                release_rx.recv_timeout(Duration::from_secs(5)).unwrap();
                match mode {
                    "success" => Ok(result()),
                    "error" => Err(Error::new(
                        "fixture_unavailable",
                        "Fixture computation failed",
                    )),
                    "panic" => panic!("fixture producer abandoned"),
                    _ => unreachable!(),
                }
            })
        });
        started_rx.recv_timeout(Duration::from_secs(5)).unwrap();
        let slot = cache.semantic.lock().unwrap().entries["same"].slot.clone();
        // Map + producer local + producer guard + this observer are four refs.
        let second_cache = cache.clone();
        let second = thread::spawn(move || {
            second_cache.semantic("same".into(), None, false, |_| {
                panic!("identical pending query started duplicate computation")
            })
        });
        let deadline = Instant::now() + Duration::from_secs(5);
        while Arc::strong_count(&slot) < 5 && Instant::now() < deadline {
            thread::sleep(Duration::from_millis(1));
        }
        let joined = Arc::strong_count(&slot) >= 5;
        release_tx.send(()).unwrap();
        let first = first.join();
        let second = second.join().unwrap();
        assert!(joined, "second caller did not join the pending slot");
        (cache, first, second)
    }

    #[test]
    fn simultaneous_identical_queries_share_the_pending_computation() {
        let (_, first, second) = overlapping("success");
        let first = first.unwrap().unwrap();
        let second = second.unwrap();
        assert!(Arc::ptr_eq(&first.result, &second.result));
        assert_eq!(first.diagnostics["hit"], false);
        assert_eq!(second.diagnostics["hit"], true);
        assert_eq!(second.diagnostics["shared_inflight"], true);
        assert_eq!(second.diagnostics["build_seconds"], 0.0);
    }

    #[test]
    fn shared_failure_wakes_waiters_without_retaining_or_retrying_it() {
        let (cache, first, second) = overlapping("error");
        assert_eq!(first.unwrap().err().unwrap().code, "fixture_unavailable");
        assert_eq!(second.err().unwrap().code, "fixture_unavailable");
        let later = cache
            .semantic("same".into(), None, false, |_| Ok(result()))
            .unwrap();
        assert_eq!(later.diagnostics["hit"], false);
    }

    #[test]
    fn abandoned_producer_wakes_waiter_and_releases_the_key() {
        let (cache, first, second) = overlapping("panic");
        assert!(first.is_err());
        assert_eq!(
            second.err().unwrap().code,
            "semantic_computation_interrupted"
        );
        let later = cache
            .semantic("same".into(), None, false, |_| Ok(result()))
            .unwrap();
        assert_eq!(later.diagnostics["hit"], false);
    }
}
