use crate::embeddings::{decode, parse_vector, signature};
use crate::sqlite::Cell;
use crate::{Engine, Error, Result, fold, text};
use serde_json::{Value, json};
use std::collections::{BinaryHeap, HashMap};
use std::time::Instant;

pub(crate) mod cache;
mod ranking;
mod text;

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

struct Selection {
    predicate: String,
    args: Vec<Cell>,
    snapshot: i64,
    offset: usize,
    limit: usize,
    candidates: usize,
    matching: String,
    source_narrowed: bool,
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
        if scope == "current" {
            predicate.push_str(" AND s.generation=(SELECT MAX(s2.generation) FROM sources s2 WHERE s2.source_id=s.source_id AND s2.generation<=? AND (s2.corpus='external' OR s2.source_commit<=?))");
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
            predicate,
            args,
            snapshot,
            offset: number("offset", 0, true)?,
            limit: number("limit", 25, false)?,
            candidates: number("candidate_limit", 4096, false)?,
            matching,
            source_narrowed: request.get("source_ids").is_some(),
        })
    }
}

impl Engine {
    pub(crate) fn prewarm_signature_cache(&self, recipe: &str, dimensions: usize) -> Result<Value> {
        let high_water = cache::SearchCache::high_water(self)?;
        let (corpus, hit) = self
            .search_cache
            .signatures(self, recipe, dimensions, high_water)?;
        Ok(
            json!({"state":"ready","reused":hit,"payload_bytes":corpus.payload_bytes,
            "represented_passages":corpus.rows.len(),"recipe_id":recipe,"dimensions":dimensions,
            "meaning":"Physical recipe cache; query-specific visibility and coverage still apply"}),
        )
    }
    fn literal_candidates(
        &self,
        selection: &Selection,
        query: &str,
        limit: usize,
        offset: usize,
    ) -> Result<Vec<i64>> {
        let query = fold(query);
        let mut args = selection.args.clone();
        let indexed = query.chars().count() >= 3;
        let mut sql = if indexed {
            format!(
                "SELECT p.id FROM passages p JOIN sources s ON s.record_id=p.record_id JOIN literal_index ON literal_index.rowid=p.id WHERE {} AND literal_index MATCH ? AND instr(p.folded,?)>0",
                selection.predicate
            )
        } else {
            format!(
                "SELECT p.id FROM passages p JOIN sources s ON s.record_id=p.record_id WHERE {} AND instr(p.folded,?)>0",
                selection.predicate
            )
        };
        if indexed {
            args.push(format!("\"{}\"", query.replace('"', "\"\"")).into());
        }
        args.push(query.into());
        sql.push_str(" ORDER BY p.id LIMIT ? OFFSET ?");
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
    ) -> Result<(Vec<(i64, f64)>, usize, i64, Value)> {
        let started = Instant::now();
        let signature = signature(vector);
        let source_started = Instant::now();
        let (selected_sources, source_selection_cache_hit) =
            self.search_cache.sources(self, selection)?;
        let indexed = selected_sources.indexed;
        let source_eligibility_seconds = source_started.elapsed().as_secs_f64();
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
        let cache_started = Instant::now();
        let corpus = if point_probe {
            None
        } else {
            let (corpus, hit) =
                self.search_cache
                    .signatures(self, recipe, vector.len(), high_water)?;
            signature_cache_hit = hit;
            signature_cache_payload_bytes = corpus.payload_bytes;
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
        let mut consider = |id: i64,
                            pool: usize,
                            dimensions: i64,
                            bits: &[u8],
                            digest: &dyn Fn() -> Result<String>|
         -> Result<()> {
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
            let distance = hamming(bits, &signature);
            represented += 1;
            pool_represented[pool] += 1;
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
            for record in &selected_sources.records {
                let mut statement = self.db.prepare("SELECT p.id,v.signature,v.text_sha256,v.dimensions FROM passages p CROSS JOIN vectors v ON v.text_sha256=p.text_sha256 WHERE p.record_id=? AND v.recipe_id=? AND v.generation<=?", &[record.clone().into(),recipe.into(),selection.snapshot.into()])?;
                while let Some(row) = statement.next()? {
                    scanned_rows += 1;
                    consider(
                        row[0].integer()?,
                        selected_sources.pools[record],
                        row[3].integer()?,
                        row[1].blob()?,
                        &|| Ok(row[2].text()?.to_owned()),
                    )?;
                }
            }
        } else {
            let corpus = corpus.as_ref().unwrap();
            let membership: Vec<bool> = corpus
                .sources
                .iter()
                .map(|record| selected_sources.records.contains(record))
                .collect();
            for row in &corpus.rows {
                if row.generation > selection.snapshot {
                    continue;
                }
                scanned_rows += 1;
                if membership[row.source] {
                    consider(
                        row.id,
                        selected_sources.pools[&corpus.sources[row.source]],
                        row.dimensions,
                        &corpus.signatures[row.offset..row.offset + row.length],
                        &|| Ok(crate::hex_digest(&row.digest)),
                    )?;
                }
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
        let mut cache: HashMap<String, Vec<f32>> = HashMap::new();
        let mut exact_vector_fetch_decode_seconds = 0.0;
        let mut exact_cosine_scoring_seconds = 0.0;
        for (_, id, digest) in heaps.into_iter().flatten() {
            if !cache.contains_key(&digest) {
                let fetch_started = Instant::now();
                let rows=self.db.rows("SELECT vector FROM vectors WHERE recipe_id=? AND text_sha256=? AND generation<=?",&[recipe.into(),digest.clone().into(),selection.snapshot.into()])?;
                let bytes = rows
                    .first()
                    .and_then(|r| r.first())
                    .ok_or_else(|| Error::new("index_corrupt", "Selected vector disappeared"))?
                    .blob()?;
                cache.insert(digest.clone(), decode(bytes)?);
                exact_vector_fetch_decode_seconds += fetch_started.elapsed().as_secs_f64();
            }
            let scoring_started = Instant::now();
            let stored = &cache[&digest];
            let score = stored
                .iter()
                .zip(vector)
                .map(|(a, b)| *a as f64 * *b as f64)
                .sum::<f64>();
            reranked.push((id, score));
            exact_cosine_scoring_seconds += scoring_started.elapsed().as_secs_f64();
        }
        let order_started = Instant::now();
        reranked.sort_by(|a, b| b.1.total_cmp(&a.1).then(a.0.cmp(&b.0)));
        let exact_order_seconds = order_started.elapsed().as_secs_f64();
        let timings = json!({
            "source_eligibility_and_passage_count_seconds":source_eligibility_seconds,
            "scan_strategy_estimate_seconds":strategy_estimate_seconds,
            "signature_cache_preparation_seconds":signature_cache_preparation_seconds,
            "signature_cache_hit":signature_cache_hit,
            "source_selection_cache_hit":source_selection_cache_hit,
            "signature_cache_payload_bytes":signature_cache_payload_bytes,
            "signature_scan_and_selection_seconds":signature_scan_and_selection_seconds,
            "exact_vector_fetch_decode_seconds":exact_vector_fetch_decode_seconds,
            "exact_cosine_scoring_seconds":exact_cosine_scoring_seconds,
            "exact_order_seconds":exact_order_seconds,
            "semantic_candidates_seconds":started.elapsed().as_secs_f64(),
            "strategy":if point_probe{"selected_source_point_probe"}else{"packed_signature_scan"},
            "selected_source_records":selected_sources.records.len(),
            "scanned_rows":scanned_rows,
            "represented_passages":represented,
            "reranked_passages":reranked.len(),
            "fetched_unique_vectors":cache.len()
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
    ) -> Result<cache::SemanticResult> {
        let mut timings = json!({"embedding":null,"semantic_candidates":null,"joint_ranking":null,
            "literal_candidates_seconds":null,"query_vector_preparation_seconds":null,"fusion_and_page_seconds":null});
        let vector_started = Instant::now();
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
        timings["query_vector_preparation_seconds"] = json!(vector_started.elapsed().as_secs_f64());
        let (semantic, count, indexed, semantic_timings) = self.description_candidates(
            &selection,
            &selected_recipe,
            &query_vector,
            ranking.is_some(),
        )?;
        timings["semantic_candidates"] = semantic_timings;
        let ranked_semantic = if let Some(profile) = ranking {
            let ranked = self.joint_rank(&selection, profile, query, &semantic)?;
            timings["joint_ranking"] = ranked.diagnostics;
            ranked.items
        } else {
            semantic.iter().enumerate().map(|(rank,(id,score))|(*id,*score,vec![json!({"channel":"description","rank":rank+1,"cosine_similarity":score,"meaning":"candidate mathematical relevance, not equivalence or applicability"})])).collect()
        };
        let fusion_started = Instant::now();
        let mut combined_literal_seconds = 0.0;
        let mut merged: HashMap<i64, (f64, Vec<Value>)> = HashMap::new();
        for (rank, (id, score, basis)) in ranked_semantic.into_iter().enumerate() {
            merged.insert(
                id,
                (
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
            let literal = self.literal_candidates(&selection, query, selection.candidates, 0)?;
            combined_literal_seconds = literal_started.elapsed().as_secs_f64();
            timings["literal_candidates_seconds"] = json!(combined_literal_seconds);
            for (rank, id) in literal.iter().enumerate() {
                let entry = merged.entry(*id).or_insert((0.0, Vec::new()));
                entry.0 += 1.0 / (60.0 + (rank + 1) as f64);
                entry.1.push(json!({"channel":"literal","rank":rank+1,"meaning":"casefolded substring in identified text representation"}));
            }
        }
        let mut merged: Vec<_> = merged.into_iter().collect();
        merged.sort_by(|a, b| b.1.0.total_cmp(&a.1.0).then(a.0.cmp(&b.0)));
        let ranked = merged
            .into_iter()
            .map(|(id, (_, basis))| (id, json!(basis)))
            .collect();
        timings["fusion_and_page_seconds"] =
            json!((fusion_started.elapsed().as_secs_f64() - combined_literal_seconds).max(0.0));
        Ok(cache::SemanticResult {
            ranked,
            represented: count,
            indexed,
            candidate_scope: json!({"procedure":if ranking.is_some(){"provenance_pools_exact_cosine_joint_ranking_v1"}else{"binary_sign_candidates_exact_cosine_rerank"},"candidate_limit_per_channel":selection.candidates,
                "ranking_profile":ranking_profile,
                "provenance_pools":ranking.as_ref().map(|profile|json!({"names":ranking::POOL_NAMES,"signature_candidates_per_pool":selection.candidates,"joint_ranked_items_per_pool":profile.candidates_per_pool,"grouping":"Exact same source revision and recorded theorem/fragment identity; no inferred equivalence"})),
                "fusion":if selection.matching=="combined"{"reciprocal_rank_60"}else{"none"},
                "exhaustion_meaning":"end of this declared candidate procedure, not absence of relevant mathematics"}),
            timings,
        })
    }

    pub(crate) fn search(&mut self, request: &Value) -> Result<Value> {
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
        let (ranked, more, candidate_scope) = if selection.matching == "text" {
            let phase = Instant::now();
            let result = self.text_candidates(&selection, request, query)?;
            timings["text_candidates_seconds"] = json!(phase.elapsed().as_secs_f64());
            matched_scope_count = Some(result.matched);
            (result.ranked, result.more, result.scope)
        } else if selection.matching == "literal" {
            let phase = Instant::now();
            let mut ids = self.literal_candidates(
                &selection,
                query,
                selection.limit.saturating_add(1),
                selection.offset,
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
            let build = || {
                self.compute_semantic(
                    &selection,
                    query,
                    &selected_recipe,
                    supplied_vector.as_deref(),
                    ranking.as_ref(),
                    &ranking_profile,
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
                let reused = self
                    .search_cache
                    .semantic(crate::sha256(key.to_string().as_bytes()), build)?;
                let hit = reused.diagnostics["hit"] == true;
                timings["semantic_result_cache"] = reused.diagnostics;
                (reused.result, hit)
            } else {
                (std::sync::Arc::new(build()?), false)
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
            timings["page_slice_seconds"] = json!(paging.elapsed().as_secs_f64());
            (ranked, more, semantic.candidate_scope.clone())
        };
        let delivery_started = Instant::now();
        let mut items = Vec::new();
        for (id, basis) in ranked {
            // Availability is reread at delivery, separately from the index snapshot.
            match self.passage(id) {
                Ok(mut hit) => {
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
            None => Some(self.db.scalar(&format!("SELECT COUNT(*) FROM passages p JOIN sources s ON s.record_id=p.record_id WHERE {}",selection.predicate),&selection.args)?),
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
}
