//! Test-only mutable authenticated ordered pages, not a production storage profile.
//!
//! `PageIo` must stage every mutation in the caller's transaction overlay. A failed
//! edit may have staged writes; discard that overlay on error. In particular, do
//! not expose these stable-ID writes to the predecessor view before finalization.
//! Hash verification is selected-path verification: each loaded page and all its
//! embedded child summaries are checked, but unvisited child bodies are not read.
//! The authoritative source relation still needs its independent owner audit.

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::sync::Arc;

#[path = "pages_stream.rs"]
mod stream;
pub use stream::{edit_stream, EditScratch};
pub(crate) use stream::{edit_observed_stream, Assignment};

pub type PageResult<T> = Result<T, String>;
pub type Entry = (Vec<u8>, Vec<u8>);

pub const PAGE_TARGET_BYTES: usize = 16 * 1024;
pub const MAX_PAGE_BYTES: usize = 1024 * 1024;
// Compatibility envelope, not a new scientific ID limit. The incumbent
// 4096-byte compact PageTree charges each complete canonical tuple at least
// once (prefix + suffix). This codec uses <= 2*(JSON tuple bytes - 1): strings
// escape less than JSON and naturals use twice their decimal width plus tags.
// One old routable tuple therefore needs <=8190 bytes. Ordinary maps flatten
// two formerly independent directory/posting tuples, so <=16380 bytes; retain
// four bytes of conservative slack. No field body participates in this bound.
pub const MAX_KEY_BYTES: usize = 4 * 4096;
pub const MAX_BRANCH_CHILD_BYTES: usize = 57 + 2 * MAX_KEY_BYTES;
pub const MAX_VALUE_BYTES: usize = 1_000_000;
pub const MAX_HEIGHT: u8 = 32;
pub const MAX_SCAN_ROWS: usize = 65_536;
pub const MAX_SCAN_BYTES: usize = 16 * 1024 * 1024;
const MAGIC: &[u8; 8] = b"RHXMAP02";
const HASH_DOMAIN: &[u8] = b"rhx.mutable-ordered-page.v2\0";
pub const PAGE_HEADER_BYTES: usize = 22;
const HEADER_BYTES: usize = PAGE_HEADER_BYTES;
const UNDERFULL_BYTES: usize = PAGE_TARGET_BYTES / 3;
const MERGE_BYTES: usize = PAGE_TARGET_BYTES * 4 / 5;

/// Nonempty subtree summary. An empty map is `None`, never a sentinel page.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Root {
    pub id: u64,
    pub digest: [u8; 32],
    pub count: u64,
    pub first: Vec<u8>,
    pub last: Vec<u8>,
    pub height: u8,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Change {
    pub key: Vec<u8>,
    /// `None` requires authenticated absence, not an unconditional upsert.
    pub expected: Option<Vec<u8>>,
    pub new: Option<Vec<u8>>,
}

/// The adapter owns storage/overlay limits and the atomic scientific transaction.
/// `allocate` returns a fresh nonzero ID, never an existing or previously issued
/// ID. `get` reads this view's latest staged value; predecessor reads use a
/// separate view. `retire` removes an ID only from the successor view; its
/// predecessor bytes remain readable until the caller releases that view.
/// `put` and `retire` do not independently commit anything.
pub trait PageIo {
    fn get(&mut self, id: u64) -> PageResult<Vec<u8>>;
    fn allocate(&mut self) -> PageResult<u64>;
    fn put(&mut self, id: u64, raw: Vec<u8>) -> PageResult<()>;
    fn retire(&mut self, id: u64) -> PageResult<()>;
    /// Only an immutable, single-query owner may supply authenticated residency.
    /// Mutable operations use the separate write_cache capability; audits use
    /// the default uncached path.
    fn read_cache(&mut self) -> Option<&mut ReadCache> { None }
    /// ONE callback's mutable overlay, never an audit or immutable read.
    /// The adapter MUST invalidate the ID before every put/retire (including
    /// raw writes outside this module), clear on IO failure, and discard the
    /// cache with that callback. This is not a cross-version trust capability.
    fn write_cache(&mut self) -> Option<&mut WriteCache> { None }
}

#[derive(Clone, Debug, PartialEq, Eq)]
enum Page {
    Leaf(Vec<Entry>),
    Branch { height: u8, children: Vec<Root> },
}

const READ_CACHE_BYTES: usize = 8 * 1024 * 1024;
const READ_CACHE_ITEMS: usize = 1024;

/// Authenticated ordinary pages for ONE immutable held read. The owner must
/// discard this on return/error and never install it on a writer or audit.
/// Whole Root authority is checked on every hit, not merely the physical ID.
#[derive(Default)]
pub struct ReadCache {
    pages: BTreeMap<u64, (Root, Arc<Page>, usize, bool)>,
    order: VecDeque<u64>,
    bytes: usize,
    hits: u64,
    misses: u64,
    evictions: u64,
    peak_bytes: usize,
}
impl ReadCache {
    pub fn clear(&mut self) {
        self.pages.clear(); self.order.clear(); self.bytes = 0;
    }
    pub fn metrics(&self) -> (u64, u64, u64) { (self.hits, self.misses, self.evictions) }
    fn get(&mut self, root: &Root) -> PageResult<Option<Arc<Page>>> {
        let Some((authority, page, _, used)) = self.pages.get_mut(&root.id) else {
            self.misses += 1;
            return Ok(None);
        };
        if authority != root {
            self.clear();
            return Err(fail("cached page differs from its entire child/root summary"));
        }
        *used = true;
        self.hits += 1;
        Ok(Some(page.clone()))
    }
    fn remove(&mut self, id: u64) -> bool {
        if let Some((_, _, charge, _)) = self.pages.remove(&id) {
            self.bytes -= charge;
            self.order.retain(|old| *old != id);
            true
        } else { false }
    }
    fn insert(&mut self, root: &Root, page: &Arc<Page>) {
        let root = root.clone();
        let page = page.clone();
        let root_bytes = |root: &Root| root.first.capacity() + root.last.capacity();
        let payload = match page.as_ref() {
            Page::Leaf(rows) => rows.capacity() * std::mem::size_of::<Entry>()
                + rows.iter().map(|(key, value)| key.capacity() + value.capacity()).sum::<usize>(),
            Page::Branch { children, .. } => children.capacity() * std::mem::size_of::<Root>()
                + children.iter().map(root_bytes).sum::<usize>(),
        };
        // Charge actual owned Vec capacities plus entry/queue/tree storage;
        // this is a charged residency bound, not a process RSS claim.
        let charge = payload + root_bytes(&root)
            + std::mem::size_of::<(u64, (Root, Arc<Page>, usize, bool))>()
            + std::mem::size_of::<Page>() + 2 * std::mem::size_of::<usize>() + 128;
        if charge > READ_CACHE_BYTES || self.pages.contains_key(&root.id) { return; }
        while self.bytes + charge > READ_CACHE_BYTES || self.pages.len() >= READ_CACHE_ITEMS {
            let old = self.order.pop_front().expect("ordinary read cache accounting");
            let entry = self.pages.get_mut(&old).expect("ordinary read cache entry");
            if entry.3 {
                // Bounded second chance keeps frequently read dictionary roots
                // resident without an unbounded hit log or per-hit queue scan.
                entry.3 = false; self.order.push_back(old); continue;
            }
            let (_, _, size, _) = self.pages.remove(&old).unwrap();
            self.bytes -= size; self.evictions += 1;
        }
        self.bytes += charge;
        self.peak_bytes = self.peak_bytes.max(self.bytes);
        self.order.push_back(root.id);
        self.pages.insert(root.id, (root, page, charge, false));
    }
}

