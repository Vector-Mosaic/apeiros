//! Explicit deployment fork of a derived index, not a scientific or backup service.
use crate::{Engine, Error, Result, sha256, sqlite::Db};
use serde_json::{Value, json};
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::time::{Instant, SystemTime, UNIX_EPOCH};

pub struct ForkOptions {
    pub source: PathBuf,
    pub destination: PathBuf,
    pub progress_log: PathBuf,
    pub expected_index_id: String,
    pub expected_generation: i64,
    /// Work per SQLite copy step, not a throughput limit.
    pub pages_per_step: i32,
}

fn private_parent(path: &Path) -> Result<()> {
    let parent = path
        .parent()
        .ok_or_else(|| Error::new("invalid_path", "Path has no parent"))?;
    if !path.is_absolute()
        || parent.canonicalize()? != parent
        || parent.metadata()?.permissions().mode() & 0o077 != 0
        || path.file_name().is_none()
    {
        return Err(Error::new(
            "invalid_path",
            "Fork paths need exact absolute private parent directories",
        ));
    }
    Ok(())
}

fn suffix(path: &Path, value: &str) -> PathBuf {
    let mut name = path.as_os_str().to_owned();
    name.push(value);
    PathBuf::from(name)
}

fn absent(path: &Path) -> Result<()> {
    match path.symlink_metadata() {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(e) => Err(e.into()),
        Ok(_) => Err(Error::new(
            "index_fork_target_exists",
            "Fork output or partial already exists; reconcile it without overwriting",
        )),
    }
}

struct Snapshot<'a>(&'a Db);
impl Drop for Snapshot<'_> {
    fn drop(&mut self) {
        let _ = self.0.exec("ROLLBACK");
    }
}

struct Progress<F> {
    log: File,
    started: Instant,
    emit: F,
}
impl<F: FnMut(&Value) -> Result<()>> Progress<F> {
    fn record(&mut self, mut value: Value) -> Result<()> {
        value["elapsed_seconds"] = self.started.elapsed().as_secs_f64().into();
        value["unix_seconds"] = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_err(|_| Error::new("clock_error", "System time predates Unix epoch"))?
            .as_secs()
            .into();
        serde_json::to_writer(&mut self.log, &value)?;
        self.log.write_all(b"\n")?;
        self.log.sync_data()?;
        (self.emit)(&value)
    }
}

