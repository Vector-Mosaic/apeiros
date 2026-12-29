use crate::embeddings::{decode, parse_vector, signature};
use crate::sqlite::Cell;
use crate::{Engine, Error, Result, fold, text};
use serde_json::{Value, json};
use std::collections::{BinaryHeap, HashMap, HashSet};
use std::time::Instant;

pub(crate) mod cache;
mod groups;
mod occurrences;
mod ranking;
mod text;
mod units;

/// Source alias `s`; append one snapshot argument. Shared with explicit finite
/// internal populations so searchable and newly embedded extraction scope agree.
pub(crate) const LATEST_INTERNAL_EXTRACTION: &str = "(s.corpus!='internal' OR NOT EXISTS (SELECT 1 FROM sources sx WHERE sx.source_id=s.source_id AND sx.corpus='internal' AND sx.mission_id=s.mission_id AND sx.source_commit=s.source_commit AND sx.generation>s.generation AND sx.generation<=? AND json_extract(sx.manifest,'$.metadata.project_id')=json_extract(s.manifest,'$.metadata.project_id') AND json_extract(sx.manifest,'$.metadata.root_identity')=json_extract(s.manifest,'$.metadata.root_identity') AND json_extract(sx.manifest,'$.original.sha256')=json_extract(s.manifest,'$.original.sha256') AND json_extract(sx.manifest,'$.metadata.source_handle')=json_extract(s.manifest,'$.metadata.source_handle') AND json_extract(sx.manifest,'$.metadata.discovery_extraction.complete')=1 AND json_extract(sx.manifest,'$.metadata.discovery_extraction.recipe') IN ('core-authorized-semantic-units-v2','core-authorized-linked-semantic-units-v3') AND json_extract(sx.manifest,'$.metadata.discovery_extraction.source_projection_sha256')=json_extract(s.manifest,'$.original.sha256') AND json_extract(sx.manifest,'$.availability') IN ('available','partial') AND EXISTS (SELECT 1 FROM passages px WHERE px.record_id=sx.record_id)))";

