//! Bounded immutable source/field storage, shared by bulk construction and saves.
//! Tree bodies are content-addressed; parent summaries authenticate exact bounds.
//! A checkpoint serializes only the bounded packing frontier, never all field text.
use serde::{Deserialize, Serialize};
use std::sync::Arc;
type Result<T> = std::result::Result<T, String>;
pub(crate) const PROFILE: &str = "rhx-immutable-content-v2";
pub(crate) const CHUNK_BYTES: usize = 256 * 1024;
pub(crate) const BLOCK_BYTES: usize = 512 * 1024;
const MAGIC: &[u8; 8] = b"RHXBLK02";
const FANOUT: usize = 64;
const MAX_KEY: usize = 64;
const MAX_HEIGHT: u8 = 32;
#[path = "native_blocks_guards.rs"]
mod guards;
pub(crate) fn guard() -> Result<serde_json::Value> {
    guards::run()?;
    Ok(serde_json::json!({"content_blocks":true,"fields":crate::native_fields::guard()?}))
}
pub(crate) trait BlockIo {
    fn read_block(&mut self, digest: &str) -> Result<Vec<u8>>;
    fn write_block(&mut self, body: &[u8]) -> Result<String>;
    /// An implementation may retain verified immutable content by its digest.
    /// Caller-supplied tree summaries are still compared on every `load`.
    fn verified_block(&mut self, digest: &str) -> Result<VerifiedBlock> {
        verified_tree_block(digest, self.read_block(digest)?)
    }
}
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct TreeRef {
    pub digest: String,
    pub height: u8,
    pub count: u64,
    pub first: Vec<u8>,
    pub last: Vec<u8>,
}
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Record {
    pub key: Vec<u8>,
    pub value: Vec<u8>,
}
#[derive(Clone, Debug)]
enum Node<T = Record> {
    Leaf(Vec<T>),
    Branch(Vec<TreeRef>),
}

/// A verified leaf keeps its encoded body once. The decoder checks the length
/// words, bounds and strict order before publishing these offsets. A position
/// index may contain tens of thousands of tiny keys per block.
#[derive(Debug)]
struct Frame {
    key_start: u32,
    key_end: u32,
    end: u32,
}
impl Frame {
    fn key<'a>(&self, raw: &'a [u8]) -> &'a [u8] {
        &raw[self.key_start as usize..self.key_end as usize]
    }
    fn value<'a>(&self, raw: &'a [u8]) -> &'a [u8] {
        &raw[self.key_end as usize + 4..self.end as usize]
    }
    fn owned(&self, raw: &[u8]) -> Record {
        Record {
            key: self.key(raw).to_vec(),
            value: self.value(raw).to_vec(),
        }
    }
}

/// Authenticated immutable block contents, never authority for a cursor or a
/// requested tree reference. Only `verified_tree_block` can construct this value;
/// sharing it preserves the private decoded node and its exact summary together.
#[derive(Clone, Debug)]
pub(crate) struct VerifiedBlock {
    inner: Arc<VerifiedBlockData>,
}
#[derive(Debug)]
struct VerifiedBlockData {
    node: Node<Frame>,
    leaf_body: Box<[u8]>,
    summary: TreeRef,
    resident_bytes: usize,
}
impl VerifiedBlock {
    pub(crate) fn digest(&self) -> &str {
        &self.inner.summary.digest
    }
    /// Resident Rust storage including decoded vector/string capacities and
    /// shared allocation bookkeeping. Allocator overhead and caller-held raw
    /// bytes/cache entries are separate from this content charge.
    pub(crate) fn resident_bytes(&self) -> usize {
        self.inner.resident_bytes
    }
}

fn ref_heap_bytes(root: &TreeRef) -> usize {
    root.digest.capacity() + root.first.capacity() + root.last.capacity()
}

/// Authenticate and decode a bounded immutable tree body once. This checks the
/// actual body, not a caller's reference; `load` binds that reference each time.
pub(crate) fn verified_tree_block(digest: &str, raw: Vec<u8>) -> Result<VerifiedBlock> {
    if raw.len() > BLOCK_BYTES || !digest_shape(digest) || crate::model::digest(&raw) != digest {
        return Err(fail("content hash differs"));
    }
    let node = decode(&raw)?;
    let summary = summary(&node, &raw, digest.to_owned())?;
    let (node_heap, leaf_body) = match &node {
        Node::Leaf(rows) => (
            rows.capacity() * std::mem::size_of::<Frame>() + raw.len(),
            raw.into_boxed_slice(),
        ),
        Node::Branch(children) => (
            children.capacity() * std::mem::size_of::<TreeRef>()
                + children.iter().map(ref_heap_bytes).sum::<usize>(),
            Box::default(),
        ),
    };
    let resident_bytes = std::mem::size_of::<VerifiedBlock>()
        + std::mem::size_of::<VerifiedBlockData>()
        + 2 * std::mem::size_of::<usize>()
        + node_heap
        + ref_heap_bytes(&summary);
    Ok(VerifiedBlock {
        inner: Arc::new(VerifiedBlockData {
            node,
            leaf_body,
            summary,
            resident_bytes,
        }),
    })
}
fn fail(s: &str) -> String {
    format!("native content: {s}")
}
fn digest_shape(s: &str) -> bool {
    s.len() == 64
        && s.bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}
