//! Derived mathematical discovery. Scientific custody and authorization remain
//! with Core; this engine never opens a Mission database or admits a claim.
mod reader_turns;
pub mod embeddings;
pub mod fork;
pub mod ingest;
pub mod population;
mod prewarm;
mod search;
pub(crate) mod source_fidelity;
mod transport;
pub use search::cache::SearchCache;
pub mod sqlite;

use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlite::{Cell, Db};
use std::collections::HashSet;
use std::fmt;
use std::io::Read;
use std::path::Path;
use std::path::PathBuf;
use std::sync::atomic::AtomicBool;
use std::sync::{Arc, Mutex};
use unicode_casefold::UnicodeCaseFold;

pub type Result<T> = std::result::Result<T, Error>;
pub static STOP_REQUESTED: AtomicBool = AtomicBool::new(false);
#[derive(Clone, Debug)]
pub struct Error {
    pub code: String,
    pub message: String,
    pub details: Option<Value>,
}
impl Error {
    pub fn new(code: &str, message: &str) -> Self {
        Self {
            code: code.into(),
            message: message.into(),
            details: None,
        }
    }
    pub fn with_details(mut self, details: Value) -> Self {
        self.details = Some(details);
        self
    }
}
impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}: {}", self.code, self.message)
    }
}
impl std::error::Error for Error {}
impl From<std::io::Error> for Error {
    fn from(_: std::io::Error) -> Self {
        Self::new(
            "io_error",
            "Selected discovery resource could not be accessed",
        )
    }
}
impl From<serde_json::Error> for Error {
    fn from(_: serde_json::Error) -> Self {
        Self::new("invalid_json", "Invalid discovery JSON")
    }
}

pub fn sha256(bytes: &[u8]) -> String {
    hex_digest(&Sha256::digest(bytes))
}
pub fn hex_digest(bytes: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut result = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        result.push(HEX[(byte >> 4) as usize] as char);
        result.push(HEX[(byte & 15) as usize] as char);
    }
    result
}
pub fn text<'a>(value: &'a Value, key: &str) -> Result<&'a str> {
    value
        .get(key)
        .and_then(Value::as_str)
        .filter(|v| !v.is_empty())
        .ok_or_else(|| Error::new("invalid_request", &format!("{key} requires nonempty text")))
}
pub fn fold(value: &str) -> String {
    value.case_fold().collect()
}
fn json_cell(value: &Value) -> Result<Cell> {
    Ok(Cell::Text(serde_json::to_string(value)?))
}
fn optional_text(value: &Value, key: &str) -> Cell {
    value
        .get(key)
        .and_then(Value::as_str)
        .map(Cell::from)
        .unwrap_or(Cell::Null)
}
fn optional_integer(value: &Value, key: &str) -> Cell {
    value
        .get(key)
        .and_then(Value::as_i64)
        .map(Cell::from)
        .unwrap_or(Cell::Null)
}
fn source_available(value: &str) -> bool {
    matches!(value, "available" | "partial")
}
fn passage_key(handle: &str) -> Result<(&str, &str)> {
    let mut fields = handle.split(':');
    match (fields.next(), fields.next(), fields.next(), fields.next()) {
        (Some("rd1"), Some(record), Some(passage), None) => Ok((record, passage)),
        _ => Err(Error::new(
            "invalid_handle",
            "Expected exact discovery passage handle",
        )),
    }
}

fn header_fields(value: &Value, names: &[&str]) -> Value {
    // A publisher-defined object under a familiar key must not expand this
    // projection to include arbitrary content.
    let mut fields = json!({});
    for &name in names {
        if let Some(field) = value.get(name).filter(|v| !v.is_object() && !v.is_array()) {
            fields[name] = field.clone();
        }
    }
    fields
}

pub fn request_error(id: Option<&Value>, error: &Error) -> Value {
    let mut value =
        json!({"status":"error","id":id,"error":{"code":error.code,"message":error.message}});
    if let Some(details) = &error.details {
        value["error"]["details"] = details.clone();
    }
    value
}

pub struct Engine {
    pub(crate) db: Db,
    writable: bool,
    pub(crate) index_id: String,
    pub(crate) index_file_identity: (u64, u64),
    pub(crate) search_cache: Arc<SearchCache>,
    reader: Option<Arc<std::os::unix::net::UnixStream>>,
    pub(crate) embeddings: Option<Arc<Mutex<embeddings::EmbeddingProcess>>>,
    embedding_identity: Option<Value>,
    sources: Option<SourceConfig>,
}
#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SourceConfig {
    pub external_library_root: PathBuf,
    pub output_root: PathBuf,
    #[serde(default)]
    pub internal_roots: Vec<InternalRoot>,
}
#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct InternalRoot {
    pub project_id: String,
    pub mission_id: String,
    pub root_identity: String,
    pub root: PathBuf,
}
impl Engine {
    /// Used only to order waiting numerical turns. No request bytes are read.
    pub fn bind_reader(&mut self, peer: &std::os::unix::net::UnixStream) -> std::io::Result<()> {
        self.reader = Some(Arc::new(peer.try_clone()?));
        Ok(())
    }

