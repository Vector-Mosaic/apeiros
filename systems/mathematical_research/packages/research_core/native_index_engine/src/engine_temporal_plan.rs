//! Same-transaction temporal change planning with a bounded membership
//! working set and whole-cut fallback to the private TEMP namespaces.
//! A complete cut is planned before its one temporal mutation is published.
use super::*;
#[path = "engine_temporal_resident.rs"]
mod resident;

const TERMS: &[u8] = b"temporal.plan/terms";
const TERM_IDS: &[u8] = b"temporal.plan/term_ids";
const IDS_TERMS: &[u8] = b"temporal.plan/ids_terms";
const ROWS: &[u8] = b"temporal.plan/rows";
const TARGETS: &[u8] = b"temporal.plan/targets";
const TARGET_ORDER: &[u8] = b"temporal.plan/target_order";
const OWNERS: &[u8] = b"temporal.plan/owners";
const OWNER_ORDER: &[u8] = b"temporal.plan/owner_order";
const DELTA: &[u8] = b"temporal.plan/delta";
const NAMESPACES: &[&[u8]] = &[
    TERMS,
    TERM_IDS,
    IDS_TERMS,
    ROWS,
    TARGETS,
    TARGET_ORDER,
    OWNERS,
    OWNER_ORDER,
    DELTA,
];
const CHUNK_ROWS: usize = 128;
const CHUNK_BYTES: usize = 2 * 1024 * 1024;
// Per-record transport bounds are derived from the existing page/owner codecs;
// they are not limits on the number of sources, facts or changes in a cut.
const MAX_PLAN_KEY: usize =
    2 * (pages::MAX_VALUE_BYTES + crate::temporal_codec::MAX_OWNER_BYTES) + 4;
const MAX_PLAN_VALUE: usize = pages::MAX_VALUE_BYTES + 1;

fn record_shape(key: &[u8], value: &[u8]) -> Result<()> {
    if key.is_empty() || key.len() > MAX_PLAN_KEY || value.len() > MAX_PLAN_VALUE {
        return Err("temporal plan record exceeds existing identity transport envelope".into());
    }
    Ok(())
}

