use rh_research_discovery::embeddings::{EmbeddingConfig, EmbeddingProcess, ProductiveOperation};
use rh_research_discovery::{
    Engine, Error, Result, SearchCache, SourceConfig, request_error, usage,
};
use serde_json::{Value, json};
use std::borrow::Cow;
use std::fs;
use std::io::{BufWriter, ErrorKind, Read, Write};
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
const READ_OPERATIONS: &[&str] = &[
    "usage",
    "status",
    "search",
    "read",
    "external_source_headers",
    "render_page",
];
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
fn bind(path: &Path, reader_group: Option<u32>) -> Result<(UnixListener, SocketGuard)> {
    if !path.is_absolute() {
        return Err(Error::new(
            "invalid_path",
            "Unix socket must have an absolute path",
        ));
    }
    let parent = path
        .parent()
        .ok_or_else(|| Error::new("invalid_path", "Socket parent is absent"))?;
    let directory = parent.symlink_metadata()?;
    let permissions = directory.permissions().mode() & 0o7777;
    if let Some(group) = reader_group {
        if parent.canonicalize()? != parent
            || !directory.is_dir()
            || directory.uid() != unsafe { libc::geteuid() }
            || directory.gid() != group
            || permissions != 0o2750
        {
            return Err(Error::new(
                "socket_permissions",
                "Explicit reader group requires an owned exact setgid2750 directory with that group",
            ));
        }
    } else if permissions & 0o077 != 0 {
        return Err(Error::new(
            "socket_permissions",
            "Socket directory must be private to its owner",
        ));
    }
    let listener = UnixListener::bind(path)?;
    let guard = SocketGuard {
        path: path.to_owned(),
        inode: fs::symlink_metadata(path)?.ino(),
    };
    if let Some(group) = reader_group {
        if fs::symlink_metadata(path)?.gid() != group {
            return Err(Error::new(
                "socket_permissions",
                "Reader socket did not inherit its selected group",
            ));
        }
    }
    fs::set_permissions(
        path,
        fs::Permissions::from_mode(if reader_group.is_some() { 0o660 } else { 0o600 }),
    )?;
    listener.set_nonblocking(true)?;
    Ok((listener, guard))
}
fn execute(
    engine: &mut Engine,
    request: Value,
    admin: bool,
    on_binding: Option<&mut dyn FnMut(Value) -> Result<()>>,
) -> Value {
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
    let id = request.get("id").cloned();
    match engine.execute_with_search_binding(request, on_binding) {
        Ok(value) => value,
        Err(error) => request_error(id.as_ref(), &error),
    }
}

fn send_line(stream: &mut UnixStream, response: &Value) -> std::io::Result<()> {
    // Coalesce JSON tokens into socket writes without copying the entire
    // result. Flush each line, including the advance notification, separately.
    let mut out = BufWriter::new(stream);
    serde_json::to_writer(&mut out, response)?;
    out.write_all(b"\n")?;
    out.flush()
}

// Keep only the unfinished suffix between reads. In particular a large
// capture may span thousands of chunks. Rescanning its prefix for a newline
// on every read makes receiving that one record quadratic in its size.
fn frames<'a>(
    pending: &'a mut Vec<u8>,
    chunk: &'a [u8],
) -> impl Iterator<Item = Cow<'a, [u8]>> + 'a {
    chunk.split_inclusive(|&b| b == b'\n').filter_map(|part| {
        if !part.ends_with(b"\n") {
            pending.extend_from_slice(part);
            None
        } else if pending.is_empty() {
            Some(Cow::Borrowed(part))
        } else {
            pending.extend_from_slice(part);
            Some(Cow::Owned(std::mem::take(pending)))
        }
    })
}

