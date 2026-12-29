//! Immutable, cut-addressed posting changes over a sealed incumbent index.
//! The caller binds the old base, owns the transaction and validates each
//! preimage. Inputs to a partially completed merge stay visible only past
//! their consumed prefix; its already-written output is visible immediately.
//! Retiring consumed pages therefore requires no later whole-run collection.
use crate::pages::{self, AuditProbe, Entry, PageIo, PageResult as Result, Root};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::cmp::Ordering;

#[path = "posting_segments_run_hints.rs"]
mod run_hints;
#[path = "posting_segments_identity.rs"]
pub(crate) mod identity;

pub(crate) const BULK_READY: bool = false;
// Ordinary map keys are at most MAX_KEY_BYTES. A temporal key prefixes a
// canonical owner (up to 64 KiB) with its 8-byte term ID.
const MAX_LOGICAL_KEY: usize = 8 + 64 * 1024;
const BLOCK_ROWS: usize = 256;
const BLOCK_BYTES: usize = 256 * 1024;
const MAX_ENTRY_WEIGHT: usize = MAX_LOGICAL_KEY + pages::MAX_VALUE_BYTES + 64;
const FILTER_BYTES: usize = 64;
pub(crate) const LOOKUP_BATCH_KEYS: usize = 1024;
type Selected = Option<Vec<u8>>;
type Posting = (Vec<u8>, Selected);

// Count actual key/run decisions rather than estimating from filter density.
// Kept on the stack for one ordinary role. No new pass over keys or pages.
#[derive(Debug, Default, PartialEq)]
pub(crate) struct ProbeWork {
    pub(crate) bloom_probes: u64,
    pub(crate) bloom_rejections: u64,
    pub(crate) hint_probes: u64,
    pub(crate) hint_rejections: u64,
    pub(crate) normal_windows: u64,
    pub(crate) scalar_keys: u64,
    pub(crate) wide_fallback_keys: u64,
    pub(crate) excluded_cut_windows: u64,
}

impl ProbeWork {
    fn may_match_suffix(&mut self, run: &Run, signature: [u16; 3]) -> bool {
        let Some(bits) = &run.hint else { return true };
        self.hint_probes += 1;
        let possible = bits.possible(signature);
        self.hint_rejections += u64::from(!possible);
        possible
    }

    fn may_contain(&mut self, run: &Run, signature: &[usize; 3]) -> Result<bool> {
        let hit = run.may_contain(signature)?;
        self.bloom_probes += 1;
        self.bloom_rejections += u64::from(!hit);
        Ok(hit)
    }
}

fn error(message: &str) -> String {
    format!("posting segment: {message}")
}

#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord)]
struct Point {
    key: Vec<u8>,
    cut: u64,
}
#[derive(Clone, Debug)]
struct Row {
    point: Point,
    value: Selected,
}
impl Row {
    fn weight(&self) -> usize {
        64 + self.point.key.len() + self.value.as_ref().map_or(0, Vec::len)
    }
}
fn check_key(key: &[u8]) -> Result<()> {
    if key.len() > MAX_LOGICAL_KEY {
        Err(error("key exceeds existing posting envelope"))
    } else {
        Ok(())
    }
}
fn valid_row(row: &Row) -> Result<()> {
    check_key(&row.point.key)?;
    if row
        .value
        .as_ref()
        .is_some_and(|v| v.len() > pages::MAX_VALUE_BYTES)
    {
        return Err(error("value exceeds existing posting envelope"));
    }
    Ok(())
}
// Normal coordinates are prefix-free tuples (arbitrary binary key, cut).
// Use the ordinal lane if the exact framing would exceed an old page limit.
fn encoded(point: &Point) -> Option<Vec<u8>> {
    coordinate(&point.key, point.cut)
}
pub(crate) fn fits_normal_key(key: &[u8]) -> bool {
    key.len() <= (pages::MAX_KEY_BYTES - 10) / 2
        || key.len() + 10 + key.iter().filter(|&&byte| byte == 0).count() <= pages::MAX_KEY_BYTES
}
fn coordinate(key: &[u8], cut: u64) -> Option<Vec<u8>> {
    let n = 10 + key.len() + key.iter().filter(|&&v| v == 0).count();
    if n > pages::MAX_KEY_BYTES {
        return None;
    }
    let mut raw = Vec::with_capacity(n);
    for &b in key {
        raw.push(b);
        if b == 0 {
            raw.push(255);
        }
    }
    raw.extend([0, 0]);
    raw.extend(cut.to_be_bytes());
    Some(raw)
}
fn normal_parts(raw: &[u8]) -> Result<(&[u8], u64)> {
    if raw.len() < 10 || raw[raw.len() - 10..raw.len() - 8] != [0, 0] {
        return Err(error("normal coordinate framing"));
    }
    Ok((&raw[..raw.len() - 10], u64::from_be_bytes(raw[raw.len() - 8..].try_into().unwrap())))
}
fn normal_point(raw: &[u8]) -> Result<Point> {
    let (body, cut) = normal_parts(raw)?;
    let mut key = Vec::with_capacity(body.len());
    let mut i = 0;
    while i < body.len() {
        let b = body[i];
        i += 1;
        if b == 0 {
            if body.get(i) != Some(&255) {
                return Err(error("normal coordinate escape"));
            }
            i += 1
        }
        key.push(b);
    }
    Ok(Point { key, cut })
}
fn normal_value(v: &[u8]) -> Result<Selected> {
    Ok(normal_value_ref(v)?.map(<[u8]>::to_vec))
}
// The issuer must cover every physical key, including deletions. Neither
// a run's consumption frontier nor its current visibility clips this read.
pub(crate) fn normal_entry(raw: &[u8], value: &[u8]) -> Result<(Vec<u8>, u64)> {
    let p = normal_point(raw)?;
    normal_value_ref(value)?;
    Ok((p.key, p.cut))
}
fn normal_value_ref(v: &[u8]) -> Result<Option<&[u8]>> {
    match v.split_first() {
        Some((&0, [])) => Ok(None),
        Some((&1, bytes)) => Ok(Some(bytes)),
        _ => Err(error("normal posting value framing")),
    }
}
fn simple_entry(row: &Row) -> Option<Entry> {
    if row
        .value
        .as_ref()
        .is_some_and(|v| v.len() >= pages::MAX_VALUE_BYTES)
    {
        return None;
    }
    let key = encoded(&row.point)?;
    let mut value = Vec::with_capacity(1 + row.value.as_ref().map_or(0, Vec::len));
    value.push(u8::from(row.value.is_some()));
    if let Some(v) = &row.value {
        value.extend_from_slice(v)
    }
    Some((key, value))
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Forest {
    roots: Vec<Root>,
    // At most the first leaf still physically contains a consumed prefix.
    after: Option<Vec<u8>>,
}
impl Forest {
    fn check(&self) -> Result<()> {
        for r in &self.roots {
            pages::validate_root(r)?
        }
        if self.roots.windows(2).any(|p| p[0].last >= p[1].first) {
            return Err(error("unordered forest roots"));
        }
        if let Some(bound) = &self.after {
            if bound.len() > pages::MAX_KEY_BYTES
                || self
                    .roots
                    .first()
                    .is_none_or(|r| r.height != 0 || bound < &r.first || bound >= &r.last)
            {
                return Err(error("invalid consumed leaf frontier"));
            }
        }
        Ok(())
    }
    fn push<I: PageIo + ?Sized>(&mut self, io: &mut I, mut root: Root) -> Result<()> {
        if self.after.is_some() || self.roots.last().is_some_and(|r| r.last >= root.first) {
            return Err(error("append to consumed or unordered forest"));
        }
        while self.roots.last().is_some_and(|r| r.height == root.height) {
            let left = self.roots.pop().unwrap();
            root = pages::bulk_branch(io, vec![left, root])?;
        }
        self.roots.push(root);
        Ok(())
    }
    fn add<I: PageIo + ?Sized>(&mut self, io: &mut I, rows: Vec<Entry>) -> Result<()> {
        let mut block = Vec::new();
        let mut bytes = pages::PAGE_HEADER_BYTES;
        for row in rows {
            let cost = pages::bulk_leaf_entry_bytes(&row)?;
            if !block.is_empty() && bytes + cost > pages::PAGE_TARGET_BYTES {
                let leaf = pages::bulk_leaf(io, std::mem::take(&mut block))?;
                self.push(io, leaf)?;
                bytes = pages::PAGE_HEADER_BYTES;
            }
            bytes += cost;
            block.push(row);
        }
        if !block.is_empty() {
            let leaf = pages::bulk_leaf(io, block)?;
            self.push(io, leaf)?
        }
        Ok(())
    }
    fn get<I: PageIo + ?Sized>(&self, io: &mut I, key: &[u8]) -> Result<Option<Vec<u8>>> {
        if self.after.as_deref().is_some_and(|a| key <= a) {
            return Ok(None);
        }
        let i = self.roots.partition_point(|r| r.last.as_slice() < key);
        match self.roots.get(i).filter(|r| r.first.as_slice() <= key) {
            Some(r) => pages::get(io, Some(r), key),
            None => Ok(None),
        }
    }
    fn seek<'a, I: PageIo + ?Sized>(
        &'a self,
        io: &mut I,
        mut key: Option<&'a [u8]>,
        reverse: bool,
        mut strict: bool,
    ) -> Result<Option<Entry>> {
        let floor = self.after.as_deref();
        if reverse && key.zip(floor).is_some_and(|(k, f)| k <= f) {
            return Ok(None);
        }
        if !reverse && floor.is_some_and(|f| key.is_none_or(|k| k <= f)) {
            key = floor;
            strict = true;
        }
        let result = if reverse {
            let end = key.map_or(self.roots.len(), |k| {
                self.roots.partition_point(|r| {
                    r.first.as_slice() < k || (!strict && r.first.as_slice() == k)
                })
            });
            match end.checked_sub(1) {
                Some(i) => pages::seek(io, Some(&self.roots[i]), key, true, strict)?,
                None => None,
            }
        } else {
            let i = key.map_or(0, |k| {
                self.roots.partition_point(|r| {
                    r.last.as_slice() < k || (strict && r.last.as_slice() == k)
                })
            });
            match self.roots.get(i) {
                Some(r) => pages::seek(io, Some(r), key, false, strict)?,
                None => None,
            }
        };
        Ok(result.filter(|(k, _)| floor.is_none_or(|f| k.as_slice() > f)))
    }
    fn retire_prefix<I: PageIo + ?Sized>(&mut self, io: &mut I, bound: &[u8]) -> Result<()> {
        fn trim<I: PageIo + ?Sized>(
            io: &mut I,
            root: Root,
            bound: &[u8],
            out: &mut Vec<Root>,
        ) -> Result<()> {
            if root.first.as_slice() > bound {
                out.push(root);
                return Ok(());
            }
            if root.height == 0 {
                if root.last.as_slice() <= bound {
                    io.retire(root.id)?
                } else {
                    out.push(root)
                }
                return Ok(());
            }
            let AuditProbe::Branch { children, .. } = pages::audit_probe(io, &root)? else {
                return Err(error("branch expected during compaction"));
            };
            for child in children {
                trim(io, child, bound, out)?
            }
            io.retire(root.id)
        }
        let mut kept = Vec::new();
        for root in std::mem::take(&mut self.roots) {
            trim(io, root, bound, &mut kept)?
        }
        self.after = kept
            .first()
            .filter(|r| r.first.as_slice() <= bound)
            .map(|_| bound.to_vec());
        self.roots = kept;
        Ok(())
    }
}

