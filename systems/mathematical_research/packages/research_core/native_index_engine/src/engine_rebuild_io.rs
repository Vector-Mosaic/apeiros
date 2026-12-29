//! Connection-local adapter for the retained native reduction stages.
//! Source metadata is an immutable, authenticated, read-only attachment selected
//! by Core under the fixed alias `rebuild_source`. Only destination writes and
//! cursors participate in this transaction; no cross-database atomicity claim.
use super::*;
use crate::bulk_assembly::{BulkIo, SqlBulkIo, WorkRow};
use crate::native_blocks::{self as blocks, BlockIo};
use crate::pages::PageIo;
use crate::sql::Statement;

pub(super) struct ReductionIo<'a> {
    pub(super) db: Db,
    pub(super) raw: SqlBulkIo<'a>,
    pub(super) source_sql: super::source_sql::SourceSql,
    scope: &'a [u8],
    assembly: Option<crate::bulk_packed::Shared>,
    content_get: Statement,
    content_put: Statement,
    prepared_present: Statement,
    prepared_admitted: Statement,
    prepared_run: Statement,
    selected_source: Statement,
    typed_selector: Statement,
    retired_selector: Statement,
    capture_selector: Statement,
    absent_selector: Statement,
    authenticated_selector: Option<(crate::bulk_history::Selection, u64)>,
    prepared_cache: Option<(Vec<u8>, String, crate::rebuild_fields::PreparedFrame)>,
}
impl<'a> ReductionIo<'a> {
    pub(super) fn new(
        db: Db,
        page_format: pages::PageFormat,
        scope: &'a [u8],
        cancel: &'a AtomicBool,
        output_limit: usize,
        assembly: Option<crate::bulk_packed::Shared>,
    ) -> Result<Self> {
        let mut raw = SqlBulkIo::new(db, scope, cancel)?
            .with_page_format(page_format).with_packed(assembly.clone())?;
        raw.set_output_limit(output_limit)?;
        Ok(Self { db,raw,scope,assembly,source_sql:super::source_sql::SourceSql::new(db)?,
            content_get:db.prepare_unbound("SELECT body,length(body) FROM main.rhx_index_blobs WHERE digest=?")?,
            content_put:db.prepare_unbound("INSERT INTO main.rhx_index_blobs(digest,body) VALUES(?,?)")?,
            prepared_present:db.prepare_unbound("SELECT length(value),typeof(value) FROM main.rhx_bulk_work WHERE scope=? AND key=?")?,
            prepared_admitted:db.prepare_unbound("SELECT request_sha256,unit,text_sha256,gram_run_id IS NULL,COALESCE(gram_run_id,'') FROM rebuild_source.rebuild_prepare_output WHERE source_id=? AND field=? AND segment=?")?,
            prepared_run:db.prepare_unbound("SELECT byte_length,record_count,first_key,last_key FROM rebuild_source.rhx_rebuild_runs WHERE scope=? AND stream=? AND run_id=?")?,
            selected_source:db.prepare_unbound("SELECT s.source_id,s.project_id,s.mission_id,s.variant,s.kind,s.identity,s.revision,g.qualification_json FROM rebuild_source.rebuild_source_item s JOIN rebuild_source.rebuild_source_group_item i ON i.source_id=s.source_id JOIN rebuild_source.rebuild_source_group g ON g.group_id=i.group_id WHERE s.kind=? AND s.identity=? AND s.revision=? AND (?='' OR s.variant=?) AND s.source_id>? AND (?=0 OR s.source_id=?) ORDER BY s.source_id LIMIT 1")?,
            typed_selector:db.prepare_unbound("SELECT revision FROM rebuild_source.rebuild_source_selection WHERE kind=? AND identity=? AND project_commit=?")?,
            retired_selector:db.prepare_unbound("SELECT revision FROM rebuild_source.rebuild_source_retirement WHERE kind=? AND identity=? AND project_commit=?")?,
            capture_selector:db.prepare_unbound("SELECT revision,source_id FROM rebuild_source.rebuild_source_capture_selection WHERE kind=? AND identity=? AND variant=? AND project_commit=?")?,
            absent_selector:db.prepare_unbound("SELECT 1 FROM rebuild_source.rebuild_source_exclusion WHERE kind=? AND identity=? AND revision=? LIMIT 1")?,
            authenticated_selector:None,
            prepared_cache:None })
    }
    /// Raw bytes are kept only for the current bounded operation. Callers must
    /// authenticate them before use; verified tree reads use the shared codec
    /// once instead of hashing here and again while decoding the same body.
    fn content_body(&mut self, digest: &str, max_bytes: usize) -> Result<Vec<u8>> {
        digest_bytes(digest)?;
        self.content_get.rebind(&[Bind::Text(digest)])?;
        if !self.content_get.step()? {
            return Err("rebuild immutable block absent".into());
        }
        let bytes = self.content_get.integer(1)?;
        if bytes > max_bytes as u64 {
            return Err(failure(
                "resource_budget",
                "rebuild immutable block exceeds envelope",
            ));
        }
        let body = self.content_get.blob(0)?;
        if body.len() as u64 != bytes {
            return Err(failure(
                "invalid_format",
                "rebuild immutable block length differs",
            ));
        }
        Ok(body)
    }
    fn note_content_work(&self, authenticated: u64, decoded: u64) -> Result<()> {
        if let Some(assembly) = &self.assembly {
            let mut state = assembly
                .lock()
                .map_err(|_| "native assembly cache poisoned")?;
            state.authenticated_bytes = state.authenticated_bytes.saturating_add(authenticated);
            state.decoded_bytes = state.decoded_bytes.saturating_add(decoded);
        }
        Ok(())
    }
    /// One live immutable body owns each outgoing edge once. The output key
    /// includes edge ordinal because two fields can share a child digest.
    pub(super) fn emit_reference(
        &mut self,
        digest: &str,
        parent: &[u8],
        ordinal: u64,
    ) -> Result<()> {
        let mut key = digest_bytes(digest)?.to_vec();
        key.extend_from_slice(parent);
        key.extend_from_slice(&ordinal.to_be_bytes());
        self.emit_stream(b"references/", &key, &1u64.to_be_bytes())
    }
    pub(super) fn write_content(&mut self, body: &[u8]) -> Result<String> {
        if body.len() > super::super::MAX_BLOB {
            return Err(failure(
                "resource_budget",
                "rebuild content unit exceeds existing physical envelope",
            ));
        }
        let digest = model::digest(body);
        self.content_get.rebind(&[Bind::Text(&digest)])?;
        if self.content_get.step()? {
            if self.content_get.blob(0)? != body {
                return Err(failure(
                    "invalid_checksum",
                    "rebuild content digest collision",
                ));
            }
            return Ok(digest);
        }
        // The shared codec owns all edges, including source, field and chunk
        // directories. No shadow content parser or incremental online save.
        let edges = super::super::content::edges(body)?;
        self.content_put
            .execute_exact(&[Bind::Text(&digest), Bind::Blob(body)], 1)?;
        let mut parent = vec![0];
        parent.extend_from_slice(&digest_bytes(&digest)?);
        for (ordinal, child) in edges.into_iter().enumerate() {
            self.emit_reference(&child, &parent, ordinal as u64)?;
        }
        Ok(digest)
    }
    pub(super) fn record_field(&mut self, cursor: &crate::rebuild_fields::Cursor) -> Result<()> {
        let digest = cursor
            .root
            .as_deref()
            .ok_or("completed field root absent")?;
        self.db.execute_exact(
            "INSERT INTO main.rhx_rebuild_fields(source_id,field_no,digest) VALUES(?,?,?)",
            &[
                Bind::Int(cursor.binding.source),
                Bind::Int(cursor.binding.field as u64),
                Bind::Text(digest),
            ],
            1,
        )
    }
}
impl PageIo for ReductionIo<'_> {
    fn page_format(&self) -> pages::PageFormat {
        self.raw.page_format()
    }
    fn get(&mut self, id: u64) -> Result<Vec<u8>> {
        self.raw.get(id)
    }
    fn allocate(&mut self) -> Result<u64> {
        self.raw.allocate()
    }
    fn put(&mut self, id: u64, body: Vec<u8>) -> Result<()> {
        self.raw.put(id, body)
    }
    fn retire(&mut self, id: u64) -> Result<()> {
        self.raw.retire(id)
    }
}
impl BulkIo for ReductionIo<'_> {
    fn get_work(&mut self, k: &[u8]) -> Result<Option<Vec<u8>>> {
        self.raw.get_work(k)
    }
    fn put_work(&mut self, k: &[u8], v: &[u8]) -> Result<()> {
        self.raw.put_work(k, v)
    }
    fn remove_work(&mut self, k: &[u8]) -> Result<()> {
        if self.prepared_cache.as_ref().is_some_and(|c| c.0 == k) {
            self.prepared_cache = None;
        }
        self.raw.remove_work(k)
    }
    fn next_work(&mut self, p: &[u8], a: Option<&[u8]>) -> Result<Option<WorkRow>> {
        self.raw.next_work(p, a)
    }
    fn prev_work(&mut self, p: &[u8], a: Option<&[u8]>) -> Result<Option<WorkRow>> {
        self.raw.prev_work(p, a)
    }
    fn stream_finished(&mut self, p: &[u8]) -> Result<bool> {
        self.raw.stream_finished(p)
    }
    fn finish_stream(&mut self, p: &[u8]) -> Result<()> {
        self.raw.finish_stream(p)
    }
    fn emit_stream(&mut self, p: &[u8], k: &[u8], v: &[u8]) -> Result<()> {
        self.raw.emit_stream(p, k, v)
    }
    fn request_input(&mut self, p: &[u8]) {
        self.raw.request_input(p)
    }
    fn yield_requested(&self) -> bool {
        self.raw.yield_requested()
    }
    fn canceled(&self) -> bool {
        self.raw.canceled()
    }
}
impl BlockIo for ReductionIo<'_> {
    fn read_block(&mut self, digest: &str) -> Result<Vec<u8>> {
        let body = self.content_body(digest, super::super::MAX_BLOB)?;
        if model::digest(&body) != digest {
            return Err(failure(
                "invalid_checksum",
                "rebuild immutable block digest/envelope differs",
            ));
        }
        self.note_content_work(body.len() as u64, 0)?;
        Ok(body)
    }
    fn write_block(&mut self, body: &[u8]) -> Result<String> {
        self.write_content(body)
    }
    fn verified_block(&mut self, digest: &str) -> Result<blocks::VerifiedBlock> {
        if let Some(assembly) = &self.assembly {
            if let Some(block) = assembly
                .lock()
                .map_err(|_| "native assembly cache poisoned")?
                .block(digest)
            {
                return Ok(block);
            }
        }
        let body = self.content_body(digest, blocks::BLOCK_BYTES)?;
        let len = body.len() as u64;
        let block = blocks::verified_tree_block(digest, body)?;
        self.note_content_work(len, len)?;
        if let Some(assembly) = &self.assembly {
            assembly
                .lock()
                .map_err(|_| "native assembly cache poisoned")?
                .retain_block(digest, block.clone());
        }
        Ok(block)
    }
}
impl crate::rebuild_fields::FieldIo for ReductionIo<'_> {
    fn prepared(
        &mut self,
        key: &[u8],
        binding: &crate::bulk_frame::Binding,
    ) -> Result<Option<crate::rebuild_fields::PreparedFrame>> {
        const PREFIX: &[u8] = b"prepared/";
        if !key.starts_with(PREFIX) || key.len() != PREFIX.len() + 20 {
            return Err(failure("invalid_format", "prepared work key shape differs"));
        }
        let identity = &key[PREFIX.len()..];
        let source = u64::from_be_bytes(identity[..8].try_into().unwrap());
        let field = u32::from_be_bytes(identity[8..12].try_into().unwrap());
        let segment = u64::from_be_bytes(identity[12..20].try_into().unwrap());
        // A cached body cannot resurrect a consumed or rolled-back work key.
        // Existence and frozen admission are small reads; the body is copied
        // only on a cold miss. Changed queued bytes cannot redefine a frozen SHA.
        self.prepared_present
            .rebind(&[Bind::Blob(self.scope), Bind::Blob(key)])?;
        if !self.prepared_present.step()? {
            self.prepared_cache = None;
            return Ok(None);
        }
        let queued_bytes = self.prepared_present.integer(0)?;
        if self.prepared_present.text(1)? != "blob" {
            return Err(failure(
                "invalid_format",
                "prepared queued value is not a BLOB",
            ));
        }
        self.prepared_admitted.rebind(&[
            Bind::Int(source),
            Bind::Int(field as u64),
            Bind::Int(segment),
        ])?;
        if !self.prepared_admitted.step()? {
            return Err(failure(
                "binding_mismatch",
                "prepared frozen admission absent",
            ));
        }
        let request_digest = self.prepared_admitted.blob(0)?;
        let unit = self.prepared_admitted.integer(1)?;
        let text_digest = self.prepared_admitted.blob(2)?;
        if request_digest.len() != 32 || text_digest.len() != 32 {
            return Err(failure(
                "invalid_format",
                "prepared frozen SHA256 width differs",
            ));
        }
        let gram_absent = self.prepared_admitted.integer(3)? == 1;
        let gram_run = self.prepared_admitted.text(4)?;
        let text_digest = digest_text(&text_digest);
        let cached = self
            .prepared_cache
            .as_ref()
            .filter(|(cached_key, digest, _)| cached_key == key && digest == &text_digest)
            .map(|(_, _, frame)| frame.clone());
        let cached = match cached {
            Some(frame) => Some(frame),
            None => match &self.assembly {
                Some(assembly) => assembly
                    .lock()
                    .map_err(|_| "native assembly cache poisoned")?
                    .text(&text_digest),
                None => None,
            },
        };
        let cold = cached.is_none();
        let result = match cached {
            Some(frame) => frame,
            None => {
                if queued_bytes > crate::bulk_assembly::MAX_WORK_VALUE as u64 {
                    return Err(failure(
                        "resource_budget",
                        "prepared text exceeds work envelope",
                    ));
                }
                let bytes = self
                    .get_work(key)?
                    .ok_or("prepared work disappeared during callback")?;
                if bytes.len() as u64 != queued_bytes || model::digest(&bytes) != text_digest {
                    return Err(failure(
                        "invalid_checksum",
                        "prepared text differs from frozen SHA256",
                    ));
                }
                let frame = crate::bulk_frame::decode_frame(
                    &bytes,
                    binding,
                    crate::bulk_assembly::MAX_WORK_VALUE,
                )?;
                let chunk = crate::bulk_frame::decode_prepared_text(&frame)?;
                // Full frozen SHA and the frame's header/payload checksum are
                // separate hashes. Count bytes actually authenticated by both.
                self.note_content_work(
                    (bytes.len() as u64).saturating_mul(2).saturating_sub(32),
                    frame.payload.len() as u64,
                )?;
                crate::rebuild_fields::PreparedFrame {
                    binding: *binding,
                    checksum: frame.checksum,
                    chunk: Arc::new(chunk),
                }
            }
        };
        let chunk = &result.chunk;
        if result.binding != *binding
            || crate::bulk_frame::prepared_text_frame_bytes(chunk)? as u64 != queued_bytes
            || chunk.source != source
            || chunk.field != field
            || chunk.segment != segment
            || request_digest.as_slice() != chunk.request_digest
            || unit != chunk.unit
            || gram_absent != (chunk.sorted_records == 0)
            || (!gram_absent && gram_run != digest_text(&chunk.gram_digest))
        {
            return Err(failure(
                "binding_mismatch",
                "prepared result does not match admitted source request",
            ));
        }
        if cold && !gram_absent {
            self.prepared_run.rebind(&[
                Bind::Blob(&binding.build),
                Bind::Blob(b"prepared-grams"),
                Bind::Text(&gram_run),
            ])?;
            if !self.prepared_run.step()?
                || self.prepared_run.integer(0)? != chunk.gram_bytes
                || self.prepared_run.integer(1)? != chunk.sorted_records
                || self.prepared_run.blob(2)? != chunk.first_key
                || self.prepared_run.blob(3)? != chunk.last_key
            {
                return Err(failure(
                    "binding_mismatch",
                    "prepared gram run descriptor differs",
                ));
            }
        }
        // Cache immutable, fully admitted content only. Neither this handle nor
        // its SHA authenticates a durable cursor; the reducer validates that
        // cursor and every requested tree summary on each callback.
        if cold {
            if let Some(assembly) = &self.assembly {
                assembly
                    .lock()
                    .map_err(|_| "native assembly cache poisoned")?
                    .retain_text(&text_digest, result.clone());
            }
        }
        self.prepared_cache = Some((key.to_vec(), text_digest, result.clone()));
        Ok(Some(result))
    }
}

