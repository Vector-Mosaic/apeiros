//! Scientific-cut temporal integration for the experimental native index.
//! The Store supplies authenticated selections; native generation is never time.
//! Current maps remain an explicit independent control in this correctness slice.
use super::*;
use crate::temporal::{self, OwnerKeyIo};
use crate::{
    compact_dictionary::{CompactState, ReadCache},
    temporal_codec::{OwnerId, ValueId},
};
use pages::PageIo;
use sha2::{Digest, Sha256};
#[path = "engine_temporal_audit.rs"]
mod audit_work;
#[path = "engine_temporal_segments.rs"]
mod segment;
#[path = "engine_temporal_scratch.rs"]
pub(super) mod scratch;

const PRESENT: [u8; 32] = [1; 32];
#[path = "engine_temporal_plan.rs"]
mod plan;

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct TemporalState {
    pub(super) project_id: String,
    pub(super) tree: temporal::Tree,
    pub(super) terms: Option<pages::Root>,
    pub(super) owner_keys: Option<pages::Root>,
    pub(super) targets: Option<pages::Root>,
    pub(super) next_term: u64,
    pub(super) compact: CompactState,
    #[serde(default, skip_serializing_if="Option::is_none")]
    pub(super) posting_segments: Option<segment::PostingHistory>,
}
/// Called only after authenticating the v3 predecessor and its eventless
/// successor horizon in the same stopped-Store transition.
pub(super) fn bind_posting_base(state:&mut TemporalState, previous:u64, successor:u64)->Result<()> {
    if previous.checked_add(1)!=Some(successor){return Err("posting segment adoption cut differs".into())}
    segment::bind(state, previous, successor)
}
pub(super) fn bind_fresh_posting_base(state:&mut TemporalState)->Result<()> {
    if state.tree.latest_cut!=0 || state.next_term!=1 || state.compact.owners.next_id!=1
      || state.terms.is_some() || state.owner_keys.is_some() || state.targets.is_some(){
        return Err("fresh posting segment base contains existing identities or history".into())
    }
    segment::bind(state,0,0)
}
/// Bind a verified complete compact construction at its materialized endpoint.
pub(super) fn bind_rebuilt_postings(manifest: &mut Manifest, cut: u64) -> Result<()> {
    let state = manifest.temporal.as_mut().ok_or("completed reconstruction lacks its temporal history")?;
    segment::bind(state, cut, cut)?;
    engine_posting_segments::bind_fresh_ordinary(manifest, cut)
}

