//! Finite, explicitly selected extraction populations. Every batch is
//! atomic and restartable; retained scientific records and exact reads are unchanged.
use crate::sqlite::Cell;
use crate::{Engine, Error, Result, source_available, text};
use serde_json::{Value, json};
use std::sync::atomic::Ordering;
use std::time::Instant;

mod mission;
mod refresh;
pub use mission::{MissionCut, MissionRoot};
pub use refresh::MissionRefresh;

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

/// The CLI can order an eligible queue window by actual token count. Keep
/// only immutable passage IDs and lengths in memory. SQLite always determines
/// which texts remain pending and which occurrence can supply each of them.
pub struct TokenWindow {
    index_file: (u64, u64),
    population_id: String,
    passages: Vec<i64>,
    counts: Vec<u64>,
    first: usize,
}
impl TokenWindow {
    pub fn counts(&self) -> &[u64] {
        &self.counts[self.first..]
    }
}

pub enum PopulationPlan {
    Direct,
    Reconciled(Value),
    Ordered(TokenWindow),
}

struct Inference {
    write: Value,
    stats: Value,
}

impl Inference {
    fn report(self, mut status: Value, transaction_seconds: f64) -> Value {
        if let Value::Object(stats) = self.stats {
            status.as_object_mut().unwrap().extend(stats);
        }
        status["engine_metrics"]["transaction_seconds"] = json!(transaction_seconds);
        status
    }
}

enum Selection {
    Status(Value),
    Ready {
        rows: Vec<Vec<Cell>>,
        mission: bool,
        recipe: String,
        dims: i64,
    },
}

