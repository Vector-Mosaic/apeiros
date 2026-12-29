//! Native index data plane, on the caller's SQLite transaction.
//! Stable physical page IDs are only overwritten at explicit late finalization.
use crate::{model, pages, sql::{Bind, Db, Result}};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;
use std::time::Instant;
#[path = "engine_page_cache.rs"]
mod page_cache;
#[path = "engine_page_sql.rs"]
mod page_sql;
#[path = "engine_page_edit_scratch.rs"]
mod page_edit_scratch;
#[path = "engine_temporal.rs"]
mod temporal_index;
#[path = "engine_bulk.rs"]
mod bulk;
#[path = "engine_graph_audit.rs"]
mod graph_audit;
#[path = "engine_rebuild.rs"]
mod rebuild;
#[path = "engine_rebuild_manifest.rs"]
mod rebuild_manifest;
#[path = "engine_seed.rs"]
mod seed;
#[path = "engine_save_content.rs"]
mod save_content;
#[path = "engine_save_refs.rs"]
mod save_refs;
#[path = "engine_save_apply.rs"]
mod save_apply;
#[path = "engine_profile_adoption.rs"]
mod profile_adoption;
use crate::posting_segments;
#[path = "engine_posting_segments.rs"]
mod engine_posting_segments;
#[path = "engine_ordinary_owner_census.rs"]
mod engine_ordinary_owner_census;
#[path = "engine_normal_census.rs"]
mod engine_normal_census;
#[path = "engine_identity_audit.rs"]
mod engine_identity_audit;
#[path = "engine_frozen_owner_set.rs"]
mod engine_frozen_owner_set;
use temporal_index::{TemporalState, TemporalImport, OwnerTransition};

const TAG: &str = "rhx-index-v1";
const LEGACY_FORMAT_ID: &str = "rhx-temporal-compact-v2";
const LEGACY_PROFILE: &str = "rhx-index-v2:mutable-authenticated-bplus16k:RHXMAP02:rhx.mutable-ordered-page.v2:authenticated-compact-temporal40:RHXTMV02:source-v2:field-v2:RHXBLK02:short-presence:trigram-positions:five-roles:python-bound-casefold";
const FORMAT_ID: &str = "rhx-authenticated-posting-segments-v4";
const PREDECESSOR_FORMAT_ID: &str = "rhx-temporal-frontcoded-v3";
const PROFILE: &str = "rhx-index-v4:authenticated-posting-segments-v1:frozen-v3-posting-base:frontcoded-v3-subtrees:source-v2:field-v2:RHXBLK02:short-presence:trigram-positions:five-roles:python-bound-casefold";
const PREDECESSOR_PROFILE: &str = "rhx-index-v3:mutable-authenticated-bplus:leaf-decoded16k:branch-frontcoded16k:expanded1m:RHXMAP02+RHXMAP03:rhx.mutable-ordered-page.v2+v3:authenticated-compact-temporal40:RHXTMV02:source-v2:field-v2:RHXBLK02:short-presence:trigram-positions:five-roles:python-bound-casefold";
const ROLES: [&str; 5] = ["current", "events", "heads", "occurrences", "ordinary"];
const MAX_BLOB: usize = 64 * 1024 * 1024;
const MAX_AUDIT_PAGES: usize = 1_000_000;
const MAX_AUDIT_BLOBS: usize = 1_000_000;
const SCHEMA: &str = include_str!("../../research_core/native_store_schema.json");

// Both released formats included the original schema file's hash in their
// profile identities. Keep that component for the same durable declarations.
// A different main or store declaration gets its own digest. Connection-local
// TEMP layout does not change how existing Store pages are read or written.
fn profile_schema_component(schema: &Value) -> Result<String> {
    const RELEASED_DURABLE_DDL: &str = "68791ffba3edc125132fff34de0947ee6b9f1b9065a52da8e338bda68a20955c";
    const RELEASED_PROFILE_COMPONENT: &str = "dc6b749bf8764687309a6c94b19194af9a9cef35c1439054b2c7934aee91fcff";
    let main = schema["main"].as_array().ok_or("compiled schema main shape")?;
    let store = schema["store"].as_array().ok_or("compiled schema store shape")?;
    let durable = model::digest(&encode(&(main, store))?);
    Ok(if durable == RELEASED_DURABLE_DDL { RELEASED_PROFILE_COMPONENT.into() } else { durable })
}

