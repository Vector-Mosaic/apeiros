//! Streamed ordinary-save application on the caller's existing Store transaction.
//!
//! This is not the bulk builder and does not commit. Its cursors and TEMP plans
//! are an intra-transaction continuation; process loss still rolls back the
//! ordinary scientific save. The Stage owner poisons the Stage on any error.
//! Immutable positive references are fully propagated before fact consumption;
//! negative references follow all ordinary and temporal consumers.
//! Planning has bounded record/chunk steps. Coalesced role publication and
//! whole-cut temporal apply are bounded-memory single callbacks, not qualified
//! wall-time bounds. Each role seals before its dependent successor phase.
use super::save_refs::ReferenceFrontier;
use super::engine_posting_segments::PostingIdentity;
use super::*;
use crate::native_save_scratch::{AssignmentMap, ChangeMap, Facts};

const PROFILE: &str = "rhx-save-apply-v1";
const SOURCES: &[u8] = b"save.content.sources";
const INPUT_ACTIONS: &[u8] = b"save.content.actions";
const USED: &[u8] = b"save.apply.used";
const ACTIONS: &[u8] = b"save.apply.actions";
const BINDINGS: &[u8] = b"save.apply.bindings";
const HEADS: &[u8] = b"save.apply.heads";
const TARGETS: &[u8] = b"save.apply.targets";
const ORDINARY: &[u8] = b"save.apply.ordinary";
const CURRENT: &[u8] = b"save.apply.current";
const EVENTS: &[u8] = b"save.apply.events";
const FACT_SOURCES: &[u8] = b"save.apply.fact-sources";
const FACT_RESULTS: &[u8] = b"save.apply.fact-results";
const FACT_COMPLETE: &[u8] = b"save.apply.fact-complete";
const EMPTY_FACTS: &[u8] = b"save.facts.empty";
// Rows contain fixed-size combinations of existing ordinary-page identities,
// bindings and qualifications, never source text or positional inventories.
const PLAN_ROW_BYTES: usize = 4 * pages::MAX_VALUE_BYTES + 4096;
const FACT_BATCH: usize = 256;
const EDIT_BATCH: usize = 128;

fn fail(message: &str) -> String {
    format!("native save apply: {message}")
}

#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct PreparedSource {
    identity: Vec<Value>,
    digest: String,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct InputAction {
    source: u64,
    action: String,
}
#[derive(Clone, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct PlannedAction {
    identity: Vec<Value>,
    removed: BTreeMap<String, String>,
    added: BTreeMap<String, String>,
}
#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct BindingChange {
    identity: Vec<Value>,
    before: Option<Binding>,
    after: Option<Binding>,
}
#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct HeadChange {
    owner: Vec<Value>,
    before: Option<Value>,
    after: Option<Value>,
    before_binding: Option<Binding>,
    after_binding: Option<Binding>,
}
#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct EventTarget {
    identity: Vec<Value>,
    old_current: Option<Binding>,
    old_previous: Option<Binding>,
    new_current: Option<Binding>,
    new_previous: Option<Binding>,
}
#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Neighbor {
    identity: Vec<Value>,
    bound: Vec<u8>,
    reverse: bool,
}
#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct OwnerScan {
    revision: Option<Value>,
    after: Vec<u8>,
}
#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct FactBuild {
    source: String,
    namespace: Vec<u8>,
    fields: Vec<(String, String)>,
    field: usize,
    after: Option<Vec<u8>>,
}
#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
enum Phase {
    Sources,
    Actions,
    UsedSources,
    Plan,
    PositiveRefs,
    OldSuccessors,
    OldTargets,
    OldHeads,
    Occurrences,
    NewHeads,
    NewTargets,
    BuildFacts,
    Current,
    Events,
    Ordinary,
    Temporal,
    NegativeRefs,
    Cleanup,
    Done,
}
impl Phase {
    fn metric_name(&self) -> &'static str {
        match self {
            Self::Sources => "save_apply_sources",
            Self::Actions => "save_apply_actions",
            Self::UsedSources => "save_apply_used_sources",
            Self::Plan => "save_apply_plan",
            Self::PositiveRefs => "save_apply_positive_refs",
            Self::OldSuccessors => "save_apply_old_successors",
            Self::OldTargets => "save_apply_old_targets",
            Self::OldHeads => "save_apply_old_heads",
            Self::Occurrences => "save_apply_occurrences",
            Self::NewHeads => "save_apply_new_heads",
            Self::NewTargets => "save_apply_new_targets",
            Self::BuildFacts => "save_apply_build_facts",
            Self::Current => "save_apply_current",
            Self::Events => "save_apply_events",
            Self::Ordinary => "save_apply_ordinary",
            Self::Temporal => "save_apply_temporal",
            Self::NegativeRefs => "save_apply_negative_refs",
            Self::Cleanup => "save_apply_cleanup",
            Self::Done => "save_apply_done",
        }
    }
}

#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct SaveApply {
    profile: String,
    project: Option<String>,
    cut: Option<u64>,
    source_count: u64,
    action_count: u64,
    phase: Phase,
    ordinal: u64,
    after: Option<Vec<u8>>,
    active: Option<Vec<u8>>,
    neighbor: Option<Neighbor>,
    owner_scan: Option<OwnerScan>,
    fact_build: Option<FactBuild>,
    fact_after: Option<(String, String)>,
    positive: ReferenceFrontier,
    negative: ReferenceFrontier,
    processed: u64,
    poisoned: bool,
}

