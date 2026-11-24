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

// A segment change is a logical state at a scientific cut. It owns no
// single physical temporal leaf: page_id zero explicitly identifies such a
// projected fragment. Legacy leaf IDs and their [page,row] cursors stay intact.
const SEGMENT_CURSOR: &str = "posting_segments";
type ChangeRow = (Vec<u8>, u64, Option<Vec<u8>>);

#[derive(Clone, Debug)]
struct Change {
    key: Vec<u8>,
    cut: u64,
    term: u64,
    value: Option<[u8; 32]>,
}

impl Change {
    fn decode((key, cut, value): ChangeRow, base: u64, latest: u64) -> Result<Self> {
        if key.len() <= 8 || key.len() - 8 > crate::temporal_codec::MAX_OWNER_BYTES
            || cut <= base || cut > latest {
            return Err("temporal posting audit change outside key or scientific horizon".into());
        }
        let term = u64::from_be_bytes(key[..8].try_into().unwrap());
        let owner = model::decode_key(&key[8..])?;
        if term == 0 || owner.len() != 1 || !owner[0].is_string()
            || model::encode_key(&owner)? != key[8..] {
            return Err("temporal posting audit key is not a canonical term and owner".into());
        }
        let value = value.map(|v| v.try_into().map_err(|_| "temporal posting audit value width differs"))
            .transpose()?;
        Ok(Self { key, cut, term, value })
    }
    fn owner(&self) -> &[u8] { &self.key[8..] }
    fn fragment(&self, next: Option<&Self>) -> Result<Option<temporal::LeafFragment>> {
        let end = if let Some(next) = next {
            if (next.key.as_slice(), next.cut) <= (self.key.as_slice(), self.cut) {
                return Err("temporal posting history repeated or moved backward".into());
            }
            if next.key == self.key {
                if next.value == self.value {
                    return Err("temporal posting history contains an ineffective change".into());
                }
                next.cut
            } else { temporal::OPEN_END }
        } else { temporal::OPEN_END };
        Ok(self.value.map(|value| temporal::LeafFragment {
            page_id: 0, term: self.term, owner: self.owner().to_vec(), born: self.cut, end, value,
        }))
    }
    fn cursor(&self) -> Result<Value> {
        Ok(json!([SEGMENT_CURSOR, self.term, model::decode_key(self.owner())?[0], self.cut]))
    }
}

struct Changes {
    rows: std::collections::VecDeque<ChangeRow>,
    after: Option<(Vec<u8>, u64)>,
    exhausted: bool,
    remaining: Option<usize>,
}
impl Changes {
    fn after(after: Option<(Vec<u8>, u64)>, remaining: Option<usize>) -> Self {
        Self { rows: Default::default(), after, exhausted: false, remaining }
    }
    fn next(&mut self, view: &mut View<'_>, history: &segment::PostingHistory) -> Result<Option<Change>> {
        if self.rows.is_empty() && !self.exhausted {
            let bound = self.after.as_ref().map(|(key, cut)| (key.as_slice(), *cut));
            let limit = self.remaining.unwrap_or(128).min(128);
            if limit == 0 { return Err("temporal fragment exporter exceeded its scan envelope".into()); }
            self.rows = history.changes.history_page(view, bound, bound.is_some(), limit, 2 * 1024 * 1024)?.into();
            self.exhausted = self.rows.is_empty();
        }
        let Some(row) = self.rows.pop_front() else { return Ok(None) };
        if let Some(remaining) = self.remaining.as_mut() { *remaining -= 1; }
        let event = Change::decode(row, history.changes.base_cut(), history.changes.latest_cut())?;
        if self.after.as_ref().is_some_and(|(k,c)| (k.as_slice(),*c) >= (event.key.as_slice(),event.cut)) {
            return Err("temporal posting history did not advance".into());
        }
        self.after = Some((event.key.clone(), event.cut));
        Ok(Some(event))
    }
}

