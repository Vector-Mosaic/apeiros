//! Bounded, committed reads for the optional normal posting census. Ordinals
//! enumerate the full physical trees, including deletions and consumed rows.
//! An anchor may recur across ranges. A range alone never certifies absence:
//! the issuer must union all ranges under one basis, with complete coverage.
use super::engine_frozen_owner_set::{ANCHOR_HEIGHT, anchor_digest, identity_digest};
use super::{Manifest, Result, View, encode, model, pages, posting_segments};
use serde::Deserialize;
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};

const OP: &str = "audit_normal_ordinary_owner_census";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    op: String,
    role: String,
    offset: u64,
    limit: u64,
    root_sha256: Value,
    // Project complete height-bound subtrees. No owner proof is produced by
    // this request. The ordinary ordinal read below is the only row issuer.
    #[serde(default)]
    frontier: bool,
    // V3 also counts the small roots at the unfinished edge of every
    // forest. Keep V2's range basis and response bytes unchanged.
    #[serde(default)]
    complete_normal: bool,
}

struct Batch<'a> {
    role: &'a str,
    base: u64,
    snapshot: u64,
    height: u8,
    offset: u64,
    end: u64,
    rows: u64,
    owners: BTreeSet<[u8; 32]>,
    anchors: BTreeMap<u64, [u8; 32]>,
    frontier_limit: usize,
    frontier: Vec<(u64, u64, u64)>,
}

fn extent(start: u64, count: u64) -> Result<u64> {
    start
        .checked_add(count)
        .ok_or_else(|| "normal census extent overflow".into())
}

impl Batch<'_> {
    fn row(&mut self, raw: &[u8], value: &[u8]) -> Result<()> {
        let (key, cut) = posting_segments::normal_entry(raw, value)?;
        if cut <= self.base || cut > self.snapshot {
            return Err("normal posting outside census horizon".into());
        }
        let digest = identity_digest(&key, self.role)
            .ok_or("normal posting lacks a canonical role identity")?;
        self.owners.insert(digest);
        self.rows = extent(self.rows, 1)?;
        Ok(())
    }

    fn walk<I: pages::PageIo + ?Sized>(
        &mut self,
        io: &mut I,
        root: &pages::Root,
        start: u64,
    ) -> Result<()> {
        let limit = extent(start, root.count)?;
        if limit <= self.offset || start >= self.end {
            return Ok(());
        }
        let page = pages::audit_probe(io, root)?;
        if root.height >= self.height
            && self
                .anchors
                .insert(root.id, anchor_digest(root, self.role))
                .is_some()
        {
            return Err("normal census repeats an anchor ID".into());
        }
        // Every eligible root is partitioned by its height-h descendants.
        // The ordinary decoder has authenticated this node's body, count,
        // child summaries and height. Do not clip an anchor at either edge.
        // Unmatched subtrees must be read with the existing full row walk.
        if self.frontier_limit != 0 && root.height == self.height {
            if start < self.offset {
                return Err("normal census frontier resumes inside a subtree".into());
            }
            self.frontier.push((root.id, start, limit));
            self.rows = extent(self.rows, root.count)?;
            if self.frontier.len() == self.frontier_limit {
                self.end = limit;
            }
            return Ok(());
        }
        match page {
            pages::AuditProbe::Leaf(rows) => {
                // The authenticated leaf count equals rows.len().
                let first = self.offset.saturating_sub(start) as usize;
                let end = (self.end.min(limit) - start) as usize;
                for (key, value) in &rows[first..end] {
                    self.row(key, value)?;
                }
            }
            pages::AuditProbe::Branch { children, .. } => {
                let mut cursor = start;
                for child in children {
                    if cursor >= self.end {
                        break;
                    }
                    self.walk(io, &child, cursor)?;
                    cursor = extent(cursor, child.count)?;
                }
            }
        }
        Ok(())
    }
}

fn hex(digest: &[u8; 32]) -> String {
    const DIGITS: &[u8; 16] = b"0123456789abcdef";
    let mut text = String::with_capacity(64);
    for &byte in digest {
        text.push(DIGITS[(byte >> 4) as usize] as char);
        text.push(DIGITS[(byte & 15) as usize] as char);
    }
    text
}

