//! Bounded structural probes for a durable, externally checkpointed verifier.
//!
//! Every request proves one bounded physical object (and fixed-height dictionary
//! lookups), never a subtree. A protected immutable read snapshot may retain one
//! validated temporal object across pagination. The caller persists returned rows,
//! frontier and cursor together. It owns exhaustive reachability/refcounts,
//! cross-page relations and temporal incoming-rectangle coverage. A successful
//! probe is deliberately NOT a complete graph or scientific-relation verdict.
use super::*;
use crate::pages::PageIo;
use crate::temporal_codec::{self as tc, Body, Bound, Node, OwnerId};
use std::cell::RefCell;

const CONTRACT: &str = "rhx.graph-probe.v1";
const MAX_ROWS: usize = 128;
const MAX_OUTPUT: usize = 16 * 1024 * 1024;
const OWNER_CACHE_ENTRIES: usize = 2048;
const OWNER_CACHE_BYTES: usize = 8 * 1024 * 1024;

/// A byte-bounded cache of already authenticated canonical identities. Numeric
/// owner order is NEVER substituted for canonical byte order. Oversized working
/// sets evict facts, not checks; a miss always uses the existing dictionary owner.
#[derive(Default)]
struct DictionaryCache {
    compact: crate::compact_dictionary::ReadCache,
    owners: BTreeMap<OwnerId, Vec<u8>>,
    owner_bytes: usize,
    owner_hits: u64,
    owner_misses: u64,
    owner_binding: Option<(
        u64,
        Option<pages::Root>,
        Option<pages::Root>,
        Option<pages::Root>,
    )>,
}
impl DictionaryCache {
    fn owner<I: PageIo + ?Sized>(
        &mut self,
        io: &mut I,
        t: &TemporalState,
        id: OwnerId,
    ) -> Result<Vec<u8>> {
        let binding = (
            t.compact.owners.next_id,
            t.compact.owners.by_digest.clone(),
            t.compact.owners.by_id.clone(),
            t.owner_keys.clone(),
        );
        if self.owner_binding.as_ref() != Some(&binding) {
            self.owners.clear();
            self.owner_bytes = 0;
            self.owner_binding = Some(binding);
        }
        if let Some(raw) = self.owners.get(&id) {
            self.owner_hits += 1;
            return Ok(raw.clone());
        }
        self.owner_misses += 1;
        let raw = t.compact.owner_bytes(io, t.owner_keys.as_ref(), id)?;
        if raw.len() <= OWNER_CACHE_BYTES {
            if self.owners.len() >= OWNER_CACHE_ENTRIES
                || self.owner_bytes + raw.len() > OWNER_CACHE_BYTES
            {
                self.owners.clear();
                self.owner_bytes = 0;
            }
            self.owner_bytes += raw.len();
            self.owners.insert(id, raw.clone());
        }
        Ok(raw)
    }
    fn term<I: PageIo + ?Sized>(&mut self, io: &mut I, t: &TemporalState, term: u64) -> Result<()> {
        self.compact
            .validate_term(&t.compact, io, t.terms.as_ref(), term)
    }
    fn value<I: PageIo + ?Sized>(
        &mut self,
        io: &mut I,
        t: &TemporalState,
        term: u64,
        id: tc::ValueId,
    ) -> Result<[u8; 32]> {
        self.compact.value_hash(
            &t.compact,
            io,
            t.terms.as_ref(),
            t.targets.as_ref(),
            term,
            id,
        )
    }
}

/// The target is independently protected by the evaluator. Native reuse also
/// requires SQLite's immutable/read-only flag, a read transaction, a single-link
/// nonwritable regular file, and unchanged OS identity before AND after a call.
/// Unsupported platforms/callers retain per-call checking, not weaker binding.
#[derive(Clone, Debug, PartialEq, Eq)]
struct SourceStamp {
    path: std::path::PathBuf,
    identity: [u64; 8],
    protected: bool,
}
impl SourceStamp {
    #[cfg(unix)]
    fn observe(db: Db) -> Result<Option<Self>> {
        use std::os::unix::fs::MetadataExt;
        let Some(path) = db.immutable_read_path() else {
            return Ok(None);
        };
        let metadata = std::fs::symlink_metadata(&path)
            .map_err(|_| "graph immutable source metadata is unavailable")?;
        Ok(Some(Self {
            path,
            identity: [
                metadata.dev(),
                metadata.ino(),
                metadata.len(),
                u64::from(metadata.mode()),
                metadata.mtime() as u64,
                metadata.mtime_nsec() as u64,
                metadata.ctime() as u64,
                metadata.ctime_nsec() as u64,
            ],
            protected: metadata.file_type().is_file()
                && metadata.nlink() == 1
                && metadata.mode() & 0o222 == 0,
        }))
    }
    #[cfg(not(unix))]
    fn observe(_db: Db) -> Result<Option<Self>> {
        Ok(None)
    }
}

struct PreparedTemporal {
    node: Node,
    intervals: Vec<Value>,
    summary: Value,
}

/// One object, at most one format-bounded node plus <=2*slots+1 scalar epochs.
/// Expanded corpus rows are never retained. Connection teardown discards this
/// optimization; the external verifier's committed cursor remains authoritative.
#[derive(Default)]
pub(super) struct Cache {
    source: Option<(usize, SourceStamp)>,
    manifest: Option<Descriptor>,
    poisoned: bool,
    dictionaries: DictionaryCache,
    prepared: Option<PreparedTemporal>,
    validations: u64,
    reuses: u64,
}
impl Cache {
    pub(super) fn record_gauges(&self, metrics: &mut BTreeMap<String, u64>) {
        for counter in [
            "graph_page_loads",
            "graph_owner_cache_hits",
            "graph_owner_cache_misses",
            "graph_temporal_rows_emitted",
        ] {
            metrics.entry(counter.into()).or_default();
        }
        metrics.insert(
            "graph_owner_cache_bytes".into(),
            self.dictionaries.owner_bytes as u64,
        );
        metrics.insert(
            "graph_owner_cache_entries".into(),
            self.dictionaries.owners.len() as u64,
        );
        metrics.insert(
            "graph_owner_cache_limit_bytes".into(),
            OWNER_CACHE_BYTES as u64,
        );
        metrics.insert(
            "graph_owner_cache_limit_entries".into(),
            OWNER_CACHE_ENTRIES as u64,
        );
        metrics.insert(
            "graph_temporal_resident_objects".into(),
            u64::from(self.prepared.is_some()),
        );
        metrics.insert("graph_temporal_object_validations".into(), self.validations);
        metrics.insert("graph_temporal_object_reuses".into(), self.reuses);
    }
    pub(super) fn invalidate(&mut self) {
        self.manifest = None;
        self.dictionaries = DictionaryCache::default();
        self.prepared = None;
    }
    fn observe(&mut self, db: Db) -> Result<Option<SourceStamp>> {
        match SourceStamp::observe(db) {
            Ok(observed) => Ok(observed),
            Err(error) => {
                // Once immutable SQLite has cached a source, losing our ability
                // to verify that source also requires a fresh connection.
                self.poisoned |= self.source.is_some();
                self.invalidate();
                Err(error)
            }
        }
    }
    fn bind(
        &mut self,
        db: Db,
        manifest: &Manifest,
        observed: &Option<SourceStamp>,
    ) -> Result<bool> {
        let connection = db.0 as usize;
        if self.poisoned {
            return Err("graph immutable source changed; reopen the reader".into());
        }
        if let Some((prior, stamp)) = &self.source {
            if *prior == connection && observed.as_ref() != Some(stamp) {
                self.poisoned = true;
                self.invalidate();
                return Err("graph immutable source changed; reopen the reader".into());
            }
            if *prior != connection {
                self.invalidate();
                self.source = None;
            }
        }
        let reusable =
            db.in_transaction() && observed.as_ref().is_some_and(|stamp| stamp.protected);
        if !reusable {
            self.invalidate();
            return Ok(false);
        }
        let descriptor = manifest.descriptor()?;
        if self.manifest.as_ref() != Some(&descriptor) {
            self.invalidate();
            self.manifest = Some(descriptor);
        }
        self.source = Some((connection, observed.as_ref().unwrap().clone()));
        Ok(true)
    }
}

