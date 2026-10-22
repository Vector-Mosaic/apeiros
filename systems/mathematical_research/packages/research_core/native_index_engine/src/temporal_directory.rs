//! Current authenticated stable-ID directory for temporal page bodies.
//!
//! The underlying `PageIo` owns the transaction overlay, global allocator and
//! late finalization. Directory pages use that raw IO directly: they authenticate
//! through their own `pages::Root`, and do not recursively index themselves.
//! Temporal bodies are authenticated through this directory. Historical logical
//! pages remain directory members until the temporal owner permits retirement.
//!
//! Ordinary diagnostic writes keep a small bounded pending map. Whole-cut writes
//! use the callback's ordered TEMP scratch for authenticated preimages and final
//! digests, then coalesce their complete ordered delta after temporal ranges
//! settle, using bounded frontiers and a disjoint private draft namespace.
//! Only the final directory root escapes the adapter, inside the caller's one
//! atomic transaction. TEMP spill and total process memory are separate costs.
//!
//! Every error requires discarding the entire enclosing Store transaction. Only
//! a successful consuming `finish` yields a root suitable for the successor
//! manifest. Dropping this adapter does not flush, publish, commit or roll back.

use crate::pages::{self, PageIo, PageResult};
use crate::temporal::OwnerKeyIo;
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;

pub const MAX_PENDING_ENTRIES: usize = 256;
const HASH_DOMAIN: &[u8] = b"rhx.temporal-stable-page-directory.v1\0";
type PageDigest = [u8; 32];

/// These counters include only the ordinary authenticated directory pages,
/// independently of the temporal bodies they authenticate.
struct DirectoryIo<'a, I: OwnerKeyIo + ?Sized>(&'a mut I);
impl<I: OwnerKeyIo + ?Sized> PageIo for DirectoryIo<'_, I> {
    fn page_format(&self) -> pages::PageFormat { self.0.page_format() }
    // Ordinary directory pages use the same callback's physical-page namespace.
    // Temporal body authentication itself remains independent below.
    fn write_cache(&mut self) -> Option<&mut pages::WriteCache> { self.0.write_cache() }
    fn get(&mut self, id: u64) -> PageResult<Vec<u8>> {
        let raw = self.0.get(id)?;
        self.0.count("temporal_directory_node_loads", 1);
        self.0
            .count("temporal_directory_bytes_loaded", raw.len() as u64);
        Ok(raw)
    }
    fn allocate(&mut self) -> PageResult<u64> {
        self.0.allocate()
    }
    fn put(&mut self, id: u64, raw: Vec<u8>) -> PageResult<()> {
        let bytes = raw.len() as u64;
        self.0.put(id, raw)?;
        self.0.count("temporal_directory_node_writes", 1);
        self.0.count("temporal_directory_bytes_written", bytes);
        Ok(())
    }
    fn retire(&mut self, id: u64) -> PageResult<()> {
        self.0.retire(id)?;
        self.0.count("temporal_directory_node_retirements", 1);
        Ok(())
    }
}

// Whole-cut directory mutation borrows a disjoint private draft namespace from
// the existing temporal transaction workspace. It cannot clear original-node,
// window, candidate or directory-change records owned by the surrounding cut.
struct DirectoryEditScratch;
impl DirectoryEditScratch {
    fn key(key: &[u8]) -> PageResult<[u8; 9]> {
        if key.len() != 8 { return Err(fail("directory draft key width differs")); }
        let mut out = [0; 9];
        out[0] = b'X';
        out[1..].copy_from_slice(key);
        Ok(out)
    }
}
impl<'a, I: OwnerKeyIo + ?Sized> pages::EditScratch<DirectoryIo<'a, I>> for DirectoryEditScratch {
    fn get(&mut self, io: &mut DirectoryIo<'a, I>, key: &[u8]) -> PageResult<Option<Vec<u8>>> {
        let value = io.0.batch_get(&Self::key(key)?)?;
        if value.as_ref().is_some_and(|value| value.len() > pages::MAX_EDIT_SCRATCH_BYTES) {
            return Err(fail("directory draft record exceeds its envelope"));
        }
        Ok(value)
    }
    fn put(&mut self, io: &mut DirectoryIo<'a, I>, key: &[u8], value: &[u8]) -> PageResult<()> {
        if value.len() > pages::MAX_EDIT_SCRATCH_BYTES { return Err(fail("directory draft record exceeds its envelope")); }
        io.0.batch_put(&Self::key(key)?, value)
    }
    fn clear(&mut self, io: &mut DirectoryIo<'a, I>) -> PageResult<()> {
        while let Some((key, _)) = io.0.batch_seek(b"X", None)? {
            if key.len() != 9 { return Err(fail("directory draft key width differs")); }
            io.0.batch_remove(&key)?;
        }
        Ok(())
    }
    fn is_empty(&mut self, io: &mut DirectoryIo<'a, I>) -> PageResult<bool> {
        Ok(io.0.batch_seek(b"X", None)?.is_none())
    }
}

