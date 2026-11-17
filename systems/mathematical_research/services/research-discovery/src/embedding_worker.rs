//! Confined transport for separately selected RH embedding instances.
//! Scientific data/checkpoints stay with the guest discovery owner. The fixed
//! numerical adapter owns capacity admission and its actual CUDA child lifetime.
use crate::{Error, Result};
use serde::Deserialize;
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::fs::{self, OpenOptions};
use std::io::{Read, Write};
use std::os::fd::{AsRawFd, FromRawFd};
use std::os::unix::fs::{FileTypeExt, MetadataExt, OpenOptionsExt, PermissionsExt};
use std::os::unix::net::{UnixListener, UnixStream};
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, TryLockError};
use std::thread;
use std::time::{Duration, Instant};
mod lifecycle;
pub use lifecycle::{control_client, control_clients};

static STOP: AtomicBool = AtomicBool::new(false);
extern "C" fn stop(_: libc::c_int) {
    STOP.store(true, Ordering::Relaxed);
}
fn signals() {
    unsafe {
        libc::signal(libc::SIGTERM, stop as *const () as libc::sighandler_t);
        libc::signal(libc::SIGINT, stop as *const () as libc::sighandler_t);
        libc::signal(libc::SIGHUP, stop as *const () as libc::sighandler_t);
        libc::signal(libc::SIGPIPE, libc::SIG_IGN);
    }
}
fn pause() {
    thread::sleep(Duration::from_millis(10));
}
fn unavailable() -> Error {
    Error::new(
        "embedding_unavailable",
        "The configured numerical adapter is unavailable; no substitute was selected",
    )
}
fn interrupted() -> Error {
    Error::new(
        "interrupted",
        "Embedding session stopped; the guest retains its uncommitted batch",
    )
}

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct WorkerConfig {
    pub schema_version: String,
    pub instance_id: String,
    pub socket_path: PathBuf,
    pub peer_uid: u32,
    pub runtime_argv: Vec<String>,
    pub runtime_cwd: PathBuf,
    pub runtime_env: BTreeMap<String, String>,
    pub recipe_id: String,
    pub dimensions: usize,
    #[serde(default)]
    pub reranker_recipe_id: Option<String>,
    pub max_request_bytes: usize,
    pub max_response_bytes: usize,
    pub stop_grace_ms: u64,
    #[serde(default)]
    pub lifecycle: Option<lifecycle::LifecycleConfig>,
}
impl WorkerConfig {
    fn validate(&self) -> Result<()> {
        if let Some(lifecycle) = &self.lifecycle {
            lifecycle.validate()?;
        }
        if self.schema_version != "rh.embedding_worker.v1"
            || self.instance_id.is_empty()
            || !self
                .instance_id
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
            || !self.socket_path.is_absolute()
            || !self.runtime_cwd.is_absolute()
            || self.peer_uid == 0
            || self.runtime_argv.is_empty()
            || !Path::new(&self.runtime_argv[0]).is_absolute()
            || self.runtime_argv.iter().any(|a| a.contains('\0'))
            || self.runtime_env.iter().any(|(k, v)| {
                k.is_empty() || k.contains('=') || k.contains('\0') || v.contains('\0')
            })
            || self.recipe_id.len() != 64
            || !self
                .recipe_id
                .bytes()
                .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
            || self.dimensions == 0
            || self.reranker_recipe_id.as_ref().is_some_and(|id| {
                id.len() != 64
                    || !id
                        .bytes()
                        .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
            })
            || self.max_request_bytes == 0
            || self.max_response_bytes == 0
            || self.stop_grace_ms == 0
        {
            return Err(Error::new(
                "worker_config_invalid",
                "Worker requires a closed instance, peer, fixed runtime, recipe and framing/lifetime configuration",
            ));
        }
        Ok(())
    }
}
fn read_config(path: &Path) -> Result<WorkerConfig> {
    if !path.is_absolute() {
        return Err(Error::new(
            "worker_config_invalid",
            "Configuration path must be absolute",
        ));
    }
    // Root owns selection, including ancestor replacement. The running worker
    // and SSH principal cannot substitute a runtime by editing their home.
    for parent in path.ancestors().skip(1) {
        let m = fs::symlink_metadata(parent)?;
        if !m.is_dir() || m.uid() != 0 || m.mode() & 0o022 != 0 {
            return Err(Error::new(
                "worker_config_unprotected",
                "Configuration parents must be protected root-owned directories",
            ));
        }
    }
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW)
        .open(path)?;
    let m = file.metadata()?;
    if !m.is_file() || m.uid() != 0 || m.nlink() != 1 || m.mode() & 0o022 != 0 {
        return Err(Error::new(
            "worker_config_unprotected",
            "Configuration must be a protected root-owned regular file",
        ));
    }
    let config: WorkerConfig = serde_json::from_reader(file)?;
    config.validate()?;
    Ok(config)
}
fn peer_uid(stream: &UnixStream) -> Result<u32> {
    let mut credentials: libc::ucred = unsafe { std::mem::zeroed() };
    let mut length = std::mem::size_of::<libc::ucred>() as libc::socklen_t;
    let result = unsafe {
        libc::getsockopt(
            stream.as_raw_fd(),
            libc::SOL_SOCKET,
            libc::SO_PEERCRED,
            (&mut credentials as *mut libc::ucred).cast(),
            &mut length,
        )
    };
    if result != 0 || length as usize != std::mem::size_of::<libc::ucred>() {
        return Err(Error::new(
            "peer_unavailable",
            "Unix peer identity is unavailable",
        ));
    }
    Ok(credentials.uid)
}
fn disconnected(stream: &UnixStream) -> bool {
    let mut byte = 0u8;
    let count = unsafe {
        libc::recv(
            stream.as_raw_fd(),
            (&mut byte as *mut u8).cast(),
            1,
            libc::MSG_PEEK | libc::MSG_DONTWAIT,
        )
    };
    count == 0
        || (count < 0
            && !matches!(
                std::io::Error::last_os_error().kind(),
                std::io::ErrorKind::WouldBlock | std::io::ErrorKind::Interrupted
            ))
}
fn cancelled(stream: &UnixStream) -> bool {
    STOP.load(Ordering::Relaxed) || disconnected(stream)
}
fn nonblocking(fd: libc::c_int) -> Result<()> {
    unsafe {
        let flags = libc::fcntl(fd, libc::F_GETFL);
        if flags < 0 || libc::fcntl(fd, libc::F_SETFL, flags | libc::O_NONBLOCK) < 0 {
            return Err(unavailable());
        }
    }
    Ok(())
}
fn wait_ready(fd: libc::c_int, events: libc::c_short, cancel: impl Fn() -> bool) -> Result<()> {
    loop {
        if cancel() {
            return Err(interrupted());
        }
        let mut descriptor = libc::pollfd {
            fd,
            events,
            revents: 0,
        };
        let ready = unsafe { libc::poll(&mut descriptor, 1, 100) };
        if ready > 0 {
            if descriptor.revents & libc::POLLNVAL != 0 {
                return Err(unavailable());
            }
            return Ok(());
        }
        if ready < 0 && std::io::Error::last_os_error().kind() != std::io::ErrorKind::Interrupted {
            return Err(unavailable());
        }
    }
}
fn write_bytes(
    writer: &mut (impl Write + AsRawFd),
    bytes: &[u8],
    cancel: impl Fn() -> bool,
) -> Result<()> {
    let mut position = 0;
    while position < bytes.len() {
        if cancel() {
            return Err(interrupted());
        }
        match writer.write(&bytes[position..]) {
            Ok(0) => return Err(unavailable()),
            Ok(n) => position += n,
            Err(e)
                if matches!(
                    e.kind(),
                    std::io::ErrorKind::WouldBlock | std::io::ErrorKind::Interrupted
                ) =>
            {
                wait_ready(writer.as_raw_fd(), libc::POLLOUT, &cancel)?;
            }
            Err(_) => return Err(unavailable()),
        }
    }
    Ok(())
}
fn frame(
    reader: &mut (impl Read + AsRawFd),
    pending: &mut Vec<u8>,
    maximum: usize,
    cancel: impl Fn() -> bool,
) -> Result<Option<Vec<u8>>> {
    let mut chunk = [0; 65536];
    let mut scanned = 0usize;
    loop {
        if cancel() {
            return Err(interrupted());
        }
        if let Some(offset) = pending[scanned..].iter().position(|b| *b == b'\n') {
            let end = scanned + offset;
            if end > maximum {
                return Err(Error::new(
                    "frame_too_large",
                    "JSONL frame exceeds the configured byte extent",
                ));
            }
            return Ok(Some(pending.drain(..=end).collect()));
        }
        scanned = pending.len();
        if pending.len() > maximum {
            return Err(Error::new(
                "frame_too_large",
                "JSONL frame exceeds the configured byte extent",
            ));
        }
        match reader.read(&mut chunk) {
            Ok(0) if pending.is_empty() => return Ok(None),
            Ok(0) => {
                return Err(Error::new(
                    "incomplete_frame",
                    "JSONL stream ended within a frame",
                ));
            }
            Ok(n) => pending.extend_from_slice(&chunk[..n]),
            Err(e)
                if matches!(
                    e.kind(),
                    std::io::ErrorKind::WouldBlock | std::io::ErrorKind::Interrupted
                ) =>
            {
                wait_ready(reader.as_raw_fd(), libc::POLLIN, &cancel)?;
            }
            Err(_) => return Err(unavailable()),
        }
    }
}
struct Runtime {
    child: Child,
    input: Option<ChildStdin>,
    output: ChildStdout,
    pending: Vec<u8>,
}
impl Runtime {
    fn spawn(config: &WorkerConfig) -> Result<Self> {
        let mut child = Command::new(&config.runtime_argv[0])
            .args(&config.runtime_argv[1..])
            .current_dir(&config.runtime_cwd)
            .env_clear()
            .envs(&config.runtime_env)
            .process_group(0)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::inherit())
            .spawn()
            .map_err(|_| unavailable())?;
        let input = child.stdin.take().ok_or_else(unavailable)?;
        let output = child.stdout.take().ok_or_else(unavailable)?;
        let mut runtime = Self {
            child,
            input: Some(input),
            output,
            pending: Vec::new(),
        };
        if nonblocking(runtime.input.as_ref().unwrap().as_raw_fd())
            .and_then(|_| nonblocking(runtime.output.as_raw_fd()))
            .is_err()
        {
            let _ = runtime.stop(config.stop_grace_ms);
            return Err(unavailable());
        }
        Ok(runtime)
    }
    fn exchange(
        &mut self,
        request: &Value,
        config: &WorkerConfig,
        stream: &UnixStream,
    ) -> Result<Value> {
        let mut bytes = serde_json::to_vec(request)?;
        bytes.push(b'\n');
        write_bytes(self.input.as_mut().ok_or_else(unavailable)?, &bytes, || {
            cancelled(stream)
        })?;
        let line = frame(
            &mut self.output,
            &mut self.pending,
            config.max_response_bytes,
            || cancelled(stream),
        )?
        .ok_or_else(unavailable)?;
        let response: Value = serde_json::from_slice(&line)?;
        if !response.is_object()
            || response.get("id") != request.get("id")
            || !matches!(response["status"].as_str(), Some("ok" | "error"))
            || response.get("worker").is_some()
        {
            return Err(Error::new(
                "embedding_protocol_error",
                "Numerical response identity or envelope differs",
            ));
        }
        if response["status"] == "ok"
            && (response["recipe_id"] != config.recipe_id
                || (request["operation"] != "tokenize"
                    && response["dimensions"].as_u64() != Some(config.dimensions as u64))
                || response
                    .get("dimensions")
                    .is_some_and(|d| d.as_u64() != Some(config.dimensions as u64)))
        {
            return Err(Error::new(
                "embedding_recipe_mismatch",
                "Numerical response differs from the configured recipe or dimensions",
            ));
        }
        if response["status"] == "ok" && request["operation"] == "embed" {
            validate_vector_encoding(request, &response, config.dimensions)?;
        }
        if response["status"] == "ok"
            && matches!(request["operation"].as_str(), Some("describe" | "rerank"))
            && response.get("reranker_recipe_id").and_then(Value::as_str)
                != config.reranker_recipe_id.as_deref()
        {
            return Err(Error::new(
                "reranker_recipe_mismatch",
                "Numerical reranker identity differs from the selected worker",
            ));
        }
        Ok(response)
    }
    fn stop(&mut self, grace_ms: u64) -> Result<()> {
        self.input.take();
        let group = -(self.child.id() as i32);
        let alive = || unsafe { libc::kill(group, 0) == 0 };
        if self.child.try_wait()?.is_some() && !alive() {
            return Ok(());
        }
        unsafe {
            libc::kill(group, libc::SIGTERM);
        }
        let started = Instant::now();
        while started.elapsed() < Duration::from_millis(grace_ms) {
            if self.child.try_wait()?.is_some() && !alive() {
                return Ok(());
            }
            pause();
        }
        unsafe {
            libc::kill(group, libc::SIGKILL);
        }
        let started = Instant::now();
        while started.elapsed() < Duration::from_millis(grace_ms) {
            if self.child.try_wait()?.is_some() && !alive() {
                return Err(Error::new(
                    "runtime_cleanup_unresolved",
                    "Adapter required forced termination; its capacity owner must reconcile the independent numerical unit",
                ));
            }
            pause();
        }
        Err(Error::new(
            "runtime_cleanup_unresolved",
            "Numerical adapter exit is unconfirmed; capacity must remain charged",
        ))
    }
}
struct Shared {
    config: WorkerConfig,
    runtime: Mutex<Option<Runtime>>,
    clients: AtomicUsize,
    generation: AtomicU64,
    cleanup_uncertain: AtomicBool,
    lifecycle: Option<lifecycle::Lifecycle>,
}
impl Shared {
    fn unload(&self, runtime: &mut Option<Runtime>) -> Result<()> {
        if let Some(child) = runtime.as_mut() {
            if let Err(error) = child.stop(self.config.stop_grace_ms) {
                self.cleanup_uncertain.store(true, Ordering::Relaxed);
                STOP.store(true, Ordering::Relaxed);
                return Err(error);
            }
        }
        *runtime = None;
        if let Some(lifecycle) = &self.lifecycle {
            lifecycle.set_warm(false);
        }
        Ok(())
    }
    fn execute(&self, mut request: Value, stream: &UnixStream) -> Result<Value> {
        validate_request(&request, &self.config)?;
        let gpu = matches!(
            request["operation"].as_str(),
            Some("embed" | "prewarm" | "rerank")
        );
        if request["operation"] == "prewarm" {
            if let Some(lifecycle) = &self.lifecycle {
                lifecycle.request_warm()?;
            }
        }
        let mut runtime = loop {
            if cancelled(stream) {
                return Err(interrupted());
            }
            match self.runtime.try_lock() {
                Ok(guard) => break guard,
                Err(TryLockError::WouldBlock)
                    if gpu && self.lifecycle.as_ref().is_some_and(|l| l.held()) =>
                {
                    return Ok(pressure_deferred(&request));
                }
                Err(TryLockError::WouldBlock) => pause(),
                Err(TryLockError::Poisoned(_)) => return Err(unavailable()),
            }
        };
        if let Some(lifecycle) = self.lifecycle.as_ref().filter(|l| gpu && l.held()) {
            if request["operation"] != "prewarm" {
                if let Some(id) = lifecycle.productive_predecessor()? {
                    request["productive_successor_of"] = json!(id);
                    let response = self.execute_locked(request, stream, &mut runtime);
                    lifecycle.observe_productive_successor(
                        &id,
                        response.as_ref().is_ok_and(|v| v["status"] == "ok"),
                    )?;
                    return response;
                }
            }
            return Ok(pressure_deferred(&request));
        }
        self.execute_locked(request, stream, &mut runtime)
    }
    fn execute_locked(
        &self,
        request: Value,
        stream: &UnixStream,
        runtime: &mut Option<Runtime>,
    ) -> Result<Value> {
        if runtime.is_none() {
            *runtime = Some(Runtime::spawn(&self.config)?);
            self.generation.fetch_add(1, Ordering::Relaxed);
            let handshake = runtime.as_mut().unwrap().exchange(
                &json!({"id":"worker-handshake","operation":"describe"}),
                &self.config,
                stream,
            );
            match handshake {
                Ok(value) if value["status"] == "ok" => {}
                Ok(mut value) => {
                    self.unload(runtime)?;
                    value["id"] = request["id"].clone();
                    return Ok(value);
                }
                Err(error) => {
                    self.unload(runtime)?;
                    return Err(error);
                }
            }
        }
        let response = runtime
            .as_mut()
            .unwrap()
            .exchange(&request, &self.config, stream);
        match response {
            Ok(mut value) => {
                if let Some(lifecycle) = &self.lifecycle {
                    let warm = if self.config.reranker_recipe_id.is_some() {
                        value["all_models_loaded"] == true
                    } else {
                        request["operation"] == "embed" || value["model_loaded"] == true
                    };
                    if value["status"] == "ok" && warm {
                        lifecycle.set_warm(true);
                    }
                }
                value["worker"] = json!({"instance_id":self.config.instance_id,"productive_work_lifetime":self.lifecycle.is_some(),"runtime_generation":self.generation.load(Ordering::Relaxed),
                    "runtime_pid":runtime.as_ref().unwrap().child.id(),"connected_clients":self.clients.load(Ordering::Relaxed),
                    "max_request_bytes":self.config.max_request_bytes,"max_response_bytes":self.config.max_response_bytes});
                Ok(value)
            }
            Err(error) => {
                self.unload(runtime)?;
                Err(error)
            }
        }
    }
}
fn pressure_deferred(request: &Value) -> Value {
    json!({"status":"error","id":request["id"],"error":{"code":"embedding_pressure_deferred",
        "message":"The selected embedding instance is yielding GPU capacity; its current pressure transition cannot serve this request yet.","retryable":true}})
}
fn validate_request(request: &Value, config: &WorkerConfig) -> Result<()> {
    let object = request
        .as_object()
        .ok_or_else(|| Error::new("invalid_request", "Request must be one JSON object"))?;
    let operation = request["operation"].as_str().unwrap_or("");
    let allowed: &[&str] = match operation {
        "describe" => &["id", "operation"],
        "prewarm" => &[
            "id",
            "operation",
            "recipe_id",
            "dimensions",
            "reranker_recipe_id",
        ],
        "rerank" => &[
            "id",
            "operation",
            "recipe_id",
            "dimensions",
            "reranker_recipe_id",
            "query",
            "texts",
        ],
        "embed" => &[
            "id",
            "operation",
            "kind",
            "texts",
            "recipe_id",
            "recipe",
            "dimensions",
            "vector_encoding",
        ],
        "tokenize" => &[
            "id",
            "operation",
            "kind",
            "texts",
            "recipe_id",
            "recipe",
            "dimensions",
        ],
        _ => {
            return Err(Error::new(
                "operation_not_allowed",
                "Only describe, tokenize, embed, rerank and exact prewarm are available",
            ));
        }
    };
    if object.keys().any(|key| !allowed.contains(&key.as_str()))
        || !request
            .get("id")
            .is_some_and(|v| v.is_null() || v.is_string() || v.is_i64() || v.is_u64())
    {
        return Err(Error::new(
            "invalid_request",
            "Request fields or identity differ from the closed protocol",
        ));
    }
    if request
        .get("vector_encoding")
        .is_some_and(|v| !matches!(v.as_str(), Some("json" | "f32-le-base64")))
    {
        return Err(Error::new(
            "invalid_request",
            "Vector encoding must be explicitly supported by the closed protocol",
        ));
    }
    if operation != "describe"
        && (request["recipe_id"] != config.recipe_id
            || request["dimensions"].as_u64() != Some(config.dimensions as u64))
    {
        return Err(Error::new(
            "embedding_recipe_mismatch",
            "Request must pin the configured recipe and dimensions",
        ));
    }
    if matches!(operation, "rerank" | "prewarm")
        && (request.get("reranker_recipe_id").and_then(Value::as_str)
            != config.reranker_recipe_id.as_deref()
            || (operation == "rerank" && config.reranker_recipe_id.is_none()))
    {
        return Err(Error::new(
            "reranker_recipe_mismatch",
            "Request must bind the selected reranker; no replacement or fallback is allowed",
        ));
    }
    Ok(())
}
fn validate_vector_encoding(request: &Value, response: &Value, dimensions: usize) -> Result<()> {
    let expected = request
        .get("vector_encoding")
        .and_then(Value::as_str)
        .unwrap_or("json");
    let invalid = || {
        Error::new(
            "embedding_protocol_error",
            "Numerical response differs from the selected vector encoding",
        )
    };
    if expected == "json" {
        if response
            .get("vector_encoding")
            .is_some_and(|v| v.as_str() != Some("json"))
            || response.get("vectors_base64").is_some()
            || response.get("vector_count").is_some()
            || response.get("vector_bytes").is_some()
        {
            return Err(invalid());
        }
    } else {
        let count = request["texts"].as_array().ok_or_else(invalid)?.len();
        let bytes = count
            .checked_mul(dimensions)
            .and_then(|n| n.checked_mul(4))
            .ok_or_else(invalid)?;
        let encoded_length = bytes
            .checked_add(2)
            .map(|n| n / 3)
            .and_then(|n| n.checked_mul(4))
            .ok_or_else(invalid)?;
        if response["vector_encoding"] != expected
            || response.get("vectors").is_some()
            || response["vector_count"].as_u64() != Some(count as u64)
            || response["vector_bytes"].as_u64() != Some(bytes as u64)
            || response["vectors_base64"]
                .as_str()
                .is_none_or(|s| s.len() != encoded_length)
        {
            return Err(invalid());
        }
    }
    // The engine decodes and validates the values once. The transport preserves
    // the payload and all numerical metadata without parsing a second vector.
    Ok(())
}
struct Session(Arc<Shared>);
impl Drop for Session {
    fn drop(&mut self) {
        if self.0.clients.fetch_sub(1, Ordering::SeqCst) == 1 {
            if self
                .0
                .lifecycle
                .as_ref()
                .is_some_and(|l| l.wanted() || l.held())
            {
                return;
            }
            if let Ok(mut runtime) = self.0.runtime.lock() {
                if self.0.clients.load(Ordering::SeqCst) == 0
                    && self.0.unload(&mut runtime).is_err()
                {
                    STOP.store(true, Ordering::Relaxed);
                    eprintln!(
                        "runtime_cleanup_unresolved: adapter exit is unconfirmed; retain capacity custody"
                    );
                }
            }
        }
    }
}
fn connection(mut stream: UnixStream, shared: Arc<Shared>) -> Result<()> {
    let _session = Session(shared.clone());
    let mut productive = None;
    stream.set_nonblocking(true)?;
    let mut pending = Vec::new();
    while !STOP.load(Ordering::Relaxed) {
        let line = match frame(
            &mut stream,
            &mut pending,
            shared.config.max_request_bytes,
            || STOP.load(Ordering::Relaxed),
        ) {
            Ok(Some(line)) => line,
            Ok(None) => break,
            Err(error) => {
                if !STOP.load(Ordering::Relaxed) {
                    let mut response = serde_json::to_vec(
                        &json!({"status":"error","id":null,"error":{"code":error.code,"message":error.message}}),
                    )?;
                    response.push(b'\n');
                    let _ = write_bytes(&mut stream, &response, || STOP.load(Ordering::Relaxed));
                }
                break;
            }
        };
        let mut request: Value = match serde_json::from_slice(&line) {
            Ok(value) => value,
            Err(_) => {
                write_bytes(&mut stream, b"{\"status\":\"error\",\"id\":null,\"error\":{\"code\":\"invalid_json\",\"message\":\"Request must be one JSON object per line\"}}\n", || STOP.load(Ordering::Relaxed))?;
                continue;
            }
        };
        let id = request.get("id").cloned().unwrap_or(Value::Null);
        let result = (|| -> Result<Value> {
            if request["operation"] == "finish_productive_work" {
                if request
                    .as_object()
                    .is_none_or(|o| o.len() != 2 || !o.contains_key("id"))
                {
                    return Err(Error::new(
                        "invalid_request",
                        "Ending productive work accepts only the operation and frame identity",
                    ));
                }
                productive.take();
                return Ok(json!({"status":"ok","id":id,"productive_work":false}));
            }
            let mut fresh = false;
            if let Some(marker) = request
                .as_object_mut()
                .and_then(|o| o.remove("productive_operation"))
            {
                if marker != true
                    || !matches!(request["operation"].as_str(), Some("embed" | "rerank"))
                {
                    return Err(Error::new(
                        "invalid_request",
                        "Only actual embedding or reranking may declare continuing productive work",
                    ));
                }
                validate_request(&request, &shared.config)?;
                if productive.is_none() {
                    let lifecycle = shared.lifecycle.as_ref().ok_or_else(|| unavailable())?;
                    productive = Some(lifecycle.begin_work()?);
                    fresh = true;
                }
            }
            let value = shared.execute(request, &stream);
            if fresh && !value.as_ref().is_ok_and(|v| v["status"] == "ok") {
                productive.take();
            }
            value
        })();
        let response = match result {
            Ok(value) => value,
            Err(error) => {
                json!({"status":"error","id":id,"error":{"code":error.code,"message":error.message}})
            }
        };
        let mut bytes = serde_json::to_vec(&response)?;
        bytes.push(b'\n');
        write_bytes(&mut stream, &bytes, || STOP.load(Ordering::Relaxed))?;
    }
    Ok(())
}
struct SocketGuard {
    path: PathBuf,
    inode: u64,
}
impl Drop for SocketGuard {
    fn drop(&mut self) {
        if fs::symlink_metadata(&self.path)
            .is_ok_and(|m| m.file_type().is_socket() && m.ino() == self.inode)
        {
            let _ = fs::remove_file(&self.path);
        }
    }
}
pub fn serve(config_path: &Path) -> Result<()> {
    let config = read_config(config_path)?;
    signals();
    serve_config(config)
}
fn serve_config(config: WorkerConfig) -> Result<()> {
    let parent = config
        .socket_path
        .parent()
        .ok_or_else(|| Error::new("invalid_path", "Socket parent is absent"))?;
    let m = fs::symlink_metadata(parent)?;
    let privileged = unsafe { libc::geteuid() } == 0;
    if privileged {
        for ancestor in parent.ancestors().skip(1) {
            let metadata = fs::symlink_metadata(ancestor)?;
            if !metadata.is_dir() || metadata.uid() != 0 || metadata.mode() & 0o022 != 0 {
                return Err(Error::new(
                    "socket_permissions",
                    "Privileged socket ancestry must be root protected",
                ));
            }
        }
    }
    let peer_group = if privileged {
        let mut entry: libc::passwd = unsafe { std::mem::zeroed() };
        let mut found = std::ptr::null_mut();
        let mut buffer = vec![0u8; 16384];
        let result = unsafe {
            libc::getpwuid_r(
                config.peer_uid,
                &mut entry,
                buffer.as_mut_ptr().cast(),
                buffer.len(),
                &mut found,
            )
        };
        if result != 0 || found.is_null() {
            return Err(Error::new(
                "peer_unavailable",
                "Configured local peer principal is unavailable",
            ));
        }
        entry.pw_gid
    } else {
        unsafe { libc::getegid() }
    };
    let protected = if privileged {
        m.uid() == 0
            && m.gid() == peer_group
            && m.mode() & 0o027 == 0
            && (config.peer_uid == 0 || m.mode() & 0o010 != 0)
    } else {
        config.peer_uid == unsafe { libc::geteuid() }
            && m.uid() == config.peer_uid
            && m.mode() & 0o077 == 0
    };
    if !m.is_dir() || !protected {
        return Err(Error::new(
            "socket_permissions",
            "Socket parent must protect the instance: root-owned0750 in the peer group, or private0700 for the same unprivileged owner",
        ));
    }
    // Never unlink a predecessor's socket based on a failed connection probe.
    let listener = UnixListener::bind(&config.socket_path)?;
    let _guard = SocketGuard {
        path: config.socket_path.clone(),
        inode: fs::symlink_metadata(&config.socket_path)?.ino(),
    };
    if privileged {
        let path = std::ffi::CString::new(config.socket_path.as_os_str().as_encoded_bytes())
            .map_err(|_| Error::new("invalid_path", "Socket path contains NUL"))?;
        if unsafe { libc::chown(path.as_ptr(), 0, peer_group) } != 0 {
            return Err(Error::new(
                "socket_permissions",
                "Socket owner could not be established",
            ));
        }
    }
    fs::set_permissions(
        &config.socket_path,
        fs::Permissions::from_mode(if privileged { 0o660 } else { 0o600 }),
    )?;
    listener.set_nonblocking(true)?;
    let lifecycle = config
        .lifecycle
        .as_ref()
        .map(lifecycle::Lifecycle::open)
        .transpose()?;
    let control = config.lifecycle.as_ref().map(lifecycle::bind).transpose()?;
    let shared = Arc::new(Shared {
        config,
        runtime: Mutex::new(None),
        clients: AtomicUsize::new(0),
        generation: AtomicU64::new(0),
        cleanup_uncertain: AtomicBool::new(false),
        lifecycle,
    });
    let lifecycle_actor = shared.lifecycle.as_ref().map(|_| {
        let owner = shared.clone();
        thread::spawn(move || owner.lifecycle.as_ref().unwrap().run(&owner))
    });
    let mut sessions = Vec::new();
    eprintln!("embedding_worker_ready: private socket configured; numerical model not loaded");
    while !STOP.load(Ordering::Relaxed) {
        if let Some((listener, _)) = &control {
            loop {
                match listener.accept() {
                    Ok((stream, _)) => {
                        if peer_uid(&stream).ok() != Some(0) {
                            continue;
                        }
                        let owner = shared.clone();
                        sessions.push(thread::spawn(move || {
                            if let Err(error) = lifecycle::connection(stream, owner) {
                                eprintln!("embedding_control_closed: {}", error.code);
                            }
                        }));
                    }
                    Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => break,
                    Err(e) if e.kind() == std::io::ErrorKind::Interrupted => continue,
                    Err(_) => {
                        STOP.store(true, Ordering::Relaxed);
                        break;
                    }
                }
            }
        }
        match listener.accept() {
            Ok((stream, _)) => {
                if peer_uid(&stream).ok() != Some(shared.config.peer_uid) {
                    continue;
                }
                shared.clients.fetch_add(1, Ordering::SeqCst);
                let binding = shared.clone();
                sessions.push(thread::spawn(move || {
                    if let Err(error) = connection(stream, binding) {
                        if error.code != "interrupted" {
                            eprintln!("embedding_session_closed: {}", error.code);
                        }
                    }
                }));
            }
            Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => pause(),
            Err(e) if e.kind() == std::io::ErrorKind::Interrupted => {}
            Err(_) => {
                STOP.store(true, Ordering::Relaxed);
            }
        }
        let mut active = Vec::new();
        for session in sessions.drain(..) {
            if session.is_finished() {
                let _ = session.join();
            } else {
                active.push(session);
            }
        }
        sessions = active;
    }
    drop(listener);
    drop(control);
    for session in sessions {
        let _ = session.join();
    }
    if let Some(actor) = lifecycle_actor {
        let _ = actor.join();
    }
    let mut runtime = shared.runtime.lock().map_err(|_| unavailable())?;
    shared.unload(&mut runtime)?;
    if shared.cleanup_uncertain.load(Ordering::Relaxed) {
        return Err(Error::new(
            "runtime_cleanup_unresolved",
            "Adapter cleanup needs capacity-owner reconciliation before another runtime",
        ));
    }
    Ok(())
}