#[cfg(test)]
#[test]
fn profile_schema_identity_tracks_durable_tables_and_preserves_released_formats() {
    let mut schema = crate::strict_json::value(SCHEMA.as_bytes()).unwrap();
    let original = profile_schema_component(&schema).unwrap();
    assert_eq!(original, "dc6b749bf8764687309a6c94b19194af9a9cef35c1439054b2c7934aee91fcff");
    schema["temp"] = json!(["CREATE TEMP TABLE scratch(value BLOB)"]);
    assert_eq!(profile_schema_component(&schema).unwrap(), original);
    for name in ["main", "store"] {
        let mut changed = schema.clone();
        changed[name].as_array_mut().unwrap().push(json!("CREATE TABLE example(value BLOB)"));
        assert_ne!(profile_schema_component(&changed).unwrap(), original);
    }
}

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
    #[serde(default, skip_serializing_if = "Option::is_none")]
    ordinary_posting_segments: Option<engine_posting_segments::OrdinarySegments>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    profile_adoption: Option<profile_adoption::Binding>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    posting_segment_profile_adoption: Option<profile_adoption::Binding>,
}
impl Manifest {
    fn empty(profile: String) -> Self {
        Self { profile, generation: 1, next_page: 1, roots: ROLES.into_iter().map(|s| (s.into(), None)).collect(), temporal:None, ordinary_posting_segments:None, profile_adoption:None, posting_segment_profile_adoption:None }
    }
    fn descriptor(&self) -> Result<Descriptor> {
        Ok(self.descriptor_for(&encode(self)?))
    }
    fn descriptor_for(&self, encoded: &[u8]) -> Descriptor {
        Descriptor { contract_version: 1, prototype: TAG.into(), projection_profile_digest: self.profile.clone(),
            generation: self.generation, root_digest: model::digest(encoded) }
    }
    fn check(&self, descriptor: &Descriptor, profile: &str) -> Result<()> {
        self.check_encoded(descriptor, profile, &encode(self)?)
    }
    fn check_encoded(&self, descriptor: &Descriptor, profile: &str, encoded: &[u8]) -> Result<()> {
        if self.profile != profile || self.roots.keys().map(String::as_str).collect::<BTreeSet<_>>() != ROLES.into_iter().collect()
            || self.descriptor_for(encoded) != *descriptor { return Err("native descriptor/manifest/profile mismatch".into()); }
        for root in self.roots.values().flatten() { pages::validate_root(root)?; }
        if let Some(temporal)=&self.temporal { temporal.check()?; }
        match (self.ordinary_posting_segments.as_ref(),self.temporal.as_ref().and_then(|t|t.posting_segments.as_ref())){
            (Some(o),Some(t)) if o.current.base_cut()==t.changes.base_cut() && o.events.base_cut()==t.changes.base_cut()
                && o.events.latest_cut()==t.changes.latest_cut() && o.current.latest_cut()==t.changes.latest_cut()=>{},
            (None,None) if self.posting_segment_profile_adoption.is_none()=>{},
            _=>return Err("native posting domains do not share an authenticated horizon".into()),
        }
        if let Some(adoption) = &self.profile_adoption {
            adoption.check_step(profile_adoption::Step::CompactPages)?;
            adoption.check_manifest(self)?;
        }
        if let Some(adoption) = &self.posting_segment_profile_adoption {
            adoption.check_step(profile_adoption::Step::PostingSegments)?;
            adoption.check_manifest(self)?;
        }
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
// Numeric inclusive diagnostics only: these counters are not transaction
// outcomes. Prefixes come from closed native actions/phases, never caller data.
fn record_elapsed(metrics: &mut BTreeMap<String,u64>, prefix: &str, started: Instant, failed: bool) {
    let nanos = u64::try_from(started.elapsed().as_nanos()).unwrap_or(u64::MAX);
    for (suffix, value) in [("wall_ns", nanos), ("calls", 1), ("failures", u64::from(failed))] {
        let counter = metrics.entry(format!("{prefix}_{suffix}")).or_default();
        *counter = counter.saturating_add(value);
    }
}
// One interval per successfully finalized streamed save, before outer COMMIT.
// This includes any intervening activity on the same SQLite connection. Cache
// misses may hit the OS cache. Memory is a gauge and may fall during a save.
fn record_save_cache(
    metrics: &mut BTreeMap<String, u64>,
    before: Option<crate::sql::CacheSnapshot>,
    after: Option<crate::sql::CacheSnapshot>,
) {
    let sample = before.zip(after).and_then(|(start, end)| {
        Some((end.hits.checked_sub(start.hits)?, end.misses.checked_sub(start.misses)?,
              start.used_bytes, end.used_bytes))
    });
    for (name, value) in [
        ("save_sqlite_cache_samples", u64::from(sample.is_some())),
        ("save_sqlite_cache_unavailable", u64::from(sample.is_none())),
    ] {
        let counter = metrics.entry(name.into()).or_default();
        *counter = counter.saturating_add(value);
    }
    if let Some((hits, misses, start, end)) = sample {
        for (name, delta) in [("save_sqlite_cache_hits", hits), ("save_sqlite_cache_misses", misses)] {
            let counter = metrics.entry(name.into()).or_default();
            *counter = counter.saturating_add(delta);
        }
        metrics.entry("save_sqlite_cache_used_start_bytes".into()).or_insert(start);
        metrics.insert("save_sqlite_cache_used_end_bytes".into(), end);
    }
}
fn prefix_end(prefix: &[u8]) -> Option<Vec<u8>> {
    let mut result = prefix.to_vec();
    while let Some(value) = result.pop() { if value != 255 { result.push(value + 1); return Some(result); } }
    None
}

#[derive(Default)]
pub struct State {
    folder: Option<model::Folder>, profile: String, predecessor_profile: String, legacy_profile: String, stage: Option<Stage>, next_token: u64,
    metrics: BTreeMap<String, u64>,
    bulk_driver: Option<crate::bulk_prepare::Driver>,
    bulk_assembly: Option<crate::bulk_packed::Shared>,
    graph_audit_cache: graph_audit::Cache,
    identity_audit: Option<engine_identity_audit::Audit>,
}
// Immutable, validated at stage creation. The descriptor and original row
// travel together; the successor Manifest and allocator change during apply.
struct Predecessor { descriptor: Descriptor, bytes: Vec<u8>, next_page: u64 }
struct Stage { base: Option<Predecessor>, manifest: Manifest, next_page: u64, token: u64, poisoned: bool, temporal_import:Option<TemporalImport>, save_content:Option<save_content::Driver>, profile_adoption_pending:bool,
    save_cache: Option<crate::sql::CacheSnapshot>,
}

impl State {
    fn page_format_for_profile(&self, profile: &str) -> Result<pages::PageFormat> {
        if (profile == self.profile || profile == self.predecessor_profile) && !profile.is_empty() { Ok(pages::PageFormat::CompactV3) }
        else if profile == self.legacy_profile && !profile.is_empty() { Ok(pages::PageFormat::LegacyV2) }
        else { Err("native descriptor profile is outside configured readable formats".into()) }
    }
    fn check_adoption_profiles(&self, manifest: &Manifest) -> Result<()> {
        let temporal = manifest.temporal.as_ref().and_then(|state| state.posting_segments.as_ref());
        let ordinary = manifest.ordinary_posting_segments.is_some();
        if manifest.profile == self.profile {
            let history = temporal.ok_or("native posting profile requires its frozen temporal basis")?;
            if !ordinary {
                return Err("native posting profile requires its frozen ordinary basis".into());
            }
            if let Some(binding) = &manifest.posting_segment_profile_adoption {
                let original_cut = binding.source_cut();
                if history.base_cut != original_cut || original_cut.checked_add(1) != Some(history.changes.base_cut()) {
                    return Err("native posting basis differs from its recorded adoption cut".into());
                }
            } else if manifest.profile_adoption.is_some() || history.base_cut != history.changes.base_cut() {
                return Err("native posting origin is missing its corresponding adoption".into());
            }
        } else if ordinary || temporal.is_some() || manifest.posting_segment_profile_adoption.is_some() {
            return Err("predecessor profile cannot contain segmented postings".into());
        }
        if let Some(binding) = &manifest.profile_adoption {
            binding.check_profiles(&self.predecessor_profile, &self.legacy_profile)?;
        }
        if let Some(binding) = &manifest.posting_segment_profile_adoption {
            binding.check_profiles(&self.profile, &self.predecessor_profile)?;
        }
        Ok(())
    }
    // Construction is version-selected independently from ordinary serving.
    // Persisted callers must supply their recorded software.format_id; fresh
    // callers may omit it to construct the current format. No cursor is ever
    // translated: each owner checks its exact configured profile digest.
    fn construction_format(&self, format: Option<&Value>) -> Result<(&str, pages::PageFormat, &'static str)> {
        match format {
            None => Ok((&self.profile, pages::PageFormat::CompactV3, FORMAT_ID)),
            Some(Value::String(value)) if value == FORMAT_ID =>
                Ok((&self.profile, pages::PageFormat::CompactV3, FORMAT_ID)),
            Some(Value::String(value)) if value == PREDECESSOR_FORMAT_ID =>
                Ok((&self.predecessor_profile, pages::PageFormat::CompactV3, PREDECESSOR_FORMAT_ID)),
            Some(Value::String(value)) if value == LEGACY_FORMAT_ID =>
                Ok((&self.legacy_profile, pages::PageFormat::LegacyV2, LEGACY_FORMAT_ID)),
            _ => Err("native construction format selector is outside the closed supported formats".into()),
        }
    }
    fn construction_request(&self, request: &Value) -> Result<(String, pages::PageFormat, Value)> {
        let mut control = request.as_object().ok_or("native construction request must be an object")?.clone();
        let format = control.remove("format_id");
        let (profile, page_format, format_id) = self.construction_format(format.as_ref())?;
        if format_id == FORMAT_ID && !posting_segments::BULK_READY {
            return Err("native posting-segment bulk construction is unavailable".into());
        }
        Ok((profile.into(), page_format, Value::Object(control)))
    }
    pub fn dispatch(&mut self, db: Db, op: i32, args: &[Value]) -> Result<Value> {
        // Audit residency never carries authority into a writer or control
        // operation. Statistics reads do not discard the object being measured.
        if !matches!(op, 2 | 7) { self.graph_audit_cache.invalidate(); }
        if op != 7 && !(op == 2 && args.get(1).and_then(|a| a.get("op")).and_then(Value::as_str)
            == Some(engine_identity_audit::OP)) {
            self.identity_audit = None;
        }
        let result = (|| match op {
            6 if args.len() == 1 => {
                if self.stage.is_some() || self.folder.is_some() { return Err("configuration is once per fresh connection".into()); }
                let folder = model::Folder::from_config(args[0].clone())?;
                let schema = profile_schema_component(&crate::strict_json::value(SCHEMA.as_bytes())?)?;
                self.profile = model::digest(format!("{PROFILE}\0{}\0{}\0{schema}", folder.version, folder.digest).as_bytes());
                self.predecessor_profile = model::digest(format!("{PREDECESSOR_PROFILE}\0{}\0{}\0{schema}", folder.version, folder.digest).as_bytes());
                self.legacy_profile = model::digest(format!("{LEGACY_PROFILE}\0{}\0{}\0{schema}", folder.version, folder.digest).as_bytes());
                self.folder = Some(folder);
                Ok(json!({"prototype":TAG,"format_id":FORMAT_ID,"projection_profile_digest":self.profile,"configured":true,
                    "legacy_format_id":LEGACY_FORMAT_ID,"legacy_projection_profile_digest":self.legacy_profile,
                    "predecessor_format_id":PREDECESSOR_FORMAT_ID,"predecessor_projection_profile_digest":self.predecessor_profile,
                    "readable_format_ids":[LEGACY_FORMAT_ID,PREDECESSOR_FORMAT_ID,FORMAT_ID],
                    "writable_format_ids":[FORMAT_ID]}))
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
                for (name, value) in [("sqlite_cache_write_pages", db.cache_write_pages()),
                    ("sqlite_cache_spill_pages", db.cache_spill_pages()),
                    ("sqlite_tempbuf_spill_bytes", db.tempbuf_spill_bytes())] {
                    self.metrics.insert(format!("{name}_available"), u64::from(value.is_some()));
                    if let Some(value) = value { self.metrics.insert(name.into(), value); }
                    else { self.metrics.remove(name); }
                }
                self.graph_audit_cache.record_gauges(&mut self.metrics);
                Ok(json!({"counters":self.metrics,"staged":self.stage.is_some()}))
            },
            _ if self.folder.is_none() => Err("native index is not configured".into()),
            1 if args.len() == 2 => self.apply(db, &args[0], &args[1]),
            2 if args.len() == 2 => self.read(db, &args[0], &args[1]),
            3 if args.len() == 2 => self.finalize(db, &args[0], &args[1]),
            5 if args.len() == 1 => self.import(db, &args[0]),
            8 if args.len() == 1 => crate::temporal::guard(&args[0]),
            10 if args.len() == 1 => {
                if self.stage.is_some() { return Err("bulk construction cannot overlap an ordinary staged save".into()); }
                let (profile, page_format, control) = self.construction_request(&args[0])?;
                crate::bulk_assembly::dispatch(db, &profile, page_format, control, self.bulk_assembly.clone())
            },
            11 if args.len() == 1 => self.bulk_control(&args[0]),
            13 if args.len() == 1 => {
                if self.stage.is_some() { return Err("native operation=rebuild_reduce reason=binding_mismatch; ordinary successor pending".into()); }
                let (profile, page_format, control) = self.construction_request(&args[0])?;
                rebuild::dispatch(db, &profile, page_format, &self.folder.as_ref().unwrap().digest, control, self.bulk_assembly.clone())
            },
            15 if args.len() == 1 => {
                if self.stage.is_some() { return Err("native operation=rebuild_manifest reason=binding_mismatch; ordinary successor pending".into()); }
                let (profile, page_format, control) = self.construction_request(&args[0])?;
                rebuild_manifest::dispatch(db, &profile, page_format, profile == self.profile, control, self.bulk_assembly.clone())
            },
            18 if args.len() == 1 => {
                if self.stage.is_some() || self.bulk_driver.is_some() || self.bulk_assembly.is_some() {
                    return Err("native operation=seed_normalize reason=binding_mismatch; another native operation is resident".into());
                }
                let (profile, page_format, control) = self.construction_request(&args[0])?;
                seed::normalize(db, &profile, page_format, control)
            },
            19 if args.len() == 1 => self.adopt_profile(db, &args[0]),
            _ => Err("unknown closed native index operation/arity".into()),
        })();
        if result.is_err() { self.graph_audit_cache.invalidate(); self.identity_audit = None; }
        result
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
    fn committed_manifest(bytes: &[u8], expected: &Descriptor) -> Result<Manifest> {
        if bytes.len() > crate::strict_json::MAX_DOCUMENT_BYTES {
            return Err("JSON document exceeds 64 MiB".into());
        }
        // The Store writes this closed type canonically. Equality with its exact
        // serialization proves the input cannot contain a duplicate decoded key,
        // an alternate number spelling, or an ignored field. Older valid JSON
        // spellings retain the original strict decoding and descriptor rules.
        if let Ok(manifest) = serde_json::from_slice::<Manifest>(bytes) {
            if encode(&manifest)? == bytes {
                manifest.check_encoded(expected, &expected.projection_profile_digest, bytes)?;
                return Ok(manifest);
            }
        }
        let manifest: Manifest = decode(bytes)?;
        manifest.check(expected, &expected.projection_profile_digest)?;
        Ok(manifest)
    }
    fn committed_row(db: Db) -> Result<(Vec<u8>, u64)> {
        let mut q = db.prepare("SELECT manifest,next_page FROM rhx_index_meta WHERE singleton=1", &[])?;
        if !q.step()? { return Err("native index manifest is absent".into()); }
        Ok((q.blob(0)?, q.integer(1)?))
    }
    fn verified_manifest(bytes: &[u8], next: u64, expected: &Descriptor) -> Result<Manifest> {
        let manifest = Self::committed_manifest(bytes, expected)?;
        if next == 0 || next != manifest.next_page { return Err("native page allocator differs from its authenticated manifest".into()); }
        Ok(manifest)
    }
    fn committed(db: Db, expected: &Descriptor) -> Result<(Manifest, u64)> {
        let (bytes, next) = Self::committed_row(db)?;
        Ok((Self::verified_manifest(&bytes, next, expected)?, next))
    }
    fn recheck_predecessor(&self, base: &Predecessor, bytes: &[u8], next: u64) -> Result<()> {
        // A live stage prevents reconfiguration. A fresh, byte-identical
        // SQLite row therefore has precisely the validation result from begin.
        // A different spelling still goes through the complete original checks.
        if next == base.next_page && bytes == base.bytes.as_slice() { return Ok(()); }
        self.check_adoption_profiles(&Self::verified_manifest(bytes, next, &base.descriptor)?)
    }
    fn begin_stage(&mut self, db: Db, base: Option<Descriptor>) -> Result<()> {
        self.begin_stage_for_profile(db, base, None)
    }
    fn begin_stage_for_profile(&mut self, db: Db, base: Option<Descriptor>, adoption: Option<profile_adoption::Step>) -> Result<()> {
        if !db.in_transaction() { return Err("native write requires the Store transaction".into()); }
        if self.stage.is_some() { return Err("native successor already pending; finalize or rollback/abort first".into()); }
        let profile = match adoption {
            Some(profile_adoption::Step::CompactPages) => &self.legacy_profile,
            Some(profile_adoption::Step::PostingSegments) => &self.predecessor_profile,
            None => &self.profile,
        };
        if base.as_ref().is_some_and(|value| value.projection_profile_digest != *profile) {
            return Err("native write profile differs; legacy stores require explicit profile adoption".into());
        }
        Self::configure_scratch(db)?;
        let mut check = db.prepare("SELECT token FROM temp.rhx_stage_control LIMIT 1", &[])?;
        if check.step()? { return Err("unreconciled native stage requires outer rollback".into()); }
        drop(check);
        let (base, manifest, next_page) = if let Some(descriptor) = base {
            let (bytes, next_page) = Self::committed_row(db)?;
            let mut manifest = Self::verified_manifest(&bytes, next_page, &descriptor)?;
            self.check_adoption_profiles(&manifest)?;
            manifest.generation = manifest.generation.checked_add(1).ok_or("native generation overflow")?;
            (Some(Predecessor { descriptor, bytes, next_page }), manifest, next_page)
        } else { (None, Manifest::empty(self.profile.clone()), 1) };
        self.next_token = self.next_token.checked_add(1).ok_or("native stage token overflow")?;
        db.execute("DELETE FROM temp.rhx_stage_pages", &[])?;
        db.execute("DELETE FROM temp.rhx_stage_blobs", &[])?;
        db.execute("DELETE FROM temp.rhx_stage_blob_refs", &[])?;
        db.execute("DELETE FROM temp.rhx_temporal_events", &[])?;
        db.execute("DELETE FROM temp.rhx_temporal_scratch", &[])?;
        if db.prepare("SELECT 1 FROM temp.rhx_save_scratch LIMIT 1", &[])?.step()? {
            return Err("native operation=apply_delta reason=invalid_cursor; unreconciled save scratch requires outer rollback".into());
        }
        db.execute_exact("INSERT INTO temp.rhx_stage_control VALUES(?)", &[Bind::Int(self.next_token)],1)?;
        self.stage = Some(Stage { base, manifest, next_page, token: self.next_token, poisoned: false, temporal_import:None, save_content:None, profile_adoption_pending:adoption.is_some(), save_cache:None });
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
        if self.stage.as_ref().is_some_and(|stage|stage.profile_adoption_pending) {
            return Err("native profile adoption permits only exact read, finalize or abort".into());
        }
        if self.stage.as_ref().is_some_and(|stage|stage.save_content.is_some()) {
            return Err("native operation=import reason=binding_mismatch; streamed ordinary save is already staged".into());
        }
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
            Some("initialize_empty_project") => self.initialize_empty_project(db, request),
            Some("temporal_events") => self.import_temporal_events(db,request),
            Some("temporal_finish") => self.finish_temporal_import(db),
            _ => Err("unknown closed import action".into()),
        }
    }
    fn finalize(&mut self, db: Db, previous: &Value, successor: &Value) -> Result<Value> {
        let started = Instant::now();
        let result = self.finalize_inner(db, previous, successor);
        record_elapsed(&mut self.metrics, "save_finalize", started, result.is_err());
        result
    }
    fn finalize_inner(&mut self, db: Db, previous: &Value, successor: &Value) -> Result<Value> {
        let stage = self.stage.as_ref().ok_or("no staged successor")?;
        Self::stage_check(db, stage)?;
        if stage.save_content.as_ref().is_some_and(|driver|!driver.done()) {
            return Err("native operation=finalize reason=invalid_cursor; streamed ordinary save is incomplete".into());
        }
        if db.prepare("SELECT 1 FROM temp.rhx_save_scratch LIMIT 1", &[])?.step()? {
            return Err("native operation=finalize reason=invalid_cursor; bounded save cleanup is incomplete".into());
        }
        if stage.temporal_import.is_some() {return Err("temporal conversion has not completed its explicit history".into());}
        let previous = if previous.is_null() { None } else { Some(descriptor_value(previous)?) };
        let successor = descriptor_value(successor)?;
        if previous.as_ref() != stage.base.as_ref().map(|base| &base.descriptor) {
            return Err("late finalization changed its exact predecessor/successor".into());
        }
        let encoded = encode(&stage.manifest)?;
        if successor != stage.manifest.descriptor_for(&encoded) { return Err("late finalization changed its exact predecessor/successor".into()); }
        if let Some(ref base) = stage.base {
            self.page_format_for_profile(&base.descriptor.projection_profile_digest)?;
            let (bytes, next) = Self::committed_row(db)?;
            self.recheck_predecessor(base, &bytes, next)?;
        }
        self.check_adoption_profiles(&stage.manifest)?;
        // SQLite statements below remain inside the science transaction. An error
        // is never success: the adapter must roll back the complete Store save.
        let new_body_bytes=db.count("SELECT coalesce(sum(length(body)),0) FROM temp.rhx_stage_blobs JOIN temp.rhx_stage_blob_refs USING(digest) WHERE refs>0")?;
        let result = (|| {
            let removed_pages=db.count("SELECT count(*) FROM rhx_index_pages JOIN temp.rhx_stage_pages USING(id) WHERE removed=1")?;
            // The existing exact-row-count pass also sums final body lengths.
            // A staging ID is unique: replacement puts are counted once here,
            // unlike attempted View::put work. No second scan or body copy.
            let (saved_pages, saved_page_bytes) = {
                let mut query = db.prepare("SELECT count(*),coalesce(sum(length(body)),0) FROM temp.rhx_stage_pages WHERE removed=0", &[])?;
                if !query.step()? { return Err("native final page summary returned no row".into()); }
                let counts = (query.integer(0)?, query.integer(1)?);
                if query.step()? { return Err("native final page summary returned multiple rows".into()); }
                counts
            };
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
            db.execute_exact("INSERT OR REPLACE INTO rhx_index_meta VALUES(1,?,?)", &[Bind::Blob(&encoded), Bind::Int(stage.next_page)],1)?;
            db.execute("DELETE FROM temp.rhx_stage_pages", &[])?;
            db.execute("DELETE FROM temp.rhx_stage_blobs", &[])?;
            db.execute("DELETE FROM temp.rhx_stage_blob_refs", &[])?;
            db.execute("DELETE FROM temp.rhx_temporal_events", &[])?;
            db.execute("DELETE FROM temp.rhx_temporal_scratch", &[])?;
            db.execute_exact("DELETE FROM temp.rhx_stage_control", &[],1)?;
            Ok((serde_json::to_value(&successor).map_err(|e| e.to_string())?, saved_pages, saved_page_bytes))
        })();
        match result {
            Ok((value, saved_pages, saved_page_bytes)) => {
                *self.metrics.entry("blob_body_bytes_flushed".into()).or_default()+=new_body_bytes;
                // Successful native finalization still precedes outer COMMIT.
                // These are unique staged rows/body bytes, not disk traffic.
                *self.metrics.entry("page_rows_flushed".into()).or_default()+=saved_pages;
                *self.metrics.entry("page_body_bytes_flushed".into()).or_default()+=saved_page_bytes;
                if stage.save_content.is_some() {
                    record_save_cache(&mut self.metrics, stage.save_cache, db.cache_snapshot());
                }
                self.stage = None;
                Ok(value)
            },
            Err(error) => {
                if let Some(stage) = self.stage.as_mut() { stage.poisoned = true; }
                Err(error)
            },
        }
    }

    fn save_content(&mut self, db: Db, previous: &Value, control: &Value, chunk: &[u8]) -> Result<Value> {
        if self.stage.as_ref().is_some_and(|stage|stage.profile_adoption_pending) {
            return Err("native profile adoption permits only exact read, finalize or abort".into());
        }
        let action = match control.get("action").and_then(Value::as_str) {
            Some("begin") => "save_content_begin",
            Some("source_begin") => "save_content_source_begin",
            Some("field_begin") => "save_content_field_begin",
            Some("field_chunk") => "save_content_field_chunk",
            Some("field_step") => "save_content_field_step",
            Some("source_finish") => "save_content_source_finish",
            Some("scope_action") => "save_content_scope_action",
            Some("finish") => "save_content_finish",
            Some("apply_step") => "save_content_apply_step",
            _ => "save_content_invalid",
        };
        let started = Instant::now();
        let result = (|| {
            if self.folder.is_none() { return Err("native operation=save_content reason=binding_mismatch; native index is not configured".into()); }
            let expected = descriptor_value(previous)?;
            let begin = control.get("action").and_then(Value::as_str) == Some("begin");
            if begin {
                let cache = db.cache_snapshot();
                self.begin_stage(db, Some(expected.clone()))?;
                self.stage.as_mut().ok_or("native streamed save stage missing")?.save_cache = cache;
            }
            let stage = self.stage.as_mut().ok_or("native operation=save_content reason=invalid_cursor; no staged successor")?;
            Self::stage_check(db, stage)?;
            if stage.base.as_ref().map(|base| &base.descriptor) != Some(&expected) || stage.temporal_import.is_some() {
                return Err("native operation=save_content reason=binding_mismatch; predecessor or stage kind differs".into());
            }
            let mut view = View { db, overlay:true, next_page:&mut stage.next_page,
                inventory: None,
                page_format:pages::PageFormat::CompactV3,
                metrics:&mut self.metrics, work:None, pages:page_cache::Cache::default(), read_pages:None, read_content:None,
                page_sql:page_sql::Pool::new(db, true),
                write_pages:Some(pages::WriteCache::default()),
                temporal_scratch:temporal_index::scratch::Pool::default() };
            let folder = self.folder.as_ref().unwrap();
            let mut response = if begin {
                let (driver, response) = save_content::Driver::begin(&mut view, folder, control, chunk)?;
                stage.save_content = Some(driver);
                response
            } else {
                stage.save_content.as_mut().ok_or("native operation=save_content reason=binding_mismatch; stage has another owner")?
                    .control(&mut view, &mut stage.manifest, folder, control, chunk)?
            };
            drop(view);
            if stage.save_content.as_ref().is_some_and(save_content::Driver::done) {
                stage.manifest.next_page = stage.next_page;
                response.as_object_mut().ok_or("native operation=save_content reason=internal_error; response shape differs")?
                    .insert("descriptor".into(), serde_json::to_value(stage.manifest.descriptor()?).map_err(|_| "native descriptor encoding failed")?);
            }
            Ok(response)
        })();
        record_elapsed(&mut self.metrics, action, started, result.is_err());
        if result.is_err() { if let Some(stage) = self.stage.as_mut() { stage.poisoned = true; } }
        result
    }
}

struct View<'a> {
    db: Db, overlay: bool, next_page: &'a mut u64, metrics: &'a mut BTreeMap<String, u64>,
    // Set by the authenticated Manifest profile, never inferred from a page's
    // magic. CompactV3 may contain untouched v2 pages after explicit adoption.
    page_format:pages::PageFormat,
    work:Option<ApplyWork>,
    // Fixed to this callback's SQLite snapshot/overlay. Page consumers retain
    // their own authentication; writes/retirements update residency below.
    pages:page_cache::Cache,
    // Closed SQL templates only: no bound row/cursor or authority survives a use.
    // This pool is constructed with this View's exact connection/overlay mode.
    page_sql:page_sql::Pool,
    // Present only for ONE immutable ordinary read, never writes or audit proof.
    read_pages:Option<pages::ReadCache>,
    // Verified immutable content for this read callback only, never writes/audits.
    read_content:Option<content::ReadCache>,
    // Present only for this mutable save/apply callback. Full Root authority
    // matches on every hit; raw put/retire invalidate before changing the view.
    write_pages:Option<pages::WriteCache>,
    // One decoded release asset. Each use independently authenticates
    // the selected file and binds it to the current manifest.
    inventory: Option<Box<engine_frozen_owner_set::Decoded>>,
    // Fixed closed TEMP templates. No statement or cursor survives the callback.
    temporal_scratch:temporal_index::scratch::Pool,
}
impl Drop for View<'_> {
    fn drop(&mut self) {
        for (name, value) in self.page_sql.finish() {
            *self.metrics.entry(name.into()).or_default() += value;
        }
        if let Some(cache) = &self.read_pages {
            let (hits, misses, evictions) = cache.metrics();
            for (name, value) in [("ordinary_read_page_cache_hits", hits),
                ("ordinary_read_page_cache_misses", misses),
                ("ordinary_read_page_cache_evictions", evictions)] {
                *self.metrics.entry(name.into()).or_default() += value;
            }
        }
        if let Some(cache) = &self.read_content {
            let (hits, misses, evictions, peak_bytes) = cache.metrics();
            for (name, value) in [("ordinary_read_content_cache_hits", hits),
                ("ordinary_read_content_cache_misses", misses),
                ("ordinary_read_content_cache_evictions", evictions)] {
                *self.metrics.entry(name.into()).or_default() += value;
            }
            let peak = self.metrics.entry("ordinary_read_content_cache_peak_bytes".into()).or_default();
            *peak = (*peak).max(peak_bytes);
        }
        if let Some(cache) = &self.write_pages {
            for (name, value) in cache.metrics() {
                let total = self.metrics.entry(name.into()).or_default();
                if matches!(name, "ordinary_write_page_cache_peak_bytes"
                    | "ordinary_write_page_cache_peak_entries"
                    | "ordinary_write_page_cache_limit_bytes"
                    | "ordinary_write_page_cache_limit_entries") { *total = (*total).max(value); }
                else { *total += value; }
            }
        }
    }
}
#[path = "engine_content.rs"]
mod content;
type Facts=crate::native_save_scratch::Facts;
type ChangeMap=crate::native_save_scratch::ChangeMap;
#[derive(Default)]
struct ApplyWork {
    // Immutable facts only, owned by ONE native call. Mutable pages, bindings,
    // reference counts and predecessor/successor roots are never memoized here.
    fields:BTreeMap<String,Arc<FieldBlock>>,
    prepared_fields:BTreeMap<usize,(Arc<model::FieldFacts>,String)>,
    sources:BTreeMap<String,Arc<SourceBlock>>,
    facts:BTreeMap<Vec<(String,String)>,Arc<Facts>>,
}
impl View<'_> {
    fn count(&mut self, key: &str, n: u64) {
        if let Some(value) = self.metrics.get_mut(key) { *value += n; }
        else { self.metrics.insert(key.into(), n); }
    }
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
        self.blob_limited(digest,MAX_BLOB)
    }
    fn blob_limited(&mut self, digest: &str, limit: usize) -> Result<(Vec<u8>, u64)> {
        let (body, refs) = self.blob_body_limited(digest, limit)?;
        if model::digest(&body) != digest { return Err("native source/field block integrity failure".into()); }
        self.count("blob_bytes_authenticated", body.len() as u64);
        Ok((body, refs))
    }
    // Only the caller's immediate verifier may consume these bounded raw bytes.
    // Source/field manifests retain blob_limited; content trees authenticate and
    // decode together through native_blocks::verified_tree_block.
    fn blob_body_limited(&mut self, digest: &str, limit: usize) -> Result<(Vec<u8>, u64)> {
        if limit>MAX_BLOB{return Err("native blob read limit exceeds physical envelope".into());}
        let mut selected = None;
        if self.overlay {
            let mut q = self.db.prepare("SELECT length(body),body FROM temp.rhx_stage_blobs WHERE digest=?", &[Bind::Text(digest)])?;
            if q.step()? { if q.integer(0)?>limit as u64{return Err("native blob exceeds read envelope".into());} selected = Some(q.blob(1)?); }
        }
        if selected.is_none() {
            let mut q = self.db.prepare("SELECT length(body),body FROM rhx_index_blobs WHERE digest=?", &[Bind::Text(digest)])?;
            if q.step()? { if q.integer(0)?>limit as u64{return Err("native blob exceeds read envelope".into());} selected = Some(q.blob(1)?); }
        }
        let body = selected.ok_or("referenced native source/field block is absent")?;
        let refs=self.blob_refs(digest)?.ok_or("referenced native source/field count is absent")?;
        if body.len() > limit { return Err("native source/field block integrity failure".into()); }
        Ok((body, refs))
    }
    fn prepare_blob(&mut self, body: &[u8]) -> Result<String> {
        if !self.overlay || body.len() > MAX_BLOB { return Err("native blob write is outside its envelope".into()); }
        let digest = model::digest(body);
        let mut found = None;
        for table in ["temp.rhx_stage_blobs", "rhx_index_blobs"] {
            let mut q = self.db.prepare(&format!("SELECT length(body),body FROM {table} WHERE digest=?"), &[Bind::Text(&digest)])?;
            if q.step()? { if q.integer(0)?!=body.len() as u64{return Err("native immutable block hash collision".into());} found = Some(q.blob(1)?); break; }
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
        // Legacy small-request entrypoint drains the SAME bounded frontier used
        // by the framed ordinary-save driver. No recursive graph stack or second
        // reference-count implementation; the enclosing transaction stays owner.
        let mut frontier=save_refs::ReferenceFrontier::new(self,b"legacy.apply.refs")?;
        frontier.enqueue(self,digest,add)?;
        while !frontier.step(self,64)? {}
        Ok(())
    }
    fn map_get(&mut self, manifest: &Manifest, role: &str, key: &[Value]) -> Result<Option<Value>> {
        engine_posting_segments::get(self, manifest, role, &model::encode_key(key)?)?.map(|b| crate::strict_json::value(&b)).transpose()
    }
    fn map_edit(&mut self, manifest: &mut Manifest, role: &str, changes: BTreeMap<Vec<u8>, (Option<Value>, Option<Value>)>) -> Result<()> {
        let changes: Vec<_> = changes.into_iter().filter(|(_, (a,b))| a != b).map(|(key,(a,b))| {
            Ok(pages::Change { key, expected: a.as_ref().map(encode).transpose()?, new: b.as_ref().map(encode).transpose()? })
        }).collect::<Result<_>>()?;
        let root = pages::edit(self, manifest.roots[role].as_ref(), &changes)?;
        manifest.roots.insert(role.into(), root);
        Ok(())
    }
    // The immutable ordered plan owns all changes for this role. Draft
    // topology spills separately; no partial Root is visible to a later
    // phase before exact preimages, balance and bottom-up sealing succeed.
    fn map_edit_stream<F>(&mut self, manifest: &mut Manifest, role: &str, next: F) -> Result<()>
    where F: FnMut(&mut Self) -> Result<Option<pages::Change>> {
        let mut scratch = page_edit_scratch::Scratch::new(self.db);
        let root = pages::edit_stream(self, &mut scratch, manifest.roots[role].as_ref(), next)?;
        manifest.roots.insert(role.into(),root);
        Ok(())
    }
    fn map_edit_spilled(&mut self, manifest: &mut Manifest, role: &str, changes: &ChangeMap, cut: Option<u64>) -> Result<()> {
        if engine_posting_segments::apply_changes(self, manifest, role, cut, changes)? { return Ok(()); }
        let mut rows = changes.cursor()?;
        self.map_edit_stream(manifest, role, |_| {
            rows.next().transpose()?.map(|row| Ok(pages::Change {
                key: row.key,
                expected: row.expected.as_ref().map(encode).transpose()?,
                new: row.new.as_ref().map(encode).transpose()?,
            })).transpose()
        })
    }
    fn map_assign_spilled(&mut self, manifest: &mut Manifest, role: &str,
        assignments: &crate::native_save_scratch::AssignmentMap, cut: Option<u64>) -> Result<()> {
        if engine_posting_segments::apply_assignments(self, manifest, role, cut, assignments)? { return Ok(()); }
        let mut rows = assignments.cursor()?;
        let mut scratch = page_edit_scratch::Scratch::new(self.db);
        let root = pages::edit_observed_stream(self, &mut scratch,
            manifest.roots[role].as_ref(), |_| {
                rows.next().transpose()?.map(|row| Ok(pages::Assignment {
                    key: row.key, new: row.new.as_ref().map(encode).transpose()?,
                })).transpose()
            }, |raw| encode(&crate::strict_json::value(raw)?))?;
        manifest.roots.insert(role.into(), root);
        Ok(())
    }
}
impl pages::PageIo for View<'_> {
    fn page_format(&self) -> pages::PageFormat { self.page_format }
    fn read_cache(&mut self) -> Option<&mut pages::ReadCache> { self.read_pages.as_mut() }
    fn write_cache(&mut self) -> Option<&mut pages::WriteCache> { self.write_pages.as_mut() }
    fn get_ordered(&mut self, id: u64) -> Result<Vec<u8>> {
        // The walker already checked decoded residency. An interior miss
        // cannot serve a later key in this walk. Read through to the current
        // overlay without copying the body into the callback's raw cache.
        if let Some(body) = self.pages.resident(id) {
            self.count("page_read_requests", 1);
            self.count("page_callback_cache_hits", 1);
            self.count("page_callback_cache_bytes_reused", body.len() as u64);
            return Ok(body);
        }
        let result = self.page_sql.get_ordered(id);
        if result.is_err() {
            self.pages = page_cache::Cache::default();
            if let Some(cache) = self.write_pages.as_mut() { cache.clear(); }
        }
        result
    }
    fn end_ordered_reads(&mut self) {
        let reads = self.page_sql.end_ordered_reads();
        if reads.requests != 0 {
            // Publish before the caller samples the role's work, including
            // partial walks that failed during SQL or authentication.
            self.count("page_read_requests", reads.requests);
            self.count("page_loads", reads.loads);
            self.count("page_bytes_loaded", reads.bytes);
            self.count("ordinary_write_ordered_page_reads", reads.requests);
            self.count("ordinary_write_ordered_overlay_gap_hits", reads.gap_hits);
        }
    }
    fn get(&mut self, id: u64) -> Result<Vec<u8>> {
        self.count("page_read_requests",1);
        let page_sql = &mut self.page_sql;
        let result = self.pages.read(id, || page_sql.get(id));
        let (body, cached) = match result {
            Ok(found) => found,
            Err(error) => {
                if let Some(cache) = self.write_pages.as_mut() { cache.clear(); }
                return Err(error);
            }
        };
        if cached {
            self.count("page_callback_cache_hits",1);
            self.count("page_callback_cache_bytes_reused",body.len() as u64);
        } else {
            self.count("page_loads",1); self.count("page_bytes_loaded",body.len() as u64);
        }
        Ok(body)
    }
    fn allocate(&mut self) -> Result<u64> {
        if let Some(cache) = self.read_pages.as_mut() { cache.clear(); return Err("held read attempted allocation".into()); }
        if !self.overlay { return Err("read view attempted allocation".into()); }
        let result = *self.next_page;
        let Some(next) = result.checked_add(1).filter(|n| *n <= i64::MAX as u64) else {
            if let Some(cache) = self.write_pages.as_mut() { cache.clear(); }
            return Err("physical page allocator exhausted".into());
        };
        *self.next_page = next;
        Ok(result)
    }
    fn put(&mut self, id: u64, raw: Vec<u8>) -> Result<()> {
        if let Some(cache) = self.write_pages.as_mut() { cache.invalidate(id); }
        if let Some(cache) = self.read_pages.as_mut() { cache.clear(); return Err("held read attempted page write".into()); }
        if !self.overlay { return Err("read view attempted page write".into()); }
        let page_sql = &mut self.page_sql;
        if let Err(error) = self.pages.write(id, &raw, || page_sql.put(id, &raw)) {
            if let Some(cache) = self.write_pages.as_mut() { cache.clear(); }
            return Err(error);
        }
        self.count("page_writes_staged",1); self.count("page_bytes_staged",raw.len() as u64); Ok(())
    }
    fn retire(&mut self, id: u64) -> Result<()> {
        if let Some(cache) = self.write_pages.as_mut() { cache.invalidate(id); }
        if let Some(cache) = self.read_pages.as_mut() { cache.clear(); return Err("held read attempted retirement".into()); }
        if !self.overlay { return Err("read view attempted retirement".into()); }
        let page_sql = &mut self.page_sql;
        if let Err(error) = self.pages.retire(id, || page_sql.retire(id)) {
            if let Some(cache) = self.write_pages.as_mut() { cache.clear(); }
            return Err(error);
        }
        self.count("page_retirements_staged",1); Ok(())
    }
}

