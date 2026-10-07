//! Bounded history reduction over immutable, externally sorted input runs.
//!
//! Selection rows come from Core's authenticated selection projection: actual
//! typed journal selections, authenticated non-headless commit-zero genesis,
//! annotation auxiliary heads, per-variant CaptureReplay selections, Evidence
//! advances and explicit retirements. Source creation/origin is NOT selection;
//! neither revision order nor a current-head mismatch may invent an event.
//! `SelectionIo` resolves the authenticated source catalog, including explicit
//! proof when selected Evidence is not searchable. Independent source/current
//! head closure qualification remains the caller's responsibility.
//!
//! The caller commits consumed input, emitted output and the cursor in the SAME
//! transaction. Discard the transaction AND in-memory cursor on error. Output
//! is a separate bounded queue drained to immutable runs; these reducers never
//! retain a whole owner's history and never publish a scientific database.
//! Empty input is not EOF. An input is closed only after its last refill, and a
//! late key at/before the consumed frontier is rejected even after a restart.
//! The stream owner must reject append/reopen after EOF, including after a
//! completed cursor. The source catalog must preserve immutable source IDs for
//! full scoped occurrences, including when a selection returns after a gap.
//!
//! Input keys are unique. Byte-identical duplicates are collapsed upstream via
//! RequireIdentical. In particular Candidate's (term, owner, born) key does not
//! admit different ends at the same birth: such input must be normalized before
//! this reducer, not silently lost by queue insertion. Distinct-birth intervals
//! may overlap; equal values union, conflicting values fail.