impl crate::bulk_history::SelectionIo for ReductionIo<'_> {
    fn validate_selection(&mut self, s: &crate::bulk_history::Selection) -> Result<()> {
        let capture = matches!(s.kind.as_str(), "capture" | "capture-artifact");
        let mut capture_source = 0;
        if s.revision.is_none() {
            if !s.lane.is_empty() || capture {
                return Err("retirement selector lane differs".into());
            }
            self.retired_selector.rebind(&[
                Bind::Text(&s.kind),
                Bind::Text(&s.identity),
                Bind::Int(s.cut),
            ])?;
            if !self.retired_selector.step()?
                || s.retired_revision.as_ref().and_then(Value::as_u64)
                    != Some(self.retired_selector.integer(0)?)
            {
                return Err("retirement selector is not an authenticated actual event".into());
            }
        } else if capture {
            if s.lane.is_empty() || s.retired_revision.is_some() {
                return Err("Capture selection lane differs".into());
            }
            self.capture_selector.rebind(&[
                Bind::Text(&s.kind),
                Bind::Text(&s.identity),
                Bind::Text(&s.lane),
                Bind::Int(s.cut),
            ])?;
            if !self.capture_selector.step()?
                || s.revision.as_ref().and_then(Value::as_u64)
                    != Some(self.capture_selector.integer(0)?)
            {
                return Err("Capture selection is not an authenticated lane event".into());
            }
            capture_source = self.capture_selector.integer(1)?;
        } else {
            if !s.lane.is_empty() || s.retired_revision.is_some() {
                return Err("typed selection lane differs".into());
            }
            self.typed_selector.rebind(&[
                Bind::Text(&s.kind),
                Bind::Text(&s.identity),
                Bind::Int(s.cut),
            ])?;
            if !self.typed_selector.step()?
                || s.revision.as_ref().and_then(Value::as_u64)
                    != Some(self.typed_selector.integer(0)?)
            {
                return Err("typed selection is not an authenticated actual event".into());
            }
        }
        self.authenticated_selector = Some((s.clone(), capture_source));
        Ok(())
    }
    fn selected_source(
        &mut self,
        s: &crate::bulk_history::Selection,
        after: Option<u64>,
    ) -> Result<Option<crate::bulk_history::SelectedSource>> {
        if self
            .authenticated_selector
            .as_ref()
            .is_none_or(|(row, _)| row != s)
        {
            self.validate_selection(s)?;
        }
        let source_id = self.authenticated_selector.as_ref().unwrap().1;
        let Some(revision) = s.revision.as_ref() else {
            return Ok(None);
        };
        let revision = revision
            .as_u64()
            .ok_or("attached source revision exceeds SQLite authority")?;
        self.selected_source.rebind(&[
            Bind::Text(&s.kind),
            Bind::Text(&s.identity),
            Bind::Int(revision),
            Bind::Text(&s.lane),
            Bind::Text(&s.lane),
            Bind::Int(after.unwrap_or(0)),
            Bind::Int(source_id),
            Bind::Int(source_id),
        ])?;
        let row = &mut self.selected_source;
        if !row.step()? {
            return Ok(None);
        }
        let metadata: Value = crate::strict_json::value(row.text(7)?.as_bytes())?;
        let origin = metadata
            .get("origin_commit")
            .and_then(Value::as_u64)
            .or_else(|| {
                metadata
                    .pointer("/qualification/origin_commit")
                    .and_then(Value::as_u64)
            })
            .ok_or("source immutable origin absent")?;
        Ok(Some(crate::bulk_history::SelectedSource {
            source_id: row.integer(0)?,
            owner: (1..6)
                .map(|i| row.text(i).map(Value::String))
                .collect::<Result<Vec<_>>>()?,
            revision: Value::from(row.integer(6)?),
            origin,
        }))
    }
    fn selection_absent_proved(&mut self, s: &crate::bulk_history::Selection) -> Result<bool> {
        let Some(revision) = s.revision.as_ref() else {
            return Ok(true);
        };
        if s.kind != "evidence" {
            return Ok(false);
        }
        let revision = revision
            .as_u64()
            .ok_or("selected revision exceeds SQLite authority")?;
        self.absent_selector.rebind(&[
            Bind::Text(&s.kind),
            Bind::Text(&s.identity),
            Bind::Int(revision),
        ])?;
        self.absent_selector.step()
    }
}
