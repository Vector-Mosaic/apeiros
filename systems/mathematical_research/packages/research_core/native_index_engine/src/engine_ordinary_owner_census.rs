//! Bounded census of the two frozen ordinary inverse maps. The caller's
//! committed native descriptor authenticates both roots. Logical ordinal
//! ranges avoid passing mutable physical page IDs across batch boundaries.
use super::{encode, engine_frozen_owner_set::{key_owner, owner_digest}, model, pages, Manifest, Result, View};
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::BTreeSet;

const OP: &str = "audit_frozen_ordinary_owner_census";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    op: String,
    role: String,
    offset: u64,
    limit: u64,
    root_sha256: Value,
}

struct Batch {
    offset: u64,
    end: u64,
    rows: u64,
    owners: BTreeSet<[u8; 32]>,
}

impl Batch {
    // Membership is a property of a key existing in this frozen index. The
    // value has already been authenticated with the whole physical page.
    fn row(&mut self, role: &str, key: &[u8]) -> Result<()> {
        let owner = key_owner(key, role).ok_or("frozen ordinary membership key is not canonical")?;
        self.rows += 1;
        self.owners.insert(owner_digest(&owner));
        Ok(())
    }

    fn walk<I: pages::PageIo + ?Sized>(
        &mut self, io: &mut I, root: &pages::Root, start: u64, role: &str,
    ) -> Result<()> {
        let limit = start.checked_add(root.count).ok_or("frozen subtree extent overflow")?;
        if limit <= self.offset || start >= self.end {
            return Ok(());
        }
        match pages::audit_probe(io, root)? {
            pages::AuditProbe::Leaf(rows) => {
                let begin = self.offset.saturating_sub(start) as usize;
                let finish = (self.end.min(limit) - start) as usize;
                for (key, _) in &rows[begin..finish] {
                    self.row(role, key)?;
                }
            }
            pages::AuditProbe::Branch { children, .. } => {
                let mut cursor = start;
                for child in children {
                    if cursor >= self.end { break; }
                    let next = cursor.checked_add(child.count).ok_or("frozen child extent overflow")?;
                    if next > self.offset {
                        self.walk(io, &child, cursor, role)?;
                    }
                    cursor = next;
                }
            }
        }
        Ok(())
    }
}

pub(super) fn read(view: &mut View<'_>, manifest: &Manifest, requested: &Value) -> Result<Value> {
    let request: Request = serde_json::from_value(requested.clone()).map_err(|e| e.to_string())?;
    if request.op != OP || !matches!(request.role.as_str(), "current" | "events")
        || !(1..=65_536).contains(&request.limit)
        || requested.get("root_sha256").is_none()
    {
        return Err("invalid frozen ordinary census request".into());
    }
    let ordinary = manifest.ordinary_posting_segments.as_ref()
        .ok_or("frozen ordinary census requires a posting-segment view")?;
    let base_cut = ordinary.current.base_cut();
    if ordinary.events.base_cut() != base_cut {
        return Err("frozen ordinary roots have different horizons".into());
    }
    let current = manifest.roots.get("current").ok_or("frozen current role is absent")?;
    let events = manifest.roots.get("events").ok_or("frozen event role is absent")?;
    let selected = if request.role == "current" { current } else { events };
    let root_sha256 = model::digest(&encode(&(
        "rhx.frozen-ordinary-owner-census-root.v1", &manifest.profile, base_cut, &request.role, current, events,
    ))?);
    if !(request.offset == 0 && request.root_sha256.is_null())
        && request.root_sha256.as_str() != Some(root_sha256.as_str())
    {
        return Err("frozen ordinary census continuation basis differs".into());
    }
    let total_rows = selected.as_ref().map_or(0, |root| root.count);
    if request.offset > total_rows || (request.offset == total_rows && total_rows != 0) {
        return Err("frozen ordinary census offset is beyond its unfinished range".into());
    }
    let end = request.offset + request.limit.min(total_rows - request.offset);
    let mut batch = Batch { offset: request.offset, end, rows: 0,
        owners: BTreeSet::new() };
    if let Some(root) = selected {
        pages::validate_root(root)?;
        batch.walk(view, root, 0, &request.role)?;
    }
    if batch.rows != end - request.offset {
        return Err("frozen ordinary census returned an incomplete authenticated range".into());
    }
    let digests: Vec<_> = batch.owners.iter().map(|d| hex(d)).collect();
    Ok(json!({
        "projection_profile_digest": &manifest.profile,
        "roots": {"current":current, "events":events},
        "role":request.role, "base_cut":base_cut, "root_sha256":root_sha256,
        "total_rows":total_rows, "offset":request.offset, "next_offset":end,
        "complete":end == total_rows, "owner_sha256":digests,
    }))
}

