//! Experimental transaction-time ordered membership tree. Not a Store format.
//!
//! The caller owns one outer transaction and must roll it back on every error.
//! Root-at-cut and stable-page-directory publication use that same transaction.
//! Scientific creation/selection times are NOT inferred from native generations.
use crate::temporal_codec::{
    self, decode, encode, put64, put_bound, put_key, Body, Bound, Decoder, Key, Leaf, Node,
    OwnerId, Router, ValueId, MAGIC, MAX_HEIGHT,
};
pub use crate::temporal_codec::{Config, OPEN_END};
use crate::{pages, temporal_directory::Directory};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::cmp::Ordering;
use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::sync::Arc;
#[path = "temporal_batch.rs"]
mod batch;
#[path = "temporal_batch_guard.rs"]
mod batch_guard;

type Result<T> = std::result::Result<T, String>;
type Hash = [u8; 32];
const INF: u64 = OPEN_END;
const MAX_OWNER_BYTES: usize = 64 * 1024;
const KEY_CACHE_BYTES: usize = 2 * 1024 * 1024;
// Charge bookkeeping as well as canonical bytes; the item ceiling follows the
// existing byte allowance instead of evicting small working sets at 1,024 keys.
// This is a residency accounting bound, not an allocator/process RSS promise.
const KEY_CACHE_ENTRY_BYTES: usize = 128;
const KEY_CACHE_ITEMS: usize = KEY_CACHE_BYTES / KEY_CACHE_ENTRY_BYTES;
const READ_NODE_CACHE_BYTES: usize = 8 * 1024 * 1024;
const READ_NODE_CACHE_ENTRIES: usize = 1024;
const MAX_RESULT_ROWS: usize = 65_536;
const MAX_RESULT_BYTES: usize = 16 * 1024 * 1024;
const MAX_EXPORT_ROWS: usize = 1000;

fn fail(s: &str) -> String {
    format!("rhx temporal: {s}")
}

/// Immutable canonical owner-key custody, shared across memberships/revisions.
/// Ordering is by these exact bytes, never hash or allocation order. Implementors
/// must reject an existing same-digest/different-byte insertion.
pub trait OwnerKeyIo: pages::PageIo {
    fn owner_key(&mut self, id: OwnerId) -> Result<Vec<u8>>;
    /// An optional save-local custody owner. It must check its complete current
    /// dictionary/full-owner roots, allocator and profile on EVERY borrow and
    /// authenticate cold bytes. Returned bytes are immutable, not a standalone
    /// proof or a cross-view cache. Readers/audits use the unchanged fallback.
    fn writer_owner_key_shared(&mut self, _id: OwnerId) -> Option<Result<Arc<[u8]>>> { None }
    fn owner_id(&mut self, digest: &Hash) -> Result<OwnerId>;
    fn value_id(&mut self, term: u64, digest: &Hash) -> Result<ValueId>;
    fn value_hash(&mut self, term: u64, id: ValueId) -> Result<Hash>;
    fn validate_term(&mut self, term: u64) -> Result<()>;
    fn retain_owner_key(&mut self, digest: Hash, raw: &[u8]) -> Result<()>;
    /// Numeric work accounting only; counters never authenticate a tree fact.
    fn count(&mut self, key: &str, n: u64);
    /// Operation-local ordered workspace in the same outer transaction. No
    /// durable tree or cross-call trust cache is represented by these records.
    /// Keys are bounded to 256 KiB and values to 2 MiB; prefix `D` is reserved
    /// for the current directory's pending digest changes.
    fn batch_clear(&mut self) -> Result<()>;
    fn batch_get(&mut self, key: &[u8]) -> Result<Option<Vec<u8>>>;
    fn batch_put(&mut self, key: &[u8], value: &[u8]) -> Result<()>;
    fn batch_remove(&mut self, key: &[u8]) -> Result<()>;
    /// Return the first prefix-matching row strictly after `after`, or the
    /// first matching row when no continuation is supplied.
    fn batch_seek(
        &mut self,
        prefix: &[u8],
        after: Option<&[u8]>,
    ) -> Result<Option<(Vec<u8>, Vec<u8>)>>;
}

fn key_hash(raw: &[u8]) -> Hash {
    let mut h = Sha256::new();
    h.update(b"rhx.temporal.owner-key.v1\0");
    h.update(raw);
    h.finalize().into()
}

/// The canonical digest used by `OwnerKeyIo`, independent of key ordering.
pub fn owner_key_digest(raw: &[u8]) -> [u8; 32] {
    key_hash(raw)
}

/// Outer experimental manifest must authenticate this complete value.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Tree {
    pub config: Config,
    pub latest_cut: u64,
    pub current_root: u64,
    pub directory: Option<pages::Root>,
    pub roots_at_cut: Option<pages::Root>,
}

#[derive(Clone, Debug)]
pub struct Change {
    pub term: u64,
    pub owner: Vec<u8>,
    pub expected: Option<Hash>,
    pub new: Option<Hash>,
}
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Row {
    pub term: u64,
    pub owner: Vec<u8>,
    pub value: Hash,
}

/// One physical leaf record. Adjacent version-split copies are not merged here.
/// `end == OPEN_END` remains open; export does not truncate it to the audit cut.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct LeafFragment {
    pub page_id: u64,
    pub term: u64,
    pub owner: Vec<u8>,
    pub born: u64,
    pub end: u64,
    pub value: [u8; 32],
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct AuditSummary {
    /// Temporal body count; `page_ids.len()` includes both ordinary directories.
    pub pages: u64,
    pub leaf_rows: u64,
    /// Maximal consecutive root-selection runs, not raw root-directory rows.
    pub root_intervals: u64,
    /// Disjoint union of temporal bodies, directory pages and root-at-cut pages.
    pub page_ids: BTreeSet<u64>,
}
#[derive(Default)]
struct Keys {
    values: BTreeMap<OwnerId, Arc<[u8]>>,
    order: VecDeque<OwnerId>,
    bytes: usize,
}
impl Keys {
    fn get<I: OwnerKeyIo + ?Sized>(&mut self, io: &mut I, id: OwnerId) -> Result<Arc<[u8]>> {
        if let Some(result) = io.writer_owner_key_shared(id) {
            let raw = result?;
            if raw.len() > MAX_OWNER_BYTES || id.0 == 0 {
                return Err(fail("owner-key custody mismatch"));
            }
            // The writer's existing custody owner retains the one allocation;
            // do not create a second cache with a competing eviction lifetime.
            return Ok(raw);
        }
        if let Some(raw) = self.values.get(&id) {
            return Ok(raw.clone());
        }
        let raw: Arc<[u8]> = io.owner_key(id)?.into();
        if raw.len() > MAX_OWNER_BYTES || id.0 == 0 {
            return Err(fail("owner-key custody mismatch"));
        }
        let charge = raw.len() + KEY_CACHE_ENTRY_BYTES;
        while self.bytes + charge > KEY_CACHE_BYTES || self.values.len() >= KEY_CACHE_ITEMS {
            let old = self
                .order
                .pop_front()
                .ok_or_else(|| fail("key cache accounting"))?;
            if let Some(v) = self.values.remove(&old) {
                self.bytes -= v.len() + KEY_CACHE_ENTRY_BYTES;
            }
        }
        self.bytes += charge;
        self.order.push_back(id);
        self.values.insert(id, raw.clone());
        Ok(raw)
    }
    fn cmp<I: OwnerKeyIo + ?Sized>(&mut self, io: &mut I, a: Key, b: Key) -> Result<Ordering> {
        io.validate_term(a.term)?;
        io.validate_term(b.term)?;
        if a.term != b.term {
            return Ok(a.term.cmp(&b.term));
        }
        if a.owner == b.owner {
            self.get(io, a.owner)?;
            return Ok(Ordering::Equal);
        }
        Ok(self.get(io, a.owner)?.cmp(&self.get(io, b.owner)?))
    }
    fn bound<I: OwnerKeyIo + ?Sized>(
        &mut self,
        io: &mut I,
        a: Bound,
        b: Bound,
    ) -> Result<Ordering> {
        match (a, b) {
            (Bound::Minus, Bound::Minus) | (Bound::Plus, Bound::Plus) => Ok(Ordering::Equal),
            (Bound::Minus, _) | (_, Bound::Plus) => Ok(Ordering::Less),
            (Bound::Plus, _) | (_, Bound::Minus) => Ok(Ordering::Greater),
            (Bound::Key(a), Bound::Key(b)) => self.cmp(io, a, b),
        }
    }
}

// Only a ReadSession installs this cache. Its borrowed IO, directory and cut
// cannot change during the session; a stable page ID is NOT a cross-view key.
// Entries have already passed directory authentication, decode and validate.
#[derive(Default)]
struct ReadNodes {
    values: BTreeMap<u64, (Node, Vec<u8>, usize)>,
    order: VecDeque<u64>,
    bytes: usize,
}
impl ReadNodes {
    fn get_node(&self, id: u64) -> Option<Node> {
        self.values.get(&id).map(|(node, _, _)| node.clone())
    }
    fn get(&self, id: u64) -> Option<(Node, Vec<u8>)> {
        self.values.get(&id).map(|(node, raw, _)| (node.clone(), raw.clone()))
    }
    fn insert(&mut self, node: &Node, raw: &[u8]) {
        let decoded = match &node.body {
            Body::Leaf(rows) => rows.capacity() * std::mem::size_of::<Leaf>(),
            Body::Branch(rows) => rows.capacity() * std::mem::size_of::<Router>(),
        };
        // Include raw+decoded allocations, entry/queue storage and conservative
        // tree allocator overhead. This bounds residency, not process RSS.
        let charge = raw.len() + decoded + std::mem::size_of::<Node>()
            + std::mem::size_of::<(u64, (Node, Vec<u8>, usize))>() + 128;
        if charge > READ_NODE_CACHE_BYTES || self.values.contains_key(&node.id) {
            return;
        }
        while self.bytes + charge > READ_NODE_CACHE_BYTES
            || self.values.len() >= READ_NODE_CACHE_ENTRIES
        {
            let old = self.order.pop_front().expect("read node cache accounting");
            if let Some((_, _, bytes)) = self.values.remove(&old) {
                self.bytes -= bytes;
            }
        }
        self.bytes += charge;
        self.order.push_back(node.id);
        self.values.insert(node.id, (node.clone(), raw.to_vec(), charge));
    }
}

