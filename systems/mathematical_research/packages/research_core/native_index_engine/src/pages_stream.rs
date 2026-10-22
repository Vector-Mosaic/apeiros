//! Bounded whole-role edits. Scratch is private to this invocation and transaction.
//! Draft references are NOT authenticated Roots. Only final postorder sealing
//! publishes their hashes to PageIo; predecessor pages remain untouched until then.
//! A bounded page-sized frontier stays in memory; genuine long insertion and
//! expansion runs spill into bounded private records. The admitted PageIo format
//! selects final page encoding; private scratch does not establish format authority.
use super::*;

pub trait EditScratch<I: PageIo + ?Sized> {
    fn get(&mut self, io: &mut I, key: &[u8]) -> PageResult<Option<Vec<u8>>>;
    fn put(&mut self, io: &mut I, key: &[u8], value: &[u8]) -> PageResult<()>;
    fn clear(&mut self, io: &mut I) -> PageResult<()>;
    fn is_empty(&mut self, io: &mut I) -> PageResult<bool>;
}

/// A private save-derived desired value, not an asserted absent preimage.
/// Its old value is observed and validated inside the same authenticated leaf
/// visit that applies it; the caller must hold the unchanged role/transaction.
pub(crate) struct Assignment { pub key: Vec<u8>, pub new: Option<Vec<u8>> }
type ObservePreimage = fn(&[u8]) -> PageResult<Vec<u8>>;

const RECORD_MAX: usize = MAX_EDIT_SCRATCH_BYTES;
// Expanded item contributions, not an owner-size or row-count allowance.
// Normal leaves/branches stay here; only genuine expansion spills to disk.
const FRONTIER_BYTES: usize = 2 * MAX_PAGE_BYTES;
// Roles seal sequentially; this private budget ends with each edit. The
// observed whole save stages about 225 MiB across all roles, not per role.
// Retain a useful changed-role working set without an owner-sized allowance.
// Owned capacities plus Resident values and entry count are bounded separately;
// allocator/BTreeMap overhead and active traversal are not process-RSS bounds.
const RESIDENT_BYTES: usize = 256 * 1024 * 1024;
const RESIDENT_ENTRIES: usize = 32 * 1024;

#[derive(Clone, Debug, PartialEq, Eq)]
struct Summary { id: u64, count: u64, height: u8, first: Vec<u8>, last: Vec<u8> }
impl Summary {
    fn of(root: &Root) -> Self {
        Self { id: root.id, count: root.count, height: root.height, first: root.first.clone(), last: root.last.clone() }
    }
    fn validate(&self) -> PageResult<()> {
        check_key(&self.first)?; check_key(&self.last)?;
        if self.id == 0 || self.count == 0 || self.height > MAX_HEIGHT || self.first > self.last {
            return Err(fail("invalid draft summary"));
        }
        Ok(())
    }
    fn size(&self) -> usize { 57 + self.first.len() + self.last.len() }
}
#[derive(Clone, Debug, PartialEq, Eq)]
enum Backing { Old(Root), Draft(u64) }
#[derive(Clone, Copy)]
struct Identity { id: u64, published: bool }
#[derive(Clone, Debug, PartialEq, Eq)]
struct Ref {
    summary: Summary,
    backing: Backing,
    underfull: bool,
    published: bool,
}
impl Ref {
    fn old(root: Root) -> Self {
        Self { summary: Summary::of(&root), backing: Backing::Old(root), underfull: false, published: true }
    }
    fn identity(&self) -> Identity { Identity { id: self.summary.id, published: self.published } }
}
#[derive(Clone)]
enum Item { Row(Entry), Child(Ref) }
impl Item {
    fn size(&self) -> usize {
        match self { Self::Row(row) => row_size(row), Self::Child(child) => child.summary.size() }
    }
    fn packed_size(&self, format: PageFormat, previous_last: Option<&[u8]>) -> PageResult<usize> {
        match self {
            // Keep leaf edit granularity independent of compression ratio.
            Self::Row(row) => Ok(row_size(row)),
            Self::Child(child) => branch_entry_bytes(format, previous_last,
                &child.summary.first, &child.summary.last),
        }
    }
    fn last(&self) -> Option<&[u8]> {
        match self { Self::Row(_) => None, Self::Child(child) => Some(&child.summary.last) }
    }
}
#[derive(Clone)]
enum Body { Leaf(Vec<Entry>), Branch { height: u8, children: Vec<Ref> } }
#[derive(Clone)]
struct Node { id: u64, published: bool, body: Body }
#[derive(Clone)]
struct Cell { previous: Option<u64>, next: Option<u64>, settled: bool, item: Item }
#[derive(Clone)]
enum Record {
    Cell(Cell),
    Dense { end: u64, expanded_end: u64, reset: u64, item: Item },
    Node(Node),
    // Canonical leaf bytes are prepared, not published. Arc gives immutable
    // resident reuse; the final seal can take ownership without copying rows.
    PreparedLeaf { root: Root, raw: Arc<Vec<u8>>, expanded_len: usize, published: bool },
    Retired { id: u64, next: Option<u64> },
    Sealed(Root),
}
#[derive(Clone, Copy, Default)]
struct Seq { first: Option<u64>, last: Option<u64>, len: u64 }
#[derive(Clone, Copy)]
struct Dense { base: u64, len: u64, bytes: u64, expanded_bytes: u64 }
enum Run { Memory { items: Vec<Item>, bytes: usize }, Disk(Seq) }
impl Run {
    fn empty() -> Self { Self::Memory { items: Vec::new(), bytes: 0 } }
    fn len(&self) -> u64 { match self { Self::Memory { items, .. } => items.len() as u64, Self::Disk(seq) => seq.len } }
}

