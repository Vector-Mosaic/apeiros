//! Framed ordinary-save content preparation, owned by the existing Stage.
//!
//! The Store owns the outer transaction, its journal and final publication. This
//! driver never commits, starts another Stage, uses retained-builder tables, or
//! accepts prepared digests/validation receipts from its caller. It is bounded
//! within an atomic save, NOT a cross-failure resumable long-running operation.
//! State's dispatcher binds every call to the exact previous descriptor/token,
//! poisons Stage on any failure inside that native invocation, and forbids
//! finalization until `done()`. SQL errors rejected before the callback still
//! require caller rollback; they cannot be observed by this Rust driver.
use super::*;
use crate::bulk_prepare::{self, FoldCursor, PrepareJob};
use crate::{native_blocks as blocks, native_fields as fields, native_json};
use std::sync::atomic::AtomicBool;

const GRAMS: &[u8] = b"save.content.grams";
const SOURCES: &[u8] = b"save.content.sources";
const ACTIONS: &[u8] = b"save.content.actions";
const FIELDS: [&str; 4] = ["content", "id", "relationships", "title"];
const SQL_BATCH: usize = 128;
const MAX_STEP: usize = 4096;
const PREP_MEMORY: usize = 8 * 1024 * 1024;
const RAW_CHUNK: usize = 64 * 1024;

fn fail(reason: &str, detail: &str) -> String {
    // Callers pass only static, closed explanations; never source/header bytes.
    format!("native operation=save_content reason={reason}; {detail}")
}

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "snake_case", deny_unknown_fields)]
enum Control {
    Begin {
        store_cut: Value,
        pending_capture_projection: bool,
    },
    SourceBegin {
        source: u64,
        native_header: Value,
    },
    FieldBegin {
        variant: String,
        field: String,
    },
    FieldChunk {
        offset: u64,
        final_chunk: bool,
    },
    FieldStep {
        budget: usize,
    },
    SourceFinish,
    ScopeAction {
        source: u64,
        scope_action: String,
    },
    Finish,
    ApplyStep {
        budget: usize,
    },
}

fn control(value: &Value, chunk: &[u8]) -> Result<Control> {
    let result: Control = serde_json::from_value(value.clone())
        .map_err(|_| fail("invalid_format", "closed control shape differs"))?;
    // Internally tagged unit variants must be closed too; do not depend on a
    // deserializer's handling of ignored payload beside a unit tag.
    if matches!(result, Control::SourceFinish | Control::Finish)
        && value.as_object().is_none_or(|object| object.len() != 1)
    {
        return Err(fail("invalid_format", "unit control has extra fields"));
    }
    if !matches!(result, Control::FieldChunk { .. }) && !chunk.is_empty() {
        return Err(fail("invalid_format", "only field_chunk accepts bytes"));
    }
    Ok(result)
}

fn step_budget(budget: usize) -> Result<usize> {
    if !(1..=MAX_STEP).contains(&budget) {
        return Err(fail("resource_budget", "step budget must be 1..4096"));
    }
    Ok(budget)
}

/// Bound the simultaneous raw/folded/occurrence allocation using the actual
/// admitted Unicode mapping, not a guessed expansion factor. The bound is a
/// transport/working-memory limit, never a limit on total scientific text.
fn chunk_limit(folder: &model::Folder) -> Result<usize> {
    let expansion = folder
        .mappings
        .values()
        .map(|s| s.chars().count())
        .max()
        .unwrap_or(1)
        .max(1);
    let per_scalar = 3 * std::mem::size_of::<bulk_prepare::Gram>() + 4;
    let scalar_budget =
        ((PREP_MEMORY - RAW_CHUNK - 4096) / per_scalar).min(blocks::CHUNK_BYTES / 4);
    let limit = (scalar_budget / expansion).saturating_sub(3).min(RAW_CHUNK);
    if limit == 0 {
        return Err(fail(
            "resource_budget",
            "casefold mapping cannot fit one preparation unit",
        ));
    }
    Ok(limit)
}

