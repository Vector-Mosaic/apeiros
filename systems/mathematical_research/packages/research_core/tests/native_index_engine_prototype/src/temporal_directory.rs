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
//! digests, then publish ONE sorted directory edit after temporal ranges settle.
//! Its final edit metadata has the explicit prototype page/byte envelope below;
//! TEMP spill and total process memory remain separately measured costs.
//!
//! Every error requires discarding the entire enclosing Store transaction. Only
//! a successful consuming `finish` yields a root suitable for the successor
//! manifest. Dropping this adapter does not flush, publish, commit or roll back.

use crate::pages::{self, PageIo, PageResult};
use crate::temporal::OwnerKeyIo;
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;

pub const MAX_PENDING_ENTRIES: usize = 256;
const MAX_BATCH_ENTRIES: usize = 1_000_000;
const MAX_BATCH_EDIT_BYTES: usize = 128 * 1024 * 1024;
const HASH_DOMAIN: &[u8] = b"rhx.temporal-stable-page-directory.v1\0";
type PageDigest = [u8; 32];

/// These counters include only the ordinary authenticated directory pages,
/// independently of the temporal bodies they authenticate.
struct DirectoryIo<'a, I: OwnerKeyIo + ?Sized>(&'a mut I);
impl<I: OwnerKeyIo + ?Sized> PageIo for DirectoryIo<'_, I> {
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

impl<'a, I: OwnerKeyIo + ?Sized> Directory<'a, I> {
    pub fn new(io: &'a mut I, root: Option<pages::Root>) -> PageResult<Self> {
        if let Some(root) = &root {
            pages::validate_root(root)?;
            if root.first.len() != 8
                || root.last.len() != 8
                || root.first.as_slice() == [0u8; 8].as_slice()
            {
                return Err(fail("directory root has invalid stable-ID fences"));
            }
        }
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
        let mut changes = Vec::new();
        let mut entries = 0usize;
        let mut bytes = 0usize;
        while let Some((key, raw)) = self.io.batch_seek(b"D", after.as_deref())? {
            entries += 1;
            if key.len() != 9 || entries > MAX_BATCH_ENTRIES {
                return Err(fail(
                    "whole-cut directory exceeds its physical-page envelope",
                ));
            }
            let id = u64::from_be_bytes(key[1..].try_into().unwrap());
            check_id(id)?;
            let pending = Self::decode_pending(&raw)?;
            if pending.expected != pending.latest {
                bytes = bytes
                    .checked_add(std::mem::size_of::<pages::Change>() + 72)
                    .ok_or_else(|| fail("whole-cut directory edit accounting overflow"))?;
                if bytes > MAX_BATCH_EDIT_BYTES {
                    return Err(fail("whole-cut directory exceeds its edit-byte envelope"));
                }
                changes.push(pages::Change {
                    key: id.to_be_bytes().to_vec(),
                    expected: pending.expected.map(|v| v.to_vec()),
                    new: pending.latest.map(|v| v.to_vec()),
                });
            }
            after = Some(key);
        }
        if !changes.is_empty() {
            self.io
                .count("temporal_directory_changed_entries", changes.len() as u64);
            self.io.count("temporal_directory_publications", 1);
            self.root = pages::edit(&mut DirectoryIo(self.io), self.root.as_ref(), &changes)?;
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
