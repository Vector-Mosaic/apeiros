//! Scientific-cut temporal integration for the experimental native index.
//! The Store supplies authenticated selections; native generation is never time.
//! Current maps remain an explicit independent control in this correctness slice.
use super::*;
use crate::temporal::{self, OwnerKeyIo};
use pages::PageIo;
use sha2::{Digest, Sha256};

const PRESENT: [u8; 32] = [1; 32];
const MAX_TRANSITION_ROWS: usize = 1_000_000;
const MAX_TRANSITION_BYTES: usize = 128 * 1024 * 1024;

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct TemporalState {
    project_id: String,
    tree: temporal::Tree,
    terms: Option<pages::Root>,
    owner_keys: Option<pages::Root>,
    targets: Option<pages::Root>,
    next_term: u64,
}
impl TemporalState {
    pub(super) fn project_id(&self)->&str {&self.project_id}
    pub(super) fn check(&self) -> Result<()> {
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
    pub(super) fn project_id(&self)->&str {&self.project_id}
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
fn owner_check(owner: &[Value], project: &str) -> Result<()> {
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
}
impl PageIo for KeyView<'_, '_> {
    fn get(&mut self, id: u64) -> Result<Vec<u8>> {
        self.view.get(id)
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
    fn owner_key(&mut self, digest: &[u8; 32]) -> Result<Vec<u8>> {
        let raw = pages::get(self.view, self.keys.as_ref(), digest)?
            .ok_or("temporal canonical owner key is absent")?;
        if temporal::owner_key_digest(&raw) != *digest {
            return Err("temporal canonical owner key digest differs".into());
        }
        Ok(raw)
    }
    fn retain_owner_key(&mut self, digest: [u8; 32], raw: &[u8]) -> Result<()> {
        if temporal::owner_key_digest(raw) != digest {
            return Err("temporal owner key admission digest differs".into());
        }
        if let Some(prior) = pages::get(self.view, self.keys.as_ref(), &digest)? {
            if prior != raw {
                return Err("temporal owner key digest collision".into());
            }
            return Ok(());
        }
        *self.keys = pages::edit(
            self.view,
            self.keys.as_ref(),
            &[pages::Change {
                key: digest.to_vec(),
                expected: None,
                new: Some(raw.to_vec()),
            }],
        )?;
        Ok(())
    }
}
fn term(
    view: &mut View<'_>,
    state: &mut TemporalState,
    key: &[Value],
    create: bool,
) -> Result<Option<u64>> {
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
    if !create {
        return Ok(None);
    }
    let id = state.next_term;
    state.next_term = id
        .checked_add(1)
        .ok_or("temporal term allocator overflow")?;
    state.terms = pages::edit(
        view,
        state.terms.as_ref(),
        &[pages::Change {
            key: raw,
            expected: None,
            new: Some(id.to_be_bytes().to_vec()),
        }],
    )?;
    Ok(Some(id))
}
fn target(
    view: &mut View<'_>,
    state: &mut TemporalState,
    owner: &[Value],
    revision: &Value,
    create: bool,
) -> Result<[u8; 32]> {
    if !natural(revision) {
        return Err("temporal selected revision is not a natural integer".into());
    }
    let raw = model::encode_key(&[owner, &[revision.clone()]].concat())?;
    let digest = hash(&raw);
    let previous = pages::get(view, state.targets.as_ref(), &digest)?;
    if let Some(previous) = previous {
        if previous != raw {
            return Err("temporal head target collision".into());
        }
    } else if create {
        state.targets = pages::edit(
            view,
            state.targets.as_ref(),
            &[pages::Change {
                key: digest.to_vec(),
                expected: None,
                new: Some(raw),
            }],
        )?;
    } else {
        return Err("temporal predecessor head target is absent".into());
    }
    Ok(digest)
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
    let (row, loads) = temporal::get_at(
        &mut KeyView {
            view,
            keys: &mut state.owner_keys,
        },
        &state.tree,
        cut,
        term_id,
        owner,
    )?;
    view.count("temporal_body_loads", loads);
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
    let (row, loads) = temporal::seek_at(
        &mut KeyView {
            view,
            keys: &mut state.owner_keys,
        },
        &state.tree,
        cut,
        term_id,
        owner,
        strict,
    )?;
    view.count("temporal_body_loads", loads);
    Ok(row)
}
fn changes(
    view: &mut View<'_>,
    state: &mut TemporalState,
    owners: &[OwnerTransition],
) -> Result<Vec<temporal::Change>> {
    let mut result = BTreeMap::new();
    let mut bytes = 0usize;
    for change in owners {
        owner_check(&change.owner, &state.project_id)?;
        let owner = one_owner(&change.owner)?;
        if change.before != change.after {
            let id = term(view, state, &head_term(&change.owner), true)?.unwrap();
            let expected = change
                .before
                .as_ref()
                .map(|r| target(view, state, &change.owner, r, false))
                .transpose()?;
            let new = change
                .after
                .as_ref()
                .map(|r| target(view, state, &change.owner, r, true))
                .transpose()?;
            if result
                .insert(
                    (id, owner.clone()),
                    temporal::Change {
                        term: id,
                        owner: owner.clone(),
                        expected,
                        new,
                    },
                )
                .is_some()
            {
                return Err("duplicate temporal owner transition".into());
            }
            bytes = bytes.saturating_add(owner.len() + 80);
        }
        if !Arc::ptr_eq(&change.before_facts,&change.after_facts) {for (field, gram) in change
            .before_facts
            .symmetric_difference(&change.after_facts)
        {
            let id = term(view, state, &lexical_term(&change.owner, field, gram), true)?.unwrap();
            let pair = (field.clone(), gram.clone());
            let expected = change.before_facts.contains(&pair).then_some(PRESENT);
            let new = change.after_facts.contains(&pair).then_some(PRESENT);
            if result
                .insert(
                    (id, owner.clone()),
                    temporal::Change {
                        term: id,
                        owner: owner.clone(),
                        expected,
                        new,
                    },
                )
                .is_some()
            {
                return Err("duplicate temporal term-owner transition".into());
            }
            bytes = bytes.saturating_add(owner.len() + 80);
        }}
        if result.len() > MAX_TRANSITION_ROWS || bytes > MAX_TRANSITION_BYTES {
            return Err(
                "temporal transaction exceeds explicit correctness-prototype overlay envelope"
                    .into(),
            );
        }
    }
    Ok(result.into_values().collect())
}
pub(super) fn advance(
    view: &mut View<'_>,
    state: &mut TemporalState,
    cut: u64,
    owners: &[OwnerTransition],
) -> Result<()> {
    let delta = changes(view, state, owners)?;
    state.tree = temporal::apply(
        &mut KeyView {
            view,
            keys: &mut state.owner_keys,
        },
        &state.tree,
        cut,
        &delta,
    )?;
    Ok(())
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
    pub(super) fn finish_temporal_import(&mut self, db: Db) -> Result<Value> {
        let result = (|| {
            let stage = self.stage.as_mut().ok_or("no temporal import stage")?;
            Self::stage_check(db, stage)?;
            let spec = stage
                .temporal_import
                .clone()
                .ok_or("temporal import is not pending")?;
            let mut view = View {
                db,
                overlay: true,
                next_page: &mut stage.next_page,
                metrics: &mut self.metrics,
                work:None,
            };
            let mut keys = None;
            let tree = temporal::create(
                &mut KeyView {
                    view: &mut view,
                    keys: &mut keys,
                },
                temporal::Config::default(),
            )?;
            let mut state = TemporalState {
                project_id: spec.project_id.clone(),
                tree,
                terms: None,
                owner_keys: keys,
                targets: None,
                next_term: 1,
            };
            let mut events = db.prepare(
                "SELECT cut,owner,revision FROM temp.rhx_temporal_events ORDER BY cut,owner",
                &[],
            )?;
            let mut cut = None;
            let mut transitions = Vec::new();
            let flush = |view: &mut View<'_>,
                         state: &mut TemporalState,
                         cut: u64,
                         transitions: &mut Vec<OwnerTransition>|
             -> Result<()> {
                if cut == 0 {
                    let delta = changes(view, state, transitions)?;
                    if delta
                        .iter()
                        .any(|row| row.expected.is_some() || row.new.is_none())
                    {
                        return Err("temporal genesis contains a withdrawal/predecessor".into());
                    }
                    let rows = delta
                        .into_iter()
                        .map(|row| temporal::Row {
                            term: row.term,
                            owner: row.owner,
                            value: row.new.unwrap(),
                        })
                        .collect::<Vec<_>>();
                    // Retire the empty constructor's two authenticated maps and
                    // body before replacing it with explicit verified genesis.
                    retire_empty_tree(view, state)?;
                    state.tree = temporal::create_with_genesis(
                        &mut KeyView {
                            view,
                            keys: &mut state.owner_keys,
                        },
                        temporal::Config::default(),
                        &rows,
                    )?;
                } else {
                    advance(view, state, cut, transitions)?;
                }
                transitions.clear();
                Ok(())
            };
            while events.step()? {
                let event_cut = events.integer(0)?;
                if cut.is_some_and(|old| old != event_cut) {
                    flush(&mut view, &mut state, cut.unwrap(), &mut transitions)?;
                }
                cut = Some(event_cut);
                let owner = model::decode_key(&events.blob(1)?)?;
                owner_check(&owner, &spec.project_id)?;
                let selected: Value = crate::strict_json::value(&events.blob(2)?)?;
                let after = (!selected.is_null()).then_some(selected);
                let head_id = term(&mut view, &mut state, &head_term(&owner), false)?;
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
                transitions.push(OwnerTransition {
                    owner,
                    before,
                    after,
                    before_facts: view.facts(before_binding.as_ref())?,
                    after_facts: view.facts(after_binding.as_ref())?,
                });
                if transitions.len() > 65_536 {
                    return Err("one imported temporal cut exceeds 65536 owner transitions".into());
                }
            }
            drop(events);
            if let Some(cut) = cut {
                flush(&mut view, &mut state, cut, &mut transitions)?;
            }
            if state.tree.latest_cut < spec.source_cut {
                advance(&mut view, &mut state, spec.source_cut, &[])?;
            }
            verify_current_endpoint(&mut view, &stage.manifest, &mut state)?;
            advance(&mut view, &mut state, spec.target_cut, &[])?;
            stage.manifest.temporal = Some(state);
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
        let id = term(view, state, &head_term(&owner), false)?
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
) -> Result<(Vec<Value>, Binding)> {
    let identity = target_identity(view, state, &row.value)?;
    if identity[..5] != owner[..] {
        return Err("temporal selected target owner differs".into());
    }
    let binding = view
        .binding(manifest, &identity)?
        .ok_or("historically selected native occurrence is absent")?;
    if !binding.retained && !binding.current {
        return Err("historically selected occurrence has no source custody".into());
    }
    let source = view.source(&binding)?;
    if source.metadata["origin_commit"]
        .as_u64()
        .is_none_or(|born| born > cut)
    {
        return Err("historical head precedes its source creation".into());
    }
    Ok((identity, binding))
}
fn intersection(
    view: &mut View<'_>,
    state: &mut TemporalState,
    cut: u64,
    terms: &[u64],
    mut lower: Option<Vec<u8>>,
    mut strict: bool,
) -> Result<Option<Vec<u8>>> {
    'advance: loop {
        for id in terms {
            let Some(row) = seek(view, state, cut, *id, lower.as_deref(), strict)? else {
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
                continue 'advance;
            }
            if strict {
                return Err("exclusive temporal seek did not advance".into());
            }
        }
        return Ok(lower);
    }
}
pub(super) fn read_at_cut(
    view: &mut View<'_>,
    manifest: &Manifest,
    folder: &model::Folder,
    request: &Value,
) -> Result<Value> {
    let mut state = manifest
        .temporal
        .clone()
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
    let kind = &directory[5];
    let mut after = optional_array(request, "after")?;
    if let Some(key) = &after {
        if key.len() != 3 || !key[0].is_string() || !key[1].is_string() || !natural(&key[2]) {
            return Err("temporal continuation shape differs".into());
        }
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
    let Some(head) = term(view, &mut state, &head_term(&representative), false)? else {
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
                &mut state,
                &lexical_term(&representative, directory[6].as_str().unwrap(), &gram),
                false,
            )?
            else {
                return Ok(page_result(Vec::new(), limit));
            };
            terms.push(id);
        }
    }
    while result.len() <= limit {
        let owner_key = if lexical {
            intersection(view, &mut state, cut, &terms, lower.clone(), strict)?
        } else {
            seek(view, &mut state, cut, head, lower.as_deref(), strict)?.map(|r| r.owner)
        };
        let Some(owner_key) = owner_key else {
            break;
        };
        let decoded = model::decode_key(&owner_key)?;
        if decoded.len() != 1 || !decoded[0].is_string() {
            return Err("temporal owner key is not one canonical identity".into());
        }
        let owner = [scope.as_slice(), decoded.as_slice()].concat();
        let row = get(view, &mut state, cut, head, &owner_key)?
            .ok_or("temporal membership has no selected head")?;
        let (identity, binding) = selected_binding(view, manifest, &state, &owner, &row, cut)?;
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
                if let Some(row) = view.matched_posting(
                    &binding,
                    posting,
                    directory[6].as_str().unwrap(),
                    &query,
                    &json!(cut),
                )? {
                    result.push(row);
                }
            } else {
                let source = view.source(&binding)?;
                let value = source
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
    Ok(page_result(result, limit))
}

type Intervals = BTreeMap<(u64, Vec<u8>), Vec<(u64, u64, [u8; 32])>>;
fn normalized(mut intervals: Intervals) -> Result<Intervals> {
    for rows in intervals.values_mut() {
        rows.sort();
        let mut merged: Vec<(u64, u64, [u8; 32])> = Vec::new();
        for &(born, end, value) in rows.iter() {
            if let Some(last) = merged.last_mut() {
                if born < last.1 {
                    return Err(
                        "temporal logical membership has overlapping physical intervals".into(),
                    );
                }
                if born == last.1 && value == last.2 {
                    last.1 = end;
                    continue;
                }
            }
            merged.push((born, end, value));
        }
        *rows = merged;
    }
    Ok(intervals)
}
/// Explicit qualification audit, never performed on an ordinary save/query.
/// It proves index relations; Store's independently authenticated event oracle
/// still owns the claim that the complete scientific selection history agrees.
pub(super) fn audit(
    view: &mut View<'_>,
    manifest: &Manifest,
    visited: &mut BTreeSet<u64>,
) -> Result<Option<Value>> {
    let Some(mut state) = manifest.temporal.clone() else {
        return Ok(None);
    };
    let mut terms = BTreeMap::new();
    let mut targets = BTreeMap::new();
    pages::audit(
        view,
        state.terms.as_ref(),
        visited,
        MAX_AUDIT_PAGES,
        &mut |key, value| {
            let parts = model::decode_key(key)?;
            let id = u64::from_be_bytes(
                value
                    .try_into()
                    .map_err(|_| "audit temporal term width differs")?,
            );
            let valid = match parts.first().and_then(Value::as_str) {
                Some("head") => parts.len() == 5,
                Some("lexical") => {
                    parts.len() == 7
                        && parts[5].as_str().is_some_and(|f| {
                            ["id", "title", "content", "relationships"].contains(&f)
                        })
                        && parts[6]
                            .as_str()
                            .is_some_and(|s| (1..=3).contains(&s.chars().count()))
                }
                _ => false,
            };
            if !valid
                || parts.iter().any(|p| !p.is_string())
                || parts[1] != state.project_id
                || id == 0
                || id >= state.next_term
                || terms.insert(id, parts).is_some()
            {
                return Err("audit temporal term catalogue shape/uniqueness differs".into());
            }
            Ok(())
        },
    )?;
    if terms.len() as u64 != state.next_term - 1 {
        return Err("audit temporal term allocator has unexplained gaps".into());
    }
    pages::audit(
        view,
        state.owner_keys.as_ref(),
        visited,
        MAX_AUDIT_PAGES,
        &mut |key, value| {
            if key != temporal::owner_key_digest(value) {
                return Err("audit temporal owner catalogue digest differs".into());
            }
            let owner = model::decode_key(value)?;
            if owner.len() != 1 || !owner[0].is_string() {
                return Err("audit temporal owner catalogue shape differs".into());
            }
            Ok(())
        },
    )?;
    pages::audit(
        view,
        state.targets.as_ref(),
        visited,
        MAX_AUDIT_PAGES,
        &mut |key, value| {
            let digest: [u8; 32] = key
                .try_into()
                .map_err(|_| "audit temporal target digest width differs")?;
            if hash(value) != digest {
                return Err("audit temporal target digest differs".into());
            }
            let identity = model::decode_key(value)?;
            if identity.len() != 6 || !natural(&identity[5]) {
                return Err("audit temporal target shape differs".into());
            }
            owner_check(&identity[..5], &state.project_id)?;
            targets.insert(digest, identity);
            Ok(())
        },
    )?;
    let mut fragments = Vec::new();
    let summary = temporal::audit(
        &mut KeyView {
            view,
            keys: &mut state.owner_keys,
        },
        &state.tree,
        MAX_AUDIT_PAGES,
        |row| {
            if fragments.len() >= MAX_TRANSITION_ROWS {
                return Err("temporal relation audit exceeds one-million-fragment envelope".into());
            }
            fragments.push(row);
            Ok(())
        },
    )?;
    for id in &summary.page_ids {
        if !visited.insert(*id) {
            return Err("temporal and ordinary graph pages are aliased".into());
        }
    }
    if visited.len() > MAX_AUDIT_PAGES {
        return Err("combined temporal/ordinary audit exceeds page envelope".into());
    }
    let reverse: BTreeMap<Vec<u8>, u64> = terms
        .iter()
        .map(|(id, key)| Ok((model::encode_key(key)?, *id)))
        .collect::<Result<_>>()?;
    let mut actual = Intervals::new();
    let mut expected = Intervals::new();
    let mut used_targets = BTreeSet::new();
    let mut expected_rows = 0usize;
    let mut fact_cache: BTreeMap<Vec<u8>, (u64, Arc<Facts>)> = BTreeMap::new();
    for fragment in fragments {
        let parts = terms
            .get(&fragment.term)
            .ok_or("temporal leaf references unknown term")?;
        let one = model::decode_key(&fragment.owner)?;
        if one.len() != 1 || !one[0].is_string() {
            return Err("temporal leaf owner shape differs".into());
        }
        let owner = [&parts[1..5], one.as_slice()].concat();
        if parts[0] == "lexical" {
            if fragment.value != PRESENT {
                return Err("temporal lexical payload is not presence".into());
            }
            actual
                .entry((fragment.term, fragment.owner))
                .or_default()
                .push((fragment.born, fragment.end, fragment.value));
            continue;
        }
        let identity = targets
            .get(&fragment.value)
            .ok_or("temporal head references unknown target")?;
        if identity[..5] != owner[..] {
            return Err("temporal head and target owners differ".into());
        }
        used_targets.insert(fragment.value);
        let key = model::encode_key(identity)?;
        if !fact_cache.contains_key(&key) {
            let binding = view
                .binding(manifest, identity)?
                .ok_or("temporal selected source occurrence is absent")?;
            let source = view.source(&binding)?;
            let origin = source.metadata["origin_commit"]
                .as_u64()
                .ok_or("temporal selected source origin differs")?;
            fact_cache.insert(key.clone(), (origin, view.facts(Some(&binding))?));
        }
        if fact_cache[&key].0 > fragment.born {
            return Err("temporal head begins before source creation".into());
        }
        for (field, gram) in fact_cache[&key].1.iter() {
            let id = *reverse
                .get(&model::encode_key(&lexical_term(&owner, field, gram))?)
                .ok_or("head source fact has no temporal term")?;
            expected
                .entry((id, fragment.owner.clone()))
                .or_default()
                .push((fragment.born, fragment.end, PRESENT));
            expected_rows += 1;
            if expected_rows > MAX_TRANSITION_ROWS {
                return Err(
                    "temporal relation audit exceeds one-million-expected-fragment envelope".into(),
                );
            }
        }
    }
    if used_targets.len() != targets.len() {
        return Err("temporal target catalogue contains an unreferenced occurrence".into());
    }
    if normalized(actual)? != normalized(expected)? {
        return Err("temporal lexical intervals differ from exact selected source history".into());
    }
    verify_current_endpoint(view, manifest, &mut state)?;
    Ok(Some(
        json!({"pages":summary.pages,"leaf_fragments":summary.leaf_rows,"root_intervals":summary.root_intervals,
        "term_count":terms.len(),"target_count":targets.len(),"latest_cut":state.tree.latest_cut,
        "selected_source_relation_checked":true,"scientific_selection_timeline_checked":false}),
    ))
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
            },
            &state.tree,
            after,
            limit,
        )?;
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