fn push_u64(out: &mut Vec<u8>, value: u64) { out.extend_from_slice(&value.to_le_bytes()); }
fn push_bytes(out: &mut Vec<u8>, value: &[u8]) -> PageResult<()> {
    let len = u32::try_from(value.len()).map_err(|_| fail("edit scratch byte length overflow"))?;
    out.extend_from_slice(&len.to_le_bytes()); out.extend_from_slice(value); Ok(())
}
fn push_root(out: &mut Vec<u8>, root: &Root) -> PageResult<()> {
    push_u64(out, root.id); out.extend_from_slice(&root.digest); push_u64(out, root.count);
    out.push(root.height); push_bytes(out, &root.first)?; push_bytes(out, &root.last)
}
fn push_ref(out: &mut Vec<u8>, reference: &Ref) -> PageResult<()> {
    // Old roots carry an authentic hash. Drafts carry no digest at all.
    match &reference.backing {
        Backing::Old(root) => { out.push(0); push_root(out, root)?; }
        Backing::Draft(key) => {
            out.push(1); push_u64(out, *key);
            let s = &reference.summary;
            push_u64(out, s.id); push_u64(out, s.count); out.push(s.height);
            push_bytes(out, &s.first)?; push_bytes(out, &s.last)?;
        }
    }
    out.push(u8::from(reference.underfull)); out.push(u8::from(reference.published)); Ok(())
}
fn push_item(out: &mut Vec<u8>, item: &Item) -> PageResult<()> {
    match item {
        Item::Row((key, value)) => { out.push(0); push_bytes(out, key)?; push_bytes(out, value)?; }
        Item::Child(child) => { out.push(1); push_ref(out, child)?; }
    } Ok(())
}
fn encode_record(record: &Record) -> PageResult<Vec<u8>> {
    let mut out = Vec::new();
    match record {
        Record::Cell(cell) => {
            out.push(1); push_u64(&mut out, cell.previous.unwrap_or(0));
            push_u64(&mut out, cell.next.unwrap_or(0)); out.push(u8::from(cell.settled));
            push_item(&mut out, &cell.item)?;
        }
        Record::Dense { end, expanded_end, reset, item } => {
            out.push(2); push_u64(&mut out, *end); push_u64(&mut out, *expanded_end);
            push_u64(&mut out, *reset); push_item(&mut out, item)?;
        }
        Record::Node(node) => {
            out.push(3); push_u64(&mut out, node.id); out.push(u8::from(node.published));
            match &node.body {
                Body::Leaf(rows) => {
                    out.push(0); out.extend_from_slice(&(u32::try_from(rows.len()).map_err(|_| fail("draft row count overflow"))?).to_le_bytes());
                    for (key, value) in rows { push_bytes(&mut out, key)?; push_bytes(&mut out, value)?; }
                }
                Body::Branch { height, children } => {
                    out.push(1); out.push(*height);
                    out.extend_from_slice(&(u32::try_from(children.len()).map_err(|_| fail("draft child count overflow"))?).to_le_bytes());
                    for child in children { push_ref(&mut out, child)?; }
                }
            }
        }
        Record::Retired { id, next } => { out.push(4); push_u64(&mut out, *id); push_u64(&mut out, next.unwrap_or(0)); }
        Record::Sealed(root) => { out.push(5); push_root(&mut out, root)?; }
        Record::PreparedLeaf { root, raw, expanded_len, published } => {
            out.push(7); push_root(&mut out, root)?;
            out.push(u8::from(*published)); push_u64(&mut out, *expanded_len as u64);
            push_bytes(&mut out, raw)?;
        }
    }
    if out.len() > RECORD_MAX { return Err(fail("edit scratch record exceeds bounded page wrapper")); }
    Ok(out)
}
struct Reader<'a> { raw: &'a [u8], at: usize }
impl<'a> Reader<'a> {
    fn take(&mut self, n: usize) -> PageResult<&'a [u8]> {
        let end = self.at.checked_add(n).ok_or_else(|| fail("scratch offset overflow"))?;
        let bytes = self.raw.get(self.at..end).ok_or_else(|| fail("truncated edit scratch record"))?;
        self.at = end; Ok(bytes)
    }
    fn byte(&mut self) -> PageResult<u8> { Ok(self.take(1)?[0]) }
    fn boolean(&mut self) -> PageResult<bool> {
        match self.byte()? { 0 => Ok(false), 1 => Ok(true), _ => Err(fail("invalid scratch boolean")) }
    }
    fn u32(&mut self) -> PageResult<u32> { Ok(u32::from_le_bytes(self.take(4)?.try_into().unwrap())) }
    fn u64(&mut self) -> PageResult<u64> { Ok(u64::from_le_bytes(self.take(8)?.try_into().unwrap())) }
    fn optional(&mut self) -> PageResult<Option<u64>> { Ok(match self.u64()? { 0 => None, value => Some(value) }) }
    fn bytes(&mut self) -> PageResult<Vec<u8>> { let n = self.u32()? as usize; Ok(self.take(n)?.to_vec()) }
    fn count(&mut self, minimum_bytes: usize) -> PageResult<usize> {
        let n = self.u32()? as usize;
        if n > self.raw.len().saturating_sub(self.at) / minimum_bytes { return Err(fail("invalid scratch element count")); }
        Ok(n)
    }
    fn root(&mut self) -> PageResult<Root> {
        let id = self.u64()?; let digest = self.take(32)?.try_into().unwrap();
        let count = self.u64()?; let height = self.byte()?;
        let first = self.bytes()?; let last = self.bytes()?;
        let root = Root { id, digest, count, height, first, last };
        validate_root(&root)?; Ok(root)
    }
    fn reference(&mut self) -> PageResult<Ref> {
        let (summary, backing) = match self.byte()? {
            0 => { let root = self.root()?; (Summary::of(&root), Backing::Old(root)) }
            1 => {
                let key = self.u64()?;
                if key == 0 { return Err(fail("zero draft scratch identity")); }
                let summary = Summary { id: self.u64()?, count: self.u64()?, height: self.byte()?, first: self.bytes()?, last: self.bytes()? };
                summary.validate()?; (summary, Backing::Draft(key))
            }
            _ => return Err(fail("unknown draft-reference backing")),
        };
        let underfull = self.boolean()?; let published = self.boolean()?;
        if matches!(backing, Backing::Old(_)) && (underfull || !published) {
            return Err(fail("untouched root carries draft lifecycle state"));
        }
        Ok(Ref { summary, backing, underfull, published })
    }
    fn item(&mut self) -> PageResult<Item> {
        match self.byte()? {
            0 => { let key = self.bytes()?; let value = self.bytes()?; check_key(&key)?; check_value(&value)?; Ok(Item::Row((key, value))) }
            1 => Ok(Item::Child(self.reference()?)),
            _ => Err(fail("unknown edit scratch item")),
        }
    }
}
fn decode_record(raw: &[u8]) -> PageResult<Record> {
    if raw.len() > RECORD_MAX { return Err(fail("oversized edit scratch record")); }
    let mut r = Reader { raw, at: 0 };
    let result = match r.byte()? {
        1 => Record::Cell(Cell { previous: r.optional()?, next: r.optional()?, settled: r.boolean()?, item: r.item()? }),
        2 => Record::Dense { end: r.u64()?, expanded_end: r.u64()?, reset: r.u64()?, item: r.item()? },
        3 => {
            let id = r.u64()?; let published = r.boolean()?;
            let body = match r.byte()? {
                0 => { let n = r.count(8)?; let mut rows = Vec::with_capacity(n);
                    for _ in 0..n { rows.push((r.bytes()?, r.bytes()?)); } Body::Leaf(rows) }
                1 => { let height = r.byte()?; let n = r.count(36)?; let mut children = Vec::with_capacity(n);
                    for _ in 0..n { children.push(r.reference()?); } Body::Branch { height, children } }
                _ => return Err(fail("unknown edit draft kind")),
            };
            Record::Node(Node { id, published, body })
        }
        4 => Record::Retired { id: r.u64()?, next: r.optional()? },
        5 => Record::Sealed(r.root()?),
        7 => {
            let root = r.root()?;
            let published = r.boolean()?;
            let expanded_len = usize::try_from(r.u64()?).map_err(|_| fail("prepared leaf expanded length overflow"))?;
            let raw = r.bytes()?;
            // SQL scratch is not an authenticated page cache. A cold record
            // earns its immutable proof from the actual complete page bytes.
            let (page, actual) = decode(root.id, &raw)?;
            if actual != root || !matches!(page, Page::Leaf(_))
                || expanded_page_bytes(&page)? != expanded_len {
                return Err(fail("prepared leaf bytes or complete Root differ"));
            }
            Record::PreparedLeaf { root, raw: Arc::new(raw), expanded_len, published }
        }
        _ => return Err(fail("unknown edit scratch record")),
    };
    if r.at != raw.len() { return Err(fail("trailing edit scratch bytes")); } Ok(result)
}