#[derive(Clone, Copy)]
struct Pending {
    expected: Option<PageDigest>,
    latest: Option<PageDigest>,
}

pub struct Directory<'a, I: OwnerKeyIo + ?Sized> {
    io: &'a mut I,
    root: Option<pages::Root>,
    pending: BTreeMap<u64, Pending>,
    poisoned: bool,
    batch: bool,
}

fn fail(message: &str) -> String {
    format!("rhx temporal directory: {message}")
}

fn check_id(id: u64) -> PageResult<()> {
    if id == 0 {
        return Err(fail("zero is not a page ID"));
    }
    Ok(())
}

fn digest(id: u64, raw: &[u8]) -> PageDigest {
    let mut hash = Sha256::new();
    hash.update(HASH_DOMAIN);
    hash.update(id.to_be_bytes());
    hash.update(raw);
    hash.finalize().into()
}

/// Read one body through the manifest-authenticated directory. This is a
/// read-only capability: no mutation adapter, scratch or whole-tree traversal.
pub(crate) fn audit_body<I: PageIo + ?Sized>(
    io: &mut I,
    root: Option<&pages::Root>,
    id: u64,
) -> PageResult<Vec<u8>> {
    read_authenticated(io, &root.cloned(), id)
}

#[cfg(test)]
mod audit_probe_tests {
    use super::*;
    #[derive(Default)]
    struct Memory {
        next: u64,
        bodies: BTreeMap<u64, Vec<u8>>,
    }
    impl PageIo for Memory {
        fn get(&mut self, id: u64) -> PageResult<Vec<u8>> {
            self.bodies
                .get(&id)
                .cloned()
                .ok_or_else(|| "missing test page".into())
        }
        fn allocate(&mut self) -> PageResult<u64> {
            self.next += 1;
            Ok(self.next)
        }
        fn put(&mut self, id: u64, raw: Vec<u8>) -> PageResult<()> {
            self.bodies.insert(id, raw);
            Ok(())
        }
        fn retire(&mut self, id: u64) -> PageResult<()> {
            self.bodies.remove(&id);
            Ok(())
        }
    }
    #[test]
    fn read_probe_requires_directory_and_exact_body_authentication() {
        let mut io = Memory::default();
        let id = io.allocate().unwrap();
        let body = b"bounded temporal test body".to_vec();
        io.put(id, body.clone()).unwrap();
        let root = pages::edit(
            &mut io,
            None,
            &[pages::Change {
                key: id.to_be_bytes().to_vec(),
                expected: None,
                new: Some(digest(id, &body).to_vec()),
            }],
        )
        .unwrap()
        .unwrap();
        assert_eq!(audit_body(&mut io, Some(&root), id).unwrap(), body);
        assert!(audit_body(&mut io, None, id).is_err());
        assert!(audit_body(&mut io, Some(&root), 0).is_err());
        let mut wrong = root.clone();
        wrong.digest[0] ^= 1;
        assert!(audit_body(&mut io, Some(&wrong), id).is_err());
        io.bodies.get_mut(&id).unwrap()[0] ^= 1;
        assert!(audit_body(&mut io, Some(&root), id).is_err());
        io.bodies.remove(&id);
        assert!(audit_body(&mut io, Some(&root), id).is_err());
    }
}