impl TemporalState {
    pub(super) fn from_bulk(
        project_id: String,
        tree: temporal::Tree,
        terms: Option<pages::Root>,
        owner_keys: Option<pages::Root>,
        targets: Option<pages::Root>,
        next_term: u64,
        compact: CompactState,
    ) -> Result<Self> {
        let state = Self {
            project_id,
            tree,
            terms,
            owner_keys,
            targets,
            next_term,
            compact,
            posting_segments:None,
        };
        state.check()?;
        Ok(state)
    }
    pub(super) fn project_id(&self) -> &str {
        &self.project_id
    }
    pub(super) fn check(&self) -> Result<()> {
        self.compact.check()?;
        if let Some(history)=&self.posting_segments{history.check(self)?;}
        if self.project_id.is_empty()
            || self.next_term == 0
            || self.tree.latest_cut > i64::MAX as u64
        {
            return Err(
                "temporal manifest project, allocator or scientific horizon is invalid".into(),
            );
        }
        for root in [
            &self.terms,
            &self.owner_keys,
            &self.targets,
            &self.tree.directory,
            &self.tree.roots_at_cut,
        ]
        .into_iter()
        .flatten()
        {
            pages::validate_root(root)?;
        }
        Ok(())
    }
}
/// Create the actual cut-zero root and its empty authenticated dictionaries.
fn create_empty_temporal<'a>(
    db: Db, next_page: &'a mut u64, metrics: &'a mut BTreeMap<String, u64>, project_id: &str,
) -> Result<(View<'a>, TemporalState)> {
    let mut view = View {
        db,
        overlay: true,
        page_format: pages::PageFormat::CompactV3,
        next_page,
        metrics,
        work: None,
        pages: page_cache::Cache::default(),
        page_sql: page_sql::Pool::new(db, true),
        read_pages: None,
        read_content: None,
        write_pages: None,
        inventory: None,
        temporal_scratch: scratch::Pool::default(),
    };
    let mut keys = None;
    let mut compact = CompactState::default();
    let tree = temporal::create(
        &mut KeyView {
            view: &mut view,
            keys: &mut keys,
            compact: &mut compact,
            cache: ReadCache::default(),
            terms: None,
            targets: None,
        },
        temporal::Config::default(),
    )?;
    let state = TemporalState {
        project_id: project_id.to_owned(),
        tree,
        terms: None,
        owner_keys: keys,
        targets: None,
        next_term: 1,
        compact,
        posting_segments:None,
    };
    Ok((view, state))
}

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct TemporalImport {
    project_id: String,
    source_cut: u64,
    target_cut: u64,
}
impl TemporalImport {
    pub(super) fn source_cut(&self) -> u64 {
        self.source_cut
    }
    pub(super) fn project_id(&self) -> &str {
        &self.project_id
    }
}
pub(super) fn import_envelope(value: &Value) -> Result<TemporalImport> {
    let result: TemporalImport =
        serde_json::from_value(value.clone()).map_err(|e| e.to_string())?;
    if result.project_id.is_empty()
        || result.target_cut > i64::MAX as u64
        || result.source_cut.checked_add(1) != Some(result.target_cut)
    {
        return Err(
            "temporal import must bind the actual project source cut and next introduction cut"
                .into(),
        );
    }
    Ok(result)
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct StoreCut {
    project_id: String,
    previous: u64,
    target: u64,
}
pub(super) fn validate_store_cut(state: &TemporalState, value: Option<&Value>) -> Result<u64> {
    let cut: StoreCut = serde_json::from_value(
        value
            .ok_or("temporal save requires its Store cut envelope")?
            .clone(),
    )
    .map_err(|e| e.to_string())?;
    if cut.project_id != state.project_id
        || cut.previous != state.tree.latest_cut
        || cut.previous.checked_add(1) != Some(cut.target)
        || cut.target > i64::MAX as u64
    {
        return Err("temporal save Store project/predecessor/target differs".into());
    }
    Ok(cut.target)
}
#[derive(Clone)]
pub(super) struct OwnerTransition {
    pub owner: Vec<Value>,
    pub before: Option<Value>,
    pub after: Option<Value>,
    pub before_facts: Arc<Facts>,
    pub after_facts: Arc<Facts>,
}
fn hash(raw: &[u8]) -> [u8; 32] {
    Sha256::digest(raw).into()
}
pub(super) fn owner_check(owner: &[Value], project: &str) -> Result<()> {
    if owner.len() != 5
        || owner.iter().any(|v| !v.is_string())
        || owner[0] != project
        || owner[1].as_str().is_none_or(str::is_empty)
    {
        return Err("temporal scoped owner differs from its project".into());
    }
    validate_directory(
        &[
            vec![
                json!("owner_inventory"),
                owner[0].clone(),
                owner[1].clone(),
                json!("current_at_cut"),
            ],
            owner[2..4].to_vec(),
        ]
        .concat(),
        false,
    )
}
fn head_term(owner: &[Value]) -> Vec<Value> {
    [vec![json!("head")], owner[..4].to_vec()].concat()
}
fn lexical_term(owner: &[Value], field: &str, gram: &str) -> Vec<Value> {
    [
        vec![json!("lexical")],
        owner[..4].to_vec(),
        vec![json!(field), json!(gram)],
    ]
    .concat()
}
fn one_owner(owner: &[Value]) -> Result<Vec<u8>> {
    model::encode_key(&[owner[4].clone()])
}

struct KeyView<'a, 'b> {
    view: &'a mut View<'b>,
    keys: &'a mut Option<pages::Root>,
    compact: &'a mut CompactState,
    cache: ReadCache,
    terms: Option<&'a pages::Root>,
    targets: Option<&'a pages::Root>,
}
impl KeyView<'_, '_> {
    fn record_owner_cache_metrics(&mut self) {
        for (name, value) in [
            "temporal_owner_custody_cache_hits",
            "temporal_owner_custody_cache_misses",
            "temporal_owner_custody_cache_evictions",
            "temporal_owner_custody_cache_invalidations",
        ].into_iter().zip(self.cache.take_owner_metrics()) {
            if value != 0 {
                self.view.count(name, value);
            }
        }
    }
}
impl Drop for KeyView<'_, '_> {
    fn drop(&mut self) {
        // One terminal drain per adapter lifetime, on both success and error.
        // Per-hit custody checks remain in ReadCache; numeric counters confer
        // no authority and need not allocate/update the metrics map per hit.
        self.record_owner_cache_metrics();
        if self.cache.shares_writer_owners() {
            // Sample once, including error return: repeating four map updates
            // on every custody hit would add work to the path being repaired.
            // These are residency peaks/bounds, not cumulative work or RSS.
            for (name, value) in self.cache.owner_residency_metrics() {
                let peak = self.view.metrics.entry(name.into()).or_default();
                *peak = (*peak).max(value);
            }
        }
    }
}
impl PageIo for KeyView<'_, '_> {
    fn page_format(&self) -> pages::PageFormat { self.view.page_format() }
    fn read_cache(&mut self) -> Option<&mut pages::ReadCache> { self.view.read_cache() }
    fn write_cache(&mut self) -> Option<&mut pages::WriteCache> { self.view.write_cache() }
    fn get(&mut self, id: u64) -> Result<Vec<u8>> {
        self.view.get(id)
    }
    // The temporal segment walk uses the same ordered predecessor traversal
    // as ordinary postings. Keep its single-use misses out of raw residency
    // and close the overlay gap on both successful and failed walks.
    fn get_ordered(&mut self, id: u64) -> Result<Vec<u8>> {
        self.view.get_ordered(id)
    }
    fn end_ordered_reads(&mut self) {
        self.view.end_ordered_reads()
    }
    fn allocate(&mut self) -> Result<u64> {
        self.view.allocate()
    }
    fn put(&mut self, id: u64, raw: Vec<u8>) -> Result<()> {
        self.view.put(id, raw)
    }
    fn retire(&mut self, id: u64) -> Result<()> {
        self.view.retire(id)
    }
}
impl OwnerKeyIo for KeyView<'_, '_> {
    fn count(&mut self, key: &str, n: u64) {
        self.view.count(key, n);
    }
    fn batch_clear(&mut self) -> Result<()> {
        scratch::clear(self.view)
    }
    fn batch_get(&mut self, key: &[u8]) -> Result<Option<Vec<u8>>> {
        scratch::get(self.view, key)
    }
    fn batch_put(&mut self, key: &[u8], value: &[u8]) -> Result<()> {
        scratch::put(self.view, key, value)
    }
    fn batch_remove(&mut self, key: &[u8]) -> Result<()> {
        scratch::remove(self.view, key)
    }
    fn batch_seek(
        &mut self,
        prefix: &[u8],
        after: Option<&[u8]>,
    ) -> Result<Option<(Vec<u8>, Vec<u8>)>> {
        scratch::seek(self.view, prefix, after)
    }
    fn owner_key(&mut self, id: OwnerId) -> Result<Vec<u8>> {
        self.cache.owner_bytes(self.compact, self.view, self.keys.as_ref(), id)
    }
    fn writer_owner_key_shared(&mut self, id: OwnerId) -> Option<Result<Arc<[u8]>>> {
        if !self.cache.shares_writer_owners() { return None; }
        Some(self.cache.owner_bytes_shared(self.compact, self.view, self.keys.as_ref(), id))
    }
    fn owner_id(&mut self, digest: &[u8; 32]) -> Result<OwnerId> {
        self.cache.owner_id(self.compact, self.view, self.keys.as_ref(), digest)
    }
    fn value_id(&mut self, term: u64, digest: &[u8; 32]) -> Result<ValueId> {
        self.cache
            .value_id(self.compact, self.view, self.terms, term, digest)
    }
    fn value_hash(&mut self, term: u64, id: ValueId) -> Result<[u8; 32]> {
        self.cache
            .value_hash(self.compact, self.view, self.terms, self.targets, term, id)
    }
    fn validate_term(&mut self, term: u64) -> Result<()> {
        self.cache
            .validate_term(self.compact, self.view, self.terms, term)
    }
    fn retain_owner_key(&mut self, digest: [u8; 32], raw: &[u8]) -> Result<()> {
        self.cache.retain_owner_key(self.compact, self.view, self.keys, digest, raw)
    }
}
fn term(view: &mut View<'_>, state: &TemporalState, key: &[Value]) -> Result<Option<u64>> {
    let raw = model::encode_key(key)?;
    if let Some(value) = pages::get(view, state.terms.as_ref(), &raw)? {
        let bytes: [u8; 8] = value
            .try_into()
            .map_err(|_| "temporal term catalogue value differs")?;
        let id = u64::from_be_bytes(bytes);
        if id == 0 || id >= state.next_term {
            return Err("temporal term ID is outside its allocator".into());
        }
        return Ok(Some(id));
    }
    Ok(None)
}
fn target_identity(
    view: &mut View<'_>,
    state: &TemporalState,
    digest: &[u8; 32],
) -> Result<Vec<Value>> {
    let raw = pages::get(view, state.targets.as_ref(), digest)?
        .ok_or("temporal head target is absent")?;
    if hash(&raw) != *digest {
        return Err("temporal head target digest differs".into());
    }
    let identity = model::decode_key(&raw)?;
    if identity.len() != 6 || !natural(&identity[5]) {
        return Err("temporal head target shape differs".into());
    }
    owner_check(&identity[..5], &state.project_id)?;
    Ok(identity)
}
pub(super) fn protects_occurrence(
    view: &mut View<'_>,
    state: &TemporalState,
    identity: &[Value],
) -> Result<bool> {
    let raw = model::encode_key(identity)?;
    let digest = hash(&raw);
    match pages::get(view, state.targets.as_ref(), &digest)? {
        Some(found) => {
            if found != raw {
                return Err("historical head target collision".into());
            }
            Ok(true)
        }
        None => Ok(false),
    }
}
pub(super) fn immutable_source(source: &SourceBlock) -> Result<Vec<u8>> {
    let mut source = source.clone();
    let strip = |value: &mut Value| -> Result<()> {
        let object = value
            .as_object_mut()
            .ok_or("source selection qualifications must be an object")?;
        object.remove("selected_at_commit");
        object.remove("retired_at_commit");
        Ok(())
    };
    strip(&mut source.metadata)?;
    for (_, _, value) in source
        .ordinary_retained
        .iter_mut()
        .chain(source.ordinary_current.iter_mut())
    {
        strip(
            value
                .get_mut("metadata")
                .ok_or("ordinary source qualification metadata is absent")?,
        )?;
    }
    encode(&source)
}
fn get(
    view: &mut View<'_>,
    state: &mut TemporalState,
    cut: u64,
    term_id: u64,
    owner: &[u8],
) -> Result<Option<temporal::Row>> {
    let mut io=KeyView{view,keys:&mut state.owner_keys,compact:&mut state.compact,cache:ReadCache::default(),terms:state.terms.as_ref(),targets:state.targets.as_ref()};
    let mut reader=segment::Reader::new(&mut io,&state.tree,state.posting_segments.as_ref(),cut)?;
    let row=reader.get(term_id,owner)?;let loads=reader.finish()?;drop(io);
    view.count("temporal_body_loads",loads);
    Ok(row)
}
fn seek(
    view: &mut View<'_>,
    state: &mut TemporalState,
    cut: u64,
    term_id: u64,
    owner: Option<&[u8]>,
    strict: bool,
) -> Result<Option<temporal::Row>> {
    let mut io=KeyView{view,keys:&mut state.owner_keys,compact:&mut state.compact,cache:ReadCache::default(),terms:state.terms.as_ref(),targets:state.targets.as_ref()};
    let mut reader=segment::Reader::new(&mut io,&state.tree,state.posting_segments.as_ref(),cut)?;
    let row=reader.seek(term_id,owner,strict)?;let loads=reader.finish()?;drop(io);
    view.count("temporal_body_loads",loads);
    Ok(row)
}
/// Small-call compatibility wrapper; the serving path streams owner transitions.
pub(super) fn advance(
    view: &mut View<'_>,
    state: &mut TemporalState,
    cut: u64,
    owners: &[OwnerTransition],
) -> Result<()> {
    let mut owners = owners.iter();
    advance_stream(view, state, cut, |_| Ok(owners.next().cloned()))
}
pub(super) fn advance_stream(
    view: &mut View<'_>,
    state: &mut TemporalState,
    cut: u64,
    mut next: impl FnMut(&mut View<'_>) -> Result<Option<OwnerTransition>>,
) -> Result<()> {
    // Bounded membership planning falls back to TEMP for a larger cut.
    // The caller still performs the complete cut in one callback/transaction;
    // interruption, duration and signal bounds require separate qualification.
    let mut pending = plan::Plan::new(view)?;
    while let Some(owner) = next(view)? {
        pending.push(state, &owner)?;
    }
    apply_planned(view, state, cut, pending)
}
fn apply_planned(
    view: &mut View<'_>,
    state: &mut TemporalState,
    cut: u64,
    pending: plan::Plan,
) -> Result<()> {
    // seal authenticates and extends both append-only dictionaries. Their
    // incoming bounds identify keys that cannot occur anywhere at cut-1.
    let prior_next_term = state.next_term;
    let prior_next_owner = state.compact.owners.next_id;
    let (prepared, mut cursor) = pending.seal(view, state)?;
    if let Some(mut history)=state.posting_segments.take(){
        let changed = segment::write(
            view, state, &mut history, cut, cursor, prior_next_term, prior_next_owner, &prepared.heads,
        );
        state.posting_segments=Some(history);
        changed?;
        return prepared.close();
    }
    state.tree = temporal::apply_stream(
        &mut KeyView {
            view,
            keys: &mut state.owner_keys,
            compact: &mut state.compact,
            cache: ReadCache::for_writer(),
            terms: state.terms.as_ref(),
            targets: state.targets.as_ref(),
        },
        &state.tree,
        cut,
        |_| cursor.next(),
    )?;
    drop(cursor);
    prepared.close()
}

impl State {
    pub(super) fn import_temporal_events(&mut self, db: Db, request: &Value) -> Result<Value> {
        let result = (|| {
            let stage = self.stage.as_ref().ok_or("no temporal import stage")?;
            Self::stage_check(db, stage)?;
            let spec = stage
                .temporal_import
                .as_ref()
                .ok_or("import did not bind a temporal source history")?;
            let object = request
                .as_object()
                .ok_or("temporal event batch must be an object")?;
            if object.len() != 2 || !object.contains_key("action") {
                return Err("temporal event batch shape differs".into());
            }
            let events = request["events"]
                .as_array()
                .filter(|events| events.len() <= 4096)
                .ok_or("temporal event batch exceeds 4096 events")?;
            for event in events {
                let event = event
                    .as_object()
                    .ok_or("temporal event must be an object")?;
                if event.keys().map(String::as_str).collect::<BTreeSet<_>>()
                    != ["cut", "owner", "revision"].into_iter().collect()
                {
                    return Err("temporal event shape differs".into());
                }
                let cut = event["cut"]
                    .as_u64()
                    .filter(|cut| *cut <= spec.source_cut)
                    .ok_or("temporal import event is outside its authenticated source horizon")?;
                let owner = event["owner"]
                    .as_array()
                    .ok_or("temporal event owner must be an array")?;
                owner_check(owner, &spec.project_id)?;
                let revision = &event["revision"];
                if !revision.is_null() && !natural(revision) {
                    return Err("temporal event revision is not natural or null".into());
                }
                // Exact duplicates are rejected as well: coverage is one owner
                // final selection per scientific cut, not an idempotent guess.
                db.execute_exact(
                    "INSERT INTO temp.rhx_temporal_events VALUES(?,?,?)",
                    &[
                        Bind::Int(cut),
                        Bind::Blob(&model::encode_key(owner)?),
                        Bind::Blob(&encode(revision)?),
                    ],
                    1,
                )?;
            }
            Ok(json!({"events_staged":events.len()}))
        })();
        if result.is_err() {
            if let Some(stage) = self.stage.as_mut() {
                stage.poisoned = true;
            }
        }
        result
    }
    /// A fresh Store starts at cut zero. The retained-import path separately
    /// records its successor introduction after replaying the original history.
    pub(super) fn initialize_empty_project(&mut self, db: Db, request: &Value) -> Result<Value> {
        let project_id = request.get("project_id").and_then(Value::as_str)
            .filter(|id| !id.is_empty() && id.trim() == *id)
            .ok_or("native genesis requires an exact project identity")?;
        if request.as_object().map(|fields| fields.len()) != Some(2) {
            return Err("native genesis accepts only action and project_id".into());
        }
        if !db.in_transaction() || self.stage.is_some() || self.bulk_driver.is_some() || self.bulk_assembly.is_some() {
            return Err("native genesis requires a fresh explicit Store transaction".into());
        }
        // These unconditional CREATEs reject a previously initialized database.
        Self::configure_schema(db)?;
        self.begin_stage(db, None)?;
        let result = (|| {
            let stage = self.stage.as_mut().ok_or("native genesis stage absent")?;
            let (view, mut state) = create_empty_temporal(db, &mut stage.next_page, &mut self.metrics, project_id)?;
            drop(view);
            let segmented=stage.manifest.profile==self.profile;
            if segmented{bind_fresh_posting_base(&mut state)?}
            stage.manifest.next_page = stage.next_page;
            stage.manifest.temporal = Some(state);
            if segmented{engine_posting_segments::bind_fresh_ordinary(&mut stage.manifest,0)?;}
            serde_json::to_value(stage.manifest.descriptor()?).map_err(|e| e.to_string())
        })();
        if result.is_err() {
            if let Some(stage) = self.stage.as_mut() {
                stage.poisoned = true;
            }
        }
        result
    }
    pub(super) fn finish_temporal_import(&mut self, db: Db) -> Result<Value> {
        let result = (|| {
            let stage = self.stage.as_mut().ok_or("no temporal import stage")?;
            Self::stage_check(db, stage)?;
            let spec = stage
                .temporal_import
                .clone()
                .ok_or("temporal import is not pending")?;
            let (mut view, mut state) = create_empty_temporal(
                db, &mut stage.next_page, &mut self.metrics, &spec.project_id,
            )?;
            let mut events = db.prepare(
                "SELECT cut,owner,revision FROM temp.rhx_temporal_events ORDER BY cut,owner",
                &[],
            )?;
            let mut cut = None;
            let mut pending = Some(plan::Plan::new(&mut view)?);
            let flush = |view: &mut View<'_>,
                         state: &mut TemporalState,
                         cut: u64,
                         pending: plan::Plan|
             -> Result<()> {
                if cut == 0 {
                    let (prepared, mut cursor) = pending.seal(view, state)?;
                    // Retire the empty constructor's authenticated maps/body;
                    // the streamed replacement remains in this same transaction.
                    retire_empty_tree(view, state)?;
                    state.tree = temporal::create_with_genesis_stream(
                        &mut KeyView {
                            view,
                            keys: &mut state.owner_keys,
                            compact: &mut state.compact,
                            cache: ReadCache::default(),
                            terms: state.terms.as_ref(),
                            targets: state.targets.as_ref(),
                        },
                        temporal::Config::default(),
                        |_| {
                            cursor
                                .next()?
                                .map(|row| {
                                    if row.expected.is_some() || row.new.is_none() {
                                        return Err(
                                            "temporal genesis contains a withdrawal/predecessor"
                                                .into(),
                                        );
                                    }
                                    Ok(temporal::Row {
                                        term: row.term,
                                        owner: row.owner,
                                        value: row.new.unwrap(),
                                    })
                                })
                                .transpose()
                        },
                    )?;
                    drop(cursor);
                    prepared.close()?;
                } else {
                    apply_planned(view, state, cut, pending)?;
                }
                Ok(())
            };
            while events.step()? {
                let event_cut = events.integer(0)?;
                if cut.is_some_and(|old| old != event_cut) {
                    flush(
                        &mut view,
                        &mut state,
                        cut.unwrap(),
                        pending.take().ok_or("temporal cut plan absent")?,
                    )?;
                    pending = Some(plan::Plan::new(&mut view)?);
                }
                cut = Some(event_cut);
                let owner = model::decode_key(&events.blob(1)?)?;
                owner_check(&owner, &spec.project_id)?;
                let selected: Value = crate::strict_json::value(&events.blob(2)?)?;
                let after = (!selected.is_null()).then_some(selected);
                let head_id = term(&mut view, &state, &head_term(&owner))?;
                let previous_cut = state.tree.latest_cut;
                let prior = if let Some(id) = head_id {
                    get(&mut view, &mut state, previous_cut, id, &one_owner(&owner)?)?
                } else {
                    None
                };
                let before = prior
                    .map(|r| {
                        target_identity(&mut view, &state, &r.value)
                            .map(|identity| identity[5].clone())
                    })
                    .transpose()?;
                let binding = |view: &mut View<'_>,
                               revision: &Option<Value>|
                 -> Result<Option<Binding>> {
                    revision
                        .as_ref()
                        .map(|revision| {
                            let binding = view
                                .binding(
                                    &stage.manifest,
                                    &[owner.as_slice(), &[revision.clone()]].concat(),
                                )?
                                .ok_or("temporal event selects an absent imported occurrence")?;
                            if !binding.retained && !binding.current {
                                return Err("temporal event selects an inactive occurrence".into());
                            }
                            let source = view.source(&binding)?;
                            let origin = source.metadata["origin_commit"]
                                .as_u64()
                                .ok_or("temporal occurrence origin is invalid")?;
                            if origin > event_cut {
                                return Err(
                                    "temporal event selects a not-yet-created occurrence".into()
                                );
                            }
                            Ok(binding)
                        })
                        .transpose()
                };
                let before_binding = binding(&mut view, &before)?;
                let after_binding = binding(&mut view, &after)?;
                let transition = OwnerTransition {
                    owner,
                    before,
                    after,
                    before_facts: view.facts(before_binding.as_ref())?,
                    after_facts: view.facts(after_binding.as_ref())?,
                };
                pending
                    .as_mut()
                    .ok_or("temporal cut plan absent")?
                    .push(&state, &transition)?;
            }
            drop(events);
            if let Some(cut) = cut {
                flush(
                    &mut view,
                    &mut state,
                    cut,
                    pending.take().ok_or("temporal cut plan absent")?,
                )?;
            }
            if state.tree.latest_cut < spec.source_cut {
                advance(&mut view, &mut state, spec.source_cut, &[])?;
            }
            verify_current_endpoint(&mut view, &stage.manifest, &mut state)?;
            advance(&mut view, &mut state, spec.target_cut, &[])?;
            close_legacy_save_scratch(view.db)?;
            drop(view);
            stage.manifest.temporal = Some(state);
            if stage.manifest.profile == self.profile {
                bind_rebuilt_postings(&mut stage.manifest, spec.target_cut)?;
            }
            stage.manifest.next_page = stage.next_page;
            stage.temporal_import = None;
            serde_json::to_value(stage.manifest.descriptor()?).map_err(|e| e.to_string())
        })();
        if result.is_err() {
            if let Some(stage) = self.stage.as_mut() {
                stage.poisoned = true;
            }
        }
        result
    }
}
fn retire_empty_tree(view: &mut View<'_>, state: &TemporalState) -> Result<()> {
    let mut ids = BTreeSet::new();
    for root in [&state.tree.directory, &state.tree.roots_at_cut] {
        pages::audit(
            view,
            root.as_ref(),
            &mut ids,
            MAX_AUDIT_PAGES,
            &mut |_, _| Ok(()),
        )?;
    }
    ids.insert(state.tree.current_root);
    for id in ids {
        view.retire(id)?;
    }
    Ok(())
}
fn verify_current_endpoint(
    view: &mut View<'_>,
    manifest: &Manifest,
    state: &mut TemporalState,
) -> Result<()> {
    let mut expected = 0u64;
    let mut lower = None;
    while let Some((key, raw)) = pages::seek(
        view,
        manifest.roots["heads"].as_ref(),
        lower.as_deref(),
        false,
        lower.is_some(),
    )? {
        let owner = model::decode_key(&key)?;
        owner_check(&owner, &state.project_id)?;
        let head: Value = crate::strict_json::value(&raw)?;
        let id = term(view, state, &head_term(&owner))?
            .ok_or("imported current head has no temporal term")?;
        let cut = state.tree.latest_cut;
        let row = get(view, state, cut, id, &one_owner(&owner)?)?
            .ok_or("explicit temporal history omits an imported current head")?;
        if target_identity(view, state, &row.value)?
            != [owner.as_slice(), &[head["revision"].clone()]].concat()
        {
            return Err("temporal history/current endpoint disagreement".into());
        }
        expected += 1;
        lower = Some(key);
    }
    let mut found = 0u64;
    let mut lower = None;
    while let Some((key, raw)) = pages::seek(
        view,
        state.terms.as_ref(),
        lower.as_deref(),
        false,
        lower.is_some(),
    )? {
        let parts = model::decode_key(&key)?;
        if parts.first() == Some(&json!("head")) {
            let id = u64::from_be_bytes(raw.try_into().map_err(|_| "temporal term ID malformed")?);
            let mut owner = None;
            let cut = state.tree.latest_cut;
            while let Some(row) = seek(view, state, cut, id, owner.as_deref(), owner.is_some())? {
                found += 1;
                owner = Some(row.owner);
            }
        }
        lower = Some(key);
    }
    if found != expected {
        return Err("temporal history has an extra selected current owner".into());
    }
    Ok(())
}
pub(super) fn info(manifest: &Manifest) -> Value {
    match &manifest.temporal {
        Some(state) => {
            json!({"enabled":true,"project_id":state.project_id,"latest_cut":state.tree.latest_cut})
        }
        None => json!({"enabled":false,"project_id":null,"latest_cut":null}),
    }
}
fn selected_binding(
    view: &mut View<'_>,
    manifest: &Manifest,
    state: &TemporalState,
    owner: &[Value],
    row: &temporal::Row,
    cut: u64,
) -> Result<(Vec<Value>, BoundSource)> {
    let identity = target_identity(view, state, &row.value)?;
    if identity[..5] != owner[..] {
        return Err("temporal selected target owner differs".into());
    }
    let selected = selected_occurrence(view, manifest, &identity, cut)?;
    Ok((identity, selected))
}
pub(super) fn selected_occurrence(
    view: &mut View<'_>, manifest: &Manifest, identity: &[Value], cut: u64,
) -> Result<BoundSource> {
    let binding = view
        .binding(manifest, identity)?
        .ok_or("historically selected native occurrence is absent")?;
    select_source_at_cut(binding, cut, |binding| view.bound_source(binding))
}
fn select_source_at_cut(
    binding: Binding, cut: u64, load: impl FnOnce(Binding) -> Result<BoundSource>,
) -> Result<BoundSource> {
    if !binding.retained && !binding.current {
        return Err("historically selected occurrence has no source custody".into());
    }
    let selected = load(binding)?;
    if selected.source.metadata["origin_commit"]
        .as_u64()
        .is_none_or(|born| born > cut)
    {
        return Err("historical head precedes its source creation".into());
    }
    Ok(selected)
}

#[cfg(test)]
#[test]
fn selected_source_preserves_custody_birth_and_exact_loaded_block() {
    let binding = Binding { source: "a".repeat(64), current: false, retained: true };
    let inactive = Binding { retained: false, ..binding.clone() };
    assert!(matches!(select_source_at_cut(inactive, 7, |_| panic!("inactive source read")),
        Err(message) if message.contains("no source custody")));
    assert!(matches!(select_source_at_cut(binding.clone(), 7, |_| Err("missing block".into())),
        Err(message) if message == "missing block"));

    for born in [json!(6), json!(7), json!(8), json!("7"), Value::Null] {
        let source = Arc::new(SourceBlock {
            r#type: "source-v2".into(), metadata: json!({"origin_commit": born}),
            fields: BTreeMap::new(), ordinary_retained: vec![], ordinary_current: vec![],
        });
        let selected = select_source_at_cut(binding.clone(), 7, |binding| {
            Ok(BoundSource { binding, source: Arc::clone(&source) })
        });
        if born == 6 || born == 7 {
            let selected = selected.unwrap();
            assert!(selected.binding == binding);
            assert!(Arc::ptr_eq(&selected.source, &source));
        } else {
            assert!(matches!(selected, Err(message) if message.contains("precedes its source creation")));
        }
    }
}

fn intersection<I: OwnerKeyIo + ?Sized>(
    reader: &mut segment::Reader<'_, I>,
    terms: &[u64],
    lower: Option<Vec<u8>>,
    strict: bool,
) -> Result<Option<Vec<u8>>> {
    intersection_seek(terms, lower, strict, |term, lower, strict| {
        reader.seek(term, lower, strict)
    })
}
fn intersection_seek(
    terms: &[u64],
    mut lower: Option<Vec<u8>>,
    mut strict: bool,
    mut seek: impl FnMut(u64, Option<&[u8]>, bool) -> Result<Option<temporal::Row>>,
) -> Result<Option<Vec<u8>>> {
    // The advancing seek has already authenticated this term's presence at the
    // new lower owner in the same immutable ReadSession. Reuse only that one
    // proof; another advance replaces it, and no proof crosses an invocation.
    let mut confirmed_term = None;
    'advance: loop {
        for (position, id) in terms.iter().enumerate() {
            if confirmed_term == Some(position) {
                continue;
            }
            let Some(row) = seek(*id, lower.as_deref(), strict)? else {
                return Ok(None);
            };
            if row.value != PRESENT {
                return Err("temporal lexical value is not presence".into());
            }
            if lower.as_ref() != Some(&row.owner) {
                if lower.as_ref().is_some_and(|old| *old >= row.owner) {
                    return Err("temporal intersection failed to advance".into());
                }
                lower = Some(row.owner);
                strict = false;
                confirmed_term = Some(position);
                continue 'advance;
            }
            if strict {
                return Err("exclusive temporal seek did not advance".into());
            }
        }
        return Ok(lower);
    }
}
#[cfg(test)]
mod intersection_tests {
    use super::*;

    type Call = (u64, Option<Vec<u8>>, bool);
    fn run(
        terms: &[u64],
        streams: &[(u64, &[u8])],
        lower: Option<&[u8]>,
        strict: bool,
    ) -> (Option<Vec<u8>>, Vec<Call>) {
        let mut calls = Vec::new();
        let result = intersection_seek(terms, lower.map(<[u8]>::to_vec), strict,
            |term, lower, strict| {
                calls.push((term, lower.map(<[u8]>::to_vec), strict));
                let owners = streams.iter().find(|(id, _)| *id == term).unwrap().1;
                Ok(owners.iter().copied().find(|owner| {
                    let key = [*owner];
                    !lower.is_some_and(|bound| key.as_slice() < bound
                        || (strict && key.as_slice() == bound))
                }).map(|owner| temporal::Row { term, owner: vec![owner], value: PRESENT }))
            }).unwrap();
        (result, calls)
    }

    #[test]
    fn temporal_intersection_single_term_does_not_repeat_its_advancing_seek() {
        for (lower, strict, wanted) in [
            (None, false, Some(b'a')),
            (Some(b"a".as_slice()), false, Some(b'a')),
            (Some(b"a".as_slice()), true, Some(b'b')),
            (Some(b"c".as_slice()), true, None),
        ] {
            let (result, calls) = run(&[1], &[(1, b"abc")], lower, strict);
            assert_eq!(result, wanted.map(|owner| vec![owner]));
            assert_eq!(calls.len(), 1);
            assert_eq!(calls[0], (1, lower.map(<[u8]>::to_vec), strict));
        }
    }

    #[test]
    fn temporal_intersection_replaces_proof_on_advance_and_checks_every_other_term() {
        let (result, calls) = run(&[1, 2, 3], &[(1, b"ac"), (2, b"bc"), (3, b"c")], None, false);
        assert_eq!(result, Some(b"c".to_vec()));
        assert_eq!(calls, vec![
            (1, None, false),
            (2, Some(b"a".to_vec()), false),
            (1, Some(b"b".to_vec()), false),
            (2, Some(b"c".to_vec()), false),
            (3, Some(b"c".to_vec()), false),
        ]);
        assert_eq!(run(&[1, 2], &[(1, b"ac"), (2, b"bd")], None, false).0, None);
        assert_eq!(run(&[1, 2], &[(1, b"a"), (2, b"")], None, false).0, None);
        assert_eq!(run(&[1, 2], &[(1, b"ac"), (2, b"bc")], Some(b"c"), true).0, None);
    }

    #[test]
    fn temporal_intersection_preserves_presence_progress_and_seek_errors() {
        let row = |owner, value| temporal::Row { term: 1, owner: vec![owner], value };
        for lower in [None, Some(b"a".to_vec())] {
            assert_eq!(intersection_seek(&[1], lower, false,
                |_, _, _| Ok(Some(row(b'a', [0; 32])))).unwrap_err(),
                "temporal lexical value is not presence");
        }
        assert_eq!(intersection_seek(&[1, 2], None, false,
            |term, _, _| Ok(Some(temporal::Row {
                term, owner: b"a".to_vec(), value: if term == 1 { PRESENT } else { [0; 32] },
            }))).unwrap_err(), "temporal lexical value is not presence");
        assert_eq!(intersection_seek(&[1], Some(b"b".to_vec()), true,
            |_, _, _| Ok(Some(row(b'b', PRESENT)))).unwrap_err(),
            "exclusive temporal seek did not advance");
        assert_eq!(intersection_seek(&[1], Some(b"b".to_vec()), false,
            |_, _, _| Ok(Some(row(b'a', PRESENT)))).unwrap_err(),
            "temporal intersection failed to advance");
        assert_eq!(intersection_seek(&[1], None, false,
            |_, _, _| Err("fixture seek failure".into())).unwrap_err(),
            "fixture seek failure");
    }
}
struct ReadRequest {
    lexical: bool,
    directory: Vec<Value>,
    cut: u64,
    limit: usize,
    after: Option<Vec<Value>>,
}

// Both latest-current and historical selection enter through these same
// temporal admission guards. The ordinary current maps are an endpoint index,
// not permission to serve an arbitrary older cut or another project.
fn read_request(manifest: &Manifest, request: &Value) -> Result<ReadRequest> {
    let state = manifest
        .temporal
        .as_ref()
        .ok_or("native descriptor has no completed temporal source history")?;
    let lexical = request["op"] == "search_field_at_cut";
    let directory = array(
        request,
        if lexical {
            "directory_prefix"
        } else {
            "directory"
        },
    )?;
    validate_directory(&directory, lexical)?;
    if directory[3] != "current_at_cut" || (!lexical && directory[0] != "owner_inventory") {
        return Err(
            "temporal read requires current-at-cut owner inventory or lexical directory".into(),
        );
    }
    if directory[1] != state.project_id {
        return Err("temporal query project differs".into());
    }
    let cut = request[if lexical {
        "origin_commit_at_most"
    } else {
        "cut"
    }]
    .as_u64()
    .filter(|cut| *cut <= state.tree.latest_cut)
    .ok_or("temporal query cut is outside its authenticated horizon")?;
    let limit = read_limit(request)?;
    let after = optional_array(request, "after")?;
    if let Some(key) = &after {
        if key.len() != 3 || !key[0].is_string() || !key[1].is_string() || !natural(&key[2]) {
            return Err("temporal continuation shape differs".into());
        }
    }
    Ok(ReadRequest { lexical, directory, cut, limit, after })
}

pub(super) fn latest_search_cut(manifest: &Manifest, request: &Value) -> Result<Option<u64>> {
    let selected = read_request(manifest, request)?;
    Ok((selected.lexical && selected.cut == manifest.temporal.as_ref().unwrap().tree.latest_cut)
        .then_some(selected.cut))
}

pub(super) fn read_at_cut(
    view: &mut View<'_>,
    manifest: &Manifest,
    folder: &model::Folder,
    request: &Value,
) -> Result<Value> {
    let ReadRequest { lexical, directory, cut, limit, mut after } = read_request(manifest, request)?;
    let state = manifest.temporal.as_ref().unwrap().clone();
    let kind = &directory[5];
    if let Some(key) = &after {
        if model::encode_key(&[key[0].clone()])? > model::encode_key(&[kind.clone()])? {
            return Ok(page_result(Vec::new(), limit));
        }
        if key[0] != *kind {
            after = None;
        }
    }
    let scope = vec![
        directory[1].clone(),
        directory[2].clone(),
        directory[4].clone(),
        kind.clone(),
    ];
    let representative = [scope.as_slice(), &[json!("")]].concat();
    let Some(head) = term(view, &state, &head_term(&representative))? else {
        return Ok(page_result(Vec::new(), limit));
    };
    let mut lower = after
        .as_ref()
        .map(|key| model::encode_key(&[key[1].clone()]))
        .transpose()?;
    let mut strict = false;
    let mut result = Vec::new();
    let mut terms = Vec::new();
    let mut query = String::new();
    if lexical {
        query = folder.fold(
            request["query"]
                .as_str()
                .ok_or("temporal lexical query must be text")?,
        );
        let chars = query.chars().collect::<Vec<_>>();
        if chars.is_empty() {
            return Err("empty temporal lexical query".into());
        }
        let grams = chars
            .windows(chars.len().min(3))
            .map(|span| span.iter().collect::<String>())
            .collect::<BTreeSet<_>>();
        for gram in grams {
            let Some(id) = term(
                view,
                &state,
                &lexical_term(&representative, directory[6].as_str().unwrap(), &gram),
            )?
            else {
                return Ok(page_result(Vec::new(), limit));
            };
            terms.push(id);
        }
    }
    // One held native read owns all temporal residency. Keep the immutable
    // manifest/dictionary roots separate from the mutable-reference IO adapter;
    // neither the context nor any cached assertion survives this read call.
    let mut owner_keys = state.owner_keys.clone();
    let mut compact = state.compact.clone();
    let mut key_view = KeyView {
        view,
        keys: &mut owner_keys,
        compact: &mut compact,
        cache: ReadCache::default(),
        terms: state.terms.as_ref(),
        targets: state.targets.as_ref(),
    };
    let mut reader = segment::Reader::new(&mut key_view, &state.tree, state.posting_segments.as_ref(), cut)?;
    while result.len() <= limit {
        let owner_key = if lexical {
            intersection(&mut reader, &terms, lower.clone(), strict)?
        } else {
            reader.seek(head, lower.as_deref(), strict)?.map(|r| r.owner)
        };
        let Some(owner_key) = owner_key else {
            break;
        };
        let decoded = model::decode_key(&owner_key)?;
        if decoded.len() != 1 || !decoded[0].is_string() {
            return Err("temporal owner key is not one canonical identity".into());
        }
        let owner = [scope.as_slice(), decoded.as_slice()].concat();
        let row = reader.get(head, &owner_key)?
            .ok_or("temporal membership has no selected head")?;
        let (identity, selected) = selected_binding(reader.io()?.view, manifest, &state, &owner, &row, cut)?;
        let posting = vec![kind.clone(), identity[4].clone(), identity[5].clone()];
        let is_after = after
            .as_ref()
            .map(|after| {
                model::encode_key(&posting).and_then(|key| Ok(key > model::encode_key(after)?))
            })
            .transpose()?
            .unwrap_or(true);
        if is_after {
            if lexical {
                if let Some(row) = reader.io()?.view.matched_posting(
                    &selected,
                    posting,
                    directory[6].as_str().unwrap(),
                    &query,
                    &json!(cut),
                )? {
                    result.push(row);
                }
            } else {
                let value = selected.source
                    .ordinary_retained
                    .first()
                    .ok_or("historical selected source has no qualified inventory")?
                    .2
                    .clone();
                result.push(json!({"key":posting,"value":value}));
            }
        }
        lower = Some(owner_key);
        strict = true;
    }
    let loads = reader.finish()?;
    drop(key_view);
    view.count("temporal_body_loads", loads);
    Ok(page_result(result, limit))
}

/// Explicit qualification audit, never performed on an ordinary save/query.
/// It proves index relations; Store's independently authenticated event oracle
/// still owns the claim that the complete scientific selection history agrees.
pub(super) fn audit(
    view: &mut View<'_>,
    manifest: &Manifest,
    visited: &mut BTreeSet<u64>,
) -> Result<Option<Value>> {
    audit_work::audit(view, manifest, visited)
}
fn hex(raw: &[u8]) -> String {
    raw.iter().map(|byte| format!("{byte:02x}")).collect()
}
pub(super) fn audit_export(
    view: &mut View<'_>,
    manifest: &Manifest,
    request: &Value,
) -> Result<Value> {
    let mut state = manifest
        .temporal
        .clone()
        .ok_or("native descriptor has no temporal history")?;
    let limit = read_limit(request)?;
    if request["op"] == "audit_temporal_fragments" {
        if let (Some(history), Some(cursor)) = (&state.posting_segments, request["after"].as_array()) {
            if cursor.first().and_then(Value::as_str) == Some("posting_segments") {
                return audit_work::export_postings(view, manifest, &state, history, cursor, limit);
            }
        }
        let after = match request.get("after") {
            None | Some(Value::Null) => None,
            Some(value) => {
                let pair = value
                    .as_array()
                    .filter(|a| a.len() == 2)
                    .ok_or("temporal fragment cursor must be [page,row]")?;
                Some((
                    pair[0].as_u64().ok_or("temporal page cursor differs")?,
                    usize::try_from(pair[1].as_u64().ok_or("temporal row cursor differs")?)
                        .map_err(|_| "temporal cursor exceeds usize")?,
                ))
            }
        };
        let (rows, next) = temporal::export_fragments(
            &mut KeyView {
                view,
                keys: &mut state.owner_keys,
                compact: &mut state.compact,
                cache: ReadCache::default(),
                terms: state.terms.as_ref(),
                targets: state.targets.as_ref(),
            },
            &state.tree,
            after,
            limit,
        )?;
        if let Some(history) = &state.posting_segments {
            return audit_work::finish_base_page(view, manifest, &state, history, rows, next, limit);
        }
        let items=rows.into_iter().map(|row|Ok(json!({"page_id":row.page_id,"term":row.term,"owner":model::decode_key(&row.owner)?,"born":row.born,"end":if row.end==temporal::OPEN_END{Value::Null}else{json!(row.end)},"value":hex(&row.value)}))).collect::<Result<Vec<_>>>()?;
        return Ok(json!({"items":items,"next_after":next,"has_more":next.is_some()}));
    }
    let terms = request["op"] == "audit_temporal_terms";
    if !terms && request["op"] != "audit_temporal_targets" {
        return Err("unknown temporal audit export".into());
    }
    let after = optional_array(request, "after")?;
    let after = after
        .map(|key| {
            if terms {
                model::encode_key(&key)
            } else {
                if key.len() != 1 {
                    return Err("temporal target continuation shape differs".into());
                }
                let digest = key[0]
                    .as_str()
                    .filter(|s| is_digest(s))
                    .ok_or("temporal target continuation digest differs")?;
                (0..32)
                    .map(|i| {
                        u8::from_str_radix(&digest[i * 2..i * 2 + 2], 16)
                            .map_err(|_| "temporal digest differs".into())
                    })
                    .collect()
            }
        })
        .transpose()?;
    let root = if terms { &state.terms } else { &state.targets };
    let mut rows = Vec::new();
    let mut bytes = 0usize;
    let exhausted = pages::visit_after(
        view,
        root.as_ref(),
        after.as_deref(),
        &mut |key, value| {
            let row = if terms {
                json!({"key":model::decode_key(key)?,"value":u64::from_be_bytes(value.try_into().map_err(|_|"temporal term width differs")?)})
            } else {
                json!({"key":[hex(key)],"value":model::decode_key(value)?})
            };
            let size = encode(&row)?.len();
            if rows.len() >= limit || bytes + size > 8 * 1024 * 1024 {
                return Ok(false);
            }
            bytes += size;
            rows.push(row);
            Ok(true)
        },
    )?;
    let next = if exhausted {
        Value::Null
    } else {
        rows.last()
            .ok_or("temporal audit row exceeds output bound")?["key"]
            .clone()
    };
    Ok(json!({"items":rows,"next_after":next,"has_more":!exhausted}))
}