fn get_raw(view: &View<'_>, namespace: &[u8], key: &[u8]) -> Result<Option<Vec<u8>>> {
    let mut query = view.db.prepare(
        "SELECT length(value),value FROM temp.rhx_save_scratch WHERE namespace=? AND key=?",
        &[Bind::Blob(namespace), Bind::Blob(key)],
    )?;
    if !query.step()? {
        return Ok(None);
    }
    if query.integer(0)? > PLAN_ROW_BYTES as u64 {
        return Err(fail("plan row exceeds its physical envelope"));
    }
    let value = query.blob(1)?;
    if query.step()? {
        return Err(fail("plan lookup is not unique"));
    }
    Ok(Some(value))
}
fn get<T: for<'de> Deserialize<'de>>(
    view: &View<'_>,
    namespace: &[u8],
    key: &[u8],
) -> Result<Option<T>> {
    get_raw(view, namespace, key)?
        .map(|bytes| decode(&bytes))
        .transpose()
}
fn put_raw(view: &View<'_>, namespace: &[u8], key: &[u8], value: &[u8]) -> Result<()> {
    if key.len() > pages::MAX_KEY_BYTES || value.len() > PLAN_ROW_BYTES {
        return Err(fail("plan record exceeds its physical envelope"));
    }
    view.db.execute_exact(
        "INSERT OR REPLACE INTO temp.rhx_save_scratch(namespace,key,value) VALUES(?,?,?)",
        &[Bind::Blob(namespace), Bind::Blob(key), Bind::Blob(value)],
        1,
    )
}
fn put<T: Serialize>(view: &View<'_>, namespace: &[u8], key: &[u8], value: &T) -> Result<()> {
    put_raw(view, namespace, key, &encode(value)?)
}
fn next(
    view: &View<'_>,
    namespace: &[u8],
    after: Option<&[u8]>,
) -> Result<Option<(Vec<u8>, Vec<u8>)>> {
    let mut query = match after {
        Some(after) => view.db.prepare(
            "SELECT length(key),length(value),key,value FROM temp.rhx_save_scratch WHERE namespace=? AND key>? ORDER BY key LIMIT 1",
            &[Bind::Blob(namespace), Bind::Blob(after)],
        )?,
        None => view.db.prepare(
            "SELECT length(key),length(value),key,value FROM temp.rhx_save_scratch WHERE namespace=? ORDER BY key LIMIT 1",
            &[Bind::Blob(namespace)],
        )?,
    };
    if !query.step()? {
        return Ok(None);
    }
    if query.integer(0)? > pages::MAX_KEY_BYTES as u64 || query.integer(1)? > PLAN_ROW_BYTES as u64
    {
        return Err(fail("ordered plan record exceeds its physical envelope"));
    }
    Ok(Some((query.blob(2)?, query.blob(3)?)))
}
fn source_unreferenced(view: &mut View<'_>, digest: &str) -> Result<SourceBlock> {
    if !is_digest(digest) {
        return Err(fail("prepared source digest is malformed"));
    }
    let (bytes, _) = view.blob(digest)?;
    let source = SourceBlock::from_bytes(&bytes)?;
    if source.r#type != "source-v2" || source.fields.len() != 4 {
        return Err(fail("prepared source shape differs"));
    }
    Ok(source)
}
fn retained(value: &Option<Binding>) -> Option<Binding> {
    value.as_ref().filter(|b| b.retained).cloned()
}
fn retained_changed(change: &BindingChange) -> bool {
    retained(&change.before).as_ref().map(|b| &b.source)
        != retained(&change.after).as_ref().map(|b| &b.source)
}
fn fact_source(view: &View<'_>, binding: Option<&Binding>) -> Result<()> {
    if let Some(binding) = binding {
        put_raw(view, FACT_SOURCES, binding.source.as_bytes(), &[])?;
    }
    Ok(())
}
fn fact_handle(view: &View<'_>, binding: Option<&Binding>) -> Result<Arc<Facts>> {
    let namespace = match binding {
        None => EMPTY_FACTS.to_vec(),
        Some(binding) => get::<Vec<u8>>(view, FACT_RESULTS, binding.source.as_bytes())?
            .ok_or_else(|| fail("source facts have not completed"))?,
    };
    Ok(Arc::new(Facts::open(view.db, namespace)?))
}
fn target_marker(view: &View<'_>, identity: &[Value]) -> Result<()> {
    let key = model::encode_key(identity)?;
    if get_raw(view, TARGETS, &key)?.is_none() {
        put_raw(view, TARGETS, &key, &[])?;
    }
    Ok(())
}
fn as_value<T: Serialize>(value: Option<&T>) -> Result<Option<Value>> {
    value
        .map(serde_json::to_value)
        .transpose()
        .map_err(|e| e.to_string())
}
fn active_key(state: &mut SaveApply, view: &View<'_>, namespace: &[u8]) -> Result<Option<Vec<u8>>> {
    if state.active.is_none() {
        state.active = next(view, namespace, state.after.as_deref())?.map(|r| r.0);
    }
    Ok(state.active.clone())
}
impl Neighbor {
    fn new(identity: &[Value], reverse: bool) -> Result<Self> {
        Ok(Self {
            identity: identity.to_vec(),
            bound: model::encode_key(identity)?,
            reverse,
        })
    }
    // Outer Option is completion. A skipped nonretained occurrence consumes a
    // unit; a long nonretained gap cannot become an opaque loop in one step.
    fn step(
        &mut self,
        view: &mut View<'_>,
        manifest: &Manifest,
    ) -> Result<Option<Option<(Vec<Value>, Binding)>>> {
        let row = pages::seek(
            view,
            manifest.roots["occurrences"].as_ref(),
            Some(&self.bound),
            self.reverse,
            true,
        )?;
        let Some((key, raw)) = row else {
            return Ok(Some(None));
        };
        let identity = model::decode_key(&key)?;
        if identity.len() != 6 || identity[..5] != self.identity[..5] {
            return Ok(Some(None));
        }
        let binding: Binding = decode(&raw)?;
        self.bound = key;
        if binding.retained {
            Ok(Some(Some((identity, binding))))
        } else {
            Ok(None)
        }
    }
}

