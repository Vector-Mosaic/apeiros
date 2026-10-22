//! Complete temporal relation audit with connection-local, spillable work rows.
//! No authenticated page, source, descriptor, or Store transaction is modified.
//! TEMP storage follows the connection's existing SQLite settings; this bounds
//! resident Rust records, not SQLite cache residency or process RSS.
use super::*;
use crate::sql::{Db, Statement};

const MAX_KEY: usize = 256 * 1024;
const MAX_VALUE: usize = 2 * 1024 * 1024;
const TABLES: [&str; 5] = [
    "rhx_audit_work",
    "rhx_audit_terms",
    "rhx_audit_targets",
    "rhx_audit_heads",
    "rhx_audit_intervals",
];

struct Workspace {
    db: Db,
    owned: Vec<&'static str>,
}
impl Workspace {
    fn new(db: Db) -> Result<Self> {
        if db.count("SELECT count(*) FROM sqlite_temp_master WHERE name IN ('rhx_audit_work','rhx_audit_terms','rhx_audit_targets','rhx_audit_heads','rhx_audit_intervals','rhx_audit_heads_order','rhx_audit_intervals_order')")? != 0 {
            return Err("temporal audit workspace name is already occupied".into());
        }
        let mut workspace = Self {
            db,
            owned: Vec::new(),
        };
        for (table, sql) in TABLES.into_iter().zip([
            "CREATE TEMP TABLE rhx_audit_work(key BLOB PRIMARY KEY,value BLOB NOT NULL) WITHOUT ROWID",
            "CREATE TEMP TABLE rhx_audit_terms(id INTEGER PRIMARY KEY,key BLOB NOT NULL UNIQUE)",
            "CREATE TEMP TABLE rhx_audit_targets(digest BLOB PRIMARY KEY,identity BLOB NOT NULL,used INTEGER NOT NULL) WITHOUT ROWID",
            "CREATE TEMP TABLE rhx_audit_heads(target BLOB NOT NULL,owner BLOB NOT NULL,born BLOB NOT NULL,end BLOB NOT NULL)",
            // Physical duplicates must survive staging: normalization rejects
            // overlap, including two byte-identical intervals.
            "CREATE TEMP TABLE rhx_audit_intervals(role INTEGER NOT NULL,term INTEGER NOT NULL,owner BLOB NOT NULL,born BLOB NOT NULL,end BLOB NOT NULL,value BLOB NOT NULL)",
        ]) {
            db.execute(sql, &[])?;
            workspace.owned.push(table);
        }
        for sql in [
            "CREATE INDEX temp.rhx_audit_heads_order ON rhx_audit_heads(target,born,end)",
            "CREATE INDEX temp.rhx_audit_intervals_order ON rhx_audit_intervals(role,term,owner,born,end,value)",
        ] {
            db.execute(sql, &[])?;
        }
        Ok(workspace)
    }
    fn clear(&mut self) -> Result<()> {
        while let Some(table) = self.owned.last() {
            self.db
                .execute(&format!("DROP TABLE IF EXISTS temp.{table}"), &[])?;
            self.owned.pop();
        }
        Ok(())
    }
}
impl Drop for Workspace {
    fn drop(&mut self) {
        let _ = self.clear();
    }
}