fn connection(mut stream: UnixStream, binding: Binding, admin: bool) -> Result<()> {
    let mut engine = binding.engine(admin)?;
    if !admin {
        engine.bind_reader(&stream)?;
    }
    let mut population_work = None;
    stream.set_read_timeout(Some(Duration::from_millis(200)))?;
    let mut buffer = Vec::new();
    let mut chunk = [0u8; 65536];
    let mut announced = false;
    while !STOP.load(Ordering::Relaxed) {
        match stream.read(&mut chunk) {
            Ok(0) => break,
            Ok(n) => {
                for line in frames(&mut buffer, &chunk[..n]) {
                    if STOP.load(Ordering::Relaxed) {
                        return Ok(());
                    }
                    announced = false;
                    let response = match serde_json::from_slice::<Value>(&line) {
                        Ok(request) => {
                            let continued = admin
                                && request["operation"] == "embed_pending"
                                && request["population_continues"] == true;
                            if !continued && request["operation"] != "embed_pending" {
                                population_work.take();
                            }
                            if continued && population_work.is_none() {
                                population_work =
                                    ProductiveOperation::begin(engine.shared_embedding_process())?;
                            }
                            let reply = if !admin && request["announce_selection"] == true {
                                execute(
                                    &mut engine,
                                    request,
                                    false,
                                    Some(&mut |value| {
                                        send_line(&mut stream, &value)?;
                                        announced = true;
                                        Ok(())
                                    }),
                                )
                            } else {
                                execute(&mut engine, request, admin, None)
                            };
                            if !continued || reply["status"] != "ok" || reply["remaining"] == 0 {
                                population_work.take();
                            }
                            reply
                        }
                        Err(_) => {
                            population_work.take();
                            request_error(
                                None,
                                &Error::new(
                                    "invalid_json",
                                    "Request must be one JSON object per line",
                                ),
                            )
                        }
                    };
                    if let Err(error) = send_line(&mut stream, &response) {
                        // Core can detach after obtaining a binding. Finished
                        // rankings still serve pinned follow-up requests.
                        if announced
                            && matches!(
                                error.kind(),
                                ErrorKind::BrokenPipe | ErrorKind::ConnectionReset
                            )
                        {
                            return Ok(());
                        }
                        return Err(error.into());
                    }
                }
            }
            Err(e) if announced && e.kind() == ErrorKind::ConnectionReset => break,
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
        for line in frames(&mut buffer, &chunk[..n]) {
            let response = match serde_json::from_slice::<Value>(&line) {
                Ok(request) => execute(&mut engine, request, admin, None),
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
    if args[0] == "fork-index" {
        let permitted = [
            "--source",
            "--destination",
            "--progress-log",
            "--expected-index-id",
            "--expected-generation",
            "--pages-per-step",
            "--format",
        ];
        if (args.len() - 1) % 2 != 0
            || args[1..]
                .chunks(2)
                .any(|pair| !permitted.contains(&pair[0].as_str()))
        {
            return Err(Error::new(
                "invalid_arguments",
                "Unknown or incomplete fork-index option; read usage",
            ));
        }
        let required = |key: &str| {
            arg(&args, key)?
                .ok_or_else(|| Error::new("invalid_arguments", &format!("{key} is required")))
        };
        let format = arg(&args, "--format")?.unwrap_or_else(|| "text".into());
        if !matches!(format.as_str(), "text" | "json") {
            return Err(Error::new(
                "invalid_arguments",
                "Format must be text or json",
            ));
        }
        let options = rh_research_discovery::fork::ForkOptions {
            source: required("--source")?.into(),
            destination: required("--destination")?.into(),
            progress_log: required("--progress-log")?.into(),
            expected_index_id: required("--expected-index-id")?,
            expected_generation: required("--expected-generation")?.parse().map_err(|_| {
                Error::new(
                    "invalid_arguments",
                    "Expected generation must be an integer",
                )
            })?,
            pages_per_step: arg(&args, "--pages-per-step")?
                .unwrap_or_else(|| "4096".into())
                .parse()
                .map_err(|_| {
                    Error::new(
                        "invalid_arguments",
                        "Copy step pages must be a positive integer",
                    )
                })?,
        };
        unsafe {
            libc::signal(libc::SIGTERM, stop as *const () as libc::sighandler_t);
            libc::signal(libc::SIGINT, stop as *const () as libc::sighandler_t);
        }
        rh_research_discovery::fork::fork_index(
            &options,
            || STOP.load(Ordering::Relaxed),
            |event| {
                if format == "json" {
                    println!("{event}");
                } else {
                    println!(
                        "{}: copied={} remaining={} total={} pages; {}",
                        event["state"].as_str().unwrap_or("unknown"),
                        event["copied_pages"],
                        event["remaining_pages"],
                        event["total_pages"],
                        event
                    );
                }
                std::io::stdout().flush()?;
                Ok(())
            },
        )?;
        return Ok(());
    }
    if args[0] != "serve" {
        return Err(Error::new(
            "invalid_arguments",
            "Use usage, serve or fork-index",
        ));
    }
    let database = PathBuf::from(
        arg(&args, "--database")?
            .ok_or_else(|| Error::new("invalid_arguments", "--database is required"))?,
    );
    let writable = args.iter().any(|v| v == "--writable");
    let socket = arg(&args, "--socket")?;
    let admin_socket = arg(&args, "--admin-socket")?;
    let reader_group = arg(&args, "--reader-group")?
        .map(|value| {
            value.parse::<u32>().map_err(|_| {
                Error::new(
                    "invalid_arguments",
                    "Reader group must be an exact numeric GID",
                )
            })
        })
        .transpose()?;
    if reader_group.is_some() && socket.is_none() {
        return Err(Error::new(
            "invalid_arguments",
            "Reader group requires a daemon reader socket",
        ));
    }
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
        let (reader, reader_guard) = bind(Path::new(&path), reader_group)?;
        let administrative = admin_socket
            .as_ref()
            .map(|path| bind(Path::new(path), None))
            .transpose()?;
        let listeners: Vec<_> = std::iter::once((&reader, false))
            .chain(
                administrative
                    .as_ref()
                    .map(|(listener, _)| (listener, true)),
            )
            .collect();
        let mut descriptors: Vec<_> = listeners
            .iter()
            .map(|(listener, _)| libc::pollfd {
                fd: listener.as_raw_fd(),
                events: libc::POLLIN,
                revents: 0,
            })
            .collect();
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
            // Wake immediately for either endpoint. The idle timeout bounds
            // reaping and shutdown even if SIGTERM reaches a different thread.
            // SAFETY: the array and both listeners remain live for this call.
            let ready = unsafe {
                libc::poll(
                    descriptors.as_mut_ptr(),
                    descriptors.len() as libc::nfds_t,
                    20,
                )
            };
            if ready < 0 {
                let error = std::io::Error::last_os_error();
                if error.kind() == ErrorKind::Interrupted {
                    continue;
                }
                return Err(error.into());
            }
            // Service both ready queues before polling again. A backlogged
            // listener stays readable and cannot starve the other endpoint.
            for (&(listener, admin), descriptor) in listeners.iter().zip(&descriptors) {
                if descriptor.revents == 0 || STOP.load(Ordering::Relaxed) {
                    continue;
                }
                if descriptor.revents & libc::POLLIN == 0 {
                    return Err(Error::new("io_error", "Discovery listener failed"));
                }
                match listener.accept() {
                    Ok((stream, _)) => {
                        let binding = binding.clone();
                        workers.push(thread::spawn(move || {
                            if let Err(e) = connection(stream, binding, admin) {
                                eprintln!("discovery_connection: {}", e.code);
                            }
                        }));
                    }
                    Err(e)
                        if matches!(e.kind(), ErrorKind::Interrupted | ErrorKind::WouldBlock) => {}
                    Err(e) => return Err(e.into()),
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

#[cfg(test)]
mod socket_tests {
    use super::*;
    use std::sync::atomic::AtomicU64;
    static SERIAL: AtomicU64 = AtomicU64::new(0);
    #[test]
    fn fragmented_input_preserves_boundaries_and_unterminated_suffix() {
        let wire = "{\"id\":\"π😃\"}\r\n\nbad\n{\"k\":1}\ntrailing".as_bytes();
        for size in 1..=wire.len() {
            let mut pending = Vec::new();
            let mut seen = Vec::new();
            for chunk in wire.chunks(size) {
                for line in frames(&mut pending, chunk) {
                    seen.push(line.into_owned());
                }
            }
            assert_eq!(seen.len(), 4);
            assert_eq!(seen[0], "{\"id\":\"π😃\"}\r\n".as_bytes());
            assert_eq!(seen[1], b"\n");
            assert_eq!(seen[2], b"bad\n");
            assert_eq!(seen[3], b"{\"k\":1}\n");
            assert_eq!(pending, b"trailing");
        }
    }

    #[test]
    fn large_frame_moves_once_and_releases_its_storage() {
        let mut pending = Vec::new();
        let chunk = vec![b'x'; 65536];
        for _ in 0..64 {
            assert!(frames(&mut pending, &chunk).next().is_none());
        }
        {
            let mut complete = frames(&mut pending, b"y\nnext\n");
            let line = complete.next().unwrap();
            assert!(matches!(line, Cow::Owned(_)));
            assert_eq!(line.len(), 64 * chunk.len() + 2);
            assert!(line.ends_with(b"xy\n"));
            let next = complete.next().unwrap();
            assert!(matches!(next, Cow::Borrowed(_)));
            assert_eq!(next.as_ref(), b"next\n");
            assert!(complete.next().is_none());
        }
        assert_eq!(pending.capacity(), 0);
    }

    struct Directory(PathBuf);
    impl Directory {
        fn new() -> Self {
            let p = std::env::temp_dir().join(format!(
                "rh-reader-group-{}-{}",
                std::process::id(),
                SERIAL.fetch_add(1, Ordering::Relaxed)
            ));
            fs::create_dir(&p).unwrap();
            fs::set_permissions(&p, fs::Permissions::from_mode(0o700)).unwrap();
            Self(p)
        }
    }
    impl Drop for Directory {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }
    #[test]
    fn explicit_reader_group_uses_inherited_gid_and_restricted_mode() {
        let dir = Directory::new();
        fs::set_permissions(&dir.0, fs::Permissions::from_mode(0o2750)).unwrap();
        let group = dir.0.metadata().unwrap().gid();
        let socket = dir.0.join("reader.sock");
        let (_listener, guard) = bind(&socket, Some(group)).unwrap();
        let metadata = socket.metadata().unwrap();
        assert_eq!(metadata.gid(), group);
        assert_eq!(metadata.permissions().mode() & 0o777, 0o660);
        UnixStream::connect(&socket).unwrap();
        drop(guard);
        assert!(!socket.exists());
    }
    #[test]
    fn group_access_needs_exact_selection_and_never_applies_to_private_admin() {
        let dir = Directory::new();
        let group = dir.0.metadata().unwrap().gid();
        let socket = dir.0.join("reader.sock");
        for mode in [0o700, 0o750, 0o2770, 0o2755] {
            fs::set_permissions(&dir.0, fs::Permissions::from_mode(mode)).unwrap();
            assert!(matches!(bind(&socket,Some(group)),Err(e) if e.code=="socket_permissions"));
            assert!(!socket.exists());
        }
        fs::set_permissions(&dir.0, fs::Permissions::from_mode(0o2750)).unwrap();
        assert!(
            matches!(bind(&socket,Some(group.wrapping_add(1))),Err(e) if e.code=="socket_permissions")
        );
        assert!(matches!(bind(&socket,None),Err(e) if e.code=="socket_permissions"));
        fs::set_permissions(&dir.0, fs::Permissions::from_mode(0o700)).unwrap();
        let (_listener, _guard) = bind(&socket, None).unwrap();
        assert_eq!(
            socket.metadata().unwrap().permissions().mode() & 0o777,
            0o600
        );
    }
}
