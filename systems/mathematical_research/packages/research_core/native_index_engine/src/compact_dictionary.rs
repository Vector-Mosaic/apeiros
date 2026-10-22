//! Manifest-authenticated compact-ID bindings. Forward and reverse roots must
//! agree; full digests and canonical identities remain in their existing maps.
//! IDs are append-only, format-scoped, never reused and never ordering keys.
use crate::{
    pages,
    temporal_codec::{OwnerId, ValueId},
};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, VecDeque};
use std::sync::Arc;
type Result<T> = std::result::Result<T, String>;
type Hash = [u8; 32];
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct IdDictionary {
    pub by_digest: Option<pages::Root>,
    pub by_id: Option<pages::Root>,
    pub next_id: u64,
}

/// Bounded guards exercised by the existing native temporal guard route.
pub(crate) fn guard<I: pages::PageIo + ?Sized>(io: &mut I) -> Result<u64> {
    use serde_json::json;
    use sha2::Digest;
    let mut compact = CompactState::default();
    let a = b"owner-a".as_slice();
    let z = b"owner-z".as_slice();
    let ah = crate::temporal::owner_key_digest(a);
    let zh = crate::temporal::owner_key_digest(z);
    compact.owners.admit(io, &[(a, ah), (z, zh)])?;
    if compact.owners.lookup(io, &ah)? != 1 || compact.owners.lookup(io, &zh)? != 2 {
        return Err("compact guard canonical allocation differs".into());
    }
    let middle = b"owner-m".as_slice();
    let mh = crate::temporal::owner_key_digest(middle);
    compact.owners.admit(io, &[(middle, mh)])?;
    if compact.owners.lookup(io, &mh)? != 3 || compact.owners.lookup(io, &zh)? != 2 {
        return Err("compact guard reused/reordered stable IDs".into());
    }
    let mut identity_edits = [(a, ah), (middle, mh), (z, zh)]
        .into_iter()
        .map(|(raw, digest)| pages::Change {
            key: digest.to_vec(),
            expected: None,
            new: Some(raw.to_vec()),
        })
        .collect::<Vec<_>>();
    identity_edits.sort_unstable_by(|a, b| a.key.cmp(&b.key));
    let owners = pages::edit(io, None, &identity_edits)?;
    if compact.owner_bytes(io, owners.as_ref(), OwnerId(2))? != z {
        return Err("compact guard owner identity expansion differs".into());
    }
    if compact.owner_bytes(io, owners.as_ref(), OwnerId(0)).is_ok()
        || compact
            .owner_bytes(io, owners.as_ref(), OwnerId(99))
            .is_ok()
        || compact.owner_bytes(io, None, OwnerId(1)).is_ok()
    {
        return Err("compact guard accepted unauthenticated/missing owner".into());
    }
    let head = crate::model::encode_key(&[
        json!("head"),
        json!("project"),
        json!("kind"),
        json!(""),
        json!(""),
    ])?;
    let lexical = crate::model::encode_key(&[
        json!("lexical"),
        json!("project"),
        json!("kind"),
        json!(""),
        json!(""),
        json!("content"),
        json!("x"),
    ])?;
    let mut term_edits = vec![
        pages::Change {
            key: head.clone(),
            expected: None,
            new: Some(1u64.to_be_bytes().to_vec()),
        },
        pages::Change {
            key: lexical.clone(),
            expected: None,
            new: Some(2u64.to_be_bytes().to_vec()),
        },
    ];
    term_edits.sort_unstable_by(|a, b| a.key.cmp(&b.key));
    let terms = pages::edit(io, None, &term_edits)?;
    compact.terms_by_id = pages::edit(
        io,
        None,
        &[
            pages::Change {
                key: 1u64.to_be_bytes().to_vec(),
                expected: None,
                new: Some(head),
            },
            pages::Change {
                key: 2u64.to_be_bytes().to_vec(),
                expected: None,
                new: Some(lexical),
            },
        ],
    )?;
    let target = crate::model::encode_key(&[
        json!("project"),
        json!("kind"),
        json!(""),
        json!(""),
        json!("owner-a"),
        json!(1),
    ])?;
    let target_hash: [u8; 32] = sha2::Sha256::digest(&target).into();
    compact.targets.admit(io, &[(&target, target_hash)])?;
    let targets = pages::edit(
        io,
        None,
        &[pages::Change {
            key: target_hash.to_vec(),
            expected: None,
            new: Some(target),
        }],
    )?;
    let id = compact.value_id(io, terms.as_ref(), 1, &target_hash)?;
    if id != ValueId(2)
        || compact.value_hash(io, terms.as_ref(), targets.as_ref(), 1, id)? != target_hash
        || compact.value_id(io, terms.as_ref(), 2, &[1; 32])? != ValueId::PRESENCE
        || compact.value_hash(io, terms.as_ref(), targets.as_ref(), 2, ValueId::PRESENCE)?
            != [1; 32]
    {
        return Err("compact guard typed value roundtrip differs".into());
    }
    if compact
        .value_hash(io, terms.as_ref(), targets.as_ref(), 1, ValueId::PRESENCE)
        .is_ok()
        || compact
            .value_hash(io, terms.as_ref(), targets.as_ref(), 2, id)
            .is_ok()
        || compact
            .value_hash(io, terms.as_ref(), targets.as_ref(), 1, ValueId(99))
            .is_ok()
        || compact
            .value_hash(io, None, targets.as_ref(), 1, id)
            .is_ok()
        || compact.value_hash(io, terms.as_ref(), None, 1, id).is_ok()
        || compact.validate_term(io, terms.as_ref(), 99).is_ok()
    {
        return Err("compact guard accepted wrong-kind/unknown/unbound value".into());
    }
    let reopened: CompactState =
        serde_json::from_slice(&serde_json::to_vec(&compact).map_err(|e| e.to_string())?)
            .map_err(|e| e.to_string())?;
    reopened.check()?;
    if reopened.value_hash(io, terms.as_ref(), targets.as_ref(), 1, id)? != target_hash {
        return Err("compact guard reopen binding differs".into());
    }
    let mut cache = ReadCache::default();
    cache.value_hash(&compact, io, terms.as_ref(), targets.as_ref(), 1, id)?;
    if cache
        .value_hash(&compact, io, None, targets.as_ref(), 1, id)
        .is_ok()
    {
        return Err("compact guard cached value escaped its term root".into());
    }
    cache.value_hash(&compact, io, terms.as_ref(), targets.as_ref(), 1, id)?;
    if cache
        .value_hash(&compact, io, terms.as_ref(), None, 1, id)
        .is_ok()
    {
        return Err("compact guard cached value escaped its target root".into());
    }
    let mut exhausted = IdDictionary::new(u64::MAX);
    if exhausted.admit(io, &[(a, ah)]).is_ok()
        || exhausted.by_id.is_some()
        || exhausted.by_digest.is_some()
    {
        return Err("compact guard failed exhaustion before effects".into());
    }
    // Authenticated-but-inconsistent reverse mapping must not resolve.
    compact.owners.by_id = pages::edit(
        io,
        compact.owners.by_id.as_ref(),
        &[pages::Change {
            key: 1u64.to_be_bytes().to_vec(),
            expected: Some(ah.to_vec()),
            new: Some(zh.to_vec()),
        }],
    )?;
    if compact.owner_bytes(io, owners.as_ref(), OwnerId(1)).is_ok() {
        return Err("compact guard accepted reverse alias".into());
    }
    Ok(19)
}
impl IdDictionary {
    pub fn new(first: u64) -> Self {
        Self {
            by_digest: None,
            by_id: None,
            next_id: first,
        }
    }
    pub fn check(&self, first: u64) -> Result<()> {
        if self.next_id < first {
            return Err("compact dictionary allocator is invalid".into());
        }
        for root in [&self.by_digest, &self.by_id].into_iter().flatten() {
            pages::validate_root(root)?;
        }
        Ok(())
    }
    pub fn lookup<I: pages::PageIo + ?Sized>(&self, io: &mut I, digest: &Hash) -> Result<u64> {
        let raw = pages::get(io, self.by_digest.as_ref(), digest)?
            .ok_or("compact dictionary digest is absent")?;
        let id = u64::from_be_bytes(
            raw.as_slice()
                .try_into()
                .map_err(|_| "compact dictionary ID shape differs")?,
        );
        if id == 0 || id >= self.next_id {
            return Err("compact dictionary ID is outside allocator".into());
        }
        let reverse = pages::get(io, self.by_id.as_ref(), &id.to_be_bytes())?
            .ok_or("compact dictionary reverse binding absent")?;
        if reverse != digest {
            return Err("compact dictionary reverse binding differs".into());
        }
        Ok(id)
    }
    pub fn resolve<I: pages::PageIo + ?Sized>(&self, io: &mut I, id: u64) -> Result<Hash> {
        if id == 0 || id >= self.next_id {
            return Err("compact dictionary ID is outside allocator".into());
        }
        let raw = pages::get(io, self.by_id.as_ref(), &id.to_be_bytes())?
            .ok_or("compact dictionary ID is absent")?;
        let digest: Hash = raw
            .as_slice()
            .try_into()
            .map_err(|_| "compact dictionary digest shape differs")?;
        let forward = pages::get(io, self.by_digest.as_ref(), &digest)?
            .ok_or("compact dictionary forward binding absent")?;
        if forward != id.to_be_bytes() {
            return Err("compact dictionary forward binding differs".into());
        }
        Ok(digest)
    }
    /// Caller provides distinct canonical-byte ordered identities. Digests are
    /// integrity keys, not sort order. This is bounded by the caller's batch.
    pub fn admit<I: pages::PageIo + ?Sized>(
        &mut self,
        io: &mut I,
        rows: &[(&[u8], Hash)],
    ) -> Result<()> {
        if rows.windows(2).any(|p| p[0].0 >= p[1].0) {
            return Err("compact admission is not canonical ordered".into());
        }
        let mut absent = Vec::new();
        for (_, digest) in rows {
            if pages::get(io, self.by_digest.as_ref(), digest)?.is_some() {
                self.lookup(io, digest)?;
            } else {
                absent.push(*digest);
            }
        }
        let next = self
            .next_id
            .checked_add(absent.len() as u64)
            .ok_or("compact dictionary ID space exhausted")?;
        // Check exhaustion before publishing any binding.
        let mut forward = Vec::with_capacity(absent.len());
        let mut reverse = Vec::with_capacity(absent.len());
        for (offset, digest) in absent.into_iter().enumerate() {
            let id = self.next_id + offset as u64;
            forward.push(pages::Change {
                key: digest.to_vec(),
                expected: None,
                new: Some(id.to_be_bytes().to_vec()),
            });
            reverse.push(pages::Change {
                key: id.to_be_bytes().to_vec(),
                expected: None,
                new: Some(digest.to_vec()),
            });
        }
        forward.sort_unstable_by(|a, b| a.key.cmp(&b.key));
        if forward.windows(2).any(|p| p[0].key == p[1].key) {
            return Err("compact admission digest collision".into());
        }
        if !forward.is_empty() {
            self.by_digest = pages::edit(io, self.by_digest.as_ref(), &forward)?;
            self.by_id = pages::edit(io, self.by_id.as_ref(), &reverse)?;
        }
        self.next_id = next;
        Ok(())
    }
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct CompactState {
    pub profile: String,
    pub owners: IdDictionary,
    pub targets: IdDictionary,
    /// Reverse term identity, authenticated alongside the canonical forward map.
    pub terms_by_id: Option<pages::Root>,
}
impl Default for CompactState {
    fn default() -> Self {
        Self {
            profile: crate::temporal_codec::PROFILE.into(),
            owners: IdDictionary::new(1),
            targets: IdDictionary::new(2),
            terms_by_id: None,
        }
    }
}
impl CompactState {
    pub fn check(&self) -> Result<()> {
        if self.profile != crate::temporal_codec::PROFILE {
            return Err("compact temporal profile differs".into());
        }
        self.owners.check(1)?;
        self.targets.check(2)?;
        if let Some(root) = &self.terms_by_id {
            pages::validate_root(root)?;
        }
        Ok(())
    }
    pub fn owner_id<I: pages::PageIo + ?Sized>(
        &self,
        io: &mut I,
        digest: &Hash,
    ) -> Result<OwnerId> {
        Ok(OwnerId(self.owners.lookup(io, digest)?))
    }
    pub fn owner_bytes<I: pages::PageIo + ?Sized>(
        &self,
        io: &mut I,
        owner_keys: Option<&pages::Root>,
        id: OwnerId,
    ) -> Result<Vec<u8>> {
        let digest = self.owners.resolve(io, id.0)?;
        authenticated_owner_bytes(io, owner_keys, &digest)
    }
    pub fn validate_term<I: pages::PageIo + ?Sized>(
        &self,
        io: &mut I,
        terms: Option<&pages::Root>,
        term: u64,
    ) -> Result<()> {
        self.lexical(io, terms, term).map(|_| ())
    }
    pub(crate) fn lexical<I: pages::PageIo + ?Sized>(
        &self,
        io: &mut I,
        terms: Option<&pages::Root>,
        term: u64,
    ) -> Result<bool> {
        if term == 0 {
            return Err("compact term zero is invalid".into());
        }
        let raw = pages::get(io, self.terms_by_id.as_ref(), &term.to_be_bytes())?
            .ok_or("compact term identity absent")?;
        let forward = pages::get(io, terms, &raw)?.ok_or("compact term forward binding absent")?;
        if forward != term.to_be_bytes() {
            return Err("compact term binding differs".into());
        }
        let key = crate::model::decode_key(&raw)?;
        match key.first().and_then(serde_json::Value::as_str) {
            Some("lexical") => Ok(true),
            Some("head") => Ok(false),
            _ => Err("compact term kind is invalid".into()),
        }
    }
    pub fn value_id<I: pages::PageIo + ?Sized>(
        &self,
        io: &mut I,
        terms: Option<&pages::Root>,
        term: u64,
        digest: &Hash,
    ) -> Result<ValueId> {
        if self.lexical(io, terms, term)? {
            if digest != &[1; 32] {
                return Err("lexical temporal value is not presence".into());
            }
            Ok(ValueId::PRESENCE)
        } else {
            let id = self.targets.lookup(io, digest)?;
            if id < 2 {
                return Err("target dictionary uses reserved value ID".into());
            }
            Ok(ValueId(id))
        }
    }
    pub fn value_hash<I: pages::PageIo + ?Sized>(
        &self,
        io: &mut I,
        terms: Option<&pages::Root>,
        targets: Option<&pages::Root>,
        term: u64,
        id: ValueId,
    ) -> Result<Hash> {
        if self.lexical(io, terms, term)? {
            if id != ValueId::PRESENCE {
                return Err("lexical temporal value has wrong kind".into());
            }
            Ok([1; 32])
        } else {
            if id.0 < 2 {
                return Err("head temporal value has wrong kind".into());
            }
            self.target_hash(io, targets, id)
        }
    }
    fn target_hash<I: pages::PageIo + ?Sized>(
        &self,
        io: &mut I,
        targets: Option<&pages::Root>,
        id: ValueId,
    ) -> Result<Hash> {
        if id.0 < 2 {
            return Err("head temporal value has wrong kind".into());
        }
        let digest = self.targets.resolve(io, id.0)?;
        let raw = pages::get(io, targets, &digest)?.ok_or("compact target identity absent")?;
        use sha2::Digest;
        if <[u8; 32]>::from(sha2::Sha256::digest(&raw)) != digest {
            return Err("compact target identity digest differs".into());
        }
        Ok(digest)
    }
}

fn authenticated_owner_bytes<I: pages::PageIo + ?Sized>(
    io: &mut I,
    owner_keys: Option<&pages::Root>,
    digest: &Hash,
) -> Result<Vec<u8>> {
    let raw = pages::get(io, owner_keys, digest)?.ok_or("compact owner identity absent")?;
    if raw.len() > crate::temporal_codec::MAX_OWNER_BYTES {
        return Err("compact canonical owner exceeds the existing temporal envelope".into());
    }
    if crate::temporal::owner_key_digest(&raw) != *digest {
        return Err("compact owner identity digest differs".into());
    }
    Ok(raw)
}

const OWNER_CACHE_BYTES: usize = 2 * 1024 * 1024;
const WRITE_OWNER_CACHE_BYTES: usize = 32 * 1024 * 1024;
// Charged payload/entry bytes, not a process RSS claim. Bound the two maps and
// FIFO by the same byte allowance: a separate 1,024-entry limit made small-owner
// working sets churn while most of the admitted byte budget remained unused.
const OWNER_CACHE_ENTRY_BYTES: usize = 128;
const OWNER_CACHE_ITEMS: usize = OWNER_CACHE_BYTES / OWNER_CACHE_ENTRY_BYTES;

#[derive(PartialEq, Eq)]
struct OwnerBinding {
    profile: String,
    next_id: u64,
    forward: Option<pages::Root>,
    reverse: Option<pages::Root>,
    full: Option<pages::Root>,
}

/// A bounded, single-view cache. Construct afresh when any authenticated root
/// changes; this never supplies authority across saves, resumes or manifests.
#[derive(Default)]
pub(crate) struct ReadCache {
    terms: std::collections::BTreeMap<u64, bool>,
    values: std::collections::BTreeMap<(u64, ValueId), Hash>,
    term_binding: Option<(String, Option<pages::Root>, Option<pages::Root>)>,
    target_binding: Option<(
        u64,
        Option<pages::Root>,
        Option<pages::Root>,
        Option<pages::Root>,
    )>,
    owner_binding: Option<OwnerBinding>,
    owners: BTreeMap<OwnerId, (Hash, Arc<[u8]>)>,
    owner_ids: BTreeMap<Hash, OwnerId>,
    owner_order: VecDeque<OwnerId>,
    owner_bytes: usize,
    writer_owners: bool,
    owner_peak_bytes: usize,
    owner_peak_entries: usize,
    #[cfg(test)]
    owner_limits_override: Option<(usize, usize)>,
    // Hits, misses, evictions and invalidations since the adapter last sampled.
    owner_metrics: [u64; 4],
}
impl ReadCache {
    /// The save adapter alone selects this allowance. Read/audit construction
    /// retains its existing policy; no proof survives this borrowed callback.
    pub(crate) fn for_writer() -> Self {
        Self { writer_owners: true, ..Self::default() }
    }
    pub(crate) fn shares_writer_owners(&self) -> bool { self.writer_owners }
    fn owner_limits(&self) -> (usize, usize) {
        #[cfg(test)]
        if let Some(limits) = self.owner_limits_override { return limits; }
        if self.writer_owners {
            (WRITE_OWNER_CACHE_BYTES, WRITE_OWNER_CACHE_BYTES / OWNER_CACHE_ENTRY_BYTES)
        } else { (OWNER_CACHE_BYTES, OWNER_CACHE_ITEMS) }
    }
    pub(crate) fn owner_residency_metrics(&self) -> [(&'static str, u64); 4] {
        let (bytes, entries) = self.owner_limits();
        [("temporal_writer_owner_cache_peak_bytes", self.owner_peak_bytes as u64),
         ("temporal_writer_owner_cache_peak_entries", self.owner_peak_entries as u64),
         ("temporal_writer_owner_cache_byte_limit", bytes as u64),
         ("temporal_writer_owner_cache_entry_limit", entries as u64)]
    }
    pub(crate) fn take_owner_metrics(&mut self) -> [u64; 4] {
        std::mem::take(&mut self.owner_metrics)
    }
    fn invalidate_owners(&mut self) {
        if self.owner_binding.is_some() {
            self.owner_metrics[3] += 1;
        }
        self.owner_binding = None;
        self.owners.clear();
        self.owner_ids.clear();
        self.owner_order.clear();
        self.owner_bytes = 0;
    }
    fn owner_result<T>(&mut self, result: Result<T>) -> Result<T> {
        if result.is_err() {
            self.invalidate_owners();
        }
        result
    }
    fn bind_owners(&mut self, state: &CompactState, owners: Option<&pages::Root>) -> Result<()> {
        if state.profile != crate::temporal_codec::PROFILE || state.owners.next_id < 1 {
            return Err("compact owner profile or allocator differs".into());
        }
        let same = self.owner_binding.as_ref().is_some_and(|binding| {
            binding.profile == state.profile
                && binding.next_id == state.owners.next_id
                && binding.forward == state.owners.by_digest
                && binding.reverse == state.owners.by_id
                && binding.full.as_ref() == owners
        });
        if !same {
            self.invalidate_owners();
            self.owner_binding = Some(OwnerBinding {
                profile: state.profile.clone(),
                next_id: state.owners.next_id,
                forward: state.owners.by_digest.clone(),
                reverse: state.owners.by_id.clone(),
                full: owners.cloned(),
            });
        }
        Ok(())
    }
    fn remember_owner(&mut self, id: OwnerId, digest: Hash, raw: Arc<[u8]>) -> Result<()> {
        if self.owners.contains_key(&id) || self.owner_ids.contains_key(&digest) {
            return Err("compact owner cache has a conflicting binding".into());
        }
        let charge = raw.len() + OWNER_CACHE_ENTRY_BYTES;
        let (max_bytes, max_entries) = self.owner_limits();
        if charge > max_bytes || max_entries == 0 {
            return Ok(());
        }
        while self.owner_bytes + charge > max_bytes || self.owners.len() >= max_entries {
            let old = self.owner_order.pop_front().ok_or("compact owner cache accounting differs")?;
            let (hash, bytes) = self.owners.remove(&old).ok_or("compact owner cache entry absent")?;
            if self.owner_ids.remove(&hash) != Some(old) {
                return Err("compact owner cache reverse binding differs".into());
            }
            self.owner_bytes -= bytes.len() + OWNER_CACHE_ENTRY_BYTES;
            self.owner_metrics[2] += 1;
        }
        self.owner_bytes += charge;
        self.owner_order.push_back(id);
        self.owner_ids.insert(digest, id);
        self.owners.insert(id, (digest, raw));
        self.owner_peak_bytes = self.owner_peak_bytes.max(self.owner_bytes);
        self.owner_peak_entries = self.owner_peak_entries.max(self.owners.len());
        Ok(())
    }
    pub(crate) fn owner_id<I: pages::PageIo + ?Sized>(
        &mut self,
        state: &CompactState,
        io: &mut I,
        owners: Option<&pages::Root>,
        digest: &Hash,
    ) -> Result<OwnerId> {
        let result = (|| {
            self.bind_owners(state, owners)?;
            if let Some(id) = self.owner_ids.get(digest) {
                self.owner_metrics[0] += 1;
                return Ok(*id);
            }
            self.owner_metrics[1] += 1;
            // First touch proves both dictionary directions and full custody.
            let id = state.owner_id(io, digest)?;
            let raw = authenticated_owner_bytes(io, owners, digest)?;
            self.remember_owner(id, *digest, raw.into())?;
            Ok(id)
        })();
        self.owner_result(result)
    }
    pub(crate) fn owner_bytes<I: pages::PageIo + ?Sized>(
        &mut self,
        state: &CompactState,
        io: &mut I,
        owners: Option<&pages::Root>,
        id: OwnerId,
    ) -> Result<Vec<u8>> {
        self.owner_bytes_shared(state, io, owners, id).map(|raw| raw.to_vec())
    }
    /// Immutable canonical bytes carry no authority by themselves. Every borrow
    /// rebinds all custody roots/allocator/profile before sharing a resident
    /// allocation. A miss still proves both dictionary directions and the body.
    pub(crate) fn owner_bytes_shared<I: pages::PageIo + ?Sized>(
        &mut self,
        state: &CompactState,
        io: &mut I,
        owners: Option<&pages::Root>,
        id: OwnerId,
    ) -> Result<Arc<[u8]>> {
        let result = (|| {
            self.bind_owners(state, owners)?;
            if let Some((_, raw)) = self.owners.get(&id) {
                self.owner_metrics[0] += 1;
                return Ok(raw.clone());
            }
            self.owner_metrics[1] += 1;
            let digest = state.owners.resolve(io, id.0)?;
            let raw: Arc<[u8]> = authenticated_owner_bytes(io, owners, &digest)?.into();
            self.remember_owner(id, digest, raw.clone())?;
            Ok(raw)
        })();
        self.owner_result(result)
    }
    pub(crate) fn retain_owner_key<I: pages::PageIo + ?Sized>(
        &mut self,
        state: &CompactState,
        io: &mut I,
        owners: &mut Option<pages::Root>,
        digest: Hash,
        raw: &[u8],
    ) -> Result<()> {
        let result = (|| {
            self.bind_owners(state, owners.as_ref())?;
            if raw.len() > crate::temporal_codec::MAX_OWNER_BYTES
                || crate::temporal::owner_key_digest(raw) != digest
            {
                return Err("temporal owner key admission digest or envelope differs".into());
            }
            if let Some(id) = self.owner_ids.get(&digest) {
                let (_, prior) = self.owners.get(id).ok_or("compact owner cache entry absent")?;
                // Never let a cached digest replace comparison of caller bytes.
                if prior.as_ref() != raw {
                    return Err("temporal owner key digest collision".into());
                }
                self.owner_metrics[0] += 1;
                return Ok(());
            }
            self.owner_metrics[1] += 1;
            let id = state.owner_id(io, &digest)?;
            match pages::get(io, owners.as_ref(), &digest)? {
                Some(prior) if prior != raw => return Err("temporal owner key digest collision".into()),
                Some(_) => (),
                None => {
                    *owners = pages::edit(io, owners.as_ref(), &[pages::Change {
                        key: digest.to_vec(),
                        expected: None,
                        new: Some(raw.to_vec()),
                    }])?;
                    self.bind_owners(state, owners.as_ref())?;
                }
            }
            self.remember_owner(id, digest, Arc::from(raw))
        })();
        self.owner_result(result)
    }
    fn bind_terms(&mut self, state: &CompactState, terms: Option<&pages::Root>) -> Result<()> {
        if state.profile != crate::temporal_codec::PROFILE {
            return Err("compact temporal profile differs".into());
        }
        let same = self
            .term_binding
            .as_ref()
            .is_some_and(|(profile, reverse, forward)| {
                profile == &state.profile
                    && reverse == &state.terms_by_id
                    && forward.as_ref() == terms
            });
        if !same {
            self.terms.clear();
            self.values.clear();
            self.term_binding = Some((
                state.profile.clone(),
                state.terms_by_id.clone(),
                terms.cloned(),
            ));
        }
        Ok(())
    }
    fn bind_targets(&mut self, state: &CompactState, targets: Option<&pages::Root>) {
        let same = self
            .target_binding
            .as_ref()
            .is_some_and(|(next, forward, reverse, full)| {
                *next == state.targets.next_id
                    && forward == &state.targets.by_digest
                    && reverse == &state.targets.by_id
                    && full.as_ref() == targets
            });
        if !same {
            self.values.clear();
            self.target_binding = Some((
                state.targets.next_id,
                state.targets.by_digest.clone(),
                state.targets.by_id.clone(),
                targets.cloned(),
            ));
        }
    }
    fn lexical<I: pages::PageIo + ?Sized>(
        &mut self,
        state: &CompactState,
        io: &mut I,
        terms: Option<&pages::Root>,
        term: u64,
    ) -> Result<bool> {
        self.bind_terms(state, terms)?;
        if let Some(kind) = self.terms.get(&term) {
            return Ok(*kind);
        }
        let kind = state.lexical(io, terms, term)?;
        if self.terms.len() >= 2048 {
            self.terms.clear();
        }
        self.terms.insert(term, kind);
        Ok(kind)
    }
    pub fn validate_term<I: pages::PageIo + ?Sized>(
        &mut self,
        state: &CompactState,
        io: &mut I,
        terms: Option<&pages::Root>,
        term: u64,
    ) -> Result<()> {
        self.lexical(state, io, terms, term).map(|_| ())
    }
    pub fn value_hash<I: pages::PageIo + ?Sized>(
        &mut self,
        state: &CompactState,
        io: &mut I,
        terms: Option<&pages::Root>,
        targets: Option<&pages::Root>,
        term: u64,
        id: ValueId,
    ) -> Result<Hash> {
        self.bind_terms(state, terms)?;
        self.bind_targets(state, targets);
        if let Some(hash) = self.values.get(&(term, id)) {
            return Ok(*hash);
        }
        let hash = if self.lexical(state, io, terms, term)? {
            if id != ValueId::PRESENCE {
                return Err("lexical temporal value has wrong kind".into());
            }
            [1; 32]
        } else {
            state.target_hash(io, targets, id)?
        };
        if self.values.len() >= 2048 {
            self.values.clear();
        }
        self.values.insert((term, id), hash);
        Ok(hash)
    }
    pub fn value_id<I: pages::PageIo + ?Sized>(
        &mut self,
        state: &CompactState,
        io: &mut I,
        terms: Option<&pages::Root>,
        term: u64,
        hash: &Hash,
    ) -> Result<ValueId> {
        if self.lexical(state, io, terms, term)? {
            if hash != &[1; 32] {
                return Err("lexical temporal value is not presence".into());
            }
            Ok(ValueId::PRESENCE)
        } else {
            let id = state.targets.lookup(io, hash)?;
            if id < 2 {
                return Err("target dictionary uses reserved value ID".into());
            }
            Ok(ValueId(id))
        }
    }
}

#[cfg(test)]
mod owner_cache_tests {
    use super::*;

