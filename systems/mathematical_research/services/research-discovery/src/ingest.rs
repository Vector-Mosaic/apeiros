//! Source-preserving literature preparation. This module never writes scientific
//! state: its receipts and row joins are disposable, resumable derived work.
use crate::Engine;
use crate::sqlite::{Cell, Db};
use base64::Engine as _;
use flate2::read::MultiGzDecoder;
use parquet::file::reader::{FileReader, SerializedFileReader};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::error::Error as StdError;
use std::fs::{self, File, OpenOptions};
use std::io::{BufReader, Read, Write};
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt, PermissionsExt};
use std::path::{Component, Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, mpsc};
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

type Result<T> = std::result::Result<T, Box<dyn StdError + Send + Sync>>;
const RECIPE: &str = "rh-literature-source-passages.v1";
const ROW_BATCH: usize = 4096;
const DATASET_FRAGMENT_BYTES: usize = 12_000;
mod transcriptions;
static STOP: AtomicBool = AtomicBool::new(false);
static TEMP_ID: AtomicU64 = AtomicU64::new(0);

#[derive(Debug)]
struct IngestError(String);
impl std::fmt::Display for IngestError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}
impl StdError for IngestError {}
fn error(message: impl Into<String>) -> Box<dyn StdError + Send + Sync> {
    Box::new(IngestError(message.into()))
}
fn stop_requested() -> bool {
    STOP.load(Ordering::Relaxed) || crate::STOP_REQUESTED.load(Ordering::Relaxed)
}
fn interrupted() -> Result<()> {
    if stop_requested() {
        Err(error("interrupted; committed preparation can be resumed"))
    } else {
        Ok(())
    }
}
extern "C" fn stop_signal(_: libc::c_int) {
    STOP.store(true, Ordering::Relaxed);
}
pub fn install_signal_handlers() {
    unsafe {
        libc::signal(
            libc::SIGTERM,
            stop_signal as *const () as libc::sighandler_t,
        );
        libc::signal(libc::SIGINT, stop_signal as *const () as libc::sighandler_t);
    }
}

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    pub library_root: PathBuf,
    pub output_root: PathBuf,
    pub index_path: PathBuf,
    #[serde(default)]
    pub source_ids: Vec<String>,
    #[serde(default)]
    pub dataset_paper_ids: Vec<String>,
    #[serde(default = "yes")]
    pub include_dataset: bool,
    #[serde(default)]
    pub ocr: bool,
    /// Explicit, source-checked supplements; never inferred from PDF text.
    #[serde(default)]
    pub transcription_manifest: Option<PathBuf>,
}
fn yes() -> bool {
    true
}

#[derive(Clone, Serialize, Deserialize)]
struct Input {
    source_id: String,
    work_id: String,
    title: String,
    version: Value,
    relative_path: String,
    sha256: String,
    media_type: String,
    container: Option<String>,
    metadata: Value,
    qualifications: Vec<String>,
    relations: Vec<Value>,
}

fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs()
}
fn digest(bytes: &[u8]) -> String {
    crate::sha256(bytes)
}
fn file_digest(path: &Path) -> Result<String> {
    let mut file = File::open(path)?;
    let mut hash = Sha256::new();
    let mut buf = [0u8; 1024 * 1024];
    loop {
        interrupted()?;
        let n = file.read(&mut buf)?;
        if n == 0 {
            break;
        }
        hash.update(&buf[..n]);
    }
    Ok(crate::hex_digest(&hash.finalize()))
}
fn private_dir(path: &Path) -> Result<()> {
    fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(path)?;
    fs::set_permissions(path, fs::Permissions::from_mode(0o700))?;
    Ok(())
}
fn private_file(path: &Path) -> Result<File> {
    Ok(OpenOptions::new()
        .create(true)
        .truncate(true)
        .write(true)
        .mode(0o600)
        .open(path)?)
}
fn atomic_bytes(path: &Path, bytes: &[u8]) -> Result<()> {
    let temp = path.with_extension(format!(
        "{}.{}.tmp",
        std::process::id(),
        TEMP_ID.fetch_add(1, Ordering::Relaxed)
    ));
    let mut f = OpenOptions::new()
        .create_new(true)
        .write(true)
        .mode(0o600)
        .open(&temp)?;
    f.write_all(bytes)?;
    f.sync_all()?;
    fs::rename(&temp, path)?;
    File::open(path.parent().ok_or_else(|| error("output has no parent"))?)?.sync_all()?;
    Ok(())
}
fn atomic_json(path: &Path, value: &Value) -> Result<()> {
    atomic_bytes(path, &serde_json::to_vec(value)?)
}
fn read_json(path: &Path) -> Result<Value> {
    Ok(serde_json::from_reader(BufReader::new(File::open(path)?))?)
}

/// Reject even an in-root symlink: the admitted relative path must name the
/// actual original, and no source document can redirect the reader elsewhere.
pub fn bound_original(root: &Path, relative: &str, expected_sha256: &str) -> Result<PathBuf> {
    if !root.is_absolute() || root.canonicalize()? != root {
        return Err(error(
            "library_root must be an exact absolute canonical directory",
        ));
    }
    let rel = Path::new(relative);
    if rel.components().any(|c| !matches!(c, Component::Normal(_))) || rel.as_os_str().is_empty() {
        return Err(error(
            "original path must contain only relative normal components",
        ));
    }
    let mut path = root.to_path_buf();
    for part in rel.components() {
        path.push(part);
        if fs::symlink_metadata(&path)?.file_type().is_symlink() {
            return Err(error("original path contains a symlink"));
        }
    }
    if !path.is_file() {
        return Err(error("original is unavailable"));
    }
    if expected_sha256.len() != 64
        || !expected_sha256.bytes().all(|b| b.is_ascii_hexdigit())
        || file_digest(&path)? != expected_sha256
    {
        return Err(error(
            "original bytes no longer match the selected manifestation",
        ));
    }
    Ok(path)
}

fn relative_original(root: &Path, recorded: &str) -> Result<String> {
    // Acquisition manifests are portable records. Their declared collection
    // root was /example/research-data/literature; staging may mount that library at a
    // different explicitly configured root. Never resolve the recorded host path.
    let path = Path::new(recorded);
    let rel = path
        .strip_prefix(root)
        .or_else(|_| path.strip_prefix("/example/research-data/literature"))?;
    if rel.components().any(|c| !matches!(c, Component::Normal(_))) {
        return Err(error("unsafe manifest path"));
    }
    Ok(rel
        .to_str()
        .ok_or_else(|| error("non-UTF8 manifest path"))?
        .into())
}

#[derive(Clone)]
struct Progress {
    file: Arc<Mutex<File>>,
    started: u64,
}
impl Progress {
    fn open(root: &Path) -> Result<Self> {
        let file = OpenOptions::new()
            .create(true)
            .append(true)
            .mode(0o600)
            .open(root.join("progress.jsonl"))?;
        Ok(Self {
            file: Arc::new(Mutex::new(file)),
            started: now(),
        })
    }
    fn event(&self, mut item: Value) -> Result<()> {
        item["at_unix"] = now().into();
        item["elapsed_seconds"] = (now() - self.started).into();
        let mut file = self
            .file
            .lock()
            .map_err(|_| error("progress writer lock poisoned"))?;
        serde_json::to_writer(&mut *file, &item)?;
        file.write_all(b"\n")?;
        file.flush()?;
        eprintln!("{}", item);
        Ok(())
    }
}