fn summarize(format: PageFormat, node: &Node) -> PageResult<(Summary, bool)> {
    if node.id == 0 { return Err(fail("zero edit draft ID")); }
    let (height, count, first, last, bytes, entries, leaf) = match &node.body {
        Body::Leaf(rows) => {
            if rows.is_empty() { return Err(fail("empty leaf draft")); }
            let mut bytes = HEADER_BYTES;
            for (i, row) in rows.iter().enumerate() {
                check_key(&row.0)?; check_value(&row.1)?;
                if i != 0 && rows[i - 1].0 >= row.0 { return Err(fail("unordered leaf draft")); }
                bytes = bytes.checked_add(row_size(row)).ok_or_else(|| fail("draft size overflow"))?;
            }
            (0, rows.len() as u64, rows[0].0.clone(), rows.last().unwrap().0.clone(), bytes, rows.len(), true)
        }
        Body::Branch { height, children } => {
            if *height == 0 || *height > MAX_HEIGHT || children.is_empty() { return Err(fail("invalid branch draft")); }
            let mut count = 0u64; let mut bytes = HEADER_BYTES;
            let mut expanded = HEADER_BYTES; let mut ids = BTreeSet::new();
            for (i, child) in children.iter().enumerate() {
                child.summary.validate()?;
                if child.summary.height + 1 != *height || !ids.insert(child.summary.id) || child.summary.id == node.id {
                    return Err(fail("invalid draft child identity or height"));
                }
                if i != 0 && children[i - 1].summary.last >= child.summary.first { return Err(fail("overlapping draft children")); }
                count = count.checked_add(child.summary.count).ok_or_else(|| fail("draft count overflow"))?;
                expanded = expanded.checked_add(child.summary.size()).ok_or_else(|| fail("draft expanded size overflow"))?;
                let previous = i.checked_sub(1).map(|at| children[at].summary.last.as_slice());
                bytes = bytes.checked_add(branch_entry_bytes(format, previous,
                    &child.summary.first, &child.summary.last)?).ok_or_else(|| fail("draft size overflow"))?;
            }
            if expanded > MAX_PAGE_BYTES { return Err(fail("draft exceeds expanded page envelope")); }
            (*height, count, children[0].summary.first.clone(), children.last().unwrap().summary.last.clone(), bytes, children.len(), false)
        }
    };
    if !page_size_allowed(bytes, entries, leaf) { return Err(fail("draft exceeds ordinary page envelope")); }
    Ok((Summary { id: node.id, count, first, last, height },
        bytes < UNDERFULL_BYTES || (!leaf && entries == 1)))
}