    #[derive(Clone, Default)]
    struct Memory {
        next: u64,
        pages: BTreeMap<u64, Vec<u8>>,
        reads: u64,
        writes: u64,
    }
    impl pages::PageIo for Memory {
        fn get(&mut self, id: u64) -> Result<Vec<u8>> {
            self.reads += 1;
            self.pages.get(&id).cloned().ok_or_else(|| "missing test page".into())
        }
        fn allocate(&mut self) -> Result<u64> {
            self.next += 1;
            Ok(self.next)
        }
        fn put(&mut self, id: u64, raw: Vec<u8>) -> Result<()> {
            self.writes += 1;
            self.pages.insert(id, raw);
            Ok(())
        }
        fn retire(&mut self, id: u64) -> Result<()> {
            self.pages.remove(&id).ok_or("missing retired test page")?;
            Ok(())
        }
    }
    fn fixture(mut raws: Vec<Vec<u8>>) -> (Memory, CompactState, Option<pages::Root>) {
        raws.sort();
        let mut io = Memory::default();
        let mut state = CompactState::default();
        let rows = raws.iter().map(|raw| {
            (raw.as_slice(), crate::temporal::owner_key_digest(raw))
        }).collect::<Vec<_>>();
        state.owners.admit(&mut io, &rows).unwrap();
        let mut edits = rows.iter().map(|(raw, digest)| pages::Change {
            key: digest.to_vec(), expected: None, new: Some(raw.to_vec()),
        }).collect::<Vec<_>>();
        edits.sort_by(|a, b| a.key.cmp(&b.key));
        let owners = pages::edit(&mut io, None, &edits).unwrap();
        (io, state, owners)
    }
    fn small() -> (Memory, CompactState, Option<pages::Root>) {
        fixture(vec![b"owner-a".to_vec(), b"owner-z".to_vec()])
    }