fn fragment_json(row: &temporal::LeafFragment) -> Result<Value> {
    Ok(json!({"page_id":row.page_id,"term":row.term,"owner":model::decode_key(&row.owner)?,
        "born":row.born,"end":if row.end==temporal::OPEN_END{Value::Null}else{json!(row.end)},
        "value":hex(&row.value)}))
}

fn qualify_change(view: &mut View<'_>, manifest: &Manifest, state: &TemporalState, e: &Change) -> Result<bool> {
    let digest = temporal::owner_key_digest(e.owner());
    let owner_id = state.compact.owner_id(view, &digest)?;
    if state.compact.owner_bytes(view, state.owner_keys.as_ref(), owner_id)? != e.owner() {
        return Err("temporal posting owner escaped its authenticated catalogue".into());
    }
    let lexical = state.compact.lexical(view, state.terms.as_ref(), e.term)?;
    if let Some(v) = e.value {
        state.compact.value_id(view, state.terms.as_ref(), e.term, &v)?;
        if !lexical {
            let identity = target_identity(view, state, &v)?;
            let term_key = pages::get(view, state.compact.terms_by_id.as_ref(), &e.term.to_be_bytes())?
                .ok_or("temporal posting head term is absent")?;
            let qualified = head_term(&identity[..5]);
            if model::encode_key(&qualified)? != term_key || one_owner(&identity[..5])? != e.owner() {
                return Err("temporal posting head target crosses scientific scope".into());
            }
            selected_occurrence(view, manifest, &identity, e.cut)?;
        }
    }
    Ok(lexical)
}

// All base fragments have already been authenticated and placed in the audit
// workspace. Only the open fragment of a key's actual base value is cut short.
fn audit_changes(view: &mut View<'_>, manifest: &Manifest, state: &mut TemporalState,
                 history: &segment::PostingHistory) -> Result<u64> {
    let db = view.db;
    let mut stream = Changes::after(None, None);
    let mut current = stream.next(view, history)?;
    let mut previous_key: Option<Vec<u8>> = None;
    let mut positives = 0;
    while let Some(event) = current.take() {
        current = stream.next(view, history)?;
        let fragment = event.fragment(current.as_ref())?;
        let lexical = qualify_change(view, manifest, state, &event)?;
        if previous_key.as_deref() != Some(event.key.as_slice()) {
            let base = get(view, state, history.base_cut, event.term, event.owner())?.map(|row| row.value);
            if base == event.value { return Err("first temporal posting change leaves the base value unchanged".into()); }
            if let Some(old) = base {
                let close = event.cut.to_be_bytes();
                let open = temporal::OPEN_END.to_be_bytes();
                if lexical {
                    db.execute_exact("UPDATE temp.rhx_audit_intervals SET end=? WHERE role=0 AND term=? AND owner=? AND end=? AND value=?",
                        &[Bind::Blob(&close), Bind::Int(event.term), Bind::Blob(event.owner()), Bind::Blob(&open), Bind::Blob(&old)], 1)?;
                } else {
                    db.execute_exact("UPDATE temp.rhx_audit_heads SET end=? WHERE target=? AND owner=? AND end=?",
                        &[Bind::Blob(&close), Bind::Blob(&old), Bind::Blob(event.owner()), Bind::Blob(&open)], 1)?;
                }
            }
        }
        if let Some(fragment) = fragment {
            record_fragment(db, fragment)?;
            positives += 1;
        }
        previous_key = Some(event.key);
    }
    Ok(positives)
}

fn clip_base(view: &mut View<'_>, history: &segment::PostingHistory, f: &mut temporal::LeafFragment) -> Result<()> {
    if f.born > history.base_cut || (f.end != temporal::OPEN_END && f.end > history.base_cut) {
        return Err("frozen temporal fragment crosses its scientific horizon".into());
    }
    if f.end != temporal::OPEN_END { return Ok(()) }
    let mut key = f.term.to_be_bytes().to_vec();
    key.extend_from_slice(&f.owner);
    let found = history.changes.history_seek(view, Some((&key, history.changes.base_cut())), true)?;
    if let Some(row) = found {
        let event = Change::decode(row, history.changes.base_cut(), history.changes.latest_cut())?;
        if event.key < key { return Err("temporal posting boundary seek moved backward".into()); }
        if event.key == key {
            if event.value == Some(f.value) { return Err("first temporal posting change duplicates base value".into()); }
            f.end = event.cut;
        }
    }
    Ok(())
}

