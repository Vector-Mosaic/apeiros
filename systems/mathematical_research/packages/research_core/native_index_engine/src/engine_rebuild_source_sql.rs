//! Fixed attached-source catalog access for the native retained reducer.
//! Statements and the last immutable source header are reused within one bounded
//! callback. No table is copied into the destination, and all writes below share
//! the caller's destination transaction and authoritative cursor commit.
use super::ReductionIo;
use super::sources::{SourceIdentity, SourceInput, SourceIo};
use crate::bulk_assembly::{self, Result};
use crate::bulk_history::SourceInterval;
use crate::model;
use crate::native_blocks::JsonValueRef;
use crate::native_json::CaptureReceipt;
use crate::sql::{Bind, Db, Statement};
use serde_json::{Value, json};
use std::collections::BTreeMap;

const FIELDS: [&str; 4] = ["id", "title", "content", "relationships"];

pub(super) struct SourceSql {
    next_source: Statement,
    identity: Statement,
    group: Statement,
    fields: Statement,
    descriptor: Statement,
    descriptor_origin: Statement,
    next_revision: Statement,
    lifetime: Statement,
    open_lifetimes: Statement,
    put_source: Statement,
    put_lifetime: Statement,
    cached: Option<SourceInput>,
    cached_identity: Option<SourceIdentity>,
    cached_next_revision: Option<(u64, Option<u64>)>,
}
impl SourceSql {
    pub(super) fn new(db: Db) -> Result<Self> {
        Ok(Self{
            next_source:db.prepare_unbound("SELECT source_id FROM rebuild_source.rebuild_source_item WHERE source_id>? ORDER BY source_id LIMIT 1")?,
            identity:db.prepare_unbound("SELECT project_id,mission_id,variant,kind,identity,revision,current_at_cut FROM rebuild_source.rebuild_source_item WHERE source_id=?")?,
            group:db.prepare_unbound("SELECT g.qualification_json,g.variants_json,g.presence_json,COALESCE(g.capture_json,'null'),COALESCE(g.descriptor_source_id,0),i.variant FROM rebuild_source.rebuild_source_group g JOIN rebuild_source.rebuild_source_group_item i ON i.group_id=g.group_id WHERE i.source_id=?")?,
            fields:db.prepare_unbound("SELECT field_no,digest FROM main.rhx_rebuild_fields WHERE source_id=? ORDER BY field_no LIMIT 5")?,
            descriptor:db.prepare_unbound("SELECT reference,receipt FROM main.rhx_rebuild_json WHERE source_id=?")?,
            descriptor_origin:db.prepare_unbound("SELECT byte_count,sha256 FROM rebuild_source.rebuild_source_field WHERE source_id=? AND field_no=2")?,
            next_revision:db.prepare_unbound("SELECT revision FROM rebuild_source.rebuild_source_item WHERE project_id=? AND mission_id=? AND kind=? AND identity=? AND revision>? AND variant=? ORDER BY revision LIMIT 1")?,
            lifetime:db.prepare_unbound("SELECT born,end FROM main.rhx_rebuild_lifetimes WHERE source_id=? AND born>=? ORDER BY born LIMIT 1")?,
            // Source lifetimes were admitted in nonoverlapping birth order. An
            // open interval must therefore be last. Read the final two rows to
            // detect a malformed additional open tail without scanning history.
            open_lifetimes:db.prepare_unbound("SELECT end FROM main.rhx_rebuild_lifetimes WHERE source_id=? ORDER BY born DESC LIMIT 2")?,
            put_source:db.prepare_unbound("INSERT INTO main.rhx_rebuild_sources(source_id,digest) VALUES(?,?)")?,
            put_lifetime:db.prepare_unbound("INSERT INTO main.rhx_rebuild_lifetimes(source_id,born,end) VALUES(?,?,?)")?,
            cached:None,
            cached_identity:None,
            cached_next_revision:None,
        })
    }