    pub fn open(path: &Path, writable: bool) -> Result<Self> {
        use std::os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt};
        if !path.is_absolute() {
            return Err(Error::new(
                "invalid_path",
                "Discovery index path must be absolute",
            ));
        }
        if path
            .symlink_metadata()
            .is_ok_and(|m| m.file_type().is_symlink())
        {
            return Err(Error::new(
                "invalid_path",
                "Discovery index must not be a symlink",
            ));
        }
        if writable && !path.exists() {
            std::fs::OpenOptions::new()
                .write(true)
                .create_new(true)
                .mode(0o600)
                .open(path)?;
        }
        if path.metadata()?.permissions().mode() & 0o077 != 0 {
            return Err(Error::new(
                "index_permissions",
                "Discovery index must be private to its owner",
            ));
        }
        let db = Db::open(path, writable)?;
        let metadata = path.metadata()?;
        if writable {
            db.exec(include_str!("schema.sql"))?;
            source_fidelity::migrate(&db)?;
            // Additive upgrade of predeployment derived queues. Atomic DDL and
            // backfill preserve all committed vectors and unfinished work.
            // Read-only request connections never perform this migration.
            let pending_columns = db.rows("PRAGMA table_info(embedding_pending)", &[])?;
            if !pending_columns
                .iter()
                .any(|r| r[1].text().ok() == Some("text_bytes"))
            {
                db.exec("BEGIN IMMEDIATE")?;
                let migration = (|| {
                    db.exec("ALTER TABLE embedding_pending ADD COLUMN text_bytes INTEGER NOT NULL DEFAULT 0 CHECK(text_bytes>=0)")?;
                    db.exec("UPDATE embedding_pending SET text_bytes=(SELECT length(CAST(p.text AS BLOB)) FROM passages p WHERE p.id=embedding_pending.passage_id)")?;
                    db.exec("CREATE INDEX embedding_pending_lengths ON embedding_pending(recipe_id,text_bytes,text_sha256)")?;
                    db.exec("COMMIT")
                })();
                if migration.is_err() {
                    let _ = db.exec("ROLLBACK");
                }
                migration?;
            } else {
                db.exec("CREATE INDEX IF NOT EXISTS embedding_pending_lengths ON embedding_pending(recipe_id,text_bytes,text_sha256)")?;
            }
            let mut random = [0u8; 32];
            std::fs::File::open("/dev/urandom")?.read_exact(&mut random)?;
            db.run(
                "INSERT OR IGNORE INTO meta(key,value) VALUES('index_id',?)",
                &[sha256(&random).into()],
            )?;
        } else {
            db.exec("PRAGMA query_only=ON; PRAGMA foreign_keys=ON;")?;
        }
        if db.scalar(
            "SELECT CAST(value AS INTEGER) FROM meta WHERE key='schema_version'",
            &[],
        )? != 1
        {
            return Err(Error::new(
                "index_schema_unavailable",
                "Selected discovery index schema is unsupported",
            ));
        }
        let index_id = db
            .rows("SELECT value FROM meta WHERE key='index_id'", &[])?
            .first()
            .and_then(|r| r.first())
            .ok_or_else(|| Error::new("index_corrupt", "Missing index identity"))?
            .text()?
            .to_owned();
        Ok(Self {
            db,
            writable,
            index_id,
            index_file_identity: (metadata.dev(), metadata.ino()),
            search_cache: Arc::new(SearchCache::default()),
            reader: None,
            embeddings: None,
            embedding_identity: None,
            sources: None,
        })
    }
    pub fn shared_search_cache(&self) -> Arc<SearchCache> {
        self.search_cache.clone()
    }
    pub fn use_shared_search_cache(&mut self, cache: Arc<SearchCache>) {
        self.search_cache = cache;
    }
    pub fn set_embedding_process(&mut self, config: embeddings::EmbeddingConfig) -> Result<()> {
        let identity = json!({"recipe_id":config.recipe_id,"dimensions":config.dimensions,
            "reranker_recipe_id":config.reranker_recipe_id,"rerank_candidates_per_pool":config.rerank_candidates_per_pool});
        let process = embeddings::EmbeddingProcess::new(config)?;
        self.embedding_identity = Some(identity);
        self.embeddings = Some(Arc::new(Mutex::new(process)));
        Ok(())
    }
    pub fn shared_embedding_process(&self) -> Option<Arc<Mutex<embeddings::EmbeddingProcess>>> {
        self.embeddings.clone()
    }
    pub fn use_shared_embedding_process(
        &mut self,
        process: Option<Arc<Mutex<embeddings::EmbeddingProcess>>>,
        identity: Option<Value>,
    ) {
        self.embeddings = process;
        self.embedding_identity = identity;
    }
    pub fn embedding_identity(&self) -> Option<Value> {
        self.embedding_identity.clone()
    }
    pub fn set_source_config(&mut self, config: SourceConfig) -> Result<()> {
        if !config.external_library_root.is_absolute()
            || !config.output_root.is_absolute()
            || config.internal_roots.iter().any(|r| !r.root.is_absolute())
        {
            return Err(Error::new(
                "source_config_invalid",
                "All enrolled original and derived-output roots must be absolute",
            ));
        }
        self.sources = Some(config);
        Ok(())
    }
    pub fn source_config(&self) -> Option<SourceConfig> {
        self.sources.clone()
    }
    fn source_root(&self, source: &Value) -> Result<&Path> {
        let config = self.sources.as_ref().ok_or_else(|| {
            Error::new(
                "source_reader_unavailable",
                "Original-source reading is not configured",
            )
        })?;
        if source.get("corpus").and_then(Value::as_str) == Some("external") {
            return Ok(&config.external_library_root);
        }
        let metadata = &source["metadata"];
        // The index namespace survives a stopped transfer. Original file
        // custody follows the physical Store that accepted this revision.
        let physical_origin = match metadata.get("source_binding") {
            Some(binding) => binding["root_identity"].as_str(),
            None => metadata["root_identity"].as_str(),
        };
        config
            .internal_roots
            .iter()
            .find(|r| {
                source["metadata"]["project_id"].as_str() == Some(r.project_id.as_str())
                    && source["mission_id"].as_str() == Some(r.mission_id.as_str())
                    && physical_origin == Some(r.root_identity.as_str())
            })
            .map(|r| r.root.as_path())
            .ok_or_else(|| {
                Error::new(
                    "source_root_unavailable",
                    "The exact internal source root is not enrolled for original reading",
                )
            })
    }
    pub(crate) fn generation(&self) -> Result<i64> {
        self.db.scalar(
            "SELECT CAST(value AS INTEGER) FROM meta WHERE key='generation'",
            &[],
        )
    }
    fn next_generation(&self) -> Result<i64> {
        self.db.run(
            "UPDATE meta SET value=CAST(value AS INTEGER)+1 WHERE key='generation'",
            &[],
        )?;
        self.generation()
    }
    pub(crate) fn snapshot(&self, request: &Value) -> Result<i64> {
        if request
            .get("index_id")
            .is_some_and(|v| v.as_str() != Some(self.index_id.as_str()))
        {
            return Err(Error::new(
                "index_identity_mismatch",
                "Selected discovery index identity changed",
            ));
        }
        let generation = self.generation()?;
        let selected = match request.get("snapshot") {
            None => generation,
            Some(value) => value.as_i64().ok_or_else(|| {
                Error::new(
                    "invalid_request",
                    "snapshot must be an exact integer generation",
                )
            })?,
        };
        if selected < 0 || selected > generation {
            return Err(Error::new(
                "snapshot_unavailable",
                "Selected discovery generation is unavailable",
            ));
        }
        Ok(selected)
    }
    fn mutation(&self) -> Result<()> {
        if self.writable {
            Ok(())
        } else {
            Err(Error::new(
                "read_only",
                "This discovery owner permits reads only",
            ))
        }
    }
    pub fn execute(&mut self, request: Value) -> Result<Value> {
        self.execute_with_search_binding(request, None)
    }
    /// Give a requesting reader the actual selection before doing expensive
    /// matching. The notification neither executes a second selection nor
    /// supplies an authorization, a page or a successful terminal result.
    pub fn execute_with_search_binding(
        &mut self,
        request: Value,
        on_binding: Option<&mut dyn FnMut(Value) -> Result<()>>,
    ) -> Result<Value> {
        let operation = text(&request, "operation")?;
        let mut result = match operation {
            "usage" => usage(),
            "status" => self.status(&request)?,
            "prewarm" => {
                self.mutation()?;
                self.prewarm()?
            }
            "has_source" => {
                self.mutation()?;
                json!({"generation":self.generation()?,"present":self.db.scalar("SELECT COUNT(*) FROM sources WHERE record_id=?",&[text(&request,"record_id")?.into()])?>0})
            }
            "ingest_source" => {
                self.mutation()?;
                self.ingest_source(
                    request
                        .get("source")
                        .ok_or_else(|| Error::new("invalid_request", "source is required"))?,
                )?
            }
            "put_embeddings" => {
                self.mutation()?;
                self.put_embeddings(&request)?
            }
            "embed_pending" => {
                self.mutation()?;
                self.embed_pending(&request)?
            }
            "population_prepare" => {
                self.mutation()?;
                self.population_prepare(&request)?
            }
            "population_status" => self.population_status(&request)?,
            "population_embed" => {
                self.mutation()?;
                self.population_embed(&request)?
            }
            "set_source_state" => {
                self.mutation()?;
                self.set_source_state(&request)?
            }
            "set_source_current" => {
                self.mutation()?;
                self.set_source_current(&request)?
            }
            "set_coverage" => {
                self.mutation()?;
                self.set_coverage(&request)?
            }
            "search" => self.search(&request, on_binding)?,
            "read" => self.read(&request)?,
            "external_source_headers" => self.external_source_headers(&request)?,
            "render_page" => self.render_page(&request)?,
            "prepare_original" => {
                self.mutation()?;
                self.prepare_original(&request)?
            }
            _ => {
                return Err(Error::new(
                    "unsupported_operation",
                    "Unsupported discovery operation; read usage",
                ));
            }
        };
        result["status"] = json!("ok");
        result["operation"] = json!(operation);
        result["index_id"] = json!(self.index_id);
        if let Some(id) = request.get("id") {
            result["id"] = id.clone();
        }
        Ok(result)
    }
    pub(crate) fn scoped_coverage(&self, request: &Value, snapshot: i64) -> Result<Vec<Value>> {
        let explicit = request.get("corpora").and_then(Value::as_array);
        let external =
            explicit.is_none_or(|values| values.iter().any(|v| v.as_str() == Some("external")));
        let internal =
            explicit.is_none_or(|values| values.iter().any(|v| v.as_str() == Some("internal")));
        let mut coverage = Vec::new();
        for row in self.db.rows("SELECT c.document FROM coverage c WHERE c.generation=(SELECT MAX(generation) FROM coverage WHERE scope=c.scope AND generation<=?)",&[snapshot.into()])? {
            let document:Value=serde_json::from_str(row[0].text()?)?;
            let admitted=match document.get("corpus").and_then(Value::as_str) {
                Some("external")=>external,
                Some("internal")=>internal&&["project_id","mission_id","root_identity"].iter().all(|key|request.get(*key).and_then(Value::as_str).is_some_and(|value|document.get(*key).and_then(Value::as_str)==Some(value))),
                _=>false,
            };
            if admitted{coverage.push(document);}
        }
        Ok(coverage)
    }
    fn status(&self, request: &Value) -> Result<Value> {
        let generation = self.snapshot(request)?;
        let coverage = self.scoped_coverage(request, generation)?;
        Ok(
            json!({"generation":generation,"snapshot":generation,"recipe_id":self.embedding_identity.as_ref().and_then(|v|v.get("recipe_id")),"dimensions":self.embedding_identity.as_ref().and_then(|v|v.get("dimensions")),
            "coverage":coverage,"embedding_runtime_configured":self.embeddings.is_some(),"scientific_authority":false}),
        )
    }
    fn ingest_source(&self, source: &Value) -> Result<Value> {
        if source["metadata"].get("capture_transport").is_some()
            || text(source, "source_id")?.starts_with(transport::SOURCE_PREFIX)
        {
            return Err(Error::new(
                "invalid_source",
                "Only validated captures can supply transport projections",
            ));
        }
        self.insert_source(source, None)
    }

    fn insert_source(
        &self,
        source: &Value,
        projection: Option<&transport::Projection>,
    ) -> Result<Value> {
        let source_id = text(source, "source_id")?;
        let corpus = text(source, "corpus")?;
        if !matches!(corpus, "internal" | "external") {
            return Err(Error::new(
                "invalid_source",
                "corpus must be internal or external",
            ));
        }
        if corpus == "internal" {
            text(source, "mission_id")?;
            if !source
                .get("source_commit")
                .and_then(Value::as_i64)
                .is_some_and(|n| n >= 0)
            {
                return Err(Error::new(
                    "invalid_source",
                    "Internal source requires its exact source_commit",
                ));
            }
            text(&source["metadata"], "source_handle")?;
            text(&source["metadata"], "project_id")?;
        }
        let digest = text(&source["original"], "sha256")?;
        if digest.len() != 64 || !digest.bytes().all(|c| c.is_ascii_hexdigit()) {
            return Err(Error::new(
                "invalid_source",
                "Original byte SHA256 is required",
            ));
        }
        let passages = source
            .get("passages")
            .and_then(Value::as_array)
            .ok_or_else(|| {
                Error::new(
                    "invalid_source",
                    "Source requires passages, including an empty array for unavailable extraction",
                )
            })?;
        let mut ids = HashSet::new();
        let mut ordinals = HashSet::new();
        for passage in passages {
            let id = text(passage, "passage_id")?;
            if id.contains(':') || !ids.insert(id) {
                return Err(Error::new(
                    "invalid_source",
                    "Passage IDs must be unique and contain no colon",
                ));
            }
            let ordinal = passage
                .get("ordinal")
                .and_then(Value::as_i64)
                .filter(|n| *n >= 0)
                .ok_or_else(|| {
                    Error::new("invalid_source", "Passage ordinal must be nonnegative")
                })?;
            if !ordinals.insert(ordinal) {
                return Err(Error::new(
                    "invalid_source",
                    "Passage ordinals must be unique",
                ));
            }
            text(passage, "text")?;
            text(passage, "representation")?;
            if !passage.get("location").is_some_and(Value::is_object) {
                return Err(Error::new(
                    "invalid_source",
                    "Passage requires source location",
                ));
            }
        }
        // The identity covers the entire submitted source. The much smaller
        // stored manifest excludes passages, which have their own exact rows.
        let record_id = sha256(&serde_json::to_vec(source)?);
        if self.db.scalar(
            "SELECT COUNT(*) FROM sources WHERE record_id=?",
            &[record_id.clone().into()],
        )? != 0
        {
            return Ok(
                json!({"record_id":record_id,"generation":self.generation()?,"passages":passages.len(),"unchanged":true}),
            );
        }
        let fields = source
            .as_object()
            .ok_or_else(|| Error::new("invalid_source", "Source must be an object"))?;
        let manifest = Value::Object(
            fields
                .iter()
                .filter(|(key, _)| key.as_str() != "passages")
                .map(|(key, value)| (key.clone(), value.clone()))
                .collect(),
        );
        self.db.exec("BEGIN IMMEDIATE")?;
        let outcome = (|| {
            let generation = self.next_generation()?;
            self.db.run("INSERT INTO sources(record_id,source_id,corpus,mission_id,source_commit,generation,manifest) VALUES(?,?,?,?,?,?,?)",
                &[record_id.clone().into(),source_id.into(),corpus.into(),optional_text(source,"mission_id"),optional_integer(source,"source_commit"),generation.into(),json_cell(&manifest)?])?;
            for passage in passages {
                let body = text(passage, "text")?;
                let digest = sha256(body.as_bytes());
                self.db.run("INSERT INTO passages(record_id,passage_id,ordinal,text,folded,text_sha256,representation,descriptor) VALUES(?,?,?,?,?,?,?,?)",
                    &[record_id.clone().into(),text(passage,"passage_id")?.into(),passage["ordinal"].as_i64().unwrap().into(),body.into(),fold(body).into(),digest.as_str().into(),text(passage,"representation")?.into(),json_cell(passage)?])?;
                self.db.run("INSERT OR IGNORE INTO embedding_pending(recipe_id,text_sha256,passage_id,text_bytes) SELECT r.recipe_id,?,?,? FROM embedding_recipes r WHERE NOT EXISTS(SELECT 1 FROM vectors v WHERE v.recipe_id=r.recipe_id AND v.text_sha256=?)",&[digest.as_str().into(),self.db.last_id().into(),(body.len() as i64).into(),digest.as_str().into()])?;
            }
            let availability = source
                .get("availability")
                .and_then(Value::as_str)
                .unwrap_or("available");
            if !matches!(
                availability,
                "available" | "partial" | "unavailable" | "quarantined" | "disposed"
            ) {
                return Err(Error::new(
                    "invalid_source",
                    "Unsupported source availability",
                ));
            }
            if self.db.scalar(
                "SELECT COUNT(*) FROM source_state WHERE source_id=?",
                &[source_id.into()],
            )? == 0
            {
                self.db.run("INSERT INTO source_state(source_id,generation,availability,notices) VALUES(?,?,?,?)",&[source_id.into(),generation.into(),availability.into(),json_cell(source.get("relations").unwrap_or(&json!([])))?])?;
                source_fidelity::project(
                    &self.db,
                    source_id,
                    generation,
                    source.get("relations").unwrap_or(&json!([])),
                )?;
            }
            self.db.run("INSERT INTO source_current(source_id,project_commit,generation,current) VALUES(?,?,?,1)",&[source_id.into(),source.get("source_commit").and_then(Value::as_i64).unwrap_or(0).into(),generation.into()])?;
            if let Some(projection) = projection {
                projection.bind(&self.db, source_id, &record_id, generation)?;
            }
            self.db.exec("COMMIT")?;
            Ok(
                json!({"record_id":record_id,"generation":generation,"passages":passages.len(),"unchanged":false}),
            )
        })();
        if outcome.is_err() {
            let _ = self.db.exec("ROLLBACK");
        }
        outcome
    }
    fn set_source_state(&self, request: &Value) -> Result<Value> {
        let id = text(request, "source_id")?;
        let availability = text(request, "availability")?;
        if !matches!(
            availability,
            "available" | "partial" | "unavailable" | "quarantined" | "disposed"
        ) {
            return Err(Error::new("invalid_request", "Unsupported availability"));
        }
        if self.db.scalar(
            "SELECT COUNT(*) FROM sources WHERE source_id=?",
            &[id.into()],
        )? == 0
        {
            return Err(Error::new("source_not_found", "Source identity is absent"));
        }
        let notices = request
            .get("notices")
            .filter(|v| v.is_array())
            .ok_or_else(|| {
                Error::new(
                    "invalid_request",
                    "notices must explicitly identify known relations",
                )
            })?;
        let previous = transport::own_state(self, id)?;
        source_fidelity::validate_notices(&self.db, id, notices)?;
        if previous.0 == availability && previous.1 == *notices {
            return Ok(json!({"generation":self.generation()?,"unchanged":true}));
        }
        self.db.exec("BEGIN IMMEDIATE")?;
        let result = (|| {
            let generation = self.next_generation()?;
            transport::publish_state(self, id, generation, availability, notices)?;
            self.db.exec("COMMIT")?;
            Ok(json!({"generation":generation,"source_id":id}))
        })();
        if result.is_err() {
            let _ = self.db.exec("ROLLBACK");
        }
        result
    }
    fn set_source_current(&self, request: &Value) -> Result<Value> {
        let source_id = text(request, "source_id")?;
        let cut = request
            .get("project_commit")
            .and_then(Value::as_i64)
            .filter(|n| *n >= 0)
            .ok_or_else(|| {
                Error::new(
                    "invalid_request",
                    "current membership requires exact nonnegative project_commit",
                )
            })?;
        let current = request
            .get("current")
            .and_then(Value::as_bool)
            .ok_or_else(|| {
                Error::new(
                    "invalid_request",
                    "current membership requires boolean current",
                )
            })?;
        if self.db.scalar(
            "SELECT COUNT(*) FROM sources WHERE source_id=?",
            &[source_id.into()],
        )? == 0
        {
            return Err(Error::new("source_not_found", "Source identity is absent"));
        }
        let previous=self.db.rows("SELECT current FROM source_current WHERE source_id=? AND project_commit=? ORDER BY generation DESC LIMIT 1",&[source_id.into(),cut.into()])?;
        if previous
            .first()
            .is_some_and(|r| r[0].integer().ok() == Some(i64::from(current)))
        {
            return Ok(json!({"generation":self.generation()?,"unchanged":true}));
        }
        self.db.exec("BEGIN IMMEDIATE")?;
        let result = (|| {
            let generation = self.next_generation()?;
            self.db.run(
                "INSERT INTO source_current VALUES(?,?,?,?)",
                &[
                    source_id.into(),
                    cut.into(),
                    generation.into(),
                    i64::from(current).into(),
                ],
            )?;
            self.db.exec("COMMIT")?;
            Ok(json!({"generation":generation}))
        })();
        if result.is_err() {
            let _ = self.db.exec("ROLLBACK");
        }
        result
    }
    fn set_coverage(&self, request: &Value) -> Result<Value> {
        let scope = text(request, "scope")?;
        let value = request
            .get("coverage")
            .filter(|v| v.is_object())
            .ok_or_else(|| Error::new("invalid_request", "coverage object is required"))?;
        let previous = self.db.rows(
            "SELECT document,generation FROM coverage WHERE scope=? ORDER BY generation DESC LIMIT 1",
            &[scope.into()],
        )?;
        let mut declaration = value.clone();
        if !transport::prepare(self, &mut declaration, previous.first().map(Vec::as_slice))? {
            return Ok(json!({"generation":self.generation()?,"unchanged":true}));
        }
        self.db.exec("BEGIN IMMEDIATE")?;
        let result = (|| {
            let generation = self.next_generation()?;
            self.db.run(
                "INSERT INTO coverage VALUES(?,?,?)",
                &[scope.into(), generation.into(), json_cell(&declaration)?],
            )?;
            self.db.exec("COMMIT")?;
            Ok(json!({"generation":generation}))
        })();
        if result.is_err() {
            let _ = self.db.exec("ROLLBACK");
        }
        result
    }
    pub(crate) fn state(&self, source_id: &str) -> Result<(String, Value, i64)> {
        let rows=self.db.rows("SELECT availability,notices,generation FROM source_state WHERE source_id=? ORDER BY generation DESC LIMIT 1",&[source_id.into()])?;
        let row = rows
            .first()
            .ok_or_else(|| Error::new("index_corrupt", "Source state is absent"))?;
        Ok((
            row[0].text()?.into(),
            serde_json::from_str(row[1].text()?)?,
            row[2].integer()?,
        ))
    }
    fn resolve_notice_targets(&self, notices: Value) -> Result<Value> {
        let observed_generation = self.generation()?;
        let mut notices = notices;
        if let Some(items) = notices.as_array_mut() {
            for notice in items {
                let Some(target) = notice
                    .get("target_source_id")
                    .and_then(Value::as_str)
                    .filter(|v| !v.is_empty())
                else {
                    continue;
                };
                let rows = self.db.rows("SELECT record_id,json_extract(manifest,'$.original.sha256'),generation FROM sources WHERE source_id=? AND generation<=? ORDER BY generation DESC", &[target.into(),observed_generation.into()])?;
                let mut resolution = json!({"state":"not_indexed","observed_index_id":self.index_id,"observed_generation":observed_generation,"meaning":"Current index observation; mathematical applicability and read authorization require examination"});
                if !rows.is_empty() {
                    let originals = rows
                        .iter()
                        .map(|row| row[1].text())
                        .collect::<Result<HashSet<_>>>()?;
                    if originals.len() != 1 {
                        resolution["state"] = json!("ambiguous_original");
                    } else if !source_available(&self.state(target)?.0) {
                        resolution["state"] = json!("unavailable");
                    } else {
                        let record = rows[0][0].text()?;
                        let passages = self.db.rows("SELECT passage_id FROM passages WHERE record_id=? ORDER BY ordinal LIMIT 1", &[record.into()])?;
                        if let Some(passage) = passages.first() {
                            resolution["state"] = json!("indexed");
                            resolution["selection_basis"] = json!(
                                "latest extraction of the target identity's unchanged original bytes"
                            );
                            resolution["read"] = json!({"operation":"read","handle":format!("rd1:{record}:{}",passage[0].text()?),"index_id":self.index_id,"snapshot":observed_generation});
                        } else {
                            resolution["state"] = json!("no_readable_passage");
                        }
                    }
                }
                notice["target_resolution"] = resolution;
            }
        }
        Ok(notices)
    }
    pub(crate) fn passage(&self, id: i64) -> Result<Value> {
        let rows=self.db.rows("SELECT p.descriptor,s.manifest,s.record_id,s.source_id FROM passages p JOIN sources s ON s.record_id=p.record_id WHERE p.id=?",&[id.into()])?;
        let row = rows
            .first()
            .ok_or_else(|| Error::new("source_not_found", "Selected passage is absent"))?;
        let passage: Value = serde_json::from_str(row[0].text()?)?;
        let source: Value = serde_json::from_str(row[1].text()?)?;
        let (availability, notices, notice_generation) = self.state(row[3].text()?)?;
        if !source_available(&availability) {
            return Err(Error::new(
                "source_unavailable",
                "Selected source is not currently readable",
            ));
        }
        let notices = self.resolve_notice_targets(notices)?;
        let handle = format!("rd1:{}:{}", row[2].text()?, text(&passage, "passage_id")?);
        let mut hit = json!({"handle":handle,"record_id":row[2].text()?,"source_id":row[3].text()?,"source":source,"passage":passage,
            "availability":availability,"known_notices":notices,"notices_generation":notice_generation,
            "read":{"operation":"read","handle":handle}});
        self.attach_owner_context_navigation(&mut hit)?;
        Ok(hit)
    }
    /// Give Core the headers it needs to authorize many links in one read.
    /// Never expand a target's own notices, neighbors, or original bytes.
    fn external_source_headers(&self, request: &Value) -> Result<Value> {
        text(request, "index_id")?;
        if request.get("snapshot").is_none() {
            return Err(Error::new(
                "invalid_request",
                "External source headers require an exact snapshot",
            ));
        }
        let snapshot = self.snapshot(request)?;
        let handles = request["handles"]
            .as_array()
            .ok_or_else(|| Error::new("invalid_request", "Expected an array of handles"))?;
        let mut keys = Vec::with_capacity(handles.len());
        let mut items = Vec::with_capacity(handles.len());
        for handle in handles {
            let value = handle
                .as_str()
                .ok_or_else(|| Error::new("invalid_handle", "Expected a passage handle"))?;
            keys.push(passage_key(value)?);
            items.push(json!({"handle":value,"source":null}));
        }
        // Drive the two unique indexes from the requested keys. One array
        // binding avoids parameter limits. As in read(), pin the record at
        // the selected generation but enforce the latest availability.
        let mut rows = self.db.prepare(
            "SELECT k.key, s.record_id, p.passage_id, s.source_id,
                    (SELECT availability FROM source_state WHERE source_id=s.source_id
                     ORDER BY generation DESC LIMIT 1), s.manifest
             FROM json_each(?) k
             CROSS JOIN sources s ON s.record_id=json_extract(k.value,'$[0]')
             CROSS JOIN passages p ON p.record_id=s.record_id AND p.passage_id=json_extract(k.value,'$[1]')
             WHERE s.corpus='external' AND s.generation<=?",
            &[serde_json::to_string(&keys)?.into(), snapshot.into()],
        )?;
        const METADATA: &[&str] = &[
            "edition",
            "untrusted",
            "scientific_authority",
            "archive_schema",
            "project",
            "mission",
            "cut",
            "root",
            "citation",
            "projection",
            "passage_count",
        ];
        while let Some(row) = rows.next()? {
            let i = row[0].integer()? as usize;
            if keys[i] != (row[1].text()?, row[2].text()?) || !source_available(row[4].text()?) {
                continue;
            }
            let source: Value = serde_json::from_str(row[5].text()?)?;
            if source["corpus"] != "external" || source["source_id"] != row[3].text()? {
                return Err(Error::new("index_corrupt", "Source identity mismatch"));
            }
            items[i]["source"] = json!({
                "corpus":"external", "source_id":source["source_id"],
                "metadata":header_fields(&source["metadata"], METADATA),
                "original":header_fields(&source["original"], &["kind","dataset_revision","archive"]),
            });
        }
        Ok(json!({"snapshot":snapshot,"items":items}))
    }

    fn read(&self, request: &Value) -> Result<Value> {
        let snapshot = self.snapshot(request)?;
        let (record, passage) = passage_key(text(request, "handle")?)?;
        let rows=self.db.rows("SELECT p.id,p.ordinal,s.generation FROM passages p JOIN sources s ON s.record_id=p.record_id WHERE s.record_id=? AND p.passage_id=?",&[record.into(),passage.into()])?;
        let row = rows
            .first()
            .ok_or_else(|| Error::new("source_not_found", "Exact selected passage is absent"))?;
        if row[2].integer()? > snapshot {
            return Err(Error::new(
                "source_not_found",
                "Selected passage is absent at the chosen generation",
            ));
        }
        let mut result = self.passage(row[0].integer()?)?;
        let ordinal = row[1].integer()?;
        let before = request
            .get("before")
            .and_then(Value::as_u64)
            .unwrap_or(0)
            .min(i64::MAX as u64) as i64;
        let after = request
            .get("after")
            .and_then(Value::as_u64)
            .unwrap_or(0)
            .min(i64::MAX as u64) as i64;
        let passages=self.db.rows("SELECT descriptor FROM passages WHERE record_id=? AND ordinal>=? AND ordinal<=? ORDER BY ordinal",&[record.into(),ordinal.saturating_sub(before).into(),ordinal.saturating_add(after).into()])?
            .iter().map(|r|serde_json::from_str::<Value>(r[0].text()? ).map_err(Error::from)).collect::<Result<Vec<_>>>()?;
        result["passages"] = json!(passages);
        result["snapshot"] = json!(snapshot);
        result["completeness"] = json!("selected_source_passages");
        Ok(result)
    }
    fn render_page(&self, request: &Value) -> Result<Value> {
        let exact = self.read(request)?;
        let source = &exact["source"];
        let root = self.source_root(source)?;
        let output = &self.sources.as_ref().unwrap().output_root;
        let page = request
            .get("page_number")
            .and_then(Value::as_u64)
            .filter(|n| *n > 0)
            .ok_or_else(|| {
                Error::new(
                    "invalid_request",
                    "page_number must be positive and one-based",
                )
            })? as usize;
        let dpi = request.get("dpi").and_then(Value::as_u64).unwrap_or(150) as usize;
        let context = request
            .get("context_id")
            .and_then(Value::as_str)
            .unwrap_or("selected-original-page");
        let mut result =
            ingest::render_page(root, source, page, context, dpi, output).map_err(|_| {
                Error::new(
                    "page_render_unavailable",
                    "The selected original page could not be verified and rendered",
                )
            })?;
        result["source"] = source.clone();
        result["record_id"] = exact["record_id"].clone();
        result["snapshot"] = exact["snapshot"].clone();
        result["known_notices"] = exact["known_notices"].clone();
        Ok(result)
    }
    fn prepare_original(&self, request: &Value) -> Result<Value> {
        let source = request
            .get("source")
            .ok_or_else(|| Error::new("invalid_request", "source is required"))?;
        let root = match self.source_root(source) {
            Ok(root) => root,
            Err(err)
                if err.code == "source_root_unavailable"
                    && source["corpus"] == "internal"
                    && source["availability"] == "partial"
                    && source["metadata"]["source_family"] == "capture_artifacts"
                    && source["passages"].as_array().is_some_and(Vec::is_empty) =>
            {
                // Core has authenticated the identity and custody on the scientific
                // host. This index can expose that identity before it can extract
                // the original. A later enrolled extraction uses the same source.
                let handle = text(&source["metadata"], "capture_handle")?;
                if handle != text(&source["metadata"], "source_handle")?
                    || handle != text(&source["original"], "locator")?
                {
                    return Err(Error::new("invalid_source", "Capture identity differs"));
                }
                let title = text(source, "title")?;
                let mut partial = source.clone();
                let gap = "Only the recorded Capture identity is indexed. The original is under Core custody and its root is not enrolled on this Discovery host.";
                let mut qualifications = source.get("qualifications").cloned().unwrap_or(json!([]));
                qualifications
                    .as_array_mut()
                    .ok_or_else(|| {
                        Error::new("invalid_source", "Capture qualifications must be an array")
                    })?
                    .push(json!(gap));
                partial["qualifications"] = qualifications;
                partial["passages"] = json!([{"passage_id":"capture-identity","ordinal":0,
                    "text":title,"representation":"bibliographic_metadata",
                    "location":{"capture_handle":handle,"original_sha256":source["original"]["sha256"]},
                    "extraction_recipe":"captured_metadata","qualifications":[gap]}]);
                return Ok(
                    json!({"source":partial,"preparation":"identity_only_unenrolled_original"}),
                );
            }
            Err(err) => return Err(err),
        };
        let output = &self.sources.as_ref().unwrap().output_root;
        let prepared = ingest::prepare_original(
            root,
            source,
            output,
            request.get("ocr").and_then(Value::as_bool).unwrap_or(false),
        )
        .map_err(|_| {
            Error::new(
                "source_extraction_unavailable",
                "Exact original could not be verified and prepared",
            )
        })?;
        Ok(json!({"source":prepared}))
    }
}

