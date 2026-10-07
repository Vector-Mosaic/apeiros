//! Source materialization and exact fact/lifetime joins for retained construction.
//!
//! These cursors consume an authenticated, frozen source catalog. They do not
//! infer selection from source origin, execute ordinary online updates, publish
//! a manifest, or own their caller's transaction. Every output, installed mapping
//! and cursor advancement must commit together in the enclosing bounded unit.
use super::super::{Binding, SourceBlock};
use crate::bulk_assembly::{self, BulkIo, Result};
use crate::bulk_history::{self, Candidate, SourceInterval};
use crate::model;
use crate::native_blocks::{BlockIo, FieldManifest};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::BTreeMap;

const FIELDS: [&str; 4] = ["id", "title", "content", "relationships"];
const OPEN_END: u64 = u64::MAX;
const TEMPORAL: &[u8] = b"temporal-candidates/";
const RETAINED: &[u8] = b"retained-candidates/";

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct SourceIdentity {
    pub source_id: u64,
    /// Exact [project, Mission, projection variant, kind, identity].
    pub owner: Vec<Value>,
    pub revision: Value,
    pub current: bool,
}

#[derive(Clone, Debug)]
pub(super) struct SourceInput {
    pub identity: SourceIdentity,
    /// Shared metadata-only source_group_headers input. Any Capture reference
    /// has a native validation receipt bound to its source-proved raw bytes.
    pub header: Value,
    /// Exactly the four completed field manifests, never placeholder text.
    pub fields: BTreeMap<String, String>,
}

/// SQL adapters read the fixed read-only rebuild_source attachment and write
/// only narrow construction mappings in the destination transaction. Absence
/// from the frozen source catalog is final EOF, unlike a replenishable run.
pub(super) trait SourceIo: BulkIo + BlockIo {
    fn next_source(&mut self, after: Option<u64>) -> Result<Option<SourceInput>>;
    fn source(&mut self, source_id: u64) -> Result<SourceInput>;
    /// Hot fact/lifetime joins do not clone or decode ordinary source metadata.
    fn source_identity(&mut self, source_id: u64) -> Result<SourceIdentity>;
    /// Also records the sole occurrence -> source reference, in the same unit.
    fn record_source(&mut self, source_id: u64, digest: &str) -> Result<()>;
    fn next_revision(&mut self, source: &SourceIdentity) -> Result<Option<u64>>;
    fn next_lifetime(
        &mut self,
        source_id: u64,
        after_born: Option<u64>,
    ) -> Result<Option<SourceInterval>>;
    fn record_lifetime(&mut self, interval: &SourceInterval) -> Result<()>;
    /// More than one open interval for one source is an integrity error.
    fn has_open_lifetime(&mut self, source_id: u64) -> Result<bool>;
}

fn check_identity(source: &SourceIdentity) -> Result<()> {
    if source.source_id == 0
        || source.owner.len() != 5
        || source
            .owner
            .iter()
            .any(|p| p.as_str().is_none_or(str::is_empty))
    {
        return Err("rebuild source identity shape differs".into());
    }
    model::encode_key(&[source.revision.clone()])?;
    if !source.revision.is_number() {
        return Err("rebuild source revision is not a natural integer".into());
    }
    Ok(())
}

fn identity_key(source: &SourceIdentity) -> Result<Vec<u8>> {
    let mut identity = source.owner.clone();
    identity.push(source.revision.clone());
    model::encode_key(&identity)
}

fn role_prefix(role: &str) -> Vec<u8> {
    format!("role/{role}/").into_bytes()
}

fn emit_entry<I: BulkIo + ?Sized>(
    io: &mut I,
    role: &str,
    key: Vec<u8>,
    value: Value,
) -> Result<()> {
    let entry = (key.clone(), bulk_assembly::encode(&value)?);
    io.emit_stream(&role_prefix(role), &key, &bulk_assembly::encode(&entry)?)
}

fn lexical_term(owner: &[Value], field: &str, gram: &str) -> Vec<Value> {
    let mut term = vec![json!("lexical")];
    term.extend_from_slice(&owner[..4]);
    term.push(json!(field));
    term.push(json!(gram));
    term
}

fn emit_candidate<I: BulkIo + ?Sized>(io: &mut I, prefix: &[u8], row: &Candidate) -> Result<()> {
    io.emit_stream(
        prefix,
        &bulk_history::candidate_key(row)?,
        &bulk_assembly::encode(row)?,
    )
}