pub(super) fn read(view: &mut View<'_>, manifest: &Manifest, requested: &Value) -> Result<Value> {
    census(view, manifest, requested, ANCHOR_HEIGHT)
}

pub(super) fn census<I: pages::PageIo + ?Sized>(
    io: &mut I,
    manifest: &Manifest,
    requested: &Value,
    height: u8,
) -> Result<Value> {
    let request: Request = serde_json::from_value(requested.clone()).map_err(|e| e.to_string())?;
    if request.op != OP
        || !matches!(request.role.as_str(), "current" | "events")
        || !(1..=65_536).contains(&request.limit)
        || requested.get("root_sha256").is_none()
    {
        return Err("invalid normal ordinary census request".into());
    }
    let ordinary = manifest
        .ordinary_posting_segments
        .as_ref()
        .ok_or("normal ordinary census requires a posting-segment view")?;
    ordinary.current.check()?;
    ordinary.events.check()?;
    let base = ordinary.current.base_cut();
    let snapshot = ordinary.current.latest_cut();
    if ordinary.events.base_cut() != base || ordinary.events.latest_cut() != snapshot {
        return Err("normal ordinary roles have different horizons".into());
    }
    let current = manifest
        .roots
        .get("current")
        .ok_or("frozen current role is absent")?;
    let events = manifest
        .roots
        .get("events")
        .ok_or("frozen event role is absent")?;
    let selected = if request.role == "current" {
        &ordinary.current
    } else {
        &ordinary.events
    };
    let roots: Vec<_> = selected
        .normal_roots()
        .filter(|root| request.complete_normal || root.height >= height)
        .collect();
    let basis = model::digest(&encode(&(
        if request.complete_normal {
            "rhx.complete-normal-ordinary-owner-census-root.v1"
        } else {
            "rhx.normal-ordinary-owner-census-root.v1"
        },
        &manifest.profile,
        base,
        snapshot,
        &request.role,
        current,
        events,
        height,
        &roots,
    ))?);
    if !(request.offset == 0 && request.root_sha256.is_null())
        && request.root_sha256.as_str() != Some(basis.as_str())
    {
        return Err("normal ordinary census continuation basis differs".into());
    }
    let total = roots
        .iter()
        .try_fold(0, |start, root| extent(start, root.count))?;
    let offset = request.offset;
    if offset > total || (offset == total && total != 0) {
        return Err("normal ordinary census offset is beyond its unfinished range".into());
    }
    let end = if request.frontier {
        total
    } else {
        extent(offset, request.limit.min(total - offset))?
    };
    let mut batch = Batch {
        role: &request.role,
        base,
        snapshot,
        height,
        offset,
        end,
        rows: 0,
        owners: BTreeSet::new(),
        anchors: BTreeMap::new(),
        frontier_limit: if request.frontier { request.limit as usize } else { 0 },
        frontier: Vec::new(),
    };
    let mut start = 0;
    for root in roots {
        if start >= batch.end {
            break;
        }
        // For a short root the whole top-level tree is one disjoint
        // frontier unit. Do not bind its individual leaves as separate
        // anchors. Large subtrees retain their existing anchor identities.
        batch.height = height.min(root.height);
        batch.walk(io, root, start)?;
        start = extent(start, root.count)?;
    }
    let end = batch.end;
    if batch.rows != end - offset {
        return Err("normal ordinary census returned an incomplete authenticated range".into());
    }
    let anchors: Vec<_> = batch
        .anchors
        .iter()
        .map(|(&id, hash)| (id, hex(hash)))
        .collect();
    let mut result = json!({
        "projection_profile_digest": &manifest.profile,
        "roots": {"current": current, "events": events},
        "role": request.role, "base_cut": base, "snapshot_cut": snapshot,
        "root_sha256": basis, "total_rows": total, "offset": offset, "next_offset": end,
        "complete": end == total, "anchors": anchors,
    });
    if request.frontier {
        result["frontier"] = json!(batch.frontier);
    } else {
        result["owner_sha256"] = json!(batch.owners.iter().map(hex).collect::<Vec<_>>());
    }
    if request.complete_normal {
        result["complete_normal"] = json!(true);
    }
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::engine::engine_posting_segments::OrdinarySegments;
    use crate::posting_segments::Segments;

    #[derive(Default)]
    struct Memory {
        pages: BTreeMap<u64, Vec<u8>>,
        next: u64,
    }

    impl pages::PageIo for Memory {
        fn get(&mut self, id: u64) -> Result<Vec<u8>> {
            self.pages.get(&id).cloned().ok_or("missing page".into())
        }
        fn allocate(&mut self) -> Result<u64> {
            self.next += 1;
            Ok(self.next)
        }
        fn put(&mut self, id: u64, raw: Vec<u8>) -> Result<()> {
            self.pages.insert(id, raw);
            Ok(())
        }
        fn retire(&mut self, id: u64) -> Result<()> {
            self.pages.remove(&id).ok_or("retiring missing page")?;
            Ok(())
        }
        fn page_format(&self) -> pages::PageFormat {
            pages::PageFormat::CompactV3
        }
    }

    fn request(offset: u64, limit: u64, basis: &Value) -> Value {
        json!({"op": OP, "role": "events", "offset": offset, "limit": limit, "root_sha256": basis})
    }

    // Three rows per leaf. One block makes a forest of eight, four and two
    // leaves. The first posting is a tombstone with its own unique identity.
    fn fixture(owner: &str) -> (Memory, Manifest, Vec<Vec<u8>>) {
        let mut io = Memory::default();
        let mut current = Segments::new(100);
        let mut events = Segments::new(100);
        let keys: Vec<_> = (0..42)
            .map(|n| {
                let id = if n == 0 { "removed\0only" } else { owner };
                model::encode_key(&[
                    json!("p"),
                    json!("m"),
                    json!("delegated"),
                    json!("capture"),
                    json!("f".repeat(5000)),
                    json!(format!("g{n:02}")),
                    json!(id),
                    json!(1 + n % 13),
                ])
                .unwrap()
            })
            .collect();
        let mut rows = keys
            .iter()
            .enumerate()
            .map(|(i, k)| (k.clone(), (i != 0).then(|| b"false".to_vec())));
        current.apply_sorted(&mut io, 101, |_, _| Ok(None)).unwrap();
        events
            .apply_sorted(&mut io, 101, |_, _| Ok(rows.next()))
            .unwrap();
        assert_eq!(
            events.normal_roots().map(|r| r.height).collect::<Vec<_>>(),
            [3, 2, 1]
        );
        let mut manifest = Manifest::empty("profile".into());
        manifest.ordinary_posting_segments = Some(OrdinarySegments { current, events });
        (io, manifest, keys)
    }

    fn expected(keys: &[Vec<u8>]) -> Value {
        let owners: BTreeSet<_> = keys
            .iter()
            .map(|k| hex(&identity_digest(k, "events").unwrap()))
            .collect();
        json!(owners)
    }

    #[test]
    fn complete_ranges_include_short_roots_and_keep_disjoint_legacy_anchors() {
        let (mut io, manifest, keys) = fixture("owner");
        let mut query = request(0, 65536, &Value::Null);
        let old = census(&mut io, &manifest, &query, 2).unwrap();
        assert!(old.get("complete_normal").is_none());
        query["complete_normal"] = json!(true);
        let new = census(&mut io, &manifest, &query, 2).unwrap();
        assert_eq!(new["complete_normal"], true);
        assert_eq!(new["total_rows"], 42);
        assert_eq!(new["owner_sha256"], expected(&keys));
        assert_ne!(old["root_sha256"], new["root_sha256"]);
        for anchor in old["anchors"].as_array().unwrap() {
            assert!(new["anchors"].as_array().unwrap().contains(anchor));
        }
        query["offset"] = json!(36);
        query["root_sha256"] = old["root_sha256"].clone();
        assert!(census(&mut io, &manifest, &query, 2).is_err());
        query["root_sha256"] = new["root_sha256"].clone();
        query["frontier"] = json!(true);
        let end = census(&mut io, &manifest, &query, 2).unwrap();
        let last = manifest.ordinary_posting_segments.as_ref().unwrap().events.normal_roots().last().unwrap();
        assert_eq!(end["frontier"], json!([[last.id,36,42]]));
        assert_eq!(end["complete_normal"], true);
        assert_eq!(end["complete"], true);
        query["offset"] = json!(37);
        assert!(census(&mut io, &manifest, &query, 2).is_err());
        query["frontier"] = json!(false);
        let tail = census(&mut io, &manifest, &query, 2).unwrap();
        assert_eq!(tail["owner_sha256"], expected(&keys[37..]));
        assert_eq!(tail["anchors"], end["anchors"]);
        io.pages.remove(&last.id);
        assert!(census(&mut io, &manifest, &query, 2).is_err());
    }

    #[test]
    fn frontier_partitions_the_same_pinned_normal_ordinal_space() {
        let (mut io, manifest, keys) = fixture("owner");
        let roots: Vec<_> = manifest.ordinary_posting_segments.as_ref().unwrap()
            .events.normal_roots().collect();
        let pages::AuditProbe::Branch { children, .. } =
            pages::audit_probe(&mut io, roots[0]).unwrap() else { panic!() };
        let project = |offset, limit, pin: &Value| {
            let mut q = request(offset, limit, pin);
            q["frontier"] = json!(true);
            q
        };
        let full = census(&mut io, &manifest, &request(0, 36, &Value::Null), 2).unwrap();
        let first = census(&mut io, &manifest, &project(0, 2, &Value::Null), 2).unwrap();
        let pin = &first["root_sha256"];
        assert_eq!(pin, &full["root_sha256"]);
        assert!(first.get("owner_sha256").is_none());
        assert_eq!(first["frontier"], json!([[children[0].id, 0, 12], [children[1].id, 12, 24]]));
        assert_eq!(first["next_offset"], 24);
        assert_eq!(first["complete"], false);
        let last = census(&mut io, &manifest, &project(24, 2, pin), 2).unwrap();
        assert_eq!(last["frontier"], json!([[roots[1].id, 24, 36]]));
        assert_eq!(last["complete"], true);
        let entire = census(&mut io, &manifest, &project(0, 4, pin), 2).unwrap();
        assert_eq!(entire["anchors"], full["anchors"]);
        let changed = census(&mut io, &manifest, &request(12, 12, pin), 2).unwrap();
        assert_eq!(changed["owner_sha256"], expected(&keys[12..24]));
        assert!(census(&mut io, &manifest, &project(11, 2, pin), 2).is_err());
        assert!(census(&mut io, &manifest, &project(12, 2, &Value::Null), 2).is_err());
        let empty = census(&mut io, &manifest, &project(0, 1, &Value::Null), ANCHOR_HEIGHT).unwrap();
        assert_eq!(empty["frontier"], json!([]));
        assert_eq!(empty["complete"], true);

        let pages::AuditProbe::Branch { children: below, .. } =
            pages::audit_probe(&mut io, &children[0]).unwrap() else { panic!() };
        io.pages.remove(&below[0].id);
        // Projection does not visit descendants. A physical census of this
        // interval still must visit them; a damaged frontier itself fails.
        assert_eq!(census(&mut io, &manifest, &project(0, 2, pin), 2).unwrap(), first);
        assert!(census(&mut io, &manifest, &request(0, 12, pin), 2).is_err());
        io.pages.get_mut(&children[0].id).unwrap()[0] ^= 1;
        assert!(census(&mut io, &manifest, &project(0, 2, pin), 2).is_err());
    }

    #[test]
    fn ranges_cover_complete_physical_roots_and_repeat_overlapping_anchors() {
        let (mut io, manifest, keys) = fixture("owner");
        let roots: Vec<_> = manifest
            .ordinary_posting_segments
            .as_ref()
            .unwrap()
            .events
            .normal_roots()
            .collect();
        let pages::AuditProbe::Branch { children, .. } =
            pages::audit_probe(&mut io, roots[0]).unwrap()
        else {
            panic!()
        };
        let anchors = |nodes: &[&pages::Root]| {
            let pairs: BTreeSet<_> = nodes
                .iter()
                .map(|r| (r.id, hex(&anchor_digest(r, "events"))))
                .collect();
            json!(pairs)
        };
        // A non-eligible top-level tree is outside the physical row count.
        io.pages.remove(&roots[2].id);
        let first = census(&mut io, &manifest, &request(0, 13, &Value::Null), 2).unwrap();
        let basis = &first["root_sha256"];
        let second = census(&mut io, &manifest, &request(13, 13, basis), 2).unwrap();
        let last = census(&mut io, &manifest, &request(26, 13, basis), 2).unwrap();
        assert_eq!(first["total_rows"], 36);
        assert_eq!(first["base_cut"], 100);
        assert_eq!(first["snapshot_cut"], 101);
        assert_eq!(first["roots"], json!({"current": null, "events": null}));
        assert_eq!(first["next_offset"], 13);
        assert_eq!(second["next_offset"], 26);
        assert_eq!(last["next_offset"], 36);
        assert_eq!(first["complete"], false);
        assert_eq!(second["complete"], false);
        assert_eq!(last["complete"], true);
        assert_eq!(first["owner_sha256"], expected(&keys[..13]));
        assert_eq!(second["owner_sha256"], expected(&keys[13..26]));
        assert_eq!(last["owner_sha256"], expected(&keys[26..36]));
        assert_eq!(
            first["anchors"],
            anchors(&[roots[0], &children[0], &children[1]])
        );
        assert_eq!(
            second["anchors"],
            anchors(&[roots[0], &children[1], roots[1]])
        );
        assert_eq!(last["anchors"], anchors(&[roots[1]]));
        let whole = census(&mut io, &manifest, &request(0, 65_536, basis), 2).unwrap();
        assert_eq!(whole["owner_sha256"], expected(&keys[..36]));
        assert_eq!(
            whole["anchors"],
            anchors(&[roots[0], roots[1], &children[0], &children[1]])
        );
        let empty = census(
            &mut io,
            &manifest,
            &request(0, 1, &Value::Null),
            ANCHOR_HEIGHT,
        )
        .unwrap();
        assert_eq!(empty["total_rows"], 0);
        assert_eq!(empty["next_offset"], 0);
        assert_eq!(empty["complete"], true);
        assert_eq!(empty["owner_sha256"], json!([]));
        assert_eq!(empty["anchors"], json!([]));
        // A damaged second root is visited only in a range that reaches it.
        io.pages.get_mut(&roots[1].id).unwrap()[0] ^= 1;
        assert!(census(&mut io, &manifest, &request(0, 13, basis), 2).is_ok());
        assert!(census(&mut io, &manifest, &request(13, 13, basis), 2).is_err());
    }

    #[test]
    fn continuation_pins_snapshot_role_profile_both_bases_and_normal_forest() {
        let (mut io, manifest, _) = fixture("owner");
        let start = request(0, 1, &Value::Null);
        let first = census(&mut io, &manifest, &start, 2).unwrap();
        let basis = &first["root_sha256"];
        let next = request(1, 1, basis);
        let (mut other_io, other, _) = fixture("other");
        assert!(census(&mut other_io, &other, &next, 2).is_err());
        let mut altered = manifest.clone();
        altered.profile.push('x');
        assert!(census(&mut io, &altered, &next, 2).is_err());
        for role in ["current", "events"] {
            let mut altered = manifest.clone();
            let root = pages::bulk_leaf(&mut io, vec![(vec![4], vec![7])]).unwrap();
            altered.roots.insert(role.into(), Some(root));
            assert!(census(&mut io, &altered, &next, 2).is_err());
        }
        let mut altered = manifest.clone();
        let roles = altered.ordinary_posting_segments.as_mut().unwrap();
        roles
            .events
            .apply_sorted(&mut io, 102, |_, _| Ok(None))
            .unwrap();
        assert!(census(&mut io, &altered, &start, 2).is_err());
        altered
            .ordinary_posting_segments
            .as_mut()
            .unwrap()
            .current
            .apply_sorted(&mut io, 102, |_, _| Ok(None))
            .unwrap();
        assert!(census(&mut io, &altered, &next, 2).is_err());
        let mut switched = request(0, 1, basis);
        switched["role"] = json!("current");
        let mut extra = start.clone();
        extra["extra"] = json!(false);
        let mut missing = start.clone();
        missing.as_object_mut().unwrap().remove("root_sha256");
        for invalid in [
            switched,
            extra,
            missing,
            request(1, 1, &Value::Null),
            request(0, 0, basis),
            request(0, 65_537, basis),
            request(36, 1, basis),
            request(u64::MAX, 1, basis),
        ] {
            assert!(census(&mut io, &manifest, &invalid, 2).is_err());
        }
        assert!(extent(u64::MAX, 1).is_err());
    }

    #[test]
    fn counts_the_physical_prefix_even_when_the_merge_has_consumed_it() {
        let mut io = Memory::default();
        let mut current = Segments::new(0);
        let mut events = Segments::new(0);
        // Interleaved runs leave both inputs partially consumed after one
        // merge step. Only a height-zero threshold can select their front leaves.
        for cut in 1_u64..=2 {
            let mut rows = (0_u64..1024).map(|n| {
                let owner = format!("owner-{:04}", 2 * n + cut);
                let key = model::encode_key(&[
                    json!("p"),
                    json!("m"),
                    json!("delegated"),
                    json!("capture"),
                    json!("content"),
                    json!("abc"),
                    json!(owner),
                ])
                .unwrap();
                (key, Some(b"true".to_vec()))
            });
            current
                .apply_sorted(&mut io, cut, |_, _| Ok(rows.next()))
                .unwrap();
            events.apply_sorted(&mut io, cut, |_, _| Ok(None)).unwrap();
        }
        let physical: u64 = current.normal_roots().map(|root| root.count).sum();
        assert!(physical > 2048);
        let mut manifest = Manifest::empty("profile".into());
        manifest.ordinary_posting_segments = Some(OrdinarySegments { current, events });
        let mut query = request(0, 65_536, &Value::Null);
        query["role"] = json!("current");
        let full = census(&mut io, &manifest, &query, 0).unwrap();
        assert_eq!(full["total_rows"], physical);
        assert_eq!(full["next_offset"], physical);
        assert_eq!(full["owner_sha256"].as_array().unwrap().len(), 2048);
        query["complete_normal"] = json!(true);
        let all = census(&mut io, &manifest, &query, ANCHOR_HEIGHT).unwrap();
        assert_eq!(all["total_rows"], physical);
        assert_eq!(all["owner_sha256"], full["owner_sha256"]);
    }

    #[test]
    fn every_physical_row_requires_normal_framing_canonical_identity_and_cut() {
        let (mut io, manifest, _) = fixture("owner");
        let mut root = manifest
            .ordinary_posting_segments
            .as_ref()
            .unwrap()
            .events
            .normal_roots()
            .next()
            .unwrap()
            .clone();
        let rows = loop {
            match pages::audit_probe(&mut io, &root).unwrap() {
                pages::AuditProbe::Leaf(rows) => break rows,
                pages::AuditProbe::Branch { children, .. } => root = children[0].clone(),
            }
        };
        let (raw, value) = &rows[0];
        let mut batch = Batch {
            role: "events",
            base: 100,
            snapshot: 101,
            height: 2,
            offset: 0,
            end: 1,
            rows: 0,
            owners: BTreeSet::new(),
            anchors: BTreeMap::new(),
            frontier_limit: 0,
            frontier: Vec::new(),
        };
        assert!(batch.row(&[], value).is_err());
        assert!(batch.row(raw, &[0, 1]).is_err());
        batch.role = "current";
        assert!(batch.row(raw, value).is_err());
        batch.role = "events";
        batch.base = 101;
        assert!(batch.row(raw, value).is_err());
        batch.base = 100;
        batch.snapshot = 100;
        assert!(batch.row(raw, value).is_err());
        assert_eq!(batch.rows, 0);
        batch.snapshot = 101;
        batch.row(raw, value).unwrap();
        assert_eq!(batch.rows, 1);
    }
}
