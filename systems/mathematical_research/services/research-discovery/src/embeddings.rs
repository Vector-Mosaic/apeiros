//! One explicitly configured local inference process shared by query readers
//! and indexing. Failed inference never selects a remote or lexical fallback.
use crate::sqlite::Cell;
use crate::{Engine, Error, Result, text};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::io::{Read, Write};
use std::os::fd::AsRawFd;
use std::path::Path;
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::sync::atomic::Ordering;
use std::thread;
use std::time::Duration;

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct EmbeddingConfig {
    pub argv: Vec<String>,
    pub cwd: String,
    pub recipe_id: String,
    pub dimensions: usize,
}
pub struct EmbeddingProcess {
    config: EmbeddingConfig,
    child: Option<Child>,
    input: Option<ChildStdin>,
    output: Option<ChildStdout>,
    counter: u64,
}
fn runtime_error(response: &Value) -> Error {
    let error = &response["error"];
    if error.get("code").and_then(Value::as_str) == Some("input_too_long") {
        let indices = error.get("indices").and_then(Value::as_array);
        let counts = error.get("token_counts").and_then(Value::as_array);
        let maximum = error
            .get("max_tokens")
            .and_then(Value::as_u64)
            .filter(|v| *v > 0);
        if let (Some(indices), Some(counts), Some(maximum)) = (indices, counts, maximum) {
            if !indices.is_empty()
                && counts.iter().all(|v| v.as_u64().is_some())
                && indices.iter().all(|v| {
                    v.as_u64().is_some_and(|i| {
                        i < counts.len() as u64
                            && counts[i as usize].as_u64().is_some_and(|n| n > maximum)
                    })
                })
            {
                return Error::new("input_too_long","Embedding input exceeds the selected context; no text was truncated or inferred")
                    .with_details(json!({"indices":indices,"token_counts":counts,"max_tokens":maximum,"truncation":"none"}));
            }
        }
        return Error::new(
            "embedding_protocol_error",
            "Local runtime returned malformed input-length diagnostics",
        );
    }
    Error::new(
        "embedding_unavailable",
        "Local embedding request was rejected; inspect the configured runtime without substituting another model",
    )
}
impl Drop for EmbeddingProcess {
    fn drop(&mut self) {
        if let Some(mut child) = self.child.take() {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}
impl EmbeddingProcess {
    pub fn new(config: EmbeddingConfig) -> Result<Self> {
        if config.argv.is_empty()
            || !Path::new(&config.argv[0]).is_absolute()
            || !Path::new(&config.cwd).is_absolute()
            || config.recipe_id.is_empty()
            || config.dimensions == 0
        {
            return Err(Error::new(
                "embedding_config_invalid",
                "Embedding config requires an absolute local executable/cwd and exact recipe/dimensions",
            ));
        }
        Ok(Self {
            config,
            child: None,
            input: None,
            output: None,
            counter: 0,
        })
    }
    pub fn recipe_id(&self) -> &str {
        &self.config.recipe_id
    }
    pub fn dimensions(&self) -> usize {
        self.config.dimensions
    }
    fn start(&mut self) -> Result<()> {
        if self.child.is_some() {
            return Ok(());
        }
        let mut command = Command::new(&self.config.argv[0]);
        command
            .args(&self.config.argv[1..])
            .current_dir(&self.config.cwd)
            .env("HF_HUB_OFFLINE", "1")
            .env("TRANSFORMERS_OFFLINE", "1")
            .env("HF_DATASETS_OFFLINE", "1")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::inherit());
        let mut child = command.spawn().map_err(|_| {
            Error::new(
                "embedding_unavailable",
                "Configured local embedding process could not start",
            )
        })?;
        self.input = child.stdin.take();
        self.output = child.stdout.take();
        self.child = Some(child);
        if let Some(output) = &self.output {
            unsafe {
                let flags = libc::fcntl(output.as_raw_fd(), libc::F_GETFL);
                if flags < 0
                    || libc::fcntl(output.as_raw_fd(), libc::F_SETFL, flags | libc::O_NONBLOCK) < 0
                {
                    return Err(Error::new(
                        "embedding_unavailable",
                        "Could not establish interruptible local embedding output",
                    ));
                }
            }
        }
        let response = self.exchange(json!({"operation":"describe"}))?;
        self.check_identity(&response)?;
        Ok(())
    }
    fn check_identity(&self, response: &Value) -> Result<()> {
        if response.get("recipe_id").and_then(Value::as_str) != Some(self.config.recipe_id.as_str())
            || response.get("dimensions").and_then(Value::as_u64)
                != Some(self.config.dimensions as u64)
        {
            return Err(Error::new(
                "embedding_recipe_mismatch",
                "Local embedding runtime did not honor the pinned recipe and dimensions",
            ));
        }
        Ok(())
    }
    fn exchange(&mut self, mut request: Value) -> Result<Value> {
        self.counter += 1;
        let id = format!("discovery-{}", self.counter);
        request["id"] = json!(id);
        let input = self.input.as_mut().ok_or_else(|| {
            Error::new(
                "embedding_unavailable",
                "Local embedding process is unavailable",
            )
        })?;
        serde_json::to_writer(&mut *input, &request)?;
        input.write_all(b"\n")?;
        input.flush()?;
        let mut line = Vec::new();
        let mut buffer = [0u8; 65536];
        loop {
            if crate::STOP_REQUESTED.load(Ordering::Relaxed) {
                if let Some(child) = self.child.as_mut() {
                    unsafe {
                        libc::kill(child.id() as i32, libc::SIGTERM);
                    }
                    let _ = child.wait();
                }
                self.child = None;
                self.input = None;
                self.output = None;
                return Err(Error::new(
                    "interrupted",
                    "Local embedding stopped; previously committed vectors remain resumable",
                ));
            }
            match self
                .output
                .as_mut()
                .ok_or_else(|| {
                    Error::new(
                        "embedding_unavailable",
                        "Local embedding output is unavailable",
                    )
                })?
                .read(&mut buffer)
            {
                Ok(0) => {
                    return Err(Error::new(
                        "embedding_unavailable",
                        "Local embedding process ended before returning a result",
                    ));
                }
                Ok(n) => {
                    line.extend_from_slice(&buffer[..n]);
                    if line.last() == Some(&b'\n') {
                        break;
                    }
                }
                Err(e)
                    if matches!(
                        e.kind(),
                        std::io::ErrorKind::WouldBlock | std::io::ErrorKind::Interrupted
                    ) =>
                {
                    thread::sleep(Duration::from_millis(20))
                }
                Err(e) => return Err(e.into()),
            }
        }
        let response: Value = serde_json::from_slice(&line)?;
        if response.get("id") != Some(&json!(id)) {
            return Err(Error::new(
                "embedding_protocol_error",
                "Local embedding response identity mismatched",
            ));
        }
        if response.get("status").and_then(Value::as_str) != Some("ok") {
            return Err(runtime_error(&response));
        }
        Ok(response)
    }
    pub fn embed(&mut self, kind: &str, texts: &[String]) -> Result<Vec<Vec<f32>>> {
        self.start()?;
        let response=self.exchange(json!({"operation":"embed","kind":kind,"texts":texts,"recipe_id":self.config.recipe_id,"dimensions":self.config.dimensions}))?;
        self.check_identity(&response)?;
        if response
            .get("truncated")
            .and_then(Value::as_array)
            .is_none_or(|v| v.len() != texts.len() || v.iter().any(|b| b.as_bool() != Some(false)))
        {
            return Err(Error::new(
                "embedding_truncated",
                "Embedding result did not establish untruncated inputs",
            ));
        }
        let arrays = response
            .get("vectors")
            .and_then(Value::as_array)
            .filter(|v| v.len() == texts.len())
            .ok_or_else(|| {
                Error::new(
                    "embedding_protocol_error",
                    "Embedding vector count mismatched",
                )
            })?;
        arrays
            .iter()
            .map(|v| parse_vector(v, self.config.dimensions))
            .collect()
    }
}

pub fn parse_vector(value: &Value, dimensions: usize) -> Result<Vec<f32>> {
    let values = value
        .as_array()
        .filter(|v| v.len() == dimensions)
        .ok_or_else(|| Error::new("invalid_vector", "Vector dimensions mismatched"))?;
    let mut vector = values
        .iter()
        .map(|v| {
            v.as_f64()
                .filter(|n| n.is_finite())
                .map(|n| n as f32)
                .filter(|n| n.is_finite())
                .ok_or_else(|| Error::new("invalid_vector", "Vector values must be finite"))
        })
        .collect::<Result<Vec<_>>>()?;
    let norm = vector
        .iter()
        .map(|v| (*v as f64).powi(2))
        .sum::<f64>()
        .sqrt();
    if !norm.is_finite() || norm <= 0.0 {
        return Err(Error::new(
            "invalid_vector",
            "Zero or nonfinite vector norm",
        ));
    }
    for v in &mut vector {
        *v = (*v as f64 / norm) as f32;
    }
    Ok(vector)
}
pub fn signature(vector: &[f32]) -> Vec<u8> {
    let mut result = vec![0; (vector.len() + 7) / 8];
    for (i, v) in vector.iter().enumerate() {
        if *v >= 0.0 {
            result[i / 8] |= 1 << (i % 8);
        }
    }
    result
}
pub fn encode(vector: &[f32]) -> Vec<u8> {
    vector.iter().flat_map(|v| v.to_le_bytes()).collect()
}
pub fn decode(bytes: &[u8]) -> Result<Vec<f32>> {
    if bytes.len() % 4 != 0 {
        return Err(Error::new(
            "index_corrupt",
            "Stored vector length is invalid",
        ));
    }
    let vector: Vec<f32> = bytes
        .chunks_exact(4)
        .map(|b| f32::from_le_bytes(b.try_into().unwrap()))
        .collect();
    if vector.iter().any(|v| !v.is_finite()) {
        return Err(Error::new(
            "index_corrupt",
            "Stored vector contains nonfinite values",
        ));
    }
    Ok(vector)
}
impl Engine {
    fn register_recipe(&self, recipe: &str, dimensions: usize) -> Result<()> {
        let rows = self.db.rows(
            "SELECT dimensions FROM embedding_recipes WHERE recipe_id=?",
            &[recipe.into()],
        )?;
        if let Some(row) = rows.first() {
            if row[0].integer()? != dimensions as i64 {
                return Err(Error::new(
                    "embedding_recipe_mismatch",
                    "Pinned recipe already has different dimensions",
                ));
            }
            return Ok(());
        }
        self.db.run(
            "INSERT INTO embedding_recipes VALUES(?,?,?)",
            &[
                recipe.into(),
                (dimensions as i64).into(),
                self.generation()?.into(),
            ],
        )?;
        self.db.run("INSERT OR IGNORE INTO embedding_pending(recipe_id,text_sha256,passage_id,text_bytes) SELECT ?,p.text_sha256,MIN(p.id),length(CAST(p.text AS BLOB)) FROM passages p WHERE NOT EXISTS(SELECT 1 FROM vectors v WHERE v.recipe_id=? AND v.text_sha256=p.text_sha256) GROUP BY p.text_sha256",&[recipe.into(),recipe.into()])?;
        Ok(())
    }
    pub(crate) fn put_embeddings(&self, request: &Value) -> Result<Value> {
        let recipe = text(request, "recipe_id")?;
        let dimensions = request
            .get("dimensions")
            .and_then(Value::as_u64)
            .filter(|n| *n > 0)
            .ok_or_else(|| Error::new("invalid_request", "Embedding dimensions are required"))?
            as usize;
        let items = request
            .get("items")
            .and_then(Value::as_array)
            .ok_or_else(|| Error::new("invalid_request", "Embedding items are required"))?;
        let mut parsed = Vec::new();
        for item in items {
            let digest = text(item, "text_sha256")?;
            if self.db.scalar(
                "SELECT COUNT(*) FROM passages WHERE text_sha256=?",
                &[digest.into()],
            )? == 0
            {
                return Err(Error::new(
                    "source_not_found",
                    "Embedding source text is not in the index",
                ));
            }
            let vector = parse_vector(&item["vector"], dimensions)?;
            parsed.push((digest.to_owned(), signature(&vector), encode(&vector)));
        }
        self.db.exec("BEGIN IMMEDIATE")?;
        let outcome = (|| {
            self.register_recipe(recipe, dimensions)?;
            let mut inserted = 0;
            let generation = self.generation()? + 1;
            for (digest, signature, vector) in parsed {
                let rows = self.db.rows(
                    "SELECT dimensions,vector FROM vectors WHERE recipe_id=? AND text_sha256=?",
                    &[recipe.into(), digest.clone().into()],
                )?;
                if let Some(row) = rows.first() {
                    if row[0].integer()? != dimensions as i64 || row[1].blob()? != vector.as_slice()
                    {
                        return Err(Error::new(
                            "embedding_conflict",
                            "Pinned recipe produced different bytes for already indexed text",
                        ));
                    }
                } else {
                    self.db.run(
                        "INSERT INTO vectors VALUES(?,?,?,?,?,?)",
                        &[
                            recipe.into(),
                            digest.clone().into(),
                            (dimensions as i64).into(),
                            generation.into(),
                            Cell::Blob(signature),
                            Cell::Blob(vector),
                        ],
                    )?;
                    inserted += 1;
                }
                self.db.run(
                    "DELETE FROM embedding_pending WHERE recipe_id=? AND text_sha256=?",
                    &[recipe.into(), digest.into()],
                )?;
            }
            if inserted > 0 {
                self.db.run(
                    "UPDATE meta SET value=? WHERE key='generation'",
                    &[generation.to_string().into()],
                )?;
            }
            self.db.exec("COMMIT")?;
            Ok(
                json!({"generation":self.generation()?,"inserted":inserted,"recipe_id":recipe,"dimensions":dimensions}),
            )
        })();
        if outcome.is_err() {
            let _ = self.db.exec("ROLLBACK");
        }
        outcome
    }
    pub(crate) fn embed_pending(&mut self, request: &Value) -> Result<Value> {
        let recipe = text(request, "recipe_id")?.to_owned();
        let batch = request
            .get("batch_size")
            .and_then(Value::as_u64)
            .filter(|n| *n > 0 && *n <= i64::MAX as u64)
            .ok_or_else(|| {
                Error::new("invalid_request", "Explicit fitting batch_size is required")
            })? as i64;
        let process = self
            .embeddings
            .as_ref()
            .ok_or_else(|| {
                Error::new(
                    "embedding_unavailable",
                    "No local embedding runtime is configured",
                )
            })?
            .clone();
        let dimensions = {
            let runtime = process.lock().map_err(|_| {
                Error::new(
                    "embedding_unavailable",
                    "Local embedding owner is unavailable",
                )
            })?;
            if runtime.recipe_id() != recipe {
                return Err(Error::new(
                    "embedding_recipe_mismatch",
                    "Requested recipe differs from configured local runtime",
                ));
            }
            runtime.dimensions()
        };
        self.db.exec("BEGIN IMMEDIATE")?;
        if let Err(e) = self.register_recipe(&recipe, dimensions) {
            let _ = self.db.exec("ROLLBACK");
            return Err(e);
        }
        self.db.exec("COMMIT")?;
        let rows=self.db.rows("SELECT e.text_sha256,p.text FROM embedding_pending e JOIN passages p ON p.id=e.passage_id WHERE e.recipe_id=? ORDER BY e.text_bytes,e.text_sha256 LIMIT ?",&[recipe.clone().into(),batch.into()])?;
        if rows.is_empty() {
            return Ok(json!({"completed":0,"remaining":0,"generation":self.generation()?}));
        }
        let texts = rows
            .iter()
            .map(|row| Ok(row[1].text()?.to_owned()))
            .collect::<Result<Vec<_>>>()?;
        let (vectors, dimensions) = {
            let mut runtime = process.lock().map_err(|_| {
                Error::new(
                    "embedding_unavailable",
                    "Local embedding owner is unavailable",
                )
            })?;
            if runtime.recipe_id() != recipe {
                return Err(Error::new(
                    "embedding_recipe_mismatch",
                    "Requested recipe differs from configured local runtime",
                ));
            }
            let dimensions = runtime.dimensions();
            let vectors = runtime.embed("document", &texts).map_err(|mut error| {
                if error.code == "input_too_long" {
                    if let Some(details) = error.details.as_mut() {
                        let items = details
                            .get("indices")
                            .and_then(Value::as_array)
                            .into_iter()
                            .flatten()
                            .filter_map(|value| {
                                let index = value.as_u64()? as usize;
                                let row = rows.get(index)?;
                                Some(json!({"input_index":index,"text_sha256":row[0].text().ok()?}))
                            })
                            .collect::<Vec<_>>();
                        details["pending_items"] = json!(items);
                    }
                }
                error
            })?;
            (vectors, dimensions)
        };
        let items = rows
            .iter()
            .zip(vectors)
            .map(|(row, vector)| Ok(json!({"text_sha256":row[0].text()?,"vector":vector})))
            .collect::<Result<Vec<_>>>()?;
        let mut result = self
            .put_embeddings(&json!({"recipe_id":recipe,"dimensions":dimensions,"items":items}))?;
        result["completed"] = json!(rows.len());
        result["remaining"] = json!(self.db.scalar(
            "SELECT COUNT(*) FROM embedding_pending WHERE recipe_id=?",
            &[recipe.into()]
        )?);
        result["progress_unit"] = json!("unique passage texts durably embedded");
        result["batch_order"] = json!(
            "indexed UTF-8 byte length, then exact text digest; tokenizer remains authoritative"
        );
        Ok(result)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn overflow_diagnostics_preserve_counts_without_returning_input_bodies() {
        let response = json!({"status":"error","error":{"code":"input_too_long","indices":[1],"token_counts":[18,40000],"max_tokens":32768,"message":"ignored provider diagnostic","input_text":"private mathematics must not be copied here"}});
        let error = runtime_error(&response);
        assert_eq!(error.code, "input_too_long");
        let public = crate::request_error(None, &error);
        assert_eq!(public["error"]["details"]["indices"], json!([1]));
        assert_eq!(
            public["error"]["details"]["token_counts"],
            json!([18, 40000])
        );
        assert!(!public.to_string().contains("private mathematics"));
        assert!(!public.to_string().contains("provider diagnostic"));
    }
    #[test]
    fn malformed_overflow_is_not_presented_as_a_reliable_input_diagnostic() {
        let response = json!({"status":"error","error":{"code":"input_too_long","indices":[99],"token_counts":[40000],"max_tokens":32768}});
        assert_eq!(runtime_error(&response).code, "embedding_protocol_error");
    }
}