    fn identity(&mut self, source_id: u64) -> Result<SourceIdentity> {
        if let Some(identity) = &self.cached_identity {
            if identity.source_id == source_id {
                return Ok(identity.clone());
            }
        }
        if source_id == 0 {
            return Err("attached source identity must be positive".into());
        }
        self.identity.rebind(&[Bind::Int(source_id)])?;
        if !self.identity.step()? {
            return Err("attached source identity is absent".into());
        }
        let mut owner = Vec::with_capacity(5);
        for column in 0..5 {
            owner.push(Value::String(self.identity.text(column)?));
        }
        let revision = json!(self.identity.integer(5)?);
        let current = self.identity.integer(6)?;
        if current > 1 {
            return Err("attached current-at-cut flag is not boolean".into());
        }
        if self.identity.step()? {
            return Err("attached source identity is repeated".into());
        }
        let identity = SourceIdentity {
            source_id,
            owner,
            revision,
            current: current == 1,
        };
        self.cached_identity = Some(identity.clone());
        Ok(identity)
    }

    fn load(&mut self, source_id: u64) -> Result<SourceInput> {
        if let Some(cached) = &self.cached {
            if cached.identity.source_id == source_id {
                return Ok(cached.clone());
            }
        }
        let identity = self.identity(source_id)?;
        self.group.rebind(&[Bind::Int(source_id)])?;
        if !self.group.step()? {
            return Err("attached source header group is absent".into());
        }
        let qualification = crate::strict_json::value(self.group.text(0)?.as_bytes())?;
        let variants = crate::strict_json::value(self.group.text(1)?.as_bytes())?;
        let presence = crate::strict_json::value(self.group.text(2)?.as_bytes())?;
        let mut capture = crate::strict_json::value(self.group.text(3)?.as_bytes())?;
        let descriptor_source_id = self.group.integer(4)?;
        let variant = self.group.text(5)?;
        if identity.owner[2] != Value::String(variant) {
            return Err("attached source group variant differs".into());
        }
        if self.group.step()? {
            return Err("attached source has more than one metadata group".into());
        }
        if capture.is_null() {
            if descriptor_source_id != 0 {
                return Err("non-Capture source unexpectedly binds a descriptor".into());
            }
        } else {
            if descriptor_source_id == 0 {
                return Err("Capture source descriptor identity is absent".into());
            }
            self.descriptor.rebind(&[Bind::Int(descriptor_source_id)])?;
            if !self.descriptor.step()? {
                return Err("Capture source awaits completed native descriptor validation".into());
            }
            let descriptor: JsonValueRef = bulk_assembly::decode(&self.descriptor.blob(0)?)?;
            let receipt: CaptureReceipt = bulk_assembly::decode(&self.descriptor.blob(1)?)?;
            if self.descriptor.step()? {
                return Err("Capture descriptor completion is repeated".into());
            }
            // The completion table is writable only by native JSON finishing;
            // checking an arbitrary caller-supplied receipt would not prove it.
            receipt.check(&descriptor, &capture)?;
            self.descriptor_origin
                .rebind(&[Bind::Int(descriptor_source_id)])?;
            if !self.descriptor_origin.step()? {
                return Err("Capture original-byte field identity is absent".into());
            }
            if descriptor.utf8_bytes != self.descriptor_origin.integer(0)?
                || descriptor.sha256 != self.descriptor_origin.text(1)?
            {
                return Err("Capture descriptor differs from authenticated original bytes".into());
            }
            if self.descriptor_origin.step()? {
                return Err("Capture original-byte field is repeated".into());
            }
            let object = capture
                .as_object_mut()
                .ok_or("Capture selectors are not an object")?;
            if object
                .insert(
                    "descriptor".into(),
                    serde_json::to_value(descriptor).map_err(|e| e.to_string())?,
                )
                .is_some()
            {
                return Err("Capture source already supplied an unvalidated descriptor".into());
            }
        }
        self.fields.rebind(&[Bind::Int(source_id)])?;
        let mut fields = BTreeMap::new();
        let mut next = 0usize;
        while self.fields.step()? {
            let no = self.fields.integer(0)?;
            if no != next as u64 || next >= FIELDS.len() {
                return Err("completed source field sequence differs".into());
            }
            let digest = self.fields.text(1)?;
            if digest.len() != 64
                || !digest
                    .bytes()
                    .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
            {
                return Err("completed source field digest is malformed".into());
            }
            fields.insert(FIELDS[next].into(), digest);
            next += 1;
        }
        if next != FIELDS.len() {
            return Err("source awaits all four completed field manifests".into());
        }
        let input = SourceInput {
            identity,
            header: json!({"qualification":qualification,"variants":variants,
            "presence":presence,"capture":capture}),
            fields,
        };
        self.cached = Some(input.clone());
        Ok(input)
    }
}