fn hex(bytes: &[u8; 32]) -> String {
    let mut out = String::with_capacity(64);
    for &b in bytes {
        const HEX: &[u8; 16] = b"0123456789abcdef";
        out.push(HEX[(b >> 4) as usize] as char);
        out.push(HEX[(b & 15) as usize] as char);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeMap;

    #[derive(Default)]
    struct Memory {
        bodies: BTreeMap<u64, Vec<u8>>,
        next: u64,
    }
    impl pages::PageIo for Memory {
        fn get(&mut self, id: u64) -> Result<Vec<u8>> {
            self.bodies.get(&id).cloned().ok_or("missing page".into())
        }
        fn allocate(&mut self) -> Result<u64> { self.next += 1; Ok(self.next) }
        fn put(&mut self, id: u64, bytes: Vec<u8>) -> Result<()> {
            self.bodies.insert(id, bytes); Ok(())
        }
        fn retire(&mut self, _: u64) -> Result<()> { unreachable!() }
        fn page_format(&self) -> pages::PageFormat { pages::PageFormat::CompactV3 }
    }

    fn event(owner: &str, revision: u64, present: bool) -> pages::Entry {
        let parts = vec![json!("kind"),json!("field"),json!("key"),json!("value"),json!("scope"),
            json!("source"),json!(owner),json!(revision)];
        (model::encode_key(&parts).unwrap(), encode(&present).unwrap())
    }
    fn batch(offset: u64, end: u64) -> Batch {
        Batch { offset, end, rows:0, owners:BTreeSet::new() }
    }

    #[test]
    fn frozen_census_counts_all_authenticated_keys_regardless_of_value() {
        let mut io = Memory::default();
        let a = "a\0same-suffix";
        let b = "b\0same-suffix";
        let first = pages::bulk_leaf(&mut io, vec![event(a,9,true)]).unwrap();
        let (unusual, _) = event(b, 15, true);
        let last = pages::bulk_leaf(&mut io, vec![
            event(a,10,false), (unusual, br#"{"retained":true,"other":3}"#.to_vec()),
        ]).unwrap();
        let root = pages::bulk_branch(&mut io, vec![first.clone(),last.clone()]).unwrap();
        let mut chunk = batch(1,2);
        chunk.walk(&mut io,&root,0,"events").unwrap();
        assert_eq!(chunk.rows,1);
        assert_eq!(chunk.owners,BTreeSet::from([owner_digest(a)]));
        let mut tail = batch(2,3);
        tail.walk(&mut io,&root,0,"events").unwrap();
        assert_eq!(tail.owners,BTreeSet::from([owner_digest(b)]));
        let bytes = io.bodies.get_mut(&last.id).unwrap();
        let index = bytes.len()-1;
        bytes[index] ^= 1;
        assert!(batch(1,2).walk(&mut io,&root,0,"events").is_err());
    }

    #[test]
    fn frozen_census_rejects_wrong_role_and_malformed_keys() {
        let (key,_)=event("owner",1,true);
        let mut scan=batch(0,1);
        assert!(scan.row("current",&key).is_err());
        let mut corrupt=key.clone();
        corrupt.push(0xfe);
        assert!(scan.row("events",&corrupt).is_err());
    }
}
