//! Current-at-each-cut changes over the sealed old temporal tree. The current
//! catalogues keep their normal authenticated, append-only dictionaries.
//! A post-base term or owner ID cannot occur in a valid frozen base page.
use super::*;
use crate::posting_segments::Segments;
use crate::temporal_codec::MAX_OWNER_BYTES;

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(in crate::engine) struct PostingHistory {
    pub(in crate::engine) base_cut: u64,
    base_next_owner: u64,
    base_next_term: u64,
    pub(in crate::engine) changes: Segments,
}

pub(super) fn bind(state: &mut TemporalState, base_cut: u64, first_cut: u64) -> Result<()> {
    if state.posting_segments.is_some()
        || state.tree.latest_cut != first_cut
        || !(first_cut == base_cut || base_cut.checked_add(1) == Some(first_cut))
        || state.next_term == 0
        || state.compact.owners.next_id == 0
    {
        return Err(
            "temporal posting segment basis differs from its scientific cut or catalogue".into(),
        );
    }
    state.posting_segments = Some(PostingHistory {
        base_cut,
        base_next_owner: state.compact.owners.next_id,
        base_next_term: state.next_term,
        changes: Segments::new(first_cut),
    });
    Ok(())
}

impl PostingHistory {
    pub(super) fn check(&self, state: &TemporalState) -> Result<()> {
        if self.base_cut > self.changes.base_cut()
            || self.changes.base_cut() > self.base_cut.saturating_add(1)
            || self.changes.latest_cut() != state.tree.latest_cut
            || self.base_next_owner == 0
            || self.base_next_owner > state.compact.owners.next_id
            || self.base_next_term == 0
            || self.base_next_term > state.next_term
        {
            return Err(
                "temporal posting segment horizon or frozen allocation boundary differs".into(),
            );
        }
        Ok(())
    }
}

fn key(term: u64, owner: &[u8]) -> Result<Vec<u8>> {
    if term == 0 || owner.len() > MAX_OWNER_BYTES {
        return Err("invalid temporal posting key".into());
    }
    let mut k = Vec::with_capacity(8 + owner.len());
    k.extend(term.to_be_bytes());
    k.extend(owner);
    Ok(k)
}
fn posting_digest(owner: &[u8], v: &[u8]) -> Result<[u8; 32]> {
    if v.len() != 32 || owner.is_empty() || owner.len() > MAX_OWNER_BYTES {
        return Err("temporal posting row shape differs".into());
    }
    Ok(v.try_into().unwrap())
}
fn row(term: u64, owner: &[u8], v: &[u8]) -> Result<temporal::Row> {
    Ok(temporal::Row {
        term,
        owner: owner.to_vec(),
        value: posting_digest(owner, v)?,
    })
}

pub(super) struct Reader<'a, I: OwnerKeyIo + ?Sized> {
    old: temporal::ReadSession<'a, I>,
    history: Option<&'a PostingHistory>,
    cut: u64,
}
impl<'a, I: OwnerKeyIo + ?Sized> Reader<'a, I> {
    pub(super) fn new(
        io: &'a mut I,
        tree: &temporal::Tree,
        history: Option<&'a PostingHistory>,
        cut: u64,
    ) -> Result<Self> {
        if cut > tree.latest_cut {
            return Err("temporal read exceeds scientific horizon".into());
        }
        let selected = history.filter(|h| cut > h.base_cut);
        let old_cut = selected.map_or(cut, |h| h.base_cut);
        Ok(Self {
            old: temporal::ReadSession::new(io, tree, old_cut)?,
            history: selected,
            cut,
        })
    }
    pub(super) fn get(&mut self, term: u64, owner: &[u8]) -> Result<Option<temporal::Row>> {
        if let Some(history) = self.history {
            let k = key(term, owner)?;
            if let Some(v) = history.changes.selection(self.old.io()?, &k, self.cut)? {
                return v.map(|v| row(term, owner, &v)).transpose();
            }
            if term >= history.base_next_term {
                return Ok(None);
            }
        }
        self.old.get(term, owner)
    }
    pub(super) fn seek(
        &mut self,
        term: u64,
        lower: Option<&[u8]>,
        strict: bool,
    ) -> Result<Option<temporal::Row>> {
        let Some(history) = self.history else {
            return self.old.seek(term, lower, strict);
        };
        if lower.is_some_and(|k| k.len() > MAX_OWNER_BYTES) {
            return Err("temporal range exceeds owner envelope".into());
        }
        let mut lower = lower.map(<[u8]>::to_vec);
        let mut strict = strict;
        loop {
            let bound = key(term, lower.as_deref().unwrap_or(&[]))?;
            let candidate = history.changes.seek_overlay(
                self.old.io()?,
                Some(&bound),
                false,
                strict,
                self.cut,
            )?;
            let entry = match candidate {
                Some((k, v)) if k.starts_with(&term.to_be_bytes()) => {
                    if k.len() <= 8
                        || k.len() > 8 + MAX_OWNER_BYTES
                        || k < bound
                        || (strict && k == bound)
                    {
                        return Err("temporal posting cursor failed to advance".into());
                    }
                    Some((k[8..].to_vec(), v))
                }
                _ => None,
            };
            let base = if term >= history.base_next_term {
                None
            } else {
                self.old.seek(term, lower.as_deref(), strict)?
            };
            match (entry, base) {
                (None, b) => return Ok(b),
                (Some((o, _)), Some(b)) if b.owner < o => return Ok(Some(b)),
                (Some((o, Some(value))), _) => return row(term, &o, &value).map(Some),
                (Some((o, None)), _) => {
                    lower = Some(o);
                    strict = true;
                }
            }
        }
    }
    pub(super) fn io(&mut self) -> Result<&mut I> {
        self.old.io()
    }
    pub(super) fn finish(self) -> Result<u64> {
        self.old.finish()
    }
}