struct Work<'a, I: OwnerKeyIo + ?Sized> {
    dir: Directory<'a, I>,
    config: Config,
    keys: Keys,
    cut: u64,
    loaded: u64,
    read_nodes: Option<ReadNodes>,
    // Installed only by batch::apply; immutable originals are not current nodes.
    originals: Option<batch::Originals>,
}
// One node validation holds only its two fences and adjacent row bounds.
// Variant/field order is the tree order: -infinity, (term, canonical owner
// bytes), +infinity. Owner allocation order has no mathematical meaning.
#[derive(PartialEq, Eq, PartialOrd, Ord)]
enum ResolvedBound {
    Minus,
    Key(u64, Arc<[u8]>),
    Plus,
}
impl<I: OwnerKeyIo + ?Sized> Work<'_, I> {
    fn cmp(&mut self, a: Key, b: Key) -> Result<Ordering> {
        self.keys.cmp(self.dir.raw_io()?, a, b)
    }
    fn bounds(&mut self, a: Bound, b: Bound) -> Result<Ordering> {
        self.keys.bound(self.dir.raw_io()?, a, b)
    }
    fn load(&mut self, id: u64) -> Result<Node> {
        if let Some(node) = self.read_nodes.as_ref().and_then(|cache| cache.get_node(id)) {
            self.dir.raw_io()?.count("temporal_read_node_cache_hits", 1);
            return Ok(node);
        }
        Ok(self.load_with_bytes(id)?.0)
    }
    fn load_with_bytes(&mut self, id: u64) -> Result<(Node, Vec<u8>)> {
        if let Some(found) = self.read_nodes.as_ref().and_then(|cache| cache.get(id)) {
            self.dir.raw_io()?.count("temporal_read_node_cache_hits", 1);
            return Ok(found);
        }
        let raw = pages::PageIo::get(&mut self.dir, id)?;
        self.loaded += 1;
        self.dir.raw_io()?.count("temporal_node_loads", 1);
        let n = decode(id, &raw, &self.config)?;
        self.validate(&n)?;
        if let Some(cache) = self.read_nodes.as_mut() {
            cache.insert(&n, &raw);
        }
        Ok((n, raw))
    }
    fn save(&mut self, n: &Node) -> Result<()> {
        self.validate(n)?;
        let raw = encode(n, &self.config)?;
        self.dir.raw_io()?.count("temporal_body_encodes", 1);
        self.dir
            .raw_io()?
            .count("temporal_body_encoded_bytes", raw.len() as u64);
        pages::PageIo::put(&mut self.dir, n.id, raw)
    }
    fn fresh(&mut self) -> Result<u64> {
        pages::PageIo::allocate(&mut self.dir)
    }
    fn resolve_bound(&mut self, bound: Bound) -> Result<ResolvedBound> {
        match bound {
            Bound::Minus => Ok(ResolvedBound::Minus),
            Bound::Plus => Ok(ResolvedBound::Plus),
            Bound::Key(k) => {
                self.dir.raw_io()?.validate_term(k.term)?;
                let owner = self.keys.get(self.dir.raw_io()?, k.owner)?;
                Ok(ResolvedBound::Key(k.term, owner))
            }
        }
    }
    fn validate(&mut self, n: &Node) -> Result<()> {
        let lo = self.resolve_bound(n.lo)?;
        let hi = self.resolve_bound(n.hi)?;
        if lo >= hi || n.born >= n.end {
            return Err(fail("invalid page rectangle"));
        }
        match &n.body {
            Body::Leaf(rows) => {
                let mut previous: Option<(ResolvedBound, &Leaf)> = None;
                for r in rows {
                    let key = self.resolve_bound(Bound::Key(r.key))?;
                    self.dir.raw_io()?.value_hash(r.key.term, r.value)?;
                    if r.born < n.born
                        || r.born >= r.end
                        || r.end > n.end
                        || key < lo
                        || key >= hi
                    {
                        return Err(fail("leaf entry outside rectangle"));
                    }
                    if let Some((prior_key, p)) = &previous {
                        let c = prior_key.cmp(&key);
                        if c == Ordering::Greater
                            || (c == Ordering::Equal && (p.born >= r.born || p.end > r.born))
                        {
                            return Err(fail("leaf versions overlap or are unordered"));
                        }
                    }
                    previous = Some((key, r));
                }
            }
            Body::Branch(rows) => {
                let mut previous: Option<(ResolvedBound, u64)> = None;
                for r in rows {
                    let child_lo = self.resolve_bound(r.lo)?;
                    let child_hi = self.resolve_bound(r.hi)?;
                    if r.child == 0
                        || r.child == n.id
                        || r.born < n.born
                        || r.born >= r.end
                        || r.end > n.end
                        || child_lo >= child_hi
                        || child_lo < lo
                        || child_hi > hi
                    {
                        return Err(fail("router outside rectangle"));
                    }
                    if let Some((prior_lo, born)) = &previous {
                        let c = prior_lo.cmp(&child_lo);
                        if c == Ordering::Greater || (c == Ordering::Equal && *born >= r.born) {
                            return Err(fail("routers unordered"));
                        }
                    }
                    previous = Some((child_lo, r.born));
                }
            }
        }
        Ok(())
    }
    fn selected(&mut self, n: &Node, cut: u64, is_root: bool) -> Result<Vec<Router>> {
        if !(n.born <= cut && cut < n.end) {
            return Err(fail("selected page does not cover cut"));
        }
        if !is_root && n.live(cut) < self.config.q(n.height) {
            return Err(fail("selected page violates live density"));
        }
        let Body::Branch(rows) = &n.body else {
            return Ok(Vec::new());
        };
        let selected: Vec<_> = rows
            .iter()
            .filter(|r| r.born <= cut && cut < r.end)
            .cloned()
            .collect();
        if selected.is_empty() {
            return Err(fail("branch has no selected routing coverage"));
        }
        if is_root && selected.len() == 1 {
            return Err(fail("uncontracted unary temporal root"));
        }
        let mut next = n.lo;
        for r in &selected {
            if self.bounds(next, r.lo)? != Ordering::Equal {
                return Err(fail("routing gap or overlap"));
            }
            next = r.hi;
        }
        if self.bounds(next, n.hi)? != Ordering::Equal {
            return Err(fail("routing tail gap"));
        }
        Ok(selected)
    }
    fn child(&mut self, parent: &Node, r: &Router, cut: u64) -> Result<Node> {
        let n = self.load(r.child)?;
        if n.height.checked_add(1) != Some(parent.height)
            || n.lo != r.lo
            || n.hi != r.hi
            || !(n.born <= cut && cut < n.end)
        {
            return Err(fail("child differs from selected routing rectangle"));
        }
        Ok(n)
    }
    fn close_or_retire(&mut self, mut n: Node) -> Result<()> {
        if n.born == self.cut {
            return pages::PageIo::retire(&mut self.dir, n.id);
        }
        n.end = self.cut;
        match &mut n.body {
            Body::Leaf(v) => {
                v.retain(|r| r.born < self.cut);
                for r in v {
                    r.end = r.end.min(self.cut);
                }
            }
            Body::Branch(v) => {
                v.retain(|r| r.born < self.cut);
                for r in v {
                    r.end = r.end.min(self.cut);
                }
            }
        }
        self.save(&n)
    }
    fn compare_lookup(&mut self, bound: Bound, term: u64, owner: &[u8]) -> Result<Ordering> {
        match bound {
            Bound::Minus => Ok(Ordering::Less),
            Bound::Plus => Ok(Ordering::Greater),
            Bound::Key(key) => {
                if key.term != term {
                    Ok(key.term.cmp(&term))
                } else {
                    Ok(self
                        .keys
                        .get(self.dir.raw_io()?, key.owner)?
                        .as_ref()
                        .cmp(owner))
                }
            }
        }
    }
    fn get(
        &mut self,
        n: Node,
        cut: u64,
        term: u64,
        owner: &[u8],
        is_root: bool,
    ) -> Result<Option<Row>> {
        let selected = self.selected(&n, cut, is_root)?;
        if self.compare_lookup(n.lo, term, owner)? == Ordering::Greater
            || self.compare_lookup(n.hi, term, owner)? != Ordering::Greater
        {
            return Err(fail("point lookup escaped its selected page rectangle"));
        }
        match &n.body {
            Body::Leaf(rows) => {
                for row in rows {
                    if row.born <= cut && cut < row.end && row.key.term == term {
                        let actual = self.keys.get(self.dir.raw_io()?, row.key.owner)?;
                        match actual.as_ref().cmp(owner) {
                            Ordering::Less => continue,
                            Ordering::Equal => {
                                return Ok(Some(Row {
                                    term,
                                    owner: actual.to_vec(),
                                    value: self
                                        .dir
                                        .raw_io()?
                                        .value_hash(row.key.term, row.value)?,
                                }));
                            }
                            Ordering::Greater => break,
                        }
                    }
                }
                Ok(None)
            }
            Body::Branch(_) => {
                for router in selected {
                    if self.compare_lookup(router.lo, term, owner)? != Ordering::Greater
                        && self.compare_lookup(router.hi, term, owner)? == Ordering::Greater
                    {
                        let child = self.child(&n, &router, cut)?;
                        return self.get(child, cut, term, owner, false);
                    }
                }
                Err(fail("authenticated routing coverage lost point lookup"))
            }
        }
    }
    fn relevant(&mut self, lo: Bound, hi: Bound, term: u64, lower: Option<&[u8]>) -> Result<bool> {
        if matches!(lo, Bound::Plus) || matches!(hi, Bound::Minus) {
            return Ok(false);
        }
        if let Bound::Key(k) = lo {
            if k.term > term {
                return Ok(false);
            }
        }
        if let Bound::Key(k) = hi {
            if k.term < term {
                return Ok(false);
            }
            if k.term == term {
                if let Some(lower) = lower {
                    if self.keys.get(self.dir.raw_io()?, k.owner)?.as_ref() <= lower {
                        return Ok(false);
                    }
                }
            }
        }
        Ok(true)
    }
    fn scan(
        &mut self,
        n: Node,
        cut: u64,
        term: u64,
        lower: Option<&[u8]>,
        strict: bool,
        limit: usize,
        is_root: bool,
        out: &mut Vec<Row>,
        bytes: &mut usize,
    ) -> Result<()> {
        let selected = self.selected(&n, cut, is_root)?;
        if !self.relevant(n.lo, n.hi, term, lower)? {
            return Ok(());
        }
        match &n.body {
            Body::Leaf(rows) => {
                for r in rows {
                    if r.born <= cut && cut < r.end && r.key.term == term {
                        let owner = self.keys.get(self.dir.raw_io()?, r.key.owner)?;
                        if lower.is_some_and(|bound| {
                            owner.as_ref() < bound || (strict && owner.as_ref() == bound)
                        }) {
                            continue;
                        }
                        *bytes = bytes
                            .checked_add(owner.len() + 40)
                            .ok_or_else(|| fail("result byte overflow"))?;
                        if *bytes > MAX_RESULT_BYTES {
                            return Err(fail("result exceeds explicit prototype envelope"));
                        }
                        out.push(Row {
                            term,
                            owner: owner.to_vec(),
                            value: self.dir.raw_io()?.value_hash(r.key.term, r.value)?,
                        });
                        if out.len() == limit {
                            break;
                        }
                    }
                }
            }
            Body::Branch(_) => {
                for r in selected {
                    if self.relevant(r.lo, r.hi, term, lower)? {
                        let child = self.child(&n, &r, cut)?;
                        self.scan(child, cut, term, lower, strict, limit, false, out, bytes)?;
                        if out.len() == limit {
                            break;
                        }
                    }
                }
            }
        }
        Ok(())
    }
}

pub fn create<I: OwnerKeyIo + ?Sized>(io: &mut I, config: Config) -> Result<Tree> {
    create_with_genesis(io, config, &[])
}

/// Create the exact cut-zero population, not an import-time approximation.
/// The Store/bootstrap owner supplies independently authenticated genesis facts;
/// this core authenticates their key custody, uniqueness and resulting tree, not
/// the scientific authority that issued them. Input is sorted (term, owner).
/// All writes remain inside the caller's one disposable/Store transaction.
pub fn create_with_genesis<I: OwnerKeyIo + ?Sized>(
    io: &mut I,
    config: Config,
    genesis: &[Row],
) -> Result<Tree> {
    config.check()?;
    for (index, row) in genesis.iter().enumerate() {
        if row.owner.len() > MAX_OWNER_BYTES
            || (index > 0
                && (genesis[index - 1].term, &genesis[index - 1].owner) >= (row.term, &row.owner))
        {
            return Err(fail(
                "genesis must have unique ordered in-envelope owner keys",
            ));
        }
    }
    let mut rows = genesis.iter();
    create_with_genesis_stream(io, config, |_| Ok(rows.next().cloned()))
}

/// Stream one canonical genesis population into the caller's outer transaction.
/// The callback may read an independent scratch cursor through `io`; temporal
/// batch scratch is cleared before the first callback and after publication.
/// `None` means complete end-of-stream, never a temporary producer-page boundary.
/// Only the previous bounded owner key and the current row are retained here.
/// A late ordering, custody or callback failure requires rollback of ALL writes.
pub fn create_with_genesis_stream<I: OwnerKeyIo + ?Sized>(
    io: &mut I,
    config: Config,
    mut next: impl FnMut(&mut I) -> Result<Option<Row>>,
) -> Result<Tree> {
    config.check()?;
    io.batch_clear()?;
    let dir = Directory::new_batch(io, None)?;
    let mut work = Work {
        dir,
        config: config.clone(),
        keys: Keys::default(),
        cut: 0,
        loaded: 0,
        read_nodes: None,
        originals: None,
    };
    let mut previous = None;
    let root_id = batch::genesis(&mut work, &mut |io: &mut I| {
        let Some(row) = next(io)? else {
            return Ok(None);
        };
        ordered_input(&mut previous, row.term, &row.owner)?;
        admit_owner(io, row.term, &row.owner, false)?;
        Ok(Some(row))
    })?;
    let roots = pages::edit(
        work.dir.raw_io()?,
        None,
        &[pages::Change {
            key: 0u64.to_be_bytes().to_vec(),
            expected: None,
            new: Some(root_id.to_be_bytes().to_vec()),
        }],
    )?;
    let directory = work.dir.finish()?;
    io.batch_clear()?;
    Ok(Tree {
        config,
        latest_cut: 0,
        current_root: root_id,
        directory,
        roots_at_cut: roots,
    })
}