struct PlanQueries {
    db: Db,
    lookup: crate::sql::ReusableStatement,
    insert: crate::sql::ReusableStatement,
}
impl PlanQueries {
    fn new(db: Db) -> Self {
        Self {
            db,
            lookup: crate::sql::ReusableStatement::new(db, "SELECT value FROM temp.rhx_save_scratch WHERE namespace=? AND key=?"),
            insert: crate::sql::ReusableStatement::new(db, "INSERT INTO temp.rhx_save_scratch(namespace,key,value) VALUES(?,?,?)"),
        }
    }
    fn get(&self, namespace: &[u8], key: &[u8]) -> Result<Option<Vec<u8>>> {
        self.lookup.run(&[Bind::Blob(namespace), Bind::Blob(key)], |query| {
            if !query.step()? { return Ok(None); }
            let value = query.blob(0)?;
            if query.step()? { return Err("temporal plan exact row duplicated".into()); }
            Ok(Some(value))
        })
    }
    fn insert(&self, namespace: &[u8], key: &[u8], value: &[u8]) -> Result<()> {
        record_shape(key, value)?;
        self.insert.execute_exact(&[Bind::Blob(namespace), Bind::Blob(key), Bind::Blob(value)], 1)
    }
}
fn replace(db: Db, namespace: &[u8], key: &[u8], value: &[u8]) -> Result<()> {
    record_shape(key, value)?;
    db.execute_exact(
        "INSERT OR REPLACE INTO temp.rhx_save_scratch(namespace,key,value) VALUES(?,?,?)",
        &[Bind::Blob(namespace), Bind::Blob(key), Bind::Blob(value)],
        1,
    )
}
fn ordered(db: Db, namespace: &[u8]) -> Result<crate::sql::Statement> {
    db.prepare(
        "SELECT key,value FROM temp.rhx_save_scratch WHERE namespace=? ORDER BY key",
        &[Bind::Blob(namespace)],
    )
}
fn assert_empty(db: Db) -> Result<()> {
    for namespace in NAMESPACES {
        let mut q = db.prepare(
            "SELECT 1 FROM temp.rhx_save_scratch WHERE namespace=? LIMIT 1",
            &[Bind::Blob(namespace)],
        )?;
        if q.step()? {
            return Err("temporal plan found unreconciled owned scratch".into());
        }
    }
    Ok(())
}
fn clear(db: Db) -> Result<()> {
    for namespace in NAMESPACES {
        loop {
            let mut q = db.prepare(
                "SELECT key FROM temp.rhx_save_scratch WHERE namespace=? ORDER BY key LIMIT 128",
                &[Bind::Blob(namespace)],
            )?;
            let mut keys = Vec::new();
            let mut bytes = 0usize;
            while bytes < CHUNK_BYTES && q.step()? {
                let key = q.blob(0)?;
                record_shape(&key, &[])?;
                bytes = bytes
                    .checked_add(key.len())
                    .ok_or("temporal cleanup chunk overflow")?;
                keys.push(key);
            }
            drop(q);
            if keys.is_empty() {
                break;
            }
            let sql = format!(
                "DELETE FROM temp.rhx_save_scratch WHERE namespace=? AND key IN ({})",
                vec!["?"; keys.len()].join(",")
            );
            let mut bindings = vec![Bind::Blob(namespace)];
            bindings.extend(keys.iter().map(|key| Bind::Blob(key)));
            db.execute_exact(&sql, &bindings, keys.len() as u64)?;
        }
    }
    Ok(())
}
fn required(raw: &[u8]) -> Result<bool> {
    match raw {
        [0] => Ok(false),
        [1] => Ok(true),
        _ => Err("temporal plan requirement flag differs".into()),
    }
}
fn need(queries: &PlanQueries, namespace: &[u8], key: &[u8], must_exist: bool) -> Result<bool> {
    match queries.get(namespace, key)? {
        Some(old) => {
            let prior = required(&old)?;
            if must_exist && !prior {
                replace(queries.db, namespace, key, &[1])?;
            }
            Ok(false)
        }
        None => {
            queries.insert(namespace, key, &[u8::from(must_exist)])?;
            Ok(true)
        }
    }
}
// Prefix-free tuple framing preserves byte order in the spilled plan.
fn pair(first: &[u8], second: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(first.len() + second.len() + 4);
    for field in [first, second] {
        for byte in field {
            out.push(*byte);
            if *byte == 0 {
                out.push(255);
            }
        }
        out.extend_from_slice(&[0, 0]);
    }
    out
}
fn unpair(raw: &[u8]) -> Result<(Vec<u8>, Vec<u8>)> {
    let mut at = 0usize;
    let mut take = || -> Result<Vec<u8>> {
        let mut value = Vec::new();
        loop {
            let b = *raw.get(at).ok_or("temporal plan tuple truncated")?;
            at += 1;
            if b != 0 {
                value.push(b);
                continue;
            }
            match raw.get(at) {
                Some(255) => {
                    value.push(0);
                    at += 1;
                }
                Some(0) => {
                    at += 1;
                    return Ok(value);
                }
                _ => return Err("temporal plan tuple escape differs".into()),
            }
        }
    };
    let first = take()?;
    let second = take()?;
    if at != raw.len() {
        return Err("temporal plan tuple has trailing bytes".into());
    }
    Ok((first, second))
}
fn values(expected: Option<[u8; 32]>, new: Option<[u8; 32]>) -> Vec<u8> {
    let mut out = Vec::with_capacity(66);
    for value in [expected, new] {
        out.push(u8::from(value.is_some()));
        if let Some(value) = value {
            out.extend_from_slice(&value);
        }
    }
    out
}
fn decode_values(raw: &[u8]) -> Result<(Option<[u8; 32]>, Option<[u8; 32]>)> {
    let mut at = 0usize;
    let mut take = || -> Result<Option<[u8; 32]>> {
        match raw.get(at) {
            Some(0) => {
                at += 1;
                Ok(None)
            }
            Some(1) => {
                at += 1;
                let value = raw
                    .get(at..at + 32)
                    .ok_or("temporal plan value truncated")?
                    .try_into()
                    .unwrap();
                at += 32;
                Ok(Some(value))
            }
            _ => Err("temporal plan value tag differs".into()),
        }
    };
    let expected = take()?;
    let new = take()?;
    if at != raw.len() {
        return Err("temporal plan value trailing bytes".into());
    }
    Ok((expected, new))
}
fn identity(
    queries: &PlanQueries,
    namespace: &[u8],
    order: &[u8],
    raw: &[u8],
    digest: [u8; 32],
    must_exist: bool,
) -> Result<bool> {
    if raw.len() > pages::MAX_VALUE_BYTES {
        return Err("temporal identity exceeds existing page value envelope".into());
    }
    if let Some(prior) = queries.get(namespace, &digest)? {
        if prior.get(1..) != Some(raw) {
            return Err("temporal planned identity digest collision".into());
        }
        let prior_required = required(&prior[..1])?;
        if must_exist && !prior_required {
            let mut next = vec![1];
            next.extend_from_slice(raw);
            replace(queries.db, namespace, &digest, &next)?;
        }
        return Ok(false);
    }
    let mut value = vec![u8::from(must_exist)];
    value.extend_from_slice(raw);
    queries.insert(namespace, &digest, &value)?;
    queries.insert(order, raw, &digest)?;
    Ok(true)
}

