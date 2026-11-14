use rh_research_discovery::embeddings::{EmbeddingConfig, EmbeddingProcess};
use rh_research_discovery::{
    Engine, Error, Result, SearchCache, SourceConfig, request_error, usage,
};
use serde_json::{Value, json};
use std::fs;
use std::io::{Read, Write};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{MetadataExt, PermissionsExt};
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;

static STOP: AtomicBool = AtomicBool::new(false);
extern "C" fn stop(_: libc::c_int) {
    STOP.store(true, Ordering::Relaxed);
    rh_research_discovery::STOP_REQUESTED.store(true, Ordering::Relaxed);
}
const READ_OPERATIONS: &[&str] = &["usage", "status", "search", "read", "render_page"];
const ADMIN_OPERATIONS: &[&str] = &[
    "usage",
    "status",
    "ingest_source",
    "has_source",
    "put_embeddings",
    "embed_pending",
    "population_prepare",
    "population_status",
    "population_embed",
    "set_source_state",
    "set_source_current",
    "set_coverage",
    "prepare_original",
    "prewarm",
];

#[derive(Clone)]
struct Binding {
    db: PathBuf,
    sources: Option<SourceConfig>,
    embeddings: Option<Arc<Mutex<EmbeddingProcess>>>,
    embedding_identity: Option<Value>,
    search_cache: Arc<SearchCache>,
}
impl Binding {
    fn engine(&self, writable: bool) -> Result<Engine> {
        let mut engine = Engine::open(&self.db, writable)?;
        engine.use_shared_search_cache(self.search_cache.clone());
        engine
            .use_shared_embedding_process(self.embeddings.clone(), self.embedding_identity.clone());
        if let Some(config) = &self.sources {
            engine.set_source_config(config.clone())?;
        }
        Ok(engine)
    }
}
struct SocketGuard {
    path: PathBuf,
    inode: u64,
}
impl Drop for SocketGuard {
    fn drop(&mut self) {
        if fs::symlink_metadata(&self.path).is_ok_and(|m| m.ino() == self.inode) {
            let _ = fs::remove_file(&self.path);
        }
    }
}
fn bind(path: &Path) -> Result<(UnixListener, SocketGuard)> {
    if !path.is_absolute() {
        return Err(Error::new(
            "invalid_path",
            "Unix socket must have an absolute path",
        ));
    }
    let parent = path
        .parent()
        .ok_or_else(|| Error::new("invalid_path", "Socket parent is absent"))?;
    if parent.metadata()?.permissions().mode() & 0o077 != 0 {
        return Err(Error::new(
            "socket_permissions",
            "Socket directory must be private to its owner",
        ));
    }
    let listener = UnixListener::bind(path)?;
    fs::set_permissions(path, fs::Permissions::from_mode(0o600))?;
    listener.set_nonblocking(true)?;
    let guard = SocketGuard {
        path: path.to_owned(),
        inode: fs::symlink_metadata(path)?.ino(),
    };
    Ok((listener, guard))
}
fn execute(engine: &mut Engine, request: Value, admin: bool) -> Value {
    let allowed = if admin {
        ADMIN_OPERATIONS
    } else {
        READ_OPERATIONS
    };
    if !request
        .get("operation")
        .and_then(Value::as_str)
        .is_some_and(|op| allowed.contains(&op))
    {
        return request_error(
            request.get("id"),
            &Error::new(
                "operation_not_allowed",
                "Operation is not available on this exact discovery endpoint",
            ),
        );
    }
    match engine.execute(request.clone()) {
        Ok(value) => value,
        Err(error) => request_error(request.get("id"), &error),
    }
}
fn connection(mut stream: UnixStream, binding: Binding, admin: bool) -> Result<()> {
    let mut engine = binding.engine(admin)?;
    stream.set_read_timeout(Some(Duration::from_millis(200)))?;
    let mut buffer = Vec::new();
    let mut chunk = [0u8; 65536];
    while !STOP.load(Ordering::Relaxed) {
        match stream.read(&mut chunk) {
            Ok(0) => break,
            Ok(n) => {
                buffer.extend_from_slice(&chunk[..n]);
                while let Some(end) = buffer.iter().position(|b| *b == b'\n') {
                    let line: Vec<u8> = buffer.drain(..=end).collect();
                    let response = match serde_json::from_slice::<Value>(&line) {
                        Ok(request) => execute(&mut engine, request, admin),
                        Err(_) => request_error(
                            None,
                            &Error::new("invalid_json", "Request must be one JSON object per line"),
                        ),
                    };
                    serde_json::to_writer(&mut stream, &response)?;
                    stream.write_all(b"\n")?;
                    stream.flush()?;
                }
            }
            Err(e)
                if matches!(
                    e.kind(),
                    std::io::ErrorKind::WouldBlock
                        | std::io::ErrorKind::TimedOut
                        | std::io::ErrorKind::Interrupted
                ) => {}
            Err(e) => return Err(e.into()),
        }
    }
    Ok(())
}
fn stdio(mut engine: Engine, admin: bool) -> Result<()> {
    let mut input = std::io::stdin();
    let mut output = std::io::stdout();
    let mut buffer = Vec::new();
    let mut chunk = [0u8; 65536];
    while !STOP.load(Ordering::Relaxed) {
        let mut descriptor = libc::pollfd {
            fd: input.as_raw_fd(),
            events: libc::POLLIN,
            revents: 0,
        };
        let ready = unsafe { libc::poll(&mut descriptor, 1, 200) };
        if ready < 0 {
            if std::io::Error::last_os_error().kind() == std::io::ErrorKind::Interrupted {
                continue;
            }
            return Err(Error::new("io_error", "Discovery input polling failed"));
        }
        if ready == 0 {
            continue;
        }
        let n = input.read(&mut chunk)?;
        if n == 0 {
            break;
        }
        buffer.extend_from_slice(&chunk[..n]);
        while let Some(end) = buffer.iter().position(|b| *b == b'\n') {
            let line: Vec<u8> = buffer.drain(..=end).collect();
            let response = match serde_json::from_slice::<Value>(&line) {
                Ok(request) => execute(&mut engine, request, admin),
                Err(_) => request_error(
                    None,
                    &Error::new("invalid_json", "Request must be one JSON object per line"),
                ),
            };
            serde_json::to_writer(&mut output, &response)?;
            output.write_all(b"\n")?;
            output.flush()?;
        }
    }
    Ok(())
}
fn arg(args: &[String], key: &str) -> Result<Option<String>> {
    let positions = args
        .iter()
        .enumerate()
        .filter(|(_, v)| v.as_str() == key)
        .map(|(i, _)| i)
        .collect::<Vec<_>>();
    if positions.len() > 1 {
        return Err(Error::new("invalid_arguments", "Duplicate option"));
    }
    positions
        .first()
        .map(|i| {
            args.get(i + 1)
                .filter(|s| !s.starts_with("--"))
                .cloned()
                .ok_or_else(|| Error::new("invalid_arguments", "Option requires a value"))
        })
        .transpose()
}
fn run() -> Result<()> {
    let args = std::env::args().skip(1).collect::<Vec<_>>();
    if args.is_empty() || matches!(args[0].as_str(), "usage" | "--help" | "-h") {
        let data = usage();
        if arg(&args, "--format")?.as_deref() == Some("json") {
            println!("{data}");
        } else {
            println!(
                "{}\n\n{}",
                data["purpose"].as_str().unwrap(),
                serde_json::to_string_pretty(&data)?
            );
        }
        return Ok(());
    }
    if args[0] != "serve" {
        return Err(Error::new("invalid_arguments", "Use usage or serve"));
    }
    let database = PathBuf::from(
        arg(&args, "--database")?
            .ok_or_else(|| Error::new("invalid_arguments", "--database is required"))?,
    );
    let writable = args.iter().any(|v| v == "--writable");
    let socket = arg(&args, "--socket")?;
    let admin_socket = arg(&args, "--admin-socket")?;
    let prewarm = args.iter().any(|v| v == "--prewarm");
    if prewarm && (socket.is_none() || arg(&args, "--embedding-config")?.is_none()) {
        return Err(Error::new(
            "invalid_arguments",
            "--prewarm requires a daemon socket and selected embedding configuration",
        ));
    }
    if admin_socket.is_some() && (!writable || socket.is_none()) {
        return Err(Error::new(
            "invalid_arguments",
            "--admin-socket requires --writable and a separate --socket",
        ));
    }
    if writable && socket.is_some() && admin_socket.is_none() {
        return Err(Error::new(
            "invalid_arguments",
            "A writable daemon requires a separate private --admin-socket",
        ));
    }
    if socket.is_some() && socket == admin_socket {
        return Err(Error::new(
            "invalid_arguments",
            "Read and administrative sockets must differ",
        ));
    }
    let mut engine = Engine::open(&database, writable)?;
    if let Some(path) = arg(&args, "--source-config")? {
        let config: SourceConfig = serde_json::from_reader(fs::File::open(path)?)?;
        engine.set_source_config(config)?;
    }
    if let Some(path) = arg(&args, "--embedding-config")? {
        let config: EmbeddingConfig = serde_json::from_reader(fs::File::open(path)?)?;
        engine.set_embedding_process(config)?;
    }
    unsafe {
        libc::signal(libc::SIGTERM, stop as *const () as libc::sighandler_t);
        libc::signal(libc::SIGINT, stop as *const () as libc::sighandler_t);
    }
    if let Some(path) = socket {
        let binding = Binding {
            db: database,
            sources: engine.source_config(),
            embeddings: engine.shared_embedding_process(),
            embedding_identity: engine.embedding_identity(),
            search_cache: engine.shared_search_cache(),
        };
        let (reader, reader_guard) = bind(Path::new(&path))?;
        let administrative = admin_socket
            .as_ref()
            .map(|path| bind(Path::new(path)))
            .transpose()?;
        let mut workers = Vec::new();
        if prewarm {
            let selected = binding.clone();
            workers.push(thread::spawn(move || {
                match selected.engine(false).and_then(|engine| engine.prewarm()) {
                    Ok(result) => eprintln!("discovery_prewarm: {result}"),
                    Err(error) => eprintln!("discovery_prewarm_error: {}", error.code),
                }
            }));
        }
        while !STOP.load(Ordering::Relaxed) {
            for (listener, admin) in std::iter::once((&reader, false)).chain(
                administrative
                    .as_ref()
                    .map(|(listener, _)| (listener, true)),
            ) {
                loop {
                    match listener.accept() {
                        Ok((stream, _)) => {
                            let binding = binding.clone();
                            workers.push(thread::spawn(move || {
                                if let Err(e) = connection(stream, binding, admin) {
                                    eprintln!("discovery_connection: {}", e.code);
                                }
                            }));
                        }
                        Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => break,
                        Err(e) => return Err(e.into()),
                    }
                }
            }
            let mut i = 0;
            while i < workers.len() {
                if workers[i].is_finished() {
                    let handle = workers.swap_remove(i);
                    let _ = handle.join();
                } else {
                    i += 1;
                }
            }
            thread::sleep(Duration::from_millis(20));
        }
        // Existing bounded indexing transactions finish; no new requests enter.
        drop(reader_guard);
        drop(administrative);
        for handle in workers {
            let _ = handle.join();
        }
        Ok(())
    } else {
        stdio(engine, writable)
    }
}
fn main() {
    if let Err(error) = run() {
        println!(
            "{}",
            json!({"status":"error","error":{"code":error.code,"message":error.message}})
        );
        std::process::exit(1);
    }
}