fn validate_interval(source: &SourceIdentity, row: &SourceInterval, horizon: u64) -> Result<()> {
    if row.source_id != source.source_id
        || row.owner != source.owner
        || row.revision != source.revision
        || row.born > horizon
        || row.end <= row.born
        || (row.end != OPEN_END && row.end > horizon)
    {
        return Err("rebuild lifetime differs from source identity or frozen horizon".into());
    }
    Ok(())
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct SourcePending {
    identity: SourceIdentity,
    digest: String,
    phase: u8,
    ordinary_offset: usize,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct SourceCursor {
    after: Option<u64>,
    pending: Option<SourcePending>,
    sources: u64,
    entries: u64,
    complete: bool,
}

impl SourceCursor {
    pub fn new() -> Self {
        Self::default()
    }
    pub fn completion(&self) -> Option<u64> {
        self.complete.then_some(self.sources)
    }
    pub fn progress(&self) -> Value {
        json!({"phase":"sources","complete":self.complete,"sources":self.sources,
            "entries":self.entries,"source_after":self.after,
            "ordinary_offset":self.pending.as_ref().map(|p|p.ordinary_offset)})
    }
}

/// One metadata source construction or one final ordinary row per step. Source
/// bodies contain only fixed selectors, references and posting metadata; field
/// text and Capture descriptors remain separately bounded immutable blocks.
pub(super) fn step_source<I: SourceIo + ?Sized>(
    io: &mut I,
    cursor: &mut SourceCursor,
) -> Result<bool> {
    if cursor.complete {
        return Ok(true);
    }
    if io.canceled() {
        return Ok(false);
    }
    if cursor.pending.is_none() {
        let Some(input) = io.next_source(cursor.after)? else {
            for role in ["occurrences", "heads", "ordinary"] {
                io.finish_stream(&role_prefix(role))?;
            }
            cursor.complete = true;
            return Ok(true);
        };
        check_identity(&input.identity)?;
        if cursor
            .after
            .is_some_and(|last| input.identity.source_id <= last)
        {
            return Err("rebuild source cursor replayed a prior identity".into());
        }
        if input.fields.len() != FIELDS.len()
            || FIELDS.iter().any(|f| !input.fields.contains_key(*f))
        {
            return Err("rebuild source does not bind exactly four completed fields".into());
        }
        for digest in input.fields.values() {
            let raw = io.read_block(digest)?;
            if model::digest(&raw) != *digest {
                return Err("rebuild field digest differs".into());
            }
            let field: FieldManifest = bulk_assembly::decode(&raw)?;
            field.check()?;
        }
        let mut matches = model::source_group_headers(&input.header)?
            .into_iter()
            .filter(|row| {
                row.owner == input.identity.owner && row.revision == input.identity.revision
            });
        let header = matches
            .next()
            .ok_or("rebuild source header has no matching projection")?;
        if matches.next().is_some() {
            return Err("rebuild source header repeats its projection".into());
        }
        let source = SourceBlock {
            r#type: "source-v2".into(),
            metadata: header.source,
            fields: input.fields,
            ordinary_retained: header.ordinary_retained,
            ordinary_current: header.ordinary_current,
        };
        let raw = bulk_assembly::encode(&source)?;
        let digest = io.write_block(&raw)?;
        if digest != model::digest(&raw) {
            return Err("rebuild source storage returned another digest".into());
        }
        io.record_source(input.identity.source_id, &digest)?;
        cursor.pending = Some(SourcePending {
            identity: input.identity,
            digest,
            phase: 0,
            ordinary_offset: 0,
        });
        return Ok(false);
    }
    let pending = cursor
        .pending
        .as_mut()
        .ok_or("rebuild source pending state absent")?;
    match pending.phase {
        0 => {
            let binding = Binding {
                source: pending.digest.clone(),
                current: pending.identity.current,
                retained: true,
            };
            emit_entry(
                io,
                "occurrences",
                identity_key(&pending.identity)?,
                serde_json::to_value(binding).map_err(|e| e.to_string())?,
            )?;
            cursor.entries += 1;
            pending.phase = 1;
        }
        1 => {
            if pending.identity.current {
                emit_entry(
                    io,
                    "heads",
                    model::encode_key(&pending.identity.owner)?,
                    json!({"revision":pending.identity.revision}),
                )?;
                cursor.entries += 1;
            }
            pending.phase = 2;
        }
        2 | 3 => {
            let raw = io.read_block(&pending.digest)?;
            if model::digest(&raw) != pending.digest {
                return Err("rebuild source digest differs on resume".into());
            }
            let source = SourceBlock::from_bytes(&raw)?;
            let rows = if pending.phase == 2 {
                &source.ordinary_retained
            } else {
                &source.ordinary_current
            };
            if (pending.phase == 3 && !pending.identity.current)
                || pending.ordinary_offset == rows.len()
            {
                pending.phase += 1;
                pending.ordinary_offset = 0;
            } else {
                let (directory, posting, value) = rows
                    .get(pending.ordinary_offset)
                    .ok_or("rebuild ordinary continuation is beyond its source")?;
                let mut key = directory.clone();
                key.extend_from_slice(posting);
                emit_entry(io, "ordinary", model::encode_key(&key)?, value.clone())?;
                cursor.entries += 1;
                pending.ordinary_offset += 1;
            }
        }
        4 => {
            cursor.after = Some(pending.identity.source_id);
            cursor.sources += 1;
            cursor.pending = None;
        }
        _ => return Err("rebuild source cursor phase is invalid".into()),
    }
    Ok(false)
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct FactPending {
    key: Vec<u8>,
    source: SourceIdentity,
    field: String,
    gram: String,
    next_revision: Option<u64>,
    phase: u8,
    after_born: Option<u64>,
    previous_end: Option<u64>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct FactCursor {
    input_prefix: Vec<u8>,
    horizon: u64,
    last_key: Option<Vec<u8>>,
    pending: Option<FactPending>,
    facts: u64,
    joined_lifetimes: u64,
    complete: bool,
}

impl FactCursor {
    pub fn new(input_prefix: Vec<u8>, horizon: u64) -> Result<Self> {
        if input_prefix.is_empty() || horizon > i64::MAX as u64 {
            return Err("rebuild fact input binding differs".into());
        }
        Ok(Self {
            input_prefix,
            horizon,
            last_key: None,
            pending: None,
            facts: 0,
            joined_lifetimes: 0,
            complete: false,
        })
    }
    pub fn progress(&self) -> Value {
        json!({"phase":"field_fact_join","complete":self.complete,"facts":self.facts,
            "joined_lifetimes":self.joined_lifetimes,"input_stream":self.input_prefix})
    }
    pub fn completion(&self) -> Option<u64> {
        self.complete.then_some(self.facts)
    }
}

/// Fact rows are unique (source, field, gram) memberships, not position rows.
/// Current and retained-revision facts are distinct from actual cut selections.
/// The latter are joined one interval at a time, preserving gaps and reentry.
pub(super) fn step_fact<I: SourceIo + ?Sized>(io: &mut I, cursor: &mut FactCursor) -> Result<bool> {
    if cursor.complete {
        return Ok(true);
    }
    if io.canceled() {
        return Ok(false);
    }
    if cursor.pending.is_none() {
        let Some((key, value)) = io.next_work(&cursor.input_prefix, None)? else {
            if !io.stream_finished(&cursor.input_prefix)? {
                io.request_input(&cursor.input_prefix);
                return Ok(false);
            }
            for prefix in [role_prefix("current"), RETAINED.to_vec(), TEMPORAL.to_vec()] {
                io.finish_stream(&prefix)?;
            }
            cursor.complete = true;
            return Ok(true);
        };
        if !value.is_empty() || cursor.last_key.as_ref().is_some_and(|last| key <= *last) {
            return Err("rebuild fact input is nonempty, replayed or unordered".into());
        }
        let suffix = key
            .strip_prefix(cursor.input_prefix.as_slice())
            .ok_or("rebuild fact namespace differs")?;
        if suffix.len() < 13 {
            return Err("rebuild fact key is truncated".into());
        }
        let source_id = u64::from_be_bytes(
            suffix[..8]
                .try_into()
                .map_err(|_| "rebuild source ID width differs")?,
        );
        let field = u32::from_be_bytes(
            suffix[8..12]
                .try_into()
                .map_err(|_| "rebuild field ID width differs")?,
        ) as usize;
        let field = FIELDS
            .get(field)
            .ok_or("rebuild fact field is unknown")?
            .to_string();
        let decoded = model::decode_key(&suffix[12..])?;
        let gram = decoded
            .first()
            .and_then(Value::as_str)
            .filter(|_| decoded.len() == 1)
            .ok_or("rebuild fact gram key differs")?
            .to_owned();
        if !(1..=3).contains(&gram.chars().count()) || model::encode_key(&decoded)? != suffix[12..]
        {
            return Err("rebuild fact gram is noncanonical".into());
        }
        let source = io.source_identity(source_id)?;
        check_identity(&source)?;
        if source.source_id != source_id {
            return Err("rebuild fact resolved another source".into());
        }
        // Retained source catalog revisions are signed SQLite integers. This is
        // the actual catalog representation, not a new public revision codec.
        let revision = source
            .revision
            .as_u64()
            .filter(|n| *n <= i64::MAX as u64)
            .ok_or("retained source revision differs from catalog integer domain")?;
        let next_revision = io.next_revision(&source)?;
        if next_revision.is_some_and(|next| next <= revision || next > i64::MAX as u64) {
            return Err("retained successor revision is not strictly later".into());
        }
        cursor.pending = Some(FactPending {
            key,
            source,
            field,
            gram,
            next_revision,
            phase: 0,
            after_born: None,
            previous_end: None,
        });
        return Ok(false);
    }
    let pending = cursor
        .pending
        .as_mut()
        .ok_or("rebuild fact pending state absent")?;
    match pending.phase {
        0 => {
            if pending.source.current {
                let mut parts = pending.source.owner[..4].to_vec();
                parts.extend([
                    json!(pending.field),
                    json!(pending.gram),
                    pending.source.owner[4].clone(),
                ]);
                emit_entry(io, "current", model::encode_key(&parts)?, json!(true))?;
            }
            pending.phase = 1;
        }
        1 => {
            emit_candidate(
                io,
                RETAINED,
                &Candidate {
                    term: lexical_term(&pending.source.owner, &pending.field, &pending.gram),
                    owner: pending.source.owner[4]
                        .as_str()
                        .ok_or("source owner is not text")?
                        .into(),
                    value: None,
                    born: pending
                        .source
                        .revision
                        .as_u64()
                        .ok_or("retained revision is not catalog integer")?,
                    end: pending.next_revision.unwrap_or(OPEN_END),
                },
            )?;
            pending.phase = 2;
        }
        2 => {
            if let Some(interval) =
                io.next_lifetime(pending.source.source_id, pending.after_born)?
            {
                validate_interval(&pending.source, &interval, cursor.horizon)?;
                if pending.after_born.is_some_and(|last| interval.born <= last)
                    || pending.previous_end.is_some_and(|end| interval.born < end)
                {
                    return Err("rebuild source lifetimes overlap or replay".into());
                }
                emit_candidate(
                    io,
                    TEMPORAL,
                    &Candidate {
                        term: lexical_term(&pending.source.owner, &pending.field, &pending.gram),
                        owner: pending.source.owner[4]
                            .as_str()
                            .ok_or("source owner is not text")?
                            .into(),
                        value: None,
                        born: interval.born,
                        end: interval.end,
                    },
                )?;
                pending.after_born = Some(interval.born);
                pending.previous_end = Some(interval.end);
                cursor.joined_lifetimes += 1;
            } else {
                pending.phase = 3;
            }
        }
        3 => {
            io.remove_work(&pending.key)?;
            cursor.last_key = Some(pending.key.clone());
            cursor.facts += 1;
            cursor.pending = None;
        }
        _ => return Err("rebuild fact phase is invalid".into()),
    }
    Ok(false)
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct LifetimeCursor {
    input_prefix: Vec<u8>,
    horizon: u64,
    last_key: Option<Vec<u8>>,
    previous: Option<SourceInterval>,
    intervals: u64,
    complete: bool,
}
impl LifetimeCursor {
    pub fn new(input_prefix: Vec<u8>, horizon: u64) -> Result<Self> {
        if input_prefix.is_empty() || horizon > i64::MAX as u64 {
            return Err("rebuild lifetime binding differs".into());
        }
        Ok(Self {
            input_prefix,
            horizon,
            last_key: None,
            previous: None,
            intervals: 0,
            complete: false,
        })
    }
    pub fn progress(&self) -> Value {
        json!({"phase":"source_lifetimes","complete":self.complete,"intervals":self.intervals,"input_stream":self.input_prefix})
    }
    pub fn completion(&self) -> Option<u64> {
        self.complete.then_some(self.intervals)
    }
}
pub(super) fn step_lifetime<I: SourceIo + ?Sized>(
    io: &mut I,
    cursor: &mut LifetimeCursor,
) -> Result<bool> {
    if cursor.complete {
        return Ok(true);
    }
    if io.canceled() {
        return Ok(false);
    }
    let Some((key, value)) = io.next_work(&cursor.input_prefix, None)? else {
        if !io.stream_finished(&cursor.input_prefix)? {
            io.request_input(&cursor.input_prefix);
            return Ok(false);
        }
        io.finish_stream(TEMPORAL)?;
        cursor.complete = true;
        return Ok(true);
    };
    let interval: SourceInterval = bulk_assembly::decode(&value)?;
    let mut expected = cursor.input_prefix.clone();
    expected.extend(bulk_history::source_interval_key(&interval));
    if key != expected || cursor.last_key.as_ref().is_some_and(|last| key <= *last) {
        return Err("rebuild lifetime key differs or replays".into());
    }
    let source = io.source_identity(interval.source_id)?;
    check_identity(&source)?;
    validate_interval(&source, &interval, cursor.horizon)?;
    if cursor
        .previous
        .as_ref()
        .is_some_and(|last| last.source_id == interval.source_id && last.end > interval.born)
    {
        return Err("rebuild source intervals overlap".into());
    }
    io.record_lifetime(&interval)?;
    let mut term = vec![json!("head")];
    term.extend_from_slice(&interval.owner[..4]);
    let mut target = interval.owner.clone();
    target.push(interval.revision.clone());
    emit_candidate(
        io,
        TEMPORAL,
        &Candidate {
            term,
            owner: interval.owner[4]
                .as_str()
                .ok_or("source owner is not text")?
                .into(),
            value: Some(target),
            born: interval.born,
            end: interval.end,
        },
    )?;
    io.remove_work(&key)?;
    cursor.last_key = Some(key);
    cursor.previous = Some(interval);
    cursor.intervals += 1;
    Ok(false)
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct EndpointCursor {
    after: Option<u64>,
    sources: u64,
    current: u64,
    complete: bool,
}
impl EndpointCursor {
    pub fn new() -> Self {
        Self::default()
    }
    pub fn progress(&self) -> Value {
        json!({"phase":"selection_endpoint","complete":self.complete,"sources":self.sources,"current":self.current})
    }
    pub fn completion(&self) -> Option<u64> {
        self.complete.then_some(self.sources)
    }
}
/// This is an exact-cut consistency check, not a repair. Missing selection
/// events or unexpected endpoints fail; source origin never fills the gap.
pub(super) fn step_endpoint<I: SourceIo + ?Sized>(
    io: &mut I,
    cursor: &mut EndpointCursor,
) -> Result<bool> {
    if cursor.complete {
        return Ok(true);
    }
    if io.canceled() {
        return Ok(false);
    }
    let Some(input) = io.next_source(cursor.after)? else {
        cursor.complete = true;
        return Ok(true);
    };
    check_identity(&input.identity)?;
    if cursor
        .after
        .is_some_and(|last| input.identity.source_id <= last)
    {
        return Err("rebuild endpoint source replay".into());
    }
    if io.has_open_lifetime(input.identity.source_id)? != input.identity.current {
        return Err(
            "rebuild actual selection endpoint differs from authenticated current-at-cut".into(),
        );
    }
    cursor.after = Some(input.identity.source_id);
    cursor.sources += 1;
    cursor.current += u64::from(input.identity.current);
    Ok(false)
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct RetainedPending {
    key: Vec<u8>,
    row: Candidate,
    phase: u8,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct RetainedEventsCursor {
    input_prefix: Vec<u8>,
    last_key: Option<Vec<u8>>,
    previous: Option<Candidate>,
    pending: Option<RetainedPending>,
    intervals: u64,
    events: u64,
    complete: bool,
}
impl RetainedEventsCursor {
    pub fn new(input_prefix: Vec<u8>) -> Result<Self> {
        if input_prefix.is_empty() {
            return Err("retained events input namespace is empty".into());
        }
        Ok(Self {
            input_prefix,
            last_key: None,
            previous: None,
            pending: None,
            intervals: 0,
            events: 0,
            complete: false,
        })
    }
    pub fn progress(&self) -> Value {
        json!({"phase":"retained_revision_events","complete":self.complete,
        "intervals":self.intervals,"events":self.events,"input_stream":self.input_prefix})
    }
    pub fn completion(&self) -> Option<u64> {
        self.complete.then_some(self.intervals)
    }
}

/// The input is a SEPARATE union of retained revision-domain candidates. Its
/// boundaries are catalog revision integers, never actual selection commit
/// cuts. The frozen source catalog admits signed SQLite integers; the general
/// model key codec retains its arbitrary-natural representation unchanged.
pub(super) fn step_retained_events<I: BulkIo + ?Sized>(
    io: &mut I,
    cursor: &mut RetainedEventsCursor,
) -> Result<bool> {
    if cursor.complete {
        return Ok(true);
    }
    if io.canceled() {
        return Ok(false);
    }
    if cursor.pending.is_none() {
        let Some((key, value)) = io.next_work(&cursor.input_prefix, None)? else {
            if !io.stream_finished(&cursor.input_prefix)? {
                io.request_input(&cursor.input_prefix);
                return Ok(false);
            }
            io.finish_stream(&role_prefix("events"))?;
            cursor.complete = true;
            return Ok(true);
        };
        let row: Candidate = bulk_assembly::decode(&value)?;
        let mut expected = cursor.input_prefix.clone();
        expected.extend(bulk_history::candidate_key(&row)?);
        if key != expected
            || cursor.last_key.as_ref().is_some_and(|last| key <= *last)
            || row.term.len() != 7
            || row.term[0] != json!("lexical")
            || row.value.is_some()
            || row.owner.is_empty()
            || row.term[1..6]
                .iter()
                .any(|part| part.as_str().is_none_or(str::is_empty))
            || row.born > i64::MAX as u64
            || row.end <= row.born
            || (row.end != OPEN_END && row.end > i64::MAX as u64)
        {
            return Err("retained revision interval shape or ordering differs".into());
        }
        let gram = row.term[6].as_str().ok_or("retained gram is not text")?;
        if !(1..=3).contains(&gram.chars().count())
            || !FIELDS.contains(&row.term[5].as_str().ok_or("retained field is not text")?)
        {
            return Err("retained revision lexical field or gram differs".into());
        }
        if cursor.previous.as_ref().is_some_and(|prior| {
            prior.term == row.term && prior.owner == row.owner && prior.end >= row.born
        }) {
            return Err(
                "retained revision intervals are overlapping or not maximally combined".into(),
            );
        }
        cursor.pending = Some(RetainedPending { key, row, phase: 0 });
        return Ok(false);
    }
    let pending = cursor
        .pending
        .as_mut()
        .ok_or("retained event pending state absent")?;
    match pending.phase {
        0 | 1 => {
            if pending.phase == 0 || pending.row.end != OPEN_END {
                let boundary = if pending.phase == 0 {
                    pending.row.born
                } else {
                    pending.row.end
                };
                let mut parts = pending.row.term[1..].to_vec();
                parts.push(json!(pending.row.owner));
                parts.push(json!(boundary));
                emit_entry(
                    io,
                    "events",
                    model::encode_key(&parts)?,
                    json!(pending.phase == 0),
                )?;
                cursor.events += 1;
            }
            pending.phase += 1;
        }
        2 => {
            io.remove_work(&pending.key)?;
            cursor.last_key = Some(pending.key.clone());
            cursor.previous = Some(pending.row.clone());
            cursor.intervals += 1;
            cursor.pending = None;
        }
        _ => return Err("retained event cursor phase differs".into()),
    }
    Ok(false)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::bulk_assembly::WorkRow;
    use crate::pages::PageIo;
    use std::collections::BTreeSet;

    #[derive(Default)]
    struct Memory {
        work: BTreeMap<Vec<u8>, Vec<u8>>,
        blocks: BTreeMap<String, Vec<u8>>,
        inputs: BTreeMap<u64, SourceInput>,
        installed: BTreeMap<u64, String>,
        lifetimes: BTreeMap<(u64, u64), SourceInterval>,
        outputs: Vec<(Vec<u8>, Vec<u8>, Vec<u8>)>,
        closed: BTreeSet<Vec<u8>>,
        requested: Option<Vec<u8>>,
        canceled: bool,
    }
    impl PageIo for Memory {
        fn get(&mut self, _: u64) -> Result<Vec<u8>> {
            Err("unused page read".into())
        }
        fn allocate(&mut self) -> Result<u64> {
            Err("unused page allocation".into())
        }
        fn put(&mut self, _: u64, _: Vec<u8>) -> Result<()> {
            Err("unused page write".into())
        }
        fn retire(&mut self, _: u64) -> Result<()> {
            Err("unused page retirement".into())
        }
    }
    impl BulkIo for Memory {
        fn get_work(&mut self, key: &[u8]) -> Result<Option<Vec<u8>>> {
            Ok(self.work.get(key).cloned())
        }
        fn put_work(&mut self, key: &[u8], value: &[u8]) -> Result<()> {
            self.work.insert(key.to_vec(), value.to_vec());
            Ok(())
        }
        fn remove_work(&mut self, key: &[u8]) -> Result<()> {
            self.work.remove(key).ok_or("test work absent")?;
            Ok(())
        }
        fn next_work(&mut self, prefix: &[u8], after: Option<&[u8]>) -> Result<Option<WorkRow>> {
            Ok(self
                .work
                .iter()
                .find(|(k, _)| k.starts_with(prefix) && after.is_none_or(|a| k.as_slice() > a))
                .map(|(k, v)| (k.clone(), v.clone())))
        }
        fn prev_work(&mut self, prefix: &[u8], before: Option<&[u8]>) -> Result<Option<WorkRow>> {
            Ok(self
                .work
                .iter()
                .rev()
                .find(|(k, _)| k.starts_with(prefix) && before.is_none_or(|a| k.as_slice() < a))
                .map(|(k, v)| (k.clone(), v.clone())))
        }
        fn stream_finished(&mut self, prefix: &[u8]) -> Result<bool> {
            Ok(self.closed.contains(prefix))
        }
        fn emit_stream(&mut self, prefix: &[u8], key: &[u8], value: &[u8]) -> Result<()> {
            self.outputs
                .push((prefix.to_vec(), key.to_vec(), value.to_vec()));
            Ok(())
        }
        fn finish_stream(&mut self, prefix: &[u8]) -> Result<()> {
            self.closed.insert(prefix.to_vec());
            Ok(())
        }
        fn request_input(&mut self, prefix: &[u8]) {
            self.requested = Some(prefix.to_vec());
        }
        fn canceled(&self) -> bool {
            self.canceled
        }
    }
    impl BlockIo for Memory {
        fn read_block(&mut self, digest: &str) -> Result<Vec<u8>> {
            self.blocks
                .get(digest)
                .cloned()
                .ok_or("test block absent".into())
        }
        fn write_block(&mut self, body: &[u8]) -> Result<String> {
            let digest = model::digest(body);
            self.blocks.insert(digest.clone(), body.to_vec());
            Ok(digest)
        }
    }
    impl SourceIo for Memory {
        fn next_source(&mut self, after: Option<u64>) -> Result<Option<SourceInput>> {
            Ok(self
                .inputs
                .iter()
                .find(|(id, _)| after.is_none_or(|last| **id > last))
                .map(|(_, v)| v.clone()))
        }
        fn source(&mut self, id: u64) -> Result<SourceInput> {
            self.inputs
                .get(&id)
                .cloned()
                .ok_or("test source absent".into())
        }
        fn source_identity(&mut self, id: u64) -> Result<SourceIdentity> {
            self.inputs
                .get(&id)
                .map(|source| source.identity.clone())
                .ok_or("test source absent".into())
        }
        fn record_source(&mut self, id: u64, digest: &str) -> Result<()> {
            if self.installed.insert(id, digest.into()).is_some() {
                return Err("test source duplicated".into());
            }
            Ok(())
        }
        fn next_revision(&mut self, source: &SourceIdentity) -> Result<Option<u64>> {
            Ok(self
                .inputs
                .values()
                .filter(|v| v.identity.owner == source.owner)
                .filter_map(|v| v.identity.revision.as_u64())
                .filter(|r| *r > source.revision.as_u64().unwrap())
                .min())
        }
        fn next_lifetime(&mut self, id: u64, after: Option<u64>) -> Result<Option<SourceInterval>> {
            Ok(self
                .lifetimes
                .iter()
                .find(|((source, born), _)| *source == id && after.is_none_or(|last| *born > last))
                .map(|(_, row)| row.clone()))
        }
        fn record_lifetime(&mut self, row: &SourceInterval) -> Result<()> {
            if self
                .lifetimes
                .insert((row.source_id, row.born), row.clone())
                .is_some()
            {
                return Err("test lifetime duplicated".into());
            }
            Ok(())
        }
        fn has_open_lifetime(&mut self, id: u64) -> Result<bool> {
            let count = self
                .lifetimes
                .values()
                .filter(|row| row.source_id == id && row.end == OPEN_END)
                .count();
            if count > 1 {
                return Err("test repeated open lifetime".into());
            }
            Ok(count == 1)
        }
    }
    fn input(memory: &mut Memory, id: u64, revision: u64, current: bool) -> SourceInput {
        let raw = bulk_assembly::encode(&FieldManifest {
            r#type: "field-v2".into(),
            utf8_bytes: 0,
            characters: 0,
            text: None,
            grams: None,
        })
        .unwrap();
        let digest = memory.write_block(&raw).unwrap();
        SourceInput {
            identity: SourceIdentity {
                source_id: id,
                owner: vec![
                    json!("p"),
                    json!("m"),
                    json!("root"),
                    json!("context"),
                    json!("i"),
                ],
                revision: json!(revision),
                current,
            },
            header: json!({"qualification":{"project_id":"p","mission_id":"m","kind":"context","identity":"i","revision":revision,
                "payload_digest":"a".repeat(64),"origin_commit":1,"source_origin_commit":1,"selected_at_commit":null,"retired_at_commit":null},
                "variants":["root"],"presence":{"known_omissions":false},"capture":null}),
            fields: FIELDS
                .into_iter()
                .map(|f| (f.into(), digest.clone()))
                .collect(),
        }
    }
    fn interval(source: &SourceIdentity, born: u64, end: u64) -> SourceInterval {
        SourceInterval {
            owner: source.owner.clone(),
            revision: source.revision.clone(),
            source_id: source.source_id,
            born,
            end,
        }
    }
    fn roundtrip<T: Serialize + serde::de::DeserializeOwned>(cursor: &T) -> T {
        bulk_assembly::decode(&bulk_assembly::encode(cursor).unwrap()).unwrap()
    }

    #[test]
    fn source_construction_reopens_and_emits_one_ordinary_row_per_unit() {
        let mut io = Memory::default();
        let source = input(&mut io, 1, 2, true);
        io.inputs.insert(1, source);
        let mut cursor = SourceCursor::new();
        for _ in 0..40 {
            let before = io.outputs.len();
            let done = step_source(&mut io, &mut cursor).unwrap();
            assert!(io.outputs.len() - before <= 1);
            cursor = roundtrip(&cursor);
            if done {
                break;
            }
        }
        assert_eq!(cursor.completion(), Some(1));
        let digest = io.installed.get(&1).unwrap();
        let source = SourceBlock::from_bytes(&io.blocks[digest]).unwrap();
        assert_eq!(source.r#type, "source-v2");
        assert_eq!(source.fields.len(), 4);
        let roles: Vec<_> = io.outputs.iter().map(|(p, _, _)| p.as_slice()).collect();
        assert_eq!(
            roles.iter().filter(|p| **p == b"role/occurrences/").count(),
            1
        );
        assert_eq!(roles.iter().filter(|p| **p == b"role/heads/").count(), 1);
        assert_eq!(roles.iter().filter(|p| **p == b"role/ordinary/").count(), 2);
    }

    #[test]
    fn fact_join_preserves_selection_gap_and_separate_retained_revision_domain() {
        let mut io = Memory::default();
        let first = input(&mut io, 1, 2, false);
        let last = input(&mut io, 2, 4, true);
        for row in [
            interval(&first.identity, 3, 5),
            interval(&first.identity, 9, 12),
            interval(&last.identity, 12, OPEN_END),
        ] {
            io.record_lifetime(&row).unwrap();
        }
        io.inputs.insert(1, first);
        io.inputs.insert(2, last);
        let mut key = b"facts/".to_vec();
        key.extend(1u64.to_be_bytes());
        key.extend(2u32.to_be_bytes());
        key.extend(model::encode_key(&[json!("abc")]).unwrap());
        io.work.insert(key, vec![]);
        io.closed.insert(b"facts/".to_vec());
        let mut cursor = FactCursor::new(b"facts/".to_vec(), 15).unwrap();
        for _ in 0..40 {
            let done = step_fact(&mut io, &mut cursor).unwrap();
            cursor = roundtrip(&cursor);
            if done {
                break;
            }
        }
        assert_eq!(cursor.completion(), Some(1));
        assert_eq!(cursor.joined_lifetimes, 2);
        let temporal: Vec<Candidate> = io
            .outputs
            .iter()
            .filter(|(p, _, _)| p == TEMPORAL)
            .map(|(_, _, v)| bulk_assembly::decode(v).unwrap())
            .collect();
        assert_eq!(
            temporal.iter().map(|r| (r.born, r.end)).collect::<Vec<_>>(),
            vec![(3, 5), (9, 12)]
        );
        let retained: Vec<Candidate> = io
            .outputs
            .iter()
            .filter(|(p, _, _)| p == RETAINED)
            .map(|(_, _, v)| bulk_assembly::decode(v).unwrap())
            .collect();
        assert_eq!(
            retained.iter().map(|r| (r.born, r.end)).collect::<Vec<_>>(),
            vec![(2, 4)]
        );
        assert!(!io.outputs.iter().any(|(p, _, _)| p == b"role/current/"));
    }

    #[test]
    fn lifetime_install_and_endpoint_are_exact_not_origin_inferred() {
        let mut io = Memory::default();
        let source = input(&mut io, 1, 2, true);
        let row = interval(&source.identity, 8, OPEN_END);
        io.inputs.insert(1, source);
        let mut endpoint = EndpointCursor::new();
        assert!(step_endpoint(&mut io, &mut endpoint).is_err());
        assert!(endpoint.after.is_none());
        let mut key = b"lifetimes/".to_vec();
        key.extend(bulk_history::source_interval_key(&row));
        io.work.insert(key, bulk_assembly::encode(&row).unwrap());
        io.closed.insert(b"lifetimes/".to_vec());
        let mut cursor = LifetimeCursor::new(b"lifetimes/".to_vec(), 10).unwrap();
        assert!(!step_lifetime(&mut io, &mut cursor).unwrap());
        cursor = roundtrip(&cursor);
        assert!(step_lifetime(&mut io, &mut cursor).unwrap());
        assert!(!step_endpoint(&mut io, &mut endpoint).unwrap());
        endpoint = roundtrip(&endpoint);
        assert!(step_endpoint(&mut io, &mut endpoint).unwrap());
        assert_eq!(endpoint.completion(), Some(1));
        let candidate: Candidate = bulk_assembly::decode(&io.outputs[0].2).unwrap();
        assert_eq!(candidate.born, 8);
    }

    #[test]
    fn retained_events_emit_maximal_revision_boundaries_after_restart() {
        let mut io = Memory::default();
        for (born, end) in [(2, 4), (7, OPEN_END)] {
            let row = Candidate {
                term: vec![
                    json!("lexical"),
                    json!("p"),
                    json!("m"),
                    json!("root"),
                    json!("context"),
                    json!("content"),
                    json!("abc"),
                ],
                owner: "i".into(),
                value: None,
                born,
                end,
            };
            let mut key = b"retained/".to_vec();
            key.extend(bulk_history::candidate_key(&row).unwrap());
            io.work.insert(key, bulk_assembly::encode(&row).unwrap());
        }
        io.closed.insert(b"retained/".to_vec());
        let mut cursor = RetainedEventsCursor::new(b"retained/".to_vec()).unwrap();
        for _ in 0..40 {
            let done = step_retained_events(&mut io, &mut cursor).unwrap();
            cursor = roundtrip(&cursor);
            if done {
                break;
            }
        }
        assert_eq!(cursor.completion(), Some(2));
        assert_eq!(cursor.events, 3);
        let actual: Vec<_> = io
            .outputs
            .iter()
            .map(|(prefix, key, value)| {
                assert_eq!(prefix, b"role/events/");
                let entry: (Vec<u8>, Vec<u8>) = bulk_assembly::decode(value).unwrap();
                assert_eq!(&entry.0, key);
                (
                    model::decode_key(key).unwrap().pop().unwrap(),
                    crate::strict_json::value(&entry.1).unwrap(),
                )
            })
            .collect();
        assert_eq!(
            actual,
            vec![
                (json!(2), json!(true)),
                (json!(4), json!(false)),
                (json!(7), json!(true))
            ]
        );
    }

    #[test]
    fn cancellation_and_empty_unfinished_input_do_not_advance() {
        let mut io = Memory::default();
        let mut cursor = FactCursor::new(b"facts/".to_vec(), 10).unwrap();
        let initial = bulk_assembly::encode(&cursor).unwrap();
        io.canceled = true;
        assert!(!step_fact(&mut io, &mut cursor).unwrap());
        assert_eq!(initial, bulk_assembly::encode(&cursor).unwrap());
        io.canceled = false;
        assert!(!step_fact(&mut io, &mut cursor).unwrap());
        assert_eq!(io.requested, Some(b"facts/".to_vec()));
        assert_eq!(initial, bulk_assembly::encode(&cursor).unwrap());
        io.closed.insert(b"facts/".to_vec());
        assert!(step_fact(&mut io, &mut cursor).unwrap());
        assert_eq!(cursor.completion(), Some(0));
    }
}
