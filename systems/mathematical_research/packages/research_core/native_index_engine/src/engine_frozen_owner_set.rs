//! One pinned asset for immutable posting maps and, optionally, exact
//! physical subtrees still present after ordinary posting merges. Every
//! absence is specific to its domain. No proof of a positive is cached.
use super::{Manifest, View};
use crate::{model, pages};
use serde::Deserialize;
use sha2::{Digest, Sha256};
use std::fs::{self, File};
use std::io::Read;
use std::os::unix::fs::MetadataExt;
use std::path::{Component, Path, PathBuf};
use std::sync::Arc;

const SCHEMA: &str = "rhx.frozen-ordinary-owner-set.v1";
const EXTENDED: &str = "rhx.frozen-ordinary-owner-set.v2";
// Select substantial subtrees only. Small runs still use their regular
// posting filters. A change of boundary affects coverage, not correctness.
pub(super) const ANCHOR_HEIGHT: u8 = 8;
const MAX_FILE_BYTES: u64 = 64 << 20;
const FILE_ENV: &str = "RHX_FROZEN_ORDINARY_OWNER_SET_PATH";
const DIGEST_ENV: &str = "RHX_FROZEN_ORDINARY_OWNER_SET_SHA256";

#[derive(Deserialize)]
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
    fn from_group(group: Group, role: &'static str) -> Option<Self> {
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
        root.height >= ANCHOR_HEIGHT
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
        (!set.anchors.is_empty()).then_some(set)
    }

    // Decode a candidate once for both domains. A positive or unrecognized
    // identity never suppresses a physical lookup. Even when both prove
    // absence, the uncovered segments retain their ordinary selection.
    pub(super) fn exclusions(&self, key: &[u8], role: &str) -> Exclusions {
        let Some(parts) = typed_parts(key, role) else { return Exclusions::default() };
        let frozen = self.absent(parts[6].as_str().unwrap());
        let normal = self.normal(role).is_some_and(|set| {
            digest_parts(parts, role).is_some_and(|id| set.identities.binary_search(&id).is_err())
        });
        Exclusions { frozen, normal }
    }
}

#[derive(Clone, Copy, Default)]
pub(super) struct Exclusions {
    pub(super) normal: bool,
    pub(super) frozen: bool,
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
fn read_protected(path: &Path) -> Option<Vec<u8>> {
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
    (bytes.len() as u64 == actual.len()).then_some(bytes)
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

pub(super) struct Decoded {
    pin: [u8; 32],
    profile: String,
    base: u64,
    snapshot: Option<u64>,
    roots: Roles<Option<pages::Root>>,
    set: Arc<FrozenOwnerSet>,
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

fn decode(bytes: &[u8], pin: [u8; 32]) -> Option<Decoded> {
    let c: Census = serde_json::from_slice(bytes).ok()?;
    if c.row_counts.current != c.roots.current.as_ref().map_or(0, |r| r.count)
        || c.row_counts.events != c.roots.events.as_ref().map_or(0, |r| r.count)
    {
        return None;
    }
    let total = c.row_counts.current.checked_add(c.row_counts.events)?;
    let digests = parse_set(c.owner_sha256, total)?;
    let snapshot = c.normal.as_ref().map(|s| s.snapshot_cut);
    let normal = match (c.schema.as_str(), c.normal) {
        (SCHEMA, None) => None,
        (EXTENDED, Some(s)) => {
            if s.snapshot_cut < c.base_cut
                || (s.snapshot_cut == c.base_cut
                    && (s.current.total_rows != 0 || s.events.total_rows != 0))
            {
                return None;
            }
            let sets = Roles {
                current: NormalSet::from_group(s.current, "current")?,
                events: NormalSet::from_group(s.events, "events")?,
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
        }
        _ => return None,
    };
    Some(Decoded {
        pin, profile: c.projection_profile_digest, base: c.base_cut, snapshot,
        roots: c.roots, set: Arc::new(FrozenOwnerSet { digests, normal }),
    })
}

fn lookup(
    slot: &mut Option<Box<Decoded>>, bytes: &[u8], pin: [u8; 32], m: &Manifest,
) -> Option<(Arc<FrozenOwnerSet>, bool)> {
    // Reuse decoding only within this View. Both roles must still present
    // fresh authenticated bytes, the exact pin and an applicable manifest.
    let prior = slot.take();
    if bytes.len() as u64 > MAX_FILE_BYTES || <[u8; 32]>::from(Sha256::digest(bytes)) != pin {
        return None;
    }
    let (asset, reused) = match prior.filter(|p| p.pin == pin) {
        Some(asset) => (asset, true),
        None => (Box::new(decode(bytes, pin)?), false),
    };
    if !asset.applies(m) {
        return None;
    }
    let set = Arc::clone(&asset.set);
    *slot = Some(asset);
    Some((set, reused))
}

pub(super) fn admitted(view: &mut View<'_>, m: &Manifest) -> Option<Arc<FrozenOwnerSet>> {
    let started = std::time::Instant::now();
    let result = (|| {
        let path = std::env::var_os(FILE_ENV)?;
        let pin = hex_digest(&std::env::var(DIGEST_ENV).ok()?)?;
        let bytes = read_protected(Path::new(&path))?;
        view.count("ordinary_inventory_bytes_checked", bytes.len() as u64);
        let (set, reused) = lookup(&mut view.inventory, &bytes, pin, m)?;
        view.count(if reused { "ordinary_inventory_decode_reuses" }
            else { "ordinary_inventory_decodes" }, 1);
        Some(set)
    })();
    if result.is_none() { view.inventory = None; }
    view.count("ordinary_inventory_wall_ns", started.elapsed().as_nanos() as u64);
    result
}

#[cfg(test)]
fn bind(bytes: &[u8], pin: &[u8; 32], m: &Manifest) -> Option<FrozenOwnerSet> {
    let mut slot = None;
    let (set, _) = lookup(&mut slot, bytes, *pin, m)?;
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
        assert!(lookup(&mut slot, b"{}", pin, &m).is_none());
        assert!(slot.is_none());
        assert!(!lookup(&mut slot, &bytes, pin, &m).unwrap().1);
        let mut changed = m.clone();
        changed.roots.insert("events".to_string(), None);
        assert!(lookup(&mut slot, &bytes, pin, &changed).is_none());
        assert!(slot.is_none());
        assert!(!lookup(&mut slot, &bytes, pin, &m).unwrap().1);
        let replacement = [bytes.as_slice(), b"\n"].concat();
        let replacement_pin = Sha256::digest(&replacement).into();
        assert!(!lookup(&mut slot, &replacement, replacement_pin, &m).unwrap().1);
        assert!(lookup(&mut slot, &bytes, replacement_pin, &m).is_none());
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