fn end_value(bytes: Vec<u8>) -> Result<u64> {
    Ok(u64::from_be_bytes(
        bytes
            .try_into()
            .map_err(|_| "rebuild lifetime endpoint width differs")?,
    ))
}

impl SourceIo for ReductionIo<'_> {
    fn next_source(&mut self, after: Option<u64>) -> Result<Option<SourceInput>> {
        self.source_sql
            .next_source
            .rebind(&[Bind::Int(after.unwrap_or(0))])?;
        if !self.source_sql.next_source.step()? {
            return Ok(None);
        }
        let source_id = self.source_sql.next_source.integer(0)?;
        Ok(Some(self.source_sql.load(source_id)?))
    }
    fn source(&mut self, source_id: u64) -> Result<SourceInput> {
        self.source_sql.load(source_id)
    }
    fn source_identity(&mut self, source_id: u64) -> Result<SourceIdentity> {
        self.source_sql.identity(source_id)
    }
    fn record_source(&mut self, source_id: u64, digest: &str) -> Result<()> {
        let identity = self.source_sql.identity(source_id)?;
        let mut components = identity.owner;
        components.push(identity.revision);
        let mut parent = vec![1];
        parent.extend(model::encode_key(&components)?);
        self.source_sql
            .put_source
            .execute_exact(&[Bind::Int(source_id), Bind::Text(digest)], 1)?;
        self.emit_reference(digest, &parent, 0)
    }
    fn next_revision(&mut self, source: &SourceIdentity) -> Result<Option<u64>> {
        if let Some((source_id, revision)) = self.source_sql.cached_next_revision {
            if source_id == source.source_id {
                return Ok(revision);
            }
        }
        let owner = &source.owner;
        if owner.len() != 5 {
            return Err("retained source owner arity differs".into());
        }
        let string = |index: usize| {
            owner[index]
                .as_str()
                .ok_or("retained source owner is not text")
        };
        let revision = source
            .revision
            .as_u64()
            .ok_or("retained source revision is not catalog integer")?;
        self.source_sql.next_revision.rebind(&[
            Bind::Text(string(0)?),
            Bind::Text(string(1)?),
            Bind::Text(string(3)?),
            Bind::Text(string(4)?),
            Bind::Int(revision),
            Bind::Text(string(2)?),
        ])?;
        let next = if self.source_sql.next_revision.step()? {
            Some(self.source_sql.next_revision.integer(0)?)
        } else {
            None
        };
        self.source_sql.cached_next_revision = Some((source.source_id, next));
        Ok(next)
    }
    fn next_lifetime(
        &mut self,
        source_id: u64,
        after_born: Option<u64>,
    ) -> Result<Option<SourceInterval>> {
        let next = match after_born {
            Some(value) if value >= i64::MAX as u64 => return Ok(None),
            Some(value) => value + 1,
            None => 0,
        };
        self.source_sql
            .lifetime
            .rebind(&[Bind::Int(source_id), Bind::Int(next)])?;
        if !self.source_sql.lifetime.step()? {
            return Ok(None);
        }
        let born = self.source_sql.lifetime.integer(0)?;
        let end = end_value(self.source_sql.lifetime.blob(1)?)?;
        let source = self.source_sql.identity(source_id)?;
        Ok(Some(SourceInterval {
            owner: source.owner,
            revision: source.revision,
            source_id,
            born,
            end,
        }))
    }
    fn record_lifetime(&mut self, row: &SourceInterval) -> Result<()> {
        self.source_sql.put_lifetime.execute_exact(
            &[
                Bind::Int(row.source_id),
                Bind::Int(row.born),
                Bind::Blob(&row.end.to_be_bytes()),
            ],
            1,
        )
    }
    fn has_open_lifetime(&mut self, source_id: u64) -> Result<bool> {
        self.source_sql
            .open_lifetimes
            .rebind(&[Bind::Int(source_id)])?;
        if !self.source_sql.open_lifetimes.step()? {
            return Ok(false);
        }
        let open = end_value(self.source_sql.open_lifetimes.blob(0)?)? == u64::MAX;
        if self.source_sql.open_lifetimes.step()?
            && end_value(self.source_sql.open_lifetimes.blob(0)?)? == u64::MAX
        {
            return Err("rebuild source has an earlier open lifetime".into());
        }
        Ok(open)
    }
}