/// One fixed source snapshot. Cancellation leaves an unpublished, non-resumable
/// partial: the bounded recovery is a fresh complete copy, never partial adoption.
/// The caller must establish sub-hour feasibility before a substantial full copy.
pub fn fork_index<F, S>(options: &ForkOptions, mut stopped: S, emit: F) -> Result<Value>
where
    F: FnMut(&Value) -> Result<()>,
    S: FnMut() -> bool,
{
    if options.pages_per_step <= 0
        || options.expected_generation < 0
        || options.expected_index_id.len() != 64
        || !options
            .expected_index_id
            .bytes()
            .all(|c| c.is_ascii_hexdigit())
    {
        return Err(Error::new(
            "invalid_arguments",
            "Fork requires an exact index/generation and positive copy-step pages",
        ));
    }
    private_parent(&options.destination)?;
    private_parent(&options.progress_log)?;
    let partial = suffix(&options.destination, ".fork-partial");
    if options.progress_log == partial
        || options.progress_log == options.destination
        || options.source.canonicalize()? != options.source
        || !options.source.metadata()?.is_file()
    {
        return Err(Error::new(
            "invalid_path",
            "Fork requires distinct exact regular-file paths",
        ));
    }
    for path in [&options.destination, &partial, &options.progress_log] {
        absent(path)?;
    }
    for extension in ["-wal", "-shm", "-journal"] {
        absent(&suffix(&options.destination, extension))?;
        absent(&suffix(&partial, extension))?;
    }
    let source = Engine::open(&options.source, false)?;
    source.db.exec("BEGIN")?;
    let _snapshot = Snapshot(&source.db);
    // First read establishes the SQLite snapshot before concurrent writes occur.
    let identity = source
        .db
        .rows("SELECT value FROM meta WHERE key='index_id'", &[])?;
    let source_id = identity[0][0].text()?.to_owned();
    let generation = source.generation()?;
    if source_id != options.expected_index_id || generation != options.expected_generation {
        return Err(Error::new(
            "index_fork_source_changed",
            "Source index or generation differs from the selected fork input",
        ));
    }
    let pages = source.db.scalar("PRAGMA page_count", &[])?;
    let page_size = source.db.scalar("PRAGMA page_size", &[])?;
    let source_bytes = pages
        .checked_mul(page_size)
        .ok_or_else(|| Error::new("index_corrupt", "Source page extent overflows"))?;
    if pages <= 0 || page_size <= 0 {
        return Err(Error::new("index_corrupt", "Source page extent is invalid"));
    }
    let mut random = [0u8; 32];
    File::open("/dev/urandom")?.read_exact(&mut random)?;
    let new_id = sha256(&random);
    let source_identity = source.index_file_identity;
    let log = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&options.progress_log)?;
    let mut progress = Progress {
        log,
        started: Instant::now(),
        emit,
    };
    let mut copied = 0i64;
    let mut published = false;
    let provenance = json!({"schema":"rh.discovery_index_fork.v1", "source_index_id":source_id,
        "source_generation":generation,"index_id":new_id,"source_pages":pages,"page_size":page_size,
        "source_bytes":source_bytes,"source_device":source_identity.0,"source_inode":source_identity.1,
        "meaning":"Consistent derived-index fork; inherited sources, vectors and completion records retain their original meaning. No scientific state or original files transferred."});
    let result = (|| {
        progress.record(
            json!({"state":"started","source":options.source,"destination":options.destination,
            "partial":partial,"provenance":provenance,"total_pages":pages,"copied_pages":0,
            "remaining_pages":pages,"page_size":page_size,"restartable_partial":false,
            "maximum_repeated_copy_pages":pages}),
        )?;
        OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&partial)?
            .sync_all()?;
        File::open(partial.parent().unwrap())?.sync_all()?;
        let target = Db::open(&partial, true)?;
        let target_identity = {
            let m = partial.metadata()?;
            (m.dev(), m.ino())
        };
        let mut backup = target.backup_from(&source.db)?;
        loop {
            if stopped() {
                return Err(Error::new(
                    "index_fork_stopped",
                    "Fork stopped; unpublished partial is not a usable or resumable index",
                ));
            }
            let step = backup.step(options.pages_per_step)?;
            if step.total != pages || step.remaining < 0 || step.remaining > pages {
                return Err(Error::new(
                    "index_fork_snapshot_changed",
                    "SQLite copy extent differs from its held source snapshot",
                ));
            }
            copied = pages - step.remaining;
            progress.record(json!({"state":"copying","total_pages":pages,"copied_pages":copied,
                "remaining_pages":step.remaining,"page_size":page_size,"copied_bytes":copied*page_size}))?;
            if step.complete {
                break;
            }
        }
        backup.finish()?;
        if stopped() {
            return Err(Error::new(
                "index_fork_stopped",
                "Fork stopped before publication; partial remains unpublished",
            ));
        }
        let metadata = options.source.metadata()?;
        if (metadata.dev(), metadata.ino()) != source_identity {
            return Err(Error::new(
                "index_fork_source_changed",
                "Source pathname changed during its held snapshot",
            ));
        }
        // Materialize a standalone main file before publishing any reader path.
        let mode = target.rows("PRAGMA journal_mode=DELETE", &[])?;
        if mode[0][0].text()? != "delete" {
            return Err(Error::new(
                "index_fork_finalize_failed",
                "Fork did not enter standalone journal mode",
            ));
        }
        target.exec("BEGIN IMMEDIATE")?;
        target.run(
            "UPDATE meta SET value=? WHERE key='index_id'",
            &[new_id.clone().into()],
        )?;
        target.run(
            "INSERT INTO meta(key,value) VALUES(?,?)",
            &[
                format!("fork_provenance:{new_id}").into(),
                serde_json::to_string(&provenance)?.into(),
            ],
        )?;
        target.exec("COMMIT")?;
        drop(target);
        for extension in ["-wal", "-shm", "-journal"] {
            absent(&suffix(&partial, extension))?;
        }
        let m = partial.metadata()?;
        if (m.dev(), m.ino()) != target_identity {
            return Err(Error::new(
                "index_fork_target_changed",
                "Fork partial pathname changed during preparation",
            ));
        }
        File::open(&partial)?.sync_all()?;
        // Same-directory hard link is atomic and refuses an existing destination.
        // The copied SQLite connection is closed and has no sidecars at this point.
        fs::hard_link(&partial, &options.destination)?;
        published = true;
        File::open(options.destination.parent().unwrap())?.sync_all()?;
        fs::remove_file(&partial)?;
        File::open(options.destination.parent().unwrap())?.sync_all()?;
        let complete = json!({"state":"complete","status":"ok","destination":options.destination,
            "index_id":new_id,"generation":generation,"provenance":provenance,"total_pages":pages,
            "copied_pages":pages,"remaining_pages":0,"bytes":m.len(),"published":true,
            "original_files_transferred":false,"scientific_writes":false});
        progress.record(complete.clone())?;
        Ok(complete)
    })();
    if let Err(error) = &result {
        let _ = progress.record(json!({"state":if error.code=="index_fork_stopped" {"stopped"} else {"failed"},
            "error_code":error.code,"destination":options.destination,"partial":partial,
            "published":published,"total_pages":pages,"copied_pages":copied,"remaining_pages":pages-copied,
            "restartable_partial":false,"maximum_repeated_copy_pages":pages,
            "recovery":"Inspect this exact operation. An unpublished partial cannot be resumed/adopted; reconcile its ownership before an explicit fresh full copy. If published=true, inspect the installed index and provenance rather than retrying."}));
    }
    result
}
