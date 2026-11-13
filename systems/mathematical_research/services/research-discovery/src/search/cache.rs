//! Disposable, process-local access data shared by daemon connections. Sources,
//! passages and pinned vectors are append-only under the owning writers. Their
//! generation remains the query boundary; current disclosure is never cached.
use super::Selection;
use crate::sqlite::Cell;
use crate::{Engine, Error, Result};
use serde_json::{Value, json};
use std::collections::{HashMap, HashSet};
use std::mem::size_of;
use std::sync::{Arc, Mutex};

#[derive(Default)]
pub struct SearchCache {
    corpus: Mutex<Option<Arc<SignatureCorpus>>>,
    sources: Mutex<Option<Arc<SourceSelection>>>,
}

pub(super) struct SourceSelection {
    key: Value,
    pub records: HashSet<String>,
    pub indexed: i64,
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

pub(super) struct SignatureCorpus {
    key: Value,
    pub rows: Vec<SignatureRow>,
    pub signatures: Vec<u8>,
    pub sources: Vec<String>,
    pub payload_bytes: usize,
}

fn cache_error() -> Error {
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

impl SearchCache {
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
    pub(super) fn sources(
        &self,
        engine: &Engine,
        selection: &Selection,
    ) -> Result<(Arc<SourceSelection>, bool)> {
        // Bind parameter types as well as values. Selection currently uses text
        // and integer parameters; no scientific text enters the cache key.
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
        let key = json!([
            engine.index_id,
            engine.index_file_identity,
            selection.predicate,
            arguments
        ]);
        let mut slot = self.sources.lock().map_err(|_| cache_error())?;
        if let Some(current) = slot.as_ref().filter(|v| v.key == key) {
            return Ok((current.clone(), true));
        }
        let sql = format!(
            "SELECT s.record_id,(SELECT COUNT(*) FROM passages p WHERE p.record_id=s.record_id) FROM sources s WHERE {}",
            selection.predicate
        );
        let mut statement = engine.db.prepare(&sql, &selection.args)?;
        let mut records = HashSet::new();
        let mut indexed = 0;
        while let Some(row) = statement.next()? {
            records.insert(row[0].text()?.to_owned());
            indexed += row[1].integer()?;
        }
        let result = Arc::new(SourceSelection {
            key,
            records,
            indexed,
        });
        *slot = Some(result.clone());
        Ok((result, false))
    }

    pub(super) fn signatures(
        &self,
        engine: &Engine,
        recipe: &str,
        dimensions: usize,
        high_water: (i64, i64),
    ) -> Result<(Arc<SignatureCorpus>, bool)> {
        // Both maxima use native rowid ordering. They do not count/scan a recipe
        // or inspect vector payloads. Global vector high-water invalidation is
        // conservative when another recipe appends, and cannot miss a new vector
        // for old text. Source state/current/coverage updates leave these intact.
        // The exact bounds also exclude a concurrent append during construction.
        let (passage_high, vector_high) = high_water;
        let key = json!([
            engine.index_id,
            engine.index_file_identity,
            recipe,
            dimensions,
            passage_high,
            vector_high
        ]);
        let mut slot = self.corpus.lock().map_err(|_| cache_error())?;
        if let Some(current) = slot.as_ref().filter(|v| v.key == key) {
            return Ok((current.clone(), true));
        }
        // One replaceable corpus, rather than a cache per query, snapshot or
        // recipe. In-flight Arc readers retain their exact previous data without
        // holding this construction lock during scanning.
        let mut statement = engine.db.prepare(
            "SELECT p.id,v.signature,v.text_sha256,v.dimensions,p.record_id,v.generation FROM vectors v INDEXED BY vector_signature_lookup CROSS JOIN passages p ON p.text_sha256=v.text_sha256 WHERE v.recipe_id=? AND v.rowid<=? AND p.id<=?",
            &[recipe.into(), vector_high.into(), passage_high.into()],
        )?;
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
        let payload_bytes = rows.capacity() * size_of::<SignatureRow>()
            + signatures.capacity()
            + sources.capacity() * size_of::<String>()
            + sources.iter().map(String::capacity).sum::<usize>();
        let result = Arc::new(SignatureCorpus {
            key,
            rows,
            signatures,
            sources,
            payload_bytes,
        });
        *slot = Some(result.clone());
        Ok((result, false))
    }
}
