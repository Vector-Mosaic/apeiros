//! Whole-index experimental data plane, on the caller's SQLite transaction.
//! Stable physical page IDs are only overwritten at explicit late finalization.
use crate::{model, pages, sql::{Bind, Db, Result}};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;
#[path = "engine_temporal.rs"]
mod temporal_index;
use temporal_index::{TemporalState, TemporalImport, OwnerTransition};

const TAG: &str = "rhx-index-v1";
const PROFILE: &str = "rhx-index-v1:mutable-authenticated-bplus16k:immutable-qualified-source-and-field-blocks:short-presence:trigram-positions:five-roles:python-bound-casefold";
const ROLES: [&str; 5] = ["current", "events", "heads", "occurrences", "ordinary"];
const MAX_BLOB: usize = 64 * 1024 * 1024;
const MAX_AUDIT_PAGES: usize = 1_000_000;
const MAX_AUDIT_BLOBS: usize = 1_000_000;
const SCHEMA: &str = include_str!("../schema.json");

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Descriptor {
    contract_version: u32, prototype: String, projection_profile_digest: String,
    generation: u64, root_digest: String,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Manifest {
    profile: String, generation: u64, next_page: u64, roots: BTreeMap<String, Option<pages::Root>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    temporal: Option<TemporalState>,
}
impl Manifest {
    fn empty(profile: String) -> Self {
        Self { profile, generation: 1, next_page: 1, roots: ROLES.into_iter().map(|s| (s.into(), None)).collect(), temporal:None }
    }
    fn descriptor(&self) -> Result<Descriptor> {
        Ok(Descriptor { contract_version: 1, prototype: TAG.into(), projection_profile_digest: self.profile.clone(),
            generation: self.generation, root_digest: model::digest(&encode(self)?) })
    }
    fn check(&self, descriptor: &Descriptor, profile: &str) -> Result<()> {
        if self.profile != profile || self.roots.keys().map(String::as_str).collect::<BTreeSet<_>>() != ROLES.into_iter().collect()
            || self.descriptor()? != *descriptor { return Err("native descriptor/manifest/profile mismatch".into()); }
        for root in self.roots.values().flatten() { pages::validate_root(root)?; }
        if let Some(temporal)=&self.temporal { temporal.check()?; }
        Ok(())
    }
}
fn encode<T: Serialize>(value: &T) -> Result<Vec<u8>> { serde_json::to_vec(value).map_err(|e| e.to_string()) }
// Only closed Manifest/Binding/FieldBlock types use this decoder: none contain
// arbitrary Value subtrees. Reject duplicate decoded map keys before typed map
// deserialization can collapse them. SourceBlock uses its own strict Value path.
fn decode<T: for<'a> Deserialize<'a>>(bytes: &[u8]) -> Result<T> {
    serde_json::from_value(crate::strict_json::value(bytes)?).map_err(|e|e.to_string())
}
fn descriptor_value(value: &Value) -> Result<Descriptor> { serde_json::from_value(value.clone()).map_err(|e| e.to_string()) }
fn prefix_end(prefix: &[u8]) -> Option<Vec<u8>> {
    let mut result = prefix.to_vec();
    while let Some(value) = result.pop() { if value != 255 { result.push(value + 1); return Some(result); } }
    None
}

#[derive(Default)]
pub struct State {
    folder: Option<model::Folder>, profile: String, stage: Option<Stage>, next_token: u64,
    metrics: BTreeMap<String, u64>,
}
struct Stage { base: Option<Descriptor>, manifest: Manifest, next_page: u64, token: u64, poisoned: bool, temporal_import:Option<TemporalImport> }

impl State {
    pub fn dispatch(&mut self, db: Db, op: i32, args: &[Value]) -> Result<Value> {
        match op {
            6 if args.len() == 1 => {
                if self.stage.is_some() || self.folder.is_some() { return Err("configuration is once per fresh connection".into()); }
                let folder = model::Folder::from_config(args[0].clone())?;
                self.profile = model::digest(format!("{PROFILE}\0{}\0{}\0{}", folder.version, folder.digest, model::digest(SCHEMA.as_bytes())).as_bytes());
                self.folder = Some(folder);
                Ok(json!({"prototype":TAG,"projection_profile_digest":self.profile,"configured":true}))
            },
            4 if args.is_empty() => { self.stage = None; Ok(json!({"aborted":true,"requires_outer_rollback":db.in_transaction()})) },
            7 if args.is_empty() => {
                // Rollback belongs to the outer Store and may occur without a
                // native callback. Refresh current gauges from actual TEMP state;
                // retain attempted-work totals and observed peaks separately.
                let exists = db.count("SELECT count(*) FROM sqlite_temp_master WHERE type='table' AND name='rhx_temporal_scratch'")? != 0;
                let bytes = if exists { db.count("SELECT coalesce(sum(length(key)+length(value)),0) FROM temp.rhx_temporal_scratch")? } else { 0 };
                let rows = if exists { db.count("SELECT count(*) FROM temp.rhx_temporal_scratch")? } else { 0 };
                self.metrics.insert("temporal_scratch_current_bytes".into(), bytes);
                self.metrics.insert("temporal_scratch_current_rows".into(), rows);
                // Connection-wide observations include all Store/TEMP activity;
                // they do not attribute every spilled byte to temporal scratch.
                for (name, value) in [("sqlite_cache_spill_pages", db.cache_spill_pages()),
                    ("sqlite_tempbuf_spill_bytes", db.tempbuf_spill_bytes())] {
                    self.metrics.insert(format!("{name}_available"), u64::from(value.is_some()));
                    if let Some(value) = value { self.metrics.insert(name.into(), value); }
                    else { self.metrics.remove(name); }
                }
                Ok(json!({"counters":self.metrics,"staged":self.stage.is_some()}))
            },
            _ if self.folder.is_none() => Err("native index is not configured".into()),
            1 if args.len() == 2 => self.apply(db, &args[0], &args[1]),
            2 if args.len() == 2 => self.read(db, &args[0], &args[1]),
            3 if args.len() == 2 => self.finalize(db, &args[0], &args[1]),
            5 if args.len() == 1 => self.import(db, &args[0]),
            8 if args.len() == 1 => crate::temporal::guard(&args[0]),
            _ => Err("unknown closed native index operation/arity".into()),
        }
    }
    fn configure_schema(db: Db) -> Result<()> {
        // This owner is called only by explicit disposable import, never on read.
        let schema=crate::strict_json::value(SCHEMA.as_bytes())?;
        for sql in schema["main"].as_array().ok_or("compiled schema main shape")? {
            db.execute(sql.as_str().ok_or("compiled schema main statement")?,&[])?;
        }
        Ok(())
    }
    fn configure_scratch(db: Db) -> Result<()> {
        // TEMP storage belongs to this connection and the same outer transaction.
        // Its spill behavior is measured separately; these tables are not a second
        // durable index, and native code never commits or changes journal settings.
        let schema=crate::strict_json::value(SCHEMA.as_bytes())?;
        for sql in schema["temp"].as_array().ok_or("compiled schema temp shape")? {
            db.execute(sql.as_str().ok_or("compiled schema temp statement")?,&[])?;
        }
        Ok(())
    }
    fn committed(db: Db, profile: &str) -> Result<(Manifest, u64)> {
        let mut q = db.prepare("SELECT manifest,next_page FROM rhx_index_meta WHERE singleton=1", &[])?;
        if !q.step()? { return Err("native index manifest is absent".into()); }
        let manifest: Manifest = decode(&q.blob(0)?)?;
        let next = q.integer(1)?;
        manifest.check(&manifest.descriptor()?, profile)?;
        if next == 0 || next != manifest.next_page { return Err("native page allocator differs from its authenticated manifest".into()); }
        Ok((manifest, next))
    }
    fn begin_stage(&mut self, db: Db, base: Option<Descriptor>) -> Result<()> {
        if !db.in_transaction() { return Err("native write requires the Store transaction".into()); }
        if self.stage.is_some() { return Err("native successor already pending; finalize or rollback/abort first".into()); }
        Self::configure_scratch(db)?;
        let mut check = db.prepare("SELECT token FROM temp.rhx_stage_control LIMIT 1", &[])?;
        if check.step()? { return Err("unreconciled native stage requires outer rollback".into()); }
        drop(check);
        let (manifest, next_page) = if let Some(ref expected) = base {
            let (mut manifest, next) = Self::committed(db, &self.profile)?;
            manifest.check(expected, &self.profile)?;
            manifest.generation = manifest.generation.checked_add(1).ok_or("native generation overflow")?;
            (manifest, next)
        } else { (Manifest::empty(self.profile.clone()), 1) };
        self.next_token = self.next_token.checked_add(1).ok_or("native stage token overflow")?;
        db.execute("DELETE FROM temp.rhx_stage_pages", &[])?;
        db.execute("DELETE FROM temp.rhx_stage_blobs", &[])?;
        db.execute("DELETE FROM temp.rhx_stage_blob_refs", &[])?;
        db.execute("DELETE FROM temp.rhx_temporal_events", &[])?;
        db.execute("DELETE FROM temp.rhx_temporal_scratch", &[])?;
        db.execute_exact("INSERT INTO temp.rhx_stage_control VALUES(?)", &[Bind::Int(self.next_token)],1)?;
        self.stage = Some(Stage { base, manifest, next_page, token: self.next_token, poisoned: false, temporal_import:None });
        Ok(())
    }
    fn stage_check(db: Db, stage: &Stage) -> Result<()> {
        if !db.in_transaction() || stage.poisoned { return Err("native staged view is outside its valid transaction".into()); }
        let mut q = db.prepare("SELECT token FROM temp.rhx_stage_control", &[])?;
        if !q.step()? || q.integer(0)? != stage.token || q.step()? { return Err("native stage was rolled back or replaced".into()); }
        Ok(())
    }
    fn apply(&mut self, db: Db, expected: &Value, delta: &Value) -> Result<Value> {
        self.begin_stage(db, Some(descriptor_value(expected)?))?;
        let result = self.apply_to_stage(db, delta);
        if result.is_err() { if let Some(stage) = self.stage.as_mut() { stage.poisoned = true; } }
        result
    }
    fn import(&mut self, db: Db, request: &Value) -> Result<Value> {
        match request.get("action").and_then(Value::as_str) {
            Some("begin") => {
                if !db.in_transaction() { return Err("import requires an explicit disposable transaction".into()); }
                let temporal_import=request.get("temporal").map(temporal_index::import_envelope).transpose()?;
                Self::configure_schema(db)?;
                self.begin_stage(db, None)?;
                self.stage.as_mut().unwrap().temporal_import=temporal_import;
                Ok(serde_json::to_value(self.stage.as_ref().unwrap().manifest.descriptor()?).map_err(|e| e.to_string())?)
            },
            Some("append") => {
                if self.stage.as_ref().is_some_and(|s|s.manifest.temporal.is_some()) {return Err("projection import already finished its temporal history".into());}
                let delta = json!({"removed_current":[],"removed_retained":[],
                    "added_retained":request.get("retained").ok_or("import retained batch missing")?,
                    "added_current":request.get("current").ok_or("import current batch missing")?,
                    "pending_capture_projection":false});
                let result = self.apply_to_stage(db, &delta);
                if result.is_err() { if let Some(stage) = self.stage.as_mut() { stage.poisoned = true; } }
                result
            },
            Some("temporal_events") => self.import_temporal_events(db,request),
            Some("temporal_finish") => self.finish_temporal_import(db),
            _ => Err("unknown closed import action".into()),
        }
    }
    fn finalize(&mut self, db: Db, previous: &Value, successor: &Value) -> Result<Value> {
        let stage = self.stage.as_ref().ok_or("no staged successor")?;
        Self::stage_check(db, stage)?;
        if stage.temporal_import.is_some() {return Err("temporal conversion has not completed its explicit history".into());}
        let previous = if previous.is_null() { None } else { Some(descriptor_value(previous)?) };
        let successor = descriptor_value(successor)?;
        if previous != stage.base || successor != stage.manifest.descriptor()? { return Err("late finalization changed its exact predecessor/successor".into()); }
        if let Some(ref base) = stage.base { Self::committed(db, &self.profile)?.0.check(base, &self.profile)?; }
        // SQLite statements below remain inside the science transaction. An error
        // is never success: the adapter must roll back the complete Store save.
        let new_body_bytes=db.count("SELECT coalesce(sum(length(body)),0) FROM temp.rhx_stage_blobs JOIN temp.rhx_stage_blob_refs USING(digest) WHERE refs>0")?;
        let result = (|| {
            let removed_pages=db.count("SELECT count(*) FROM rhx_index_pages JOIN temp.rhx_stage_pages USING(id) WHERE removed=1")?;
            let saved_pages=db.count("SELECT count(*) FROM temp.rhx_stage_pages WHERE removed=0")?;
            let removed_blobs=db.count("SELECT count(*) FROM rhx_index_blobs JOIN temp.rhx_stage_blob_refs USING(digest) WHERE refs=0")?;
            let removed_refs=db.count("SELECT count(*) FROM rhx_index_blob_refs JOIN temp.rhx_stage_blob_refs USING(digest) WHERE rhx_stage_blob_refs.refs=0")?;
            if removed_blobs!=removed_refs{return Err("retiring body and reference custody disagree".into());}
            let saved_blobs=db.count("SELECT count(*) FROM temp.rhx_stage_blobs JOIN temp.rhx_stage_blob_refs USING(digest) WHERE refs>0")?;
            let saved_refs=db.count("SELECT count(*) FROM temp.rhx_stage_blob_refs WHERE refs>0")?;
            db.execute_exact("DELETE FROM rhx_index_pages WHERE id IN (SELECT id FROM temp.rhx_stage_pages WHERE removed=1)", &[],removed_pages)?;
            db.execute_exact("INSERT OR REPLACE INTO rhx_index_pages SELECT id,body FROM temp.rhx_stage_pages WHERE removed=0", &[],saved_pages)?;
            db.execute_exact("DELETE FROM rhx_index_blobs WHERE digest IN (SELECT digest FROM temp.rhx_stage_blob_refs WHERE refs=0)", &[],removed_blobs)?;
            db.execute_exact("DELETE FROM rhx_index_blob_refs WHERE digest IN (SELECT digest FROM temp.rhx_stage_blob_refs WHERE refs=0)", &[],removed_refs)?;
            // Immutable bytes are inserted once. Count-only changes never copy
            // a body into TEMP or rewrite its durable overflow pages.
            db.execute_exact("INSERT INTO rhx_index_blobs SELECT digest,body FROM temp.rhx_stage_blobs JOIN temp.rhx_stage_blob_refs USING(digest) WHERE refs>0", &[],saved_blobs)?;
            db.execute_exact("INSERT OR REPLACE INTO rhx_index_blob_refs SELECT digest,refs FROM temp.rhx_stage_blob_refs WHERE refs>0", &[],saved_refs)?;
            db.execute_exact("INSERT OR REPLACE INTO rhx_index_meta VALUES(1,?,?)", &[Bind::Blob(&encode(&stage.manifest)?), Bind::Int(stage.next_page)],1)?;
            db.execute("DELETE FROM temp.rhx_stage_pages", &[])?;
            db.execute("DELETE FROM temp.rhx_stage_blobs", &[])?;
            db.execute("DELETE FROM temp.rhx_stage_blob_refs", &[])?;
            db.execute("DELETE FROM temp.rhx_temporal_events", &[])?;
            db.execute("DELETE FROM temp.rhx_temporal_scratch", &[])?;
            db.execute_exact("DELETE FROM temp.rhx_stage_control", &[],1)?;
            Ok(serde_json::to_value(&successor).map_err(|e| e.to_string())?)
        })();
        if result.is_ok() {
            *self.metrics.entry("blob_body_bytes_flushed".into()).or_default()+=new_body_bytes;
            self.stage = None;
        }
        else if let Some(stage) = self.stage.as_mut() { stage.poisoned = true; }
        result
    }
}

struct View<'a> {
    db: Db, overlay: bool, next_page: &'a mut u64, metrics: &'a mut BTreeMap<String, u64>,
    work:Option<ApplyWork>,
}
type Facts=BTreeSet<(String,String)>;
#[derive(Default)]
struct ApplyWork {
    // Immutable facts only, owned by ONE native call. Mutable pages, bindings,
    // reference counts and predecessor/successor roots are never memoized here.
    fields:BTreeMap<String,Arc<FieldBlock>>,
    prepared_fields:BTreeMap<usize,(Arc<FieldBlock>,String)>,
    sources:BTreeMap<String,Arc<SourceBlock>>,
    facts:BTreeMap<Vec<(String,String)>,Arc<Facts>>,
}
impl View<'_> {
    fn count(&mut self, key: &str, n: u64) { *self.metrics.entry(key.into()).or_default() += n; }
    fn blob_refs(&self,digest:&str)->Result<Option<u64>> {
        if self.overlay {
            let mut q=self.db.prepare("SELECT refs FROM temp.rhx_stage_blob_refs WHERE digest=?",&[Bind::Text(digest)])?;
            if q.step()?{return Ok(Some(q.integer(0)?));}
        }
        let mut q=self.db.prepare("SELECT refs FROM rhx_index_blob_refs WHERE digest=?",&[Bind::Text(digest)])?;
        if !q.step()?{return Ok(None);}
        let refs=q.integer(0)?;
        if refs==0{return Err("durable blob reference count is inactive".into());}
        Ok(Some(refs))
    }
    fn blob_present(&self,digest:&str)->Result<bool> {
        if self.overlay {
            let mut q=self.db.prepare("SELECT 1 FROM temp.rhx_stage_blobs WHERE digest=?",&[Bind::Text(digest)])?;
            if q.step()?{return Ok(true);}
        }
        let mut q=self.db.prepare("SELECT 1 FROM rhx_index_blobs WHERE digest=?",&[Bind::Text(digest)])?;
        q.step()
    }
    fn blob(&mut self, digest: &str) -> Result<(Vec<u8>, u64)> {
        let mut selected = None;
        if self.overlay {
            let mut q = self.db.prepare("SELECT body FROM temp.rhx_stage_blobs WHERE digest=?", &[Bind::Text(digest)])?;
            if q.step()? { selected = Some(q.blob(0)?); }
        }
        if selected.is_none() {
            let mut q = self.db.prepare("SELECT body FROM rhx_index_blobs WHERE digest=?", &[Bind::Text(digest)])?;
            if q.step()? { selected = Some(q.blob(0)?); }
        }
        let body = selected.ok_or("referenced native source/field block is absent")?;
        let refs=self.blob_refs(digest)?.ok_or("referenced native source/field count is absent")?;
        if body.len() > MAX_BLOB || model::digest(&body) != digest { return Err("native source/field block integrity failure".into()); }
        self.count("blob_bytes_authenticated", body.len() as u64);
        Ok((body, refs))
    }
    fn prepare_blob(&mut self, body: &[u8]) -> Result<String> {
        if !self.overlay || body.len() > MAX_BLOB { return Err("native blob write is outside its envelope".into()); }
        let digest = model::digest(body);
        let mut found = None;
        for table in ["temp.rhx_stage_blobs", "rhx_index_blobs"] {
            let mut q = self.db.prepare(&format!("SELECT body FROM {table} WHERE digest=?"), &[Bind::Text(&digest)])?;
            if q.step()? { found = Some(q.blob(0)?); break; }
        }
        let previous_refs=self.blob_refs(&digest)?;
        if let Some(previous) = found {
            if previous != body { return Err("native immutable block hash collision".into()); }
            if previous_refs.is_none(){return Err("existing immutable block has no reference custody".into());}
            self.count("blob_body_bytes_reused",body.len() as u64);
        } else {
            if previous_refs.is_some(){return Err("existing reference count has no immutable block".into());}
            self.db.execute_exact("INSERT INTO temp.rhx_stage_blobs VALUES(?,?)", &[Bind::Text(&digest), Bind::Blob(body)],1)?;
            self.db.execute_exact("INSERT INTO temp.rhx_stage_blob_refs VALUES(?,0)", &[Bind::Text(&digest)],1)?;
            self.count("blob_bytes_prepared", body.len() as u64);
            self.count("blob_body_bytes_staged",body.len() as u64);
        }
        Ok(digest)
    }
    fn ref_blob(&mut self, digest: &str, add: bool) -> Result<()> {
        // The count lives independently of immutable overflow bytes. Presence
        // is still required on every change; consumed bytes and first-use
        // admission retain their hash/equality checks.
        let previous=self.blob_refs(digest)?.ok_or("reference change has no prior count")?;
        if !self.blob_present(digest)?{return Err("reference change has no immutable body".into());}
        let next = if add { previous.checked_add(1).ok_or("native blob count overflow")? }
            else { previous.checked_sub(1).ok_or("native blob count underflow")? };
        self.db.execute_exact("INSERT OR REPLACE INTO temp.rhx_stage_blob_refs VALUES(?,?)", &[Bind::Text(digest), Bind::Int(next)],1)?;
        // Only immutable source records own field blocks. Metadata/ordinary
        // index entries do not create a second field ownership graph.
        if (add && previous == 0) || (!add && next == 0) {
            let cached_source=self.work.as_ref().and_then(|work|work.sources.get(digest)).cloned();
            let cached_field=self.work.as_ref().is_some_and(|work|work.fields.contains_key(digest));
            let edges=if let Some(source)=cached_source {
                self.count("immutable_lifetime_graph_reuses",1);source.fields.values().cloned().collect::<Vec<_>>()
            }else if cached_field {self.count("immutable_lifetime_graph_reuses",1);Vec::new()}
            else {
                let(body,_)=self.blob(digest)?;
                let value = crate::strict_json::value(&body)?;
                if value.get("type").and_then(Value::as_str) == Some("source") {
                    let fields = value.get("fields").and_then(Value::as_object).ok_or("source block has no field bindings")?;
                    fields.values().map(|digest|digest.as_str().map(str::to_owned).ok_or("field binding is not a digest".into())).collect::<Result<Vec<_>>>()?
                }else{Vec::new()}
            };
            for digest in edges {self.ref_blob(&digest,add)?;}
        }
        self.count("blob_reference_changes", 1);
        Ok(())
    }
    fn map_get(&mut self, manifest: &Manifest, role: &str, key: &[Value]) -> Result<Option<Value>> {
        pages::get(self, manifest.roots[role].as_ref(), &model::encode_key(key)?)?.map(|b| crate::strict_json::value(&b)).transpose()
    }
    fn map_edit(&mut self, manifest: &mut Manifest, role: &str, changes: BTreeMap<Vec<u8>, (Option<Value>, Option<Value>)>) -> Result<()> {
        let changes: Vec<_> = changes.into_iter().filter(|(_, (a,b))| a != b).map(|(key,(a,b))| {
            Ok(pages::Change { key, expected: a.as_ref().map(encode).transpose()?, new: b.as_ref().map(encode).transpose()? })
        }).collect::<Result<_>>()?;
        let root = pages::edit(self, manifest.roots[role].as_ref(), &changes)?;
        manifest.roots.insert(role.into(), root);
        Ok(())
    }
}
impl pages::PageIo for View<'_> {
    fn get(&mut self, id: u64) -> Result<Vec<u8>> {
        let mut found = None;
        if self.overlay {
            let mut q = self.db.prepare("SELECT body,removed FROM temp.rhx_stage_pages WHERE id=?", &[Bind::Int(id)])?;
            if q.step()? {
                if q.integer(1)? != 0 { return Err("successor references a retired native page".into()); }
                found = Some(q.blob(0)?);
            }
        }
        if found.is_none() {
            let mut q = self.db.prepare("SELECT body FROM rhx_index_pages WHERE id=?", &[Bind::Int(id)])?;
            if q.step()? { found = Some(q.blob(0)?); }
        }
        let body = found.ok_or("referenced native page missing")?;
        self.count("page_loads",1); self.count("page_bytes_loaded",body.len() as u64);
        Ok(body)
    }
    fn allocate(&mut self) -> Result<u64> {
        if !self.overlay { return Err("read view attempted allocation".into()); }
        let result = *self.next_page;
        *self.next_page = result.checked_add(1).filter(|n| *n <= i64::MAX as u64).ok_or("physical page allocator exhausted")?;
        Ok(result)
    }
    fn put(&mut self, id: u64, raw: Vec<u8>) -> Result<()> {
        if !self.overlay { return Err("read view attempted page write".into()); }
        self.db.execute_exact("INSERT OR REPLACE INTO temp.rhx_stage_pages VALUES(?,?,0)", &[Bind::Int(id), Bind::Blob(&raw)],1)?;
        self.count("page_writes_staged",1); self.count("page_bytes_staged",raw.len() as u64); Ok(())
    }
    fn retire(&mut self, id: u64) -> Result<()> {
        if !self.overlay { return Err("read view attempted retirement".into()); }
        self.db.execute_exact("INSERT OR REPLACE INTO temp.rhx_stage_pages VALUES(?,?,1)", &[Bind::Int(id), Bind::Blob(&[])],1)?;
        self.count("page_retirements_staged",1); Ok(())
    }
}