/// Child output goes to owned files, so pipe capacity cannot deadlock a stopped
/// extraction. SIGINT/SIGTERM kills only this exact child and reaps it promptly.
fn command(mut command: Command, output_dir: &Path, label: &str) -> Result<Vec<u8>> {
    interrupted()?;
    private_dir(output_dir)?;
    let ordinal = TEMP_ID.fetch_add(1, Ordering::Relaxed);
    let stdout = output_dir.join(format!("{label}-{ordinal}.stdout"));
    let stderr = output_dir.join(format!("{label}-{ordinal}.stderr"));
    command
        .stdin(Stdio::null())
        .stdout(Stdio::from(private_file(&stdout)?))
        .stderr(Stdio::from(private_file(&stderr)?));
    let mut child = command.spawn()?;
    let status = loop {
        if stop_requested() {
            let _ = child.kill();
            let _ = child.wait();
            return Err(error(
                "interrupted subprocess; prior completed work retained",
            ));
        }
        if let Some(status) = child.try_wait()? {
            break status;
        }
        thread::sleep(Duration::from_millis(25));
    };
    if !status.success() {
        return Err(error(format!(
            "{label} failed with {status}; diagnostic retained at {}",
            stderr.display()
        )));
    }
    let bytes = fs::read(&stdout)?;
    fs::remove_file(stdout)?;
    fs::remove_file(stderr)?;
    Ok(bytes)
}

fn tool_version(program: &str, flag: &str) -> Result<String> {
    let output = Command::new(program)
        .arg(flag)
        .stdin(Stdio::null())
        .output()?;
    if !output.status.success() {
        return Err(error(format!("{program} version inspection failed")));
    }
    let text = if output.stdout.is_empty() {
        output.stderr
    } else {
        output.stdout
    };
    Ok(String::from_utf8(text)?
        .lines()
        .next()
        .unwrap_or_default()
        .to_owned())
}

fn selected_metadata(record: &Value, manifest: &str) -> Value {
    let mut value = serde_json::Map::new();
    for key in [
        "authors",
        "doi",
        "pdf_isbn",
        "publication",
        "publication_year",
        "volume",
        "issue",
        "article_pages",
        "edition",
        "manifestation",
        "recorded_url",
        "source_url",
        "requested_url",
        "effective_url_without_transient_query",
        "recorded_locator",
        "license_links",
        "version_selection",
        "recorded_version",
        "api_updated",
        "api_published",
    ] {
        if let Some(v) = record.get(key) {
            value.insert(key.into(), v.clone());
        }
    }
    value.insert("acquisition_manifest".into(), manifest.into());
    value.insert(
        "acquisition_record_sha256".into(),
        digest(&serde_json::to_vec(record).expect("JSON serialization")).into(),
    );
    Value::Object(value)
}

fn qualifications(record: &Value) -> Vec<String> {
    let mut values = Vec::new();
    for key in [
        "rights_qualification",
        "version_and_rights_qualification",
        "version_qualification",
        "byte_identity_qualification",
        "verification",
        "readability",
        "title_identity_review",
    ] {
        if let Some(text) = record.get(key).and_then(Value::as_str) {
            values.push(text.into());
        }
    }
    values
}

fn records_from_manifests(config: &Config) -> Result<Vec<Input>> {
    let mut inputs = Vec::new();
    for name in [
        "open-originals.json",
        "paid-originals.json",
        "jstor-originals.json",
        "remaining-originals.json",
    ] {
        let manifest = format!("_acquisition/{name}");
        let doc = read_json(&config.library_root.join(&manifest))?;
        let rows = doc
            .get("files")
            .or_else(|| doc.get("items"))
            .or_else(|| doc.get("records"))
            .and_then(Value::as_array)
            .ok_or_else(|| error(format!("{name} has no acquisition records")))?;
        for row in rows {
            if row["status"] != "acquired" {
                continue;
            }
            let id = row
                .get("id")
                .or_else(|| row.get("source_id"))
                .and_then(Value::as_str)
                .ok_or_else(|| error("acquired source has no identity"))?;
            let mut relations = Vec::new();
            if let Some(target) = row.get("related_source_id").and_then(Value::as_str) {
                relations.push(json!({"kind":"correction_of","target_source_id":target,"qualification":"Recorded acquisition relation; mathematical impact not assessed."}));
            }
            if let Some(target) = row
                .pointer("/related_correction/id")
                .and_then(Value::as_str)
            {
                relations.push(json!({"kind":"has_correction","target_source_id":target,"qualification":"Recorded acquisition relation; mathematical impact not assessed."}));
            }
            inputs.push(Input {
                source_id: id.into(),
                work_id: id.into(),
                title: row["title"].as_str().unwrap_or(id).into(),
                version: row.get("edition").cloned().unwrap_or(Value::Null),
                relative_path: relative_original(
                    &config.library_root,
                    row["local_path"]
                        .as_str()
                        .ok_or_else(|| error("missing acquired path"))?,
                )?,
                sha256: row["sha256"]
                    .as_str()
                    .ok_or_else(|| error("missing acquired digest"))?
                    .into(),
                media_type: "application/pdf".into(),
                container: None,
                metadata: selected_metadata(row, &manifest),
                qualifications: qualifications(row),
                relations,
            });
        }
    }
    let manifest = "_acquisition/arxiv.json";
    let arxiv = read_json(&config.library_root.join(manifest))?;
    for row in arxiv["records"]
        .as_array()
        .ok_or_else(|| error("missing arXiv records"))?
    {
        let id = row["source_id"]
            .as_str()
            .ok_or_else(|| error("missing arXiv source id"))?;
        let version = row["resolved_arxiv_id"]
            .as_str()
            .ok_or_else(|| error("missing resolved arXiv version"))?;
        for kind in ["pdf", "source"] {
            let item = &row["artifacts"][kind];
            if item["status"] != "validated" {
                continue;
            }
            inputs.push(Input {
                source_id: format!("{id}:arxiv:{version}:{kind}"),
                work_id: id.into(),
                title: row
                    .get("api_title")
                    .or_else(|| row.get("recorded_title"))
                    .and_then(Value::as_str)
                    .unwrap_or(id)
                    .into(),
                version: version.into(),
                relative_path: relative_original(
                    &config.library_root,
                    item["path"]
                        .as_str()
                        .ok_or_else(|| error("missing arXiv path"))?,
                )?,
                sha256: item["sha256"]
                    .as_str()
                    .ok_or_else(|| error("missing arXiv digest"))?
                    .into(),
                media_type: if kind == "pdf" {
                    "application/pdf"
                } else {
                    "application/gzip"
                }
                .into(),
                container: item
                    .pointer("/validation/container")
                    .and_then(Value::as_str)
                    .map(str::to_owned),
                metadata: selected_metadata(row, manifest),
                qualifications: qualifications(row),
                relations: Vec::new(),
            });
        }
    }
    let corrections: Vec<(String, String)> = inputs
        .iter()
        .flat_map(|source| {
            source.relations.iter().filter_map(move |rel| {
                (rel["kind"] == "correction_of")
                    .then(|| {
                        rel["target_source_id"]
                            .as_str()
                            .map(|target| (target.to_owned(), source.source_id.clone()))
                    })
                    .flatten()
            })
        })
        .collect();
    for input in &mut inputs {
        for (target, correction) in &corrections {
            if &input.work_id == target
                && !input
                    .relations
                    .iter()
                    .any(|r| r["target_source_id"] == *correction)
            {
                input.relations.push(json!({"kind":"has_correction","target_source_id":correction,"qualification":"Recorded acquisition relation; version applicability and mathematical impact require examination."}));
            }
        }
    }
    if !config.source_ids.is_empty() {
        for selected in &config.source_ids {
            if !inputs
                .iter()
                .any(|s| &s.source_id == selected || &s.work_id == selected)
            {
                return Err(error(format!(
                    "selected source {selected} has no acquired original in the manifests"
                )));
            }
        }
        inputs.retain(|s| {
            config.source_ids.contains(&s.source_id) || config.source_ids.contains(&s.work_id)
        });
    }
    inputs.sort_by(|a, b| a.source_id.cmp(&b.source_id));
    Ok(inputs)
}