fn progress(phase: &str) -> Value {
    json!({"contract":"rhx.save-content.v1", "phase":phase, "done":false})
}

fn scratch_empty(db: Db) -> Result<bool> {
    let mut query = db.prepare("SELECT 1 FROM temp.rhx_save_scratch LIMIT 1", &[])?;
    Ok(!query.step()?)
}

fn gram_keys(db: Db, limit: usize) -> Result<Vec<Vec<u8>>> {
    let mut query = db.prepare(
        "SELECT key,length(key),length(value) FROM temp.rhx_save_scratch WHERE namespace=? ORDER BY key LIMIT ?",
        &[Bind::Blob(GRAMS), Bind::Int(limit as u64)],
    )?;
    let mut result = Vec::new();
    while query.step()? {
        // At most three escaped UTF-8 scalars, terminator, and u64 offset.
        if query.integer(1)? > 34 || query.integer(2)? != 0 {
            return Err(fail("invalid_format", "gram scratch row envelope differs"));
        }
        result.push(query.blob(0)?);
    }
    Ok(result)
}

fn insert_grams(db: Db, grams: &[bulk_prepare::Gram]) -> Result<()> {
    // One prepared statement per bounded batch, not per occurrence. SQLite's
    // unique key performs the disk-backed short-gram deduplication.
    for batch in grams.chunks(SQL_BATCH) {
        let keys = batch
            .iter()
            .map(|gram| blocks::gram_key(&gram.text(), if gram.width < 3 { 0 } else { gram.start }))
            .collect::<Result<Vec<_>>>()?;
        let values = std::iter::repeat_n("(?)", keys.len())
            .collect::<Vec<_>>()
            .join(",");
        let sql = format!(
            "INSERT OR IGNORE INTO temp.rhx_save_scratch(namespace,key,value) SELECT ?,column1,x'' FROM (VALUES {values})"
        );
        let bindings = std::iter::once(Bind::Blob(GRAMS))
            .chain(keys.iter().map(|key| Bind::Blob(key)))
            .collect::<Vec<_>>();
        db.execute(&sql, &bindings)?;
    }
    Ok(())
}

fn remove_grams(db: Db, keys: &[Vec<u8>]) -> Result<()> {
    for batch in keys.chunks(SQL_BATCH) {
        let marks = std::iter::repeat_n("?", batch.len())
            .collect::<Vec<_>>()
            .join(",");
        let sql =
            format!("DELETE FROM temp.rhx_save_scratch WHERE namespace=? AND key IN ({marks})");
        let bindings = std::iter::once(Bind::Blob(GRAMS))
            .chain(batch.iter().map(|key| Bind::Blob(key)))
            .collect::<Vec<_>>();
        db.execute_exact(&sql, &bindings, batch.len() as u64)?;
    }
    Ok(())
}

fn put_row(db: Db, namespace: &[u8], ordinal: u64, value: &Value) -> Result<()> {
    db.execute_exact(
        "INSERT INTO temp.rhx_save_scratch(namespace,key,value) VALUES(?,?,?)",
        &[
            Bind::Blob(namespace),
            Bind::Blob(&ordinal.to_be_bytes()),
            Bind::Blob(&encode(value)?),
        ],
        1,
    )
}

struct Source {
    ordinal: u64,
    header: Value,
    fields: BTreeMap<String, BTreeMap<String, String>>,
    field: Option<Field>,
    receipt: Option<native_json::CaptureReceipt>,
}

struct Field {
    variant: String,
    name: String,
    cursor: FoldCursor,
    text: fields::TextBuilder,
    grams: fields::GramBuilder,
    manifest: Option<blocks::FieldManifest>,
    raw_capture: Option<blocks::JsonBuilder>,
    descriptor: Option<blocks::JsonValueRef>,
    capture_checkpoint: Option<native_json::CaptureCheckpoint>,
    grams_completed: u64,
}

