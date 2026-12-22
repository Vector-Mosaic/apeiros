//! One explicitly configured local inference process shared by query readers
//! and indexing. Failed inference never selects a remote or lexical fallback.
use crate::sqlite::Cell;
use crate::{Engine, Error, Result, text};
use base64::{Engine as _, engine::general_purpose::STANDARD as BASE64};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::io::{Read, Write};
use std::os::fd::AsRawFd;
use std::path::Path;
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct EmbeddingConfig {
    pub argv: Vec<String>,
    pub cwd: String,
    pub recipe_id: String,
    pub dimensions: usize,
    #[serde(default)]
    pub vector_encoding: VectorEncoding,
    #[serde(default)]
    pub reranker_recipe_id: Option<String>,
    #[serde(default)]
    pub rerank_candidates_per_pool: Option<usize>,
}
#[derive(Clone, Copy, Default, Debug, Deserialize, Serialize, PartialEq, Eq)]
pub enum VectorEncoding {
    #[default]
    #[serde(rename = "json")]
    Json,
    #[serde(rename = "f32-le-base64")]
    F32LeBase64,
}
impl VectorEncoding {
    fn label(self) -> &'static str {
        match self {
            Self::Json => "json",
            Self::F32LeBase64 => "f32-le-base64",
        }
    }
}
pub struct EmbeddingProcess {
    config: EmbeddingConfig,
    child: Option<Child>,
    input: Option<ChildStdin>,
    output: Option<ChildStdout>,
    counter: u64,
    frame_limits: Option<(u64, u64, u64)>,
    population_tokenizer: bool,
    productive_operations: Arc<AtomicUsize>,
    worker_supports_operation: bool,
    worker_operation_active: bool,
}
fn runtime_error(response: &Value) -> Error {
    let error = &response["error"];
    if error["code"] == "embedding_pressure_deferred" {
        return Error::new(
            "embedding_pressure_deferred",
            "Semantic inference is deferred while its exact GPU lifetime yields capacity; text search remains available",
        );
    }
    if error["code"] == "reranker_recipe_mismatch" {
        return Error::new(
            "reranker_recipe_mismatch",
            "The selected reranker identity was not honored; no cosine-only fallback was used",
        );
    }
    if error["code"] == "reranker_unavailable" {
        return Error::new(
            "reranker_unavailable",
            "The selected joint reranker is unavailable; no cosine-only fallback was used",
        );
    }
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
    if error.get("code").and_then(Value::as_str) == Some("cuda_out_of_memory") {
        let phase = error["phase"].as_str();
        let counts = error["token_counts"].as_array();
        if matches!(phase, Some("inference" | "model_load"))
            && counts.is_some_and(|v| {
                if v.is_empty() {
                    return phase == Some("model_load") && error["padded_tokens"] == 0;
                }
                let maximum = v
                    .iter()
                    .try_fold(0u64, |m, n| n.as_u64().filter(|n| *n > 0).map(|n| m.max(n)));
                maximum
                    .and_then(|n| n.checked_mul(v.len() as u64))
                    .is_some_and(|n| error["padded_tokens"].as_u64() == Some(n))
            })
            && error["retryable"].as_bool() == Some(phase == Some("inference"))
        {
            return Error::new("cuda_out_of_memory", "Selected GPU recipe exceeded available memory; no substitute was used")
                .with_details(json!({"phase":phase,"token_counts":counts,"padded_tokens":error["padded_tokens"],"retryable":error["retryable"],"cuda_memory":numeric_metrics(&error["cuda_memory"])}));
        }
        return Error::new(
            "embedding_protocol_error",
            "Malformed GPU memory diagnostic",
        );
    }
    Error::new(
        "embedding_unavailable",
        "Local embedding request was rejected; inspect the configured runtime without substituting another model",
    )
}
fn numeric_metrics(value: &Value) -> Value {
    let mut result = serde_json::Map::new();
    for key in [
        "input_tokens",
        "padded_tokens",
        "query_embedding_reuse",
        "tokenization_seconds",
        "model_load_seconds",
        "inference_seconds",
        "serialization_seconds",
        "total_seconds",
        "allocated_bytes",
        "reserved_bytes",
        "peak_allocated_bytes",
        "free_bytes",
        "total_bytes",
        "batches",
        "memory_retries",
    ] {
        if let Some(number) = value
            .get(key)
            .filter(|v| v.as_f64().is_some_and(|n| n.is_finite() && n >= 0.0))
        {
            result.insert(key.into(), number.clone());
        }
    }
    if value.get("cuda_memory").is_some() {
        result.insert("cuda_memory".into(), numeric_metrics(&value["cuda_memory"]));
    }
    Value::Object(result)
}
pub struct EmbeddedBatch {
    pub vectors: Vec<Vec<f32>>,
    pub token_counts: Value,
    pub metrics: Value,
}
pub struct RerankedBatch {
    pub scores: Vec<f64>,
    pub token_counts: Value,
    pub metrics: Value,
    pub recipe_id: String,
}
/// A finite caller's actual work. Cache hits, CPU-only queries and idle
/// processes never signal the worker: only a real numerical request does.
pub struct ProductiveOperation {
    process: Arc<Mutex<EmbeddingProcess>>,
    active: Arc<AtomicUsize>,
}
impl ProductiveOperation {
    pub fn begin(process: Option<Arc<Mutex<EmbeddingProcess>>>) -> Result<Option<Self>> {
        let Some(process) = process else {
            return Ok(None);
        };
        // Start and the final worker acknowledgement are serialized. Finishing
        // one of several overlapping operations needs no access to the pipe.
        let runtime = process
            .lock()
            .map_err(|_| Error::new("embedding_unavailable", "Embedding owner unavailable"))?;
        let active = Arc::clone(&runtime.productive_operations);
        active.fetch_add(1, Ordering::AcqRel);
        drop(runtime);
        Ok(Some(Self { process, active }))
    }
}
impl Drop for ProductiveOperation {
    fn drop(&mut self) {
        if self.active.fetch_sub(1, Ordering::AcqRel) != 1 {
            return;
        }
        let mut runtime = self.process.lock().unwrap_or_else(|e| e.into_inner());
        // Another scope may have started before we acquired the process. Its
        // last owner is then responsible for ending this productive lifetime.
        if self.active.load(Ordering::Acquire) == 0 && runtime.worker_operation_active {
            if runtime
                .exchange_once(json!({"operation":"finish_productive_work"}))
                .is_ok_and(|v| v["productive_work"] == false)
            {
                runtime.worker_operation_active = false;
            } else {
                // EOF also ends the native connection's scope if its acknowledgement was lost.
                runtime.reset();
            }
        }
    }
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
            || config.reranker_recipe_id.as_ref().is_some_and(|id| {
                id.len() != 64
                    || !id
                        .bytes()
                        .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
            })
            || config.rerank_candidates_per_pool == Some(0)
            || (config.rerank_candidates_per_pool.is_some() && config.reranker_recipe_id.is_none())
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
            frame_limits: None,
            population_tokenizer: false,
            productive_operations: Arc::new(AtomicUsize::new(0)),
            worker_supports_operation: false,
            worker_operation_active: false,
        })
    }
    pub fn recipe_id(&self) -> &str {
        &self.config.recipe_id
    }
    pub fn dimensions(&self) -> usize {
        self.config.dimensions
    }
    /// The pinned CUDA runtime implements exact document tokenization. Legacy
    /// and CPU clients keep their original embed-only population protocol.
    pub(crate) fn population_tokenizer_frame(&mut self) -> Result<Option<u64>> {
        self.start()?;
        Ok(self
            .population_tokenizer
            .then(|| self.frame_limits.map_or(u64::MAX, |v| v.0)))
    }
    pub fn reranker_recipe_id(&self) -> Option<&str> {
        self.config.reranker_recipe_id.as_deref()
    }
    pub fn rerank_candidates_per_pool(&self) -> Option<usize> {
        self.config.rerank_candidates_per_pool
    }
    fn start(&mut self) -> Result<()> {
        if let Some(child) = self.child.as_mut() {
            match child.try_wait() {
                Ok(None) => return Ok(()),
                _ => self.reset(),
            }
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
                    self.reset();
                    return Err(Error::new(
                        "embedding_unavailable",
                        "Could not establish interruptible local embedding output",
                    ));
                }
            }
        }
        let outcome = self
            .exchange(json!({"operation":"describe"}))
            .and_then(|response| {
                self.check_identity(&response)?;
                self.population_tokenizer =
                    response["recipe"]["schema"] == "rh-mathematical-embedding-v1"
                    && response["recipe"]["device"] == "cuda";
                if self.config.reranker_recipe_id.as_deref()
                    != response.get("reranker_recipe_id").and_then(Value::as_str)
                {
                    return Err(Error::new("reranker_recipe_mismatch", "Runtime reranker selection differs from the configured exact identity"));
                }
                if self.config.vector_encoding == VectorEncoding::F32LeBase64
                    && response["supported_vector_encodings"].as_array().is_none_or(|values|
                        !values.iter().any(|v| v.as_str() == Some(self.config.vector_encoding.label()))) {
                    return Err(Error::new("embedding_encoding_unavailable", "Runtime does not advertise the explicitly selected compact encoding; no array fallback was attempted"));
                }
                if let Some(worker) = response.get("worker") {
                    self.worker_supports_operation = worker["productive_work_lifetime"] == true;
                    let request = worker["max_request_bytes"].as_u64().filter(|n| *n > 0);
                    let reply = worker["max_response_bytes"].as_u64().filter(|n| *n > 0);
                    let (Some(request), Some(reply)) = (request, reply) else {
                        return Err(Error::new(
                            "embedding_transport_limits_unavailable",
                            "Configured host worker did not expose its actual frame extents",
                        ));
                    };
                    self.frame_limits =
                        Some((request, reply, serde_json::to_vec(worker)?.len() as u64));
                }
                Ok(())
            });
        if outcome.is_err() {
            self.reset();
        }
        outcome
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
    fn reset(&mut self) {
        self.frame_limits = None;
        self.population_tokenizer = false;
        self.worker_supports_operation = false;
        self.worker_operation_active = false;
        self.input = None;
        self.output = None;
        if let Some(mut child) = self.child.take() {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
    fn exchange(&mut self, request: Value) -> Result<Value> {
        let result = self.exchange_once(request);
        if let Err(error) = &result {
            if !matches!(
                error.code.as_str(),
                "input_too_long"
                    | "cuda_out_of_memory"
                    | "embedding_frame_limit"
                    | "embedding_pressure_deferred"
            ) {
                self.reset();
            }
        }
        result
    }
    fn check_frame(&self, request: &Value) -> Result<()> {
        let Some((maximum_request, maximum_response, worker_metadata_bytes)) = self.frame_limits
        else {
            return Ok(());
        };
        let texts = request["texts"].as_array();
        if request["operation"] == "embed" {
            let count = texts.map_or(0, Vec::len) as u64;
            // Finite IEEE754 JSON numbers require at most24 spelling bytes plus
            // a separator. Per-input arrays/count/false metadata fit32 bytes;
            // the pinned response fields plus numeric metrics fit2048 bytes.
            // Include the actual trusted worker envelope and this request ID.
            let fixed =
                2048 + worker_metadata_bytes + serde_json::to_vec(&request["id"])?.len() as u64;
            if response_bound(
                self.config.vector_encoding,
                count,
                self.config.dimensions as u64,
                fixed,
            )? > maximum_response
            {
                let mut low = 0;
                let mut high = count;
                while low < high {
                    let mid = low + (high - low + 1) / 2;
                    if response_bound(
                        self.config.vector_encoding,
                        mid,
                        self.config.dimensions as u64,
                        fixed,
                    )? <= maximum_response
                    {
                        low = mid;
                    } else {
                        high = mid - 1;
                    }
                }
                let basis = match self.config.vector_encoding {
                    VectorEncoding::Json => {
                        "25 bytes per finite JSON vector component,32 per input metadata,2048 fixed numerical envelope plus actual worker metadata/id"
                    }
                    VectorEncoding::F32LeBase64 => {
                        "Exact base64 expansion of count*dimensions*4 bytes,32 per input metadata,2048 fixed numerical envelope plus actual worker metadata/id"
                    }
                };
                return Err(Error::new("embedding_frame_limit","Batch exceeds the configured response frame; no inference was sent")
                    .with_details(json!({"frame":"response","maximum_batch_size":low,"max_frame_bytes":maximum_response,"requested_batch_size":count,"vector_encoding":self.config.vector_encoding.label(),"response_bound_basis":basis})));
            }
        }
        if serde_json::to_vec(request)?.len() as u64 > maximum_request {
            let Some(texts) = texts else {
                return Err(Error::new(
                    "embedding_protocol_error",
                    "Non-batch request exceeds configured frame",
                ));
            };
            let mut low = 0usize;
            let mut high = texts.len();
            while low < high {
                let mid = low + (high - low + 1) / 2;
                let mut prefix = request.clone();
                prefix["texts"] = json!(&texts[..mid]);
                if serde_json::to_vec(&prefix)?.len() as u64 <= maximum_request {
                    low = mid;
                } else {
                    high = mid - 1;
                }
            }
            return Err(Error::new("embedding_frame_limit","Batch exceeds the configured request frame; no inference was sent")
                .with_details(json!({"frame":"request","maximum_batch_size":low,"max_frame_bytes":maximum_request,"requested_batch_size":texts.len(),"request_bound_basis":"Exact JSON serialization of this text prefix"})));
        }
        Ok(())
    }
    fn exchange_once(&mut self, mut request: Value) -> Result<Value> {
        self.counter += 1;
        let id = format!("discovery-{}", self.counter);
        request["id"] = json!(id);
        let begin_work = self.productive_operations.load(Ordering::Acquire) > 0
            && self.worker_supports_operation
            && !self.worker_operation_active
            && matches!(request["operation"].as_str(), Some("embed" | "rerank"));
        if begin_work {
            request["productive_operation"] = json!(true);
        }
        self.check_frame(&request)?;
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
                    let fd = self
                        .output
                        .as_ref()
                        .ok_or_else(|| {
                            Error::new("embedding_unavailable", "Embedding output disappeared")
                        })?
                        .as_raw_fd();
                    let mut descriptor = libc::pollfd {
                        fd,
                        events: libc::POLLIN,
                        revents: 0,
                    };
                    let ready = unsafe { libc::poll(&mut descriptor, 1, 100) };
                    if ready < 0
                        && std::io::Error::last_os_error().kind() != std::io::ErrorKind::Interrupted
                    {
                        return Err(Error::new(
                            "embedding_unavailable",
                            "Embedding output readiness failed",
                        ));
                    }
                    if descriptor.revents & libc::POLLNVAL != 0 {
                        return Err(Error::new(
                            "embedding_unavailable",
                            "Embedding output descriptor is unavailable",
                        ));
                    }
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
        if begin_work {
            self.worker_operation_active = true;
        }
        Ok(response)
    }
    pub fn embed(&mut self, kind: &str, texts: &[String]) -> Result<Vec<Vec<f32>>> {
        Ok(self.embed_detailed(kind, texts)?.vectors)
    }
    /// Explicit serving intent, independent of a mathematical query or index write.
    /// A resource deferral is an observed cold state, never successful prewarming.
    pub fn prewarm(&mut self) -> Result<Value> {
        self.start()?;
        let mut request = json!({"operation":"prewarm",
            "recipe_id":self.config.recipe_id,"dimensions":self.config.dimensions});
        if let Some(id) = &self.config.reranker_recipe_id {
            request["reranker_recipe_id"] = json!(id);
        }
        let response = self.exchange(request)?;
        self.check_identity(&response)?;
        let loaded = response["model_loaded"].as_bool().ok_or_else(|| {
            Error::new(
                "embedding_protocol_error",
                "Prewarm response lacks actual model state",
            )
        })?;
        let state = response["prewarm_state"].as_str();
        if !matches!(
            (loaded, state),
            (true, Some("warm")) | (false, Some("deferred"))
        ) {
            return Err(Error::new(
                "embedding_protocol_error",
                "Prewarm state is inconsistent",
            ));
        }
        if loaded
            && self.config.reranker_recipe_id.as_deref().is_some_and(|id| {
                response["reranker_recipe_id"].as_str() != Some(id)
                    || response["reranker_model_loaded"].as_bool() != Some(true)
            })
        {
            return Err(Error::new(
                "reranker_recipe_mismatch",
                "Prewarming did not establish the selected loaded reranker",
            ));
        }
        Ok(
            json!({"recipe_id":self.config.recipe_id,"dimensions":self.config.dimensions,
            "model_loaded":loaded,"prewarm_state":state,"metrics":numeric_metrics(&response["metrics"]),
            "reranker_recipe_id":self.config.reranker_recipe_id,"reranker_model_loaded":response["reranker_model_loaded"],
            "reranker_metrics":numeric_metrics(&response["reranker_metrics"])}),
        )
    }
    pub fn rerank(&mut self, query: &str, documents: &[String]) -> Result<RerankedBatch> {
        let selected = self.config.reranker_recipe_id.clone().ok_or_else(|| {
            Error::new(
                "reranker_unavailable",
                "No joint reranker is configured; no substitute was used",
            )
        })?;
        if query.trim().is_empty()
            || documents.is_empty()
            || documents.iter().any(|v| v.trim().is_empty())
        {
            return Err(Error::new(
                "invalid_request",
                "Reranking requires a query and nonempty candidate documents",
            ));
        }
        self.start()?;
        let response = self.exchange(json!({"operation":"rerank", "query":query, "texts":documents,
            "recipe_id":self.config.recipe_id,"dimensions":self.config.dimensions,"reranker_recipe_id":selected}))?;
        self.check_identity(&response)?;
        if response["reranker_recipe_id"].as_str() != Some(selected.as_str()) {
            return Err(Error::new(
                "reranker_recipe_mismatch",
                "Joint scores came from a different reranker",
            ));
        }
        let counts = response["token_counts"].clone();
        if counts.as_array().is_none_or(|v| {
            v.len() != documents.len() || v.iter().any(|n| n.as_u64().is_none_or(|n| n == 0))
        }) || response["truncated"].as_array().is_none_or(|v| {
            v.len() != documents.len() || v.iter().any(|n| n.as_bool() != Some(false))
        }) {
            return Err(Error::new(
                "embedding_protocol_error",
                "Reranker did not establish complete untruncated candidate inputs",
            ));
        }
        let values = response["scores"]
            .as_array()
            .filter(|v| v.len() == documents.len())
            .ok_or_else(|| {
                Error::new(
                    "embedding_protocol_error",
                    "Reranker score count differs from candidate inputs",
                )
            })?;
        let scores = values
            .iter()
            .map(|v| {
                v.as_f64()
                    .filter(|n| n.is_finite() && (0.0..=1.0).contains(n))
                    .ok_or_else(|| {
                        Error::new(
                            "embedding_protocol_error",
                            "Reranker scores must be finite relevance values in [0,1]",
                        )
                    })
            })
            .collect::<Result<Vec<_>>>()?;
        Ok(RerankedBatch {
            scores,
            token_counts: counts,
            metrics: numeric_metrics(&response["metrics"]),
            recipe_id: selected,
        })
    }
    pub fn embed_detailed(&mut self, kind: &str, texts: &[String]) -> Result<EmbeddedBatch> {
        self.start()?;
        let mut request = json!({"operation":"embed","kind":kind,"texts":texts,"recipe_id":self.config.recipe_id,"dimensions":self.config.dimensions});
        // Existing array configurations retain the original request wire. Only
        // an explicit compact configuration negotiates a different encoding.
        if self.config.vector_encoding == VectorEncoding::F32LeBase64 {
            request["vector_encoding"] = json!(self.config.vector_encoding.label());
        }
        let response = self.exchange(request).map_err(|error| {
            if error.code == "cuda_out_of_memory"
                && error.details.as_ref().is_some_and(|d| {
                    d["phase"] == "inference"
                        && d["token_counts"]
                            .as_array()
                            .is_none_or(|v| v.len() != texts.len())
                })
            {
                Error::new(
                    "embedding_protocol_error",
                    "GPU memory diagnostic differs from the attempted document count",
                )
            } else {
                error
            }
        })?;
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
        let vectors = decode_vectors(
            &response,
            self.config.vector_encoding,
            texts.len(),
            self.config.dimensions,
        )?;
        let counts = response.get("token_counts").cloned().unwrap_or(Value::Null);
        if !counts.is_null()
            && counts
                .as_array()
                .is_none_or(|v| v.len() != texts.len() || v.iter().any(|n| n.as_u64().is_none()))
        {
            return Err(Error::new(
                "embedding_protocol_error",
                "Malformed token counts",
            ));
        }
        Ok(EmbeddedBatch {
            vectors,
            token_counts: counts,
            metrics: numeric_metrics(&response["metrics"]),
        })
    }
    pub fn tokenize(&mut self, kind: &str, texts: &[String]) -> Result<Value> {
        self.start()?;
        let response = self.exchange(json!({"operation":"tokenize","kind":kind,"texts":texts,"recipe_id":self.config.recipe_id,"dimensions":self.config.dimensions}))?;
        self.check_identity(&response)?;
        if response["token_counts"].as_array().is_none_or(|v| {
            v.len() != texts.len() || v.iter().any(|n| n.as_u64().is_none_or(|n| n == 0))
        }) || response["truncated"]
            .as_array()
            .is_none_or(|v| v.len() != texts.len() || v.iter().any(|b| b.as_bool() != Some(false)))
        {
            return Err(Error::new(
                "embedding_protocol_error",
                "Malformed tokenization result",
            ));
        }
        Ok(
            json!({"token_counts":response["token_counts"],"metrics":numeric_metrics(&response["metrics"])}),
        )
    }
}

fn response_bound(
    encoding: VectorEncoding,
    count: u64,
    dimensions: u64,
    fixed: u64,
) -> Result<u64> {
    let overflow = || Error::new("embedding_protocol_error", "Vector frame extent overflowed");
    let components = count.checked_mul(dimensions).ok_or_else(overflow)?;
    let vector_bytes = match encoding {
        VectorEncoding::Json => components.checked_mul(25),
        VectorEncoding::F32LeBase64 => components
            .checked_mul(4)
            .and_then(|n| n.checked_add(2))
            .map(|n| n / 3)
            .and_then(|n| n.checked_mul(4)),
    }
    .ok_or_else(overflow)?;
    vector_bytes
        .checked_add(count.checked_mul(32).ok_or_else(overflow)?)
        .and_then(|n| n.checked_add(fixed))
        .ok_or_else(overflow)
}

fn decode_vectors(
    response: &Value,
    encoding: VectorEncoding,
    count: usize,
    dimensions: usize,
) -> Result<Vec<Vec<f32>>> {
    let invalid = || {
        Error::new(
            "embedding_protocol_error",
            "Vector response encoding or extent differs from the selected transport",
        )
    };
    if response["dimensions"].as_u64() != Some(dimensions as u64) || dimensions == 0 {
        return Err(invalid());
    }
    match encoding {
        VectorEncoding::Json => {
            if response
                .get("vector_encoding")
                .is_some_and(|v| v.as_str() != Some("json"))
                || response.get("vectors_base64").is_some()
                || response.get("vector_bytes").is_some()
                || response.get("vector_count").is_some()
            {
                return Err(invalid());
            }
            let vectors = response["vectors"]
                .as_array()
                .filter(|v| v.len() == count)
                .ok_or_else(invalid)?;
            vectors
                .iter()
                .map(|v| parse_vector(v, dimensions))
                .collect()
        }
        VectorEncoding::F32LeBase64 => {
            let row_bytes = dimensions.checked_mul(4).ok_or_else(invalid)?;
            let expected = count.checked_mul(row_bytes).ok_or_else(invalid)?;
            let encoded_length = expected
                .checked_add(2)
                .map(|n| n / 3)
                .and_then(|n| n.checked_mul(4))
                .ok_or_else(invalid)?;
            if response["vector_encoding"] != "f32-le-base64"
                || response.get("vectors").is_some()
                || response["vector_count"].as_u64() != Some(count as u64)
                || response["vector_bytes"].as_u64() != Some(expected as u64)
            {
                return Err(invalid());
            }
            let encoded = response["vectors_base64"]
                .as_str()
                .filter(|s| s.len() == encoded_length)
                .ok_or_else(invalid)?;
            let bytes = BASE64.decode(encoded).map_err(|_| invalid())?;
            if bytes.len() != expected {
                return Err(invalid());
            }
            bytes
                .chunks_exact(row_bytes)
                .map(|row| {
                    let values = row
                        .chunks_exact(4)
                        .map(|v| f32::from_le_bytes(v.try_into().unwrap()))
                        .collect();
                    normalize_vector(values)
                })
                .collect()
        }
    }
}

pub fn parse_vector(value: &Value, dimensions: usize) -> Result<Vec<f32>> {
    let values = value
        .as_array()
        .filter(|v| v.len() == dimensions)
        .ok_or_else(|| Error::new("invalid_vector", "Vector dimensions mismatched"))?;
    let vector = values
        .iter()
        .map(|v| {
            v.as_f64()
                .filter(|n| n.is_finite())
                .map(|n| n as f32)
                .filter(|n| n.is_finite())
                .ok_or_else(|| Error::new("invalid_vector", "Vector values must be finite"))
        })
        .collect::<Result<Vec<_>>>()?;
    normalize_vector(vector)
}

fn normalize_vector(mut vector: Vec<f32>) -> Result<Vec<f32>> {
    if vector.iter().any(|v| !v.is_finite()) {
        return Err(Error::new("invalid_vector", "Vector values must be finite"));
    }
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
    pub(crate) fn register_recipe(&self, recipe: &str, dimensions: usize) -> Result<()> {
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
        self.put_embeddings_transaction(request, true)
    }
    pub(crate) fn put_embeddings_transaction(
        &self,
        request: &Value,
        owns_transaction: bool,
    ) -> Result<Value> {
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
        if owns_transaction {
            self.db.exec("BEGIN IMMEDIATE")?;
        }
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
            if owns_transaction {
                self.db.exec("COMMIT")?;
            }
            Ok(
                json!({"generation":self.generation()?,"inserted":inserted,"recipe_id":recipe,"dimensions":dimensions}),
            )
        })();
        if outcome.is_err() && owns_transaction {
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

#[cfg(test)]
mod transport_tests {
    use super::*;
    use std::fs;
    use std::os::unix::fs::DirBuilderExt;
    fn compact_response(vectors: &[Vec<f32>]) -> Value {
        let bytes: Vec<u8> = vectors.iter().flat_map(|v| encode(v)).collect();
        json!({"dimensions":vectors[0].len(),"vector_encoding":"f32-le-base64",
            "vector_count":vectors.len(),"vector_bytes":bytes.len(),"vectors_base64":BASE64.encode(bytes)})
    }
    #[test]
    fn compact_and_array_use_identical_f32_bytes_and_existing_normalization() {
        let rows = vec![
            vec![
                1.0,
                -0.0,
                f32::from_bits(1),
                -f32::from_bits(1),
                f32::from_bits(0x007fffff),
                f32::MIN_POSITIVE,
                f32::from_bits(0x33800000),
            ],
            vec![0.6, 0.8, 0.0, 0.0, 0.0, 0.0, 0.0],
            vec![3.0, 4.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        ];
        let compact = compact_response(&rows);
        let array = json!({"dimensions":7,"vector_encoding":"json","vectors":rows});
        let binary = decode_vectors(&compact, VectorEncoding::F32LeBase64, 3, 7).unwrap();
        // Include the actual JSON encode/decode boundary before f64 -> f32.
        let array: Value = serde_json::from_slice(&serde_json::to_vec(&array).unwrap()).unwrap();
        let numeric = decode_vectors(&array, VectorEncoding::Json, 3, 7).unwrap();
        for (a, b) in binary.iter().zip(&numeric) {
            assert_eq!(encode(a), encode(b));
        }
        assert_eq!(encode(&binary[0]), encode(&rows[0]));
        assert_eq!(binary[2], vec![0.6, 0.8, 0.0, 0.0, 0.0, 0.0, 0.0]);
        let mut legacy = array;
        legacy.as_object_mut().unwrap().remove("vector_encoding");
        assert!(decode_vectors(&legacy, VectorEncoding::Json, 3, 7).is_ok());
        assert!(decode_vectors(&legacy, VectorEncoding::F32LeBase64, 3, 7).is_err());
        assert!(decode_vectors(&compact, VectorEncoding::Json, 3, 7).is_err());
    }
    #[test]
    fn compact_rejects_wrong_encoding_extents_and_nonfinite_or_zero_values() {
        let valid = compact_response(&[vec![1.0, 0.0]]);
        for (key, value) in [
            ("vector_encoding", json!("f64-le-base64")),
            ("vector_encoding", Value::Null),
            ("vector_count", json!(2)),
            ("dimensions", json!(3)),
            ("vector_bytes", json!(4)),
            ("vectors", json!([[1.0, 0.0]])),
            ("vectors_base64", json!("not-base64!!")),
            ("vectors_base64", json!(BASE64.encode([0u8; 7]))),
            ("vectors_base64", json!(BASE64.encode([0u8; 9]))),
            // Valid alphabet but noncanonical nonzero trailing padding bits.
            ("vectors_base64", json!("AACAPwAAAAF=")),
        ] {
            let mut bad = valid.clone();
            bad[key] = value;
            assert!(
                decode_vectors(&bad, VectorEncoding::F32LeBase64, 1, 2).is_err(),
                "{key}"
            );
        }
        for row in [
            vec![f32::NAN, 0.0],
            vec![f32::INFINITY, 0.0],
            vec![f32::NEG_INFINITY, 1.0],
            vec![0.0, -0.0],
        ] {
            assert_eq!(
                decode_vectors(&compact_response(&[row]), VectorEncoding::F32LeBase64, 1, 2)
                    .unwrap_err()
                    .code,
                "invalid_vector"
            );
        }
        assert!(decode_vectors(&valid, VectorEncoding::F32LeBase64, usize::MAX, 2).is_err());
    }
    #[test]
    fn compact_frame_bound_uses_whole_payload_base64_extent() {
        for count in 1..5u64 {
            for dimensions in 1..5u64 {
                let payload = vec![0; (count * dimensions * 4) as usize];
                assert_eq!(
                    response_bound(VectorEncoding::F32LeBase64, count, dimensions, 2048).unwrap(),
                    BASE64.encode(payload).len() as u64 + count * 32 + 2048
                );
            }
        }
        assert!(response_bound(VectorEncoding::F32LeBase64, u64::MAX, 4096, 2048).is_err());
        let config: EmbeddingConfig = serde_json::from_value(
            json!({"argv":["/usr/bin/false"],"cwd":"/","recipe_id":"x","dimensions":4096}),
        )
        .unwrap();
        assert_eq!(config.vector_encoding, VectorEncoding::Json);
        let mut runtime = EmbeddingProcess::new(EmbeddingConfig {
            vector_encoding: VectorEncoding::F32LeBase64,
            reranker_recipe_id: None,
            rerank_candidates_per_pool: None,
            ..config
        })
        .unwrap();
        runtime.frame_limits = Some((1 << 20, 250000, 100));
        let request = json!({"operation":"embed","id":"extent","texts":vec!["x";12]});
        let error = runtime.check_frame(&request).unwrap_err();
        assert_eq!(error.details.as_ref().unwrap()["maximum_batch_size"], 11);
        assert_eq!(
            error.details.as_ref().unwrap()["vector_encoding"],
            "f32-le-base64"
        );
        assert!(runtime.child.is_none());
    }
    #[test]
    fn compact_process_requires_support_then_preserves_selected_wire_and_metrics() {
        let root =
            std::env::temp_dir().join(format!("rh-embedding-compact-{}", std::process::id()));
        fs::DirBuilder::new().mode(0o700).create(&root).unwrap();
        let script = root.join("runtime.py");
        fs::write(&script,r#"import json,sys,base64,struct
for line in sys.stdin:
 r=json.loads(line); value={'id':r['id'],'status':'ok','recipe_id':'expected','dimensions':2}
 if r['operation']=='describe':
  if sys.argv[1]=='support': value['supported_vector_encodings']=['json','f32-le-base64']
 else:
  assert sys.argv[1]=='support', 'no embed before encoding negotiation'
  assert r['vector_encoding']=='f32-le-base64'
  value.update(vector_encoding='f32-le-base64',vector_count=1,vector_bytes=8,vectors_base64=base64.b64encode(struct.pack('<2f',.6,.8)).decode(),token_counts=[7],truncated=[False],metrics={'serialization_seconds':.002,'inference_seconds':.1})
 print(json.dumps(value),flush=True)
"#).unwrap();
        for supported in [false, true] {
            let mut runtime = EmbeddingProcess::new(EmbeddingConfig {
                argv: vec![
                    "/usr/bin/python3".into(),
                    script.to_str().unwrap().into(),
                    if supported { "support" } else { "old" }.into(),
                ],
                cwd: root.to_str().unwrap().into(),
                recipe_id: "expected".into(),
                dimensions: 2,
                vector_encoding: VectorEncoding::F32LeBase64,
                reranker_recipe_id: None,
                rerank_candidates_per_pool: None,
            })
            .unwrap();
            let result = runtime.embed_detailed("document", &["x".into()]);
            if supported {
                let result = result.unwrap();
                assert_eq!(result.vectors[0], vec![0.6, 0.8]);
                assert_eq!(result.token_counts, json!([7]));
                assert_eq!(result.metrics["serialization_seconds"], 0.002);
            } else {
                assert_eq!(result.err().unwrap().code, "embedding_encoding_unavailable");
                assert!(runtime.child.is_none());
            }
        }
        fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn query_reuse_diagnostics_keep_only_numerical_evidence() {
        let metrics = numeric_metrics(&json!({
            "query_embedding_reuse": 1, "query": "private", "vectors": [[0.6,0.8]]
        }));
        assert_eq!(metrics, json!({"query_embedding_reuse": 1}));
        assert_eq!(
            numeric_metrics(&json!({"query_embedding_reuse": "private"})),
            json!({})
        );
    }
    #[test]
    fn gpu_oom_keeps_only_typed_diagnostics_and_never_retries_itself() {
        let response = json!({"error":{"code":"cuda_out_of_memory","phase":"inference","retryable":true,"token_counts":[4,8],"padded_tokens":16,"cuda_memory":{"free_bytes":123,"secret":"no"},"text":"private"}});
        let error = runtime_error(&response);
        assert_eq!(error.code, "cuda_out_of_memory");
        let details = error.details.unwrap();
        assert_eq!(details["cuda_memory"]["free_bytes"], 123);
        assert!(!details.to_string().contains("private"));
        assert!(!details.to_string().contains("secret"));
        for (counts, padded) in [
            (json!([]), json!(0)),
            (json!([0, 8]), json!(16)),
            (json!([4, 8]), json!(8)),
            (json!([4, 8]), json!(17)),
            (json!([u64::MAX, 1]), json!(u64::MAX)),
        ] {
            let mut malformed = response.clone();
            malformed["error"]["token_counts"] = counts;
            malformed["error"]["padded_tokens"] = padded;
            assert_eq!(runtime_error(&malformed).code, "embedding_protocol_error");
        }
        let loading = json!({"error":{"code":"cuda_out_of_memory","phase":"model_load",
            "retryable":false,"token_counts":[],"padded_tokens":0}});
        assert_eq!(runtime_error(&loading).code, "cuda_out_of_memory");
        let mut malformed = response;
        malformed["error"]["retryable"] = json!(false);
        assert_eq!(runtime_error(&malformed).code, "embedding_protocol_error");
    }
    #[test]
    fn trusted_frames_are_checked_before_inference_and_exact_request_prefix_is_reported() {
        let mut runtime = EmbeddingProcess::new(EmbeddingConfig {
            argv: vec!["/usr/bin/false".into()],
            cwd: "/".into(),
            recipe_id: "expected".into(),
            dimensions: 4096,
            vector_encoding: VectorEncoding::Json,
            reranker_recipe_id: None,
            rerank_candidates_per_pool: None,
        })
        .unwrap();
        runtime.frame_limits = Some((1000000, 250000, 100));
        let request = json!({"operation":"embed","id":"frame-test","kind":"document","recipe_id":"expected","dimensions":4096,"texts":["a","b","c"]});
        let error = runtime.check_frame(&request).unwrap_err();
        assert_eq!(error.code, "embedding_frame_limit");
        assert_eq!(error.details.as_ref().unwrap()["maximum_batch_size"], 2);
        assert!(runtime.child.is_none());
        runtime.frame_limits = Some((512, 1 << 30, 100));
        let request = json!({"operation":"embed","id":"frame-test","kind":"document","recipe_id":"expected","dimensions":4096,"texts":["x".repeat(200),"y".repeat(200),"z".repeat(200)]});
        let error = runtime.check_frame(&request).unwrap_err();
        let max = error.details.as_ref().unwrap()["maximum_batch_size"]
            .as_u64()
            .unwrap() as usize;
        let mut prefix = request.clone();
        prefix["texts"] = json!(&request["texts"].as_array().unwrap()[..max]);
        assert!(serde_json::to_vec(&prefix).unwrap().len() <= 512);
        prefix["texts"] = json!(&request["texts"].as_array().unwrap()[..max + 1]);
        assert!(serde_json::to_vec(&prefix).unwrap().len() > 512);
        assert_eq!(error.details.as_ref().unwrap()["frame"], "request");
        assert!(runtime.child.is_none());
        for v in [
            f64::MAX,
            -f64::MAX,
            f64::MIN_POSITIVE,
            -f64::MIN_POSITIVE,
            f64::from_bits(1),
            -f64::from_bits(1),
            0.00012345678901234567,
            -0.00012345678901234567,
        ] {
            assert!(serde_json::to_vec(&v).unwrap().len() + 1 <= 25);
        }
    }
    #[test]
    fn dead_transport_is_reaped_and_later_request_rechecks_pinned_identity() {
        let root =
            std::env::temp_dir().join(format!("rh-embedding-reconnect-{}", std::process::id()));
        fs::DirBuilder::new().mode(0o700).create(&root).unwrap();
        let script = root.join("runtime.py");
        fs::write(&script,r#"import json,sys,pathlib
p=pathlib.Path(sys.argv[1]); n=int(p.read_text())+1 if p.exists() else 1;p.write_text(str(n))
for line in sys.stdin:
 r=json.loads(line)
 if r['operation']=='describe':
  print(json.dumps({'id':r['id'],'status':'ok','recipe_id':'expected' if n==1 else 'different','dimensions':2}),flush=True)
 else: sys.exit(0)
"#).unwrap();
        let mut runtime = EmbeddingProcess::new(EmbeddingConfig {
            argv: vec![
                "/usr/bin/python3".into(),
                script.to_str().unwrap().into(),
                root.join("starts").to_str().unwrap().into(),
            ],
            cwd: root.to_str().unwrap().into(),
            recipe_id: "expected".into(),
            dimensions: 2,
            vector_encoding: VectorEncoding::Json,
            reranker_recipe_id: None,
            rerank_candidates_per_pool: None,
        })
        .unwrap();
        assert_eq!(
            runtime
                .embed("document", &["private".into()])
                .unwrap_err()
                .code,
            "embedding_unavailable"
        );
        assert!(runtime.child.is_none());
        assert_eq!(
            runtime
                .embed("document", &["private".into()])
                .unwrap_err()
                .code,
            "embedding_recipe_mismatch"
        );
        assert!(runtime.child.is_none());
        assert_eq!(fs::read_to_string(root.join("starts")).unwrap(), "2");
        drop(runtime);
        fs::remove_dir_all(root).unwrap();
    }
}