/// Authenticated decoded ordinary-page residency for ONE mutable callback.
/// Shared objects are immutable; a mutation takes a private owned copy. The
/// stored authority is the entire current Root, not a stable physical ID alone.
/// Storage/eviction accounting is shared with ReadCache, but the two public
/// capabilities and lifetimes remain distinct. No audit installs either one.
#[derive(Default)]
pub struct WriteCache {
    resident: ReadCache,
    decodes: u64,
    decoded_bytes: u64,
    invalidations: u64,
}
impl WriteCache {
    pub fn clear(&mut self) { self.resident.clear(); }
    pub fn invalidate(&mut self, id: u64) {
        if self.resident.remove(id) { self.invalidations += 1; }
    }
    pub fn metrics(&self) -> [(&'static str, u64); 7] {
        [("ordinary_write_page_cache_hits", self.resident.hits),
         ("ordinary_write_page_cache_misses", self.resident.misses),
         ("ordinary_write_page_cache_evictions", self.resident.evictions),
         ("ordinary_write_page_cache_invalidations", self.invalidations),
         ("ordinary_write_page_decodes", self.decodes),
         ("ordinary_write_page_decoded_bytes", self.decoded_bytes),
         ("ordinary_write_page_cache_peak_bytes", self.resident.peak_bytes as u64)]
    }
}

fn fail(message: &str) -> String {
    format!("rhx pages: {message}")
}

fn check_key(key: &[u8]) -> PageResult<()> {
    if key.len() > MAX_KEY_BYTES {
        return Err(fail("key exceeds the derived incumbent-routing envelope"));
    }
    Ok(())
}

fn check_value(value: &[u8]) -> PageResult<()> {
    if value.len() > MAX_VALUE_BYTES {
        return Err(fail("value exceeds the explicit prototype limit"));
    }
    Ok(())
}

pub fn validate_root(root: &Root) -> PageResult<()> {
    check_key(&root.first)?;
    check_key(&root.last)?;
    if root.id == 0 || root.count == 0 || root.height > MAX_HEIGHT {
        return Err(fail("invalid root ID, count or height"));
    }
    if root.first > root.last || (root.count == 1 && root.first != root.last) {
        return Err(fail("invalid root fences"));
    }
    if root.count > 1 && root.first == root.last {
        return Err(fail("multiple rows cannot have equal outer fences"));
    }
    Ok(())
}

fn validate_page(page: &Page) -> PageResult<(u8, u64, &[u8], &[u8])> {
    match page {
        Page::Leaf(rows) => {
            if rows.is_empty() {
                return Err(fail("empty leaf must be removed"));
            }
            for (i, (key, value)) in rows.iter().enumerate() {
                check_key(key)?;
                check_value(value)?;
                if i > 0 && rows[i - 1].0 >= *key {
                    return Err(fail("leaf keys are not strictly ordered"));
                }
            }
            Ok((0, rows.len() as u64, &rows[0].0, &rows[rows.len() - 1].0))
        }
        Page::Branch { height, children } => {
            if *height == 0 || *height > MAX_HEIGHT || children.is_empty() {
                return Err(fail("invalid branch height or empty branch"));
            }
            let mut count = 0u64;
            let mut ids = BTreeSet::new();
            for (i, child) in children.iter().enumerate() {
                validate_root(child)?;
                if child.height + 1 != *height || !ids.insert(child.id) {
                    return Err(fail("uneven branch height or repeated child ID"));
                }
                if i > 0 && children[i - 1].last >= child.first {
                    return Err(fail("branch child ranges overlap or are unordered"));
                }
                count = count.checked_add(child.count).ok_or_else(|| fail("count overflow"))?;
            }
            Ok((*height, count, &children[0].first, &children[children.len() - 1].last))
        }
    }
}

fn append_bytes(raw: &mut Vec<u8>, bytes: &[u8]) {
    raw.extend_from_slice(&(bytes.len() as u32).to_le_bytes());
    raw.extend_from_slice(bytes);
}

/// A small ordinary page keeps the unchanged target. A singleton leaf or an
/// indivisible group of <=3 branch children may exceed it, never the hard cap.
/// A unary branch is only an intermediate online underflow; bulk never emits
/// one and completed online roots collapse/repair it. Wide fences cannot force
/// an endless level of one-child pages: every split of >=4 children keeps >=2.
fn page_size_allowed(bytes: usize, entries: usize, leaf: bool) -> bool {
    bytes <= MAX_PAGE_BYTES && (bytes <= PAGE_TARGET_BYTES
        || if leaf { entries == 1 } else { (1..=3).contains(&entries) })
}

pub fn bulk_branch_size_allowed(bytes: usize, children: usize) -> bool {
    children >= 2 && page_size_allowed(bytes, children, false)
}

fn encode(id: u64, page: &Page) -> PageResult<(Vec<u8>, Root)> {
    if id == 0 {
        return Err(fail("zero page ID"));
    }
    let (height, count, first, last) = validate_page(page)?;
    let mut raw = Vec::with_capacity(PAGE_TARGET_BYTES);
    raw.extend_from_slice(MAGIC);
    raw.extend_from_slice(&id.to_le_bytes());
    raw.push(if height == 0 { 0 } else { 1 });
    raw.push(height);
    match page {
        Page::Leaf(rows) => {
            let length = u32::try_from(rows.len()).map_err(|_| fail("too many leaf entries"))?;
            raw.extend_from_slice(&length.to_le_bytes());
            for (key, value) in rows {
                append_bytes(&mut raw, key);
                append_bytes(&mut raw, value);
            }
        }
        Page::Branch { children, .. } => {
            let length = u32::try_from(children.len()).map_err(|_| fail("too many child entries"))?;
            raw.extend_from_slice(&length.to_le_bytes());
            for child in children {
                raw.extend_from_slice(&child.id.to_le_bytes());
                raw.extend_from_slice(&child.digest);
                raw.extend_from_slice(&child.count.to_le_bytes());
                raw.push(child.height);
                append_bytes(&mut raw, &child.first);
                append_bytes(&mut raw, &child.last);
            }
        }
    }
    if raw.len() > MAX_PAGE_BYTES {
        return Err(fail("encoded page exceeds the hard one-MiB limit"));
    }
    let (entries, leaf) = match page {
        Page::Leaf(rows) => (rows.len(), true),
        Page::Branch { children, .. } => (children.len(), false),
    };
    if !page_size_allowed(raw.len(), entries, leaf) {
        return Err(fail("page exceeds its target/indivisible-group envelope"));
    }
    let root = Root {
        id, digest: digest(&raw), count, first: first.to_vec(), last: last.to_vec(), height,
    };
    Ok((raw, root))
}

struct Decoder<'a> {
    raw: &'a [u8],
    offset: usize,
}

impl<'a> Decoder<'a> {
    fn take(&mut self, size: usize) -> PageResult<&'a [u8]> {
        let end = self.offset.checked_add(size).ok_or_else(|| fail("decode length overflow"))?;
        let part = self.raw.get(self.offset..end).ok_or_else(|| fail("truncated page"))?;
        self.offset = end;
        Ok(part)
    }

    fn byte(&mut self) -> PageResult<u8> {
        Ok(self.take(1)?[0])
    }

    fn u32(&mut self) -> PageResult<u32> {
        Ok(u32::from_le_bytes(self.take(4)?.try_into().map_err(|_| fail("u32 decode"))?))
    }

    fn u64(&mut self) -> PageResult<u64> {
        Ok(u64::from_le_bytes(self.take(8)?.try_into().map_err(|_| fail("u64 decode"))?))
    }

    fn bytes(&mut self, maximum: usize) -> PageResult<Vec<u8>> {
        let size = self.u32()? as usize;
        if size > maximum {
            return Err(fail("encoded field exceeds prototype limit"));
        }
        Ok(self.take(size)?.to_vec())
    }
}

fn decode(id: u64, raw: &[u8]) -> PageResult<(Page, Root)> {
    if raw.len() < HEADER_BYTES || raw.len() > MAX_PAGE_BYTES {
        return Err(fail("invalid encoded page length"));
    }
    let mut d = Decoder { raw, offset: 0 };
    if d.take(8)? != MAGIC || d.u64()? != id || id == 0 {
        return Err(fail("page magic or bound ID mismatch"));
    }
    let kind = d.byte()?;
    let height = d.byte()?;
    let length = d.u32()? as usize;
    if length == 0 || length > (raw.len() - HEADER_BYTES) / 8 {
        return Err(fail("invalid encoded entry count"));
    }
    let page = match kind {
        0 if height == 0 => {
            let mut rows = Vec::with_capacity(length);
            for _ in 0..length {
                rows.push((d.bytes(MAX_KEY_BYTES)?, d.bytes(MAX_VALUE_BYTES)?));
            }
            Page::Leaf(rows)
        }
        1 if height > 0 && height <= MAX_HEIGHT => {
            if length > (raw.len() - HEADER_BYTES) / 57 {
                return Err(fail("invalid branch entry count"));
            }
            let mut children = Vec::with_capacity(length);
            for _ in 0..length {
                children.push(Root {
                    id: d.u64()?,
                    digest: d.take(32)?.try_into().map_err(|_| fail("digest decode"))?,
                    count: d.u64()?,
                    height: d.byte()?,
                    first: d.bytes(MAX_KEY_BYTES)?,
                    last: d.bytes(MAX_KEY_BYTES)?,
                });
            }
            Page::Branch { height, children }
        }
        _ => return Err(fail("unknown page kind or inconsistent height")),
    };
    if d.offset != raw.len() {
        return Err(fail("trailing page bytes"));
    }
    let (height, count, first, last) = validate_page(&page)?;
    if !page_size_allowed(raw.len(), length, kind == 0) {
        return Err(fail("page exceeds its target/indivisible-group envelope"));
    }
    let root = Root {
        id, digest: digest(raw), count, first: first.to_vec(), last: last.to_vec(), height,
    };
    Ok((page, root))
}

fn digest(raw: &[u8]) -> [u8; 32] {
    let mut hash = Sha256::new();
    hash.update(HASH_DOMAIN);
    hash.update(raw);
    hash.finalize().into()
}

fn load_shared<I: PageIo + ?Sized>(io: &mut I, root: &Root) -> PageResult<Arc<Page>> {
    let result = (|| {
    validate_root(root)?;
    if let Some(cache) = io.read_cache() {
        if let Some(page) = cache.get(root)? { return Ok(page); }
    }
    if let Some(cache) = io.write_cache() {
        if let Some(page) = cache.resident.get(root)? { return Ok(page); }
    }
    let raw = io.get(root.id)?;
    if let Some(cache) = io.write_cache() {
        cache.decodes += 1;
        cache.decoded_bytes += raw.len() as u64;
    }
    // The decoder bounds, parses and validates this body once, derives its
    // summary from that validation, and hashes the exact supplied bytes once.
    // No persistent "already trusted" flag can bypass a later body's checks.
    let (page, actual) = decode(root.id, &raw)?;
    if actual != *root {
        return Err(fail("loaded page differs from its entire child/root summary"));
    }
    if let Page::Branch { children, .. } = &page {
        if children.iter().any(|child| child.id == root.id) {
            return Err(fail("self-referencing branch"));
        }
    }
    let page = Arc::new(page);
    if let Some(cache) = io.read_cache() { cache.insert(root, &page); }
    if let Some(cache) = io.write_cache() { cache.resident.insert(root, &page); }
    Ok(page)
    })();
    if result.is_err() {
        if let Some(cache) = io.read_cache() { cache.clear(); }
        if let Some(cache) = io.write_cache() { cache.clear(); }
    }
    result
}

// Editing needs owned mutable vectors; ordinary reads below keep the shared
// authenticated object and copy only the selected return rows, not whole pages.
fn load<I: PageIo + ?Sized>(io: &mut I, root: &Root) -> PageResult<Page> {
    Ok(Arc::unwrap_or_clone(load_shared(io, root)?))
}

/// One authenticated physical page for a resumable graph walk. This does not
/// traverse children or weaken the ordinary page decoder/summary checks.
pub enum AuditProbe {
    Leaf(Vec<Entry>),
    Branch { height: u8, children: Vec<Root> },
}