use crate::{
    bulk_assembly::{self as work, BulkIo, Result},
    model,
    temporal_codec::{MAX_OWNER_BYTES, OPEN_END},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Selection {
    pub kind: String,
    pub identity: String,
    pub lane: String,
    pub cut: u64,
    pub revision: Option<Value>,
    pub retired_revision: Option<Value>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SelectedSource {
    /// Exact [project, mission, variant, kind, identity].
    pub owner: Vec<Value>,
    pub revision: Value,
    pub source_id: u64,
    /// Authentication bound only; never an inferred selection or interval birth.
    pub origin: u64,
}

pub trait SelectionIo: BulkIo {
    /// Authenticate this exact normalized selection tuple (including cut and
    /// retirement), not merely the existence of its selected source revision.
    /// Called once at selector admission, including revision=None withdrawals.
    fn validate_selection(&mut self, selection: &Selection) -> Result<()>;
    /// One authenticated source, strictly increasing by source_id. A selected
    /// revision can span many missions/scopes; do not materialize all matches.
    /// None proves complete exhaustion of this frozen, indexed catalog query.
    fn selected_source(
        &mut self,
        selection: &Selection,
        after_source_id: Option<u64>,
    ) -> Result<Option<SelectedSource>>;
    /// Authenticated unsearchable Evidence occurrence, not a plain lookup miss.
    fn selection_absent_proved(&mut self, selection: &Selection) -> Result<bool>;
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SourceInterval {
    pub owner: Vec<Value>,
    pub revision: Value,
    pub source_id: u64,
    pub born: u64,
    pub end: u64,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Candidate {
    /// [head, project, mission, variant, kind], or
    /// [lexical, project, mission, variant, kind, field, gram].
    pub term: Vec<Value>,
    pub owner: String,
    /// Full [project, mission, variant, kind, identity, revision] for heads;
    /// None is the single typed presence value for lexical memberships.
    pub value: Option<Vec<Value>>,
    /// Coordinate domain is bound by the owning stream/action: scientific
    /// commit cuts for temporal membership, OR the frozen SQLite catalog's
    /// INTEGER revisions for its separate retained-revision index. Never mix
    /// these streams or interpret retained revision boundaries as commit cuts.
    /// This does not narrow full occurrence revision Values in the model.
    pub born: u64,
    pub end: u64,
}

fn fail(s: &str) -> String {
    format!("rhx bulk history: {s}")
}

fn horizon_check(horizon: u64) -> Result<()> {
    if horizon > i64::MAX as u64 {
        return Err(fail("coordinate exceeds signed catalog/commit horizon"));
    }
    Ok(())
}

fn natural(value: &Value) -> Result<()> {
    if !value.is_number() {
        return Err(fail("revision is not a natural-number value"));
    }
    // The canonical model preserves arbitrarily large natural revisions and
    // rejects negative/floating/noncanonical numbers. Do not narrow to u64.
    model::encode_key(std::slice::from_ref(value))?;
    Ok(())
}

fn nonempty_string(value: &Value) -> Result<&str> {
    value
        .as_str()
        .filter(|s| !s.is_empty())
        .ok_or_else(|| fail("scope component must be a nonempty string"))
}

fn directory_check(variant: &str, kind: &str) -> Result<()> {
    let allowed = match variant {
        "root" => matches!(
            kind,
            "mission"
                | "strategy"
                | "branch"
                | "candidate"
                | "context"
                | "evidence"
                | "session"
                | "capture"
                | "capture-annotation"
        ),
        "delegated" => matches!(
            kind,
            "branch"
                | "candidate"
                | "strategy"
                | "context"
                | "evidence"
                | "capture-annotation"
                | "capture"
                | "capture-artifact"
        ),
        _ => false,
    };
    if !allowed {
        return Err(fail("scope variant/kind outside native projection"));
    }
    Ok(())
}

fn streams_check(input: &[u8], output: &[u8], horizon: u64) -> Result<()> {
    horizon_check(horizon)?;
    if input.is_empty()
        || output.is_empty()
        || input.len() > work::MAX_WORK_KEY
        || output.len() > work::MAX_WORK_KEY
        || work::prefix_end(input).is_none()
        || work::prefix_end(output).is_none()
        || input.starts_with(output)
        || output.starts_with(input)
    {
        return Err(fail("input/output namespaces must be bounded and disjoint"));
    }
    Ok(())
}

fn full_key(prefix: &[u8], key: &[u8]) -> Result<Vec<u8>> {
    if prefix
        .len()
        .checked_add(key.len())
        .is_none_or(|n| n > work::MAX_WORK_KEY)
    {
        return Err(fail("stream key exceeds workspace envelope"));
    }
    let mut full = prefix.to_vec();
    full.extend_from_slice(key);
    Ok(full)
}

fn encode_record<T: Serialize>(value: &T) -> Result<Vec<u8>> {
    let raw = work::encode(value)?;
    if raw.len() > work::MAX_WORK_VALUE {
        return Err(fail("record exceeds workspace envelope"));
    }
    Ok(raw)
}

fn decode_record<T: serde::de::DeserializeOwned>(raw: &[u8]) -> Result<T> {
    if raw.len() > work::MAX_WORK_VALUE {
        return Err(fail("input record exceeds workspace envelope"));
    }
    work::decode(raw)
}

pub fn selection_key(row: &Selection) -> Result<Vec<u8>> {
    model::encode_key(&[
        json!(row.kind),
        json!(row.identity),
        json!(row.lane),
        json!(row.cut),
    ])
}

pub fn candidate_key(row: &Candidate) -> Result<Vec<u8>> {
    let mut parts = row.term.clone();
    parts.push(json!(row.owner));
    parts.push(json!(row.born));
    model::encode_key(&parts)
}

pub fn source_interval_key(row: &SourceInterval) -> Vec<u8> {
    let mut key = row.source_id.to_be_bytes().to_vec();
    key.extend_from_slice(&row.born.to_be_bytes());
    key
}

fn selection_check(row: &Selection, horizon: u64) -> Result<()> {
    if row.identity.is_empty() || row.cut > horizon {
        return Err(fail("invalid selector identity or cut"));
    }
    match row.kind.as_str() {
        "capture" | "capture-artifact" => directory_check(&row.lane, &row.kind)?,
        "mission" | "strategy" | "branch" | "candidate" | "context" | "evidence" | "session"
        | "capture-annotation" => {
            if !row.lane.is_empty() {
                return Err(fail("non-Capture selector must have the single empty lane"));
            }
        }
        _ => return Err(fail("unknown selector kind")),
    }
    if let Some(v) = &row.revision {
        natural(v)?;
    }
    if let Some(v) = &row.retired_revision {
        natural(v)?;
    }
    if model::encode_key(&[json!(row.identity)])?.len() > MAX_OWNER_BYTES {
        return Err(fail("selector identity exceeds native owner envelope"));
    }
    Ok(())
}

fn same_selector(a: &Selection, b: &Selection) -> bool {
    a.kind == b.kind && a.identity == b.identity && a.lane == b.lane
}

fn source_check(source: &SelectedSource, selection: &Selection) -> Result<()> {
    if source.owner.len() != 5 {
        return Err(fail("selected source must have an exact scoped owner"));
    }
    for component in &source.owner {
        nonempty_string(component)?;
    }
    directory_check(
        source.owner[2].as_str().unwrap(),
        source.owner[3].as_str().unwrap(),
    )?;
    if source.owner[3] != json!(selection.kind)
        || source.owner[4] != json!(selection.identity)
        || (!selection.lane.is_empty() && source.owner[2] != json!(selection.lane))
        || selection.revision.as_ref() != Some(&source.revision)
        || source.source_id == 0
        || source.origin > selection.cut
    {
        return Err(fail(
            "selected source does not match authenticated selector",
        ));
    }
    natural(&source.revision)?;
    if model::encode_key(&[source.owner[4].clone()])?.len() > MAX_OWNER_BYTES {
        return Err(fail(
            "selected source identity exceeds native owner envelope",
        ));
    }
    // Enforce the existing bounded record/key representation even if a custom
    // adapter did not pass this source through the normal catalog admission.
    if model::encode_key(&source.owner)?.len() > work::MAX_WORK_KEY {
        return Err(fail("selected source scope exceeds workspace envelope"));
    }
    encode_record(source)?;
    Ok(())
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct ActiveSource {
    source: SelectedSource,
    born: u64,
}

impl ActiveSource {
    fn interval(&self, end: u64) -> Result<SourceInterval> {
        if end <= self.born {
            return Err(fail("selected source has empty or reversed lifetime"));
        }
        Ok(SourceInterval {
            owner: self.source.owner.clone(),
            revision: self.source.revision.clone(),
            source_id: self.source.source_id,
            born: self.born,
            end,
        })
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SelectionCursor {
    input_prefix: Vec<u8>,
    output_prefix: Vec<u8>,
    work_prefix: Vec<u8>,
    horizon: u64,
    /// Logical selection survives even when Evidence has no searchable sources.
    previous: Option<Selection>,
    phase: SelectionPhase,
    generation: bool,
    pending: Option<Selection>,
    next_source: Option<SelectedSource>,
    after_source_id: Option<u64>,
    after_old_id: Option<u64>,
    catalog_finished: bool,
    active_count: u64,
    next_count: u64,
    pub waiting: bool,
    pub rows_read: u64,
    pub sources_resolved: u64,
    pub memberships_processed: u64,
    pub intervals_written: u64,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
enum SelectionPhase {
    Input,
    Resolve,
    Finalize,
    Done,
}

impl SelectionCursor {
    pub fn new(
        input_prefix: Vec<u8>,
        output_prefix: Vec<u8>,
        work_prefix: Vec<u8>,
        horizon: u64,
    ) -> Result<Self> {
        streams_check(&input_prefix, &output_prefix, horizon)?;
        streams_check(&input_prefix, &work_prefix, horizon)?;
        streams_check(&output_prefix, &work_prefix, horizon)?;
        Ok(Self {
            input_prefix,
            output_prefix,
            work_prefix,
            horizon,
            previous: None,
            phase: SelectionPhase::Input,
            generation: false,
            pending: None,
            next_source: None,
            after_source_id: None,
            after_old_id: None,
            catalog_finished: false,
            active_count: 0,
            next_count: 0,
            waiting: false,
            rows_read: 0,
            sources_resolved: 0,
            memberships_processed: 0,
            intervals_written: 0,
        })
    }

    pub fn progress(&self) -> Value {
        json!({
            "phase":"selection_intervals", "subphase":self.phase,
            "complete":self.phase == SelectionPhase::Done,
            "rows":self.rows_read, "intervals":self.intervals_written,
            "old_memberships_remaining":self.active_count, "new_memberships":self.next_count,
            "sources_resolved":self.sources_resolved,
            "memberships_processed":self.memberships_processed, "waiting":self.waiting,
            "input_stream":self.input_prefix, "output_stream":self.output_prefix,
            "last_cut":self.previous.as_ref().map(|row| row.cut), "horizon":self.horizon,
            "pending_cut":self.pending.as_ref().map(|row| row.cut),
            "source_frontier":self.after_source_id, "catalog_finished":self.catalog_finished,
        })
    }

    pub fn input_stream(&self) -> &[u8] {
        &self.input_prefix
    }
    pub fn output_stream(&self) -> &[u8] {
        &self.output_prefix
    }

    fn generation_prefix(&self, generation: bool) -> Result<Vec<u8>> {
        full_key(
            &self.work_prefix,
            if generation {
                b"/active/1/"
            } else {
                b"/active/0/"
            },
        )
    }

    fn active_prefix(&self) -> Result<Vec<u8>> {
        full_key(&self.generation_prefix(self.generation)?, b"id/")
    }

    fn owner_key(&self, generation: bool, source: &SelectedSource) -> Result<Vec<u8>> {
        let prefix = full_key(&self.generation_prefix(generation)?, b"owner/")?;
        full_key(&prefix, &model::encode_key(&source.owner)?)
    }

    fn old<I: BulkIo + ?Sized>(&self, io: &mut I) -> Result<Option<(Vec<u8>, ActiveSource)>> {
        let prefix = self.active_prefix()?;
        let Some((key, raw)) = io.next_work(&prefix, None)? else {
            if self.active_count != 0 {
                return Err(fail("active membership count exceeds durable rows"));
            }
            return Ok(None);
        };
        if self.active_count == 0 {
            return Err(fail("unexpected durable active membership"));
        }
        let old: ActiveSource = decode_record(&raw)?;
        let prior = self
            .previous
            .as_ref()
            .ok_or_else(|| fail("active membership lacks predecessor selector"))?;
        source_check(&old.source, prior)?;
        if key != full_key(&prefix, &old.source.source_id.to_be_bytes())?
            || self
                .after_old_id
                .is_some_and(|id| old.source.source_id <= id)
            || old.born > prior.cut
        {
            return Err(fail("invalid active membership key, birth or frontier"));
        }
        if io.get_work(&self.owner_key(self.generation, &old.source)?)?
            != Some(old.source.source_id.to_be_bytes().to_vec())
        {
            return Err(fail("active membership owner index mismatch"));
        }
        Ok(Some((key, old)))
    }

    fn remove_old<I: BulkIo + ?Sized>(
        &mut self,
        io: &mut I,
        key: &[u8],
        old: &ActiveSource,
    ) -> Result<()> {
        io.remove_work(key)?;
        io.remove_work(&self.owner_key(self.generation, &old.source)?)?;
        self.active_count = self
            .active_count
            .checked_sub(1)
            .ok_or_else(|| fail("active count underflow"))?;
        self.after_old_id = Some(old.source.source_id);
        self.memberships_processed = self
            .memberships_processed
            .checked_add(1)
            .ok_or_else(|| fail("membership count overflow"))?;
        Ok(())
    }

    fn insert_next<I: BulkIo + ?Sized>(&mut self, io: &mut I, row: &ActiveSource) -> Result<()> {
        let prefix = full_key(&self.generation_prefix(!self.generation)?, b"id/")?;
        let key = full_key(&prefix, &row.source.source_id.to_be_bytes())?;
        let owner = self.owner_key(!self.generation, &row.source)?;
        if io.get_work(&key)?.is_some() || io.get_work(&owner)?.is_some() {
            return Err(fail(
                "duplicate source identity or scoped owner in source selection",
            ));
        }
        io.put_work(&key, &encode_record(row)?)?;
        io.put_work(&owner, &row.source.source_id.to_be_bytes())?;
        self.next_count = self
            .next_count
            .checked_add(1)
            .ok_or_else(|| fail("active count overflow"))?;
        self.sources_resolved = self
            .sources_resolved
            .checked_add(1)
            .ok_or_else(|| fail("source count overflow"))?;
        self.after_source_id = Some(row.source.source_id);
        self.next_source = None;
        Ok(())
    }

    fn emit<I: BulkIo + ?Sized>(&mut self, io: &mut I, row: &SourceInterval) -> Result<()> {
        let key = source_interval_key(row);
        full_key(&self.output_prefix, &key)?;
        let count = self
            .intervals_written
            .checked_add(1)
            .ok_or_else(|| fail("interval count overflow"))?;
        io.emit_stream(&self.output_prefix, &key, &encode_record(row)?)?;
        self.intervals_written = count;
        Ok(())
    }
}

/// One input selector admission OR one merge-walk membership, never all sources
/// of a selection. At most one closed lifetime is emitted per call. Two durable
/// membership generations avoid visiting newly inserted rows as old input.
/// Returning false may mean waiting/cancellation; it is never an EOF promise.
pub fn step_selection<I: SelectionIo + ?Sized>(
    io: &mut I,
    cursor: &mut SelectionCursor,
) -> Result<bool> {
    streams_check(&cursor.input_prefix, &cursor.output_prefix, cursor.horizon)?;
    streams_check(&cursor.input_prefix, &cursor.work_prefix, cursor.horizon)?;
    streams_check(&cursor.output_prefix, &cursor.work_prefix, cursor.horizon)?;
    if cursor.phase == SelectionPhase::Done {
        return Ok(true);
    }
    if io.canceled() {
        return Ok(false);
    }
    cursor.waiting = false;
    if cursor.phase == SelectionPhase::Input {
        // Queue minimum, not seek-after: reject malformed earlier late refills.
        let Some((key, raw)) = io.next_work(&cursor.input_prefix, None)? else {
            if !io.stream_finished(&cursor.input_prefix)? {
                cursor.waiting = true;
                io.request_input(&cursor.input_prefix);
            } else {
                cursor.phase = SelectionPhase::Finalize;
                cursor.after_old_id = None;
            }
            return Ok(false);
        };
        let row: Selection = decode_record(&raw)?;
        selection_check(&row, cursor.horizon)?;
        if key != full_key(&cursor.input_prefix, &selection_key(&row)?)? {
            return Err(fail("selector key/payload mismatch"));
        }
        if let Some(previous) = &cursor.previous {
            if key <= full_key(&cursor.input_prefix, &selection_key(previous)?)? {
                return Err(fail(
                    "selector refill is not strictly after consumed frontier",
                ));
            }
        }
        let prior_revision = cursor
            .previous
            .as_ref()
            .filter(|previous| same_selector(previous, &row))
            .and_then(|previous| previous.revision.as_ref());
        if row
            .retired_revision
            .as_ref()
            .is_some_and(|retired| Some(retired) != prior_revision)
        {
            return Err(fail(
                "retired selector revision does not match logical predecessor",
            ));
        }
        if io
            .next_work(&cursor.generation_prefix(!cursor.generation)?, None)?
            .is_some()
        {
            return Err(fail("next membership generation is not empty"));
        }
        io.validate_selection(&row)?;
        let rows = cursor
            .rows_read
            .checked_add(1)
            .ok_or_else(|| fail("selector count overflow"))?;
        io.remove_work(&key)?;
        cursor.catalog_finished = row.revision.is_none();
        cursor.pending = Some(row);
        cursor.next_source = None;
        cursor.after_source_id = None;
        cursor.after_old_id = None;
        cursor.next_count = 0;
        cursor.rows_read = rows;
        cursor.phase = SelectionPhase::Resolve;
        return Ok(false);
    }
    if cursor.phase == SelectionPhase::Finalize {
        if let Some((key, old)) = cursor.old(io)? {
            cursor.emit(io, &old.interval(OPEN_END)?)?;
            cursor.remove_old(io, &key, &old)?;
            return Ok(false);
        }
        io.finish_stream(&cursor.output_prefix)?;
        cursor.phase = SelectionPhase::Done;
        return Ok(true);
    }
    let row = cursor
        .pending
        .as_ref()
        .ok_or_else(|| fail("source resolution lacks pending selector"))?
        .clone();
    if cursor.next_source.is_none() && !cursor.catalog_finished {
        match io.selected_source(&row, cursor.after_source_id)? {
            Some(source) => {
                source_check(&source, &row)?;
                if cursor
                    .after_source_id
                    .is_some_and(|id| source.source_id <= id)
                {
                    return Err(fail("catalog source iterator did not strictly advance"));
                }
                cursor.next_source = Some(source);
            }
            None => {
                if cursor.next_count == 0
                    && (row.kind != "evidence" || !io.selection_absent_proved(&row)?)
                {
                    return Err(fail(
                        "missing selected source without admissible Evidence absence proof",
                    ));
                }
                cursor.catalog_finished = true;
            }
        }
    }
    let old = cursor.old(io)?;
    let same = cursor
        .previous
        .as_ref()
        .is_some_and(|prior| same_selector(prior, &row));
    match (old, cursor.next_source.clone()) {
        (Some((key, old)), Some(next)) if old.source.source_id == next.source_id => {
            if !same || old.source != next {
                return Err(fail(
                    "source catalog changed identity for the same source ID",
                ));
            }
            cursor.insert_next(io, &old)?;
            cursor.remove_old(io, &key, &old)?;
        }
        (Some((key, old)), next)
            if next
                .as_ref()
                .is_none_or(|s| old.source.source_id < s.source_id) =>
        {
            cursor.emit(io, &old.interval(if same { row.cut } else { OPEN_END })?)?;
            cursor.remove_old(io, &key, &old)?;
        }
        (_, Some(next)) => {
            // The catalog owns immutable source_id <-> full occurrence identity
            // across the entire input, including withdrawals and later returns.
            let active = ActiveSource {
                source: next,
                born: row.cut,
            };
            cursor.insert_next(io, &active)?;
        }
        (None, None) => {
            if !cursor.catalog_finished {
                return Err(fail("source iteration ended without EOF"));
            }
            cursor.generation = !cursor.generation;
            cursor.active_count = cursor.next_count;
            cursor.previous = cursor.pending.take();
            cursor.next_count = 0;
            cursor.after_old_id = None;
            cursor.phase = SelectionPhase::Input;
        }
        _ => return Err(fail("unhandled source merge frontier")),
    }
    Ok(false)
}

/// Shared admission guard for union and later dictionary/leaf construction.
/// The caller binds which coordinate domain this horizon belongs to.
pub fn validate_candidate(row: &Candidate, horizon: u64) -> Result<()> {
    horizon_check(horizon)?;
    if row.owner.is_empty()
        || row.born > horizon
        || row.end <= row.born
        || (row.end != OPEN_END && row.end > horizon)
    {
        return Err(fail("invalid candidate owner or lifetime"));
    }
    let head = row.term.first().and_then(Value::as_str) == Some("head");
    let lexical = row.term.first().and_then(Value::as_str) == Some("lexical");
    if (head && row.term.len() != 5) || (lexical && row.term.len() != 7) || (!head && !lexical) {
        return Err(fail("candidate term has unknown type or shape"));
    }
    for component in &row.term {
        nonempty_string(component)?;
    }
    directory_check(row.term[3].as_str().unwrap(), row.term[4].as_str().unwrap())?;
    if model::encode_key(&[json!(row.owner)])?.len() > MAX_OWNER_BYTES {
        return Err(fail("candidate identity exceeds native owner envelope"));
    }
    if head {
        let target = row
            .value
            .as_ref()
            .ok_or_else(|| fail("head interval lacks full occurrence target"))?;
        if target.len() != 6 || target[..4] != row.term[1..5] || target[4] != json!(row.owner) {
            return Err(fail("head target does not match term scope and owner"));
        }
        natural(&target[5])?;
    } else {
        if row.value.is_some() {
            return Err(fail(
                "lexical membership must use typed presence, not a target",
            ));
        }
        if !matches!(
            row.term[5].as_str().unwrap(),
            "id" | "title" | "content" | "relationships"
        ) || !(1..=3).contains(&row.term[6].as_str().unwrap().chars().count())
        {
            return Err(fail("lexical field or gram outside native projection"));
        }
    }
    Ok(())
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct UnionCursor {
    input_prefix: Vec<u8>,
    output_prefix: Vec<u8>,
    horizon: u64,
    last_key: Option<Vec<u8>>,
    pending: Option<Candidate>,
    complete: bool,
    pub waiting: bool,
    pub rows_read: u64,
    pub intervals_written: u64,
}

impl UnionCursor {
    pub fn new(input_prefix: Vec<u8>, output_prefix: Vec<u8>, horizon: u64) -> Result<Self> {
        streams_check(&input_prefix, &output_prefix, horizon)?;
        Ok(Self {
            input_prefix,
            output_prefix,
            horizon,
            last_key: None,
            pending: None,
            complete: false,
            waiting: false,
            rows_read: 0,
            intervals_written: 0,
        })
    }

    pub fn input_stream(&self) -> &[u8] {
        &self.input_prefix
    }
    pub fn output_stream(&self) -> &[u8] {
        &self.output_prefix
    }

    pub fn progress(&self) -> Value {
        json!({
            "phase":"interval_union", "complete":self.complete,
            "rows":self.rows_read, "intervals":self.intervals_written,
            "pending":self.pending.is_some(), "waiting":self.waiting,
            "input_stream":self.input_prefix, "output_stream":self.output_prefix,
            "horizon":self.horizon,
        })
    }

    fn emit<I: BulkIo + ?Sized>(&mut self, io: &mut I, row: &Candidate) -> Result<()> {
        let key = candidate_key(row)?;
        full_key(&self.output_prefix, &key)?;
        let count = self
            .intervals_written
            .checked_add(1)
            .ok_or_else(|| fail("interval count overflow"))?;
        io.emit_stream(&self.output_prefix, &key, &encode_record(row)?)?;
        self.intervals_written = count;
        Ok(())
    }
}

/// Consume at most one candidate and emit at most one maximal interval. All
/// interval arithmetic is half-open comparison; OPEN_END never participates in
/// arithmetic, and adjacency is not an invented selection across a gap.
pub fn step_union<I: BulkIo + ?Sized>(io: &mut I, cursor: &mut UnionCursor) -> Result<bool> {
    streams_check(&cursor.input_prefix, &cursor.output_prefix, cursor.horizon)?;
    if cursor.complete {
        return Ok(true);
    }
    if io.canceled() {
        return Ok(false);
    }
    cursor.waiting = false;
    let Some((key, raw)) = io.next_work(&cursor.input_prefix, None)? else {
        if !io.stream_finished(&cursor.input_prefix)? {
            cursor.waiting = true;
            io.request_input(&cursor.input_prefix);
            return Ok(false);
        }
        if let Some(pending) = cursor.pending.take() {
            cursor.emit(io, &pending)?;
        }
        io.finish_stream(&cursor.output_prefix)?;
        cursor.complete = true;
        return Ok(true);
    };
    let row: Candidate = decode_record(&raw)?;
    validate_candidate(&row, cursor.horizon)?;
    if key != full_key(&cursor.input_prefix, &candidate_key(&row)?)? {
        return Err(fail("candidate key/payload mismatch"));
    }
    if cursor
        .last_key
        .as_ref()
        .is_some_and(|previous| &key <= previous)
    {
        return Err(fail(
            "candidate refill is not strictly after consumed frontier",
        ));
    }
    let count = cursor
        .rows_read
        .checked_add(1)
        .ok_or_else(|| fail("candidate count overflow"))?;
    let mut merged = false;
    if let Some(pending) = &mut cursor.pending {
        if pending.term == row.term && pending.owner == row.owner {
            if row.born < pending.end && pending.value != row.value {
                return Err(fail("conflicting values overlap in candidate history"));
            }
            if row.born <= pending.end && pending.value == row.value {
                pending.end = pending.end.max(row.end);
                merged = true;
            }
        }
    }
    if !merged {
        if let Some(pending) = cursor.pending.take() {
            cursor.emit(io, &pending)?;
        }
        cursor.pending = Some(row);
    }
    io.remove_work(&key)?;
    cursor.last_key = Some(key);
    cursor.rows_read = count;
    Ok(false)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::pages::{PageIo, PageResult};
    use std::collections::{BTreeMap, BTreeSet};

    #[derive(Default)]
    struct Memory {
        rows: BTreeMap<Vec<u8>, Vec<u8>>,
        output: BTreeMap<Vec<u8>, Vec<u8>>,
        closed: BTreeSet<Vec<u8>>,
        choices: BTreeMap<Vec<u8>, Vec<SelectedSource>>,
        authorized: BTreeMap<Vec<u8>, Selection>,
        proved_absent: BTreeSet<Vec<u8>>,
        authority_calls: usize,
        stopped: bool,
        requested: bool,
        finished: usize,
    }

    impl PageIo for Memory {
        fn get(&mut self, _: u64) -> PageResult<Vec<u8>> {
            Err("unexpected page read".into())
        }
        fn allocate(&mut self) -> PageResult<u64> {
            Err("unexpected page allocation".into())
        }
        fn put(&mut self, _: u64, _: Vec<u8>) -> PageResult<()> {
            Err("unexpected page write".into())
        }
        fn retire(&mut self, _: u64) -> PageResult<()> {
            Err("unexpected page retirement".into())
        }
    }

    impl BulkIo for Memory {
        fn get_work(&mut self, key: &[u8]) -> Result<Option<Vec<u8>>> {
            Ok(self.rows.get(key).cloned())
        }
        fn put_work(&mut self, key: &[u8], value: &[u8]) -> Result<()> {
            self.rows.insert(key.to_vec(), value.to_vec());
            Ok(())
        }
        fn remove_work(&mut self, key: &[u8]) -> Result<()> {
            self.rows.remove(key).ok_or("missing consumed input")?;
            Ok(())
        }
        fn next_work(
            &mut self,
            prefix: &[u8],
            after: Option<&[u8]>,
        ) -> Result<Option<work::WorkRow>> {
            Ok(self
                .rows
                .iter()
                .find(|(key, _)| {
                    key.starts_with(prefix) && after.is_none_or(|a| key.as_slice() > a)
                })
                .map(|(key, value)| (key.clone(), value.clone())))
        }
        fn prev_work(&mut self, _: &[u8], _: Option<&[u8]>) -> Result<Option<work::WorkRow>> {
            Err("unexpected reverse input read".into())
        }
        fn stream_finished(&mut self, prefix: &[u8]) -> Result<bool> {
            Ok(self.closed.contains(prefix))
        }
        fn emit_stream(&mut self, prefix: &[u8], key: &[u8], value: &[u8]) -> Result<()> {
            if self
                .output
                .insert(full_key(prefix, key)?, value.to_vec())
                .is_some()
            {
                return Err("duplicate emitted key".into());
            }
            Ok(())
        }
        fn finish_stream(&mut self, _: &[u8]) -> Result<()> {
            self.finished += 1;
            Ok(())
        }
        fn request_input(&mut self, _: &[u8]) {
            self.requested = true;
        }
        fn canceled(&self) -> bool {
            self.stopped
        }
    }

    impl SelectionIo for Memory {
        fn validate_selection(&mut self, row: &Selection) -> Result<()> {
            self.authority_calls += 1;
            if self.authorized.get(&selection_key(row)?) != Some(row) {
                return Err("selector lacks exact normalized authority".into());
            }
            Ok(())
        }
        fn selected_source(
            &mut self,
            row: &Selection,
            after: Option<u64>,
        ) -> Result<Option<SelectedSource>> {
            let choices = self
                .choices
                .get(&selection_key(row)?)
                .ok_or("unproved catalog lookup miss")?;
            Ok(choices
                .iter()
                .filter(|s| after.is_none_or(|id| s.source_id > id))
                .min_by_key(|s| s.source_id)
                .cloned())
        }
        fn selection_absent_proved(&mut self, row: &Selection) -> Result<bool> {
            Ok(self.proved_absent.contains(&selection_key(row)?))
        }
    }

    fn selector(cut: u64, revision: Option<u64>) -> Selection {
        Selection {
            kind: "evidence".into(),
            identity: "e".into(),
            lane: String::new(),
            cut,
            revision: revision.map(|r| json!(r)),
            retired_revision: None,
        }
    }

    fn source(revision: u64, source_id: u64, variant: &str) -> SelectedSource {
        SelectedSource {
            owner: vec![
                json!("p"),
                json!("m"),
                json!(variant),
                json!("evidence"),
                json!("e"),
            ],
            revision: json!(revision),
            source_id,
            origin: 0,
        }
    }

    fn add_selection(
        io: &mut Memory,
        row: &Selection,
        sources: Vec<SelectedSource>,
        absent_proved: bool,
    ) {
        let key = selection_key(row).unwrap();
        assert!(
            io.rows
                .insert(full_key(b"in/", &key).unwrap(), work::encode(row).unwrap())
                .is_none()
        );
        if absent_proved {
            io.proved_absent.insert(key.clone());
        }
        io.authorized.insert(key.clone(), row.clone());
        io.choices.insert(key, sources);
    }

    fn selection_results(io: &Memory) -> Vec<SourceInterval> {
        io.output
            .values()
            .map(|raw| work::decode(raw).unwrap())
            .collect()
    }

    fn close_selection(io: &mut Memory, cursor: &mut SelectionCursor) {
        io.closed.insert(b"in/".to_vec());
        for _ in 0..2000 {
            let done = step_selection(io, cursor).unwrap();
            *cursor = work::decode(&work::encode(cursor).unwrap()).unwrap();
            if done {
                return;
            }
        }
        panic!("bounded fixture did not finish");
    }

    fn consume_selection(io: &mut Memory, cursor: &mut SelectionCursor) -> Result<()> {
        let before = cursor.rows_read;
        for _ in 0..2000 {
            if step_selection(io, cursor)? {
                return Err("unexpected fixture EOF".into());
            }
            *cursor = work::decode(&work::encode(cursor)?)?;
            if cursor.rows_read > before && cursor.phase == SelectionPhase::Input {
                return Ok(());
            }
        }
        Err("bounded fixture selector did not finish".into())
    }

    fn selection_cursor(horizon: u64) -> SelectionCursor {
        SelectionCursor::new(
            b"in/".to_vec(),
            b"out/".to_vec(),
            b"work/".to_vec(),
            horizon,
        )
        .unwrap()
    }

    fn lexical(born: u64, end: u64) -> Candidate {
        Candidate {
            term: vec![
                json!("lexical"),
                json!("p"),
                json!("m"),
                json!("root"),
                json!("evidence"),
                json!("content"),
                json!("abc"),
            ],
            owner: "e".into(),
            value: None,
            born,
            end,
        }
    }

    fn head(born: u64, end: u64, revision: u64) -> Candidate {
        Candidate {
            term: vec![
                json!("head"),
                json!("p"),
                json!("m"),
                json!("root"),
                json!("evidence"),
            ],
            owner: "e".into(),
            value: Some(vec![
                json!("p"),
                json!("m"),
                json!("root"),
                json!("evidence"),
                json!("e"),
                json!(revision),
            ]),
            born,
            end,
        }
    }

    fn add_candidate(io: &mut Memory, row: &Candidate) {
        assert!(
            io.rows
                .insert(
                    full_key(b"in/", &candidate_key(row).unwrap()).unwrap(),
                    work::encode(row).unwrap()
                )
                .is_none()
        );
    }

    fn union_results(io: &Memory) -> Vec<Candidate> {
        io.output
            .values()
            .map(|raw| work::decode(raw).unwrap())
            .collect()
    }

    fn close_union(io: &mut Memory, cursor: &mut UnionCursor) {
        io.closed.insert(b"in/".to_vec());
        for _ in 0..100 {
            let done = step_union(io, cursor).unwrap();
            *cursor = work::decode(&work::encode(cursor).unwrap()).unwrap();
            if done {
                return;
            }
        }
        panic!("bounded fixture did not finish");
    }

    #[test]
    fn selections_preserve_repeats_gaps_scope_changes_and_open_end() {
        let mut io = Memory::default();
        let a = source(1, 11, "root");
        let b = source(1, 12, "delegated");
        add_selection(&mut io, &selector(0, Some(1)), vec![a.clone()], false);
        add_selection(&mut io, &selector(2, Some(1)), vec![a.clone()], false);
        add_selection(&mut io, &selector(3, None), vec![], false);
        add_selection(&mut io, &selector(5, Some(1)), vec![a.clone()], false);
        add_selection(&mut io, &selector(8, Some(1)), vec![b.clone()], false);
        let mut c = selection_cursor(10);
        close_selection(&mut io, &mut c);
        let rows = selection_results(&io);
        assert_eq!(
            rows.iter()
                .map(|r| (r.source_id, r.born, r.end))
                .collect::<Vec<_>>(),
            vec![(11, 0, 3), (11, 5, 8), (12, 8, OPEN_END)]
        );
        assert_eq!(io.finished, 1);
        assert!(step_selection(&mut io, &mut c).unwrap());
        assert_eq!(io.finished, 1);
        assert_eq!(c.progress()["complete"], json!(true));
        assert_eq!(
            io.authority_calls, 5,
            "authenticate every selector, including withdrawal, once"
        );
    }

    #[test]
    fn absent_evidence_keeps_logical_retirement_and_creation_does_not_select() {
        let mut io = Memory::default();
        let missing = selector(4, Some(8));
        add_selection(&mut io, &missing, vec![], true);
        let mut next = selector(9, Some(10));
        next.retired_revision = Some(json!(8));
        // Origin zero authenticates preexistence but birth remains selection 9.
        add_selection(&mut io, &next, vec![source(10, 1, "root")], false);
        let mut c = selection_cursor(9);
        close_selection(&mut io, &mut c);
        assert_eq!(selection_results(&io)[0].born, 9);
        assert_eq!(selection_results(&io)[0].end, OPEN_END);
        assert_eq!(selection_results(&io).len(), 1);

        let mut io = Memory::default();
        add_selection(&mut io, &missing, vec![], true);
        next.retired_revision = Some(json!(7));
        add_selection(&mut io, &next, vec![source(10, 1, "root")], false);
        let mut c = selection_cursor(9);
        consume_selection(&mut io, &mut c).unwrap();
        assert!(
            consume_selection(&mut io, &mut c)
                .unwrap_err()
                .contains("logical predecessor")
        );
    }

    #[test]
    fn selector_waits_without_closing_and_rejects_late_refill() {
        let mut io = Memory::default();
        let row = selector(5, Some(1));
        add_selection(&mut io, &row, vec![source(1, 1, "root")], false);
        let mut c = selection_cursor(9);
        consume_selection(&mut io, &mut c).unwrap();
        c = work::decode(&work::encode(&c).unwrap()).unwrap();
        assert!(!step_selection(&mut io, &mut c).unwrap());
        assert!(c.waiting && io.requested && io.output.is_empty());
        add_selection(&mut io, &row, vec![source(1, 1, "root")], false);
        assert!(
            step_selection(&mut io, &mut c)
                .unwrap_err()
                .contains("consumed frontier")
        );
    }

    #[test]
    fn selection_errors_do_not_treat_catalog_absence_as_withdrawal() {
        for typed in [false, true] {
            let mut io = Memory::default();
            let mut row = selector(0, Some(1));
            if typed {
                row.kind = "candidate".into();
            }
            add_selection(&mut io, &row, vec![], typed);
            let mut c = selection_cursor(1);
            assert!(
                consume_selection(&mut io, &mut c)
                    .unwrap_err()
                    .contains("absence proof")
            );
            assert!(io.output.is_empty());
        }
    }

    #[test]
    fn selection_validates_lanes_scope_source_identity_and_origin() {
        let row = selector(3, Some(1));
        for case in 0..5 {
            let mut io = Memory::default();
            let mut bad = row.clone();
            let mut sources = vec![source(1, 1, "root")];
            match case {
                0 => bad.lane = "root".into(),
                1 => sources[0].owner[4] = json!("other"),
                2 => sources[0].origin = 4,
                3 => {
                    let mut duplicate = sources[0].clone();
                    duplicate.source_id = 2;
                    sources.push(duplicate);
                }
                _ => sources[0].revision = json!(2),
            }
            add_selection(&mut io, &bad, sources, false);
            let mut c = selection_cursor(5);
            assert!(consume_selection(&mut io, &mut c).is_err(), "case {case}");
        }
    }

    #[test]
    fn many_scopes_spill_and_resume_one_membership_per_step() {
        let mut io = Memory::default();
        let sources = (1..=128)
            .map(|id| {
                let mut item = source(1, id, "root");
                item.owner[1] = json!(format!("mission-{id}"));
                item
            })
            .collect::<Vec<_>>();
        add_selection(&mut io, &selector(1, Some(1)), sources.clone(), false);
        // Repeated same revision must preserve each original birth while its
        // arbitrarily many scope memberships are processed in bounded units.
        add_selection(&mut io, &selector(3, Some(1)), sources, false);
        add_selection(&mut io, &selector(5, None), vec![], false);
        io.closed.insert(b"in/".to_vec());
        let mut c = selection_cursor(5);
        let mut complete = false;
        let mut max_cursor = 0;
        for _ in 0..1000 {
            let before = io.output.len();
            complete = step_selection(&mut io, &mut c).unwrap();
            assert!(io.output.len() <= before + 1);
            let saved = work::encode(&c).unwrap();
            max_cursor = max_cursor.max(saved.len());
            c = work::decode(&saved).unwrap();
            if complete {
                break;
            }
        }
        assert!(complete);
        assert!(
            max_cursor < 4096,
            "small fixture cursor must not contain 128 memberships"
        );
        let output = selection_results(&io);
        assert_eq!(output.len(), 128);
        assert!(output.iter().all(|row| row.born == 1 && row.end == 5));
        assert!(
            io.rows.is_empty(),
            "both membership generations are drained after EOF"
        );
    }

    #[test]
    fn selector_group_boundary_closes_previous_group_at_open_end() {
        let mut io = Memory::default();
        let first = selector(7, Some(1));
        add_selection(&mut io, &first, vec![source(1, 1, "root")], false);
        let mut second = selector(2, Some(3));
        second.identity = "next".into();
        let mut selected = source(3, 2, "root");
        selected.owner[4] = json!("next");
        add_selection(&mut io, &second, vec![selected], false);
        let mut c = selection_cursor(9);
        close_selection(&mut io, &mut c);
        let output = selection_results(&io);
        assert_eq!(
            output
                .iter()
                .map(|row| (row.source_id, row.born, row.end))
                .collect::<Vec<_>>(),
            vec![(1, 7, OPEN_END), (2, 2, OPEN_END)]
        );
    }

    #[test]
    fn selection_key_and_mid_scope_cancellation_are_checked() {
        let mut io = Memory::default();
        let row = selector(2, Some(1));
        add_selection(&mut io, &row, vec![source(1, 1, "root")], false);
        let mut c = selection_cursor(4);
        assert!(!step_selection(&mut io, &mut c).unwrap()); // admitted selector
        assert!(!step_selection(&mut io, &mut c).unwrap()); // one durable membership
        let before = work::encode(&c).unwrap();
        let rows_before = io.rows.clone();
        io.stopped = true;
        assert!(!step_selection(&mut io, &mut c).unwrap());
        assert_eq!(before, work::encode(&c).unwrap());
        assert_eq!(rows_before, io.rows);
        io.stopped = false;
        close_selection(&mut io, &mut c);
        assert_eq!(selection_results(&io)[0].born, 2);

        let mut io = Memory::default();
        io.rows.insert(
            full_key(b"in/", &selection_key(&selector(1, Some(1))).unwrap()).unwrap(),
            work::encode(&row).unwrap(),
        );
        let mut c = selection_cursor(4);
        assert!(
            step_selection(&mut io, &mut c)
                .unwrap_err()
                .contains("key/payload")
        );
    }

    #[test]
    fn exact_authority_rejects_forged_cut_for_selection_and_withdrawal() {
        for revision in [Some(1), None] {
            let mut io = Memory::default();
            let admitted = selector(1, revision);
            add_selection(&mut io, &admitted, vec![source(1, 1, "root")], false);
            io.rows.clear();
            let forged = selector(2, revision);
            let key = full_key(b"in/", &selection_key(&forged).unwrap()).unwrap();
            io.rows.insert(key.clone(), work::encode(&forged).unwrap());
            let mut c = selection_cursor(4);
            let before = work::encode(&c).unwrap();
            assert!(
                step_selection(&mut io, &mut c)
                    .unwrap_err()
                    .contains("exact normalized authority")
            );
            assert_eq!(before, work::encode(&c).unwrap());
            assert!(io.rows.contains_key(&key));
            assert!(io.output.is_empty());
            assert_eq!(io.authority_calls, 1);
        }
    }

    #[test]
    fn union_merges_containment_overlap_adjacency_but_not_gaps() {
        let mut io = Memory::default();
        for row in [
            lexical(0, 5),
            lexical(1, 3),
            lexical(4, 7),
            lexical(7, 8),
            lexical(9, OPEN_END),
        ] {
            add_candidate(&mut io, &row);
        }
        let mut c = UnionCursor::new(b"in/".to_vec(), b"out/".to_vec(), 10).unwrap();
        close_union(&mut io, &mut c);
        assert_eq!(
            union_results(&io),
            vec![lexical(0, 8), lexical(9, OPEN_END)]
        );
        assert!(step_union(&mut io, &mut c).unwrap());
        assert_eq!(io.finished, 1);
    }

    #[test]
    fn union_preserves_target_change_and_rejects_conflicting_overlap() {
        let mut io = Memory::default();
        for row in [head(0, 3, 1), head(3, 6, 2), head(6, OPEN_END, 2)] {
            add_candidate(&mut io, &row);
        }
        let mut c = UnionCursor::new(b"in/".to_vec(), b"out/".to_vec(), 6).unwrap();
        close_union(&mut io, &mut c);
        assert_eq!(
            union_results(&io),
            vec![head(0, 3, 1), head(3, OPEN_END, 2)]
        );

        let mut io = Memory::default();
        for row in [head(0, OPEN_END, 1), head(3, 6, 2)] {
            add_candidate(&mut io, &row);
        }
        let mut c = UnionCursor::new(b"in/".to_vec(), b"out/".to_vec(), 6).unwrap();
        assert!(!step_union(&mut io, &mut c).unwrap());
        assert!(
            step_union(&mut io, &mut c)
                .unwrap_err()
                .contains("conflicting values overlap")
        );
    }

    #[test]
    fn union_temporary_exhaustion_resume_and_frontier_are_not_eof() {
        let mut io = Memory::default();
        add_candidate(&mut io, &lexical(0, 3));
        let mut c = UnionCursor::new(b"in/".to_vec(), b"out/".to_vec(), 6).unwrap();
        assert!(!step_union(&mut io, &mut c).unwrap());
        assert!(!step_union(&mut io, &mut c).unwrap());
        assert!(c.waiting && io.output.is_empty());
        c = work::decode(&work::encode(&c).unwrap()).unwrap();
        add_candidate(&mut io, &lexical(3, 6));
        assert!(!step_union(&mut io, &mut c).unwrap());
        assert!(io.output.is_empty());
        add_candidate(&mut io, &lexical(1, 2));
        assert!(
            step_union(&mut io, &mut c)
                .unwrap_err()
                .contains("consumed frontier")
        );
    }

    #[test]
    fn candidate_shape_horizon_and_exact_key_are_checked() {
        for case in 0..7 {
            let mut row = head(0, OPEN_END, 1);
            match case {
                0 => row.value = None,
                1 => row.value.as_mut().unwrap()[4] = json!("wrong"),
                2 => row.value.as_mut().unwrap()[0] = json!("wrong"),
                3 => row.value.as_mut().unwrap()[5] = json!(-1),
                4 => row.born = 6,
                5 => row.end = 6,
                _ => {
                    row = lexical(0, 3);
                    row.value = head(0, 3, 1).value;
                }
            }
            let mut io = Memory::default();
            add_candidate(&mut io, &row);
            let mut c = UnionCursor::new(b"in/".to_vec(), b"out/".to_vec(), 5).unwrap();
            assert!(step_union(&mut io, &mut c).is_err(), "case {case}");
        }
        let mut io = Memory::default();
        io.rows.insert(
            full_key(b"in/", &candidate_key(&lexical(1, 3)).unwrap()).unwrap(),
            work::encode(&lexical(0, 3)).unwrap(),
        );
        let mut c = UnionCursor::new(b"in/".to_vec(), b"out/".to_vec(), 5).unwrap();
        assert!(
            step_union(&mut io, &mut c)
                .unwrap_err()
                .contains("key/payload")
        );
    }

    #[test]
    fn cancellation_preserves_unconsumed_work_and_empty_eof_is_idempotent() {
        let mut io = Memory::default();
        add_candidate(&mut io, &lexical(0, OPEN_END));
        let mut c = UnionCursor::new(b"in/".to_vec(), b"out/".to_vec(), 0).unwrap();
        let before = work::encode(&c).unwrap();
        io.stopped = true;
        assert!(!step_union(&mut io, &mut c).unwrap());
        assert_eq!(before, work::encode(&c).unwrap());
        assert_eq!(io.rows.len(), 1);
        let mut io = Memory::default();
        let mut c = selection_cursor(0);
        close_selection(&mut io, &mut c);
        assert!(io.output.is_empty());
        assert!(step_selection(&mut io, &mut c).unwrap());
        assert_eq!(io.finished, 1);
        assert!(UnionCursor::new(b"in/".to_vec(), b"in/sub/".to_vec(), 0).is_err());
        assert!(UnionCursor::new(b"in/".to_vec(), b"out/".to_vec(), OPEN_END).is_err());
    }
}
