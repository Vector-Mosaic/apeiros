//! Current authenticated stable-ID directory for temporal page bodies.
//!
//! The underlying `PageIo` owns the transaction overlay, global allocator and
//! late finalization. Directory pages use that raw IO directly: they authenticate
//! through their own `pages::Root`, and do not recursively index themselves.
//! Temporal bodies are authenticated through this directory. Historical logical
//! pages remain directory members until the temporal owner permits retirement.
//!
//! Pending metadata is capped independently of transaction size. A transaction
//! can flush several directory batches and rewrite a directory path repeatedly;
//! this is not a one-staged-write-per-directory-page guarantee. The underlying
//! overlay coalesces physical writes and owns their spill/storage costs.
//!
//! Every error requires discarding the entire enclosing Store transaction. Only
//! a successful consuming `finish` yields a root suitable for the successor
//! manifest. Dropping this adapter does not flush, publish, commit or roll back.

use crate::pages::{self, PageIo, PageResult};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;

pub const MAX_PENDING_ENTRIES: usize = 256;
const HASH_DOMAIN: &[u8] = b"rhx.temporal-stable-page-directory.v1\0";
type PageDigest = [u8; 32];

#[derive(Clone, Copy)]
struct Pending {
    expected: Option<PageDigest>,
    latest: Option<PageDigest>,
}

pub struct Directory<'a, I: PageIo + ?Sized> {
    io: &'a mut I,
    root: Option<pages::Root>,
    pending: BTreeMap<u64, Pending>,
    poisoned: bool,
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

impl<'a, I: PageIo + ?Sized> Directory<'a, I> {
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
        })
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
        pages::get(self.io, self.root.as_ref(), &id.to_be_bytes())?
            .map(|raw| {
                raw.try_into()
                    .map_err(|_| fail("directory value is not a digest"))
            })
            .transpose()
    }

    fn current_digest(&mut self, id: u64) -> PageResult<Option<PageDigest>> {
        if let Some(pending) = self.pending.get(&id) {
            return Ok(pending.latest);
        }
        self.stored_digest(id)
    }

    fn room_for(&mut self, id: u64) -> PageResult<()> {
        if !self.pending.contains_key(&id) && self.pending.len() == MAX_PENDING_ENTRIES {
            self.flush()?;
        }
        Ok(())
    }

    fn original_digest(&mut self, id: u64) -> PageResult<Option<PageDigest>> {
        if let Some(pending) = self.pending.get(&id) {
            return Ok(pending.expected);
        }
        self.stored_digest(id)
    }

    fn flush(&mut self) -> PageResult<()> {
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
            let next = pages::edit(self.io, self.root.as_ref(), &changes)?;
            self.root = next;
        }
        self.pending.clear();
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
        Ok(raw)
    }

    fn allocate_inner(&mut self) -> PageResult<u64> {
        let id = self.io.allocate()?;
        check_id(id)?;
        if self.pending.contains_key(&id) || self.stored_digest(id)?.is_some() {
            return Err(fail("allocator returned an existing temporal page ID"));
        }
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
        // Always stage the body, including x -> y -> x and retire -> put. The
        // raw overlay must replace any prior body/tombstone for this same ID.
        self.io.put(id, raw)?;
        self.pending.insert(id, Pending { expected, latest });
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
        // Preserve the raw tombstone even when new-page -> retire cancels the
        // directory change. This prevents an orphan body at late finalization.
        self.pending.insert(
            id,
            Pending {
                expected,
                latest: None,
            },
        );
        Ok(())
    }
}

impl<I: PageIo + ?Sized> PageIo for Directory<'_, I> {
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