    #[test]
    fn owner_custody_cache_reuses_complete_binding_only_within_one_view() {
        let (mut io, state, mut owners) = small();
        let digest = crate::temporal::owner_key_digest(b"owner-a");
        let mut cache = ReadCache::default();
        let before = io.reads;
        assert_eq!(cache.owner_id(&state, &mut io, owners.as_ref(), &digest).unwrap(), OwnerId(1));
        assert!(io.reads > before);
        let reads = io.reads;
        let writes = io.writes;
        assert_eq!(cache.owner_bytes(&state, &mut io, owners.as_ref(), OwnerId(1)).unwrap(), b"owner-a");
        cache.retain_owner_key(&state, &mut io, &mut owners, digest, b"owner-a").unwrap();
        assert_eq!((io.reads, io.writes), (reads, writes));
        assert_eq!(cache.take_owner_metrics(), [2, 1, 0, 0]);
        // A callback/reopen constructs another cache even with identical roots.
        let mut next_view = io.clone();
        let mut next_cache = ReadCache::default();
        next_cache.owner_id(&state, &mut next_view, owners.as_ref(), &digest).unwrap();
        assert!(next_view.reads > reads);
    }

    #[test]
    fn owner_custody_cache_rebinds_full_roots_allocator_and_profile() {
        let (mut io, state, owners) = small();
        let digest = crate::temporal::owner_key_digest(b"owner-a");
        let mut cache = ReadCache::default();
        cache.owner_id(&state, &mut io, owners.as_ref(), &digest).unwrap();
        let other = crate::temporal::owner_key_digest(b"owner-m");
        let changed = pages::edit(&mut io, owners.as_ref(), &[pages::Change {
            key: other.to_vec(), expected: None, new: Some(b"owner-m".to_vec()),
        }]).unwrap();
        assert_eq!(owners.as_ref().unwrap().id, changed.as_ref().unwrap().id);
        assert_ne!(owners, changed);
        let reads = io.reads;
        cache.owner_id(&state, &mut io, changed.as_ref(), &digest).unwrap();
        assert!(io.reads > reads);
        let mut advanced = state.clone();
        advanced.owners.next_id += 1;
        let reads = io.reads;
        cache.owner_id(&advanced, &mut io, changed.as_ref(), &digest).unwrap();
        assert!(io.reads > reads);
        assert!(cache.owner_id(&advanced, &mut io, None, &digest).is_err());
        assert!(cache.owners.is_empty());
        for mode in 0..4 {
            cache.owner_id(&state, &mut io, changed.as_ref(), &digest).unwrap();
            let mut bad = state.clone();
            match mode {
                0 => bad.owners.by_digest = None,
                1 => bad.owners.by_id = None,
                2 => bad.owners.next_id = 1,
                _ => bad.profile = "unrecognized-profile".into(),
            }
            assert!(cache.owner_id(&bad, &mut io, changed.as_ref(), &digest).is_err());
            assert!(cache.owner_binding.is_none());
            assert!(cache.owners.is_empty());
        }
    }