fn check_root(root: &Option<pages::Root>) -> PageResult<()> {
    if let Some(root) = root {
        pages::validate_root(root)?;
        if root.first.len() != 8
            || root.last.len() != 8
            || root.first.as_slice() == [0u8; 8].as_slice()
        {
            return Err(fail("directory root has invalid stable-ID fences"));
        }
    }
    Ok(())
}

/// Authenticate one temporal body from a sealed stable-ID directory. Bulk
/// readers need only the ordinary page boundary, not mutable temporal custody.
pub(crate) fn read_authenticated<I: PageIo + ?Sized>(
    io: &mut I,
    root: &Option<pages::Root>,
    id: u64,
) -> PageResult<Vec<u8>> {
    check_id(id)?;
    check_root(root)?;
    let expected: PageDigest = pages::get(io, root.as_ref(), &id.to_be_bytes())?
        .ok_or_else(|| fail("temporal page is absent or retired"))?
        .try_into()
        .map_err(|_| fail("directory value is not a digest"))?;
    let raw = io.get(id)?;
    if raw.len() > pages::MAX_PAGE_BYTES {
        return Err(fail("temporal page exceeds the physical byte limit"));
    }
    if digest(id, &raw) != expected {
        return Err(fail("temporal page digest mismatch"));
    }
    Ok(raw)
}

impl<'a, I: OwnerKeyIo + ?Sized> Directory<'a, I> {
    pub fn new(io: &'a mut I, root: Option<pages::Root>) -> PageResult<Self> {
        check_root(&root)?;
        Ok(Self {
            io,
            root,
            pending: BTreeMap::new(),
            poisoned: false,
            batch: false,
        })
    }

    /// The enclosing whole-cut operation must have cleared its private scratch
    /// before entry and must clear it only AFTER this adapter finishes.
    pub fn new_batch(io: &'a mut I, root: Option<pages::Root>) -> PageResult<Self> {
        let mut result = Self::new(io, root)?;
        if result.io.batch_seek(b"D", None)?.is_some() {
            return Err(fail("whole-cut directory scratch was not cleared"));
        }
        result.batch = true;
        Ok(result)
    }

    fn usable(&self) -> PageResult<()> {
        if self.poisoned {
            return Err(fail("failed adapter requires outer rollback"));
        }
        Ok(())
    }

    fn complete<T>(&mut self, result: PageResult<T>) -> PageResult<T> {
        if result.is_err() {
            self.poisoned = true;
        }
        result
    }

    /// Borrow only for independently owned ordinary trees or immutable blocks.
    /// Do not mutate temporal IDs or this adapter's directory through this path.
    /// The caller must propagate any raw-IO error to the enclosing rollback.
    pub fn raw_io(&mut self) -> PageResult<&mut I> {
        self.usable()?;
        Ok(&mut *self.io)
    }

    /// Number of bounded pending digest records, including cancelled changes.
    pub fn pending_len(&self) -> usize {
        self.pending.len()
    }

    /// Authenticate the current directory mapping, without loading its body.
    /// `None` means authenticated absence (or a staged retirement), never a
    /// missing/corrupt referenced body. Use `PageIo::get` to verify body bytes.
    pub fn entry_digest(&mut self, id: u64) -> PageResult<Option<[u8; 32]>> {
        self.usable()?;
        let result = (|| {
            check_id(id)?;
            self.current_digest(id)
        })();
        self.complete(result)
    }

    fn stored_digest(&mut self, id: u64) -> PageResult<Option<PageDigest>> {
        pages::get(
            &mut DirectoryIo(self.io),
            self.root.as_ref(),
            &id.to_be_bytes(),
        )?
        .map(|raw| {
            raw.try_into()
                .map_err(|_| fail("directory value is not a digest"))
        })
        .transpose()
    }

    fn scratch_key(id: u64) -> [u8; 9] {
        let mut key = [0; 9];
        key[0] = b'D';
        key[1..].copy_from_slice(&id.to_be_bytes());
        key
    }

    fn decode_pending(raw: &[u8]) -> PageResult<Pending> {
        if raw.len() != 66 {
            return Err(fail("whole-cut directory record has invalid length"));
        }
        let part = |raw: &[u8]| -> PageResult<Option<PageDigest>> {
            match raw[0] {
                0 if raw[1..].iter().all(|byte| *byte == 0) => Ok(None),
                1 => Ok(Some(raw[1..].try_into().unwrap())),
                _ => Err(fail("whole-cut directory record is not canonical")),
            }
        };
        Ok(Pending {
            expected: part(&raw[..33])?,
            latest: part(&raw[33..])?,
        })
    }