// The wide lane is rare in ordinary science but necessary for the complete
// incumbent wire envelope. Roots there order rows by monotonically assigned
// 8-byte ordinals. Binary search compares their authenticated full coordinates.
// Values have an independent ordinal tree so an existing maximum-size value
// never pays an additional tag/coordinate byte against its page limit.
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Wide {
    keys: Forest,
    values: Forest,
    start: u64,
    end: u64,
}
impl Wide {
    fn point<I: PageIo + ?Sized>(&self, io: &mut I, id: u64) -> Result<(Point, bool)> {
        let raw = self
            .keys
            .get(io, &id.to_be_bytes())?
            .ok_or_else(|| error("missing wide posting ordinal"))?;
        Self::decode_point(&raw)
    }
    fn decode_point(raw: &[u8]) -> Result<(Point, bool)> {
        if raw.len() < 9 || raw[8] > 1 {
            return Err(error("wide coordinate framing"));
        }
        let key = raw[9..].to_vec();
        check_key(&key)?;
        Ok((
            Point {
                cut: u64::from_be_bytes(raw[..8].try_into().unwrap()),
                key,
            },
            raw[8] == 1,
        ))
    }
    fn position<I: PageIo + ?Sized>(&self, io: &mut I, bound: &Point, upper: bool) -> Result<u64> {
        let mut lo = self.start;
        let mut hi = self.end;
        while lo < hi {
            let mid = lo + (hi - lo) / 2;
            let (p, _) = self.point(io, mid)?;
            if p < *bound || (upper && p == *bound) {
                lo = mid + 1
            } else {
                hi = mid
            }
        }
        Ok(lo)
    }
    fn seek<I: PageIo + ?Sized>(
        &self,
        io: &mut I,
        bound: Option<&Point>,
        rev: bool,
        strict: bool,
    ) -> Result<Option<Row>> {
        if self.start == self.end {
            return Ok(None);
        }
        let pos = match bound {
            Some(p) => self.position(io, p, if rev { !strict } else { strict })?,
            None => {
                if rev {
                    self.end
                } else {
                    self.start
                }
            }
        };
        let ix = if rev {
            if pos == self.start {
                return Ok(None);
            }
            pos - 1
        } else {
            if pos == self.end {
                return Ok(None);
            }
            pos
        };
        let (point, selected) = self.point(io, ix)?;
        let value = self.values.get(io, &ix.to_be_bytes())?;
        if selected != value.is_some() {
            return Err(error("wide value differs from selected presence"));
        }
        Ok(Some(Row { point, value }))
    }
    fn append<I: PageIo + ?Sized>(&mut self, io: &mut I, rows: Vec<Row>) -> Result<()> {
        let mut keys = Vec::new();
        let mut values = Vec::new();
        for row in rows {
            let id = self.end.to_be_bytes().to_vec();
            self.end = self
                .end
                .checked_add(1)
                .ok_or_else(|| error("wide ordinal overflow"))?;
            let mut data = row.point.cut.to_be_bytes().to_vec();
            data.push(u8::from(row.value.is_some()));
            data.extend(row.point.key);
            keys.push((id.clone(), data));
            if let Some(value) = row.value {
                values.push((id, value))
            }
        }
        self.keys.add(io, keys)?;
        self.values.add(io, values)
    }
    fn discard<I: PageIo + ?Sized>(&mut self, io: &mut I, point: &Point) -> Result<()> {
        let end = self.position(io, point, true)?;
        if end != self.start {
            let bound = (end - 1).to_be_bytes();
            self.keys.retire_prefix(io, &bound)?;
            self.values.retire_prefix(io, &bound)?;
            self.start = end;
        }
        Ok(())
    }
}
fn normal_bound(p: &Point) -> Vec<u8> {
    if let Some(k) = encoded(p) {
        return k;
    }
    let mut k = Vec::with_capacity(pages::MAX_KEY_BYTES);
    for &b in &p.key {
        if k.len() == pages::MAX_KEY_BYTES {
            return k;
        }
        k.push(b);
        if b == 0 && k.len() < pages::MAX_KEY_BYTES {
            k.push(255)
        }
    }
    // A complete normal coordinate cannot be a prefix of any wider coordinate.
    for b in [0, 0].into_iter().chain(p.cut.to_be_bytes()) {
        if k.len() == pages::MAX_KEY_BYTES {
            break;
        }
        k.push(b)
    }
    k
}
fn full_stamp(key: &[u8]) -> [u16; 3] {
    let h = Sha256::digest(&key[key.len().saturating_sub(32)..]);
    std::array::from_fn(|i| u16::from_be_bytes([h[2 * i], h[2 * i + 1]]))
}
fn persisted_stamp(full: [u16; 3]) -> [usize; 3] {
    full.map(|i| i as usize % (FILTER_BYTES * 8))
}
fn stamp(key: &[u8]) -> [usize; 3] {
    persisted_stamp(full_stamp(key))
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Run {
    #[serde(skip)]
    hint: Option<run_hints::Bits>,
    /// Transient, only while applying the authenticated predecessor.
    #[serde(skip)]
    covered: bool,
    normal: Forest,
    wide: Wide,
    filter: Vec<u8>,
    min_cut: u64,
    max_cut: u64,
}
impl Default for Run {
    fn default() -> Self {
        Self {
            hint: None,
            covered: false,
            normal: Default::default(),
            wide: Default::default(),
            filter: vec![0; FILTER_BYTES],
            min_cut: u64::MAX,
            max_cut: 0,
        }
    }
}
impl Run {
    fn fresh(track: bool) -> Self {
        Self { hint: track.then(run_hints::Bits::empty), ..Self::default() }
    }

    fn empty(&self) -> bool {
        self.normal.roots.is_empty() && self.wide.start == self.wide.end
    }
    fn may_contain(&self, stamp: &[usize; 3]) -> Result<bool> {
        if self.filter.len() != FILTER_BYTES {
            return Err(error("bad filter width"));
        }
        Ok(stamp
            .iter()
            .all(|i| self.filter[i / 8] & (1 << (i % 8)) != 0))
    }
    fn check(&self) -> Result<()> {
        self.normal.check()?;
        self.wide.keys.check()?;
        self.wide.values.check()?;
        if self.filter.len() != FILTER_BYTES
            || self.wide.start > self.wide.end
            || ((self.wide.start == self.wide.end) != self.wide.keys.roots.is_empty())
            || (!self.empty() && self.min_cut > self.max_cut)
        {
            return Err(error("invalid run extent"));
        }
        Ok(())
    }
    fn seek<I: PageIo + ?Sized>(
        &self,
        io: &mut I,
        bound: Option<&Point>,
        rev: bool,
        strict: bool,
    ) -> Result<Option<Row>> {
        let fence = bound.map(normal_bound);
        let reg = self
            .normal
            .seek(io, fence.as_deref(), rev, strict)?
            .map(|(k, v)| -> Result<Row> {
                Ok(Row {
                    point: normal_point(&k)?,
                    value: normal_value(&v)?,
                })
            })
            .transpose()?;
        let wide = self.wide.seek(io, bound, rev, strict)?;
        match (reg, wide) {
            (Some(a), Some(b)) => match a.point.cmp(&b.point) {
                Ordering::Equal => Err(error("duplicate normal/wide posting")),
                Ordering::Less => Ok(Some(if rev { b } else { a })),
                Ordering::Greater => Ok(Some(if rev { a } else { b })),
            },
            (a, b) => Ok(a.or(b)),
        }
    }
    fn append<I: PageIo + ?Sized>(&mut self, io: &mut I, rows: Vec<Row>) -> Result<()> {
        let mut norm = Vec::new();
        let mut wide = Vec::new();
        for row in rows {
            self.min_cut = self.min_cut.min(row.point.cut);
            self.max_cut = self.max_cut.max(row.point.cut);
            let full = full_stamp(&row.point.key);
            if let Some(bits) = &mut self.hint {
                bits.add(full);
            }
            for i in persisted_stamp(full) {
                self.filter[i / 8] |= 1 << (i % 8)
            }
            match simple_entry(&row) {
                Some(v) => norm.push(v),
                None => wide.push(row),
            }
        }
        self.normal.add(io, norm)?;
        self.wide.append(io, wide)
    }
    fn discard<I: PageIo + ?Sized>(&mut self, io: &mut I, through: &Point) -> Result<()> {
        self.normal.retire_prefix(io, &normal_bound(through))?;
        self.wide.discard(io, through)
    }
    fn columns(&self) -> [(PhysicalColumn, &Forest); 3] {
        [
            (PhysicalColumn::Normal, &self.normal),
            (PhysicalColumn::WideCoordinates, &self.wide.keys),
            (PhysicalColumn::WideValues, &self.wide.values),
        ]
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Merge {
    left: Run,
    right: Run,
    output: Run,
}

// The merge reads only the next row on each side, even at a step boundary.
// Hold one leaf per normal input instead of seeking from the root for each
// successive row. Wide and mixed inputs retain their joint ordinal search.
#[derive(Default)]
struct MergeInput {
    leaf: Option<pages::LeafSuffix>,
}
impl MergeInput {
    fn next<I: PageIo + ?Sized>(
        &mut self,
        io: &mut I,
        run: &Run,
        after: Option<&Point>,
        stream: bool,
    ) -> Result<Option<Row>> {
        if !stream || run.wide.start != run.wide.end {
            return run.seek(io, after, false, after.is_some());
        }
        self.normal(io, run, || after.map(normal_bound), |entry| {
            Ok(Row {
                point: normal_point(&entry.0)?,
                value: normal_value(&entry.1)?,
            })
        })
    }

    // Both merge paths consume an authenticated suffix. Only a leaf
    // transition needs the previous coordinate as a seek bound.
    fn normal<I: PageIo + ?Sized, K: AsRef<[u8]>, T>(
        &mut self,
        io: &mut I,
        run: &Run,
        previous: impl FnOnce() -> Option<K>,
        read: impl FnOnce(&Entry) -> Result<T>,
    ) -> Result<Option<T>> {
        let entry = match self.leaf.as_mut().and_then(pages::LeafSuffix::next) {
            Some(entry) => entry,
            None => {
                let key = previous();
                let bound = key.as_ref().map(AsRef::as_ref).or(run.normal.after.as_deref());
                let roots = &run.normal.roots;
                let at = bound.map_or(0, |k| roots.partition_point(|r| r.last.as_slice() <= k));
                let Some(root) = roots.get(at) else {
                    return Ok(None);
                };
                self.leaf
                    .insert(pages::leaf_suffix(io, root, bound)?)
                    .next()
                    .ok_or_else(|| error("missing merge row"))?
            }
        };
        read(entry).map(Some)
    }
}

#[path = "posting_segments_normal_merge.rs"]
mod normal_merge;

impl Merge {
    #[cfg(test)]
    fn step<I: PageIo + ?Sized>(&mut self, io: &mut I) -> Result<bool> {
        self.step_tracking(io, None)
    }
    fn step_tracking<I: PageIo + ?Sized>(
        &mut self,
        io: &mut I,
        recovery: Option<&mut identity::Recovery>,
    ) -> Result<bool> {
        if io.page_format() == pages::PageFormat::CompactV3
            && [&self.left, &self.right, &self.output].iter()
            .all(|run| run.wide.start == 0 && run.wide.end == 0)
        {
            return self.normal_step(io, recovery);
        }
        self.output.covered &= self.left.covered && self.right.covered;
        self.step_with(io, true)
    }
    #[cfg(test)]
    fn step_scalar<I: PageIo + ?Sized>(&mut self, io: &mut I) -> Result<bool> {
        self.step_with(io, false)
    }
    fn step_with<I: PageIo + ?Sized>(&mut self, io: &mut I, stream: bool) -> Result<bool> {
        let (mut a, mut b) = (MergeInput::default(), MergeInput::default());
        let mut left = a.next(io, &self.left, None, stream)?;
        let mut right = b.next(io, &self.right, None, stream)?;
        let mut rows = Vec::new();
        let mut weight = 0;
        let (mut left_after, mut right_after) = (None, None);
        // Each original block can have at most BLOCK_ROWS rows and no more
        // than max(MAX_ENTRY_WEIGHT,BLOCK_BYTES) bytes incl framing. Three
        // such blocks per arriving block give an equal-level pair time to
        // finish before the next pair. Buffered material stays bounded even
        // for maximum-width keys and values.
        while rows.len() < BLOCK_ROWS * 4 && weight < MAX_ENTRY_WEIGHT * 4 {
            let take_left = match (&left, &right) {
                (None, None) => break,
                (Some(_), None) => true,
                (None, Some(_)) => false,
                (Some(a), Some(b)) => match a.point.cmp(&b.point) {
                    Ordering::Equal => {
                        return Err(error("duplicate posting cut across merge sources"));
                    }
                    o => o == Ordering::Less,
                },
            };
            let row = if take_left {
                let row = left.take().unwrap();
                left = a.next(io, &self.left, Some(&row.point), stream)?;
                left_after = Some(rows.len());
                row
            } else {
                let row = right.take().unwrap();
                right = b.next(io, &self.right, Some(&row.point), stream)?;
                right_after = Some(rows.len());
                row
            };
            weight += row.weight();
            rows.push(row);
        }
        drop((a, b));
        let left_after = left_after.map(|i| rows[i].point.clone());
        let right_after = right_after.map(|i| rows[i].point.clone());
        self.output.append(io, rows)?;
        if let Some(p) = left_after {
            self.left.discard(io, &p)?
        }
        if let Some(p) = right_after {
            self.right.discard(io, &p)?
        }
        if left.is_none() != self.left.empty() || right.is_none() != self.right.empty() {
            return Err(error("retired prefix disagrees with merge cursor"));
        }
        Ok(self.left.empty() && self.right.empty())
    }
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Level {
    ready: Vec<Run>,
    merging: Option<Merge>,
}

/// One complete half-open slice of the frozen map overlaid by the visible
/// runs at the latest cut. Valid only during this immutable reader call.
/// The exclusive fence can precede the end of the gram, even when the last
/// logical key was a deletion. Never infer exhaustion across that fence.
pub(crate) struct ReadWindow {
    first: Vec<u8>,
    before: Vec<u8>,
    complete: bool,
    rows: Vec<Entry>,
}

impl ReadWindow {
    pub(crate) fn covers(&self, key: &[u8]) -> bool {
        key.len() <= pages::MAX_KEY_BYTES && self.first.as_slice() <= key && key < self.before.as_slice()
    }

    pub(crate) fn get(&self, key: &[u8]) -> Selected {
        self.rows.binary_search_by(|(k, _)| k.as_slice().cmp(key)).ok()
            .map(|i| self.rows[i].1.clone())
    }

    /// Outer None means the answer may lie outside the authenticated slice.
    pub(crate) fn seek(&self, key: &[u8], reverse: bool, strict: bool) -> Option<Option<Entry>> {
        if !self.covers(key) {
            return None;
        }
        let at = self.rows.partition_point(|(k, _)| {
            k.as_slice() < key || (reverse != strict && k.as_slice() == key)
        });
        if reverse {
            return at.checked_sub(1).map(|i| Some(self.rows[i].clone()));
        }
        match self.rows.get(at) {
            Some(entry) => Some(Some(entry.clone())),
            None if self.complete => Some(None),
            None => None,
        }
    }
}

// Keep the smallest distinct coordinates observed, including tombstones.
// Each discarded key moves the exclusive upper fence towards the start.
// Ordered inputs may then stop at that fence. Later inputs can shrink the
// proven interval further, but cannot expose a previously discarded row.
struct WindowMerge {
    rows: std::collections::BTreeMap<Vec<u8>, (u64, Selected)>,
    before: Vec<u8>,
    bytes: usize,
    budget: usize,
    limit: usize,
    complete: bool,
}

impl WindowMerge {
    fn add(&mut self, key: Vec<u8>, cut: u64, value: Selected) -> Result<bool> {
        if key >= self.before {
            return Ok(false);
        }
        let weight = |key: &[u8], v: &Selected| 96 + key.len() + v.as_ref().map_or(0, Vec::len);
        if let Some((previous, old)) = self.rows.get(&key) {
            match cut.cmp(previous) {
                Ordering::Equal => return Err(error("duplicate selected posting cut")),
                Ordering::Less => return Ok(true),
                Ordering::Greater => self.bytes -= weight(&key, old),
            }
        }
        self.bytes += weight(&key, &value);
        self.rows.insert(key, (cut, value));
        while !self.rows.is_empty() &&
            (self.rows.len() > self.limit || self.bytes + self.before.len() > self.budget)
        {
            let (key, (_, old)) = self.rows.pop_last().ok_or_else(|| error("empty posting window"))?;
            self.bytes -= weight(&key, &old);
            self.before = key;
            self.complete = false;
        }
        Ok(true)
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Segments {
    #[serde(skip)]
    track_new_runs: bool,
    #[serde(skip)]
    track_identities: bool,
    #[serde(skip)]
    recovery: Option<identity::Recovery>,
    base_cut: u64,
    latest_cut: u64,
    levels: Vec<Level>,
}
impl Segments {
    pub(crate) fn new(base_cut: u64) -> Self {
        Self {
            track_new_runs: false,
            track_identities: false,
            recovery: None,
            base_cut,
            latest_cut: base_cut,
            levels: Vec::new(),
        }
    }
    pub(crate) fn base_cut(&self) -> u64 {
        self.base_cut
    }
    pub(crate) fn latest_cut(&self) -> u64 {
        self.latest_cut
    }
    fn visible(&self) -> impl Iterator<Item = &Run> {
        self.levels.iter().flat_map(|l| {
            l.ready.iter().chain(
                l.merging
                    .iter()
                    .flat_map(|m| [&m.left, &m.right, &m.output]),
            )
        })
    }
    pub(crate) fn normal_roots(&self) -> impl Iterator<Item = &Root> {
        self.visible().flat_map(|run| run.normal.roots.iter())
    }
    /// Read a bounded ordered part of a single current/event posting list.
    /// A single descent per intersecting tree replaces one per tested owner.
    /// The ordinary scalar reader remains authoritative for an unsupported
    /// fence, overlapping wide lane, or a slice unable to make progress.
    pub(crate) fn read_window<I: PageIo + ?Sized>(
        &self, io: &mut I, base: Option<&Root>, first: Vec<u8>, before: Vec<u8>,
        budget: usize, limit: usize,
    ) -> Result<Option<ReadWindow>> {
        // The complete encoded gram or owner ends in zero. Removing that
        // byte yields the exact exclusive predecessor for visit_after.
        let Some(after) = first.strip_suffix(&[0]) else { return Ok(None) };
        let Some(start) = coordinate(&first, 0) else { return Ok(None) };
        if first >= before || before.len() > pages::MAX_KEY_BYTES
            || 2 * first.len() + before.len() >= budget
        {
            return Ok(None);
        }
        let mut window = WindowMerge {
            rows: Default::default(), bytes: 0, budget: budget - first.len(),
            limit, before, complete: true,
        };
        if let Some(root) = base.filter(|r| r.first < window.before) {
            pages::visit_after(io, Some(root), Some(after), &mut |key, value| {
                window.add(key.to_vec(), self.base_cut, Some(value.to_vec()))
            })?;
        }
        // Includes each live input suffix and the already-merged output.
        // A partially consumed leaf can still hold bytes before its frontier.
        for run in self.visible().filter(|run| run.min_cut <= self.latest_cut) {
            if run.wide.start != run.wide.end {
                let fence = Point { key: first.clone(), cut: 0 };
                if run.wide.seek(io, Some(&fence), false, false)?
                    .is_some_and(|row| row.point.key < window.before)
                {
                    return Ok(None);
                }
            }
            let after = run.normal.after.as_deref().unwrap_or_default().max(&start[..start.len() - 1]);
            let roots = &run.normal.roots;
            let begin = roots.partition_point(|root| root.last.as_slice() <= after);
            for root in &roots[begin..] {
                if coordinate(&window.before, 0).is_some_and(|end| root.first >= end) {
                    break;
                }
                let exhausted = pages::visit_after(io, Some(root), Some(after), &mut |raw, value| {
                    let point = normal_point(raw)?;
                    if point.key >= window.before { return Ok(false); }
                    if point.cut < run.min_cut || point.cut > run.max_cut {
                        return Err(error("posting outside run cut range"));
                    }
                    window.add(point.key, point.cut, normal_value(value)?)
                })?;
                if !exhausted { break; }
            }
        }
        if first >= window.before || first.len() + window.before.len() + window.bytes > budget {
            return Ok(None);
        }
        let rows = window.rows.into_iter().filter_map(|(key, (_, value))| {
            value.map(|body| (key, body))
        }).collect();
        Ok(Some(ReadWindow { first, before: window.before, complete: window.complete, rows }))
    }
    fn horizon(&self, cut: u64) -> Result<()> {
        if cut < self.base_cut || cut > self.latest_cut {
            Err(error("selection outside segment horizon"))
        } else {
            Ok(())
        }
    }
    pub(crate) fn check(&self) -> Result<()> {
        if self.latest_cut < self.base_cut || self.levels.len() > 64 {
            return Err(error("invalid horizon/level count"));
        }
        for l in &self.levels {
            if l.ready.len() > 4 || l.ready.iter().any(Run::empty) {
                return Err(error("invalid ready-run count/extent"));
            }
        }
        for r in self.visible() {
            r.check()?;
            if !r.empty() && (r.min_cut <= self.base_cut || r.max_cut > self.latest_cut) {
                return Err(error("invalid visible cut range"));
            }
        }
        Ok(())
    }
    pub(crate) fn physical_roots(&self) -> Result<Vec<PhysicalRoot<'_>>> {
        self.check()?;
        let mut roots = Vec::new();
        for run in self.visible() {
            for (column, forest) in run.columns() {
                for root in &forest.roots {
                    roots.push(PhysicalRoot {
                        root,
                        column,
                        after: forest.after.as_deref(),
                        run,
                        base_cut: self.base_cut,
                        latest_cut: self.latest_cut,
                    });
                }
            }
        }
        Ok(roots)
    }
    pub(crate) fn audit_roots(&self) -> Result<Vec<&Root>> {
        Ok(self.physical_roots()?.into_iter().map(|r| r.root).collect())
    }
    /// The ordinal is the native manifest's order in physical_roots. The
    /// caller has already authenticated this leaf under that particular root.
    /// Only small run/forest descriptors are visited to locate the column.
    pub(crate) fn graph_member<I: PageIo + ?Sized>(
        &self,
        io: &mut I,
        mut root_ordinal: usize,
        physical_key: &[u8],
        physical_value: &[u8],
    ) -> Result<Option<HistoricalPosting>> {
        for run in self.visible() {
            for (column, forest) in run.columns() {
                if let Some(root) = forest.roots.get(root_ordinal) {
                    return PhysicalRoot {
                        root,
                        column,
                        after: forest.after.as_deref(),
                        run,
                        base_cut: self.base_cut,
                        latest_cut: self.latest_cut,
                    }
                    .member(io, physical_key, physical_value);
                }
                root_ordinal -= forest.roots.len();
            }
        }
        Err(error("physical root ordinal outside posting manifest"))
    }
    pub(crate) fn selection<I: PageIo + ?Sized>(
        &self,
        io: &mut I,
        key: &[u8],
        cut: u64,
    ) -> Result<Option<Selected>> {
        self.scalar_selection(io, key, cut, &mut ProbeWork::default())
    }

    fn scalar_selection<I: PageIo + ?Sized>(
        &self,
        io: &mut I,
        key: &[u8],
        cut: u64,
        work: &mut ProbeWork,
    ) -> Result<Option<Selected>> {
        self.horizon(cut)?;
        check_key(key)?;
        work.scalar_keys += 1;
        if cut == self.base_cut {
            return Ok(None);
        }
        let signature = stamp(key);
        let mut result = None;
        for run in self.visible() {
            if run.min_cut <= cut && work.may_contain(run, &signature)? {
                Self::consider(io, run, key, cut, &mut result)?;
            }
        }
        Ok(result.map(|row| row.value))
    }

    fn consider<I: PageIo + ?Sized>(
        io: &mut I,
        run: &Run,
        key: &[u8],
        cut: u64,
        result: &mut Option<Row>,
    ) -> Result<()> {
        if result
            .as_ref()
            .is_some_and(|existing| existing.point.cut > run.max_cut)
        {
            return Ok(());
        }
        let fence = Point {
            key: key.to_vec(),
            cut,
        };
        if let Some(row) = run.seek(io, Some(&fence), true, false)? {
            if row.point.key != key {
                return Ok(());
            }
            if result
                .as_ref()
                .is_some_and(|existing| existing.point == row.point)
            {
                return Err(error("duplicate selected posting cut"));
            }
            if result
                .as_ref()
                .is_none_or(|existing| existing.point.cut < row.point.cut)
            {
                *result = Some(row);
            }
        }
        Ok(())
    }

    /// Enumerate the exact changes of one key, including deletions, at
    /// the incoming horizon. The list is a logical property of the cut.
    /// It contains no run references and stays valid across compaction.
    /// A wide lane or an incomplete enumeration supplies no exclusion.
    pub(crate) fn history_cuts<I: PageIo + ?Sized>(
        &self,
        io: &mut I,
        key: &[u8],
        capacity: usize,
        mut validate: impl FnMut(Option<&[u8]>) -> Result<()>,
    ) -> Result<Option<Vec<u64>>> {
        check_key(key)?;
        let Some(upper) = coordinate(key, self.latest_cut) else {
            return Ok(None);
        };
        if self.visible().any(|r| r.wide.start != r.wide.end) {
            return Ok(None);
        }
        let prefix = &upper[..upper.len() - 8];
        let signature = stamp(key);
        let mut cuts = Vec::new();
        for run in self.visible() {
            if run.empty() || !run.may_contain(&signature)? {
                continue;
            }
            // The prefix ends just before the cut, strictly below all
            // coordinates of this key. A merge frontier is exclusive too.
            let after = run.normal.after.as_deref().unwrap_or_default().max(prefix);
            if after >= upper.as_slice() {
                continue;
            }
            let roots = &run.normal.roots;
            let start = roots.partition_point(|r| r.last.as_slice() <= after);
            for root in &roots[start..] {
                if root.first > upper {
                    break;
                }
                let mut overflow = false;
                let exhausted =
                    pages::visit_after(io, Some(root), Some(after), &mut |raw, value| {
                        if raw > upper.as_slice() {
                            return Ok(false);
                        }
                        if raw.len() != upper.len() || !raw.starts_with(prefix) {
                            return Err(error("history coordinate framing"));
                        }
                        let (_, at) = normal_parts(raw)?;
                        if at <= self.base_cut || at < run.min_cut || at > run.max_cut {
                            return Err(error("history coordinate outside run cut range"));
                        }
                        validate(normal_value_ref(value)?)?;
                        if cuts.len() == capacity {
                            overflow = true;
                            return Ok(false);
                        }
                        cuts.push(at);
                        Ok(true)
                    })?;
                if overflow {
                    return Ok(None);
                }
                if !exhausted {
                    break;
                }
            }
        }
        cuts.sort_unstable();
        if cuts.windows(2).any(|p| p[0] == p[1]) {
            return Err(error("duplicate historical coordinate"));
        }
        Ok(Some(cuts))
    }

    /// Resolve a sorted writer batch against this exact physical view. Every
    /// key is validated before the first callback. No result or page pointer
    /// survives the next block's possible compaction.
    pub(crate) fn selections<I: PageIo + ?Sized, F>(
        &self,
        io: &mut I,
        keys: &[&[u8]],
        cut: u64,
        visit: F,
    ) -> Result<()>
    where
        F: FnMut(&[u8], Option<Selected>) -> Result<()>,
    {
        self.selections_with_gaps(io, keys, cut, &mut ProbeWork::default(), false,
            |_, _, _, _| pages::WindowGap::None, visit)
    }

    // The optional proof operates on the exact physical subtree, at the
    // original batch indices. Wide lanes and scalar paths never use it.
    pub(crate) fn selections_with_gaps<I: PageIo + ?Sized, F, Exclude>(
        &self,
        io: &mut I,
        keys: &[&[u8]],
        cut: u64,
        work: &mut ProbeWork,
        shadow: bool,
        exclude: Exclude,
        visit: F,
    ) -> Result<()>
    where
        Exclude: FnMut(bool, &Root, usize, &[pages::SeekWindow<'_>]) -> pages::WindowGap,
        F: FnMut(&[u8], Option<Selected>) -> Result<()>,
    {
        self.select_windows(io, keys, cut, work, shadow, |_, _, _| true, exclude, visit)
    }

    /// The caller supplies complete, sorted sets of possible change cuts.
    /// Missing proof means normal lookup. Keep equality at both run ends:
    /// one change cut can span several blocks, runs and merge frontiers.
    pub(crate) fn selections_at_cuts<I: PageIo + ?Sized>(
        &self,
        io: &mut I,
        keys: &[&[u8]],
        cut: u64,
        work: &mut ProbeWork,
        shadow: bool,
        cuts: &[Option<&[u64]>],
        visit: impl FnMut(&[u8], Option<Selected>) -> Result<()>,
    ) -> Result<()> {
        if cuts.len() != keys.len() {
            return Err(error("change-cut window count differs"));
        }
        self.select_windows(
            io, keys, cut, work, shadow,
            |i, min, max| {
                cuts[i].is_none_or(|available| {
                    let first = available.partition_point(|at| *at < min);
                    available.get(first).is_some_and(|at| *at <= max)
                })
            },
            |_, _, _, _| pages::WindowGap::None,
            visit,
        )
    }

    fn select_windows<I: PageIo + ?Sized, F, Exclude>(
        &self,
        io: &mut I,
        keys: &[&[u8]],
        cut: u64,
        work: &mut ProbeWork,
        shadow: bool,
        possible: impl Fn(usize, u64, u64) -> bool,
        mut exclude: Exclude,
        mut visit: F,
    ) -> Result<()>
    where
        Exclude: FnMut(bool, &Root, usize, &[pages::SeekWindow<'_>]) -> pages::WindowGap,
        F: FnMut(&[u8], Option<Selected>) -> Result<()>,
    {
        self.horizon(cut)?;
        for (i, key) in keys.iter().enumerate() {
            check_key(key)?;
            if i > 0 && keys[i - 1] >= *key {
                return Err(error("batched selections must be strictly ordered"));
            }
        }
        // A wide value can share its logical key with a normal value at a
        // different cut. Preserve the complete two-lane selection in that
        // case, and for keys whose normal framing would truncate a bound.
        let wide = self.visible().any(|run| run.wide.start != run.wide.end);
        for (index, batch) in keys.chunks(LOOKUP_BATCH_KEYS).enumerate() {
            if cut == self.base_cut {
                for key in batch {
                    visit(key, None)?;
                }
            } else if batch.len() == 1 || wide {
                if wide {
                    work.wide_fallback_keys += batch.len() as u64;
                }
                for key in batch {
                    visit(key, self.scalar_selection(io, key, cut, work)?)?;
                }
            } else {
                let offset = index * LOOKUP_BATCH_KEYS;
                self.normal_selections(
                    io,
                    batch,
                    cut,
                    work,
                    shadow,
                    |i, min, max| possible(offset + i, min, max),
                    &mut |covered, root, windows| exclude(covered, root, offset, windows),
                    &mut visit,
                )?;
            }
        }
        Ok(())
    }

    fn normal_selections<I: PageIo + ?Sized, F, Exclude>(
        &self,
        io: &mut I,
        keys: &[&[u8]],
        cut: u64,
        work: &mut ProbeWork,
        shadow: bool,
        possible: impl Fn(usize, u64, u64) -> bool,
        exclude: &mut Exclude,
        visit: &mut F,
    ) -> Result<()>
    where
        Exclude: FnMut(bool, &Root, &[pages::SeekWindow<'_>]) -> pages::WindowGap,
        F: FnMut(&[u8], Option<Selected>) -> Result<()>,
    {
        // Ordinary booleans and temporal digests fit in 32 bytes. Never
        // accumulate a batch of maximum-sized payloads in memory. Revisit
        // an exceptional winner through the scalar path at delivery.
        enum Payload {
            Buffered(Selected),
            Revisit,
        }
        struct Winner {
            cut: u64,
            payload: Payload,
        }
        let mut queries = Vec::with_capacity(keys.len());
        let mut last_suffix = None;
        let mut signature = [0; 3];
        for &key in keys {
            let Some(upper) = coordinate(key, cut) else {
                for key in keys {
                    visit(key, self.scalar_selection(io, key, cut, work)?)?;
                }
                return Ok(());
            };
            let suffix = &key[key.len().saturating_sub(32)..];
            if last_suffix != Some(suffix) {
                signature = full_stamp(key);
                last_suffix = Some(suffix);
            }
            queries.push((upper, persisted_stamp(signature), signature));
        }
        let mut winners: Vec<Option<Winner>> = (0..keys.len()).map(|_| None).collect();
        let mut windows = Vec::with_capacity(keys.len());
        // Qualification still visits the would-be gaps, even if another
        // run would win. A tombstone here disproves absence just as a value does.
        let marks = vec![std::cell::Cell::new(false); if shadow { keys.len() } else { 0 }];
        for run in self.visible() {
            if run.min_cut > cut {
                continue;
            }
            windows.clear();
            let floor = run.normal.after.as_deref();
            for (i, (upper, signature, full)) in queries.iter().enumerate() {
                if !work.may_contain(run, signature)?
                    || winners[i].as_ref().is_some_and(|w| w.cut > run.max_cut)
                    || floor.is_some_and(|f| upper.as_slice() <= f)
                    || !work.may_match_suffix(run, *full)
                {
                    continue;
                }
                let excluded = !possible(i, run.min_cut, run.max_cut);
                if excluded {
                    work.excluded_cut_windows += 1;
                    if !shadow {
                        continue;
                    }
                }
                if shadow {
                    marks[i].set(excluded);
                }
                // The escaped logical key plus terminator is prefix-free.
                // All cuts for this key, and no other valid coordinate, lie
                // between that prefix and the requested big-endian cut.
                windows.push(pages::SeekWindow {
                    ordinal: i,
                    lower: &upper[..upper.len() - 8],
                    upper,
                });
            }
            work.normal_windows += windows.len() as u64;
            pages::visit_predecessors(
                io,
                &run.normal.roots,
                &windows,
                &mut |root, selected| {
                    let decision = exclude(run.covered, root, selected);
                    if !shadow {
                        return decision;
                    }
                    match decision {
                        pages::WindowGap::None => (),
                        pages::WindowGap::All => {
                            for w in selected { marks[w.ordinal].set(true); }
                        }
                        pages::WindowGap::Mixed(mask) => {
                            for (w, gap) in selected.iter().zip(mask) {
                                if gap { marks[w.ordinal].set(true); }
                            }
                        }
                    }
                    pages::WindowGap::None
                },
                &mut |i, raw, value| {
                    if floor.is_some_and(|f| raw <= f) {
                        return Ok(());
                    }
                    if shadow && marks[i].get() {
                        if !possible(i, run.min_cut, run.max_cut) {
                            return Err(error("shadow cut gap returned a posting"));
                        }
                        return Err(error("shadow identity gap returned a posting"));
                    }
                    let upper = &queries[i].0;
                    if raw.len() != upper.len() || !raw.starts_with(&upper[..upper.len() - 8]) {
                        return Err(error("normal coordinate framing"));
                    }
                    let at = u64::from_be_bytes(raw[raw.len() - 8..].try_into().unwrap());
                    let selected = normal_value_ref(value)?;
                    if let Some(winner) = &winners[i] {
                        match winner.cut.cmp(&at) {
                            Ordering::Equal => return Err(error("duplicate selected posting cut")),
                            Ordering::Greater => return Ok(()),
                            Ordering::Less => (),
                        }
                    }
                    let payload = match selected {
                        Some(bytes) if bytes.len() > 32 => Payload::Revisit,
                        _ => Payload::Buffered(selected.map(<[u8]>::to_vec)),
                    };
                    winners[i] = Some(Winner { cut: at, payload });
                    Ok(())
                },
            )?;
        }
        for (&key, winner) in keys.iter().zip(winners) {
            let selected = match winner.map(|w| w.payload) {
                None => None,
                Some(Payload::Buffered(value)) => Some(value),
                Some(Payload::Revisit) => self.scalar_selection(io, key, cut, work)?,
            };
            visit(key, selected)?;
        }
        Ok(())
    }
    pub(crate) fn seek_overlay<I: PageIo + ?Sized>(
        &self,
        io: &mut I,
        bound: Option<&[u8]>,
        reverse: bool,
        strict: bool,
        cut: u64,
    ) -> Result<Option<Posting>> {
        self.horizon(cut)?;
        if cut == self.base_cut {
            return Ok(None);
        }
        if let Some(k) = bound {
            check_key(k)?
        }
        let mut fence = bound.map(|key| Point {
            key: key.to_vec(),
            cut: if reverse == strict { 0 } else { u64::MAX },
        });
        let mut exclusive = strict;
        loop {
            let mut best: Option<Vec<u8>> = None;
            for r in self.visible().filter(|r| r.min_cut <= cut) {
                let Some(row) = r.seek(io, fence.as_ref(), reverse, exclusive)? else {
                    continue;
                };
                if best.as_ref().is_none_or(|k| {
                    if reverse {
                        row.point.key > *k
                    } else {
                        row.point.key < *k
                    }
                }) {
                    best = Some(row.point.key)
                }
            }
            let Some(key) = best else { return Ok(None) };
            if let Some(v) = self.selection(io, &key, cut)? {
                return Ok(Some((key, v)));
            }
            fence = Some(Point {
                key,
                cut: if reverse { 0 } else { u64::MAX },
            });
            exclusive = true;
        }
    }
    pub(crate) fn merged_seek<I: PageIo + ?Sized, F>(
        &self,
        io: &mut I,
        bound: Option<&[u8]>,
        reverse: bool,
        strict: bool,
        cut: u64,
        mut base: F,
    ) -> Result<Option<Entry>>
    where
        F: FnMut(&mut I, Option<&[u8]>, bool, bool) -> Result<Option<Entry>>,
    {
        let mut cursor = bound.map(<[u8]>::to_vec);
        let mut exclusive = strict;
        loop {
            let old = base(io, cursor.as_deref(), reverse, exclusive)?;
            let changed = self.seek_overlay(io, cursor.as_deref(), reverse, exclusive, cut)?;
            match changed {
                None => return Ok(old),
                Some((k, v)) => {
                    if old
                        .as_ref()
                        .is_some_and(|(b, _)| if reverse { b > &k } else { b < &k })
                    {
                        return Ok(old);
                    }
                    if let Some(v) = v {
                        return Ok(Some((k, v)));
                    }
                    cursor = Some(k);
                    exclusive = true;
                }
            }
        }
    }
    fn add_block<I: PageIo + ?Sized>(&mut self, io: &mut I, rows: Vec<Row>) -> Result<()> {
        let mut r = Run::fresh(self.track_new_runs);
        // New rows are accounted for in the successor delta. They cannot
        // change lookups against the incoming cut in this transaction.
        r.covered = self.track_identities;
        r.append(io, rows)?;
        if self.levels.is_empty() {
            self.levels.push(Level::default())
        }
        self.levels[0].ready.push(r);
        let mut i = 0;
        while i < self.levels.len() {
            let l = &mut self.levels[i];
            if l.merging.is_none() && l.ready.len() >= 2 {
                let left = l.ready.remove(0);
                let right = l.ready.remove(0);
                let mut output = Run::fresh(self.track_new_runs);
                output.covered = self.track_identities;
                l.merging = Some(Merge {
                    left,
                    right,
                    output,
                });
            }
            if let Some(m) = &mut l.merging {
                if m.step_tracking(io, self.recovery.as_mut())? {
                    let completed = l.merging.take().unwrap().output;
                    if i + 1 == self.levels.len() {
                        if self.levels.len() >= 64 {
                            return Err(error("segment level overflow"));
                        }
                        self.levels.push(Level::default())
                    }
                    self.levels[i + 1].ready.push(completed);
                }
            }
            if self.levels[i].ready.len() > 4 {
                return Err(error("bounded merge fell behind"));
            }
            i += 1;
        }
        Ok(())
    }
    /// Use verified extra negatives only for ordinary preimage lookups. A
    /// missing old summary never starts as an empty filter. Only a freshly
    /// created run can learn from scratch, including a new merge output.
    pub(crate) fn apply_ordinary<I: PageIo + ?Sized, F>(
        &mut self,
        io: &mut I,
        name: &str,
        cut: u64,
        hints: bool,
        next: F,
    ) -> Result<u64>
    where
        F: FnMut(&mut I, &Segments) -> Result<Option<Posting>>,
    {
        let Some(bank) = run_hints::bank(name).filter(|_| hints) else {
            return self.apply_sorted(io, cut, next).map(|_| 0);
        };
        let restored = self.load_hints(bank, name);
        let result = self.apply_sorted(io, cut, next);
        self.finish_hints(bank, name, result.is_ok());
        result.map(|_| restored)
    }

    /// On any error discard the outer Store Stage/transaction and this mutable
    /// state. The original scientific root and bytes still belong to its view.
    /// The callback receives the current physical layout to validate old values
    /// at cut-1, including after a preceding block has compacted in this cut.
    pub(crate) fn apply_sorted<I: PageIo + ?Sized, F>(
        &mut self,
        io: &mut I,
        cut: u64,
        mut next: F,
    ) -> Result<()>
    where
        F: FnMut(&mut I, &Segments) -> Result<Option<Posting>>,
    {
        if self.latest_cut.checked_add(1) != Some(cut) {
            return Err(error("cut must directly succeed prior posting horizon"));
        }
        self.latest_cut = cut;
        let mut block = Vec::new();
        let mut bytes = 0;
        let mut last: Option<Vec<u8>> = None;
        while let Some((key, value)) = next(io, self)? {
            if last.as_ref().is_some_and(|old| old >= &key) {
                return Err(error("input keys repeat or are not sorted"));
            }
            last = Some(key.clone());
            let row = Row {
                point: Point { key, cut },
                value,
            };
            valid_row(&row)?;
            let cost = row.weight();
            if !block.is_empty() && (block.len() == BLOCK_ROWS || bytes + cost > BLOCK_BYTES) {
                self.add_block(io, std::mem::take(&mut block))?;
                bytes = 0
            }
            block.push(row);
            bytes += cost;
        }
        if !block.is_empty() {
            self.add_block(io, block)?
        }
        Ok(())
    }
}

pub(crate) type HistoricalPosting = (Vec<u8>, u64, Option<Vec<u8>>);

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum PhysicalColumn {
    Normal,
    WideCoordinates,
    WideValues,
}

/// An ordinary c4b9 page root plus the semantic meaning of its leaf rows.
/// A consumed prefix of the first surviving leaf is still physically present;
/// its replacement in the progressive merge output owns that mutation.
#[derive(Clone, Copy)]
pub(crate) struct PhysicalRoot<'a> {
    pub(crate) root: &'a Root,
    pub(crate) column: PhysicalColumn,
    pub(crate) after: Option<&'a [u8]>,
    run: &'a Run,
    base_cut: u64,
    latest_cut: u64,
}
impl PhysicalRoot<'_> {
    fn check_point(&self, p: &Point) -> Result<()> {
        check_key(&p.key)?;
        if p.cut <= self.base_cut
            || p.cut > self.latest_cut
            || p.cut < self.run.min_cut
            || p.cut > self.run.max_cut
            || !self.run.may_contain(&stamp(&p.key))?
        {
            return Err(error("physical row outside run cut/filter"));
        }
        Ok(())
    }
    /// physical_key/value are the graph walker's authenticated bytes from this
    /// root. Wide-coordinate/value joins perform a fresh authenticated lookup
    /// in the other column of this same run; normal postings are self-contained.
    pub(crate) fn member<I: PageIo + ?Sized>(
        &self,
        io: &mut I,
        key: &[u8],
        value: &[u8],
    ) -> Result<Option<HistoricalPosting>> {
        if key < self.root.first.as_slice() || key > self.root.last.as_slice() {
            return Err(error("physical row outside supplied root fences"));
        }
        if self.after.is_some_and(|a| key <= a) {
            return Ok(None);
        }
        match self.column {
            PhysicalColumn::Normal => {
                let p = normal_point(key)?;
                self.check_point(&p)?;
                let v = normal_value(value)?;
                Ok(Some((p.key, p.cut, v)))
            }
            PhysicalColumn::WideCoordinates | PhysicalColumn::WideValues => {
                let ordinal = u64::from_be_bytes(
                    key.try_into()
                        .map_err(|_| error("wide physical ordinal width"))?,
                );
                if ordinal < self.run.wide.start || ordinal >= self.run.wide.end {
                    return Err(error("wide physical ordinal outside retained extent"));
                }
                let (p, present, vlen, after) = match self.column {
                    PhysicalColumn::WideCoordinates => {
                        let (p, present) = Wide::decode_point(value)?;
                        let after = self.run.wide.values.get(io, key)?;
                        if present != after.is_some() {
                            return Err(error("wide physical coordinate disagrees with value"));
                        }
                        let size = after.as_ref().map(Vec::len);
                        (p, present, size, after)
                    }
                    PhysicalColumn::WideValues => {
                        let (p, present) = self.run.wide.point(io, ordinal)?;
                        if !present {
                            return Err(error("wide physical value has tombstone coordinate"));
                        }
                        (p, present, Some(value.len()), None)
                    }
                    _ => unreachable!(),
                };
                self.check_point(&p)?;
                if vlen.is_some_and(|n| n > pages::MAX_VALUE_BYTES) {
                    return Err(error("wide physical value exceeds envelope"));
                }
                if vlen.is_none_or(|n| n < pages::MAX_VALUE_BYTES) && encoded(&p).is_some() {
                    return Err(error("wide physical coordinate belongs to normal lane"));
                }
                if self.column == PhysicalColumn::WideValues {
                    return Ok(None);
                }
                debug_assert_eq!(present, after.is_some());
                Ok(Some((p.key, p.cut, after)))
            }
        }
    }
}

impl Run {
    fn audit<I: PageIo + ?Sized>(&self, io: &mut I, base: u64, latest: u64) -> Result<u64> {
        self.check()?;
        let validate = |p: &Point| -> Result<()> {
            check_key(&p.key)?;
            if p.cut <= base
                || p.cut > latest
                || p.cut < self.min_cut
                || p.cut > self.max_cut
                || !self.may_contain(&stamp(&p.key))?
            {
                return Err(error("row outside authenticated run cut/filter"));
            }
            Ok(())
        };
        let mut count = 0u64;
        for r in &self.normal.roots {
            pages::visit_after(
                io,
                Some(r),
                self.normal.after.as_deref(),
                &mut |key, value| {
                    let p = normal_point(key)?;
                    validate(&p)?;
                    normal_value(value)?;
                    count = count
                        .checked_add(1)
                        .ok_or_else(|| error("history count overflow"))?;
                    Ok(true)
                },
            )?;
        }
        let mut ordinal = self.wide.start;
        let mut previous = None;
        let mut present = 0u64;
        // Enumerate the physical rows rather than trusting a possibly forged
        // ordinal extent as an iteration bound. Both trees are ordinal sorted.
        for r in &self.wide.keys.roots {
            pages::visit_after(
                io,
                Some(r),
                self.wide.keys.after.as_deref(),
                &mut |k, raw| {
                    if k != ordinal.to_be_bytes() || raw.len() < 9 || raw[8] > 1 {
                        return Err(error("wide ordinal/value framing"));
                    }
                    let p = Point {
                        key: raw[9..].to_vec(),
                        cut: u64::from_be_bytes(raw[..8].try_into().unwrap()),
                    };
                    validate(&p)?;
                    if previous.as_ref().is_some_and(|old| old >= &p) {
                        return Err(error("unsorted wide history"));
                    }
                    previous = Some(p);
                    if raw[8] == 1 {
                        present += 1
                    }
                    ordinal = ordinal
                        .checked_add(1)
                        .ok_or_else(|| error("ordinal overflow"))?;
                    Ok(true)
                },
            )?;
        }
        if ordinal != self.wide.end {
            return Err(error("wide coordinate count differs from ordinal extent"));
        }
        let mut value_count = 0u64;
        for r in &self.wide.values.roots {
            let mut after = self.wide.values.after.clone();
            // Do not recursively borrow PageIo from a page traversal callback.
            // Fetch one lookahead row per seek; this path is explicit full audit.
            while let Some((k, v)) =
                pages::seek(io, Some(r), after.as_deref(), false, after.is_some())?
            {
                let id = u64::from_be_bytes(
                    k.as_slice()
                        .try_into()
                        .map_err(|_| error("wide value ordinal width"))?,
                );
                if id < self.wide.start || id >= self.wide.end {
                    return Err(error("unclaimed wide value ordinal"));
                }
                let (p, exists) = self.wide.point(io, id)?;
                if !exists
                    || simple_entry(&Row {
                        point: p,
                        value: Some(v),
                    })
                    .is_some()
                {
                    return Err(error(
                        "wide value lacks required owner or does not require overflow",
                    ));
                }
                after = Some(k);
                value_count += 1;
            }
        }
        if value_count != present {
            return Err(error("wide values omit an authenticated presence"));
        }
        count
            .checked_add(self.wide.end - self.wide.start)
            .ok_or_else(|| error("run history count overflow"))
    }
}

impl Segments {
    pub(crate) fn history_seek<I: PageIo + ?Sized>(
        &self,
        io: &mut I,
        bound: Option<(&[u8], u64)>,
        strict: bool,
    ) -> Result<Option<HistoricalPosting>> {
        let start = bound.map(|(k, cut)| Point {
            key: k.to_vec(),
            cut,
        });
        if let Some(p) = &start {
            check_key(&p.key)?
        }
        let mut best = None::<Row>;
        for r in self.visible() {
            if let Some(x) = r.seek(io, start.as_ref(), false, strict)? {
                if best.as_ref().is_some_and(|v| v.point == x.point) {
                    return Err(error("duplicate historical coordinate"));
                }
                if best.as_ref().is_none_or(|v| x.point < v.point) {
                    best = Some(x)
                }
            }
        }
        Ok(best.map(|r| (r.point.key, r.point.cut, r.value)))
    }
    pub(crate) fn history_page<I: PageIo + ?Sized>(
        &self,
        io: &mut I,
        bound: Option<(&[u8], u64)>,
        strict: bool,
        max_rows: usize,
        max_bytes: usize,
    ) -> Result<Vec<HistoricalPosting>> {
        if max_rows > pages::MAX_SCAN_ROWS || max_bytes > pages::MAX_SCAN_BYTES {
            return Err(error("historical request exceeds page envelope"));
        }
        if max_rows == 0 {
            return Ok(Vec::new());
        }
        let start = bound.map(|(k, cut)| Point {
            key: k.to_vec(),
            cut,
        });
        if let Some(p) = &start {
            check_key(&p.key)?
        }
        let runs: Vec<_> = self.visible().collect();
        // Each cursor retains at most one coordinate; no maximum-sized value
        // from an unselected run is kept in the heap/buffer.
        let mut heads = Vec::new();
        for r in &runs {
            heads.push(
                r.seek(io, start.as_ref(), false, strict)?
                    .map(|row| row.point),
            )
        }
        let mut result = Vec::new();
        let mut bytes = 0usize;
        while result.len() < max_rows {
            let Some((i, point)) = heads
                .iter()
                .enumerate()
                .filter_map(|(i, p)| Some((i, p.as_ref()?)))
                .min_by(|a, b| a.1.cmp(b.1))
            else {
                break;
            };
            if heads.iter().filter(|x| x.as_ref() == Some(point)).count() != 1 {
                return Err(error("duplicate historical coordinate"));
            }
            let row = runs[i]
                .seek(io, Some(point), false, false)?
                .filter(|r| r.point == *point)
                .ok_or_else(|| error("history cursor lost its row"))?;
            let size = 16 + row.point.key.len() + row.value.as_ref().map_or(0, Vec::len);
            if size > max_bytes.saturating_sub(bytes) {
                if result.is_empty() {
                    return Err(error("first history item exceeds requested bytes"));
                }
                break;
            }
            heads[i] = runs[i]
                .seek(io, Some(&row.point), false, true)?
                .map(|x| x.point);
            bytes += size;
            result.push((row.point.key, row.point.cut, row.value));
        }
        Ok(result)
    }
    // Physical graph coverage is also checked by the caller across all map
    // roots. This additionally checks membership, ordered history, overflow
    // reachability and the absence of duplicate retained coordinates.
    pub(crate) fn audit_role<I: PageIo + ?Sized>(&self, io: &mut I) -> Result<u64> {
        self.check()?;
        let mut stored = 0u64;
        for r in self.visible() {
            stored = stored
                .checked_add(r.audit(io, self.base_cut, self.latest_cut)?)
                .ok_or_else(|| error("role count overflow"))?
        }
        let mut seen = 0u64;
        let mut cursor: Option<(Vec<u8>, u64)> = None;
        loop {
            let items = self.history_page(
                io,
                cursor.as_ref().map(|(k, c)| (k.as_slice(), *c)),
                cursor.is_some(),
                512,
                2 * pages::MAX_PAGE_BYTES,
            )?;
            if items.is_empty() {
                break;
            }
            seen += items.len() as u64;
            let (k, c, _) = items.into_iter().last().unwrap();
            cursor = Some((k, c));
        }
        if seen != stored {
            return Err(error("history traversal lost or repeated a physical row"));
        }
        Ok(seen)
    }
}

#[cfg(test)]
#[path = "posting_segments_tests.rs"]
mod tests;