fn passage(
    source: &Input,
    text: String,
    representation: &str,
    location: Value,
    ordinal: usize,
    recipe: &Value,
    qualifications: Vec<String>,
) -> Value {
    let id = digest(
        &serde_json::to_vec(&json!([
            source.source_id,
            source.sha256,
            representation,
            location,
            text,
            recipe
        ]))
        .expect("JSON serialization"),
    );
    json!({"passage_id":id,"ordinal":ordinal,"text":text,"representation":representation,
        "location":location,"extraction_recipe":recipe,"qualifications":qualifications})
}

/// Split at existing line boundaries without normalizing mathematical text.
/// A long line remains intact; tokenizer limits are a separate explicit outcome.
fn text_units(text: &str) -> Vec<(usize, usize, String)> {
    let mut units = Vec::new();
    let mut start = 1;
    let mut end = 0;
    let mut body = String::new();
    for (line, value) in text.split_inclusive('\n').enumerate() {
        if !body.is_empty() && body.len() + value.len() > 12_000 {
            units.push((start, end, std::mem::take(&mut body)));
            start = line + 1;
        }
        body.push_str(value);
        end = line + 1;
    }
    if !body.is_empty() {
        units.push((start, end, body));
    }
    units
}

fn pdf_pages(path: &Path, temp: &Path) -> Result<usize> {
    let mut cmd = Command::new("pdfinfo");
    cmd.arg(path);
    let text = String::from_utf8(command(cmd, temp, "pdfinfo")?)?;
    let pages = text
        .lines()
        .find_map(|line| {
            line.strip_prefix("Pages:")
                .and_then(|v| v.trim().parse::<usize>().ok())
        })
        .ok_or_else(|| error("PDF page count unavailable"))?;
    if pages == 0 {
        return Err(error("PDF has no readable pages"));
    }
    Ok(pages)
}

fn extract_pdf(
    input: &Input,
    path: &Path,
    cache: &Path,
    recipe: &Value,
    ocr: bool,
    progress: &Progress,
) -> Result<(Vec<Value>, Vec<String>)> {
    private_dir(cache)?;
    let pages = pdf_pages(path, cache)?;
    let text_path = cache.join("all-pages.txt");
    if !text_path.is_file() {
        let mut cmd = Command::new("pdftotext");
        cmd.args(["-layout", "-enc", "UTF-8"]).arg(path).arg("-");
        let bytes = command(cmd, cache, "pdftotext")?;
        atomic_bytes(&text_path, &bytes)?;
    }
    let text = fs::read_to_string(text_path)?;
    let pieces: Vec<_> = text.split('\x0c').collect();
    if pieces.len() < pages {
        return Err(error("PDF extraction omitted page boundaries"));
    }
    let mut passages = Vec::new();
    let mut unavailable = Vec::new();
    for page in 1..=pages {
        interrupted()?;
        let page_cache = cache.join(format!("page-{page}.json"));
        let saved = if page_cache.exists() {
            read_json(&page_cache)?
        } else {
            let raw = pieces[page - 1];
            let mut repr = "pdf_text";
            let mut qual = vec!["Extracted page text is an aid; inspect original page for formulas, layout and article boundaries.".to_owned()];
            let body = if raw.trim().is_empty() && ocr {
                let prefix = cache.join(format!("ocr-{page}"));
                let mut render = Command::new("pdftoppm");
                render
                    .args([
                        "-f",
                        &page.to_string(),
                        "-l",
                        &page.to_string(),
                        "-singlefile",
                        "-r",
                        "300",
                        "-png",
                    ])
                    .arg(path)
                    .arg(&prefix);
                command(render, cache, "ocr-render")?;
                let png = prefix.with_extension("png");
                let mut cmd = Command::new("tesseract");
                cmd.arg(&png).arg("stdout");
                let out = String::from_utf8(command(cmd, cache, "tesseract")?)?;
                fs::remove_file(png)?;
                repr = "ocr";
                qual.push("Uncorrected OCR; mathematical symbols and conditions may be wrong or missing. Original page remains authoritative.".into());
                out
            } else {
                raw.to_owned()
            };
            let value = json!({"text":body,"representation":repr,"qualifications":qual});
            atomic_json(&page_cache, &value)?;
            value
        };
        let body = saved["text"]
            .as_str()
            .ok_or_else(|| error("invalid saved page"))?;
        if body.trim().is_empty() {
            unavailable.push(format!(
                "PDF page {page}: no searchable text; original-page image remains available"
            ));
        }
        for (start, end, text) in text_units(body) {
            if text.trim().is_empty() {
                continue;
            }
            let q: Vec<String> = serde_json::from_value(saved["qualifications"].clone())?;
            passages.push(passage(input, text, saved["representation"].as_str().unwrap_or("pdf_text"),
                json!({"pdf_page":page,"page_count":pages,"extracted_line_start":start,"extracted_line_end":end,"original_sha256":input.sha256}), passages.len(), recipe, q));
        }
        progress.event(json!({"phase":"pdf_pages","source_id":input.source_id,"completed":page,"total":pages,"remaining":pages-page}))?;
    }
    Ok((passages, unavailable))
}

fn archive_member_name(path: &Path) -> Result<String> {
    if path
        .components()
        .any(|c| !matches!(c, Component::Normal(_) | Component::CurDir))
        || path.as_os_str().is_empty()
    {
        return Err(error("unsafe archive member path"));
    }
    Ok(path
        .to_str()
        .ok_or_else(|| error("non-UTF8 archive member name"))?
        .into())
}
fn tex_passages(
    input: &Input,
    member: &str,
    bytes: Vec<u8>,
    recipe: &Value,
    result: &mut Vec<Value>,
    unavailable: &mut Vec<String>,
) -> Result<()> {
    let text = match String::from_utf8(bytes) {
        Ok(text) => text,
        Err(_) => {
            unavailable.push(format!("TeX member {member}: unsupported non-UTF8 text; original retained without replacement characters"));
            return Ok(());
        }
    };
    for (start, end, text) in text_units(&text) {
        if text.trim().is_empty() {
            continue;
        }
        result.push(passage(input, text, "tex", json!({"archive_member":member,"line_start":start,"line_end":end,"original_sha256":input.sha256}), result.len(), recipe,
            vec!["Original TeX source; not executed, macro-expanded or silently normalized. Definitions may occur in other source members.".into()]));
    }
    Ok(())
}
fn extract_tex(input: &Input, path: &Path, recipe: &Value) -> Result<(Vec<Value>, Vec<String>)> {
    let mut passages = Vec::new();
    let mut unavailable = Vec::new();
    let decoded = MultiGzDecoder::new(File::open(path)?);
    match input.container.as_deref() {
        Some("single_tex") => {
            let mut bytes = Vec::new();
            decoded
                .take(256 * 1024 * 1024 + 1)
                .read_to_end(&mut bytes)?;
            if bytes.len() > 256 * 1024 * 1024 {
                return Err(error(
                    "single TeX source exceeds bounded parser input; retained original not truncated",
                ));
            }
            tex_passages(
                input,
                "<single-source>",
                bytes,
                recipe,
                &mut passages,
                &mut unavailable,
            )?;
        }
        Some("tar") => {
            let mut archive = tar::Archive::new(decoded);
            for entry in archive.entries()? {
                interrupted()?;
                let mut entry = entry?;
                let path = entry.path()?.into_owned();
                let member = archive_member_name(&path)?;
                if !entry.header().entry_type().is_file() {
                    continue;
                }
                let extension = path
                    .extension()
                    .and_then(|s| s.to_str())
                    .unwrap_or("")
                    .to_lowercase();
                if !["tex", "sty", "cls", "bib", "bbl", "txt", "md"].contains(&extension.as_str()) {
                    continue;
                }
                if entry.size() > 256 * 1024 * 1024 {
                    unavailable.push(format!(
                        "Member {member} exceeds bounded parser input; original retained"
                    ));
                    continue;
                }
                let mut bytes = Vec::new();
                entry.read_to_end(&mut bytes)?;
                tex_passages(
                    input,
                    &member,
                    bytes,
                    recipe,
                    &mut passages,
                    &mut unavailable,
                )?;
            }
        }
        _ => {
            return Err(error(
                "unrecognized original source container; no guessed extraction",
            ));
        }
    }
    Ok((passages, unavailable))
}