impl SaveApply {
    pub(super) fn begin(
        view: &mut View<'_>,
        manifest: &Manifest,
        cut: &Value,
        source_count: u64,
        action_count: u64,
    ) -> Result<Self> {
        if !view.overlay || !view.db.in_transaction() {
            return Err(fail("requires the active staged Store transaction"));
        }
        // The same path also serves pre-temporal bounded qualification fixtures.
        // A production temporal manifest never accepts a null/missing Store cut.
        let (project, cut) = match manifest.temporal.as_ref() {
            Some(temporal) => (
                Some(temporal.project_id().to_owned()),
                Some(temporal_index::validate_store_cut(temporal, Some(cut))?),
            ),
            None if cut.is_null() => (None, None),
            None => return Err(fail("Store-cut apply requires a completed temporal import")),
        };
        for namespace in [
            USED,
            ACTIONS,
            BINDINGS,
            HEADS,
            TARGETS,
            ORDINARY,
            CURRENT,
            EVENTS,
            FACT_SOURCES,
            FACT_RESULTS,
            FACT_COMPLETE,
            EMPTY_FACTS,
        ] {
            if next(view, namespace, None)?.is_some() {
                return Err(fail("new apply plan namespace is already occupied"));
            }
        }
        Ok(Self {
            profile: PROFILE.into(),
            project,
            cut,
            source_count,
            action_count,
            phase: Phase::Sources,
            ordinal: 0,
            after: None,
            active: None,
            neighbor: None,
            owner_scan: None,
            fact_build: None,
            fact_after: None,
            positive: ReferenceFrontier::new(view, b"save.refs.positive")?,
            negative: ReferenceFrontier::new(view, b"save.refs.negative")?,
            processed: 0,
            poisoned: false,
        })
    }
    fn change_phase(&mut self, phase: Phase) {
        self.phase = phase;
        self.ordinal = 0;
        self.after = None;
        self.active = None;
        self.neighbor = None;
        self.owner_scan = None;
        self.fact_build = None;
        self.fact_after = None;
    }
    fn finish_item(&mut self, key: Vec<u8>) {
        self.after = Some(key);
        self.active = None;
        self.neighbor = None;
        self.owner_scan = None;
        self.fact_after = None;
    }
    pub(super) fn step(
        &mut self,
        view: &mut View<'_>,
        manifest: &mut Manifest,
        budget: usize,
    ) -> Result<Value> {
        if self.profile != PROFILE
            || self.poisoned
            || !(1..=4096).contains(&budget)
            || !view.overlay
            || !view.db.in_transaction()
        {
            return Err(fail("invalid or poisoned apply continuation"));
        }
        // Connection callbacks may recreate View. Never retain aggregate source
        // or fact caches across this streaming plan: its named disk facts own reuse.
        view.work = None;
        let outcome = (|| {
            for _ in 0..budget {
                if matches!(self.phase, Phase::Done) {
                    break;
                }
                self.unit(view, manifest)?;
                self.processed = self
                    .processed
                    .checked_add(1)
                    .ok_or_else(|| fail("progress counter overflow"))?;
            }
            manifest.next_page = *view.next_page;
            Ok(
                json!({"done":matches!(self.phase, Phase::Done),"phase":self.phase,"processed":self.processed,
                "source_records":self.source_count,"scope_actions":self.action_count,
                "atomic_store_transaction":true,"crash_resumable":false}),
            )
        })();
        if outcome.is_err() {
            self.poisoned = true;
        }
        outcome
    }
    fn unit(&mut self, view: &mut View<'_>, manifest: &mut Manifest) -> Result<()> {
        let metric = self.phase.metric_name();
        let page_work = matches!(self.phase, Phase::Current | Phase::Events | Phase::Ordinary | Phase::Temporal)
            .then(|| ["page_bytes_loaded", "page_bytes_staged", "page_writes_staged"].map(|name|
                (name, view.metrics.get(name).copied().unwrap_or(0))));
        let spills = page_work.as_ref().and_then(|_| view.db.cache_spill_pages());
        let started = Instant::now();
        let result = self.unit_inner(view, manifest);
        record_elapsed(view.metrics, metric, started, result.is_err());
        // Distinguish physical representation fanout from proof/cache churn.
        // Staging counts include failed partial work and are not disk IO bytes.
        if let Some(before) = page_work {
            if let Some(delta) = spills.and_then(|n| view.db.cache_spill_pages()?.checked_sub(n)) {
                view.count(&format!("{metric}_sqlite_cache_spill_pages"), delta);
            }
            for (name, previous) in before {
                let delta = view.metrics.get(name).copied().unwrap_or(0).saturating_sub(previous);
                if delta != 0 { view.count(&format!("{metric}_{name}"), delta); }
            }
        }
        result
    }
    fn unit_inner(&mut self, view: &mut View<'_>, manifest: &mut Manifest) -> Result<()> {
        match self.phase {
            Phase::Sources => self.check_source(view),
            Phase::Actions => self.resolve_action(view),
            Phase::UsedSources => {
                if self.ordinal == self.source_count {
                    self.change_phase(Phase::Plan);
                    return Ok(());
                }
                if get_raw(view, USED, &self.ordinal.to_be_bytes())?.is_none() {
                    return Err(fail("input contains an unused source record"));
                }
                self.ordinal += 1;
                Ok(())
            }
            Phase::Plan => self.plan(view, manifest),
            Phase::PositiveRefs => {
                if self.positive.step(view, 64)? {
                    self.change_phase(Phase::OldSuccessors);
                }
                Ok(())
            }
            Phase::OldSuccessors => self.old_successor(view, manifest),
            Phase::OldTargets => self.target_before(view, manifest),
            Phase::OldHeads => self.head_before(view, manifest),
            Phase::Occurrences => self.occurrence(view, manifest),
            Phase::NewHeads => self.head_after(view, manifest),
            Phase::NewTargets => self.target_after(view, manifest),
            Phase::BuildFacts => self.build_facts(view),
            Phase::Current => self.current(view, manifest),
            Phase::Events => self.events(view, manifest),
            Phase::Ordinary => self.ordinary(view, manifest),
            Phase::Temporal => {
                let Some(cut) = self.cut else {
                    if manifest.temporal.is_some() {
                        return Err(fail("temporal manifest appeared during unbound save"));
                    }
                    self.change_phase(Phase::NegativeRefs);
                    return Ok(());
                };
                let mut cursor = None;
                temporal_index::advance_stream(
                    view,
                    manifest
                        .temporal
                        .as_mut()
                        .ok_or_else(|| fail("temporal state absent"))?,
                    cut,
                    |view| {
                        let Some((key, raw)) = next(view, HEADS, cursor.as_deref())? else {
                            return Ok(None);
                        };
                        let head: HeadChange = decode(&raw)?;
                        cursor = Some(key);
                        Ok(Some(OwnerTransition {
                            owner: head.owner,
                            before: head.before.as_ref().map(|h| h["revision"].clone()),
                            after: head.after.as_ref().map(|h| h["revision"].clone()),
                            before_facts: fact_handle(view, head.before_binding.as_ref())?,
                            after_facts: fact_handle(view, head.after_binding.as_ref())?,
                        }))
                    },
                )?;
                self.change_phase(Phase::NegativeRefs);
                Ok(())
            }
            Phase::NegativeRefs => {
                if self.negative.step(view, 64)? {
                    self.change_phase(Phase::Cleanup);
                }
                Ok(())
            }
            Phase::Cleanup => self.cleanup(view),
            Phase::Done => Ok(()),
        }
    }
    fn check_source(&mut self, view: &mut View<'_>) -> Result<()> {
        if self.ordinal == self.source_count {
            let bound = self.source_count.checked_sub(1).map(u64::to_be_bytes);
            if next(view, SOURCES, bound.as_ref().map(|b| b.as_slice()))?.is_some() {
                return Err(fail("source count differs from sealed content"));
            }
            self.change_phase(Phase::Actions);
            return Ok(());
        }
        let rows: Vec<PreparedSource> = get(view, SOURCES, &self.ordinal.to_be_bytes())?
            .ok_or_else(|| fail("source ordinal is absent"))?;
        if rows.is_empty() || rows.len() > 2 {
            return Err(fail("prepared source variant count differs"));
        }
        let mut previous = None;
        for row in rows {
            if row.identity.len() != 6
                || row.identity[..5].iter().any(|v| !v.is_string())
                || !natural(&row.identity[5])
                || self
                    .project
                    .as_ref()
                    .is_some_and(|project| row.identity[0] != *project)
            {
                return Err(fail("prepared source qualified identity differs"));
            }
            let key = model::encode_key(&row.identity)?;
            if key.len() > pages::MAX_KEY_BYTES || previous.as_ref().is_some_and(|p| p >= &key) {
                return Err(fail("prepared source variant order differs"));
            }
            previous = Some(key);
            let source = source_unreferenced(view, &row.digest)?;
            let identity: Vec<_> = [
                "project_id",
                "mission_id",
                "variant",
                "kind",
                "identity",
                "revision",
            ]
            .into_iter()
            .map(|name| source.metadata[name].clone())
            .collect();
            if identity != row.identity
                || self.cut.is_some_and(|cut| {
                    source.metadata["origin_commit"]
                        .as_u64()
                        .is_none_or(|v| v > cut)
                })
            {
                return Err(fail("prepared source identity or Store horizon differs"));
            }
        }
        self.ordinal += 1;
        view.count("qualified_input_records", 1);
        Ok(())
    }
    fn resolve_action(&mut self, view: &mut View<'_>) -> Result<()> {
        if self.ordinal == self.action_count {
            let bound = self.action_count.checked_sub(1).map(u64::to_be_bytes);
            if next(view, INPUT_ACTIONS, bound.as_ref().map(|b| b.as_slice()))?.is_some() {
                return Err(fail("action count differs from sealed content"));
            }
            self.change_phase(Phase::UsedSources);
            return Ok(());
        }
        let input: InputAction = get(view, INPUT_ACTIONS, &self.ordinal.to_be_bytes())?
            .ok_or_else(|| fail("action ordinal is absent"))?;
        let (_, scope, remove) = SCOPE_ACTIONS
            .into_iter()
            .find(|(name, _, _)| *name == input.action)
            .ok_or_else(|| fail("unknown source scope action"))?;
        if input.source >= self.source_count {
            return Err(fail("action source ordinal is outside sealed content"));
        }
        let sources: Vec<PreparedSource> = get(view, SOURCES, &input.source.to_be_bytes())?
            .ok_or_else(|| fail("action source is absent"))?;
        for source in sources {
            let key = model::encode_key(&source.identity)?;
            let mut action =
                get::<PlannedAction>(view, ACTIONS, &key)?.unwrap_or_else(|| PlannedAction {
                    identity: source.identity.clone(),
                    ..PlannedAction::default()
                });
            if action.identity != source.identity {
                return Err(fail("action identity key differs"));
            }
            let target = if remove {
                &mut action.removed
            } else {
                &mut action.added
            };
            if target.insert(scope.into(), source.digest).is_some() {
                return Err(fail("duplicate source/scope in one native delta"));
            }
            put(view, ACTIONS, &key, &action)?;
        }
        put_raw(view, USED, &input.source.to_be_bytes(), &[])?;
        self.ordinal += 1;
        Ok(())
    }
    fn plan(&mut self, view: &mut View<'_>, manifest: &Manifest) -> Result<()> {
        let Some((key, raw)) = next(view, ACTIONS, self.after.as_deref())? else {
            self.change_phase(Phase::PositiveRefs);
            return Ok(());
        };
        let action: PlannedAction = decode(&raw)?;
        let old = view.binding(manifest, &action.identity)?;
        for scope in ["current", "retained"] {
            let was = old.as_ref().is_some_and(|b| {
                if scope == "current" {
                    b.current
                } else {
                    b.retained
                }
            });
            if let Some(removed) = action.removed.get(scope) {
                if !was || old.as_ref().is_none_or(|b| &b.source != removed) {
                    return Err(fail("source removal preimage differs"));
                }
            }
            if let Some(added) = action.added.get(scope) {
                if was
                    && !action.removed.contains_key(scope)
                    && old.as_ref().is_none_or(|b| &b.source != added)
                {
                    return Err(fail("source addition collision differs"));
                }
            }
        }
        let mut new = old.clone();
        if new.is_none() {
            if let Some(digest) = action.added.values().next() {
                new = Some(Binding {
                    source: digest.clone(),
                    current: false,
                    retained: false,
                });
            }
        }
        if let Some(value) = new.as_mut() {
            for scope in ["current", "retained"] {
                let flag = if scope == "current" {
                    &mut value.current
                } else {
                    &mut value.retained
                };
                if action.removed.contains_key(scope) {
                    *flag = false;
                }
                if action.added.contains_key(scope) {
                    *flag = true;
                }
            }
            if let Some(chosen) = action.added.values().next() {
                if action.added.values().any(|digest| digest != chosen) {
                    return Err(fail("current/retained source projections disagree"));
                }
                for scope in ["current", "retained"] {
                    let survives = old.as_ref().is_some_and(|b| {
                        if scope == "current" {
                            b.current
                        } else {
                            b.retained
                        }
                    }) && !action.removed.contains_key(scope)
                        && !action.added.contains_key(scope);
                    if survives && &value.source != chosen {
                        return Err(fail("surviving scope source qualifications changed"));
                    }
                }
                value.source = chosen.clone();
            }
            if !value.current && !value.retained {
                new = None;
            }
        }
        if manifest
            .temporal
            .as_ref()
            .map(|temporal| temporal_index::protects_occurrence(view, temporal, &action.identity))
            .transpose()?
            .unwrap_or(false)
        {
            let before = old
                .as_ref()
                .ok_or_else(|| fail("protected occurrence preimage is absent"))?;
            let after = new.as_ref().ok_or_else(|| {
                fail("save would remove source custody needed by temporal history")
            })?;
            if before.source != after.source {
                let old_source = source_unreferenced(view, &before.source)?;
                let new_source = source_unreferenced(view, &after.source)?;
                if temporal_index::immutable_source(&old_source)?
                    != temporal_index::immutable_source(&new_source)?
                {
                    return Err(fail(
                        "save would rewrite immutable source content referenced by temporal history",
                    ));
                }
            }
        }
        if old.as_ref().map(|b| &b.source) != new.as_ref().map(|b| &b.source) {
            if let Some(binding) = &new {
                self.positive.enqueue(view, &binding.source, true)?;
            }
            if let Some(binding) = &old {
                self.negative.enqueue(view, &binding.source, false)?;
            }
        }
        let changes = ChangeMap::open(view.db, ORDINARY.to_vec())?;
        for scope in ["current", "retained"] {
            if let Some(digest) = action.removed.get(scope) {
                let source = source_unreferenced(view, digest)?;
                for (directory, posting, value) in selected_entries(&source, scope) {
                    changes.merge_side(
                        model::encode_key(&[directory.as_slice(), posting.as_slice()].concat())?,
                        true,
                        value.clone(),
                    )?;
                }
            }
            if let Some(digest) = action.added.get(scope) {
                let replay = old.as_ref().is_some_and(|b| {
                    (if scope == "current" {
                        b.current
                    } else {
                        b.retained
                    }) && &b.source == digest
                }) && !action.removed.contains_key(scope);
                let source = source_unreferenced(view, digest)?;
                for (directory, posting, value) in selected_entries(&source, scope) {
                    let parts = [directory.as_slice(), posting.as_slice()].concat();
                    if replay {
                        if view.map_get(manifest, "ordinary", &parts)? != Some(value.clone()) {
                            return Err(fail("replayed ordinary membership is missing or differs"));
                        }
                    } else {
                        changes.merge_side(model::encode_key(&parts)?, false, value.clone())?;
                    }
                }
            }
        }
        if action.removed.contains_key("current") || action.added.contains_key("current") {
            put_raw(view, HEADS, &model::encode_key(&action.identity[..5])?, &[])?;
        }
        put(
            view,
            BINDINGS,
            &key,
            &BindingChange {
                identity: action.identity,
                before: old,
                after: new,
            },
        )?;
        self.after = Some(key);
        Ok(())
    }
    fn old_successor(&mut self, view: &mut View<'_>, manifest: &Manifest) -> Result<()> {
        let Some(key) = active_key(self, view, BINDINGS)? else {
            self.change_phase(Phase::OldTargets);
            return Ok(());
        };
        if self.neighbor.is_none() {
            let change: BindingChange =
                get(view, BINDINGS, &key)?.ok_or_else(|| fail("binding plan absent"))?;
            if !retained_changed(&change) {
                self.finish_item(key);
                return Ok(());
            }
            target_marker(view, &change.identity)?;
            self.neighbor = Some(Neighbor::new(&change.identity, false)?);
        }
        if let Some(found) = self.neighbor.as_mut().unwrap().step(view, manifest)? {
            if let Some((identity, _)) = found {
                target_marker(view, &identity)?;
            }
            self.finish_item(key);
        }
        Ok(())
    }
    fn target_before(&mut self, view: &mut View<'_>, manifest: &Manifest) -> Result<()> {
        let Some(key) = active_key(self, view, TARGETS)? else {
            self.change_phase(Phase::OldHeads);
            return Ok(());
        };
        let identity = model::decode_key(&key)?;
        if self.neighbor.is_none() {
            self.neighbor = Some(Neighbor::new(&identity, true)?);
        }
        if let Some(found) = self.neighbor.as_mut().unwrap().step(view, manifest)? {
            let old_current = retained(&view.binding(manifest, &identity)?);
            let old_previous = found.map(|(_, b)| b);
            put(
                view,
                TARGETS,
                &key,
                &EventTarget {
                    identity,
                    old_current,
                    old_previous,
                    new_current: None,
                    new_previous: None,
                },
            )?;
            self.finish_item(key);
        }
        Ok(())
    }
    fn head_before(&mut self, view: &mut View<'_>, manifest: &Manifest) -> Result<()> {
        let Some((key, _)) = next(view, HEADS, self.after.as_deref())? else {
            self.change_phase(Phase::Occurrences);
            return Ok(());
        };
        let owner = model::decode_key(&key)?;
        let before = view.map_get(manifest, "heads", &owner)?;
        let before_binding = before
            .as_ref()
            .map(|head| {
                view.binding(
                    manifest,
                    &[owner.as_slice(), &[head["revision"].clone()]].concat(),
                )
            })
            .transpose()?
            .flatten();
        if before.is_some() && !before_binding.as_ref().is_some_and(|b| b.current) {
            return Err(fail("current head preimage lacks current binding"));
        }
        put(
            view,
            HEADS,
            &key,
            &HeadChange {
                owner,
                before,
                after: None,
                before_binding,
                after_binding: None,
            },
        )?;
        self.after = Some(key);
        Ok(())
    }
    fn occurrence(&mut self, view: &mut View<'_>, manifest: &mut Manifest) -> Result<()> {
        // Reuse the already closed ordered binding plan; no second owner-sized
        // collection or repeated leaf/ancestor publication. NewHeads must see
        // this final staged occurrence root, not the pre-save one.
        let mut after: Option<Vec<u8>> = None;
        view.map_edit_stream(manifest, "occurrences", |view| {
            let Some((key, raw)) = next(view, BINDINGS, after.as_deref())? else { return Ok(None); };
            let change: BindingChange = decode(&raw)?;
            after = Some(key.clone());
            Ok(Some(pages::Change { key,
                expected: as_value(change.before.as_ref())?.as_ref().map(encode).transpose()?,
                new: as_value(change.after.as_ref())?.as_ref().map(encode).transpose()?,
            }))
        })?;
        self.change_phase(Phase::NewHeads);
        Ok(())
    }
    fn head_after(&mut self, view: &mut View<'_>, manifest: &mut Manifest) -> Result<()> {
        let Some(key) = active_key(self, view, HEADS)? else {
            // All successor bindings and owner checks are complete. Seal heads
            // before advancing; later owner derivation never reads a draft.
            let mut after: Option<Vec<u8>> = None;
            view.map_edit_stream(manifest, "heads", |view| {
                let Some((key, raw)) = next(view, HEADS, after.as_deref())? else { return Ok(None); };
                let change: HeadChange = decode(&raw)?;
                after = Some(key.clone());
                Ok(Some(pages::Change { key,
                    expected: change.before.as_ref().map(encode).transpose()?,
                    new: change.after.as_ref().map(encode).transpose()?,
                }))
            })?;
            self.change_phase(Phase::NewTargets);
            return Ok(());
        };
        let mut head: HeadChange =
            get(view, HEADS, &key)?.ok_or_else(|| fail("head plan absent"))?;
        if self.owner_scan.is_none() {
            let mut revision = head.before.as_ref().map(|h| h["revision"].clone());
            if let Some(value) = revision.as_ref() {
                let identity = [head.owner.as_slice(), &[value.clone()]].concat();
                if get::<BindingChange>(view, BINDINGS, &model::encode_key(&identity)?)?
                    .is_some_and(|c| !c.after.as_ref().is_some_and(|b| b.current))
                {
                    revision = None;
                }
            }
            self.owner_scan = Some(OwnerScan {
                revision,
                after: key.clone(),
            });
        }
        let scan = self.owner_scan.as_mut().unwrap();
        if let Some((binding_key, raw)) = next(view, BINDINGS, Some(&scan.after))? {
            if binding_key.starts_with(&key) {
                let change: BindingChange = decode(&raw)?;
                if change.identity[..5] != head.owner {
                    return Err(fail("owner binding key differs"));
                }
                if change.after.as_ref().is_some_and(|b| b.current) {
                    if scan
                        .revision
                        .as_ref()
                        .is_some_and(|r| r != &change.identity[5])
                    {
                        return Err(fail("owner has multiple current revisions"));
                    }
                    scan.revision = Some(change.identity[5].clone());
                }
                scan.after = binding_key;
                return Ok(());
            }
        }
        head.after = scan.revision.as_ref().map(|r| json!({"revision":r}));
        head.after_binding = scan
            .revision
            .as_ref()
            .map(|r| view.binding(manifest, &[head.owner.as_slice(), &[r.clone()]].concat()))
            .transpose()?
            .flatten();
        if head.after.is_some() && !head.after_binding.as_ref().is_some_and(|b| b.current) {
            return Err(fail("successor head lacks current binding"));
        }
        fact_source(view, head.before_binding.as_ref())?;
        fact_source(view, head.after_binding.as_ref())?;
        put(view, HEADS, &key, &head)?;
        self.finish_item(key);
        Ok(())
    }
    fn target_after(&mut self, view: &mut View<'_>, manifest: &Manifest) -> Result<()> {
        let Some(key) = active_key(self, view, TARGETS)? else {
            self.change_phase(Phase::BuildFacts);
            return Ok(());
        };
        let mut target: EventTarget =
            get(view, TARGETS, &key)?.ok_or_else(|| fail("retained target preimage absent"))?;
        if self.neighbor.is_none() {
            self.neighbor = Some(Neighbor::new(&target.identity, true)?);
        }
        if let Some(found) = self.neighbor.as_mut().unwrap().step(view, manifest)? {
            target.new_current = retained(&view.binding(manifest, &target.identity)?);
            target.new_previous = found.map(|(_, b)| b);
            for binding in [
                &target.old_current,
                &target.old_previous,
                &target.new_current,
                &target.new_previous,
            ] {
                fact_source(view, binding.as_ref())?;
            }
            put(view, TARGETS, &key, &target)?;
            self.finish_item(key);
        }
        Ok(())
    }
    fn build_facts(&mut self, view: &mut View<'_>) -> Result<()> {
        let Some(key) = active_key(self, view, FACT_SOURCES)? else {
            self.change_phase(Phase::Current);
            return Ok(());
        };
        if self.fact_build.is_none() {
            let digest =
                String::from_utf8(key.clone()).map_err(|_| fail("fact source key is not UTF-8"))?;
            let source = view.source(&Binding {
                source: digest.clone(),
                current: false,
                retained: false,
            })?;
            let fields: Vec<_> = source
                .fields
                .iter()
                .map(|(name, digest)| (name.clone(), digest.clone()))
                .collect();
            let signature = model::digest(&encode(&fields)?);
            let namespace = format!("save.facts.{signature}").into_bytes();
            if let Some(previous) =
                get::<Vec<(String, String)>>(view, FACT_COMPLETE, signature.as_bytes())?
            {
                if previous != fields {
                    return Err(fail("fact signature collision"));
                }
                put(view, FACT_RESULTS, &key, &namespace)?;
                self.finish_item(key);
                return Ok(());
            }
            if next(view, &namespace, None)?.is_some() {
                return Err(fail("uncompleted fact namespace is already occupied"));
            }
            self.fact_build = Some(FactBuild {
                source: digest,
                namespace,
                fields,
                field: 0,
                after: None,
            });
        }
        let build = self.fact_build.as_mut().unwrap();
        if build.field == build.fields.len() {
            let signature = model::digest(&encode(&build.fields)?);
            put(view, FACT_COMPLETE, signature.as_bytes(), &build.fields)?;
            put(view, FACT_RESULTS, &key, &build.namespace)?;
            self.fact_build = None;
            self.finish_item(key);
            return Ok(());
        }
        let (name, digest) = &build.fields[build.field];
        let (bytes, refs) = view.blob(digest)?;
        if refs == 0 {
            return Err(fail("fact field is inactive"));
        }
        let field: FieldBlock = decode(&bytes)?;
        field.check()?;
        let facts = Facts::open(view.db, build.namespace.clone())?;
        // A single step traverses at most one nonempty 512-KiB leaf. SQL
        // batches remain small without reloading that leaf for every batch.
        let mut batch = Vec::with_capacity(FACT_BATCH);
        let after = crate::native_blocks::next_gram_memberships(
            view,
            field.grams.as_ref(),
            build.after.as_deref(),
            &mut |gram| {
                batch.push((name.clone(), gram));
                if batch.len() == FACT_BATCH {
                    facts.insert_batch(&batch)?;
                    batch.clear();
                }
                Ok(())
            },
        )?;
        if after.is_some() {
            view.count("save_fact_gram_leaves", 1);
            facts.insert_batch(&batch)?;
        } else {
            build.field += 1;
        }
        build.after = after;
        Ok(())
    }
    fn current(&mut self, view: &mut View<'_>, manifest: &mut Manifest) -> Result<()> {
        let Some(key) = active_key(self, view, HEADS)? else {
            // All owner deltas now exist. Publish this one final role root
            // before any later phase can depend on its staged current view.
            let changes = ChangeMap::open(view.db, CURRENT.to_vec())?;
            let started = Instant::now();
            let result = view.map_edit_spilled(manifest, "current", &changes, self.cut);
            record_elapsed(view.metrics, "ordinary_current_publish", started, result.is_err());
            result?;
            self.change_phase(Phase::Events);
            return Ok(());
        };
        let head: HeadChange =
            get(view, HEADS, &key)?.ok_or_else(|| fail("head facts plan absent"))?;
        let before = fact_handle(view, head.before_binding.as_ref())?;
        let after = fact_handle(view, head.after_binding.as_ref())?;
        let pairs = fact_batch(&[before, after], self.fact_after.as_ref())?;
        if pairs.is_empty() {
            self.finish_item(key);
            return Ok(());
        }
        let changes = ChangeMap::open(view.db, CURRENT.to_vec())?;
        let Some(owner) = head.owner.get(..5) else {
            return Err(fail("head facts owner lacks its subject"));
        };
        let identity = PostingIdentity::new(&owner[..4], &owner[4..])?;
        for (pair, [was, now]) in pairs {
            if was != now {
                changes.add_change(
                    identity.key(&pair)?,
                    was.then(|| json!(true)),
                    now.then(|| json!(true)),
                )?;
            }
            self.fact_after = Some(pair);
        }
        Ok(())
    }
    fn events(&mut self, view: &mut View<'_>, manifest: &mut Manifest) -> Result<()> {
        let Some(key) = active_key(self, view, TARGETS)? else {
            let assignments = AssignmentMap::open(view.db, EVENTS.to_vec())?;
            let started = Instant::now();
            let result = view.map_assign_spilled(manifest, "events", &assignments, self.cut);
            record_elapsed(view.metrics, "ordinary_events_publish", started, result.is_err());
            result?;
            self.change_phase(Phase::Ordinary);
            return Ok(());
        };
        let target: EventTarget =
            get(view, TARGETS, &key)?.ok_or_else(|| fail("event target plan absent"))?;
        let facts = [
            fact_handle(view, target.old_current.as_ref())?,
            fact_handle(view, target.old_previous.as_ref())?,
            fact_handle(view, target.new_current.as_ref())?,
            fact_handle(view, target.new_previous.as_ref())?,
        ];
        let pairs = fact_batch(&facts, self.fact_after.as_ref())?;
        if pairs.is_empty() {
            self.finish_item(key);
            return Ok(());
        }
        let assignments = AssignmentMap::open(view.db, EVENTS.to_vec())?;
        let Some(owner) = target.identity.get(..6) else {
            return Err(fail("event facts target lacks its subject or revision"));
        };
        let identity = PostingIdentity::new(&owner[..4], &owner[4..])?;
        for (pair, [_, _, present, prior]) in pairs {
            let now = (target.new_current.is_some() && present != prior)
                .then(|| json!(present));
            // Events remains unchanged until this complete ordered plan is
            // applied. Observe its actual preimage in that authenticated leaf
            // visit, preserving indexed-value acceptance without a second
            // per-key seek or a stricter inferred source-fact preimage.
            assignments.add_assignment(identity.key(&pair)?, now)?;
            self.fact_after = Some(pair);
        }
        Ok(())
    }
    fn ordinary(&mut self, view: &mut View<'_>, manifest: &mut Manifest) -> Result<()> {
        let changes = ChangeMap::open(view.db, ORDINARY.to_vec())?;
        view.map_edit_spilled(manifest, "ordinary", &changes, self.cut)?;
        self.change_phase(Phase::Temporal);
        Ok(())
    }
    fn cleanup(&mut self, view: &View<'_>) -> Result<()> {
        let mut q = view.db.prepare(
            "SELECT namespace FROM temp.rhx_save_scratch ORDER BY namespace,key LIMIT 1",
            &[],
        )?;
        if !q.step()? {
            self.change_phase(Phase::Done);
            return Ok(());
        }
        let namespace = q.blob(0)?;
        drop(q);
        if !(namespace == SOURCES
            || namespace == INPUT_ACTIONS
            || namespace.starts_with(b"save.apply.")
            || namespace.starts_with(b"save.facts.")
            || namespace == b"save.refs.positive"
            || namespace == b"save.refs.negative")
        {
            return Err(fail("unowned scratch remains at apply completion"));
        }
        // The primary key is (namespace, key). Validate the same bounded
        // prefix inside SQLite and copy just its last BLOB. Once every key
        // in the prefix has passed the type and length checks, its upper
        // bound identifies exactly that prefix in this private TEMP table.
        let mut rows = view.db.prepare(
            "SELECT count(*),max(length(key)),min(typeof(key)='blob'),max(key)
             FROM (SELECT key FROM temp.rhx_save_scratch WHERE namespace=? ORDER BY key LIMIT 128)",
            &[Bind::Blob(&namespace)],
        )?;
        if !rows.step()? {
            return Err(fail("cleanup prefix returned no summary"));
        }
        let count = rows.integer(0)?;
        if count == 0 || count > 128 {
            return Err(fail("cleanup namespace changed unexpectedly"));
        }
        if rows.integer(1)? > pages::MAX_KEY_BYTES as u64 {
            return Err(fail("cleanup key envelope differs"));
        }
        if rows.integer(2)? != 1 {
            return Err("expected SQLite BLOB".into());
        }
        let last = rows.blob(3)?;
        if rows.step()? {
            return Err(fail("cleanup prefix returned multiple summaries"));
        }
        drop(rows);
        view.db.execute_exact(
            "DELETE FROM temp.rhx_save_scratch WHERE namespace=? AND key<=?",
            &[Bind::Blob(&namespace), Bind::Blob(&last)], count,
        )
    }
}