fn checked_ref(root: &TreeRef) -> Result<()> {
    if !digest_shape(&root.digest)
        || root.height > MAX_HEIGHT
        || root.count == 0
        || root.first.is_empty()
        || root.first.len() > MAX_KEY
        || root.last.is_empty()
        || root.last.len() > MAX_KEY
        || root.first > root.last
    {
        return Err(fail("invalid tree reference"));
    }
    Ok(())
}
fn put32(out: &mut Vec<u8>, v: usize) -> Result<()> {
    out.extend_from_slice(
        &u32::try_from(v)
            .map_err(|_| fail("length overflow"))?
            .to_le_bytes(),
    );
    Ok(())
}
fn bytes(out: &mut Vec<u8>, value: &[u8]) -> Result<()> {
    put32(out, value.len())?;
    out.extend_from_slice(value);
    Ok(())
}
fn encode(node: &Node) -> Result<Vec<u8>> {
    let mut out = MAGIC.to_vec();
    match node {
        Node::Leaf(rows) => {
            out.push(0);
            put32(&mut out, rows.len())?;
            for row in rows {
                bytes(&mut out, &row.key)?;
                bytes(&mut out, &row.value)?;
            }
        }
        Node::Branch(children) => {
            out.push(1);
            put32(&mut out, children.len())?;
            for child in children {
                bytes(
                    &mut out,
                    &serde_json::to_vec(child).map_err(|e| e.to_string())?,
                )?;
            }
        }
    }
    if out.len() > BLOCK_BYTES {
        return Err(fail("block exceeds byte envelope"));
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
        let value = self
            .raw
            .get(self.at..end)
            .ok_or_else(|| fail("truncated block"))?;
        self.at = end;
        Ok(value)
    }
    fn u32(&mut self) -> Result<usize> {
        Ok(u32::from_le_bytes(self.take(4)?.try_into().unwrap()) as usize)
    }
    fn bytes(&mut self, max: usize) -> Result<&'a [u8]> {
        let n = self.u32()?;
        if n > max {
            return Err(fail("record exceeds envelope"));
        }
        self.take(n)
    }
}
fn decode(raw: &[u8]) -> Result<Node<Frame>> {
    if raw.len() > BLOCK_BYTES {
        return Err(fail("block exceeds envelope"));
    }
    let mut d = Decoder { raw, at: 0 };
    if d.take(8)? != MAGIC {
        return Err(fail("block format differs"));
    }
    let kind = d.take(1)?[0];
    let n = d.u32()?;
    // Minimum framing bounds count before allocating from untrusted bytes.
    if n == 0 || n > (raw.len().saturating_sub(13)) / 8 + 1 {
        return Err(fail("invalid block row count"));
    }
    let node = match kind {
        0 => {
            let mut rows = Vec::with_capacity(n);
            let mut previous = &[][..];
            for _ in 0..n {
                let key = d.bytes(MAX_KEY)?;
                let key_end = d.at;
                d.bytes(CHUNK_BYTES)?;
                if previous >= key {
                    return Err(fail("leaf order differs"));
                }
                previous = key;
                // All offsets are bounded by BLOCK_BYTES, including framing.
                rows.push(Frame {
                    key_start: (key_end - key.len()) as u32,
                    key_end: key_end as u32,
                    end: d.at as u32,
                });
            }
            Node::Leaf(rows)
        }
        1 => {
            if n > FANOUT {
                return Err(fail("branch fanout exceeds envelope"));
            }
            let mut children = Vec::with_capacity(n);
            for _ in 0..n {
                let child: TreeRef =
                    serde_json::from_slice(d.bytes(2048)?).map_err(|e| e.to_string())?;
                checked_ref(&child)?;
                children.push(child);
            }
            if children
                .windows(2)
                .any(|p| p[0].height != p[1].height || p[0].last >= p[1].first)
            {
                return Err(fail("branch coverage/order differs"));
            }
            Node::Branch(children)
        }
        _ => return Err(fail("unknown block kind")),
    };
    if d.at != raw.len() {
        return Err(fail("block has trailing bytes"));
    }
    Ok(node)
}
fn summary(node: &Node<Frame>, raw: &[u8], digest: String) -> Result<TreeRef> {
    let (height, count, first, last) = match node {
        Node::Leaf(rows) => (
            0,
            rows.len() as u64,
            rows.first()
                .ok_or_else(|| fail("empty leaf"))?
                .key(raw)
                .to_vec(),
            rows.last().unwrap().key(raw).to_vec(),
        ),
        Node::Branch(children) => {
            let height = children
                .first()
                .ok_or_else(|| fail("empty branch"))?
                .height
                .checked_add(1)
                .ok_or_else(|| fail("height overflow"))?;
            let count = children.iter().try_fold(0u64, |sum, r| {
                sum.checked_add(r.count)
                    .ok_or_else(|| fail("count overflow"))
            })?;
            (
                height,
                count,
                children.first().unwrap().first.clone(),
                children.last().unwrap().last.clone(),
            )
        }
    };
    let root = TreeRef {
        digest,
        height,
        count,
        first,
        last,
    };
    checked_ref(&root)?;
    Ok(root)
}
fn save<I: BlockIo + ?Sized>(io: &mut I, node: Node) -> Result<TreeRef> {
    let body = encode(&node)?;
    let digest = crate::model::digest(&body);
    // Validate the exact serialized body and its summary before the first write.
    let checked = decode(&body)?;
    let root = summary(&checked, &body, digest.clone())?;
    if io.write_block(&body)? != digest {
        return Err(fail("writer returned different digest"));
    }
    Ok(root)
}
fn load<I: BlockIo + ?Sized>(io: &mut I, root: &TreeRef) -> Result<VerifiedBlock> {
    checked_ref(root)?;
    let block = io.verified_block(&root.digest)?;
    if block.inner.summary != *root {
        return Err(fail("content summary differs"));
    }
    Ok(block)
}
/// Direct references in one bounded content-tree node. Manifests own their own
/// small list of tree roots; record payloads never invent additional references.
pub(crate) fn child_digests(raw: &[u8]) -> Result<Option<Vec<String>>> {
    if !raw.starts_with(MAGIC) {
        return Ok(None);
    }
    Ok(Some(match decode(raw)? {
        Node::Leaf(_) => Vec::new(),
        Node::Branch(children) => children.into_iter().map(|r| r.digest).collect(),
    }))
}
/// One bounded node's authenticated structural facts. Consumers compare each
/// referenced child's complete summary, not only its digest, on a later unit.
pub(crate) fn audit_probe(raw: &[u8]) -> Result<Option<serde_json::Value>> {
    if !raw.starts_with(MAGIC) {
        return Ok(None);
    }
    let node = decode(raw)?;
    let root = summary(&node, raw, crate::model::digest(raw))?;
    let children = match node {
        Node::Leaf(_) => Vec::new(),
        Node::Branch(children) => children,
    };
    Ok(Some(
        serde_json::json!({"type":"content-tree-v2","summary":root,"children":children}),
    ))
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Builder {
    profile: String,
    pending: Vec<Record>,
    pending_bytes: usize,
    levels: Vec<Vec<TreeRef>>,
    last: Option<Vec<u8>>,
    records: u64,
    finished: bool,
}
impl Default for Builder {
    fn default() -> Self {
        Self {
            profile: PROFILE.into(),
            pending: Vec::new(),
            pending_bytes: 13,
            levels: Vec::new(),
            last: None,
            records: 0,
            finished: false,
        }
    }
}
impl Builder {
    /// Checkpoint frontiers must be validated after deserialization; completed
    /// child bodies are reauthenticated before extending/resuming construction.
    pub fn validate<I: BlockIo + ?Sized>(&self, io: &mut I) -> Result<()> {
        if self.profile != PROFILE
            || self.finished
            || self.levels.len() > MAX_HEIGHT as usize + 1
            || self.pending_bytes > BLOCK_BYTES
        {
            return Err(fail("packing checkpoint envelope differs"));
        }
        if self
            .pending
            .iter()
            .any(|r| r.key.is_empty() || r.key.len() > MAX_KEY || r.value.len() > CHUNK_BYTES)
            || self.pending.windows(2).any(|p| p[0].key >= p[1].key)
            || self.pending_bytes
                != 13
                    + self
                        .pending
                        .iter()
                        .map(|r| 8 + r.key.len() + r.value.len())
                        .sum::<usize>()
        {
            return Err(fail("packing checkpoint records differ"));
        }
        let mut count = self.pending.len() as u64;
        for (height, roots) in self.levels.iter().enumerate() {
            if roots.len() >= FANOUT || roots.windows(2).any(|p| p[0].last >= p[1].first) {
                return Err(fail("packing checkpoint frontier differs"));
            }
            for root in roots {
                if root.height != height as u8 {
                    return Err(fail("packing checkpoint height differs"));
                }
                load(io, root)?;
                count = count
                    .checked_add(root.count)
                    .ok_or_else(|| fail("count overflow"))?;
            }
        }
        if count != self.records {
            return Err(fail("packing checkpoint coverage count differs"));
        }
        let mut last: Option<&[u8]> = None;
        for roots in self.levels.iter().rev() {
            for root in roots {
                if last.is_some_and(|key| key >= root.first.as_slice()) {
                    return Err(fail("packing checkpoint cross-level order differs"));
                }
                last = Some(&root.last);
            }
        }
        for row in &self.pending {
            if last.is_some_and(|key| key >= row.key.as_slice()) {
                return Err(fail("packing checkpoint pending order differs"));
            }
            last = Some(&row.key);
        }
        if self.last.as_deref() != last || (self.records == 0) != last.is_none() {
            return Err(fail("packing checkpoint last key differs"));
        }
        Ok(())
    }
    pub fn record_count(&self) -> u64 {
        self.records
    }
    pub fn last_key(&self) -> Option<Vec<u8>> {
        self.last.clone()
    }
    pub fn last_record<I: BlockIo + ?Sized>(&self, io: &mut I) -> Result<Option<Record>> {
        if let Some(row) = self.pending.last() {
            return Ok(Some(row.clone()));
        }
        for roots in &self.levels {
            if let Some(root) = roots.last() {
                return floor(io, Some(root), &root.last);
            }
        }
        Ok(None)
    }
    fn carry<I: BlockIo + ?Sized>(&mut self, io: &mut I, mut root: TreeRef) -> Result<()> {
        loop {
            let level = root.height as usize;
            if level > MAX_HEIGHT as usize {
                return Err(fail("tree height exhausted"));
            }
            while self.levels.len() <= level {
                self.levels.push(Vec::new());
            }
            self.levels[level].push(root);
            if self.levels[level].len() < FANOUT {
                return Ok(());
            }
            root = save(io, Node::Branch(std::mem::take(&mut self.levels[level])))?;
        }
    }
    fn flush<I: BlockIo + ?Sized>(&mut self, io: &mut I) -> Result<()> {
        if self.pending.is_empty() {
            return Ok(());
        }
        let root = save(io, Node::Leaf(std::mem::take(&mut self.pending)))?;
        self.pending_bytes = 13;
        self.carry(io, root)
    }
    pub fn push<I: BlockIo + ?Sized>(
        &mut self,
        io: &mut I,
        key: Vec<u8>,
        value: Vec<u8>,
    ) -> Result<()> {
        if self.finished || self.profile != PROFILE {
            return Err(fail("packing state is closed/incompatible"));
        }
        if key.is_empty()
            || key.len() > MAX_KEY
            || value.len() > CHUNK_BYTES
            || self.last.as_ref().is_some_and(|prior| prior >= &key)
        {
            return Err(fail("record envelope/order differs"));
        }
        let size = 8 + key.len() + value.len();
        if self.pending_bytes + size > BLOCK_BYTES {
            self.flush(io)?;
        }
        self.pending_bytes += size;
        self.last = Some(key.clone());
        self.records = self
            .records
            .checked_add(1)
            .ok_or_else(|| fail("record count overflow"))?;
        self.pending.push(Record { key, value });
        Ok(())
    }
    pub fn finish<I: BlockIo + ?Sized>(&mut self, io: &mut I) -> Result<Option<TreeRef>> {
        if self.finished || self.profile != PROFILE {
            return Err(fail("packing state already finished/incompatible"));
        }
        self.flush(io)?;
        let mut carry: Option<TreeRef> = None;
        for level in 0..=MAX_HEIGHT as usize {
            if level >= self.levels.len() && carry.is_none() {
                break;
            }
            while self.levels.len() <= level {
                self.levels.push(Vec::new());
            }
            if let Some(root) = carry.take() {
                self.levels[level].push(root);
            }
            let roots = std::mem::take(&mut self.levels[level]);
            if roots.is_empty() {
                continue;
            }
            let remaining = self.levels.iter().skip(level + 1).any(|r| !r.is_empty());
            if roots.len() == 1 && !remaining {
                self.finished = true;
                return Ok(roots.into_iter().next());
            }
            carry = Some(save(io, Node::Branch(roots))?);
        }
        if carry.is_some() {
            return Err(fail("tree height exhausted"));
        }
        self.finished = true;
        Ok(None)
    }
}
fn before(key: &[u8], bound: Option<&[u8]>, strict: bool) -> bool {
    bound.is_some_and(|k| key < k || (strict && key == k))
}

/// An authenticated branch has non-overlapping, ordered child ranges. Only the
/// first child whose last key qualifies can contain the requested successor.
/// Passing a projection avoids copying a neighboring record on an exact miss.
fn seek_with<I: BlockIo + ?Sized, T>(
    io: &mut I,
    root: Option<&TreeRef>,
    bound: Option<&[u8]>,
    strict: bool,
    project: impl FnOnce(&[u8], &[u8]) -> Option<T>,
) -> Result<Option<T>> {
    let Some(root) = root else { return Ok(None) };
    checked_ref(root)?;
    if before(&root.last, bound, strict) {
        return Ok(None);
    }
    let block = load(io, root)?;
    let raw = &block.inner.leaf_body;
    match &block.inner.node {
        Node::Leaf(rows) => {
            let at = rows.partition_point(|row| before(row.key(raw), bound, strict));
            let row = rows.get(at).ok_or_else(|| fail("missing successor row"))?;
            Ok(project(row.key(raw), row.value(raw)))
        }
        Node::Branch(children) => {
            let at = children.partition_point(|r| before(&r.last, bound, strict));
            let child = children
                .get(at)
                .ok_or_else(|| fail("missing successor subtree"))?;
            seek_with(io, Some(child), bound, strict, project)
        }
    }
}
pub(crate) fn seek<I: BlockIo + ?Sized>(
    io: &mut I,
    root: Option<&TreeRef>,
    bound: Option<&[u8]>,
    strict: bool,
) -> Result<Option<Record>> {
    seek_with(io, root, bound, strict, |key, value| {
        Some(Record {
            key: key.to_vec(),
            value: value.to_vec(),
        })
    })
}
pub(crate) fn get<I: BlockIo + ?Sized>(
    io: &mut I,
    root: Option<&TreeRef>,
    key: &[u8],
) -> Result<Option<Vec<u8>>> {
    seek_with(io, root, Some(key), false, |found, value| {
        (found == key).then(|| value.to_vec())
    })
}
pub(crate) fn floor<I: BlockIo + ?Sized>(
    io: &mut I,
    root: Option<&TreeRef>,
    key: &[u8],
) -> Result<Option<Record>> {
    let Some(root) = root else { return Ok(None) };
    checked_ref(root)?;
    if root.first.as_slice() > key {
        return Ok(None);
    }
    let block = load(io, root)?;
    let raw = &block.inner.leaf_body;
    match &block.inner.node {
        Node::Leaf(rows) => {
            let end = rows.partition_point(|row| row.key(raw) <= key);
            Ok(rows[..end].last().map(|row| row.owned(raw)))
        }
        Node::Branch(children) => {
            let end = children.partition_point(|r| r.first.as_slice() <= key);
            floor(io, children[..end].last(), key)
        }
    }
}
pub(crate) fn visit<I: BlockIo + ?Sized>(
    io: &mut I,
    root: Option<&TreeRef>,
    f: &mut impl FnMut(&Record) -> Result<()>,
) -> Result<()> {
    let Some(root) = root else {
        return Ok(());
    };
    let block = load(io, root)?;
    match &block.inner.node {
        Node::Leaf(rows) => {
            for row in rows {
                f(&row.owned(&block.inner.leaf_body))?;
            }
        }
        Node::Branch(children) => {
            for child in children {
                visit(io, Some(child), f)?;
            }
        }
    }
    Ok(())
}
/// One bounded ordered range, loading each visited node once rather than once
/// per tiny position record. The returned bytes have an independent envelope.
pub(crate) fn range<I: BlockIo + ?Sized>(
    io: &mut I,
    root: Option<&TreeRef>,
    bound: Option<&[u8]>,
    strict: bool,
    limit: usize,
    max_bytes: usize,
) -> Result<Vec<Record>> {
    range_through_prefix(io, root, bound, strict, limit, max_bytes, None)
}

/// For a positional run include one differing row for the caller's usual
/// decoding and validation, then stop. Later grams are unrelated to this run.
pub(crate) fn range_through_prefix<I: BlockIo + ?Sized>(
    io: &mut I,
    root: Option<&TreeRef>,
    bound: Option<&[u8]>,
    strict: bool,
    limit: usize,
    max_bytes: usize,
    prefix: Option<&[u8]>,
) -> Result<Vec<Record>> {
    if limit == 0 || limit > 65536 || max_bytes == 0 || max_bytes > 2 * BLOCK_BYTES {
        return Err(fail("range envelope differs"));
    }
    struct Window<'a> {
        bound: Option<&'a [u8]>,
        strict: bool,
        limit: usize,
        remaining: usize,
        prefix: Option<&'a [u8]>,
        rows: Vec<Record>,
    }
    fn walk<I: BlockIo + ?Sized>(io: &mut I, root: &TreeRef, w: &mut Window<'_>) -> Result<bool> {
        checked_ref(root)?;
        let skip = |key: &[u8]| before(key, w.bound, w.strict);
        if skip(&root.last) {
            return Ok(true);
        }
        let block = load(io, root)?;
        match &block.inner.node {
            Node::Leaf(items) => {
                let raw = &block.inner.leaf_body;
                let at = items.partition_point(|row| skip(row.key(raw)));
                for row in &items[at..] {
                    let size = 8 + row.key(raw).len() + row.value(raw).len();
                    if size > w.remaining {
                        if w.rows.is_empty() {
                            return Err(fail("range budget cannot hold first record"));
                        }
                        return Ok(false);
                    }
                    w.remaining -= size;
                    w.rows.push(row.owned(raw));
                    if w.rows.len() == w.limit
                        || w.prefix.is_some_and(|p| !row.key(raw).starts_with(p))
                    {
                        return Ok(false);
                    }
                }
            }
            Node::Branch(children) => {
                let at = children.partition_point(|child| skip(&child.last));
                for child in &children[at..] {
                    if !walk(io, child, w)? {
                        return Ok(false);
                    }
                }
            }
        }
        Ok(true)
    }
    let mut window = Window {
        bound,
        strict,
        limit,
        remaining: max_bytes,
        prefix,
        rows: Vec::new(),
    };
    if let Some(root) = root {
        walk(io, root, &mut window)?;
    }
    Ok(window.rows)
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct FieldManifest {
    pub r#type: String,
    pub utf8_bytes: u64,
    pub characters: u64,
    pub text: Option<TreeRef>,
    pub grams: Option<TreeRef>,
}
impl FieldManifest {
    pub fn check(&self) -> Result<()> {
        if self.r#type != "field-v2"
            || (self.characters == 0) != (self.text.is_none())
            || (self.characters == 0) != (self.utf8_bytes == 0)
            || (self.characters == 0) != (self.grams.is_none())
            || self.utf8_bytes < self.characters
        {
            return Err(fail("field manifest shape differs"));
        }
        for root in [&self.text, &self.grams].into_iter().flatten() {
            checked_ref(root)?;
        }
        Ok(())
    }
}
/// A streamed canonical JSON value. It is a physical reference, never an
/// independently accepted scientific value. Core supplies the qualified bytes.
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct JsonValueRef {
    pub r#type: String,
    pub utf8_bytes: u64,
    pub sha256: String,
    pub tree: TreeRef,
}
impl JsonValueRef {
    pub fn check(&self) -> Result<()> {
        checked_ref(&self.tree)?;
        if self.r#type != "json-value-v2"
            || self.utf8_bytes == 0
            || !digest_shape(&self.sha256)
            || self.tree.first != vec![0; 8]
            || self.tree.last.len() != 8
            || self.tree.count != (self.utf8_bytes - 1) / (CHUNK_BYTES as u64) + 1
            || self.tree.last
                != (((self.utf8_bytes - 1) / (CHUNK_BYTES as u64)) * (CHUNK_BYTES as u64))
                    .to_be_bytes()
            || u64::from_be_bytes(self.tree.last.as_slice().try_into().unwrap()) >= self.utf8_bytes
            || (self.tree.count == 1) != (self.tree.last == vec![0; 8])
        {
            return Err(fail("JSON value reference shape differs"));
        }
        Ok(())
    }
    /// Bounded random access; no whole value allocation or reparsing.
    pub fn read<I: BlockIo + ?Sized>(
        &self,
        io: &mut I,
        offset: u64,
        limit: usize,
    ) -> Result<Vec<u8>> {
        self.check()?;
        if offset > self.utf8_bytes || limit == 0 || limit > CHUNK_BYTES {
            return Err(fail("JSON value slice envelope differs"));
        }
        let mut out = Vec::with_capacity(limit);
        let mut cursor = offset;
        while cursor < self.utf8_bytes && out.len() < limit {
            let row = floor(io, Some(&self.tree), &cursor.to_be_bytes())?
                .ok_or_else(|| fail("JSON chunk absent"))?;
            let start = u64::from_be_bytes(
                row.key
                    .as_slice()
                    .try_into()
                    .map_err(|_| fail("JSON chunk key differs"))?,
            );
            let end = start
                .checked_add(row.value.len() as u64)
                .ok_or_else(|| fail("JSON chunk overflow"))?;
            if row.value.is_empty()
                || start % CHUNK_BYTES as u64 != 0
                || row.value.len() as u64 != (self.utf8_bytes - start).min(CHUNK_BYTES as u64)
                || start > cursor
                || end <= cursor
                || end > self.utf8_bytes
            {
                return Err(fail("JSON chunk coverage differs"));
            }
            let next = seek(io, Some(&self.tree), Some(&row.key), true)?;
            match next {
                Some(next) if next.key == end.to_be_bytes() && end < self.utf8_bytes => (),
                None if end == self.utf8_bytes => (),
                _ => return Err(fail("JSON chunk directory overlaps or has a gap")),
            }
            let take = (limit - out.len()).min((end - cursor) as usize);
            out.extend_from_slice(
                &row.value[(cursor - start) as usize..(cursor - start) as usize + take],
            );
            cursor += take as u64;
        }
        Ok(out)
    }
}
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct JsonBuilder {
    tree: Builder,
    bytes: u64,
    hash_state: Option<Vec<u8>>,
    pending: Vec<u8>,
}
impl JsonBuilder {
    pub fn validate<I: BlockIo + ?Sized>(&self, io: &mut I) -> Result<()> {
        self.tree.validate(io)?;
        if self.pending.len() >= CHUNK_BYTES || self.pending.len() as u64 > self.bytes {
            return Err(fail("JSON pending envelope differs"));
        }
        let written = self.bytes - self.pending.len() as u64;
        if written % CHUNK_BYTES as u64 != 0
            || self.tree.record_count() != written / CHUNK_BYTES as u64
        {
            return Err(fail("JSON completed chunk count differs"));
        }
        if let Some(state) = &self.hash_state {
            crate::resumable_hash::step(Some(state), &[], false).map_err(|e| e.to_string())?;
            if state.get(..8) != Some(b"RHXSHA01".as_slice())
                || state
                    .get(16..24)
                    .and_then(|s| s.try_into().ok())
                    .map(u64::from_be_bytes)
                    != Some(self.bytes)
            {
                return Err(fail("JSON hash and chunk offsets differ"));
            }
        }
        let last = self.tree.last_record(io)?;
        match last {
            None if written == 0 && (self.bytes == 0) == self.hash_state.is_none() => {
                if let Some(state) = &self.hash_state {
                    crate::resumable_hash::step(Some(state), &[], false)
                        .map_err(|e| e.to_string())?;
                }
                Ok(())
            }
            Some(row) => {
                let offset = u64::from_be_bytes(
                    row.key
                        .as_slice()
                        .try_into()
                        .map_err(|_| fail("JSON frontier key differs"))?,
                );
                if row.value.len() != CHUNK_BYTES
                    || offset.checked_add(row.value.len() as u64) != Some(written)
                    || self.hash_state.is_none()
                {
                    return Err(fail("JSON frontier cursor differs"));
                }
                crate::resumable_hash::step(self.hash_state.as_deref(), &[], false)
                    .map_err(|e| e.to_string())?;
                Ok(())
            }
            _ => Err(fail("JSON frontier state differs")),
        }
    }
    pub fn append<I: BlockIo + ?Sized>(
        &mut self,
        io: &mut I,
        offset: u64,
        bytes: &[u8],
    ) -> Result<()> {
        if self.tree.finished || self.tree.profile != PROFILE {
            return Err(fail(
                "JSON builder is complete or has an incompatible profile",
            ));
        }
        if offset != self.bytes || bytes.is_empty() || bytes.len() > CHUNK_BYTES {
            return Err(fail("JSON chunk append envelope differs"));
        }
        let end = offset
            .checked_add(bytes.len() as u64)
            .ok_or_else(|| fail("JSON byte count overflow"))?;
        let hash = crate::resumable_hash::step(self.hash_state.as_deref(), bytes, false)
            .map_err(|e| e.to_string())?;
        let mut written = self.bytes - self.pending.len() as u64;
        let mut remaining = bytes;
        while !remaining.is_empty() {
            let take = (CHUNK_BYTES - self.pending.len()).min(remaining.len());
            self.pending.extend_from_slice(&remaining[..take]);
            remaining = &remaining[take..];
            if self.pending.len() == CHUNK_BYTES {
                self.tree.push(
                    io,
                    written.to_be_bytes().to_vec(),
                    std::mem::take(&mut self.pending),
                )?;
                written += CHUNK_BYTES as u64;
            }
        }
        self.hash_state = Some(hash.state);
        self.bytes = end;
        Ok(())
    }
    pub fn finish<I: BlockIo + ?Sized>(&mut self, io: &mut I) -> Result<JsonValueRef> {
        if self.tree.finished || self.tree.profile != PROFILE {
            return Err(fail(
                "JSON builder is complete or has an incompatible profile",
            ));
        }
        if self.bytes == 0 {
            return Err(fail("empty JSON value"));
        }
        let hash = crate::resumable_hash::step(self.hash_state.as_deref(), &[], true)
            .map_err(|e| e.to_string())?;
        let digest = hash.digest.ok_or_else(|| fail("JSON digest absent"))?;
        let sha256 = digest
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect::<String>();
        if !self.pending.is_empty() {
            let offset = self.bytes - self.pending.len() as u64;
            self.tree.push(
                io,
                offset.to_be_bytes().to_vec(),
                std::mem::take(&mut self.pending),
            )?;
        }
        let result = JsonValueRef {
            r#type: "json-value-v2".into(),
            utf8_bytes: self.bytes,
            sha256,
            tree: self
                .tree
                .finish(io)?
                .ok_or_else(|| fail("JSON tree absent"))?,
        };
        result.check()?;
        Ok(result)
    }
}
/// UTF-8 order is the canonical scalar order. NUL is escaped, so a gram can
/// contain any Unicode scalar without colliding with its position suffix.
pub(crate) fn gram_key(gram: &str, position: u64) -> Result<Vec<u8>> {
    let mut out = Vec::with_capacity(gram.len().min(12) + 10);
    write_gram_key(&mut out, gram, position)?;
    Ok(out)
}
pub(crate) fn write_gram_key(out: &mut Vec<u8>, gram: &str, position: u64) -> Result<()> {
    if !(1..=3).contains(&gram.chars().count()) {
        return Err(fail("gram width differs"));
    }
    out.clear();
    for b in gram.bytes() {
        out.push(b);
        if b == 0 {
            out.push(255);
        }
    }
    out.extend_from_slice(&[0, 0]);
    out.extend_from_slice(&position.to_be_bytes());
    Ok(())
}
pub(crate) fn decode_gram(key: &[u8]) -> Result<(String, u64)> {
    let mut at = 0;
    let mut raw = Vec::new();
    loop {
        let b = *key.get(at).ok_or_else(|| fail("truncated gram key"))?;
        at += 1;
        if b != 0 {
            raw.push(b);
            continue;
        }
        match key.get(at) {
            Some(255) => {
                raw.push(0);
                at += 1;
            }
            Some(0) => {
                at += 1;
                break;
            }
            _ => return Err(fail("invalid gram escape")),
        }
    }
    let gram = String::from_utf8(raw).map_err(|_| fail("gram is not UTF-8"))?;
    let position = u64::from_be_bytes(
        key.get(at..)
            .ok_or_else(|| fail("position absent"))?
            .try_into()
            .map_err(|_| fail("position width differs"))?,
    );
    if gram_key(&gram, position)? != key {
        return Err(fail("noncanonical gram key"));
    }
    Ok((gram, position))
}

/// Emit distinct gram memberships from the next occupied immutable leaf.
/// One authenticated block can contain many runs of positions. Resuming at a
/// maximum-position fence also skips later leaves devoted to that same gram.
/// The caller retains only the fence across steps. Every visited body is
/// authenticated and matched against the complete TreeRef in this invocation.
pub(crate) fn next_gram_memberships<I: BlockIo + ?Sized>(
    io: &mut I,
    root: Option<&TreeRef>,
    after: Option<&[u8]>,
    emit: &mut impl FnMut(String) -> Result<()>,
) -> Result<Option<Vec<u8>>> {
    let Some(root) = root else { return Ok(None) };
    checked_ref(root)?;
    if after.is_some_and(|a| root.last.as_slice() <= a) {
        return Ok(None);
    }
    let block = load(io, root)?;
    let raw = &block.inner.leaf_body;
    match &block.inner.node {
        Node::Branch(children) => {
            let at =
                children.partition_point(|child| after.is_some_and(|a| child.last.as_slice() <= a));
            let child = children
                .get(at)
                .ok_or_else(|| fail("missing successor gram subtree"))?;
            next_gram_memberships(io, Some(child), after, emit)
        }
        Node::Leaf(rows) => {
            let at = rows.partition_point(|row| after.is_some_and(|a| row.key(raw) <= a));
            let mut previous = None;
            for row in &rows[at..] {
                // Once the prefix has passed canonical decoding, any further
                // key with that exact prefix and eight more bytes differs only
                // in its position. Leaf authentication checks strict ordering.
                let key = row.key(raw);
                let end = key
                    .len()
                    .checked_sub(8)
                    .ok_or_else(|| fail("short gram key"))?;
                let prefix = &key[..end];
                if previous != Some(prefix) {
                    let (gram, _) = decode_gram(key)?;
                    emit(gram)?;
                    previous = Some(prefix);
                }
            }
            let mut fence = previous
                .ok_or_else(|| fail("missing successor gram row"))?
                .to_vec();
            fence.extend_from_slice(&u64::MAX.to_be_bytes());
            Ok(Some(fence))
        }
    }
}

#[cfg(test)]
mod verified_block_tests {
    use super::*;
    use std::collections::BTreeMap;

    #[derive(Default)]
    struct Memory {
        bodies: BTreeMap<String, Vec<u8>>,
        reads: usize,
    }
    impl BlockIo for Memory {
        fn read_block(&mut self, digest: &str) -> Result<Vec<u8>> {
            self.reads += 1;
            self.bodies
                .get(digest)
                .cloned()
                .ok_or_else(|| fail("fixture block absent"))
        }
        fn write_block(&mut self, body: &[u8]) -> Result<String> {
            let digest = crate::model::digest(body);
            self.bodies.insert(digest.clone(), body.to_vec());
            Ok(digest)
        }
    }
    #[derive(Default)]
    struct Cached {
        memory: Memory,
        blocks: BTreeMap<String, VerifiedBlock>,
    }
    impl BlockIo for Cached {
        fn read_block(&mut self, digest: &str) -> Result<Vec<u8>> {
            self.memory.read_block(digest)
        }
        fn write_block(&mut self, body: &[u8]) -> Result<String> {
            self.memory.write_block(body)
        }
        fn verified_block(&mut self, digest: &str) -> Result<VerifiedBlock> {
            if let Some(block) = self.blocks.get(digest) {
                return Ok(block.clone());
            }
            let block = verified_tree_block(digest, self.read_block(digest)?)?;
            self.blocks.insert(digest.to_owned(), block.clone());
            Ok(block)
        }
    }
    fn leaf() -> Node {
        Node::Leaf(vec![
            Record {
                key: b"a".to_vec(),
                value: b"first".to_vec(),
            },
            Record {
                key: b"b".to_vec(),
                value: b"second".to_vec(),
            },
        ])
    }

    #[test]
    fn packed_leaf_lookups_match_ordered_oracle_across_sparse_branches() {
        let mut io = Cached::default();
        let mut builder = Builder::default();
        let mut expected = Vec::new();
        for n in 1..=173u16 {
            let key = (3 * n).to_be_bytes().to_vec();
            let value = vec![n as u8; (n % 11) as usize];
            builder.push(&mut io, key.clone(), value.clone()).unwrap();
            expected.push(Record { key, value });
            if n % 2 == 0 {
                builder.flush(&mut io).unwrap();
            }
        }
        let root = builder.finish(&mut io).unwrap().unwrap();
        assert!(root.height >= 2);
        for bound in 0..=522u16 {
            let key = bound.to_be_bytes();
            let floor_row = expected
                .iter()
                .rev()
                .find(|row| row.key.as_slice() <= &key[..]);
            assert_eq!(
                floor(&mut io, Some(&root), &key).unwrap().as_ref(),
                floor_row
            );
            assert_eq!(
                get(&mut io, Some(&root), &key).unwrap(),
                floor_row
                    .filter(|row| row.key == key)
                    .map(|row| row.value.clone())
            );
            for strict in [false, true] {
                let later = expected
                    .iter()
                    .filter(|row| row.key.as_slice() > &key[..] || (!strict && row.key == key));
                let wanted: Vec<_> = later.take(5).cloned().collect();
                assert_eq!(
                    seek(&mut io, Some(&root), Some(&key), strict)
                        .unwrap()
                        .as_ref(),
                    wanted.first()
                );
                assert_eq!(
                    range(&mut io, Some(&root), Some(&key), strict, 5, 1024).unwrap(),
                    wanted
                );
            }
        }
        assert!(range(&mut io, Some(&root), None, false, 3, 10).is_err());
        assert_eq!(
            range(&mut io, Some(&root), None, false, 3, 11).unwrap(),
            expected[..1]
        );
    }

    #[test]
    fn gram_range_keeps_the_different_lookahead_and_skips_unrelated_leaves() {
        let mut io = Memory::default();
        let mut builder = Builder::default();
        let mut keys = Vec::new();
        for name in ["a\0é", "a\0界", "a\0🪐", "aaa"] {
            for p in 0..3 {
                let key = gram_key(name, p).unwrap();
                builder.push(&mut io, key.clone(), Vec::new()).unwrap();
                keys.push(key);
            }
            builder.flush(&mut io).unwrap();
        }
        let root = builder.finish(&mut io).unwrap().unwrap();
        assert_eq!(root.height, 1);
        let first = &keys[3];
        let rows = range_through_prefix(
            &mut io,
            Some(&root),
            Some(first),
            true,
            256,
            CHUNK_BYTES,
            Some(&first[..first.len() - 8]),
        )
        .unwrap();
        assert_eq!(
            rows.into_iter().map(|r| r.key).collect::<Vec<_>>(),
            keys[4..7]
        );
        assert_eq!(io.reads, 3);
    }

    #[test]
    fn packed_positions_charge_body_and_offsets_and_reject_invalid_framing() {
        let mut io = Cached::default();
        let mut builder = Builder::default();
        for n in 0..23000 {
            builder
                .push(&mut io, gram_key("aaa", n).unwrap(), Vec::new())
                .unwrap();
        }
        let root = builder.finish(&mut io).unwrap().unwrap();
        assert_eq!(root.height, 0);
        let block = load(&mut io, &root).unwrap();
        let raw = io.memory.bodies[&root.digest].clone();
        assert!(block.resident_bytes() >= raw.len() + 23000 * std::mem::size_of::<Frame>());
        assert!(block.resident_bytes() < raw.len() * 2);
        assert_eq!(
            get(&mut io, Some(&root), &gram_key("aaa", 22999).unwrap()).unwrap(),
            Some(Vec::new())
        );
        assert_eq!(io.memory.reads, 1);
        for at in [13, 30, raw.len() - 4] {
            let mut bad = raw.clone();
            bad[at..at + 4].copy_from_slice(&u32::MAX.to_le_bytes());
            assert!(verified_tree_block(&crate::model::digest(&bad), bad).is_err());
        }
    }

    #[test]
    fn distinct_memberships_match_range_steps_across_position_runs_and_leaf_splits() {
        let mut io = Memory::default();
        let mut builder = Builder::default();
        for name in ["\0", "a", "a\0", "a\0\0"] {
            builder
                .push(&mut io, gram_key(name, 0).unwrap(), Vec::new())
                .unwrap();
        }
        for position in 0..50_000 {
            builder
                .push(&mut io, gram_key("aaa", position).unwrap(), Vec::new())
                .unwrap();
        }
        for suffix in 0..1024 {
            let gram = format!("ab{}", char::from_u32(suffix).unwrap());
            builder
                .push(&mut io, gram_key(&gram, 0).unwrap(), Vec::new())
                .unwrap();
        }
        let root = builder.finish(&mut io).unwrap().unwrap();
        assert!(root.height > 0);
        let mut expected = Vec::new();
        let mut fence = None;
        loop {
            let batch = range(
                &mut io,
                Some(&root),
                fence.as_deref(),
                true,
                256,
                BLOCK_BYTES,
            )
            .unwrap();
            if batch.is_empty() {
                break;
            }
            for row in batch {
                let (name, _) = decode_gram(&row.key).unwrap();
                fence = Some(gram_key(&name, u64::MAX).unwrap());
                if expected.last() != Some(&name) {
                    expected.push(name);
                }
            }
        }
        let range_reads = io.reads;
        io.reads = 0;
        let mut actual = Vec::new();
        let mut after = None;
        while let Some(fence) =
            next_gram_memberships(&mut io, Some(&root), after.as_deref(), &mut |name| {
                actual.push(name);
                Ok(())
            })
            .unwrap()
        {
            assert!(after.as_ref().is_none_or(|prior| prior < &fence));
            after = Some(fence);
        }
        assert_eq!(actual, expected);
        assert_eq!(after, fence);
        assert_eq!(actual.len(), 1029);
        assert!(io.reads < range_reads);
    }

    #[test]
    fn membership_walk_preserves_key_summary_digest_and_emitter_errors() {
        let mut io = Memory::default();
        for key in [vec![0], vec![0xff; 13]] {
            let malformed = save(
                &mut io,
                Node::Leaf(vec![Record {
                    key,
                    value: Vec::new(),
                }]),
            )
            .unwrap();
            assert!(
                next_gram_memberships(&mut io, Some(&malformed), None, &mut |_| Ok(())).is_err()
            );
        }
        let valid = save(
            &mut io,
            Node::Leaf(vec![Record {
                key: gram_key("a", 0).unwrap(),
                value: Vec::new(),
            }]),
        )
        .unwrap();
        let failure =
            next_gram_memberships(&mut io, Some(&valid), None, &mut |_| Err("scratch".into()));
        assert_eq!(failure.unwrap_err(), "scratch");
        let mut changed = valid.clone();
        changed.count += 1;
        assert!(next_gram_memberships(&mut io, Some(&changed), None, &mut |_| Ok(())).is_err());
        io.bodies.get_mut(&valid.digest).unwrap()[0] ^= 1;
        assert!(next_gram_memberships(&mut io, Some(&valid), None, &mut |_| Ok(())).is_err());
    }

    #[test]
    fn default_verification_rejects_hash_and_decoding_failures() {
        let mut io = Memory::default();
        let root = save(&mut io, leaf()).unwrap();
        let block = io.verified_block(&root.digest).unwrap();
        assert_eq!(block.digest(), root.digest);
        assert!(block.resident_bytes() > std::mem::size_of::<VerifiedBlockData>());
        let body = io.bodies.get_mut(&root.digest).unwrap();
        body[0] ^= 1;
        assert!(io.verified_block(&root.digest).is_err());
        let malformed = b"not a tree block";
        let digest = io.write_block(malformed).unwrap();
        assert!(io.verified_block(&digest).is_err());
    }

    #[test]
    fn cached_node_is_shared_but_every_requested_summary_is_checked() {
        let mut io = Cached::default();
        let root = save(&mut io, leaf()).unwrap();
        let first = load(&mut io, &root).unwrap();
        let second = load(&mut io, &root).unwrap();
        assert!(Arc::ptr_eq(&first.inner, &second.inner));
        assert_eq!(io.memory.reads, 1);

        let mut changed = root.clone();
        changed.count += 1;
        assert!(load(&mut io, &changed).is_err());
        changed = root.clone();
        changed.last = b"c".to_vec();
        assert!(load(&mut io, &changed).is_err());
        changed = root.clone();
        changed.height += 1;
        assert!(load(&mut io, &changed).is_err());
        changed = root.clone();
        changed.digest = "0".repeat(64);
        // Even a faulty adapter returning a verified block under the wrong key
        // cannot authenticate the caller's different digest through `load`.
        io.blocks.insert(changed.digest.clone(), first);
        assert!(load(&mut io, &changed).is_err());
        assert_eq!(io.memory.reads, 1);
    }

    #[test]
    fn cached_readers_reuse_nodes_and_return_only_selected_records() {
        let mut io = Cached::default();
        let left = save(&mut io, leaf()).unwrap();
        let right = save(
            &mut io,
            Node::Leaf(vec![Record {
                key: b"c".to_vec(),
                value: b"third".to_vec(),
            }]),
        )
        .unwrap();
        let root = save(&mut io, Node::Branch(vec![left, right])).unwrap();
        assert_eq!(
            seek(&mut io, Some(&root), Some(b"a"), true)
                .unwrap()
                .unwrap()
                .key,
            b"b"
        );
        assert_eq!(
            floor(&mut io, Some(&root), b"z").unwrap().unwrap().key,
            b"c"
        );
        assert_eq!(
            range(&mut io, Some(&root), Some(b"a"), true, 4, 1024)
                .unwrap()
                .len(),
            2
        );
        let mut keys = Vec::new();
        visit(&mut io, Some(&root), &mut |row| {
            keys.push(row.key.clone());
            Ok(())
        })
        .unwrap();
        assert_eq!(keys, vec![b"a".to_vec(), b"b".to_vec(), b"c".to_vec()]);
        assert_eq!(io.memory.reads, 3);
    }
}