/// Input is unique and ordered by (term, canonical owner bytes); rejected inputs
/// do not acquire weaker upsert semantics. Caller rolls back ALL writes on error.
pub fn apply<I: OwnerKeyIo + ?Sized>(
    io: &mut I,
    tree: &Tree,
    cut: u64,
    changes: &[Change],
) -> Result<Tree> {
    tree.config.check()?;
    if cut <= tree.latest_cut || cut == INF {
        return Err(fail("Store cut must strictly advance"));
    }
    for (i, c) in changes.iter().enumerate() {
        if c.owner.len() > MAX_OWNER_BYTES {
            return Err(fail("owner exceeds explicit prototype key envelope"));
        }
        if i > 0 && (changes[i - 1].term, &changes[i - 1].owner) >= (c.term, &c.owner) {
            return Err(fail("changes not unique/canonical ordered"));
        }
    }
    let mut rows = changes.iter();
    apply_stream(io, tree, cut, |_| Ok(rows.next().cloned()))
}

fn ordered_input(previous: &mut Option<(u64, Vec<u8>)>, term: u64, owner: &[u8]) -> Result<()> {
    if owner.len() > MAX_OWNER_BYTES {
        return Err(fail("owner exceeds explicit prototype key envelope"));
    }
    if previous
        .as_ref()
        .is_some_and(|(t, key)| (*t, key.as_slice()) >= (term, owner))
    {
        return Err(fail("changes not unique/canonical ordered"));
    }
    *previous = Some((term, owner.to_vec()));
    Ok(())
}

fn admit_owner<I: OwnerKeyIo + ?Sized>(
    io: &mut I,
    term: u64,
    owner: &[u8],
    expected_present: bool,
) -> Result<()> {
    io.validate_term(term)?;
    let hash = key_hash(owner);
    if !expected_present {
        io.retain_owner_key(hash, owner)?;
    }
    let id = io.owner_id(&hash)?;
    let raw = io.owner_key(id)?;
    if id.0 == 0 || raw != owner || key_hash(&raw) != hash {
        return Err(fail("owner-key custody mismatch"));
    }
    Ok(())
}

/// Consume an entire cut without collecting all changes in memory. Input must
/// be unique and ordered by (term, canonical owner bytes), including across the
/// producer's page boundaries. The callback receives the same `io` so it can
/// read a separate scratch cursor without keeping an outstanding mutable borrow.
/// `None` means complete end-of-stream, never a temporary producer-page boundary.
/// Temporal batch scratch is cleared before ingestion and after publication;
/// it must not contain the producer's pending input. One lookahead row suffices
/// to group every change for an original leaf before editing that leaf once.
/// No cut/root/directory is published per input page. The caller must roll back
/// ALL writes on every error, including a late callback/order/preimage failure.
pub fn apply_stream<I: OwnerKeyIo + ?Sized>(
    io: &mut I,
    tree: &Tree,
    cut: u64,
    mut next: impl FnMut(&mut I) -> Result<Option<Change>>,
) -> Result<Tree> {
    tree.config.check()?;
    if cut <= tree.latest_cut || cut == INF {
        return Err(fail("Store cut must strictly advance"));
    }
    io.batch_clear()?;
    let dir = Directory::new_batch(io, tree.directory.clone())?;
    let mut work = Work {
        dir,
        config: tree.config.clone(),
        keys: Keys::default(),
        cut,
        loaded: 0,
        read_nodes: None,
        originals: None,
    };
    let mut previous = None;
    let root_id = batch::apply(
        &mut work,
        tree.current_root,
        tree.latest_cut,
        &mut |io: &mut I| {
            let Some(change) = next(io)? else {
                return Ok(None);
            };
            ordered_input(&mut previous, change.term, &change.owner)?;
            admit_owner(io, change.term, &change.owner, change.expected.is_some())?;
            Ok(Some(change))
        },
    )?;
    let mut roots = tree.roots_at_cut.clone();
    if root_id != tree.current_root {
        roots = pages::edit(
            work.dir.raw_io()?,
            roots.as_ref(),
            &[pages::Change {
                key: cut.to_be_bytes().to_vec(),
                expected: None,
                new: Some(root_id.to_be_bytes().to_vec()),
            }],
        )?;
    }
    let directory = work.dir.finish()?;
    io.batch_clear()?;
    Ok(Tree {
        config: tree.config.clone(),
        latest_cut: cut,
        current_root: root_id,
        directory,
        roots_at_cut: roots,
    })
}

fn read_view<'a, I: OwnerKeyIo + ?Sized>(
    io: &'a mut I,
    tree: &Tree,
    cut: u64,
) -> Result<(Work<'a, I>, Node)> {
    tree.config.check()?;
    if cut > tree.latest_cut {
        return Err(fail("query exceeds committed scientific horizon"));
    }
    let (_, raw) = pages::seek(
        io,
        tree.roots_at_cut.as_ref(),
        Some(&cut.to_be_bytes()),
        true,
        false,
    )?
    .ok_or_else(|| fail("root-at-cut coverage absent"))?;
    let id = u64::from_be_bytes(
        raw.as_slice()
            .try_into()
            .map_err(|_| fail("root-at-cut value malformed"))?,
    );
    let dir = Directory::new(io, tree.directory.clone())?;
    let mut work = Work {
        dir,
        config: tree.config.clone(),
        keys: Keys::default(),
        cut,
        loaded: 0,
        read_nodes: None,
        originals: None,
    };
    let root = work.load(id)?;
    if root.lo != Bound::Minus || root.hi != Bound::Plus {
        return Err(fail("historical root keyspace mismatch"));
    }
    Ok((work, root))
}

/// One exact held-view query, never a detachable or cross-call trust cache.
/// The caller must keep the borrowed IO/dictionary roots and snapshot unchanged
/// until finish/drop. Only already authenticated nodes are reused; selected
/// routing coverage and parent/child rectangles are checked on every traversal.
pub(crate) struct ReadSession<'a, I: OwnerKeyIo + ?Sized> {
    work: Work<'a, I>,
    root: Node,
    directory: Option<pages::Root>,
    failed: bool,
}
impl<'a, I: OwnerKeyIo + ?Sized> ReadSession<'a, I> {
    pub(crate) fn new(io: &'a mut I, tree: &Tree, cut: u64) -> Result<Self> {
        let (mut work, root) = read_view(io, tree, cut)?;
        work.read_nodes = Some(ReadNodes::default());
        Ok(Self { work, root, directory: tree.directory.clone(), failed: false })
    }
    fn usable(&self) -> Result<()> {
        if self.failed { Err(fail("read session is poisoned")) } else { Ok(()) }
    }
    pub(crate) fn seek(&mut self, term: u64, lower: Option<&[u8]>, strict: bool) -> Result<Option<Row>> {
        self.usable()?;
        let result = (|| {
            if lower.is_some_and(|owner| owner.len() > MAX_OWNER_BYTES) {
                return Err(fail("query outside prototype envelope"));
            }
            let mut rows = Vec::new();
            let mut bytes = 0;
            self.work.scan(self.root.clone(), self.work.cut, term, lower, strict,
                1, true, &mut rows, &mut bytes)?;
            Ok(rows.pop())
        })();
        self.failed |= result.is_err();
        result
    }
    pub(crate) fn get(&mut self, term: u64, owner: &[u8]) -> Result<Option<Row>> {
        self.usable()?;
        let result = if owner.len() > MAX_OWNER_BYTES {
            Err(fail("point key exceeds prototype envelope"))
        } else {
            self.work.get(self.root.clone(), self.work.cut, term, owner, true)
        };
        self.failed |= result.is_err();
        result
    }
    // Source hydration uses the SAME borrowed read view between seeks; this is
    // not permission to mutate its pages, dictionaries, manifest or snapshot.
    pub(crate) fn io(&mut self) -> Result<&mut I> {
        self.usable()?;
        self.work.dir.raw_io()
    }
    pub(crate) fn finish(self) -> Result<u64> {
        self.usable()?;
        let loads = self.work.loaded;
        if self.work.dir.finish()? != self.directory {
            return Err(fail("read session mutated page directory"));
        }
        Ok(loads)
    }
}

fn scan_from_at<I: OwnerKeyIo + ?Sized>(
    io: &mut I,
    tree: &Tree,
    cut: u64,
    term: u64,
    lower: Option<&[u8]>,
    strict: bool,
    limit: usize,
) -> Result<(Vec<Row>, u64)> {
    if limit == 0
        || limit > MAX_RESULT_ROWS
        || lower.is_some_and(|owner| owner.len() > MAX_OWNER_BYTES)
    {
        return Err(fail("query outside prototype envelope"));
    }
    let (mut work, root) = read_view(io, tree, cut)?;
    let mut output = Vec::new();
    let mut bytes = 0;
    work.scan(
        root,
        cut,
        term,
        lower,
        strict,
        limit,
        true,
        &mut output,
        &mut bytes,
    )?;
    let count = work.loaded;
    let unchanged = work.dir.finish()?;
    if unchanged != tree.directory {
        return Err(fail("read mutated page directory"));
    }
    Ok((output, count))
}

/// Exclusive owner continuation. Page count is temporal-body loads only;
/// directory/key I/O is separately owned. Logical cut is never native generation.
pub fn scan_at<I: OwnerKeyIo + ?Sized>(
    io: &mut I,
    tree: &Tree,
    cut: u64,
    term: u64,
    after: Option<&[u8]>,
    limit: usize,
) -> Result<(Vec<Row>, u64)> {
    scan_from_at(io, tree, cut, term, after, true, limit)
}

/// Authenticated first owner at/after the bound; strict excludes an equal owner.
/// Query keys need not exist in key custody and are never inserted by a read.
pub fn seek_at<I: OwnerKeyIo + ?Sized>(
    io: &mut I,
    tree: &Tree,
    cut: u64,
    term: u64,
    lower: Option<&[u8]>,
    strict: bool,
) -> Result<(Option<Row>, u64)> {
    let (mut rows, loads) = scan_from_at(io, tree, cut, term, lower, strict, 1)?;
    Ok((rows.pop(), loads))
}

/// Exact point read or authenticated absence at one scientific cut.
pub fn get_at<I: OwnerKeyIo + ?Sized>(
    io: &mut I,
    tree: &Tree,
    cut: u64,
    term: u64,
    owner: &[u8],
) -> Result<(Option<Row>, u64)> {
    if owner.len() > MAX_OWNER_BYTES {
        return Err(fail("point key exceeds prototype envelope"));
    }
    let (mut work, root) = read_view(io, tree, cut)?;
    let row = work.get(root, cut, term, owner, true)?;
    let count = work.loaded;
    if work.dir.finish()? != tree.directory {
        return Err(fail("point read mutated page directory"));
    }
    Ok((row, count))
}

#[cfg(test)]
mod read_session_tests {
    use super::*;

    // This adapter isolates the optional custody borrow: all ordinary IO is a
    // test failure, so a fallback or duplicate key fetch cannot pass unnoticed.
    struct SharedOwner {
        raw: Arc<[u8]>,
        borrows: usize,
        failed: bool,
    }
    impl pages::PageIo for SharedOwner {
        fn get(&mut self, _: u64) -> Result<Vec<u8>> { unreachable!() }
        fn allocate(&mut self) -> Result<u64> { unreachable!() }
        fn put(&mut self, _: u64, _: Vec<u8>) -> Result<()> { unreachable!() }
        fn retire(&mut self, _: u64) -> Result<()> { unreachable!() }
    }
    impl OwnerKeyIo for SharedOwner {
        fn owner_key(&mut self, _: OwnerId) -> Result<Vec<u8>> { unreachable!() }
        fn writer_owner_key_shared(&mut self, _: OwnerId) -> Option<Result<Arc<[u8]>>> {
            self.borrows += 1;
            Some(if self.failed { Err("custody unavailable".into()) } else { Ok(self.raw.clone()) })
        }
        fn owner_id(&mut self, _: &Hash) -> Result<OwnerId> { unreachable!() }
        fn value_id(&mut self, _: u64, _: &Hash) -> Result<ValueId> { unreachable!() }
        fn value_hash(&mut self, _: u64, _: ValueId) -> Result<Hash> { unreachable!() }
        fn validate_term(&mut self, _: u64) -> Result<()> { Ok(()) }
        fn retain_owner_key(&mut self, _: Hash, _: &[u8]) -> Result<()> { unreachable!() }
        fn count(&mut self, _: &str, _: u64) { unreachable!() }
        fn batch_clear(&mut self) -> Result<()> { unreachable!() }
        fn batch_get(&mut self, _: &[u8]) -> Result<Option<Vec<u8>>> { unreachable!() }
        fn batch_put(&mut self, _: &[u8], _: &[u8]) -> Result<()> { unreachable!() }
        fn batch_remove(&mut self, _: &[u8]) -> Result<()> { unreachable!() }
        fn batch_seek(&mut self, _: &[u8], _: Option<&[u8]>) -> Result<Option<(Vec<u8>, Vec<u8>)>> { unreachable!() }
    }