fn hamming(left: &[u8], right: &[u8]) -> u32 {
    let a = left.chunks_exact(8);
    let b = right.chunks_exact(8);
    let tail: u32 = a
        .remainder()
        .iter()
        .zip(b.remainder())
        .map(|(x, y)| (x ^ y).count_ones())
        .sum();
    tail + a
        .zip(b)
        .map(|(x, y)| {
            (u64::from_ne_bytes(x.try_into().unwrap()) ^ u64::from_ne_bytes(y.try_into().unwrap()))
                .count_ones()
        })
        .sum::<u32>()
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx512f,avx512vpopcntdq")]
unsafe fn hamming_avx512(left: &[u8], right: &[u8]) -> u32 {
    use std::arch::x86_64::*;
    let (a, a_tail) = left.as_chunks::<64>();
    let (b, b_tail) = right.as_chunks::<64>();
    let mut count = _mm512_setzero_si512();
    for (x, y) in a.iter().zip(b) {
        // SAFETY: each array contains exactly one full, possibly unaligned,
        // 64-byte register. The two remainders use the portable path.
        let (x, y) = unsafe {
            (
                _mm512_loadu_si512(x.as_ptr().cast()),
                _mm512_loadu_si512(y.as_ptr().cast()),
            )
        };
        count = _mm512_add_epi64(count, _mm512_popcnt_epi64(_mm512_xor_si512(x, y)));
    }
    _mm512_reduce_add_epi64(count) as u32 + hamming(a_tail, b_tail)
}

// Choose once per query. Only the implementation of the exact XOR bit count
// changes. Candidate coverage, ties and subsequent scores use the same logic.
fn signature_distance(bytes: usize) -> fn(&[u8], &[u8]) -> u32 {
    #[cfg(target_arch = "x86_64")]
    if bytes >= 64
        && std::is_x86_feature_detected!("avx512f")
        && std::is_x86_feature_detected!("avx512vpopcntdq")
    {
        // SAFETY: both required CPU features have been detected above.
        return |left, right| unsafe { hamming_avx512(left, right) };
    }
    hamming
}

#[test]
fn signature_distance_matches_every_bit_including_unaligned_blocks_and_tails() {
    let left: Vec<u8> = (0..1030).map(|i| (37 * i + 13) as u8).collect();
    let right: Vec<u8> = (0..1030).map(|i| (19 * i + 61) as u8).collect();
    for bytes in 0..=1024 {
        let x = &left[1..1 + bytes];
        let y = &right[3..3 + bytes];
        let expected: u32 = x.iter().zip(y).map(|(a, b)| (a ^ b).count_ones()).sum();
        let distance = signature_distance(bytes);
        assert_eq!(distance(x, y), expected);
        assert_eq!(distance(x, x), 0);
    }
}

/// A broad retained internal selection has three change sources: appended
/// extractions, a later scientific cut and a changed source state. Keep this
/// eligibility proof separate from the exact semantic result/cache binding.
#[derive(Clone)]
struct RetainedHistory {
    index: (String, (u64, u64)),
    mission: String,
    project: String,
    root: String,
    snapshot: i64,
    cut: i64,
    external: bool,
}

struct Selection {
    history: Option<RetainedHistory>,
    predicate: String,
    args: Vec<Cell>,
    snapshot: i64,
    offset: usize,
    limit: usize,
    candidates: usize,
    matching: String,
    source_narrowed: bool,
    includes_internal: bool,
}
impl Selection {
    fn new(engine: &Engine, request: &Value) -> Result<Self> {
        let snapshot = engine.snapshot(request)?;
        let matching = request
            .get("matching")
            .and_then(Value::as_str)
            .unwrap_or("text")
            .to_owned();
        if !matches!(
            matching.as_str(),
            "text" | "literal" | "description" | "combined"
        ) {
            return Err(Error::new(
                "invalid_request",
                "matching must be text, literal, description or combined",
            ));
        }
        if matching != "text"
            && ["text_mode", "exclude", "bibliography"]
                .iter()
                .any(|key| request.get(key).is_some())
        {
            return Err(Error::new(
                "invalid_request",
                "text_mode, exclude and bibliography apply only to text matching",
            ));
        }
        let corpora = request
            .get("corpora")
            .cloned()
            .unwrap_or(json!(["internal", "external"]));
        let selected = corpora
            .as_array()
            .filter(|v| !v.is_empty())
            .ok_or_else(|| Error::new("invalid_request", "corpora must be a nonempty array"))?;
        if selected
            .iter()
            .any(|v| !matches!(v.as_str(), Some("internal" | "external")))
        {
            return Err(Error::new(
                "invalid_request",
                "Unsupported discovery corpus",
            ));
        }
        let internal = selected.iter().any(|v| v.as_str() == Some("internal"));
        let external = selected.iter().any(|v| v.as_str() == Some("external"));
        let scope = request
            .get("revision_scope")
            .and_then(Value::as_str)
            .unwrap_or("retained");
        if !matches!(scope, "retained" | "current") {
            return Err(Error::new(
                "invalid_request",
                "revision_scope must be retained or current",
            ));
        }
        let mut history = None;
        let mut predicate = "s.generation<=? AND (".to_string();
        let mut args = vec![snapshot.into()];
        if external {
            predicate.push_str("s.corpus='external'");
        }
        if internal {
            if external {
                predicate.push_str(" OR ");
            }
            let mission = text(request, "mission_id")?;
            let project = text(request, "project_id")?;
            let root_identity = text(request, "root_identity")?;
            let cut = request
                .get("project_commit_cut")
                .and_then(Value::as_i64)
                .filter(|n| *n >= 0)
                .ok_or_else(|| {
                    Error::new(
                        "invalid_request",
                        "Internal discovery requires project_commit_cut",
                    )
                })?;
            // Current membership has additional transitions in source_current.
            // Narrow selections continue to use the exact targeted predicate.
            if scope == "retained" && request.get("source_ids").is_none() {
                history = Some(RetainedHistory {
                    index: (engine.index_id.clone(), engine.index_file_identity),
                    mission: mission.to_owned(),
                    project: project.to_owned(),
                    root: root_identity.to_owned(),
                    snapshot,
                    cut,
                    external,
                });
            }
            predicate.push_str("(s.corpus='internal' AND s.mission_id=? AND json_extract(s.manifest,'$.metadata.project_id')=? AND json_extract(s.manifest,'$.metadata.root_identity')=? AND s.source_commit<=?)");
            args.extend([
                mission.into(),
                project.into(),
                root_identity.into(),
                cut.into(),
            ]);
        }
        // Candidate order is pinned. Current security is checked again before
        // delivering each hit; changing it must not shift an offset and skip
        // unrelated later results during a continuation.
        predicate.push_str(") AND (SELECT availability FROM source_state WHERE source_id=s.source_id AND generation<=? ORDER BY generation DESC LIMIT 1) IN ('available','partial')");
        args.push(snapshot.into());
        // A complete newer projection of the same immutable internal source
        // supersedes its older extraction, not its scientific history. Distinct
        // scientific revisions have their own source IDs. Exact old handles and
        // queries pinned before the successor remain readable. Partial/missing
        // extraction and external supplements cannot erase retained content.
        if internal {
            predicate.push_str(" AND ");
            predicate.push_str(LATEST_INTERNAL_EXTRACTION);
            args.push(snapshot.into());
        }
        if scope == "current" {
            // Internal currentness belongs to the immutable scientific source,
            // not whichever extraction was appended last. A later partial
            // extraction must not hide its usable complete predecessor.
            predicate.push_str(" AND (s.corpus='internal' OR s.generation=(SELECT MAX(s2.generation) FROM sources s2 WHERE s2.source_id=s.source_id AND s2.generation<=? AND (s2.corpus='external' OR s2.source_commit<=?)))");
            args.extend([
                snapshot.into(),
                request
                    .get("project_commit_cut")
                    .and_then(Value::as_i64)
                    .unwrap_or(i64::MAX)
                    .into(),
            ]);
            predicate.push_str(" AND COALESCE((SELECT current FROM source_current WHERE source_id=s.source_id AND generation<=? AND project_commit<=? ORDER BY project_commit DESC,generation DESC LIMIT 1),0)=1");
            args.extend([
                snapshot.into(),
                request
                    .get("project_commit_cut")
                    .and_then(Value::as_i64)
                    .unwrap_or(i64::MAX)
                    .into(),
            ]);
        }
        if let Some(ids) = request.get("source_ids") {
            let ids = ids.as_array().filter(|v| !v.is_empty()).ok_or_else(|| {
                Error::new(
                    "invalid_request",
                    "source_ids must be nonempty when selected",
                )
            })?;
            predicate.push_str(" AND s.source_id IN (");
            predicate.push_str(&vec!["?"; ids.len()].join(","));
            predicate.push(')');
            for id in ids {
                args.push(
                    id.as_str()
                        .filter(|v| !v.is_empty())
                        .ok_or_else(|| {
                            Error::new("invalid_request", "source_ids require nonempty identities")
                        })?
                        .into(),
                );
            }
        }
        let number = |key: &str, default: u64, zero: bool| -> Result<usize> {
            match request.get(key) {
                None => Ok(default as usize),
                Some(v) => v
                    .as_u64()
                    .filter(|n| (zero || *n > 0) && *n <= i64::MAX as u64)
                    .and_then(|n| usize::try_from(n).ok())
                    .ok_or_else(|| {
                        Error::new(
                            "invalid_request",
                            &format!(
                                "{key} must be a {}integer",
                                if zero { "nonnegative " } else { "positive " }
                            ),
                        )
                    }),
            }
        };
        Ok(Self {
            history,
            predicate,
            args,
            snapshot,
            offset: number("offset", 0, true)?,
            limit: number("limit", 25, false)?,
            candidates: number("candidate_limit", 4096, false)?,
            matching,
            source_narrowed: request.get("source_ids").is_some(),
            includes_internal: internal,
        })
    }
}

/// Use the reader's retained-source, extraction and passage-fidelity selection
/// when enumerating finite internal vector work.
pub(crate) fn retained_passage_predicate(
    engine: &Engine,
    request: &Value,
) -> Result<(String, Vec<Cell>)> {
    let selection = Selection::new(engine, request)?;
    let predicate = format!(
        "({}) AND {} AND (SELECT availability FROM source_state WHERE source_id=s.source_id ORDER BY generation DESC LIMIT 1) IN ('available','partial') AND {}",
        selection.predicate,
        crate::source_fidelity::ELIGIBLE_AT_SNAPSHOT,
        crate::source_fidelity::ELIGIBLE_AT_SNAPSHOT
    );
    let mut args = selection.args;
    args.push(selection.snapshot.into());
    args.push(i64::MAX.into());
    Ok((predicate, args))
}

impl Engine {
    pub(crate) fn prewarm_external_selection(&self) -> Result<Value> {
        // An indexed existence check avoids enumerating internal archives.
        // Build the exact normal predicate, including snapshot availability
        // and representation fidelity, without issuing a search or inference.
        if self.db.scalar(
            "SELECT EXISTS(SELECT 1 FROM sources WHERE corpus='external')",
            &[],
        )? == 0
        {
            return Ok(json!({"state":"no_external_records"}));
        }
        let scope = Selection::new(
            self,
            &json!({"corpora":["external"],"revision_scope":"retained","matching":"description"}),
        )?;
        let (selection, reused) = self.search_cache.prewarm_external(self, &scope)?;
        Ok(
            json!({"state":"ready","snapshot":scope.snapshot,"reused":reused,
            "eligible_source_records":selection.pools.len(),"indexed_passages":selection.indexed}),
        )
    }

    pub(crate) fn prewarm_signature_cache(&self, recipe: &str, dimensions: usize) -> Result<Value> {
        let high_water = cache::SearchCache::high_water(self)?;
        let (corpus, hit) = self
            .search_cache
            .signatures(self, recipe, dimensions, high_water)?;
        Ok(
            json!({"state":"ready","reused":hit,"payload_bytes":corpus.payload_bytes,
            "represented_passages":corpus.row_count,"recipe_id":recipe,"dimensions":dimensions,
            "reused_rows":if hit{corpus.row_count}else{corpus.retained_rows},
            "meaning":"Physical recipe cache; query-specific visibility and coverage still apply"}),
        )
    }
    fn literal_candidates(
        &self,
        selection: &Selection,
        query: &str,
        limit: usize,
        offset: usize,
        occurrences: Option<&occurrences::OccurrenceIndex>,
    ) -> Result<Vec<i64>> {
        let query = fold(query);
        let mut args = selection.args.clone();
        let passage_predicate = format!(
            "({}) AND {}",
            selection.predicate,
            crate::source_fidelity::ELIGIBLE_AT_SNAPSHOT
        );
        args.push(selection.snapshot.into());
        let indexed = query.chars().count() >= 3;
        let mut sql = if indexed {
            format!(
                "SELECT p.id FROM passages p JOIN sources s ON s.record_id=p.record_id JOIN literal_index ON literal_index.rowid=p.id WHERE {} AND literal_index MATCH ? AND instr(p.folded,?)>0",
                passage_predicate
            )
        } else {
            format!(
                "SELECT p.id FROM passages p JOIN sources s ON s.record_id=p.record_id WHERE {} AND instr(p.folded,?)>0",
                passage_predicate
            )
        };
        if indexed {
            args.push(format!("\"{}\"", query.replace('"', "\"\"")).into());
        }
        args.push(query.into());
        sql.push_str(" ORDER BY p.id");
        if let Some(groups) = occurrences {
            // Combined discovery must not restore duplicate occurrence slots
            // through its literal channel after semantic candidate grouping.
            let mut statement = self.db.prepare(&sql, &args)?;
            let mut seen = HashSet::new();
            let mut result = Vec::new();
            while let Some(row) = statement.next()? {
                let id = row[0].integer()?;
                let id = groups.representative.get(&id).copied().unwrap_or(id);
                if seen.insert(groups.item(id)) && seen.len() > offset {
                    result.push(id);
                    if result.len() == limit {
                        break;
                    }
                }
            }
            return Ok(result);
        }
        sql.push_str(" LIMIT ? OFFSET ?");
        args.extend([(limit as i64).into(), (offset as i64).into()]);
        self.db
            .rows(&sql, &args)?
            .iter()
            .map(|r| r[0].integer())
            .collect()
    }
    fn description_candidates(
        &self,
        selection: &Selection,
        recipe: &str,
        vector: &[f32],
        separate_pools: bool,
        occurrences: Option<&occurrences::OccurrenceIndex>,
        sources: &cache::ResolvedSources,
    ) -> Result<(Vec<(i64, f64)>, usize, i64, Value)> {
        let started = Instant::now();
        let signature = signature(vector);
        let distance_between = signature_distance(signature.len());
        let selected_sources = &sources.selected;
        let indexed = selected_sources.indexed;
        // Explicit source selections never initialize a corpus cache or count
        // every recipe vector. Both paths still visit every eligible represented
        // passage with exactly the same signature/id candidate ordering.
        let strategy_started = Instant::now();
        let high_water = cache::SearchCache::high_water(self)?;
        // Rowid is an upper bound on total vector count across recipes. It is a
        // cheap, deliberately conservative read-volume estimate, not coverage.
        let point_probe = selection.source_narrowed
            || indexed as u128 * vector.len() as u128 * 4
                <= high_water.1 as u128 * signature.len() as u128;
        let strategy_estimate_seconds = strategy_started.elapsed().as_secs_f64();
        let mut signature_cache_hit = false;
        let mut signature_cache_payload_bytes = 0;
        let mut signature_cache_reused_rows = 0;
        let mut signature_cache_loaded_rows = 0;
        let cache_started = Instant::now();
        let corpus = if point_probe {
            None
        } else {
            let (corpus, hit) =
                self.search_cache
                    .signatures(self, recipe, vector.len(), high_water)?;
            signature_cache_hit = hit;
            signature_cache_payload_bytes = corpus.payload_bytes;
            signature_cache_reused_rows = if hit {
                corpus.row_count
            } else {
                corpus.retained_rows
            };
            signature_cache_loaded_rows = corpus.row_count - signature_cache_reused_rows;
            Some(corpus)
        };
        let signature_cache_preparation_seconds = cache_started.elapsed().as_secs_f64();
        // Heap comparison includes the unique passage id, and final ordering
        // also breaks ties by id. A whole-corpus SQL sort cannot change the
        // chosen candidates; it only materializes/copies every signature.
        let mut heaps: Vec<BinaryHeap<(u32, i64, String)>> = (0..if separate_pools {
            ranking::POOL_NAMES.len()
        } else {
            1
        })
            .map(|_| BinaryHeap::new())
            .collect();
        let mut pool_represented = [0usize; ranking::POOL_NAMES.len()];
        let mut represented = 0;
        let scan_started = Instant::now();
        let mut scanned_rows = 0usize;
        let mut seen_occurrences = HashSet::new();
        let mut unit_candidates: HashMap<i64, (usize, u32, i64, String)> = HashMap::new();
        let mut consider = |id: i64,
                            pool: usize,
                            dimensions: i64,
                            bits: &[u8],
                            digest: &dyn Fn() -> Result<String>|
         -> Result<()> {
            if selected_sources.excluded.contains(&id) {
                return Ok(());
            }
            if dimensions != vector.len() as i64 {
                return Err(Error::new(
                    "embedding_recipe_mismatch",
                    "Stored dimensions differ within the selected recipe",
                ));
            }
            if bits.len() != signature.len() {
                return Err(Error::new(
                    "index_corrupt",
                    "Stored vector signature dimensions differ",
                ));
            }
            let distance = distance_between(bits, &signature);
            represented += 1;
            pool_represented[pool] += 1;
            let id = if let Some(representative) = occurrences
                .and_then(|groups| groups.representative.get(&id))
                .copied()
            {
                if !seen_occurrences.insert(representative) {
                    return Ok(());
                }
                representative
            } else {
                id
            };
            if let Some(unit) = occurrences.and_then(|groups| groups.units.get(&id)) {
                // One complete authored unit consumes one shortlist slot. Its
                // best real fragment keeps its own vector/digest and handle;
                // the joint scorer subsequently expands all recorded fragments.
                if unit_candidates
                    .get(unit)
                    .is_none_or(|(_, best, best_id, _)| (distance, id) < (*best, *best_id))
                {
                    unit_candidates.insert(*unit, (pool, distance, id, digest()?));
                }
                return Ok(());
            }
            let heap = &mut heaps[if separate_pools { pool } else { 0 }];
            // Passage IDs are unique. The digest cannot affect a distance/id
            // tie, so allocate it only when this candidate enters the heap.
            if heap.len() < selection.candidates {
                heap.push((distance, id, digest()?));
            } else if heap
                .peek()
                .is_some_and(|worst| (distance, id) < (worst.0, worst.1))
            {
                heap.pop();
                heap.push((distance, id, digest()?));
            }
            Ok(())
        };
        if point_probe {
            for (record, &pool) in &selected_sources.pools {
                let mut statement = self.db.prepare("SELECT p.id,v.signature,v.text_sha256,v.dimensions FROM passages p CROSS JOIN vectors v ON v.text_sha256=p.text_sha256 WHERE p.record_id=? AND v.recipe_id=? AND v.generation<=?", &[record.clone().into(),recipe.into(),selection.snapshot.into()])?;
                while let Some(row) = statement.next()? {
                    scanned_rows += 1;
                    consider(
                        row[0].integer()?,
                        pool,
                        row[3].integer()?,
                        row[1].blob()?,
                        &|| Ok(row[2].text()?.to_owned()),
                    )?;
                }
            }
        } else {
            let corpus = corpus.as_ref().unwrap();
            for block in &corpus.blocks {
                // Resolve scope and provenance once per source instead of
                // hashing the same record ID separately for every passage.
                let membership: Vec<_> = block
                    .sources
                    .iter()
                    .map(|record| selected_sources.pools.get(record).copied())
                    .collect();
                for row in &block.rows {
                    if row.generation > selection.snapshot {
                        continue;
                    }
                    scanned_rows += 1;
                    if let Some(pool) = membership[row.source] {
                        consider(
                            row.id,
                            pool,
                            row.dimensions,
                            &block.signatures[row.offset..row.offset + row.length],
                            &|| Ok(crate::hex_digest(&row.digest)),
                        )?;
                    }
                }
            }
        }
        drop(consider);
        let grouped_semantic_units = unit_candidates.len();
        for (pool, distance, id, digest) in unit_candidates.into_values() {
            let heap = &mut heaps[if separate_pools { pool } else { 0 }];
            if heap.len() < selection.candidates {
                heap.push((distance, id, digest));
            } else if heap
                .peek()
                .is_some_and(|worst| (distance, id) < (worst.0, worst.1))
            {
                heap.pop();
                heap.push((distance, id, digest));
            }
        }
        let signature_scan_and_selection_seconds = scan_started.elapsed().as_secs_f64();
        if represented == 0 {
            return Err(Error::new(
                "semantic_index_unavailable",
                "No vectors for the selected exact recipe and source scope are available at this generation",
            ));
        }
        let pool_shortlisted: Vec<usize> = heaps.iter().map(BinaryHeap::len).collect();
        let mut reranked = Vec::with_capacity(pool_shortlisted.iter().sum());
        // The query is fixed. Equal text digests share the exact score, so
        // each decoded vector can be released after its first calculation.
        let mut scores: HashMap<String, f64> = HashMap::new();
        let mut exact_vector_fetch_decode_seconds = 0.0;
        let mut exact_cosine_scoring_seconds = 0.0;
        for (_, id, digest) in heaps.into_iter().flatten() {
            let score = if let Some(score) = scores.get(&digest) {
                *score
            } else {
                let fetch_started = Instant::now();
                let rows=self.db.rows("SELECT vector FROM vectors WHERE recipe_id=? AND text_sha256=? AND generation<=?",&[recipe.into(),digest.clone().into(),selection.snapshot.into()])?;
                let bytes = rows
                    .first()
                    .and_then(|r| r.first())
                    .ok_or_else(|| Error::new("index_corrupt", "Selected vector disappeared"))?
                    .blob()?;
                let stored = decode(bytes)?;
                exact_vector_fetch_decode_seconds += fetch_started.elapsed().as_secs_f64();
                let scoring_started = Instant::now();
                let score = stored
                    .iter()
                    .zip(vector)
                    .map(|(a, b)| *a as f64 * *b as f64)
                    .sum::<f64>();
                scores.insert(digest, score);
                exact_cosine_scoring_seconds += scoring_started.elapsed().as_secs_f64();
                score
            };
            reranked.push((id, score));
        }
        let order_started = Instant::now();
        reranked.sort_by(|a, b| b.1.total_cmp(&a.1).then(a.0.cmp(&b.0)));
        let exact_order_seconds = order_started.elapsed().as_secs_f64();
        let timings = json!({
            "source_eligibility_and_passage_count_seconds":sources.seconds,
            "scan_strategy_estimate_seconds":strategy_estimate_seconds,
            "signature_cache_preparation_seconds":signature_cache_preparation_seconds,
            "signature_cache_hit":signature_cache_hit,
            "signature_cache_reused_rows":signature_cache_reused_rows,
            "signature_cache_loaded_rows":signature_cache_loaded_rows,
            "source_selection_cache_hit":sources.hit,
            "source_selection_reused_internal_records":if sources.hit { selected_sources.internal.len() } else { selected_sources.reused_internal },
            "signature_cache_payload_bytes":signature_cache_payload_bytes,
            "signature_scan_and_selection_seconds":signature_scan_and_selection_seconds,
            "exact_vector_fetch_decode_seconds":exact_vector_fetch_decode_seconds,
            "exact_cosine_scoring_seconds":exact_cosine_scoring_seconds,
            "exact_order_seconds":exact_order_seconds,
            "semantic_candidates_seconds":sources.seconds + started.elapsed().as_secs_f64(),
            "strategy":if point_probe{"selected_source_point_probe"}else{"packed_signature_scan"},
            "selected_source_records":selected_sources.pools.len(),
            "scanned_rows":scanned_rows,
            "represented_passages":represented,
            "grouped_semantic_units":grouped_semantic_units,
            "reranked_passages":reranked.len(),
            "fetched_unique_vectors":scores.len()
        });
        let mut timings = timings;
        if separate_pools {
            timings["provenance_pools"] = json!(ranking::POOL_NAMES.iter().enumerate().map(|(i,name)|
                json!({"pool":name,"represented_passages":pool_represented[i],"signature_shortlist_passages":pool_shortlisted[i]})
            ).collect::<Vec<_>>());
        }
        Ok((reranked, represented, indexed, timings))
    }
    fn compute_semantic(
        &self,
        selection: &Selection,
        query: &str,
        selected_recipe: &str,
        supplied_vector: Option<&[f32]>,
        ranking: Option<&ranking::Profile>,
        ranking_profile: &Option<String>,
        demand: &crate::reader_turns::ReaderDemand,
    ) -> Result<cache::SemanticResult> {
        let mut timings = json!({"embedding":null,"semantic_candidates":null,"joint_ranking":null,
            "literal_candidates_seconds":null,"query_vector_preparation_seconds":null,"fusion_and_page_seconds":null});
        // Keep the exact selection for the entire calculation. Another
        // caller can replace the last-source cache while we wait for the GPU.
        let prepared = if ranking.is_some() && selection.includes_internal {
            Some(self.search_cache.resolve_sources(self, selection)?)
        } else {
            None
        };
        let occurrence_started = Instant::now();
        let occurrences = if let Some(sources) = &prepared {
            let (index, metrics) = self.search_cache.occurrences.get(self, &sources.selected)?;
            timings["occurrence_cache"] = metrics;
            Some(index)
        } else {
            None
        };
        timings["occurrence_preparation_seconds"] =
            json!(occurrence_started.elapsed().as_secs_f64());
        let vector_started = Instant::now();
        // Join the reader's order before taking the numerical mutex, even
        // for begin(). Otherwise a large rank could reacquire it for every
        // slice while a new query was still trying to register.
        let turn = if supplied_vector.is_none() || ranking.is_some() {
            Some(self.search_cache.turns.enter_for(query.len(), demand)?)
        } else {
            None
        };
        timings["embedding_turn_wait_seconds"] = json!(vector_started.elapsed().as_secs_f64());
        let work = if supplied_vector.is_some() && ranking.is_none() {
            None
        } else {
            crate::embeddings::ProductiveOperation::begin(self.shared_embedding_process())?
        };
        let query_vector = if let Some(vector) = supplied_vector {
            vector.to_vec()
        } else {
            let process = self
                .embeddings
                .as_ref()
                .ok_or_else(|| {
                    Error::new(
                        "embedding_unavailable",
                        "Local description matching is not configured; no fallback was used",
                    )
                })?
                .clone();
            let wait_started = Instant::now();
            let mut runtime = process.lock().map_err(|_| {
                Error::new(
                    "embedding_unavailable",
                    "Local embedding owner is unavailable",
                )
            })?;
            let runtime_mutex_wait_seconds = wait_started.elapsed().as_secs_f64();
            if runtime.recipe_id() != selected_recipe {
                return Err(Error::new(
                    "embedding_recipe_mismatch",
                    "Requested query recipe differs from configured runtime",
                ));
            }
            let exchange_started = Instant::now();
            let mut output = runtime.embed_detailed("query", &[query.to_owned()])?;
            timings["embedding"] = json!({
                "runtime_mutex_wait_seconds":runtime_mutex_wait_seconds,
                "exchange_and_decode_seconds":exchange_started.elapsed().as_secs_f64(),
                "runtime_metrics":output.metrics,
                "token_counts":output.token_counts
            });
            output.vectors.remove(0)
        };
        drop(turn);
        timings["query_vector_preparation_seconds"] = json!(vector_started.elapsed().as_secs_f64());
        let sources = match prepared {
            Some(sources) => sources,
            None => self.search_cache.resolve_sources(self, selection)?,
        };
        let (semantic, count, indexed, semantic_timings) = self.description_candidates(
            &selection,
            &selected_recipe,
            &query_vector,
            ranking.is_some(),
            occurrences.as_deref(),
            &sources,
        )?;
        timings["semantic_candidates"] = semantic_timings;
        let ranked_semantic = if let Some(profile) = ranking {
            let ranked = self.joint_rank(
                selection,
                profile,
                query,
                &semantic,
                demand,
                &sources.selected,
            )?;
            timings["joint_ranking"] = ranked.diagnostics;
            ranked.items
        } else {
            semantic.iter().enumerate().map(|(rank,(id,score))|(*id,*score,vec![json!({"channel":"description","rank":rank+1,"cosine_similarity":score,"meaning":"candidate mathematical relevance, not equivalence or applicability"})])).collect()
        };
        if let Some(work) = work {
            let release_started = Instant::now();
            drop(work);
            timings["productive_work_release_seconds"] =
                json!(release_started.elapsed().as_secs_f64());
        }
        let fusion_started = Instant::now();
        let mut combined_literal_seconds = 0.0;
        let item = |id| occurrences.as_ref().map_or(id, |groups| groups.item(id));
        let mut merged: HashMap<i64, (i64, f64, Vec<Value>)> = HashMap::new();
        for (rank, (id, score, basis)) in ranked_semantic.into_iter().enumerate() {
            merged.insert(
                item(id),
                (
                    id,
                    if selection.matching == "description" {
                        score
                    } else {
                        1.0 / (60.0 + (rank + 1) as f64)
                    },
                    basis,
                ),
            );
        }
        if selection.matching == "combined" {
            let literal_started = Instant::now();
            let literal = self.literal_candidates(
                &selection,
                query,
                selection.candidates,
                0,
                occurrences.as_deref(),
            )?;
            combined_literal_seconds = literal_started.elapsed().as_secs_f64();
            timings["literal_candidates_seconds"] = json!(combined_literal_seconds);
            for (rank, id) in literal.iter().enumerate() {
                let entry = merged.entry(item(*id)).or_insert((*id, 0.0, Vec::new()));
                entry.1 += 1.0 / (60.0 + (rank + 1) as f64);
                // External-only queries have no internal occurrence map, but
                // the joint profile still records each matched fragment.
                if ranking.is_some() {
                    let handle = self.db.rows(
                        "SELECT record_id,passage_id FROM passages WHERE id=?",
                        &[(*id).into()],
                    )?;
                    let handle = &handle[0];
                    entry.2.push(json!({"channel":"literal","rank":rank+1,"matched_passage":format!("rd1:{}:{}",handle[0].text()?,handle[1].text()?),"meaning":"casefolded substring in the identified fragment of this source-bound item"}));
                } else {
                    entry.2.push(json!({"channel":"literal","rank":rank+1,"meaning":"casefolded substring in identified text representation"}));
                }
            }
        }
        let mut merged: Vec<_> = merged.into_iter().collect();
        merged.sort_by(|a, b| b.1.1.total_cmp(&a.1.1).then(a.1.0.cmp(&b.1.0)));
        let ranked: Vec<_> = merged
            .into_iter()
            .map(|(_, (id, _, basis))| (id, json!(basis)))
            .collect();
        timings["fusion_and_page_seconds"] =
            json!((fusion_started.elapsed().as_secs_f64() - combined_literal_seconds).max(0.0));
        let grouping_started = Instant::now();
        let (ranked, work_groups) = if ranking.is_some() {
            self.group_external_works(ranked)?
        } else {
            (ranked, HashMap::new())
        };
        timings["work_grouping_seconds"] = json!(grouping_started.elapsed().as_secs_f64());
        Ok(cache::SemanticResult {
            occurrences: ranked
                .iter()
                .filter_map(|(id, _)| {
                    occurrences
                        .as_ref()
                        .and_then(|groups| groups.members.get(id))
                        .map(|members| (*id, members.clone()))
                })
                .collect(),
            ranked,
            work_groups,
            represented: count,
            indexed,
            candidate_scope: json!({"procedure":if ranking.is_some(){"provenance_pools_linked_units_work_groups_joint_ranking_v4"}else{"binary_sign_candidates_exact_cosine_rerank"},"candidate_limit_per_channel":selection.candidates,
                "ranking_profile":ranking_profile,
                "provenance_pools":ranking.as_ref().map(|profile|json!({"names":ranking::POOL_NAMES,"signature_candidates_per_pool":selection.candidates,"joint_ranked_items_per_pool":profile.candidates_per_pool,"grouping":"Exact internal same-work text/representation/qualification occurrences before candidate limits, complete source-bound semantic units, plus recorded theorem/fragment identity; no inferred equivalence"})),
                "fusion":if selection.matching=="combined"{"reciprocal_rank_60"}else{"none"},
                "external_pagination":if ranking.is_some(){"recorded_work_groups_with_all_mathematical_members"}else{"passages"},
                "exhaustion_meaning":"end of this declared candidate procedure, not absence of relevant mathematics"}),
            timings,
        })
    }

    pub(crate) fn search(
        &mut self,
        request: &Value,
        on_binding: Option<&mut dyn FnMut(Value) -> Result<()>>,
    ) -> Result<Value> {
        let started = Instant::now();
        let selection_started = Instant::now();
        let selection = Selection::new(self, request)?;
        let query = text(request, "query")?;
        let ranking = ranking::select(self, request, &selection)?;
        let ranking_profile = if matches!(selection.matching.as_str(), "description" | "combined") {
            Some(
                ranking
                    .as_ref()
                    .map(|p| p.id.as_str())
                    .unwrap_or(ranking::LEGACY)
                    .to_owned(),
            )
        } else {
            None
        };
        // Only Core's bounded, fresh first-page offer can be withdrawn
        // after its announcement. Continuations pin the ranking profile,
        // including when they resume at offset zero.
        let defer_unstarted = on_binding.is_some()
            && self.reader.is_some()
            && request["announce_selection"] == true
            && request["defer_unstarted"] == true
            && selection.offset == 0
            && request.get("ranking_profile").is_none()
            && request.get("query_vector").is_none();
        // These exact values also drive candidate selection and the terminal
        // reply. A concurrent writer can advance the index after this point.
        let announce = |recipe: Option<&str>| -> Result<()> {
            if let Some(send) = on_binding {
                send(json!({
                    "status":"search_bound", "index_id": self.index_id,
                    "snapshot":selection.snapshot, "recipe_id":recipe,
                    "ranking_profile":ranking_profile,
                }))?;
            }
            Ok(())
        };
        // Private operator diagnostics. These wall durations overlap only where
        // an explicitly named total includes its component phases. They exclude
        // request admission, Engine opening, JSON serialization and transport.
        let mut timings = json!({
            "selection_seconds":selection_started.elapsed().as_secs_f64(),
            "text_candidates_seconds":null,"literal_candidates_seconds":null,
            "recipe_resolution_seconds":null,"query_vector_preparation_seconds":null,
            "embedding":null,"semantic_candidates":null,"joint_ranking":null,"fusion_and_page_seconds":null
        });
        let mut recipe = None;
        let mut represented = None;
        let mut indexed_scope_count = None;
        let mut matched_scope_count = None;
        let mut page_occurrences = HashMap::new();
        let mut page_work_groups = HashMap::new();
        let (ranked, more, candidate_scope) = if selection.matching == "text" {
            let phase = Instant::now();
            let result = self.text_candidates(&selection, request, query, || announce(None))?;
            timings["text_candidates_seconds"] = json!(phase.elapsed().as_secs_f64());
            matched_scope_count = Some(result.matched);
            (result.ranked, result.more, result.scope)
        } else if selection.matching == "literal" {
            let phase = Instant::now();
            announce(None)?;
            let mut ids = self.literal_candidates(
                &selection,
                query,
                selection.limit.saturating_add(1),
                selection.offset,
                None,
            )?;
            let more = ids.len() > selection.limit;
            if more {
                ids.pop();
            }
            timings["literal_candidates_seconds"] = json!(phase.elapsed().as_secs_f64());
            (ids.into_iter().enumerate().map(|(rank,id)|(id,json!([{"channel":"literal","rank":selection.offset+rank+1,"meaning":"casefolded substring in identified text representation"}]))).collect::<Vec<_>>(),more,
             json!({"procedure":"complete_selected_literal_matches","short_query_index":"trigram for at least three folded characters; direct selected text for shorter literal"}))
        } else {
            let recipe_started = Instant::now();
            let selected_recipe = if let Some(value) = request.get("recipe_id") {
                value
                    .as_str()
                    .filter(|v| !v.is_empty())
                    .ok_or_else(|| {
                        Error::new("invalid_request", "recipe_id must be nonempty text")
                    })?
                    .to_owned()
            } else {
                self.embedding_identity
                    .as_ref()
                    .and_then(|identity| identity["recipe_id"].as_str())
                    .ok_or_else(|| {
                        Error::new(
                            "embedding_unavailable",
                            "No pinned local matching recipe is configured",
                        )
                    })?
                    .to_owned()
            };
            timings["recipe_resolution_seconds"] = json!(recipe_started.elapsed().as_secs_f64());
            let supplied_vector = request
                .get("query_vector")
                .map(|vector| {
                    let dimensions = vector
                        .as_array()
                        .filter(|a| !a.is_empty())
                        .ok_or_else(|| Error::new("invalid_vector", "Query vector is empty"))?
                        .len();
                    parse_vector(vector, dimensions)
                })
                .transpose()?;
            announce(Some(&selected_recipe))?;
            let build = |demand: &crate::reader_turns::ReaderDemand| {
                self.compute_semantic(
                    &selection,
                    query,
                    &selected_recipe,
                    supplied_vector.as_deref(),
                    ranking.as_ref(),
                    &ranking_profile,
                    demand,
                )
            };
            let (semantic, reused) = if ranking.is_some() {
                let vector_identity = supplied_vector.as_ref().map(|vector| {
                    let bytes = vector
                        .iter()
                        .flat_map(|value| value.to_le_bytes())
                        .collect::<Vec<_>>();
                    crate::sha256(&bytes)
                });
                let key = json!({"schema":"semantic-order-cache-v1",
                    "source_selection":cache::selection_key(self, &selection),
                    "scientific_binding":[request.get("mission_id"),request.get("project_id"),request.get("root_identity"),request.get("project_commit_cut")],
                    "snapshot":selection.snapshot,"query":query,"recipe_id":selected_recipe,
                    "dimensions":supplied_vector.as_ref().map(Vec::len).or_else(|| self.embedding_identity.as_ref().and_then(|v|v["dimensions"].as_u64()).map(|n|n as usize)),
                    "query_vector_sha256":vector_identity,"matching":selection.matching,
                    "candidate_limit":selection.candidates,"ranking_profile":ranking_profile});
                // Offset, page size and request identity do not change this
                // ordering. Current security/notices are never part of it.
                let reused = self.search_cache.semantic(
                    crate::sha256(key.to_string().as_bytes()),
                    self.reader.as_ref(),
                    defer_unstarted,
                    build,
                )?;
                let hit = reused.diagnostics["hit"] == true;
                timings["semantic_result_cache"] = reused.diagnostics;
                (reused.result, hit)
            } else {
                let demand = crate::reader_turns::ReaderDemand::default();
                demand.attach(self.reader.as_ref());
                (std::sync::Arc::new(build(&demand)?), false)
            };
            if !reused {
                for (key, value) in semantic
                    .timings
                    .as_object()
                    .expect("semantic timings object")
                {
                    timings[key] = value.clone();
                }
            }
            represented = Some(semantic.represented);
            indexed_scope_count = Some(semantic.indexed);
            recipe = Some(selected_recipe);
            let paging = Instant::now();
            let more = semantic.ranked.len() > selection.offset.saturating_add(selection.limit);
            let ranked = semantic
                .ranked
                .iter()
                .skip(selection.offset)
                .take(selection.limit)
                .cloned()
                .collect();
            page_occurrences = semantic.occurrences.clone();
            page_work_groups = semantic.work_groups.clone();
            timings["page_slice_seconds"] = json!(paging.elapsed().as_secs_f64());
            (ranked, more, semantic.candidate_scope.clone())
        };
        let delivery_started = Instant::now();
        let mut items = Vec::new();
        for (id, basis) in ranked {
            if let Some(members) = page_work_groups.get(&id) {
                if let Some(hit) = self.work_group_hit(members, selection.snapshot)? {
                    items.push(hit);
                }
                continue;
            }
            if let Some(members) = page_occurrences.get(&id) {
                if let Some(hit) = self.occurrence_hit(members, &basis, selection.snapshot)? {
                    items.push(hit);
                }
                continue;
            }
            // Availability is reread at delivery, separately from the index snapshot.
            match self.passage(id) {
                Ok(mut hit) => {
                    if !crate::source_fidelity::discovery_allowed(
                        &hit["known_notices"],
                        &hit["passage"],
                    )? {
                        continue;
                    }
                    hit["match_basis"] = basis;
                    hit["read"]["snapshot"] = json!(selection.snapshot);
                    hit["read"]["index_id"] = json!(self.index_id);
                    items.push(hit);
                }
                Err(e) if e.code == "source_unavailable" => {}
                Err(e) => return Err(e),
            }
        }
        timings["result_delivery_seconds"] = json!(delivery_started.elapsed().as_secs_f64());
        let coverage_started = Instant::now();
        let count = match indexed_scope_count {
            Some(count) => Some(count),
            None if selection.matching == "text" => None,
            None => Some(self.search_cache.sources(self, &selection)?.0.indexed),
        };
        let coverage = self.scoped_coverage(request, selection.snapshot)?;
        timings["coverage_seconds"] = json!(coverage_started.elapsed().as_secs_f64());
        let response_started = Instant::now();
        let mut response = json!({"snapshot":selection.snapshot,"recipe_id":recipe,"ranking_profile":ranking_profile,"items":items,
            "next_offset":if more{Some(selection.offset.saturating_add(selection.limit))}else{None},
            "candidate_scope":candidate_scope,"coverage":{"indexed_passages_in_selected_scope":count,"embedded_passages_in_selected_scope":represented,
                "matched_passages_in_selected_scope":matched_scope_count,
                "indexed_scope_count":if count.is_some(){"counted"}else{"not_counted_for_text_query"},
                "description_coverage":if represented.zip(count).is_some_and(|(n,c)|(n as i64)<c){"partial"}else if represented.is_some(){"all_indexed_passages"}else{"not_requested"},
                "declared_inputs":coverage,"does_not_establish_complete_acquisition_or_mathematical_coverage":true},
            "scope":{"mission_id":request.get("mission_id"),"project_id":request.get("project_id"),"project_commit_cut":request.get("project_commit_cut"),"revision_scope":request.get("revision_scope").unwrap_or(&json!("retained")),"matching":selection.matching}});
        timings["response_construction_seconds"] = json!(response_started.elapsed().as_secs_f64());
        timings["engine_search_seconds"] = json!(started.elapsed().as_secs_f64());
        response["timings"] = timings;
        Ok(response)
    }

    fn occurrence_hit(
        &self,
        members: &[i64],
        basis: &Value,
        snapshot: i64,
    ) -> Result<Option<Value>> {
        let mut visible = Vec::new();
        for id in members {
            let mut hit = match self.passage(*id) {
                Ok(hit) => hit,
                Err(error) if error.code == "source_unavailable" => continue,
                Err(error) => return Err(error),
            };
            if !crate::source_fidelity::discovery_allowed(&hit["known_notices"], &hit["passage"])? {
                continue;
            }
            hit["read"]["snapshot"] = json!(snapshot);
            hit["read"]["index_id"] = json!(self.index_id);
            // The shared numerical scores remain meaningful; source handles in
            // the original representative's basis must not leak through another
            // occurrence if that representative becomes restricted.
            let mut occurrence_basis = basis.clone();
            let local_representation = json!({"handle":hit["handle"],"representation":hit["passage"]["representation"],"location":hit["passage"]["location"],"qualifications":hit["passage"]["qualifications"]});
            let mut representations = vec![local_representation.clone()];
            let descriptor = &hit["passage"];
            if units::recognized(descriptor["extraction_recipe"].as_str())
                && let Some(unit) = descriptor["location"]["semantic_unit"].as_i64()
                && let Some(digest) = descriptor["location"]["semantic_unit_sha256"].as_str()
            {
                let rows = self.db.rows("SELECT passage_id,descriptor FROM passages WHERE record_id=? AND representation=? AND json_extract(descriptor,'$.extraction_recipe') IN ('core-authorized-semantic-units-v2','core-authorized-linked-semantic-units-v3') AND json_extract(descriptor,'$.location.semantic_unit')=? AND json_extract(descriptor,'$.location.semantic_unit_sha256')=? ORDER BY ordinal,id", &[text(&hit,"record_id")?.into(),text(descriptor,"representation")?.into(),unit.into(),digest.into()])?;
                representations = rows.into_iter().map(|row| {
                    let descriptor: Value = serde_json::from_str(row[1].text()?)?;
                    Ok(json!({"handle":format!("rd1:{}:{}",text(&hit,"record_id")?,row[0].text()?),"representation":descriptor["representation"],"location":descriptor["location"],"qualifications":descriptor["qualifications"]}))
                }).collect::<Result<Vec<_>>>()?;
            }
            if let Some(channels) = occurrence_basis.as_array_mut() {
                for channel in channels {
                    if let Some(fields) = channel.as_object_mut() {
                        for key in [
                            "retrieved_passages",
                            "representations",
                            "scored_representations",
                            "matched_passage",
                        ] {
                            fields.remove(key);
                        }
                    }
                    if channel["channel"] == "joint_ranking" {
                        channel["representations"] = json!(representations);
                        channel["scored_representations"] = json!([local_representation]);
                    }
                }
            }
            hit["match_basis"] = occurrence_basis;
            let digest = crate::sha256(text(&hit["passage"], "text")?.as_bytes());
            hit["passage"]["text_sha256"] = json!(digest);
            visible.push(hit);
        }
        let Some(mut result) = visible.first().cloned() else {
            return Ok(None);
        };
        let expected = result["passage"]["text_sha256"].clone();
        for occurrence in &mut visible {
            if occurrence["passage"]["text_sha256"] != expected {
                return Err(Error::new(
                    "index_corrupt",
                    "Exact occurrence group changed its text identity",
                ));
            }
            occurrence["passage"]
                .as_object_mut()
                .unwrap()
                .remove("text");
        }
        result["occurrence_group"] = json!({
            "kind":"same_work_exact_internal_text", "text_sha256":expected,
            "visible_occurrences":visible.len(),
            "meaning":"Repeated identical passage text with individually qualified source occurrences; not independent evidence or mathematical equivalence"
        });
        result["occurrences"] = json!(visible);
        Ok(Some(result))
    }
}
