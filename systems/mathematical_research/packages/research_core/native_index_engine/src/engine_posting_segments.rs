//! Native current and revision-event inverse maps after a posting-profile adoption.
//! Preserve each frozen ordinary root and the role's original edit semantics.
use super::engine_frozen_owner_set::{FrozenOwnerSet, admitted};
use super::*;
use crate::native_save_scratch::AssignmentMap;
use crate::posting_segments::{LOOKUP_BATCH_KEYS, Segments};
use std::collections::VecDeque;

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct OrdinarySegments {
    pub(super) current: Segments,
    pub(super) events: Segments,
}

fn role<'a>(m: &'a Manifest, name: &str) -> Option<&'a Segments> {
    let ordinary = m.ordinary_posting_segments.as_ref()?;
    match name {
        "current" => Some(&ordinary.current),
        "events" => Some(&ordinary.events),
        _ => None,
    }
}

pub(super) fn bind_fresh_ordinary(m: &mut Manifest, cut: u64) -> Result<()> {
    if m.ordinary_posting_segments.is_some()
        || !m.roots.contains_key("current")
        || !m.roots.contains_key("events")
        || m.temporal
            .as_ref()
            .is_none_or(|state| state.tree.latest_cut != cut)
    {
        return Err("cannot bind ordinary posting segments to this horizon".into());
    }
    m.ordinary_posting_segments = Some(OrdinarySegments {
        current: Segments::new(cut),
        events: Segments::new(cut),
    });
    Ok(())
}

pub(super) fn bind_ordinary_base(
    m: &mut Manifest,
    previous_cut: u64,
    successor_cut: u64,
) -> Result<()> {
    if previous_cut.checked_add(1) != Some(successor_cut) {
        return Err("ordinary posting adoption requires the next cut".into());
    }
    bind_fresh_ordinary(m, successor_cut)
}

pub(super) fn get<I: pages::PageIo + ?Sized>(
    io: &mut I,
    m: &Manifest,
    name: &str,
    key: &[u8],
) -> Result<Option<Vec<u8>>> {
    if let Some(overlay) = role(m, name) {
        if let Some(value) = overlay.selection(io, key, overlay.latest_cut())? {
            return Ok(value);
        }
    }
    pages::get(io, m.roots[name].as_ref(), key)
}

pub(super) fn seek<I: pages::PageIo + ?Sized>(
    io: &mut I,
    m: &Manifest,
    name: &str,
    bound: Option<&[u8]>,
    reverse: bool,
    strict: bool,
) -> Result<Option<pages::Entry>> {
    let base = m.roots[name].as_ref();
    match role(m, name) {
        Some(overlay) => overlay.merged_seek(
            io,
            bound,
            reverse,
            strict,
            overlay.latest_cut(),
            |io, bound, backwards, exclusive| pages::seek(io, base, bound, backwards, exclusive),
        ),
        None => pages::seek(io, base, bound, reverse, strict),
    }
}

// The source role plans already live in bounded TEMP storage. Do not collect
// the whole role or execute a legacy-tree seek for every gram. At most one
// maximum-width record extends the working-byte batch limit.
const BATCH_BYTES: usize = 1024 * 1024;
// Resolve several ordered probe batches against the same unmodified
// predecessor. Earlier output can otherwise move a still-useful posting
// subtree before later keys get to use its authenticated exclusions.
// The lookup and merge batch sizes themselves are unchanged.
const PENDING_KEYS: usize = 8 * LOOKUP_BATCH_KEYS;

enum Preimage {
    Exact(Option<Vec<u8>>),
    Observed,
}
struct Update {
    key: Vec<u8>,
    before: Preimage,
    value: Option<Vec<u8>>,
}

impl Update {
    fn bytes(&self) -> usize {
        self.key.len()
            + self.value.as_ref().map_or(0, Vec::len)
            + match &self.before {
                Preimage::Exact(Some(v)) => v.len(),
                _ => 0,
            }
    }
    fn changed(&self, actual: Option<&[u8]>) -> Result<bool> {
        if let Preimage::Exact(expected) = &self.before {
            if actual != expected.as_deref() {
                return Err("exact streamed edit preimage or absence mismatch".into());
            }
        } else if let Some(raw) = actual {
            // Existing event assignment consumes the value actually observed,
            // and rejects a noncanonical encoding even if it denotes true/false.
            if encode(&crate::strict_json::value(raw)?)? != raw {
                return Err("exact streamed edit preimage or absence mismatch".into());
            }
        }
        Ok(actual != self.value.as_deref())
    }
}