    #[test]
    fn owner_custody_cache_rejects_first_touch_corruption_and_invalidates_on_error() {
        let (baseline, original, owners) = small();
        let digest = crate::temporal::owner_key_digest(b"owner-a");
        for mode in 0..3 {
            let mut io = baseline.clone();
            let mut state = original.clone();
            let mut full = owners.clone();
            if mode == 0 {
                state.owners.by_digest = pages::edit(&mut io, state.owners.by_digest.as_ref(), &[pages::Change {
                    key: digest.to_vec(), expected: Some(1u64.to_be_bytes().to_vec()), new: Some(vec![1]),
                }]).unwrap();
            } else if mode == 1 {
                state.owners.by_id = pages::edit(&mut io, state.owners.by_id.as_ref(), &[pages::Change {
                    key: 1u64.to_be_bytes().to_vec(), expected: Some(digest.to_vec()), new: Some(vec![8; 32]),
                }]).unwrap();
            } else {
                full = pages::edit(&mut io, full.as_ref(), &[pages::Change {
                    key: digest.to_vec(), expected: Some(b"owner-a".to_vec()), new: Some(b"wrong".to_vec()),
                }]).unwrap();
            }
            let mut cache = ReadCache::default();
            assert!(cache.owner_id(&state, &mut io, full.as_ref(), &digest).is_err());
            assert!(cache.owner_binding.is_none());
            assert!(cache.owners.is_empty());
        }
        let mut io = baseline.clone();
        let mut cache = ReadCache::default();
        cache.owner_id(&original, &mut io, owners.as_ref(), &digest).unwrap();
        assert!(cache.owner_id(&original, &mut io, owners.as_ref(), &[7; 32]).is_err());
        assert!(cache.owners.is_empty());
        // After an error a previous hit cannot hide a newly malformed body.
        let root = owners.as_ref().unwrap();
        io.pages.get_mut(&root.id).unwrap()[0] ^= 1;
        assert!(cache.owner_bytes(&original, &mut io, owners.as_ref(), OwnerId(1)).is_err());
    }