fn source_record(input: &Input, mut passages: Vec<Value>, gaps: Vec<String>) -> Value {
    // Acquisition observations describe the original receipt. In particular an
    // earlier "OCR not performed" observation must not contradict this run's
    // explicitly labelled derived OCR passages. Preserve the complete wording.
    let mut qualifications: Vec<String> = input
        .qualifications
        .iter()
        .map(|value| format!("Acquisition record (before this extraction): {value}"))
        .collect();
    qualifications.extend(gaps.clone());
    if passages.is_empty() {
        passages.push(json!({"passage_id":"bibliography","ordinal":0,"text":format!("{}\n{}",input.title,input.work_id),"representation":"bibliographic_metadata","location":{"original_sha256":input.sha256},"extraction_recipe":{"id":RECIPE},"qualifications":["Only source identity is searchable; mathematical-body extraction is unavailable. Read the original through its supported representation."]}));
    }
    json!({"source_id":input.source_id,"work_id":input.work_id,"version":input.version,"title":input.title,"corpus":"external","mission_id":null,"source_commit":null,
        "original":{"kind":"acquired_publication","relative_path":input.relative_path,"sha256":input.sha256,"media_type":input.media_type,"container":input.container},
        "metadata":input.metadata,"qualifications":qualifications,"relations":input.relations,"availability":if gaps.is_empty(){"available"}else{"partial"},"passages":passages})
}

fn extraction_recipe(ocr: bool) -> Result<Value> {
    Ok(
        json!({"id":RECIPE,"implementation_sha256":digest(include_bytes!("ingest.rs")),"archive_codecs":{"tar":"0.4.46","flate2":"1.1.11"},"pdftotext":tool_version("pdftotext","-v")?,"pdftoppm":tool_version("pdftoppm","-v")?,"tesseract":if ocr {Value::String(tool_version("tesseract","--version")?)}else{Value::Null},"ocr":ocr,"tex_execution":false,"pdf_text":"layout/UTF-8/page-preserving","chunking":"existing-lines-12000-bytes-no-long-line-truncation"}),
    )
}

fn prepare_input(
    input: &Input,
    root: &Path,
    output_root: &Path,
    recipe: &Value,
    ocr: bool,
    progress: &Progress,
    transcription: Option<&transcriptions::SourceTranscriptions>,
) -> Result<(Value, String)> {
    let fingerprint = digest(&serde_json::to_vec(&json!([
        input,
        recipe,
        transcription,
        transcription.map(|_| transcriptions::implementation_digest())
    ]))?);
    let cache = output_root.join("sources").join(&fingerprint);
    private_dir(&cache)?;
    let output = cache.join("source.json");
    let path = bound_original(root, &input.relative_path, &input.sha256)?;
    let source = if output.exists() {
        read_json(&output)?
    } else {
        let (mut passages, gaps) = match input.media_type.as_str() {
            "application/pdf" => extract_pdf(input, &path, &cache, recipe, ocr, progress)?,
            "application/gzip" | "application/x-gzip" => extract_tex(input, &path, recipe)?,
            _ => {
                return Err(error(
                    "original format has no supported extractor; original retained without guessing",
                ));
            }
        };
        if let Some(transcription) = transcription {
            transcriptions::append(
                input,
                transcription,
                pdf_pages(&path, &cache)?,
                &mut passages,
            )?;
        }
        let source = source_record(input, passages, gaps);
        atomic_json(&output, &source)?;
        source
    };
    if source["source_id"] != input.source_id || source["original"]["sha256"] != input.sha256 {
        return Err(error("saved extraction does not match selected source"));
    }
    Ok((source, fingerprint))
}

/// Admin-only caller supplies an already authenticated immutable source record
/// and its enrolled root. This does not grant reading or indexing permission.
/// Core rechecks current source disposition before exposing indexed content.
pub fn prepare_original(
    root: &Path,
    source: &Value,
    output_root: &Path,
    ocr: bool,
) -> Result<Value> {
    if !matches!(
        source["availability"].as_str(),
        Some("available" | "partial")
    ) {
        return Err(error("source is unavailable for extraction"));
    }
    let source_id = source["source_id"]
        .as_str()
        .ok_or_else(|| error("source identity missing"))?;
    let input = Input {
        source_id: source_id.into(),
        work_id: source["work_id"].as_str().unwrap_or(source_id).into(),
        title: source["title"].as_str().unwrap_or(source_id).into(),
        version: source["version"].clone(),
        relative_path: source["original"]["relative_path"]
            .as_str()
            .ok_or_else(|| error("original relative path missing"))?
            .into(),
        sha256: source["original"]["sha256"]
            .as_str()
            .ok_or_else(|| error("original digest missing"))?
            .into(),
        media_type: source["original"]["media_type"]
            .as_str()
            .ok_or_else(|| error("original media type missing"))?
            .into(),
        container: source["original"]["container"].as_str().map(str::to_owned),
        metadata: source["metadata"].clone(),
        qualifications: serde_json::from_value(
            source.get("qualifications").cloned().unwrap_or(json!([])),
        )?,
        relations: serde_json::from_value(source.get("relations").cloned().unwrap_or(json!([])))?,
    };
    private_dir(output_root)?;
    let progress = Progress::open(output_root)?;
    let recipe = extraction_recipe(ocr)?;
    let (derived, _) = prepare_input(&input, root, output_root, &recipe, ocr, &progress, None)?;
    let mut prepared = source.clone();
    for key in ["passages", "availability", "qualifications"] {
        prepared[key] = derived[key].clone();
    }
    // A raw re-extraction of the same authenticated original does not revoke
    // selected, source-checked supplements already present in this record.
    let output = prepared["passages"]
        .as_array_mut()
        .ok_or_else(|| error("prepared passages missing"))?;
    for passage in source["passages"].as_array().into_iter().flatten() {
        if passage["representation"] == "source_checked_transcription" {
            if passage["location"]["original_sha256"] != input.sha256 {
                return Err(error("retained transcription original binding changed"));
            }
            let mut retained = passage.clone();
            retained["ordinal"] = output.len().into();
            output.push(retained);
        }
    }
    if output
        .iter()
        .any(|p| p["representation"] == "source_checked_transcription")
    {
        transcriptions::order_by_original_page(output);
    }
    prepared["metadata"]["body_extraction"] = recipe;
    Ok(prepared)
}