pub fn audit_probe<I: PageIo + ?Sized>(io: &mut I, root: &Root) -> PageResult<AuditProbe> {
    Ok(match load(io, root)? {
        Page::Leaf(rows) => AuditProbe::Leaf(rows),
        Page::Branch { height, children } => AuditProbe::Branch { height, children },
    })
}

/// Conversion/qualification traversal, never an ordinary save prerequisite.
/// The caller shares `visited` across roles, so aliases as well as cycles fail.
/// Rows are delivered in their actual complete order, not point-checked against
/// an expected list. The external scientific oracle still owns relation truth.
pub fn audit<I: PageIo + ?Sized, F>(io: &mut I, root: Option<&Root>,
    visited: &mut BTreeSet<u64>, max_pages: usize, row: &mut F) -> PageResult<u64>
where F: FnMut(&[u8], &[u8]) -> PageResult<()> {
    let Some(root) = root else { return Ok(0); };
    if visited.len() >= max_pages { return Err(fail("complete audit exceeds its explicit page envelope")); }
    if !visited.insert(root.id) { return Err(fail("complete audit encountered a repeated page ID")); }
    let page = load(io, root)?;
    let count = match page {
        Page::Leaf(rows) => {
            for (key, value) in &rows { row(key, value)?; }
            rows.len() as u64
        },
        Page::Branch { children, .. } => {
            let mut count = 0u64;
            for child in &children {
                count = count.checked_add(audit(io, Some(child), visited, max_pages, row)?)
                    .ok_or_else(|| fail("audit row count overflow"))?;
            }
            count
        },
    };
    if count != root.count { return Err(fail("complete audit row count differs from authenticated summary")); }
    Ok(count)
}

/// Exact read. An out-of-range miss still authenticates the supplied root page.
pub fn get<I: PageIo + ?Sized>(io: &mut I, root: Option<&Root>, key: &[u8]) -> PageResult<Option<Vec<u8>>> {
    check_key(key)?;
    let Some(root) = root else { return Ok(None) };
    let page = load_shared(io, root)?;
    if key < root.first.as_slice() || key > root.last.as_slice() {
        return Ok(None);
    }
    match page.as_ref() {
        Page::Leaf(rows) => Ok(rows.binary_search_by(|row| row.0.as_slice().cmp(key)).ok().map(|i| rows[i].1.clone())),
        Page::Branch { children, .. } => {
            let i = children.partition_point(|child| child.last.as_slice() < key);
            let child = &children[i];
            if key < child.first.as_slice() {
                return Ok(None);
            }
            get(io, Some(child), key)
        }
    }
}

fn visit_keys_page<I: PageIo + ?Sized, F>(
    io: &mut I,
    root: &Root,
    keys: &[&[u8]],
    visit: &mut F,
) -> PageResult<()>
where
    F: FnMut(&[u8], Option<&[u8]>) -> PageResult<()>,
{
    match load_shared(io, root)?.as_ref() {
        Page::Leaf(rows) => {
            let mut at = 0;
            for key in keys {
                while at < rows.len() && rows[at].0.as_slice() < *key {
                    at += 1;
                }
                let value = rows
                    .get(at)
                    .filter(|row| row.0.as_slice() == *key)
                    .map(|row| row.1.as_slice());
                visit(key, value)?;
            }
        }
        Page::Branch { children, .. } => {
            let mut start = 0;
            for child in children {
                // The authenticated parent's disjoint fences prove these gaps;
                // no child body is needed for a key outside its complete range.
                let first =
                    start + keys[start..].partition_point(|key| *key < child.first.as_slice());
                for key in &keys[start..first] {
                    visit(key, None)?;
                }
                let end =
                    first + keys[first..].partition_point(|key| *key <= child.last.as_slice());
                if first < end {
                    visit_keys_page(io, child, &keys[first..end], visit)?;
                }
                start = end;
                if start == keys.len() {
                    break;
                }
            }
            for key in &keys[start..] {
                visit(key, None)?;
            }
        }
    }
    Ok(())
}

/// Exact selected-key traversal in strictly increasing order, including misses.
/// All keys are checked before any read or callback. Each selected page is
/// authenticated once; even all-miss selections load the root. Empty selections
/// perform no reads. Callback bytes are borrowed only for that invocation, and
/// an error stops traversal after any callbacks already delivered.
pub fn visit_keys<I: PageIo + ?Sized, F>(
    io: &mut I,
    root: Option<&Root>,
    keys: &[&[u8]],
    visit: &mut F,
) -> PageResult<()>
where
    F: FnMut(&[u8], Option<&[u8]>) -> PageResult<()>,
{
    for (i, key) in keys.iter().enumerate() {
        check_key(key)?;
        if i > 0 && keys[i - 1] >= *key {
            return Err(fail("selected keys must be unique and strictly ordered"));
        }
    }
    if keys.is_empty() {
        return Ok(());
    }
    if let Some(root) = root {
        visit_keys_page(io, root, keys, visit)?;
    } else {
        for key in keys {
            visit(key, None)?;
        }
    }
    Ok(())
}

/// Lower-bound seek, or upper-bound seek when `reverse`; `strict` excludes an
/// equal bound. A missing bound seeks the first/last entry. No whole-map sort.
pub fn seek<I: PageIo + ?Sized>(
    io: &mut I,
    root: Option<&Root>,
    bound: Option<&[u8]>,
    reverse: bool,
    strict: bool,
) -> PageResult<Option<Entry>> {
    if let Some(key) = bound { check_key(key)?; }
    let Some(root) = root else { return Ok(None) };
    let page = load_shared(io, root)?;
    match page.as_ref() {
        Page::Leaf(rows) => {
            let index = match bound {
                None => if reverse { rows.len() - 1 } else { 0 },
                Some(key) if reverse => {
                    let end = rows.partition_point(|row| row.0.as_slice() < key || (!strict && row.0.as_slice() == key));
                    if end == 0 { return Ok(None); }
                    end - 1
                }
                Some(key) => {
                    let start = rows.partition_point(|row| row.0.as_slice() < key || (strict && row.0.as_slice() == key));
                    if start == rows.len() { return Ok(None); }
                    start
                }
            };
            Ok(Some(rows[index].clone()))
        }
        Page::Branch { children, .. } => {
            if reverse {
                for child in children.iter().rev() {
                    if bound.is_some_and(|key| child.first.as_slice() > key || (strict && child.first.as_slice() == key)) { continue; }
                    if let Some(row) = seek(io, Some(child), bound, reverse, strict)? { return Ok(Some(row)); }
                }
            } else {
                for child in children {
                    if bound.is_some_and(|key| child.last.as_slice() < key || (strict && child.last.as_slice() == key)) { continue; }
                    if let Some(row) = seek(io, Some(child), bound, reverse, strict)? { return Ok(Some(row)); }
                }
            }
            Ok(None)
        }
    }
}

fn intersects(root: &Root, lower: Option<&[u8]>, upper: Option<&[u8]>, after: Option<&[u8]>) -> bool {
    !lower.is_some_and(|key| root.last.as_slice() < key)
        && !upper.is_some_and(|key| root.first.as_slice() >= key)
        && !after.is_some_and(|key| root.last.as_slice() <= key)
}

fn scan_page<I: PageIo + ?Sized>(
    io: &mut I, root: &Root, lower: Option<&[u8]>, upper: Option<&[u8]>,
    after: Option<&[u8]>, limit: usize, bytes: &mut usize, output: &mut Vec<Entry>,
) -> PageResult<()> {
    let page = load_shared(io, root)?;
    if !intersects(root, lower, upper, after) { return Ok(()); }
    match page.as_ref() {
        Page::Leaf(rows) => {
            for (key, value) in rows {
                if lower.is_some_and(|x| key.as_slice() < x) || after.is_some_and(|x| key.as_slice() <= x) { continue; }
                if upper.is_some_and(|x| key.as_slice() >= x) { break; }
                *bytes = bytes.checked_add(key.len() + value.len()).ok_or_else(|| fail("scan size overflow"))?;
                if *bytes > MAX_SCAN_BYTES { return Err(fail("scan result exceeds the explicit 16-MiB limit")); }
                output.push((key.clone(), value.clone()));
                if output.len() == limit { break; }
            }
        }
        Page::Branch { children, .. } => {
            for child in children {
                if intersects(child, lower, upper, after) {
                    scan_page(io, child, lower, upper, after, limit, bytes, output)?;
                    if output.len() == limit { break; }
                }
            }
        }
    }
    Ok(())
}

/// Ordered bounded range, lower inclusive, upper exclusive, and `after` strict.
/// The caller requests one lookahead row when it needs an exhaustion/cursor bit.
/// Over-limit requests/results fail explicitly; no silent byte truncation.
/// A zero-limit request does not read/authenticate pages and proves no absence.
pub fn scan<I: PageIo + ?Sized>(
    io: &mut I, root: Option<&Root>, lower: Option<&[u8]>, upper: Option<&[u8]>,
    after: Option<&[u8]>, limit: usize,
) -> PageResult<Vec<Entry>> {
    for key in [lower, upper, after].into_iter().flatten() { check_key(key)?; }
    if limit > MAX_SCAN_ROWS { return Err(fail("scan row limit exceeds prototype envelope")); }
    if lower.zip(upper).is_some_and(|(a, b)| a > b) { return Err(fail("inverted scan bounds")); }
    let mut output = Vec::new();
    if limit == 0 { return Ok(output); }
    let mut bytes = 0;
    if let Some(root) = root { scan_page(io, root, lower, upper, after, limit, &mut bytes, &mut output)?; }
    Ok(output)
}