/// A corrupt size is rejected before copying the SQLite value into Rust. No
/// operation on this capability can stage or mutate scientific data.
struct ReadIo {
    db: Db,
    page_format: pages::PageFormat,
    next_page: u64,
    loads: u64,
}
impl PageIo for ReadIo {
    fn page_format(&self) -> pages::PageFormat { self.page_format }
    fn get(&mut self, id: u64) -> Result<Vec<u8>> {
        if id == 0 || id >= self.next_page {
            return Err("graph page ID is outside manifest allocator".into());
        }
        self.loads += 1;
        let mut q = self.db.prepare(
            "SELECT length(body),substr(body,1,?) FROM rhx_index_pages WHERE id=?",
            &[Bind::Int(pages::MAX_PAGE_BYTES as u64), Bind::Int(id)],
        )?;
        if !q.step()? || q.integer(0)? > pages::MAX_PAGE_BYTES as u64 {
            return Err("graph physical page is absent or exceeds format bound".into());
        }
        let raw = q.blob(1)?;
        if q.step()? {
            return Err("graph physical page identity is not unique".into());
        }
        Ok(raw)
    }
    fn allocate(&mut self) -> Result<u64> {
        Err("graph audit cannot allocate".into())
    }
    fn put(&mut self, _: u64, _: Vec<u8>) -> Result<()> {
        Err("graph audit cannot write".into())
    }
    fn retire(&mut self, _: u64) -> Result<()> {
        Err("graph audit cannot retire".into())
    }
}

