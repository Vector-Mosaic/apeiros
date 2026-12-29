//! A single trusted, read-only child repairs both role gaps. Each step
//! rechecks the actual committed descriptor in State::read. No reader ever
//! accepts claimed coverage, a page coordinate or owner bytes from the wire.
use super::{
    Descriptor, Manifest, Result, View,
    engine_frozen_owner_set::{FrozenOwnerSet, admitted},
    engine_posting_segments::PostingIdentity,
    pages, posting_segments,
};
use posting_segments::identity::lineage::{self, Plan};
use serde_json::{Value, json};
use std::hash::{DefaultHasher, Hasher};
use std::sync::Arc;
use std::time::{Duration, Instant};

pub(super) const OP: &str = "audit_ordinary_identity_lineage";
const ROLES: [&str; 2] = ["current", "events"];
unsafe extern "C" {
    fn rx_lineage_read_transaction(db: *mut std::ffi::c_void) -> std::ffi::c_int;
}

// This maps a known canonical subject to a digest already accounted for
// in this audit. A hash hit alone never allows omission. The exact prefix,
// arbitrary precision event revision, owner and both plain UTF-8 components
// must match. Other keys use the same typed decoder as the ordinary writer.
#[derive(Default)]
struct Seen {
    slots: Vec<Option<PostingIdentity>>,
    misses: u64,
}

impl Seen {
    fn include(&mut self, plan: &mut Plan, set: &FrozenOwnerSet, key: &[u8]) -> Result<()> {
        if self.slots.is_empty() {
            self.slots.resize_with(1 << 15, || None);
        }
        let mut h = DefaultHasher::new();
        h.write(&key[key.len().saturating_sub(32)..]);
        let index = h.finish() as usize & (self.slots.len() - 1);
        let slot = &mut self.slots[index];
        if slot
            .as_ref()
            .is_some_and(|item| item.matches_plain_pair(key))
        {
            return Ok(());
        }
        if let Some(id) = set.audit_identity(key, plan.name, slot)? {
            plan.include(&id);
        }
        self.misses = self.misses.saturating_add(1);
        Ok(())
    }
}

pub(super) struct Audit {
    descriptor: Descriptor,
    grant: u64,
    pin: [u8; 32],
    set: Arc<FrozenOwnerSet>,
    plans: [Plan; 2],
    seen: [Seen; 2],
    pages: [u64; 2],
    pending: Option<(usize, std::vec::IntoIter<pages::Entry>)>,
}

fn progress(plan: &Plan, pages: u64, attachment: &str) -> Value {
    json!({"total_rows":plan.total,"covered_rows":plan.covered,"scanned_rows":plan.scanned,
           "remaining_rows":plan.total-plan.covered-plan.scanned,"pages":pages,"attachment":attachment})
}

fn report(audit: &Audit, status: &str) -> Value {
    let role = |i: usize| {
        let plan = &audit.plans[i];
        progress(
            plan,
            audit.pages[i],
            if status == "already_covered" {
                "covered"
            } else {
                plan.attachment(audit.grant)
            },
        )
    };
    json!({"status":status,"snapshot_cut":audit.plans[0].cut,
           "projection_profile_digest":audit.descriptor.projection_profile_digest,
           "current":role(0),"events":role(1),
           "done":audit.done(),"published":status=="published"})
}

fn unavailable(cut: u64, profile: &str) -> Value {
    json!({"status":"unavailable","snapshot_cut":cut,"projection_profile_digest":profile,
           "done":false,"published":false})
}