/// The installed SSH principal may invoke only this fixed socket client. EOF
/// means session cancellation, not detached inference; callers keep stdin open
/// until each complete response has arrived, just like EmbeddingProcess.
pub fn client(socket: &Path) -> Result<()> {
    if !socket.is_absolute() {
        return Err(Error::new("invalid_path", "Socket path must be absolute"));
    }
    signals();
    let mut input = UnixStream::connect(socket)?;
    let mut output = input.try_clone()?;
    output.set_nonblocking(true)?;
    let closed = Arc::new(AtomicBool::new(false));
    let writer_closed = closed.clone();
    thread::spawn(move || {
        let mut stdin = std::io::stdin().lock();
        let mut bytes = [0u8; 65536];
        while !STOP.load(Ordering::Relaxed) {
            match stdin.read(&mut bytes) {
                Ok(0) => break,
                Ok(n) => {
                    if write_bytes(&mut input, &bytes[..n], || STOP.load(Ordering::Relaxed))
                        .is_err()
                    {
                        break;
                    }
                }
                Err(e) if e.kind() == std::io::ErrorKind::Interrupted => continue,
                Err(_) => break,
            }
        }
        writer_closed.store(true, Ordering::Relaxed);
        let _ = input.shutdown(std::net::Shutdown::Both);
    });
    nonblocking(libc::STDOUT_FILENO)?;
    let descriptor = unsafe { libc::dup(libc::STDOUT_FILENO) };
    if descriptor < 0 {
        return Err(unavailable());
    }
    let mut stdout = unsafe { fs::File::from_raw_fd(descriptor) };
    let mut bytes = [0u8; 65536];
    while !STOP.load(Ordering::Relaxed) && !closed.load(Ordering::Relaxed) {
        match output.read(&mut bytes) {
            Ok(0) => break,
            Ok(n) => {
                write_bytes(&mut stdout, &bytes[..n], || {
                    STOP.load(Ordering::Relaxed) || closed.load(Ordering::Relaxed)
                })?;
                stdout.flush()?;
            }
            Err(e)
                if matches!(
                    e.kind(),
                    std::io::ErrorKind::WouldBlock | std::io::ErrorKind::Interrupted
                ) =>
            {
                match wait_ready(output.as_raw_fd(), libc::POLLIN, || {
                    STOP.load(Ordering::Relaxed) || closed.load(Ordering::Relaxed)
                }) {
                    Ok(()) => {}
                    Err(_) if STOP.load(Ordering::Relaxed) || closed.load(Ordering::Relaxed) => {
                        break;
                    }
                    Err(error) => return Err(error),
                }
            }
            Err(_) => return Err(unavailable()),
        }
    }
    let _ = output.shutdown(std::net::Shutdown::Both);
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{BufRead, BufReader};

    fn wait_for(mut condition: impl FnMut() -> bool) {
        let deadline = Instant::now() + Duration::from_secs(5);
        while !condition() {
            assert!(Instant::now() < deadline, "bounded fixture did not settle");
            pause();
        }
    }
    fn connect(path: &Path) -> UnixStream {
        wait_for(|| path.exists());
        let stream = UnixStream::connect(path).unwrap();
        stream
            .set_read_timeout(Some(Duration::from_secs(5)))
            .unwrap();
        stream
    }
    fn call(stream: &mut UnixStream, value: Value) -> Value {
        serde_json::to_writer(&mut *stream, &value).unwrap();
        stream.write_all(b"\n").unwrap();
        let mut line = String::new();
        BufReader::new(&mut *stream).read_line(&mut line).unwrap();
        serde_json::from_str(&line).unwrap()
    }
    #[test]
    fn forced_adapter_exit_does_not_establish_capacity_release() {
        let config=WorkerConfig {
            schema_version:"rh.embedding_worker.v1".into(),instance_id:"forced-exit-fixture".into(),socket_path:"/unused".into(),
            peer_uid:unsafe { libc::geteuid() },runtime_argv:vec!["/usr/bin/python3".into(),"-u".into(),"-c".into(),
                "import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);print('ready',flush=True);time.sleep(30)".into()],
            runtime_cwd:"/".into(),runtime_env:BTreeMap::new(),recipe_id:"1".repeat(64),dimensions:2,reranker_recipe_id:None,
            max_request_bytes:4096,max_response_bytes:65536,stop_grace_ms:100,lifecycle:None,
        };
        let mut runtime = Runtime::spawn(&config).unwrap();
        assert_eq!(
            frame(&mut runtime.output, &mut runtime.pending, 64, || false)
                .unwrap()
                .unwrap(),
            b"ready\n"
        );
        assert_eq!(
            runtime.stop(config.stop_grace_ms).unwrap_err().code,
            "runtime_cleanup_unresolved"
        );
        assert!(runtime.child.try_wait().unwrap().is_some());
    }
    #[test]
    fn shared_runtime_metadata_disconnect_recovery_and_last_client_unload() {
        STOP.store(false, Ordering::Relaxed);
        let root = std::env::temp_dir().join(format!(
            "rh-embedding-worker-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir(&root).unwrap();
        fs::set_permissions(&root, fs::Permissions::from_mode(0o700)).unwrap();
        let script = r#"import json,sys,time,os,base64,struct
from pathlib import Path
for line in sys.stdin:
 r=json.loads(line)
 if r.get('texts')==['blocked']:
  Path(os.environ['FIXTURE_BLOCKED']).write_text('entered')
  time.sleep(30)
 value={'status':'ok','id':r['id'],'recipe_id':'1'*64,'dimensions':2,'model_loaded':r['operation']=='embed','metrics':{'preserved':{'tokens':7,'seconds':0.25}}}
 if r['operation']=='describe': value['supported_vector_encodings']=['json','f32-le-base64']
 if r['operation']=='prewarm': value.update(model_loaded=True,prewarm_state='warm')
 if r['operation']=='embed':
  value.update(token_counts=[7],truncated=[False])
  if r.get('vector_encoding')=='f32-le-base64': value.update(vector_encoding='f32-le-base64',vector_count=1,vector_bytes=8,vectors_base64=base64.b64encode(struct.pack('<2f',1.,-0.)).decode())
  else: value['vectors']=[[1.0,0.0]]
 if r['operation']=='tokenize': value.pop('dimensions');value.update(token_counts=[7],truncated=[False])
 print(json.dumps(value),flush=True)
"#;
        let config = WorkerConfig {
            schema_version: "rh.embedding_worker.v1".into(),
            instance_id: "isolated-fixture".into(),
            socket_path: root.join("worker.sock"),
            peer_uid: unsafe { libc::geteuid() },
            runtime_argv: vec![
                "/usr/bin/python3".into(),
                "-u".into(),
                "-c".into(),
                script.into(),
            ],
            runtime_cwd: root.clone(),
            runtime_env: BTreeMap::from([(
                "FIXTURE_BLOCKED".into(),
                root.join("blocked").to_str().unwrap().into(),
            )]),
            recipe_id: "1".repeat(64),
            dimensions: 2,
            reranker_recipe_id: None,
            max_request_bytes: 4096,
            max_response_bytes: 65536,
            stop_grace_ms: 250,
            lifecycle: None,
        };
        // The production entry point additionally requires a root-protected
        // config ancestry. This test exercises the actual Unix peer identity,
        // streams and child lifetime without installing machine configuration.
        let invalid_path = root.join("not-root-protected.json");
        fs::write(&invalid_path, "{}").unwrap();
        assert!(
            matches!(read_config(&invalid_path), Err(error) if error.code == "worker_config_unprotected")
        );
        let socket = config.socket_path.clone();
        let server = thread::spawn(move || serve_config(config));
        let mut first = connect(&socket);
        assert_eq!(peer_uid(&first).unwrap(), unsafe { libc::geteuid() });
        let a = call(&mut first, json!({"id":"same-id","operation":"describe"}));
        assert_eq!(a["worker"]["max_request_bytes"], 4096);
        assert_eq!(a["worker"]["max_response_bytes"], 65536);
        assert_eq!(
            a["supported_vector_encodings"],
            json!(["json", "f32-le-base64"])
        );
        let old_pid = a["worker"]["runtime_pid"].as_i64().unwrap() as i32;
        let warm = call(
            &mut first,
            json!({"id":"warm","operation":"prewarm","recipe_id":"1".repeat(64),"dimensions":2}),
        );
        assert_eq!(warm["prewarm_state"], "warm");
        assert_eq!(warm["model_loaded"], true);
        assert!(warm.get("vectors").is_none());
        let rejected = call(
            &mut first,
            json!({"id":"bad-warm","operation":"prewarm","recipe_id":"1".repeat(64),"dimensions":2,"texts":["not allowed"]}),
        );
        assert_eq!(rejected["error"]["code"], "invalid_request");
        let mut second = connect(&socket);
        let b = call(&mut second, json!({"id":"same-id","operation":"describe"}));
        assert_eq!(a["worker"]["runtime_pid"], b["worker"]["runtime_pid"]);
        let refused = call(
            &mut second,
            json!({"id":2,"operation":"embed","recipe_id":"other","dimensions":2,"kind":"document","texts":["x"]}),
        );
        assert_eq!(refused["error"]["code"], "embedding_recipe_mismatch");
        let refused = call(
            &mut second,
            json!({"id":3,"operation":"describe","command":"arbitrary"}),
        );
        assert_eq!(refused["error"]["code"], "invalid_request");
        let tokenized = call(
            &mut second,
            json!({"id":4,"operation":"tokenize","recipe_id":"1".repeat(64),"dimensions":2,"kind":"document","texts":["x"]}),
        );
        assert_eq!(tokenized["token_counts"], json!([7]));
        assert_eq!(tokenized["metrics"]["preserved"]["seconds"], 0.25);
        let refused = call(
            &mut second,
            json!({"id":"bad-encoding","operation":"embed","recipe_id":"1".repeat(64),"dimensions":2,"kind":"document","texts":["x"],"vector_encoding":"arbitrary"}),
        );
        assert_eq!(refused["error"]["code"], "invalid_request");
        let compact = call(
            &mut second,
            json!({"id":"compact","operation":"embed","recipe_id":"1".repeat(64),"dimensions":2,"kind":"document","texts":["x"],"vector_encoding":"f32-le-base64"}),
        );
        assert_eq!(compact["status"], "ok");
        assert_eq!(compact["vectors_base64"], "AACAPwAAAIA=");
        assert_eq!(compact["vector_bytes"], 8);
        assert_eq!(compact["vector_count"], 1);
        assert!(compact.get("vectors").is_none());
        assert_eq!(compact["metrics"]["preserved"]["seconds"], 0.25);
        assert_eq!(compact["worker"]["runtime_pid"], a["worker"]["runtime_pid"]);
        serde_json::to_writer(&mut first, &json!({"id":"cancel-me","operation":"embed","recipe_id":"1".repeat(64),"dimensions":2,"kind":"document","texts":["blocked"]})).unwrap();
        first.write_all(b"\n").unwrap();
        // Observe entry into the deliberate blocked numerical request before
        // disconnecting; the other client's session remains independently live.
        wait_for(|| root.join("blocked").exists());
        drop(first);
        let recovered = call(
            &mut second,
            json!({"id":5,"operation":"embed","recipe_id":"1".repeat(64),"dimensions":2,"kind":"query","texts":["x"]}),
        );
        assert_eq!(recovered["vectors"], json!([[1.0, 0.0]]));
        assert_eq!(recovered["metrics"]["preserved"]["tokens"], 7);
        assert_eq!(recovered["worker"]["runtime_generation"], 2);
        let new_pid = recovered["worker"]["runtime_pid"].as_i64().unwrap() as i32;
        assert_ne!(old_pid, new_pid);
        wait_for(|| unsafe { libc::kill(old_pid, 0) } != 0);
        drop(second);
        wait_for(|| unsafe { libc::kill(new_pid, 0) } != 0);
        let mut third = connect(&socket);
        let final_response = call(&mut third, json!({"id":6,"operation":"describe"}));
        let final_pid = final_response["worker"]["runtime_pid"].as_i64().unwrap() as i32;
        STOP.store(true, Ordering::Relaxed);
        server.join().unwrap().unwrap();
        wait_for(|| unsafe { libc::kill(final_pid, 0) } != 0);
        assert!(!socket.exists());
        drop(third);
        fs::remove_dir_all(root).unwrap();
    }
}

#[cfg(test)]
mod encoding_tests {
    use super::*;
    #[test]
    fn encoding_mismatch_never_becomes_an_array_fallback() {
        let request = json!({"operation":"embed","texts":["x"],"vector_encoding":"f32-le-base64"});
        let response = json!({"vector_encoding":"f32-le-base64","vector_count":1,"vector_bytes":8,"vectors_base64":"AACAPwAAAIA="});
        assert!(validate_vector_encoding(&request, &response, 2).is_ok());
        for (field, value) in [
            ("vector_encoding", json!("json")),
            ("vector_bytes", json!(4)),
            ("vector_count", json!(2)),
            ("vectors_base64", json!("bad")),
            ("vectors", json!([[1., 0.]])),
        ] {
            let mut bad = response.clone();
            bad[field] = value;
            assert_eq!(
                validate_vector_encoding(&request, &bad, 2)
                    .unwrap_err()
                    .code,
                "embedding_protocol_error"
            );
        }
        let legacy = json!({"vectors":[[1.,0.]]});
        assert!(validate_vector_encoding(&request, &legacy, 2).is_err());
        let legacy_request = json!({"operation":"embed","texts":["x"]});
        assert!(validate_vector_encoding(&legacy_request, &legacy, 2).is_ok());
        assert!(validate_vector_encoding(&legacy_request, &response, 2).is_err());
    }
}

#[cfg(test)]
mod framing_tests {
    use super::*;
    struct Chunks {
        input: std::io::Cursor<Vec<u8>>,
        size: usize,
    }
    impl AsRawFd for Chunks {
        fn as_raw_fd(&self) -> libc::c_int {
            -1
        }
    }
    impl Read for Chunks {
        fn read(&mut self, target: &mut [u8]) -> std::io::Result<usize> {
            let n = target.len().min(self.size);
            self.input.read(&mut target[..n])
        }
    }
    #[test]
    fn readiness_observes_data_and_cancellation_without_a_transfer_sleep() {
        let (mut reader, mut writer) = UnixStream::pair().unwrap();
        reader.set_nonblocking(true).unwrap();
        writer.write_all(b"x").unwrap();
        wait_ready(reader.as_raw_fd(), libc::POLLIN, || false).unwrap();
        let mut byte = [0];
        assert_eq!(reader.read(&mut byte).unwrap(), 1);
        assert_eq!(&byte, b"x");
        assert_eq!(
            wait_ready(reader.as_raw_fd(), libc::POLLIN, || true)
                .unwrap_err()
                .code,
            "interrupted"
        );
        drop(writer);
        wait_ready(reader.as_raw_fd(), libc::POLLIN, || false).unwrap();
        assert_eq!(reader.read(&mut byte).unwrap(), 0);
    }
    #[test]
    fn fragmented_large_frame_preserves_boundary_coalesced_tail_and_eof() {
        let body = "αβγ".repeat(20000).into_bytes();
        let mut bytes = body.clone();
        bytes.extend_from_slice(b"\nsecond\npartial");
        let mut input = Chunks {
            input: std::io::Cursor::new(bytes),
            size: 17,
        };
        let mut pending = Vec::new();
        let first = frame(&mut input, &mut pending, body.len(), || false)
            .unwrap()
            .unwrap();
        assert_eq!(&first[..first.len() - 1], body.as_slice());
        assert_eq!(
            frame(&mut input, &mut pending, body.len(), || false)
                .unwrap()
                .unwrap(),
            b"second\n"
        );
        assert_eq!(
            frame(&mut input, &mut pending, body.len(), || false)
                .unwrap_err()
                .code,
            "incomplete_frame"
        );
        let mut input = Chunks {
            input: std::io::Cursor::new(b"abcd\nnext\n".to_vec()),
            size: usize::MAX,
        };
        let mut pending = Vec::new();
        assert_eq!(
            frame(&mut input, &mut pending, 4, || false)
                .unwrap()
                .unwrap(),
            b"abcd\n"
        );
        assert_eq!(
            frame(&mut input, &mut pending, 4, || false)
                .unwrap()
                .unwrap(),
            b"next\n"
        );
        assert!(
            frame(&mut input, &mut pending, 4, || false)
                .unwrap()
                .is_none()
        );
        let mut input = Chunks {
            input: std::io::Cursor::new(b"abcde\n".to_vec()),
            size: usize::MAX,
        };
        assert_eq!(
            frame(&mut input, &mut Vec::new(), 4, || false)
                .unwrap_err()
                .code,
            "frame_too_large"
        );
    }
}