struct Editor<'a, I: PageIo + ?Sized, S: EditScratch<I>, F> {
    io: &'a mut I, scratch: &'a mut S, next: F,
    pending: Option<Change>, previous_key: Option<Vec<u8>>,
    observe_preimage: Option<ObservePreimage>,
    serial: u64, retired: Option<u64>,
    resident: BTreeMap<u64, Resident>, resident_bytes: usize,
    resident_limit: usize, resident_entries: usize,
}
struct Resident {
    value: Record,
    dirty: bool,
}
impl Resident {
    fn charge(&self) -> usize { std::mem::size_of::<Self>() + self.value.owned_bytes() }
}
impl Record {
    fn encoded_bytes(&self) -> usize {
        fn root(root: &Root) -> usize { 57 + root.first.len() + root.last.len() }
        fn reference(r: &Ref) -> usize {
            3 + match &r.backing {
                Backing::Old(value) => root(value),
                Backing::Draft(_) => 33 + r.summary.first.len() + r.summary.last.len(),
            }
        }
        fn item(item: &Item) -> usize { 1 + match item {
            Item::Row(row) => row_size(row), Item::Child(r) => reference(r),
        } }
        match self {
            Self::Cell(c) => 18 + item(&c.item),
            Self::Dense { item: i, .. } => 25 + item(i),
            Self::Node(n) => match &n.body {
                Body::Leaf(rows) => 15 + rows.iter().map(row_size).sum::<usize>(),
                Body::Branch { children, .. } => 16 + children.iter().map(reference).sum::<usize>(),
            },
            Self::PreparedLeaf { root: r, raw, .. } => 14 + root(r) + raw.len(),
            Self::Retired { .. } => 17,
            Self::Sealed(r) => 1 + root(r),
        }
    }
    fn owned_bytes(&self) -> usize {
        fn root(r: &Root) -> usize { r.first.capacity() + r.last.capacity() }
        fn reference(r: &Ref) -> usize {
            r.summary.first.capacity() + r.summary.last.capacity()
                + match &r.backing { Backing::Old(r) => root(r), Backing::Draft(_) => 0 }
        }
        fn row(row: &Entry) -> usize { row.0.capacity() + row.1.capacity() }
        fn item(i: &Item) -> usize { match i { Item::Row(r) => row(r), Item::Child(r) => reference(r) } }
        match self {
            Self::Cell(c) => item(&c.item), Self::Dense { item: i, .. } => item(i),
            Self::Node(n) => match &n.body {
                Body::Leaf(rows) => rows.capacity() * std::mem::size_of::<Entry>() + rows.iter().map(row).sum::<usize>(),
                Body::Branch { children, .. } => children.capacity() * std::mem::size_of::<Ref>() + children.iter().map(reference).sum::<usize>(),
            },
            Self::PreparedLeaf { root: r, raw, .. } => root(r) + raw.capacity()
                + std::mem::size_of::<Vec<u8>>() + 2 * std::mem::size_of::<usize>(),
            Self::Sealed(r) => root(r), Self::Retired { .. } => 0,
        }
    }
}
impl<I, S, F> Editor<'_, I, S, F>
where I: PageIo + ?Sized, S: EditScratch<I>, F: FnMut(&mut I) -> PageResult<Option<Change>> {
    fn reserve(&mut self, n: u64) -> PageResult<u64> {
        let first = self.serial;
        self.serial = self.serial.checked_add(n).ok_or_else(|| fail("edit scratch identity overflow"))?;
        Ok(first)
    }
    fn put(&mut self, key: u64, value: Record) -> PageResult<()> {
        if value.encoded_bytes() > RECORD_MAX { return Err(fail("edit scratch record exceeds bounded page wrapper")); }
        self.remember(key, Resident { value, dirty: true })
    }
    fn remember(&mut self, key: u64, value: Resident) -> PageResult<()> {
        if let Some(prior) = self.resident.remove(&key) { self.resident_bytes -= prior.charge(); }
        let charge = value.charge();
        if charge > self.resident_limit || self.resident_entries == 0 {
            if value.dirty { self.scratch.put(self.io, &key.to_be_bytes(), &encode_record(&value.value)?)?; }
            return Ok(());
        }
        while self.resident.len() >= self.resident_entries
            || self.resident_bytes + charge > self.resident_limit {
            let (old_key, old) = self.resident.pop_first().ok_or_else(|| fail("resident accounting differs"))?;
            self.resident_bytes -= old.charge();
            if old.dirty { self.scratch.put(self.io, &old_key.to_be_bytes(), &encode_record(&old.value)?)?; }
        }
        self.resident_bytes += charge;
        self.resident.insert(key, value);
        Ok(())
    }
    fn get(&mut self, key: u64) -> PageResult<Record> {
        if let Some(value) = self.resident.get(&key) { return Ok(value.value.clone()); }
        let bytes = self.scratch.get(self.io, &key.to_be_bytes())?.ok_or_else(|| fail("edit scratch record missing"))?;
        let record = decode_record(&bytes)?;
        self.remember(key, Resident { value: record.clone(), dirty: false })?;
        Ok(record)
    }
    fn dense_metadata(&mut self, key: u64) -> PageResult<(u64, u64, u64)> {
        fn scalars(record: &Record) -> PageResult<(u64, u64, u64)> {
            match record {
                Record::Dense { end, expanded_end, reset, .. } => Ok((*end, *expanded_end, *reset)),
                _ => Err(fail("edit dense record kind differs")),
            }
        }
        // Split scoring needs only three integers, never owned child fences.
        // Borrow resident metadata; a cold miss uses the unchanged decode and
        // bounded-residency owner, without a new cache or altered lifetime.
        if let Some(value) = self.resident.get(&key) { return scalars(&value.value); }
        scalars(&self.get(key)?)
    }
    fn take(&mut self, key: u64) -> PageResult<Record> {
        if let Some(value) = self.resident.remove(&key) {
            self.resident_bytes -= value.charge();
            return Ok(value.value);
        }
        let bytes = self.scratch.get(self.io, &key.to_be_bytes())?.ok_or_else(|| fail("edit scratch record missing"))?;
        decode_record(&bytes)
    }
    fn cell(&mut self, key: u64) -> PageResult<Cell> {
        match self.get(key)? { Record::Cell(cell) => Ok(cell), _ => Err(fail("edit scratch cell kind differs")) }
    }
    fn append(&mut self, seq: &mut Seq, item: Item) -> PageResult<()> {
        let key = self.reserve(1)?;
        self.put(key, Record::Cell(Cell { previous: seq.last, next: None, settled: false, item }))?;
        if let Some(last) = seq.last { let mut cell = self.cell(last)?; cell.next = Some(key); self.put(last, Record::Cell(cell))?; }
        else { seq.first = Some(key); }
        seq.last = Some(key); seq.len = seq.len.checked_add(1).ok_or_else(|| fail("edit spool length overflow"))?; Ok(())
    }
    fn push(&mut self, target: &mut Run, item: Item) -> PageResult<()> {
        if let Run::Memory { items, bytes } = target {
            let next = bytes.checked_add(item.size()).ok_or_else(|| fail("frontier size overflow"))?;
            if next <= FRONTIER_BYTES { items.push(item); *bytes = next; return Ok(()); }
        }
        if matches!(target, Run::Memory { .. }) {
            let Run::Memory { items, .. } = std::mem::replace(target, Run::empty()) else { unreachable!() };
            let mut seq = Seq::default();
            for prior in items { self.append(&mut seq, prior)?; }
            *target = Run::Disk(seq);
        }
        let Run::Disk(seq) = target else { unreachable!() };
        self.append(seq, item)
    }
    fn extend(&mut self, target: &mut Run, source: Run) -> PageResult<()> {
        match source {
            Run::Memory { items, .. } => { for item in items { self.push(target, item)?; } }
            Run::Disk(seq) => {
                let mut at = seq.first;
                while let Some(key) = at { let cell = self.cell(key)?; at = cell.next; self.push(target, cell.item)?; }
            }
        }
        Ok(())
    }
    fn first(&mut self, run: &Run) -> PageResult<Option<Ref>> {
        match run {
            Run::Memory { items, .. } => match items.first() {
                None => Ok(None),
                Some(Item::Child(reference)) => Ok(Some(reference.clone())),
                _ => Err(fail("expected child-reference frontier")),
            },
            Run::Disk(seq) => match seq.first {
                None => Ok(None),
                Some(key) => Self::child(&self.cell(key)?).map(Some),
            },
        }
    }
    fn into_disk(&mut self, run: Run) -> PageResult<Seq> {
        match run {
            Run::Disk(seq) => Ok(seq),
            Run::Memory { items, .. } => {
                let mut seq = Seq::default();
                for item in items { self.append(&mut seq, item)?; }
                Ok(seq)
            }
        }
    }
    fn retire(&mut self, identity: Identity) -> PageResult<()> {
        if !identity.published { return Ok(()); }
        let id = identity.id;
        let key = self.reserve(1)?; self.put(key, Record::Retired { id, next: self.retired })?;
        self.retired = Some(key); Ok(())
    }
    fn pull(&mut self) -> PageResult<()> {
        self.pending = (self.next)(self.io)?;
        if let Some(change) = &self.pending {
            check_key(&change.key)?;
            if let Some(value) = &change.expected { check_value(value)?; }
            if let Some(value) = &change.new { check_value(value)?; }
            if self.previous_key.as_ref().is_some_and(|key| key >= &change.key) {
                return Err(fail("stream changes must have unique, strictly ordered keys"));
            }
            self.previous_key = Some(change.key.clone());
        } Ok(())
    }
    fn in_range(&self, upper: Option<&[u8]>) -> bool {
        self.pending.as_ref().is_some_and(|change| upper.is_none_or(|bound| change.key.as_slice() < bound))
    }
    fn node(&mut self, reference: &Ref) -> PageResult<Node> {
        match &reference.backing {
            Backing::Draft(key) => {
                let record = self.get(*key)?;
                let node = self.materialize(record)?;
                let (summary, underfull) = summarize(self.io.page_format(), &node)?;
                if summary != reference.summary || underfull != reference.underfull || node.published != reference.published {
                    return Err(fail("draft summary or lifecycle differs"));
                }
                Ok(node)
            }
            Backing::Old(root) => {
                if Summary::of(root) != reference.summary || reference.underfull || !reference.published {
                    return Err(fail("old reference metadata differs"));
                }
                let body = match load(self.io, root)? {
                    Page::Leaf(rows) => Body::Leaf(rows),
                    Page::Branch { height, children } => Body::Branch { height, children: children.into_iter().map(Ref::old).collect() },
                };
                Ok(Node { id: root.id, published: true, body })
            }
        }
    }
    fn materialize(&mut self, record: Record) -> PageResult<Node> {
        match record {
            Record::Node(node) => return Ok(node),
            Record::PreparedLeaf { root, raw, expanded_len, published } => {
                let (page, actual) = decode(root.id, &raw)?;
                if actual != root || expanded_page_bytes(&page)? != expanded_len {
                    return Err(fail("prepared leaf materialization Root or expanded length differs"));
                }
                let Page::Leaf(rows) = page else { return Err(fail("prepared leaf kind differs")); };
                Ok(Node { id: root.id, published, body: Body::Leaf(rows) })
            }
            _ => Err(fail("draft reference kind differs")),
        }
    }
    fn draft(&mut self, node: Node) -> PageResult<Ref> {
        let (summary, underfull) = summarize(self.io.page_format(), &node)?; let key = self.reserve(1)?;
        let published = node.published;
        let value = match node.body {
            Body::Leaf(rows) => {
                let page = Page::Leaf(rows);
                let expanded_len = expanded_page_bytes(&page)?;
                let (raw, root) = encode_for(self.io.page_format(), node.id, &page)?;
                let prepared = Record::PreparedLeaf { root, raw: Arc::new(raw), expanded_len, published };
                if prepared.encoded_bytes() <= MAX_PAGE_BYTES { prepared } else {
                    // Adding a private wrapper must not narrow the existing
                    // maximum singleton/value envelope.
                    let Page::Leaf(rows) = page else { unreachable!() };
                    Record::Node(Node { id: node.id, published, body: Body::Leaf(rows) })
                }
            }
            body @ Body::Branch { .. } => Record::Node(Node { id: node.id, published, body }),
        };
        self.put(key, value)?;
        Ok(Ref { summary, backing: Backing::Draft(key), underfull, published })
    }
    fn dense(&mut self, seq: Seq) -> PageResult<Dense> {
        let base = self.reserve(seq.len)?;
        let mut at = seq.first; let mut index = 0u64; let mut bytes = 0u64;
        let mut expanded_bytes = 0u64; let mut previous_last = None::<Vec<u8>>;
        let format = self.io.page_format();
        while let Some(key) = at {
            let cell = self.cell(key)?; at = cell.next;
            let weight = cell.item.packed_size(format, previous_last.as_deref())?;
            let reset = cell.item.packed_size(format, None)?.checked_sub(weight)
                .ok_or_else(|| fail("edit first-key reset underflow"))? as u64;
            bytes = bytes.checked_add(weight as u64).ok_or_else(|| fail("edit spool byte overflow"))?;
            expanded_bytes = expanded_bytes.checked_add(cell.item.size() as u64)
                .ok_or_else(|| fail("edit spool expanded byte overflow"))?;
            previous_last = cell.item.last().map(<[u8]>::to_vec);
            self.put(base + index, Record::Dense { end: bytes, expanded_end: expanded_bytes, reset, item: cell.item })?;
            index += 1;
        }
        if index != seq.len { return Err(fail("edit spool length differs")); }
        Ok(Dense { base, len: seq.len, bytes, expanded_bytes })
    }
    fn prefix(&mut self, dense: Dense, n: u64) -> PageResult<(u64, u64)> {
        if n == 0 { return Ok((0, 0)); }
        if n > dense.len { return Err(fail("edit prefix outside spool")); }
        if n == dense.len { return Ok((dense.bytes, dense.expanded_bytes)); }
        let (end, expanded_end, _) = self.dense_metadata(dense.base + n - 1)?;
        Ok((end, expanded_end))
    }
    fn group_sizes(&mut self, dense: Dense, lo: u64, hi: u64) -> PageResult<(u64, u64)> {
        if lo >= hi || hi > dense.len { return Err(fail("invalid edit group range")); }
        let before = self.prefix(dense, lo)?; let end = self.prefix(dense, hi)?;
        let (_, _, reset) = self.dense_metadata(dense.base + lo)?;
        let packed = end.0.checked_sub(before.0).and_then(|n| n.checked_add(reset))
            .and_then(|n| n.checked_add(HEADER_BYTES as u64)).ok_or_else(|| fail("edit packed prefix differs"))?;
        let expanded = end.1.checked_sub(before.1).and_then(|n| n.checked_add(HEADER_BYTES as u64))
            .ok_or_else(|| fail("edit expanded prefix differs"))?;
        Ok((packed, expanded))
    }
    fn group_allowed(sizes: (u64, u64), count: u64, leaf: bool) -> bool {
        sizes.0 <= MAX_PAGE_BYTES as u64 && sizes.1 <= MAX_PAGE_BYTES as u64
            && usize::try_from(count).is_ok_and(|n| page_size_allowed(sizes.0 as usize, n, leaf))
    }
    fn group(&mut self, dense: Dense, lo: u64, hi: u64, height: u8, ids: &[Identity], used: &mut usize, out: &mut Run) -> PageResult<()> {
        let sizes = self.group_sizes(dense, lo, hi)?;
        let n = usize::try_from(hi - lo).map_err(|_| fail("edit group count overflow"))?;
        if !Self::group_allowed(sizes, hi - lo, height == 0) {
            return Err(fail("edit group exceeds page envelope"));
        }
        let identity = if *used < ids.len() { ids[*used] } else { Identity { id: self.io.allocate()?, published: false } };
        *used += 1;
        let body = if height == 0 {
            let mut rows = Vec::with_capacity(n);
            for i in lo..hi { match self.get(dense.base + i)? {
                Record::Dense { item: Item::Row(row), .. } => rows.push(row),
                _ => return Err(fail("leaf spool contains another item")),
            }} Body::Leaf(rows)
        } else {
            let mut children = Vec::with_capacity(n);
            for i in lo..hi { match self.get(dense.base + i)? {
                Record::Dense { item: Item::Child(child), .. } => children.push(child),
                _ => return Err(fail("branch spool contains another item")),
            }} Body::Branch { height, children }
        };
        let reference = self.draft(Node { id: identity.id, published: identity.published, body })?; self.push(out, Item::Child(reference))
    }
    fn partition(&mut self, dense: Dense, lo: u64, hi: u64, height: u8, ids: &[Identity], used: &mut usize, out: &mut Run) -> PageResult<()> {
        if lo == hi { return Ok(()); }
        let before = self.prefix(dense, lo)?.0; let end = self.prefix(dense, hi)?.0;
        let total = end.checked_sub(before).ok_or_else(|| fail("edit prefix order differs"))?;
        let sizes = self.group_sizes(dense, lo, hi)?;
        let minimum = if height == 0 { 1 } else { 2 };
        if hi - lo < 2 * minimum || (sizes.0 <= PAGE_TARGET_BYTES as u64 && sizes.1 <= MAX_PAGE_BYTES as u64) {
            return self.group(dense, lo, hi, height, ids, used, out);
        }
        let cut = if height != 0 && self.io.page_format() == PageFormat::CompactV3 {
            // Every candidate right page restores its independent first fence.
            // An additive midpoint can mistake that one long fence for half
            // the entire run and repeatedly emit tiny two-child branches.
            // Score the actual two subgroup bodies; this scans only this local
            // repacking frontier, not unmodified children or a corpus.
            let mut best = None;
            for cut in lo + minimum..=hi - minimum {
                let left = self.group_sizes(dense, lo, cut)?.0;
                let right = self.group_sizes(dense, cut, hi)?.0;
                let difference = left.abs_diff(right);
                if best.is_none_or(|(_, prior)| difference < prior) { best = Some((cut, difference)); }
            }
            best.ok_or_else(|| fail("compact branch has no legal split position"))?.0
        } else {
            let target = before + total / 2;
            let mut low = lo + 1; let mut high = hi;
            while low < high {
                let mid = low + (high - low) / 2;
                if self.prefix(dense, mid)?.0 < target { low = mid + 1; } else { high = mid; }
            }
            let mut cut = low.clamp(lo + minimum, hi - minimum);
            if cut > lo + minimum {
                let current = self.prefix(dense, cut)?.0;
                let prior = self.prefix(dense, cut - 1)?.0;
                if (prior - before).abs_diff(end - prior) <= (current - before).abs_diff(end - current) { cut -= 1; }
            }
            cut
        };
        self.partition(dense, lo, cut, height, ids, used, out)?;
        self.partition(dense, cut, hi, height, ids, used, out)
    }
    fn pack_disk(&mut self, seq: Seq, height: u8, ids: &[Identity], pair: bool) -> PageResult<Run> {
        let mut out = Run::empty(); let mut used = 0;
        if seq.len != 0 {
            let dense = self.dense(seq)?;
            let mut split = None;
            let sizes = self.group_sizes(dense, 0, dense.len)?;
            let cannot_split = dense.len < if height == 0 { 2 } else { 4 };
            if pair && Self::group_allowed(sizes, dense.len, height == 0)
                && (sizes.0 <= MERGE_BYTES as u64 || cannot_split) {
                self.group(dense, 0, dense.len, height, ids, &mut used, &mut out)?;
            } else {
                if pair {
                    let mut best = None;
                    for cut in 1..dense.len {
                        if height != 0 && (cut < 2 || dense.len - cut < 2) { continue; }
                        let left = self.group_sizes(dense, 0, cut)?;
                        let right = self.group_sizes(dense, cut, dense.len)?;
                        if Self::group_allowed(left, cut, height == 0) && Self::group_allowed(right, dense.len - cut, height == 0) {
                            let difference = left.0.abs_diff(right.0);
                            if best.is_none_or(|(_, prior)| difference < prior) { best = Some((cut, difference)); }
                        }
                    }
                    split = best.map(|(cut, _)| cut);
                }
                if let Some(cut) = split {
                    self.group(dense, 0, cut, height, ids, &mut used, &mut out)?;
                    self.group(dense, cut, dense.len, height, ids, &mut used, &mut out)?;
                } else {
                    if pair && height == 0 { return Err(fail("no legal two-page leaf balance")); }
                    self.partition(dense, 0, dense.len, height, ids, &mut used, &mut out)?;
                }
            }
        }
        for id in ids.iter().skip(used) { self.retire(*id)?; }
        Ok(out)
    }
    fn pack(&mut self, run: Run, height: u8, ids: &[Identity], pair: bool) -> PageResult<Run> {
        let (items, bytes) = match run {
            Run::Memory { items, bytes } => (items, bytes),
            Run::Disk(seq) => return self.pack_disk(seq, height, ids, pair),
        };
        if bytes > FRONTIER_BYTES { return Err(fail("in-memory frontier exceeds bound")); }
        let expanded = items.iter().map(Item::size).collect::<Vec<_>>();
        let format = self.io.page_format();
        let mut weights = Vec::with_capacity(items.len());
        let mut resets = Vec::with_capacity(items.len());
        for (i, item) in items.iter().enumerate() {
            let previous = i.checked_sub(1).and_then(|at| items[at].last());
            let weight = item.packed_size(format, previous)?;
            let reset = item.packed_size(format, None)?.checked_sub(weight)
                .ok_or_else(|| fail("edit first-key reset underflow"))?;
            weights.push(weight); resets.push(reset);
        }
        let groups = if weights.is_empty() { Vec::new() }
            else if pair { pair_groups_sized(&weights, &expanded, &resets, height == 0)? }
            else { partition_sized(&weights, &expanded, &resets, height == 0)? };
        let used = groups.len();
        let mut items = items.into_iter();
        let mut out = Run::empty();
        for (i, (lo, hi)) in groups.into_iter().enumerate() {
            let identity = if i < ids.len() { ids[i] } else { Identity { id: self.io.allocate()?, published: false } };
            let body = if height == 0 {
                let mut rows = Vec::with_capacity(hi - lo);
                for _ in lo..hi { match items.next().ok_or_else(|| fail("frontier item missing"))? {
                    Item::Row(row) => rows.push(row),
                    _ => return Err(fail("leaf frontier contains another kind")),
                }} Body::Leaf(rows)
            } else {
                let mut children = Vec::with_capacity(hi - lo);
                for _ in lo..hi { match items.next().ok_or_else(|| fail("frontier item missing"))? {
                    Item::Child(child) => children.push(child),
                    _ => return Err(fail("branch frontier contains another kind")),
                }} Body::Branch { height, children }
            };
            let reference = self.draft(Node { id: identity.id, published: identity.published, body })?;
            self.push(&mut out, Item::Child(reference))?;
        }
        if items.next().is_some() { return Err(fail("frontier items remain after packing")); }
        for identity in ids.iter().skip(used) { self.retire(*identity)?; }
        Ok(out)
    }
    fn one(&mut self, reference: Ref) -> PageResult<Run> {
        let bytes = reference.summary.size();
        Ok(Run::Memory { items: vec![Item::Child(reference)], bytes })
    }
    fn child(cell: &Cell) -> PageResult<Ref> {
        match &cell.item { Item::Child(reference) => Ok(reference.clone()), _ => Err(fail("expected child-reference spool")) }
    }
    fn balance(&mut self, left: Ref, right: Ref) -> PageResult<Run> {
        if left.summary.height != right.summary.height || left.summary.last >= right.summary.first || left.summary.id == right.summary.id {
            return Err(fail("invalid streamed sibling pair"));
        }
        let a = self.node(&left)?; let b = self.node(&right)?;
        let mut seq = Run::empty();
        match (a.body, b.body) {
            (Body::Leaf(a), Body::Leaf(b)) => {
                for row in a.into_iter().chain(b) { self.push(&mut seq, Item::Row(row))?; }
            }
            (Body::Branch { height: ah, children: a }, Body::Branch { height: bh, children: b }) if ah == bh => {
                for child in a.into_iter().chain(b) { self.push(&mut seq, Item::Child(child))?; }
                self.normalize(&mut seq)?;
            }
            _ => return Err(fail("streamed sibling kinds differ")),
        }
        self.pack(seq, left.summary.height, &[left.identity(), right.identity()], true)
    }
    fn normalize_disk(&mut self, seq: &mut Seq) -> PageResult<()> {
        let mut at = seq.first;
        while let Some(key) = at {
            let cell = self.cell(key)?;
            let child = Self::child(&cell)?;
            if seq.len < 2 || cell.settled || !child.underfull { at = cell.next; continue; }
            let left_key = if cell.next.is_some() { key } else { cell.previous.ok_or_else(|| fail("missing previous sibling"))? };
            let left_cell = self.cell(left_key)?;
            let right_key = left_cell.next.ok_or_else(|| fail("missing next sibling"))?;
            let right_cell = self.cell(right_key)?;
            let replacement = self.balance(Self::child(&left_cell)?, Self::child(&right_cell)?)?;
            let replacement = self.into_disk(replacement)?;
            if replacement.len == 0 { return Err(fail("empty balanced sibling output")); }
            let first = replacement.first.unwrap(); let last = replacement.last.unwrap();
            let mut walk = replacement.first;
            while let Some(k) = walk {
                let mut c = self.cell(k)?; walk = c.next; c.settled = replacement.len >= 2;
                self.put(k, Record::Cell(c))?;
            }
            let mut first_cell = self.cell(first)?; first_cell.previous = left_cell.previous;
            self.put(first, Record::Cell(first_cell))?;
            let mut last_cell = self.cell(last)?; last_cell.next = right_cell.next;
            self.put(last, Record::Cell(last_cell))?;
            if let Some(previous) = left_cell.previous {
                let mut c = self.cell(previous)?; c.next = Some(first); self.put(previous, Record::Cell(c))?;
            } else { seq.first = Some(first); }
            if let Some(next) = right_cell.next {
                let mut c = self.cell(next)?; c.previous = Some(last); self.put(next, Record::Cell(c))?;
            } else { seq.last = Some(last); }
            seq.len = seq.len.checked_sub(2).and_then(|n| n.checked_add(replacement.len)).ok_or_else(|| fail("balanced spool length overflow"))?;
            at = Some(first);
        } Ok(())
    }
    fn normalize(&mut self, run: &mut Run) -> PageResult<()> {
        if let Run::Disk(seq) = run { return self.normalize_disk(seq); }
        let Run::Memory { items, mut bytes } = std::mem::replace(run, Run::empty()) else { unreachable!() };
        let mut items = items.into_iter().map(|item| (item, false)).collect::<Vec<_>>();
        let mut at = 0usize;
        while at < items.len() && items.len() >= 2 {
            let Item::Child(child) = &items[at].0 else { return Err(fail("expected child frontier")); };
            if items[at].1 || !child.underfull { at += 1; continue; }
            let left_at = if at + 1 < items.len() { at } else { at - 1 };
            let Item::Child(left) = &items[left_at].0 else { return Err(fail("expected left child")); };
            let Item::Child(right) = &items[left_at + 1].0 else { return Err(fail("expected right child")); };
            let removed = items[left_at].0.size() + items[left_at + 1].0.size();
            let replacement = self.balance(left.clone(), right.clone())?;
            let replacement_len = replacement.len();
            if replacement_len == 0 { return Err(fail("empty balanced frontier")); }
            let replacement_bytes = match &replacement {
                Run::Memory { bytes, .. } => Some(*bytes), Run::Disk(_) => None,
            };
            let next_bytes = replacement_bytes.and_then(|n| bytes.checked_sub(removed)?.checked_add(n));
            if next_bytes.is_none_or(|n| n > FRONTIER_BYTES) {
                // Preserve the already settled local boundary decisions when a
                // rare descendant expansion outgrows the bounded page frontier.
                let mut seq = Seq::default();
                let mut replacement = Some(replacement);
                for (i, (item, settled)) in items.into_iter().enumerate() {
                    if i == left_at {
                        let repl = self.into_disk(replacement.take().unwrap())?;
                        let mut cursor = repl.first;
                        while let Some(key) = cursor {
                            let cell = self.cell(key)?; cursor = cell.next;
                            self.append(&mut seq, cell.item)?;
                            let tail = seq.last.unwrap(); let mut cell = self.cell(tail)?;
                            cell.settled = replacement_len >= 2; self.put(tail, Record::Cell(cell))?;
                        }
                    }
                    if i == left_at || i == left_at + 1 { continue; }
                    self.append(&mut seq, item)?;
                    if settled {
                        let tail = seq.last.unwrap(); let mut cell = self.cell(tail)?;
                        cell.settled = true; self.put(tail, Record::Cell(cell))?;
                    }
                }
                self.normalize_disk(&mut seq)?; *run = Run::Disk(seq); return Ok(());
            }
            let Run::Memory { items: replacement, .. } = replacement else { unreachable!() };
            items.splice(left_at..left_at + 2, replacement.into_iter().map(|item| (item, replacement_len >= 2)));
            bytes = next_bytes.unwrap();
            at = left_at;
        }
        *run = Run::Memory { items: items.into_iter().map(|(item, _)| item).collect(), bytes };
        Ok(())
    }
    fn walk(&mut self, root: Option<&Root>, upper: Option<&[u8]>) -> PageResult<Run> {
        if let Some(root) = root {
            if !self.in_range(upper) { return self.one(Ref::old(root.clone())); }
        }
        let page = match root { Some(root) => load(self.io, root)?, None => Page::Leaf(Vec::new()) };
        match page {
            Page::Leaf(rows) => {
                let mut rows = rows.into_iter().peekable();
                let mut merged = Run::empty(); let mut changed = false;
                while self.in_range(upper) {
                    let change = self.pending.take().unwrap();
                    while rows.peek().is_some_and(|row| row.0 < change.key) {
                        self.push(&mut merged, Item::Row(rows.next().unwrap()))?;
                    }
                    let present = if rows.peek().is_some_and(|row| row.0 == change.key) { rows.next().map(|row| row.1) } else { None };
                    let expected = match self.observe_preimage {
                        Some(observe) => present.as_deref().map(observe).transpose()?,
                        None => change.expected,
                    };
                    // Observed assignments retain the old read owner's value
                    // validation/canonicalization. They do not infer an old
                    // value from source facts or skip equal-value assertions.
                    if present.as_ref() != expected.as_ref() { return Err(fail("exact streamed edit preimage or absence mismatch")); }
                    changed |= expected != change.new;
                    if let Some(value) = change.new { self.push(&mut merged, Item::Row((change.key, value)))?; }
                    self.pull()?;
                }
                for row in rows { self.push(&mut merged, Item::Row(row))?; }
                if !changed {
                    return match root { Some(root) => self.one(Ref::old(root.clone())), None => Ok(Run::empty()) };
                }
                self.pack(merged, 0, &root.map(|root| vec![Identity { id: root.id, published: true }]).unwrap_or_default(), false)
            }
            Page::Branch { height, children } => {
                let mut merged = Run::empty(); let mut changed = false;
                for (i, child) in children.iter().enumerate() {
                    let bound = children.get(i + 1).map(|next| next.first.as_slice()).or(upper);
                    let part = if self.in_range(bound) { self.walk(Some(child), bound)? } else { self.one(Ref::old(child.clone()))? };
                    let same = part.len() == 1 && self.first(&part)? == Some(Ref::old(child.clone()));
                    changed |= !same;
                    self.extend(&mut merged, part)?;
                }
                if !changed { return self.one(Ref::old(root.unwrap().clone())); }
                self.normalize(&mut merged)?;
                self.pack(merged, height, &[Identity { id: root.unwrap().id, published: true }], false)
            }
        }
    }
    fn seal(&mut self, reference: Ref) -> PageResult<Root> {
        let key = match &reference.backing {
            Backing::Old(root) => {
                if Summary::of(root) != reference.summary { return Err(fail("old seal summary differs")); }
                return Ok(root.clone());
            }
            Backing::Draft(key) => *key,
        };
        let node = match self.take(key)? {
            Record::Sealed(root) => {
                if Summary::of(&root) != reference.summary { return Err(fail("sealed draft summary differs")); }
                self.put(key, Record::Sealed(root.clone()))?;
                return Ok(root);
            }
            Record::PreparedLeaf { root, raw, expanded_len, published } => {
                if Summary::of(&root) != reference.summary || root.height != 0
                    || (expanded_len < UNDERFULL_BYTES) != reference.underfull || published != reference.published {
                    return Err(fail("prepared seal summary or lifecycle differs"));
                }
                // Fresh preparation or authenticated cold decode earned this
                // immutable payload; no old-page reread or leaf re-encoding.
                let raw = Arc::try_unwrap(raw).unwrap_or_else(|shared| (*shared).clone());
                self.io.put(root.id, raw)?;
                self.put(key, Record::Sealed(root.clone()))?;
                return Ok(root);
            }
            record @ Record::Node(_) => {
                let node = self.materialize(record)?;
                let (summary, underfull) = summarize(self.io.page_format(), &node)?;
                if summary != reference.summary || underfull != reference.underfull || node.published != reference.published {
                    return Err(fail("draft seal summary or lifecycle differs"));
                }
                node
            }
            _ => return Err(fail("draft seal record kind differs")),
        };
        let page = match node.body {
            Body::Leaf(rows) => Page::Leaf(rows),
            Body::Branch { height, children } => {
                let mut roots = Vec::with_capacity(children.len());
                for child in children { roots.push(self.seal(child)?); }
                Page::Branch { height, children: roots }
            }
        };
        let (raw, root) = encode_for(self.io.page_format(), node.id, &page)?;
        if Summary::of(&root) != reference.summary { return Err(fail("final draft summary differs")); }
        self.io.put(node.id, raw)?;
        self.put(key, Record::Sealed(root.clone()))?;
        Ok(root)
    }
    fn run(&mut self, root: Option<&Root>) -> PageResult<Option<Root>> {
        self.pull()?;
        if self.pending.is_none() {
            if let Some(root) = root { load(self.io, root)?; }
            return Ok(root.cloned());
        }
        let mut level = self.walk(root, None)?;
        if self.pending.is_some() { return Err(fail("unconsumed stream changes")); }
        while level.len() > 1 {
            self.normalize(&mut level)?;
            if level.len() == 1 { break; }
            let first = self.first(&level)?.ok_or_else(|| fail("nonempty root frontier has no first child"))?;
            let height = first.summary.height.checked_add(1).filter(|height| *height <= MAX_HEIGHT).ok_or_else(|| fail("streamed map height exceeds limit"))?;
            level = self.pack(level, height, &[], false)?;
        }
        let result = if let Some(mut reference) = self.first(&level)? {
            loop {
                let node = self.node(&reference)?;
                match node.body {
                    Body::Branch { mut children, .. } if children.len() == 1 => {
                        let child = children.pop().unwrap();
                        self.node(&child)?; // authenticate promoted old bodies before retirement
                        self.retire(reference.identity())?; reference = child;
                    }
                    _ => break,
                }
            }
            Some(self.seal(reference)?)
        } else { None };
        let mut at = self.retired;
        while let Some(key) = at {
            let Record::Retired { id, next } = self.get(key)? else { return Err(fail("retirement spool kind differs")); };
            self.io.retire(id)?; at = next;
        }
        Ok(result)
    }
}