    #[test]
    fn temporal_writer_keys_share_custody_without_second_residency_or_error_bypass() {
        let mut io = SharedOwner { raw: Arc::from(b"owner-a".as_slice()), borrows: 0, failed: false };
        let mut keys = Keys::default();
        let a = keys.get(&mut io, OwnerId(1)).unwrap();
        let b = keys.get(&mut io, OwnerId(1)).unwrap();
        assert!(Arc::ptr_eq(&a, &b));
        assert!(Arc::ptr_eq(&a, &io.raw));
        assert_eq!(io.borrows, 2); // Current custody is consulted even on reuse.
        assert!(keys.values.is_empty());
        assert!(keys.order.is_empty());
        assert_eq!(keys.bytes, 0);
        io.failed = true;
        assert_eq!(keys.get(&mut io, OwnerId(1)).unwrap_err(), "custody unavailable");
        assert_eq!(io.borrows, 3);
        assert_eq!(a.as_ref(), b"owner-a");
    }

    #[test]
    fn temporal_writer_keys_preserve_owner_envelope_checks() {
        let mut io = SharedOwner { raw: Arc::from(b"owner-a".as_slice()), borrows: 0, failed: false };
        let mut keys = Keys::default();
        assert!(keys.get(&mut io, OwnerId(0)).is_err());
        io.raw = vec![0; MAX_OWNER_BYTES + 1].into();
        assert!(keys.get(&mut io, OwnerId(1)).is_err());
        assert!(keys.values.is_empty());
        assert_eq!(keys.bytes, 0);
    }

    #[test]
    fn temporal_page_validation_uses_authenticated_fences_order_and_versions() {
        let mut io = Memory::default();
        let mut key = |raw: &[u8]| {
            let digest = key_hash(raw);
            io.retain_owner_key(digest, raw).unwrap();
            Key { term: 1, owner: io.owner_id(&digest).unwrap() }
        };
        // Reverse allocation order deliberately. All these keys share a term.
        let hi = key(b"c");
        let mid = key(b"b");
        let lo = key(b"a");
        let value = io.value_id(1, &[7; 32]).unwrap();
        let mut work = Work {
            dir: Directory::new(&mut io, None).unwrap(), config: Config::default(),
            keys: Keys::default(), cut: 5, loaded: 0, read_nodes: None, originals: None,
        };
        let node = |height, body| Node { id: 4, height, lo: Bound::Key(lo), hi: Bound::Key(hi),
            born: 0, end: INF, body };
        let row = |key, born, end| Leaf { key, born, end, value };
        let leaf = |rows| node(0, Body::Leaf(rows));
        work.validate(&leaf(vec![row(lo, 0, 3), row(lo, 3, 4), row(lo, 5, INF), row(mid, 0, INF)])).unwrap();
        assert!(work.validate(&leaf(vec![row(hi, 0, INF)])).is_err());
        assert!(work.validate(&leaf(vec![row(mid, 0, INF), row(lo, 0, INF)])).is_err());
        assert!(work.validate(&leaf(vec![row(lo, 0, 4), row(lo, 3, INF)])).is_err());
        assert!(work.validate(&leaf(vec![Leaf { value: ValueId(999), ..row(lo, 0, INF) }])).is_err());

        let router = |lo, hi, born, end| Router {
            lo: Bound::Key(lo), hi: Bound::Key(hi), born, end, child: 2,
        };
        let branch = |rows| node(1, Body::Branch(rows));
        work.validate(&branch(vec![router(lo, mid, 0, 3), router(lo, mid, 3, INF), router(mid, hi, 0, INF)])).unwrap();
        assert!(work.validate(&branch(vec![router(mid, mid, 0, INF)])).is_err());
        assert!(work.validate(&branch(vec![router(lo, mid, 3, INF), router(lo, mid, 0, 3)])).is_err());
        let missing = Key { term: 2, owner: OwnerId(999) };
        let bad = Node { hi: Bound::Key(missing), ..leaf(Vec::new()) };
        assert!(work.validate(&bad).is_err());
    }

    #[test]
    fn temporal_key_cache_retains_small_cyclic_working_set_above_1024() {
        let mut io = Memory::default();
        let mut cache = Keys::default();
        for i in 0..2048 {
            let raw = format!("owner-{i:05}").into_bytes();
            io.retain_owner_key(key_hash(&raw), &raw).unwrap();
        }
        for id in 1..=2048 {
            cache.get(&mut io, OwnerId(id)).unwrap();
        }
        let reads = io.owner_key_loads;
        for _ in 0..2 {
            for id in 1..=2048 {
                assert_eq!(cache.get(&mut io, OwnerId(id)).unwrap().as_ref(), format!("owner-{:05}", id - 1).as_bytes());
            }
        }
        assert_eq!(io.owner_key_loads, reads);
        assert_eq!(cache.values.len(), 2048);
        assert_eq!(cache.bytes, cache.values.values().map(|raw| raw.len() + KEY_CACHE_ENTRY_BYTES).sum::<usize>());
        assert!(cache.bytes <= KEY_CACHE_BYTES);
        let mut fresh = Keys::default();
        fresh.get(&mut io, OwnerId(1)).unwrap();
        assert_eq!(io.owner_key_loads, reads + 1);
    }

    #[test]
    fn temporal_key_cache_charges_metadata_and_reloads_byte_evictions() {
        let mut io = Memory::default();
        let mut cache = Keys::default();
        for i in 0..40 {
            let mut raw = format!("owner-{i:05}").into_bytes();
            raw.resize(MAX_OWNER_BYTES, b'x');
            io.retain_owner_key(key_hash(&raw), &raw).unwrap();
            cache.get(&mut io, OwnerId(i + 1)).unwrap();
            assert!(cache.bytes <= KEY_CACHE_BYTES);
            assert!(cache.values.len() <= KEY_CACHE_ITEMS);
            assert_eq!(cache.values.len(), cache.order.len());
            assert_eq!(cache.bytes, cache.values.values().map(|raw| raw.len() + KEY_CACHE_ENTRY_BYTES).sum::<usize>());
        }
        assert!(!cache.values.contains_key(&OwnerId(1)));
        let reads = io.owner_key_loads;
        cache.get(&mut io, OwnerId(1)).unwrap();
        assert_eq!(io.owner_key_loads, reads + 1);
        assert!(cache.bytes <= KEY_CACHE_BYTES);
    }

    fn fixture() -> (Memory, Tree) {
        let mut io = Memory::default();
        let rows = (1..=4).flat_map(|term| (0..12).map(move |owner| Row {
            term,
            owner: format!("owner-{owner:02}").into_bytes(),
            value: [term as u8; 32],
        })).collect::<Vec<_>>();
        let tree = create_with_genesis(&mut io, Config { leaf_q: 2, branch_q: 2 }, &rows).unwrap();
        let tree = apply(&mut io, &tree, 7, &[
            Change { term: 1, owner: b"owner-03".to_vec(), expected: Some([1; 32]), new: Some([9; 32]) },
            Change { term: 2, owner: b"owner-05".to_vec(), expected: Some([2; 32]), new: None },
        ]).unwrap();
        (io, tree)
    }

    #[test]
    fn temporal_read_session_matches_held_current_bounds_and_absence_with_less_io() {
        let (original, tree) = fixture();
        for cut in [0, 7] {
            let mut ordinary = original.clone();
            let mut shared = original.clone();
            ordinary.loads = 0;
            shared.loads = 0;
            let mut reader = ReadSession::new(&mut shared, &tree, cut).unwrap();
            for _ in 0..2 {
                for term in [1, 2, 3, 99] {
                    for lower in [None, Some(b"owner-03".as_slice()), Some(b"owner-99".as_slice())] {
                        for strict in [false, true] {
                            let wanted = seek_at(&mut ordinary, &tree, cut, term, lower, strict).unwrap().0;
                            assert_eq!(reader.seek(term, lower, strict).unwrap(), wanted);
                        }
                    }
                    for owner in [b"owner-03".as_slice(), b"owner-05".as_slice(), b"missing".as_slice()] {
                        assert_eq!(reader.get(term, owner).unwrap(), get_at(&mut ordinary, &tree, cut, term, owner).unwrap().0);
                    }
                }
            }
            reader.finish().unwrap();
            assert!(shared.loads < ordinary.loads);
            assert!(shared.metrics.get("temporal_read_node_cache_hits").copied().unwrap_or(0) > 0);
            assert_eq!(shared.pages, original.pages);
            assert_eq!(shared.keys, original.keys);
            assert_eq!(shared.owner_ids, original.owner_ids);
            assert_eq!(shared.value_ids, original.value_ids);
            assert_eq!(shared.next, original.next);
            assert_eq!(shared.writes, original.writes);
            assert_eq!(shared.batch, original.batch);
        }
    }

    #[test]
    fn temporal_read_session_never_reuses_authority_across_views_or_errors() {
        let (mut io, tree) = fixture();
        {
            let mut reader = ReadSession::new(&mut io, &tree, 7).unwrap();
            assert!(reader.get(1, b"owner-03").unwrap().is_some());
            reader.finish().unwrap();
        }
        let mut bad_directory = tree.clone();
        bad_directory.directory = None;
        assert!(ReadSession::new(&mut io, &bad_directory, 7).is_err());
        assert!(ReadSession::new(&mut io, &tree, 8).is_err());
        let mut damaged = io.clone();
        damaged.pages.get_mut(&tree.current_root).unwrap()[0] ^= 1;
        assert!(ReadSession::new(&mut damaged, &tree, 7).is_err());
        let mut missing = io.clone();
        missing.pages.remove(&tree.current_root);
        assert!(ReadSession::new(&mut missing, &tree, 7).is_err());
        let mut wrong_keys = io.clone();
        for raw in wrong_keys.keys.values_mut() { raw[0] ^= 1; }
        assert!(ReadSession::new(&mut wrong_keys, &tree, 7).is_err());
        let mut reader = ReadSession::new(&mut io, &tree, 7).unwrap();
        assert!(reader.get(1, &vec![0; MAX_OWNER_BYTES + 1]).is_err());
        assert!(reader.seek(99, None, false).is_err());
        assert!(reader.finish().is_err());
    }

    #[test]
    fn temporal_read_session_authenticates_new_nodes_and_rejects_rehashed_malformed_body() {
        let (original, tree) = fixture();
        let mut probe = original.clone();
        probe.temporal_reads.clear();
        let mut reader = ReadSession::new(&mut probe, &tree, 7).unwrap();
        assert!(reader.seek(1, None, false).unwrap().is_some());
        reader.finish().unwrap();
        let child = *probe.temporal_reads.keys().find(|id| **id != tree.current_root).unwrap();
        let mut corrupt_child = original.clone();
        corrupt_child.pages.get_mut(&child).unwrap()[0] ^= 1;
        let mut reader = ReadSession::new(&mut corrupt_child, &tree, 7).unwrap();
        assert!(reader.seek(1, None, false).is_err());
        assert!(reader.get(99, b"missing").is_err());
        assert!(reader.finish().is_err());

        // Authenticate the changed bytes through a new directory root: body
        // structure/codec validation must still reject them on the first touch.
        let mut malformed = original.clone();
        let mut changed = tree.clone();
        let mut raw = malformed.pages[&tree.current_root].clone();
        raw[0] ^= 1;
        let mut directory = Directory::new(&mut malformed, tree.directory.clone()).unwrap();
        pages::PageIo::put(&mut directory, tree.current_root, raw).unwrap();
        changed.directory = directory.finish().unwrap();
        assert_eq!(changed.current_root, tree.current_root);
        assert_ne!(changed.directory, tree.directory);
        assert!(ReadSession::new(&mut malformed, &changed, 7).is_err());
    }