type Ordinary = (Vec<Value>, Vec<Value>, Value);
type FieldBlock=crate::native_blocks::FieldManifest;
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
        if kind!="source-v2"{return Err("source block profile differs".into());}
        let field_object=object["fields"].as_object().ok_or("source field bindings malformed")?;
        if field_object.keys().map(String::as_str).collect::<BTreeSet<_>>() != ["id","title","content","relationships"].into_iter().collect(){return Err("source field selector set differs".into());}
        let fields=object["fields"].as_object().ok_or("source field bindings malformed")?.iter()
            .map(|(k,v)|Ok((k.clone(),v.as_str().filter(|s|is_digest(s)).ok_or("source field digest malformed")?.to_owned()))).collect::<Result<_>>()?;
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
// One occurrence in the held read. Keep the continuation digest paired with
// the exact authenticated source, without adding any cross-occurrence cache.
struct BoundSource { binding: Binding, source: Arc<SourceBlock> }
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
                let field=Arc::new(content::prepare_field(self,block)?);
                let digest=self.prepare_blob(&encode(field.as_ref())?)?;
                if let Some(work)=self.work.as_mut(){work.fields.insert(digest.clone(),field);work.prepared_fields.insert(pointer,(block.clone(),digest.clone()));}
                self.count("prepared_field_graph_nodes",1);digest
            };
            fields.insert(field.clone(),digest);
        }
        let source = Arc::new(content::physical_source(self,SourceBlock { r#type: "source-v2".into(), metadata: group.source, fields,
            ordinary_retained: group.ordinary_retained, ordinary_current: group.ordinary_current })?);
        let digest = self.prepare_blob(&encode(source.as_ref())?)?;
        if let Some(work)=self.work.as_mut(){work.sources.insert(digest.clone(),source.clone());}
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
        if source.r#type != "source-v2" || source.fields.len() != 4 { return Err("native source block shape differs".into()); }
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
        result.check()?;
        if let Some(work)=self.work.as_mut(){work.fields.insert(digest.clone(),result.clone());}
        Ok(result)
    }
    fn facts(&mut self, binding: Option<&Binding>) -> Result<Arc<Facts>> {
        let Some(binding) = binding else { return Ok(Arc::new(Facts::create(self.db,b"save.facts.empty".to_vec())?)); };
        let source = self.source(binding)?;
        let signature=source.fields.iter().map(|(field,digest)|(field.clone(),digest.clone())).collect::<Vec<_>>();
        if let Some(facts)=self.work.as_ref().and_then(|work|work.facts.get(&signature)).cloned(){
            for digest in source.fields.values(){if self.blob_refs(digest)?.is_none_or(|refs|refs==0){return Err("source references an inactive field block".into());}}
            self.count("immutable_fact_graph_reuses",1);return Ok(facts);
        }
        let namespace=format!("save.facts.{}",model::digest(&encode(&signature)?)).into_bytes();
        let result = Facts::create(self.db,namespace)?;
        for name in source.fields.keys() {
            let field = self.field(&source, name)?;
            let mut after=None;
            let mut previous_gram=None;
            loop {
                let rows=crate::native_blocks::range(self,field.grams.as_ref(),after.as_deref(),after.is_some(),4096,crate::native_blocks::BLOCK_BYTES)?;
                if rows.is_empty(){break;}
                for row in rows {
                    let(gram,_)=crate::native_blocks::decode_gram(&row.key)?;
                    if previous_gram.as_ref()!=Some(&gram){result.insert((name.clone(),gram.clone()))?;}
                    // Membership needs one fact per gram, not one SQL insertion
                    // per occurrence. Skip the remaining positions of the final
                    // gram when advancing the next authenticated tree range.
                    after=Some(crate::native_blocks::gram_key(&gram,u64::MAX)?);
                    previous_gram=Some(gram);
                }
            }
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
impl View<'_> {
    fn audit_graph(&mut self,manifest:&Manifest,folder:&model::Folder)->Result<Value> {
        let mut visited=BTreeSet::new();let mut roles=serde_json::Map::new();
        let mut source_refs:BTreeMap<String,(u64,Vec<Value>)>=BTreeMap::new();
        let mut current_owners:BTreeMap<Vec<u8>,Value>=BTreeMap::new();
        let mut heads:BTreeMap<Vec<u8>,Value>=BTreeMap::new();
        for role in ROLES {
            let before=visited.len();let mut event_prefix:Option<Vec<Value>>=None;let mut event_present=false;
            let mut inspect=|key:&[u8],raw:&[u8]| -> Result<()> {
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
            };
            let rows=if manifest.ordinary_posting_segments.is_some() && matches!(role,"current"|"events"){
                let mut old_prefix=None;let mut old_present=false;
                pages::audit(self,manifest.roots[role].as_ref(),&mut visited,MAX_AUDIT_PAGES,&mut |key,raw|{
                    let parts=model::decode_key(key)?;let value=crate::strict_json::value(raw)?;
                    if role=="current"{
                        if parts.len()!=7 || !parts.iter().all(Value::is_string) || value!=true{return Err("frozen current row is malformed".into())}
                    }else{
                        if parts.len()!=8 || !parts[..7].iter().all(Value::is_string) || !natural(&parts[7]){
                            return Err("frozen event key shape differs".into())
                        }
                        let present=value.as_bool().ok_or("frozen event has non-boolean value")?;let prefix=parts[..7].to_vec();
                        if old_prefix.as_ref()==Some(&prefix) && old_present==present || old_prefix.as_ref()!=Some(&prefix) && !present{
                            return Err("frozen event presence chronology differs".into())
                        }
                        old_prefix=Some(prefix);old_present=present;
                    }Ok(())
                })?;
                let mut count=0u64;
                engine_posting_segments::visit_after(self,manifest,role,None,&mut |key,raw|{
                    inspect(key,raw)?;count=count.checked_add(1).ok_or("posting count overflow")?;Ok(true)
                })?;count
            }else{pages::audit(self,manifest.roots[role].as_ref(),&mut visited,MAX_AUDIT_PAGES,&mut inspect)?};
            roles.insert(role.into(),json!({"rows":rows,"pages":visited.len()-before}));
        }
        if heads!=current_owners{return Err("audit heads and current occurrences disagree".into());}
        if let Some(domains)=graph_audit::posting_roles(manifest)?{
            for (_,domain) in domains {
                for root in domain.audit_roots()? {
                    pages::audit(self,Some(root),&mut visited,MAX_AUDIT_PAGES,&mut |_,_|Ok(()))?;
                }
                domain.audit_role(self)?;
            }
        }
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
            if source.r#type!="source-v2"||expected_identity!=*identity||source.fields.keys().map(String::as_str).collect::<BTreeSet<_>>() != ["id","title","content","relationships"].into_iter().collect(){return Err("audit source identity or field bindings differ".into());}
            for field_digest in source.fields.values(){add_refs(&mut field_refs,field_digest,1)?;field_edges=field_edges.checked_add(1).ok_or("audit field edge overflow")?;}
        }
        for(digest,count)in &field_refs {
            if source_refs.contains_key(digest){return Err("audit block is both a source and field".into());}
            add_refs(&mut expected,digest,*count)?;
            let(bytes,refs)=self.blob(digest)?;
            if refs!=*count{return Err("audit field reference count differs".into());}
            let field:FieldBlock=decode(&bytes)?;crate::native_fields::audit_field(self,&field,folder)?;
        }
        // Each immutable object owns its outgoing edges once while live, even
        // if multiple incoming source/field bindings share that object.
        let mut pending=source_refs.keys().cloned().collect::<BTreeSet<_>>();let mut expanded=BTreeSet::new();
        while let Some(digest)=pending.pop_first(){
            if !expanded.insert(digest.clone()){continue;}
            if expanded.len()>MAX_AUDIT_BLOBS{return Err("complete audit exceeds its explicit blob envelope".into());}
            let(raw,_)=self.blob(&digest)?;
            for child in content::edges(&raw)?{
                // Field references were counted above for diagnostics; restart
                // actual graph counts below rather than double-counting them.
                if !expanded.contains(&child){pending.insert(child);}
                if expanded.len()+pending.len()>MAX_AUDIT_BLOBS{return Err("complete audit exceeds its explicit blob envelope".into());}
            }
        }
        expected.clear();
        for(digest,(count,_))in &source_refs{add_refs(&mut expected,digest,*count)?;}
        for digest in &expanded{
            let(raw,_)=self.blob(digest)?;
            for child in content::edges(&raw)?{add_refs(&mut expected,&child,1)?;}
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
fn ordinary_delta(changes: &ChangeMap, entries: &[Ordinary], remove: bool) -> Result<()> {
    for (directory,key,value) in entries {
        let bytes = model::encode_key(&[directory.as_slice(),key.as_slice()].concat())?;
        changes.merge_side(bytes,remove,value.clone())?;
    }
    Ok(())
}
fn selected_entries<'a>(source: &'a SourceBlock, scope: &str) -> &'a [Ordinary] {
    if scope == "current" { &source.ordinary_current } else { &source.ordinary_retained }
}
// The legacy small-fixture call has no externally yielded driver. Close only
// its own consumed scratch, in bounded deletion batches, before returning.
// Production SaveApply owns its separately stepped closure; no begin/finalize
// blanket deletion may erase an unfinished operation's workspace.
fn close_legacy_save_scratch(db:Db)->Result<()> {
    for (lower,upper) in [(b"save.facts.".as_slice(),b"save.facts/".as_slice()),
                         (b"legacy.apply.".as_slice(),b"legacy.apply/".as_slice())] {
        loop {
            let mut query=db.prepare("SELECT length(namespace),length(key),namespace,key FROM temp.rhx_save_scratch WHERE namespace>=? AND namespace<? ORDER BY namespace,key LIMIT 256",&[Bind::Blob(lower),Bind::Blob(upper)])?;
            let mut rows=Vec::with_capacity(256);
            while query.step()? {
                if query.integer(0)?>256 || query.integer(1)?>pages::MAX_KEY_BYTES as u64{return Err("legacy save scratch cleanup row exceeds envelope".into());}
                rows.push((query.blob(2)?,query.blob(3)?));
            }
            drop(query);
            if rows.is_empty(){break;}
            let mut grouped:BTreeMap<Vec<u8>,Vec<Vec<u8>>>=BTreeMap::new();
            for(namespace,key)in rows {grouped.entry(namespace).or_default().push(key);}
            for(namespace,keys)in grouped {
                let sql=format!("DELETE FROM temp.rhx_save_scratch WHERE namespace=? AND key IN ({})",vec!["?";keys.len()].join(","));
                let mut binds=vec![Bind::Blob(namespace.as_slice())];
                binds.extend(keys.iter().map(|key|Bind::Blob(key.as_slice())));
                db.execute_exact(&sql,&binds,keys.len() as u64)?;
            }
        }
    }
    Ok(())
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
        let mut view = View { db, overlay:true, next_page:&mut stage.next_page, page_format:pages::PageFormat::CompactV3, metrics:&mut self.metrics,work:Some(ApplyWork::default()),pages:page_cache::Cache::default(),page_sql:page_sql::Pool::new(db,true),read_pages:None,read_content:None,write_pages:Some(pages::WriteCache::default()),inventory:None,temporal_scratch:temporal_index::scratch::Pool::default() };
        let mut actions: BTreeMap<Vec<u8>,Action> = BTreeMap::new();
        let mut fields=model::FieldPreparation::new(folder);
        let mut prepared_records=Vec::new();
        for source in records {
            let prepared={
                let mut prepared=Vec::new();
                for group in model::source_groups_prepared(source,&mut fields)? {prepared.push(view.prepare_source(group)?);}
                prepared
            };
            for(identity,value)in &prepared{
                if source_project.as_ref().is_some_and(|project|identity[0]!=*project){return Err("source project differs from temporal history scope".into());}
                if source_horizon.is_some_and(|horizon|value.source.metadata["origin_commit"].as_u64().is_none_or(|origin|origin>horizon)){return Err("temporal source creation is beyond its actual Store/import cut".into());}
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
        let ordinary_changes = ChangeMap::create(view.db,b"legacy.apply.ordinary".to_vec())?;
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
                if let Some(removed)=action.removed.get(scope) { ordinary_delta(&ordinary_changes,selected_entries(&removed.source,scope),true)?; }
                if let Some(added)=action.added.get(scope) {
                    let replay=old.as_ref().is_some_and(|b| (if scope=="current" {b.current}else{b.retained}) && b.source==added.digest)
                        && !action.removed.contains_key(scope);
                    if replay {
                        for(directory,posting,value)in selected_entries(&added.source,scope) {
                            let key=[directory.as_slice(),posting.as_slice()].concat();
                            if view.map_get(&manifest,"ordinary",&key)? != Some(value.clone()) { return Err("replayed ordinary membership is missing or differs".into()); }
                        }
                    } else { ordinary_delta(&ordinary_changes,selected_entries(&added.source,scope),false)?; }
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
        let mut head_changes=BTreeMap::new();let current_changes=ChangeMap::create(view.db,b"legacy.apply.current".to_vec())?;let mut temporal_changes=Vec::new();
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
            if !Arc::ptr_eq(old_facts,&new_facts) {for difference in old_facts.symmetric_difference(&new_facts)? {
                let ((field, gram), direction) = difference?;
                let key=[&owner[..4],&[json!(field),json!(gram),owner[4].clone()]].concat();
                let (expected, new) = direction.transition(json!(true));
                current_changes.add_change(model::encode_key(&key)?, expected, new)?;
            }}
            add_change(&mut head_changes,owner_key.clone(),old_head,new_head)?;
        }
        view.map_edit(&mut manifest,"heads",head_changes)?;
        view.map_edit_spilled(&mut manifest,"current",&current_changes,temporal_cut)?;
        // Retained presence events only change at altered occurrence boundaries
        // and their immediate retained successors, not every retained revision.
        let mut targets:BTreeMap<Vec<u8>,(Vec<Value>,Facts)>=BTreeMap::new();
        for(identity,old,new)in bindings.values() {
            let old_retained=old.as_ref().filter(|b|b.retained);let new_retained=new.as_ref().filter(|b|b.retained);
            if old_retained.map(|b|&b.source)==new_retained.map(|b|&b.source){continue;}
            let old_facts=view.facts(old_retained)?;
            let new_facts=view.facts(new_retained)?;
            if (Arc::ptr_eq(&old_facts,&new_facts)||old_facts.same_keys(&new_facts)?) && old.as_ref().is_some_and(|b|b.retained)==new.as_ref().is_some_and(|b|b.retained){continue;}
            let db=view.db;
            let mut add_target=|identity:Vec<Value>|->Result<()> {
                let key=model::encode_key(&identity)?;
                if !targets.contains_key(&key) {
                    let namespace=format!("legacy.apply.hints.{}",model::digest(&key)).into_bytes();
                    targets.insert(key.clone(),(identity,Facts::create(db,namespace)?));
                }
                let hints=&targets[&key].1;
                old_facts.union_into(hints)?;new_facts.union_into(hints)?;Ok(())
            };
            add_target(identity.clone())?;
            if let Some((next,_))=view.retained_neighbor(&manifest,identity,false,true)? {
                add_target(next)?;
            }
        }
        let events=ChangeMap::create(view.db,b"legacy.apply.events".to_vec())?;
        for(identity,hints)in targets.into_values() {
            let previous=view.retained_neighbor(&manifest,&identity,true,true)?.map(|(_,b)|b);
            let current=view.binding(&manifest,&identity)?.filter(|b|b.retained);
            let previous_facts=view.facts(previous.as_ref())?;
            let current_facts=view.facts(current.as_ref())?;
            old_previous_facts.get(&model::encode_key(&identity)?).ok_or("unprepared retained boundary preimage")?.union_into(&hints)?;
            previous_facts.union_into(&hints)?;current_facts.union_into(&hints)?;
            for pair in hints.cursor()? {
                let(field,gram)=pair?;
                let key=[&identity[..4],&[json!(field),json!(gram),identity[4].clone(),identity[5].clone()]].concat();
                let was=view.map_get(&before_manifest,"events",&key)?;
                let present=current_facts.contains(&(field.clone(),gram.clone()))?;
                let now=(current.is_some() && present!=previous_facts.contains(&(field,gram))?).then(||json!(present));
                events.add_change(model::encode_key(&key)?,was,now)?;
            }
        }
        view.map_edit_spilled(&mut manifest,"events",&events,temporal_cut)?;
        view.map_edit_spilled(&mut manifest,"ordinary",&ordinary_changes,temporal_cut)?;
        if let Some(cut)=temporal_cut {temporal_index::advance(&mut view,manifest.temporal.as_mut().unwrap(),cut,&temporal_changes)?;}
        for(_,old,new)in bindings.values() {
            if old.as_ref().map(|x|&x.source)!=new.as_ref().map(|x|&x.source) {
                if let Some(value)=old {view.ref_blob(&value.source,false)?;}
            }
        }
        // The predecessor reader selects main-table bytes, not the mutable TEMP
        // overlay; old blocks remain there until explicit late finalization.
        close_legacy_save_scratch(db)?;
        drop(view);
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

#[derive(Clone)]
enum RunBound { First, Point(Vec<Value>), AfterOwner(Value) }
#[derive(Debug, PartialEq)]
struct PresenceRun { owner:Value, start:Value, end:Option<Value> }

enum GramHit {
    Exhausted,
    Present,
    Advance(Vec<Value>),
}

// Keep only small slices of repeatedly used lists, scoped to one search
// field and one manifest. In particular no read cache crosses an edit, a
// continuation call, or a temporal cut. The initial point probes still cost
// one exact lookup and sparse queries do not prefetch every gram.
struct SearchGram {
    prefix: Vec<u8>,
    budget: usize,
    probes: u8,
    window: Option<posting_segments::ReadWindow>,
}

impl SearchGram {
    fn terms(prefixes: Vec<Vec<u8>>) -> Vec<Self> {
        let budget = (16 * 1024 * 1024 / prefixes.len().max(1)).min(128 * 1024);
        prefixes.into_iter().map(|prefix| Self {
            prefix, budget, probes: 0, window: None,
        }).collect()
    }

    fn prepare<I: IntersectionRead + ?Sized>(
        &mut self, io: &mut I, manifest: &Manifest, role: &str, bound: &[u8], owner: Option<&Value>,
    ) -> Result<()> {
        let Some(ordinary) = &manifest.ordinary_posting_segments else { return Ok(()) };
        if self.budget == 0 || bound.len() > pages::MAX_KEY_BYTES { return Ok(()); }
        self.probes = self.probes.saturating_add(1);
        if self.probes < 4 || self.window.as_ref().is_some_and(|w| w.covers(bound)) {
            return Ok(());
        }
        let (segments, metric) = match role {
            "current" => (&ordinary.current, "current_gram_window_fills"),
            "events" => (&ordinary.events, "retained_gram_window_fills"),
            _ => return Err("unknown gram window role".into()),
        };
        // Start at a complete owner, including transitions before a
        // retained revision. A gram search can begin at its prefix too.
        let first = match owner {
            Some(id) => [self.prefix.as_slice(), &model::encode_key(std::slice::from_ref(id))?].concat(),
            None => self.prefix.clone(),
        };
        let before = prefix_end(&self.prefix).ok_or("gram prefix has no upper fence")?;
        let limit = if self.window.is_some() { 384 } else { 48 };
        self.window = segments.read_window(
            io, manifest.roots[role].as_ref(), first, before, self.budget, limit,
        )?;
        if self.window.as_ref().is_some_and(|w| w.covers(bound)) {
            io.count_probe(metric);
        } else {
            // An indivisible wide coordinate or a long history of a single
            // owner should not repeatedly refill the same insufficient slice.
            self.window = None;
            self.budget = 0;
        }
        Ok(())
    }

    fn get<I: IntersectionRead + ?Sized>(
        &self, io: &mut I, manifest: &Manifest, role: &str, key: &[u8],
    ) -> Result<Option<Vec<u8>>> {
        if let Some(window) = self.window.as_ref().filter(|w| w.covers(key)) {
            io.count_probe(if role == "current" { "current_gram_window_points" } else { "retained_gram_window_points" });
            return Ok(window.get(key));
        }
        engine_posting_segments::get(io, manifest, role, key)
    }

    fn seek<I: IntersectionRead + ?Sized>(
        &self, io: &mut I, manifest: &Manifest, role: &str, key: &[u8], reverse: bool, strict: bool,
    ) -> Result<Option<pages::Entry>> {
        if let Some(result) = self.window.as_ref().and_then(|w| w.seek(key, reverse, strict)) {
            io.count_probe(if role == "current" { "current_gram_window_seeks" } else { "retained_gram_window_seeks" });
            return Ok(result);
        }
        engine_posting_segments::seek(io, manifest, role, Some(key), reverse, strict)
    }
}

// A seek to a greater coordinate proves this gram there and rules out every
// earlier result. Keep its proof only until the next advance. Put the two
// most recent advancing grams first: on a long literal, common grams no
// longer get tested from scratch before each jump of a sparse posting list.
// Each gram moves with its own bounded read window.
fn intersect_grams(
    terms: &mut [SearchGram],
    mut lower: Vec<Value>,
    mut strict: bool,
    mut probe: impl FnMut(&mut SearchGram, &[Value], &[u8], bool) -> Result<GramHit>,
) -> Result<Option<Vec<Value>>> {
    if terms.is_empty() { return Err("empty gram intersection".into()); }
    let mut encoded = model::encode_key(&lower)?;
    let mut checked = 0;
    while checked < terms.len() {
        match probe(&mut terms[checked], &lower, &encoded, strict)? {
            GramHit::Exhausted => return Ok(None),
            GramHit::Present => {
                if strict || lower.is_empty() {
                    return Err("exclusive gram seek did not advance".into());
                }
                checked += 1;
            }
            GramHit::Advance(next) => {
                let next_key = model::encode_key(&next)?;
                if next_key <= encoded {
                    return Err("gram intersection failed to advance".into());
                }
                if checked > 0 {
                    terms.swap(1, checked);
                    terms.swap(0, 1);
                }
                lower = next;
                encoded = next_key;
                strict = false;
                checked = 1;
            }
        }
    }
    Ok(Some(lower))
}

fn retained_key(suffix: &[u8]) -> Result<Vec<Value>> {
    let point = model::decode_key(suffix)?;
    if point.len() != 2 || !point[0].is_string() || !natural(&point[1]) {
        return Err("retained event key shape differs".into());
    }
    Ok(point)
}

fn present_event(value: &[u8]) -> Result<bool> {
    crate::strict_json::value(value)?.as_bool().ok_or_else(|| "retained event value is not bool".into())
}

trait IntersectionRead: pages::PageIo {
    fn count_probe(&mut self, key: &'static str);

    fn current_intersection(
        &mut self, manifest: &Manifest, terms: &mut [SearchGram], lower: Option<Value>, strict: bool,
    ) -> Result<Option<Value>> {
        let found = intersect_grams(terms, lower.into_iter().collect(), strict, |term, point, suffix, exclusive| {
            self.count_probe("current_gram_membership_seeks");
            let bound = [term.prefix.as_slice(), suffix].concat();
            term.prepare(self, manifest, "current", &bound, point.first())?;
            // Unlike a range seek, selection can use the authenticated
            // segment filters and skip runs without this exact coordinate.
            if !point.is_empty() && !exclusive && manifest.ordinary_posting_segments.is_some() {
                if let Some(value) = term.get(self, manifest, "current", &bound)? {
                    if crate::strict_json::value(&value)? != true {
                        return Err("current inverse membership is not present".into());
                    }
                    self.count_probe("current_gram_point_hits");
                    return Ok(GramHit::Present);
                }
            }
            self.count_probe("current_gram_range_seeks");
            let Some((key, value)) = term.seek(
                self, manifest, "current", &bound, false, exclusive,
            )? else { return Ok(GramHit::Exhausted) };
            let Some(tail) = key.strip_prefix(term.prefix.as_slice()) else { return Ok(GramHit::Exhausted) };
            if crate::strict_json::value(&value)? != true {
                return Err("current inverse membership is not present".into());
            }
            let owner = model::decode_key(tail)?;
            if owner.len() != 1 || !owner[0].is_string() {
                return Err("current inverse key shape differs".into());
            }
            Ok(if owner == point { GramHit::Present } else { GramHit::Advance(owner) })
        })?;
        Ok(found.and_then(|mut point| point.pop()))
    }

    fn retained_start(
        &mut self, manifest: &Manifest, term: &mut SearchGram, lower: &[Value], suffix: &[u8],
    ) -> Result<GramHit> {
        self.count_probe("retained_gram_run_seeks");
        let mut bound = [term.prefix.as_slice(), suffix].concat();
        term.prepare(self, manifest, "events", &bound, lower.first())?;
        let prefix = term.prefix.as_slice();
        let mut strict = false;
        if lower.len() == 1 {
            bound = prefix_end(&bound).ok_or("retained owner fence has no successor")?;
        } else if lower.len() == 2 {
            let exact = if manifest.ordinary_posting_segments.is_some() {
                term.get(self, manifest, "events", &bound)?
            } else { None };
            if let Some(value) = exact {
                self.count_probe("retained_gram_point_hits");
                self.count_probe("retained_gram_events_examined");
                if present_event(&value)? { return Ok(GramHit::Present); }
                strict = true;
            } else {
                // No event at this exact revision need exist: the latest
                // transition for this owner can be many revisions earlier.
                self.count_probe("retained_gram_floor_seeks");
                if let Some((key, value)) = term.seek(
                    self, manifest, "events", &bound, true, false,
                )? {
                    if let Some(tail) = key.strip_prefix(prefix) {
                        let point = retained_key(tail)?;
                        let present = present_event(&value)?;
                        if point[0] == lower[0] && present {
                            self.count_probe("retained_gram_events_examined");
                            return Ok(GramHit::Present);
                        }
                        strict = key == bound;
                    }
                }
            }
        }
        loop {
            self.count_probe("retained_gram_forward_seeks");
            let Some((key, value)) = term.seek(
                self, manifest, "events", &bound, false, strict,
            )? else { return Ok(GramHit::Exhausted) };
            let Some(tail) = key.strip_prefix(prefix) else { return Ok(GramHit::Exhausted) };
            let point = retained_key(tail)?;
            self.count_probe("retained_gram_events_examined");
            if present_event(&value)? { return Ok(GramHit::Advance(point)); }
            bound = key;
            strict = true;
        }
    }

    fn retained_intersection(
        &mut self, manifest: &Manifest, terms: &mut [SearchGram], lower: RunBound,
    ) -> Result<Option<PresenceRun>> {
        let first = match lower {
            RunBound::First => Vec::new(),
            RunBound::Point(point) => point,
            RunBound::AfterOwner(owner) => vec![owner],
        };
        let Some(point) = intersect_grams(terms, first, false, |term, lower, suffix, _| {
            self.retained_start(manifest, term, lower, suffix)
        })? else { return Ok(None) };

        // Only a shared point needs its end. For each gram the predecessor
        // just certified was present and there was no intervening transition,
        // so its first successor after the shared point is exactly its run
        // boundary. Take the earliest same-owner end, never a different
        // owner's transition. Disjoint candidates need no successor seeks.
        let suffix = model::encode_key(&point)?;
        let mut end = None;
        let mut limiting = None;
        for (index, term) in terms.iter().enumerate() {
            let bound = [term.prefix.as_slice(), &suffix].concat();
            self.count_probe("retained_gram_end_seeks");
            if let Some((key, value)) = term.seek(
                self, manifest, "events", &bound, false, true,
            )? {
                let Some(tail) = key.strip_prefix(term.prefix.as_slice()) else { continue };
                let next = retained_key(tail)?;
                if next[0] != point[0] { continue; }
                if present_event(&value)? {
                    return Err("retained presence events are not canonical transitions".into());
                }
                if int_le(&next[1], &point[1])? {
                    return Err("retained run ended before its seek boundary".into());
                }
                if end.as_ref().map(|old| int_le(&next[1], old)).transpose()?.unwrap_or(true) {
                    end = Some(next[1].clone());
                    limiting = Some(index);
                }
            }
        }
        if let Some(index) = limiting { terms.swap(0, index); }
        Ok(Some(PresenceRun { owner: point[0].clone(), start: point[1].clone(), end }))
    }
}

impl IntersectionRead for View<'_> {
    fn count_probe(&mut self, key: &'static str) { self.count(key, 1); }
}

#[cfg(test)]
#[path = "engine_intersection_tests.rs"]
mod intersection_tests;

impl View<'_> {
    fn bound_source(&mut self, binding: Binding) -> Result<BoundSource> {
        let source = self.source(&binding)?;
        Ok(BoundSource { binding, source })
    }
    fn matched_posting(&mut self,selected:&BoundSource,key:Vec<Value>,field_name:&str,query:&str,cut:&Value)->Result<Option<Value>> {
        self.count("lexical_candidate_occurrences",1);
        let BoundSource { binding, source } = selected;
        if !int_le(&source.metadata["origin_commit"],cut)? {return Ok(None);}
        let field=self.field(source,field_name)?;
        self.count("candidate_field_utf8_bytes",field.utf8_bytes);
        let mut after=None;
        let page=loop{
            let page=crate::native_fields::query_positions_page(self,&field,query,after,256)?;
            if !page.positions.is_empty(){break page;}
            if !page.has_more{return Ok(None);}
            if page.next_after==after{return Err("native lexical scan did not advance".into());}
            after=page.next_after;
        };
        let mut value=source.ordinary_retained.first().ok_or("source has no qualified inventory")?.2.clone();
        value["positions"]=json!(page.positions);value["field_length"]=json!(field.characters);
        value["metadata"].as_object_mut().ok_or("source inventory metadata malformed")?.remove("capture_descriptor");
        self.count("lexical_matched_occurrences",1);
        Ok(Some(json!({"key":key,"value":value,"native_positions":if page.has_more{json!({"source":binding.source,"field":field_name,"query":query,"after":page.next_after})}else{Value::Null}})))
    }
}
impl State {
    fn read(&mut self,db:Db,descriptor:&Value,request:&Value)->Result<Value> {
        let descriptor=descriptor_value(descriptor)?;
        let page_format=self.page_format_for_profile(&descriptor.projection_profile_digest)?;
        let (manifest,mut next_page,overlay)=if self.stage.as_ref().is_some_and(|s|s.manifest.descriptor().ok().as_ref()==Some(&descriptor)) {
            let stage=self.stage.as_ref().unwrap();Self::stage_check(db,stage)?;
            if stage.save_content.as_ref().is_some_and(|driver|!driver.done()) {
                return Err("native operation=read reason=invalid_cursor; streamed successor is incomplete".into());
            }
            (stage.manifest.clone(),stage.next_page,true)
        }else{
            let(manifest,next)=Self::committed(db,&descriptor)?;(manifest,next,false)
        };
        self.check_adoption_profiles(&manifest)?;
        let op=request.get("op").and_then(Value::as_str).ok_or("read operation missing")?;
        if matches!(op, "profile_adoption" | "posting_segment_profile_adoption") {
            if request.as_object().ok_or("profile adoption read must be an object")?.len() != 1 {
                return Err("profile adoption read shape differs".into());
            }
            let binding = if op == "profile_adoption" {
                &manifest.profile_adoption
            } else {
                &manifest.posting_segment_profile_adoption
            };
            return serde_json::to_value(binding).map_err(|error|error.to_string());
        }
        if op.starts_with("audit_")&&(overlay||self.stage.is_some()) {return Err("complete audit/export requires a committed view without a pending native writer".into());}
        let mut view=View{db,overlay,next_page:&mut next_page,page_format,metrics:&mut self.metrics,work:None,pages:page_cache::Cache::default(),page_sql:page_sql::Pool::new(db,overlay),read_pages:(!op.starts_with("audit_")).then(pages::ReadCache::default),read_content:(!op.starts_with("audit_")).then(content::ReadCache::default),write_pages:None,inventory:None,temporal_scratch:temporal_index::scratch::Pool::default()};
        if matches!(op,"audit_graph_roots"|"audit_graph_posting_roots"|"audit_graph_posting_history"|"audit_graph_node"|"audit_graph_inventory") {
            return graph_audit::read(&mut view,&manifest,request,&mut self.graph_audit_cache);
        }
        if op=="audit_frozen_ordinary_owner_census" {return engine_ordinary_owner_census::read(&mut view,&manifest,request);}
        if op=="audit_normal_ordinary_owner_census" {return engine_normal_census::read(&mut view,&manifest,request);}
        if op == engine_identity_audit::OP {
            if manifest.profile != self.profile { return Err("lineage requires the installed v4 profile".into()); }
            return engine_identity_audit::read(&mut view, &manifest, descriptor, request, &mut self.identity_audit);
        }
        if op=="audit_content" {return content::audit_content(&mut view,request);}
        if op=="json_value" {return content::json_value(&mut view,request);}
        if op=="json_values" {return content::json_values(&mut view,request);}
        if op=="field_positions" {
            if request.as_object().ok_or("position request must be object")?.keys().map(String::as_str).collect::<BTreeSet<_>>() != ["op","source","field","query","after"].into_iter().collect(){return Err("position request keys differ".into());}
            let digest=request["source"].as_str().filter(|s|is_digest(s)).ok_or("position source digest differs")?;
            let source=view.source(&Binding{source:digest.into(),current:false,retained:true})?;
            let field=view.field(&source,request["field"].as_str().ok_or("position field absent")?)?;
            let query=request["query"].as_str().ok_or("position query absent")?;
            let after=if request["after"].is_null(){None}else{Some(request["after"].as_u64().ok_or("position cursor differs")?)};
            let page=crate::native_fields::query_positions_page(&mut view,&field,query,after,1000)?;
            return Ok(json!({"positions":page.positions,"next_after":page.next_after,"has_more":page.has_more}));
        }
        if op=="temporal_info" {return Ok(temporal_index::info(&manifest));}
        if matches!(op,"audit_temporal_terms"|"audit_temporal_targets"|"audit_temporal_fragments") {
            return temporal_index::audit_export(&mut view,&manifest,request);
        }
        // Only the exact endpoint of this authenticated held manifest can use
        // its already-maintained current membership/head maps. A caller's older
        // logical cut still requires temporal selection, even on a newer view.
        let latest_temporal_cut=if op=="search_field_at_cut" {
            temporal_index::latest_search_cut(&manifest,request)?
        }else{None};
        if op=="inventory_at_cut"||(op=="search_field_at_cut"&&latest_temporal_cut.is_none()) {
            return temporal_index::read_at_cut(&mut view,&manifest,self.folder.as_ref().unwrap(),request);
        }
        if (request.get("historical_current").and_then(Value::as_bool)==Some(true)&&latest_temporal_cut.is_none())||op=="seek_at_cut" {
            return Err("historical current reads must select the explicit cut-directed native operation".into());
        }
        if op=="audit_structure" {return view.audit_graph(&manifest,self.folder.as_ref().unwrap());}
        if op=="audit_rows" {
            let role=request.get("role").and_then(Value::as_str).filter(|role|ROLES.contains(role)).ok_or("audit role is outside the closed graph")?;
            let limit=read_limit(request)?;let after=optional_array(request,"after")?;
            let bound=after.as_ref().map(|key|model::encode_key(key)).transpose()?;
            let mut result=Vec::new();let mut bytes=0usize;
            let exhausted=engine_posting_segments::visit_after(&mut view,&manifest,role,bound.as_deref(),&mut |key,value|{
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
        if op!="search_field"&&latest_temporal_cut.is_none() {return Err("unknown closed native read operation".into());}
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
        let terms:Vec<Vec<u8>>=query_grams.into_iter().map(|gram|
            model::encode_key(&[directory[1].clone(),directory[2].clone(),directory[4].clone(),kind.clone(),json!(field),json!(gram)]))
            .collect::<Result<_>>()?;
        let mut terms=SearchGram::terms(terms);
        let mut result=Vec::new();
        if directory[3]=="current_at_cut" {
            let mut bound=after.as_ref().map(|key|key[1].clone());
            let mut strict=false;
            while result.len()<=limit {
                let Some(identity)=view.current_intersection(&manifest,&mut terms,bound.clone(),strict)?else{break;};
                let owner=vec![directory[1].clone(),directory[2].clone(),directory[4].clone(),kind.clone(),identity.clone()];
                let head=view.map_get(&manifest,"heads",&owner)?.ok_or("current membership has no head")?;
                if latest_temporal_cut.is_some()&&!natural(&head["revision"]){return Err("temporal head target shape differs".into());}
                let posting_key=vec![kind.clone(),owner[4].clone(),head["revision"].clone()];
                let occurrence=[owner.as_slice(),&[head["revision"].clone()]].concat();
                let selected_source=if let Some(selected)=latest_temporal_cut {
                    temporal_index::owner_check(&owner,&manifest.temporal.as_ref().unwrap().project_id)?;
                    // Temporal selection authenticates the selected source even
                    // when its revision is excluded by the continuation key.
                    let bound=temporal_index::selected_occurrence(&mut view,&manifest,&occurrence,selected)?;
                    if !bound.binding.current{return Err("head occurrence is not current".into());}
                    Some(bound)
                }else{None};
                let is_after=after.as_ref().map(|a|->Result<bool>{Ok(model::encode_key(&posting_key)?>model::encode_key(a)?)}).transpose()?.unwrap_or(true);
                if is_after {
                    let selected=match selected_source {
                        Some(selected)=>selected,
                        None=>{
                            let binding=view.binding(&manifest,&occurrence)?.ok_or("head occurrence missing")?;
                            if !binding.current{return Err("head occurrence is not current".into());}
                            view.bound_source(binding)?
                        }
                    };
                    if let Some(row)=view.matched_posting(&selected,posting_key,field,&query,cut)?{result.push(row);}
                }
                bound=Some(identity);strict=true;
            }
        }else{
            // Retained-event intervals are intersected before expanding actual
            // retained occurrences. This is NOT old-cut current-head selection.
            let mut bound=after.as_ref().map(|key|RunBound::Point(vec![key[1].clone(),key[2].clone()])).unwrap_or(RunBound::First);
            while result.len()<=limit {
                let Some(run)=view.retained_intersection(&manifest,&mut terms,bound)?else{break;};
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
                        let selected=view.bound_source(binding)?;
                        if let Some(row)=view.matched_posting(&selected,vec![kind.clone(),owner[4].clone(),identity[5].clone()],field,&query,cut)?{result.push(row);}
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

#[cfg(test)]
#[test]
fn save_cache_snapshots_count_deltas_and_never_guess_after_discontinuities() {
    let snapshot = |hits, misses, used_bytes| Some(crate::sql::CacheSnapshot { hits, misses, used_bytes });
    let mut counters = BTreeMap::new();
    let initial = snapshot(90, 18, 15360);
    for (before, after) in [
        (None, initial), (initial, None), (initial, snapshot(89, 19, 0)), (initial, snapshot(91, 17, 0)),
    ] {
        record_save_cache(&mut counters, before, after);
    }
    assert_eq!(counters.len(), 2);
    assert_eq!(counters["save_sqlite_cache_samples"], 0);
    assert_eq!(counters["save_sqlite_cache_unavailable"], 4);
    record_save_cache(&mut counters, initial, snapshot(95, 20, 30720));
    record_save_cache(&mut counters, snapshot(120, 30, 20480), snapshot(122, 30, 8192));
    assert_eq!(counters.len(), 6);
    assert_eq!(counters["save_sqlite_cache_samples"], 2);
    assert_eq!(counters["save_sqlite_cache_unavailable"], 4);
    assert_eq!(counters["save_sqlite_cache_hits"], 7);
    assert_eq!(counters["save_sqlite_cache_misses"], 2);
    assert_eq!(counters["save_sqlite_cache_used_start_bytes"], 15360);
    assert_eq!(counters["save_sqlite_cache_used_end_bytes"], 8192);
}

#[cfg(test)]
#[test]
fn predecessor_recheck_authenticates_changes_and_rejects_allocator_drift() {
    let state = State { predecessor_profile: "prior-profile".into(), ..State::default() };
    let mut original = Manifest::empty(state.predecessor_profile.clone());
    let base = Predecessor {
        descriptor: original.descriptor().unwrap(),
        bytes: encode(&original).unwrap(),
        next_page: original.next_page,
    };
    let verified = State::verified_manifest(&base.bytes, base.next_page, &base.descriptor).unwrap();
    state.check_adoption_profiles(&verified).unwrap();
    state.recheck_predecessor(&base, &base.bytes, base.next_page).unwrap();
    for changed in [0, base.next_page + 1] {
        assert!(state.recheck_predecessor(&base, &base.bytes, changed).is_err());
    }
    let pretty = serde_json::to_vec_pretty(&original).unwrap();
    state.recheck_predecessor(&base, &pretty, base.next_page).unwrap();
    assert!(state.recheck_predecessor(&base, &pretty, base.next_page + 1).is_err());
    let duplicate = String::from_utf8(base.bytes.clone()).unwrap()
        .replacen("\"roots\":{", "\"roots\":{\"curr\\u0065nt\":null,", 1);
    assert!(state.recheck_predecessor(&base, duplicate.as_bytes(), base.next_page).unwrap_err().contains("duplicate key"));
    assert!(state.recheck_predecessor(&base, b"{", base.next_page).is_err());
    original.generation += 1;
    assert!(state.recheck_predecessor(&base, &encode(&original).unwrap(), base.next_page).is_err());
    original.next_page += 1;
    assert!(state.recheck_predecessor(&base, &encode(&original).unwrap(), original.next_page).is_err());
}

#[cfg(test)]
#[test]
fn committed_manifest_accepts_all_original_spellings_and_rejects_false_authority() {
    let m = Manifest::empty("manifest-profile".into());
    let descriptor = m.descriptor().unwrap();
    let encoded = encode(&m).unwrap();
    let variants = [
        encoded.clone(),
        serde_json::to_vec_pretty(&m).unwrap(),
        String::from_utf8(encoded.clone()).unwrap().replacen("manifest-profile", "manifest-\\u0070rofile", 1).into_bytes(),
    ];
    for bytes in variants {
        let mid = State::committed_manifest(&bytes, &descriptor).unwrap();
        assert_eq!(encode(&mid).unwrap(), encoded);
    }
    let raw = String::from_utf8(encoded).unwrap();
    let repeated = raw.replacen("\"roots\":{", "\"roots\":{\"current\":null,", 1);
    assert!(State::committed_manifest(repeated.as_bytes(), &descriptor).unwrap_err().contains("duplicate key"));
    let repeated = raw.replacen("\"roots\":{", "\"roots\":{\"curr\\u0065nt\":null,", 1);
    assert!(State::committed_manifest(repeated.as_bytes(), &descriptor).unwrap_err().contains("duplicate key"));
    let mut forged = descriptor.clone();
    forged.root_digest = model::digest(repeated.as_bytes());
    assert!(State::committed_manifest(repeated.as_bytes(), &forged).is_err());
    assert!(State::committed_manifest(raw.as_bytes(), &forged).is_err());
}