type Ordinary = (Vec<Value>, Vec<Value>, Value);
type FieldBlock=model::FieldFacts;
#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct SourceBlock {
    r#type: String, metadata: Value, fields: BTreeMap<String, String>,
    ordinary_retained: Vec<Ordinary>, ordinary_current: Vec<Ordinary>,
}
impl SourceBlock {
    fn from_bytes(bytes:&[u8])->Result<Self>{
        let value=crate::strict_json::value(bytes)?;
        let object=value.as_object().ok_or("source block must be an object")?;
        let expected:BTreeSet<_>=["type","metadata","fields","ordinary_retained","ordinary_current"].into_iter().collect();
        if object.keys().map(String::as_str).collect::<BTreeSet<_>>()!=expected{return Err("source block keys differ".into());}
        let kind=object["type"].as_str().ok_or("source block type malformed")?.to_owned();
        let fields=object["fields"].as_object().ok_or("source field bindings malformed")?.iter()
            .map(|(k,v)|Ok((k.clone(),v.as_str().ok_or("source field digest malformed")?.to_owned()))).collect::<Result<_>>()?;
        let ordinary=|name:&str|->Result<Vec<Ordinary>>{
            object[name].as_array().ok_or("source ordinary entries malformed")?.iter().map(|row|{
                let row=row.as_array().filter(|r|r.len()==3).ok_or("source ordinary row malformed")?;
                Ok((row[0].as_array().ok_or("source directory malformed")?.clone(),
                    row[1].as_array().ok_or("source posting key malformed")?.clone(),row[2].clone()))
            }).collect()
        };
        Ok(Self{r#type:kind,metadata:object["metadata"].clone(),fields,
            ordinary_retained:ordinary("ordinary_retained")?,ordinary_current:ordinary("ordinary_current")?})
    }
}
#[derive(Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct Binding { source: String, current: bool, retained: bool }
#[derive(Clone)]
struct Prepared { digest: String, source: Arc<SourceBlock> }
#[derive(Default)]
struct Action { identity: Vec<Value>, removed: BTreeMap<&'static str, Arc<Prepared>>, added: BTreeMap<&'static str, Arc<Prepared>> }

