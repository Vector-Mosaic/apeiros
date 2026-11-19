//! Finite, explicitly selected extraction populations. Every batch is
//! atomic and restartable; retained scientific records and exact reads are unchanged.
use crate::sqlite::Cell;
use crate::{Engine, Error, Result, source_available, text};
use serde_json::{Value, json};
use std::sync::atomic::Ordering;
use std::time::Instant;

mod mission;
pub use mission::{MissionCut, MissionRoot};

pub const MISSION_SCOPE: &str = "internal_mission_retained";
pub const EXTERNAL_SCOPE: &str = "external_latest_representations";
pub const INTERNAL_SCOPE: &str = "internal_latest_complete_representations";

fn coverage_meaning(scope: &str) -> Result<&'static str> {
    match scope {
        EXTERNAL_SCOPE => Ok(
            "Latest extraction of each exact external original/version at the selected generation; not all retained extractions or any internal corpus. Existing vectors are reused only for identical text and recipe.",
        ),
        INTERNAL_SCOPE => Ok(
            "All admitted complete internal v2/v3 source projections at the selected index generation, using the latest usable extraction of each immutable scientific source revision. Distinct retained scientific revisions remain selected; this is not current-head-only coverage or per-caller read authorization. External and older derived extraction texts are excluded. Existing vectors are reused only for identical text and recipe.",
        ),
        MISSION_SCOPE => Ok(
            "Missing distinct recipe vectors for eligible retained passages of the selected scientific Mission, root and cut at its completed feed declaration. Raw captures and usable semantic revisions are included. Previously represented text requires no work row. Source custody and passage notices remain live.",
        ),
        _ => Err(Error::new(
            "invalid_request",
            "Unsupported population scope; internal and external selection must be explicit",
        )),
    }
}
fn positive(request: &Value, key: &str) -> Result<i64> {
    request[key]
        .as_i64()
        .filter(|n| *n > 0)
        .ok_or_else(|| Error::new("invalid_request", &format!("Positive {key} is required")))
}
impl Engine {
    fn population_row(&self, id: &str) -> Result<Vec<Cell>> {
        self.db.rows("SELECT recipe_id,dimensions,snapshot,scope,upper_passage_id,cursor,phase,eligible_passages,target_texts,completed_texts,target_bytes,completed_bytes FROM embedding_populations WHERE population_id=?", &[id.into()])?.into_iter().next().ok_or_else(||Error::new("population_not_found","Exact embedding population is absent"))
    }
    pub(crate) fn population_status(&self, request: &Value) -> Result<Value> {
        self.snapshot(request)?;
        let id = text(request, "population_id")?;
        let r = self.population_row(id)?;
        let meaning = coverage_meaning(r[3].text()?)?;
        let next=self.db.rows("SELECT text_bytes FROM embedding_population_items WHERE population_id=? AND done=0 ORDER BY text_bytes,text_sha256 LIMIT 1", &[id.into()])?;
        let mut status = json!({"population_id":id,"recipe_id":r[0].text()?,"dimensions":r[1].integer()?,"snapshot":r[2].integer()?,"scope":r[3].text()?,"total_scan_passages":r[4].integer()?,"scanned_passages":r[5].integer()?,"scan_unit":"stable passage-ID positions; retained originals are never removed", "phase":r[6].text()?,"eligible_passages":r[7].integer()?,"target_texts":r[8].integer()?,"completed_texts":r[9].integer()?,"remaining_texts":r[8].integer()?-r[9].integer()?,"target_bytes":r[10].integer()?,"completed_bytes":r[11].integer()?,"next_text_bytes":next.first().map(|r|r[0].integer()).transpose()?,"coverage_meaning":meaning});
        if r[3].text()? == MISSION_SCOPE {
            self.check_mission_request(request, id, &r)?
                .fields(&mut status);
            status["scan_unit"] = json!(
                "Stable passage-ID positions. The source-indexed scan selects only missing, eligible passages within this Mission's frozen root and cut."
            );
            status["withdrawn_texts"] = json!(self.db.scalar(
                "SELECT withdrawn_texts FROM embedding_mission_populations WHERE population_id=?",
                &[id.into()]
            )?);
        }
        Ok(status)
    }
    pub(crate) fn population_prepare(&self, request: &Value) -> Result<Value> {
        let id = text(request, "population_id")?;
        let recipe = text(request, "recipe_id")?;
        let dims = positive(request, "dimensions")?;
        let snapshot = self.snapshot(request)?;
        let scope = text(request, "scope")?;
        coverage_meaning(scope)?;
        let corpus = if scope == EXTERNAL_SCOPE {
            "external"
        } else {
            "internal"
        };
        let batch = positive(request, "scan_batch_size")?;
        if crate::STOP_REQUESTED.load(Ordering::Relaxed) {
            return Err(Error::new(
                "interrupted",
                "Population preparation stopped at its durable cursor",
            ));
        }
        self.db.exec("BEGIN IMMEDIATE")?;
        let result = (|| {
            let existing = self.db.rows(
                "SELECT dimensions FROM embedding_recipes WHERE recipe_id=?",
                &[recipe.into()],
            )?;
            if existing
                .first()
                .is_some_and(|r| r[0].integer().ok() != Some(dims))
            {
                return Err(Error::new(
                    "embedding_recipe_mismatch",
                    "Recipe dimensions differ",
                ));
            }
            // Unlike legacy all-retained embed_pending, explicit population creation
            // enrolls no implicit queue. Enumeration below is bounded and durable.
            self.db.run(
                "INSERT OR IGNORE INTO embedding_recipes VALUES(?,?,?)",
                &[recipe.into(), dims.into(), self.generation()?.into()],
            )?;
            let upper = self
                .db
                .scalar("SELECT COALESCE(MAX(id),0) FROM passages", &[])?;
            self.db.run("INSERT OR IGNORE INTO embedding_populations(population_id,recipe_id,dimensions,snapshot,scope,upper_passage_id) VALUES(?,?,?,?,?,?)", &[id.into(),recipe.into(),dims.into(),snapshot.into(),scope.into(),upper.into()])?;
            let p = self.population_row(id)?;
            if p[0].text()? != recipe
                || p[1].integer()? != dims
                || p[2].integer()? != snapshot
                || p[3].text()? != scope
            {
                return Err(Error::new(
                    "population_binding_mismatch",
                    "Population identity is already bound to another recipe, cut or scope",
                ));
            }
            if scope == MISSION_SCOPE {
                self.bind_mission_population(id, &MissionCut::from_request(request)?, snapshot)?;
                self.check_mission_request(request, id, &p)?;
            }
            if p[6].text()? != "preparing" {
                self.db.exec("COMMIT")?;
                return self.population_status(request);
            }
            let cursor = p[5].integer()?;
            let upper = p[4].integer()?;
            // Source IDs include manifestation/version identity. Original byte changes
            // remain separate; a dataset's table-origin digest is not a publication.
            // Filter before reading text lengths: an internal repair must not
            // traverse all external bodies just to discard them in Rust.
            // The durable cursor remains a stable passage-ID position, with
            // gaps from the excluded corpus explicitly covered by that meaning.
            let rows = if scope == MISSION_SCOPE {
                self.prepare_mission_rows(request, cursor, upper, batch, recipe)?
            } else {
                self.db.rows("SELECT p.id,p.text_sha256,length(CAST(p.text AS BLOB)),s.source_id,s.corpus,s.generation,s.record_id FROM passages p JOIN sources s ON s.record_id=p.record_id WHERE p.id>? AND p.id<=? AND s.corpus=? ORDER BY p.id LIMIT ?", &[cursor.into(),upper.into(),corpus.into(),batch.into()])?
            };
            let mut last = cursor;
            let mut eligible = 0i64;
            let mut targets = 0i64;
            let mut completed = 0i64;
            let mut bytes = 0i64;
            let mut done_bytes = 0i64;
            let mut selected = std::collections::HashMap::<String, bool>::new();
            for row in &rows {
                last = row[0].integer()?;
                if scope != MISSION_SCOPE {
                    if row[4].text()? != corpus || row[5].integer()? > snapshot {
                        continue;
                    }
                    let source_id = row[3].text()?;
                    let key = format!("{}:{}", source_id, row[5].integer()?);
                    let keep = if let Some(keep) = selected.get(&key) {
                        *keep
                    } else {
                        let manifest = self.db.rows(
                            "SELECT manifest FROM sources WHERE record_id=?",
                            &[row[6].text()?.into()],
                        )?;
                        let m: Value = serde_json::from_str(manifest[0][0].text()?)?;
                        let keep = if scope == INTERNAL_SCOPE {
                            let extraction = &m["metadata"]["discovery_extraction"];
                            if !matches!(
                                extraction["recipe"].as_str(),
                                Some(
                                    "core-authorized-semantic-units-v2"
                                        | "core-authorized-linked-semantic-units-v3"
                                )
                            ) || extraction["complete"] != true
                                || !m["availability"].as_str().is_some_and(source_available)
                            {
                                false
                            } else {
                                let original = text(&m["original"], "sha256")?;
                                if extraction["source_projection_sha256"].as_str() != Some(original)
                                {
                                    return Err(Error::new(
                                        "population_source_identity",
                                        "Complete internal extraction does not bind its exact source projection",
                                    ));
                                }
                                // Share search's exact same-source transition rule:
                                // a new extraction never discards a scientific revision.
                                let sql = format!(
                                    "SELECT COUNT(*) FROM sources s WHERE s.record_id=? AND {}",
                                    crate::search::LATEST_INTERNAL_EXTRACTION
                                );
                                self.db
                                    .scalar(&sql, &[row[6].text()?.into(), snapshot.into()])?
                                    == 1
                            }
                        } else {
                            let kind = m["original"]["kind"].as_str().ok_or_else(|| {
                                Error::new(
                                    "population_source_identity",
                                    "External source requires an explicit original kind",
                                )
                            })?;
                            if !matches!(kind, "dataset" | "acquired_publication") {
                                return Err(Error::new(
                                    "population_source_identity",
                                    "Population requires an exact acquired-publication or versioned-dataset original identity",
                                ));
                            }
                            let identity = if kind == "dataset" {
                                text(&m["original"], "dataset_revision")?
                            } else {
                                text(&m["original"], "sha256")?
                            };
                            let path = if kind == "dataset" {
                                "$.original.dataset_revision"
                            } else {
                                "$.original.sha256"
                            };
                            let latest=self.db.scalar("SELECT COALESCE(MAX(generation),-1) FROM sources WHERE source_id=? AND corpus='external' AND generation<=? AND json_extract(manifest,?)=? AND COALESCE(json_extract(manifest,'$.version'),'')=?", &[source_id.into(),snapshot.into(),path.into(),identity.into(),m["version"].as_str().unwrap_or("").into()])?;
                            latest == row[5].integer()?
                        };
                        if keep && !source_available(&self.state(source_id)?.0) {
                            return Err(Error::new(
                                "source_unavailable",
                                "Selected population source is currently unavailable",
                            )
                            .with_details(json!({"source_id":source_id})));
                        }
                        selected.insert(key, keep);
                        keep
                    };
                    if !keep {
                        continue;
                    }
                }
                eligible += 1;
                let digest = row[1].text()?;
                let n = row[2].integer()?;
                let done = self.db.scalar(
                    "SELECT COUNT(*) FROM vectors WHERE recipe_id=? AND text_sha256=?",
                    &[recipe.into(), digest.into()],
                )?;
                self.db.run(
                    "INSERT OR IGNORE INTO embedding_population_items VALUES(?,?,?,?,?)",
                    &[id.into(), digest.into(), last.into(), n.into(), done.into()],
                )?;
                if self.db.scalar("SELECT changes()", &[])? == 1 {
                    targets += 1;
                    bytes += n;
                    completed += done;
                    done_bytes += n * done;
                }
            }
            if rows.len() < batch as usize {
                last = upper;
            }
            let phase = if last >= upper {
                if p[8].integer()? + targets == p[9].integer()? + completed {
                    "complete"
                } else {
                    "embedding"
                }
            } else {
                "preparing"
            };
            self.db.run("UPDATE embedding_populations SET cursor=?,phase=?,eligible_passages=eligible_passages+?,target_texts=target_texts+?,completed_texts=completed_texts+?,target_bytes=target_bytes+?,completed_bytes=completed_bytes+? WHERE population_id=?", &[last.into(),phase.into(),eligible.into(),targets.into(),completed.into(),bytes.into(),done_bytes.into(),id.into()])?;
            self.db.exec("COMMIT")?;
            self.population_status(request)
        })();
        if result.is_err() {
            let _ = self.db.exec("ROLLBACK");
        }
        result
    }
    pub(crate) fn population_embed(&self, request: &Value) -> Result<Value> {
        let selection_started = Instant::now();
        self.snapshot(request)?;
        let id = text(request, "population_id")?;
        let batch = positive(request, "batch_size")?;
        let pop = self.population_row(id)?;
        let mission = pop[3].text()? == MISSION_SCOPE;
        if mission {
            self.check_mission_request(request, id, &pop)?;
        }
        if pop[6].text()? == "preparing" {
            return Err(Error::new(
                "population_not_prepared",
                "Complete bounded enumeration before inference",
            ));
        }
        let recipe = pop[0].text()?;
        let dims = pop[1].integer()?;
        let rows=self.db.rows("SELECT i.text_sha256,p.text,i.text_bytes,s.source_id,p.id FROM embedding_population_items i JOIN passages p ON p.id=i.passage_id JOIN sources s ON s.record_id=p.record_id WHERE i.population_id=? AND i.done=0 AND i.text_bytes<=(SELECT text_bytes*2+256 FROM embedding_population_items WHERE population_id=? AND done=0 ORDER BY text_bytes,text_sha256 LIMIT 1) ORDER BY i.text_bytes,i.text_sha256 LIMIT ?", &[id.into(),id.into(),batch.into()])?;
        if rows.is_empty() {
            let mut result = self.population_status(request)?;
            result["completed"] = json!(0);
            return Ok(result);
        }
        if crate::STOP_REQUESTED.load(Ordering::Relaxed) {
            return Err(Error::new(
                "interrupted",
                "Population stopped before its next batch",
            ));
        }
        if mission {
            if let Some(status) = self.reconcile_mission_batch(request, &rows, recipe, false)? {
                return Ok(status);
            }
        }
        let mut source_ids = std::collections::HashSet::new();
        for row in &rows {
            if source_ids.insert(row[3].text()?)
                && !source_available(&self.state(row[3].text()?)?.0)
            {
                return Err(Error::new(
                    "source_unavailable",
                    "Population source is no longer available",
                )
                .with_details(json!({"source_id":row[3].text()?})));
            }
        }
        let texts = rows
            .iter()
            .map(|r| Ok(r[1].text()?.to_owned()))
            .collect::<Result<Vec<_>>>()?;
        let process = self.embeddings.as_ref().ok_or_else(|| {
            Error::new(
                "embedding_unavailable",
                "No pinned embedding runtime is configured",
            )
        })?;
        let selection_seconds = selection_started.elapsed().as_secs_f64();
        let exchange_started = Instant::now();
        let output = {
            let mut runtime = process
                .lock()
                .map_err(|_| Error::new("embedding_unavailable", "Embedding owner unavailable"))?;
            if runtime.recipe_id() != recipe || runtime.dimensions() as i64 != dims {
                return Err(Error::new(
                    "embedding_recipe_mismatch",
                    "Population and runtime identity differ",
                ));
            }
            runtime.embed_detailed("document",&texts).map_err(|mut e|{
                if e.code=="input_too_long" {if let Some(details)=e.details.as_mut(){details["pending_items"]=json!(details["indices"].as_array().into_iter().flatten().filter_map(|v|{let i=v.as_u64()? as usize;let r=rows.get(i)?;Some(json!({"input_index":i,"text_sha256":r[0].text().ok()?,"source_id":r[3].text().ok()?}))}).collect::<Vec<_>>());}}
                e
            })?
        };
        let embedding_exchange_seconds = exchange_started.elapsed().as_secs_f64();
        let preparation_started = Instant::now();
        let counts = output.token_counts.as_array().ok_or_else(|| {
            Error::new(
                "embedding_protocol_error",
                "Population inference requires exact token accounting",
            )
        })?;
        let values = counts
            .iter()
            .map(|v| {
                v.as_u64().filter(|n| *n > 0).ok_or_else(|| {
                    Error::new(
                        "embedding_protocol_error",
                        "Population token counts must be positive",
                    )
                })
            })
            .collect::<Result<Vec<_>>>()?;
        let input_tokens = values
            .iter()
            .try_fold(0u64, |a, n| a.checked_add(*n))
            .ok_or_else(|| Error::new("embedding_protocol_error", "Token accounting overflow"))?;
        let padded_tokens = values
            .iter()
            .max()
            .copied()
            .unwrap_or(0)
            .checked_mul(values.len() as u64)
            .ok_or_else(|| Error::new("embedding_protocol_error", "Padding accounting overflow"))?;
        if output.metrics["input_tokens"].as_u64() != Some(input_tokens)
            || output.metrics["padded_tokens"].as_u64() != Some(padded_tokens)
        {
            return Err(Error::new(
                "embedding_protocol_error",
                "Population token metrics do not match the exact batch",
            ));
        }
        let items = rows
            .iter()
            .zip(output.vectors)
            .map(|(r, v)| Ok(json!({"text_sha256":r[0].text()?,"vector":v})))
            .collect::<Result<Vec<_>>>()?;
        let batch_bytes = rows
            .iter()
            .map(|r| r[2].integer())
            .collect::<Result<Vec<_>>>()?
            .iter()
            .sum::<i64>();
        let vector_preparation_seconds = preparation_started.elapsed().as_secs_f64();
        let transaction_started = Instant::now();
        self.db.exec("BEGIN IMMEDIATE")?;
        let result = (|| {
            // Recheck current access after inference, before persisting derived content.
            if mission {
                if let Some(status) = self.reconcile_mission_batch(request, &rows, recipe, true)? {
                    self.db.exec("COMMIT")?;
                    return Ok(status);
                }
            }
            for source in source_ids {
                if !source_available(&self.state(source)?.0) {
                    return Err(Error::new(
                        "source_unavailable",
                        "Population source changed while embedding",
                    ));
                }
            }
            self.put_embeddings_transaction(
                &json!({"recipe_id":recipe,"dimensions":dims,"items":items}),
                false,
            )?;
            let mut committed = 0i64;
            let mut committed_bytes = 0i64;
            for r in &rows {
                self.db.run("UPDATE embedding_population_items SET done=1 WHERE population_id=? AND text_sha256=? AND done=0", &[id.into(),r[0].text()?.into()])?;
                if self.db.scalar("SELECT changes()", &[])? == 1 {
                    committed += 1;
                    committed_bytes += r[2].integer()?;
                }
            }
            self.db.run("UPDATE embedding_populations SET completed_texts=completed_texts+?,completed_bytes=completed_bytes+?,phase=CASE WHEN completed_texts+?=target_texts THEN 'complete' ELSE 'embedding' END WHERE population_id=?", &[committed.into(),committed_bytes.into(),committed.into(),id.into()])?;
            self.db.exec("COMMIT")?;
            let transaction_seconds = transaction_started.elapsed().as_secs_f64();
            let mut status = self.population_status(request)?;
            status["completed"] = json!(committed);
            status["batch_text_bytes"] = json!(batch_bytes);
            status["max_text_bytes"] = json!(rows.last().unwrap()[2].integer()?);
            status["token_counts"] = output.token_counts;
            status["metrics"] = output.metrics;
            status["engine_metrics"] = json!({"batch_selection_seconds":selection_seconds,"embedding_exchange_seconds":embedding_exchange_seconds,"vector_preparation_seconds":vector_preparation_seconds,"transaction_seconds":transaction_seconds});
            status["generation"] = json!(self.generation()?);
            Ok(status)
        })();
        if result.is_err() {
            let _ = self.db.exec("ROLLBACK");
        }
        result
    }
}