    #[test]
    fn temporal_read_session_node_cache_is_byte_and_entry_bounded() {
        let (mut io, tree) = fixture();
        let (mut work, node) = read_view(&mut io, &tree, 7).unwrap();
        let raw = pages::PageIo::get(&mut work.dir, node.id).unwrap();
        let mut cache = ReadNodes::default();
        for id in 1..=(READ_NODE_CACHE_ENTRIES as u64 * 3) {
            let mut item = node.clone();
            item.id = id;
            cache.insert(&item, &raw);
            assert!(cache.bytes <= READ_NODE_CACHE_BYTES);
            assert!(cache.values.len() <= READ_NODE_CACHE_ENTRIES);
            assert_eq!(cache.values.len(), cache.order.len());
        }
        assert!(cache.get(1).is_none());
        let mut oversized = node.clone();
        oversized.id = u64::MAX;
        cache.insert(&oversized, &vec![0; READ_NODE_CACHE_BYTES]);
        assert!(cache.get(u64::MAX).is_none());
    }
}

// These prefixes belong only to structural audit. The engine supplies a
// committed-view audit workspace; ordinary mutation scratch cannot authorize
// durable writes through this interface.
const AUDIT_META: &[u8] = b"aM";
const AUDIT_INCOMING: &[u8] = b"aI";

fn audit_clear<I: OwnerKeyIo + ?Sized>(io: &mut I) -> Result<()> {
    for prefix in [AUDIT_META, AUDIT_INCOMING] {
        while let Some((key, _)) = io.batch_seek(prefix, None)? {
            io.batch_remove(&key)?;
        }
    }
    Ok(())
}
fn audit_meta_key(id: u64) -> Vec<u8> {
    let mut key = AUDIT_META.to_vec();
    key.extend_from_slice(&id.to_be_bytes());
    key
}
fn audit_metadata<I: OwnerKeyIo + ?Sized>(io: &mut I, node: &Node) -> Result<()> {
    let mut raw = vec![node.height];
    put_bound(&mut raw, node.lo);
    put_bound(&mut raw, node.hi);
    put64(&mut raw, node.born);
    put64(&mut raw, node.end);
    io.batch_put(&audit_meta_key(node.id), &raw)
}
fn audit_incoming<I: OwnerKeyIo + ?Sized>(
    io: &mut I,
    child: u64,
    born: u64,
    end: u64,
    root: bool,
    parent_height: u8,
    lo: Bound,
    hi: Bound,
    sequence: &mut u64,
) -> Result<()> {
    // The serial preserves duplicate edges rather than overwriting evidence of
    // an alias. Records are ordered by child, birth and end, independent of ID
    // allocation order or the number of parents over a retained lifetime.
    let mut key = AUDIT_INCOMING.to_vec();
    for value in [child, born, end, *sequence] {
        key.extend_from_slice(&value.to_be_bytes());
    }
    *sequence = sequence
        .checked_add(1)
        .ok_or_else(|| fail("audit edge count overflow"))?;
    let mut raw = vec![u8::from(root), parent_height];
    put_bound(&mut raw, lo);
    put_bound(&mut raw, hi);
    io.batch_put(&key, &raw)
}
fn audit_root_interval<I: OwnerKeyIo + ?Sized>(
    io: &mut I,
    id: u64,
    born: u64,
    end: u64,
    sequence: &mut u64,
) -> Result<()> {
    let raw = io
        .batch_get(&audit_meta_key(id))?
        .ok_or_else(|| fail("audit root selection references an absent page"))?;
    let mut d = Decoder { raw: &raw, at: 0 };
    let _height = d.byte()?;
    let lo = d.bound()?;
    let hi = d.bound()?;
    let page_born = d.u64()?;
    let page_end = d.u64()?;
    if d.at != raw.len()
        || born >= end
        || lo != Bound::Minus
        || hi != Bound::Plus
        || born < page_born
        || end > page_end
    {
        return Err(fail("audit root selection exceeds its page rectangle"));
    }
    audit_incoming(io, id, born, end, true, 0, lo, hi, sequence)
}

struct AuditEdge {
    key: Vec<u8>,
    child: u64,
    born: u64,
    end: u64,
    root: bool,
    parent_height: u8,
    lo: Bound,
    hi: Bound,
}
fn audit_next_edge<I: OwnerKeyIo + ?Sized>(
    io: &mut I,
    after: Option<&[u8]>,
) -> Result<Option<AuditEdge>> {
    let Some((key, raw)) = io.batch_seek(AUDIT_INCOMING, after)? else {
        return Ok(None);
    };
    if key.len() != AUDIT_INCOMING.len() + 32 {
        return Err(fail("audit incoming transport key shape"));
    }
    let at = AUDIT_INCOMING.len();
    let child = u64::from_be_bytes(key[at..at + 8].try_into().unwrap());
    let born = u64::from_be_bytes(key[at + 8..at + 16].try_into().unwrap());
    let end = u64::from_be_bytes(key[at + 16..at + 24].try_into().unwrap());
    let mut d = Decoder { raw: &raw, at: 0 };
    let root = match d.byte()? {
        0 => false,
        1 => true,
        _ => return Err(fail("audit incoming role shape")),
    };
    let parent_height = d.byte()?;
    let lo = d.bound()?;
    let hi = d.bound()?;
    if d.at != raw.len() {
        return Err(fail("audit incoming transport value shape"));
    }
    Ok(Some(AuditEdge {
        key,
        child,
        born,
        end,
        root,
        parent_height,
        lo,
        hi,
    }))
}

/// Read-only conversion/qualification audit, not an ordinary query or save
/// prerequisite. The caller supplies a consistent snapshot, authenticated Tree,
/// and operation-local ordered scratch. Scratch writes never authorize index
/// writes. Only aM/aI records are cleared here, on entry and on every return.
/// The engine wrapper separately owns its complete audit-workspace lifecycle.
///
/// max_pages retains the combined physical-page admission bound. Resident
/// graph state is a compact ID set/vector, one fixed-size temporal body, its
/// bounded local event probes, and the canonical-key cache. Incoming lifetime
/// intervals and fixed page metadata spill through scratch; no page bodies or
/// per-page incoming history are retained as a whole. This is not an RSS bound.
///
/// Every published page/record lifetime and every root selection is checked
/// through latest_cut, inclusive. Export starts only after complete structural
/// validation, preserves physical fragments including OPEN_END, and does not
/// logically merge copies. Callback/custody failures may leave partial external
/// export, which the caller must discard. Callback-retained memory is external.
pub fn audit<I: OwnerKeyIo + ?Sized, F>(
    io: &mut I,
    tree: &Tree,
    max_pages: usize,
    mut export: F,
) -> Result<AuditSummary>
where
    F: FnMut(LeafFragment) -> Result<()>,
{
    audit_clear(io)?;
    let result = audit_stream(io, tree, max_pages, &mut export);
    let cleanup = audit_clear(io);
    match (result, cleanup) {
        (Err(error), _) | (Ok(_), Err(error)) => Err(error),
        (Ok(summary), Ok(())) => Ok(summary),
    }
}
fn audit_stream<I: OwnerKeyIo + ?Sized, F>(
    io: &mut I,
    tree: &Tree,
    max_pages: usize,
    export: &mut F,
) -> Result<AuditSummary>
where
    F: FnMut(LeafFragment) -> Result<()>,
{
    tree.config.check()?;
    if max_pages == 0 || tree.latest_cut == INF || tree.current_root == 0 {
        return Err(fail("invalid complete-audit envelope or manifest horizon"));
    }
    let directory = tree
        .directory
        .as_ref()
        .ok_or_else(|| fail("audit requires a temporal page directory"))?;
    let roots = tree
        .roots_at_cut
        .as_ref()
        .ok_or_else(|| fail("audit requires a root-at-cut directory"))?;
    let horizon = tree.latest_cut + 1;
    let mut page_ids = BTreeSet::new();
    let mut body_ids = Vec::new();
    pages::audit(
        io,
        Some(directory),
        &mut page_ids,
        max_pages,
        &mut |key, value| {
            if key.len() != 8 || value.len() != 32 || body_ids.len() >= max_pages {
                return Err(fail("audit invalid or excessive temporal directory entry"));
            }
            let id = u64::from_be_bytes(key.try_into().unwrap());
            if id == 0 || body_ids.last().is_some_and(|previous| *previous >= id) {
                return Err(fail("audit invalid temporal directory ID order"));
            }
            body_ids.push(id);
            Ok(())
        },
    )?;
    if body_ids.is_empty() {
        return Err(fail("audit temporal page directory is empty"));
    }
    let mut work = Work {
        dir: Directory::new(io, tree.directory.clone())?,
        config: tree.config.clone(),
        keys: Keys::default(),
        cut: tree.latest_cut,
        loaded: 0,
        read_nodes: None,
        originals: None,
    };
    let mut leaf_rows = 0u64;
    let mut router_rows = 0usize;
    let mut sequence = 0u64;
    for &id in &body_ids {
        if page_ids.len() >= max_pages || !page_ids.insert(id) {
            return Err(fail(
                "audit page envelope exceeded or physical roles aliased",
            ));
        }
        let node = work.load(id)?;
        if node.born > tree.latest_cut || (node.end != INF && node.end > tree.latest_cut) {
            return Err(fail("audit page has an unpublished lifetime event"));
        }
        for bound in [node.lo, node.hi] {
            if let Bound::Key(key) = bound {
                work.keys.get(work.dir.raw_io()?, key.owner)?;
            }
        }
        audit_metadata(work.dir.raw_io()?, &node)?;
        match &node.body {
            Body::Leaf(rows) => {
                leaf_rows = leaf_rows
                    .checked_add(rows.len() as u64)
                    .ok_or_else(|| fail("audit leaf record count overflow"))?;
                for row in rows {
                    if row.born > tree.latest_cut || (row.end != INF && row.end > tree.latest_cut) {
                        return Err(fail("audit leaf has an unpublished lifetime event"));
                    }
                    work.keys.get(work.dir.raw_io()?, row.key.owner)?;
                }
            }
            Body::Branch(rows) => {
                router_rows = router_rows
                    .checked_add(rows.len())
                    .ok_or_else(|| fail("audit router count overflow"))?;
                for row in rows {
                    if row.born > tree.latest_cut || (row.end != INF && row.end > tree.latest_cut) {
                        return Err(fail("audit router has an unpublished lifetime event"));
                    }
                    for bound in [row.lo, row.hi] {
                        if let Bound::Key(key) = bound {
                            work.keys.get(work.dir.raw_io()?, key.owner)?;
                        }
                    }
                    audit_incoming(
                        work.dir.raw_io()?,
                        row.child,
                        row.born,
                        row.end,
                        false,
                        node.height,
                        row.lo,
                        row.hi,
                        &mut sequence,
                    )?;
                }
            }
        }
    }
    let max_root_intervals = body_ids
        .len()
        .checked_add(router_rows)
        .ok_or_else(|| fail("audit root interval envelope overflow"))?;
    // First authenticate every ordinary directory page and count summary. The
    // row stream below then uses bounded seeks, since a PageIo callback cannot
    // also borrow that same io to write operation-local scratch.
    pages::audit(
        work.dir.raw_io()?,
        Some(roots),
        &mut page_ids,
        max_pages,
        &mut |_, _| Ok(()),
    )?;
    let mut lower = None;
    let mut previous_cut = None;
    let mut pending_root: Option<(u64, u64)> = None;
    let mut root_intervals = 0usize;
    while let Some((key, value)) = pages::seek(
        work.dir.raw_io()?,
        Some(roots),
        lower.as_deref(),
        false,
        lower.is_some(),
    )? {
        if key.len() != 8 || value.len() != 8 {
            return Err(fail("audit invalid root-at-cut entry"));
        }
        let cut = u64::from_be_bytes(key.as_slice().try_into().unwrap());
        let id = u64::from_be_bytes(value.as_slice().try_into().unwrap());
        if id == 0
            || cut > tree.latest_cut
            || previous_cut.is_some_and(|previous| previous >= cut)
            || (previous_cut.is_none() && cut != 0)
        {
            return Err(fail("audit root-at-cut order or genesis is invalid"));
        }
        if let Some((born, previous_id)) = pending_root {
            if previous_id != id {
                if root_intervals >= max_root_intervals {
                    return Err(fail("audit root-role interval envelope exceeded"));
                }
                audit_root_interval(work.dir.raw_io()?, previous_id, born, cut, &mut sequence)?;
                root_intervals += 1;
                pending_root = Some((cut, id));
            }
        } else {
            pending_root = Some((cut, id));
        }
        previous_cut = Some(cut);
        lower = Some(key);
    }
    let (born, id) = pending_root.ok_or_else(|| fail("audit root timeline is empty"))?;
    if id != tree.current_root || root_intervals >= max_root_intervals {
        return Err(fail("audit current root or root interval envelope differs"));
    }
    audit_root_interval(work.dir.raw_io()?, id, born, horizon, &mut sequence)?;
    root_intervals += 1;

    // Merge the ordered incoming stream with ordered body IDs. An edge to any
    // nonexistent child cannot hide outside the per-page validation loops.
    let mut incoming = audit_next_edge(work.dir.raw_io()?, None)?;
    let mut consumed = 0u64;
    for &id in &body_ids {
        let node = work.load(id)?;
        let end = node.end.min(horizon);
        let mut probes = BTreeSet::from([node.born]);
        let mut add_events = |born: u64, event_end: u64| {
            probes.insert(born);
            if event_end < end {
                probes.insert(event_end);
            }
        };
        match &node.body {
            Body::Leaf(rows) => {
                for row in rows {
                    add_events(row.born, row.end);
                }
            }
            Body::Branch(rows) => {
                for row in rows {
                    add_events(row.born, row.end);
                }
            }
        }
        let probes: Vec<_> = probes.into_iter().collect();
        let mut probe = 0;
        let mut next = node.born;
        if incoming.as_ref().is_some_and(|edge| edge.child < id) {
            return Err(fail("audit router references an absent page"));
        }
        if incoming.as_ref().is_none_or(|edge| edge.child != id) {
            return Err(fail("audit found an orphan temporal page"));
        }
        while incoming.as_ref().is_some_and(|edge| edge.child == id) {
            let edge = incoming.take().unwrap();
            if edge.root {
                if node.lo != Bound::Minus
                    || node.hi != Bound::Plus
                    || edge.lo != node.lo
                    || edge.hi != node.hi
                    || edge.born < node.born
                    || edge.end > node.end
                {
                    return Err(fail("audit root selection exceeds its page rectangle"));
                }
            } else if node.height.checked_add(1) != Some(edge.parent_height)
                || node.lo != edge.lo
                || node.hi != edge.hi
                || edge.born < node.born
                || edge.end > node.end
            {
                return Err(fail("audit child differs from its routing rectangle"));
            }
            let edge_end = edge.end.min(horizon);
            if edge.born != next || edge.born >= edge_end || edge_end > end {
                return Err(fail("audit incoming coverage has a gap, overlap or excess"));
            }
            // Incoming role changes and bounded local record endpoints are the
            // complete state-change set. Probe each interval start, then only
            // local events strictly inside that interval.
            work.selected(&node, edge.born, edge.root)?;
            while probe < probes.len() && probes[probe] < edge_end {
                if probes[probe] > edge.born {
                    work.selected(&node, probes[probe], edge.root)?;
                }
                probe += 1;
            }
            next = edge_end;
            consumed = consumed
                .checked_add(1)
                .ok_or_else(|| fail("audit edge count overflow"))?;
            incoming = audit_next_edge(work.dir.raw_io()?, Some(&edge.key))?;
        }
        if next != end {
            return Err(fail("audit incoming coverage does not span page lifetime"));
        }
    }
    if incoming.is_some() || consumed != sequence {
        return Err(fail("audit router references an absent page"));
    }
    // No fragment callback runs before every structural/lifetime check passes.
    for &id in &body_ids {
        let node = work.load(id)?;
        if let Body::Leaf(rows) = &node.body {
            for row in rows {
                let owner = work.keys.get(work.dir.raw_io()?, row.key.owner)?;
                export(LeafFragment {
                    page_id: node.id,
                    term: row.key.term,
                    owner: owner.to_vec(),
                    born: row.born,
                    end: row.end,
                    value: work.dir.raw_io()?.value_hash(row.key.term, row.value)?,
                })?;
            }
        }
    }
    if work.dir.finish()? != tree.directory {
        return Err(fail("complete audit mutated page directory"));
    }
    Ok(AuditSummary {
        pages: body_ids.len() as u64,
        leaf_rows,
        root_intervals: root_intervals as u64,
        page_ids,
    })
}