    fn scratch_pending(&mut self, id: u64) -> PageResult<Option<Pending>> {
        self.io
            .batch_get(&Self::scratch_key(id))?
            .map(|raw| Self::decode_pending(&raw))
            .transpose()
    }

    fn record(&mut self, id: u64, pending: Pending) -> PageResult<()> {
        if !self.batch {
            self.pending.insert(id, pending);
            return Ok(());
        }
        let mut raw = [0u8; 66];
        for (offset, value) in [(0, pending.expected), (33, pending.latest)] {
            if let Some(value) = value {
                raw[offset] = 1;
                raw[offset + 1..offset + 33].copy_from_slice(&value);
            }
        }
        self.io.batch_put(&Self::scratch_key(id), &raw)
    }

    fn current_digest(&mut self, id: u64) -> PageResult<Option<PageDigest>> {
        if self.batch {
            if let Some(pending) = self.scratch_pending(id)? {
                return Ok(pending.latest);
            }
            let stored = self.stored_digest(id)?;
            // Earned from this adapter's immutable predecessor directory root.
            // No other callback may reuse this unauthenticated planning record.
            self.record(
                id,
                Pending {
                    expected: stored,
                    latest: stored,
                },
            )?;
            return Ok(stored);
        }
        if let Some(pending) = self.pending.get(&id) {
            return Ok(pending.latest);
        }
        self.stored_digest(id)
    }

    fn room_for(&mut self, id: u64) -> PageResult<()> {
        if self.batch {
            return Ok(());
        }
        if !self.pending.contains_key(&id) && self.pending.len() == MAX_PENDING_ENTRIES {
            self.flush()?;
        }
        Ok(())
    }

    fn original_digest(&mut self, id: u64) -> PageResult<Option<PageDigest>> {
        if self.batch {
            if let Some(pending) = self.scratch_pending(id)? {
                return Ok(pending.expected);
            }
            return self.current_digest(id);
        }
        if let Some(pending) = self.pending.get(&id) {
            return Ok(pending.expected);
        }
        self.stored_digest(id)
    }

    fn flush(&mut self) -> PageResult<()> {
        if self.batch {
            return self.flush_batch();
        }
        let changes: Vec<_> = self
            .pending
            .iter()
            .filter(|(_, change)| change.expected != change.latest)
            .map(|(id, change)| pages::Change {
                key: id.to_be_bytes().to_vec(),
                expected: change.expected.map(|value| value.to_vec()),
                new: change.latest.map(|value| value.to_vec()),
            })
            .collect();
        if !changes.is_empty() {
            // On failure, edits may already have changed raw staged pages. Keep
            // the old metadata and let the public operation poison this adapter;
            // neither that root nor a retry is valid in the damaged overlay.
            let next = pages::edit(&mut DirectoryIo(self.io), self.root.as_ref(), &changes)?;
            self.root = next;
        }
        self.pending.clear();
        Ok(())
    }

    fn flush_batch(&mut self) -> PageResult<()> {
        let mut after: Option<Vec<u8>> = None;
        let mut changed = 0u64;
        let next = pages::edit_stream(
            &mut DirectoryIo(self.io), &mut DirectoryEditScratch, self.root.as_ref(), |io| {
                while let Some((key, raw)) = io.0.batch_seek(b"D", after.as_deref())? {
                    if key.len() != 9 { return Err(fail("whole-cut directory stable-ID key width differs")); }
                    let id = u64::from_be_bytes(key[1..].try_into().unwrap());
                    check_id(id)?;
                    let pending = Self::decode_pending(&raw)?;
                    after = Some(key);
                    if pending.expected == pending.latest { continue; }
                    changed = changed.checked_add(1).ok_or_else(|| fail("directory change count overflow"))?;
                    return Ok(Some(pages::Change {
                        key: id.to_be_bytes().to_vec(),
                        expected: pending.expected.map(|v| v.to_vec()),
                        new: pending.latest.map(|v| v.to_vec()),
                    }));
                }
                Ok(None)
            },
        )?;
        self.root = next;
        if changed != 0 {
            self.io.count("temporal_directory_changed_entries", changed);
            self.io.count("temporal_directory_coalesced_edits", 1);
            self.io.count("temporal_directory_publications", 1);
        }
        // The sole whole-cut callers clear all scratch immediately after this
        // consuming publication. Do not rewalk every directory record merely
        // to delete it individually before that single transactional DELETE.
        Ok(())
    }