pub(super) struct Plan {
    queries: PlanQueries,
    resident: Option<resident::Rows>,
    spilled_prefix: u64,
    prefix_charge: usize,
    rows: u64,
    bytes: u64,
    terms: u64,
    targets: u64,
    owners: u64,
    heads: segment::PlannedHeads,
}
impl Plan {
    pub(super) fn new(view: &mut View<'_>) -> Result<Self> {
        if !view.overlay || !view.db.in_transaction() {
            return Err("temporal plan requires active Store transaction".into());
        }
        assert_empty(view.db)?;
        Ok(Self {
            queries: PlanQueries::new(view.db),
            resident: Some(resident::Rows::default()),
            spilled_prefix: 0,
            prefix_charge: 0,
            rows: 0,
            bytes: 0,
            terms: 0,
            targets: 0,
            owners: 0,
            heads: Default::default(),
        })
    }
    fn row(
        &mut self,
        term: Vec<u8>,
        owner: &[u8],
        expected: Option<[u8; 32]>,
        new: Option<[u8; 32]>,
    ) -> Result<()> {
        if term.is_empty() || term.len() > pages::MAX_KEY_BYTES
            || owner.is_empty() || owner.len() > crate::temporal_codec::MAX_OWNER_BYTES
        {
            return Err("temporal term/owner exceeds existing codec envelope".into());
        }
        let pending = match self.resident.as_mut() {
            Some(rows) => rows.push(term, owner, expected, new)?,
            None => Some(term),
        };
        if let Some(term) = pending {
            if let Some(prefix) = self.resident.take() {
                self.spilled_prefix = self.rows;
                self.prefix_charge = prefix.charge();
                prefix.drain(|k, o, before, after| self.spill(k, o, before, after))?;
            }
            self.spill(&term, owner, expected, new)?;
        }
        self.rows = self.rows.checked_add(1).ok_or("temporal transition count overflow")?;
        Ok(())
    }
    fn spill(
        &mut self,
        term: &[u8],
        owner: &[u8],
        expected: Option<[u8; 32]>,
        new: Option<[u8; 32]>,
    ) -> Result<()> {
        if need(&self.queries, TERMS, term, expected.is_some())? {
            self.terms = self
                .terms
                .checked_add(1)
                .ok_or("temporal term count overflow")?;
        }
        let key = pair(term, owner);
        let value = values(expected, new);
        if self.queries.get(ROWS, &key)?.is_some() {
            return Err("duplicate temporal term-owner transition".into());
        }
        self.queries.insert(ROWS, &key, &value)?;
        self.bytes = self
            .bytes
            .checked_add((key.len() + value.len()) as u64)
            .ok_or("temporal plan byte count overflow")?;
        Ok(())
    }
    fn target(&mut self, owner: &[Value], revision: &Value, must_exist: bool) -> Result<[u8; 32]> {
        if !natural(revision) {
            return Err("temporal selected revision is not a natural integer".into());
        }
        let raw = model::encode_key(&[owner, &[revision.clone()]].concat())?;
        let digest = hash(&raw);
        if identity(&self.queries, TARGETS, TARGET_ORDER, &raw, digest, must_exist)? {
            self.targets = self
                .targets
                .checked_add(1)
                .ok_or("temporal target count overflow")?;
        }
        Ok(digest)
    }
    pub(super) fn push(&mut self, state: &TemporalState, change: &OwnerTransition) -> Result<()> {
        owner_check(&change.owner, &state.project_id)?;
        let owner = one_owner(&change.owner)?;
        if owner.len() > crate::temporal_codec::MAX_OWNER_BYTES {
            return Err("temporal owner exceeds existing codec envelope".into());
        }
        let prior_rows = self.rows;
        let mut planned_head = None;
        if change.before != change.after {
            let expected = change
                .before
                .as_ref()
                .map(|r| self.target(&change.owner, r, true))
                .transpose()?;
            let new = change
                .after
                .as_ref()
                .map(|r| self.target(&change.owner, r, false))
                .transpose()?;
            let head = model::encode_key(&head_term(&change.owner))?;
            if state.posting_segments.is_some() {
                planned_head = Some(head.clone());
            }
            self.row(head, &owner, expected, new)?;
        }
        if !Arc::ptr_eq(&change.before_facts, &change.after_facts) {
            for difference in change
                .before_facts
                .symmetric_difference(&change.after_facts)?
            {
                let ((field, gram), direction) = difference?;
                let (expected, new) = direction.transition(PRESENT);
                self.row(
                    model::encode_key(&lexical_term(&change.owner, &field, &gram))?,
                    &owner,
                    expected,
                    new,
                )?;
            }
        }
        if self.rows != prior_rows {
            if state.posting_segments.is_some() {
                // Record even a head-only variant. Its own lookup must stay
                // direct when another variant changes many lexical rows.
                let lexical = self.rows - prior_rows - u64::from(planned_head.is_some());
                self.heads.observe(&owner, planned_head, lexical);
            }
            let must_exist = change.before.is_some() || !change.before_facts.is_empty()?;
            if identity(
                &self.queries,
                OWNERS,
                OWNER_ORDER,
                &owner,
                temporal::owner_key_digest(&owner),
                must_exist,
            )? {
                self.owners = self
                    .owners
                    .checked_add(1)
                    .ok_or("temporal owner count overflow")?;
            }
        }
        Ok(())
    }
    pub(super) fn seal(self, view: &mut View<'_>, state: &mut TemporalState) -> Result<(Prepared, DeltaCursor)> {
        let charge = self.resident.as_ref().map_or(self.prefix_charge, resident::Rows::charge);
        let peak = view.metrics.entry("temporal_plan_peak_charge_bytes".into()).or_default();
        *peak = (*peak).max(charge as u64);
        view.count("temporal_catalogue_targets_selected", self.targets);
        view.count("temporal_catalogue_owner_keys_selected", self.owners);
        view.count("temporal_transition_memberships", self.rows);
        view.count("temporal_transition_plan_spilled_bytes", self.bytes);
        let started = Instant::now();
        let loads = view.metrics.get("page_loads").copied().unwrap_or(0);
        let bytes = view.metrics.get("page_bytes_loaded").copied().unwrap_or(0);
        let writes = view.metrics.get("page_writes_staged").copied().unwrap_or(0);
        let db = self.queries.db;
        let resident = if let Some(rows) = self.resident {
            view.count("temporal_plan_resident_cuts", 1);
            view.count("temporal_plan_resident_rows", self.rows);
            let mut ids = resident::Assignments::default();
            let mut terms = rows.terms();
            admit_term_stream(view, state, || Ok(terms.next()), |_, id| ids.bind(id))?;
            drop(terms);
            view.count("temporal_catalogue_terms_selected", ids.len() as u64);
            Some((rows, ids))
        } else {
            view.count("temporal_plan_spill_cuts", 1);
            view.count("temporal_plan_spill_rows", self.rows);
            view.count("temporal_plan_spill_prefix_rows", self.spilled_prefix);
            view.count("temporal_catalogue_terms_selected", self.terms);
            admit_terms(view, state, &self.queries)?;
            None
        };
        admit_identities(view, state, self.queries.db, false)?;
        admit_identities(view, state, self.queries.db, true)?;
        let cursor = match resident {
            Some((rows, ids)) => DeltaCursor::Resident(rows.changes(ids)?.into_iter()),
            None => spilled_cursor(&self.queries)?,
        };
        record_elapsed(view.metrics, "temporal_catalogue", started, false);
        view.count(
            "temporal_catalogue_page_bytes_loaded",
            view.metrics.get("page_bytes_loaded").copied().unwrap_or(0).saturating_sub(bytes),
        );
        view.count(
            "temporal_catalogue_page_loads",
            view.metrics.get("page_loads").copied().unwrap_or(0) - loads,
        );
        view.count(
            "temporal_catalogue_page_writes_staged",
            view.metrics.get("page_writes_staged").copied().unwrap_or(0) - writes,
        );
        Ok((Prepared { db, heads: self.heads }, cursor))
    }
}
fn spilled_cursor(queries: &PlanQueries) -> Result<DeltaCursor> {
    let mut rows = ordered(queries.db, ROWS)?;
    while rows.step()? {
        let (term, owner) = unpair(&rows.blob(0)?)?;
        let id = queries.get(TERM_IDS, &term)?.ok_or("planned term ID absent")?;
        if id.len() != 8 {
            return Err("planned term ID width differs".into());
        }
        let mut key = id;
        key.extend_from_slice(&owner);
        let value = rows.blob(1)?;
        decode_values(&value)?;
        queries.insert(DELTA, &key, &value)?;
    }
    drop(rows);
    Ok(DeltaCursor::Spilled(ordered(queries.db, DELTA)?))
}
fn admit_terms(view: &mut View<'_>, state: &mut TemporalState, queries: &PlanQueries) -> Result<()> {
    let mut selected = ordered(queries.db, TERMS)?;
    admit_term_stream(view, state, || {
        if !selected.step()? {
            return Ok(None);
        }
        Ok(Some((selected.blob(0)?, required(&selected.blob(1)?)?)))
    }, |key, id| {
        if let Some(other) = queries.get(IDS_TERMS, &id.to_be_bytes())? {
            if other != key {
                return Err("temporal catalogue aliases selected terms".into());
            }
        }
        queries.insert(TERM_IDS, key, &id.to_be_bytes())?;
        queries.insert(IDS_TERMS, &id.to_be_bytes(), key)
    })
}