/// Authenticated physical-fragment pagination, separate from the full graph
/// audit. Ordering is stable page ID, then the encoded leaf row position, not
/// global logical-key order. `after` is strictly after an existing zero-based
/// leaf row position in the same authenticated Tree snapshot. An invalid page,
/// nonleaf cursor or out-of-range row position is an error, not an empty page.
///
/// Limits are 1..=1000 rows and 16 MiB of canonical owner bytes plus fixed row
/// fields. The returned cursor is present only when another fragment exists.
/// Directory navigation and every reached temporal body are authenticated;
/// graph completeness, historical routing and density remain `audit`'s job.
/// Scanning may cross multiple nonleaf/empty pages, so the row limit does not
/// promise a corresponding page-read bound. No catalogue entries are inserted.
pub fn export_fragments<I: OwnerKeyIo + ?Sized>(
    io: &mut I,
    tree: &Tree,
    after: Option<(u64, usize)>,
    limit: usize,
) -> Result<(Vec<LeafFragment>, Option<(u64, usize)>)> {
    tree.config.check()?;
    if limit == 0 || limit > MAX_EXPORT_ROWS || tree.latest_cut == INF {
        return Err(fail("invalid fragment-export envelope or horizon"));
    }
    let directory = tree
        .directory
        .as_ref()
        .ok_or_else(|| fail("fragment export requires a temporal page directory"))?;
    let mut work = Work {
        dir: Directory::new(io, tree.directory.clone())?,
        config: tree.config.clone(),
        keys: Keys::default(),
        cut: tree.latest_cut,
        loaded: 0,
        read_nodes: None,
        originals: None,
    };
    let mut seek_after = after.map(|(id, _)| id.to_be_bytes());
    let mut pending = if let Some((id, index)) = after {
        if id == 0 {
            return Err(fail("invalid fragment cursor page ID"));
        }
        let node = work.load(id)?;
        let Body::Leaf(rows) = &node.body else {
            return Err(fail("fragment cursor does not identify a leaf"));
        };
        if index >= rows.len() {
            return Err(fail("fragment cursor row is outside the leaf"));
        }
        Some((node, index + 1))
    } else {
        None
    };
    let mut out = Vec::new();
    let mut bytes = 0usize;
    let mut last = None;
    let mut more = false;
    'pages: loop {
        let (node, start) = if let Some(value) = pending.take() {
            value
        } else {
            let entry = pages::seek(
                work.dir.raw_io()?,
                Some(directory),
                seek_after.as_ref().map(|key| key.as_slice()),
                false,
                true,
            )?;
            let Some((key, value)) = entry else {
                break;
            };
            if key.len() != 8 || value.len() != 32 {
                return Err(fail(
                    "fragment export encountered an invalid directory entry",
                ));
            }
            let id = u64::from_be_bytes(key.as_slice().try_into().unwrap());
            if id == 0 {
                return Err(fail("fragment export encountered a zero page ID"));
            }
            seek_after = Some(id.to_be_bytes());
            (work.load(id)?, 0)
        };
        if let Body::Leaf(rows) = &node.body {
            for (index, row) in rows.iter().enumerate().skip(start) {
                if out.len() == limit {
                    more = true;
                    break 'pages;
                }
                let owner = work.keys.get(work.dir.raw_io()?, row.key.owner)?;
                let row_bytes = owner.len() + 4 * std::mem::size_of::<u64>() + 32;
                if bytes + row_bytes > MAX_RESULT_BYTES {
                    more = true;
                    break 'pages;
                }
                bytes += row_bytes;
                last = Some((node.id, index));
                out.push(LeafFragment {
                    page_id: node.id,
                    term: row.key.term,
                    owner: owner.to_vec(),
                    born: row.born,
                    end: row.end,
                    value: work.dir.raw_io()?.value_hash(row.key.term, row.value)?,
                });
            }
        }
    }
    let next = if more {
        Some(last.ok_or_else(|| fail("one fragment exceeds the export byte envelope"))?)
    } else {
        None
    };
    if work.dir.finish()? != tree.directory {
        return Err(fail("fragment export mutated page directory"));
    }
    Ok((out, next))
}

#[derive(Clone, Default)]
struct Memory {
    owner_ids: BTreeMap<Hash, OwnerId>,
    value_ids: BTreeMap<Hash, ValueId>,
    next: u64,
    pages: BTreeMap<u64, Vec<u8>>,
    keys: BTreeMap<Hash, Vec<u8>>,
    writes: u64,
    loads: u64,
    owner_key_loads: u64,
    temporal_reads: BTreeMap<u64, u64>,
    temporal_writes: BTreeMap<u64, u64>,
    metrics: BTreeMap<String, u64>,
    batch: BTreeMap<Vec<u8>, Vec<u8>>,
    batch_bytes: usize,
    batch_peak_bytes: usize,
    batch_peak_rows: usize,
}
impl pages::PageIo for Memory {
    fn get(&mut self, id: u64) -> Result<Vec<u8>> {
        self.loads += 1;
        let raw = self
            .pages
            .get(&id)
            .cloned()
            .ok_or_else(|| fail("guard missing page"))?;
        if raw.starts_with(MAGIC) {
            *self.temporal_reads.entry(id).or_default() += 1;
        }
        Ok(raw)
    }
    fn allocate(&mut self) -> Result<u64> {
        self.next = self
            .next
            .checked_add(1)
            .ok_or_else(|| fail("guard allocator overflow"))?;
        Ok(self.next)
    }
    fn put(&mut self, id: u64, raw: Vec<u8>) -> Result<()> {
        self.writes += 1;
        if raw.starts_with(MAGIC) {
            *self.temporal_writes.entry(id).or_default() += 1;
        }
        self.pages.insert(id, raw);
        Ok(())
    }
    fn retire(&mut self, id: u64) -> Result<()> {
        self.pages
            .remove(&id)
            .ok_or_else(|| fail("guard retired absent page"))?;
        Ok(())
    }
}
impl OwnerKeyIo for Memory {
    fn count(&mut self, key: &str, n: u64) {
        *self.metrics.entry(key.into()).or_default() += n;
    }
    fn owner_key(&mut self, id: OwnerId) -> Result<Vec<u8>> {
        self.owner_key_loads += 1;
        let digest = self
            .owner_ids
            .iter()
            .find(|(_, v)| **v == id)
            .map(|(k, _)| *k)
            .ok_or_else(|| fail("guard missing owner ID"))?;
        let raw = self
            .keys
            .get(&digest)
            .cloned()
            .ok_or_else(|| fail("guard missing owner key"))?;
        if key_hash(&raw) != digest {
            return Err(fail("guard owner digest differs"));
        }
        Ok(raw)
    }
    fn owner_id(&mut self, digest: &Hash) -> Result<OwnerId> {
        self.owner_ids
            .get(digest)
            .copied()
            .ok_or_else(|| fail("guard owner ID absent"))
    }
    fn value_id(&mut self, _: u64, digest: &Hash) -> Result<ValueId> {
        let next = ValueId(self.value_ids.len() as u64 + 2);
        Ok(*self.value_ids.entry(*digest).or_insert(next))
    }
    fn value_hash(&mut self, _: u64, id: ValueId) -> Result<Hash> {
        self.value_ids
            .iter()
            .find(|(_, v)| **v == id)
            .map(|(k, _)| *k)
            .ok_or_else(|| fail("guard value ID absent"))
    }
    fn validate_term(&mut self, term: u64) -> Result<()> {
        if term == 0 {
            Err(fail("guard term zero"))
        } else {
            Ok(())
        }
    }
    fn retain_owner_key(&mut self, id: Hash, raw: &[u8]) -> Result<()> {
        if key_hash(raw) != id {
            return Err(fail("guard key digest mismatch"));
        }
        if let Some(old) = self.keys.get(&id) {
            if old != raw {
                return Err(fail("guard key collision"));
            }
        } else {
            self.keys.insert(id, raw.to_vec());
            self.owner_ids
                .insert(id, OwnerId(self.owner_ids.len() as u64 + 1));
        }
        Ok(())
    }
    fn batch_clear(&mut self) -> Result<()> {
        self.batch.clear();
        self.batch_bytes = 0;
        Ok(())
    }
    fn batch_get(&mut self, key: &[u8]) -> Result<Option<Vec<u8>>> {
        Ok(self.batch.get(key).cloned())
    }
    fn batch_put(&mut self, key: &[u8], value: &[u8]) -> Result<()> {
        if key.is_empty() || key.len() > 256 * 1024 || value.len() > 2 * 1024 * 1024 {
            return Err(fail("guard workspace record exceeds transport envelope"));
        }
        let previous = self.batch.get(key).map_or(0, |raw| key.len() + raw.len());
        let bytes = self.batch_bytes - previous + key.len() + value.len();
        // This is a bounded in-memory fixture, not a claim that native scratch
        // avoids SQLite spill or that arbitrary cut sizes fit this allowance.
        if bytes > 64 * 1024 * 1024 {
            return Err(fail("guard workspace exceeds its 64-MiB fixture envelope"));
        }
        self.batch.insert(key.to_vec(), value.to_vec());
        self.batch_bytes = bytes;
        self.batch_peak_bytes = self.batch_peak_bytes.max(bytes);
        self.batch_peak_rows = self.batch_peak_rows.max(self.batch.len());
        Ok(())
    }
    fn batch_remove(&mut self, key: &[u8]) -> Result<()> {
        if let Some(raw) = self.batch.remove(key) {
            self.batch_bytes -= key.len() + raw.len();
        }
        Ok(())
    }
    fn batch_seek(
        &mut self,
        prefix: &[u8],
        after: Option<&[u8]>,
    ) -> Result<Option<(Vec<u8>, Vec<u8>)>> {
        use std::ops::Bound::{Excluded, Included, Unbounded};
        let start = match after {
            Some(key) if key >= prefix => Excluded(key),
            _ => Included(prefix),
        };
        Ok(self
            .batch
            .range::<[u8], _>((start, Unbounded))
            .next()
            .filter(|(key, _)| key.starts_with(prefix))
            .map(|(key, raw)| (key.clone(), raw.clone())))
    }
}