impl Source {
    fn begin(ordinal: u64, header: Value) -> Result<Self> {
        model::validate_source_header_input(&header).map_err(|error| {
            format!(
                "{}: {error}",
                fail("invalid_source", "source header rejected")
            )
        })?;
        // The model owner has checked exact shape, kind, qualification, presence
        // and variants, and rejected caller-supplied Capture references. Reuse
        // its validated selectors; do not maintain a second source grammar.
        let fields = header["variants"]
            .as_array()
            .unwrap()
            .iter()
            .map(|value| (value.as_str().unwrap().to_owned(), BTreeMap::new()))
            .collect();
        Ok(Self {
            ordinal,
            header,
            fields,
            field: None,
            receipt: None,
        })
    }

    fn begin_field(&mut self, variant: String, name: String, db: Db) -> Result<()> {
        if self.field.is_some() || !FIELDS.contains(&name.as_str()) {
            return Err(fail(
                "invalid_cursor",
                "field is active or selector differs",
            ));
        }
        let fields = self
            .fields
            .get(&variant)
            .ok_or_else(|| fail("invalid_source", "field variant is not declared"))?;
        if fields.contains_key(&name) || !gram_keys(db, 1)?.is_empty() {
            return Err(fail(
                "invalid_cursor",
                "field is repeated or prior grams remain",
            ));
        }
        let capture = !self.header["capture"].is_null() && variant == "root" && name == "content";
        self.field = Some(Field {
            variant,
            name,
            cursor: FoldCursor::default(),
            text: fields::TextBuilder::default(),
            grams: fields::GramBuilder::default(),
            manifest: None,
            raw_capture: capture.then(blocks::JsonBuilder::default),
            descriptor: None,
            capture_checkpoint: None,
            grams_completed: 0,
        });
        Ok(())
    }

    fn field_chunk(
        &mut self,
        view: &mut View<'_>,
        folder: &model::Folder,
        offset: u64,
        final_chunk: bool,
        chunk: &[u8],
        limit: usize,
    ) -> Result<Value> {
        let field = self
            .field
            .as_mut()
            .ok_or_else(|| fail("invalid_cursor", "no active field"))?;
        if offset != field.cursor.raw_bytes || field.cursor.finished || field.manifest.is_some() {
            return Err(fail(
                "invalid_cursor",
                "field byte cursor differs or field is closed",
            ));
        }
        if chunk.len() > limit || (chunk.is_empty() && !final_chunk) {
            return Err(fail(
                "resource_budget",
                "field chunk must advance within negotiated envelope",
            ));
        }
        let prepared = bulk_prepare::prepare_chunk(
            folder,
            &PrepareJob {
                unit: 0,
                source: self.ordinal,
                field: 0,
                segment: offset,
                request_digest: [0; 32],
                cursor: field.cursor.clone(),
                final_chunk,
                bytes: chunk.to_vec(),
            },
            &AtomicBool::new(false),
        )?;
        let (scalar, byte) = field.text.offsets();
        if scalar != field.cursor.folded_scalars {
            return Err(fail("internal_error", "folded text and cursor differ"));
        }
        field
            .text
            .append(view, scalar, byte, &prepared.folded_utf8)?;
        insert_grams(view.db, &prepared.grams)?;
        if let Some(builder) = &mut field.raw_capture {
            if !chunk.is_empty() {
                builder.append(view, offset, chunk)?;
            }
        }
        field.cursor = prepared.next;
        let mut response = progress(if final_chunk {
            "field_finalize"
        } else {
            "field"
        });
        response["raw_bytes_received"] = json!(field.cursor.raw_bytes);
        response["folded_scalars"] = json!(field.cursor.folded_scalars);
        response["field_ready"] = json!(false);
        Ok(response)
    }

