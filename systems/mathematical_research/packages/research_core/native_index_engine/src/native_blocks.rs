//! Bounded immutable source/field storage, shared by bulk construction and saves.
//! Tree bodies are content-addressed; parent summaries authenticate exact bounds.
//! A checkpoint serializes only the bounded packing frontier, never all field text.
use serde::{Deserialize, Serialize};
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
enum Node {
    Leaf(Vec<Record>),
    Branch(Vec<TreeRef>),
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
fn decode(raw: &[u8]) -> Result<Node> {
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
            for _ in 0..n {
                rows.push(Record {
                    key: d.bytes(MAX_KEY)?.to_vec(),
                    value: d.bytes(CHUNK_BYTES)?.to_vec(),
                });
            }
            if rows.iter().any(|r| r.key.is_empty())
                || rows.windows(2).any(|p| p[0].key >= p[1].key)
            {
                return Err(fail("leaf order differs"));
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
fn summary(node: &Node, digest: String) -> Result<TreeRef> {
    let (height, count, first, last) = match node {
        Node::Leaf(rows) => (
            0,
            rows.len() as u64,
            rows.first().ok_or_else(|| fail("empty leaf"))?.key.clone(),
            rows.last().unwrap().key.clone(),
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
    let root = summary(&checked, digest.clone())?;
    if io.write_block(&body)? != digest {
        return Err(fail("writer returned different digest"));
    }
    Ok(root)
}
fn load<I: BlockIo + ?Sized>(io: &mut I, root: &TreeRef) -> Result<Node> {
    checked_ref(root)?;
    let raw = io.read_block(&root.digest)?;
    if raw.len() > BLOCK_BYTES || crate::model::digest(&raw) != root.digest {
        return Err(fail("content hash differs"));
    }
    let node = decode(&raw)?;
    if summary(&node, root.digest.clone())? != *root {
        return Err(fail("content summary differs"));
    }
    Ok(node)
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
    let root = summary(&node, crate::model::digest(raw))?;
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
    pub fn last_key(&self) -> Option<Vec<u8>> { self.last.clone() }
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
pub(crate) fn seek<I: BlockIo + ?Sized>(
    io: &mut I,
    root: Option<&TreeRef>,
    bound: Option<&[u8]>,
    strict: bool,
) -> Result<Option<Record>> {
    let Some(root) = root else {
        return Ok(None);
    };
    checked_ref(root)?;
    if bound
        .is_some_and(|key| root.last.as_slice() < key || (strict && root.last.as_slice() == key))
    {
        return Ok(None);
    }
    match load(io, root)? {
        Node::Leaf(rows) => Ok(rows.into_iter().find(|r| {
            bound.is_none_or(|key| r.key.as_slice() > key || (!strict && r.key.as_slice() == key))
        })),
        Node::Branch(children) => {
            for child in children {
                if let Some(row) = seek(io, Some(&child), bound, strict)? {
                    return Ok(Some(row));
                }
            }
            Ok(None)
        }
    }
}
pub(crate) fn get<I: BlockIo + ?Sized>(
    io: &mut I,
    root: Option<&TreeRef>,
    key: &[u8],
) -> Result<Option<Vec<u8>>> {
    Ok(seek(io, root, Some(key), false)?
        .filter(|r| r.key == key)
        .map(|r| r.value))
}
pub(crate) fn floor<I: BlockIo + ?Sized>(
    io: &mut I,
    root: Option<&TreeRef>,
    key: &[u8],
) -> Result<Option<Record>> {
    let Some(root) = root else {
        return Ok(None);
    };
    checked_ref(root)?;
    if root.first.as_slice() > key {
        return Ok(None);
    }
    match load(io, root)? {
        Node::Leaf(rows) => Ok(rows.into_iter().rev().find(|r| r.key.as_slice() <= key)),
        Node::Branch(children) => {
            for child in children.into_iter().rev() {
                if let Some(row) = floor(io, Some(&child), key)? {
                    return Ok(Some(row));
                }
            }
            Ok(None)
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
    match load(io, root)? {
        Node::Leaf(rows) => {
            for row in &rows {
                f(row)?;
            }
        }
        Node::Branch(children) => {
            for child in &children {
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
    if limit == 0 || limit > 65536 || max_bytes == 0 || max_bytes > 2 * BLOCK_BYTES {
        return Err(fail("range envelope differs"));
    }
    fn walk<I: BlockIo + ?Sized>(
        io: &mut I,
        root: &TreeRef,
        bound: Option<&[u8]>,
        strict: bool,
        limit: usize,
        max_bytes: usize,
        bytes: &mut usize,
        rows: &mut Vec<Record>,
    ) -> Result<bool> {
        checked_ref(root)?;
        if bound.is_some_and(|k| root.last.as_slice() < k || (strict && root.last.as_slice() == k))
        {
            return Ok(true);
        }
        match load(io, root)? {
            Node::Leaf(items) => {
                for row in items {
                    if bound.is_some_and(|k| {
                        row.key.as_slice() < k || (strict && row.key.as_slice() == k)
                    }) {
                        continue;
                    }
                    let size = 8 + row.key.len() + row.value.len();
                    if rows.len() == limit || *bytes + size > max_bytes {
                        if rows.is_empty() {
                            return Err(fail("range budget cannot hold first record"));
                        }
                        return Ok(false);
                    }
                    *bytes += size;
                    rows.push(row);
                }
            }
            Node::Branch(children) => {
                for child in children {
                    if !walk(io, &child, bound, strict, limit, max_bytes, bytes, rows)? {
                        return Ok(false);
                    }
                }
            }
        }
        Ok(true)
    }
    let mut rows = Vec::new();
    if let Some(root) = root {
        walk(io, root, bound, strict, limit, max_bytes, &mut 0, &mut rows)?;
    }
    Ok(rows)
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
            return Err(fail("JSON builder is complete or has an incompatible profile"));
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
            return Err(fail("JSON builder is complete or has an incompatible profile"));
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
    if !(1..=3).contains(&gram.chars().count()) {
        return Err(fail("gram width differs"));
    }
    let mut out = Vec::new();
    for b in gram.bytes() {
        out.push(b);
        if b == 0 {
            out.push(255);
        }
    }
    out.extend_from_slice(&[0, 0]);
    out.extend_from_slice(&position.to_be_bytes());
    Ok(out)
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
