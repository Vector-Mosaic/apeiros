//! Spillable, operation-local ordinary-save plans on the caller's connection.
//!
//! The stage owner creates/clears temp.rhx_save_scratch and assigns distinct
//! namespaces. No DDL, commit, rollback, cache policy or aggregate science limit
//! is introduced here. Namespace handles do not own automatic deletion. An open
//! cursor requires its source namespaces to remain immutable until it is dropped;
//! the caller may write other namespaces in the same Store transaction.
use crate::{model, pages, sql::{Bind, Db, Result, ReusableStatement, Statement}};
use serde::{Deserialize, Serialize};
use serde_json::Value;

const MAX_NAMESPACE: usize = 256 * 1024;
// Each side keeps the existing ordinary-page value envelope. The wrapper only
// distinguishes missing from present JSON null; it does not narrow either side.
const MAX_STORED_CHANGE: usize = 2 * pages::MAX_VALUE_BYTES + 128;

fn transaction(db: Db) -> Result<()> {
    if !db.in_transaction() {
        return Err("save scratch requires the caller's active transaction".into());
    }
    Ok(())
}
fn namespace_check(namespace: &[u8]) -> Result<()> {
    if namespace.is_empty() || namespace.len() > MAX_NAMESPACE {
        return Err("save scratch namespace exceeds its transport envelope".into());
    }
    Ok(())
}
fn key_check(key: &[u8]) -> Result<()> {
    if key.len() > pages::MAX_KEY_BYTES {
        return Err("save scratch key exceeds the ordinary-page envelope".into());
    }
    Ok(())
}
fn same_connection(a: Db, b: Db) -> Result<()> {
    if a.0 != b.0 {
        return Err("save scratch namespaces belong to different connections".into());
    }
    transaction(a)
}
fn open_namespace(db: Db, namespace: &[u8]) -> Result<()> {
    transaction(db)?;
    namespace_check(namespace)?;
    // Resolve the owner-created schema without creating or changing anything.
    let mut query = db.prepare(
        "SELECT 1 FROM temp.rhx_save_scratch WHERE namespace=? LIMIT 0",
        &[Bind::Blob(namespace)],
    )?;
    if query.step()? { return Err("save scratch schema probe returned a row".into()); }
    Ok(())
}
fn clear_namespace(db: Db, namespace: &[u8]) -> Result<()> {
    transaction(db)?;
    namespace_check(namespace)?;
    db.execute("DELETE FROM temp.rhx_save_scratch WHERE namespace=?", &[Bind::Blob(namespace)])
}
fn is_empty(db: Db, namespace: &[u8]) -> Result<bool> {
    transaction(db)?;
    let mut query = db.prepare(
        "SELECT 1 FROM temp.rhx_save_scratch WHERE namespace=? LIMIT 1",
        &[Bind::Blob(namespace)],
    )?;
    Ok(!query.step()?)
}
fn stored_row(query: &Statement, max_value: usize) -> Result<(Vec<u8>, Vec<u8>)> {
    let key_size = query.integer(0)?;
    let value_size = query.integer(1)?;
    if key_size > pages::MAX_KEY_BYTES as u64 || value_size > max_value as u64 {
        return Err("save scratch record exceeds its existing row envelope".into());
    }
    let key = query.blob(2)?;
    let value = query.blob(3)?;
    if key.len() as u64 != key_size || value.len() as u64 != value_size {
        return Err("save scratch record size differs".into());
    }
    Ok((key, value))
}
const LOOKUP_SQL: &str = "SELECT length(key),length(value),key,value FROM temp.rhx_save_scratch WHERE namespace=? AND key=?";
fn get_raw(query: &ReusableStatement, db: Db, namespace: &[u8], key: &[u8], max_value: usize) -> Result<Option<Vec<u8>>> {
    transaction(db)?;
    key_check(key)?;
    query.run(&[Bind::Blob(namespace), Bind::Blob(key)], |query| {
        // A second step after SQLITE_DONE would restart an absent lookup.
        if !query.step()? { return Ok(None); }
        let value = stored_row(query, max_value)?.1;
        if query.step()? { return Err("save scratch exact lookup is not unique".into()); }
        Ok(Some(value))
    })
}
struct Rows {
    db: Db,
    query: Statement,
    max_value: usize,
    done: bool,
}
impl Rows {
    fn new(db: Db, sql: &str, bindings: &[Bind<'_>], max_value: usize) -> Result<Self> {
        transaction(db)?;
        Ok(Self { db, query: db.prepare(sql, bindings)?, max_value, done: false })
    }
    fn next_row(&mut self) -> Option<Result<(Vec<u8>, Vec<u8>)>> {
        if self.done { return None; }
        let row = (|| {
            transaction(self.db)?;
            if !self.query.step()? { return Ok(None); }
            stored_row(&self.query, self.max_value).map(Some)
        })();
        match row {
            Ok(Some(row)) => Some(Ok(row)),
            Ok(None) => { self.done = true; None },
            Err(error) => { self.done = true; Some(Err(error)) },
        }
    }
}

#[derive(Clone)]
pub(crate) struct SqlSet { db: Db, namespace: Vec<u8>, lookup: ReusableStatement }
pub(crate) type Facts = SqlSet;
pub(crate) struct SetCursor { rows: Rows }
impl Iterator for SetCursor {
    type Item = Result<(String, String)>;
    fn next(&mut self) -> Option<Self::Item> {
        let row = self.rows.next_row()?;
        let result = row.and_then(|(key, value)| {
            if !value.is_empty() { return Err("save fact has a nonempty payload".into()); }
            let pair = model::decode_key(&key)?;
            if pair.len() != 2 || model::encode_key(&pair)? != key {
                return Err("save fact key is not a canonical pair".into());
            }
            Ok((
                pair[0].as_str().ok_or("save fact field is not text")?.to_owned(),
                pair[1].as_str().ok_or("save fact gram is not text")?.to_owned(),
            ))
        });
        if result.is_err() { self.rows.done = true; }
        Some(result)
    }
}
impl std::iter::FusedIterator for SetCursor {}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(crate) enum FactDirection { Removed, Added }
impl FactDirection {
    pub fn transition<T>(self, present: T) -> (Option<T>, Option<T>) {
        match self {
            Self::Removed => (Some(present), None),
            Self::Added => (None, Some(present)),
        }
    }
}
pub(crate) struct DifferenceCursor { facts: SetCursor }
impl Iterator for DifferenceCursor {
    type Item = Result<((String, String), FactDirection)>;
    fn next(&mut self) -> Option<Self::Item> {
        let fact = self.facts.next()?;
        let result = fact.and_then(|pair| match self.facts.rows.query.integer(4)? {
            0 => Ok((pair, FactDirection::Removed)),
            1 => Ok((pair, FactDirection::Added)),
            _ => Err("invalid save fact change direction".into()),
        });
        if result.is_err() { self.facts.rows.done = true; }
        Some(result)
    }
}
impl std::iter::FusedIterator for DifferenceCursor {}
impl SqlSet {
    /// The caller assigns a fresh logical namespace; recreation explicitly
    /// replaces only that namespace's ephemeral rows, never any index data.
    pub fn create(db: Db, namespace: Vec<u8>) -> Result<Self> {
        let result = Self::open(db, namespace)?;
        clear_namespace(db, &result.namespace)?;
        Ok(result)
    }
    /// Rebind a namespace already admitted by this exact stage/transaction.
    /// An empty namespace is a valid empty set, not a persisted existence claim.
    pub fn open(db: Db, namespace: Vec<u8>) -> Result<Self> {
        open_namespace(db, &namespace)?;
        Ok(Self { db, namespace, lookup: ReusableStatement::new(db, LOOKUP_SQL) })
    }
    pub fn namespace(&self) -> &[u8] { &self.namespace }
    pub fn insert(&self, pair: (String, String)) -> Result<()> {
        self.insert_batch(&[pair])
    }
    /// One execution batch, not a bound on the number of facts in a namespace.
    /// Admission checks only the selected keys and writes them together; keys
    /// are canonicalized/deduplicated before any effect. At most 258 parameters
    /// are bound, including the shared namespace and empty-BLOB value.
    pub fn insert_batch(&self, pairs: &[(String, String)]) -> Result<()> {
        transaction(self.db)?;
        if pairs.len() > 256 { return Err("save fact execution batch exceeds 256 rows".into()); }
        if pairs.is_empty() { return Ok(()); }
        let mut keys = Vec::with_capacity(pairs.len());
        for (field, gram) in pairs {
            let key = model::encode_key(&[Value::String(field.clone()), Value::String(gram.clone())])?;
            key_check(&key)?;
            keys.push(key);
        }
        keys.sort_unstable();
        keys.dedup();
        let selected = (0..keys.len()).map(|n| format!("?{}", n + 2)).collect::<Vec<_>>().join(",");
        let mut bindings = Vec::with_capacity(keys.len() + 1);
        bindings.push(Bind::Blob(&self.namespace));
        bindings.extend(keys.iter().map(|key| Bind::Blob(key.as_slice())));
        let mut query = self.db.prepare(
            &format!("SELECT length(key),length(value),key,value FROM temp.rhx_save_scratch WHERE namespace=?1 AND key IN ({selected}) ORDER BY key"),
            &bindings,
        )?;
        let mut existing = 0usize;
        while query.step()? {
            // Length validation precedes allocation; blob() rejects TEXT/NULL
            // even when it has zero length. No typed collision is ignored.
            stored_row(&query, 0)?;
            existing += 1;
        }
        drop(query);
        let missing = keys.len().checked_sub(existing).ok_or("save fact batch lookup is not unique")?;
        if missing == 0 { return Ok(()); }
        let rows = (0..keys.len()).map(|n| format!("(?1,?{},?2)", n + 3)).collect::<Vec<_>>().join(",");
        let mut bindings = Vec::with_capacity(keys.len() + 2);
        bindings.push(Bind::Blob(&self.namespace));
        bindings.push(Bind::Blob(&[]));
        bindings.extend(keys.iter().map(|key| Bind::Blob(key.as_slice())));
        self.db.execute_exact(
            &format!("INSERT OR IGNORE INTO temp.rhx_save_scratch(namespace,key,value) VALUES {rows}"),
            &bindings, missing as u64,
        )
    }
    pub fn contains(&self, pair: &(String, String)) -> Result<bool> {
        let key = model::encode_key(&[Value::String(pair.0.clone()), Value::String(pair.1.clone())])?;
        Ok(get_raw(&self.lookup, self.db, &self.namespace, &key, 0)?.is_some())
    }
    pub fn is_empty(&self) -> Result<bool> { is_empty(self.db, &self.namespace) }
    pub fn cursor(&self) -> Result<SetCursor> {
        self.cursor_after(None)
    }
    /// Resume strictly after a previously consumed canonical fact pair.
    pub fn cursor_after(&self, after: Option<&(String, String)>) -> Result<SetCursor> {
        let rows = if let Some(pair) = after {
            let key = model::encode_key(&[Value::String(pair.0.clone()), Value::String(pair.1.clone())])?;
            key_check(&key)?;
            Rows::new(self.db,
                "SELECT length(key),length(value),key,value FROM temp.rhx_save_scratch WHERE namespace=? AND key>? ORDER BY key",
                &[Bind::Blob(&self.namespace), Bind::Blob(&key)], 0)?
        } else {
            Rows::new(self.db,
                "SELECT length(key),length(value),key,value FROM temp.rhx_save_scratch WHERE namespace=? ORDER BY key",
                &[Bind::Blob(&self.namespace)], 0)?
        };
        Ok(SetCursor { rows })
    }
    pub fn symmetric_difference(&self, other: &Self) -> Result<DifferenceCursor> {
        same_connection(self.db, other.db)?;
        let rows = Rows::new(self.db,
            "SELECT length(a.key),length(a.value),a.key,a.value,0 FROM temp.rhx_save_scratch AS a
             WHERE a.namespace=? AND NOT EXISTS(SELECT 1 FROM temp.rhx_save_scratch AS b WHERE b.namespace=? AND b.key=a.key)
             UNION ALL SELECT length(a.key),length(a.value),a.key,a.value,1 FROM temp.rhx_save_scratch AS a
             WHERE a.namespace=? AND NOT EXISTS(SELECT 1 FROM temp.rhx_save_scratch AS b WHERE b.namespace=? AND b.key=a.key)
             ORDER BY 3",
            &[Bind::Blob(&self.namespace), Bind::Blob(&other.namespace), Bind::Blob(&other.namespace), Bind::Blob(&self.namespace)], 0)?;
        Ok(DifferenceCursor { facts: SetCursor { rows } })
    }
    /// SQL performs the union in the existing spillable workspace. Both handles
    /// name producer-owned sets; source namespaces cannot be concurrently edited.
    pub fn union_into(&self, target: &Self) -> Result<()> {
        same_connection(self.db, target.db)?;
        // Reject a namespace accidentally reused for a differently typed plan.
        let mut bad = self.db.prepare(
            "SELECT 1 FROM temp.rhx_save_scratch WHERE namespace IN (?,?) AND (typeof(key)!='blob' OR typeof(value)!='blob' OR length(key)>? OR length(value)!=0) LIMIT 1",
            &[Bind::Blob(&self.namespace), Bind::Blob(&target.namespace), Bind::Int(pages::MAX_KEY_BYTES as u64)],
        )?;
        if bad.step()? { return Err("save fact union encountered a differently typed namespace".into()); }
        drop(bad);
        self.db.execute(
            "INSERT OR IGNORE INTO temp.rhx_save_scratch(namespace,key,value) SELECT ?,key,value FROM temp.rhx_save_scratch WHERE namespace=? ORDER BY key",
            &[Bind::Blob(&target.namespace), Bind::Blob(&self.namespace)],
        )
    }
    pub fn merge(&self, other: &Self) -> Result<()> { other.union_into(self) }
    pub fn same_keys(&self, other: &Self) -> Result<bool> {
        same_connection(self.db, other.db)?;
        let mut left = self.cursor()?;
        let mut right = other.cursor()?;
        loop {
            match (left.next().transpose()?, right.next().transpose()?) {
                (None, None) => return Ok(true),
                (Some(a), Some(b)) if a == b => (),
                _ => return Ok(false),
            }
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
enum MaybeValue { Missing, Present(Value) }
impl From<Option<Value>> for MaybeValue {
    fn from(value: Option<Value>) -> Self { match value { None => Self::Missing, Some(v) => Self::Present(v) } }
}
impl MaybeValue {
    fn into_option(self) -> Option<Value> { match self { Self::Missing => None, Self::Present(v) => Some(v) } }
}
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct StoredChange { expected: MaybeValue, new: MaybeValue }
fn value_check(value: &MaybeValue) -> Result<()> {
    if let MaybeValue::Present(value) = value {
        if serde_json::to_vec(value).map_err(|e| e.to_string())?.len() > pages::MAX_VALUE_BYTES {
            return Err("save change value exceeds the ordinary-page envelope".into());
        }
    }
    Ok(())
}
fn change_decode(raw: &[u8]) -> Result<StoredChange> {
    let change: StoredChange = serde_json::from_value(crate::strict_json::value(raw)?)
        .map_err(|e| e.to_string())?;
    value_check(&change.expected)?;
    value_check(&change.new)?;
    Ok(change)
}
#[derive(Clone)]
pub(crate) struct ChangeMap {
    db: Db,
    namespace: Vec<u8>,
    lookup: ReusableStatement,
    put: ReusableStatement,
}
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct ChangeRow {
    pub key: Vec<u8>,
    pub expected: Option<Value>,
    pub new: Option<Value>,
}
pub(crate) struct ChangeCursor { rows: Rows }
impl Iterator for ChangeCursor {
    type Item = Result<ChangeRow>;
    fn next(&mut self) -> Option<Self::Item> {
        let row = self.rows.next_row()?;
        let result = row.and_then(|(key, raw)| {
            let value = change_decode(&raw)?;
            Ok(ChangeRow { key, expected: value.expected.into_option(), new: value.new.into_option() })
        });
        if result.is_err() { self.rows.done = true; }
        Some(result)
    }
}
impl std::iter::FusedIterator for ChangeCursor {}
impl ChangeMap {
    pub fn create(db: Db, namespace: Vec<u8>) -> Result<Self> {
        let result = Self::open(db, namespace)?;
        clear_namespace(db, &result.namespace)?;
        Ok(result)
    }
    pub fn open(db: Db, namespace: Vec<u8>) -> Result<Self> {
        open_namespace(db, &namespace)?;
        Ok(Self {
            db, namespace, lookup: ReusableStatement::new(db, LOOKUP_SQL),
            put: ReusableStatement::new(db,
                "INSERT OR REPLACE INTO temp.rhx_save_scratch(namespace,key,value) VALUES(?,?,?)"),
        })
    }
    pub fn namespace(&self) -> &[u8] { &self.namespace }
    pub fn is_empty(&self) -> Result<bool> { is_empty(self.db, &self.namespace) }
    fn stored(&self, key: &[u8]) -> Result<Option<StoredChange>> {
        get_raw(&self.lookup, self.db, &self.namespace, key, MAX_STORED_CHANGE)?.map(|raw| change_decode(&raw)).transpose()
    }
    pub fn get(&self, key: &[u8]) -> Result<Option<ChangeRow>> {
        Ok(self.stored(key)?.map(|value| ChangeRow {
            key: key.to_vec(), expected: value.expected.into_option(), new: value.new.into_option(),
        }))
    }
    fn put(&self, key: &[u8], value: &StoredChange) -> Result<()> {
        transaction(self.db)?;
        key_check(key)?;
        value_check(&value.expected)?;
        value_check(&value.new)?;
        let raw = serde_json::to_vec(value).map_err(|e| e.to_string())?;
        if raw.len() > MAX_STORED_CHANGE { return Err("save change wrapper exceeds its row envelope".into()); }
        self.put.execute_exact(
            &[Bind::Blob(&self.namespace), Bind::Blob(key), Bind::Blob(&raw)], 1,
        )
    }
    /// Duplicate full deltas must have exactly equal preimages and successors.
    pub fn add_change(&self, key: Vec<u8>, expected: Option<Value>, new: Option<Value>) -> Result<()> {
        let value = StoredChange { expected: expected.into(), new: new.into() };
        if let Some(previous) = self.stored(&key)? {
            if previous != value { return Err("conflicting duplicate native index delta".into()); }
            return Ok(());
        }
        self.put(&key, &value)
    }
    /// Ordinary removals and additions may arrive separately. Equal repeated
    /// qualifications coalesce; different values on the same side collide.
    pub fn merge_side(&self, key: Vec<u8>, remove: bool, value: Value) -> Result<()> {
        let mut change = self.stored(&key)?.unwrap_or(StoredChange {
            expected: MaybeValue::Missing, new: MaybeValue::Missing,
        });
        let side = if remove { &mut change.expected } else { &mut change.new };
        if let MaybeValue::Present(previous) = side {
            if *previous != value { return Err("ordinary membership qualifications collide".into()); }
        }
        *side = MaybeValue::Present(value);
        self.put(&key, &change)
    }
    /// Includes no-op rows so qualification can inspect the complete plan. The
    /// engine may omit equal expected/new values when forming page edit batches.
    pub fn cursor(&self) -> Result<ChangeCursor> {
        self.cursor_after(None)
    }
    pub fn cursor_after(&self, after: Option<&[u8]>) -> Result<ChangeCursor> {
        let rows = if let Some(key) = after {
            key_check(key)?;
            Rows::new(self.db,
                "SELECT length(key),length(value),key,value FROM temp.rhx_save_scratch WHERE namespace=? AND key>? ORDER BY key",
                &[Bind::Blob(&self.namespace), Bind::Blob(key)], MAX_STORED_CHANGE)?
        } else {
            Rows::new(self.db,
                "SELECT length(key),length(value),key,value FROM temp.rhx_save_scratch WHERE namespace=? ORDER BY key",
                &[Bind::Blob(&self.namespace)], MAX_STORED_CHANGE)?
        };
        Ok(ChangeCursor { rows })
    }
}

/// Events assignment plans deliberately do not carry an invented preimage.
/// Their role stays unchanged until the ordered editor observes its actual
/// value in the same authenticated visit. Keep a distinct closed private shape
/// so an explicit ChangeMap cannot silently become an unconditional assignment.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct StoredAssignment { new: MaybeValue }
fn assignment_decode(raw: &[u8]) -> Result<StoredAssignment> {
    let assignment: StoredAssignment = serde_json::from_value(crate::strict_json::value(raw)?)
        .map_err(|e| e.to_string())?;
    value_check(&assignment.new)?;
    Ok(assignment)
}
fn assignment_matches(raw: &[u8], wanted: &StoredAssignment) -> Result<()> {
    if assignment_decode(raw)? != *wanted {
        return Err("conflicting duplicate native index delta".into());
    }
    Ok(())
}
pub(crate) struct AssignmentMap { db: Db, namespace: Vec<u8>, lookup: ReusableStatement, insert: ReusableStatement }
pub(crate) struct AssignmentRow { pub key: Vec<u8>, pub new: Option<Value> }
pub(crate) struct AssignmentCursor { rows: Rows }
impl Iterator for AssignmentCursor {
    type Item = Result<AssignmentRow>;
    fn next(&mut self) -> Option<Self::Item> {
        let row = self.rows.next_row()?;
        let result = row.and_then(|(key, raw)| {
            let value = assignment_decode(&raw)?;
            Ok(AssignmentRow { key, new: value.new.into_option() })
        });
        if result.is_err() { self.rows.done = true; }
        Some(result)
    }
}
impl std::iter::FusedIterator for AssignmentCursor {}
impl AssignmentMap {
    pub fn open(db: Db, namespace: Vec<u8>) -> Result<Self> {
        open_namespace(db, &namespace)?;
        Ok(Self {
            db, namespace, lookup: ReusableStatement::new(db, LOOKUP_SQL),
            insert: ReusableStatement::new(db, "INSERT INTO temp.rhx_save_scratch(namespace,key,value) VALUES(?,?,?)"),
        })
    }
    pub fn add_assignment(&self, key: Vec<u8>, new: Option<Value>) -> Result<()> {
        transaction(self.db)?;
        key_check(&key)?;
        let value = StoredAssignment { new: new.into() };
        value_check(&value.new)?;
        if let Some(raw) = get_raw(&self.lookup, self.db, &self.namespace, &key, MAX_STORED_CHANGE)? {
            return assignment_matches(&raw, &value);
        }
        let raw = serde_json::to_vec(&value).map_err(|e| e.to_string())?;
        if raw.len() > MAX_STORED_CHANGE { return Err("save assignment wrapper exceeds its row envelope".into()); }
        self.insert.execute_exact(
            &[Bind::Blob(&self.namespace), Bind::Blob(&key), Bind::Blob(&raw)], 1,
        )
    }
    pub fn cursor(&self) -> Result<AssignmentCursor> {
        Ok(AssignmentCursor { rows: Rows::new(self.db,
            "SELECT length(key),length(value),key,value FROM temp.rhx_save_scratch WHERE namespace=? ORDER BY key",
            &[Bind::Blob(&self.namespace)], MAX_STORED_CHANGE)? })
    }
}

#[cfg(test)]
mod assignment_tests {
    use super::*;

    #[test]
    fn assignment_rows_preserve_null_and_duplicate_contract() {
        let values = [None, Some(Value::Null), Some(Value::Bool(false)), Some(Value::Bool(true))];
        for value in &values {
            let wanted = StoredAssignment { new: value.clone().into() };
            let raw = serde_json::to_vec(&wanted).unwrap();
            assert_eq!(assignment_decode(&raw).unwrap().new.into_option(), *value);
            assert!(assignment_matches(&raw, &wanted).is_ok());
            for other in &values {
                let candidate = StoredAssignment { new: other.clone().into() };
                assert_eq!(assignment_matches(&raw, &candidate).is_ok(), value == other);
            }
        }
        for raw in [
            br#"{"new":"Missing","expected":"Missing"}"#.as_slice(),
            br#"{"new":"Missing","new":{"Present":null}}"#,
            br#"{"new":null}"#, br#"{"new":{"Other":true}}"#, b"[]", b"{}",
        ] {
            assert!(assignment_decode(raw).is_err(), "reject differently typed or malformed assignment");
        }
        let oversized = StoredAssignment { new: MaybeValue::Present(Value::String("x".repeat(pages::MAX_VALUE_BYTES))) };
        assert!(assignment_decode(&serde_json::to_vec(&oversized).unwrap()).is_err());
    }
}

/// Small guards for a caller-owned staged transaction and already-created table.
/// The reserved guard namespaces must be unused; only their own rows are removed.
pub(crate) fn guard(db: Db) -> Result<()> {
    transaction(db)?;
    let names = [b"\xffsave-guard:left".to_vec(), b"\xffsave-guard:right".to_vec(), b"\xffsave-guard:union".to_vec(), b"\xffsave-guard:changes".to_vec()];
    for name in &names {
        open_namespace(db, name)?;
        if !is_empty(db, name)? { return Err("save guard namespace is already occupied".into()); }
    }
    let outcome: Result<()> = (|| {
        let left = SqlSet::create(db, names[0].clone())?;
        let right = SqlSet::create(db, names[1].clone())?;
        let union = SqlSet::create(db, names[2].clone())?;
        let a = ("content".to_owned(), "a".to_owned());
        let b = ("content".to_owned(), "b\0".to_owned());
        let c = ("title".to_owned(), "c".to_owned());
        left.insert(a.clone())?; left.insert(b.clone())?; left.insert(a.clone())?;
        right.insert(b.clone())?; right.insert(c.clone())?;
        if left.is_empty()? || !left.contains(&a)? || left.contains(&c)?
            || !left.same_keys(&SqlSet::open(db, names[0].clone())?)? {
            return Err("save set admission/rebind differs".into());
        }
        let expected = vec![a.clone(), b.clone()];
        if left.cursor()?.collect::<Result<Vec<_>>>()? != expected {
            return Err("save set ordered cursor differs".into());
        }
        if left.cursor_after(Some(&a))?.collect::<Result<Vec<_>>>()? != vec![b.clone()] {
            return Err("save set resume cursor differs".into());
        }
        let difference = left.symmetric_difference(&right)?.collect::<Result<Vec<_>>>()?;
        if difference != [(a.clone(), FactDirection::Removed), (c.clone(), FactDirection::Added)] {
            return Err("save set difference order or direction differs".into());
        }
        let reverse = right.symmetric_difference(&left)?.collect::<Result<Vec<_>>>()?;
        if reverse != [(a.clone(), FactDirection::Added), (c.clone(), FactDirection::Removed)] {
            return Err("save set reverse difference order or direction differs".into());
        }
        left.union_into(&union)?; union.merge(&right)?;
        if union.cursor()?.collect::<Result<Vec<_>>>()?.len()!=3 || left.same_keys(&union)? {
            return Err("save set union differs".into());
        }
        let changes = ChangeMap::create(db, names[3].clone())?;
        changes.add_change(vec![1], None, Some(Value::Null))?;
        changes.add_change(vec![1], None, Some(Value::Null))?;
        if changes.add_change(vec![1], Some(Value::Null), None).is_ok() {
            return Err("save change accepted conflicting duplicate".into());
        }
        changes.merge_side(vec![2], true, serde_json::json!({"revision":1}))?;
        changes.merge_side(vec![2], false, serde_json::json!({"revision":2}))?;
        if changes.merge_side(vec![2], true, serde_json::json!({"revision":3})).is_ok() {
            return Err("save change accepted conflicting ordinary side".into());
        }
        let rows = ChangeMap::open(db,names[3].clone())?.cursor()?.collect::<Result<Vec<_>>>()?;
        if rows.len()!=2 || rows[0].expected.is_some() || rows[0].new!=Some(Value::Null)
            || rows[1].expected!=Some(serde_json::json!({"revision":1}))
            || rows[1].new!=Some(serde_json::json!({"revision":2})) {
            return Err("save change missing/null or side preservation differs".into());
        }
        if changes.cursor_after(Some(&[1]))?.collect::<Result<Vec<_>>>()? != rows[1..] {
            return Err("save change resume cursor differs".into());
        }
        SqlSet::create(db,names[1].clone())?;
        if !right.is_empty()? || left.is_empty()? || changes.is_empty()? {
            return Err("save namespace clear escaped its namespace".into());
        }
        let batch = (0..256).map(|n| ("content".to_owned(), format!("batch-{n:03}"))).collect::<Vec<_>>();
        right.insert_batch(&batch)?;
        right.insert_batch(&batch)?;
        right.insert_batch(&[batch[0].clone(), batch[0].clone()])?;
        let batch_count = right.cursor()?.try_fold(0usize, |count, pair| pair.map(|_| count + 1))?;
        if batch_count != 256 {
            return Err("save fact batch insertion/dedup differs".into());
        }
        let oversized = vec![("content".to_owned(), "unwritten".to_owned()); 257];
        if right.insert_batch(&oversized).is_ok() || right.contains(&oversized[0])? {
            return Err("save fact oversized execution batch wrote rows".into());
        }
        let poisoned = ("content".to_owned(), "poisoned".to_owned());
        let poison_key = model::encode_key(&[Value::String(poisoned.0.clone()), Value::String(poisoned.1.clone())])?;
        db.execute_exact(
            "INSERT INTO temp.rhx_save_scratch(namespace,key,value) VALUES(?,?,?)",
            &[Bind::Blob(right.namespace()), Bind::Blob(&poison_key), Bind::Text("")], 1,
        )?;
        let fresh = ("content".to_owned(), "fresh".to_owned());
        if right.insert_batch(&[fresh.clone(), poisoned]).is_ok() || right.contains(&fresh)? {
            return Err("save fact batch ignored a typed collision or partially wrote rows".into());
        }
        if left.symmetric_difference(&right)?.collect::<Result<Vec<_>>>().is_ok() {
            return Err("save set difference accepted a malformed added fact".into());
        }
        Ok(())
    })();
    let mut cleanup = Ok(());
    for name in &names {
        if let Err(error) = clear_namespace(db, name) { cleanup = Err(error); }
    }
    match (outcome, cleanup) {
        (Ok(()), result) => result,
        (Err(error), Ok(())) => Err(error),
        (Err(error), Err(cleanup)) => Err(format!("{error}; save guard cleanup: {cleanup}")),
    }
}