/// Fixture evidence for row-at-a-time input, not a claim about SQLite spill or
/// durable recovery. The existing complete-cut guard also uses these streaming
/// cores through the slice wrappers.
fn stream_guard() -> Result<u64> {
    let config = Config {
        leaf_q: 2,
        branch_q: 2,
    };
    let row = |i: usize| Row {
        term: 1,
        owner: format!("stream-{i:04}").into_bytes(),
        value: [1; 32],
    };
    let mut io = Memory::default();
    let mut generated = 0;
    let tree = create_with_genesis_stream(&mut io, config.clone(), |io| {
        io.count("stream_genesis_callbacks", 1);
        if generated == 97 {
            return Ok(None);
        }
        let out = row(generated);
        generated += 1;
        Ok(Some(out))
    })?;
    if tree.latest_cut != 0
        || io.metrics.get("stream_genesis_callbacks") != Some(&98)
        || !io.batch.is_empty()
        || scan_at(&mut io, &tree, 0, 1, None, 1000)?.0 != (0..97).map(row).collect::<Vec<_>>()
    {
        return Err(fail("stream guard genesis population or termination"));
    }
    let change = |i: usize| Change {
        term: 1,
        owner: row(i).owner,
        expected: (i < 97).then_some([1; 32]),
        new: (i % 3 != 0).then_some([2; 32]),
    };
    io.temporal_reads.clear();
    io.temporal_writes.clear();
    // Five-row producer pages deliberately cross the original leaf fences.
    // The callback can use the borrowed IO without retaining a DB/View borrow.
    let mut pending = VecDeque::new();
    let mut emitted = 0;
    let updated = apply_stream(&mut io, &tree, 7, |io| {
        io.count("stream_change_callbacks", 1);
        if pending.is_empty() && emitted < 129 {
            let end = (emitted + 5).min(129);
            pending.extend((emitted..end).map(change));
            emitted = end;
        }
        Ok(pending.pop_front())
    })?;
    if updated.latest_cut != 7
        || io.metrics.get("stream_change_callbacks") != Some(&130)
        || !io.batch.is_empty()
        || io.temporal_reads.values().any(|n| *n != 1)
        || io.temporal_writes.values().any(|n| *n != 1)
    {
        return Err(fail("stream guard did not edit the whole cut once"));
    }
    let wanted: Vec<_> = (0..129)
        .filter(|i| i % 3 != 0)
        .map(|i| Row {
            value: [2; 32],
            ..row(i)
        })
        .collect();
    if scan_at(&mut io, &updated, 7, 1, None, 1000)?.0 != wanted
        || scan_at(&mut io, &updated, 0, 1, None, 1000)?.0 != (0..97).map(row).collect::<Vec<_>>()
    {
        return Err(fail("stream guard current or held-cut population"));
    }
    let empty = apply_stream(&mut io, &updated, 8, |_| Ok(None))?;
    if empty.current_root != updated.current_root || empty.latest_cut != 8 {
        return Err(fail("stream guard empty cut advancement"));
    }
    // Keep each failed mutation in disposable custody, as the caller's outer
    // transaction must. A malformed late input must not publish any page/root.
    let retained = io.clone();
    for case in 0..6 {
        let mut failed = retained.clone();
        let mut index = 0;
        let result = apply_stream(&mut failed, &empty, 9, |_| {
            if index == 13 {
                return Ok(None);
            }
            let i = index;
            index += 1;
            let mut item = Change {
                term: 1,
                owner: row(i).owner,
                expected: (i % 3 != 0).then_some([2; 32]),
                new: Some([3; 32]),
            };
            if i == 12 {
                match case {
                    0 => item.owner = row(11).owner,
                    1 => item.owner = row(4).owner,
                    2 => item.expected = Some([9; 32]),
                    3 => {
                        item.owner = b"unknown-owner".to_vec();
                        item.expected = Some([2; 32]);
                    }
                    4 => return Err(fail("stream guard injected producer failure")),
                    5 => item.owner = vec![b'z'; MAX_OWNER_BYTES + 1],
                    _ => unreachable!(),
                }
            }
            Ok(Some(item))
        });
        if result.is_ok() || failed.pages != retained.pages || failed.next != retained.next {
            return Err(fail("stream guard accepted or published a late failure"));
        }
    }
    let mut failed = Memory::default();
    let mut index = 0;
    if create_with_genesis_stream(&mut failed, config, |_| {
        index += 1;
        Ok(Some(row(if index < 8 { index } else { 1 })))
    })
    .is_ok()
        || !failed.pages.is_empty()
        || failed.next != 0
    {
        return Err(fail("stream guard published unordered genesis"));
    }
    Ok(11)
}