    #[test]
    fn owner_custody_cache_retains_missing_key_and_checks_cached_raw_conflicts() {
        let (mut io, state, _) = small();
        let mut owners = None;
        let digest = crate::temporal::owner_key_digest(b"owner-a");
        let mut cache = ReadCache::default();
        cache.retain_owner_key(&state, &mut io, &mut owners, digest, b"owner-a").unwrap();
        let reads = io.reads;
        assert_eq!(cache.owner_id(&state, &mut io, owners.as_ref(), &digest).unwrap(), OwnerId(1));
        assert_eq!(cache.owner_bytes(&state, &mut io, owners.as_ref(), OwnerId(1)).unwrap(), b"owner-a");
        assert_eq!(io.reads, reads);
        let before = owners.clone();
        assert!(cache.retain_owner_key(&state, &mut io, &mut owners, digest, b"wrong").is_err());
        assert_eq!(owners, before);
        assert!(cache.owners.is_empty());
        cache.owner_id(&state, &mut io, owners.as_ref(), &digest).unwrap();
        // Fault injection exercises the raw-equality guard independently of the
        // cryptographic digest check: a digest cache hit is never enough.
        cache.owners.get_mut(&OwnerId(1)).unwrap().1 = Arc::from(b"wrong".as_slice());
        assert!(cache.retain_owner_key(&state, &mut io, &mut owners, digest, b"owner-a").is_err());
        assert!(cache.owners.is_empty());
        assert_eq!(owners, before);
    }