#[path = "engine_graph_postings.rs"]
mod postings;
pub(super) fn posting_roles(manifest:&Manifest)->Result<Option<[(&'static str,&crate::posting_segments::Segments);3]>>{postings::roles(manifest)}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    op: String,
    #[serde(default)]
    kind: Option<String>,
    #[serde(default)]
    role: Option<String>,
    #[serde(default)]
    root: Option<pages::Root>,
    #[serde(default)]
    id: Option<u64>,
    #[serde(default)]
    digest: Option<String>,
    #[serde(default)]
    cursor: usize,
    #[serde(default = "default_limit")]
    limit: usize,
    #[serde(default = "default_bytes")]
    byte_limit: usize,
    #[serde(default)]
    table: Option<String>,
    #[serde(default)]
    after: Option<Value>,
}
fn default_limit() -> usize {
    64
}
fn default_bytes() -> usize {
    1024 * 1024
}
impl Request {
    fn check(&self) -> Result<()> {
        if !(1..=MAX_ROWS).contains(&self.limit) || !(1024..=MAX_OUTPUT).contains(&self.byte_limit)
        {
            return Err("graph probe row/byte execution budget is invalid".into());
        }
        let selector = match (self.op.as_str(), self.kind.as_deref()) {
            ("audit_graph_roots", None) => {
                self.role.is_none()
                    && self.root.is_none()
                    && self.id.is_none()
                    && self.digest.is_none()
                    && self.table.is_none()
                    && self.after.is_none()
                    && self.cursor == 0
            }
            ("audit_graph_posting_roots", None) => self.role.is_none()&&self.root.is_none()&&self.id.is_none()
                &&self.digest.is_none()&&self.table.is_none()&&self.after.is_none(),
            ("audit_graph_posting_history", None) => matches!(self.role.as_deref(),Some("current"|"events"|"temporal"))&&self.root.is_none()
                &&self.id.is_none()&&self.digest.is_none()&&self.table.is_none()&&self.cursor==0,
            ("audit_graph_inventory", None) => {
                self.role.is_none()
                    && self.root.is_none()
                    && self.id.is_none()
                    && self.digest.is_none()
                    && self.table.is_some()
                    && self.cursor == 0
            }
            ("audit_graph_node", Some("map_page")) => {
                self.role.is_some()
                    && self.root.is_some()
                    && self.id.is_none()
                    && self.digest.is_none()
                    && self.table.is_none()
                    && self.after.is_none()
            }
            ("audit_graph_node", Some("temporal_page")) => {
                self.id.is_some()
                    && self.role.is_none()
                    && self.root.is_none()
                    && self.digest.is_none()
                    && self.table.is_none()
                    && self.after.is_none()
            }
            ("audit_graph_node", Some("blob")) => {
                self.digest.is_some()
                    && self.role.is_none()
                    && self.root.is_none()
                    && self.id.is_none()
                    && self.table.is_none()
                    && self.after.is_none()
            }
            _ => false,
        };
        if !selector {
            return Err("graph probe selector is outside closed contract".into());
        }
        Ok(())
    }
}

fn hex(raw: &[u8]) -> String {
    const H: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(raw.len() * 2);
    for b in raw {
        out.push(H[(b >> 4) as usize] as char);
        out.push(H[(b & 15) as usize] as char);
    }
    out
}
fn u64be(raw: &[u8]) -> Result<u64> {
    Ok(u64::from_be_bytes(
        raw.try_into().map_err(|_| "graph integer width differs")?,
    ))
}
fn hash32(raw: &[u8]) -> Result<[u8; 32]> {
    raw.try_into()
        .map_err(|_| "graph digest width differs".into())
}
fn root_ref(role: &str, root: &pages::Root) -> Value {
    json!({"kind":"map_page","role":role,"root":root})
}
fn blob_ref(digest: &str) -> Value {
    json!({"kind":"blob","digest":digest,"multiplicity":1})
}
fn temporal(manifest: &Manifest) -> Result<&TemporalState> {
    manifest
        .temporal
        .as_ref()
        .ok_or("graph temporal state is absent".into())
}
fn roots(manifest: &Manifest) -> Vec<(String, Option<pages::Root>)> {
    let mut all: Vec<_> = manifest
        .roots
        .iter()
        .map(|(k, v)| (k.clone(), v.clone()))
        .collect();
    if let Some(t) = &manifest.temporal {
        all.extend(
            [
                ("temporal_directory", &t.tree.directory),
                ("temporal_roots", &t.tree.roots_at_cut),
                ("terms", &t.terms),
                ("owner_keys", &t.owner_keys),
                ("targets", &t.targets),
                ("owner_by_digest", &t.compact.owners.by_digest),
                ("owner_by_id", &t.compact.owners.by_id),
                ("target_by_digest", &t.compact.targets.by_digest),
                ("target_by_id", &t.compact.targets.by_id),
                ("term_by_id", &t.compact.terms_by_id),
            ]
            .into_iter()
            .map(|(k, v)| (k.into(), v.clone())),
        );
    }
    all
}
fn cardinality(root: Option<&pages::Root>) -> u64 {
    root.map_or(0, |r| r.count)
}
fn root_summary(manifest: &Manifest) -> Result<Value> {
    if manifest.next_page == 0 || manifest.next_page > i64::MAX as u64 {
        return Err("graph manifest allocator is invalid".into());
    }
    let mut ids = BTreeSet::new();
    let mut refs = Vec::new();
    let mut domains = Vec::new();
    for (role, root) in roots(manifest) {
        domains.push(json!({"role":role,"count":cardinality(root.as_ref())}));
        if let Some(root) = root {
            pages::validate_root(&root)?;
            if root.id >= manifest.next_page || !ids.insert(root.id) {
                return Err("graph manifest roots alias or exceed allocator".into());
            }
            refs.push(root_ref(&role, &root));
        }
    }
    let time = if let Some(t) = &manifest.temporal {
        t.check()?;
        t.tree.config.check()?;
        if t.tree.current_root == 0
            || t.tree.current_root >= manifest.next_page
            || t.tree.directory.is_none()
            || t.tree.roots_at_cut.is_none()
        {
            return Err("graph temporal root/directory is absent".into());
        }
        for (count, roots) in [
            (t.next_term - 1, vec![&t.terms, &t.compact.terms_by_id]),
            (
                t.compact.owners.next_id - 1,
                vec![
                    &t.owner_keys,
                    &t.compact.owners.by_id,
                    &t.compact.owners.by_digest,
                ],
            ),
            (
                t.compact.targets.next_id - 2,
                vec![
                    &t.targets,
                    &t.compact.targets.by_id,
                    &t.compact.targets.by_digest,
                ],
            ),
        ] {
            if roots.into_iter().any(|r| cardinality(r.as_ref()) != count) {
                return Err("graph dictionary manifest counts/allocators differ".into());
            }
        }
        json!({"project_id":t.project_id,"latest_cut":t.tree.latest_cut,
            "current_root":t.tree.current_root,"leaf_q":t.tree.config.leaf_q,
            "branch_q":t.tree.config.branch_q,"next_term":t.next_term,
            "next_owner":t.compact.owners.next_id,"next_target":t.compact.targets.next_id})
    } else {
        Value::Null
    };
    let mut result=json!({"contract":CONTRACT,"descriptor":manifest.descriptor()?,
        "next_page":manifest.next_page,"roots":refs,"domains":domains,"temporal":time,
        "complete_graph":false,"source_relation":false});
    if let Some(info)=postings::summary(manifest)?{ result["posting_segments"]=info; }
    Ok(result)
}

/// Rows and their edges are indivisible transport units; an insufficient byte
/// budget fails explicitly rather than dropping an edge or returning no progress.
struct Batch {
    rows: Vec<Value>,
    refs: Vec<Value>,
    bytes: usize,
}
impl Batch {
    fn new() -> Self {
        Self {
            rows: Vec::new(),
            refs: Vec::new(),
            bytes: 0,
        }
    }
    fn push(&mut self, req: &Request, row: Value, refs: Vec<Value>) -> Result<bool> {
        let size = encode(&row)?
            .len()
            .checked_add(encode(&refs)?.len())
            .ok_or("graph probe output size overflow")?;
        if self.rows.len() >= req.limit || self.bytes + size > req.byte_limit {
            if self.rows.is_empty() {
                return Err(
                    "graph probe byte budget cannot hold one bounded record; increase byte_limit"
                        .into(),
                );
            }
            return Ok(false);
        }
        self.bytes += size;
        self.rows.push(row);
        self.refs.extend(refs);
        Ok(true)
    }
    fn finish(self, cursor: usize, total: usize, node: Value) -> Value {
        let end = cursor + self.rows.len();
        json!({"contract":CONTRACT,"node":node,"rows":self.rows,"refs":self.refs,
            "cursor":cursor,"total_rows":total,"done":end==total,
            "next_cursor":if end==total {Value::Null} else {json!(end)},
            "complete_graph":false,"source_relation":false})
    }
}

fn term_shape(raw: &[u8], project: &str) -> Result<Vec<Value>> {
    let key = model::decode_key(raw)?;
    let valid = key.iter().all(Value::is_string)
        && key.get(1).and_then(Value::as_str) == Some(project)
        && match key.first().and_then(Value::as_str) {
            Some("head") => key.len() == 5,
            Some("lexical") => {
                key.len() == 7
                    && matches!(
                        key[5].as_str(),
                        Some("id" | "title" | "content" | "relationships")
                    )
                    && (1..=3).contains(&key[6].as_str().unwrap().chars().count())
            }
            _ => false,
        };
    if !valid {
        return Err("graph term shape or project differs".into());
    }
    Ok(key)
}
fn map_row(
    io: &mut ReadIo,
    manifest: &Manifest,
    role: &str,
    key: &[u8],
    raw: &[u8],
) -> Result<(Value, Vec<Value>)> {
    let mut refs = Vec::new();
    let row = match role {
        "current" | "events" | "heads" | "occurrences" | "ordinary" => {
            let k = model::decode_key(key)?;
            let v = crate::strict_json::value(raw)?;
            match role {
                "current" if k.len() == 7 && k.iter().all(Value::is_string) && v == true => {}
                "events"
                    if k.len() == 8
                        && k[..7].iter().all(Value::is_string)
                        && natural(&k[7])
                        && v.is_boolean() => {}
                "heads"
                    if k.len() == 5
                        && k.iter().all(Value::is_string)
                        && v.as_object().is_some_and(|o| {
                            o.len() == 1 && o.get("revision").is_some_and(natural)
                        }) => {}
                "occurrences"
                    if k.len() == 6 && k[..5].iter().all(Value::is_string) && natural(&k[5]) =>
                {
                    let b: Binding = decode(raw)?;
                    if (!b.current && !b.retained) || !is_digest(&b.source) {
                        return Err("graph occurrence binding is malformed".into());
                    }
                    let mut reference = blob_ref(&b.source);
                    reference["expected_kind"] = json!("source-v2");
                    reference["expected_summary"] = Value::Null;
                    refs.push(reference);
                }
                "ordinary" if v.is_object() => {}
                _ => return Err("graph role row shape differs".into()),
            }
            json!({"type":"map_row","role":role,"key":k,"value":v})
        }
        "temporal_directory" => {
            let id = u64be(key)?;
            hash32(raw)?;
            if id == 0 || id >= manifest.next_page {
                return Err("graph directory ID outside allocator".into());
            }
            refs.push(json!({"kind":"temporal_page","id":id}));
            json!({"type":"directory","id":id,"digest":hex(raw)})
        }
        "temporal_roots" => {
            let t = temporal(manifest)?;
            let cut = u64be(key)?;
            let id = u64be(raw)?;
            if cut > t.tree.latest_cut || id == 0 || id >= manifest.next_page {
                return Err("graph temporal root selection is invalid".into());
            }
            json!({"type":"temporal_root","cut":cut,"child":id})
        }
        "terms" | "term_by_id" => {
            let t = temporal(manifest)?;
            let (id, term) = if role == "terms" {
                (u64be(raw)?, key)
            } else {
                (u64be(key)?, raw)
            };
            if id == 0 || id >= t.next_term {
                return Err("graph term allocator differs".into());
            }
            let parts = term_shape(term, &t.project_id)?;
            t.compact.validate_term(io, t.terms.as_ref(), id)?;
            let reverse = pages::get(io, t.compact.terms_by_id.as_ref(), &id.to_be_bytes())?
                .ok_or("graph reverse term absent")?;
            if reverse != term {
                return Err("graph term bijection differs".into());
            }
            json!({"type":"term","role":role,"id":id,"key":parts,"key_hex":hex(term)})
        }
        "owner_keys" | "targets" => {
            let t = temporal(manifest)?;
            let digest = hash32(key)?;
            let (id, parts) = if role == "owner_keys" {
                let id = t.compact.owners.lookup(io, &digest)?;
                if t.compact
                    .owner_bytes(io, t.owner_keys.as_ref(), OwnerId(id))?
                    != raw
                {
                    return Err("graph owner dictionary differs".into());
                }
                let parts = model::decode_key(raw)?;
                if parts.len() != 1 || !parts[0].is_string() {
                    return Err("graph canonical owner shape differs".into());
                }
                (id, parts)
            } else {
                if model::digest(raw) != hex(key) {
                    return Err("graph target digest differs".into());
                }
                let id = t.compact.targets.lookup(io, &digest)?;
                let parts = model::decode_key(raw)?;
                if parts.len() != 6
                    || parts[..5].iter().any(|v| !v.is_string())
                    || !natural(&parts[5])
                    || parts[0].as_str() != Some(t.project_id.as_str())
                {
                    return Err("graph target identity shape differs".into());
                }
                temporal_index::owner_check(&parts[..5], &t.project_id)?;
                (id, parts)
            };
            json!({"type":"identity","role":role,"id":id,"digest":hex(key),"key":parts,"key_hex":hex(raw)})
        }
        "owner_by_digest" | "owner_by_id" | "target_by_digest" | "target_by_id" => {
            let t = temporal(manifest)?;
            let owner = role.starts_with("owner");
            let by_id = role.ends_with("by_id");
            let dict = if owner {
                &t.compact.owners
            } else {
                &t.compact.targets
            };
            let (id, digest) = if by_id {
                (u64be(key)?, hash32(raw)?)
            } else {
                (u64be(raw)?, hash32(key)?)
            };
            if id < (if owner { 1 } else { 2 })
                || dict.resolve(io, id)? != digest
                || dict.lookup(io, &digest)? != id
            {
                return Err("graph compact dictionary bijection differs".into());
            }
            let identities = if owner {
                t.owner_keys.as_ref()
            } else {
                t.targets.as_ref()
            };
            if pages::get(io, identities, &digest)?.is_none() {
                return Err("graph compact dictionary identity absent".into());
            }
            json!({"type":"dictionary","role":role,"id":id,"digest":hex(&digest)})
        }
        role if postings::is_role(role) => json!({"type":"posting_storage_row","role":role,
            "key_hex":hex(key),"value_sha256":model::digest(raw),"value_bytes":raw.len(),
            "mutation":postings::physical_mutation(io,manifest,role,key,raw)?}),
        _ => return Err("graph map role is unknown".into()),
    };
    Ok((row, refs))
}

fn map_node(io: &mut ReadIo, manifest: &Manifest, req: &Request) -> Result<Value> {
    let role = req.role.as_deref().unwrap();
    let expected = req.root.as_ref().unwrap();
    let declared = if postings::is_role(role){
        postings::root(manifest,role)?.cloned()
    }else{
        roots(manifest).into_iter().find(|(r,_)|r==role)
          .ok_or("graph map role is not declared by manifest")?.1
    };
    let is_root = declared.as_ref() == Some(expected);
    let probe = pages::audit_probe(io, expected)?;
    let total = match &probe {
        pages::AuditProbe::Leaf(rows) => rows.len(),
        pages::AuditProbe::Branch { children, .. } => children.len(),
    };
    if req.cursor > total {
        return Err("graph page cursor exceeds bounded object".into());
    }
    let mut batch = Batch::new();
    match probe {
        pages::AuditProbe::Leaf(rows) => {
            for (key, raw) in rows.iter().skip(req.cursor) {
                let (row, refs) = map_row(io, manifest, role, key, raw)?;
                if !batch.push(req, row, refs)? {
                    break;
                }
            }
        }
        pages::AuditProbe::Branch {
            height: _,
            children,
        } => {
            if is_root && children.len() == 1 {
                return Err("graph ordinary root is unary".into());
            }
            for child in children.into_iter().skip(req.cursor) {
                if child.id >= manifest.next_page {
                    return Err("graph child exceeds manifest allocator".into());
                }
                let reference = root_ref(role, &child);
                if !batch.push(
                    req,
                    json!({"type":"map_child","root":child}),
                    vec![reference],
                )? {
                    break;
                }
            }
        }
    }
    Ok(batch.finish(
        req.cursor,
        total,
        json!({"kind":"map_page","role":role,"root":expected,
        "manifest_root":is_root,"authenticated":true}),
    ))
}

fn bound_value<I: PageIo + ?Sized>(
    io: &mut I,
    t: &TemporalState,
    b: Bound,
    dictionaries: &mut DictionaryCache,
) -> Result<Value> {
    Ok(match b {
        Bound::Minus => json!({"kind":"minus"}),
        Bound::Plus => json!({"kind":"plus"}),
        Bound::Key(k) => {
            json!({"kind":"key","term":k.term,"owner_key_hex":hex(&dictionaries.owner(io,t,k.owner)?)})
        }
    })
}
fn published(born: u64, end: u64, latest: u64) -> Result<()> {
    if born > latest || (end != tc::OPEN_END && end > latest) {
        return Err("graph temporal object contains unpublished lifetime".into());
    }
    Ok(())
}

/// Each epoch covers ALL cuts until the next actual local change, not samples
/// of selected cuts. At most 2*physical_slots+1 epochs exist per physical page.
fn epochs(node: &Node, latest: u64) -> Result<Vec<Value>> {
    published(node.born, node.end, latest)?;
    let end = node
        .end
        .min(latest.checked_add(1).ok_or("graph horizon overflow")?);
    let mut cuts = BTreeSet::from([node.born, end]);
    match &node.body {
        Body::Leaf(rows) => {
            for r in rows {
                published(r.born, r.end, latest)?;
                cuts.insert(r.born);
                cuts.insert(r.end.min(end));
            }
        }
        Body::Branch(rows) => {
            for r in rows {
                published(r.born, r.end, latest)?;
                cuts.insert(r.born);
                cuts.insert(r.end.min(end));
            }
        }
    }
    let points: Vec<_> = cuts
        .into_iter()
        .filter(|c| node.born <= *c && *c <= end)
        .collect();
    let mut output = Vec::new();
    for pair in points.windows(2) {
        let born = pair[0];
        let end = pair[1];
        if let Body::Branch(rows) = &node.body {
            let selected: Vec<_> = rows
                .iter()
                .filter(|r| r.born <= born && born < r.end)
                .collect();
            let mut at = node.lo;
            for r in &selected {
                if r.lo != at {
                    return Err("graph temporal routers have a gap/overlap".into());
                }
                at = r.hi;
            }
            if selected.is_empty() || at != node.hi {
                return Err("graph temporal routers do not cover page".into());
            }
        }
        output.push(
            json!({"type":"epoch","born":born,"end":end,"live":node.live(born),
            "branch_partition":matches!(node.body,Body::Branch(_))}),
        );
    }
    Ok(output)
}

fn prepare_temporal<I: PageIo + ?Sized>(
    io: &mut I,
    manifest: &Manifest,
    id: u64,
    dictionaries: &mut DictionaryCache,
) -> Result<PreparedTemporal> {
    let t = temporal(manifest)?;
    let raw = crate::temporal_directory::audit_body(io, t.tree.directory.as_ref(), id)?;
    let node = tc::decode(id, &raw, &t.tree.config)?;
    // All closures borrow one read-only IO at a time. Codec validation never
    // retains a borrow across callbacks and each lookup is root-height bounded.
    let cell = RefCell::new((&mut *io, &mut *dictionaries));
    tc::validate_node(
        &node,
        &t.tree.config,
        &mut |owner| {
            let mut borrowed = cell.borrow_mut();
            let (io, dictionaries) = &mut *borrowed;
            dictionaries.owner(*io, t, owner)
        },
        &mut |term| {
            let mut borrowed = cell.borrow_mut();
            let (io, dictionaries) = &mut *borrowed;
            dictionaries.term(*io, t, term)
        },
        &mut |term, value| {
            let mut borrowed = cell.borrow_mut();
            let (io, dictionaries) = &mut *borrowed;
            dictionaries.value(*io, t, term, value).map(|_| ())
        },
    )?;
    drop(cell);
    let intervals = epochs(&node, t.tree.latest_cut)?;
    let summary = json!({"kind":"temporal_page","id":id,"height":node.height,
        "lo":bound_value(io,t,node.lo,dictionaries)?,"hi":bound_value(io,t,node.hi,dictionaries)?,
        "born":node.born,"end":node.end,"q":t.tree.config.q(node.height),"authenticated":true});
    Ok(PreparedTemporal {
        node,
        intervals,
        summary,
    })
}

fn temporal_response<I: PageIo + ?Sized>(
    io: &mut I,
    manifest: &Manifest,
    req: &Request,
    prepared: &PreparedTemporal,
    dictionaries: &mut DictionaryCache,
) -> Result<Value> {
    let t = temporal(manifest)?;
    let node = &prepared.node;
    let intervals = &prepared.intervals;
    let total = node.len() + intervals.len();
    if req.cursor > total {
        return Err("graph temporal cursor exceeds bounded object".into());
    }
    let mut batch = Batch::new();
    for at in req.cursor..total {
        let (row, refs) = if at >= node.len() {
            (intervals[at - node.len()].clone(), Vec::new())
        } else {
            match &node.body {
                Body::Leaf(rows) => {
                    let r = &rows[at];
                    let owner = dictionaries.owner(io, t, r.key.owner)?;
                    let digest = dictionaries.value(io, t, r.key.term, r.value)?;
                    (
                        json!({"type":"leaf","term":r.key.term,"owner_id":r.key.owner.0,
                        "owner_key_hex":hex(&owner),"born":r.born,"end":r.end,
                        "value_id":r.value.0,"value_digest":hex(&digest)}),
                        Vec::new(),
                    )
                }
                Body::Branch(rows) => {
                    let r = &rows[at];
                    if r.child >= manifest.next_page {
                        return Err("graph temporal child exceeds manifest allocator".into());
                    }
                    (
                        json!({"type":"branch","child":r.child,"lo":bound_value(io,t,r.lo,dictionaries)?,
                        "hi":bound_value(io,t,r.hi,dictionaries)?,"born":r.born,"end":r.end,
                        "height":node.height-1}),
                        Vec::new(),
                    )
                }
            }
        };
        if !batch.push(req, row, refs)? {
            break;
        }
    }
    // Directory refs, not branch refs, own the physical-body frontier. Branch
    // rows are separate logical incoming edges; do not count them as allocation.
    Ok(batch.finish(req.cursor, total, prepared.summary.clone()))
}

fn temporal_node(
    io: &mut ReadIo,
    manifest: &Manifest,
    req: &Request,
    cache: &mut Cache,
) -> Result<Value> {
    let id = req.id.unwrap();
    if cache
        .prepared
        .as_ref()
        .is_some_and(|prepared| prepared.node.id == id)
    {
        cache.reuses += 1;
    } else {
        // Do not retain a preceding object's proof if preparation fails.
        cache.prepared = None;
        let prepared = prepare_temporal(io, manifest, id, &mut cache.dictionaries)?;
        cache.validations += 1;
        cache.prepared = Some(prepared);
    }
    temporal_response(
        io,
        manifest,
        req,
        cache.prepared.as_ref().unwrap(),
        &mut cache.dictionaries,
    )
}

fn blob_edge(role: &str, digest: &str, kind: &str, summary: Value) -> Result<(Value, Vec<Value>)> {
    if !is_digest(digest) {
        return Err("graph immutable edge digest is malformed".into());
    }
    let row = json!({"type":"blob_edge","edge_role":role,"digest":digest,
        "expected_kind":kind,"expected_summary":summary});
    let reference = json!({"kind":"blob","digest":digest,"multiplicity":1,
        "expected_kind":kind,"expected_summary":summary});
    Ok((row, vec![reference]))
}

fn blob_node(db: Db, req: &Request) -> Result<Value> {
    use crate::native_blocks as blocks;
    let digest = req
        .digest
        .as_deref()
        .filter(|s| is_digest(s))
        .ok_or("graph blob selector digest is malformed")?;
    let mut q = db.prepare(
        "SELECT length(body),substr(body,1,8) FROM rhx_index_blobs WHERE digest=?",
        &[Bind::Text(digest)],
    )?;
    if !q.step()? {
        return Err("graph referenced immutable body is absent".into());
    }
    let size = q.integer(0)?;
    // Content-tree nodes have a smaller physical bound. Source envelopes retain
    // the owner's existing 64MiB bound; neither fields nor Capture values are
    // reconstructed here. Those are separate bounded-tree references.
    let magic = q.blob(1)?;
    let maximum = if magic == b"RHXBLK02" {
        blocks::BLOCK_BYTES
    } else {
        MAX_BLOB
    };
    if size > maximum as u64 {
        return Err("graph immutable body exceeds its format bound".into());
    }
    if q.step()? {
        return Err("graph immutable identity is not unique".into());
    }
    drop(q);
    let mut q = db.prepare(
        "SELECT substr(body,1,?) FROM rhx_index_blobs WHERE digest=?",
        &[Bind::Int(maximum as u64), Bind::Text(digest)],
    )?;
    if !q.step()? {
        return Err("graph referenced immutable body disappeared".into());
    }
    let raw = q.blob(0)?;
    if q.step()? || raw.len() as u64 != size || model::digest(&raw) != digest {
        return Err("graph immutable body authentication differs".into());
    }
    drop(q);
    let mut q = db.prepare(
        "SELECT refs FROM rhx_index_blob_refs WHERE digest=?",
        &[Bind::Text(digest)],
    )?;
    if !q.step()? {
        return Err("graph referenced immutable refcount is absent".into());
    }
    let stored_refs = q.integer(0)?;
    if stored_refs == 0 || q.step()? {
        return Err("graph immutable refcount shape differs".into());
    }
    drop(q);
    let mut edges: Vec<(Value, Vec<Value>)> = Vec::new();
    let mut node = json!({"kind":"blob","digest":digest,"bytes":size,"stored_refs":stored_refs,
        "authenticated":true,"summary":Value::Null});
    if let Some(probe) = blocks::audit_probe(&raw)? {
        node["blob_type"] = json!("content-tree-v2");
        node["summary"] = probe["summary"].clone();
        for value in probe["children"]
            .as_array()
            .ok_or("graph content probe children missing")?
        {
            let child: blocks::TreeRef = serde_json::from_value(value.clone())
                .map_err(|_| "graph content probe child shape differs")?;
            edges.push(blob_edge(
                "child",
                &child.digest,
                "content-tree-v2",
                value.clone(),
            )?);
        }
    } else {
        let value = crate::strict_json::value(&raw)?;
        match value.get("type").and_then(Value::as_str) {
            Some("field-v2") => {
                let field: blocks::FieldManifest = decode(&raw)?;
                field.check()?;
                node["blob_type"] = json!("field-v2");
                node["utf8_bytes"] = json!(field.utf8_bytes);
                node["characters"] = json!(field.characters);
                for (role, root) in [("text", field.text), ("grams", field.grams)] {
                    if let Some(root) = root {
                        edges.push(blob_edge(
                            role,
                            &root.digest,
                            "content-tree-v2",
                            serde_json::to_value(&root)
                                .map_err(|_| "graph content summary encoding failed")?,
                        )?);
                    }
                }
            }
            Some("source-v2") => {
                let source = SourceBlock::from_bytes(&raw)?;
                let identity: Vec<_> = [
                    "project_id",
                    "mission_id",
                    "variant",
                    "kind",
                    "identity",
                    "revision",
                ]
                .into_iter()
                .map(|k| source.metadata[k].clone())
                .collect();
                if identity[..5].iter().any(|v| !v.is_string())
                    || !natural(&identity[5])
                    || source
                        .fields
                        .keys()
                        .map(String::as_str)
                        .collect::<BTreeSet<_>>()
                        != ["id", "title", "content", "relationships"]
                            .into_iter()
                            .collect()
                {
                    return Err("graph source identity/field envelope differs".into());
                }
                node["blob_type"] = json!("source-v2");
                node["identity"] = json!(identity);
                for (field, digest) in &source.fields {
                    edges.push(blob_edge(
                        &format!("field:{field}"),
                        digest,
                        "field-v2",
                        Value::Null,
                    )?);
                }
                let descriptor = source
                    .metadata
                    .pointer("/inventory_metadata/capture_descriptor");
                if let Some(value) = descriptor {
                    let reference: blocks::JsonValueRef = serde_json::from_value(value.clone())
                        .map_err(|_| "graph Capture reference shape differs")?;
                    reference.check()?;
                    node["capture_descriptor"] = value.clone();
                    edges.push(blob_edge(
                        "capture_descriptor",
                        &reference.tree.digest,
                        "content-tree-v2",
                        serde_json::to_value(&reference.tree)
                            .map_err(|_| "graph Capture tree encoding failed")?,
                    )?);
                }
                // Source ownership counts the canonical descriptor once, not
                // its repeated qualified-posting representations. All repeated
                // representations must nevertheless bind that same reference.
                for (_, _, posting) in source
                    .ordinary_current
                    .iter()
                    .chain(&source.ordinary_retained)
                {
                    if let Some(reference) = posting.pointer("/metadata/capture_descriptor") {
                        if Some(reference) != descriptor {
                            return Err("graph repeated Capture reference differs".into());
                        }
                    }
                }
                let owned = content::source_edges(&source)?;
                if owned
                    != edges
                        .iter()
                        .map(|(row, _)| row["digest"].as_str().unwrap().to_owned())
                        .collect::<Vec<_>>()
                {
                    return Err("graph source edge owner differs".into());
                }
            }
            _ => return Err("graph immutable body has unknown format".into()),
        }
    }
    let total = edges.len();
    if req.cursor > total {
        return Err("graph blob cursor exceeds bounded object".into());
    }
    let mut batch = Batch::new();
    for (row, refs) in edges.into_iter().skip(req.cursor) {
        if !batch.push(req, row, refs)? {
            break;
        }
    }
    Ok(batch.finish(req.cursor, total, node))
}

fn inventory_push(req: &Request, rows: &mut Vec<Value>, row: Value) -> Result<bool> {
    // Inventory rows are small and limit<=128; serializing this bounded batch
    // cannot scale with corpus size. Reserve the fixed response envelope too.
    let bytes = encode(rows)?.len() + encode(&row)?.len() + 512;
    if rows.len() >= req.limit || bytes > req.byte_limit {
        if rows.is_empty() {
            return Err("graph inventory byte budget cannot hold one record".into());
        }
        return Ok(false);
    }
    rows.push(row);
    Ok(true)
}

fn inventory(db: Db, manifest: &Manifest, req: &Request) -> Result<Value> {
    let table = req.table.as_deref().unwrap();
    let mut rows = Vec::new();
    let mut after = Value::Null;
    let more;
    if table == "pages" {
        let lower = match &req.after {
            None | Some(Value::Null) => None,
            Some(v) => Some(
                v.as_u64()
                    .filter(|id| *id > 0 && *id < manifest.next_page)
                    .ok_or("graph page inventory cursor is invalid")?,
            ),
        };
        // The first scan has no lower predicate: malformed zero/negative IDs
        // must be encountered and rejected, not silently excluded as orphans.
        let mut q = if let Some(lower) = lower {
            db.prepare("SELECT id,length(body),typeof(body) FROM rhx_index_pages WHERE id>? ORDER BY id LIMIT ?",
                &[Bind::Int(lower),Bind::Int(req.limit as u64+1)])?
        } else {
            db.prepare(
                "SELECT id,length(body),typeof(body) FROM rhx_index_pages ORDER BY id LIMIT ?",
                &[Bind::Int(req.limit as u64 + 1)],
            )?
        };
        loop {
            if !q.step()? {
                more = false;
                break;
            }
            if rows.len() == req.limit {
                more = true;
                break;
            }
            let id = q.integer(0)?;
            let bytes = q.integer(1)?;
            if id == 0
                || id >= manifest.next_page
                || bytes > pages::MAX_PAGE_BYTES as u64
                || q.text(2)? != "blob"
            {
                return Err("graph allocated page identity/size/type differs".into());
            }
            if !inventory_push(req, &mut rows, json!({"id":id,"bytes":bytes}))? {
                more = true;
                break;
            }
            after = json!(id);
        }
    } else {
        let lower = match &req.after {
            None | Some(Value::Null) => None,
            Some(v) => Some(
                v.as_str()
                    .filter(|s| is_digest(s))
                    .ok_or("graph blob inventory cursor is invalid")?,
            ),
        };
        let (name, columns) = match table {
            "blobs" => (
                "rhx_index_blobs",
                "digest,length(body),typeof(body),length(CAST(digest AS BLOB)),typeof(digest)",
            ),
            "blob_refs" => (
                "rhx_index_blob_refs",
                "digest,refs,'refs',length(CAST(digest AS BLOB)),typeof(digest)",
            ),
            _ => return Err("graph inventory table outside closed contract".into()),
        };
        let mut q = if let Some(lower) = lower {
            db.prepare(
                &format!("SELECT {columns} FROM {name} WHERE digest>? ORDER BY digest LIMIT ?"),
                &[Bind::Text(lower), Bind::Int(req.limit as u64 + 1)],
            )?
        } else {
            db.prepare(
                &format!("SELECT {columns} FROM {name} ORDER BY digest LIMIT ?"),
                &[Bind::Int(req.limit as u64 + 1)],
            )?
        };
        loop {
            if !q.step()? {
                more = false;
                break;
            }
            if rows.len() == req.limit {
                more = true;
                break;
            }
            if q.integer(3)? != 64 || q.text(4)? != "text" {
                return Err("graph allocated blob digest shape differs".into());
            }
            let digest = q.text(0)?;
            if !is_digest(&digest) {
                return Err("graph allocated blob digest is malformed".into());
            }
            let n = q.integer(1)?;
            if table == "blob_refs" {
                if n == 0 {
                    return Err("graph allocated blob has zero references".into());
                }
                if !inventory_push(req, &mut rows, json!({"digest":digest,"refs":n}))? {
                    more = true;
                    break;
                }
            } else {
                if q.text(2)? != "blob" {
                    return Err("graph allocated blob body is not binary".into());
                }
                if n > MAX_BLOB as u64 {
                    return Err("graph allocated blob exceeds physical envelope".into());
                }
                if !inventory_push(req, &mut rows, json!({"digest":digest,"bytes":n}))? {
                    more = true;
                    break;
                }
            }
            after = json!(digest);
        }
    }
    Ok(
        json!({"contract":CONTRACT,"table":table,"rows":rows,"done":!more,
        "next_after":if more {after} else {Value::Null},"complete_graph":false,"source_relation":false}),
    )
}

pub(super) fn read(
    view: &mut View<'_>,
    manifest: &Manifest,
    request: &Value,
    cache: &mut Cache,
) -> Result<Value> {
    if view.overlay {
        return Err("graph probes require committed immutable view".into());
    }
    let req: Request =
        serde_json::from_value(request.clone()).map_err(|_| "graph probe request shape differs")?;
    req.check()?;
    let observed = cache.observe(view.db)?;
    let reusable = cache.bind(view.db, manifest, &observed)?;
    cache.dictionaries.owner_hits = 0;
    cache.dictionaries.owner_misses = 0;
    let mut io = ReadIo {
        db: view.db,
        page_format: view.page_format(),
        next_page: manifest.next_page,
        loads: 0,
    };
    let result = (|| {
        let result = match req.op.as_str() {
            "audit_graph_roots" => root_summary(manifest),
            "audit_graph_posting_roots" => postings::root_page(manifest,&req),
            "audit_graph_posting_history" => postings::history_page(&mut io,manifest,&req),
            "audit_graph_inventory" => inventory(view.db, manifest, &req),
            "audit_graph_node" => match req.kind.as_deref().unwrap() {
                "map_page" => map_node(&mut io, manifest, &req),
                "temporal_page" => temporal_node(&mut io, manifest, &req, cache),
                "blob" => blob_node(view.db, &req),
                _ => unreachable!(),
            },
            _ => unreachable!(),
        }?;
        if encode(&result)?.len() > req.byte_limit {
            return Err("graph complete response exceeds byte budget; increase byte_limit".into());
        }
        // Immutable SQLite intentionally does not detect external writes. Do not
        // return a cached (or newly prepared) proof if its OS source changed.
        if cache.observe(view.db)? != observed {
            cache.poisoned = true;
            return Err("graph immutable source changed; reopen the reader".into());
        }
        Ok(result)
    })();
    view.count("graph_page_loads", io.loads);
    view.count("graph_owner_cache_hits", cache.dictionaries.owner_hits);
    view.count("graph_owner_cache_misses", cache.dictionaries.owner_misses);
    if let Ok(value) = &result {
        if req.kind.as_deref() == Some("temporal_page") {
            view.count(
                "graph_temporal_rows_emitted",
                value["rows"].as_array().map_or(0, Vec::len) as u64,
            );
        }
    }
    if result.is_err() || !reusable {
        cache.invalidate();
    }
    cache.record_gauges(view.metrics);
    result
}

#[cfg(test)]
#[path = "engine_graph_audit_cache_tests.rs"]
mod cache_tests;

#[cfg(test)]
mod tests {
    use super::*;
    fn request(value: Value) -> Request {
        serde_json::from_value(value).unwrap()
    }
    fn leaf() -> Node {
        Node {
            id: 1,
            height: 0,
            lo: Bound::Minus,
            hi: Bound::Plus,
            born: 0,
            end: tc::OPEN_END,
            body: Body::Leaf(vec![tc::Leaf {
                key: tc::Key {
                    term: 1,
                    owner: OwnerId(1),
                },
                born: 2,
                end: 4,
                value: tc::ValueId::PRESENCE,
            }]),
        }
    }
    #[test]
    fn epochs_cover_every_change_and_open_horizon() {
        let rows = epochs(&leaf(), 5).unwrap();
        assert_eq!(
            rows.iter()
                .map(|r| (
                    r["born"].as_u64().unwrap(),
                    r["end"].as_u64().unwrap(),
                    r["live"].as_u64().unwrap()
                ))
                .collect::<Vec<_>>(),
            vec![(0, 2, 0), (2, 4, 1), (4, 6, 0)]
        );
    }
    #[test]
    fn router_gap_and_unpublished_rows_fail() {
        let mut n = leaf();
        assert!(epochs(&n, 3).is_err());
        n.height = 1;
        n.body = Body::Branch(vec![tc::Router {
            lo: Bound::Minus,
            hi: Bound::Key(tc::Key {
                term: 1,
                owner: OwnerId(1),
            }),
            born: 0,
            end: tc::OPEN_END,
            child: 2,
        }]);
        assert!(epochs(&n, 5).is_err());
        if let Body::Branch(rows) = &mut n.body {
            rows[0].hi = Bound::Plus;
        }
        assert_eq!(epochs(&n, 5).unwrap()[0]["live"], 1);
        // A unary root is rejected by the caller's role-aware density sweep;
        // a probe truthfully exports live=1 rather than claiming graph validity.
    }
    #[test]
    fn closed_requests_and_budgets() {
        assert!(request(json!({"op":"audit_graph_roots"})).check().is_ok());
        assert!(
            request(json!({"op":"audit_graph_roots","id":1}))
                .check()
                .is_err()
        );
        assert!(
            request(json!({"op":"audit_graph_node","kind":"temporal_page","id":1,"limit":129}))
                .check()
                .is_err()
        );
        assert!(
            request(json!({"op":"audit_graph_inventory","table":"pages","byte_limit":0}))
                .check()
                .is_err()
        );
    }
    #[test]
    fn pagination_preserves_ref_multiplicity_and_replay() {
        let req = request(json!({"op":"audit_graph_node","kind":"blob","digest":"a","limit":1}));
        let mut b = Batch::new();
        assert!(
            b.push(&req, json!({"x":1}), vec![blob_ref("a"), blob_ref("a")])
                .unwrap()
        );
        assert!(!b.push(&req, json!({"x":2}), vec![blob_ref("b")]).unwrap());
        let value = b.finish(0, 2, json!({}));
        assert_eq!(value["refs"].as_array().unwrap().len(), 2);
        assert_eq!(value["next_cursor"], 1);
        assert_eq!(value["complete_graph"], false);
        let mut tiny = req;
        tiny.byte_limit = 1;
        assert!(
            Batch::new()
                .push(&tiny, json!({"x":1}), Vec::new())
                .is_err()
        );
    }

    #[test]
    fn manifest_rejects_physical_role_alias_and_allocator_escape() {
        let mut manifest = Manifest::empty("test".into());
        manifest.next_page = 2;
        let root = pages::Root {
            id: 1,
            digest: [0; 32],
            count: 1,
            first: b"a".to_vec(),
            last: b"a".to_vec(),
            height: 0,
        };
        manifest.roots.insert("current".into(), Some(root.clone()));
        assert!(root_summary(&manifest).is_ok());
        manifest.roots.insert("heads".into(), Some(root));
        assert!(root_summary(&manifest).is_err());
        manifest.roots.insert("heads".into(), None);
        manifest.next_page = 1;
        assert!(root_summary(&manifest).is_err());
    }

    #[test]
    fn transport_edge_keeps_complete_expected_summary() {
        let digest = "a".repeat(64);
        let summary = json!({"digest":digest,"height":0,"count":1,"first":[0],"last":[0]});
        let (row, refs) = blob_edge("text", &digest, "content-tree-v2", summary.clone()).unwrap();
        assert_eq!(row["expected_summary"], summary);
        assert_eq!(refs[0]["expected_summary"], summary);
        assert_eq!(refs[0]["multiplicity"], 1);
        assert!(blob_edge("text", "bad", "content-tree-v2", Value::Null).is_err());
    }

    #[test]
    fn inventory_payload_budget_stops_before_losing_a_cursor_row() {
        let req = request(
            json!({"op":"audit_graph_inventory","table":"blob_refs","byte_limit":1024,"limit":128}),
        );
        let row = json!({"digest":"a".repeat(64),"refs":1});
        let mut rows = Vec::new();
        while inventory_push(&req, &mut rows, row.clone()).unwrap() {}
        assert!(!rows.is_empty());
        assert!(rows.len() < 128);
        assert!(encode(&rows).unwrap().len() + 512 <= req.byte_limit);
    }
}