fn read_cursor(view: &mut View<'_>, history: &segment::PostingHistory, cursor: &[Value]) -> Result<Option<Change>> {
    if cursor.len() == 1 && cursor[0] == SEGMENT_CURSOR { return Ok(None) }
    if cursor.len()!=4 || cursor[0]!=SEGMENT_CURSOR || !cursor[2].is_string() {
        return Err("temporal posting cursor must identify a prior emitted fragment".into());
    }
    let term = cursor[1].as_u64().filter(|t| *t>0).ok_or("invalid temporal posting cursor term")?;
    let cut = cursor[3].as_u64().ok_or("invalid temporal posting cursor cut")?;
    let owner = model::encode_key(&cursor[2..3])?;
    if owner.len() > crate::temporal_codec::MAX_OWNER_BYTES { return Err("temporal posting cursor owner exceeds its envelope".into()); }
    let mut key = term.to_be_bytes().to_vec();
    key.extend(owner);
    let raw = history.changes.history_seek(view, Some((&key,cut)), false)?
        .ok_or("temporal posting cursor outside committed history")?;
    let event = Change::decode(raw,history.changes.base_cut(),history.changes.latest_cut())?;
    if event.key != key || event.cut != cut {
        return Err("temporal posting cursor did not identify a committed change".into());
    }
    Ok(Some(event))
}

pub(super) fn export_postings(view: &mut View<'_>, manifest: &Manifest, state: &TemporalState,
                             history: &segment::PostingHistory, cursor: &[Value], limit: usize) -> Result<Value> {
    let from = read_cursor(view, history, cursor)?;
    if let Some(e) = &from { qualify_change(view, manifest, state, e)?; }
    let mut stream = Changes::after(from.as_ref().map(|e|(e.key.clone(),e.cut)), Some(129));
    let mut current = stream.next(view,history)?;
    if let Some(e) = from { e.fragment(current.as_ref())?; }
    let mut items = Vec::new();
    let mut bytes = 0;
    let mut scanned = 0;
    let mut next_after = Value::Null;
    while let Some(event) = current.take() {
        // A positive value requires one successor lookahead for its exact end.
        // Tombstones have cursor positions too; an all-deletion prefix yields
        // a bounded, resumable empty page instead of an unbounded search.
        if scanned == 128 || items.len() == limit
            || (event.value.is_some() && bytes + event.owner().len() + 64 > 16 * 1024 * 1024) {
            return Ok(json!({"items":items,"scanned_records":scanned,"has_more":true,"next_after":next_after}));
        }
        current = stream.next(view,history)?;
        let candidate = event.fragment(current.as_ref())?;
        qualify_change(view, manifest, state, &event)?;
        if let Some(fragment) = candidate {
            bytes += fragment.owner.len() + 64;
            items.push(fragment_json(&fragment)?);
        }
        scanned += 1;
        next_after = event.cursor()?;
    }
    Ok(json!({"items":items,"scanned_records":scanned,"has_more":false,"next_after":null}))
}

pub(super) fn finish_base_page(view: &mut View<'_>, manifest: &Manifest, state: &TemporalState,
                             history: &segment::PostingHistory, mut rows: Vec<temporal::LeafFragment>,
                             next: Option<(u64,usize)>, limit: usize) -> Result<Value> {
    for row in &mut rows { clip_base(view,history,row)?; }
    if rows.is_empty() {
        return export_postings(view, manifest, state, history, &[json!(SEGMENT_CURSOR)], limit);
    }
    let items = rows.iter().map(fragment_json).collect::<Result<Vec<_>>>()?;
    let cursor = if let Some(position) = next { json!(position) } else {
        let start = [json!(SEGMENT_CURSOR)];
        if history.changes.history_seek(view,None,false)?.is_some() { json!(start) } else { Value::Null }
    };
    Ok(json!({"items":items,"has_more":!cursor.is_null(),"next_after":cursor}))
}