fn pending_error(mut error: Error, rows: &[Vec<Cell>]) -> Error {
    if error.code == "input_too_long" {
        if let Some(details) = error.details.as_mut() {
            details["pending_items"] = json!(details["indices"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(|v| {
                    let i = v.as_u64()? as usize;
                    let r = rows.get(i)?;
                    Some(json!({"input_index":i,"text_sha256":r[0].text().ok()?,"source_id":r[3].text().ok()?}))
                })
                .collect::<Vec<_>>());
        }
    }
    error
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
            // Read-only status must also work against pre-upgrade indexes.
            if self.db.scalar("SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name='capture_projections')", &[])? != 0 {
                let transport = crate::transport::counts(&self.db, &status, r[2].integer()?, status["project_commit_cut"].as_i64().unwrap())?;
                if transport["descriptions"] != 0 {
                    status["coverage_meaning"] = json!("Missing eligible Mission vectors, including captured text. Confirmed encoded transport occurrences use qualified structural descriptions. Original text and existing vectors remain. Coverage is subject to current custody and notices.");
                    status["capture_transport"]=transport;
                }
            }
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
    fn select_population(
        &self,
        request: &Value,
        batch: i64,
        passages: Option<&[i64]>,
    ) -> Result<Selection> {
        self.snapshot(request)?;
        let id = text(request, "population_id")?;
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
        let rows = if let Some(passages) = passages {
            // Re-read exactly the planned occurrences, in token order. A
            // concurrent completion or rebind invalidates this ephemeral plan.
            let rows = self.db.rows(
                "SELECT i.text_sha256,p.text,i.text_bytes,s.source_id,p.id
                 FROM json_each(?) selected CROSS JOIN passages p ON p.id=selected.value
                   CROSS JOIN embedding_population_items i
                     ON i.population_id=? AND i.text_sha256=p.text_sha256 AND i.passage_id=p.id
                   CROSS JOIN sources s ON s.record_id=p.record_id
                 WHERE i.done=0 ORDER BY selected.key",
                &[serde_json::to_string(passages)?.into(), id.into()],
            )?;
            if rows.len() != passages.len() {
                let mut status = self.population_status(request)?;
                status["scope_reconciled"] = json!({"planned_occurrences_changed":true});
                return Ok(Selection::Status(status));
            }
            rows
        } else {
            self.db.rows(
                "SELECT i.text_sha256,p.text,i.text_bytes,s.source_id,p.id
                 FROM embedding_population_items i JOIN passages p ON p.id=i.passage_id
                    JOIN sources s ON s.record_id=p.record_id
                 WHERE i.population_id=? AND i.done=0
                   AND i.text_bytes<=(SELECT text_bytes*2+256 FROM embedding_population_items
                       WHERE population_id=? AND done=0 ORDER BY text_bytes,text_sha256 LIMIT 1)
                 ORDER BY i.text_bytes,i.text_sha256 LIMIT ?",
                &[id.into(), id.into(), batch.into()],
            )?
        };
        if rows.is_empty() {
            let mut result = self.population_status(request)?;
            result["completed"] = json!(0);
            return Ok(Selection::Status(result));
        }
        if crate::STOP_REQUESTED.load(Ordering::Relaxed) {
            return Err(Error::new(
                "interrupted",
                "Population stopped before its next batch",
            ));
        }
        if mission {
            if let Some(status) = self.reconcile_mission_batch(request, &rows, recipe, false)? {
                return Ok(Selection::Status(status));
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
        Ok(Selection::Ready {
            rows,
            mission,
            recipe: recipe.to_owned(),
            dims,
        })
    }
    fn population_runtime(
        &self,
        recipe: &str,
        dims: i64,
    ) -> Result<std::sync::MutexGuard<'_, crate::embeddings::EmbeddingProcess>> {
        let process = self.embeddings.as_ref().ok_or_else(|| {
            Error::new(
                "embedding_unavailable",
                "No pinned embedding runtime is configured",
            )
        })?;
        let runtime = process
            .lock()
            .map_err(|_| Error::new("embedding_unavailable", "Embedding owner unavailable"))?;
        if runtime.recipe_id() != recipe || runtime.dimensions() as i64 != dims {
            return Err(Error::new(
                "embedding_recipe_mismatch",
                "Population and runtime identity differ",
            ));
        }
        Ok(runtime)
    }

    fn population_envelope(&self, mut response: Value) -> Value {
        response["index_id"] = json!(self.index_id);
        response["operation"] = json!("population_embed");
        response["status"] = json!("ok");
        response
    }

    /// Native finite driver only. No additional administrative request fields
    /// can specify a row, alter a population or override an access decision.
    pub fn plan_population(
        &self,
        request: &Value,
        lookahead: u64,
        next_text_bytes: u64,
    ) -> Result<PopulationPlan> {
        self.mutation()?;
        if lookahead <= 1 {
            return Ok(PopulationPlan::Direct);
        }
        let frame = self
            .population_runtime(
                text(request, "recipe_id")?,
                positive(request, "dimensions")?,
            )?
            .population_tokenizer_frame()?;
        let Some(frame) = frame else {
            return Ok(PopulationPlan::Direct);
        };
        let limit = lookahead
            .min(frame / next_text_bytes.max(1))
            .min(i64::MAX as u64);
        if limit <= 1 {
            return Ok(PopulationPlan::Direct);
        }
        let (rows, recipe, dims) = match self.select_population(request, limit as i64, None)? {
            Selection::Status(status) => {
                return Ok(PopulationPlan::Reconciled(self.population_envelope(status)));
            }
            Selection::Ready {
                rows, recipe, dims, ..
            } => (rows, recipe, dims),
        };
        if rows.len() <= 1 {
            return Ok(PopulationPlan::Direct);
        }
        let (counts, passages) = self.order_rows(&rows, &recipe, dims)?;
        Ok(PopulationPlan::Ordered(TokenWindow {
            index_file: self.index_file_identity,
            population_id: text(request, "population_id")?.to_owned(),
            passages,
            counts,
            first: 0,
        }))
    }

    fn order_rows(
        &self,
        rows: &[Vec<Cell>],
        recipe: &str,
        dims: i64,
    ) -> Result<(Vec<u64>, Vec<i64>)> {
        let texts = rows
            .iter()
            .map(|r| Ok(r[1].text()?.to_owned()))
            .collect::<Result<Vec<_>>>()?;
        let mut runtime = self.population_runtime(recipe, dims)?;
        let mut count = texts.len();
        let tokenized = loop {
            match runtime.tokenize("document", &texts[..count]) {
                Ok(output) => break output,
                Err(e) if e.code == "embedding_frame_limit" => {
                    // Local exact JSON preflight, before tokenizer execution.
                    // An embed-sized response limit is a different constraint.
                    let Some(maximum) = e
                        .details
                        .as_ref()
                        .filter(|d| d["frame"] == "request")
                        .and_then(|d| d["maximum_batch_size"].as_u64())
                        .filter(|n| *n > 0 && *n < count as u64)
                    else {
                        return Err(e);
                    };
                    count = maximum as usize;
                }
                Err(e) => return Err(pending_error(e, &rows[..count])),
            }
        };
        let mut ordered = rows[..count]
            .iter()
            .enumerate()
            .map(|(i, r)| {
                let tokens = tokenized["token_counts"][i]
                    .as_u64()
                    .filter(|n| *n > 0)
                    .ok_or_else(|| {
                        Error::new("embedding_protocol_error", "Missing document token count")
                    })?;
                Ok((tokens, r[4].integer()?))
            })
            .collect::<Result<Vec<_>>>()?;
        ordered.sort_unstable();
        Ok(ordered.into_iter().unzip())
    }

    pub fn embed_population_window(
        &self,
        request: &Value,
        window: &mut TokenWindow,
    ) -> Result<Value> {
        self.mutation()?;
        if window.index_file != self.index_file_identity
            || window.population_id != text(request, "population_id")?
        {
            return Err(Error::new(
                "population_binding_mismatch",
                "Token window belongs to another index or population",
            ));
        }
        let n = positive(request, "batch_size")? as usize;
        if n > window.counts().len() {
            return Err(Error::new(
                "invalid_request",
                "Planned batch exceeds pending texts",
            ));
        }
        let range = window.first..window.first + n;
        let status = self.embed_selected(
            request,
            Some((&window.passages[range.clone()], &window.counts[range])),
        )?;
        if status.get("scope_reconciled").is_some() {
            window.first = window.counts.len();
        } else {
            window.first += n;
        }
        Ok(self.population_envelope(status))
    }
    pub(crate) fn population_embed(&self, request: &Value) -> Result<Value> {
        self.embed_selected(request, None)
    }
    fn embed_selected(&self, request: &Value, planned: Option<(&[i64], &[u64])>) -> Result<Value> {
        let selection_started = Instant::now();
        let id = text(request, "population_id")?;
        let batch = positive(request, "batch_size")?;
        let (rows, mission, recipe, dims) =
            match self.select_population(request, batch, planned.map(|(ids, _)| ids))? {
                Selection::Status(status) => return Ok(status),
                Selection::Ready {
                    rows,
                    mission,
                    recipe,
                    dims,
                } => (rows, mission, recipe, dims),
            };
        let recipe = recipe.as_str();
        let inference = self.infer_rows(
            &rows,
            recipe,
            dims,
            planned.map(|(_, c)| c),
            selection_started,
        )?;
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
            let mut source_ids = std::collections::HashSet::new();
            for row in &rows {
                let source = row[3].text()?;
                if source_ids.insert(source) && !source_available(&self.state(source)?.0) {
                    return Err(Error::new(
                        "source_unavailable",
                        "Population source changed while embedding",
                    ));
                }
            }
            self.put_embeddings_transaction(&inference.write, false)?;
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
            let mut status =
                inference.report(self.population_status(request)?, transaction_seconds);
            status["completed"] = json!(committed);
            status["generation"] = json!(self.generation()?);
            Ok(status)
        })();
        if result.is_err() {
            let _ = self.db.exec("ROLLBACK");
        }
        result
    }

    // Both fixed and opportunistic work use identical runtime, token, and
    // vector checks. Only the caller owns admission and the commit boundary.
    fn infer_rows(
        &self,
        rows: &[Vec<Cell>],
        recipe: &str,
        dims: i64,
        expected: Option<&[u64]>,
        selection_started: Instant,
    ) -> Result<Inference> {
        let texts = rows
            .iter()
            .map(|r| Ok(r[1].text()?.to_owned()))
            .collect::<Result<Vec<_>>>()?;
        let selection_seconds = selection_started.elapsed().as_secs_f64();
        let exchange_started = Instant::now();
        let output = self
            .population_runtime(recipe, dims)?
            .embed_detailed("document", &texts)
            .map_err(|e| {
                if e.code == "cuda_out_of_memory"
                    && let Some(expected) = expected
                    && let Some(details) = e.details.as_ref()
                    && details["phase"] == "inference"
                    && details["token_counts"] != json!(expected)
                {
                    Error::new(
                        "embedding_protocol_error",
                        "Failed inference lengths differ from the pinned tokenizer preflight",
                    )
                } else {
                    pending_error(e, rows)
                }
            })?;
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
        if expected.is_some_and(|expected| values.as_slice() != expected) {
            return Err(Error::new(
                "embedding_protocol_error",
                "Inferred token lengths differ from the pinned tokenizer preflight",
            ));
        }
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
        let mut batch_bytes = 0i64;
        let mut max_text_bytes = 0i64;
        for row in rows {
            let bytes = row[2].integer()?;
            batch_bytes += bytes;
            max_text_bytes = max_text_bytes.max(bytes);
        }
        let vector_preparation_seconds = preparation_started.elapsed().as_secs_f64();
        Ok(Inference {
            write: json!({"recipe_id":recipe,"dimensions":dims,"items":items}),
            stats: json!({"batch_text_bytes":batch_bytes, "max_text_bytes":max_text_bytes,
              "token_counts":output.token_counts,"metrics":output.metrics,
              "engine_metrics":{"batch_selection_seconds":selection_seconds,
                "embedding_exchange_seconds":embedding_exchange_seconds,
                "vector_preparation_seconds":vector_preparation_seconds}}),
        })
    }
}
