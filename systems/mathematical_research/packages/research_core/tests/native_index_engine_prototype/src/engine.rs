//! Whole-index experimental data plane, on the caller's SQLite transaction.
//! Stable physical page IDs are only overwritten at explicit late finalization.
use crate::{model, pages, sql::{Bind, Db, Result}};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};

const TAG: &str = "rhx-index-v1";
const PROFILE: &str = "rhx-index-v1:mutable-authenticated-bplus16k:immutable-qualified-source-and-field-blocks:short-presence:trigram-positions:five-roles:python-bound-casefold";
const ROLES: [&str; 5] = ["current", "events", "heads", "occurrences", "ordinary"];
const MAX_BLOB: usize = 64 * 1024 * 1024;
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
}
impl Manifest {
    fn empty(profile: String) -> Self {
        Self { profile, generation: 1, next_page: 1, roots: ROLES.into_iter().map(|s| (s.into(), None)).collect() }
    }
    fn descriptor(&self) -> Result<Descriptor> {
        Ok(Descriptor { contract_version: 1, prototype: TAG.into(), projection_profile_digest: self.profile.clone(),
            generation: self.generation, root_digest: model::digest(&encode(self)?) })
    }
    fn check(&self, descriptor: &Descriptor, profile: &str) -> Result<()> {
        if self.profile != profile || self.roots.keys().map(String::as_str).collect::<BTreeSet<_>>() != ROLES.into_iter().collect()
            || self.descriptor()? != *descriptor { return Err("native descriptor/manifest/profile mismatch".into()); }
        for root in self.roots.values().flatten() { pages::validate_root(root)?; }
        Ok(())
    }
}
fn encode<T: Serialize>(value: &T) -> Result<Vec<u8>> { serde_json::to_vec(value).map_err(|e| e.to_string()) }
fn decode<T: for<'a> Deserialize<'a>>(bytes: &[u8]) -> Result<T> { serde_json::from_slice(bytes).map_err(|e| e.to_string()) }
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
struct Stage { base: Option<Descriptor>, manifest: Manifest, next_page: u64, token: u64, poisoned: bool }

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
            7 if args.is_empty() => Ok(json!({"counters":self.metrics,"staged":self.stage.is_some()})),
            _ if self.folder.is_none() => Err("native index is not configured".into()),
            1 if args.len() == 2 => self.apply(db, &args[0], &args[1]),
            2 if args.len() == 2 => self.read(db, &args[0], &args[1]),
            3 if args.len() == 2 => self.finalize(db, &args[0], &args[1]),
            5 if args.len() == 1 => self.import(db, &args[0]),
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
        db.execute("INSERT INTO temp.rhx_stage_control VALUES(?)", &[Bind::Int(self.next_token)])?;
        self.stage = Some(Stage { base, manifest, next_page, token: self.next_token, poisoned: false });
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
                Self::configure_schema(db)?;
                self.begin_stage(db, None)?;
                Ok(serde_json::to_value(self.stage.as_ref().unwrap().manifest.descriptor()?).map_err(|e| e.to_string())?)
            },
            Some("append") => {
                let delta = json!({"removed_current":[],"removed_retained":[],
                    "added_retained":request.get("retained").ok_or("import retained batch missing")?,
                    "added_current":request.get("current").ok_or("import current batch missing")?,
                    "pending_capture_projection":false});
                let result = self.apply_to_stage(db, &delta);
                if result.is_err() { if let Some(stage) = self.stage.as_mut() { stage.poisoned = true; } }
                result
            },
            _ => Err("unknown closed import action".into()),
        }
    }
    fn finalize(&mut self, db: Db, previous: &Value, successor: &Value) -> Result<Value> {
        let stage = self.stage.as_ref().ok_or("no staged successor")?;
        Self::stage_check(db, stage)?;
        let previous = if previous.is_null() { None } else { Some(descriptor_value(previous)?) };
        let successor = descriptor_value(successor)?;
        if previous != stage.base || successor != stage.manifest.descriptor()? { return Err("late finalization changed its exact predecessor/successor".into()); }
        if let Some(ref base) = stage.base { Self::committed(db, &self.profile)?.0.check(base, &self.profile)?; }
        // SQLite statements below remain inside the science transaction. An error
        // is never success: the adapter must roll back the complete Store save.
        let result = (|| {
            db.execute("DELETE FROM rhx_index_pages WHERE id IN (SELECT id FROM temp.rhx_stage_pages WHERE removed=1)", &[])?;
            db.execute("INSERT OR REPLACE INTO rhx_index_pages SELECT id,body FROM temp.rhx_stage_pages WHERE removed=0", &[])?;
            db.execute("DELETE FROM rhx_index_blobs WHERE digest IN (SELECT digest FROM temp.rhx_stage_blobs WHERE refs=0)", &[])?;
            db.execute("INSERT OR REPLACE INTO rhx_index_blobs SELECT digest,body,refs FROM temp.rhx_stage_blobs WHERE refs>0", &[])?;
            db.execute("INSERT OR REPLACE INTO rhx_index_meta VALUES(1,?,?)", &[Bind::Blob(&encode(&stage.manifest)?), Bind::Int(stage.next_page)])?;
            db.execute("DELETE FROM temp.rhx_stage_pages", &[])?;
            db.execute("DELETE FROM temp.rhx_stage_blobs", &[])?;
            db.execute("DELETE FROM temp.rhx_stage_control", &[])?;
            Ok(serde_json::to_value(&successor).map_err(|e| e.to_string())?)
        })();
        if result.is_ok() { self.stage = None; }
        else if let Some(stage) = self.stage.as_mut() { stage.poisoned = true; }
        result
    }
}