    #[test]
    fn owner_custody_cache_retains_small_cyclic_working_set_above_1024() {
        let count = 2048;
        let raws = (0..count).map(|i| format!("owner-{i:05}").into_bytes()).collect();
        let (mut io, state, owners) = fixture(raws);
        let mut cache = ReadCache::default();
        for id in 1..=count {
            cache.owner_bytes(&state, &mut io, owners.as_ref(), OwnerId(id)).unwrap();
        }
        let reads = io.reads;
        for _ in 0..2 {
            for id in 1..=count {
                let raw = cache.owner_bytes(&state, &mut io, owners.as_ref(), OwnerId(id)).unwrap();
                let digest = crate::temporal::owner_key_digest(&raw);
                assert_eq!(cache.owner_id(&state, &mut io, owners.as_ref(), &digest).unwrap(), OwnerId(id));
            }
        }
        assert_eq!(io.reads, reads);
        assert_eq!(cache.owners.len(), count as usize);
        assert!(cache.owner_bytes <= OWNER_CACHE_BYTES);
        assert_eq!(cache.owner_metrics[2], 0);
    }

    #[test]
    fn owner_custody_cache_has_byte_and_item_caps_and_reauthenticates_evictions() {
        let count = 40;
        let raws = (0..count).map(|i| {
            let mut raw = format!("owner-{i:05}").into_bytes();
            raw.resize(crate::temporal_codec::MAX_OWNER_BYTES, b'x');
            raw
        }).collect::<Vec<_>>();
        let (mut io, state, owners) = fixture(raws);
        let mut cache = ReadCache::default();
        for i in 1..=count {
            cache.owner_bytes(&state, &mut io, owners.as_ref(), OwnerId(i as u64)).unwrap();
            assert!(cache.owner_bytes <= OWNER_CACHE_BYTES);
            assert!(cache.owners.len() <= OWNER_CACHE_ITEMS);
            assert_eq!(cache.owners.len(), cache.owner_ids.len());
        }
        assert!(!cache.owners.contains_key(&OwnerId(1)));
        assert!(cache.owner_metrics[2] > 0);
        let reads = io.reads;
        cache.owner_bytes(&state, &mut io, owners.as_ref(), OwnerId(1)).unwrap();
        assert!(io.reads > reads);

        // Isolate the fixed per-entry charge without constructing another large
        // dictionary fixture. Authentication and eviction re-read are above.
        let mut tiny = ReadCache::default();
        for i in 1..=(OWNER_CACHE_ITEMS + 1) {
            let mut digest = [0; 32];
            digest[..8].copy_from_slice(&(i as u64).to_be_bytes());
            tiny.remember_owner(OwnerId(i as u64), digest, Arc::from([0u8].as_slice())).unwrap();
            assert!(tiny.owner_bytes <= OWNER_CACHE_BYTES);
            assert!(tiny.owners.len() <= OWNER_CACHE_ITEMS);
            assert_eq!(tiny.owners.len(), tiny.owner_ids.len());
            assert_eq!(tiny.owners.len(), tiny.owner_order.len());
        }
        assert!(!tiny.owners.contains_key(&OwnerId(1)));
        assert!(tiny.owner_metrics[2] > 0);
    }

