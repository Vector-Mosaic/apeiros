//! One pinned asset for immutable posting maps and, optionally, exact
//! physical subtrees still present after ordinary posting merges. Every
//! absence is specific to its domain. No proof of a positive is cached.
use super::engine_posting_segments::PostingIdentity;
use super::{Manifest, View};
use crate::{model, pages};
use serde::Deserialize;
use sha2::{Digest, Sha256};
use std::fs::{self, File};
use std::io::Read;
use std::os::unix::fs::MetadataExt;
use std::path::{Component, Path, PathBuf};
use std::sync::{Arc, OnceLock};

const SCHEMA: &str = "rhx.frozen-ordinary-owner-set.v1";
const EXTENDED: &str = "rhx.frozen-ordinary-owner-set.v2";
const COMPLETE: &str = "rhx.frozen-ordinary-owner-set.v3";
// Both inventories include subtrees above this boundary. Only V3
// additionally certifies every shorter top-level normal tree.
pub(super) const ANCHOR_HEIGHT: u8 = 8;
const MAX_FILE_BYTES: u64 = 64 << 20;
const FILE_ENV: &str = "RHX_FROZEN_ORDINARY_OWNER_SET_PATH";
const DIGEST_ENV: &str = "RHX_FROZEN_ORDINARY_OWNER_SET_SHA256";

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
struct Roles<T> {
    current: T,
    events: T,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Census {
    schema: String,
    projection_profile_digest: String,
    base_cut: u64,
    roots: Roles<Option<pages::Root>>,
    row_counts: Roles<u64>,
    owner_sha256: Vec<Hex>,
    #[serde(default, deserialize_with = "normal_extension")]
    normal: Option<Snapshot>,
}

fn normal_extension<'de, D: serde::Deserializer<'de>>(d: D) -> Result<Option<Snapshot>, D::Error> {
    Snapshot::deserialize(d).map(Some)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Snapshot {
    snapshot_cut: u64,
    current: Group,
    events: Group,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Group {
    root_sha256: String,
    total_rows: u64,
    anchors: Vec<(u64, Hex)>,
    owner_sha256: Vec<Hex>,
}

pub(super) struct NormalSet {
    role: &'static str,
    pub(super) complete_pin: Option<[u8; 32]>,
    anchors: Vec<(u64, [u8; 32])>,
    identities: Vec<[u8; 32]>,
}

pub(super) struct FrozenOwnerSet {
    digests: Vec<[u8; 32]>,
    normal: Option<Roles<NormalSet>>,
}

pub(super) fn owner_digest(owner: &str) -> [u8; 32] {
    let mut hash = Sha256::new();
    hash.update(b"rhx.frozen-ordinary-owner.v1\0");
    hash.update(owner.as_bytes());
    hash.finalize().into()
}

fn typed_parts(key: &[u8], role: &str) -> Option<Vec<serde_json::Value>> {
    let parts = model::decode_key(key).ok()?;
    match role {
        "current" if parts.len() == 7 => (),
        "events" if parts.len() == 8 && parts[7].is_number() => (),
        _ => return None,
    }
    if !parts[..7].iter().all(|part| part.is_string()) || model::encode_key(&parts).ok()? != key {
        return None;
    }
    Some(parts)
}

pub(super) fn key_owner(key: &[u8], role: &str) -> Option<String> {
    match typed_parts(key, role)?.swap_remove(6) {
        serde_json::Value::String(owner) => Some(owner),
        _ => None,
    }
}

// Group together all fields and grams for one exact owner identity.
// Keep the final, arbitrary-precision revision component of an Event.
// Coarser matches and hash collisions only force more physical lookups.
pub(super) fn identity_digest(key: &[u8], role: &str) -> Option<[u8; 32]> {
    digest_parts(typed_parts(key, role)?, role)
}

fn digest_parts(mut parts: Vec<serde_json::Value>, role: &str) -> Option<[u8; 32]> {
    parts.drain(4..6);
    let mut h = Sha256::new();
    h.update(b"rhx.normal-ordinary-identity.v1\0");
    h.update(role.as_bytes());
    h.update([0]);
    h.update(model::encode_key(&parts).ok()?);
    Some(h.finalize().into())
}

// Compare the entire authenticated summary, never just a page number,
// key fence, cut or digest of the page body taken on its own.
pub(super) fn anchor_digest(root: &pages::Root, role: &str) -> [u8; 32] {
    let mut h = Sha256::new();
    h.update(b"rhx.normal-ordinary-subtree.v1\0");
    h.update(role.as_bytes());
    h.update([0, root.height]);
    h.update(root.id.to_be_bytes());
    h.update(root.count.to_be_bytes());
    h.update(root.digest);
    for bound in [&root.first, &root.last] {
        h.update((bound.len() as u64).to_be_bytes());
        h.update(bound);
    }
    h.finalize().into()
}

impl NormalSet {
    fn from_group(group: Group, role: &'static str, complete_pin: Option<[u8; 32]>) -> Option<Self> {
        // The range-continuation pin covers the issuance snapshot. Later
        // descriptors may differ. Only exact surviving summaries apply.
        hex_digest(&group.root_sha256)?;
        if (group.total_rows == 0) != group.anchors.is_empty()
            || group.anchors.len() as u64 > group.total_rows
        {
            return None;
        }
        let identities = parse_set(group.owner_sha256, group.total_rows)?;
        let mut anchors = Vec::with_capacity(group.anchors.len());
        let mut previous = 0;
        for (id, Hex(digest)) in group.anchors {
            if id <= previous || id > i64::MAX as u64 {
                return None;
            }
            anchors.push((id, digest));
            previous = id;
        }
        Some(Self {
            role,
            complete_pin,
            anchors,
            identities,
        })
    }

    #[cfg(test)]
    pub(super) fn absent(&self, key: &[u8]) -> bool {
        identity_digest(key, self.role)
            .is_some_and(|id| self.identities.binary_search(&id).is_err())
    }

    pub(super) fn covers(&self, root: &pages::Root) -> bool {
        (self.complete_pin.is_some() || root.height >= ANCHOR_HEIGHT)
            && self
                .anchors
                .binary_search_by_key(&root.id, |&(id, _)| id)
                .is_ok_and(|i| self.anchors[i].1 == anchor_digest(root, self.role))
    }
}

impl FrozenOwnerSet {
    pub(super) fn absent(&self, owner: &str) -> bool {
        self.digests.binary_search(&owner_digest(owner)).is_err()
    }

    pub(super) fn normal(&self, role: &str) -> Option<&NormalSet> {
        let proof = self.normal.as_ref()?;
        let set = match role {
            "current" => &proof.current,
            "events" => &proof.events,
            _ => return None,
        };
        (set.complete_pin.is_some() || !set.anchors.is_empty()).then_some(set)
    }

    // The audit accounts only for identities missing from the normal set.
    // Reuse the writer's full canonical check and digest. A singleton writer
    // batch would also probe the frozen map and discard its newly built memo.
    // Only a successfully checked identity can replace an occupied slot.
    pub(super) fn audit_identity(
        &self,
        key: &[u8],
        role: &str,
        slot: &mut Option<PostingIdentity>,
    ) -> super::Result<Option<[u8; 32]>> {
        const INVALID: &str = "normal audit encountered an untyped physical key";
        let normal = self.normal(role).ok_or(INVALID)?;
        let parts = typed_parts(key, role).ok_or(INVALID)?;
        // Limit memoized bytes, never the accepted scientific key size.
        let memo = (key.len() <= 512)
            .then(|| PostingIdentity::new(&parts[..4], &parts[6..]))
            .transpose()?;
        let id = digest_parts(parts, role).ok_or(INVALID)?;
        if memo.is_some() {
            *slot = memo;
        }
        Ok(normal.identities.binary_search(&id).is_err().then_some(id))
    }

    fn exclusions_for_parts(&self, parts: Vec<serde_json::Value>, role: &str) -> Exclusions {
        let frozen = self.absent(parts[6].as_str().unwrap());
        let set = self.normal(role);
        let identity = set.and_then(|_| digest_parts(parts, role));
        let normal = set.zip(identity).is_some_and(|(set, id)| set.identities.binary_search(&id).is_err());
        Exclusions { frozen, normal, identity }
    }

    // A single immutable role/proof and one ordered batch. Only the two
    // census answers are reusable; mutable selection and preimage checks
    // still run for every key. A positive or malformed key never grants
    // absence in its domain.
    pub(super) fn batch_exclusions(&self, keys: &[&[u8]], role: &str) -> Vec<Exclusions> {
        let mut last: Option<(PostingIdentity, Exclusions)> = None;
        keys.iter().map(|key| {
            if let Some((identity, result)) = &last {
                if identity.matches_plain_pair(key) {
                    return *result;
                }
            }
            let Some(parts) = typed_parts(key, role) else {
                return Exclusions::default();
            };
            let identity = PostingIdentity::new(&parts[..4], &parts[6..]);
            let result = self.exclusions_for_parts(parts, role);
            last = identity.ok().map(|identity| (identity, result));
            result
        }).collect()
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub(super) struct Exclusions {
    pub(super) normal: bool,
    pub(super) frozen: bool,
    pub(super) identity: Option<[u8; 32]>,
}

// Decode straight out of the JSON reader's borrowed field. Avoid allocating
// a separate String for every identity and every authenticated subtree.
struct Hex([u8; 32]);
impl<'de> Deserialize<'de> for Hex {
    fn deserialize<D: serde::Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        struct Reader;
        impl serde::de::Visitor<'_> for Reader {
            type Value = Hex;
            fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
                f.write_str("a lowercase SHA-256 digest")
            }
            fn visit_str<E: serde::de::Error>(self, raw: &str) -> Result<Hex, E> {
                hex_digest(raw).map(Hex).ok_or_else(|| E::custom("invalid digest"))
            }
        }
        d.deserialize_str(Reader)
    }
}

fn hex_digest(text: &str) -> Option<[u8; 32]> {
    const DIGITS: [u8; 256] = {
        let mut table = [255; 256];
        let mut i = 0;
        while i < 16 {
            table[b"0123456789abcdef"[i] as usize] = i as u8;
            i += 1;
        }
        table
    };
    let bytes = text.as_bytes();
    if bytes.len() != 64 {
        return None;
    }
    let mut result = [0; 32];
    let mut check = 0;
    for (target, pair) in result.iter_mut().zip(bytes.chunks_exact(2)) {
        let high = DIGITS[pair[0] as usize];
        let low = DIGITS[pair[1] as usize];
        check |= high | low;
        *target = high << 4 | low;
    }
    (check <= 15).then_some(result)
}

// Each checked ancestor is immune to rename or replacement by an untrusted
// principal before examining its child. The final open also verifies that
// the read handle names the same protected regular inode we inspected.
fn read_protected(path: &Path) -> Option<(Vec<u8>, (u64, u64))> {
    if !path.is_absolute() || !path.ends_with("native/frozen-ordinary-owner-set.json") {
        return None;
    }
    let mut at = PathBuf::from("/");
    let dirs = path.parent()?;
    for component in dirs.components() {
        match component {
            Component::RootDir => (),
            Component::Normal(name) => at.push(name),
            _ => return None,
        }
        let meta = fs::symlink_metadata(&at).ok()?;
        if !meta.is_dir() || meta.uid() != 0 || meta.mode() & 0o022 != 0 {
            return None;
        }
    }
    let expected = fs::symlink_metadata(path).ok()?;
    let eligible = |m: &fs::Metadata| {
        m.is_file() && m.uid() == 0 && m.mode() & 0o222 == 0 && m.len() <= MAX_FILE_BYTES
    };
    if !eligible(&expected) {
        return None;
    }
    let file = File::open(path).ok()?;
    let actual = file.metadata().ok()?;
    if !eligible(&actual) || actual.dev() != expected.dev() || actual.ino() != expected.ino() {
        return None;
    }
    let mut bytes = Vec::with_capacity(actual.len() as usize);
    file.take(MAX_FILE_BYTES + 1).read_to_end(&mut bytes).ok()?;
    (bytes.len() as u64 == actual.len()).then_some((bytes, (actual.dev(), actual.ino())))
}

fn parse_set(items: Vec<Hex>, counts: u64) -> Option<Vec<[u8; 32]>> {
    if (counts == 0) != items.is_empty() || items.len() as u64 > counts {
        return None;
    }
    if items.windows(2).any(|w| w[0].0 >= w[1].0) {
        return None;
    }
    Some(items.into_iter().map(|Hex(d)| d).collect())
}

#[derive(Clone)]
pub(super) struct Decoded {
    pin: [u8; 32],
    profile: String,
    base: u64,
    snapshot: Option<u64>,
    roots: Roles<Option<pages::Root>>,
    // None is only a rejection header. It can never supply an absence proof.
    set: Option<Arc<FrozenOwnerSet>>,
}

impl Decoded {
    fn applies(&self, m: &Manifest) -> bool {
        let Some(s) = m.ordinary_posting_segments.as_ref() else { return false };
        self.profile == m.profile
            && self.base == s.current.base_cut()
            && self.base == s.events.base_cut()
            && m.roots.get("current") == Some(&self.roots.current)
            && m.roots.get("events") == Some(&self.roots.events)
            && self.snapshot.is_none_or(|cut| {
                cut <= s.current.latest_cut() && cut <= s.events.latest_cut()
            })
    }
}

fn decode(bytes: &[u8], pin: [u8; 32], m: Option<&Manifest>) -> Option<Decoded> {
    let c: Census = serde_json::from_slice(bytes).ok()?;
    if c.row_counts.current != c.roots.current.as_ref().map_or(0, |r| r.count)
        || c.row_counts.events != c.roots.events.as_ref().map_or(0, |r| r.count)
    {
        return None;
    }
    let total = c.row_counts.current.checked_add(c.row_counts.events)?;
    let snapshot = match (c.schema.as_str(), c.normal) {
        (SCHEMA, None) => None,
        (EXTENDED | COMPLETE, Some(s)) => {
            if s.snapshot_cut < c.base_cut
                || (s.snapshot_cut == c.base_cut
                    && (s.current.total_rows != 0 || s.events.total_rows != 0))
            {
                return None;
            }
            Some(s)
        }
        _ => return None,
    };
    let mut asset = Decoded {
        pin, profile: c.projection_profile_digest, base: c.base_cut,
        snapshot: snapshot.as_ref().map(|s| s.snapshot_cut), roots: c.roots, set: None,
    };
    // Do not construct the owner sets or walk the anchors for a different
    // manifest. Drop all parsed arrays, retaining only the scope for this View.
    // Pre-fork parsing has no Store view. Validate the entire file in that
    // case, then require a real manifest at every use in a request.
    if m.is_some_and(|manifest| !asset.applies(manifest)) {
        return Some(asset);
    }
    let digests = parse_set(c.owner_sha256, total)?;
    let normal = if let Some(s) = snapshot {
        let complete_pin = (c.schema == COMPLETE).then_some(pin);
        let sets = Roles {
            current: NormalSet::from_group(s.current, "current", complete_pin)?,
            events: NormalSet::from_group(s.events, "events", complete_pin)?,
        };
        // Ordinary roles own disjoint physical pages at issuance.
        let mut events = sets.events.anchors.iter().peekable();
        for &(id, _) in &sets.current.anchors {
            while events.peek().is_some_and(|p| p.0 < id) {
                events.next();
            }
            if events.peek().is_some_and(|p| p.0 == id) {
                return None;
            }
        }
        Some(sets)
    } else {
        None
    };
    asset.set = Some(Arc::new(FrozenOwnerSet { digests, normal }));
    Some(asset)
}

// The preloader pins the admitted library by inode. This extra comparison
// only restricts reuse. It cannot authorize a library or an inventory.
#[derive(Clone, Copy, PartialEq, Eq)]
struct Source {
    inventory: (u64, u64),
    library: (u64, u64),
    library_pin: [u8; 32],
}

impl Source {
    fn current(path: &Path, inventory: (u64, u64)) -> Option<Self> {
        let library = PathBuf::from(std::env::var_os("RH_NATIVE_INDEX_LIBRARY")?);
        if library != path.parent()?.join("librh_index_engine_prototype.so") {
            return None;
        }
        let meta = fs::symlink_metadata(library).ok()?;
        if !meta.is_file() || meta.uid() != 0 || meta.mode() & 0o222 != 0 || meta.nlink() != 1 {
            return None;
        }
        Some(Self {
            inventory,
            library: (meta.dev(), meta.ino()),
            library_pin: hex_digest(&std::env::var("RH_NATIVE_INDEX_SHA256").ok()?)?,
        })
    }
}

// Once initialized in the single-threaded supervisor, the parsed arrays
// are immutable private pages shared by fork. No file, SQLite object,
// request scope, Store binding or manifest decision is kept here.
struct Prepared {
    source: Source,
    decoded: Decoded,
}

static PREPARED: OnceLock<Prepared> = OnceLock::new();

fn authentic(bytes: &[u8], pin: [u8; 32]) -> bool {
    bytes.len() as u64 <= MAX_FILE_BYTES && <[u8; 32]>::from(Sha256::digest(bytes)) == pin
}

impl Prepared {
    fn parse(source: Source, bytes: &[u8], pin: [u8; 32]) -> Option<Self> {
        if !authentic(bytes, pin) {
            return None;
        }
        let decoded = decode(bytes, pin, None)?;
        decoded.set.as_ref()?;
        Some(Self { source, decoded })
    }

    fn matching(&self, source: Source, pin: [u8; 32]) -> Option<&Decoded> {
        (self.source == source && self.decoded.pin == pin).then_some(&self.decoded)
    }
}

fn prepare() -> Option<()> {
    let path = PathBuf::from(std::env::var_os(FILE_ENV)?);
    let pin = hex_digest(&std::env::var(DIGEST_ENV).ok()?)?;
    let (bytes, inode) = read_protected(&path)?;
    let source = Source::current(&path, inode)?;
    PREPARED.set(Prepared::parse(source, &bytes, pin)?).ok()
}

/// Optional pre-fork parsing only. A missing hook, an unavailable file or
/// an invalid asset leaves the original per-request decoder available.
#[unsafe(no_mangle)]
pub extern "C" fn rhx_prepare_ordinary_inventory() -> std::ffi::c_int {
    std::panic::catch_unwind(|| i32::from(prepare().is_some())).unwrap_or(0)
}

#[derive(Debug)]
enum Miss {
    Invalid,
    Scope,
    RepeatedScope,
}

fn lookup_with(
    slot: &mut Option<Box<Decoded>>, bytes: &[u8], pin: [u8; 32], m: &Manifest,
    prepared: Option<&Decoded>,
) -> Result<(Arc<FrozenOwnerSet>, bool), Miss> {
    let prior = slot.take();
    if !authentic(bytes, pin) {
        return Err(Miss::Invalid);
    }
    // No warm success enters the callback slot. Each role must match
    // the fresh protected file, library, pin and both manifest horizons.
    if let Some(parsed) = prepared.filter(|p| p.pin == pin) {
        if parsed.applies(m) {
            return Ok((parsed.set.clone().ok_or(Miss::Invalid)?, true));
        }
        if prior.is_some_and(|p| p.pin == pin && p.set.is_none()) {
            return Err(Miss::RepeatedScope);
        }
        *slot = Some(Box::new(Decoded { set: None, ..parsed.clone() }));
        return Err(Miss::Scope);
    }
    let (asset, reused) = match prior.filter(|p| p.pin == pin) {
        // Recheck the whole scope, including both role horizons. A prior
        // rejection cannot turn into acceptance without full revalidation.
        Some(asset) if !asset.applies(m) => return Err(
            if asset.set.is_none() { Miss::RepeatedScope } else { Miss::Scope }
        ),
        Some(asset) if asset.set.is_some() => (asset, true),
        _ => (Box::new(decode(bytes, pin, Some(m)).ok_or(Miss::Invalid)?), false),
    };
    let set = asset.set.clone();
    *slot = Some(asset);
    set.map(|set| (set, reused)).ok_or(Miss::Scope)
}

pub(super) fn admitted(view: &mut View<'_>, m: &Manifest) -> Option<Arc<FrozenOwnerSet>> {
    let started = std::time::Instant::now();
    let mut slot = view.inventory.take();
    let result = (|| {
        let path = std::env::var_os(FILE_ENV)?;
        let pin = hex_digest(&std::env::var(DIGEST_ENV).ok()?)?;
        let path = Path::new(&path);
        let (bytes, inode) = read_protected(path)?;
        view.count("ordinary_inventory_bytes_checked", bytes.len() as u64);
        let prepared = PREPARED.get().and_then(|p| p.matching(Source::current(path, inode)?, pin));
        let found = lookup_with(&mut slot, &bytes, pin, m, prepared);
        view.inventory = slot;
        let (set, reused) = match found {
            Ok(hit) => hit,
            Err(Miss::Invalid) => return None,
            Err(miss) => {
                view.count("ordinary_inventory_scope_rejections", 1);
                if matches!(miss, Miss::RepeatedScope) {
                    view.count("ordinary_inventory_rejection_reuses", 1);
                }
                return None;
            }
        };
        view.count(if reused { "ordinary_inventory_decode_reuses" }
            else { "ordinary_inventory_decodes" }, 1);
        Some(set)
    })();
    view.count("ordinary_inventory_wall_ns", started.elapsed().as_nanos() as u64);
    result
}

#[cfg(test)]
fn lookup(
    slot: &mut Option<Box<Decoded>>, bytes: &[u8], pin: [u8; 32], m: &Manifest,
) -> Result<(Arc<FrozenOwnerSet>, bool), Miss> {
    lookup_with(slot, bytes, pin, m, None)
}

#[cfg(test)]
fn bind(bytes: &[u8], pin: &[u8; 32], m: &Manifest) -> Option<FrozenOwnerSet> {
    let mut slot = None;
    let (set, _) = lookup(&mut slot, bytes, *pin, m).ok()?;
    drop(slot);
    Arc::try_unwrap(set).ok()
}

#[cfg(test)]
pub(super) fn bind_for_test(value: &serde_json::Value, m: &Manifest) -> Option<FrozenOwnerSet> {
    let bytes = serde_json::to_vec(value).unwrap();
    bind(&bytes, &Sha256::digest(&bytes).into(), m)
}

#[cfg(test)]
pub(super) fn for_test(owners: &[&str]) -> FrozenOwnerSet {
    let mut digests: Vec<_> = owners.iter().map(|owner| owner_digest(owner)).collect();
    digests.sort_unstable();
    digests.dedup();
    FrozenOwnerSet {
        digests,
        normal: None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::posting_segments::Segments;
    use serde_json::{Value, json};

    #[test]
    fn posting_identity_reuse_matches_strict_proofs_on_altered_and_malformed_keys() {
        for role in ["current", "events"] {
            let mut parts = vec![
                json!("scope\0é"), json!("type"), json!("sub"), json!("kind"),
                json!("field"), json!("gram"), json!("owner\0水"),
            ];
            if role == "events" {
                parts.push(serde_json::from_str("987654321012345678909876543210").unwrap());
            }
            let identity = PostingIdentity::new(&parts[..4], &parts[6..]).unwrap();
            let mut positive = parts.clone();
            positive[if role == "events" { 7 } else { 0 }] = if role == "events" {
                serde_json::from_str("987654321012345678909876543211").unwrap()
            } else {
                json!("another-scope")
            };
            let key = model::encode_key(&parts).unwrap();
            let other = model::encode_key(&positive).unwrap();
            let proof = |name| NormalSet {
                complete_pin: None,
                role: name, anchors: vec![(1, [0; 32])],
                identities: vec![identity_digest(&other, role).unwrap()],
            };
            let inventory = FrozenOwnerSet {
                digests: vec![owner_digest("known")],
                normal: Some(Roles { current: proof("current"), events: proof("events") }),
            };
            let strict = |k: &[u8]| typed_parts(k, role)
                .map(|p| inventory.exclusions_for_parts(p, role)).unwrap_or_default();
            assert!(strict(&key).normal && strict(&key).frozen);
            assert!(!strict(&other).normal && strict(&other).frozen);
            let mut probes = vec![key.clone()];
            for (field, gram) in [("", ""), ("title", "α水"), ("a\0b", "c"), ("f", "\0")] {
                let mut expected = parts.clone();
                expected[4] = json!(field);
                expected[5] = json!(gram);
                let generated = identity.key(&(field.into(), gram.into())).unwrap();
                assert_eq!(generated, model::encode_key(&expected).unwrap());
                assert_eq!(identity.matches_plain_pair(&generated), !field.contains('\0') && !gram.contains('\0'));
                probes.push(generated);
            }
            assert!(!identity.matches_plain_pair(&other));
            probes.push(other);
            for i in 0..parts.len() {
                let mut changed = parts.clone();
                changed[i] = if i == 6 { json!("known") } else { json!(9) };
                probes.push(model::encode_key(&changed).unwrap());
                changed.remove(i);
                probes.push(model::encode_key(&changed).unwrap());
            }
            let mut extended = parts.clone();
            extended.insert(5, json!("extra"));
            probes.push(model::encode_key(&extended).unwrap());
            for i in 0..key.len() {
                probes.push(key[..i].to_vec());
                for b in [0, 1, b's', 0xff] {
                    let mut changed = key.clone();
                    changed[i] = b;
                    probes.push(changed);
                }
            }
            // Always prime with a proved absence, including just before
            // near-misses that must fall back to a physical lookup.
            for raw in &probes {
                let expected = [strict(&key), strict(raw), strict(&key)];
                assert_eq!(inventory.batch_exclusions(&[&key, raw, &key], role), expected);
                // Compare cold audit misses to strict writer semantics for
                // both roles, including escaped NULs, large revisions, every
                // truncation and mutations to scope, owner, revision or shape.
                let mut slot = None;
                let learned = inventory.audit_identity(raw, role, &mut slot);
                if let Some(id) = expected[1].identity {
                    assert_eq!(learned.unwrap(), expected[1].normal.then_some(id));
                    assert_eq!(slot.is_some(), raw.len() <= 512);
                } else {
                    assert!(learned.is_err());
                    assert!(slot.is_none());
                }
                if identity.matches_plain_pair(raw) {
                    assert!(typed_parts(raw, role).is_some());
                    assert_eq!(identity_digest(raw, role), identity_digest(&key, role));
                }
            }
        }
    }

    #[test]
    fn normal_identity_retains_revision_and_role_and_binds_every_anchor_field() {
        let mut p = vec![
            json!("p"),
            json!("m"),
            json!("kind"),
            json!("record"),
            json!("field"),
            json!("aa"),
            json!("owner"),
        ];
        let id = |parts: &[Value], role| identity_digest(&model::encode_key(parts).unwrap(), role);
        let current = id(&p, "current").unwrap();
        p[4] = json!("other");
        p[5] = json!("b\0c");
        assert_eq!(id(&p, "current").unwrap(), current);
        assert_eq!(id(&p, "events"), None);
        p.push(serde_json::from_str("234567890123456789012345").unwrap());
        let old = id(&p, "events").unwrap();
        assert_ne!(current, old);
        p[7] = json!(2);
        assert_ne!(old, id(&p, "events").unwrap());
        assert_eq!(id(&p, "current"), None);

        let root = pages::Root {
            id: 20,
            first: vec![2],
            last: vec![5],
            digest: [5; 32],
            height: ANCHOR_HEIGHT,
            count: 500,
        };
        let set = NormalSet {
            complete_pin: None,
            role: "events",
            identities: vec![old],
            anchors: vec![(20, anchor_digest(&root, "events"))],
        };
        assert!(set.covers(&root));
        assert!(set.absent(&model::encode_key(&p).unwrap()));
        assert!(!set.absent(b"malformed"));
        assert_ne!(
            anchor_digest(&root, "current"),
            anchor_digest(&root, "events")
        );
        for mutant in [
            pages::Root {
                id: 19,
                ..root.clone()
            },
            pages::Root {
                count: 499,
                ..root.clone()
            },
            pages::Root {
                first: vec![1],
                ..root.clone()
            },
            pages::Root {
                last: vec![6],
                ..root.clone()
            },
            pages::Root {
                digest: [1; 32],
                ..root.clone()
            },
            pages::Root {
                height: ANCHOR_HEIGHT + 1,
                ..root.clone()
            },
        ] {
            assert!(!set.covers(&mutant));
        }
    }

    #[test]
    fn complete_ordinary_tuple_is_needed_to_select_an_owner() {
        let mut parts = vec![
            json!("p"),
            json!("m"),
            json!("delegated"),
            json!("capture"),
            json!("content"),
            json!("g\0r"),
            json!("id\0é"),
        ];
        let raw = model::encode_key(&parts).unwrap();
        assert_eq!(key_owner(&raw, "current").as_deref(), Some("id\0é"));
        assert!(key_owner(&raw, "events").is_none());
        parts.push(serde_json::from_str("987654321012345678909876543210").unwrap());
        let raw = model::encode_key(&parts).unwrap();
        assert_eq!(key_owner(&raw, "events").as_deref(), Some("id\0é"));
        assert!(key_owner(&raw, "current").is_none());
        assert!(key_owner(&raw[..raw.len() - 1], "events").is_none());
        parts[7] = json!("0");
        assert!(key_owner(&model::encode_key(&parts).unwrap(), "events").is_none());
    }

    #[test]
    fn preloaded_parse_requires_fresh_binding_bytes_and_both_role_horizons() {
        let manifest = |current: u64, events: u64| {
            let mut m = Manifest::empty("profile".into());
            let role = |cut: u64| serde_json::from_value::<Segments>(
                json!({"base_cut": 7, "latest_cut": cut, "levels": []})
            ).unwrap();
            m.ordinary_posting_segments = Some(super::super::engine_posting_segments::OrdinarySegments {
                current: role(current), events: role(events),
            });
            m
        };
        let source = Source { inventory: (1, 2), library: (3, 4), library_pin: [5; 32] };
        let group = json!({"root_sha256": "0".repeat(64), "total_rows": 0,
                           "anchors": [], "owner_sha256": []});
        let mut census = json!({
            "schema": COMPLETE, "projection_profile_digest": "profile", "base_cut": 7,
            "roots": {"current": null, "events": null},
            "row_counts": {"current": 0, "events": 0}, "owner_sha256": [],
            "normal": {"snapshot_cut": 12, "current": group, "events": group}
        });
        let bytes = serde_json::to_vec(&census).unwrap();
        let pin = Sha256::digest(&bytes).into();
        let warm = Prepared::parse(source, &bytes, pin).unwrap();
        let parsed = warm.matching(source, pin);
        let mut slot = None;
        let ready = manifest(12, 12);
        let (first, reused) = lookup_with(&mut slot, &bytes, pin, &ready, parsed).unwrap();
        assert!(reused && slot.is_none());
        assert!(Arc::ptr_eq(&first, warm.decoded.set.as_ref().unwrap()));
        for other in [
            Source { inventory: (1, 9), ..source },
            Source { library: (3, 9), ..source },
            Source { library_pin: [9; 32], ..source },
        ] {
            let mut fresh = None;
            let changed = warm.matching(other, pin);
            assert!(changed.is_none());
            let (cold, reused) = lookup_with(&mut fresh, &bytes, pin, &ready, changed).unwrap();
            assert!(!reused && !Arc::ptr_eq(&cold, &first));
        }
        let mut bad_root = ready.clone();
        bad_root.roots.remove("current");
        let mut bad_profile = ready.clone();
        bad_profile.profile = "another".into();
        for other in [manifest(12, 11), manifest(11, 12), bad_root, bad_profile] {
            assert!(matches!(lookup_with(&mut slot, &bytes, pin, &other, parsed), Err(Miss::Scope)));
            assert!(slot.as_ref().unwrap().set.is_none());
            assert!(lookup_with(&mut slot, &bytes, pin, &ready, parsed).unwrap().1);
            assert!(slot.is_none());
        }
        assert!(matches!(lookup_with(&mut slot, b"{}", pin, &ready, parsed), Err(Miss::Invalid)));
        assert!(slot.is_none());
        let different = [bytes.as_slice(), b" "].concat();
        let different_pin = Sha256::digest(&different).into();
        assert!(warm.matching(source, different_pin).is_none());
        assert!(Prepared::parse(source, &different, pin).is_none());
        assert!(!lookup_with(&mut slot, &different, different_pin, &ready, parsed).unwrap().1);
        census["normal"]["events"]["root_sha256"] = json!("invalid");
        let bad = serde_json::to_vec(&census).unwrap();
        assert!(Prepared::parse(source, &bad, Sha256::digest(&bad).into()).is_none());
    }

    #[test]
    fn rejection_requires_fresh_bytes_and_cannot_admit_an_unchecked_set() {
        let manifest = |current: u64, events: u64| {
            let mut m = Manifest::empty("profile".into());
            let role = |cut: u64| serde_json::from_value::<Segments>(
                json!({"base_cut": 7, "latest_cut": cut, "levels": []})
            ).unwrap();
            m.ordinary_posting_segments = Some(super::super::engine_posting_segments::OrdinarySegments {
                current: role(current), events: role(events),
            });
            m
        };
        let group = json!({"root_sha256": "0".repeat(64), "total_rows": 0,
                           "anchors": [], "owner_sha256": []});
        for schema in [EXTENDED, COMPLETE] {
            let mut census = json!({
                "schema": schema, "projection_profile_digest": "profile", "base_cut": 7,
                "roots": {"current": null, "events": null},
                "row_counts": {"current": 0, "events": 0}, "owner_sha256": [],
                "normal": {"snapshot_cut": 12, "current": group, "events": group}
            });
            let bytes = serde_json::to_vec(&census).unwrap();
            let pin = Sha256::digest(&bytes).into();
            let mut slot = None;
            let early = manifest(11, 12);
            let ready = manifest(12, 12);
            assert!(matches!(lookup(&mut slot, &bytes, pin, &early), Err(Miss::Scope)));
            assert!(slot.as_ref().unwrap().set.is_none());
            assert!(matches!(lookup(&mut slot, &bytes, pin, &manifest(12, 11)), Err(Miss::RepeatedScope)));
            assert!(slot.is_none());
            assert!(matches!(lookup(&mut slot, &bytes, pin, &early), Err(Miss::Scope)));
            assert!(matches!(lookup(&mut slot, b"{}", pin, &early), Err(Miss::Invalid)));
            assert!(slot.is_none());
            assert!(matches!(lookup(&mut slot, &bytes, pin, &early), Err(Miss::Scope)));
            assert!(!lookup(&mut slot, &bytes, pin, &ready).unwrap().1);
            assert!(lookup(&mut slot, &bytes, pin, &ready).unwrap().1);

            // Changing pins revokes reuse. This file parses, but constructing
            // its owner sets must fail as soon as the scope becomes eligible.
            census["normal"]["events"]["root_sha256"] = json!("invalid");
            let malformed = serde_json::to_vec(&census).unwrap();
            let other_pin = Sha256::digest(&malformed).into();
            assert!(matches!(lookup(&mut slot, &malformed, other_pin, &early), Err(Miss::Scope)));
            assert!(matches!(lookup(&mut slot, &malformed, other_pin, &ready), Err(Miss::Invalid)));
            assert!(slot.is_none());
        }
    }

    #[test]
    fn census_requires_exact_pin_roots_horizon_counts_and_sorted_unique_ids() {
        let mut m = Manifest::empty("profile".into());
        m.ordinary_posting_segments =
            Some(super::super::engine_posting_segments::OrdinarySegments {
                current: Segments::new(7),
                events: Segments::new(7),
            });
        let root = pages::Root {
            id: 2,
            digest: [9; 32],
            count: 3,
            first: vec![1],
            last: vec![4],
            height: 0,
        };
        m.roots.insert("events".into(), Some(root.clone()));
        let hex = |name: &str| {
            owner_digest(name)
                .iter()
                .map(|b| format!("{b:02x}"))
                .collect::<String>()
        };
        let mut digests = vec![hex("same"), hex("retained-only")];
        digests.sort();
        let artifact = json!({
            "schema": SCHEMA, "projection_profile_digest":"profile","base_cut":7,
            "roots":{"current":null,"events":root}, "row_counts":{"current":0,"events":3},
            "owner_sha256":digests,
        });
        let bound = |a: &Value, m: &Manifest| {
            let bytes = serde_json::to_vec(a).unwrap();
            bind(&bytes, &Sha256::digest(&bytes).into(), m)
        };
        let proof = bound(&artifact, &m).unwrap();
        assert!(proof.absent("new"));
        assert!(!proof.absent("retained-only"));
        // An exact file may reuse decoding within a callback. New bytes
        // under the old pin or a different manifest revoke that opportunity.
        let mut slot = None;
        let bytes = serde_json::to_vec(&artifact).unwrap();
        let pin = Sha256::digest(&bytes).into();
        let (first, hit) = lookup(&mut slot, &bytes, pin, &m).unwrap();
        assert!(!hit);
        let (second, hit) = lookup(&mut slot, &bytes, pin, &m).unwrap();
        assert!(hit && Arc::ptr_eq(&first, &second));
        assert!(matches!(lookup(&mut slot, b"{}", pin, &m), Err(Miss::Invalid)));
        assert!(slot.is_none());
        assert!(!lookup(&mut slot, &bytes, pin, &m).unwrap().1);
        let mut changed = m.clone();
        changed.roots.insert("events".to_string(), None);
        assert!(matches!(lookup(&mut slot, &bytes, pin, &changed), Err(Miss::Scope)));
        assert!(slot.is_none());
        assert!(!lookup(&mut slot, &bytes, pin, &m).unwrap().1);
        let replacement = [bytes.as_slice(), b"\n"].concat();
        let replacement_pin = Sha256::digest(&replacement).into();
        assert!(!lookup(&mut slot, &replacement, replacement_pin, &m).unwrap().1);
        assert!(matches!(lookup(&mut slot, &bytes, replacement_pin, &m), Err(Miss::Invalid)));
        let mut damaged = artifact.clone();
        damaged["roots"]["events"]["id"] = json!(3);
        assert!(bound(&damaged, &m).is_none());
        for (pointer, replacement) in [
            ("/base_cut", json!(8)),
            ("/projection_profile_digest", json!("other")),
            ("/row_counts/events", json!(2)),
            ("/schema", json!("wrong")),
            ("/owner_sha256", json!([])),
            ("/owner_sha256", json!([digests[1], digests[0]])),
            ("/owner_sha256", json!([digests[1], digests[1]])),
            ("/owner_sha256/0", json!(digests[0].to_uppercase())),
        ] {
            let mut variant = artifact.clone();
            *variant.pointer_mut(pointer).unwrap() = replacement;
            assert!(bound(&variant, &m).is_none(), "{pointer}");
        }
        assert!(bind(&serde_json::to_vec(&artifact).unwrap(), &[0; 32], &m).is_none());
        assert!(
            read_protected(Path::new(
                "/tmp/unqualified/native/frozen-ordinary-owner-set.json"
            ))
            .is_none()
        );
    }
}