struct View<'a> {
    db: Db, overlay: bool, next_page: &'a mut u64, metrics: &'a mut BTreeMap<String, u64>,
}
impl View<'_> {
    fn count(&mut self, key: &str, n: u64) { *self.metrics.entry(key.into()).or_default() += n; }
    fn blob(&mut self, digest: &str) -> Result<(Vec<u8>, u64)> {
        let mut selected = None;
        if self.overlay {
            let mut q = self.db.prepare("SELECT body,refs FROM temp.rhx_stage_blobs WHERE digest=?", &[Bind::Text(digest)])?;
            if q.step()? { selected = Some((q.blob(0)?, q.integer(1)?)); }
        }
        if selected.is_none() {
            let mut q = self.db.prepare("SELECT body,refs FROM rhx_index_blobs WHERE digest=?", &[Bind::Text(digest)])?;
            if q.step()? { selected = Some((q.blob(0)?, q.integer(1)?)); }
        }
        let (body, refs) = selected.ok_or("referenced native source/field block is absent")?;
        if body.len() > MAX_BLOB || model::digest(&body) != digest { return Err("native source/field block integrity failure".into()); }
        self.count("blob_bytes_authenticated", body.len() as u64);
        Ok((body, refs))
    }
    fn prepare_blob(&mut self, body: &[u8]) -> Result<String> {
        if !self.overlay || body.len() > MAX_BLOB { return Err("native blob write is outside its envelope".into()); }
        let digest = model::digest(body);
        let mut found = None;
        for table in ["temp.rhx_stage_blobs", "rhx_index_blobs"] {
            let mut q = self.db.prepare(&format!("SELECT body,refs FROM {table} WHERE digest=?"), &[Bind::Text(&digest)])?;
            if q.step()? { found = Some((q.blob(0)?, q.integer(1)?)); break; }
        }
        if let Some((previous, _)) = found {
            if previous != body { return Err("native immutable block hash collision".into()); }
        } else {
            self.db.execute("INSERT INTO temp.rhx_stage_blobs VALUES(?,?,0)", &[Bind::Text(&digest), Bind::Blob(body)])?;
            self.count("blob_bytes_prepared", body.len() as u64);
        }
        Ok(digest)
    }
    fn ref_blob(&mut self, digest: &str, add: bool) -> Result<()> {
        let (body, previous) = self.blob(digest)?;
        let next = if add { previous.checked_add(1).ok_or("native blob count overflow")? }
            else { previous.checked_sub(1).ok_or("native blob count underflow")? };
        self.db.execute("INSERT OR REPLACE INTO temp.rhx_stage_blobs VALUES(?,?,?)", &[Bind::Text(digest), Bind::Blob(&body), Bind::Int(next)])?;
        // Only immutable source records own field blocks. Metadata/ordinary
        // index entries do not create a second field ownership graph.
        if (add && previous == 0) || (!add && next == 0) {
            let value = crate::strict_json::value(&body)?;
            if value.get("type").and_then(Value::as_str) == Some("source") {
                let fields = value.get("fields").and_then(Value::as_object).ok_or("source block has no field bindings")?;
                for digest in fields.values() { self.ref_blob(digest.as_str().ok_or("field binding is not a digest")?, add)?; }
            }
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
        self.db.execute("INSERT OR REPLACE INTO temp.rhx_stage_pages VALUES(?,?,0)", &[Bind::Int(id), Bind::Blob(&raw)])?;
        self.count("page_writes_staged",1); self.count("page_bytes_staged",raw.len() as u64); Ok(())
    }
    fn retire(&mut self, id: u64) -> Result<()> {
        if !self.overlay { return Err("read view attempted retirement".into()); }
        self.db.execute("INSERT OR REPLACE INTO temp.rhx_stage_pages VALUES(?,?,1)", &[Bind::Int(id), Bind::Blob(&[])])?;
        self.count("page_retirements_staged",1); Ok(())
    }
}

