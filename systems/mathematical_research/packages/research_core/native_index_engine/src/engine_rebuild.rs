//! Closed staged reduction from authenticated frozen sources to native indexes.
//!
//! This is a child of `engine`, not an alternative semantic implementation.
//! Core owns source custody, immutable run files, worker scheduling and signals.
//! Every call requires its destination transaction. It does not commit, publish,
//! compare, qualify or delete a retained database. Large values stay in bounded
//! binary queues; returned progress contains counters and references only.
use super::{Bind, Db, Result, model, pages};
use crate::bulk_assembly::{self as bulk, Budget, BulkIo, DictionaryContext};
use crate::native_blocks::{self as blocks, BlockIo};
use crate::sql::Statement;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::sync::{Arc, atomic::AtomicBool};
#[path = "engine_rebuild_io.rs"]
mod io;
#[path = "engine_rebuild_normalize.rs"]
mod normalize;
#[path = "engine_rebuild_source_sql.rs"]
mod source_sql;
#[path = "engine_rebuild_sources.rs"]
mod sources;
use io::ReductionIo;

fn failure(reason: &str, detail: &str) -> String {
    format!("native operation=rebuild_reduce reason={reason}; {detail}")
}

fn digest_bytes(value: &str) -> Result<[u8; 32]> {
    if value.len() != 64
        || value
            .bytes()
            .any(|b| !b.is_ascii_digit() && !(b'a'..=b'f').contains(&b))
    {
        return Err(failure(
            "invalid_format",
            "rebuild digest is not canonical SHA256",
        ));
    }
    let mut result = [0; 32];
    for (index, pair) in value.as_bytes().chunks_exact(2).enumerate() {
        let digit = |b: u8| if b <= b'9' { b - b'0' } else { b - b'a' + 10 };
        result[index] = digit(pair[0]) * 16 + digit(pair[1]);
    }
    Ok(result)
}
fn digest_text(value: &[u8]) -> String {
    value.iter().map(|v| format!("{v:02x}")).collect()
}
fn increment(value: &mut u64) -> Result<()> {
    *value = value.checked_add(1).ok_or("rebuild counter overflow")?;
    Ok(())
}

/// Construction-only mapping tables. No complete field/source payload is copied
/// from the working database into these tables. Dropping them is a separately
/// controlled closure operation after the retained serving manifest is ready.
fn prepare(db: Db) -> Result<()> {
    if !db.in_transaction() {
        return Err(failure(
            "invalid_cursor",
            "rebuild preparation requires caller transaction",
        ));
    }
    for sql in [
        "CREATE TABLE main.rhx_rebuild_fields(source_id INTEGER NOT NULL,field_no INTEGER NOT NULL,digest TEXT NOT NULL,PRIMARY KEY(source_id,field_no)) WITHOUT ROWID",
        "CREATE TABLE main.rhx_rebuild_sources(source_id INTEGER PRIMARY KEY,digest TEXT NOT NULL)",
        "CREATE TABLE main.rhx_rebuild_lifetimes(source_id INTEGER NOT NULL,born INTEGER NOT NULL,end BLOB NOT NULL,PRIMARY KEY(source_id,born)) WITHOUT ROWID",
        "CREATE TABLE main.rhx_rebuild_json(source_id INTEGER PRIMARY KEY,reference BLOB NOT NULL,receipt BLOB NOT NULL)",
    ] {
        db.execute(sql, &[])?;
    }
    Ok(())
}