/// Authenticated forward export with caller-owned row/byte budget. Returning
/// false from `emit` stops before that row; true return means actual exhaustion.
/// Every intersecting page is loaded once in this invocation, not once per row.
pub fn visit_after<I:PageIo+?Sized,F:FnMut(&[u8],&[u8])->PageResult<bool>>(
    io:&mut I,root:Option<&Root>,after:Option<&[u8]>,emit:&mut F,
)->PageResult<bool> {
    if let Some(after)=after{check_key(after)?;}
    let Some(root)=root else{return Ok(true);};
    if after.is_some_and(|after|root.last.as_slice()<=after){return Ok(true);}
    match load_shared(io,root)?.as_ref() {
        Page::Leaf(rows)=>{
            for(key,value)in rows {
                if after.is_some_and(|after|key.as_slice()<=after){continue;}
                if !emit(key,value)?{return Ok(false);}
            }
        },
        Page::Branch{children,..}=>{
            for child in children {
                if !visit_after(io,Some(child),after,emit)?{return Ok(false);}
            }
        },
    }Ok(true)
}

fn row_size(row: &Entry) -> usize { 8 + row.0.len() + row.1.len() }
fn child_size(child: &Root) -> usize { 57 + child.first.len() + child.last.len() }

/// Checked encoded contribution, excluding the page header. The bulk assembler
/// uses these same codec sizes to bound its pending page, not a row-count guess.
pub fn bulk_leaf_entry_bytes(row: &Entry) -> PageResult<usize> {
    check_key(&row.0)?;
    check_value(&row.1)?;
    Ok(row_size(row))
}

pub fn bulk_child_bytes(child: &Root) -> PageResult<usize> {
    validate_root(child)?;
    Ok(child_size(child))
}

/// Write one already sorted, completed bulk leaf through the ordinary codec.
/// This does not execute an incremental edit or read an existing tree. Allocation
/// and output belong to the caller's bounded transaction together with its resume
/// cursor; on any error the caller discards the whole transaction.
pub fn bulk_leaf<I: PageIo + ?Sized>(io: &mut I, rows: Vec<Entry>) -> PageResult<Root> {
    let bytes = rows.iter().try_fold(HEADER_BYTES, |bytes, row| {
        bytes.checked_add(bulk_leaf_entry_bytes(row)?).ok_or_else(|| fail("bulk leaf size overflow"))
    })?;
    if bytes > MAX_PAGE_BYTES || (bytes > PAGE_TARGET_BYTES && rows.len() != 1) {
        return Err(fail("bulk leaf exceeds its page envelope"));
    }
    let page = Page::Leaf(rows);
    validate_page(&page)?;
    let id = io.allocate()?;
    let (raw, root) = encode(id, &page)?;
    io.put(id, raw)?;
    Ok(root)
}

/// Write one completed branch. Bulk construction never manufactures unary
/// branches: an entire level containing one subtree promotes that subtree.
pub fn bulk_branch<I: PageIo + ?Sized>(io: &mut I, children: Vec<Root>) -> PageResult<Root> {
    if children.len() < 2 { return Err(fail("bulk branch needs at least two children")); }
    let bytes = children.iter().try_fold(HEADER_BYTES, |bytes, child| {
        bytes.checked_add(bulk_child_bytes(child)?).ok_or_else(|| fail("bulk branch size overflow"))
    })?;
    if !bulk_branch_size_allowed(bytes, children.len()) { return Err(fail("bulk branch exceeds physical envelope")); }
    let height = children[0].height.checked_add(1).ok_or_else(|| fail("bulk branch height overflow"))?;
    let page = Page::Branch { height, children };
    validate_page(&page)?;
    let id = io.allocate()?;
    let (raw, root) = encode(id, &page)?;
    io.put(id, raw)?;
    Ok(root)
}

/// Deterministic recursive byte-balanced packing. All item sizes are bounded
/// before entry; each split minimizes the encoded-byte imbalance (lower index
/// wins a tie). This preserves row order rather than sorting whole query output.
fn partition(sizes: &[usize], leaf: bool) -> PageResult<Vec<(usize, usize)>> {
    let mut prefix = Vec::with_capacity(sizes.len() + 1);
    prefix.push(0usize);
    for size in sizes {
        prefix.push(prefix.last().unwrap().checked_add(*size).ok_or_else(|| fail("partition size overflow"))?);
    }
    fn visit(prefix: &[usize], lo: usize, hi: usize, leaf: bool, groups: &mut Vec<(usize, usize)>) {
        if hi == lo { return; }
        let minimum = if leaf { 1 } else { 2 };
        if hi - lo < 2 * minimum || HEADER_BYTES + prefix[hi] - prefix[lo] <= PAGE_TARGET_BYTES {
            groups.push((lo, hi));
            return;
        }
        let total = prefix[hi] - prefix[lo];
        let target = prefix[lo] + total / 2;
        let mut cut = prefix[lo + 1..hi].partition_point(|x| *x < target) + lo + 1;
        cut = cut.clamp(lo + minimum, hi - minimum);
        if cut > lo + minimum {
            let current = (prefix[cut] - prefix[lo]).abs_diff(prefix[hi] - prefix[cut]);
            let previous = (prefix[cut - 1] - prefix[lo]).abs_diff(prefix[hi] - prefix[cut - 1]);
            if previous <= current { cut -= 1; }
        }
        visit(prefix, lo, cut, leaf, groups);
        visit(prefix, cut, hi, leaf, groups);
    }
    let mut groups = Vec::new();
    visit(&prefix, 0, sizes.len(), leaf, &mut groups);
    if groups.iter().any(|&(lo, hi)| !page_size_allowed(HEADER_BYTES + prefix[hi] - prefix[lo], hi - lo, leaf)) {
        return Err(fail("partition contains an over-limit indivisible group"));
    }
    Ok(groups)
}

#[derive(Default)]
struct EditState {
    // Only changed nodes in this call enter this set. A marker survives a
    // temporarily unary parent until an ancestor merge provides a neighbour.
    underfull: BTreeSet<u64>,
}

fn write<I: PageIo + ?Sized>(io: &mut I, id: u64, page: Page, state: &mut EditState) -> PageResult<Root> {
    let (raw, root) = encode(id, &page)?;
    let underfull = raw.len() < UNDERFULL_BYTES
        || matches!(&page, Page::Branch { children, .. } if children.len() == 1);
    if underfull { state.underfull.insert(id); }
    else { state.underfull.remove(&id); }
    io.put(id, raw)?;
    Ok(root)
}

fn retire<I: PageIo + ?Sized>(io: &mut I, id: u64, state: &mut EditState) -> PageResult<()> {
    io.retire(id)?;
    state.underfull.remove(&id);
    Ok(())
}

fn next_id<I: PageIo + ?Sized>(io: &mut I, old: Option<u64>, i: usize) -> PageResult<u64> {
    if i == 0 {
        if let Some(id) = old { return Ok(id); }
    }
    let id = io.allocate()?;
    if id == 0 || old == Some(id) { return Err(fail("allocator returned a non-fresh ID")); }
    Ok(id)
}

fn write_leaves<I: PageIo + ?Sized>(io: &mut I, old: Option<u64>, rows: Vec<Entry>, state: &mut EditState) -> PageResult<Vec<Root>> {
    if rows.is_empty() {
        if let Some(id) = old { retire(io, id, state)?; }
        return Ok(Vec::new());
    }
    let groups = partition(&rows.iter().map(row_size).collect::<Vec<_>>(), true)?;
    let mut roots = Vec::with_capacity(groups.len());
    let mut rows = rows.into_iter();
    for (i, (lo, hi)) in groups.into_iter().enumerate() {
        let id = next_id(io, old, i)?;
        roots.push(write(io, id, Page::Leaf(rows.by_ref().take(hi - lo).collect()), state)?);
    }
    Ok(roots)
}

fn write_branches<I: PageIo + ?Sized>(io: &mut I, old: Option<u64>, height: u8, children: Vec<Root>, state: &mut EditState) -> PageResult<Vec<Root>> {
    if children.is_empty() {
        if let Some(id) = old { retire(io, id, state)?; }
        return Ok(Vec::new());
    }
    let groups = partition(&children.iter().map(child_size).collect::<Vec<_>>(), false)?;
    let mut roots = Vec::with_capacity(groups.len());
    let mut children = children.into_iter();
    for (i, (lo, hi)) in groups.into_iter().enumerate() {
        let id = next_id(io, old, i)?;
        roots.push(write(io, id, Page::Branch { height, children: children.by_ref().take(hi - lo).collect() }, state)?);
    }
    Ok(roots)
}

/// Leave headroom after merging to avoid merge/split ping-pong near the target.
/// Prefer one or two pages. Repairing descendant boundaries can enlarge branch
/// fences; only that case may need additional local splits of this same pair.
/// An oversized singleton leaf is indivisible, not an underflow failure.
fn pair_groups(sizes: &[usize], leaf: bool) -> PageResult<Vec<(usize, usize)>> {
    if sizes.is_empty() { return Err(fail("cannot balance an empty pair")); }
    let total = sizes.iter().try_fold(0usize, |sum, size| sum.checked_add(*size))
        .ok_or_else(|| fail("pair size overflow"))?;
    let cannot_split = if leaf { sizes.len() < 2 } else { sizes.len() < 4 };
    if HEADER_BYTES + total <= MERGE_BYTES || (cannot_split && page_size_allowed(HEADER_BYTES + total, sizes.len(), leaf)) {
        return Ok(vec![(0, sizes.len())]);
    }
    let mut left = 0usize;
    let mut best: Option<(usize, usize)> = None;
    for cut in 1..sizes.len() {
        left += sizes[cut - 1];
        let left_size = HEADER_BYTES + left;
        let right_size = HEADER_BYTES + total - left;
        let left_ok = page_size_allowed(left_size, cut, leaf);
        let right_ok = page_size_allowed(right_size, sizes.len() - cut, leaf);
        // Rare wide-fence branches may exceed target with only 2/3 references;
        // every actual split still gives both sides at least two children.
        if !left_ok || !right_ok || (!leaf && (cut < 2 || sizes.len() - cut < 2)) { continue; }
        let difference = left_size.abs_diff(right_size);
        if best.is_none_or(|(_, prior)| difference < prior) { best = Some((cut, difference)); }
    }
    if let Some((cut, _)) = best { return Ok(vec![(0, cut), (cut, sizes.len())]); }
    if leaf { return Err(fail("no legal two-page leaf balance")); }
    partition(sizes, false)
}