    fn field_step(&mut self, view: &mut View<'_>, budget: usize) -> Result<Value> {
        step_budget(budget)?;
        let field = self
            .field
            .as_mut()
            .ok_or_else(|| fail("invalid_cursor", "no field awaiting completion"))?;
        if !field.cursor.finished {
            return Err(fail("invalid_cursor", "field requires its final chunk"));
        }
        if field.manifest.is_none() {
            let keys = gram_keys(view.db, budget)?;
            for key in &keys {
                let (gram, position) = blocks::decode_gram(key)?;
                field.grams.push(view, &gram, position)?;
            }
            remove_grams(view.db, &keys)?;
            field.grams_completed = field
                .grams_completed
                .checked_add(keys.len() as u64)
                .ok_or_else(|| fail("resource_budget", "gram progress overflow"))?;
            if keys.len() == budget {
                let mut response = progress("field_finalize");
                response["field_ready"] = json!(false);
                response["grams_completed"] = json!(field.grams_completed);
                return Ok(response);
            }
            field.manifest = Some(fields::assemble(
                field.text.finish(view)?,
                field.grams.finish(view)?,
            )?);
            if let Some(builder) = &mut field.raw_capture {
                field.descriptor = Some(builder.finish(view)?);
            }
        }
        if let Some(descriptor) = &field.descriptor {
            let selectors = json!({"id":self.header["capture"]["id"],"origin_epoch_id":self.header["capture"]["origin_epoch_id"],"capture_kind":self.header["capture"]["capture_kind"]});
            let step = native_json::validate_capture_step(
                view,
                descriptor,
                &selectors,
                field.capture_checkpoint.as_ref(),
                (budget * 64).min(blocks::CHUNK_BYTES),
            )?;
            let completed = step.checkpoint.offset;
            field.capture_checkpoint = Some(step.checkpoint);
            if let Some(receipt) = step.receipt {
                self.header["capture"]["descriptor"] = serde_json::to_value(descriptor)
                    .map_err(|_| fail("internal_error", "descriptor serialization failed"))?;
                self.receipt = Some(receipt);
            } else {
                let mut response = progress("field_finalize");
                response["field_ready"] = json!(false);
                response["capture_bytes_checked"] = json!(completed);
                response["capture_bytes_total"] = json!(descriptor.utf8_bytes);
                return Ok(response);
            }
        }
        let digest = view.prepare_blob(&encode(field.manifest.as_ref().unwrap())?)?;
        self.fields
            .get_mut(&field.variant)
            .ok_or_else(|| fail("internal_error", "active field variant absent"))?
            .insert(field.name.clone(), digest);
        self.field = None;
        let mut response = progress("source");
        response["field_ready"] = json!(true);
        Ok(response)
    }

    fn finish(self, view: &mut View<'_>) -> Result<()> {
        if self.field.is_some()
            || self
                .fields
                .values()
                .any(|f| f.keys().map(String::as_str).collect::<Vec<_>>() != FIELDS)
        {
            return Err(fail("invalid_cursor", "source fields are incomplete"));
        }
        let prepared =
            view.prepare_source_headers_checked(&self.header, self.fields, self.receipt.as_ref())?;
        if !(1..=2).contains(&prepared.len()) {
            return Err(fail(
                "internal_error",
                "source variant output count differs",
            ));
        }
        let rows = prepared
            .into_iter()
            .map(|(identity, source)| json!({"identity":identity,"digest":source.digest}))
            .collect::<Vec<_>>();
        put_row(view.db, SOURCES, self.ordinal, &json!(rows))
    }
}

pub(super) struct Driver {
    cut: Value,
    max_chunk_bytes: usize,
    source_count: u64,
    action_count: u64,
    actions_started: bool,
    source: Option<Source>,
    apply: Option<super::save_apply::SaveApply>,
    complete: bool,
}

impl std::fmt::Debug for Driver {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("SaveContentDriver")
            .field("sources", &self.source_count)
            .field("actions", &self.action_count)
            .field("complete", &self.complete)
            .finish()
    }
}