impl View<'_> {
    fn prepare_source(&mut self, group: model::SourceGroup) -> Result<(Vec<Value>, Arc<Prepared>)> {
        let mut fields = BTreeMap::new();
        for (field, block) in &group.fields {
            let pointer=Arc::as_ptr(block) as usize;
            let ready=self.work.as_ref().and_then(|work|work.prepared_fields.get(&pointer)).map(|(_,digest)|digest.clone());
            let digest=if let Some(digest)=ready {self.count("prepared_field_graph_reuses",1);digest}else{
                let digest=self.prepare_blob(&encode(block.as_ref())?)?;
                if let Some(work)=self.work.as_mut(){work.fields.insert(digest.clone(),block.clone());work.prepared_fields.insert(pointer,(block.clone(),digest.clone()));}
                self.count("prepared_field_graph_nodes",1);digest
            };
            fields.insert(field.clone(),digest);
        }
        let source = Arc::new(SourceBlock { r#type: "source".into(), metadata: group.source, fields,
            ordinary_retained: group.ordinary_retained, ordinary_current: group.ordinary_current });
        let digest = self.prepare_blob(&encode(source.as_ref())?)?;
        if let Some(work)=self.work.as_mut(){work.sources.insert(digest.clone(),source.clone());}
        let signature=source.fields.iter().map(|(field,digest)|(field.clone(),digest.clone())).collect::<Vec<_>>();
        if !self.work.as_ref().is_some_and(|work|work.facts.contains_key(&signature)) {
            let mut grams=Facts::new();
            for(name,field)in &group.fields {grams.extend(field.short_grams.iter().chain(field.positions.keys()).map(|gram|(name.clone(),gram.clone())));}
            let grams=Arc::new(grams);if let Some(work)=self.work.as_mut(){work.facts.insert(signature,grams);}
        }
        let mut identity = group.owner; identity.push(group.revision);
        Ok((identity, Arc::new(Prepared { digest, source })))
    }
    fn source(&mut self, binding: &Binding) -> Result<Arc<SourceBlock>> {
        if let Some(source)=self.work.as_ref().and_then(|work|work.sources.get(&binding.source)).cloned(){
            if self.blob_refs(&binding.source)?.is_none_or(|refs|refs==0){return Err("occurrence references an inactive native source block".into());}
            self.count("immutable_source_graph_reuses",1);return Ok(source);
        }
        let (bytes, refs) = self.blob(&binding.source)?;
        if refs == 0 { return Err("occurrence references an inactive native source block".into()); }
        let source = Arc::new(SourceBlock::from_bytes(&bytes)?);
        if source.r#type != "source" || source.fields.len() != 4 { return Err("native source block shape differs".into()); }
        if let Some(work)=self.work.as_mut(){work.sources.insert(binding.source.clone(),source.clone());}
        Ok(source)
    }
    fn field(&mut self, source: &SourceBlock, field: &str) -> Result<Arc<FieldBlock>> {
        let digest = source.fields.get(field).ok_or("source has no selected field")?;
        if let Some(field)=self.work.as_ref().and_then(|work|work.fields.get(digest)).cloned(){
            if self.blob_refs(digest)?.is_none_or(|refs|refs==0){return Err("source references an inactive field block".into());}
            self.count("immutable_field_graph_reuses",1);return Ok(field);
        }
        let (bytes, refs) = self.blob(digest)?;
        if refs == 0 { return Err("source references an inactive field block".into()); }
        let result: Arc<FieldBlock> = Arc::new(decode(&bytes)?);
        if result.r#type != "field" { return Err("native field block kind differs".into()); }
        if let Some(work)=self.work.as_mut(){work.fields.insert(digest.clone(),result.clone());}
        Ok(result)
    }
    fn facts(&mut self, binding: Option<&Binding>) -> Result<Arc<Facts>> {
        let Some(binding) = binding else { return Ok(Arc::new(BTreeSet::new())); };
        let source = self.source(binding)?;
        let signature=source.fields.iter().map(|(field,digest)|(field.clone(),digest.clone())).collect::<Vec<_>>();
        if let Some(facts)=self.work.as_ref().and_then(|work|work.facts.get(&signature)).cloned(){
            for digest in source.fields.values(){if self.blob_refs(digest)?.is_none_or(|refs|refs==0){return Err("source references an inactive field block".into());}}
            self.count("immutable_fact_graph_reuses",1);return Ok(facts);
        }
        let mut result = BTreeSet::new();
        for name in source.fields.keys() {
            let field = self.field(&source, name)?;
            result.extend(field.short_grams.iter().chain(field.positions.keys()).map(|gram| (name.clone(),gram.clone())));
        }
        let result=Arc::new(result);if let Some(work)=self.work.as_mut(){work.facts.insert(signature,result.clone());}
        Ok(result)
    }
    fn binding(&mut self, manifest: &Manifest, identity: &[Value]) -> Result<Option<Binding>> {
        self.map_get(manifest,"occurrences",identity)?.map(serde_json::from_value).transpose().map_err(|e| e.to_string())
    }
    fn retained_neighbor(&mut self, manifest: &Manifest, identity: &[Value], reverse: bool, strict: bool) -> Result<Option<(Vec<Value>,Binding)>> {
        let mut bound = model::encode_key(identity)?;
        let mut strict = strict;
        loop {
            let row = pages::seek(self,manifest.roots["occurrences"].as_ref(),Some(&bound),reverse,strict)?;
            let Some((key,raw)) = row else { return Ok(None); };
            let decoded = model::decode_key(&key)?;
            if decoded.len() != 6 || decoded[..5] != identity[..5] { return Ok(None); }
            let value: Binding = decode(&raw)?;
            if value.retained { return Ok(Some((decoded,value))); }
            bound = key; strict = true;
        }
    }
}

