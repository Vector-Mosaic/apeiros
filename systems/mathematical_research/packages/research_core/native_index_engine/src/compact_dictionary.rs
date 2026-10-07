//! Manifest-authenticated compact-ID bindings. Forward and reverse roots must
//! agree; full digests and canonical identities remain in their existing maps.
//! IDs are append-only, format-scoped, never reused and never ordering keys.
use crate::{
    pages,
    temporal_codec::{OwnerId, ValueId},
};
use serde::{Deserialize, Serialize};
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
        let raw = pages::get(io, owner_keys, &digest)?.ok_or("compact owner identity absent")?;
        if raw.len() > crate::temporal_codec::MAX_OWNER_BYTES {
            return Err("compact canonical owner exceeds the existing temporal envelope".into());
        }
        if crate::temporal::owner_key_digest(&raw) != digest {
            return Err("compact owner identity digest differs".into());
        }
        Ok(raw)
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
}
impl ReadCache {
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