// Both transports drive this same ordered catalogue algorithm. The exact
// chunk boundaries are significant for page allocation and root digests.
fn admit_term_stream(
    view: &mut View<'_>,
    state: &mut TemporalState,
    mut next: impl FnMut() -> Result<Option<(Vec<u8>, bool)>>,
    mut bind: impl FnMut(&[u8], u64) -> Result<()>,
) -> Result<()> {
    let mut finished = false;
    let mut next_term = state.next_term;
    while !finished {
        let mut chunk = Vec::new();
        let mut bytes = 0usize;
        while chunk.len() < CHUNK_ROWS && bytes < CHUNK_BYTES {
            let Some((key, must_exist)) = next()? else {
                finished = true;
                break;
            };
            bytes = bytes
                .checked_add(key.len() + 16)
                .ok_or("temporal catalogue chunk overflow")?;
            chunk.push((key, must_exist));
        }
        if chunk.is_empty() {
            break;
        }
        let keys = chunk.iter().map(|p| p.0.as_slice()).collect::<Vec<_>>();
        let mut plans = chunk.iter();
        let mut edits = Vec::new();
        pages::visit_keys(view, state.terms.as_ref(), &keys, &mut |key, prior| {
            let (wanted, must_exist) = plans.next().ok_or("temporal term plan missing")?;
            if key != wanted.as_slice() {
                return Err("temporal term catalogue lookup changed order".into());
            }
            let id = if let Some(raw) = prior {
                let id = u64::from_be_bytes(
                    raw.try_into()
                        .map_err(|_| "temporal term catalogue value differs")?,
                );
                if id == 0 || id >= state.next_term {
                    return Err("temporal term ID outside allocator".into());
                }
                id
            } else {
                if *must_exist {
                    return Err("temporal predecessor term absent".into());
                }
                let id = next_term;
                next_term = next_term
                    .checked_add(1)
                    .ok_or("temporal term allocator overflow")?;
                edits.push(pages::Change {
                    key: key.to_vec(),
                    expected: None,
                    new: Some(id.to_be_bytes().to_vec()),
                });
                id
            };
            bind(key, id)
        })?;
        if plans.next().is_some() {
            return Err("temporal term catalogue lookup incomplete".into());
        }
        if !edits.is_empty() {
            state.terms = pages::edit(view, state.terms.as_ref(), &edits)?;
            let reverse = edits
                .iter()
                .map(|e| pages::Change {
                    key: e.new.clone().unwrap(),
                    expected: None,
                    new: Some(e.key.clone()),
                })
                .collect::<Vec<_>>();
            state.compact.terms_by_id =
                pages::edit(view, state.compact.terms_by_id.as_ref(), &reverse)?;
        }
        view.count("temporal_catalogue_terms_inserted", edits.len() as u64);
    }
    state.next_term = next_term;
    Ok(())
}
fn admit_identities(
    view: &mut View<'_>,
    state: &mut TemporalState,
    db: Db,
    owners: bool,
) -> Result<()> {
    let namespace = if owners { OWNERS } else { TARGETS };
    let mut selected = ordered(db, namespace)?;
    let mut finished = false;
    while !finished {
        let mut chunk = Vec::new();
        let mut bytes = 0usize;
        while chunk.len() < CHUNK_ROWS && bytes < CHUNK_BYTES {
            if !selected.step()? {
                finished = true;
                break;
            }
            let key = selected.blob(0)?;
            let value = selected.blob(1)?;
            if key.len() != 32 || value.is_empty() {
                return Err("planned identity shape differs".into());
            }
            let must_exist = required(&value[..1])?;
            let raw = value[1..].to_vec();
            let actual = if owners {
                temporal::owner_key_digest(&raw)
            } else {
                hash(&raw)
            };
            if key != actual {
                return Err("planned identity hash differs".into());
            }
            bytes = bytes
                .checked_add(key.len() + raw.len() + 16)
                .ok_or("temporal identity chunk overflow")?;
            chunk.push((key, raw, must_exist));
        }
        if chunk.is_empty() {
            break;
        }
        let keys = chunk.iter().map(|p| p.0.as_slice()).collect::<Vec<_>>();
        let mut plans = chunk.iter();
        let mut edits = Vec::new();
        let root = if owners {
            &state.owner_keys
        } else {
            &state.targets
        };
        pages::visit_keys(view, root.as_ref(), &keys, &mut |key, prior| {
            let (_, raw, must_exist) = plans.next().ok_or("temporal identity plan absent")?;
            match prior {
                Some(prior) if prior != raw => {
                    return Err("temporal identity digest collision".into())
                }
                Some(_) => (),
                None if *must_exist => return Err("temporal predecessor identity absent".into()),
                None => edits.push(pages::Change {
                    key: key.to_vec(),
                    expected: None,
                    new: Some(raw.clone()),
                }),
            }
            Ok(())
        })?;
        if !edits.is_empty() {
            if owners {
                state.owner_keys = pages::edit(view, state.owner_keys.as_ref(), &edits)?;
            } else {
                state.targets = pages::edit(view, state.targets.as_ref(), &edits)?;
            }
        }
        view.count(
            if owners {
                "temporal_catalogue_owner_keys_inserted"
            } else {
                "temporal_catalogue_targets_inserted"
            },
            edits.len() as u64,
        );
    }
    drop(selected);
    // IDs are allocated by complete canonical raw-key order, never digest order
    // or batch/worker completion order. Chunk boundaries do not change IDs.
    let mut selected = ordered(db, if owners { OWNER_ORDER } else { TARGET_ORDER })?;
    let mut finished = false;
    while !finished {
        let mut chunk = Vec::new();
        let mut bytes = 0usize;
        while chunk.len() < CHUNK_ROWS && bytes < CHUNK_BYTES {
            if !selected.step()? {
                finished = true;
                break;
            }
            let raw = selected.blob(0)?;
            let digest: [u8; 32] = selected
                .blob(1)?
                .try_into()
                .map_err(|_| "planned compact digest width differs")?;
            bytes = bytes
                .checked_add(raw.len() + 32)
                .ok_or("compact identity chunk overflow")?;
            chunk.push((raw, digest));
        }
        if chunk.is_empty() {
            break;
        }
        let rows = chunk
            .iter()
            .map(|(raw, digest)| (raw.as_slice(), *digest))
            .collect::<Vec<_>>();
        if owners {
            state.compact.owners.admit(view, &rows)?;
        } else {
            state.compact.targets.admit(view, &rows)?;
        }
    }
    Ok(())
}
pub(super) struct Prepared {
    db: Db,
    pub(super) heads: segment::PlannedHeads,
}
impl Prepared {
    pub(super) fn close(self) -> Result<()> {
        clear(self.db)
    }
}
pub(super) enum DeltaCursor {
    Resident(std::vec::IntoIter<temporal::Change>),
    Spilled(crate::sql::Statement),
}
impl DeltaCursor {
    pub(super) fn next(&mut self) -> Result<Option<temporal::Change>> {
        let rows = match self {
            Self::Resident(rows) => return Ok(rows.next()),
            Self::Spilled(rows) => rows,
        };
        if !rows.step()? {
            return Ok(None);
        }
        let key = rows.blob(0)?;
        if key.len() < 9 {
            return Err("planned delta key differs".into());
        }
        let term = u64::from_be_bytes(key[..8].try_into().unwrap());
        let owner = key[8..].to_vec();
        let (expected, new) = decode_values(&rows.blob(1)?)?;
        Ok(Some(temporal::Change {
            term,
            owner,
            expected,
            new,
        }))
    }
}