fn record_fragment(db: Db, fragment: temporal::LeafFragment) -> Result<()> {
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
    let mut basis = state.tree.clone();
    if let Some(history) = &state.posting_segments { basis.latest_cut = history.base_cut; }
    let summary = temporal::audit(
        &mut AuditView {
            view,
            keys: state.owner_keys.clone(),
            compact: state.compact.clone(),
            cache: ReadCache::default(),
            terms: state.terms.clone(),
            targets: state.targets.clone(),
        },
        &basis,
        MAX_AUDIT_PAGES,
        |fragment| {
            if let Some(history) = &state.posting_segments {
                if fragment.born > history.base_cut || (fragment.end != temporal::OPEN_END && fragment.end > history.base_cut) {
                    return Err("frozen temporal audit fragment exceeds its scientific horizon".into());
                }
            }
            record_fragment(db, fragment)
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
    let added_fragments = if let Some(history) = state.posting_segments.clone() {
        audit_changes(view, manifest, state, &history)?
    } else { 0 };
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
        json!({"pages":summary.pages,"leaf_fragments":summary.leaf_rows+added_fragments,"root_intervals":summary.root_intervals,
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

#[cfg(test)]
mod posting_audit_tests {
    use super::*;

    fn raw(term: u64, owner: &str, cut: u64, v: Option<u8>) -> ChangeRow {
        let mut key = term.to_be_bytes().to_vec();
        key.extend(model::encode_key(&[json!(owner)]).unwrap());
        (key, cut, v.map(|n| vec![n;32]))
    }

    #[test]
    fn posting_audit_preserves_withdrawal_reselection_and_owner_boundaries() {
        let rows = [
            raw(2,"same",7,Some(1)), raw(2,"same",9,None),
            raw(2,"same",11,Some(1)), raw(2,"same",12,Some(4)),
            raw(3,"same",11,Some(4)),
        ].into_iter().map(|r| Change::decode(r, 6, 12).unwrap()).collect::<Vec<_>>();
        let fragments = (0..rows.len()).filter_map(|i| rows[i].fragment(rows.get(i+1)).unwrap())
            .map(|f|(f.term,f.born,f.end,f.value[0],f.page_id)).collect::<Vec<_>>();
        assert_eq!(fragments, [(2,7,9,1,0),(2,11,12,1,0),(2,12,temporal::OPEN_END,4,0),
            (3,11,temporal::OPEN_END,4,0)]);
    }

    #[test]
    fn posting_audit_rejects_future_bytes_and_overlapping_or_ineffective_changes() {
        for row in [raw(1,"v",6,None),raw(1,"v",13,None),raw(0,"v",8,None),
            (vec![0;8],9,None),([1u64.to_be_bytes().as_slice(), &[0xfe]].concat(),9,None),
            (raw(1,"v",8,None).0,8,Some(vec![7;31]))] {
            assert!(Change::decode(row,6,12).is_err());
        }
        let first = Change::decode(raw(2,"v",8,Some(1)), 6,12).unwrap();
        for row in [raw(2,"v",8,None),raw(2,"v",7,Some(3)),raw(2,"v",9,Some(1)),raw(1,"v",9,None)] {
            assert!(first.fragment(Some(&Change::decode(row,6,12).unwrap())).is_err());
        }
        let drop = Change::decode(raw(2,"v",9,None),6,12).unwrap();
        let repeated = Change::decode(raw(2,"v",10,None),6,12).unwrap();
        assert!(drop.fragment(Some(&repeated)).is_err());
    }
}