/// Consume one ordered role delta without owner-sized memory or intermediate
/// authenticated page rewrites. Scratch MUST be an isolated, fresh namespace.
/// No source cursor, draft or statement survives this call. Errors require the
/// caller to discard the entire Store overlay; this method never commits.
pub fn edit_stream<I, S, F>(io: &mut I, scratch: &mut S, root: Option<&Root>, next: F) -> PageResult<Option<Root>>
where I: PageIo + ?Sized, S: EditScratch<I>, F: FnMut(&mut I) -> PageResult<Option<Change>> {
    edit_stream_limits(io, scratch, root, next, RESIDENT_BYTES, RESIDENT_ENTRIES)
}
/// Fuse actual preimage observation with mutation for an immutable private
/// assignment plan. No point-read pass or inferred source-consistency rule.
/// The observer returns the same canonical expected bytes the prior read would
/// have supplied; malformed/noncanonical actual values still fail before seal.
pub(crate) fn edit_observed_stream<I, S, F>(io: &mut I, scratch: &mut S, root: Option<&Root>,
    mut next: F, observe: ObservePreimage) -> PageResult<Option<Root>>
where I: PageIo + ?Sized, S: EditScratch<I>, F: FnMut(&mut I) -> PageResult<Option<Assignment>> {
    edit_stream_inner(io, scratch, root, |io| next(io).map(|assignment|
        assignment.map(|a| Change { key: a.key, expected: None, new: a.new })),
        Some(observe), RESIDENT_BYTES, RESIDENT_ENTRIES)
}
fn edit_stream_limits<I, S, F>(io: &mut I, scratch: &mut S, root: Option<&Root>, next: F,
    resident_limit: usize, resident_entries: usize) -> PageResult<Option<Root>>