// A lexical membership can change only when this exact scoped head
// changes. Its selected revision has immutable source fields. The temporal
// relation audit independently reconstructs those memberships from the
// selected source intervals. Use the full history of head changes, even
// withdrawals and selections of an old revision, never just the latest hit.
//
// Root and delegated projections share the same physical owner. Other
// kinds and Missions can too. A lexical change of that owner must coincide
// with some qualified head change. Take the union over the entire incoming
// group. A missing, ambiguous or incomplete member invalidates its group.
#[derive(Default)]
struct HeadGroup {
    qualified: BTreeSet<Vec<u8>>,
    lexical: u64,
}

#[derive(Default)]
pub(super) struct PlannedHeads {
    by_owner: BTreeMap<Vec<u8>, Option<HeadGroup>>,
    bytes: usize,
    scopes: usize,
    disabled: bool,
}

impl PlannedHeads {
    pub(super) fn observe(&mut self, owner: &[u8], head: Option<Vec<u8>>, lexical: u64) {
        if self.disabled {
            return;
        }
        self.bytes += owner.len() + head.as_ref().map_or(0, Vec::len);
        self.scopes += 1;
        if self.bytes > 1024 * 1024 || self.scopes > posting_segments::LOOKUP_BATCH_KEYS {
            self.disabled = true;
            self.by_owner.clear();
            return;
        }
        let group = self
            .by_owner
            .entry(owner.to_vec())
            .or_insert_with(|| Some(HeadGroup::default()));
        let Some(known) = group.as_mut() else { return };
        if head.is_some_and(|encoded| known.qualified.insert(encoded)) {
            known.lexical += lexical;
        } else {
            *group = None;
        }
    }

    fn resolve<I: ProbeIo + ?Sized>(
        &self,
        io: &mut I,
        changes: &Segments,
        mut identify: impl FnMut(&mut I, &[u8], &[u8]) -> Result<Option<u64>>,
    ) -> Result<HeadCuts> {
        let mut heads = HeadCuts::default();
        if changes.latest_cut() == changes.base_cut() {
            return Ok(heads);
        }
        let mut total = 0usize;
        let mut complete = 0usize;
        let mut incomplete = 0;
        'owner: for (owner, group) in &self.by_owner {
            let Some(group) = group else {
                incomplete += 1;
                continue;
            };
            if group.lexical < 16 {
                continue;
            }
            let capacity = (32_768 - total).min(posting_segments::LOOKUP_BATCH_KEYS);
            if capacity == 0 {
                break;
            }
            let mut terms = BTreeSet::new();
            let mut union = BTreeSet::new();
            for encoded in &group.qualified {
                let Some(term) = identify(io, owner, encoded)? else {
                    // A fresh owner already has a stronger absence proof.
                    continue 'owner;
                };
                if !terms.insert(term) {
                    incomplete += 1;
                    continue 'owner;
                }
                let k = key(term, owner)?;
                let cuts = changes.history_cuts(io, &k, capacity, |value| {
                    if let Some(value) = value {
                        posting_digest(owner, value)?;
                    }
                    Ok(())
                })?;
                let Some(cuts) = cuts else {
                    incomplete += 1;
                    continue 'owner;
                };
                // Equal cuts across different heads are normal. Duplicate
                // coordinates of an individual head fail in history_cuts.
                for cut in cuts {
                    if union.insert(cut) && union.len() > capacity {
                        incomplete += 1;
                        continue 'owner;
                    }
                }
            }
            total += union.len();
            complete += terms.len();
            heads
                .by_owner
                .insert(owner.clone(), (terms, union.into_iter().collect()));
        }
        for (name, count) in [
            ("temporal_head_history_scopes", complete as u64),
            ("temporal_head_history_cuts", total as u64),
            ("temporal_head_history_incomplete", incomplete),
        ] {
            *io.metrics().entry(name.into()).or_default() += count;
        }
        Ok(heads)
    }
}

#[derive(Default)]
struct HeadCuts {
    by_owner: BTreeMap<Vec<u8>, (BTreeSet<u64>, Vec<u64>)>,
    shadow: bool,
}
impl HeadCuts {
    fn lexical(&self, key: &[u8]) -> Option<&[u64]> {
        let (heads, cuts) = self.by_owner.get(&key[8..])?;
        let term = u64::from_be_bytes(key[..8].try_into().unwrap());
        // All head preimages stay direct, including head-only projections.
        (!heads.contains(&term)).then_some(cuts.as_slice())
    }
}