impl Audit {
    fn build(
        descriptor: Descriptor,
        grant: u64,
        manifest: &Manifest,
        set: Arc<FrozenOwnerSet>,
    ) -> Option<Self> {
        let ordinary = manifest.ordinary_posting_segments.as_ref()?;
        let role = |name: &'static str| {
            let normal = set.normal(name)?;
            let segments = match name {
                "current" => &ordinary.current,
                "events" => &ordinary.events,
                _ => return None,
            };
            let pin = normal.complete_pin?;
            let plan = Plan::from_segments(name, segments, &pin, |root| normal.covers(root))?;
            Some((pin, plan))
        };
        let (pin, a) = role("current")?;
        let (other, b) = role("events")?;
        if pin != other || a.base != b.base || a.cut != b.cut {
            return None;
        }
        Some(Self {
            descriptor,
            grant,
            pin,
            set,
            plans: [a, b],
            seen: Default::default(),
            pages: [0; 2],
            pending: None,
        })
    }

    fn stale(&self) -> bool {
        self.plans
            .iter()
            .any(|plan| plan.attachment(self.grant) == "stale")
    }

    fn done(&self) -> bool {
        self.pending.is_none() && self.plans.iter().all(Plan::done)
    }

    fn advance<I: pages::PageIo + ?Sized>(&mut self, view: &mut I, limit: u64) -> Result<()> {
        let deadline = Instant::now() + Duration::from_millis(200);
        let mut rows = 0;
        let mut visits = 0;
        // Check between pages and within a large leaf. One ongoing SQLite
        // call can outlast this timeslice, but there are no writer locks.
        while rows < limit && visits < 8192 && !self.done() {
            if visits != 0 && Instant::now() >= deadline {
                break;
            }
            visits += 1;
            if let Some((i, iter)) = self.pending.as_mut() {
                let i = *i;
                let plan = &mut self.plans[i];
                for (key, value) in iter.by_ref().take((limit - rows).min(256) as usize) {
                    // The complete compact page was authenticated before
                    // entry. Never clip a deletion or a consumed prefix.
                    let (body, cut) = posting_segments::normal_entry(&key, &value)?;
                    if cut <= plan.base || cut > plan.cut {
                        return Err("physical posting outside audit horizon".into());
                    }
                    self.seen[i].include(plan, &self.set, &body)?;
                    plan.scanned = plan
                        .scanned
                        .checked_add(1)
                        .filter(|&n| n <= plan.total - plan.covered)
                        .ok_or("lineage leaf exceeds physical extent")?;
                    rows += 1;
                }
                if iter.len() == 0 {
                    self.pending = None;
                }
                continue;
            }
            let i = usize::from(self.plans[0].done());
            let plan = &mut self.plans[i];
            let root = plan.roots.pop().ok_or("lineage traversal ended early")?;
            let normal = self.set.normal(plan.name).ok_or("missing normal set")?;
            if normal.covers(&root) {
                plan.covered = plan
                    .covered
                    .checked_add(root.count)
                    .filter(|&n| n <= plan.total - plan.scanned)
                    .ok_or("anchor exceeds physical extent")?;
                continue;
            }
            self.pages[i] += 1;
            match pages::audit_probe(view, &root)? {
                pages::AuditProbe::Leaf(entries) => {
                    self.pending = Some((i, entries.into_iter()));
                }
                pages::AuditProbe::Branch { children, .. } => {
                    plan.roots.extend(children.into_iter().rev());
                }
            }
        }
        Ok(())
    }
}

fn readonly(view: &View<'_>) -> bool {
    // SAFETY: the current extension callback owns this SQLite connection.
    !view.overlay && unsafe { rx_lineage_read_transaction(view.db.0) == 1 }
}