/// Project already-authenticated actual selection tables into one external
/// sortable stream. This is not an inference from origins or last revisions.
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct SelectorCursor {
    phase: u8,
    kind: String,
    identity: String,
    lane: String,
    cut: u64,
    rows: u64,
    complete: bool,
}
fn step_selector(io: &mut ReductionIo<'_>, c: &mut SelectorCursor) -> Result<bool> {
    if c.complete {
        return Ok(true);
    }
    let capture = c.phase == 2;
    let sql = match c.phase {
        0 => {
            "SELECT kind,identity,project_commit,revision FROM rebuild_source.rebuild_source_selection WHERE (kind,identity,project_commit)>(?,?,?) ORDER BY kind,identity,project_commit LIMIT 1"
        }
        1 => {
            "SELECT kind,identity,project_commit,revision FROM rebuild_source.rebuild_source_retirement WHERE (kind,identity,project_commit)>(?,?,?) ORDER BY kind,identity,project_commit LIMIT 1"
        }
        2 => {
            "SELECT kind,identity,project_commit,revision,variant FROM rebuild_source.rebuild_source_capture_selection WHERE (kind,identity,variant,project_commit)>(?,?,?,?) ORDER BY kind,identity,variant,project_commit LIMIT 1"
        }
        _ => return Err("selector projection phase differs".into()),
    };
    let binds = if capture {
        vec![
            Bind::Text(&c.kind),
            Bind::Text(&c.identity),
            Bind::Text(&c.lane),
            Bind::Int(c.cut),
        ]
    } else {
        vec![
            Bind::Text(&c.kind),
            Bind::Text(&c.identity),
            Bind::Int(c.cut),
        ]
    };
    let mut q = io.db.prepare(sql, &binds)?;
    if !q.step()? {
        c.phase += 1;
        c.kind.clear();
        c.identity.clear();
        c.lane.clear();
        c.cut = 0;
        if c.phase == 3 {
            io.finish_stream(b"selections/")?;
            c.complete = true;
        }
        return Ok(c.complete);
    }
    let revision = json!(q.integer(3)?);
    let row = crate::bulk_history::Selection {
        kind: q.text(0)?,
        identity: q.text(1)?,
        cut: q.integer(2)?,
        lane: if capture { q.text(4)? } else { String::new() },
        revision: if c.phase == 1 {
            None
        } else {
            Some(revision.clone())
        },
        retired_revision: if c.phase == 1 { Some(revision) } else { None },
    };
    io.emit_stream(
        b"selections/",
        &crate::bulk_history::selection_key(&row)?,
        &bulk::encode(&row)?,
    )?;
    c.kind = row.kind;
    c.identity = row.identity;
    c.lane = row.lane;
    c.cut = row.cut;
    increment(&mut c.rows)?;
    Ok(false)
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct JsonCursor {
    source_id: u64,
    total: u64,
    digest: String,
    offset: u64,
    selectors: Value,
    builder: blocks::JsonBuilder,
    reference: Option<blocks::JsonValueRef>,
    checkpoint: Option<crate::native_json::CaptureCheckpoint>,
    complete: bool,
}
impl JsonCursor {
    fn new(db: Db, source_id: u64) -> Result<Self> {
        let mut q=db.prepare("SELECT f.byte_count,f.sha256,g.capture_json,typeof(f.byte_count),typeof(f.sha256),typeof(g.capture_json),typeof(f.utf8),length(f.utf8) FROM rebuild_source.rebuild_source_field f JOIN rebuild_source.rebuild_source_group g ON g.descriptor_source_id=f.source_id WHERE f.source_id=? AND f.field_no=2",
            &[Bind::Int(source_id)])?;
        if !q.step()? {
            return Err(failure(
                "invalid_source",
                "Capture descriptor source absent",
            ));
        }
        if q.text(3)? != "integer"
            || q.text(4)? != "text"
            || q.text(5)? != "text"
            || q.text(6)? != "blob"
        {
            return Err(failure(
                "invalid_source",
                "Capture descriptor metadata or retained raw field type differs",
            ));
        }
        let total = q
            .integer(0)
            .map_err(|_| failure("invalid_source", "Capture descriptor byte count is invalid"))?;
        if total == 0 || q.integer(7)? != total {
            return Err(failure(
                "invalid_source",
                "Capture retained raw descriptor byte extent differs",
            ));
        }
        let digest = q.text(1).map_err(|_| {
            failure(
                "invalid_source",
                "Capture descriptor source digest is invalid",
            )
        })?;
        digest_bytes(&digest).map_err(|_| {
            failure(
                "invalid_source",
                "Capture descriptor source digest is invalid",
            )
        })?;
        let selectors = q
            .text(2)
            .and_then(|raw| crate::strict_json::value(raw.as_bytes()))
            .map_err(|_| {
                failure(
                    "invalid_source",
                    "Capture descriptor selector metadata is invalid",
                )
            })?;
        if q.step()? {
            return Err(failure(
                "invalid_source",
                "Capture descriptor source has multiple group bindings",
            ));
        }
        Ok(Self {
            source_id,
            total,
            digest,
            offset: 0,
            selectors,
            builder: blocks::JsonBuilder::default(),
            reference: None,
            checkpoint: None,
            complete: false,
        })
    }
    fn progress(&self) -> Value {
        json!({"kind":"json","source":self.source_id,"bytes":self.offset,
        "total_bytes":self.total,"validation_bytes":self.checkpoint.as_ref().map(|c|c.offset),"complete":self.complete})
    }
}
fn step_json(io: &mut ReductionIo<'_>, c: &mut JsonCursor) -> Result<bool> {
    if c.complete {
        return Ok(true);
    }
    if c.offset < c.total {
        let take = (c.total - c.offset).min(blocks::CHUNK_BYTES as u64);
        let mut q=io.db.prepare("SELECT substr(utf8,?,?),typeof(utf8),length(utf8) FROM rebuild_source.rebuild_source_field WHERE source_id=? AND field_no=2",
            &[Bind::Int(c.offset+1),Bind::Int(take),Bind::Int(c.source_id)])?;
        if !q.step()? {
            return Err(failure(
                "invalid_source",
                "Capture raw descriptor field disappeared",
            ));
        }
        // This is the original authenticated descriptor, never its folded
        // lexical projection. NULL/released or coerced text is not usable input.
        if q.text(1)? != "blob" || q.integer(2)? != c.total {
            return Err(failure(
                "invalid_source",
                "Capture retained raw descriptor type or byte extent differs",
            ));
        }
        let bytes = q.blob(0).map_err(|_| {
            failure(
                "invalid_source",
                "Capture raw descriptor slice is not a BLOB",
            )
        })?;
        if bytes.len() as u64 != take {
            return Err(failure(
                "invalid_source",
                "Capture raw descriptor byte extent changed",
            ));
        }
        c.builder.append(io, c.offset, &bytes)?;
        c.offset += take;
        return Ok(false);
    }
    if c.reference.is_none() {
        let reference = c.builder.finish(io)?;
        if reference.utf8_bytes != c.total || reference.sha256 != c.digest {
            return Err(failure(
                "invalid_source",
                "constructed Capture descriptor differs from authenticated raw field",
            ));
        }
        c.reference = Some(reference);
        return Ok(false);
    }
    let reference = c.reference.as_ref().unwrap();
    let result = crate::native_json::validate_capture_step(
        io,
        reference,
        &c.selectors,
        c.checkpoint.as_ref(),
        blocks::CHUNK_BYTES,
    )?;
    c.checkpoint = Some(result.checkpoint);
    if let Some(receipt) = result.receipt {
        receipt.check(reference, &c.selectors)?;
        io.db.execute_exact(
            "INSERT INTO main.rhx_rebuild_json(source_id,reference,receipt) VALUES(?,?,?)",
            &[
                Bind::Int(c.source_id),
                Bind::Blob(&bulk::encode(reference)?),
                Bind::Blob(&bulk::encode(&receipt)?),
            ],
            1,
        )?;
        c.complete = true;
    }
    Ok(c.complete)
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct CandidateCursor {
    input_prefix: Vec<u8>,
    horizon: u64,
    after: Option<Vec<u8>>,
    rows: u64,
    complete: bool,
    /// None discovers the canonical dictionaries. Some resolves those exact
    /// completed authenticated maps to compact temporal leaves.
    context: Option<DictionaryContext>,
}
fn step_candidate(io: &mut ReductionIo<'_>, c: &mut CandidateCursor) -> Result<bool> {
    if c.complete {
        return Ok(true);
    }
    let Some((key, value)) = io.next_work(&c.input_prefix, None)? else {
        if !io.stream_finished(&c.input_prefix)? {
            io.request_input(&c.input_prefix);
            return Ok(false);
        }
        for stream in if c.context.is_some() {
            vec![b"leaves/".as_slice()]
        } else {
            vec![
                b"dictionary/owner/".as_slice(),
                b"dictionary/target/",
                b"dictionary/term/",
                b"candidates/",
            ]
        } {
            io.finish_stream(stream)?;
        }
        c.complete = true;
        return Ok(true);
    };
    if c.after.as_ref().is_some_and(|previous| key <= *previous) {
        return Err("candidate refill replayed consumed key".into());
    }
    let row: crate::bulk_history::Candidate = bulk::decode(&value)?;
    crate::bulk_history::validate_candidate(&row, c.horizon)?;
    if key[c.input_prefix.len()..] != crate::bulk_history::candidate_key(&row)? {
        return Err("candidate key differs from interval".into());
    }
    let term = model::encode_key(&row.term)?;
    let owner = model::encode_key(&[json!(row.owner)])?;
    let owner_digest = crate::temporal::owner_key_digest(&owner);
    let target = row
        .value
        .as_ref()
        .map(|v| model::encode_key(v))
        .transpose()?;
    if let Some(context) = &c.context {
        let id = pages::get(io, context.terms.as_ref(), &term)?
            .ok_or("candidate term absent from dictionary")?;
        let term_id = u64::from_be_bytes(
            id.as_slice()
                .try_into()
                .map_err(|_| "term ID width differs")?,
        );
        context
            .compact
            .validate_term(io, context.terms.as_ref(), term_id)?;
        let owner_id = context.compact.owner_id(io, &owner_digest)?;
        if context
            .compact
            .owner_bytes(io, context.owner_keys.as_ref(), owner_id)?
            != owner
        {
            return Err("candidate owner dictionary differs".into());
        }
        let value = if let Some(target) = target {
            let digest = digest_bytes(&model::digest(&target))?;
            let id = context
                .compact
                .value_id(io, context.terms.as_ref(), term_id, &digest)?;
            if context.compact.value_hash(
                io,
                context.terms.as_ref(),
                context.targets.as_ref(),
                term_id,
                id,
            )? != digest
            {
                return Err("candidate target dictionary differs".into());
            }
            id
        } else {
            crate::temporal_codec::ValueId(1)
        };
        context.compact.value_hash(
            io,
            context.terms.as_ref(),
            context.targets.as_ref(),
            term_id,
            value,
        )?;
        let leaf = crate::temporal_codec::Leaf {
            key: crate::temporal_codec::Key {
                term: term_id,
                owner: owner_id,
            },
            born: row.born,
            end: row.end,
            value,
        };
        io.emit_stream(
            b"leaves/",
            &key[c.input_prefix.len()..],
            &bulk::encode(&leaf)?,
        )?;
    } else {
        let head = row.term.first().and_then(Value::as_str) == Some("head");
        if head != target.is_some() {
            return Err("candidate term/value kind differs".into());
        }
        io.emit_stream(b"dictionary/owner/", &owner, &owner_digest)?;
        io.emit_stream(b"dictionary/term/", &term, &[if head { 0 } else { 1 }])?;
        if let Some(target) = target {
            io.emit_stream(
                b"dictionary/target/",
                &target,
                &digest_bytes(&model::digest(&target))?,
            )?;
        }
        io.emit_stream(b"candidates/", &key[c.input_prefix.len()..], &value)?;
    }
    io.remove_work(&key)?;
    c.after = Some(key);
    increment(&mut c.rows)?;
    Ok(false)
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct ReferenceCursor {
    input_prefix: Vec<u8>,
    after: Option<Vec<u8>>,
    digest: Option<String>,
    count: u64,
    rows: u64,
    blobs: u64,
    complete: bool,
}
fn flush_reference(io: &mut ReductionIo<'_>, c: &mut ReferenceCursor) -> Result<()> {
    if let Some(digest) = c.digest.take() {
        // Existence/digest was authenticated on write; final graph coverage is
        // separately qualified, never replaced by this count reduction.
        let mut q = io.db.prepare(
            "SELECT 1 FROM main.rhx_index_blobs WHERE digest=?",
            &[Bind::Text(&digest)],
        )?;
        if !q.step()? {
            return Err("reference targets absent immutable body".into());
        }
        io.db.execute_exact(
            "INSERT INTO main.rhx_index_blob_refs(digest,refs) VALUES(?,?)",
            &[Bind::Text(&digest), Bind::Int(c.count)],
            1,
        )?;
        increment(&mut c.blobs)?;
        c.count = 0;
    }
    Ok(())
}
fn step_reference(io: &mut ReductionIo<'_>, c: &mut ReferenceCursor) -> Result<bool> {
    if c.complete {
        return Ok(true);
    }
    let Some((key, value)) = io.next_work(&c.input_prefix, None)? else {
        if !io.stream_finished(&c.input_prefix)? {
            io.request_input(&c.input_prefix);
            return Ok(false);
        }
        flush_reference(io, c)?;
        c.complete = true;
        return Ok(true);
    };
    if c.after.as_ref().is_some_and(|p| key <= *p)
        || key.len() <= c.input_prefix.len() + 32
        || value != 1u64.to_be_bytes()
    {
        return Err("reference stream key/value/replay differs".into());
    }
    let digest = digest_text(&key[c.input_prefix.len()..c.input_prefix.len() + 32]);
    if c.digest.as_ref().is_some_and(|old| old != &digest) {
        flush_reference(io, c)?;
        return Ok(false);
    }
    c.digest = Some(digest);
    increment(&mut c.count)?;
    increment(&mut c.rows)?;
    io.remove_work(&key)?;
    c.after = Some(key);
    Ok(false)
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum State {
    Selectors {
        cursor: SelectorCursor,
    },
    Field {
        cursor: crate::rebuild_fields::Cursor,
        recorded: bool,
    },
    Json {
        cursor: JsonCursor,
    },
    Selection {
        cursor: crate::bulk_history::SelectionCursor,
    },
    Union {
        cursor: crate::bulk_history::UnionCursor,
    },
    Dictionary {
        dictionary_kind: crate::bulk_dictionary::DictionaryKind,
        cursor: crate::bulk_dictionary::DictionaryCursor,
    },
    Candidate {
        cursor: CandidateCursor,
    },
    References {
        cursor: ReferenceCursor,
    },
    Source {
        cursor: sources::SourceCursor,
    },
    Fact {
        cursor: sources::FactCursor,
    },
    Lifetime {
        cursor: sources::LifetimeCursor,
    },
    Endpoint {
        cursor: sources::EndpointCursor,
    },
    RetainedEvents {
        cursor: sources::RetainedEventsCursor,
    },
    Normalize {
        cursor: normalize::Cursor,
    },
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Envelope {
    profile: String,
    state: State,
}
impl bulk::CursorState for Envelope {}
#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum Initialization {
    Selectors,
    Field {
        field: crate::rebuild_fields::FieldBinding,
    },
    Json {
        source_id: u64,
    },
    Selection {
        input_prefix: Vec<u8>,
        output_prefix: Vec<u8>,
        work_prefix: Vec<u8>,
        horizon: u64,
    },
    Union {
        input_prefix: Vec<u8>,
        output_prefix: Vec<u8>,
        horizon: u64,
    },
    Dictionary {
        input_prefix: Vec<u8>,
        output_prefix: Vec<u8>,
        dictionary_kind: crate::bulk_dictionary::DictionaryKind,
    },
    Candidate {
        input_prefix: Vec<u8>,
        horizon: u64,
        context: Option<DictionaryContext>,
    },
    References {
        input_prefix: Vec<u8>,
    },
    Source,
    Fact {
        input_prefix: Vec<u8>,
        horizon: u64,
    },
    Lifetime {
        input_prefix: Vec<u8>,
        horizon: u64,
    },
    Endpoint,
    RetainedEvents {
        input_prefix: Vec<u8>,
    },
    Normalize {
        source_scope: Vec<u8>,
        stream: Vec<u8>,
        duplicate_policy: crate::bulk_merge::DuplicatePolicy,
    },
}
#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "snake_case", deny_unknown_fields)]
enum Request {
    Prepare,
    Initialize {
        scope: Vec<u8>,
        binding: [u8; 32],
        initialization: Initialization,
    },
    Step {
        scope: Vec<u8>,
        binding: [u8; 32],
        budget: Budget,
    },
    Inspect {
        scope: Vec<u8>,
        binding: [u8; 32],
    },
}
fn progress(state: &State) -> Value {
    match state {
        State::Selectors { cursor } => {
            json!({"kind":"selectors","phase":cursor.phase,"rows":cursor.rows,"complete":cursor.complete})
        }
        State::Field { cursor, recorded } => {
            json!({"kind":"field","field":cursor.progress(),"recorded":recorded})
        }
        State::Json { cursor } => cursor.progress(),
        State::Selection { cursor } => cursor.progress(),
        State::Union { cursor } => cursor.progress(),
        State::Dictionary {
            dictionary_kind,
            cursor,
        } => {
            json!({"kind":"dictionary","dictionary_kind":dictionary_kind,"rows":cursor.input_consumed,"unique":cursor.unique_records,"next_id":cursor.next_id,"complete":cursor.complete,"waiting":cursor.waiting})
        }
        State::Candidate { cursor } => {
            json!({"kind":"candidate","resolve":cursor.context.is_some(),"rows":cursor.rows,"complete":cursor.complete})
        }
        State::References { cursor } => {
            json!({"kind":"references","rows":cursor.rows,"blobs":cursor.blobs,"complete":cursor.complete})
        }
        State::Source { cursor } => cursor.progress(),
        State::Fact { cursor } => cursor.progress(),
        State::Lifetime { cursor } => cursor.progress(),
        State::Endpoint { cursor } => cursor.progress(),
        State::RetainedEvents { cursor } => cursor.progress(),
        State::Normalize { cursor } => cursor.progress(),
    }
}
pub(super) fn dispatch(
    db: Db,
    configured_profile: &str,
    page_format: pages::PageFormat,
    configured_casefold: &str,
    request: Value,
    assembly: Option<crate::bulk_packed::Shared>,
) -> Result<Value> {
    if !db.in_transaction() || configured_profile.is_empty() {
        return Err(failure(
            "binding_mismatch",
            "native rebuild requires bound profile and caller transaction",
        ));
    }
    let request: Request = serde_json::from_value(request)
        .map_err(|_| failure("invalid_format", "rebuild request shape differs"))?;
    match request {
        Request::Prepare => {
            prepare(db)?;
            Ok(json!({"prepared":true}))
        }
        Request::Initialize {
            scope,
            binding,
            initialization,
        } => {
            let state = match initialization {
                Initialization::Selectors => State::Selectors {
                    cursor: SelectorCursor::default(),
                },
                Initialization::Field { field } => {
                    if assembly.is_none() {
                        return Err(failure(
                            "resource_budget",
                            "sorted field requires configured assembly memory",
                        ));
                    }
                    let mut q=db.prepare("SELECT byte_count,sha256 FROM rebuild_source.rebuild_source_field WHERE source_id=? AND field_no=?",&[Bind::Int(field.source),Bind::Int(field.field as u64)])?;
                    if !q.step()?
                        || q.integer(0)? != field.raw_bytes
                        || digest_bytes(&q.text(1)?)? != field.raw_digest
                        || field.build != binding
                        || field.casefold != digest_bytes(configured_casefold)?
                    {
                        return Err(failure(
                            "binding_mismatch",
                            "field initialization differs from admitted source/job",
                        ));
                    }
                    crate::bulk_packed::output_mode(db, &scope, crate::rebuild_fields::FACTS)?;
                    State::Field {
                        cursor: crate::rebuild_fields::new(field)?,
                        recorded: false,
                    }
                }
                Initialization::Json { source_id } => State::Json {
                    cursor: JsonCursor::new(db, source_id)?,
                },
                Initialization::Selection {
                    input_prefix,
                    output_prefix,
                    work_prefix,
                    horizon,
                } => State::Selection {
                    cursor: crate::bulk_history::SelectionCursor::new(
                        input_prefix,
                        output_prefix,
                        work_prefix,
                        horizon,
                    )?,
                },
                Initialization::Union {
                    input_prefix,
                    output_prefix,
                    horizon,
                } => State::Union {
                    cursor: crate::bulk_history::UnionCursor::new(
                        input_prefix,
                        output_prefix,
                        horizon,
                    )?,
                },
                Initialization::Dictionary {
                    input_prefix,
                    output_prefix,
                    dictionary_kind,
                } => State::Dictionary {
                    dictionary_kind,
                    cursor: crate::bulk_dictionary::DictionaryCursor::new(
                        input_prefix,
                        output_prefix,
                        dictionary_kind,
                    ),
                },
                Initialization::Candidate {
                    input_prefix,
                    horizon,
                    context,
                } => {
                    if let Some(c) = &context {
                        c.compact.check()?;
                    }
                    State::Candidate {
                        cursor: CandidateCursor {
                            input_prefix,
                            horizon,
                            after: None,
                            rows: 0,
                            complete: false,
                            context,
                        },
                    }
                }
                Initialization::References { input_prefix } => State::References {
                    cursor: ReferenceCursor {
                        input_prefix,
                        after: None,
                        digest: None,
                        count: 0,
                        rows: 0,
                        blobs: 0,
                        complete: false,
                    },
                },
                Initialization::Source => State::Source {
                    cursor: sources::SourceCursor::default(),
                },
                Initialization::Fact {
                    input_prefix,
                    horizon,
                } => State::Fact {
                    cursor: sources::FactCursor::new(input_prefix, horizon)?,
                },
                Initialization::Lifetime {
                    input_prefix,
                    horizon,
                } => State::Lifetime {
                    cursor: sources::LifetimeCursor::new(input_prefix, horizon)?,
                },
                Initialization::Endpoint => State::Endpoint {
                    cursor: sources::EndpointCursor::default(),
                },
                Initialization::RetainedEvents { input_prefix } => State::RetainedEvents {
                    cursor: sources::RetainedEventsCursor::new(input_prefix)?,
                },
                Initialization::Normalize {
                    source_scope,
                    stream,
                    duplicate_policy,
                } => State::Normalize {
                    cursor: normalize::Cursor::new(
                        db,
                        source_scope,
                        &scope,
                        stream,
                        duplicate_policy,
                    )?,
                },
            };
            let envelope = Envelope {
                profile: configured_profile.into(),
                state,
            };
            bulk::initialize_cursor(db, &scope, &binding, &envelope, assembly.as_ref())?;
            Ok(progress(&envelope.state))
        }
        Request::Inspect { scope, binding } => {
            if let Some(assembly) = &assembly {
                crate::bulk_packed::cursor_charge(db, &scope, assembly)?;
            }
            let envelope: Envelope = bulk::read_cursor(db, &scope, &binding)?;
            if envelope.profile != configured_profile {
                return Err(failure(
                    "binding_mismatch",
                    "rebuild resume profile changed",
                ));
            }
            Ok(progress(&envelope.state))
        }
        Request::Step {
            scope,
            binding,
            budget,
        } => {
            if let Some(assembly) = &assembly {
                crate::bulk_packed::cursor_charge(db, &scope, assembly)?;
            }
            let mut envelope: Envelope = bulk::read_cursor(db, &scope, &binding)?;
            if envelope.profile != configured_profile {
                return Err(failure(
                    "binding_mismatch",
                    "rebuild resume profile changed",
                ));
            }
            let cancel = AtomicBool::new(false);
            // Output normalization owns only bounded destination/source queues.
            // It must not prepare the scientific-source attachment statements
            // required by the field/content/history reductions below.
            if let State::Normalize { cursor } = &mut envelope.state {
                if cursor.destination_scope() != scope.as_slice() {
                    return Err(failure(
                        "binding_mismatch",
                        "normalizer destination differs from bound scope",
                    ));
                }
                let mut io =
                    bulk::SqlBulkIo::new(db, &scope, &cancel)?
                        .with_page_format(page_format).with_packed(assembly.clone())?;
                io.set_output_limit(budget.max_output_bytes)?;
                let report = budget.run(&mut io, |io| normalize::step(db, io, cursor))?;
                let needed = io.requested_input.clone();
                io.flush_packed()?;
                drop(io);
                bulk::write_cursor(db, &scope, &binding, &envelope, assembly.as_ref())?;
                return Ok(
                    json!({"step":report,"input_needed":needed,"state":progress(&envelope.state),"next_page":bulk::next_page(db)?}),
                );
            }
            let mut io = ReductionIo::new(
                db,
                page_format,
                &scope,
                &cancel,
                budget.max_output_bytes,
                assembly.clone(),
            )?;
            match &envelope.state {
                State::Field { cursor, .. } => {
                    let mut expected = cursor.binding.clone();
                    let mut q=db.prepare("SELECT byte_count,sha256 FROM rebuild_source.rebuild_source_field WHERE source_id=? AND field_no=?",&[Bind::Int(expected.source),Bind::Int(expected.field as u64)])?;
                    if !q.step()? {
                        return Err(failure("invalid_source", "resumed field source absent"));
                    }
                    expected.raw_bytes = q.integer(0)?;
                    expected.raw_digest = digest_bytes(&q.text(1)?)?;
                    expected.build = binding;
                    expected.casefold = digest_bytes(configured_casefold)?;
                    crate::rebuild_fields::validate(&mut io, cursor, &expected)?;
                }
                State::Json { cursor } => {
                    if cursor.reference.is_none() {
                        cursor.builder.validate(&mut io)?;
                    }
                    if cursor.offset > cursor.total {
                        return Err(failure(
                            "invalid_cursor",
                            "JSON resume offset exceeds admitted extent",
                        ));
                    }
                }
                _ => {}
            }
            let report = budget.run(&mut io, |io| match &mut envelope.state {
                State::Selectors { cursor } => step_selector(io, cursor),
                State::Field { cursor, recorded } => {
                    let complete = crate::rebuild_fields::step(io, cursor)?;
                    if complete && !*recorded {
                        io.record_field(cursor)?;
                        *recorded = true;
                    }
                    Ok(complete)
                }
                State::Json { cursor } => step_json(io, cursor),
                State::Selection { cursor } => crate::bulk_history::step_selection(io, cursor),
                State::Union { cursor } => crate::bulk_history::step_union(io, cursor),
                State::Dictionary { cursor, .. } => crate::bulk_dictionary::step(io, cursor),
                State::Candidate { cursor } => step_candidate(io, cursor),
                State::References { cursor } => step_reference(io, cursor),
                State::Source { cursor } => sources::step_source(io, cursor),
                State::Fact { cursor } => sources::step_fact(io, cursor),
                State::Lifetime { cursor } => sources::step_lifetime(io, cursor),
                State::Endpoint { cursor } => sources::step_endpoint(io, cursor),
                State::RetainedEvents { cursor } => sources::step_retained_events(io, cursor),
                State::Normalize { .. } => Err(failure(
                    "invalid_cursor",
                    "normalizer reached scientific-source reduction dispatch",
                )),
            })?;
            let needed = io.raw.requested_input.clone();
            // Each emitting component owns a distinct scope. Core combines all
            // closed reference streams only after every content producer ends.
            if report.completed
                && matches!(
                    &envelope.state,
                    State::Field { .. } | State::Json { .. } | State::Source { .. }
                )
            {
                io.finish_stream(b"references/")?;
            }
            io.raw.flush_packed()?;
            drop(io);
            bulk::write_cursor(db, &scope, &binding, &envelope, assembly.as_ref())?;
            Ok(
                json!({"step":report,"input_needed":needed,"state":progress(&envelope.state),"next_page":bulk::next_page(db)?}),
            )
        }
    }
}

pub(super) struct DictionaryCompletion {
    pub kind: crate::bulk_dictionary::DictionaryKind,
    pub next_id: u64,
    pub unique_records: u64,
}
pub(super) enum ReductionCompletion {
    Source { sources: u64 },
    Endpoints { sources: u64 },
    References { blobs: u64 },
}
fn completed_envelope(
    db: Db,
    profile: &str,
    scope: &[u8],
    binding: &[u8; 32],
    assembly: Option<&crate::bulk_packed::Shared>,
) -> Result<Envelope> {
    if let Some(assembly) = assembly {
        crate::bulk_packed::cursor_charge(db, scope, assembly)?;
    }
    let envelope: Envelope = bulk::read_cursor(db, scope, binding)?;
    if envelope.profile != profile {
        return Err("completed reduction profile differs".into());
    }
    for table in [
        "rhx_bulk_work",
        "rhx_bulk_output",
        "rhx_bulk_packed_input",
        "rhx_bulk_packed_output",
    ] {
        let mut q = db.prepare(
            &format!("SELECT 1 FROM main.{table} WHERE scope=? LIMIT 1"),
            &[Bind::Blob(scope)],
        )?;
        if q.step()? {
            return Err("completed reduction retains pending work/output".into());
        }
    }
    Ok(envelope)
}
pub(super) fn completed_dictionary(
    db: Db,
    profile: &str,
    scope: &[u8],
    binding: &[u8; 32],
    assembly: Option<&crate::bulk_packed::Shared>,
) -> Result<DictionaryCompletion> {
    match completed_envelope(db, profile, scope, binding, assembly)?.state {
        State::Dictionary {
            dictionary_kind,
            cursor,
        } if cursor.complete => Ok(DictionaryCompletion {
            kind: dictionary_kind,
            next_id: cursor.next_id,
            unique_records: cursor.unique_records,
        }),
        _ => Err("component is not a completed dictionary reduction".into()),
    }
}
pub(super) fn completed_reduction(
    db: Db,
    profile: &str,
    scope: &[u8],
    binding: &[u8; 32],
    assembly: Option<&crate::bulk_packed::Shared>,
) -> Result<ReductionCompletion> {
    match completed_envelope(db, profile, scope, binding, assembly)?.state {
        State::Source { cursor } => Ok(ReductionCompletion::Source {
            sources: cursor.completion().ok_or("source reduction incomplete")?,
        }),
        State::Endpoint { cursor } => Ok(ReductionCompletion::Endpoints {
            sources: cursor.completion().ok_or("endpoint closure incomplete")?,
        }),
        State::References { cursor } if cursor.complete => Ok(ReductionCompletion::References {
            blobs: cursor.blobs,
        }),
        _ => Err("component is not a completed source/endpoint/reference reduction".into()),
    }
}
