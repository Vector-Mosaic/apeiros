use crate::embeddings::{decode, parse_vector, signature};
use crate::sqlite::Cell;
use crate::{Engine, Error, Result, fold, text};
use serde_json::{Value, json};
use std::collections::{BinaryHeap, HashMap, HashSet};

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
        })
    }
}

impl Engine {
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
    ) -> Result<(Vec<(i64, f64)>, usize, i64)> {
        let signature = signature(vector);
        // Source eligibility is a source-level fact. Repeating the same current
        // membership/history/security joins for every passage caused millions
        // of random SQLite page reads on the measured corpus. This compact
        // request-local set keeps the exact original predicate and snapshot.
        let source_sql = format!(
            "SELECT s.record_id,(SELECT COUNT(*) FROM passages p WHERE p.record_id=s.record_id) FROM sources s WHERE {}",
            selection.predicate
        );
        let mut source_rows = self.db.prepare(&source_sql, &selection.args)?;
        let mut selected_sources = HashSet::new();
        let mut indexed = 0i64;
        while let Some(row) = source_rows.next()? {
            selected_sources.insert(row[0].text()?.to_owned());
            indexed += row[1].integer()?;
        }
        drop(source_rows);
        // The compact primary key supplies a read-volume estimate without
        // traversing float payloads. This chooses an execution strategy, never
        // a result/resource cap: both paths visit every eligible represented
        // passage and apply the same deterministic candidate heap.
        let vector_count = self.db.scalar(
            "SELECT COUNT(*) FROM vectors INDEXED BY sqlite_autoindex_vectors_1 WHERE recipe_id=?",
            &[recipe.into()],
        )?;
        let point_probe = indexed as u128 * vector.len() as u128 * 4
            <= vector_count as u128 * signature.len() as u128;
        // Heap comparison includes the unique passage id, and final ordering
        // also breaks ties by id. A whole-corpus SQL sort cannot change the
        // chosen candidates; it only materializes/copies every signature.
        let mut heap: BinaryHeap<(u32, i64, String)> = BinaryHeap::new();
        let mut represented = 0;
        let mut consider = |row: &[Cell]| -> Result<()> {
            if row[3].integer()? != vector.len() as i64 {
                return Err(Error::new(
                    "embedding_recipe_mismatch",
                    "Stored dimensions differ within the selected recipe",
                ));
            }
            let bits = row[1].blob()?;
            if bits.len() != signature.len() {
                return Err(Error::new(
                    "index_corrupt",
                    "Stored vector signature dimensions differ",
                ));
            }
            let distance = hamming(bits, &signature);
            represented += 1;
            let candidate = (distance, row[0].integer()?, row[2].text()?.to_owned());
            if heap.len() < selection.candidates {
                heap.push(candidate);
            } else if heap.peek().is_some_and(|worst| &candidate < worst) {
                heap.pop();
                heap.push(candidate);
            }
            Ok(())
        };
        if point_probe {
            for record in &selected_sources {
                let mut statement = self.db.prepare("SELECT p.id,v.signature,v.text_sha256,v.dimensions FROM passages p CROSS JOIN vectors v ON v.text_sha256=p.text_sha256 WHERE p.record_id=? AND v.recipe_id=? AND v.generation<=?", &[record.clone().into(),recipe.into(),selection.snapshot.into()])?;
                while let Some(row) = statement.next()? {
                    consider(&row)?;
                }
            }
        } else {
            let mut statement = self.db.prepare("SELECT p.id,v.signature,v.text_sha256,v.dimensions,p.record_id FROM vectors v CROSS JOIN passages p ON p.text_sha256=v.text_sha256 WHERE v.recipe_id=? AND v.generation<=?", &[recipe.into(),selection.snapshot.into()])?;
            while let Some(row) = statement.next()? {
                if selected_sources.contains(row[4].text()?) {
                    consider(&row)?;
                }
            }
        }
        if represented == 0 {
            return Err(Error::new(
                "semantic_index_unavailable",
                "No vectors for the selected exact recipe and source scope are available at this generation",
            ));
        }
        let mut reranked = Vec::with_capacity(heap.len());
        let mut cache: HashMap<String, Vec<f32>> = HashMap::new();
        for (_, id, digest) in heap {
            if !cache.contains_key(&digest) {
                let rows=self.db.rows("SELECT vector FROM vectors WHERE recipe_id=? AND text_sha256=? AND generation<=?",&[recipe.into(),digest.clone().into(),selection.snapshot.into()])?;
                let bytes = rows
                    .first()
                    .and_then(|r| r.first())
                    .ok_or_else(|| Error::new("index_corrupt", "Selected vector disappeared"))?
                    .blob()?;
                cache.insert(digest.clone(), decode(bytes)?);
            }
            let stored = &cache[&digest];
            let score = stored
                .iter()
                .zip(vector)
                .map(|(a, b)| *a as f64 * *b as f64)
                .sum::<f64>();
            reranked.push((id, score));
        }
        reranked.sort_by(|a, b| b.1.total_cmp(&a.1).then(a.0.cmp(&b.0)));
        Ok((reranked, represented, indexed))
    }
    pub(crate) fn search(&mut self, request: &Value) -> Result<Value> {
        let selection = Selection::new(self, request)?;
        let query = text(request, "query")?;
        let mut recipe = None;
        let mut represented = None;
        let mut indexed_scope_count = None;
        let mut matched_scope_count = None;
        let (ranked, more, candidate_scope) = if selection.matching == "text" {
            let result = self.text_candidates(&selection, request, query)?;
            matched_scope_count = Some(result.matched);
            (result.ranked, result.more, result.scope)
        } else if selection.matching == "literal" {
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
            (ids.into_iter().enumerate().map(|(rank,id)|(id,json!([{"channel":"literal","rank":selection.offset+rank+1,"meaning":"casefolded substring in identified text representation"}]))).collect::<Vec<_>>(),more,
             json!({"procedure":"complete_selected_literal_matches","short_query_index":"trigram for at least three folded characters; direct selected text for shorter literal"}))
        } else {
            let selected_recipe = if let Some(value) = request.get("recipe_id") {
                value
                    .as_str()
                    .filter(|v| !v.is_empty())
                    .ok_or_else(|| {
                        Error::new("invalid_request", "recipe_id must be nonempty text")
                    })?
                    .to_owned()
            } else {
                self.embeddings
                    .as_ref()
                    .ok_or_else(|| {
                        Error::new(
                            "embedding_unavailable",
                            "No pinned local matching recipe is configured",
                        )
                    })?
                    .lock()
                    .map_err(|_| {
                        Error::new(
                            "embedding_unavailable",
                            "Local embedding owner is unavailable",
                        )
                    })?
                    .recipe_id()
                    .to_owned()
            };
            let query_vector = if let Some(vector) = request.get("query_vector") {
                let dimensions = vector
                    .as_array()
                    .filter(|a| !a.is_empty())
                    .ok_or_else(|| Error::new("invalid_vector", "Query vector is empty"))?
                    .len();
                parse_vector(vector, dimensions)?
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
                let mut runtime = process.lock().map_err(|_| {
                    Error::new(
                        "embedding_unavailable",
                        "Local embedding owner is unavailable",
                    )
                })?;
                if runtime.recipe_id() != selected_recipe {
                    return Err(Error::new(
                        "embedding_recipe_mismatch",
                        "Requested query recipe differs from configured runtime",
                    ));
                }
                runtime.embed("query", &[query.to_owned()])?.remove(0)
            };
            let (semantic, count, indexed) =
                self.description_candidates(&selection, &selected_recipe, &query_vector)?;
            represented = Some(count);
            indexed_scope_count = Some(indexed);
            recipe = Some(selected_recipe);
            let mut merged: HashMap<i64, (f64, Vec<Value>)> = HashMap::new();
            for (rank, (id, score)) in semantic.iter().enumerate() {
                merged.insert(*id,(if selection.matching=="description"{*score}else{1.0/(60.0+(rank+1) as f64)},vec![json!({"channel":"description","rank":rank+1,"cosine_similarity":score,"meaning":"candidate mathematical relevance, not equivalence or applicability"})]));
            }
            if selection.matching == "combined" {
                for (rank, id) in self
                    .literal_candidates(&selection, query, selection.candidates, 0)?
                    .iter()
                    .enumerate()
                {
                    let entry = merged.entry(*id).or_insert((0.0, Vec::new()));
                    entry.0 += 1.0 / (60.0 + (rank + 1) as f64);
                    entry.1.push(json!({"channel":"literal","rank":rank+1,"meaning":"casefolded substring in identified text representation"}));
                }
            }
            let mut merged: Vec<_> = merged.into_iter().collect();
            merged.sort_by(|a, b| b.1.0.total_cmp(&a.1.0).then(a.0.cmp(&b.0)));
            let more = merged.len() > selection.offset.saturating_add(selection.limit);
            let ranked = merged
                .into_iter()
                .skip(selection.offset)
                .take(selection.limit)
                .map(|(id, (_, basis))| (id, json!(basis)))
                .collect();
            (
                ranked,
                more,
                json!({"procedure":"binary_sign_candidates_exact_cosine_rerank","candidate_limit_per_channel":selection.candidates,
                "fusion":if selection.matching=="combined"{"reciprocal_rank_60"}else{"none"},
                "exhaustion_meaning":"end of this declared candidate procedure, not absence of relevant mathematics"}),
            )
        };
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
        let count = match indexed_scope_count {
            Some(count) => Some(count),
            None if selection.matching == "text" => None,
            None => Some(self.db.scalar(&format!("SELECT COUNT(*) FROM passages p JOIN sources s ON s.record_id=p.record_id WHERE {}",selection.predicate),&selection.args)?),
        };
        let coverage = self.scoped_coverage(request, selection.snapshot)?;
        Ok(
            json!({"snapshot":selection.snapshot,"recipe_id":recipe,"items":items,
            "next_offset":if more{Some(selection.offset.saturating_add(selection.limit))}else{None},
            "candidate_scope":candidate_scope,"coverage":{"indexed_passages_in_selected_scope":count,"embedded_passages_in_selected_scope":represented,
                "matched_passages_in_selected_scope":matched_scope_count,
                "indexed_scope_count":if count.is_some(){"counted"}else{"not_counted_for_text_query"},
                "description_coverage":if represented.zip(count).is_some_and(|(n,c)|(n as i64)<c){"partial"}else if represented.is_some(){"all_indexed_passages"}else{"not_requested"},
                "declared_inputs":coverage,"does_not_establish_complete_acquisition_or_mathematical_coverage":true},
            "scope":{"mission_id":request.get("mission_id"),"project_id":request.get("project_id"),"project_commit_cut":request.get("project_commit_cut"),"revision_scope":request.get("revision_scope").unwrap_or(&json!("retained")),"matching":selection.matching}}),
        )
    }
}