/// Closed disposable guard invoked by the actually loaded extension. It does NOT
/// claim Store integration, disk recovery, bounded SQLite spill, or performance.
pub fn guard(request: &Value) -> Result<Value> {
    if request == &json!({"case":"temporal_batch_v1"}) {
        return batch_guard::run();
    }
    if request != &json!({"case":"temporal_core_v1"}) {
        return Err(fail("unknown temporal guard request"));
    }
    let streaming_assertions = stream_guard()?;
    let mut directory_io = Memory::default();
    let mut directory = Directory::new(&mut directory_io, None)?;
    let mut ids = Vec::new();
    let mut max_pending = 0;
    for i in 0..600u64 {
        let id = pages::PageIo::allocate(&mut directory)?;
        pages::PageIo::put(&mut directory, id, i.to_be_bytes().to_vec())?;
        ids.push((id, i));
        max_pending = max_pending.max(directory.pending_len());
        if max_pending > crate::temporal_directory::MAX_PENDING_ENTRIES {
            return Err(fail("guard directory pending state is unbounded"));
        }
    }
    let root = directory.finish()?;
    let mut directory = Directory::new(&mut directory_io, root)?;
    for (id, value) in &ids {
        if pages::PageIo::get(&mut directory, *id)? != value.to_be_bytes() {
            return Err(fail("guard directory flush lost body"));
        }
    }
    let id = ids[0].0;
    pages::PageIo::put(&mut directory, id, b"replacement".to_vec())?;
    pages::PageIo::retire(&mut directory, id)?;
    pages::PageIo::put(&mut directory, id, ids[0].1.to_be_bytes().to_vec())?;
    let root = directory.finish()?;
    let mut directory = Directory::new(&mut directory_io, root)?;
    if pages::PageIo::get(&mut directory, id)? != ids[0].1.to_be_bytes() {
        return Err(fail("guard directory coalescing retained tombstone"));
    }
    directory.finish()?;
    let mut io = Memory::default();
    let mut tree = create(
        &mut io,
        Config {
            leaf_q: 2,
            branch_q: 2,
        },
    )?;
    let mut expected: BTreeMap<(u64, Vec<u8>), Hash> = BTreeMap::new();
    let mut snapshots = vec![expected.clone()];
    let mut held_page = Vec::new();
    let mut compact_guard_io = Memory::default();
    let mut assertions =
        crate::compact_dictionary::guard(&mut compact_guard_io)? + crate::temporal_codec::guard()?;
    let value = [7; 32];
    for cut in 1..=24u64 {
        let mut changes = Vec::new();
        if cut <= 8 {
            for i in 0..12u64 {
                let term = 1 + i % 3;
                let owner = format!("owner-{:04}", cut * 12 + i).into_bytes();
                changes.push(Change {
                    term,
                    owner,
                    expected: None,
                    new: Some(value),
                });
            }
        } else if cut <= 16 {
            for ((term, owner), prior) in expected.iter().take(12) {
                changes.push(Change {
                    term: *term,
                    owner: owner.clone(),
                    expected: Some(*prior),
                    new: None,
                });
            }
        } else {
            let owner = if cut % 2 == 1 {
                vec![0, b'x', 0, 0xff]
            } else {
                b"long-common-prefix-owner".repeat(128)
            };
            let prior = expected.get(&(4, owner.clone())).copied();
            changes.push(Change {
                term: 4,
                owner,
                expected: prior,
                new: Some([cut as u8; 32]),
            });
        }
        changes.sort_by(|a, b| (a.term, &a.owner).cmp(&(b.term, &b.owner)));
        tree = apply(&mut io, &tree, cut, &changes)?;
        for c in changes {
            if let Some(v) = c.new {
                expected.insert((c.term, c.owner), v);
            } else {
                expected.remove(&(c.term, c.owner));
            }
        }
        snapshots.push(expected.clone());
        if cut == 8 {
            held_page = scan_at(&mut io, &tree, 8, 1, None, 3)?.0;
        }
        for old_cut in 0..=cut {
            for term in 1..=5 {
                let want: Vec<_> = snapshots[old_cut as usize]
                    .iter()
                    .filter(|((t, _), _)| *t == term)
                    .map(|((t, k), v)| Row {
                        term: *t,
                        owner: k.clone(),
                        value: *v,
                    })
                    .collect();
                let (got, _) = scan_at(&mut io, &tree, old_cut, term, None, 4096)?;
                if got != want {
                    return Err(fail("guard full historical oracle mismatch"));
                }
                assertions += 1;
                let mut probes = vec![Vec::new(), b"owner-0000".to_vec(), b"owner-9999".to_vec()];
                if !want.is_empty() {
                    probes.push(want[0].owner.clone());
                    probes.push(want[want.len() / 2].owner.clone());
                    probes.push(want.last().unwrap().owner.clone());
                }
                for probe in probes {
                    let expected_point = want.iter().find(|row| row.owner == probe).cloned();
                    if get_at(&mut io, &tree, old_cut, term, &probe)?.0 != expected_point {
                        return Err(fail("guard historical point lookup mismatch"));
                    }
                    assertions += 1;
                    for strict in [false, true] {
                        let expected_seek = want
                            .iter()
                            .find(|row| {
                                row.owner.as_slice() > probe.as_slice()
                                    || (!strict && row.owner == probe)
                            })
                            .cloned();
                        if seek_at(&mut io, &tree, old_cut, term, Some(&probe), strict)?.0
                            != expected_seek
                        {
                            return Err(fail("guard historical inclusive/exclusive seek mismatch"));
                        }
                        assertions += 1;
                    }
                }
                let mut after = None;
                let mut paged = Vec::new();
                loop {
                    let (rows, _) = scan_at(&mut io, &tree, old_cut, term, after.as_deref(), 3)?;
                    if rows.is_empty() {
                        break;
                    }
                    after = Some(rows.last().unwrap().owner.clone());
                    paged.extend(rows);
                }
                if paged != want {
                    return Err(fail("guard held-cut pagination mismatch"));
                }
                assertions += 1;
            }
        }
    }
    let mut held = held_page;
    loop {
        let after = held.last().map(|r| r.owner.clone());
        let rows = scan_at(&mut io, &tree, 8, 1, after.as_deref(), 3)?.0;
        if rows.is_empty() {
            break;
        }
        held.extend(rows);
    }
    let wanted_held: Vec<_> = snapshots[8]
        .iter()
        .filter(|((t, _), _)| *t == 1)
        .map(|((t, k), v)| Row {
            term: *t,
            owner: k.clone(),
            value: *v,
        })
        .collect();
    if held != wanted_held {
        return Err(fail("guard held cursor changed across commits"));
    }
    assertions += 1;
    let before = io.clone();
    let unchanged = apply(&mut io, &tree, 25, &[])?;
    if unchanged.directory != tree.directory
        || unchanged.roots_at_cut != tree.roots_at_cut
        || unchanged.current_root != tree.current_root
        || io.pages != before.pages
    {
        return Err(fail("guard unchanged presence rewrote physical membership"));
    }
    assertions += 1;
    io = before.clone();
    let before_tree = tree.clone();
    let error = apply(
        &mut io,
        &tree,
        25,
        &[
            Change {
                term: 4,
                owner: b"a-valid-first-edit".to_vec(),
                expected: None,
                new: Some(value),
            },
            Change {
                term: 4,
                owner: b"z-missing-preimage".to_vec(),
                expected: Some(value),
                new: None,
            },
        ],
    );
    if error.is_ok() {
        return Err(fail("guard accepted false preimage"));
    }
    io = before;
    tree = before_tree;
    assertions += 1;
    let (got, _) = scan_at(&mut io, &tree, 24, 4, None, 4096)?;
    let want: Vec<_> = expected
        .iter()
        .filter(|((t, _), _)| *t == 4)
        .map(|((t, k), v)| Row {
            term: *t,
            owner: k.clone(),
            value: *v,
        })
        .collect();
    if got != want {
        return Err(fail("guard outer rollback mismatch"));
    }
    assertions += 1;
    let mut broken = io.clone();
    broken
        .pages
        .get_mut(&tree.current_root)
        .ok_or_else(|| fail("guard root missing"))?[0] ^= 1;
    if scan_at(&mut broken, &tree, 24, 4, None, 1).is_ok() {
        return Err(fail("guard accepted root corruption"));
    }
    assertions += 1;
    let mut missing = io.clone();
    missing.pages.remove(&tree.current_root);
    if scan_at(&mut missing, &tree, 24, 5, None, 1).is_ok() {
        return Err(fail("guard accepted missing root as negative"));
    }
    assertions += 1;
    let mut bad_keys = io.clone();
    let some_key = key_hash(&want[0].owner);
    bad_keys
        .keys
        .get_mut(&some_key)
        .ok_or_else(|| fail("guard owner key absent"))?
        .push(1);
    if scan_at(&mut bad_keys, &tree, 24, 4, None, 3).is_ok() {
        return Err(fail("guard accepted owner-key corruption"));
    }
    assertions += 1;
    // Re-authenticate deliberately malformed bytes, so shape/lifetime checks,
    // not merely the directory hash, must reject this input.
    let mut malformed = io.clone();
    let mut malformed_tree = tree.clone();
    let mut raw = malformed.pages[&tree.current_root].clone();
    raw[16] = 1; // Compact temporal page format byte is exactly 2.
    let mut directory = Directory::new(&mut malformed, tree.directory.clone())?;
    pages::PageIo::put(&mut directory, tree.current_root, raw)?;
    malformed_tree.directory = directory.finish()?;
    if scan_at(&mut malformed, &malformed_tree, 24, 5, None, 1).is_ok() {
        return Err(fail("guard accepted reauthenticated wrong-role negative"));
    }
    assertions += 1;
    if scan_at(&mut io, &tree, 25, 1, None, 1).is_ok() {
        return Err(fail("guard accepted future cut"));
    }
    assertions += 1;
    let (empty, negative_loads) = scan_at(&mut io, &tree, 24, 1, None, 1)?;
    if !empty.is_empty() || negative_loads > 8 {
        return Err(fail("guard retired-only negative traversal"));
    }
    assertions += 1;
    let mut cyclic = Memory::default();
    let mut cycle_tree = create(
        &mut cyclic,
        Config {
            leaf_q: 2,
            branch_q: 2,
        },
    )?;
    for cut in 1..=120u64 {
        let present = cut % 2 == 0;
        cycle_tree = apply(
            &mut cyclic,
            &cycle_tree,
            cut,
            &[Change {
                term: 1,
                owner: b"one".to_vec(),
                expected: present.then_some(value),
                new: (!present).then_some(value),
            }],
        )?;
    }
    let temporal_pages = cyclic
        .pages
        .values()
        .filter(|raw| raw.starts_with(MAGIC))
        .count();
    if temporal_pages > 20 {
        return Err(fail("guard root-empty physical growth"));
    }
    assertions += 1;
    let (earlier, _) = scan_at(&mut cyclic, &cycle_tree, 1, 1, None, 2)?;
    let (later, _) = scan_at(&mut cyclic, &cycle_tree, 120, 1, None, 2)?;
    if earlier.len() != 1 || !later.is_empty() {
        return Err(fail("guard root cycle history"));
    }
    assertions += 1;
    let mut closed = cyclic.clone();
    let mut closed_tree = cycle_tree.clone();
    let mut node = decode(
        closed_tree.current_root,
        &closed.pages[&closed_tree.current_root],
        &closed_tree.config,
    )?;
    node.end = 121;
    match &mut node.body {
        Body::Leaf(rows) => {
            for row in rows {
                row.end = row.end.min(121);
            }
        }
        Body::Branch(_) => return Err(fail("guard expected reusable leaf root")),
    }
    let mut directory = Directory::new(&mut closed, closed_tree.directory.clone())?;
    pages::PageIo::put(&mut directory, node.id, encode(&node, &closed_tree.config)?)?;
    closed_tree.directory = directory.finish()?;
    let error = apply(
        &mut closed,
        &closed_tree,
        122,
        &[Change {
            term: 1,
            owner: b"one".to_vec(),
            expected: None,
            new: None,
        }],
    );
    if error.is_ok() {
        return Err(fail("guard accepted no-op against closed root"));
    }
    assertions += 1;
    // Retained scientific genesis may be nonempty at cut zero. It is not the
    // import generation or the first positive observed event cut.
    let genesis: Vec<_> = (0..48u64)
        .map(|index| Row {
            term: 1 + index / 24,
            owner: format!("genesis-owner-{:04}", index).into_bytes(),
            value: [index as u8; 32],
        })
        .collect();
    let mut seeded = Memory::default();
    let seed_tree = create_with_genesis(
        &mut seeded,
        Config {
            leaf_q: 2,
            branch_q: 2,
        },
        &genesis,
    )?;
    let seed_state = seeded.clone();
    let frontier = apply(&mut seeded, &seed_tree, 7, &[])?;
    if frontier.latest_cut != 7
        || frontier.directory != seed_tree.directory
        || frontier.roots_at_cut != seed_tree.roots_at_cut
        || seeded.pages != seed_state.pages
        || seeded.keys != seed_state.keys
    {
        return Err(fail(
            "guard empty scientific commits rewrote genesis or lost horizon",
        ));
    }
    assertions += 1;
    for cut in 0..=7 {
        for term in 1..=3 {
            let expected: Vec<_> = genesis
                .iter()
                .filter(|row| row.term == term)
                .cloned()
                .collect();
            if scan_at(&mut seeded, &frontier, cut, term, None, 100)?.0 != expected {
                return Err(fail("guard genesis or eventless-cut visibility differs"));
            }
            for row in &expected {
                if get_at(&mut seeded, &frontier, cut, term, &row.owner)?.0 != Some(row.clone())
                    || seek_at(&mut seeded, &frontier, cut, term, Some(&row.owner), false)?.0
                        != Some(row.clone())
                {
                    return Err(fail("guard genesis exact/inclusive fence mismatch"));
                }
                let following = expected
                    .iter()
                    .find(|other| other.owner > row.owner)
                    .cloned();
                if seek_at(&mut seeded, &frontier, cut, term, Some(&row.owner), true)?.0
                    != following
                {
                    return Err(fail("guard genesis exclusive fence mismatch"));
                }
                assertions += 3;
            }
            assertions += 1;
        }
    }
    if get_at(&mut seeded, &frontier, 8, 1, b"absent").is_ok()
        || seek_at(&mut seeded, &frontier, 8, 1, None, false).is_ok()
        || apply(&mut seeded, &frontier, 7, &[]).is_ok()
    {
        return Err(fail(
            "guard point/seek/stale update escaped scientific horizon",
        ));
    }
    assertions += 3;
    let held_genesis = scan_at(&mut seeded, &frontier, 0, 1, None, 5)?.0;
    let mut replacement = seeded.clone();
    let mut replace_genesis: Vec<_> = genesis
        .iter()
        .map(|row| Change {
            term: row.term,
            owner: row.owner.clone(),
            expected: Some(row.value),
            new: None,
        })
        .collect();
    replace_genesis.push(Change {
        term: 3,
        owner: b"new-after-genesis".to_vec(),
        expected: None,
        new: Some(value),
    });
    let replacement_tree = apply(&mut replacement, &frontier, 9, &replace_genesis)?;
    let mut held_genesis_result = held_genesis;
    loop {
        let after = held_genesis_result.last().map(|row| row.owner.as_slice());
        let page = scan_at(&mut replacement, &replacement_tree, 0, 1, after, 5)?.0;
        if page.is_empty() {
            break;
        }
        held_genesis_result.extend(page);
    }
    if held_genesis_result
        != genesis
            .iter()
            .filter(|row| row.term == 1)
            .cloned()
            .collect::<Vec<_>>()
        || get_at(&mut replacement, &replacement_tree, 0, 1, &genesis[0].owner)?.0
            != Some(genesis[0].clone())
        || get_at(&mut replacement, &replacement_tree, 9, 1, &genesis[0].owner)?
            .0
            .is_some()
        || seek_at(&mut replacement, &replacement_tree, 9, 3, None, false)?.0
            != Some(Row {
                term: 3,
                owner: b"new-after-genesis".to_vec(),
                value,
            })
    {
        return Err(fail(
            "guard compound replacement changed held genesis cut or selected wrong head",
        ));
    }
    assertions += 4;
    let before_reads = seeded.clone();
    if get_at(&mut seeded, &frontier, 0, 1, b"not-in-key-custody")?
        .0
        .is_some()
        || seek_at(&mut seeded, &frontier, 0, 99, None, false)?
            .0
            .is_some()
        || seeded.pages != before_reads.pages
        || seeded.keys != before_reads.keys
        || seeded.next != before_reads.next
    {
        return Err(fail(
            "guard missing lookup mutated key custody or returned data",
        ));
    }
    assertions += 1;
    let mut invalid_seed = seed_state.clone();
    if create_with_genesis(
        &mut invalid_seed,
        Config {
            leaf_q: 2,
            branch_q: 2,
        },
        &[genesis[0].clone(), genesis[0].clone()],
    )
    .is_ok()
        || invalid_seed.pages != seed_state.pages
        || invalid_seed.keys != seed_state.keys
        || invalid_seed.next != seed_state.next
    {
        return Err(fail(
            "guard duplicate genesis admission was not pure rejection",
        ));
    }
    assertions += 1;
    let mut damaged_point = seeded.clone();
    damaged_point
        .pages
        .get_mut(&frontier.current_root)
        .ok_or_else(|| fail("guard seeded root absent"))?[0] ^= 1;
    if get_at(&mut damaged_point, &frontier, 0, 1, b"not-in-key-custody").is_ok()
        || seek_at(&mut damaged_point, &frontier, 0, 99, None, false).is_ok()
    {
        return Err(fail(
            "guard corrupt point/seek path became authenticated absence",
        ));
    }
    assertions += 2;
    Ok(
        json!({"passed":true,"case":"temporal_core_v1","assertions":assertions,"final_cut":tree.latest_cut,
        "negative_temporal_page_loads":negative_loads,"empty_cycle_temporal_pages":temporal_pages,
        "physical_page_rows":io.pages.len(),"owner_key_bytes":io.keys.values().map(Vec::len).sum::<usize>(),
        "maximum_pending_directory_entries":max_pending,
        "genesis_rows":genesis.len(),"eventless_horizon":frontier.latest_cut,
        "point_and_inclusive_exclusive_seek":true,"streaming_ingestion_assertions":streaming_assertions,
        "includes_store_integration":false,"includes_disk_recovery":false,"performance_claim":false}),
    )
}