pub fn usage() -> Value {
    json!({"schema_version":"tool_usage.v1","tool_id":"rh.research_discovery","status":"ok",
        "purpose":"Derived source-preserving mathematical discovery; no scientific writing or authority",
        "entrypoint":"rh-research-discovery","safe_first_calls":["rh-research-discovery usage --format json"],
        "verbs":[{"name":"usage","effects":"none"},{"name":"serve","effects":"Read selected index over stdio or a private Unix socket; --writable admits mutations over stdio or the separate admin socket"},{"name":"fork-index","effects":"Copy one held derived-index snapshot into an exclusive unpublished target, assign a fresh incarnation, then publish its file without overwriting; never copies originals or scientific state"}],
        "selectors":["--database <absolute private SQLite path>","--socket <absolute private Unix socket> (read-only operations)","--reader-group <numeric GID> (optional; explicit owned setgid2750 reader directory,0660 socket; admin remains private)","--writable (administrative operations only)","--admin-socket <private Unix socket separate from --socket, required in writable daemon mode>","--source-config <trusted local JSON source roots>","--embedding-config <trusted local JSON argv/config>","--prewarm (explicit daemon startup preparation; text remains available while warming)"],
        "fork_index":{"required":["--source <exact absolute index>","--destination <absent absolute index>","--progress-log <absent private JSONL file>","--expected-index-id <observed source incarnation>","--expected-generation <observed source generation>"],"optional":["--pages-per-step <positive SQLite page batch; default4096>","--format text|json"],"progress":"Durable total/copied/remaining pages, elapsed time and terminal publication state; output includes the same fields in both formats","signals":"SIGTERM/SIGINT stop between copy steps; a completed file is published only after standalone finalization and a new index identity","recovery":"Unpublished .fork-partial is not resumable or usable. Existing output/partial/log refuses overwrite. Reconcile exact owned partials before an explicit fresh full copy; at most the selected source page extent repeats. A post-publication failure has published=true and requires readback, not a blind retry.","duration":"Establish actual sub-hour end-to-end feasibility before a substantial copy; this operation does not provide durable mid-copy resume and must not be used for an operation expected to exceed one hour","preservation":"All derived records, vectors, notices and historical completion records copied exactly except fresh incarnation/provenance. Original file custody, Core feed state, scientific roots and deployment selection remain separate."},
        "output_formats":["text","json"],"side_effects":{"network_access":"none; Unix sockets only","scientific_writes":false},
        "operations":{"status":{},"prewarm":{"authority":"administrative endpoint or explicit startup flag","effects":"Prepare disposable signatures and retained external eligibility where present and request opportunistic exact-model residency without writing to the scientific Store or index","outcome":"warm or explicitly deferred. The pressure owner retains release and resume."},"ingest_source":{"source":"immutable source manifest with source-linked passages"},
            "put_embeddings":{"recipe_id":"exact local recipe","items":"[{text_sha256,vector}]"},
            "embed_pending":{"recipe_id":"exact configured recipe","batch_size":"actual fitting inference batch; legacy all-retained scope","population_continues":"optional true on a finite private admin socket sequence; after actual inference this preserves productive residency across commits until its final batch, error, or connection close"},
            "population_prepare":{"population_id":"explicit finite computation identity","index_id":"exact index","snapshot":"fixed generation","scope":"external_latest_representations|internal_latest_complete_representations|internal_mission_retained; the latter requires project_id, mission_id, root_identity, project_commit_cut and exact declaration generation, and includes raw and structured mathematics","recipe_id":"exact recipe","dimensions":"exact dimensions","scan_batch_size":"bounded resumable enumeration chunk"},
            "population_status":{"population_id":"exact finite population"},
            "population_embed":{"population_id":"prepared population","batch_size":"measured useful same-recipe batch"},
            "set_source_state":{"source_id":"identity","availability":"available|partial|unavailable|quarantined|disposed","notices":"identified relation array"},
            "set_coverage":{"scope":"covered acquisition/mission scope","coverage":"truthful coverage object"},
            "search":{"announce_selection":"Private Unix reader only. True sends a search_bound line with index_id, snapshot, recipe_id and ranking_profile before matching. The ordinary terminal reply follows. Clients may close after binding and resume with the same selection.","defer_unstarted":"Opt-in on fresh bounded Unix searches with announce_selection. A fully disconnected, unshared ordering still queued before its first inference may be withdrawn. Pinned resumptions never opt in.","query":"nonempty mathematical text; text mode uses whitespace terms and double-quoted literal phrases","matching":"text|literal|description|combined (default text)","text_mode":"text only: all (default) or any distinct casefolded literal clauses","exclude":"text only: array of literal phrases excluded from passage text","bibliography":"text only: title/author/identifier substrings and inclusive year_from/year_to from explicit recorded years; unknown year does not match","corpora":"internal|external array (default both)","revision_scope":"retained|current (default retained)","mission_id":"required for internal","project_commit_cut":"required for internal","snapshot":"pinned generation; initial omission selects current","index_id":"exact index identity on continuation","offset":"rank/ordered position","limit":"positive page size default25","candidate_limit":"description/combined candidate procedure default4096; text has no candidate cutoff","recipe_id":"exact model recipe for description/combined","query_vector":"trusted precomputed query, otherwise configured local runtime"},
            "external_source_headers":{"index_id":"exact reader identity","snapshot":"required generation for exact record selection","handles":"ordered array of rd1:<record SHA256>:<passage ID>","result":"Same order including repeats. Each source is null for missing, newer, unavailable or nonexternal targets, otherwise only edition identity fields. Current availability applies. Core must validate the edition before exposing navigation."},
            "read":{"handle":"rd1:<record SHA256>:<passage ID>","snapshot":"optional exact generation","before":"neighboring ordinal count default0","after":"neighboring ordinal count default0"}},
        "examples":["rh-research-discovery serve --database /private/discovery.sqlite --socket /private/reader.sock"],
        "docs":["systems/mathematical_research/services/research-discovery/README.md"],
        "errors":[{"code":"source_unavailable","meaning":"Current source security or availability prevents this read"},{"code":"embedding_unavailable","meaning":"Local mathematical matching is unavailable; no remote or lexical fallback was used"}],
        "conditions":"Core authenticates caller and revalidates internal source custody/current security before exposing every body. Index generations and semantic candidates do not establish scientific completeness."})
}