#[derive(Debug, Default, PartialEq)]
struct FrozenLookups {
    proved_absent: u64,
    physical: u64,
    normal_gaps: u64,
    excluded_windows: u64,
}

impl FrozenLookups {
    fn record(&self, io: &mut View<'_>, name: &str, admitted: bool) {
        let selection = if admitted { "admitted" } else { "unavailable" };
        io.count(
            &format!("ordinary_{name}_frozen_census_{selection}_applies"),
            1,
        );
        io.count(
            &format!("ordinary_{name}_frozen_census_absent_keys"),
            self.proved_absent,
        );
        io.count(
            &format!("ordinary_{name}_frozen_physical_keys"),
            self.physical,
        );
        io.count(
            &format!("ordinary_{name}_normal_census_gaps"),
            self.normal_gaps,
        );
        io.count(
            &format!("ordinary_{name}_normal_census_windows"),
            self.excluded_windows,
        );
    }
}

fn apply<I: pages::PageIo + ?Sized, T>(
    io: &mut I,
    overlay: &mut Segments,
    base: Option<&pages::Root>,
    cut: u64,
    name: &str,
    frozen_owners: Option<&FrozenOwnerSet>,
    rows: T,
) -> Result<FrozenLookups>
where
    T: Iterator<Item = Result<Update>>,
{
    let source = overlay.latest_cut();
    if source.checked_add(1) != Some(cut) {
        return Err("ordinary posting change does not succeed its selected role".into());
    }
    let mut rows = rows.fuse();
    let mut ready = VecDeque::new();
    let mut previous = None;
    let mut lookups = FrozenLookups::default();
    let normal = frozen_owners.and_then(|set| set.normal(name));
    overlay.apply_sorted(io, cut, |io, segments| {
        loop {
            if let Some(row) = ready.pop_front() {
                return Ok(Some(row));
            }
            let mut batch = Vec::new();
            let mut bytes = 0;
            while batch.len() < PENDING_KEYS && bytes < BATCH_BYTES {
                let Some(row) = rows.next().transpose()? else {
                    break;
                };
                if row.key.len() > pages::MAX_KEY_BYTES
                    || previous.as_ref().is_some_and(|p: &Vec<u8>| p >= &row.key)
                {
                    return Err("ordinary posting changes are outside ordered key bounds".into());
                }
                previous = Some(row.key.clone());
                bytes += row.bytes();
                batch.push(row);
            }
            if batch.is_empty() {
                return Ok(None);
            }
            let mut changed = vec![false; batch.len()];
            let mut missing = Vec::new();
            // Resolve the mutable state first, including explicit tombstones.
            // Its subtree coverage and the frozen proof are independent.
            let probes = batch
                .iter()
                .map(|row| row.key.as_slice())
                .collect::<Vec<_>>();
            // The pinned normal census covers a union of physical subtrees.
            // A negative in the union applies to a surviving subtree only
            // after the entire current summary matches one of its anchors.
            // Mixed windows containing any possible hit descend normally.
            let absent = frozen_owners.map(|set| {
                probes.iter().map(|k| set.exclusions(k, name)).collect::<Vec<_>>()
            });
            let exclude = |root: &pages::Root, offset: usize, windows: &[pages::SeekWindow<'_>]| {
                let (Some(set), Some(negative)) = (normal, absent.as_ref()) else {
                    return false;
                };
                if set.covers(root) && windows.iter().all(|w| negative[offset + w.ordinal].normal) {
                    lookups.normal_gaps += 1;
                    lookups.excluded_windows += windows.len() as u64;
                    return true;
                }
                false
            };
            let mut index = 0;
            segments.selections_with_gaps(io, &probes, source, exclude, |key, actual| {
                let i = index;
                index += 1;
                let row = batch.get(i).ok_or("extra ordinary overlay result")?;
                if key != row.key {
                    return Err("ordinary overlay returned a different key".into());
                }
                match actual {
                    Some(actual) => changed[i] = row.changed(actual.as_deref())?,
                    None if absent.as_ref().is_some_and(|batch| batch[i].frozen) => {
                        changed[i] = row.changed(None)?;
                        lookups.proved_absent += 1;
                    }
                    None => missing.push(i),
                }
                Ok(())
            })?;
            if index != batch.len() {
                return Err("ordinary overlay did not exhaust its keys".into());
            }
            let keys: Vec<_> = missing.iter().map(|&i| batch[i].key.as_slice()).collect();
            lookups.physical += keys.len() as u64;
            let mut indexes = missing.iter();
            pages::visit_keys(io, base, &keys, &mut |key, actual| {
                let i = *indexes.next().ok_or("extra ordinary base result")?;
                if key != batch[i].key {
                    return Err("ordinary base lookup returned a different key".into());
                }
                changed[i] = batch[i].changed(actual)?;
                Ok(())
            })?;
            if indexes.next().is_some() {
                return Err("ordinary base lookup did not exhaust its keys".into());
            }
            for (row, needed) in batch.into_iter().zip(changed) {
                if needed {
                    ready.push_back((row.key, row.value));
                }
            }
        }
    })?;
    Ok(lookups)
}