fn is_digest(value:&str)->bool {value.len()==64&&value.bytes().all(|c|c.is_ascii_digit()||(b'a'..=b'f').contains(&c))}
fn natural(value:&Value)->bool {matches!(value,Value::Number(n) if !n.to_string().is_empty()&&n.to_string().bytes().all(|c|c.is_ascii_digit()))}
fn add_refs(counts:&mut BTreeMap<String,u64>,digest:&str,count:u64)->Result<()> {
    if !is_digest(digest){return Err("audit encountered a malformed block digest".into());}
    if counts.len()>=MAX_AUDIT_BLOBS&&!counts.contains_key(digest){return Err("complete audit exceeds its explicit blob envelope".into());}
    let entry=counts.entry(digest.into()).or_default();
    *entry=entry.checked_add(count).ok_or("audit reference count overflow")?;Ok(())
}
fn audit_field(field:&FieldBlock,folder:&model::Folder)->Result<()> {
    if field.r#type!="field"||folder.fold(&field.text)!=field.text{return Err("audit field is not an exact folded field block".into());}
    let chars:Vec<char>=field.text.chars().collect();
    let mut short=BTreeSet::new();let mut positions:BTreeMap<String,Vec<u64>>=BTreeMap::new();
    for width in 1..=3 {
        for(offset,span)in chars.windows(width).enumerate(){
            let gram:String=span.iter().collect();
            if width<3{short.insert(gram);}else{positions.entry(gram).or_default().push(offset as u64);}
        }
    }
    if field.short_grams!=short.into_iter().collect::<Vec<_>>()||field.positions!=positions{
        return Err("audit field grams/positions differ from exact folded codepoints".into());
    }Ok(())
}
impl View<'_> {
    fn audit_graph(&mut self,manifest:&Manifest,folder:&model::Folder)->Result<Value> {
        let mut visited=BTreeSet::new();let mut roles=serde_json::Map::new();
        let mut source_refs:BTreeMap<String,(u64,Vec<Value>)>=BTreeMap::new();
        let mut current_owners:BTreeMap<Vec<u8>,Value>=BTreeMap::new();
        let mut heads:BTreeMap<Vec<u8>,Value>=BTreeMap::new();
        for role in ROLES {
            let before=visited.len();let mut event_prefix:Option<Vec<Value>>=None;let mut event_present=false;
            let rows=pages::audit(self,manifest.roots[role].as_ref(),&mut visited,MAX_AUDIT_PAGES,&mut |key,raw|{
                let parts=model::decode_key(key)?;
                let value=crate::strict_json::value(raw)?;
                match role {
                    "current"=>{
                        if parts.len()!=7||parts.iter().any(|p|!p.is_string())||value!=true{return Err("audit current membership shape differs".into());}
                    },
                    "events"=>{
                        if parts.len()!=8||parts[..7].iter().any(|p|!p.is_string())||!natural(&parts[7]){return Err("audit event key shape differs".into());}
                        let present=value.as_bool().ok_or("audit event value is not boolean")?;
                        let prefix=parts[..7].to_vec();
                        if event_prefix.as_ref()==Some(&prefix){
                            if event_present==present{return Err("audit event sequence repeats its previous presence".into());}
                        }else if !present{return Err("audit first event is not presence".into());}
                        event_prefix=Some(prefix);event_present=present;
                    },
                    "heads"=>{
                        if parts.len()!=5||parts.iter().any(|p|!p.is_string())||value.as_object().is_none_or(|v|v.len()!=1||!v.contains_key("revision"))||!natural(&value["revision"]){return Err("audit head shape differs".into());}
                        heads.insert(key.to_vec(),value["revision"].clone());
                    },
                    "occurrences"=>{
                        if parts.len()!=6||parts[..5].iter().any(|p|!p.is_string())||!natural(&parts[5]){return Err("audit occurrence key shape differs".into());}
                        let binding:Binding=decode(raw)?;
                        if (!binding.current&&!binding.retained)||!is_digest(&binding.source){return Err("audit occurrence binding is inactive or malformed".into());}
                        if source_refs.len()>=MAX_AUDIT_BLOBS&&!source_refs.contains_key(&binding.source){return Err("complete audit exceeds its explicit source envelope".into());}
                        let entry=source_refs.entry(binding.source).or_insert((0,parts.clone()));
                        if entry.1!=parts{return Err("audit source block is aliased across different qualified identities".into());}
                        entry.0=entry.0.checked_add(1).ok_or("audit source reference overflow")?;
                        if binding.current&&current_owners.insert(model::encode_key(&parts[..5])?,parts[5].clone()).is_some(){return Err("audit owner has multiple current occurrences".into());}
                    },
                    "ordinary"=>{if !value.is_object(){return Err("audit ordinary posting is not an object".into());}},
                    _=>unreachable!(),
                }Ok(())
            })?;
            roles.insert(role.into(),json!({"rows":rows,"pages":visited.len()-before}));
        }
        if heads!=current_owners{return Err("audit heads and current occurrences disagree".into());}
        let temporal=temporal_index::audit(self,manifest,&mut visited)?;
        if visited.last().is_some_and(|id|*id>=manifest.next_page){return Err("audit page allocator precedes a live page".into());}
        let physical_pages=self.db.count("SELECT count(*) FROM rhx_index_pages")?;
        if physical_pages!=visited.len() as u64{return Err("audit reachable and physical page sets differ".into());}
        let mut expected=BTreeMap::new();let mut field_refs=BTreeMap::new();let mut source_edges=0u64;let mut field_edges=0u64;
        for(digest,(count,identity))in &source_refs {
            add_refs(&mut expected,digest,*count)?;source_edges=source_edges.checked_add(*count).ok_or("audit edge count overflow")?;
            let(bytes,refs)=self.blob(digest)?;
            if refs!=*count{return Err("audit source reference count differs".into());}
            let source=SourceBlock::from_bytes(&bytes)?;
            let expected_identity:Vec<_>=["project_id","mission_id","variant","kind","identity","revision"].into_iter().map(|name|source.metadata[name].clone()).collect();
            if source.r#type!="source"||expected_identity!=*identity||source.fields.keys().map(String::as_str).collect::<BTreeSet<_>>() != ["id","title","content","relationships"].into_iter().collect(){return Err("audit source identity or field bindings differ".into());}
            for field_digest in source.fields.values(){add_refs(&mut field_refs,field_digest,1)?;field_edges=field_edges.checked_add(1).ok_or("audit field edge overflow")?;}
        }
        for(digest,count)in &field_refs {
            if source_refs.contains_key(digest){return Err("audit block is both a source and field".into());}
            add_refs(&mut expected,digest,*count)?;
            let(bytes,refs)=self.blob(digest)?;
            if refs!=*count{return Err("audit field reference count differs".into());}
            let field:FieldBlock=decode(&bytes)?;audit_field(&field,folder)?;
        }
        let mut physical=self.db.prepare("SELECT rhx_index_blobs.digest,refs,length(body) FROM rhx_index_blobs JOIN rhx_index_blob_refs USING(digest) ORDER BY rhx_index_blobs.digest",&[])?;
        let mut found=0u64;let mut blob_bytes=0u64;
        while physical.step()? {
            let digest=physical.text(0)?;let refs=physical.integer(1)?;let bytes=physical.integer(2)?;
            if expected.get(&digest)!=Some(&refs)||refs==0{return Err("audit physical blob is extra or has a wrong reference count".into());}
            found+=1;blob_bytes=blob_bytes.checked_add(bytes).ok_or("audit physical byte count overflow")?;
        }
        let body_count=self.db.count("SELECT count(*) FROM rhx_index_blobs")?;
        let reference_count=self.db.count("SELECT count(*) FROM rhx_index_blob_refs")?;
        if found!=expected.len() as u64||found!=body_count||found!=reference_count{return Err("audit physical blob/count sets are incomplete or unpaired".into());}
        let reference_payload_bytes=self.db.count("SELECT coalesce(sum(length(digest)+length(CAST(refs AS TEXT))),0) FROM rhx_index_blob_refs")?;
        Ok(json!({"contract":"rhx.audit.v1","complete_graph":true,"source_relation_checked":false,
            "roles":roles,"temporal":temporal,"physical_pages":physical_pages,"source_blocks":source_refs.len(),"field_blocks":field_refs.len(),
            "source_edges":source_edges,"field_edges":field_edges,"blob_bytes":blob_bytes,
            "blob_reference_rows":reference_count,"blob_reference_payload_bytes":reference_payload_bytes}))
    }
}
fn add_change(changes: &mut BTreeMap<Vec<u8>,(Option<Value>,Option<Value>)>, key: Vec<u8>, before: Option<Value>, after: Option<Value>) -> Result<()> {
    if let Some((old,new)) = changes.get(&key) {
        if *old != before || *new != after { return Err("conflicting duplicate native index delta".into()); }
    } else { changes.insert(key,(before,after)); }
    Ok(())
}
fn ordinary_delta(changes: &mut BTreeMap<Vec<u8>,(Option<Value>,Option<Value>)>, entries: &[Ordinary], remove: bool) -> Result<()> {
    for (directory,key,value) in entries {
        let bytes = model::encode_key(&[directory.as_slice(),key.as_slice()].concat())?;
        let entry = changes.entry(bytes).or_insert((None,None));
        let target = if remove { &mut entry.0 } else { &mut entry.1 };
        if target.as_ref().is_some_and(|previous| previous != value) { return Err("ordinary membership qualifications collide".into()); }
        *target = Some(value.clone());
    }
    Ok(())
}
fn selected_entries<'a>(source: &'a SourceBlock, scope: &str) -> &'a [Ordinary] {
    if scope == "current" { &source.ordinary_current } else { &source.ordinary_retained }
}
const SCOPE_ACTIONS:[(&str,&str,bool);4]=[("removed_current","current",true),("removed_retained","retained",true),("added_current","current",false),("added_retained","retained",false)];
fn source_work<'a>(object:&'a serde_json::Map<String,Value>)->Result<(Vec<&'a Value>,Vec<(&'static str,bool,usize)>)> {
    let shared=object.contains_key("source_records");
    let mut keys:BTreeSet<&str>=if shared {["source_records","scope_actions","pending_capture_projection"].into_iter().collect()}
        else{["removed_current","removed_retained","added_current","added_retained","pending_capture_projection"].into_iter().collect()};
    if object.contains_key("store_cut"){keys.insert("store_cut");}
    if object.keys().map(String::as_str).collect::<BTreeSet<_>>()!=keys||object["pending_capture_projection"]!=false{return Err("delta shape/pending Capture state is invalid".into());}
    let mut records:Vec<&Value>=Vec::new();let mut by_hash:BTreeMap<String,usize>=BTreeMap::new();let mut actions=Vec::new();
    let mut intern=|source:&'a Value|->Result<usize>{
        let digest=model::digest(&encode(source)?);
        if let Some(id)=by_hash.get(&digest){if records[*id]!=source{return Err("qualified source input digest collision".into());}return Ok(*id);}
        let id=records.len();records.push(source);by_hash.insert(digest,id);Ok(id)
    };
    if shared {
        let sources=object["source_records"].as_array().ok_or("shared source records must be an array")?;
        let scopes=object["scope_actions"].as_object().ok_or("scope actions must be an object")?;
        if scopes.keys().map(String::as_str).collect::<BTreeSet<_>>()!=SCOPE_ACTIONS.iter().map(|(name,_,_)|*name).collect(){return Err("scope action fields differ".into());}
        let mut used=BTreeSet::new();let mut aliases=BTreeMap::new();
        for(name,scope,remove)in SCOPE_ACTIONS {
            for index in scopes[name].as_array().ok_or("scope action indexes must be an array")? {
                let index=usize::try_from(index.as_u64().ok_or("source record index must be a natural integer")?).map_err(|_|"source index overflow")?;
                let source=sources.get(index).ok_or("source record index is out of range")?;
                let id=if let Some(id)=aliases.get(&index){*id}else{let id=intern(source)?;aliases.insert(index,id);id};
                used.insert(index);actions.push((scope,remove,id));
            }
        }
        if used.len()!=sources.len(){return Err("shared input contains unused source records".into());}
    }else{
        for(name,scope,remove)in SCOPE_ACTIONS {
            for source in object[name].as_array().ok_or("delta source collection must be an array")?{actions.push((scope,remove,intern(source)?));}
        }
    }Ok((records,actions))
}
impl State {
    fn apply_to_stage(&mut self, db: Db, delta: &Value) -> Result<Value> {
        let object = delta.as_object().ok_or("delta must be an object")?;
        let(records,scope_actions)=source_work(object)?;
        let stage = self.stage.as_mut().ok_or("no native staged view")?;
        Self::stage_check(db,stage)?;
        let mut manifest = stage.manifest.clone();
        let temporal_cut=manifest.temporal.as_ref().map(|state|temporal_index::validate_store_cut(state,object.get("store_cut"))).transpose()?;
        let source_horizon=temporal_cut.or_else(||stage.temporal_import.as_ref().map(|spec|spec.source_cut()));
        let source_project=manifest.temporal.as_ref().map(|state|state.project_id().to_owned())
            .or_else(||stage.temporal_import.as_ref().map(|spec|spec.project_id().to_owned()));
        if manifest.temporal.is_none()&&object.contains_key("store_cut"){return Err("Store-cut apply requires a completed temporal import".into());}
        let before_manifest = manifest.clone();
        let folder = self.folder.as_ref().unwrap();
        let mut view = View { db, overlay:true, next_page:&mut stage.next_page, metrics:&mut self.metrics,work:Some(ApplyWork::default()) };
        let mut actions: BTreeMap<Vec<u8>,Action> = BTreeMap::new();
        let mut fields=model::FieldPreparation::new(folder);
        let mut prepared_records=Vec::new();
        for source in records {
            let mut prepared=Vec::new();
            for group in model::source_groups_prepared(source,&mut fields)? {
                    if source_project.as_ref().is_some_and(|project|group.owner[0]!=*project){return Err("source project differs from temporal history scope".into());}
                    if let Some(horizon)=source_horizon {
                        if group.source["origin_commit"].as_u64().is_none_or(|origin|origin>horizon){
                            return Err("temporal source creation is beyond its actual Store/import cut".into());
                        }
                    }
                prepared.push(view.prepare_source(group)?);
            }
            prepared_records.push(prepared);
        }
        view.count("qualified_input_records",prepared_records.len() as u64);
        for(scope,remove,index)in scope_actions {
            for(identity,prepared)in &prepared_records[index] {
                let key=model::encode_key(identity)?;
                let action=actions.entry(key).or_insert_with(||Action{identity:identity.clone(),..Action::default()});
                let target=if remove{&mut action.removed}else{&mut action.added};
                if target.insert(scope,prepared.clone()).is_some(){return Err("duplicate source/scope in one native delta".into());}
            }
        }
        let mut bindings: BTreeMap<Vec<u8>,(Vec<Value>,Option<Binding>,Option<Binding>)> = BTreeMap::new();
        let mut occurrence_changes = BTreeMap::new();
        let mut ordinary_changes = BTreeMap::new();
        for (key,action) in &actions {
            let old = view.binding(&manifest,&action.identity)?;
            for scope in ["current","retained"] {
                let was = old.as_ref().is_some_and(|b| if scope == "current" { b.current } else { b.retained });
                if let Some(removed) = action.removed.get(scope) {
                    if !was || old.as_ref().unwrap().source != removed.digest { return Err("native source removal preimage differs".into()); }
                }
                if let Some(added) = action.added.get(scope) {
                    if was && !action.removed.contains_key(scope) && old.as_ref().unwrap().source != added.digest {
                        return Err("native source addition collision differs".into());
                    }
                }
            }
            let mut new = old.clone();
            if new.is_none() && !action.added.is_empty() {
                new = Some(Binding { source:action.added.values().next().unwrap().digest.clone(),current:false,retained:false });
            }
            if let Some(value) = new.as_mut() {
                for scope in ["current","retained"] {
                    let flag = if scope == "current" { &mut value.current } else { &mut value.retained };
                    if action.removed.contains_key(scope) { *flag=false; }
                    if action.added.contains_key(scope) { *flag=true; }
                }
                if let Some(chosen) = action.added.values().next() {
                    if action.added.values().any(|p| p.digest != chosen.digest) { return Err("current/retained source projections disagree".into()); }
                    for scope in ["current","retained"] {
                        let survives = old.as_ref().is_some_and(|b| if scope == "current" { b.current } else { b.retained })
                            && !action.removed.contains_key(scope) && !action.added.contains_key(scope);
                        if survives && value.source != chosen.digest { return Err("surviving scope source qualifications changed".into()); }
                    }
                    value.source=chosen.digest.clone();
                }
                if !value.current && !value.retained { new=None; }
            }
            if manifest.temporal.as_ref().map(|state|temporal_index::protects_occurrence(&mut view,state,&action.identity)).transpose()?.unwrap_or(false){
                let previous=old.as_ref().ok_or("temporal protected occurrence preimage is absent")?;
                let successor=new.as_ref().ok_or("save would remove source custody needed by retained temporal selection history")?;
                if previous.source!=successor.source {
                    let old_source=view.source(previous)?;
                    let new_source=&action.added.values().next().ok_or("changed temporal source lacks its prepared body")?.source;
                    if temporal_index::immutable_source(&old_source)?!=temporal_index::immutable_source(new_source)? {
                        return Err("save would rewrite immutable source content referenced by temporal history".into());
                    }
                }
            }
            // Positive additions occur before retirements, so shared immutable
            // field blocks never disappear between old/new successor checks.
            if old.as_ref().map(|x| &x.source) != new.as_ref().map(|x| &x.source) {
                if let Some(value)=&new { view.ref_blob(&value.source,true)?; }
            }
            for scope in ["current","retained"] {
                if let Some(removed)=action.removed.get(scope) { ordinary_delta(&mut ordinary_changes,selected_entries(&removed.source,scope),true)?; }
                if let Some(added)=action.added.get(scope) {
                    let replay=old.as_ref().is_some_and(|b| (if scope=="current" {b.current}else{b.retained}) && b.source==added.digest)
                        && !action.removed.contains_key(scope);
                    if replay {
                        for(directory,posting,value)in selected_entries(&added.source,scope) {
                            let key=[directory.as_slice(),posting.as_slice()].concat();
                            if view.map_get(&manifest,"ordinary",&key)? != Some(value.clone()) { return Err("replayed ordinary membership is missing or differs".into()); }
                        }
                    } else { ordinary_delta(&mut ordinary_changes,selected_entries(&added.source,scope),false)?; }
                }
            }
            add_change(&mut occurrence_changes,key.clone(),old.as_ref().map(serde_json::to_value).transpose().map_err(|e|e.to_string())?,
                new.as_ref().map(serde_json::to_value).transpose().map_err(|e|e.to_string())?)?;
            bindings.insert(key.clone(),(action.identity.clone(),old,new));
        }
        let mut owners:BTreeMap<Vec<u8>,(Vec<Value>,Vec<Vec<u8>>)>=BTreeMap::new();
        for(key,action)in &actions {let owner=action.identity[..5].to_vec();owners.entry(model::encode_key(&owner)?).or_insert_with(||(owner,Vec::new())).1.push(key.clone());}
        // Preserve the bounded affected preimages BEFORE stable occurrence IDs
        // are edited. A saved old Root does not turn the successor overlay into
        // an old snapshot. Store's externally visible predecessor still uses
        // the untouched main-table view until late finalization.
        let mut old_heads=BTreeMap::new();
        let mut old_head_facts=BTreeMap::new();
        for(owner_key,(owner,owner_bindings))in &owners {
            if !owner_bindings.iter().any(|key|actions[key].removed.contains_key("current")||actions[key].added.contains_key("current")){continue;}
            let head=view.map_get(&manifest,"heads",owner)?;
            let binding=head.as_ref().map(|r|view.binding(&manifest,&[owner.as_slice(),&[r["revision"].clone()]].concat())).transpose()?.flatten();
            old_head_facts.insert(owner_key.clone(),view.facts(binding.as_ref())?);
            old_heads.insert(owner_key.clone(),head);
        }
        let mut old_previous_facts=BTreeMap::new();
        let mut potential_targets:BTreeMap<Vec<u8>,Vec<Value>>=BTreeMap::new();
        for(key,(identity,old,new))in &bindings {
            let old_retained=old.as_ref().filter(|b|b.retained);let new_retained=new.as_ref().filter(|b|b.retained);
            if old_retained.map(|b|&b.source)==new_retained.map(|b|&b.source){continue;}
            potential_targets.insert(key.clone(),identity.clone());
            if let Some((identity,_))=view.retained_neighbor(&manifest,identity,false,true)? {
                potential_targets.insert(model::encode_key(&identity)?,identity);
            }
        }
        for(key,identity)in potential_targets {
            let previous=view.retained_neighbor(&manifest,&identity,true,true)?.map(|(_,b)|b);
            old_previous_facts.insert(key,view.facts(previous.as_ref())?);
        }
        view.map_edit(&mut manifest,"occurrences",occurrence_changes)?;
        let mut head_changes=BTreeMap::new();let mut current_changes=BTreeMap::new();let mut temporal_changes=Vec::new();
        for (owner_key,(owner,owner_bindings)) in &owners {
            if !old_heads.contains_key(owner_key){continue;}
            let old_head=old_heads[owner_key].clone();
            let mut revision=old_head.as_ref().map(|v|v["revision"].clone());
            if let Some(ref r)=revision {
                let key=model::encode_key(&[owner.as_slice(),&[r.clone()]].concat())?;
                if bindings.get(&key).is_some_and(|(_,_,new)|!new.as_ref().is_some_and(|b|b.current)) {revision=None;}
            }
            for key in owner_bindings {
                let(identity,_,new)=&bindings[key];
                if new.as_ref().is_some_and(|b|b.current) {
                    if revision.as_ref().is_some_and(|r|r!=&identity[5]) {return Err("native owner has multiple current revisions".into());}
                    revision=Some(identity[5].clone());
                }
            }
            let new_head=revision.as_ref().map(|r|json!({"revision":r}));
            let new_binding=revision.as_ref().map(|r|view.binding(&manifest,&[owner.as_slice(),&[r.clone()]].concat())).transpose()?.flatten();
            let old_facts=&old_head_facts[owner_key];let new_facts=view.facts(new_binding.as_ref())?;
            if temporal_cut.is_some(){temporal_changes.push(OwnerTransition{owner:owner.clone(),
                before:old_head.as_ref().map(|h|h["revision"].clone()),after:revision.clone(),
                before_facts:old_facts.clone(),after_facts:new_facts.clone()});}
            if !Arc::ptr_eq(old_facts,&new_facts) {for(field,gram)in old_facts.symmetric_difference(&new_facts) {
                let key=[&owner[..4],&[json!(field),json!(gram),owner[4].clone()]].concat();
                add_change(&mut current_changes,model::encode_key(&key)?,old_facts.contains(&(field.clone(),gram.clone())).then(||json!(true)),
                    new_facts.contains(&(field.clone(),gram.clone())).then(||json!(true)))?;
            }}
            add_change(&mut head_changes,owner_key.clone(),old_head,new_head)?;
        }
        view.map_edit(&mut manifest,"heads",head_changes)?;
        view.map_edit(&mut manifest,"current",current_changes)?;
        // Retained presence events only change at altered occurrence boundaries
        // and their immediate retained successors, not every retained revision.
        let mut targets:BTreeMap<Vec<u8>,(Vec<Value>,BTreeSet<(String,String)>)>=BTreeMap::new();
        for(identity,old,new)in bindings.values() {
            let old_retained=old.as_ref().filter(|b|b.retained);let new_retained=new.as_ref().filter(|b|b.retained);
            if old_retained.map(|b|&b.source)==new_retained.map(|b|&b.source){continue;}
            let old_facts=view.facts(old_retained)?;
            let new_facts=view.facts(new_retained)?;
            if (Arc::ptr_eq(&old_facts,&new_facts)||old_facts==new_facts) && old.as_ref().is_some_and(|b|b.retained)==new.as_ref().is_some_and(|b|b.retained){continue;}
            let hints:BTreeSet<_>=old_facts.union(&new_facts).cloned().collect();
            targets.entry(model::encode_key(identity)?).or_insert_with(||(identity.clone(),BTreeSet::new())).1.extend(hints.clone());
            if let Some((next,_))=view.retained_neighbor(&manifest,identity,false,true)? {
                targets.entry(model::encode_key(&next)?).or_insert_with(||(next,BTreeSet::new())).1.extend(hints);
            }
        }
        let mut events=BTreeMap::new();
        for(identity,mut hints)in targets.into_values() {
            let previous=view.retained_neighbor(&manifest,&identity,true,true)?.map(|(_,b)|b);
            let current=view.binding(&manifest,&identity)?.filter(|b|b.retained);
            let previous_facts=view.facts(previous.as_ref())?;
            let current_facts=view.facts(current.as_ref())?;
            hints.extend(old_previous_facts.get(&model::encode_key(&identity)?).ok_or("unprepared retained boundary preimage")?.iter().cloned());
            hints.extend(previous_facts.iter().cloned());hints.extend(current_facts.iter().cloned());
            for(field,gram)in hints {
                let key=[&identity[..4],&[json!(field),json!(gram),identity[4].clone(),identity[5].clone()]].concat();
                let was=view.map_get(&before_manifest,"events",&key)?;
                let present=current_facts.contains(&(field.clone(),gram.clone()));
                let now=(current.is_some() && present!=previous_facts.contains(&(field,gram))).then(||json!(present));
                add_change(&mut events,model::encode_key(&key)?,was,now)?;
            }
        }
        view.map_edit(&mut manifest,"events",events)?;
        view.map_edit(&mut manifest,"ordinary",ordinary_changes)?;
        if let Some(cut)=temporal_cut {temporal_index::advance(&mut view,manifest.temporal.as_mut().unwrap(),cut,&temporal_changes)?;}
        for(_,old,new)in bindings.values() {
            if old.as_ref().map(|x|&x.source)!=new.as_ref().map(|x|&x.source) {
                if let Some(value)=old {view.ref_blob(&value.source,false)?;}
            }
        }
        // The predecessor reader selects main-table bytes, not the mutable TEMP
        // overlay; old blocks remain there until explicit late finalization.
        manifest.next_page=stage.next_page;
        stage.manifest=manifest;
        serde_json::to_value(stage.manifest.descriptor()?).map_err(|e|e.to_string())
    }
}