pub(super) fn write(
    view: &mut View<'_>,
    state: &mut TemporalState,
    history: &mut PostingHistory,
    cut: u64,
    mut cursor: plan::DeltaCursor,
    prior_next_term: u64,
    prior_next_owner: u64,
    planned: &PlannedHeads,
) -> Result<()> {
    let previous = state.tree.latest_cut;
    if cut
        != previous
            .checked_add(1)
            .ok_or("temporal posting cut overflow")?
        || history.changes.latest_cut() != previous
    {
        return Err(
            "temporal posting change does not advance the exact scientific predecessor".into(),
        );
    }
    let base_cut = history.base_cut;
    let mut io = KeyView {
        view,
        keys: &mut state.owner_keys,
        compact: &mut state.compact,
        cache: ReadCache::for_writer(),
        terms: state.terms.as_ref(),
        targets: state.targets.as_ref(),
    };
    let tree = &state.tree;
    let next_term = state.next_term;
    let mut heads = HeadCuts::default();
    measured(&mut io, "temporal_head_history", |io| {
        use crate::engine::engine_posting_segments::Mode;
        let mode = Mode::selected();
        if mode == Mode::Off {
            return Ok(());
        }
        heads = planned.resolve(io, &history.changes, |io, owner, encoded| {
            let owner_id = io.owner_id(&temporal::owner_key_digest(owner))?;
            if owner_id.0 >= prior_next_owner {
                return Ok(None);
            }
            if io.owner_key(owner_id)? != owner {
                return Err("temporal owner catalogue identity differs".into());
            }
            let raw = pages::get(io.view, io.terms, encoded)?
                .ok_or("temporal planned head missing from catalogue")?;
            let term = u64::from_be_bytes(raw.try_into().map_err(|_| "invalid temporal head ID")?);
            if term == 0 || term >= next_term
                || pages::get(io.view, io.compact.terms_by_id.as_ref(), &term.to_be_bytes())?
                    .as_deref() != Some(encoded)
            {
                return Err("temporal head catalogue binding differs".into());
            }
            Ok(Some(term))
        })?;
        heads.shadow = mode == Mode::Shadow;
        Ok(())
    })?;
    // Attribute only this walk's logical reads, including partial probes on
    // failure. These are a subset of the callback totals, not extra IO.
    let ordered = [
        ("temporal_read_node_cache_hits", "temporal_frozen_node_cache_hits"),
        ("ordinary_write_ordered_page_reads", "temporal_ordered_page_reads"),
        ("ordinary_write_ordered_overlay_gap_hits", "temporal_ordered_overlay_gap_hits"),
    ].map(|(total, part)| (total, part, io.view.metrics.get(total).copied().unwrap_or(0)));
    let applied = apply_changes(
        &mut io,
        &mut history.changes,
        cut,
        &heads,
        |io| {
            let Some(c) = cursor.next()? else {
                return Ok(None);
            };
            let owner_id = io.owner_id(&temporal::owner_key_digest(&c.owner))?;
            if io.owner_key(owner_id)? != c.owner {
                return Err("temporal owner catalogue identity differs".into());
            }
            for digest in c.expected.iter().chain(c.new.iter()) {
                let id = io.value_id(c.term, digest)?;
                if io.value_hash(c.term, id)? != *digest {
                    return Err("temporal term/value types or custody differ".into());
                }
            }
            let scope = if c.term >= prior_next_term || owner_id.0 >= prior_next_owner {
                // Each predecessor posting needed both of its dictionary IDs.
                // An ID allocated by this very plan proves predecessor absence
                // across both the mutable segments and the sealed base.
                Scope::Fresh
            } else if c.term >= history.base_next_term || owner_id.0 >= history.base_next_owner {
                Scope::Segments
            } else {
                Scope::Both
            };
            Ok(Some((c, scope)))
        },
        |io, c| {
            let (row, loads) = temporal::get_at(io, tree, base_cut, c.term, &c.owner)?;
            io.view.count("temporal_frozen_opens", 1);
            io.view.count("temporal_frozen_body_loads", loads);
            Ok(row.map(|r| r.value))
        },
    );
    for (total, part, before) in ordered {
        let delta = io.view.metrics.get(total).copied().unwrap_or(0).saturating_sub(before);
        if delta != 0 {
            io.view.count(part, delta);
        }
    }
    applied?;
    state.tree.latest_cut = cut;
    Ok(())
}

#[derive(Clone, Copy, PartialEq)]
enum Scope {
    Fresh,
    Segments,
    Both,
}

fn checked(
    k: Vec<u8>,
    c: temporal::Change,
    actual: Option<[u8; 32]>,
) -> Result<(Vec<u8>, Option<Vec<u8>>)> {
    if actual != c.expected || c.expected == c.new {
        return Err("temporal posting preimage mismatch or ineffective duplicate".into());
    }
    Ok((k, c.new.map(|v| v.to_vec())))
}