fn writer<'m>(
    m: &'m mut Manifest,
    name: &str,
    cut: Option<u64>,
) -> Result<(&'m mut Segments, Option<&'m pages::Root>, u64)> {
    let cut = cut.ok_or("segmented ordinary write lacks the scientific target cut")?;
    let base = m
        .roots
        .get(name)
        .ok_or("ordinary posting role absent")?
        .as_ref();
    let ordinary = m
        .ordinary_posting_segments
        .as_mut()
        .ok_or("ordinary posting state absent")?;
    let overlay = match name {
        "current" => &mut ordinary.current,
        "events" => &mut ordinary.events,
        _ => return Err("non-posting role selected an ordinary segment writer".into()),
    };
    Ok((overlay, base, cut))
}

pub(super) fn apply_changes(
    io: &mut View<'_>,
    m: &mut Manifest,
    name: &str,
    cut: Option<u64>,
    changes: &ChangeMap,
) -> Result<bool> {
    if role(m, name).is_none() {
        return Ok(false);
    }
    let frozen_owners = admitted(io, m);
    let (overlay, base, target) = writer(m, name, cut)?;
    let lookups = apply(
        io,
        overlay,
        base,
        target,
        name,
        frozen_owners.as_deref(),
        changes.cursor()?.map(|row| {
            let row = row?;
            Ok(Update {
                key: row.key,
                before: Preimage::Exact(row.expected.as_ref().map(encode).transpose()?),
                value: row.new.as_ref().map(encode).transpose()?,
            })
        }),
    )?;
    lookups.record(io, name, frozen_owners.is_some());
    Ok(true)
}

pub(super) fn apply_assignments(
    io: &mut View<'_>,
    m: &mut Manifest,
    name: &str,
    cut: Option<u64>,
    assignments: &AssignmentMap,
) -> Result<bool> {
    if role(m, name).is_none() {
        return Ok(false);
    }
    let frozen_owners = admitted(io, m);
    let (overlay, base, target) = writer(m, name, cut)?;
    let lookups = apply(
        io,
        overlay,
        base,
        target,
        name,
        frozen_owners.as_deref(),
        assignments.cursor()?.map(|row| {
            let row = row?;
            Ok(Update {
                key: row.key,
                before: Preimage::Observed,
                value: row.new.as_ref().map(encode).transpose()?,
            })
        }),
    )?;
    lookups.record(io, name, frozen_owners.is_some());
    Ok(true)
}