pub(super) fn read(
    view: &mut View<'_>,
    manifest: &Manifest,
    descriptor: Descriptor,
    body: &Value,
    resident: &mut Option<Audit>,
) -> Result<Value> {
    let grant = lineage::authorized().ok_or("lineage read outside authorized audit child")?;
    if !readonly(view) {
        return Err("lineage audit requires a read-only pinned transaction".into());
    }
    let action = body["action"].as_str().ok_or("lineage requires action")?;
    let object = body.as_object().ok_or("lineage request shape")?;
    if object.len() != if action == "step" { 3 } else { 2 } || body["op"] != OP {
        return Err("lineage request shape".into());
    }
    let mut audit = if action == "begin" {
        if resident.is_some() {
            return Err("lineage already started".into());
        }
        let cut = manifest
            .ordinary_posting_segments
            .as_ref()
            .ok_or("no ordinary segments")?
            .current
            .latest_cut();
        let Some(set) = admitted(view, manifest) else {
            return Ok(unavailable(cut, &manifest.profile));
        };
        let Some(audit) = Audit::build(descriptor, grant, manifest, set) else {
            return Ok(unavailable(cut, &manifest.profile));
        };
        if audit.done() {
            return Ok(report(&audit, "already_covered"));
        }
        if !lineage::start(grant, &audit.plans) {
            return Ok(unavailable(cut, &manifest.profile));
        }
        audit
    } else {
        let old = resident.take().ok_or("no active lineage audit")?;
        if old.grant != grant || old.descriptor != descriptor {
            return Err("lineage source changed".into());
        }
        old
    };
    if audit.stale() {
        return Ok(report(&audit, "stale"));
    }
    match action {
        "begin" => (),
        "step" => {
            let limit = body["limit"]
                .as_u64()
                .filter(|n| (1..=1_048_576).contains(n))
                .ok_or("invalid lineage step limit")?;
            // Aggregate once per step in the existing connection-local stats.
            // A memo hit does no extra work. Anchored rows never enter Seen.
            let before = [0usize, 1].map(|i| (audit.plans[i].scanned, audit.seen[i].misses));
            audit.advance(view, limit)?;
            for (i, (scanned, misses)) in before.into_iter().enumerate() {
                let rows = audit.plans[i].scanned - scanned;
                if rows != 0 {
                    let decoded = audit.seen[i].misses - misses;
                    let role = ROLES[i];
                    view.count(&format!("ordinary_{role}_audit_memo_misses"), decoded);
                    view.count(&format!("ordinary_{role}_audit_memo_hits"), rows - decoded);
                }
            }
        }
        "publish" => {
            if !audit.done() {
                return Err("cannot publish incomplete lineage".into());
            }
            // Inspect both roles of the installed immutable asset again.
            let set = admitted(view, manifest).ok_or("lineage lost the installed census")?;
            if !ROLES
                .iter()
                .all(|name| set.normal(name).and_then(|n| n.complete_pin) == Some(audit.pin))
                || !readonly(view)
            {
                return Err("lineage authority changed".into());
            }
            let status = if lineage::finish(grant, &audit.plans) {
                "published"
            } else {
                "stale"
            };
            return Ok(report(&audit, status));
        }
        _ => return Err("unknown lineage action".into()),
    }
    if !readonly(view) || lineage::authorized() != Some(grant) || audit.stale() {
        return Ok(report(&audit, "stale"));
    }
    let out = report(&audit, if audit.done() { "ready" } else { "scanning" });
    *resident = Some(audit);
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::super::engine_frozen_owner_set::{anchor_digest, bind_for_test, identity_digest};
    use super::super::engine_posting_segments::OrdinarySegments;
    use super::*;
    use crate::model;
    use std::collections::BTreeMap;

    #[derive(Default)]
    struct Memory {
        pages: BTreeMap<u64, Vec<u8>>,
        next: u64,
    }
    impl pages::PageIo for Memory {
        fn get(&mut self, id: u64) -> Result<Vec<u8>> {
            self.pages.get(&id).cloned().ok_or("missing page".into())
        }
        fn put(&mut self, id: u64, bytes: Vec<u8>) -> Result<()> {
            assert!(self.pages.insert(id, bytes).is_none());
            Ok(())
        }
        fn allocate(&mut self) -> Result<u64> {
            self.next += 1;
            Ok(self.next)
        }
        fn retire(&mut self, _: u64) -> Result<()> {
            panic!("audit retired a page")
        }
        fn page_format(&self) -> pages::PageFormat {
            pages::PageFormat::CompactV3
        }
    }

    fn key(role: &str, gram: &str, owner: &str, revision: u64) -> Vec<u8> {
        let mut parts = vec![
            json!("p"),
            json!("m"),
            json!("delegated"),
            json!("capture"),
            json!("content"),
            json!(gram),
            json!(owner),
        ];
        if role == "events" {
            parts.push(json!(revision));
        }
        model::encode_key(&parts).unwrap()
    }

    fn coordinate(key: &[u8], cut: u64) -> Vec<u8> {
        let mut body = vec![];
        for &b in key {
            body.push(b);
            if b == 0 {
                body.push(255);
            }
        }
        body.extend([0, 0]);
        body.extend(cut.to_be_bytes());
        body
    }

    fn hex(bytes: &[u8; 32]) -> String {
        bytes.iter().map(|b| format!("{b:02x}")).collect()
    }

    fn audit(roots: [Option<pages::Root>; 2], known: Option<(&pages::Root, &[u8])>) -> Audit {
        let mut m = Manifest::empty("test".into());
        let mut one = posting_segments::Segments::new(5);
        let old = one.clone();
        // Make a genuine horizon of nine, without inventing other rows.
        let mut io = Memory::default();
        for cut in 6..=9 {
            one.apply_sorted(&mut io, cut, |_, _| Ok(None)).unwrap();
        }
        m.ordinary_posting_segments = Some(OrdinarySegments {
            current: one.clone(),
            events: one.clone(),
        });
        let empty =
            json!({"root_sha256":"0".repeat(64),"anchors":[],"total_rows":0,"owner_sha256":[]});
        let mut asset = json!({
            "schema":"rhx.frozen-ordinary-owner-set.v3","projection_profile_digest":"test","base_cut":5,
            "roots":{"current":null,"events":null},"owner_sha256":[],
            "row_counts":{"current":0,"events":0},"normal":{"snapshot_cut":6,"current":empty,"events":empty}
        });
        if let Some((anchor, key)) = known {
            asset["normal"]["current"] = json!({"root_sha256":"0".repeat(64),
                "anchors":[[anchor.id,hex(&anchor_digest(anchor,"current"))]], "total_rows":anchor.count,
                "owner_sha256":[hex(&identity_digest(key,"current").unwrap())]});
        }
        let set = Arc::new(bind_for_test(&asset, &m).unwrap());
        let pin = set.normal("current").unwrap().complete_pin.unwrap();
        let mut plans = ROLES.map(|role| Plan::fixture(role, &old, &pin));
        for (plan, root) in plans.iter_mut().zip(roots) {
            plan.cut = 9;
            if let Some(root) = root {
                plan.total = root.count;
                plan.roots.push(root);
            }
        }
        Audit {
            descriptor: m.descriptor().unwrap(),
            grant: 1,
            pin,
            set,
            plans,
            seen: Default::default(),
            pages: [0; 2],
            pending: None,
        }
    }

    #[test]
    fn every_reply_identifies_the_pinned_cut_and_profile() {
        let a = audit([None, None], None);
        for status in ["already_covered", "scanning", "ready", "published", "stale"] {
            let page = report(&a, status);
            assert_eq!(page["snapshot_cut"], 9);
            assert_eq!(
                page["projection_profile_digest"],
                a.descriptor.projection_profile_digest
            );
        }
        let page = unavailable(8, "another");
        assert_eq!(page["snapshot_cut"], 8);
        assert_eq!(page["projection_profile_digest"], "another");
    }

    #[test]
    fn pinned_anchors_only_exclude_their_own_subtree_and_tombstones_survive_paging() {
        let mut io = Memory::default();
        let prior = key("current", "a", "issued", 0);
        let a = pages::bulk_leaf(&mut io, vec![(coordinate(&prior, 6), vec![1, 0])]).unwrap();
        let lost = key("current", "b", "deleted", 0);
        let after = key("current", "c", "after", 0);
        let b = pages::bulk_leaf(
            &mut io,
            vec![
                (coordinate(&lost, 7), vec![0]),
                (coordinate(&after, 9), vec![1, 1]),
            ],
        )
        .unwrap();
        let top = pages::bulk_branch(&mut io, vec![a.clone(), b]).unwrap();
        let event = key("events", "d", "old\0owner", 1);
        let next = key("events", "d", "old\0owner", 2);
        let e = pages::bulk_leaf(
            &mut io,
            vec![
                (coordinate(&event, 7), vec![0]),
                (coordinate(&next, 8), vec![1]),
            ],
        )
        .unwrap();
        let mut scan = audit([Some(top), Some(e)], Some((&a, &prior)));
        // The pinned old subtree itself need not be selected. All unproven
        // physical rows are required even before the run's logical frontier.
        io.pages.remove(&a.id);
        for completed in 1..=4 {
            scan.advance(&mut io, 1).unwrap();
            assert_eq!(scan.plans[0].scanned + scan.plans[1].scanned, completed);
            assert_eq!(scan.done(), completed == 4);
        }
        assert_eq!(scan.plans[0].covered, 1);
        assert_eq!(scan.pages, [2, 1]);
        for (i, keys) in [[lost, after], [event, next]].iter().enumerate() {
            for k in keys {
                assert!(!scan.plans[i].excludes(&identity_digest(k, ROLES[i]).unwrap()));
            }
        }
        assert!(
            scan.plans[1].excludes(
                &identity_digest(&key("events", "d", "old\0owner", 3), "events").unwrap()
            )
        );
    }

    #[test]
    fn malformed_physical_evidence_or_stale_anchor_never_satisfies_the_extent() {
        let good = key("current", "a", "issued", 0);
        for (row, value) in [
            (coordinate(&good, 5), vec![0]),
            (coordinate(&good, 10), vec![0]),
            (coordinate(&good, 7), vec![0, 1]),
            (coordinate(&key("events", "b", "issued", 0), 7), vec![1]),
            (vec![1, 0], vec![1]),
        ] {
            let mut io = Memory::default();
            let root = pages::bulk_leaf(&mut io, vec![(row, value)]).unwrap();
            let mut scan = audit([Some(root), None], None);
            assert!(scan.advance(&mut io, 2).is_err());
            assert!(!scan.done());
        }
        let mut io = Memory::default();
        let root = pages::bulk_leaf(&mut io, vec![(coordinate(&good, 6), vec![1])]).unwrap();
        let mut stale = root.clone();
        stale.digest[0] ^= 1;
        let mut scan = audit([Some(root.clone()), None], Some((&stale, &good)));
        io.pages.get_mut(&root.id).unwrap()[0] ^= 1;
        assert!(scan.advance(&mut io, 1).is_err());
        assert!(!scan.done());
    }

    #[test]
    fn audited_rows_distinguish_inventoried_tombstones_memo_hits_and_new_revisions() {
        let mut io = Memory::default();
        // Same suffix bucket regardless of the field/gram pair.
        let owner = format!("issued\0{}", "水".repeat(16));
        let old = key("current", "original", &owner, 0);
        let anchor = pages::bulk_leaf(&mut io, vec![(coordinate(&old, 6), vec![1])]).unwrap();
        let rows = |role, revision| {
            ["a", "b", "c\0d"].map(|gram| {
                let raw = key(role, gram, &owner, revision);
                (coordinate(&raw, 7), vec![0])
            })
        };
        let current = pages::bulk_leaf(&mut io, rows("current", 0).to_vec()).unwrap();
        let mut events = rows("events", 11).to_vec();
        let added = key("events", "d", &owner, 12);
        events.push((coordinate(&added, 8), vec![1]));
        let events = pages::bulk_leaf(&mut io, events).unwrap();
        let mut scan = audit([Some(current), Some(events)], Some((&anchor, &old)));
        for _ in 0..7 {
            scan.advance(&mut io, 1).unwrap();
        }
        assert!(scan.done());
        // 'b' reuses 'a'. The escaped gram still takes the canonical path.
        assert_eq!((scan.plans[0].scanned, scan.seen[0].misses), (3, 2));
        assert_eq!((scan.plans[1].scanned, scan.seen[1].misses), (4, 3));
        // The current identity is already in the pinned set. Its tombstones
        // add no supplementary bits. Both new event identities must be added.
        assert!(scan.plans[0].excludes(&identity_digest(&old, "current").unwrap()));
        for revision in [11, 12] {
            let raw = key("events", "query", &owner, revision);
            assert!(!scan.plans[1].excludes(&identity_digest(&raw, "events").unwrap()));
        }
    }

    #[test]
    fn large_and_invalid_keys_never_replace_a_verified_memo() {
        let mut scan = audit([None, None], None);
        let owner = "a".repeat(48);
        let first = key("current", "a", &owner, 0);
        let large = key("current", "b", &format!("{}{owner}", "x".repeat(512)), 0);
        let malformed = &first[1..];
        let seen = &mut scan.seen[0];
        let plan = &mut scan.plans[0];
        seen.include(plan, &scan.set, &first).unwrap();
        seen.include(plan, &scan.set, &large).unwrap();
        assert!(!plan.excludes(&identity_digest(&large, "current").unwrap()));
        assert!(seen.include(plan, &scan.set, malformed).is_err());
        seen.include(plan, &scan.set, &first).unwrap();
        assert_eq!(seen.misses, 2);
    }

    #[test]
    fn equal_suffix_does_not_hide_another_owner_or_malformed_middle() {
        let mut scan = audit([None, None], None);
        let tail = "Q".repeat(40);
        for prefix in ["a", "b"] {
            for gram in ["a", "b", "b\0c"] {
                let raw = key("current", gram, &format!("{prefix}{tail}"), 0);
                scan.seen[0]
                    .include(&mut scan.plans[0], &scan.set, &raw)
                    .unwrap();
                assert!(!scan.plans[0].excludes(&identity_digest(&raw, "current").unwrap()));
            }
        }
        let mut malformed = key("current", "ab", &format!("b{tail}"), 0);
        let at = malformed.windows(5).position(|w| w == b"sab\0\0").unwrap();
        malformed[at + 1] = 255;
        assert!(
            scan.seen[0]
                .include(&mut scan.plans[0], &scan.set, &malformed)
                .is_err()
        );
    }
}