    #[test]
    fn writer_owner_custody_shares_one_allocation_and_keeps_reader_limits() {
        assert_eq!(ReadCache::default().owner_limits(), (OWNER_CACHE_BYTES, OWNER_CACHE_ITEMS));
        let (mut io, state, owners) = small();
        let mut cache = ReadCache::for_writer();
        assert!(cache.shares_writer_owners());
        assert_eq!(cache.owner_limits(), (32 * 1024 * 1024, 262_144));
        let a = cache.owner_bytes_shared(&state, &mut io, owners.as_ref(), OwnerId(1)).unwrap();
        let reads = io.reads;
        let b = cache.owner_bytes_shared(&state, &mut io, owners.as_ref(), OwnerId(1)).unwrap();
        assert!(Arc::ptr_eq(&a, &b));
        assert!(Arc::ptr_eq(&a, &cache.owners[&OwnerId(1)].1));
        assert_eq!(io.reads, reads);
        assert_eq!(a.as_ref(), b"owner-a");
        assert_eq!(cache.owner_peak_bytes, b"owner-a".len() + OWNER_CACHE_ENTRY_BYTES);
        assert_eq!(cache.owner_peak_entries, 1);
        // A later callback must reauthenticate even if another consumer still
        // holds the old immutable byte allocation.
        let mut next = ReadCache::for_writer();
        let c = next.owner_bytes_shared(&state, &mut io, owners.as_ref(), OwnerId(1)).unwrap();
        assert!(!Arc::ptr_eq(&a, &c));
        assert!(io.reads > reads);
    }