fn balance_pair<I: PageIo + ?Sized>(
    io: &mut I, left: &Root, right: &Root, state: &mut EditState,
) -> PageResult<Vec<Root>> {
    if left.height != right.height || left.last >= right.first || left.id == right.id {
        return Err(fail("invalid sibling pair"));
    }
    let left_page = load(io, left)?;
    let right_page = load(io, right)?;
    let pages = match (left_page, right_page) {
        (Page::Leaf(mut a), Page::Leaf(b)) => {
            let old_cut = a.len();
            a.extend(b);
            let groups = pair_groups(&a.iter().map(row_size).collect::<Vec<_>>(), true)?;
            if groups.len() == 2 && groups[0].1 == old_cut {
                return Ok(vec![left.clone(), right.clone()]);
            }
            let mut rows = a.into_iter();
            groups.into_iter().map(|(lo, hi)| Page::Leaf(rows.by_ref().take(hi - lo).collect())).collect::<Vec<_>>()
        }
        (Page::Branch { height, children: mut a }, Page::Branch { children: b, .. }) => {
            let old_cut = a.len();
            a.extend(b);
            // A changed unary descendant may only now have a sibling. Repair
            // this call's marked descendants, not every descendant in the map.
            let (a, descendants_changed) = rebalance_children(io, a, state)?;
            let groups = pair_groups(&a.iter().map(child_size).collect::<Vec<_>>(), false)?;
            if groups.len() == 2 && groups[0].1 == old_cut && !descendants_changed {
                // The concatenated entries are unchanged, so this cut is full
                // page equality, including every descendant digest.
                return Ok(vec![left.clone(), right.clone()]);
            }
            let mut children = a.into_iter();
            groups.into_iter().map(|(lo, hi)| Page::Branch {
                height, children: children.by_ref().take(hi - lo).collect(),
            }).collect::<Vec<_>>()
        }
        _ => return Err(fail("sibling page kinds differ")),
    };
    let mut roots = Vec::with_capacity(pages.len());
    for (i, page) in pages.into_iter().enumerate() {
        let id = match i { 0 => left.id, 1 => right.id, _ => next_id(io, None, i)? };
        roots.push(write(io, id, page, state)?);
    }
    if roots.len() == 1 {
        retire(io, right.id, state)?;
    }
    Ok(roots)
}

/// Work is confined to changed underflows and adjacent siblings at the touched
/// parent. Each merge decreases its child count. A redistribution is
/// settled once per invocation, preventing ping-pong for indivisible entries.
/// Descendant recursion only follows this call's unresolved underflow markers.
fn rebalance_children<I: PageIo + ?Sized>(
    io: &mut I, mut children: Vec<Root>, state: &mut EditState,
) -> PageResult<(Vec<Root>, bool)> {
    let mut changed = false;
    let mut settled = BTreeSet::new();
    let mut at = 0;
    while at < children.len() && children.len() > 1 {
        if !state.underfull.contains(&children[at].id) || settled.contains(&children[at].id) {
            at += 1;
            continue;
        }
        let pair = if at + 1 < children.len() { at } else { at - 1 };
        let next = balance_pair(io, &children[pair], &children[pair + 1], state)?;
        let same = next.len() == 2 && next[0] == children[pair] && next[1] == children[pair + 1];
        if next.len() >= 2 {
            settled.extend(next.iter().map(|root| root.id));
        } else {
            settled.remove(&next[0].id);
        }
        changed |= !same;
        children.splice(pair..pair + 2, next);
        at = pair;
    }
    Ok((children, changed))
}

fn edit_leaf(rows: Vec<Entry>, changes: &[Change]) -> PageResult<Vec<Entry>> {
    let mut output = Vec::with_capacity(rows.len() + changes.len());
    let mut rows = rows.into_iter().peekable();
    for change in changes {
        while rows.peek().is_some_and(|row| row.0 < change.key) { output.push(rows.next().unwrap()); }
        let present = if rows.peek().is_some_and(|row| row.0 == change.key) { rows.next().map(|row| row.1) } else { None };
        if present.as_ref() != change.expected.as_ref() {
            return Err(fail("exact edit preimage or absence mismatch"));
        }
        if let Some(value) = &change.new { output.push((change.key.clone(), value.clone())); }
    }
    output.extend(rows);
    Ok(output)
}

fn edit_node<I: PageIo + ?Sized>(io: &mut I, root: &Root, changes: &[Change], state: &mut EditState) -> PageResult<Vec<Root>> {
    let page = load(io, root)?;
    match page {
        Page::Leaf(rows) => {
            // Even a no-op authenticates all supplied exact preimages.
            let no_op = changes.iter().all(|change| change.expected == change.new);
            let replacement = edit_leaf(rows, changes)?;
            if no_op { return Ok(vec![root.clone()]); }
            write_leaves(io, Some(root.id), replacement, state)
        }
        Page::Branch { height, children } => {
            let mut replacement = Vec::with_capacity(children.len());
            let mut start = 0;
            for (i, child) in children.iter().enumerate() {
                // Route gaps to the preceding child; outer insertions go to the
                // first/last child. New fences remain disjoint from neighbours.
                let end = if i + 1 == children.len() { changes.len() } else {
                    start + changes[start..].partition_point(|change| change.key < children[i + 1].first)
                };
                if start == end { replacement.push(child.clone()); }
                else { replacement.extend(edit_node(io, child, &changes[start..end], state)?); }
                start = end;
            }
            if replacement == children { return Ok(vec![root.clone()]); }
            let (replacement, _) = rebalance_children(io, replacement, state)?;
            write_branches(io, Some(root.id), height, replacement, state)
        }
    }
}

/// Grouped edits route each affected leaf together. Changed underfull pages are
/// locally merged or redistributed with an adjacent sibling; this call's unary
/// descendant debt propagates until a sibling is available. The root's unary
/// chain collapses. This is not global compaction or a strict leaf fill promise:
/// indivisible values can leave a legal, unavoidably uneven sibling pair.
/// The caller discards all staged state if any preimage/IO/limit check fails.
pub fn edit<I: PageIo + ?Sized>(io: &mut I, root: Option<&Root>, changes: &[Change]) -> PageResult<Option<Root>> {
    let result = edit_inner(io, root, changes);
    if result.is_err() {
        if let Some(cache) = io.read_cache() { cache.clear(); }
        if let Some(cache) = io.write_cache() { cache.clear(); }
    }
    result
}

