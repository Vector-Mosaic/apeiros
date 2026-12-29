//! Native current and revision-event inverse maps after a posting-profile adoption.
//! Preserve each frozen ordinary root and the role's original edit semantics.
use super::engine_frozen_owner_set::{FrozenOwnerSet, admitted};
use super::*;
use crate::native_save_scratch::AssignmentMap;
use crate::posting_segments::{LOOKUP_BATCH_KEYS, ProbeWork, Segments, identity};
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

// The sortable codec concatenates self-delimiting components. Scope and
// subject (owner and, for events, the full revision) do not vary between
// field/gram rows for a given posting identity.
pub(super) struct PostingIdentity {
    scope: Vec<u8>,
    subject: Vec<u8>,
}

impl PostingIdentity {
    pub(super) fn new(scope: &[Value], subject: &[Value]) -> Result<Self> {
        Ok(Self {
            scope: model::encode_key(scope)?,
            subject: model::encode_key(subject)?,
        })
    }

    pub(super) fn key(&self, pair: &(String, String)) -> Result<Vec<u8>> {
        let middle = model::encode_key(&[Value::String(pair.0.clone()), Value::String(pair.1.clone())])?;
        Ok([self.scope.as_slice(), &middle, &self.subject].concat())
    }

    // Reuse requires an exact, already checked prefix and suffix, plus
    // exactly two canonical string components. Escaped NULs and every
    // unrecognized shape take the full typed decoder, never an exclusion.
    pub(super) fn matches_plain_pair(&self, key: &[u8]) -> bool {
        let Some(body) = key.strip_prefix(self.scope.as_slice())
            .and_then(|rest| rest.strip_suffix(self.subject.as_slice()))
            .and_then(|middle| middle.strip_prefix(b"s"))
            .and_then(|text| text.strip_suffix(b"\0\0"))
        else {
            return false;
        };
        let Some(i) = body.iter().position(|&b| b == 0) else {
            return false;
        };
        let Some(gram) = body[i..].strip_prefix(b"\0\0s") else {
            return false;
        };
        !gram.contains(&0) && std::str::from_utf8(body).is_ok()
    }
}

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
    restored_runs: u64,
    proved_absent: u64,
    physical: u64,
    normal_gaps: u64,
    excluded_windows: u64,
    identity_restored_runs: u64,
    identity_covered_runs: u64,
    identity_eligible_keys: u64,
    identity_proved_keys: u64,
    identity_skipped_keys: u64,
    identity_shadow_keys: u64,
    identity_unproved_keys: u64,
    identity_excluded_windows: u64,
    identity_mixed_windows: u64,
    identity_overlay_hits: u64,
    identity_base_hits: u64,
    probes: ProbeWork,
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
        for (suffix, value) in [
            ("bloom_probes", self.probes.bloom_probes),
            ("bloom_rejections", self.probes.bloom_rejections),
            ("hint_restored_runs", self.restored_runs),
            ("hint_probes", self.probes.hint_probes),
            ("hint_rejections", self.probes.hint_rejections),
            ("normal_windows", self.probes.normal_windows),
            ("scalar_keys", self.probes.scalar_keys),
            ("wide_fallback_keys", self.probes.wide_fallback_keys),
            ("identity_restored_runs", self.identity_restored_runs),
            ("identity_covered_runs", self.identity_covered_runs),
            ("identity_eligible_keys", self.identity_eligible_keys),
            ("identity_proved_keys", self.identity_proved_keys),
            ("identity_skipped_keys", self.identity_skipped_keys),
            ("identity_shadow_keys", self.identity_shadow_keys),
            ("identity_unproved_keys", self.identity_unproved_keys),
            ("identity_excluded_windows", self.identity_excluded_windows),
            ("identity_mixed_windows", self.identity_mixed_windows),
            ("identity_overlay_hits", self.identity_overlay_hits),
            ("identity_base_hits", self.identity_base_hits),
        ] {
            io.count(&format!("ordinary_{name}_{suffix}"), value);
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum Mode {
    Enabled,
    Shadow,
    Off,
}

impl Mode {
    pub(super) fn selected() -> Self {
        // A staging override can only remove accelerations. The installed
        // runtime clears ambient overrides before admitting the release.
        match std::env::var_os("RHX_ORDINARY_IDENTITY_MODE") {
            None => Self::Enabled,
            Some(value) if value == "shadow" => Self::Shadow,
            Some(_) => Self::Off,
        }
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
    apply_with(io, overlay, base, cut, name, frozen_owners, rows, Mode::selected(), identity::bank(name))
}

fn apply_with<I: pages::PageIo + ?Sized, T>(
    io: &mut I,
    overlay: &mut Segments,
    base: Option<&pages::Root>,
    cut: u64,
    name: &str,
    frozen_owners: Option<&FrozenOwnerSet>,
    rows: T,
    mode: Mode,
    bank: Option<&[std::sync::atomic::AtomicU64]>,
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
    let shadow = mode == Mode::Shadow;
    let frozen_owners = frozen_owners.filter(|_| mode != Mode::Off);
    let normal = frozen_owners.and_then(|set| set.normal(name));
    let mut coverage = normal.and_then(|set| {
        use super::engine_frozen_owner_set::identity_digest;
        let identify: fn(&[u8]) -> Option<[u8; 32]> = match name {
            "current" => |key| identity_digest(key, "current"),
            "events" => |key| identity_digest(key, "events"),
            _ => return None,
        };
        identity::Coverage::begin(overlay, name, set.complete_pin?, bank, |root| set.covers(root), identify)
    });
    if let Some(proof) = &coverage {
        lookups.identity_restored_runs = proof.restored_runs;
        lookups.identity_covered_runs = proof.covered_runs;
    }
    let result = overlay.apply_ordinary(io, name, cut, mode == Mode::Enabled, |io, segments| {
        loop {
            if let Some(row) = ready.pop_front() {
                return Ok(Some(row));
            }
            let mut batch = Vec::new();
            let mut bytes = 0;
            while batch.len() < PENDING_KEYS && bytes < BATCH_BYTES {
                let Some(row) = rows.next().transpose()? else { break };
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
            let probes: Vec<_> = batch.iter().map(|row| row.key.as_slice()).collect();
            let absent = frozen_owners.map(|set| set.batch_exclusions(&probes, name));
            let mut retained = Vec::with_capacity(batch.len());
            let mut indexes = Vec::with_capacity(batch.len());
            let mut need_base = vec![false; batch.len()];
            let mut covered_gap = vec![false; batch.len()];
            let complete = coverage.as_ref().is_some_and(|proof| proof.complete);
            for (i, &key) in probes.iter().enumerate() {
                if let (Some(proof), Some(ids)) = (&coverage, &absent)
                    && let Some(id) = ids[i].identity
                    && posting_segments::fits_normal_key(key)
                {
                    lookups.identity_eligible_keys += 1;
                    // A merge can have moved an old unknown row into a
                    // covered run since the previous batch of this write.
                    covered_gap[i] = ids[i].normal && proof.absent(&id)
                        && !segments.recovered_may_contain(&id);
                }
                if complete && covered_gap[i] {
                    lookups.identity_proved_keys += 1;
                    if !shadow {
                        lookups.identity_skipped_keys += 1;
                        // The mutable proof cannot rule out an older frozen value.
                        if absent.as_ref().is_some_and(|v| v[i].frozen) {
                            changed[i] = batch[i].changed(None)?;
                            lookups.proved_absent += 1;
                        } else {
                            need_base[i] = true;
                        }
                        continue;
                    }
                    lookups.identity_shadow_keys += 1;
                } else {
                    lookups.identity_unproved_keys += 1;
                }
                indexes.push(i);
                retained.push(key);
            }
            // An unchanged anchor needs only the static set. An inherited
            // run needs the union with later additions. On a mixed batch
            // preserve the exact ordinals and order of the unproven keys.
            let can_prune = absent.as_ref().is_some_and(|ids| indexes.iter().any(|&i| ids[i].normal));
            let exclude = |covered: bool, root: &pages::Root, offset: usize, windows: &[pages::SeekWindow<'_>]| {
                if !can_prune {
                    return pages::WindowGap::None;
                }
                let (Some(set), Some(ids)) = (normal, absent.as_ref()) else {
                    return pages::WindowGap::None;
                };
                // The rolling union can include a post-issuance addition.
                // A surviving older anchor still excludes that identity.
                let anchored = set.covers(root);
                if !covered && !anchored {
                    return pages::WindowGap::None;
                }
                let skip = |w: &pages::SeekWindow<'_>| {
                    let i = indexes[offset + w.ordinal];
                    if anchored { ids[i].normal } else { covered_gap[i] }
                };
                let count = windows.iter().filter(|w| skip(w)).count();
                if count == 0 {
                    return pages::WindowGap::None;
                }
                if !shadow {
                    lookups.identity_excluded_windows += count as u64;
                    if anchored {
                        lookups.normal_gaps += 1;
                        lookups.excluded_windows += count as u64;
                    }
                }
                if count == windows.len() {
                    return pages::WindowGap::All;
                }
                lookups.identity_mixed_windows += count as u64;
                pages::WindowGap::Mixed(windows.iter().map(skip).collect())
            };
            let mut at = 0;
            segments.selections_with_gaps(io, &retained, source, &mut lookups.probes, shadow, exclude, |key, actual| {
                let i = *indexes.get(at).ok_or("extra ordinary overlay result")?;
                at += 1;
                let row = &batch[i];
                if key != row.key {
                    return Err("ordinary overlay returned a different key".into());
                }
                match actual {
                    Some(actual) => {
                        if shadow && complete && covered_gap[i] {
                            return Err("shadow complete identity absence returned a posting".into());
                        }
                        lookups.identity_overlay_hits += 1;
                        changed[i] = row.changed(actual.as_deref())?;
                    }
                    None if !shadow && absent.as_ref().is_some_and(|v| v[i].frozen) => {
                        changed[i] = row.changed(None)?;
                        lookups.proved_absent += 1;
                    }
                    None => need_base[i] = true,
                }
                Ok(())
            })?;
            if at != indexes.len() {
                return Err("ordinary overlay did not exhaust its keys".into());
            }
            let missing: Vec<_> = (0..batch.len()).filter(|&i| need_base[i]).collect();
            let keys: Vec<_> = missing.iter().map(|&i| probes[i]).collect();
            lookups.physical += keys.len() as u64;
            let mut base_indexes = missing.iter();
            pages::visit_keys(io, base, &keys, &mut |key, actual| {
                let i = *base_indexes.next().ok_or("extra ordinary base result")?;
                if key != batch[i].key {
                    return Err("ordinary base lookup returned a different key".into());
                }
                if actual.is_some() {
                    if shadow && absent.as_ref().is_some_and(|v| v[i].frozen) {
                        return Err("shadow frozen owner absence returned a posting".into());
                    }
                    lookups.identity_base_hits += 1;
                }
                changed[i] = batch[i].changed(actual)?;
                Ok(())
            })?;
            if base_indexes.next().is_some() {
                return Err("ordinary base lookup did not exhaust its keys".into());
            }
            for (i, (row, needed)) in batch.into_iter().zip(changed).enumerate() {
                if needed {
                    if let Some(proof) = &mut coverage {
                        proof.account(absent.as_ref().and_then(|v| v[i].identity.as_ref()));
                    }
                    ready.push_back((row.key, row.value));
                }
            }
        }
    });
    if let Some(proof) = coverage {
        proof.finish(overlay, name, result.is_ok());
    }
    lookups.restored_runs = result?;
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

    fn complete_asset(io: &mut TestPages, m: &Manifest, frozen: &[&str]) -> Value {
        use super::super::engine_frozen_owner_set::{ANCHOR_HEIGHT, owner_digest};
        use super::super::engine_normal_census::census;
        let mut owners: Vec<_> = frozen.iter().map(|owner| {
            owner_digest(owner).iter().map(|b| format!("{b:02x}")).collect::<String>()
        }).collect();
        owners.sort();
        let mut asset = json!({
            "schema":"rhx.frozen-ordinary-owner-set.v3", "projection_profile_digest":m.profile,
            "base_cut":5, "roots":{"current":m.roots["current"],"events":m.roots["events"]},
            "row_counts": {
                "current":m.roots["current"].as_ref().map_or(0, |r| r.count),
                "events":m.roots["events"].as_ref().map_or(0, |r| r.count)
            },
            "owner_sha256":owners,
            "normal":{"snapshot_cut":m.ordinary_posting_segments.as_ref().unwrap().current.latest_cut()},
        });
        for role in ["current", "events"] {
            let page = census(io, m, &json!({
                "op":"audit_normal_ordinary_owner_census","role":role,
                "offset":0,"limit":65536,"root_sha256":null,"complete_normal":true,
            }), ANCHOR_HEIGHT).unwrap();
            assert_eq!(page["complete"], true);
            assert_eq!(page["complete_normal"], true);
            asset["normal"][role] = json!({
                "anchors":page["anchors"], "owner_sha256":page["owner_sha256"],
                "root_sha256":page["root_sha256"], "total_rows":page["total_rows"],
            });
        }
        asset
    }

    fn test_bank() -> Vec<std::sync::atomic::AtomicU64> {
        (0..identity::BANK).map(|_| std::sync::atomic::AtomicU64::new(0)).collect()
    }

    fn on_bank(
        io: &mut TestPages,
        m: &mut Manifest,
        role: &str,
        cut: u64,
        owners: &FrozenOwnerSet,
        mode: Mode,
        bank: &[std::sync::atomic::AtomicU64],
        edits: Vec<Update>,
    ) -> Result<FrozenLookups> {
        let (segments, base, cut) = writer(m, role, Some(cut))?;
        apply_with(io, segments, base, cut, role, Some(owners),
            edits.into_iter().map(Ok), mode, Some(bank))
    }

    #[test]
    fn complete_identity_matches_physical_and_shadow_after_sibling_merges_and_deletions() {
        use super::super::engine_frozen_owner_set::bind_for_test;
        for name in ["current", "events"] {
            let mut io = TestPages::default();
            let base = inverse_key(name, "base");
            let mut m = with_root(&mut io, name, &[(&base, b"true")]);
            let old = inverse_key(name, "seed");
            for role in ["current", "events"] {
                let key = inverse_key(role, "seed");
                change(&mut io, &mut m, role, 6, vec![exact(&key, None, Some(b"true"))]).unwrap();
            }
            let set = bind_for_test(&complete_asset(&mut io, &m, &["base"]), &m).unwrap();
            // Event revision is part of the identity even with the same owner.
            let fresh = if name == "events" {
                let mut parts = model::decode_key(&old).unwrap();
                parts[7] = json!(1);
                model::encode_key(&parts).unwrap()
            } else {
                inverse_key(name, "fresh")
            };
            let other = inverse_key(name, "second");
            let updates = |cut| match cut {
                7 => vec![exact(&fresh, None, Some(b"true"))],
                8 => vec![exact(&fresh, Some(b"true"), None)],
                9 => vec![exact(&fresh, None, Some(b"true"))],
                10 => vec![exact(&other, None, Some(b"false"))],
                11 => vec![exact(&base, Some(b"true"), None)],
                12 => vec![exact(&base, None, Some(b"true"))],
                13 => vec![exact(&old, Some(b"true"), None)],
                _ => unreachable!(),
            };
            let (mut reference, mut plain) = (io.clone(), m.clone());
            let (mut replay, mut audited) = (io.clone(), m.clone());
            let (fast, shadow) = (test_bank(), test_bank());
            for cut in 7..=13 {
                // A sibling sees only serialized committed input and the private bank.
                m = serde_json::from_slice(&encode(&m).unwrap()).unwrap();
                let stats = on_bank(&mut io, &mut m, name, cut, &set, Mode::Enabled,
                    &fast, updates(cut)).unwrap();
                let check = on_bank(&mut replay, &mut audited, name, cut, &set, Mode::Shadow,
                    &shadow, updates(cut)).unwrap();
                let full = on_bank(&mut reference, &mut plain, name, cut, &set, Mode::Off,
                    &[], updates(cut)).unwrap();
                assert_eq!(stats.identity_skipped_keys, check.identity_shadow_keys);
                assert_eq!(check.identity_skipped_keys, 0);
                assert_eq!(check.identity_overlay_hits, full.identity_overlay_hits);
                assert_eq!(check.identity_base_hits, full.identity_base_hits);
                assert_eq!(stats.identity_skipped_keys, u64::from(matches!(cut, 7 | 10 | 11)));
                assert_eq!(stats.identity_base_hits, u64::from(cut == 11));
                assert_eq!(stats.identity_overlay_hits, u64::from(matches!(cut, 8 | 9 | 12 | 13)));
                assert_eq!(stats.identity_restored_runs > 0, cut > 7);
                assert_eq!(encode(&m).unwrap(), encode(&plain).unwrap());
                assert_eq!(encode(&audited).unwrap(), encode(&plain).unwrap());
                assert_eq!(io.data, reference.data);
                assert_eq!(replay.data, reference.data);
            }
        }
    }

    #[test]
    fn complete_identity_rejects_false_shadow_gaps_false_preimages_and_bad_observed_bytes() {
        use super::super::engine_frozen_owner_set::bind_for_test;
        let mut io = TestPages::default();
        let mut m = with_root(&mut io, "current", &[]);
        let key = inverse_key("events", "old");
        change(&mut io, &mut m, "current", 6, vec![]).unwrap();
        change(&mut io, &mut m, "events", 6, vec![exact(&key, None, Some(b" true "))]).unwrap();
        let mut asset = complete_asset(&mut io, &m, &[]);
        let set = bind_for_test(&asset, &m).unwrap();
        for mode in [Mode::Enabled, Mode::Off, Mode::Shadow] {
            let false_old = exact(&inverse_key("events", "new"), Some(b"true"), None);
            for edit in [false_old, observed(&key, None)] {
                let error = on_bank(&mut io.clone(), &mut m.clone(), "events", 7, &set,
                    mode, &test_bank(), vec![edit]).unwrap_err();
                assert!(error.contains("preimage"), "{error}");
            }
        }
        // Simulate a bad issuance only in this test. The shadow lane must
        // catch a physical hit under an otherwise exact root and pin.
        asset["normal"]["events"]["owner_sha256"][0] = json!("0".repeat(64));
        let damaged = bind_for_test(&asset, &m).unwrap();
        let error = on_bank(&mut io, &mut m, "events", 7, &damaged, Mode::Shadow,
            &test_bank(), vec![observed(&key, None)]).unwrap_err();
        assert!(error.contains("shadow complete identity"), "{error}");
    }

    #[test]
    fn stale_identity_recovers_from_consumed_rows_without_relying_on_denied_commits() {
        use super::super::engine_frozen_owner_set::bind_for_test;
        use std::sync::atomic::Ordering;
        let mut io = TestPages::default();
        let mut m = with_root(&mut io, "current", &[]);
        let set = bind_for_test(&complete_asset(&mut io, &m, &[]), &m).unwrap();
        let bank = test_bank();
        let a = inverse_key("current", "a");
        let b = inverse_key("current", "b");
        let c = inverse_key("current", "c");
        // The installed census precedes an existing, entirely untracked run.
        change(&mut io, &mut m, "current", 6, vec![exact(&a, None, Some(b"true"))]).unwrap();
        let unproven = on_bank(&mut io, &mut m, "current", 7, &set, Mode::Enabled,
            &bank, vec![exact(&b, None, Some(b"true"))]).unwrap();
        assert_eq!(unproven.identity_skipped_keys, 0);
        // That merge consumed both inputs. Keep 7 intact when 8 rolls back.
        let denied = on_bank(&mut io.clone(), &mut m.clone(), "current", 8, &set,
            Mode::Enabled, &bank, vec![exact(&c, None, Some(b"true"))]).unwrap();
        assert!(denied.identity_restored_runs > 0);
        assert_eq!(denied.identity_skipped_keys, 1);
        let retry = on_bank(&mut io, &mut m, "current", 8, &set, Mode::Enabled, &bank, vec![
            exact(&a, Some(b"true"), None), exact(&b, Some(b"true"), None),
            exact(&c, None, Some(b"false")),
        ]).unwrap();
        assert_eq!(retry.identity_skipped_keys, 1);
        assert_eq!(retry.identity_overlay_hits, 2);
        // A different fork at the same cut must not inherit the speculative result.
        let mut branch = m.clone();
        branch.ordinary_posting_segments.as_mut().unwrap().current = Segments::new(5);
        let mut alternate = TestPages::default();
        for cut in 6..=8 {
            let edits = if cut == 8 { vec![exact(&a, None, Some(b"true"))] } else { vec![] };
            change(&mut alternate, &mut branch, "current", cut, edits).unwrap();
        }
        let miss = on_bank(&mut alternate, &mut branch, "current", 9, &set, Mode::Enabled,
            &bank, vec![exact(&a, Some(b"true"), None)]).unwrap();
        assert_eq!(miss.identity_restored_runs, 0);
        for word in &bank {
            word.fetch_xor(1, Ordering::Relaxed);
        }
        let miss = on_bank(&mut io, &mut m, "current", 9, &set, Mode::Enabled,
            &bank, vec![exact(&c, Some(b"false"), None)]).unwrap();
        assert_eq!(miss.identity_restored_runs, 0);
        assert_eq!(miss.identity_overlay_hits, 1);
    }

    #[test]
    fn earlier_merge_recovers_old_unknown_rows_before_later_preimage_queries() {
        use super::super::engine_frozen_owner_set::bind_for_test;
        let mut io = TestPages::default();
        let mut m = with_root(&mut io, "current", &[]);
        let set = bind_for_test(&complete_asset(&mut io, &m, &[]), &m).unwrap();
        let key = |i: usize| {
            let mut parts = model::decode_key(&inverse_key("current", "old")).unwrap();
            parts[5] = json!(format!("g{i:06}"));
            model::encode_key(&parts).unwrap()
        };
        // Activation is late. This row has no static or private coverage.
        let old = PENDING_KEYS + 1;
        change(&mut io, &mut m, "current", 6, vec![
            exact(&key(old), None, Some(b"true")),
        ]).unwrap();
        let edits = || (0..PENDING_KEYS + 5).map(|i| {
            if i == old {
                exact(&key(i), Some(b"true"), None)
            } else {
                exact(&key(i), None, Some(b"true"))
            }
        }).collect();
        // The first batch merges away the stale source. The next batch
        // must still find its old value in the newly covered merge output.
        let (mut physical, mut plain) = (io.clone(), m.clone());
        change(&mut physical, &mut plain, "current", 7, edits()).unwrap();
        for mode in [Mode::Enabled, Mode::Shadow] {
            let (mut sibling, mut trial) = (io.clone(), m.clone());
            let stats = on_bank(&mut sibling, &mut trial, "current", 7, &set, mode,
                &test_bank(), edits()).unwrap();
            assert_eq!(stats.identity_covered_runs, 0);
            assert_eq!(stats.identity_overlay_hits, 1);
            assert_eq!(encode(&trial).unwrap(), encode(&plain).unwrap());
            assert_eq!(sibling.data, physical.data);
        }
    }

    #[test]
    fn complete_identity_survives_multiple_batches_and_wide_keys_keep_scalar_selection() {
        use super::super::engine_frozen_owner_set::bind_for_test;
        let mut io = TestPages::default();
        let mut m = with_root(&mut io, "current", &[]);
        let set = bind_for_test(&complete_asset(&mut io, &m, &[]), &m).unwrap();
        let bank = test_bank();
        let (mut physical, mut plain) = (io.clone(), m.clone());
        let total = PENDING_KEYS + 5;
        let key = |i: usize, owner: &str| {
            let mut parts = model::decode_key(&inverse_key("current", owner)).unwrap();
            parts[5] = json!(format!("g{i:06}"));
            model::encode_key(&parts).unwrap()
        };
        for (cut, owner) in [(6, "new"), (7, "other")] {
            let edits = || (0..total).map(|i| exact(&key(i, owner), None, Some(b"true"))).collect();
            let fast = on_bank(&mut io, &mut m, "current", cut, &set, Mode::Enabled,
                &bank, edits()).unwrap();
            change(&mut physical, &mut plain, "current", cut, edits()).unwrap();
            assert_eq!(fast.identity_skipped_keys, total as u64);
            assert_eq!(fast.probes.bloom_probes, 0);
            assert_eq!(encode(&m).unwrap(), encode(&plain).unwrap());
            assert_eq!(io.data, physical.data);
        }
        // The logical key fits but its escaped coordinate does not.
        let wide = key(0, &"\0".repeat(pages::MAX_KEY_BYTES / 3));
        assert!(wide.len() < pages::MAX_KEY_BYTES);
        assert!(!posting_segments::fits_normal_key(&wide));
        let wide_insert = on_bank(&mut io, &mut m, "current", 8, &set, Mode::Enabled,
            &bank, vec![exact(&wide, None, Some(b"true"))]).unwrap();
        assert_eq!(wide_insert.identity_skipped_keys, 0);
        let wide_read = on_bank(&mut io, &mut m, "current", 9, &set, Mode::Enabled,
            &bank, vec![exact(&wide, Some(b"true"), None)]).unwrap();
        assert_eq!(wide_read.identity_restored_runs, 0);
        assert_eq!(wide_read.probes.wide_fallback_keys, 1);
        assert_eq!(wide_read.identity_overlay_hits, 1);
    }

    #[test]
    fn writer_reports_actual_filter_rejections_and_scalar_fallbacks() {
        // Only one visible run. The same two edits exercise both selection
        // paths. A wide coordinate forces all probes through scalar lookup.
        for wide in [false, true] {
            let mut io = TestPages::default();
            let mut m = with_root(&mut io, "current", &[]);
            let mut rows = vec![exact(b"a", None, Some(b"true"))];
            if wide {
                rows.push(exact(&vec![b'z'; pages::MAX_KEY_BYTES], None, Some(b"true")));
            }
            change(&mut io, &mut m, "current", 6, rows).unwrap();
            let counts = with_census(
                &mut io,
                &mut m,
                "current",
                7,
                vec![
                    exact(b"a", Some(b"true"), None),
                    exact(b"b", None, Some(b"true")),
                ],
                None,
            )
            .unwrap();
            assert_eq!(counts.probes.bloom_probes, 2);
            assert_eq!(counts.probes.bloom_rejections, 1);
            assert_eq!(counts.probes.normal_windows, if wide { 0 } else { 1 });
            assert_eq!(counts.probes.scalar_keys, if wide { 2 } else { 0 });
            assert_eq!(counts.probes.wide_fallback_keys, if wide { 2 } else { 0 });
            assert_eq!(counts.physical, 1);
        }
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
        assert!(stats.probes.normal_windows >= stats.excluded_windows);
        assert!(stats.probes.bloom_probes >= stats.probes.normal_windows);
        assert_eq!(stats.probes.bloom_rejections, 0); // Same suffix, different owners.
        assert_eq!(stats.probes.scalar_keys, 0);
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
                identity_unproved_keys: 2,
                identity_base_hits: 1,
                ..FrozenLookups::default()
            },
        );
        assert_eq!(
            with_census(&mut io, &mut m, "current", 6, edits(), Some(&owners)).unwrap(),
            FrozenLookups {
                proved_absent: 1,
                physical: 1,
                identity_unproved_keys: 2,
                identity_base_hits: 1,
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
        assert_eq!(counts.probes.bloom_probes, 2);
        assert_eq!(counts.probes.bloom_rejections, 0);
        assert_eq!(counts.probes.normal_windows, 2);
        assert_eq!(
            FrozenLookups { probes: ProbeWork::default(), ..counts },
            FrozenLookups {
                identity_unproved_keys: 2,
                identity_overlay_hits: 2,
                ..FrozenLookups::default()
            }
        );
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
                identity_unproved_keys: 3,
                identity_base_hits: 2,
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