    pub fn finish(mut self) -> PageResult<Option<pages::Root>> {
        self.usable()?;
        let result = self.flush();
        self.complete(result)?;
        Ok(self.root)
    }

    fn get_inner(&mut self, id: u64) -> PageResult<Vec<u8>> {
        check_id(id)?;
        let expected = self
            .current_digest(id)?
            .ok_or_else(|| fail("temporal page is absent or retired"))?;
        let raw = self.io.get(id)?;
        if raw.len() > pages::MAX_PAGE_BYTES {
            return Err(fail("temporal page exceeds the physical byte limit"));
        }
        if digest(id, &raw) != expected {
            return Err(fail("temporal page digest mismatch"));
        }
        self.io.count("temporal_body_authentications", 1);
        self.io
            .count("temporal_body_authenticated_bytes", raw.len() as u64);
        Ok(raw)
    }

    fn allocate_inner(&mut self) -> PageResult<u64> {
        let id = self.io.allocate()?;
        check_id(id)?;
        if self.pending.contains_key(&id) || self.current_digest(id)?.is_some() {
            return Err(fail("allocator returned an existing temporal page ID"));
        }
        self.io.count("temporal_body_allocations", 1);
        // Global uniqueness, including directory/ordinary pages and previously
        // issued-but-unwritten or retired IDs, belongs to the raw allocator.
        // Keeping every issued ID here would make metadata transaction-sized.
        Ok(id)
    }

    fn put_inner(&mut self, id: u64, raw: Vec<u8>) -> PageResult<()> {
        check_id(id)?;
        if raw.len() > pages::MAX_PAGE_BYTES {
            return Err(fail("temporal page exceeds the physical byte limit"));
        }
        self.room_for(id)?;
        let expected = self.original_digest(id)?;
        let latest = Some(digest(id, &raw));
        self.io.count("temporal_body_hash_bytes", raw.len() as u64);
        // Always stage the body, including x -> y -> x and retire -> put. The
        // raw overlay must replace any prior body/tombstone for this same ID.
        self.io.put(id, raw)?;
        self.io.count("temporal_body_puts", 1);
        self.record(id, Pending { expected, latest })?;
        Ok(())
    }

    fn retire_inner(&mut self, id: u64) -> PageResult<()> {
        check_id(id)?;
        self.room_for(id)?;
        if self.current_digest(id)?.is_none() {
            return Err(fail("cannot retire an absent temporal page"));
        }
        let expected = self.original_digest(id)?;
        self.io.retire(id)?;
        self.io.count("temporal_body_retirements", 1);
        if expected.is_none() {
            self.io.count("temporal_same_cut_retirements", 1);
        }
        // Preserve the raw tombstone even when new-page -> retire cancels the
        // directory change. This prevents an orphan body at late finalization.
        self.record(
            id,
            Pending {
                expected,
                latest: None,
            },
        )?;
        Ok(())
    }
}

impl<I: OwnerKeyIo + ?Sized> PageIo for Directory<'_, I> {
    fn page_format(&self) -> pages::PageFormat { self.io.page_format() }
    fn get(&mut self, id: u64) -> PageResult<Vec<u8>> {
        self.usable()?;
        let result = self.get_inner(id);
        self.complete(result)
    }

    fn allocate(&mut self) -> PageResult<u64> {
        self.usable()?;
        let result = self.allocate_inner();
        self.complete(result)
    }

    fn put(&mut self, id: u64, raw: Vec<u8>) -> PageResult<()> {
        self.usable()?;
        let result = self.put_inner(id, raw);
        self.complete(result)
    }

    fn retire(&mut self, id: u64) -> PageResult<()> {
        self.usable()?;
        let result = self.retire_inner(id);
        self.complete(result)
    }
}