impl Driver {
    pub(super) fn begin(
        view: &mut View<'_>,
        folder: &model::Folder,
        request: &Value,
        chunk: &[u8],
    ) -> Result<(Self, Value)> {
        let Control::Begin {
            store_cut,
            pending_capture_projection,
        } = control(request, chunk)?
        else {
            return Err(fail("invalid_cursor", "first control must be begin"));
        };
        if pending_capture_projection || !view.overlay || !view.db.in_transaction() {
            return Err(fail(
                "binding_mismatch",
                "ordinary save requires eligible transactional Stage",
            ));
        }
        if !scratch_empty(view.db)? {
            return Err(fail("invalid_cursor", "previous save scratch remains"));
        }
        let max_chunk_bytes = chunk_limit(folder)?;
        let mut response = progress("input");
        response["max_chunk_bytes"] = json!(max_chunk_bytes);
        Ok((
            Self {
                cut: store_cut,
                max_chunk_bytes,
                source_count: 0,
                action_count: 0,
                actions_started: false,
                source: None,
                apply: None,
                complete: false,
            },
            response,
        ))
    }

    pub(super) fn done(&self) -> bool {
        self.complete
    }

    pub(super) fn control(
        &mut self,
        view: &mut View<'_>,
        manifest: &mut Manifest,
        folder: &model::Folder,
        request: &Value,
        chunk: &[u8],
    ) -> Result<Value> {
        if self.complete {
            return Err(fail("invalid_cursor", "save content is already complete"));
        }
        let request = control(request, chunk)?;
        if self.apply.is_some() && !matches!(request, Control::ApplyStep { .. }) {
            return Err(fail(
                "invalid_cursor",
                "sealed input only accepts apply_step",
            ));
        }
        match request {
            Control::Begin { .. } => Err(fail("invalid_cursor", "save is already begun")),
            Control::SourceBegin {
                source,
                native_header,
            } => {
                if self.actions_started || self.source.is_some() || source != self.source_count {
                    return Err(fail("invalid_cursor", "source ordinal or phase differs"));
                }
                self.source = Some(Source::begin(source, native_header)?);
                Ok(progress("source"))
            }
            Control::FieldBegin { variant, field } => {
                self.source
                    .as_mut()
                    .ok_or_else(|| fail("invalid_cursor", "no active source"))?
                    .begin_field(variant, field, view.db)?;
                Ok(progress("field"))
            }
            Control::FieldChunk {
                offset,
                final_chunk,
            } => self
                .source
                .as_mut()
                .ok_or_else(|| fail("invalid_cursor", "no active source"))?
                .field_chunk(
                    view,
                    folder,
                    offset,
                    final_chunk,
                    chunk,
                    self.max_chunk_bytes,
                ),
            Control::FieldStep { budget } => self
                .source
                .as_mut()
                .ok_or_else(|| fail("invalid_cursor", "no active source"))?
                .field_step(view, budget),
            Control::SourceFinish => {
                let source = self
                    .source
                    .take()
                    .ok_or_else(|| fail("invalid_cursor", "no active source"))?;
                source.finish(view)?;
                let ordinal = self.source_count;
                self.source_count = self
                    .source_count
                    .checked_add(1)
                    .ok_or_else(|| fail("resource_budget", "source ordinal overflow"))?;
                let mut response = progress("source_ready");
                response["source_ready"] = json!(true);
                response["source"] = json!(ordinal);
                Ok(response)
            }
            Control::ScopeAction {
                source,
                scope_action,
            } => {
                if self.source.is_some()
                    || source >= self.source_count
                    || !SCOPE_ACTIONS
                        .iter()
                        .any(|(name, _, _)| *name == scope_action)
                {
                    return Err(fail(
                        "invalid_source",
                        "scope action source or selector differs",
                    ));
                }
                put_row(
                    view.db,
                    ACTIONS,
                    self.action_count,
                    &json!({"source":source,"action":scope_action}),
                )?;
                self.action_count = self
                    .action_count
                    .checked_add(1)
                    .ok_or_else(|| fail("resource_budget", "action ordinal overflow"))?;
                self.actions_started = true;
                let mut response = progress("actions");
                response["actions"] = json!(self.action_count);
                Ok(response)
            }
            Control::Finish => {
                if self.source.is_some() {
                    return Err(fail("invalid_cursor", "source input is unfinished"));
                }
                self.apply = Some(super::save_apply::SaveApply::begin(
                    view,
                    manifest,
                    &self.cut,
                    self.source_count,
                    self.action_count,
                )?);
                Ok(progress("apply"))
            }
            Control::ApplyStep { budget } => {
                step_budget(budget)?;
                let apply = self
                    .apply
                    .as_mut()
                    .ok_or_else(|| fail("invalid_cursor", "input is not sealed"))?;
                let result = apply.step(view, manifest, budget)?;
                let done = result
                    .get("done")
                    .and_then(Value::as_bool)
                    .ok_or_else(|| fail("internal_error", "apply completion result differs"))?;
                if done {
                    if !scratch_empty(view.db)? {
                        return Err(fail(
                            "internal_error",
                            "completed save has scratch leftovers",
                        ));
                    }
                    self.complete = true;
                }
                let mut response = progress(if done { "complete" } else { "apply" });
                response["done"] = json!(done);
                response["apply_phase"] = result["phase"].clone();
                response["processed"] = result["processed"].clone();
                // State updates manifest.next_page from Stage.next_page and adds
                // the actual descriptor only AFTER this completed transition.
                Ok(response)
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn controls_are_closed_and_only_chunks_accept_bytes() {
        assert!(control(&json!({"action":"finish"}), b"").is_ok());
        assert!(control(&json!({"action":"finish","extra":0}), b"").is_err());
        assert!(control(&json!({"action":"source_finish","extra":0}), b"").is_err());
        assert!(control(&json!({"op":"finish"}), b"").is_err());
        assert!(control(&json!({"action":"finish"}), b"x").is_err());
        assert!(
            control(
                &json!({"action":"field_chunk","offset":0,"final_chunk":true}),
                b""
            )
            .is_ok()
        );
        assert!(
            control(
                &json!({"action":"field_chunk","offset":-1,"final_chunk":true}),
                b""
            )
            .is_err()
        );
        assert!(step_budget(0).is_err());
        assert!(step_budget(4097).is_err());
        assert_eq!(step_budget(4096).unwrap(), 4096);
    }
    #[test]
    fn supplied_capture_reference_cannot_become_an_owned_receipt() {
        let mut header = capture_header();
        assert!(Source::begin(0, header.clone()).is_ok());
        // Pending descriptor admission never weakens completed-header parsing.
        assert!(model::source_group_headers(&header).is_err());
        header["capture"]["descriptor"] = json!({"type":"json-value-v2","sha256":"attacker"});
        assert!(Source::begin(0, header).is_err());
    }
    fn capture_header() -> Value {
        json!({"qualification":{"project_id":"p","mission_id":"m","kind":"capture","identity":"a","revision":1,
            "payload_digest":"a".repeat(64),"origin_commit":1,"source_origin_commit":null,"selected_at_commit":null,"retired_at_commit":null},
            "variants":["root"],"presence":{},"capture":{"id":"capture:a","origin_epoch_id":null,"capture_kind":"output","descriptor":null}})
    }
    #[test]
    fn malformed_metadata_is_rejected_before_any_content() {
        for (key, value) in [
            ("payload_digest", json!("bad")),
            ("kind", json!("unknown")),
            ("revision", json!(-1)),
        ] {
            let mut header = capture_header();
            header["qualification"][key] = value;
            assert!(Source::begin(0, header).is_err());
        }
        let mut header = capture_header();
        header["capture"]["id"] = json!("capture:other");
        assert!(Source::begin(0, header).is_err());
        let mut header = capture_header();
        header["presence"]["invented"] = json!(true);
        assert!(Source::begin(0, header).is_err());
    }
    #[test]
    fn chunk_limit_accounts_for_actual_expansion_and_utf8_tail() {
        let folder = model::Folder::from_config(
            json!({"unicode_version":"fixture","mappings":[[65,"abc"]]}),
        )
        .unwrap();
        let limit = chunk_limit(&folder).unwrap();
        assert!(limit > 0 && limit <= RAW_CHUNK);
        assert!((limit + 3) * 3 * 4 <= blocks::CHUNK_BYTES);
    }
}