    #[test]
    fn writer_owner_custody_rebinds_shared_hits_and_invalidates_errors() {
        let (mut io, state, owners) = small();
        let mut cache = ReadCache::for_writer();
        let old = cache.owner_bytes_shared(&state, &mut io, owners.as_ref(), OwnerId(1)).unwrap();
        for mode in 0..4 {
            let mut bad = state.clone();
            match mode {
                0 => bad.owners.by_digest = None,
                1 => bad.owners.by_id = None,
                2 => bad.owners.next_id = 1,
                _ => bad.profile = "wrong-profile".into(),
            }
            assert!(cache.owner_bytes_shared(&bad, &mut io, owners.as_ref(), OwnerId(1)).is_err());
            assert!(cache.owners.is_empty());
            assert!(cache.owner_binding.is_none());
            cache.owner_bytes_shared(&state, &mut io, owners.as_ref(), OwnerId(1)).unwrap();
        }
        let digest = crate::temporal::owner_key_digest(b"owner-a");
        let changed = pages::edit(&mut io, owners.as_ref(), &[pages::Change {
            key: digest.to_vec(), expected: Some(b"owner-a".to_vec()), new: Some(b"wrong".to_vec()),
        }]).unwrap();
        assert_eq!(changed.as_ref().unwrap().id, owners.as_ref().unwrap().id);
        assert_ne!(changed, owners);
        assert!(cache.owner_bytes_shared(&state, &mut io, changed.as_ref(), OwnerId(1)).is_err());
        assert!(cache.owners.is_empty());
        // Still-owned immutable bytes are not a usable authority token.
        assert_eq!(old.as_ref(), b"owner-a");
        assert!(cache.owner_bytes_shared(&state, &mut io, None, OwnerId(1)).is_err());
    }

    #[test]
    fn writer_owner_custody_byte_entry_eviction_and_oversized_fallback_reauthenticate() {
        for limits in [(2 * (OWNER_CACHE_ENTRY_BYTES + 7) - 1, 8), (1024, 1), (0, 0)] {
            let (mut io, state, owners) = small();
            let mut cache = ReadCache::for_writer();
            cache.owner_limits_override = Some(limits);
            let old = cache.owner_bytes_shared(&state, &mut io, owners.as_ref(), OwnerId(1)).unwrap();
            cache.owner_bytes_shared(&state, &mut io, owners.as_ref(), OwnerId(2)).unwrap();
            assert!(!cache.owners.contains_key(&OwnerId(1)));
            assert!(cache.owner_bytes <= limits.0);
            assert!(cache.owners.len() <= limits.1);
            assert_eq!(cache.owners.len(), cache.owner_ids.len());
            assert_eq!(cache.owners.len(), cache.owner_order.len());
            let reads = io.reads;
            let current = cache.owner_bytes_shared(&state, &mut io, owners.as_ref(), OwnerId(1)).unwrap();
            assert!(io.reads > reads);
            assert!(!Arc::ptr_eq(&old, &current));
            // Evict again, then corrupt the authenticated full-owner page.
            cache.owner_bytes_shared(&state, &mut io, owners.as_ref(), OwnerId(2)).unwrap();
            io.pages.get_mut(&owners.as_ref().unwrap().id).unwrap()[0] ^= 1;
            assert!(cache.owner_bytes_shared(&state, &mut io, owners.as_ref(), OwnerId(1)).is_err());
            assert!(cache.owners.is_empty());
            assert_eq!(cache.owner_bytes, 0);
        }
    }
}