where I: PageIo + ?Sized, S: EditScratch<I>, F: FnMut(&mut I) -> PageResult<Option<Change>> {
    edit_stream_inner(io, scratch, root, next, None, resident_limit, resident_entries)
}
fn edit_stream_inner<I, S, F>(io: &mut I, scratch: &mut S, root: Option<&Root>, next: F,
    observe_preimage: Option<ObservePreimage>, resident_limit: usize,
    resident_entries: usize) -> PageResult<Option<Root>>
where I: PageIo + ?Sized, S: EditScratch<I>, F: FnMut(&mut I) -> PageResult<Option<Change>> {
    // A failed admission does not own somebody else's scratch for cleanup.
    if !scratch.is_empty(io)? { return Err(fail("stream edit scratch namespace is not fresh")); }
    let result = {
        let mut editor = Editor { io, scratch, next, pending: None, previous_key: None, serial: 1, retired: None,
            observe_preimage,
            resident: BTreeMap::new(), resident_bytes: 0, resident_limit, resident_entries };
        editor.run(root)
    };
    // Resident dirty records are private disposable work, not a delayed commit.
    // Drop them without flushing; clear only the already-spilled namespace.
    let cleanup = scratch.clear(io);
    let result = match result { Err(error) => Err(error), Ok(value) => cleanup.map(|_| value) };
    if result.is_err() {
        if let Some(cache) = io.read_cache() { cache.clear(); }
        if let Some(cache) = io.write_cache() { cache.clear(); }
    }
    result
}

#[cfg(test)]
#[path = "pages_stream_tests.rs"]
mod tests;