// Snapshot numeric totals once per batch. The two spans exclude cursor
// decoding, dictionary checks, and the interleaved mutable block publication.
trait ProbeIo: PageIo {
    fn metrics(&mut self) -> &mut BTreeMap<String, u64>;
}
impl ProbeIo for KeyView<'_, '_> {
    fn metrics(&mut self) -> &mut BTreeMap<String, u64> {
        self.view.metrics
    }
}
fn measured<I: ProbeIo + ?Sized>(
    io: &mut I,
    phase: &'static str,
    query: impl FnOnce(&mut I) -> Result<()>,
) -> Result<()> {
    let keys = ["page_loads", "page_bytes_loaded"];
    let before = keys.map(|k| io.metrics().get(k).copied().unwrap_or(0));
    let started = Instant::now();
    let result = query(io);
    let metrics = io.metrics();
    record_elapsed(metrics, phase, started, result.is_err());
    for (key, start) in keys.into_iter().zip(before) {
        let delta = metrics.get(key).copied().unwrap_or(0).saturating_sub(start);
        *metrics.entry(format!("{phase}_{key}")).or_default() += delta;
    }
    result
}

// A staged predecessor check owns no page or merge cursor after returning.
// The next batch uses the then-current frontier at the same scientific cut.
// The key budget includes the duplicate owner bytes in the assembled key,
// plus at most one maximum-width change. The digest buffers are fixed-width.
fn apply_changes<I: ProbeIo + ?Sized>(
    io: &mut I,
    changes: &mut Segments,
    cut: u64,
    heads: &HeadCuts,
    mut next: impl FnMut(&mut I) -> Result<Option<(temporal::Change, Scope)>>,
    mut frozen: impl FnMut(&mut I, &temporal::Change) -> Result<Option<[u8; 32]>>,
) -> Result<()> {
    let previous = changes.latest_cut();
    let mut ready = std::collections::VecDeque::new();
    let mut done = false;
    let mut fresh = 0;
    let mut segments = 0;
    let mut both = 0;
    let mut overlay_values = 0;
    let mut tombstones = 0;
    let mut probes_sent = 0;
    let mut frozen_lookups = 0;
    let mut work = posting_segments::ProbeWork::default();
    let result = changes.apply_sorted(io, cut, |io, seen| {
        if !ready.is_empty() || done {
            return Ok(ready.pop_front());
        }
        let mut batch = Vec::new();
        let mut bytes = 0;
        while batch.len() < crate::posting_segments::LOOKUP_BATCH_KEYS && bytes < 1024 * 1024 {
            let Some((c, scope)) = next(io)? else {
                done = true;
                break;
            };
            let k = key(c.term, &c.owner)?;
            match scope {
                Scope::Fresh => fresh += 1,
                Scope::Segments => segments += 1,
                Scope::Both => both += 1,
            }
            if scope == Scope::Fresh && batch.is_empty() {
                return checked(k, c, None).map(Some);
            }
            bytes += k.len() + c.owner.len();
            batch.push((k, c, scope));
        }
        if batch.is_empty() {
            return Ok(None);
        }
        let probes = batch
            .iter()
            .filter(|r| r.2 != Scope::Fresh)
            .map(|r| r.0.as_slice())
            .collect::<Vec<_>>();
        let mut found = Vec::with_capacity(probes.len());
        probes_sent += probes.len() as u64;
        measured(io, "temporal_overlay", |io| {
            let cuts = probes.iter().map(|k| heads.lexical(k)).collect::<Vec<_>>();
            let mut selected_row = |k: &[u8], selected: Option<Option<Vec<u8>>>| {
                if probes.get(found.len()) != Some(&k) {
                    return Err("temporal overlay key mismatch".into());
                }
                // Retain only hashes. Some(None) is a deletion, so it suppresses
                // the base; None alone permits the authenticated frozen lookup.
                let digest = match selected {
                    None => None,
                    Some(stored) => Some(stored.map(|v| posting_digest(&k[8..], &v)).transpose()?),
                };
                match digest {
                    Some(Some(_)) => overlay_values += 1,
                    Some(None) => tombstones += 1,
                    None => (),
                }
                found.push(digest);
                Ok(())
            };
            if cuts.iter().all(Option::is_none) {
                return seen.selections(io, &probes, previous, selected_row);
            }
            seen.selections_at_cuts(
                io, &probes, previous, &mut work, heads.shadow, &cuts, &mut selected_row,
            )
        })?;
        if found.len() != probes.len() {
            return Err("temporal overlay result count differs".into());
        }
        measured(io, "temporal_resolution", |io| {
            let mut found = found.into_iter();
            for (k, c, scope) in batch {
                let actual = if scope == Scope::Fresh {
                    None
                } else {
                    match found.next().ok_or("temporal overlay missing selection")? {
                        Some(value) => value,
                        None if scope == Scope::Both => {
                            frozen_lookups += 1;
                            frozen(io, &c)?
                        }
                        None => None,
                    }
                };
                ready.push_back(checked(k, c, actual)?);
            }
            Ok(())
        })?;
        Ok(ready.pop_front())
    });
    for (key, n) in [
        ("temporal_predecessor_absent_new_identity", fresh),
        ("temporal_predecessor_segments", segments),
        ("temporal_predecessor_both", both),
        ("temporal_overlay_probes", probes_sent),
        ("temporal_overlay_excluded_cut_windows", work.excluded_cut_windows),
        ("temporal_overlay_scoped_normal_windows", work.normal_windows),
        ("temporal_overlay_scoped_scalar_keys", work.scalar_keys),
        ("temporal_overlay_values", overlay_values),
        ("temporal_overlay_tombstones", tombstones),
        ("temporal_frozen_lookups", frozen_lookups),
    ] {
        *io.metrics().entry(key.into()).or_default() += n;
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeMap;

    #[derive(Default)]
    struct Memory {
        bodies: BTreeMap<u64, Vec<u8>>,
        next: u64,
        cache: pages::WriteCache,
        counters: BTreeMap<String, u64>,
    }
    impl ProbeIo for Memory {
        fn metrics(&mut self) -> &mut BTreeMap<String, u64> {
            &mut self.counters
        }
    }
    impl PageIo for Memory {
        fn allocate(&mut self) -> Result<u64> {
            self.next += 1;
            Ok(self.next)
        }
        fn get(&mut self, id: u64) -> Result<Vec<u8>> {
            let body = self.bodies.get(&id).ok_or("missing temporal fixture page")?;
            *self.counters.entry("page_loads".into()).or_default() += 1;
            *self.counters.entry("page_bytes_loaded".into()).or_default() += body.len() as u64;
            Ok(body.clone())
        }
        fn put(&mut self, id: u64, raw: Vec<u8>) -> Result<()> {
            self.cache.invalidate(id);
            assert!(self.bodies.insert(id, raw).is_none());
            Ok(())
        }
        fn retire(&mut self, id: u64) -> Result<()> {
            self.cache.invalidate(id);
            assert!(self.bodies.remove(&id).is_some());
            Ok(())
        }
        fn page_format(&self) -> pages::PageFormat {
            pages::PageFormat::CompactV3
        }
        fn write_cache(&mut self) -> Option<&mut pages::WriteCache> {
            Some(&mut self.cache)
        }
    }
    const OWNER: &[u8] = b"ssynthetic-repeated-identity-with-long-suffix\0\0";
    fn snapshot(io: &Memory) -> Memory {
        Memory {
            bodies: io.bodies.clone(),
            next: io.next,
            cache: Default::default(),
            counters: Default::default(),
        }
    }
    fn history(terms: u64) -> (Segments, Memory) {
        let mut s = Segments::new(7);
        let mut io = Memory::default();
        let mut input = (1..=terms)
            .filter(|t| matches!(t % 6, 0 | 1 | 5))
            .map(|term| {
                (
                    key(term, OWNER).unwrap(),
                    (term % 6 != 1).then(|| vec![2; 32]),
                )
            });
        s.apply_sorted(&mut io, 8, |_, _| Ok(input.next())).unwrap();
        (s, io)
    }
    fn edit(term: u64) -> (temporal::Change, Scope) {
        let expected = match term % 6 {
            0 | 5 => Some([2; 32]),
            2 => Some([9; 32]),
            _ => None,
        };
        let scope = match term % 6 {
            3 | 5 => Scope::Segments,
            4 => Scope::Fresh,
            _ => Scope::Both,
        };
        (
            temporal::Change {
                term,
                owner: OWNER.to_vec(),
                expected,
                new: (term % 6 != 0).then_some([4; 32]),
            },
            scope,
        )
    }
    fn prior(c: &temporal::Change) -> Result<Option<[u8; 32]>> {
        assert_eq!(
            c.term % 6,
            2,
            "tombstones, fresh identities and post-base IDs must suppress fallback"
        );
        Ok(Some([9; 32]))
    }
    #[test]
    fn temporal_read_counters_distinguish_tombstones_gaps_and_frozen_probes() {
        let (mut s, mut io) = history(12);
        let mut inputs = (1..=12).map(edit);
        apply_changes(&mut io, &mut s, 9, &HeadCuts::default(), |_| Ok(inputs.next()), |_, c| prior(c)).unwrap();
        for (label, expected) in [
            ("temporal_predecessor_absent_new_identity", 2),
            ("temporal_predecessor_segments", 4),
            ("temporal_predecessor_both", 6),
            ("temporal_overlay_probes", 10),
            ("temporal_overlay_values", 4),
            ("temporal_overlay_tombstones", 2),
            ("temporal_frozen_lookups", 2),
        ] {
            assert_eq!(io.counters[label], expected, "{label}");
        }
    }

    fn comparison(terms: u64, pairs: usize) {
        use std::time::Instant;
        let (s, original) = history(terms);
        let mut reference = None;
        for pair in 0..pairs {
            for batch in [pair % 2 == 1, pair % 2 == 0] {
                let mut next = s.clone();
                let mut io = snapshot(&original);
                let mut inputs = (1..=terms).map(edit);
                let mut base_reads = 0;
                let mut frozen = |_: &mut Memory, c: &temporal::Change| {
                    base_reads += 1;
                    prior(c)
                };
                let start = Instant::now();
                if batch {
                    let mut exhausted = false;
                    apply_changes(
                        &mut io,
                        &mut next,
                        9,
                        &HeadCuts::default(),
                        |_| {
                            assert!(!exhausted);
                            let item = inputs.next();
                            exhausted = item.is_none();
                            Ok(item)
                        },
                        &mut frozen,
                    )
                    .unwrap();
                } else {
                    next.apply_sorted(&mut io, 9, |io, seen| {
                        let Some((c, scope)) = inputs.next() else {
                            return Ok(None);
                        };
                        let k = key(c.term, &c.owner)?;
                        let actual = if scope == Scope::Fresh {
                            None
                        } else {
                            match seen.selection(io, &k, 8)? {
                                Some(v) => v
                                    .map(|v| row(c.term, &c.owner, &v).map(|r| r.value))
                                    .transpose()?,
                                None if scope == Scope::Segments => None,
                                None => frozen(io, &c)?,
                            }
                        };
                        checked(k, c, actual).map(Some)
                    })
                    .unwrap();
                }
                let elapsed = start.elapsed();
                assert_eq!(base_reads, (terms + 4) / 6);
                next.check().unwrap();
                if pairs > 1 {
                    let counters = io.cache.metrics();
                    println!(
                        "{}",
                        json!({"terms":terms,"pair":pair,"batched":batch,
                        "elapsed_us":elapsed.as_micros(),"cache_hits":counters[0].1,
                        "page_decodes":counters[4].1,"frozen":base_reads})
                    );
                }
                let signature = (serde_json::to_vec(&next).unwrap(), io.next, io.bodies);
                if let Some(ref previous) = reference {
                    assert!(previous == &signature, "different temporal physical result");
                } else {
                    reference = Some(signature);
                }
            }
        }
    }
    #[test]
    fn temporal_batches_preserve_order_tombstones_base_fallback_and_physical_merges() {
        comparison(3331, 1);
    }

    #[test]
    fn temporal_batches_reject_late_conflicts_and_malformed_prior_digests() {
        let (s, io) = history(2200);
        for mode in 0..=4 {
            let mut next = s.clone();
            let mut staged = snapshot(&io);
            let mut inputs = (1..=2200).map(|term| {
                let (mut c, scope) = edit(term);
                if term == 2196 + mode {
                    c.expected = Some([99; 32]);
                }
                (c, scope)
            });
            let error = apply_changes(
                &mut staged,
                &mut next,
                9,
                &HeadCuts::default(),
                |_| Ok(inputs.next()),
                |_, c| prior(c),
            )
            .unwrap_err();
            assert!(error.contains("preimage mismatch"));
            assert!(staged.next > io.next);
        }
        let (mut same, scope) = edit(5);
        same.new = same.expected;
        let mut input = [edit(4), (same, scope)].into_iter();
        let err = apply_changes(
            &mut snapshot(&io),
            &mut s.clone(),
            9,
            &HeadCuts::default(),
            |_| Ok(input.next()),
            |_, _| panic!(),
        )
        .unwrap_err();
        assert!(err.contains("ineffective duplicate"));
        let mut s = Segments::new(7);
        let mut bad = Memory::default();
        let mut rows = [(key(5, OWNER).unwrap(), Some(vec![2; 33]))].into_iter();
        s.apply_sorted(&mut bad, 8, |_, _| Ok(rows.next())).unwrap();
        let mut edits = [edit(3), edit(5)].into_iter();
        let err =
            apply_changes(&mut bad, &mut s, 9, &HeadCuts::default(), |_| Ok(edits.next()), |_, _| panic!()).unwrap_err();
        assert!(err.contains("shape differs"));
    }

    // The two physical names have the same final 32 bytes. A positive
    // persisted run filter therefore says nothing about either owner.
    const OTHER: &[u8] = b"sother-synthetic-repeated-identity-with-long-suffix\0\0";
    const TERMS: u64 = 3074;

    fn head_history() -> (Segments, Memory) {
        let mut changes = Segments::new(7);
        let mut io = Memory::default();
        for cut in 8..=25 {
            // A full withdrawal at 21, followed by a later re-selection
            // of the very same source. Cut 25 removes only the odd grams.
            let target = matches!(cut, 19 | 21 | 23 | 25);
            let owner = if target { OWNER } else { OTHER };
            let head = match cut {
                8 | 10 | 12 | 14 | 16 | 18 | 22 => Some([7; 32]),
                19 | 23 => Some([8; 32]),
                25 => Some([9; 32]),
                _ => None,
            };
            let mut rows = std::iter::once((key(1, owner).unwrap(), head.map(|d| d.to_vec())))
                .chain(
                    (0..TERMS)
                        .filter(|i| (!target || i % 3 != 2) && (cut != 25 || i % 2 != 0))
                        .map(|i| {
                            (
                                key(32 + 2 * i, owner).unwrap(),
                                head.filter(|_| cut != 25).map(|_| PRESENT.to_vec()),
                            )
                        }),
                );
            changes
                .apply_sorted(&mut io, cut, |_, _| Ok(rows.next()))
                .unwrap();
        }
        (changes, io)
    }

    fn planned(owner: &[u8]) -> PlannedHeads {
        let mut plan = PlannedHeads::default();
        plan.observe(owner, Some(b"qualified-head".to_vec()), TERMS);
        plan
    }

    fn scoped_edits(other_kind: bool) -> impl Iterator<Item = (temporal::Change, Scope)> {
        let offset = u64::from(other_kind);
        std::iter::once(temporal::Change {
            term: 1 + offset,
            owner: OWNER.to_vec(),
            expected: (!other_kind).then_some([9; 32]),
            new: Some([10; 32]),
        })
        .chain((0..TERMS).map(move |i| {
            let existed = !other_kind && i % 2 == 0 && i % 3 != 2;
            temporal::Change {
                term: 32 + 2 * i + offset,
                owner: OWNER.to_vec(),
                expected: existed.then_some(PRESENT),
                new: (!existed).then_some(PRESENT),
            }
        }))
        .map(|c| (c, Scope::Segments))
    }

    #[test]
    fn temporal_head_cuts_match_physical_baseline_through_merges_and_cross_kind_misses() {
        let (history, original) = head_history();
        for other_kind in [false, true] {
            let mut control = None;
            let mut baseline = 0;
            for mode in 0..3 {
                let mut changes = history.clone();
                let mut io = snapshot(&original);
                let mut heads = HeadCuts::default();
                if mode != 0 {
                    heads = planned(OWNER)
                        .resolve(&mut io, &changes, |_, owner, encoded| {
                            assert_eq!(owner, OWNER);
                            assert_eq!(encoded, b"qualified-head");
                            Ok(Some(if other_kind { 2 } else { 1 }))
                        })
                        .unwrap();
                    let expected: &[u64] = if other_kind { &[] } else { &[19, 21, 23, 25] };
                    assert_eq!(heads.by_owner[OWNER].1.as_slice(), expected);
                    assert_eq!(
                        heads.lexical(&key(1 + u64::from(other_kind), OWNER).unwrap()),
                        None
                    );
                    heads.shadow = mode == 1;
                }
                let reads = io.counters.get("page_loads").copied().unwrap_or(0);
                let mut edits = scoped_edits(other_kind);
                apply_changes(
                    &mut io,
                    &mut changes,
                    26,
                    &heads,
                    |_| Ok(edits.next()),
                    |_, _| panic!(),
                )
                .unwrap();
                changes.check().unwrap();
                let total = reads + io.counters["temporal_overlay_page_loads"];
                assert_eq!(io.counters["temporal_overlay_probes"], TERMS + 1);
                let removed = (0..TERMS).filter(|i| i % 2 != 0 && i % 3 != 2).count() as u64;
                assert_eq!(
                    io.counters["temporal_overlay_tombstones"],
                    if other_kind { 0 } else { removed }
                );
                if mode == 0 {
                    baseline = total;
                } else {
                    assert!(io.counters["temporal_overlay_excluded_cut_windows"] > 0);
                    if mode == 2 {
                        assert!(total < baseline, "kind={other_kind} {total} vs {baseline}");
                    }
                }
                let signature = (serde_json::to_vec(&changes).unwrap(), io.next, io.bodies);
                if let Some(control) = &control {
                    assert!(control == &signature, "different temporal physical result");
                } else {
                    control = Some(signature);
                }
            }
        }
    }

    #[test]
    fn temporal_head_cuts_require_complete_root_and_delegated_coverage() {
        let mut plan = PlannedHeads::default();
        let mut names = BTreeMap::new();
        let mut owner = Vec::new();
        for (variant, id, count) in [("delegated", 2, 0), ("root", 1, 32)] {
            let parts = vec![
                json!("project"),
                json!("mission"),
                json!(variant),
                json!("candidate"),
                json!("shared"),
            ];
            let physical = one_owner(&parts).unwrap();
            if !owner.is_empty() {
                assert_eq!(owner, physical);
            }
            owner = physical;
            let head = model::encode_key(&head_term(&parts)).unwrap();
            names.insert(head.clone(), id);
            plan.observe(&owner, Some(head), count);
        }
        let mut changes = Segments::new(7);
        let mut io = Memory::default();
        for (cut, entries) in [
            (8, vec![(1, Some(3)), (2, Some(5))]),
            (9, vec![(2, None)]),
            (10, vec![(1, Some(4))]),
            (11, vec![(1, None), (2, Some(5))]),
        ] {
            let mut rows = entries
                .into_iter()
                .map(|(term, digest)| (key(term, &owner).unwrap(), digest.map(|d| vec![d; 32])));
            changes
                .apply_sorted(&mut io, cut, |_, _| Ok(rows.next()))
                .unwrap();
        }
        let heads = plan
            .resolve(&mut io, &changes, |_, physical, encoded| {
                assert_eq!(physical, owner.as_slice());
                Ok(Some(names[encoded]))
            })
            .unwrap();
        assert_eq!(io.counters["temporal_head_history_scopes"], 2);
        assert_eq!(io.counters["temporal_head_history_cuts"], 4);
        assert_eq!(heads.lexical(&key(1, &owner).unwrap()), None);
        assert_eq!(heads.lexical(&key(2, &owner).unwrap()), None);
        assert_eq!(
            heads.lexical(&key(3, &owner).unwrap()),
            Some(&[8, 9, 10, 11][..])
        );
        // Missing and aliased second members cannot leave a usable prefix.
        for second in [None, Some(1)] {
            let mut n = 0;
            let partial = plan
                .resolve(&mut io, &changes, |_, _, _| {
                    n += 1;
                    Ok(if n == 1 { Some(1) } else { second })
                })
                .unwrap();
            assert_eq!(n, 2);
            assert!(partial.by_owner.is_empty());
        }
    }

    #[test]
    fn temporal_head_cuts_decline_ambiguous_owners_partial_lists_and_wide_histories() {
        let (mut changes, mut io) = head_history();
        for extra in [None, Some(b"qualified-head".to_vec())] {
            let mut plan = planned(OWNER);
            plan.observe(OWNER, extra, 0);
            let heads = plan.resolve(&mut io, &changes, |_, _, _| panic!()).unwrap();
            assert!(heads.by_owner.is_empty());
        }
        let head = key(1, OWNER).unwrap();
        assert_eq!(
            changes.history_cuts(&mut io, &head, 3, |_| Ok(())).unwrap(),
            None
        );
        let mut wide = Some((key(1, &vec![2; pages::MAX_KEY_BYTES]).unwrap(), None));
        changes
            .apply_sorted(&mut io, 26, |_, _| Ok(wide.take()))
            .unwrap();
        assert_eq!(
            changes
                .history_cuts(&mut io, &head, 10, |_| Ok(()))
                .unwrap(),
            None
        );
    }

    #[test]
    fn temporal_head_cuts_keep_frozen_preimages_and_fail_closed_on_missing_history() {
        let mut changes = Segments::new(7);
        let mut io = Memory::default();
        let mut rows = [
            (key(1, OTHER).unwrap(), Some(vec![8; 32])),
            (key(36, OTHER).unwrap(), Some(PRESENT.to_vec())),
        ]
        .into_iter();
        changes
            .apply_sorted(&mut io, 8, |_, _| Ok(rows.next()))
            .unwrap();
        let heads = planned(OWNER)
            .resolve(&mut io, &changes, |_, _, _| Ok(Some(1)))
            .unwrap();
        assert_eq!(heads.lexical(&key(32, OWNER).unwrap()), Some(&[][..]));
        for conflict in [false, true] {
            let mut edits = scoped_edits(false).take(3).map(|(c, _)| (c, Scope::Both));
            let mut count = 0;
            let result = apply_changes(
                &mut snapshot(&io),
                &mut changes.clone(),
                9,
                &heads,
                |_| Ok(edits.next()),
                |_, c| {
                    count += 1;
                    Ok(match c.term {
                        1 => Some([9; 32]),
                        32 => Some(PRESENT),
                        34 => conflict.then_some(PRESENT),
                        _ => panic!(),
                    })
                },
            );
            assert_eq!(count, 3);
            if conflict {
                assert!(result.unwrap_err().contains("preimage mismatch"));
            } else {
                result.unwrap();
            }
        }
        let mut broken = snapshot(&io);
        broken.bodies.clear();
        assert!(
            planned(OTHER)
                .resolve(&mut broken, &changes, |_, _, _| Ok(Some(1)))
                .is_err()
        );
    }

    #[test]
    fn temporal_head_cuts_shadow_rejects_omitted_tombstones_and_checks_selected_digests() {
        let mut changes = Segments::new(7);
        let mut io = Memory::default();
        let mut rows = [
            (key(1, OWNER).unwrap(), None),
            (key(34, OWNER).unwrap(), None),
        ]
        .into_iter();
        changes
            .apply_sorted(&mut io, 8, |_, _| Ok(rows.next()))
            .unwrap();
        let mut heads = HeadCuts::default();
        heads.shadow = true;
        heads.by_owner
            .insert(OWNER.to_vec(), (BTreeSet::from([1]), vec![]));
        let mut edits = scoped_edits(false);
        let err = apply_changes(
            &mut snapshot(&io),
            &mut changes.clone(),
            9,
            &heads,
            |_| Ok(edits.next()),
            |_, _| panic!(),
        )
        .unwrap_err();
        assert!(err.contains("shadow cut gap returned a posting"), "{err}");
        let mut bad = Some((key(1, OWNER).unwrap(), Some(vec![3; 33])));
        changes
            .apply_sorted(&mut io, 9, |_, _| Ok(bad.take()))
            .unwrap();
        let result = planned(OWNER).resolve(&mut io, &changes, |_, _, _| Ok(Some(1)));
        assert!(result.err().unwrap().contains("shape differs"));
    }

    #[test]
    #[ignore = "release-mode synthetic historical-owner temporal differential"]
    fn temporal_batch_comparison() {
        for n in [96, 3250, 17920] {
            comparison(n, 5);
        }
    }
}