fn array(value: &Value, name: &str) -> Result<Vec<Value>> {
    value.get(name).and_then(Value::as_array).cloned().ok_or_else(||format!("read {name} must be an array"))
}
fn optional_array(value: &Value, name: &str) -> Result<Option<Vec<Value>>> {
    match value.get(name) { None|Some(Value::Null)=>Ok(None),Some(Value::Array(a))=>Ok(Some(a.clone())),_=>Err(format!("read {name} must be an array or null")) }
}
fn read_limit(value: &Value) -> Result<usize> {
    let n=value.get("limit").and_then(Value::as_u64).unwrap_or(100);
    if !(1..=1000).contains(&n){return Err("read limit must be 1..1000".into());}Ok(n as usize)
}
fn int_le(a:&Value,b:&Value)->Result<bool>{Ok(model::encode_key(&[a.clone()])?<=model::encode_key(&[b.clone()])?)}
fn page_result(mut rows:Vec<Value>,limit:usize)->Value {
    let more=rows.len()>limit;rows.truncate(limit);
    let next=if more {rows.last().map(|r|r["key"].clone()).unwrap_or(Value::Null)}else{Value::Null};
    json!({"items":rows,"next_after":next,"has_more":more})
}
fn scoped_key(prefix:&[Value],suffix:&[Value])->Result<Vec<u8>>{model::encode_key(&[prefix,suffix].concat())}
fn binding_from_row(bytes:&[u8])->Result<Binding>{decode(bytes)}
fn query_positions(field:&FieldBlock,query:&str)->Result<Vec<u64>> {
    let chars:Vec<char>=query.chars().collect();let length=field.text.chars().count() as u64;
    if chars.is_empty(){return Err("empty lexical query".into());}
    if chars.len()<3 {
        // These are genuine offsets of the complete short query, not invented
        // offsets substituted into an old positional posting representation.
        let source:Vec<char>=field.text.chars().collect();
        return Ok(source.windows(chars.len()).enumerate().filter(|(_,span)|*span==chars.as_slice()).map(|(i,_)|i as u64).collect());
    }
    let grams:Vec<String>=chars.windows(3).map(|s|s.iter().collect()).collect();
    let Some(first)=field.positions.get(&grams[0])else{return Ok(Vec::new());};
    for gram in &grams {
        if let Some(positions)=field.positions.get(gram) {
            if positions.windows(2).any(|p|p[0]>=p[1])||positions.last().is_some_and(|p|p.checked_add(3).is_none_or(|end|end>length)) {
                return Err("native trigram positions are unordered or outside the folded field".into());
            }
        } else {return Ok(Vec::new());}
    }
    let starts:Vec<u64>=first.iter().copied().filter(|start|grams.iter().enumerate().all(|(offset,gram)|
        start.checked_add(offset as u64).is_some_and(|p|field.positions[gram].binary_search(&p).is_ok()))).collect();
    if !starts.is_empty() && !field.text.contains(query){return Err("native positional result differs from exact substring".into());}
    Ok(starts)
}

