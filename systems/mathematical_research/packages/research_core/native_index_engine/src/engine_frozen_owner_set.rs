//! A qualified exact census of the two immutable ordinary posting maps.
//! It can prove a negative only at its two frozen roots. Any unbound or
//! unrecognized input keeps the ordinary physical lookup.
use super::Manifest;
use crate::{model, pages};
use serde::Deserialize;
use sha2::{Digest, Sha256};
use std::fs::{self, File};
use std::io::Read;
use std::os::unix::fs::MetadataExt;
use std::path::{Component, Path, PathBuf};
use std::sync::Arc;

const SCHEMA: &str = "rhx.frozen-ordinary-owner-set.v1";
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
    owner_sha256: Vec<String>,
}

pub(super) struct FrozenOwnerSet {
    digests: Vec<[u8; 32]>,
}

pub(super) fn owner_digest(owner: &str) -> [u8; 32] {
    let mut hash = Sha256::new();
    hash.update(b"rhx.frozen-ordinary-owner.v1\0");
    hash.update(owner.as_bytes());
    hash.finalize().into()
}

pub(super) fn key_owner(key: &[u8], role: &str) -> Option<String> {
    let mut parts = model::decode_key(key).ok()?;
    match role {
        "current" if parts.len() == 7 => (),
        "events" if parts.len() == 8 && parts[7].is_number() => (),
        _ => return None,
    }
    if !parts[..7].iter().all(|part| part.is_string()) || model::encode_key(&parts).ok()? != key {
        return None;
    }
    match parts.swap_remove(6) {
        serde_json::Value::String(owner) => Some(owner),
        _ => None,
    }
}

impl FrozenOwnerSet {
    pub(super) fn absent(&self, owner: &str) -> bool {
        self.digests.binary_search(&owner_digest(owner)).is_err()
    }
}

fn hex_digest(text: &str) -> Option<[u8; 32]> {
    fn digit(byte: u8) -> Option<u8> {
        match byte {
            b'0'..=b'9' => Some(byte - b'0'),
            b'a'..=b'f' => Some(byte - b'a' + 10),
            _ => None,
        }
    }
    let bytes = text.as_bytes();
    if bytes.len() != 64 {
        return None;
    }
    let mut result = [0; 32];
    for (target, pair) in result.iter_mut().zip(bytes.chunks_exact(2)) {
        *target = digit(pair[0])? << 4 | digit(pair[1])?;
    }
    Some(result)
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

fn bind(bytes: &[u8], pin: &[u8; 32], m: &Manifest) -> Option<FrozenOwnerSet> {
    if bytes.len() as u64 > MAX_FILE_BYTES || &<[u8; 32]>::from(Sha256::digest(bytes)) != pin {
        return None;
    }
    let c: Census = serde_json::from_slice(bytes).ok()?;
    let segments = m.ordinary_posting_segments.as_ref()?;
    if c.schema != SCHEMA || c.projection_profile_digest != m.profile
        || c.base_cut != segments.current.base_cut() || c.base_cut != segments.events.base_cut()
        || &c.roots.current != m.roots.get("current")? || &c.roots.events != m.roots.get("events")?
        || c.row_counts.current != c.roots.current.as_ref().map_or(0, |r| r.count)
        || c.row_counts.events != c.roots.events.as_ref().map_or(0, |r| r.count)
    {
        return None;
    }
    let total = c.row_counts.current.checked_add(c.row_counts.events)?;
    if c.owner_sha256.len() as u64 > total || c.owner_sha256.is_empty() != (total == 0) {
        return None;
    }
    let mut digests = Vec::with_capacity(c.owner_sha256.len());
    for text in c.owner_sha256 {
        let digest = hex_digest(&text)?;
        if digests.last().is_some_and(|previous| previous >= &digest) { return None; }
        digests.push(digest);
    }
    Some(FrozenOwnerSet { digests })
}

pub(super) fn admitted(m: &Manifest) -> Option<Arc<FrozenOwnerSet>> {
    let path = std::env::var_os(FILE_ENV)?;
    let pin = hex_digest(&std::env::var(DIGEST_ENV).ok()?)?;
    let bytes = read_protected(Path::new(&path))?;
    bind(&bytes, &pin, m).map(Arc::new)
}

#[cfg(test)]
pub(super) fn for_test(owners: &[&str]) -> FrozenOwnerSet {
    let mut digests: Vec<_> = owners.iter().map(|owner| owner_digest(owner)).collect();
    digests.sort_unstable();
    digests.dedup();
    FrozenOwnerSet { digests }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::posting_segments::Segments;
    use serde_json::{Value, json};

    #[test]
    fn complete_ordinary_tuple_is_needed_to_select_an_owner() {
        let mut parts = vec![json!("p"), json!("m"), json!("delegated"), json!("capture"),
            json!("content"), json!("g\0r"), json!("id\0é")];
        let raw = model::encode_key(&parts).unwrap();
        assert_eq!(key_owner(&raw, "current").as_deref(), Some("id\0é"));
        assert!(key_owner(&raw, "events").is_none());
        parts.push(serde_json::from_str("987654321012345678909876543210").unwrap());
        let raw = model::encode_key(&parts).unwrap();
        assert_eq!(key_owner(&raw, "events").as_deref(), Some("id\0é"));
        assert!(key_owner(&raw, "current").is_none());
        assert!(key_owner(&raw[..raw.len()-1], "events").is_none());
        parts[7] = json!("0");
        assert!(key_owner(&model::encode_key(&parts).unwrap(), "events").is_none());
    }

    #[test]
    fn census_requires_exact_pin_roots_horizon_counts_and_sorted_unique_ids() {
        let mut m = Manifest::empty("profile".into());
        m.ordinary_posting_segments = Some(super::super::engine_posting_segments::OrdinarySegments {
            current: Segments::new(7), events: Segments::new(7),
        });
        let root = pages::Root {
            id: 2, digest: [9; 32], count: 3, first: vec![1], last: vec![4], height: 0,
        };
        m.roots.insert("events".into(), Some(root.clone()));
        let hex = |name: &str| owner_digest(name).iter().map(|b| format!("{b:02x}")).collect::<String>();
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
        let mut damaged = artifact.clone();
        damaged["roots"]["events"]["id"] = json!(3);
        assert!(bound(&damaged, &m).is_none());
        for (pointer, replacement) in [
            ("/base_cut", json!(8)), ("/projection_profile_digest", json!("other")),
            ("/row_counts/events", json!(2)), ("/schema", json!("wrong")),
            ("/owner_sha256", json!([])),
            ("/owner_sha256", json!([digests[1], digests[0]])),
            ("/owner_sha256", json!([digests[1], digests[1]])),
            ("/owner_sha256/0", json!(digests[0].to_uppercase())),
        ] {
            let mut variant = artifact.clone();
            *variant.pointer_mut(pointer).unwrap() = replacement;
            assert!(bound(&variant, &m).is_none(), "{pointer}");
        }
        assert!(bind(&serde_json::to_vec(&artifact).unwrap(), &[0;32], &m).is_none());
        assert!(read_protected(Path::new("/tmp/unqualified/native/frozen-ordinary-owner-set.json")).is_none());
    }
}