pub fn render_page(
    library_root: &Path,
    source: &Value,
    page: usize,
    context_id: &str,
    dpi: usize,
    output_root: &Path,
) -> Result<Value> {
    if source
        .pointer("/original/media_type")
        .and_then(Value::as_str)
        != Some("application/pdf")
    {
        return Err(error("selected source has no acquired PDF pages"));
    }
    if page == 0 || context_id.is_empty() || !(72..=600).contains(&dpi) {
        return Err(error("page, context identity or raster DPI is invalid"));
    }
    let id = source["source_id"]
        .as_str()
        .ok_or_else(|| error("source identity missing"))?;
    let sha = source["original"]["sha256"]
        .as_str()
        .ok_or_else(|| error("source digest missing"))?;
    let rel = source["original"]["relative_path"]
        .as_str()
        .ok_or_else(|| error("source original missing"))?;
    let path = bound_original(library_root, rel, sha)?;
    private_dir(output_root)?;
    let temp = output_root.join(format!(
        "render-{}-{}",
        std::process::id(),
        TEMP_ID.fetch_add(1, Ordering::Relaxed)
    ));
    private_dir(&temp)?;
    let result = (|| {
        let count = pdf_pages(&path, &temp)?;
        if page > count {
            return Err(error("selected page does not exist in this exact original"));
        }
        let prefix = temp.join("page");
        let mut cmd = Command::new("pdftoppm");
        cmd.args([
            "-f",
            &page.to_string(),
            "-l",
            &page.to_string(),
            "-singlefile",
            "-r",
            &dpi.to_string(),
            "-png",
        ])
        .arg(&path)
        .arg(&prefix);
        command(cmd, &temp, "render")?;
        let image = fs::read(prefix.with_extension("png"))?;
        if !image.starts_with(b"\x89PNG\r\n\x1a\n") {
            return Err(error("renderer did not return PNG bytes"));
        }
        Ok(
            json!({"page_images":{"schema_version":"mathematical_research.page_images.v1","items":[{
            "source_id":id,"source_sha256":sha,"page_number":page,"context_id":context_id,"mime_type":"image/png","sha256":digest(&image),"bytes":image.len(),"data_base64":base64::engine::general_purpose::STANDARD.encode(&image)
        }]},"page_metadata":{"page_number":page,"page_count":count,"dpi":dpi,"source_sha256":sha,"representation":"rendered_original_page","meaning":"Rendering of the selected original PDF page, not OCR or a verified mathematical transcription."}}),
        )
    })();
    // This directory is exclusively this invocation's disposable rendering.
    // Preserve diagnostic files on failure; useful source inputs are elsewhere.
    if result.is_ok() {
        fs::remove_dir_all(temp)?;
    }
    result
}

