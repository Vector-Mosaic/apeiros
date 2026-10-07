//! Bounded immutable-reference propagation within the ordinary Store transaction.
//!
//! The caller owns TEMP schema, the Stage and the outer transaction. Queue rows
//! and this small frontier have the same lifetime; neither is a standalone proof
//! or a crash-recovery checkpoint outside that transaction. Drain positive
//! propagation before consuming source/field facts. Enqueue and drain negative
//! propagation only after dependent map/temporal changes finish. On any error,
//! the caller must poison its Stage and roll back the outer Store transaction.
use super::{Bind, Result, View, content, is_digest};
use serde::{Deserialize, Serialize};

const PROFILE: &str = "rhx-save-reference-frontier-v1";
const MAX_NAMESPACE_BYTES: usize = 256;
const MAX_STEP_NODES: usize = 64;
// Current source-v2 owns four field refs and at most one descriptor root;
// field-v2 owns at most two roots; RHXBLK02 has at most 64 child references.
// This physical-codec fanout envelope is not a scientific-content limit.
const MAX_CHILD_EDGES: usize = 64;
const EDGE_BYTES: usize = 65;

fn fail(message: &str) -> String {
    format!("native save reference frontier: {message}")
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct ReferenceFrontier {
    profile: String,
    namespace: Vec<u8>,
    head: u64,
    tail: u64,
    poisoned: bool,
}
impl ReferenceFrontier {
    pub(super) fn new(view: &mut View<'_>, namespace: &[u8]) -> Result<Self> {
        if namespace.is_empty() || namespace.len() > MAX_NAMESPACE_BYTES {
            return Err(fail("namespace envelope differs"));
        }
        let frontier = Self {
            profile: PROFILE.into(),
            namespace: namespace.to_vec(),
            head: 0,
            tail: 0,
            poisoned: false,
        };
        frontier.check(view)?;
        frontier.check_empty(view)?;
        Ok(frontier)
    }

    fn check(&self, view: &View<'_>) -> Result<()> {
        if self.profile != PROFILE
            || self.namespace.is_empty()
            || self.namespace.len() > MAX_NAMESPACE_BYTES
            || self.head > self.tail
            || self.poisoned
        {
            return Err(fail("state or namespace is invalid or poisoned"));
        }
        if !view.overlay || !view.db.in_transaction() {
            return Err(fail("requires the active staged Store transaction"));
        }
        Ok(())
    }

    fn check_empty(&self, view: &View<'_>) -> Result<()> {
        let mut query = view.db.prepare(
            "SELECT 1 FROM temp.rhx_save_scratch WHERE namespace=? LIMIT 1",
            &[Bind::Blob(&self.namespace)],
        )?;
        if query.step()? {
            return Err(fail("namespace is occupied outside its frontier"));
        }
        Ok(())
    }

    pub(super) fn pending(&self) -> Result<u64> {
        if self.poisoned || self.profile != PROFILE {
            return Err(fail("state is invalid or poisoned"));
        }
        self.tail
            .checked_sub(self.head)
            .ok_or_else(|| fail("queue cursor ordering differs"))
    }

    /// Root edges and generated child edges use the same exact queue encoding.
    /// Namespace uniqueness belongs to the owning Stage, not the digest itself.
    pub(super) fn enqueue(&mut self, view: &mut View<'_>, digest: &str, add: bool) -> Result<()> {
        let result = (|| {
            self.check(view)?;
            self.append(view, digest, add)
        })();
        if result.is_err() {
            self.poisoned = true;
        }
        result
    }

    fn append(&mut self, view: &mut View<'_>, digest: &str, add: bool) -> Result<()> {
        if !is_digest(digest) {
            return Err(fail("edge digest is malformed"));
        }
        let next = self
            .tail
            .checked_add(1)
            .ok_or_else(|| fail("queue sequence exhausted"))?;
        let mut edge = [0u8; EDGE_BYTES];
        edge[0] = u8::from(add);
        edge[1..].copy_from_slice(digest.as_bytes());
        view.db.execute_exact(
            "INSERT INTO temp.rhx_save_scratch(namespace,key,value) VALUES(?,?,?)",
            &[
                Bind::Blob(&self.namespace),
                Bind::Blob(&self.tail.to_be_bytes()),
                Bind::Blob(&edge),
            ],
            1,
        )?;
        self.tail = next;
        view.count("blob_reference_edges_queued", 1);
        Ok(())
    }

    fn first(&self, view: &View<'_>) -> Result<(String, bool)> {
        // Validate lengths before Statement::blob allocates either column. The
        // first-key check also detects a stale/corrupt cursor or alien queue row.
        let mut query = view.db.prepare(
            "SELECT length(key),length(value),key,value FROM temp.rhx_save_scratch WHERE namespace=? ORDER BY key LIMIT 1",
            &[Bind::Blob(&self.namespace)],
        )?;
        if !query.step()? {
            return Err(fail("pending queue edge is absent"));
        }
        if query.integer(0)? != 8 || query.integer(1)? != EDGE_BYTES as u64 {
            return Err(fail("queue row envelope differs"));
        }
        let key = query.blob(2)?;
        let edge = query.blob(3)?;
        if key != self.head.to_be_bytes() || edge[0] > 1 {
            return Err(fail("queue key or edge direction differs"));
        }
        let digest =
            std::str::from_utf8(&edge[1..]).map_err(|_| fail("queue digest encoding differs"))?;
        if !is_digest(digest) {
            return Err(fail("queue digest is malformed"));
        }
        Ok((digest.to_owned(), edge[0] == 1))
    }

    /// Consumes at most node_budget queued edges. Each transition loads only one
    /// existing bounded body and schedules, but does not recursively traverse,
    /// its codec-owned children. Repeated references preserve edge multiplicity;
    /// children are owned once per live object, not once per incoming reference.
    pub(super) fn step(&mut self, view: &mut View<'_>, node_budget: usize) -> Result<bool> {
        let result = (|| {
            self.check(view)?;
            if node_budget == 0 || node_budget > MAX_STEP_NODES {
                return Err(fail("node budget must be between one and 64"));
            }
            for _ in 0..node_budget {
                if self.head == self.tail {
                    self.check_empty(view)?;
                    return Ok(true);
                }
                let (digest, add) = self.first(view)?;
                let previous = view
                    .blob_refs(&digest)?
                    .ok_or_else(|| fail("reference change has no prior count"))?;
                if !view.blob_present(&digest)? {
                    return Err(fail("reference change has no immutable body"));
                }
                let next = if add {
                    previous
                        .checked_add(1)
                        .filter(|value| *value <= i64::MAX as u64)
                        .ok_or_else(|| fail("blob reference count overflow"))?
                } else {
                    previous
                        .checked_sub(1)
                        .ok_or_else(|| fail("blob reference count underflow"))?
                };
                let transition = (add && previous == 0) || (!add && next == 0);
                let children = if transition {
                    let (body, loaded_refs) = view.blob(&digest)?;
                    if loaded_refs != previous {
                        return Err(fail("reference count changed during admission"));
                    }
                    content::edges(&body)?
                } else {
                    Vec::new()
                };
                if children.len() > MAX_CHILD_EDGES
                    || children.iter().any(|digest| !is_digest(digest))
                {
                    return Err(fail("immutable child-edge envelope differs"));
                }
                // Reject allocator exhaustion before this edge changes a count.
                self.tail
                    .checked_add(children.len() as u64)
                    .ok_or_else(|| fail("queue sequence exhausted"))?;
                let next_head = self
                    .head
                    .checked_add(1)
                    .ok_or_else(|| fail("queue cursor exhausted"))?;
                view.db.execute_exact(
                    "INSERT OR REPLACE INTO temp.rhx_stage_blob_refs(digest,refs) VALUES(?,?)",
                    &[Bind::Text(&digest), Bind::Int(next)],
                    1,
                )?;
                for child in children {
                    self.append(view, &child, add)?;
                }
                view.db.execute_exact(
                    "DELETE FROM temp.rhx_save_scratch WHERE namespace=? AND key=?",
                    &[
                        Bind::Blob(&self.namespace),
                        Bind::Blob(&self.head.to_be_bytes()),
                    ],
                    1,
                )?;
                self.head = next_head;
                view.count("blob_reference_changes", 1);
                view.count("blob_reference_edges_consumed", 1);
            }
            if self.head == self.tail {
                self.check_empty(view)?;
                Ok(true)
            } else {
                Ok(false)
            }
        })();
        if result.is_err() {
            self.poisoned = true;
        }
        result
    }
}