#[derive(Clone)]
enum RunBound { First, Point(Vec<Value>), AfterOwner(Value) }
struct PresenceRun { owner:Value, start:Value, end:Option<Value> }

impl View<'_> {
    fn current_intersection(&mut self,root:Option<&pages::Root>,terms:&[Vec<Value>],
        mut lower:Option<Value>,mut strict:bool)->Result<Option<Value>> {
        // Leapfrog authenticated owner membership paths. No head, immutable
        // source, or position block is loaded until every query gram agrees.
        'advance: loop {
            for term in terms {
                self.count("current_gram_membership_seeks",1);
                let prefix=model::encode_key(term)?;
                let bound=match &lower {Some(owner)=>scoped_key(term,&[owner.clone()])?,None=>prefix.clone()};
                let Some((key,value))=pages::seek(self,root,Some(&bound),false,strict)?else{return Ok(None);};
                if !key.starts_with(&prefix){return Ok(None);}
                if crate::strict_json::value(&value)?!=true{return Err("current inverse membership is not present".into());}
                let parts=model::decode_key(&key)?;
                if parts.len()!=term.len()+1||!parts[term.len()].is_string(){return Err("current inverse key shape differs".into());}
                let owner=parts[term.len()].clone();
                let same=lower.as_ref().is_some_and(|old|old==&owner);
                if !same {
                    if let Some(old)=&lower {
                        if model::encode_key(&[owner.clone()])?<=model::encode_key(&[old.clone()])?{
                            return Err("current membership seek failed to advance".into());
                        }
                    }
                    lower=Some(owner);strict=false;continue 'advance;
                }
                if strict{return Err("exclusive current membership seek did not advance".into());}
            }
            return Ok(lower);
        }
    }
    fn retained_run(&mut self,root:Option<&pages::Root>,term:&[Value],lower:&RunBound)->Result<Option<PresenceRun>> {
        self.count("retained_gram_run_seeks",1);
        let prefix=model::encode_key(term)?;
        let bound=match lower {
            RunBound::First=>prefix.clone(),
            RunBound::Point(point)=>scoped_key(term,point)?,
            RunBound::AfterOwner(owner)=>prefix_end(&scoped_key(term,&[owner.clone()])?).ok_or("retained owner fence has no successor")?,
        };
        let mut floor=None;
        if let RunBound::Point(point)=lower {
            if let Some((key,value))=pages::seek(self,root,Some(&bound),true,false)? {
                if key.starts_with(&prefix) {
                    let parts=model::decode_key(&key)?;
                    if parts.len()!=term.len()+2||!parts[term.len()].is_string(){return Err("retained event key shape differs".into());}
                    let present=crate::strict_json::value(&value)?.as_bool().ok_or("retained event value is not bool")?;
                    if parts[term.len()]==point[0]&&present{floor=Some((key,value));}
                }
            }
        }
        let mut next_bound=bound;let mut strict=false;
        loop {
            let row=if floor.is_some(){floor.take()}else{pages::seek(self,root,Some(&next_bound),false,strict)?};
            let Some((key,value))=row else{return Ok(None);};
            if !key.starts_with(&prefix){return Ok(None);}
            let parts=model::decode_key(&key)?;
            if parts.len()!=term.len()+2||!parts[term.len()].is_string(){return Err("retained event key shape differs".into());}
            let present=crate::strict_json::value(&value)?.as_bool().ok_or("retained event value is not bool")?;
            self.count("retained_gram_events_examined",1);
            if !present {next_bound=key;strict=true;continue;}
            let owner=parts[term.len()].clone();let mut start=parts[term.len()+1].clone();
            let following=pages::seek(self,root,Some(&key),false,true)?;
            let end=if let Some((next_key,next_value))=following {
                if next_key.starts_with(&prefix) {
                    let next=model::decode_key(&next_key)?;
                    if next.len()!=term.len()+2||!next[term.len()].is_string(){return Err("retained successor event key shape differs".into());}
                    if next[term.len()]==owner {
                        if crate::strict_json::value(&next_value)?.as_bool()!=Some(false){return Err("retained presence events are not canonical transitions".into());}
                        Some(next[term.len()+1].clone())
                    }else{None}
                }else{None}
            }else{None};
            if let RunBound::Point(point)=lower {
                if point[0]==owner&&int_le(&start,&point[1])?{start=point[1].clone();}
            }
            if end.as_ref().map(|end|int_le(end,&start)).transpose()?.unwrap_or(false){return Err("retained run ended before its seek boundary".into());}
            return Ok(Some(PresenceRun{owner,start,end}));
        }
    }
    fn retained_intersection(&mut self,root:Option<&pages::Root>,terms:&[Vec<Value>],mut lower:RunBound)->Result<Option<PresenceRun>> {
        // Intersect run intervals, not expanded revision lists. Only the shared
        // interval is used to seek actual retained occurrence rows afterward.
        'advance: loop {
            let mut end:Option<Value>=None;
            for term in terms {
                let Some(run)=self.retained_run(root,term,&lower)?else{return Ok(None);};
                let point=vec![run.owner.clone(),run.start.clone()];
                let same=matches!(&lower,RunBound::Point(old) if old==&point);
                if !same {
                    if let RunBound::Point(old)=&lower {
                        if model::encode_key(&point)?<=model::encode_key(old)?{return Err("retained gram intersection failed to advance".into());}
                    }
                    lower=RunBound::Point(point);continue 'advance;
                }
                if let Some(candidate)=run.end {
                    if end.as_ref().map(|old|int_le(&candidate,old)).transpose()?.unwrap_or(true){end=Some(candidate);}
                }
            }
            let RunBound::Point(point)=lower else{return Err("empty retained gram intersection".into());};
            return Ok(Some(PresenceRun{owner:point[0].clone(),start:point[1].clone(),end}));
        }
    }
    fn matched_posting(&mut self,binding:&Binding,key:Vec<Value>,field_name:&str,query:&str,cut:&Value)->Result<Option<Value>> {
        self.count("lexical_candidate_occurrences",1);
        let source=self.source(binding)?;
        if !int_le(&source.metadata["origin_commit"],cut)? {return Ok(None);}
        let field=self.field(&source,field_name)?;
        self.count("candidate_field_utf8_bytes",field.text.len() as u64);
        let positions=query_positions(&field,query)?;
        if positions.is_empty(){return Ok(None);}
        let mut value=source.ordinary_retained.first().ok_or("source has no qualified inventory")?.2.clone();
        value["positions"]=json!(positions);value["field_length"]=json!(field.text.chars().count());
        value["metadata"].as_object_mut().ok_or("source inventory metadata malformed")?.remove("capture_descriptor");
        self.count("lexical_matched_occurrences",1);
        Ok(Some(json!({"key":key,"value":value})))
    }
}
impl State {
    fn read(&mut self,db:Db,descriptor:&Value,request:&Value)->Result<Value> {
        let descriptor=descriptor_value(descriptor)?;
        let (manifest,mut next_page,overlay)=if self.stage.as_ref().is_some_and(|s|s.manifest.descriptor().ok().as_ref()==Some(&descriptor)) {
            let stage=self.stage.as_ref().unwrap();Self::stage_check(db,stage)?;
            (stage.manifest.clone(),stage.next_page,true)
        }else{
            let(manifest,next)=Self::committed(db,&self.profile)?;manifest.check(&descriptor,&self.profile)?;(manifest,next,false)
        };
        let op=request.get("op").and_then(Value::as_str).ok_or("read operation missing")?;
        if op.starts_with("audit_")&&(overlay||self.stage.is_some()) {return Err("complete audit/export requires a committed view without a pending native writer".into());}
        let mut view=View{db,overlay,next_page:&mut next_page,metrics:&mut self.metrics,work:None};
        if op=="temporal_info" {return Ok(temporal_index::info(&manifest));}
        if matches!(op,"audit_temporal_terms"|"audit_temporal_targets"|"audit_temporal_fragments") {
            return temporal_index::audit_export(&mut view,&manifest,request);
        }
        if matches!(op,"inventory_at_cut"|"search_field_at_cut") {
            return temporal_index::read_at_cut(&mut view,&manifest,self.folder.as_ref().unwrap(),request);
        }
        if request.get("historical_current").and_then(Value::as_bool)==Some(true)||op=="seek_at_cut" {
            return Err("historical current reads must select the explicit cut-directed native operation".into());
        }
        if op=="audit_structure" {return view.audit_graph(&manifest,self.folder.as_ref().unwrap());}
        if op=="audit_rows" {
            let role=request.get("role").and_then(Value::as_str).filter(|role|ROLES.contains(role)).ok_or("audit role is outside the closed graph")?;
            let limit=read_limit(request)?;let after=optional_array(request,"after")?;
            let bound=after.as_ref().map(|key|model::encode_key(key)).transpose()?;
            let mut result=Vec::new();let mut bytes=0usize;
            let exhausted=pages::visit_after(&mut view,manifest.roots[role].as_ref(),bound.as_deref(),&mut |key,value|{
                let row=json!({"key":model::decode_key(key)?,"value":crate::strict_json::value(value)?});
                let size=encode(&row)?.len();
                if result.len()>=limit||bytes+size>8*1024*1024 {
                    if result.is_empty(){return Err("one audit row exceeds its bounded export envelope".into());}
                    return Ok(false);
                }
                bytes+=size;result.push(row);Ok(true)
            })?;
            let more=!exhausted;
            let next=if more{result.last().map(|row|row["key"].clone()).unwrap_or(Value::Null)}else{Value::Null};
            return Ok(json!({"items":result,"next_after":next,"has_more":more}));
        }
        if op=="audit_blob" {
            let digest=request.get("digest").and_then(Value::as_str).filter(|value|is_digest(value)).ok_or("audit blob digest is malformed")?;
            let offset=request.get("offset").and_then(Value::as_u64).ok_or("audit blob offset must be a nonnegative integer")?;
            let limit=request.get("limit_bytes").and_then(Value::as_u64).filter(|n|(1..=1_048_576).contains(n)).ok_or("audit blob slice must be 1..1048576 bytes")?;
            // Transport only. The held-view caller must assemble and hash ALL
            // bytes against the authenticated digest before interpretation.
            // Ordinary reads and full graph audit retain whole-body validation.
            let mut q=db.prepare("SELECT length(body),substr(body,?,?),refs FROM rhx_index_blobs JOIN rhx_index_blob_refs USING(digest) WHERE digest=?",
                &[Bind::Int(offset.checked_add(1).ok_or("audit offset overflow")?),Bind::Int(limit),Bind::Text(digest)])?;
            if !q.step()?{return Err("audit blob is absent".into());}
            let total=q.integer(0)?;let bytes=q.blob(1)?;let refs=q.integer(2)?;
            if q.step()?||refs==0||total>MAX_BLOB as u64||offset>total{return Err("audit blob identity/size/reference envelope differs".into());}
            let end=offset.saturating_add(limit).min(total);
            if bytes.len() as u64!=end-offset{return Err("audit blob slice length differs".into());}
            let mut hex=String::with_capacity((end-offset) as usize*2);
            const HEX:&[u8;16]=b"0123456789abcdef";
            for byte in &bytes{hex.push(HEX[(byte>>4)as usize]as char);hex.push(HEX[(byte&15)as usize]as char);}
            return Ok(json!({"digest":digest,"refs":refs,"total_bytes":total,"offset":offset,"body_hex":hex,"slice_authenticated":false,
                "has_more":end<total,"next_offset":if end<total{json!(end)}else{Value::Null}}));
        }
        if matches!(op,"postings"|"posting"|"posting_at_or_before") {
            let directory=array(request,"directory")?;
            validate_directory(&directory,false)?;
            let prefix=model::encode_key(&directory)?;
            let upper=prefix_end(&prefix);
            if op!="postings" {
                let key=array(request,"key")?;let bound=[prefix.clone(),model::encode_search_bound(&key)?].concat();
                let row=if op=="posting" {
                    pages::get(&mut view,manifest.roots["ordinary"].as_ref(),&bound)?.map(|v|(bound,v))
                }else{pages::seek(&mut view,manifest.roots["ordinary"].as_ref(),Some(&bound),true,false)?};
                let item=match row {
                    Some((key,value)) if key.starts_with(&prefix)=>Some(json!({"key":model::decode_key(&key)?[directory.len()..].to_vec(),"value":crate::strict_json::value(&value)?})),
                    _=>None,
                };
                return Ok(json!({"item":item}));
            }
            let limit=read_limit(request)?;let after=optional_array(request,"after")?;
            let reverse=request.get("reverse").and_then(Value::as_bool).unwrap_or(false);
            let mut bound=match after {Some(key)=>[prefix.clone(),model::encode_search_bound(&key)?].concat(),None=>if reverse{upper.clone().ok_or("unbounded reverse prefix")?}else{prefix.clone()}};
            let mut strict=request.get("after").is_some_and(|v|!v.is_null())||reverse;
            let mut result=Vec::new();
            while result.len()<=limit {
                let Some((key,value))=pages::seek(&mut view,manifest.roots["ordinary"].as_ref(),Some(&bound),reverse,strict)?else{break;};
                if !key.starts_with(&prefix){break;}
                result.push(json!({"key":model::decode_key(&key)?[directory.len()..].to_vec(),"value":crate::strict_json::value(&value)?}));
                bound=key;strict=true;
            }
            return Ok(page_result(result,limit));
        }
        if op!="search_field" {return Err("unknown closed native read operation".into());}
        let directory=array(request,"directory_prefix")?;validate_directory(&directory,true)?;
        let query=request.get("query").and_then(Value::as_str).ok_or("lexical query must be text")?;
        let query=self.folder.as_ref().unwrap().fold(query);
        let query_chars:Vec<char>=query.chars().collect();
        if query_chars.is_empty(){return Err("empty lexical query".into());}
        let query_grams:BTreeSet<String>=query_chars.windows(query_chars.len().min(3)).map(|span|span.iter().collect()).collect();
        let cut=request.get("origin_commit_at_most").ok_or("lexical source cut missing")?;
        if !cut.is_number(){return Err("lexical source cut must be a nonnegative integer".into());}
        model::encode_key(&[cut.clone()])?;
        let limit=read_limit(request)?;
        let mut after=optional_array(request,"after")?;
        let kind=&directory[5];
        if let Some(ref key)=after {
            if key.len()!=3||!key[0].is_string()||!key[1].is_string(){return Err("invalid lexical continuation".into());}
            model::encode_key(key)?;
            if model::encode_key(&[key[0].clone()])?>model::encode_key(&[kind.clone()])?{return Ok(page_result(Vec::new(),limit));}
            if key[0]!=*kind{after=None;}
        }
        let field=directory[6].as_str().unwrap();
        let terms:Vec<Vec<Value>>=query_grams.into_iter().map(|gram|
            vec![directory[1].clone(),directory[2].clone(),directory[4].clone(),kind.clone(),json!(field),json!(gram)]).collect();
        let mut result=Vec::new();
        if directory[3]=="current_at_cut" {
            let mut bound=after.as_ref().map(|key|key[1].clone());
            let mut strict=false;
            while result.len()<=limit {
                let Some(identity)=view.current_intersection(manifest.roots["current"].as_ref(),&terms,bound.clone(),strict)?else{break;};
                let owner=vec![directory[1].clone(),directory[2].clone(),directory[4].clone(),kind.clone(),identity.clone()];
                let head=view.map_get(&manifest,"heads",&owner)?.ok_or("current membership has no head")?;
                let posting_key=vec![kind.clone(),owner[4].clone(),head["revision"].clone()];
                let is_after=after.as_ref().map(|a|->Result<bool>{Ok(model::encode_key(&posting_key)?>model::encode_key(a)?)}).transpose()?.unwrap_or(true);
                if is_after {
                    let binding=view.binding(&manifest,&[owner.as_slice(),&[head["revision"].clone()]].concat())?.ok_or("head occurrence missing")?;
                    if !binding.current{return Err("head occurrence is not current".into());}
                    if let Some(row)=view.matched_posting(&binding,posting_key,field,&query,cut)?{result.push(row);}
                }
                bound=Some(identity);strict=true;
            }
        }else{
            // Retained-event intervals are intersected before expanding actual
            // retained occurrences. This is NOT old-cut current-head selection.
            let mut bound=after.as_ref().map(|key|RunBound::Point(vec![key[1].clone(),key[2].clone()])).unwrap_or(RunBound::First);
            while result.len()<=limit {
                let Some(run)=view.retained_intersection(manifest.roots["events"].as_ref(),&terms,bound)?else{break;};
                let owner=vec![directory[1].clone(),directory[2].clone(),directory[4].clone(),kind.clone(),run.owner.clone()];
                let mut occurrence_bound=scoped_key(&owner,&[run.start.clone()])?;
                let mut occurrence_strict=false;
                if let Some(ref key)=after {
                    if key[1]==owner[4] {
                        let after_bound=scoped_key(&owner,&[key[2].clone()])?;
                        if after_bound>=occurrence_bound{occurrence_bound=after_bound;occurrence_strict=true;}
                    }
                }
                loop {
                    view.count("retained_intersection_occurrence_seeks",1);
                    let Some((key,raw))=pages::seek(&mut view,manifest.roots["occurrences"].as_ref(),Some(&occurrence_bound),false,occurrence_strict)?else{break;};
                    let identity=model::decode_key(&key)?;
                    if identity.len()!=6||identity[..5]!=owner[..]{break;}
                    if run.end.as_ref().map(|e|int_le(e,&identity[5])).transpose()?.unwrap_or(false){break;}
                    let binding=binding_from_row(&raw)?;
                    if binding.retained {
                        if let Some(row)=view.matched_posting(&binding,vec![kind.clone(),owner[4].clone(),identity[5].clone()],field,&query,cut)?{result.push(row);}
                        if result.len()>limit{break;}
                    }
                    occurrence_bound=key;occurrence_strict=true;
                }
                bound=match run.end {Some(end)=>RunBound::Point(vec![run.owner,end]),None=>RunBound::AfterOwner(run.owner)};
            }
        }
        Ok(page_result(result,limit))
    }
}
fn validate_directory(parts:&[Value],lexical:bool)->Result<()> {
    if parts.iter().any(|p|!p.is_string()){return Err("directory components must be strings".into());}
    let s:Vec<_>=parts.iter().map(|p|p.as_str().unwrap()).collect();
    let valid=if lexical{s.len()==7&&s[0]=="lexical"&&matches!(s[3],"current_at_cut"|"retained_history")
        &&matches!(s[4],"root"|"delegated")&&matches!(s[6],"id"|"title"|"content"|"relationships")}
        else{match s.first().copied(){Some("owner_inventory")=>s.len()==6&&matches!(s[3],"current_at_cut"|"retained_history")&&matches!(s[4],"root"|"delegated"),
            Some("current_field_presence")=>s.len()==5&&((s[3]=="context"&&s[4]=="known_omissions")||(s[3]=="candidate"&&matches!(s[4],"obligations"|"gaps"|"objections"|"circularity_risks"))),
            Some("capture_epoch_kind")=>s.len()==9&&s[3..6]==["current_at_cut","root","capture"]&&((s[6]=="none"&&s[7].is_empty())||(s[6]=="epoch"&&!s[7].is_empty()))&&matches!(s[8],"assignment"|"output"),_=>false}};
    if !valid||s.get(1).is_none_or(|s|s.is_empty())||s.get(2).is_none_or(|s|s.is_empty()){return Err("directory is outside native closed projection".into());}
    if lexical||s[0]=="owner_inventory" {
        let kinds:&[&str]=if s[4]=="root"{&["mission","strategy","branch","candidate","context","evidence","session","capture","capture-annotation"]}
            else{&["branch","candidate","strategy","context","evidence","capture-annotation","capture","capture-artifact"]};
        if !kinds.contains(&s[5]){return Err("source family is outside native projection variant".into());}
    }
    Ok(())
}