/// A constant-way ordered merge: each namespace contributes only its next row.
/// Each validated cursor head proves membership or absence of the minimum in
/// that immutable namespace. Carry those bits through the batch so current and
/// event planning never need to seek the same rows a second time.
fn fact_batch<const N: usize>(
    facts: &[Arc<Facts>; N],
    after: Option<&(String, String)>,
) -> Result<Vec<((String, String), [bool; N])>> {
    if facts.len() > 4 {
        return Err(fail("fact merge fanout differs"));
    }
    let mut cursors = facts
        .iter()
        .map(|set| set.cursor_after(after))
        .collect::<Result<Vec<_>>>()?;
    let mut heads = cursors
        .iter_mut()
        .map(|cursor| cursor.next().transpose())
        .collect::<Result<Vec<_>>>()?;
    let mut result = Vec::new();
    while result.len() < EDIT_BATCH {
        // Canonical two-string key encoding preserves UTF-8 tuple ordering.
        let Some(pair) = heads.iter().flatten().min().cloned() else {
            break;
        };
        let mut membership = [false; N];
        for (index, head) in heads.iter_mut().enumerate() {
            if head.as_ref() == Some(&pair) {
                membership[index] = true;
                *head = cursors[index].next().transpose()?;
            }
        }
        result.push((pair, membership));
    }
    Ok(result)
}
