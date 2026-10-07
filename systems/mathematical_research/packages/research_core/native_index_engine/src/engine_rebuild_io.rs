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
    content_get: Statement,
    content_put: Statement,
    selected_source: Statement,
    typed_selector: Statement,
    retired_selector: Statement,
    capture_selector: Statement,
    absent_selector: Statement,
    authenticated_selector: Option<(crate::bulk_history::Selection, u64)>,
    prepared_cache: Option<(
        Vec<u8>,
        crate::bulk_frame::Binding,
        crate::rebuild_fields::PreparedFrame,
    )>,
}
impl<'a> ReductionIo<'a> {
    pub(super) fn new(
        db: Db,
        scope: &'a [u8],
        cancel: &'a AtomicBool,
        output_limit: usize,
    ) -> Result<Self> {
        let mut raw = SqlBulkIo::new(db, scope, cancel)?;
        raw.set_output_limit(output_limit)?;
        Ok(Self { db,raw,source_sql:super::source_sql::SourceSql::new(db)?,
            content_get:db.prepare_unbound("SELECT body FROM main.rhx_index_blobs WHERE digest=?")?,
            content_put:db.prepare_unbound("INSERT INTO main.rhx_index_blobs(digest,body) VALUES(?,?)")?,
            selected_source:db.prepare_unbound("SELECT s.source_id,s.project_id,s.mission_id,s.variant,s.kind,s.identity,s.revision,g.qualification_json FROM rebuild_source.rebuild_source_item s JOIN rebuild_source.rebuild_source_group_item i ON i.source_id=s.source_id JOIN rebuild_source.rebuild_source_group g ON g.group_id=i.group_id WHERE s.kind=? AND s.identity=? AND s.revision=? AND (?='' OR s.variant=?) AND s.source_id>? AND (?=0 OR s.source_id=?) ORDER BY s.source_id LIMIT 1")?,
            typed_selector:db.prepare_unbound("SELECT revision FROM rebuild_source.rebuild_source_selection WHERE kind=? AND identity=? AND project_commit=?")?,
            retired_selector:db.prepare_unbound("SELECT revision FROM rebuild_source.rebuild_source_retirement WHERE kind=? AND identity=? AND project_commit=?")?,
            capture_selector:db.prepare_unbound("SELECT revision,source_id FROM rebuild_source.rebuild_source_capture_selection WHERE kind=? AND identity=? AND variant=? AND project_commit=?")?,
            absent_selector:db.prepare_unbound("SELECT 1 FROM rebuild_source.rebuild_source_exclusion WHERE kind=? AND identity=? AND revision=? LIMIT 1")?,
            authenticated_selector:None,
            prepared_cache:None })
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
        digest_bytes(digest)?;
        self.content_get.rebind(&[Bind::Text(digest)])?;
        if !self.content_get.step()? {
            return Err("rebuild immutable block absent".into());
        }
        let body = self.content_get.blob(0)?;
        if body.len() > super::super::MAX_BLOB || model::digest(&body) != digest {
            return Err(failure(
                "invalid_checksum",
                "rebuild immutable block digest/envelope differs",
            ));
        }
        Ok(body)
    }
    fn write_block(&mut self, body: &[u8]) -> Result<String> {
        self.write_content(body)
    }
}
impl crate::rebuild_fields::FieldIo for ReductionIo<'_> {
    fn prepared(
        &mut self,
        key: &[u8],
        binding: &crate::bulk_frame::Binding,
    ) -> Result<Option<crate::rebuild_fields::PreparedFrame>> {
        if let Some((cached_key, cached_binding, frame)) = &self.prepared_cache {
            if cached_key == key && cached_binding == binding {
                return Ok(Some(frame.clone()));
            }
        }
        let Some(bytes) = self.get_work(key)? else {
            return Ok(None);
        };
        let frame =
            crate::bulk_frame::decode_frame(&bytes, binding, crate::bulk_assembly::MAX_WORK_VALUE)?;
        let chunk = crate::bulk_frame::decode_prepared(&frame)?;
        let mut admitted=self.db.prepare("SELECT request_sha256,unit FROM rebuild_source.rebuild_prepare_output WHERE source_id=? AND field=? AND segment=?",
            &[Bind::Int(chunk.source),Bind::Int(chunk.field as u64),Bind::Int(chunk.segment)])?;
        if !admitted.step()?
            || admitted.blob(0)?.as_slice() != chunk.request_digest
            || admitted.integer(1)? != chunk.unit
        {
            return Err(failure(
                "binding_mismatch",
                "prepared result does not match admitted source request",
            ));
        }
        let result = crate::rebuild_fields::PreparedFrame {
            checksum: frame.checksum,
            chunk: Arc::new(chunk),
        };
        self.prepared_cache = Some((key.to_vec(), *binding, result.clone()));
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
