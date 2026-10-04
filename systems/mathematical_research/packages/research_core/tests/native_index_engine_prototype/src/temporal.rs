//! Experimental transaction-time ordered membership tree. Not a Store format.
//!
//! The caller owns one outer transaction and must roll it back on every error.
//! Root-at-cut and stable-page-directory publication use that same transaction.
//! Scientific creation/selection times are NOT inferred from native generations.
use crate::{pages, temporal_directory::Directory};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::cmp::Ordering;
use std::collections::{BTreeMap, BTreeSet, VecDeque};

type Result<T> = std::result::Result<T, String>;
type Hash = [u8; 32];
const MAGIC: &[u8; 8] = b"RHXTMV01";
/// Exclusive open end for a physical temporal interval.
pub const OPEN_END: u64 = u64::MAX;
const INF: u64 = OPEN_END;
const HEADER: usize = 120;
const LEAF_SLOT: usize = 88;
const BRANCH_SLOT: usize = 106;
const PAGE_BYTES: usize = 16 * 1024;
const MAX_HEIGHT: u8 = 32;
const MAX_OWNER_BYTES: usize = 64 * 1024;
const KEY_CACHE_BYTES: usize = 2 * 1024 * 1024;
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
    fn owner_key(&mut self, digest: &Hash) -> Result<Vec<u8>>;
    fn retain_owner_key(&mut self, digest: Hash, raw: &[u8]) -> Result<()>;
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

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    pub leaf_q: u16,
    pub branch_q: u16,
}
impl Default for Config {
    fn default() -> Self {
        Self {
            leaf_q: 32,
            branch_q: 28,
        }
    }
}
impl Config {
    fn q(&self, height: u8) -> usize {
        if height == 0 {
            self.leaf_q as usize
        } else {
            self.branch_q as usize
        }
    }
    fn check(&self) -> Result<()> {
        for (q, slot) in [
            (self.leaf_q as usize, LEAF_SLOT),
            (self.branch_q as usize, BRANCH_SLOT),
        ] {
            if q < 2 || HEADER + 5 * q * slot > PAGE_BYTES {
                return Err(fail("invalid fixed-slot capacity"));
            }
        }
        Ok(())
    }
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
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Key {
    term: u64,
    owner: Hash,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Bound {
    Minus,
    Key(Key),
    Plus,
}
#[derive(Clone, Debug)]
struct Leaf {
    key: Key,
    born: u64,
    end: u64,
    value: Hash,
}
#[derive(Clone, Debug)]
struct Router {
    lo: Bound,
    hi: Bound,
    born: u64,
    end: u64,
    child: u64,
}
#[derive(Clone, Debug)]
enum Body {
    Leaf(Vec<Leaf>),
    Branch(Vec<Router>),
}
#[derive(Clone, Debug)]
struct Node {
    id: u64,
    height: u8,
    lo: Bound,
    hi: Bound,
    born: u64,
    end: u64,
    body: Body,
}
impl Node {
    fn len(&self) -> usize {
        match &self.body {
            Body::Leaf(v) => v.len(),
            Body::Branch(v) => v.len(),
        }
    }
    fn live(&self, cut: u64) -> usize {
        match &self.body {
            Body::Leaf(v) => v.iter().filter(|r| r.born <= cut && cut < r.end).count(),
            Body::Branch(v) => v.iter().filter(|r| r.born <= cut && cut < r.end).count(),
        }
    }
}

#[derive(Default)]
struct Keys {
    values: BTreeMap<Hash, Vec<u8>>,
    order: VecDeque<Hash>,
    bytes: usize,
}
impl Keys {
    fn get<I: OwnerKeyIo + ?Sized>(&mut self, io: &mut I, id: Hash) -> Result<Vec<u8>> {
        if let Some(raw) = self.values.get(&id) {
            return Ok(raw.clone());
        }
        let raw = io.owner_key(&id)?;
        if raw.len() > MAX_OWNER_BYTES || key_hash(&raw) != id {
            return Err(fail("owner-key custody mismatch"));
        }
        while self.bytes + raw.len() > KEY_CACHE_BYTES || self.values.len() >= 1024 {
            let old = self
                .order
                .pop_front()
                .ok_or_else(|| fail("key cache accounting"))?;
            if let Some(v) = self.values.remove(&old) {
                self.bytes -= v.len();
            }
        }
        self.bytes += raw.len();
        self.order.push_back(id);
        self.values.insert(id, raw.clone());
        Ok(raw)
    }
    fn cmp<I: OwnerKeyIo + ?Sized>(&mut self, io: &mut I, a: Key, b: Key) -> Result<Ordering> {
        if a.term != b.term {
            return Ok(a.term.cmp(&b.term));
        }
        if a.owner == b.owner {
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

fn put64(out: &mut Vec<u8>, n: u64) {
    out.extend_from_slice(&n.to_le_bytes());
}
fn put_key(out: &mut Vec<u8>, key: Key) {
    put64(out, key.term);
    out.extend_from_slice(&key.owner);
}
fn put_bound(out: &mut Vec<u8>, b: Bound) {
    match b {
        Bound::Minus => {
            out.push(0);
            out.extend_from_slice(&[0; 40]);
        }
        Bound::Key(k) => {
            out.push(1);
            put_key(out, k);
        }
        Bound::Plus => {
            out.push(2);
            out.extend_from_slice(&[0; 40]);
        }
    }
}
fn encode(n: &Node, config: &Config) -> Result<Vec<u8>> {
    if n.len() > 5 * config.q(n.height) {
        return Err(fail("unrepaired node cannot be serialized"));
    }
    let mut out = Vec::with_capacity(PAGE_BYTES);
    out.extend_from_slice(MAGIC);
    put64(&mut out, n.id);
    out.push(1);
    out.push(n.height);
    put_bound(&mut out, n.lo);
    put_bound(&mut out, n.hi);
    put64(&mut out, n.born);
    put64(&mut out, n.end);
    out.extend_from_slice(&(n.len() as u32).to_le_bytes());
    match &n.body {
        Body::Leaf(rows) => {
            for r in rows {
                put_key(&mut out, r.key);
                put64(&mut out, r.born);
                put64(&mut out, r.end);
                out.extend_from_slice(&r.value);
            }
        }
        Body::Branch(rows) => {
            for r in rows {
                put_bound(&mut out, r.lo);
                put_bound(&mut out, r.hi);
                put64(&mut out, r.born);
                put64(&mut out, r.end);
                put64(&mut out, r.child);
            }
        }
    }
    if out.len() > PAGE_BYTES {
        return Err(fail("fixed-slot page overflow"));
    }
    Ok(out)
}
struct Decoder<'a> {
    raw: &'a [u8],
    at: usize,
}
impl<'a> Decoder<'a> {
    fn take(&mut self, n: usize) -> Result<&'a [u8]> {
        let end = self
            .at
            .checked_add(n)
            .ok_or_else(|| fail("length overflow"))?;
        let out = self
            .raw
            .get(self.at..end)
            .ok_or_else(|| fail("truncated page"))?;
        self.at = end;
        Ok(out)
    }
    fn byte(&mut self) -> Result<u8> {
        Ok(self.take(1)?[0])
    }
    fn u64(&mut self) -> Result<u64> {
        Ok(u64::from_le_bytes(self.take(8)?.try_into().unwrap()))
    }
    fn key(&mut self) -> Result<Key> {
        Ok(Key {
            term: self.u64()?,
            owner: self.take(32)?.try_into().unwrap(),
        })
    }
    fn bound(&mut self) -> Result<Bound> {
        let tag = self.byte()?;
        let k = self.key()?;
        match tag {
            1 => Ok(Bound::Key(k)),
            0 | 2 if k.term == 0 && k.owner == [0; 32] => {
                Ok(if tag == 0 { Bound::Minus } else { Bound::Plus })
            }
            _ => Err(fail("noncanonical bound")),
        }
    }
}
fn decode(id: u64, raw: &[u8], config: &Config) -> Result<Node> {
    if raw.len() < HEADER || raw.len() > PAGE_BYTES {
        return Err(fail("page byte envelope"));
    }
    let mut d = Decoder { raw, at: 0 };
    if d.take(8)? != MAGIC || d.u64()? != id || id == 0 || d.byte()? != 1 {
        return Err(fail("page domain/ID mismatch"));
    }
    let height = d.byte()?;
    if height > MAX_HEIGHT {
        return Err(fail("height envelope"));
    }
    let lo = d.bound()?;
    let hi = d.bound()?;
    let born = d.u64()?;
    let end = d.u64()?;
    let count = u32::from_le_bytes(d.take(4)?.try_into().unwrap()) as usize;
    let slot = if height == 0 { LEAF_SLOT } else { BRANCH_SLOT };
    if count > 5 * config.q(height) || raw.len() != HEADER + count * slot || born >= end {
        return Err(fail("page capacity/lifetime mismatch"));
    }
    let body = if height == 0 {
        let mut rows = Vec::with_capacity(count);
        for _ in 0..count {
            rows.push(Leaf {
                key: d.key()?,
                born: d.u64()?,
                end: d.u64()?,
                value: d.take(32)?.try_into().unwrap(),
            });
        }
        Body::Leaf(rows)
    } else {
        let mut rows = Vec::with_capacity(count);
        for _ in 0..count {
            rows.push(Router {
                lo: d.bound()?,
                hi: d.bound()?,
                born: d.u64()?,
                end: d.u64()?,
                child: d.u64()?,
            });
        }
        Body::Branch(rows)
    };
    Ok(Node {
        id,
        height,
        lo,
        hi,
        born,
        end,
        body,
    })
}

struct Work<'a, I: OwnerKeyIo + ?Sized> {
    dir: Directory<'a, I>,
    config: Config,
    keys: Keys,
    cut: u64,
    loaded: u64,
}
impl<I: OwnerKeyIo + ?Sized> Work<'_, I> {
    fn cmp(&mut self, a: Key, b: Key) -> Result<Ordering> {
        self.keys.cmp(self.dir.raw_io()?, a, b)
    }
    fn bounds(&mut self, a: Bound, b: Bound) -> Result<Ordering> {
        self.keys.bound(self.dir.raw_io()?, a, b)
    }
    fn load(&mut self, id: u64) -> Result<Node> {
        let raw = pages::PageIo::get(&mut self.dir, id)?;
        self.loaded += 1;
        let n = decode(id, &raw, &self.config)?;
        self.validate(&n)?;
        Ok(n)
    }
    fn save(&mut self, n: &Node) -> Result<()> {
        self.validate(n)?;
        pages::PageIo::put(&mut self.dir, n.id, encode(n, &self.config)?)
    }
    fn fresh(&mut self) -> Result<u64> {
        pages::PageIo::allocate(&mut self.dir)
    }
    fn validate(&mut self, n: &Node) -> Result<()> {
        if self.bounds(n.lo, n.hi)? != Ordering::Less || n.born >= n.end {
            return Err(fail("invalid page rectangle"));
        }
        match &n.body {
            Body::Leaf(rows) => {
                let mut previous: Option<&Leaf> = None;
                for r in rows {
                    if r.born < n.born
                        || r.born >= r.end
                        || r.end > n.end
                        || self.bounds(n.lo, Bound::Key(r.key))? == Ordering::Greater
                        || self.bounds(Bound::Key(r.key), n.hi)? != Ordering::Less
                    {
                        return Err(fail("leaf entry outside rectangle"));
                    }
                    if let Some(p) = previous {
                        let c = self.cmp(p.key, r.key)?;
                        if c == Ordering::Greater
                            || (c == Ordering::Equal && (p.born >= r.born || p.end > r.born))
                        {
                            return Err(fail("leaf versions overlap or are unordered"));
                        }
                    }
                    previous = Some(r);
                }
            }
            Body::Branch(rows) => {
                let mut previous: Option<&Router> = None;
                for r in rows {
                    if r.child == 0
                        || r.child == n.id
                        || r.born < n.born
                        || r.born >= r.end
                        || r.end > n.end
                        || self.bounds(r.lo, r.hi)? != Ordering::Less
                        || self.bounds(n.lo, r.lo)? == Ordering::Greater
                        || self.bounds(r.hi, n.hi)? == Ordering::Greater
                    {
                        return Err(fail("router outside rectangle"));
                    }
                    if let Some(p) = previous {
                        let c = self.bounds(p.lo, r.lo)?;
                        if c == Ordering::Greater || (c == Ordering::Equal && p.born >= r.born) {
                            return Err(fail("routers unordered"));
                        }
                    }
                    previous = Some(r);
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
    fn insert_leaf(&mut self, rows: &mut Vec<Leaf>, entry: Leaf) -> Result<()> {
        let mut i = 0;
        while i < rows.len() {
            let c = self.cmp(rows[i].key, entry.key)?;
            if c == Ordering::Greater || (c == Ordering::Equal && rows[i].born > entry.born) {
                break;
            }
            i += 1;
        }
        rows.insert(i, entry);
        Ok(())
    }
    fn insert_router(&mut self, rows: &mut Vec<Router>, entry: Router) -> Result<()> {
        let mut i = 0;
        while i < rows.len() {
            let c = self.bounds(rows[i].lo, entry.lo)?;
            if c == Ordering::Greater || (c == Ordering::Equal && rows[i].born > entry.born) {
                break;
            }
            i += 1;
        }
        rows.insert(i, entry);
        Ok(())
    }
    fn mutate(
        &mut self,
        mut n: Node,
        key: Key,
        expected: Option<Hash>,
        new: Option<Hash>,
        is_root: bool,
    ) -> Result<Node> {
        let selected = self.selected(&n, self.cut, is_root)?;
        if n.height == 0 {
            let Body::Leaf(mut rows) = n.body else {
                unreachable!()
            };
            let mut selected = None;
            for (i, r) in rows.iter().enumerate() {
                if r.born <= self.cut
                    && self.cut < r.end
                    && self.cmp(r.key, key)? == Ordering::Equal
                {
                    selected = Some(i);
                    break;
                }
            }
            if selected.map(|i| rows[i].value) != expected {
                return Err(fail("exact membership preimage/absence mismatch"));
            }
            if expected != new {
                if let Some(i) = selected {
                    if rows[i].born == self.cut {
                        rows.remove(i);
                    } else {
                        rows[i].end = self.cut;
                    }
                }
                if let Some(value) = new {
                    self.insert_leaf(
                        &mut rows,
                        Leaf {
                            key,
                            born: self.cut,
                            end: INF,
                            value,
                        },
                    )?;
                }
            }
            n.body = Body::Leaf(rows);
            return Ok(n);
        }
        let mut which = None;
        for (i, r) in selected.iter().enumerate() {
            if self.bounds(r.lo, Bound::Key(key))? != Ordering::Greater
                && self.bounds(Bound::Key(key), r.hi)? == Ordering::Less
            {
                which = Some(i);
                break;
            }
        }
        let at = which.ok_or_else(|| fail("no child owns update key"))?;
        let child = self.child(&n, &selected[at], self.cut)?;
        let changed = self.mutate(child, key, expected, new, false)?;
        let q = self.config.q(changed.height);
        if changed.len() <= 5 * q && changed.live(self.cut) >= q {
            self.save(&changed)?;
            return Ok(n);
        }
        let mut participants = vec![changed];
        if participants[0].live(self.cut) < 2 * q - 1 {
            let sibling = if at + 1 < selected.len() {
                at + 1
            } else if at > 0 {
                at - 1
            } else {
                return Err(fail("nonroot repair has no current sibling"));
            };
            let other = self.child(&n, &selected[sibling], self.cut)?;
            self.selected(&other, self.cut, false)?;
            if sibling < at {
                participants.insert(0, other);
            } else {
                participants.push(other);
            }
        }
        let old_ids: Vec<_> = participants.iter().map(|p| p.id).collect();
        let replacement = self.rebuild(participants)?;
        let Body::Branch(mut routers) = n.body else {
            unreachable!()
        };
        routers.retain_mut(|r| {
            if old_ids.contains(&r.child) && r.born <= self.cut && self.cut < r.end {
                if r.born == self.cut {
                    return false;
                }
                r.end = self.cut;
            }
            true
        });
        for p in replacement {
            self.insert_router(
                &mut routers,
                Router {
                    lo: p.lo,
                    hi: p.hi,
                    born: self.cut,
                    end: INF,
                    child: p.id,
                },
            )?;
        }
        n.body = Body::Branch(routers);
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
    fn rebuild(&mut self, participants: Vec<Node>) -> Result<Vec<Node>> {
        let first = participants.first().ok_or_else(|| fail("empty repair"))?;
        let height = first.height;
        let lo = first.lo;
        let hi = participants.last().unwrap().hi;
        let mut live_leaf = Vec::new();
        let mut live_branch = Vec::new();
        let mut expected_lo = lo;
        for p in &participants {
            if p.height != height || self.bounds(expected_lo, p.lo)? != Ordering::Equal {
                return Err(fail("repair participants not adjacent"));
            }
            expected_lo = p.hi;
            match &p.body {
                Body::Leaf(v) => live_leaf.extend(
                    v.iter()
                        .filter(|r| r.born <= self.cut && self.cut < r.end)
                        .cloned(),
                ),
                Body::Branch(v) => live_branch.extend(
                    v.iter()
                        .filter(|r| r.born <= self.cut && self.cut < r.end)
                        .cloned(),
                ),
            }
        }
        let count = if height == 0 {
            live_leaf.len()
        } else {
            live_branch.len()
        };
        let q = self.config.q(height);
        let groups = if count > 4 * q {
            vec![(0, count / 2), (count / 2, count)]
        } else {
            vec![(0, count)]
        };
        if groups.iter().any(|(a, b)| b - a > 4 * q) {
            return Err(fail("repair exceeds two-page strong bound"));
        }
        let mut available = participants
            .iter()
            .filter(|p| p.born == self.cut)
            .map(|p| p.id)
            .collect::<Vec<_>>();
        for p in participants {
            if p.born < self.cut {
                self.close_or_retire(p)?;
            }
        }
        let mut out = Vec::new();
        for (index, (a, b)) in groups.iter().copied().enumerate() {
            let left = if a == 0 {
                lo
            } else if height == 0 {
                Bound::Key(live_leaf[a].key)
            } else {
                live_branch[a].lo
            };
            let right = if b == count {
                hi
            } else if height == 0 {
                Bound::Key(live_leaf[b].key)
            } else {
                live_branch[b].lo
            };
            let id = if index < available.len() {
                available[index]
            } else {
                self.fresh()?
            };
            let body = if height == 0 {
                Body::Leaf(
                    live_leaf[a..b]
                        .iter()
                        .cloned()
                        .map(|mut r| {
                            r.born = self.cut;
                            r.end = INF;
                            r
                        })
                        .collect(),
                )
            } else {
                Body::Branch(
                    live_branch[a..b]
                        .iter()
                        .cloned()
                        .map(|mut r| {
                            r.born = self.cut;
                            r.end = INF;
                            r
                        })
                        .collect(),
                )
            };
            let n = Node {
                id,
                height,
                lo: left,
                hi: right,
                born: self.cut,
                end: INF,
                body,
            };
            self.save(&n)?;
            out.push(n);
        }
        let reused = out.len().min(available.len());
        for id in available.drain(reused..) {
            pages::PageIo::retire(&mut self.dir, id)?;
        }
        Ok(out)
    }
    fn finish_root(&mut self, mut root: Node) -> Result<u64> {
        if let Body::Branch(rows) = &root.body {
            let live: Vec<_> = rows
                .iter()
                .filter(|r| r.born <= self.cut && self.cut < r.end)
                .cloned()
                .collect();
            if live.len() == 1 {
                let child = self.child(&root, &live[0], self.cut)?;
                if child.lo != Bound::Minus || child.hi != Bound::Plus {
                    return Err(fail("promoted root does not cover full keyspace"));
                }
                self.close_or_retire(root)?;
                return self.finish_root(child);
            }
        }
        if root.len() <= 5 * self.config.q(root.height) {
            self.save(&root)?;
            return Ok(root.id);
        }
        let children = self.rebuild(vec![root])?;
        if children.len() == 1 {
            return Ok(children[0].id);
        }
        let height = children[0]
            .height
            .checked_add(1)
            .filter(|h| *h <= MAX_HEIGHT)
            .ok_or_else(|| fail("height overflow"))?;
        root = Node {
            id: self.fresh()?,
            height,
            lo: Bound::Minus,
            hi: Bound::Plus,
            born: self.cut,
            end: INF,
            body: Body::Branch(
                children
                    .into_iter()
                    .map(|n| Router {
                        lo: n.lo,
                        hi: n.hi,
                        born: self.cut,
                        end: INF,
                        child: n.id,
                    })
                    .collect(),
            ),
        };
        self.save(&root)?;
        Ok(root.id)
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
                        .as_slice()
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
                        match actual.as_slice().cmp(owner) {
                            Ordering::Less => continue,
                            Ordering::Equal => {
                                return Ok(Some(Row {
                                    term,
                                    owner: actual,
                                    value: row.value,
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
                    if self.keys.get(self.dir.raw_io()?, k.owner)?.as_slice() <= lower {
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
                            owner.as_slice() < bound || (strict && owner.as_slice() == bound)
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
                            owner,
                            value: r.value,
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
    let dir = Directory::new(io, None)?;
    let mut work = Work {
        dir,
        config: config.clone(),
        keys: Keys::default(),
        cut: 0,
        loaded: 0,
    };
    let root = Node {
        id: work.fresh()?,
        height: 0,
        lo: Bound::Minus,
        hi: Bound::Plus,
        born: 0,
        end: INF,
        body: Body::Leaf(Vec::new()),
    };
    work.save(&root)?;
    let mut root_id = root.id;
    // This diagnostic constructor coalesces same-cut versions correctly; it is
    // not yet the transaction-wide bulk builder or once-per-page CPU endpoint.
    for row in genesis {
        let owner = key_hash(&row.owner);
        work.dir.raw_io()?.retain_owner_key(owner, &row.owner)?;
        let root = work.load(root_id)?;
        let changed = work.mutate(
            root,
            Key {
                term: row.term,
                owner,
            },
            None,
            Some(row.value),
            true,
        )?;
        root_id = work.finish_root(changed)?;
    }
    let roots = pages::edit(
        work.dir.raw_io()?,
        None,
        &[pages::Change {
            key: 0u64.to_be_bytes().to_vec(),
            expected: None,
            new: Some(root_id.to_be_bytes().to_vec()),
        }],
    )?;
    Ok(Tree {
        config,
        latest_cut: 0,
        current_root: root_id,
        directory: work.dir.finish()?,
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
    let dir = Directory::new(io, tree.directory.clone())?;
    let mut work = Work {
        dir,
        config: tree.config.clone(),
        keys: Keys::default(),
        cut,
        loaded: 0,
    };
    let mut root_id = tree.current_root;
    for c in changes {
        let hash = key_hash(&c.owner);
        work.dir.raw_io()?.retain_owner_key(hash, &c.owner)?;
        let root = work.load(root_id)?;
        if root.lo != Bound::Minus || root.hi != Bound::Plus {
            return Err(fail("root keyspace mismatch"));
        }
        let changed = work.mutate(
            root,
            Key {
                term: c.term,
                owner: hash,
            },
            c.expected,
            c.new,
            true,
        )?;
        root_id = work.finish_root(changed)?;
    }
    if changes.is_empty() {
        let root = work.load(root_id)?;
        if root.lo != Bound::Minus || root.hi != Bound::Plus {
            return Err(fail("eventless horizon root keyspace mismatch"));
        }
        work.selected(&root, cut, true)?;
    }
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
    Ok(Tree {
        config: tree.config.clone(),
        latest_cut: cut,
        current_root: root_id,
        directory: work.dir.finish()?,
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
    };
    let root = work.load(id)?;
    if root.lo != Bound::Minus || root.hi != Bound::Plus {
        return Err(fail("historical root keyspace mismatch"));
    }
    Ok((work, root))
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

#[derive(Clone, Copy)]
struct AuditInterval {
    born: u64,
    end: u64,
    root: bool,
}

fn audit_root_interval(
    nodes: &BTreeMap<u64, Node>,
    incoming: &mut BTreeMap<u64, Vec<AuditInterval>>,
    id: u64,
    born: u64,
    end: u64,
) -> Result<()> {
    let node = nodes
        .get(&id)
        .ok_or_else(|| fail("audit root selection references an absent page"))?;
    if born >= end
        || node.lo != Bound::Minus
        || node.hi != Bound::Plus
        || born < node.born
        || end > node.end
    {
        return Err(fail("audit root selection exceeds its page rectangle"));
    }
    incoming.entry(id).or_default().push(AuditInterval {
        born,
        end,
        root: true,
    });
    Ok(())
}

/// Bounded, read-only conversion/qualification audit, not an ordinary query or
/// save prerequisite. `max_pages` bounds the combined physical page count of
/// temporal bodies, their current directory, and the root-at-cut directory.
/// Memory is O(max_pages * PAGE_BYTES), plus the bounded canonical-key cache.
/// The caller supplies a consistent transaction snapshot and an authenticated
/// Tree; ownership of other ordinary trees and all scientific relation truth
/// remain external. Merge `page_ids` with other roles while rejecting aliases.
///
/// Every published page/record lifetime and every root selection is checked
/// through `latest_cut`, inclusive. Finite events beyond that cut are rejected.
/// Export starts only after structural validation, preserves physical leaf
/// fragments (including OPEN_END), and does not logically merge version copies.
/// A callback or later key-custody read can still fail after earlier callbacks;
/// discard any partial export on error. Callback-retained memory is not bounded
/// by this function.
pub fn audit<I: OwnerKeyIo + ?Sized, F>(
    io: &mut I,
    tree: &Tree,
    max_pages: usize,
    mut export: F,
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
    // The ordinary audit authenticates every directory body and its complete
    // ordering/count summaries. Collect only the bounded stable temporal IDs.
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
    };
    let mut nodes = BTreeMap::new();
    let mut leaf_rows = 0u64;
    let mut router_rows = 0usize;
    for id in body_ids {
        if page_ids.len() >= max_pages || !page_ids.insert(id) {
            return Err(fail(
                "audit page envelope exceeded or physical roles aliased",
            ));
        }
        let node = work.load(id)?;
        if node.born > tree.latest_cut || (node.end != INF && node.end > tree.latest_cut) {
            return Err(fail("audit page has an unpublished lifetime event"));
        }
        // Even a singleton key or an equal-handle comparison must authenticate
        // custody; comparison shortcuts alone cannot establish the catalogue.
        for bound in [node.lo, node.hi] {
            if let Bound::Key(key) = bound {
                work.keys.get(work.dir.raw_io()?, key.owner)?;
            }
        }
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
                }
            }
        }
        nodes.insert(id, node);
    }
    let mut incoming: BTreeMap<u64, Vec<AuditInterval>> = BTreeMap::new();
    for parent in nodes.values() {
        if let Body::Branch(rows) = &parent.body {
            for row in rows {
                let child = nodes
                    .get(&row.child)
                    .ok_or_else(|| fail("audit router references an absent page"))?;
                // validate(parent) already checks router containment in parent.
                // Check raw child containment before clipping at the horizon.
                if child.height.checked_add(1) != Some(parent.height)
                    || child.lo != row.lo
                    || child.hi != row.hi
                    || row.born < child.born
                    || row.end > child.end
                {
                    return Err(fail("audit child differs from its routing rectangle"));
                }
                incoming.entry(row.child).or_default().push(AuditInterval {
                    born: row.born,
                    end: row.end.min(horizon),
                    root: false,
                });
            }
        }
    }
    // A valid page can have at most one more root-role run than its non-root
    // incoming intervals. This bound rejects malformed timelines before they
    // can retain unbounded interval metadata. Consecutive equal root IDs are
    // streamed as one run, not retained as redundant entries.
    let max_root_intervals = nodes
        .len()
        .checked_add(router_rows)
        .ok_or_else(|| fail("audit root interval envelope overflow"))?;
    let mut previous_cut = None;
    let mut pending_root: Option<(u64, u64)> = None;
    let mut root_intervals = 0usize;
    pages::audit(
        work.dir.raw_io()?,
        Some(roots),
        &mut page_ids,
        max_pages,
        &mut |key, value| {
            if key.len() != 8 || value.len() != 8 {
                return Err(fail("audit invalid root-at-cut entry"));
            }
            let cut = u64::from_be_bytes(key.try_into().unwrap());
            let id = u64::from_be_bytes(value.try_into().unwrap());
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
                    audit_root_interval(&nodes, &mut incoming, previous_id, born, cut)?;
                    root_intervals += 1;
                    pending_root = Some((cut, id));
                }
            } else {
                pending_root = Some((cut, id));
            }
            previous_cut = Some(cut);
            Ok(())
        },
    )?;
    let (born, id) = pending_root.ok_or_else(|| fail("audit root timeline is empty"))?;
    if id != tree.current_root || root_intervals >= max_root_intervals {
        return Err(fail("audit current root or root interval envelope differs"));
    }
    audit_root_interval(&nodes, &mut incoming, id, born, horizon)?;
    root_intervals += 1;

    for node in nodes.values() {
        let end = node.end.min(horizon);
        let intervals = incoming
            .get_mut(&node.id)
            .ok_or_else(|| fail("audit found an orphan temporal page"))?;
        intervals.sort_by_key(|interval| (interval.born, interval.end));
        let mut next = node.born;
        let mut probes = BTreeSet::from([node.born]);
        for interval in intervals.iter() {
            if interval.born != next || interval.born >= interval.end || interval.end > end {
                return Err(fail("audit incoming coverage has a gap, overlap or excess"));
            }
            next = interval.end;
            probes.insert(interval.born);
            if interval.end < end {
                probes.insert(interval.end);
            }
        }
        if next != end {
            return Err(fail("audit incoming coverage does not span page lifetime"));
        }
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
        let mut role = 0usize;
        for cut in probes {
            while intervals[role].end <= cut {
                role += 1;
            }
            // All local state and root-role changes are endpoints above; the
            // selected state is constant until the next endpoint.
            work.selected(node, cut, intervals[role].root)?;
        }
    }
    for node in nodes.values() {
        if let Body::Leaf(rows) = &node.body {
            for row in rows {
                let owner = work.keys.get(work.dir.raw_io()?, row.key.owner)?;
                export(LeafFragment {
                    page_id: node.id,
                    term: row.key.term,
                    owner,
                    born: row.born,
                    end: row.end,
                    value: row.value,
                })?;
            }
        }
    }
    if work.dir.finish()? != tree.directory {
        return Err(fail("complete audit mutated page directory"));
    }
    Ok(AuditSummary {
        pages: nodes.len() as u64,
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
                    owner,
                    born: row.born,
                    end: row.end,
                    value: row.value,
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
    next: u64,
    pages: BTreeMap<u64, Vec<u8>>,
    keys: BTreeMap<Hash, Vec<u8>>,
    writes: u64,
    loads: u64,
}
impl pages::PageIo for Memory {
    fn get(&mut self, id: u64) -> Result<Vec<u8>> {
        self.loads += 1;
        self.pages
            .get(&id)
            .cloned()
            .ok_or_else(|| fail("guard missing page"))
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
    fn owner_key(&mut self, id: &Hash) -> Result<Vec<u8>> {
        self.keys
            .get(id)
            .cloned()
            .ok_or_else(|| fail("guard missing owner key"))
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
        }
        Ok(())
    }
}

/// Closed disposable guard invoked by the actually loaded extension. It does NOT
/// claim Store integration, disk recovery, bounded SQLite spill, or performance.
pub fn guard(request: &Value) -> Result<Value> {
    if request != &json!({"case":"temporal_core_v1"}) {
        return Err(fail("unknown temporal guard request"));
    }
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
    let mut assertions = 0u64;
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
    raw[16] = 2; // Closed temporal page role byte is exactly 1.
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
        "point_and_inclusive_exclusive_seek":true,
        "includes_store_integration":false,"includes_disk_recovery":false,"performance_claim":false}),
    )
}