fn initialize_state(path: &Path) -> Result<Db> {
    let db = Db::open(path, true)?;
    fs::set_permissions(path, fs::Permissions::from_mode(0o600))?;
    db.exec("PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL;
        CREATE TABLE IF NOT EXISTS receipts (source_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, record_id TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS dataset_rows (dataset TEXT NOT NULL, table_name TEXT NOT NULL, row_id TEXT NOT NULL, parent_id TEXT, payload TEXT NOT NULL, row_group INTEGER NOT NULL, row_in_group INTEGER NOT NULL, PRIMARY KEY(dataset,table_name,row_id));
        CREATE INDEX IF NOT EXISTS dataset_parent ON dataset_rows(dataset,table_name,parent_id,row_id);
        CREATE TABLE IF NOT EXISTS dataset_progress (dataset TEXT NOT NULL,table_name TEXT NOT NULL,row_group INTEGER NOT NULL,row_offset INTEGER NOT NULL,completed INTEGER NOT NULL,finished INTEGER NOT NULL, PRIMARY KEY(dataset,table_name));")?;
    Ok(db)
}

fn import_source(
    engine: &mut Engine,
    state: &Db,
    source: Value,
    fingerprint: &str,
) -> Result<Value> {
    let id = source["source_id"]
        .as_str()
        .ok_or_else(|| error("source id missing"))?
        .to_owned();
    // Replaying engine ingestion is intentionally idempotent even when the
    // engine committed just before a process interruption lost this receipt.
    let result = engine.execute(json!({"operation":"ingest_source","source":source}))?;
    let (existing_availability, existing_notices, _) = engine.state(&id)?;
    let mut notices = existing_notices
        .as_array()
        .ok_or_else(|| error("indexed source notices are invalid"))?
        .clone();
    for notice in source["relations"]
        .as_array()
        .ok_or_else(|| error("source relations are invalid"))?
    {
        if !notices.contains(notice) {
            notices.push(notice.clone());
        }
    }
    // A fresh extraction cannot lift an independent quarantine/disposal. Known
    // incoming correction relations can grow without discarding prior notices.
    let availability = if matches!(existing_availability.as_str(), "quarantined" | "disposed") {
        existing_availability.as_str()
    } else {
        source["availability"].as_str().unwrap_or("partial")
    };
    engine.execute(json!({"operation":"set_source_state","source_id":id,"availability":availability,"notices":notices}))?;
    let record_id = result["record_id"]
        .as_str()
        .ok_or_else(|| error("engine did not return immutable source identity"))?;
    state.run("INSERT INTO receipts(source_id,fingerprint,record_id) VALUES(?,?,?) ON CONFLICT(source_id) DO UPDATE SET fingerprint=excluded.fingerprint,record_id=excluded.record_id", &[id.into(), fingerprint.into(), record_id.into()])?;
    Ok(result)
}

fn parquet_row(row: &parquet::record::Row) -> Value {
    let mut value = serde_json::Map::new();
    for (name, field) in row.get_column_iter() {
        value.insert(name.clone(), field.to_json_value());
    }
    Value::Object(value)
}
fn field_id(value: &Value, key: &str) -> Result<String> {
    match &value[key] {
        Value::String(s) if !s.is_empty() => Ok(s.clone()),
        Value::Number(n) => Ok(n.to_string()),
        _ => Err(error(format!("dataset row is missing {key}"))),
    }
}

/// Read acquired dataset structure and a few paper identities before selecting
/// a qualification cohort. No rows, index or interpretation are created.
pub fn inspect_dataset(root: &Path) -> Result<Value> {
    let manifest = read_json(&root.join("_acquisition/theoremsearch.json"))?;
    let mut tables = Vec::new();
    for item in manifest["acquired_files"]
        .as_array()
        .ok_or_else(|| error("dataset files missing"))?
    {
        let name = item["name"]
            .as_str()
            .ok_or_else(|| error("dataset filename missing"))?;
        if !name.ends_with(".parquet") {
            continue;
        }
        let relative = relative_original(
            root,
            item["path"]
                .as_str()
                .ok_or_else(|| error("dataset path missing"))?,
        )?;
        let path = bound_original(
            root,
            &relative,
            item["sha256"]
                .as_str()
                .ok_or_else(|| error("dataset digest missing"))?,
        )?;
        let reader = SerializedFileReader::new(File::open(path)?)?;
        let metadata = reader.metadata();
        let columns = metadata
            .file_metadata()
            .schema_descr()
            .columns()
            .iter()
            .map(|c| json!({"name":c.name(),"physical_type":format!("{:?}",c.physical_type())}))
            .collect::<Vec<_>>();
        let examples = if name == "paper.parquet" {
            reader
                .get_row_iter(None)?
                .take(8)
                .map(|row| {
                    row.map(|r| {
                        let v = parquet_row(&r);
                        json!({"paper_id":v["paper_id"],"title":v["title"]})
                    })
                })
                .collect::<std::result::Result<Vec<_>, _>>()?
        } else {
            Vec::new()
        };
        tables.push(json!({"name":name,"sha256":item["sha256"],"rows":metadata.file_metadata().num_rows(),"row_groups":metadata.row_groups().iter().map(|g|g.num_rows()).collect::<Vec<_>>(),"columns":columns,"paper_examples":examples}));
    }
    Ok(
        json!({"status":"ok","dataset":manifest["dataset"],"revision":manifest["revision"],"tables":tables,"effects":"read_only"}),
    )
}

fn import_table(
    state: &Db,
    path: &Path,
    dataset: &str,
    table: &str,
    progress: &Progress,
) -> Result<()> {
    let reader = SerializedFileReader::new(File::open(path)?)?;
    let total = reader.metadata().file_metadata().num_rows();
    let previous = state.rows("SELECT row_group,row_offset,completed,finished FROM dataset_progress WHERE dataset=? AND table_name=?", &[dataset.into(), table.into()])?;
    let (mut group_start, mut offset, mut completed) = if let Some(row) = previous.first() {
        if row[3].integer()? == 1 {
            return Ok(());
        }
        (
            row[0].integer()? as usize,
            row[1].integer()? as usize,
            row[2].integer()?,
        )
    } else {
        (0, 0, 0)
    };
    while group_start < reader.num_row_groups() {
        interrupted()?;
        let group = reader.get_row_group(group_start)?;
        let group_rows = group.metadata().num_rows() as usize;
        let mut rows = group.get_row_iter(None)?.enumerate();
        // Row groups are independently decodable; an interrupted batch replays
        // parsing only up to its within-group offset, not earlier row groups or
        // completed joins/imports. Progress reports that exact replay bound.
        for _ in 0..offset {
            let (_, row) = rows
                .next()
                .ok_or_else(|| error("saved Parquet offset is outside row group"))?;
            row?;
        }
        loop {
            interrupted()?;
            let mut batch = Vec::with_capacity(ROW_BATCH);
            for _ in 0..ROW_BATCH {
                match rows.next() {
                    Some((n, row)) => batch.push((n, parquet_row(&row?))),
                    None => break,
                }
            }
            if batch.is_empty() {
                break;
            }
            state.exec("BEGIN IMMEDIATE")?;
            let outcome = (|| -> Result<()> {
                for (n, value) in &batch {
                    let (id, parent) = match table {
                        "paper" => (field_id(value, "paper_id")?, None),
                        "theorem" => (
                            field_id(value, "theorem_id")?,
                            Some(field_id(value, "paper_id")?),
                        ),
                        "theorem_slogan" => (
                            field_id(value, "slogan_id")?,
                            Some(field_id(value, "theorem_id")?),
                        ),
                        _ => return Err(error("unknown dataset table")),
                    };
                    state.run(
                        "INSERT OR REPLACE INTO dataset_rows VALUES(?,?,?,?,?,?,?)",
                        &[
                            dataset.into(),
                            table.into(),
                            id.into(),
                            parent.map(Cell::Text).unwrap_or(Cell::Null),
                            serde_json::to_string(value)?.into(),
                            (group_start as i64).into(),
                            (*n as i64).into(),
                        ],
                    )?;
                }
                offset = batch.last().unwrap().0 + 1;
                completed += batch.len() as i64;
                state.run(
                    "INSERT OR REPLACE INTO dataset_progress VALUES(?,?,?,?,?,0)",
                    &[
                        dataset.into(),
                        table.into(),
                        (group_start as i64).into(),
                        (offset as i64).into(),
                        completed.into(),
                    ],
                )?;
                Ok(())
            })();
            if let Err(e) = outcome {
                let _ = state.exec("ROLLBACK");
                return Err(e);
            }
            state.exec("COMMIT")?;
            progress.event(json!({"phase":"dataset_decode","table":table,"completed":completed,"total":total,"remaining":total-completed,"row_group":group_start,"row_group_rows":group_rows,"resume_parse_bound_rows":offset,"durable_batch_rows":batch.len()}))?;
        }
        group_start += 1;
        offset = 0;
    }
    state.run(
        "INSERT OR REPLACE INTO dataset_progress VALUES(?,?,?,?,?,1)",
        &[
            dataset.into(),
            table.into(),
            (group_start as i64).into(),
            0i64.into(),
            completed.into(),
        ],
    )?;
    Ok(())
}

fn dataset_metadata_passage(paper: &Value, location: Value, recipe: Value) -> Value {
    let text = ["title", "authors", "summary", "journal_ref", "link"]
        .iter()
        .filter_map(|key| {
            paper[key]
                .as_str()
                .filter(|v| !v.is_empty())
                .map(|v| format!("{key}: {v}"))
        })
        .collect::<Vec<_>>()
        .join("\n");
    json!({
        "passage_id":"publication-metadata","ordinal":0,"text":text,
        "representation":"bibliographic_metadata","location":location,
        "extraction_recipe":recipe,
        "qualifications":["Publication metadata retained by the dataset; this paper has no extracted theorem or generated theorem-description records in the acquired tables. The full original publication, definitions and proofs are not supplied."]
    })
}

fn fragment_dataset_passages(passages: Vec<Value>) -> Result<Vec<Value>> {
    let mut result = Vec::new();
    for mut passage in passages {
        let text = passage["text"]
            .as_str()
            .ok_or_else(|| error("dataset passage is not text"))?;
        if text.len() <= DATASET_FRAGMENT_BYTES {
            passage["ordinal"] = json!(result.len());
            result.push(passage);
            continue;
        }
        let full_sha = digest(text.as_bytes());
        let original_id = passage["passage_id"]
            .as_str()
            .ok_or_else(|| error("dataset passage ID missing"))?;
        let mut ranges = Vec::new();
        let mut start = 0;
        while start < text.len() {
            let mut end = (start + DATASET_FRAGMENT_BYTES).min(text.len());
            while !text.is_char_boundary(end) {
                end -= 1;
            }
            if end < text.len() {
                if let Some(newline) = text[start..end].rfind('\n') {
                    let line_end = start + newline + 1;
                    if line_end - start >= DATASET_FRAGMENT_BYTES / 2 {
                        end = line_end;
                    }
                }
            }
            ranges.push((start, end));
            start = end;
        }
        for (i, (start, end)) in ranges.iter().copied().enumerate() {
            let mut fragment = passage.clone();
            fragment["passage_id"] = json!(format!("{original_id}-fragment-{:04}", i + 1));
            fragment["ordinal"] = json!(result.len());
            fragment["text"] = json!(&text[start..end]);
            let location = fragment["location"]
                .as_object_mut()
                .ok_or_else(|| error("dataset passage location missing"))?;
            location.insert("record_passage_id".into(), json!(original_id));
            location.insert("record_text_sha256".into(), json!(full_sha));
            location.insert("record_text_utf8_bytes".into(), json!(text.len()));
            location.insert("utf8_byte_start".into(), json!(start));
            location.insert("utf8_byte_end".into(), json!(end));
            location.insert("fragment_index".into(), json!(i));
            location.insert("fragment_count".into(), json!(ranges.len()));
            location.insert("is_complete_record_text".into(), json!(false));
            fragment["extraction_recipe"]["chunking"] =
                json!("lossless-UTF8-12000-bytes-prefer-existing-newline");
            fragment["qualifications"]
                .as_array_mut()
                .ok_or_else(|| error("dataset passage qualifications missing"))?
                .push(json!("Lossless fragment of one dataset record, not a complete statement or independent theorem. Adjacent fragments reconstruct the exact full text; read the full record and original publication before reliance. Fragment size is not a guarantee of embedding-model context compatibility; the selected runtime must validate its actual tokens."));
            result.push(fragment);
        }
    }
    Ok(result)
}

fn import_dataset(
    config: &Config,
    engine: &mut Engine,
    state: &Db,
    progress: &Progress,
) -> Result<usize> {
    let manifest = read_json(&config.library_root.join("_acquisition/theoremsearch.json"))?;
    let revision = manifest["revision"]
        .as_str()
        .ok_or_else(|| error("dataset revision missing"))?;
    let dataset_name = format!(
        "{}@{revision}",
        manifest["dataset"]
            .as_str()
            .ok_or_else(|| error("dataset identity missing"))?
    );
    let mut files = BTreeMap::new();
    for item in manifest["acquired_files"]
        .as_array()
        .ok_or_else(|| error("dataset files missing"))?
    {
        let name = item["name"]
            .as_str()
            .ok_or_else(|| error("dataset file name missing"))?;
        if !["paper.parquet", "theorem.parquet", "theorem_slogan.parquet"].contains(&name) {
            continue;
        }
        let relative = relative_original(
            &config.library_root,
            item["path"]
                .as_str()
                .ok_or_else(|| error("dataset path missing"))?,
        )?;
        let sha = item["sha256"]
            .as_str()
            .ok_or_else(|| error("dataset digest missing"))?;
        let path = bound_original(&config.library_root, &relative, sha)?;
        files.insert(name.to_owned(), (path, json!({"relative_path":relative,"sha256":sha,"media_type":"application/vnd.apache.parquet"})));
    }
    let artifact_refs = files.values().map(|x| x.1.clone()).collect::<Vec<_>>();
    let dataset = format!(
        "{dataset_name}#{}",
        digest(&serde_json::to_vec(&artifact_refs)?)
    );
    let implementation_sha256 = digest(include_bytes!("ingest.rs"));
    for table in ["paper", "theorem", "theorem_slogan"] {
        let (path, _) = files
            .get(&format!("{table}.parquet"))
            .ok_or_else(|| error(format!("dataset table {table} unavailable")))?;
        import_table(state, path, &dataset, table, progress)?;
    }
    let missing_papers = state.scalar("SELECT count(*) FROM dataset_rows t WHERE t.dataset=? AND t.table_name='theorem' AND NOT EXISTS (SELECT 1 FROM dataset_rows p WHERE p.dataset=t.dataset AND p.table_name='paper' AND p.row_id=t.parent_id)", &[dataset.clone().into()])?;
    let missing_theorems = state.scalar("SELECT count(*) FROM dataset_rows s WHERE s.dataset=? AND s.table_name='theorem_slogan' AND NOT EXISTS (SELECT 1 FROM dataset_rows t WHERE t.dataset=s.dataset AND t.table_name='theorem' AND t.row_id=s.parent_id)", &[dataset.clone().into()])?;
    if missing_papers != 0 || missing_theorems != 0 {
        return Err(error(format!(
            "dataset joins are incomplete: {missing_papers} theorem paper links and {missing_theorems} slogan theorem links"
        )));
    }
    let restriction = if config.dataset_paper_ids.is_empty() {
        String::new()
    } else {
        format!(
            " AND row_id IN ({})",
            vec!["?"; config.dataset_paper_ids.len()].join(",")
        )
    };
    let mut total_args = vec![Cell::Text(dataset.clone())];
    total_args.extend(config.dataset_paper_ids.iter().cloned().map(Cell::Text));
    let total = state.scalar(
        &format!(
            "SELECT count(*) FROM dataset_rows WHERE dataset=? AND table_name='paper'{restriction}"
        ),
        &total_args,
    )?;
    if !config.dataset_paper_ids.is_empty() && total != config.dataset_paper_ids.len() as i64 {
        return Err(error(
            "one or more selected dataset paper IDs are missing or duplicated",
        ));
    }
    let mut cursor = String::new();
    let mut completed = 0;
    loop {
        interrupted()?;
        let mut page_args = vec![Cell::Text(dataset.clone()), Cell::Text(cursor.clone())];
        page_args.extend(config.dataset_paper_ids.iter().cloned().map(Cell::Text));
        let rows = state.rows(&format!("SELECT row_id,payload,row_group,row_in_group FROM dataset_rows WHERE dataset=? AND table_name='paper' AND row_id>?{restriction} ORDER BY row_id LIMIT 128"), &page_args)?;
        if rows.is_empty() {
            break;
        }
        for row in rows {
            interrupted()?;
            let paper_id = row[0].text()?.to_owned();
            cursor = paper_id.clone();
            let paper: Value = serde_json::from_str(row[1].text()?)?;
            let source_id = format!("theoremsearch:{revision}:paper:{paper_id}");
            let input_fingerprint =
                digest(format!("{RECIPE}|{implementation_sha256}|{dataset}|{paper_id}").as_bytes());
            let cached = state.rows(
                "SELECT record_id FROM receipts WHERE source_id=? AND fingerprint=?",
                &[source_id.clone().into(), input_fingerprint.clone().into()],
            )?;
            // A receipt may be reused only while the exact immutable indexed
            // record still exists. Rebuilding the index must not skip sources.
            if let Some(record) = cached.first().and_then(|r| r.first()) {
                let present =
                    engine.execute(json!({"operation":"has_source","record_id":record.text()?}))?;
                if present["present"] == true {
                    completed += 1;
                    continue;
                }
            }
            let theorem_rows = state.rows("SELECT row_id,payload,row_group,row_in_group FROM dataset_rows WHERE dataset=? AND table_name='theorem' AND parent_id=? ORDER BY row_id", &[dataset.clone().into(), paper_id.clone().into()])?;
            let mut passages = Vec::new();
            for theorem_row in theorem_rows {
                let theorem_id = theorem_row[0].text()?;
                let theorem: Value = serde_json::from_str(theorem_row[1].text()?)?;
                let location = json!({"dataset":dataset,"table":"theorem","theorem_id":theorem_id,"row_group":theorem_row[2].integer()?,"row_in_group":theorem_row[3].integer()?,"name":theorem["name"],"label":theorem["label"],"link":theorem["link"],"input_sha256":files["theorem.parquet"].1["sha256"]});
                let body = theorem["body"]
                    .as_str()
                    .ok_or_else(|| error("theorem body is not text"))?;
                passages.push(json!({"passage_id":format!("statement-{theorem_id}"),"ordinal":passages.len(),"text":body,"representation":"theorem_statement","location":location,
                    "extraction_recipe":{"id":RECIPE,"implementation_sha256":implementation_sha256,"dataset_revision":revision,"parsing_method":theorem["parsing_method"]},"qualifications":["Dataset-extracted statement with expanded macros; full original publication, definitions and proof are not supplied by this record."]}));
                for slogan_row in state.rows("SELECT row_id,payload,row_group,row_in_group FROM dataset_rows WHERE dataset=? AND table_name='theorem_slogan' AND parent_id=? ORDER BY row_id", &[dataset.clone().into(), theorem_id.into()])? {
                    let slogan: Value = serde_json::from_str(slogan_row[1].text()?)?;
                    passages.push(json!({"passage_id":format!("slogan-{}",slogan_row[0].text()?),"ordinal":passages.len(),"text":slogan["slogan"],"representation":"generated_description",
                        "location":{"dataset":dataset,"table":"theorem_slogan","slogan_id":slogan_row[0].text()?,"theorem_id":theorem_id,"row_group":slogan_row[2].integer()?,"row_in_group":slogan_row[3].integer()?,"input_sha256":files["theorem_slogan.parquet"].1["sha256"]},
                        "extraction_recipe":{"id":RECIPE,"implementation_sha256":implementation_sha256,"model":slogan["model"],"prompt_id":slogan["prompt_id"],"dataset_revision":revision},"qualifications":["Generated discovery description; may omit hypotheses, proof details and context. Inspect the statement and exact original before reliance."]}));
                }
            }
            let metadata_only = passages.is_empty();
            if metadata_only {
                passages.push(dataset_metadata_passage(
                    &paper,
                    json!({"dataset":dataset,"table":"paper","paper_id":paper_id,"row_group":row[2].integer()?,"row_in_group":row[3].integer()?,"input_sha256":files["paper.parquet"].1["sha256"]}),
                    json!({"id":RECIPE,"implementation_sha256":implementation_sha256,"dataset_revision":revision}),
                ));
            }
            let original_table = if metadata_only {
                "paper.parquet"
            } else {
                "theorem.parquet"
            };
            let passages = fragment_dataset_passages(passages)?;
            let source = json!({"source_id":source_id,"work_id":format!("theoremsearch:paper:{paper_id}"),"version":revision,"title":paper["title"],"corpus":"external","mission_id":null,"source_commit":null,
                "original":{"kind":"dataset","sha256":files[original_table].1["sha256"],"relative_path":files[original_table].1["relative_path"],"media_type":"application/vnd.apache.parquet","dataset_revision":revision,"artifacts":files.values().map(|x|x.1.clone()).collect::<Vec<_>>()},
                "metadata":{"publication":paper,"dataset":dataset,"original_publication_availability":"not_acquired_by_dataset","exact_publication_version":"not_independently_verified","metadata_only":metadata_only,"paper_row":{"row_group":row[2].integer()?,"row_in_group":row[3].integer()?}},
                "qualifications":["Dataset revision identifies these extracted records, not an independently verified publication version. A statement or slogan is not a complete paper or proof."],"relations":[],"availability":if metadata_only{"partial"}else{"available"},"passages":passages});
            import_source(engine, state, source, &input_fingerprint)?;
            completed += 1;
        }
        progress.event(json!({"phase":"dataset_sources","completed":completed,"total":total,"remaining":total-completed as i64,"last_paper_id":cursor}))?;
    }
    Ok(completed)
}

pub fn run(config: Config) -> Result<Value> {
    install_signal_handlers();
    if !config.library_root.is_absolute()
        || config.library_root.canonicalize()? != config.library_root
    {
        return Err(error("exact absolute library_root required"));
    }
    if !config.output_root.is_absolute() || !config.index_path.is_absolute() {
        return Err(error("absolute preparation and index paths required"));
    }
    if config.output_root.starts_with(&config.library_root)
        || config.index_path.starts_with(&config.library_root)
    {
        return Err(error(
            "derived work must be separate from acquired original custody",
        ));
    }
    private_dir(&config.output_root)?;
    let progress = Progress::open(&config.output_root)?;
    let state = initialize_state(&config.output_root.join("ingest-state.sqlite"))?;
    let mut engine = Engine::open(&config.index_path, true)?;
    let inputs = records_from_manifests(&config)?;
    let transcriptions = transcriptions::load(config.transcription_manifest.as_deref())?;
    if !transcriptions.is_empty()
        && !inputs
            .iter()
            .any(|input| transcriptions.contains_key(&input.source_id))
    {
        return Err(error(
            "transcription manifest has no source in the selected acquired cohort",
        ));
    }
    let coverage_scope = format!(
        "external-acquisition:{}",
        digest(&serde_json::to_vec(
            &json!({"sources":config.source_ids,"dataset":config.include_dataset,"dataset_paper_ids":config.dataset_paper_ids})
        )?)
    );
    engine.execute(json!({"operation":"set_coverage","scope":coverage_scope,"coverage":{"corpus":"external","status":"preparing","original_sources_selected":inputs.len(),"dataset_selected":config.include_dataset,"scope_source_ids":config.source_ids,"dataset_paper_ids":config.dataset_paper_ids,"interpretation":"A preparing or interrupted collection is not complete searchable coverage. Original bytes and per-source extraction qualifications remain distinct."}}))?;
    let recipe = extraction_recipe(config.ocr)?;
    atomic_json(&config.output_root.join("recipe.json"), &recipe)?;
    let mut completed = 0;
    let mut failures = Vec::new();
    progress.event(json!({"phase":"original_sources","completed":0,"total":inputs.len(),"remaining":inputs.len(),"recipe":recipe}))?;
    let workers = thread::available_parallelism()?
        .get()
        .min(inputs.len().max(1));
    let next = AtomicUsize::new(0);
    thread::scope(|scope| -> Result<()> {
        // Backpressure bounds completed-source memory while the single index
        // writer commits. Worker count uses the guest's actual CPU availability.
        let (tx, rx) = mpsc::sync_channel(workers * 2);
        for _ in 0..workers {
            let tx = tx.clone();
            let inputs = &inputs;
            let config = &config;
            let recipe = &recipe;
            let next = &next;
            let progress = progress.clone();
            let transcriptions = &transcriptions;
            scope.spawn(move || {
                loop {
                    if stop_requested() {
                        break;
                    }
                    let n = next.fetch_add(1, Ordering::Relaxed);
                    let Some(input) = inputs.get(n) else {
                        break;
                    };
                    let result = prepare_input(
                        input,
                        &config.library_root,
                        &config.output_root,
                        recipe,
                        config.ocr,
                        &progress,
                        transcriptions.get(&input.source_id),
                    );
                    if tx.send((input.source_id.clone(), result)).is_err() {
                        break;
                    }
                }
            });
        }
        drop(tx);
        let mut attempted = 0;
        for (source_id, prepared) in rx {
            interrupted()?;
            attempted += 1;
            let result = prepared.and_then(|(source, fingerprint)| {
                import_source(&mut engine, &state, source, &fingerprint)
            });
            match result {
                Ok(receipt) => {
                    completed += 1;
                    progress.event(json!({"phase":"original_sources","source_id":source_id,"completed":completed,"failed":failures.len(),"total":inputs.len(),"remaining":inputs.len()-attempted,"engine":receipt}))?;
                }
                Err(e) => {
                    interrupted()?;
                    let failure = json!({"source_id":source_id,"error":e.to_string()});
                    progress.event(json!({"phase":"source_failed","failure":failure}))?;
                    failures.push(failure);
                }
            }
        }
        interrupted()?;
        Ok(())
    })?;
    let dataset_sources = if config.include_dataset {
        import_dataset(&config, &mut engine, &state, &progress)?
    } else {
        0
    };
    let result = json!({"status":if failures.is_empty(){"ok"}else{"partial"},"original_sources_completed":completed,"original_sources_selected":inputs.len(),"dataset_sources_completed":dataset_sources,"failures":failures,"progress_path":config.output_root.join("progress.jsonl"),"scientific_store_effects":"none","embedding_effects":"none"});
    let summary_path = config
        .library_root
        .join("_acquisition/collection-summary.json");
    let known_unacquired = if summary_path.exists() {
        read_json(&summary_path)?
            .get("unresolved_download_failures")
            .cloned()
            .unwrap_or(json!([]))
    } else {
        json!([])
    };
    engine.execute(json!({"operation":"set_coverage","scope":coverage_scope,"coverage":{"corpus":"external","status":result["status"],"original_sources_selected":inputs.len(),"original_sources_completed":completed,"dataset_selected":config.include_dataset,"dataset_sources_completed":dataset_sources,"scope_source_ids":config.source_ids,"dataset_paper_ids":config.dataset_paper_ids,"failed_sources":result["failures"],"known_unacquired_sources":known_unacquired,"mathematical_transcription":"Not certified; inspect per-source/page extraction qualifications and original pages.","embeddings":"Not performed by acquisition ingestion."}}))?;
    atomic_json(&config.output_root.join("result.json"), &result)?;
    progress.event(json!({"phase":"complete","result":result}))?;
    Ok(result)
}

#[cfg(test)]
mod tests;