/// A broad logical audit streams the frozen map in authenticated page-sized
/// batches and holds the next overlay key across old-only rows.
pub(super) fn visit_after<I, F>(
    io: &mut I,
    m: &Manifest,
    name: &str,
    after: Option<&[u8]>,
    visit: &mut F,
) -> Result<bool>
where
    I: pages::PageIo + ?Sized,
    F: FnMut(&[u8], &[u8]) -> Result<bool>,
{
    let base = m.roots[name].as_ref();
    let Some(overlay) = role(m, name) else {
        return pages::visit_after(io, base, after, visit);
    };
    let cut = overlay.latest_cut();
    let mut base_after = after.map(<[u8]>::to_vec);
    let mut base_end = false;
    let mut block = VecDeque::new();
    let mut newer = overlay.seek_overlay(io, after, false, after.is_some(), cut)?;
    loop {
        if block.is_empty() && !base_end {
            let mut bytes = 0;
            base_end = pages::visit_after(io, base, base_after.as_deref(), &mut |k, v| {
                if block.len() >= LOOKUP_BATCH_KEYS || bytes >= BATCH_BYTES {
                    return Ok(false);
                }
                bytes += k.len() + v.len();
                block.push_back((k.to_vec(), v.to_vec()));
                Ok(true)
            })?;
            if let Some((key, _)) = block.back() {
                base_after = Some(key.clone());
            }
        }
        match (block.front(), newer.as_ref()) {
            (None, None) => return Ok(true),
            (Some((bk, bv)), next) if next.is_none_or(|(nk, _)| bk < nk) => {
                if !visit(bk, bv)? {
                    return Ok(false);
                }
                block.pop_front();
            }
            (_, Some((nk, value))) => {
                if block.front().is_some_and(|(bk, _)| bk == nk) {
                    block.pop_front();
                }
                if let Some(raw) = value {
                    if !visit(nk, raw)? {
                        return Ok(false);
                    }
                }
                newer = overlay.seek_overlay(io, Some(nk), false, true, cut)?;
            }
            (Some(_), None) => unreachable!(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[derive(Default)]
    struct TestPages {
        next: u64,
        data: BTreeMap<u64, Vec<u8>>,
        cache: pages::WriteCache,
    }
    impl Clone for TestPages {
        fn clone(&self) -> Self {
            Self {
                next: self.next,
                data: self.data.clone(),
                cache: Default::default(),
            }
        }
    }
    impl pages::PageIo for TestPages {
        fn get(&mut self, id: u64) -> Result<Vec<u8>> {
            self.data
                .get(&id)
                .cloned()
                .ok_or_else(|| "missing test page".into())
        }
        fn put(&mut self, id: u64, bytes: Vec<u8>) -> Result<()> {
            self.cache.invalidate(id);
            self.data.insert(id, bytes);
            Ok(())
        }
        fn allocate(&mut self) -> Result<u64> {
            self.next += 1;
            Ok(self.next)
        }
        fn retire(&mut self, id: u64) -> Result<()> {
            self.cache.invalidate(id);
            self.data.remove(&id).ok_or("retired missing test page")?;
            Ok(())
        }
        fn page_format(&self) -> pages::PageFormat {
            pages::PageFormat::CompactV3
        }
        fn write_cache(&mut self) -> Option<&mut pages::WriteCache> {
            Some(&mut self.cache)
        }
    }

    fn with_root(io: &mut TestPages, name: &str, rows: &[(&[u8], &[u8])]) -> Manifest {
        let mut m = Manifest::empty("ordinary-adapter-fixture".into());
        let changes = rows
            .iter()
            .map(|(key, value)| pages::Change {
                key: key.to_vec(),
                expected: None,
                new: Some(value.to_vec()),
            })
            .collect::<Vec<_>>();
        m.roots
            .insert(name.into(), pages::edit(io, None, &changes).unwrap());
        m.ordinary_posting_segments = Some(OrdinarySegments {
            current: Segments::new(5),
            events: Segments::new(5),
        });
        m
    }
    fn exact(key: &[u8], before: Option<&[u8]>, value: Option<&[u8]>) -> Update {
        Update {
            key: key.to_vec(),
            before: Preimage::Exact(before.map(<[u8]>::to_vec)),
            value: value.map(<[u8]>::to_vec),
        }
    }
    fn observed(key: &[u8], value: Option<&[u8]>) -> Update {
        Update {
            key: key.to_vec(),
            before: Preimage::Observed,
            value: value.map(<[u8]>::to_vec),
        }
    }
    fn change(
        io: &mut TestPages,
        m: &mut Manifest,
        name: &str,
        cut: u64,
        updates: Vec<Update>,
    ) -> Result<()> {
        with_census(io, m, name, cut, updates, None).map(|_| ())
    }

    fn with_census(
        io: &mut TestPages,
        m: &mut Manifest,
        name: &str,
        cut: u64,
        updates: Vec<Update>,
        owners: Option<&FrozenOwnerSet>,
    ) -> Result<FrozenLookups> {
        let (segments, base, cut) = writer(m, name, Some(cut))?;
        apply(
            io,
            segments,
            base,
            cut,
            name,
            owners,
            updates.into_iter().map(Ok),
        )
    }

    fn inverse_key(role: &str, owner: &str) -> Vec<u8> {
        let mut parts = vec![
            json!("p"),
            json!("m"),
            json!("delegated"),
            json!("capture"),
            json!("content"),
            json!("abc"),
            json!(owner),
        ];
        if role == "events" {
            parts.push(json!(0));
        }
        model::encode_key(&parts).unwrap()
    }

    #[test]
    fn complete_normal_absence_skips_only_unchanged_subtrees_and_preserves_the_store() {
        use super::super::engine_frozen_owner_set::{ANCHOR_HEIGHT, bind_for_test};
        use super::super::engine_normal_census::census;
        // Force equal suffix-filter hits for different owners. The long
        // middle field creates a real height-eight tree with few rows.
        let key = |i: usize, owner: &str| {
            model::encode_key(&[
                json!("p"),
                json!("m"),
                json!("kind"),
                json!("capture"),
                json!("f".repeat(4000)),
                json!(format!("{i:05}")),
                json!(format!("{owner}-{}", "q".repeat(40))),
            ])
            .unwrap()
        };
        let mut io = TestPages::default();
        let mut m = with_root(&mut io, "current", &[]);
        let mut source = (0..4096).map(|i| (key(i, "old"), Some(b"true".to_vec())));
        let ordinary = m.ordinary_posting_segments.as_mut().unwrap();
        ordinary
            .current
            .apply_sorted(&mut io, 6, |_, _| Ok(source.next()))
            .unwrap();
        ordinary
            .events
            .apply_sorted(&mut io, 6, |_, _| Ok(None))
            .unwrap();
        let r = ordinary
            .current
            .normal_roots()
            .filter(|r| r.height >= ANCHOR_HEIGHT)
            .max_by_key(|r| r.count)
            .expect("substantial tree")
            .clone();
        let first = crate::posting_segments::normal_entry(&r.first, &[0])
            .unwrap()
            .0;
        let start: usize = model::decode_key(&first).unwrap()[5]
            .as_str()
            .unwrap()
            .parse()
            .unwrap();
        let mut asset = json!({
            "schema":"rhx.frozen-ordinary-owner-set.v2", "projection_profile_digest":m.profile,
            "base_cut":5, "roots":{"current":null,"events":null},
            "row_counts":{"current":0,"events":0}, "owner_sha256":[],
            "normal":{"snapshot_cut":6},
        });
        for role in ["current", "events"] {
            let page = census(
                &mut io,
                &m,
                &json!({
                    "op":"audit_normal_ordinary_owner_census","role":role,
                    "offset":0,"limit":65536,"root_sha256":null,
                }),
                ANCHOR_HEIGHT,
            )
            .unwrap();
            assert_eq!(page["complete"], true);
            asset["normal"][role] = json!({
                "anchors": page["anchors"], "owner_sha256":page["owner_sha256"],
                "root_sha256":page["root_sha256"], "total_rows": page["total_rows"],
            });
        }
        let set = bind_for_test(&asset, &m).unwrap();
        assert!(set.normal("events").is_none());
        let current = set.normal("current").unwrap();
        assert!(current.covers(&r));
        assert!(!current.absent(&first));
        for (pointer, value) in [
            ("/schema", json!("rhx.frozen-ordinary-owner-set.v1")),
            ("/normal", json!(null)),
            ("/normal/snapshot_cut", json!(7)),
            ("/normal/snapshot_cut", json!(5)),
            ("/normal/current/root_sha256", json!("unbound")),
            ("/normal/current/total_rows", json!(0)),
            ("/normal/current/owner_sha256", json!([])),
            ("/normal/current/anchors/0/0", json!(0)),
            ("/normal/current/anchors/0/1", json!("bad")),
        ] {
            let mut damaged = asset.clone();
            *damaged.pointer_mut(pointer).unwrap() = value;
            assert!(bind_for_test(&damaged, &m).is_none(), "{pointer}");
        }
        let edits = |id, old: Option<&[u8]>| {
            (start + 2..start + 10)
                .map(|i| exact(&key(i, id), old, Some(b"true")))
                .collect::<Vec<_>>()
        };
        let mut physical = io.clone();
        let mut control = m.clone();
        // An unvisited sibling can be damaged. A key with the certified
        // identity still has to select and authenticate its actual pages.
        let mut bad = io.clone();
        bad.data.remove(&r.id).unwrap();
        assert!(
            with_census(
                &mut bad,
                &mut m.clone(),
                "current",
                7,
                edits("old", Some(b"true")),
                Some(&set)
            )
            .is_err()
        );
        // A negative cannot satisfy a positive preimage asserted in error.
        assert!(
            with_census(
                &mut io.clone(),
                &mut m.clone(),
                "current",
                7,
                edits("new", Some(b"true")),
                Some(&set)
            )
            .is_err()
        );
        let stats = with_census(
            &mut io,
            &mut m,
            "current",
            7,
            edits("new", None),
            Some(&set),
        )
        .unwrap();
        assert!(stats.normal_gaps > 0 && stats.excluded_windows >= 8);
        change(
            &mut physical,
            &mut control,
            "current",
            7,
            edits("new", None),
        )
        .unwrap();
        assert_eq!(encode(&m).unwrap(), encode(&control).unwrap());
        assert_eq!(io.data, physical.data);
        // The previously absent owner now exists at a newer cut. The
        // retained certificate cannot hide it, even after a fresh open.
        let mut reopened = io.clone();
        assert!(
            with_census(
                &mut reopened,
                &mut m.clone(),
                "current",
                8,
                edits("new", None),
                Some(&set)
            )
            .is_err()
        );
        with_census(
            &mut io,
            &mut m,
            "current",
            8,
            edits("new", Some(b"true")),
            Some(&set),
        )
        .unwrap();
        change(
            &mut physical,
            &mut control,
            "current",
            8,
            edits("new", Some(b"true")),
        )
        .unwrap();
        assert_eq!(encode(&m).unwrap(), encode(&control).unwrap());
        assert_eq!(io.data, physical.data);
    }

    #[test]
    fn frozen_owner_absence_preserves_strict_preimages_and_subsequent_overlay_hits() {
        let existing = inverse_key("current", "A-known");
        let fresh = inverse_key("current", "B-new");
        let other = inverse_key("current", "C-also-new");
        let mut io = TestPages::default();
        let mut m = with_root(&mut io, "current", &[(&existing, b"true")]);
        let owners = super::super::engine_frozen_owner_set::for_test(&["A-known"]);
        let mut ordinary_io = io.clone();
        let mut ordinary_m = m.clone();
        let edits = || {
            vec![
                exact(&existing, Some(b"true"), None),
                exact(&fresh, None, Some(b"true")),
            ]
        };
        assert_eq!(
            with_census(
                &mut ordinary_io,
                &mut ordinary_m,
                "current",
                6,
                edits(),
                None
            )
            .unwrap(),
            FrozenLookups {
                proved_absent: 0,
                physical: 2,
                ..FrozenLookups::default()
            },
        );
        assert_eq!(
            with_census(&mut io, &mut m, "current", 6, edits(), Some(&owners)).unwrap(),
            FrozenLookups {
                proved_absent: 1,
                physical: 1,
                ..FrozenLookups::default()
            },
        );
        assert_eq!(encode(&m).unwrap(), encode(&ordinary_m).unwrap());
        assert_eq!(io.data, ordinary_io.data);

        let edits = || {
            vec![
                exact(&existing, None, Some(b"true")),
                exact(&fresh, Some(b"true"), None),
            ]
        };
        let counts = with_census(&mut io, &mut m, "current", 7, edits(), Some(&owners)).unwrap();
        assert_eq!(counts, FrozenLookups::default());
        change(&mut ordinary_io, &mut ordinary_m, "current", 7, edits()).unwrap();
        assert_eq!(encode(&m).unwrap(), encode(&ordinary_m).unwrap());
        assert_eq!(io.data, ordinary_io.data);

        let mut aborted = io.clone();
        assert!(
            with_census(
                &mut aborted,
                &mut m.clone(),
                "current",
                8,
                vec![exact(&other, Some(b"true"), None)],
                Some(&owners)
            )
            .is_err()
        );
    }

    #[test]
    fn frozen_owner_absence_preserves_observed_false_and_unclassifiable_key_fallback() {
        let existing = inverse_key("events", "A-known");
        let fresh = inverse_key("events", "B-new");
        let mut io = TestPages::default();
        let raw = b"z:legacy";
        let mut m = with_root(&mut io, "events", &[(&existing, b"false"), (raw, b"true")]);
        let owners = super::super::engine_frozen_owner_set::for_test(&["A-known"]);
        let mut ordinary_io = io.clone();
        let mut ordinary_m = m.clone();
        let edits = || {
            vec![
                observed(&existing, None),
                observed(&fresh, None),
                observed(raw, Some(b"false")),
            ]
        };
        let counts = with_census(&mut io, &mut m, "events", 6, edits(), Some(&owners)).unwrap();
        assert_eq!(
            counts,
            FrozenLookups {
                proved_absent: 1,
                physical: 2,
                ..FrozenLookups::default()
            }
        );
        change(&mut ordinary_io, &mut ordinary_m, "events", 6, edits()).unwrap();
        assert_eq!(encode(&m).unwrap(), encode(&ordinary_m).unwrap());
        assert_eq!(io.data, ordinary_io.data);
        let overlay = role(&m, "events").unwrap();
        assert_eq!(
            overlay.selection(&mut io, &existing, 6).unwrap(),
            Some(None)
        );
        assert_eq!(overlay.selection(&mut io, &fresh, 6).unwrap(), None);

        for key in [existing.as_slice(), raw.as_slice()] {
            let mut damaged = TestPages::default();
            let mut m = with_root(&mut damaged, "events", &[(key, b" false")]);
            assert!(
                with_census(
                    &mut damaged,
                    &mut m,
                    "events",
                    6,
                    vec![observed(key, None)],
                    Some(&owners)
                )
                .is_err()
            );
        }
    }

    #[test]
    fn ordinary_posting_adapters_merge_replacements_deletions_and_continuations() {
        let mut io = TestPages::default();
        let mut m = with_root(
            &mut io,
            "events",
            &[(b"a", b"true"), (b"c", b"false"), (b"e", b"true")],
        );
        let frozen = m.roots["events"].clone();
        change(
            &mut io,
            &mut m,
            "events",
            6,
            vec![
                observed(b"a", None),
                observed(b"b", Some(b"true")),
                observed(b"c", Some(b"true")),
                observed(b"e", Some(b"true")),
                observed(b"z", None),
            ],
        )
        .unwrap();
        assert_eq!(m.roots["events"], frozen);
        assert_eq!(get(&mut io, &m, "events", b"a").unwrap(), None);
        assert_eq!(
            get(&mut io, &m, "events", b"c").unwrap(),
            Some(b"true".to_vec())
        );
        let selected = |key: &[u8], value: &[u8]| Some((key.to_vec(), value.to_vec()));
        assert_eq!(
            seek(&mut io, &m, "events", Some(b"a"), false, false).unwrap(),
            selected(b"b", b"true")
        );
        assert_eq!(
            seek(&mut io, &m, "events", Some(b"c"), true, true).unwrap(),
            selected(b"b", b"true")
        );
        assert_eq!(
            seek(&mut io, &m, "events", Some(b"c"), true, false).unwrap(),
            selected(b"c", b"true")
        );
        assert_eq!(
            seek(&mut io, &m, "events", None, true, false).unwrap(),
            selected(b"e", b"true")
        );

        let mut first = Vec::new();
        let end = visit_after(&mut io, &m, "events", None, &mut |k, v| {
            if first.len() == 2 {
                return Ok(false);
            }
            first.push((k.to_vec(), v.to_vec()));
            Ok(true)
        })
        .unwrap();
        assert!(!end);
        assert_eq!(
            first,
            vec![
                (b"b".to_vec(), b"true".to_vec()),
                (b"c".to_vec(), b"true".to_vec())
            ]
        );
        let mut rest = Vec::new();
        assert!(
            visit_after(&mut io, &m, "events", Some(b"c"), &mut |k, v| {
                rest.push((k.to_vec(), v.to_vec()));
                Ok(true)
            })
            .unwrap()
        );
        assert_eq!(rest, vec![(b"e".to_vec(), b"true".to_vec())]);

        change(
            &mut io,
            &mut m,
            "events",
            7,
            vec![
                observed(b"a", Some(b"true")),
                observed(b"b", Some(b"false")),
            ],
        )
        .unwrap();
        let s = role(&m, "events").unwrap();
        assert_eq!(s.selection(&mut io, b"a", 6).unwrap(), Some(None));
        assert_eq!(
            s.selection(&mut io, b"b", 6).unwrap(),
            Some(Some(b"true".to_vec()))
        );
        assert_eq!(
            get(&mut io, &m, "events", b"b").unwrap(),
            Some(b"false".to_vec())
        );
        change(&mut io, &mut m, "events", 8, vec![]).unwrap();
        assert_eq!(role(&m, "events").unwrap().latest_cut(), 8);
        assert!(change(&mut io, &mut m.clone(), "events", 8, vec![]).is_err());
    }

    #[test]
    fn ordinary_posting_preimages_preserve_exact_and_observed_contracts() {
        let mut io = TestPages::default();
        let mut m = with_root(&mut io, "current", &[(b"a", b"true"), (b"d", b"true")]);
        assert!(
            change(
                &mut io,
                &mut m.clone(),
                "current",
                6,
                vec![exact(b"a", None, None)]
            )
            .is_err()
        );
        change(
            &mut io,
            &mut m,
            "current",
            6,
            vec![
                exact(b"a", Some(b"true"), None),
                exact(b"b", None, Some(b"true")),
            ],
        )
        .unwrap();
        assert!(
            change(
                &mut io,
                &mut m.clone(),
                "current",
                7,
                vec![exact(b"a", Some(b"true"), Some(b"true"))]
            )
            .is_err()
        );
        assert!(
            change(
                &mut io,
                &mut m.clone(),
                "current",
                7,
                vec![exact(b"b", None, None)]
            )
            .is_err()
        );
        assert!(
            change(
                &mut io,
                &mut m.clone(),
                "current",
                7,
                vec![
                    exact(b"d", Some(b"true"), Some(b"true")),
                    exact(b"d", Some(b"true"), Some(b"true"))
                ]
            )
            .is_err()
        );
        assert_eq!(
            get(&mut io, &m, "current", b"d").unwrap(),
            Some(b"true".to_vec())
        );

        for malformed in [&b" true"[..], &b"yes"[..]] {
            let m = with_root(&mut io, "events", &[(b"x", malformed)]);
            assert!(
                change(
                    &mut io,
                    &mut m.clone(),
                    "events",
                    6,
                    vec![observed(b"x", None)]
                )
                .is_err()
            );
        }
    }

    #[test]
    fn ordinary_posting_batched_preimages_and_partial_failure_leave_the_predecessor_readable() {
        let mut io = TestPages::default();
        let keys = (0u32..PENDING_KEYS as u32 + 237).map(u32::to_be_bytes).collect::<Vec<_>>();
        let original = keys
            .iter()
            .enumerate()
            .filter(|(i, _)| i % 2 == 0)
            .map(|(_, key)| (key.as_slice(), &b"true"[..]))
            .collect::<Vec<_>>();
        let mut m = with_root(&mut io, "current", &original);
        let updates = keys
            .iter()
            .enumerate()
            .map(|(i, key)| exact(key, (i % 2 == 0).then_some(b"true"), Some(b"true")))
            .collect();
        change(&mut io, &mut m, "current", 6, updates).unwrap();

        // The last incorrect assertion comes after several blocks of staged
        // work, mixing predecessor lookups satisfied by the base and overlay.
        // A real Store discards those writes with its outer transaction.
        let prepare = |wrong: bool| {
            keys.iter()
                .enumerate()
                .map(|(i, key)| {
                    exact(
                        key,
                        (!(wrong && i == keys.len() - 1)).then_some(b"true"),
                        None,
                    )
                })
                .collect()
        };
        let mut aborted = io.clone();
        assert!(change(&mut aborted, &mut m.clone(), "current", 7, prepare(true)).is_err());
        assert!(aborted.next > io.next, "test should fail after staging earlier blocks");
        assert_eq!(role(&m, "current").unwrap().latest_cut(), 6);
        let mut seen = 0;
        assert!(
            visit_after(&mut io, &m, "current", None, &mut |key, value| {
                assert_eq!(key, keys[seen]);
                assert_eq!(value, b"true");
                seen += 1;
                Ok(true)
            })
            .unwrap()
        );
        assert_eq!(seen, keys.len());
        change(&mut io, &mut m, "current", 7, prepare(false)).unwrap();
        assert!(
            seek(&mut io, &m, "current", None, false, false)
                .unwrap()
                .is_none()
        );
        assert!(
            seek(&mut io, &m, "current", None, true, false)
                .unwrap()
                .is_none()
        );
        let mut count = 0;
        assert!(
            visit_after(&mut io, &m, "current", None, &mut |_, _| {
                count += 1;
                Ok(true)
            })
            .unwrap()
        );
        assert_eq!(count, 0);
    }
}