fn bounded(key: &[u8], value: &[u8]) -> Result<()> {
    if key.is_empty() || key.len() > MAX_KEY || value.len() > MAX_VALUE {
        return Err("temporal audit workspace record exceeds its byte envelope".into());
    }
    Ok(())
}
fn blob(db: Db, sql: &str, bindings: &[Bind<'_>]) -> Result<Vec<u8>> {
    let mut query = db.prepare(sql, bindings)?;
    if !query.step()? {
        return Err("temporal audit catalogue reference is absent".into());
    }
    let value = query.blob(0)?;
    if value.len() > MAX_VALUE || query.step()? {
        return Err("temporal audit catalogue lookup shape differs".into());
    }
    Ok(value)
}
fn cut(raw: &[u8]) -> Result<u64> {
    Ok(u64::from_be_bytes(
        raw.try_into()
            .map_err(|_| "temporal audit interval width differs")?,
    ))
}

/// Read-only authenticated page capability, with a separate ephemeral workspace
/// capability. An audit cannot acquire the pending Store mutation overlay.
struct AuditView<'a, 'b> {
    view: &'a mut View<'b>,
    keys: Option<pages::Root>,
    compact: CompactState,
    cache: ReadCache,
    terms: Option<pages::Root>,
    targets: Option<pages::Root>,
}
impl PageIo for AuditView<'_, '_> {
    fn page_format(&self) -> pages::PageFormat { self.view.page_format() }
    fn get(&mut self, id: u64) -> Result<Vec<u8>> {
        self.view.get(id)
    }
    fn allocate(&mut self) -> Result<u64> {
        Err("audit cannot allocate authenticated pages".into())
    }
    fn put(&mut self, _: u64, _: Vec<u8>) -> Result<()> {
        Err("audit cannot write authenticated pages".into())
    }
    fn retire(&mut self, _: u64) -> Result<()> {
        Err("audit cannot retire authenticated pages".into())
    }
}
impl OwnerKeyIo for AuditView<'_, '_> {
    fn count(&mut self, key: &str, n: u64) {
        self.view.count(key, n);
    }
    fn owner_key(&mut self, id: OwnerId) -> Result<Vec<u8>> {
        self.compact.owner_bytes(self.view, self.keys.as_ref(), id)
    }
    fn owner_id(&mut self, digest: &[u8; 32]) -> Result<OwnerId> {
        self.compact.owner_id(self.view, digest)
    }
    fn value_id(&mut self, term: u64, digest: &[u8; 32]) -> Result<ValueId> {
        self.cache
            .value_id(&self.compact, self.view, self.terms.as_ref(), term, digest)
    }
    fn value_hash(&mut self, term: u64, id: ValueId) -> Result<[u8; 32]> {
        self.cache.value_hash(
            &self.compact,
            self.view,
            self.terms.as_ref(),
            self.targets.as_ref(),
            term,
            id,
        )
    }
    fn validate_term(&mut self, term: u64) -> Result<()> {
        self.cache
            .validate_term(&self.compact, self.view, self.terms.as_ref(), term)
    }
    fn retain_owner_key(&mut self, _: [u8; 32], _: &[u8]) -> Result<()> {
        Err("audit cannot admit canonical owner keys".into())
    }
    fn batch_clear(&mut self) -> Result<()> {
        self.view.db.execute("DELETE FROM temp.rhx_audit_work", &[])
    }
    fn batch_get(&mut self, key: &[u8]) -> Result<Option<Vec<u8>>> {
        bounded(key, &[])?;
        let mut q = self.view.db.prepare(
            "SELECT value FROM temp.rhx_audit_work WHERE key=?",
            &[Bind::Blob(key)],
        )?;
        if !q.step()? {
            return Ok(None);
        }
        let value = q.blob(0)?;
        if q.step()? {
            return Err("temporal audit workspace lookup is not unique".into());
        }
        bounded(key, &value)?;
        Ok(Some(value))
    }
    fn batch_put(&mut self, key: &[u8], value: &[u8]) -> Result<()> {
        bounded(key, value)?;
        self.view.db.execute_exact(
            "INSERT OR REPLACE INTO temp.rhx_audit_work VALUES(?,?)",
            &[Bind::Blob(key), Bind::Blob(value)],
            1,
        )
    }
    fn batch_remove(&mut self, key: &[u8]) -> Result<()> {
        bounded(key, &[])?;
        self.view.db.execute(
            "DELETE FROM temp.rhx_audit_work WHERE key=?",
            &[Bind::Blob(key)],
        )
    }
    fn batch_seek(
        &mut self,
        prefix: &[u8],
        after: Option<&[u8]>,
    ) -> Result<Option<(Vec<u8>, Vec<u8>)>> {
        bounded(prefix, &[])?;
        if let Some(after) = after {
            bounded(after, &[])?;
            if !after.starts_with(prefix) {
                return Err("temporal audit workspace cursor escaped its prefix".into());
            }
        }
        let (sql, bound) = if let Some(after) = after {
            (
                "SELECT key,value FROM temp.rhx_audit_work WHERE key>? ORDER BY key LIMIT 1",
                after,
            )
        } else {
            (
                "SELECT key,value FROM temp.rhx_audit_work WHERE key>=? ORDER BY key LIMIT 1",
                prefix,
            )
        };
        let mut q = self.view.db.prepare(sql, &[Bind::Blob(bound)])?;
        if !q.step()? {
            return Ok(None);
        }
        let key = q.blob(0)?;
        if !key.starts_with(prefix) {
            return Ok(None);
        }
        let value = q.blob(1)?;
        bounded(&key, &value)?;
        if q.step()? {
            return Err("temporal audit workspace seek shape differs".into());
        }
        Ok(Some((key, value)))
    }
}

fn interval(
    db: Db,
    role: u64,
    term: u64,
    owner: &[u8],
    born: u64,
    end: u64,
    value: &[u8],
) -> Result<()> {
    bounded(owner, value)?;
    db.execute(
        "INSERT INTO temp.rhx_audit_intervals VALUES(?,?,?,?,?,?)",
        &[
            Bind::Int(role),
            Bind::Int(term),
            Bind::Blob(owner),
            Bind::Blob(&born.to_be_bytes()),
            Bind::Blob(&end.to_be_bytes()),
            Bind::Blob(value),
        ],
    )
}
#[derive(PartialEq, Eq)]
struct Interval {
    term: u64,
    owner: Vec<u8>,
    born: u64,
    end: u64,
    value: Vec<u8>,
}
struct Normalized {
    rows: Statement,
    pending: Option<Interval>,
    exhausted: bool,
}
impl Normalized {
    fn new(db: Db, role: u64) -> Result<Self> {
        Ok(Self { rows: db.prepare("SELECT term,owner,born,end,value FROM temp.rhx_audit_intervals WHERE role=? ORDER BY term,owner,born,end,value", &[Bind::Int(role)])?, pending: None, exhausted: false })
    }
    fn row(&mut self) -> Result<Option<Interval>> {
        if self.exhausted {
            return Ok(None);
        }
        if !self.rows.step()? {
            self.exhausted = true;
            return Ok(None);
        }
        let row = Interval {
            term: self.rows.integer(0)?,
            owner: self.rows.blob(1)?,
            born: cut(&self.rows.blob(2)?)?,
            end: cut(&self.rows.blob(3)?)?,
            value: self.rows.blob(4)?,
        };
        bounded(&row.owner, &row.value)?;
        if row.born >= row.end || row.value.len() != 32 {
            return Err("temporal audit interval shape differs".into());
        }
        Ok(Some(row))
    }
    fn next(&mut self) -> Result<Option<Interval>> {
        let mut current = match self.pending.take() {
            Some(row) => row,
            None => match self.row()? {
                Some(row) => row,
                None => return Ok(None),
            },
        };
        while let Some(next) = self.row()? {
            if (next.term, &next.owner) == (current.term, &current.owner) {
                if next.born < current.end {
                    return Err(
                        "temporal logical membership has overlapping physical intervals".into(),
                    );
                }
                if next.born == current.end && next.value == current.value {
                    current.end = next.end;
                    continue;
                }
            }
            self.pending = Some(next);
            break;
        }
        Ok(Some(current))
    }
}

fn relations(
    view: &mut View<'_>,
    manifest: &Manifest,
    state: &mut TemporalState,
    visited: &mut BTreeSet<u64>,
) -> Result<Value> {
    let db = view.db;
    let term_count = pages::audit(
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
            {
                return Err("audit temporal term catalogue shape/uniqueness differs".into());
            }
            bounded(key, &[])?;
            db.execute(
                "INSERT INTO temp.rhx_audit_terms VALUES(?,?)",
                &[Bind::Int(id), Bind::Blob(key)],
            )
        },
    )?;
    if term_count != state.next_term - 1 {
        return Err("audit temporal term allocator has unexplained gaps".into());
    }
    let owner_count = pages::audit(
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
    let target_count = pages::audit(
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
            bounded(key, value)?;
            db.execute(
                "INSERT INTO temp.rhx_audit_targets VALUES(?,?,0)",
                &[Bind::Blob(key), Bind::Blob(value)],
            )
        },
    )?;
    audit_compact(view, state, visited, owner_count, target_count, term_count)?;
    let summary = temporal::audit(
        &mut AuditView {
            view,
            keys: state.owner_keys.clone(),
            compact: state.compact.clone(),
            cache: ReadCache::default(),
            terms: state.terms.clone(),
            targets: state.targets.clone(),
        },
        &state.tree,
        MAX_AUDIT_PAGES,
        |fragment| {
            let parts = model::decode_key(&blob(
                db,
                "SELECT key FROM temp.rhx_audit_terms WHERE id=?",
                &[Bind::Int(fragment.term)],
            )?)?;
            let one = model::decode_key(&fragment.owner)?;
            if one.len() != 1 || !one[0].is_string() {
                return Err("temporal leaf owner shape differs".into());
            }
            if parts[0] == "lexical" {
                if fragment.value != PRESENT {
                    return Err("temporal lexical payload is not presence".into());
                }
                return interval(
                    db,
                    0,
                    fragment.term,
                    &fragment.owner,
                    fragment.born,
                    fragment.end,
                    &fragment.value,
                );
            }
            let identity = model::decode_key(&blob(
                db,
                "SELECT identity FROM temp.rhx_audit_targets WHERE digest=?",
                &[Bind::Blob(&fragment.value)],
            )?)?;
            if identity[..5] != [&parts[1..5], one.as_slice()].concat() {
                return Err("temporal head and target owners differ".into());
            }
            db.execute_exact(
                "UPDATE temp.rhx_audit_targets SET used=1 WHERE digest=?",
                &[Bind::Blob(&fragment.value)],
                1,
            )?;
            bounded(&fragment.owner, &fragment.value)?;
            db.execute(
                "INSERT INTO temp.rhx_audit_heads VALUES(?,?,?,?)",
                &[
                    Bind::Blob(&fragment.value),
                    Bind::Blob(&fragment.owner),
                    Bind::Blob(&fragment.born.to_be_bytes()),
                    Bind::Blob(&fragment.end.to_be_bytes()),
                ],
            )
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
    if db.count("SELECT count(*) FROM temp.rhx_audit_targets WHERE used=0")? != 0 {
        return Err("temporal target catalogue contains an unreferenced occurrence".into());
    }
    // Stream authenticated field grams directly from one immutable source. The
    // audit owns only its separate TEMP workspace, not the ordinary writer's
    // save-fact namespaces or transaction. Head fragments and expanded
    // expectations remain indexed TEMP rows, never a global cache.
    let mut targets = db.prepare(
        "SELECT digest,identity FROM temp.rhx_audit_targets ORDER BY digest",
        &[],
    )?;
    while targets.step()? {
        let digest = targets.blob(0)?;
        let identity = model::decode_key(&targets.blob(1)?)?;
        let binding = view
            .binding(manifest, &identity)?
            .ok_or("temporal selected source occurrence is absent")?;
        let source = view.source(&binding)?;
        let origin = source.metadata["origin_commit"]
            .as_u64()
            .ok_or("temporal selected source origin differs")?;
        let first_born = cut(&blob(
            db,
            "SELECT born FROM temp.rhx_audit_heads WHERE target=? ORDER BY born,end LIMIT 1",
            &[Bind::Blob(&digest)],
        )?)?;
        if origin > first_born {
            return Err("temporal head begins before source creation".into());
        }
        for name in source.fields.keys() {
            let field = view.field(&source, name)?;
            let mut after = None;
            let mut previous_gram = None;
            loop {
                let rows = crate::native_blocks::range(
                    view, field.grams.as_ref(), after.as_deref(), after.is_some(),
                    4096, crate::native_blocks::BLOCK_BYTES,
                )?;
                if rows.is_empty() { break; }
                for row in rows {
                    let (gram, _) = crate::native_blocks::decode_gram(&row.key)?;
                    if previous_gram.as_ref() != Some(&gram) {
                        let key = model::encode_key(&lexical_term(&identity[..5], name, &gram))?;
                        let mut q = db.prepare(
                            "SELECT id FROM temp.rhx_audit_terms WHERE key=?",
                            &[Bind::Blob(&key)],
                        )?;
                        if !q.step()? {
                            return Err("head source fact has no temporal term".into());
                        }
                        let id = q.integer(0)?;
                        if q.step()? {
                            return Err("temporal audit term lookup is not unique".into());
                        }
                        db.execute("INSERT INTO temp.rhx_audit_intervals SELECT 1,?,owner,born,end,? FROM temp.rhx_audit_heads WHERE target=?",
                            &[Bind::Int(id), Bind::Blob(&PRESENT), Bind::Blob(&digest)])?;
                    }
                    // Emit each (field,gram) once, even when its positions span
                    // a bounded range page. This is the same membership
                    // projection used by the writer, without writer scratch.
                    after = Some(crate::native_blocks::gram_key(&gram, u64::MAX)?);
                    previous_gram = Some(gram);
                }
            }
        }
    }
    let mut actual = Normalized::new(db, 0)?;
    let mut expected = Normalized::new(db, 1)?;
    loop {
        let a = actual.next()?;
        let e = expected.next()?;
        if a != e {
            return Err(
                "temporal lexical intervals differ from exact selected source history".into(),
            );
        }
        if a.is_none() {
            break;
        }
    }
    verify_current_endpoint(view, manifest, state)?;
    Ok(
        json!({"pages":summary.pages,"leaf_fragments":summary.leaf_rows,"root_intervals":summary.root_intervals,
        "term_count":term_count,"target_count":target_count,"latest_cut":state.tree.latest_cut,
        "selected_source_relation_checked":true,"scientific_selection_timeline_checked":false}),
    )
}

pub(super) fn audit(
    view: &mut View<'_>,
    manifest: &Manifest,
    visited: &mut BTreeSet<u64>,
) -> Result<Option<Value>> {
    let Some(mut state) = manifest.temporal.clone() else {
        return Ok(None);
    };
    if view.overlay {
        return Err("temporal audit requires a committed view".into());
    }
    let mut workspace = Workspace::new(view.db)?;
    let result = relations(view, manifest, &mut state, visited);
    let cleanup = workspace.clear();
    match (result, cleanup) {
        (Ok(value), Ok(())) => Ok(Some(value)),
        (Err(error), Err(cleanup)) => Err(format!(
            "{error}; audit workspace cleanup failed: {cleanup}"
        )),
        (Err(error), Ok(())) | (Ok(_), Err(error)) => Err(error),
    }
}

/// Audit all compact dictionary pages and their bijections, not merely the IDs
/// reached by the selected temporal query. Scans retain one bounded row.
fn audit_compact(
    view: &mut View<'_>,
    state: &TemporalState,
    visited: &mut BTreeSet<u64>,
    owner_count: u64,
    target_count: u64,
    term_count: u64,
) -> Result<()> {
    state.compact.check()?;
    for (dictionary, identities, first, expected_count, digest_fn) in [
        (
            &state.compact.owners,
            state.owner_keys.as_ref(),
            1u64,
            owner_count,
            temporal::owner_key_digest as fn(&[u8]) -> [u8; 32],
        ),
        (
            &state.compact.targets,
            state.targets.as_ref(),
            2u64,
            target_count,
            hash as fn(&[u8]) -> [u8; 32],
        ),
    ] {
        let forward_count = pages::audit(
            view,
            dictionary.by_digest.as_ref(),
            visited,
            MAX_AUDIT_PAGES,
            &mut |key, value| {
                if key.len() != 32 || value.len() != 8 {
                    return Err("compact forward binding shape differs".into());
                }
                Ok(())
            },
        )?;
        let reverse_count = pages::audit(
            view,
            dictionary.by_id.as_ref(),
            visited,
            MAX_AUDIT_PAGES,
            &mut |key, value| {
                if key.len() != 8 || value.len() != 32 {
                    return Err("compact reverse binding shape differs".into());
                }
                Ok(())
            },
        )?;
        if forward_count != reverse_count || forward_count != expected_count {
            return Err("compact dictionary coverage differs".into());
        }
        let mut after: Option<Vec<u8>> = None;
        let mut expected_id = first;
        while let Some((key, value)) = pages::seek(
            view,
            dictionary.by_id.as_ref(),
            after.as_deref(),
            false,
            true,
        )? {
            let id = u64::from_be_bytes(
                key.as_slice()
                    .try_into()
                    .map_err(|_| "compact ID width differs")?,
            );
            if id != expected_id || dictionary.resolve(view, id)?.as_slice() != value {
                return Err("compact dictionary allocator/bijection differs".into());
            }
            let raw = pages::get(view, identities, &value)?
                .ok_or("compact canonical identity missing")?;
            if digest_fn(&raw).as_slice() != value {
                return Err("compact canonical identity differs".into());
            }
            expected_id = expected_id
                .checked_add(1)
                .ok_or("compact allocator exhausted")?;
            after = Some(key);
        }
        if expected_id != dictionary.next_id {
            return Err("compact allocator contains unexplained gaps".into());
        }
    }
    let reverse_terms = pages::audit(
        view,
        state.compact.terms_by_id.as_ref(),
        visited,
        MAX_AUDIT_PAGES,
        &mut |key, value| {
            if key.len() != 8 || value.is_empty() {
                return Err("compact term reverse shape differs".into());
            }
            Ok(())
        },
    )?;
    if reverse_terms != term_count {
        return Err("compact term coverage differs".into());
    }
    let mut after: Option<Vec<u8>> = None;
    let mut expected_id = 1u64;
    while let Some((key, _)) = pages::seek(
        view,
        state.compact.terms_by_id.as_ref(),
        after.as_deref(),
        false,
        true,
    )? {
        let id = u64::from_be_bytes(
            key.as_slice()
                .try_into()
                .map_err(|_| "compact term width differs")?,
        );
        if id != expected_id {
            return Err("compact term allocator gap".into());
        }
        state
            .compact
            .validate_term(view, state.terms.as_ref(), id)?;
        expected_id = expected_id
            .checked_add(1)
            .ok_or("compact term allocator exhausted")?;
        after = Some(key);
    }
    if expected_id != state.next_term {
        return Err("compact term allocator differs".into());
    }
    Ok(())
}