type Ordinary = (Vec<Value>, Vec<Value>, Value);
#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct FieldBlock { r#type: String, text: String, short_grams: Vec<String>, positions: BTreeMap<String, Vec<u64>> }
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
struct Prepared { digest: String, source: SourceBlock, grams: BTreeSet<(String, String)> }
#[derive(Default)]
struct Action { identity: Vec<Value>, removed: BTreeMap<&'static str, Prepared>, added: BTreeMap<&'static str, Prepared> }

impl View<'_> {
    fn prepare_source(&mut self, group: model::SourceGroup) -> Result<(Vec<Value>, Prepared)> {
        let mut fields = BTreeMap::new();
        for (field, text) in &group.folded {
            let block = FieldBlock { r#type: "field".into(), text: text.clone(),
                short_grams: group.grams.iter().filter(|(name, gram)| name == field && gram.chars().count() < 3)
                    .map(|(_,gram)| gram.clone()).collect(),
                positions: group.positions.iter().filter(|((name,_),_)| name == field)
                    .map(|((_,gram),positions)| (gram.clone(),positions.clone())).collect(),
            };
            fields.insert(field.clone(), self.prepare_blob(&encode(&block)?)?);
        }
        let source = SourceBlock { r#type: "source".into(), metadata: group.source, fields,
            ordinary_retained: group.ordinary_retained, ordinary_current: group.ordinary_current };
        let digest = self.prepare_blob(&encode(&source)?)?;
        let mut identity = group.owner; identity.push(group.revision);
        Ok((identity, Prepared { digest, source, grams: group.grams }))
    }
    fn source(&mut self, binding: &Binding) -> Result<SourceBlock> {
        let (bytes, refs) = self.blob(&binding.source)?;
        if refs == 0 { return Err("occurrence references an inactive native source block".into()); }
        let source = SourceBlock::from_bytes(&bytes)?;
        if source.r#type != "source" || source.fields.len() != 4 { return Err("native source block shape differs".into()); }
        Ok(source)
    }
    fn field(&mut self, source: &SourceBlock, field: &str) -> Result<FieldBlock> {
        let digest = source.fields.get(field).ok_or("source has no selected field")?;
        let (bytes, refs) = self.blob(digest)?;
        if refs == 0 { return Err("source references an inactive field block".into()); }
        let result: FieldBlock = decode(&bytes)?;
        if result.r#type != "field" { return Err("native field block kind differs".into()); }
        Ok(result)
    }
    fn facts(&mut self, binding: Option<&Binding>) -> Result<BTreeSet<(String,String)>> {
        let Some(binding) = binding else { return Ok(BTreeSet::new()); };
        let source = self.source(binding)?;
        let mut result = BTreeSet::new();
        for name in source.fields.keys() {
            let field = self.field(&source, name)?;
            result.extend(field.short_grams.into_iter().chain(field.positions.into_keys()).map(|gram| (name.clone(),gram)));
        }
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
impl State {
    fn apply_to_stage(&mut self, db: Db, delta: &Value) -> Result<Value> {
        let expected_keys: BTreeSet<_> = ["removed_current","removed_retained","added_current","added_retained","pending_capture_projection"].into_iter().collect();
        let object = delta.as_object().ok_or("delta must be an object")?;
        if object.keys().map(String::as_str).collect::<BTreeSet<_>>() != expected_keys
            || object["pending_capture_projection"] != false { return Err("delta shape/pending Capture state is invalid".into()); }
        let stage = self.stage.as_mut().ok_or("no native staged view")?;
        Self::stage_check(db,stage)?;
        let mut manifest = stage.manifest.clone();
        let before_manifest = manifest.clone();
        let folder = self.folder.as_ref().unwrap();
        let mut view = View { db, overlay:true, next_page:&mut stage.next_page, metrics:&mut self.metrics };
        let mut actions: BTreeMap<Vec<u8>,Action> = BTreeMap::new();
        for (name,scope,remove) in [("removed_current","current",true),("removed_retained","retained",true),
            ("added_current","current",false),("added_retained","retained",false)] {
            for source in object[name].as_array().ok_or("delta source collection must be an array")? {
                for group in model::source_groups(source,folder)? {
                    let (identity,prepared) = view.prepare_source(group)?;
                    let key = model::encode_key(&identity)?;
                    let action = actions.entry(key).or_insert_with(|| Action { identity, ..Action::default() });
                    let target = if remove { &mut action.removed } else { &mut action.added };
                    if target.insert(scope,prepared).is_some() { return Err("duplicate source/scope in one native delta".into()); }
                }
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
        let mut owners:BTreeMap<Vec<u8>,Vec<Value>>=BTreeMap::new();
        for action in actions.values() { let owner=action.identity[..5].to_vec();owners.insert(model::encode_key(&owner)?,owner); }
        // Preserve the bounded affected preimages BEFORE stable occurrence IDs
        // are edited. A saved old Root does not turn the successor overlay into
        // an old snapshot. Store's externally visible predecessor still uses
        // the untouched main-table view until late finalization.
        let mut old_heads=BTreeMap::new();
        let mut old_head_facts=BTreeMap::new();
        for(owner_key,owner)in &owners {
            let head=view.map_get(&manifest,"heads",owner)?;
            let binding=head.as_ref().map(|r|view.binding(&manifest,&[owner.as_slice(),&[r["revision"].clone()]].concat())).transpose()?.flatten();
            old_head_facts.insert(owner_key.clone(),view.facts(binding.as_ref())?);
            old_heads.insert(owner_key.clone(),head);
        }
        let mut old_previous_facts=BTreeMap::new();
        let mut potential_targets:BTreeMap<Vec<u8>,Vec<Value>>=actions.iter().map(|(k,a)|(k.clone(),a.identity.clone())).collect();
        for action in actions.values() {
            if let Some((identity,_))=view.retained_neighbor(&manifest,&action.identity,false,true)? {
                potential_targets.insert(model::encode_key(&identity)?,identity);
            }
        }
        for(key,identity)in potential_targets {
            let previous=view.retained_neighbor(&manifest,&identity,true,true)?.map(|(_,b)|b);
            old_previous_facts.insert(key,view.facts(previous.as_ref())?);
        }
        view.map_edit(&mut manifest,"occurrences",occurrence_changes)?;
        let mut head_changes=BTreeMap::new();let mut current_changes=BTreeMap::new();
        for (owner_key,owner) in &owners {
            let old_head=old_heads[owner_key].clone();
            let mut revision=old_head.as_ref().map(|v|v["revision"].clone());
            if let Some(ref r)=revision {
                let key=model::encode_key(&[owner.as_slice(),&[r.clone()]].concat())?;
                if bindings.get(&key).is_some_and(|(_,_,new)|!new.as_ref().is_some_and(|b|b.current)) {revision=None;}
            }
            for(identity,_,new)in bindings.values().filter(|(id,_,_)|id[..5]==owner[..]) {
                if new.as_ref().is_some_and(|b|b.current) {
                    if revision.as_ref().is_some_and(|r|r!=&identity[5]) {return Err("native owner has multiple current revisions".into());}
                    revision=Some(identity[5].clone());
                }
            }
            let new_head=revision.as_ref().map(|r|json!({"revision":r}));
            let new_binding=revision.as_ref().map(|r|view.binding(&manifest,&[owner.as_slice(),&[r.clone()]].concat())).transpose()?.flatten();
            let old_facts=&old_head_facts[owner_key];let new_facts=view.facts(new_binding.as_ref())?;
            for(field,gram)in old_facts.symmetric_difference(&new_facts) {
                let key=[&owner[..4],&[json!(field),json!(gram),owner[4].clone()]].concat();
                add_change(&mut current_changes,model::encode_key(&key)?,old_facts.contains(&(field.clone(),gram.clone())).then(||json!(true)),
                    new_facts.contains(&(field.clone(),gram.clone())).then(||json!(true)))?;
            }
            add_change(&mut head_changes,owner_key.clone(),old_head,new_head)?;
        }
        view.map_edit(&mut manifest,"heads",head_changes)?;
        view.map_edit(&mut manifest,"current",current_changes)?;
        // Retained presence events only change at altered occurrence boundaries
        // and their immediate retained successors, not every retained revision.
        let mut targets:BTreeMap<Vec<u8>,(Vec<Value>,BTreeSet<(String,String)>)>=BTreeMap::new();
        for(identity,old,new)in bindings.values() {
            let old_facts=view.facts(old.as_ref().filter(|b|b.retained))?;
            let new_facts=view.facts(new.as_ref().filter(|b|b.retained))?;
            if old_facts==new_facts && old.as_ref().is_some_and(|b|b.retained)==new.as_ref().is_some_and(|b|b.retained){continue;}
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
            hints.extend(old_previous_facts.get(&model::encode_key(&identity)?).ok_or("unprepared retained boundary preimage")?.clone());
            hints.extend(previous_facts.clone());hints.extend(current_facts.clone());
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
impl View<'_> {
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
        if request.get("historical_current").and_then(Value::as_bool)==Some(true)
            || request.get("op").and_then(Value::as_str)==Some("seek_at_cut") {
            return Err("native first-compile unit has no qualified cut-directed current query; retained filtering is not a substitute".into());
        }
        let op=request.get("op").and_then(Value::as_str).ok_or("read operation missing")?;
        let mut view=View{db,overlay,next_page:&mut next_page,metrics:&mut self.metrics};
        if matches!(op,"postings"|"posting"|"posting_at_or_before") {
            let directory=array(request,"directory")?;
            validate_directory(&directory,false)?;
            let prefix=model::encode_key(&directory)?;
            let upper=prefix_end(&prefix);
            if op!="postings" {
                let key=array(request,"key")?;let bound=scoped_key(&directory,&key)?;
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
            let mut bound=match after {Some(key)=>scoped_key(&directory,&key)?,None=>if reverse{upper.clone().ok_or("unbounded reverse prefix")?}else{prefix.clone()}};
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
        let first_gram:String=query.chars().take(3).collect();
        if first_gram.is_empty(){return Err("empty lexical query".into());}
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
        let term=vec![directory[1].clone(),directory[2].clone(),directory[4].clone(),kind.clone(),json!(field),json!(first_gram)];
        let prefix=model::encode_key(&term)?;
        let mut result=Vec::new();
        if directory[3]=="current_at_cut" {
            let mut bound=if let Some(ref key)=after{scoped_key(&term,&[key[1].clone()])?}else{prefix.clone()};
            let mut strict=false;
            while result.len()<=limit {
                let Some((key,value))=pages::seek(&mut view,manifest.roots["current"].as_ref(),Some(&bound),false,strict)?else{break;};
                if !key.starts_with(&prefix){break;}
                if crate::strict_json::value(&value)?!=true{return Err("current inverse membership is not present".into());}
                let parts=model::decode_key(&key)?;
                if parts.len()!=7{return Err("current inverse key shape differs".into());}
                let owner=vec![parts[0].clone(),parts[1].clone(),parts[2].clone(),parts[3].clone(),parts[6].clone()];
                let head=view.map_get(&manifest,"heads",&owner)?.ok_or("current membership has no head")?;
                let posting_key=vec![kind.clone(),owner[4].clone(),head["revision"].clone()];
                let is_after=after.as_ref().map(|a|->Result<bool>{Ok(model::encode_key(&posting_key)?>model::encode_key(a)?)}).transpose()?.unwrap_or(true);
                if is_after {
                    let binding=view.binding(&manifest,&[owner.as_slice(),&[head["revision"].clone()]].concat())?.ok_or("head occurrence missing")?;
                    if !binding.current{return Err("head occurrence is not current".into());}
                    if let Some(row)=view.matched_posting(&binding,posting_key,field,&query,cut)?{result.push(row);}
                }
                bound=key;strict=true;
            }
        }else{
            // Retained-event runs enumerate genuinely retained matching source
            // revisions. This is NOT used as an old-cut current-head algorithm.
            let mut event_bound=if let Some(ref key)=after {scoped_key(&term,&[key[1].clone(),key[2].clone()])?}else{prefix.clone()};
            let mut first=None;
            if let Some(ref key)=after {
                if let Some((candidate,value))=pages::seek(&mut view,manifest.roots["events"].as_ref(),Some(&event_bound),true,false)? {
                    let decoded=model::decode_key(&candidate)?;
                    if candidate.starts_with(&prefix)&&decoded.len()==8&&decoded[6]==key[1] {first=Some((candidate,value));}
                }
            }
            let mut strict=false;
            while result.len()<=limit {
                let row=if first.is_some(){first.take()}else{pages::seek(&mut view,manifest.roots["events"].as_ref(),Some(&event_bound),false,strict)?};
                let Some((event_key,event_value))=row else{break;};
                if !event_key.starts_with(&prefix){break;}
                let parts=model::decode_key(&event_key)?;
                if parts.len()!=8{return Err("retained event key shape differs".into());}
                let present=crate::strict_json::value(&event_value)?.as_bool().ok_or("retained event value is not bool")?;
                let following=pages::seek(&mut view,manifest.roots["events"].as_ref(),Some(&event_key),false,true)?;
                let end=if let Some((next_key,next_value))=&following {
                    let next=model::decode_key(next_key)?;
                    if next_key.starts_with(&prefix)&&next.len()==8&&next[6]==parts[6] {
                        let next_present=crate::strict_json::value(next_value)?.as_bool().ok_or("retained event value is not bool")?;
                        if next_present==present{return Err("retained presence events are not canonical transitions".into());}
                        Some(next[7].clone())
                    }else{None}
                }else{None};
                if present {
                    let owner=vec![parts[0].clone(),parts[1].clone(),parts[2].clone(),parts[3].clone(),parts[6].clone()];
                    let mut occurrence_bound=scoped_key(&owner,&[parts[7].clone()])?;
                    let mut occurrence_strict=false;
                    if let Some(ref key)=after {
                        if key[1]==owner[4] {
                            let after_bound=scoped_key(&owner,&[key[2].clone()])?;
                            if after_bound>=occurrence_bound{occurrence_bound=after_bound;occurrence_strict=true;}
                        }
                    }
                    loop {
                        let Some((key,raw))=pages::seek(&mut view,manifest.roots["occurrences"].as_ref(),Some(&occurrence_bound),false,occurrence_strict)?else{break;};
                        let identity=model::decode_key(&key)?;
                        if identity.len()!=6||identity[..5]!=owner[..]{break;}
                        if end.as_ref().map(|e|int_le(e,&identity[5])).transpose()?.unwrap_or(false){break;}
                        let binding=binding_from_row(&raw)?;
                        if binding.retained {
                            if let Some(row)=view.matched_posting(&binding,vec![kind.clone(),owner[4].clone(),identity[5].clone()],field,&query,cut)?{result.push(row);}
                            if result.len()>limit{break;}
                        }
                        occurrence_bound=key;occurrence_strict=true;
                    }
                }
                event_bound=event_key;strict=true;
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