fn edit_inner<I: PageIo + ?Sized>(io: &mut I, root: Option<&Root>, changes: &[Change]) -> PageResult<Option<Root>> {
    for (i, change) in changes.iter().enumerate() {
        check_key(&change.key)?;
        if let Some(value) = &change.expected { check_value(value)?; }
        if let Some(value) = &change.new { check_value(value)?; }
        if i > 0 && changes[i - 1].key >= change.key { return Err(fail("changes must have unique, strictly ordered keys")); }
    }
    if changes.is_empty() {
        if let Some(root) = root { load(io, root)?; }
        return Ok(root.cloned());
    }
    let mut state = EditState::default();
    let mut roots = match root {
        Some(root) => edit_node(io, root, changes, &mut state)?,
        None => write_leaves(io, None, edit_leaf(Vec::new(), changes)?, &mut state)?,
    };
    if roots.is_empty() { return Ok(None); }
    while roots.len() > 1 {
        let height = roots[0].height.checked_add(1).ok_or_else(|| fail("height overflow"))?;
        if height > MAX_HEIGHT { return Err(fail("map height exceeds prototype limit")); }
        roots = write_branches(io, None, height, roots, &mut state)?;
    }
    let mut root = roots.pop().unwrap();
    loop {
        match load(io, &root)? {
            Page::Branch { children, .. } if children.len() == 1 => {
                let child = children.into_iter().next().unwrap();
                // Authenticate the promoted child's full body before retiring
                // its parent, including when several unary levels collapse.
                load(io, &child)?;
                retire(io, root.id, &mut state)?;
                root = child;
            }
            _ => break,
        }
    }
    Ok(Some(root))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeMap;

    #[derive(Clone, Default)]
    struct Memory { next: u64, pages: BTreeMap<u64, Vec<u8>> }
    impl PageIo for Memory {
        fn get(&mut self, id: u64) -> PageResult<Vec<u8>> { self.pages.get(&id).cloned().ok_or_else(|| fail("missing page")) }
        fn allocate(&mut self) -> PageResult<u64> { self.next += 1; Ok(self.next) }
        fn put(&mut self, id: u64, raw: Vec<u8>) -> PageResult<()> { self.pages.insert(id, raw); Ok(()) }
        fn retire(&mut self, id: u64) -> PageResult<()> { self.pages.remove(&id).ok_or_else(|| fail("retire absent page"))?; Ok(()) }
    }
    struct HeldMemory { inner: Memory, cache: ReadCache, reads: usize }
    impl HeldMemory {
        fn new(inner: Memory) -> Self { Self { inner, cache: ReadCache::default(), reads: 0 } }
    }
    impl PageIo for HeldMemory {
        fn get(&mut self, id: u64) -> PageResult<Vec<u8>> { self.reads += 1; self.inner.get(id) }
        fn allocate(&mut self) -> PageResult<u64> { Err(fail("held fixture cannot allocate")) }
        fn put(&mut self, _: u64, _: Vec<u8>) -> PageResult<()> { Err(fail("held fixture cannot write")) }
        fn retire(&mut self, _: u64) -> PageResult<()> { Err(fail("held fixture cannot retire")) }
        fn read_cache(&mut self) -> Option<&mut ReadCache> { Some(&mut self.cache) }
    }
    fn cache_fixture() -> (Memory, Root) {
        let page = Page::Leaf(vec![(b"b".to_vec(), vec![1]), (b"d".to_vec(), vec![2]), (b"f".to_vec(), vec![3])]);
        let (raw, root) = encode(1, &page).unwrap();
        (Memory { next: 1, pages: [(1, raw)].into_iter().collect() }, root)
    }
    #[test]
    fn ordinary_read_cache_requires_entire_root_on_every_hit() {
        let (memory, root) = cache_fixture();
        let mut wrong = Vec::new();
        let mut changed = root.clone(); changed.digest[0] ^= 1; wrong.push(changed);
        let mut changed = root.clone(); changed.count = 4; wrong.push(changed);
        let mut changed = root.clone(); changed.height = 1; wrong.push(changed);
        let mut changed = root.clone(); changed.first = b"a".to_vec(); wrong.push(changed);
        let mut changed = root.clone(); changed.last = b"g".to_vec(); wrong.push(changed);
        let mut changed = root.clone(); changed.count = 0; wrong.push(changed);
        for authority in wrong {
            let mut held = HeldMemory::new(memory.clone());
            assert_eq!(get(&mut held, Some(&root), b"d").unwrap(), Some(vec![2]));
            assert!(get(&mut held, Some(&authority), b"d").is_err());
            assert!(held.cache.pages.is_empty());
            assert_eq!(held.cache.bytes, 0);
        }
    }
    #[test]
    fn ordinary_read_cache_is_cold_per_view_and_authenticates_first_touch() {
        let (memory, root) = cache_fixture();
        for _ in 0..2 {
            let mut held = HeldMemory::new(memory.clone());
            assert_eq!(get(&mut held, Some(&root), b"d").unwrap(), Some(vec![2]));
            assert_eq!(get(&mut held, Some(&root), b"outside").unwrap(), None);
            assert_eq!(held.reads, 1);
            assert_eq!(held.cache.metrics(), (1, 1, 0));
        }
        let mut corrupt = memory.clone();
        *corrupt.pages.get_mut(&root.id).unwrap().last_mut().unwrap() ^= 1;
        let mut held = HeldMemory::new(corrupt);
        assert!(get(&mut held, Some(&root), b"outside").is_err());
        assert!(held.cache.pages.is_empty());
        // Failure drops all residency, including other successfully read pages.
        let mut held = HeldMemory::new(memory);
        get(&mut held, Some(&root), b"d").unwrap();
        let mut absent = root.clone(); absent.id = 2;
        assert!(get(&mut held, Some(&absent), b"d").is_err());
        assert!(held.cache.pages.is_empty());
    }
    #[test]
    fn ordinary_read_cache_bounds_entries_and_decoded_bytes() {
        for payload in [1, 100_000] {
            let mut held = HeldMemory::new(Memory::default());
            let count = if payload == 1 { READ_CACHE_ITEMS + 3 } else { 100 };
            for id in 1..=count as u64 {
                let page = Page::Leaf(vec![(b"one".to_vec(), vec![7; payload])]);
                let (raw, root) = encode(id, &page).unwrap();
                held.inner.pages.insert(id, raw);
                get(&mut held, Some(&root), b"one").unwrap();
                assert!(held.cache.pages.len() <= READ_CACHE_ITEMS);
                assert!(held.cache.bytes <= READ_CACHE_BYTES);
                assert_eq!(held.cache.order.len(), held.cache.pages.len());
            }
            assert!(held.cache.evictions > 0);
            held.cache.clear();
            assert!(held.cache.pages.is_empty() && held.cache.order.is_empty());
            assert_eq!(held.cache.bytes, 0);
        }
    }

    struct WriteMemory {
        inner: Memory,
        cache: WriteCache,
        reads: usize,
        fail: Option<&'static str>,
    }
    impl WriteMemory {
        fn new(inner: Memory) -> Self {
            Self { inner, cache: WriteCache::default(), reads: 0, fail: None }
        }
        fn check(&mut self, operation: &'static str) -> PageResult<()> {
            if self.fail == Some(operation) {
                self.fail = None;
                self.cache.clear();
                Err(fail("injected overlay IO failure"))
            } else { Ok(()) }
        }
    }
    impl PageIo for WriteMemory {
        fn get(&mut self, id: u64) -> PageResult<Vec<u8>> {
            self.check("get")?;
            self.reads += 1;
            let result = self.inner.get(id);
            if result.is_err() { self.cache.clear(); }
            result
        }
        fn allocate(&mut self) -> PageResult<u64> {
            self.check("allocate")?;
            self.inner.allocate()
        }
        fn put(&mut self, id: u64, raw: Vec<u8>) -> PageResult<()> {
            self.cache.invalidate(id);
            self.check("put")?;
            self.inner.put(id, raw)
        }
        fn retire(&mut self, id: u64) -> PageResult<()> {
            self.cache.invalidate(id);
            self.check("retire")?;
            let result = self.inner.retire(id);
            if result.is_err() { self.cache.clear(); }
            result
        }
        fn write_cache(&mut self) -> Option<&mut WriteCache> { Some(&mut self.cache) }
    }

    #[test]
    fn ordinary_write_cache_reuses_shared_authenticated_pages_and_rejects_wrong_root() {
        let (memory, root) = cache_fixture();
        let mut io = WriteMemory::new(memory);
        let first = load_shared(&mut io, &root).unwrap();
        let second = load_shared(&mut io, &root).unwrap();
        assert!(Arc::ptr_eq(&first, &second), "a hit must not deep-copy the page");
        assert_eq!(io.reads, 1);
        assert_eq!(io.cache.decodes, 1);
        let mut returned = get(&mut io, Some(&root), b"d").unwrap().unwrap();
        returned[0] = 99;
        assert_eq!(get(&mut io, Some(&root), b"d").unwrap(), Some(vec![2]));
        assert_eq!(get(&mut io, Some(&root), b"outside").unwrap(), None);
        let mut wrong = Vec::new();
        let mut r = root.clone(); r.digest[0] ^= 1; wrong.push(r);
        let mut r = root.clone(); r.count += 1; wrong.push(r);
        let mut r = root.clone(); r.height += 1; wrong.push(r);
        let mut r = root.clone(); r.first = b"a".to_vec(); wrong.push(r);
        let mut r = root.clone(); r.last = b"g".to_vec(); wrong.push(r);
        for authority in wrong {
            get(&mut io, Some(&root), b"d").unwrap();
            assert!(get(&mut io, Some(&authority), b"d").is_err());
            assert!(io.cache.resident.pages.is_empty());
        }
        let mut cold = WriteMemory::new(io.inner);
        *cold.inner.pages.get_mut(&root.id).unwrap().last_mut().unwrap() ^= 1;
        assert!(get(&mut cold, Some(&root), b"outside").is_err());
        assert_eq!(cold.cache.decodes, 1);
        assert!(cold.cache.resident.pages.is_empty());
    }

    #[test]
    fn ordinary_write_cache_invalidates_raw_replacement_retire_and_all_failures() {
        let (memory, root) = cache_fixture();
        let mut io = WriteMemory::new(memory);
        let previous = load_shared(&mut io, &root).unwrap();
        let new_page = Page::Leaf(vec![(b"d".to_vec(), vec![9])]);
        let (raw, next) = encode(root.id, &new_page).unwrap();
        io.put(root.id, raw.clone()).unwrap();
        assert!(io.cache.resident.pages.is_empty());
        assert_eq!(get(&mut io, Some(&next), b"d").unwrap(), Some(vec![9]));
        assert_ne!(previous.as_ref(), &new_page, "old borrowers are immutable");
        assert!(get(&mut io, Some(&root), b"d").is_err());
        for operation in ["put", "retire", "allocate", "get"] {
            get(&mut io, Some(&next), b"d").unwrap();
            io.fail = Some(operation);
            let result = match operation {
                "put" => io.put(next.id, raw.clone()),
                "retire" => io.retire(next.id),
                "allocate" => io.allocate().map(|_| ()),
                _ => io.get(next.id + 1).map(|_| ()),
            };
            assert!(result.is_err());
            assert!(io.cache.resident.pages.is_empty(), "{operation}");
        }
        get(&mut io, Some(&next), b"d").unwrap();
        assert!(edit(&mut io, Some(&next), &[Change {
            key: b"d".to_vec(), expected: Some(vec![8]), new: Some(vec![7]),
        }]).is_err());
        assert!(io.cache.resident.pages.is_empty(), "preimage failure drops proof residency");
        get(&mut io, Some(&next), b"d").unwrap();
        io.retire(next.id).unwrap();
        assert!(get(&mut io, Some(&next), b"d").is_err());
        assert!(io.cache.resident.pages.is_empty());
    }

    #[test]
    fn ordinary_write_cache_is_bounded_and_evicted_versions_reauthenticate() {
        for payload in [1, 100_000] {
            let mut io = WriteMemory::new(Memory::default());
            let count = if payload == 1 { READ_CACHE_ITEMS + 3 } else { 100 };
            let mut first = None;
            for id in 1..=count as u64 {
                let (raw, root) = encode(id, &Page::Leaf(vec![(b"one".to_vec(), vec![7; payload])])).unwrap();
                io.inner.pages.insert(id, raw);
                get(&mut io, Some(&root), b"one").unwrap();
                if first.is_none() { first = Some(root); }
                assert!(io.cache.resident.pages.len() <= READ_CACHE_ITEMS);
                assert!(io.cache.resident.bytes <= READ_CACHE_BYTES);
                assert_eq!(io.cache.resident.order.len(), io.cache.resident.pages.len());
            }
            let first = first.unwrap();
            assert!(io.cache.resident.evictions > 0);
            assert!(!io.cache.resident.pages.contains_key(&first.id));
            *io.inner.pages.get_mut(&first.id).unwrap().last_mut().unwrap() ^= 1;
            assert!(get(&mut io, Some(&first), b"one").is_err());
            assert!(io.cache.resident.pages.is_empty());
            assert_eq!(io.cache.resident.bytes, 0);
        }
    }

    #[test]
    fn ordinary_write_cache_preserves_mutation_bytes_and_read_results() {
        let mut uncached = Memory::default();
        let mut cached = WriteMemory::new(Memory::default());
        let mut plain = None;
        let mut warm = None;
        let batches = [
            (0..800).map(|i| Change { key: key(i), expected: None, new: Some(vec![i as u8; 80]) }).collect::<Vec<_>>(),
            (100..700).map(|i| Change { key: key(i), expected: Some(vec![i as u8; 80]), new: None }).collect(),
            (50..100).map(|i| Change { key: key(i), expected: Some(vec![i as u8; 80]), new: Some(vec![1; 120]) }).collect(),
        ];
        for changes in batches {
            plain = edit(&mut uncached, plain.as_ref(), &changes).unwrap();
            warm = edit(&mut cached, warm.as_ref(), &changes).unwrap();
            assert_eq!(plain, warm);
            assert_eq!(uncached.next, cached.inner.next);
            assert_eq!(uncached.pages, cached.inner.pages, "cache cannot change output bytes");
            let root = warm.as_ref();
            assert_eq!(scan(&mut uncached, plain.as_ref(), None, None, None, 1000).unwrap(),
                scan(&mut cached, root, None, None, None, 1000).unwrap());
            for i in [0, 50, 150, 699, 799, 900] {
                assert_eq!(get(&mut uncached, plain.as_ref(), &key(i)).unwrap(), get(&mut cached, root, &key(i)).unwrap());
                for reverse in [false, true] {
                    assert_eq!(seek(&mut uncached, plain.as_ref(), Some(&key(i)), reverse, true).unwrap(),
                        seek(&mut cached, root, Some(&key(i)), reverse, true).unwrap());
                }
            }
        }
        assert!(cached.cache.resident.hits > 0);
        assert!(cached.cache.invalidations > 0);
        // A fresh callback earns its own proof; cache contents are not durable.
        let mut fresh = WriteMemory::new(cached.inner);
        get(&mut fresh, warm.as_ref(), &key(50)).unwrap();
        assert!(fresh.cache.decodes > 0 && fresh.reads > 0);
    }
    fn key(i: u32) -> Vec<u8> { i.to_be_bytes().to_vec() }
    fn changes(start: u32, end: u32) -> Vec<Change> {
        (start..end).map(|i| Change { key: key(i), expected: None, new: Some(vec![i as u8; 256]) }).collect()
    }

    #[test]
    fn ordered_edit_seek_scan_and_collapse() {
        let mut io = Memory::default();
        let initial = changes(1, 4097);
        let root = edit(&mut io, None, &initial).unwrap().unwrap();
        assert!(root.height > 0);
        assert_eq!(root.count, 4096);
        let predecessor = io.clone();
        let extra = Change { key: key(0), expected: None, new: Some(vec![9]) };
        let next = edit(&mut io, Some(&root), &[extra]).unwrap().unwrap();
        assert_eq!(get(&mut predecessor.clone(), Some(&root), &key(0)).unwrap(), None);
        assert_eq!(seek(&mut io, Some(&next), Some(&key(100)), false, true).unwrap().unwrap().0, key(101));
        assert_eq!(seek(&mut io, Some(&next), Some(&key(100)), true, true).unwrap().unwrap().0, key(99));
        let page = scan(&mut io, Some(&next), Some(&key(80)), Some(&key(90)), Some(&key(84)), 3).unwrap();
        assert_eq!(page.iter().map(|row| row.0.clone()).collect::<Vec<_>>(), vec![key(85), key(86), key(87)]);
        let remove: Vec<Change> = initial.iter().map(|c| Change { key: c.key.clone(), expected: c.new.clone(), new: None }).collect();
        let one = edit(&mut io, Some(&next), &remove).unwrap().unwrap();
        assert_eq!((one.count, one.height), (1, 0));
        assert_eq!(io.pages.len(), 1);
        assert_eq!(edit(&mut io, Some(&one), &[Change { key: key(0), expected: Some(vec![9]), new: None }]).unwrap(), None);
        assert!(io.pages.is_empty());
    }

    #[test]
    fn rejects_corruption_and_wrong_preimages() {
        let mut io = Memory::default();
        let root = edit(&mut io, None, &changes(1, 1025)).unwrap().unwrap();
        let wrong = Change { key: key(1), expected: Some(vec![0]), new: None };
        assert!(edit(&mut io.clone(), Some(&root), &[wrong]).is_err());
        let absent = Change { key: key(1), expected: None, new: Some(vec![0]) };
        assert!(edit(&mut io.clone(), Some(&root), &[absent]).is_err());
        let mut broken = io.clone();
        broken.pages.get_mut(&root.id).unwrap().push(1);
        assert!(get(&mut broken, Some(&root), &key(0)).is_err());
        let mut page = load(&mut io, &root).unwrap();
        if let Page::Branch { children, .. } = &mut page { children[0].count += 1; }
        let (raw, dishonest) = encode(root.id, &page).unwrap();
        io.pages.insert(root.id, raw);
        assert!(get(&mut io, Some(&dishonest), &key(1)).is_err());
    }

    #[test]
    fn resource_bounds_and_exact_no_op() {
        let mut io = Memory::default();
        let row = Change { key: vec![1], expected: None, new: Some(vec![7; MAX_VALUE_BYTES]) };
        let root = edit(&mut io, None, &[row.clone()]).unwrap().unwrap();
        let saved = io.pages.clone();
        let no_op = Change { expected: row.new.clone(), ..row.clone() };
        assert_eq!(edit(&mut io, Some(&root), &[no_op]).unwrap(), Some(root.clone()));
        assert_eq!(io.pages, saved);
        let too_large = Change { key: vec![0; MAX_KEY_BYTES + 1], expected: None, new: Some(vec![]) };
        assert!(edit(&mut io, None, &[too_large]).is_err());
        assert!(scan(&mut io, Some(&root), None, None, None, MAX_SCAN_ROWS + 1).is_err());
        let duplicate = vec![row.clone(), row];
        assert!(edit(&mut io, None, &duplicate).is_err());
    }

    #[test]
    fn empty_bytes_are_not_absence_and_malformed_bytes_do_not_decode() {
        let mut io = Memory::default();
        let root = edit(&mut io, None, &[Change { key: vec![], expected: None, new: Some(vec![]) }]).unwrap().unwrap();
        assert_eq!(get(&mut io, Some(&root), &[]).unwrap(), Some(vec![]));
        assert_eq!(seek(&mut io, Some(&root), Some(&[]), false, true).unwrap(), None);
        let absent = Change { key: vec![], expected: None, new: None };
        assert!(edit(&mut io, Some(&root), &[absent]).is_err());
        let mut raw = io.pages[&root.id].clone();
        raw.push(0);
        let mut dishonest = root;
        dishonest.digest = digest(&raw);
        io.pages.insert(dishonest.id, raw);
        assert!(get(&mut io, Some(&dishonest), &[]).is_err());
    }

    fn test_leaf(io: &mut Memory, state: &mut EditState, rows: Vec<Entry>) -> Root {
        let id = io.allocate().unwrap();
        write(io, id, Page::Leaf(rows), state).unwrap()
    }

    fn test_branch(io: &mut Memory, state: &mut EditState, children: Vec<Root>) -> Root {
        let height = children[0].height + 1;
        let id = io.allocate().unwrap();
        write(io, id, Page::Branch { height, children }, state).unwrap()
    }

    struct ReadTrace {
        io: Memory,
        ids: Vec<u64>,
    }
    impl PageIo for ReadTrace {
        fn get(&mut self, id: u64) -> PageResult<Vec<u8>> {
            self.ids.push(id);
            self.io.get(id)
        }
        fn allocate(&mut self) -> PageResult<u64> {
            Err(fail("unexpected allocation during read"))
        }
        fn put(&mut self, _: u64, _: Vec<u8>) -> PageResult<()> {
            Err(fail("unexpected write during read"))
        }
        fn retire(&mut self, _: u64) -> PageResult<()> {
            Err(fail("unexpected retirement during read"))
        }
    }

    #[test]
    fn selected_keys_share_authenticated_paths_and_deliver_ordered_misses() {
        let mut io = Memory::default();
        let mut state = EditState::default();
        let a = test_leaf(
            &mut io,
            &mut state,
            vec![(key(10), vec![]), (key(12), vec![12])],
        );
        let b = test_leaf(
            &mut io,
            &mut state,
            vec![(key(20), vec![20]), (key(22), vec![22])],
        );
        let c = test_leaf(
            &mut io,
            &mut state,
            vec![(key(40), vec![40]), (key(42), vec![42])],
        );
        let d = test_leaf(
            &mut io,
            &mut state,
            vec![(key(50), vec![50]), (key(52), vec![52])],
        );
        let left = test_branch(&mut io, &mut state, vec![a.clone(), b.clone()]);
        let right = test_branch(&mut io, &mut state, vec![c.clone(), d.clone()]);
        let root = test_branch(&mut io, &mut state, vec![left.clone(), right.clone()]);
        // This unselected body is deliberately unreadable; its authenticated
        // summary still proves the surrounding parent gaps.
        io.pages.get_mut(&d.id).unwrap().push(1);
        let mut trace = ReadTrace {
            io,
            ids: Vec::new(),
        };
        let selected: Vec<_> = [0, 10, 11, 12, 18, 20, 22, 30, 40, 42, 45, 60]
            .into_iter()
            .map(key)
            .collect();
        let keys: Vec<_> = selected.iter().map(Vec::as_slice).collect();
        let mut observed = Vec::new();
        visit_keys(&mut trace, Some(&root), &keys, &mut |key, value| {
            observed.push((key.to_vec(), value.map(<[u8]>::to_vec)));
            Ok(())
        })
        .unwrap();
        assert_eq!(
            observed,
            vec![
                (key(0), None),
                (key(10), Some(vec![])),
                (key(11), None),
                (key(12), Some(vec![12])),
                (key(18), None),
                (key(20), Some(vec![20])),
                (key(22), Some(vec![22])),
                (key(30), None),
                (key(40), Some(vec![40])),
                (key(42), Some(vec![42])),
                (key(45), None),
                (key(60), None),
            ]
        );
        assert_eq!(
            trace.ids,
            vec![root.id, left.id, a.id, b.id, right.id, c.id]
        );

        trace.ids.clear();
        observed.clear();
        let misses = [key(0), key(30), key(60)];
        let keys: Vec<_> = misses.iter().map(Vec::as_slice).collect();
        visit_keys(&mut trace, Some(&root), &keys, &mut |key, value| {
            observed.push((key.to_vec(), value.map(<[u8]>::to_vec)));
            Ok(())
        })
        .unwrap();
        assert_eq!(
            observed,
            vec![(key(0), None), (key(30), None), (key(60), None)]
        );
        assert_eq!(trace.ids, vec![root.id]);
    }

    #[test]
    fn selected_keys_validate_before_reads_and_empty_selection_reads_nothing() {
        let mut io = Memory::default();
        let mut state = EditState::default();
        let root = test_leaf(&mut io, &mut state, vec![(key(1), vec![1])]);
        let mut trace = ReadTrace {
            io,
            ids: Vec::new(),
        };
        for selected in [
            vec![key(1), key(1)],
            vec![key(2), key(1)],
            vec![key(1), vec![255; MAX_KEY_BYTES + 1]],
        ] {
            let keys: Vec<_> = selected.iter().map(Vec::as_slice).collect();
            let mut called = false;
            assert!(
                visit_keys(&mut trace, Some(&root), &keys, &mut |_, _| {
                    called = true;
                    Ok(())
                })
                .is_err()
            );
            assert!(!called);
            assert!(trace.ids.is_empty());
        }
        trace.io.pages.clear();
        visit_keys(&mut trace, Some(&root), &[], &mut |_, _| {
            panic!("empty selection callback")
        })
        .unwrap();
        assert!(trace.ids.is_empty());
        let keys = [key(1), key(2)];
        let mut absent = Vec::new();
        visit_keys(
            &mut trace,
            None,
            &[&keys[0], &keys[1]],
            &mut |key, value| {
                assert!(value.is_none());
                absent.push(key.to_vec());
                Ok(())
            },
        )
        .unwrap();
        assert_eq!(absent, keys);
        assert!(trace.ids.is_empty());
    }

    #[test]
    fn selected_keys_reject_corruption_and_propagate_callback_failure() {
        let mut io = Memory::default();
        let mut state = EditState::default();
        let left = test_leaf(&mut io, &mut state, vec![(key(10), vec![10])]);
        let right = test_leaf(&mut io, &mut state, vec![(key(20), vec![20])]);
        let root = test_branch(&mut io, &mut state, vec![left.clone(), right]);
        for (damaged_id, selected) in [(root.id, key(0)), (left.id, key(10))] {
            let mut trace = ReadTrace {
                io: io.clone(),
                ids: Vec::new(),
            };
            trace.io.pages.get_mut(&damaged_id).unwrap().push(1);
            let mut called = false;
            assert!(
                visit_keys(&mut trace, Some(&root), &[&selected], &mut |_, _| {
                    called = true;
                    Ok(())
                })
                .is_err()
            );
            assert!(!called);
            assert_eq!(trace.ids.last(), Some(&damaged_id));
        }
        let mut trace = ReadTrace {
            io,
            ids: Vec::new(),
        };
        let selected = [key(10), key(20)];
        let mut called = 0;
        let error = visit_keys(
            &mut trace,
            Some(&root),
            &[&selected[0], &selected[1]],
            &mut |_, _| {
                called += 1;
                Err("callback stopped".into())
            },
        )
        .unwrap_err();
        assert_eq!(error, "callback stopped");
        assert_eq!(called, 1);
        assert_eq!(trace.ids, vec![root.id, left.id]);
    }

    fn no_unary_branches(io: &mut Memory, root: &Root) {
        if let Page::Branch { children, .. } = load(io, root).unwrap() {
            assert!(children.len() >= 2);
            for child in children { no_unary_branches(io, &child); }
        }
    }

    #[test]
    fn local_leaf_balance_preserves_ids_and_merge_headroom() {
        let mut io = Memory::default();
        let mut state = EditState::default();
        let entries = |start, end| (start..end).map(|i| (key(i), vec![i as u8; 256])).collect();
        let left = test_leaf(&mut io, &mut state, entries(1, 51));
        let right = test_leaf(&mut io, &mut state, entries(51, 101));
        let root = test_branch(&mut io, &mut state, vec![left.clone(), right.clone()]);
        let predecessor = io.clone();
        let remove: Vec<_> = (1..46).map(|i| Change {
            key: key(i), expected: Some(vec![i as u8; 256]), new: None,
        }).collect();
        let next = edit(&mut io, Some(&root), &remove).unwrap().unwrap();
        assert_eq!(next.count, 55);
        assert_eq!(next.height, 1); // Fits one page, but leaves no merge headroom.
        let Page::Branch { children, .. } = load(&mut io, &next).unwrap() else { panic!("expected branch") };
        assert_eq!(children.iter().map(|child| child.id).collect::<Vec<_>>(), vec![left.id, right.id]);
        assert!(children.iter().all(|child| child.count >= 27));
        assert_eq!(scan(&mut predecessor.clone(), Some(&root), None, None, None, 101).unwrap().len(), 100);
        assert_eq!(scan(&mut io, Some(&next), None, None, None, 56).unwrap().len(), 55);
    }

    #[test]
    fn underflow_follows_a_unary_parent_until_siblings_exist() {
        let mut io = Memory::default();
        let mut state = EditState::default();
        let mut leaves = Vec::new();
        for i in 1..9 { leaves.push(test_leaf(&mut io, &mut state, vec![(key(i), vec![i as u8])])); }
        let mut branches = Vec::new();
        for pair in leaves.chunks(2) { branches.push(test_branch(&mut io, &mut state, pair.to_vec())); }
        let left = test_branch(&mut io, &mut state, branches[..2].to_vec());
        let right = test_branch(&mut io, &mut state, branches[2..].to_vec());
        let root = test_branch(&mut io, &mut state, vec![left, right]);
        let remove: Vec<_> = (2..5).map(|i| Change {
            key: key(i), expected: Some(vec![i as u8]), new: None,
        }).collect();
        let next = edit(&mut io, Some(&root), &remove).unwrap().unwrap();
        no_unary_branches(&mut io, &next);
        assert_eq!(next.count, 5);
        let rows = scan(&mut io, Some(&next), None, None, None, 10).unwrap();
        assert_eq!(rows.iter().map(|row| row.0.clone()).collect::<Vec<_>>(), vec![key(1), key(5), key(6), key(7), key(8)]);
    }

    #[test]
    fn repaired_branch_fence_growth_can_split_locally() {
        let sizes = vec![57 + 2 * MAX_KEY_BYTES; 10];
        let groups = pair_groups(&sizes, false).unwrap();
        assert!(groups.len() > 2);
        assert_eq!(groups.first().unwrap().0, 0);
        assert_eq!(groups.last().unwrap().1, sizes.len());
        for (lo, hi) in groups {
            assert!(hi - lo >= 2);
            assert!(bulk_branch_size_allowed(HEADER_BYTES + sizes[lo..hi].iter().sum::<usize>(), hi - lo));
        }
    }

    #[test]
    fn wide_shared_prefix_keys_split_reopen_delete_and_preserve_predecessor() {
        let mut io = Memory::default();
        let rows: Vec<_> = (0..37u32).map(|i| {
            let mut key = vec![b'p'; MAX_KEY_BYTES];
            key[MAX_KEY_BYTES - 4..].copy_from_slice(&i.to_be_bytes());
            Change { key, expected: None, new: Some(vec![i as u8; 31]) }
        }).collect();
        let root = edit(&mut io, None, &rows).unwrap().unwrap();
        assert!(root.height > 1);
        no_unary_branches(&mut io, &root);
        let mut predecessor = io.clone();
        // Round-trip summaries and reauthenticate all bodies without any cache.
        let root: Root = serde_json::from_slice(&serde_json::to_vec(&root).unwrap()).unwrap();
        for row in &rows { assert_eq!(get(&mut io, Some(&root), &row.key).unwrap(), row.new); }
        let removed: Vec<_> = rows.iter().take(36).map(|row| Change {
            key: row.key.clone(), expected: row.new.clone(), new: None,
        }).collect();
        let survivor = edit(&mut io, Some(&root), &removed).unwrap().unwrap();
        assert_eq!((survivor.count, survivor.height), (1, 0));
        assert_eq!(io.pages.len(), 1);
        assert_eq!(get(&mut predecessor, Some(&root), &rows[0].key).unwrap(), rows[0].new);
        assert_eq!(get(&mut io, Some(&survivor), &rows[0].key).unwrap(), None);
        assert_eq!(get(&mut io, Some(&survivor), &rows[36].key).unwrap(), rows[36].new);
    }

    #[test]
    fn old_page_grammar_is_not_misadvertised_as_reader_compatible() {
        let (mut raw, _) = encode(1, &Page::Leaf(vec![(vec![1], vec![2])])).unwrap();
        assert_eq!(&raw[..8], b"RHXMAP02");
        raw[..8].copy_from_slice(b"RHXMAP01");
        assert!(decode(1, &raw).is_err());
    }
}
