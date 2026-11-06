//! Whole-cut, bottom-up range editing. Scratch rows are operation-local transport;
//! authenticated original pages and published temporal pages retain their usual
//! codecs. Original-node/proof residency is byte/item bounded within one batch;
//! TEMP remains the fallback. One output group and bounded navigation frames
//! are held independently. Complete touched ranges close before the next level.
use super::*;
use std::rc::Rc;

// Writer-only residency: a representative changed cut touches thousands of
// original nodes. Reader/audit residency is independent. These limits account
// retained entries, not process RSS, TEMP, or transient caller-held Rc handles.
const ORIGINAL_CACHE_BYTES: usize = 128 * 1024 * 1024;
const ORIGINAL_CACHE_ENTRIES: usize = 16384;

struct OriginalEntry {
    node: Rc<Node>,
    selected: Option<Rc<Vec<Router>>>,
    charge: usize,
    used: bool,
    before: Option<u64>,
    after: Option<u64>,
}

/// Only `apply` installs this in its borrowed Work. O scratch and these nodes
/// describe the immutable PRE-CUT original, never an edited L candidate/current
/// same-ID page. Config, cuts and original-root role cannot change in this scope.
/// A miss still goes through authenticated first load or the existing O codec.
pub(super) struct Originals {
    config: Config,
    previous: u64,
    cut: u64,
    root: u64,
    values: BTreeMap<u64, OriginalEntry>,
    first: Option<u64>,
    last: Option<u64>,
    bytes: usize,
    peak_bytes: usize,
    peak_entries: usize,
    max_bytes: usize,
    max_entries: usize,
}
impl Originals {
    fn new(config: Config, previous: u64, cut: u64, root: u64) -> Self {
        Self { config, previous, cut, root, values: BTreeMap::new(),
            first: None, last: None, bytes: 0, peak_bytes: 0, peak_entries: 0,
            max_bytes: ORIGINAL_CACHE_BYTES,
            max_entries: ORIGINAL_CACHE_ENTRIES }
    }
    fn check(&self, config: &Config, cut: u64) -> Result<()> {
        if &self.config != config || self.cut != cut {
            return Err(fail("original cache escaped its fixed batch config/cut"));
        }
        Ok(())
    }
    fn check_selection(&self, config: &Config, cut: u64, previous: u64,
                       node: &Node, root: bool) -> Result<()> {
        self.check(config, cut)?;
        if self.previous != previous || root != (node.id == self.root) {
            return Err(fail("original cache escaped its predecessor/root role"));
        }
        Ok(())
    }
    fn node(&mut self, id: u64) -> Option<Rc<Node>> {
        let entry = self.values.get_mut(&id)?;
        entry.used = true;
        Some(Rc::clone(&entry.node))
    }
    fn selected(&mut self, node: &Rc<Node>) -> Result<Option<Rc<Vec<Router>>>> {
        let Some(entry) = self.values.get_mut(&node.id) else { return Ok(None); };
        // A different object with the same stable ID is not the cached original.
        if !Rc::ptr_eq(&entry.node, node) {
            return Err(fail("eligibility requested for a different original object"));
        }
        entry.used = true;
        Ok(entry.selected.as_ref().map(Rc::clone))
    }
    // Links live only in resident entries. Replacement/removal and a clock turn
    // require bounded map operations, not a scan of the entire larger cache or
    // an accumulating queue of stale IDs. No sequence number can wrap.
    fn remove(&mut self, id: u64) -> Option<OriginalEntry> {
        let entry = self.values.remove(&id)?;
        if let Some(before) = entry.before {
            self.values.get_mut(&before).expect("original cache previous link").after = entry.after;
        } else {
            self.first = entry.after;
        }
        if let Some(after) = entry.after {
            self.values.get_mut(&after).expect("original cache next link").before = entry.before;
        } else {
            self.last = entry.before;
        }
        self.bytes -= entry.charge;
        Some(entry)
    }
    fn append(&mut self, id: u64, mut entry: OriginalEntry) {
        debug_assert!(!self.values.contains_key(&id));
        entry.before = self.last;
        entry.after = None;
        if let Some(last) = self.last {
            self.values.get_mut(&last).expect("original cache last link").after = Some(id);
        } else {
            self.first = Some(id);
        }
        self.last = Some(id);
        self.bytes += entry.charge;
        self.values.insert(id, entry);
        self.peak_bytes = self.peak_bytes.max(self.bytes);
        self.peak_entries = self.peak_entries.max(self.values.len());
    }
    fn defer_first(&mut self) {
        let id = self.first.expect("original cache clock head");
        let entry = self.values.get_mut(&id).expect("original cache clock entry");
        entry.used = false;
        let Some(next) = entry.after else {
            debug_assert_eq!(self.last, Some(id));
            return;
        };
        let last = self.last.expect("original cache clock tail");
        entry.before = Some(last);
        entry.after = None;
        self.values.get_mut(&next).expect("original cache clock successor").before = None;
        self.values.get_mut(&last).expect("original cache clock tail entry").after = Some(id);
        self.first = Some(next);
        self.last = Some(id);
        // Only links and the second-chance bit change: no map remove/insert,
        // reallocation, resident-byte adjustment or new peak sample is needed.
    }
    fn insert(&mut self, node: Rc<Node>, selected: Option<Rc<Vec<Router>>>) -> u64 {
        let id = node.id;
        self.remove(id);
        let decoded = match &node.body {
            Body::Leaf(rows) => rows.capacity() * std::mem::size_of::<Leaf>(),
            Body::Branch(rows) => rows.capacity() * std::mem::size_of::<Router>(),
        };
        // Charge owned Vec capacity, shared allocations and conservative map /
        // link bookkeeping. Transient caller Rc handles do not copy bodies.
        let charge = decoded + selected.as_ref().map_or(0, |rows|
            rows.capacity() * std::mem::size_of::<Router>()
                + std::mem::size_of::<Vec<Router>>() + 2 * std::mem::size_of::<usize>())
            + std::mem::size_of::<Node>() + 2 * std::mem::size_of::<usize>()
            + std::mem::size_of::<(u64, OriginalEntry)>() + 128;
        if charge > self.max_bytes || self.max_entries == 0 { return 0; }
        let mut evicted = 0;
        while self.bytes + charge > self.max_bytes || self.values.len() >= self.max_entries {
            let old = self.first.expect("original cache accounting");
            if self.values[&old].used {
                self.defer_first();
                continue;
            }
            self.remove(old).expect("original cache entry");
            evicted += 1;
        }
        self.append(id, OriginalEntry {
            node, selected, charge, used: false, before: None, after: None,
        });
        evicted
    }
}

#[derive(Clone, Copy)]
struct Window {
    lo: Bound,
    hi: Bound,
    physical: u64,
    live: u64,
    originals: u64,
    dirty: bool,
}

#[derive(Clone)]
enum Entry {
    Leaf(Leaf),
    Router(Router),
}
impl Entry {
    fn lo(&self) -> Bound {
        match self {
            Self::Leaf(r) => Bound::Key(r.key),
            Self::Router(r) => r.lo,
        }
    }
    fn born(&self) -> u64 {
        match self {
            Self::Leaf(r) => r.born,
            Self::Router(r) => r.born,
        }
    }
    fn live(&self, cut: u64) -> bool {
        match self {
            Self::Leaf(r) => r.born <= cut && cut < r.end,
            Self::Router(r) => r.born <= cut && cut < r.end,
        }
    }
    fn renew(&mut self, cut: u64) {
        match self {
            Self::Leaf(r) => {
                r.born = cut;
                r.end = INF;
            }
            Self::Router(r) => {
                r.born = cut;
                r.end = INF;
            }
        }
    }
}

fn plus(a: u64, b: u64) -> Result<u64> {
    a.checked_add(b).ok_or_else(|| fail("batch count overflow"))
}
fn id_key(id: u64) -> Vec<u8> {
    let mut key = vec![b'O'];
    key.extend_from_slice(&id.to_be_bytes());
    key
}
fn count<I: OwnerKeyIo + ?Sized>(w: &mut Work<'_, I>, key: &str, n: u64) -> Result<()> {
    w.dir.raw_io()?.count(key, n);
    Ok(())
}
fn original<I: OwnerKeyIo + ?Sized>(w: &mut Work<'_, I>, id: u64) -> Result<Rc<Node>> {
    let cache = w.originals.as_mut().ok_or_else(|| fail("original outside batch scope"))?;
    cache.check(&w.config, w.cut)?;
    if let Some(node) = cache.node(id) {
        count(w, "temporal_batch_original_cache_hits", 1)?;
        return Ok(node);
    }
    count(w, "temporal_batch_original_decodes", 1)?;
    let key = id_key(id);
    let n = if let Some(raw) = w.dir.raw_io()?.batch_get(&key)? {
        decode(id, &raw, &w.config)?
    } else {
        let (n, raw) = w.load_with_bytes(id)?;
        w.dir.raw_io()?.batch_put(&key, &raw)?;
        count(w, "temporal_batch_unique_original_nodes", 1)?;
        n
    };
    let node = Rc::new(n);
    let evicted = w.originals.as_mut().unwrap().insert(Rc::clone(&node), None);
    count(w, "temporal_batch_original_cache_evictions", evicted)?;
    Ok(node)
}

// Nibble encoding keeps arbitrary owner bytes prefix-free and memcomparable.
// The largest scratch key is < 132 KiB, within the transport's 256 KiB bound.
fn ordered<I: OwnerKeyIo + ?Sized>(w: &mut Work<'_, I>, b: Bound) -> Result<Vec<u8>> {
    let mut out = Vec::new();
    match b {
        Bound::Minus => out.push(0),
        Bound::Plus => out.push(2),
        Bound::Key(k) => {
            out.push(1);
            out.extend_from_slice(&k.term.to_be_bytes());
            for &byte in w.keys.get(w.dir.raw_io()?, k.owner)?.iter() {
                out.push((byte >> 4) + 1);
                out.push((byte & 15) + 1);
            }
            out.push(0);
        }
    }
    Ok(out)
}
fn at<I: OwnerKeyIo + ?Sized>(w: &mut Work<'_, I>, tag: u8, h: u8, b: Bound) -> Result<Vec<u8>> {
    let mut key = vec![tag, h];
    key.extend(ordered(w, b)?);
    Ok(key)
}
fn pack_window(window: Window) -> Vec<u8> {
    let mut out = Vec::new();
    put_bound(&mut out, window.lo);
    put_bound(&mut out, window.hi);
    put64(&mut out, window.physical);
    put64(&mut out, window.live);
    put64(&mut out, window.originals);
    out.push(u8::from(window.dirty));
    out
}
fn unpack_window(raw: &[u8]) -> Result<Window> {
    let mut d = Decoder { raw, at: 0 };
    let out = Window {
        lo: d.bound()?,
        hi: d.bound()?,
        physical: d.u64()?,
        live: d.u64()?,
        originals: d.u64()?,
        dirty: d.byte()? != 0,
    };
    if d.at != raw.len() {
        return Err(fail("batch window shape"));
    }
    Ok(out)
}
fn store_window<I: OwnerKeyIo + ?Sized>(
    w: &mut Work<'_, I>,
    tag: u8,
    h: u8,
    win: Window,
) -> Result<()> {
    let key = at(w, tag, h, win.lo)?;
    w.dir.raw_io()?.batch_put(&key, &pack_window(win))
}
fn take_window<I: OwnerKeyIo + ?Sized>(
    w: &mut Work<'_, I>,
    tag: u8,
    h: u8,
    lo: Bound,
) -> Result<Option<Window>> {
    let key = at(w, tag, h, lo)?;
    let Some(raw) = w.dir.raw_io()?.batch_get(&key)? else {
        return Ok(None);
    };
    w.dir.raw_io()?.batch_remove(&key)?;
    Ok(Some(unpack_window(&raw)?))
}
fn pack_entry(entry: &Entry) -> Vec<u8> {
    let mut out = Vec::new();
    match entry {
        Entry::Leaf(r) => {
            put_key(&mut out, r.key);
            put64(&mut out, r.born);
            put64(&mut out, r.end);
            put64(&mut out, r.value.0);
        }
        Entry::Router(r) => {
            put_bound(&mut out, r.lo);
            put_bound(&mut out, r.hi);
            put64(&mut out, r.born);
            put64(&mut out, r.end);
            put64(&mut out, r.child);
        }
    }
    out
}
fn unpack_entry(h: u8, raw: &[u8]) -> Result<Entry> {
    let mut d = Decoder { raw, at: 0 };
    let entry = if h == 0 {
        Entry::Leaf(Leaf {
            key: d.key()?,
            born: d.u64()?,
            end: d.u64()?,
            value: ValueId(d.u64()?),
        })
    } else {
        Entry::Router(Router {
            lo: d.bound()?,
            hi: d.bound()?,
            born: d.u64()?,
            end: d.u64()?,
            child: d.u64()?,
        })
    };
    if d.at != raw.len() {
        return Err(fail("batch entry shape"));
    }
    Ok(entry)
}
fn put_entry<I: OwnerKeyIo + ?Sized>(w: &mut Work<'_, I>, h: u8, entry: &Entry) -> Result<()> {
    let mut key = at(w, b'E', h, entry.lo())?;
    key.extend_from_slice(&entry.born().to_be_bytes());
    w.dir.raw_io()?.batch_put(&key, &pack_entry(entry))
}
fn remove_entry<I: OwnerKeyIo + ?Sized>(w: &mut Work<'_, I>, h: u8, entry: &Entry) -> Result<()> {
    let mut key = at(w, b'E', h, entry.lo())?;
    key.extend_from_slice(&entry.born().to_be_bytes());
    w.dir.raw_io()?.batch_remove(&key)
}

struct Entries {
    height: u8,
    after: Vec<u8>,
    end: Vec<u8>,
}
impl Entries {
    fn new<I: OwnerKeyIo + ?Sized>(
        w: &mut Work<'_, I>,
        h: u8,
        lo: Bound,
        hi: Bound,
    ) -> Result<Self> {
        Ok(Self {
            height: h,
            after: at(w, b'E', h, lo)?,
            end: at(w, b'E', h, hi)?,
        })
    }
    fn next<I: OwnerKeyIo + ?Sized>(
        &mut self,
        w: &mut Work<'_, I>,
        live_only: bool,
    ) -> Result<Option<Entry>> {
        loop {
            let Some((key, raw)) = w
                .dir
                .raw_io()?
                .batch_seek(&[b'E', self.height], Some(&self.after))?
            else {
                return Ok(None);
            };
            if key >= self.end {
                return Ok(None);
            }
            self.after = key;
            let entry = unpack_entry(self.height, &raw)?;
            if !live_only || entry.live(w.cut) {
                return Ok(Some(entry));
            }
        }
    }
}

fn eligible<I: OwnerKeyIo + ?Sized>(
    w: &mut Work<'_, I>,
    n: &Rc<Node>,
    previous: u64,
    root: bool,
) -> Result<Rc<Vec<Router>>> {
    let cache = w.originals.as_mut().ok_or_else(|| fail("eligibility outside batch scope"))?;
    cache.check_selection(&w.config, w.cut, previous, n, root)?;
    if let Some(selected) = cache.selected(n)? {
        count(w, "temporal_batch_eligibility_cache_hits", 1)?;
        return Ok(selected);
    }
    count(w, "temporal_batch_eligibility_validations", 1)?;
    let selected = w.selected(n, previous, root)?;
    w.selected(n, w.cut, root)?;
    let future = match &n.body {
        Body::Leaf(rows) => rows
            .iter()
            .any(|r| r.born > previous || (r.end != INF && r.end > previous)),
        Body::Branch(rows) => rows
            .iter()
            .any(|r| r.born > previous || (r.end != INF && r.end > previous)),
    };
    if future || n.end != INF {
        return Err(fail("original page exceeds committed horizon"));
    }
    let selected = Rc::new(selected);
    let evicted = w.originals.as_mut().unwrap()
        .insert(Rc::clone(n), Some(Rc::clone(&selected)));
    count(w, "temporal_batch_original_cache_evictions", evicted)?;
    Ok(selected)
}

/// Find an original level peer. At an exact fence, left=true chooses the
/// predecessor; otherwise the node beginning at the fence is selected.
fn locate<I: OwnerKeyIo + ?Sized>(
    w: &mut Work<'_, I>,
    root: u64,
    previous: u64,
    height: u8,
    bound: Bound,
    left: bool,
) -> Result<Rc<Node>> {
    let cache = w.originals.as_ref().ok_or_else(|| fail("navigation outside batch scope"))?;
    cache.check(&w.config, w.cut)?;
    if cache.previous != previous || cache.root != root {
        return Err(fail("navigation escaped original batch root/cut"));
    }
    let mut n = original(w, root)?;
    loop {
        let selected = eligible(w, &n, previous, n.id == root)?;
        if n.height == height {
            return Ok(n);
        }
        if n.height < height {
            return Err(fail("batch navigation height"));
        }
        // eligible() has already checked the complete original node and its
        // ordered, gap-free selected coverage at both cuts. Search that admitted
        // ordering; do not replace first-load validation with a sampled path.
        let (mut begin, mut end) = (0, selected.len());
        while begin < end {
            let middle = begin + (end - begin) / 2;
            let high = w.bounds(bound, selected[middle].hi)?;
            let before_end = if left {
                high != Ordering::Greater
            } else {
                high == Ordering::Less
            };
            if before_end { end = middle; } else { begin = middle + 1; }
        }
        let r = selected.get(begin)
            .ok_or_else(|| fail("batch navigation lost fence"))?;
        // Keep exact half-open ownership, including the outer infinities and
        // the predecessor selected at a left fence. IDs never own key order.
        let low = w.bounds(r.lo, bound)?;
        let high = w.bounds(bound, r.hi)?;
        let owns = if left {
            low == Ordering::Less && high != Ordering::Greater
        } else {
            low != Ordering::Greater && high == Ordering::Less
        };
        if !owns { return Err(fail("batch navigation lost fence")); }
        let child = original(w, r.child)?;
        if child.height.checked_add(1) != Some(n.height) || child.lo != r.lo || child.hi != r.hi {
            return Err(fail("child differs from selected routing rectangle"));
        }
        n = child;
    }
}

fn register_original<I: OwnerKeyIo + ?Sized>(
    w: &mut Work<'_, I>,
    n: &Node,
) -> Result<Window> {
    let key = at(w, b'A', n.height, n.lo)?;
    if w.dir.raw_io()?.batch_get(&key)?.is_some() {
        return Err(fail("batch original range imported twice"));
    }
    w.dir.raw_io()?.batch_put(&key, &n.id.to_be_bytes())?;
    Ok(Window {
        lo: n.lo,
        hi: n.hi,
        physical: n.len() as u64,
        live: n.live(w.cut) as u64,
        originals: 1,
        dirty: false,
    })
}

fn import<I: OwnerKeyIo + ?Sized>(w: &mut Work<'_, I>, n: &Node) -> Result<Window> {
    let win = register_original(w, n)?;
    match &n.body {
        Body::Leaf(rows) => {
            for row in rows {
                put_entry(w, n.height, &Entry::Leaf(row.clone()))?;
            }
        }
        Body::Branch(rows) => {
            for row in rows {
                put_entry(w, n.height, &Entry::Router(row.clone()))?;
            }
        }
    }
    Ok(win)
}

// A leaf candidate is one bounded operation-local page, not a published page
// or a cross-cut cache. O/A retain the authenticated PRE-CUT original separately:
// a neighboring underflow may still absorb this edited candidate during plan().
fn leaf_candidate_key(id: u64) -> Vec<u8> {
    let mut key = vec![b'L'];
    key.extend_from_slice(&id.to_be_bytes());
    key
}

fn take_leaf_candidate<I: OwnerKeyIo + ?Sized>(
    w: &mut Work<'_, I>,
    original: &Node,
) -> Result<Option<Node>> {
    let key = leaf_candidate_key(original.id);
    let Some(raw) = w.dir.raw_io()?.batch_get(&key)? else {
        return Ok(None);
    };
    let candidate = decode(original.id, &raw, &w.config)?;
    if original.height != 0
        || candidate.height != 0
        || candidate.lo != original.lo
        || candidate.hi != original.hi
        || candidate.born != original.born
        || candidate.end != original.end
    {
        return Err(fail("batch leaf candidate changed its original identity"));
    }
    w.dir.raw_io()?.batch_remove(&key)?;
    Ok(Some(candidate))
}

fn spill_leaf_entries<I: OwnerKeyIo + ?Sized>(
    w: &mut Work<'_, I>,
    rows: Vec<Leaf>,
) -> Result<()> {
    count(w, "temporal_batch_leaf_entries_materialized", rows.len() as u64)?;
    for row in rows {
        put_entry(w, 0, &Entry::Leaf(row))?;
    }
    Ok(())
}

// Planning needs only counts/fences. Defer this until the FINAL window is
// unstable, including a pending-right or already-planned-left absorption.
// Candidates already spilled on capacity overflow have no L record.
fn materialize_leaf_window<I: OwnerKeyIo + ?Sized>(
    w: &mut Work<'_, I>,
    win: Window,
) -> Result<()> {
    let first = at(w, b'A', 0, win.lo)?;
    let end = at(w, b'A', 0, win.hi)?;
    let mut item = w.dir.raw_io()?.batch_get(&first)?.map(|v| (first, v));
    let mut originals = 0;
    while let Some((key, raw)) = item {
        if key >= end {
            break;
        }
        let id = u64::from_be_bytes(
            raw.as_slice()
                .try_into()
                .map_err(|_| fail("batch original ID shape"))?,
        );
        let n = original(w, id)?;
        if let Some(candidate) = take_leaf_candidate(w, &n)? {
            // The fallback may discard expired rows while repartitioning.
            // Validate the entire edited candidate before that selection.
            w.validate(&candidate)?;
            let Body::Leaf(rows) = candidate.body else {
                unreachable!()
            };
            spill_leaf_entries(w, rows)?;
            count(w, "temporal_batch_leaf_candidates_materialized", 1)?;
        }
        originals += 1;
        item = w.dir.raw_io()?.batch_seek(&[b'A', 0], Some(&key))?;
    }
    if originals != win.originals {
        return Err(fail("batch leaf materialization original count"));
    }
    Ok(())
}
fn join<I: OwnerKeyIo + ?Sized>(w: &mut Work<'_, I>, a: Window, b: Window) -> Result<Window> {
    if w.bounds(a.hi, b.lo)? != Ordering::Equal {
        return Err(fail("batch windows not adjacent"));
    }
    Ok(Window {
        lo: a.lo,
        hi: b.hi,
        physical: plus(a.physical, b.physical)?,
        live: plus(a.live, b.live)?,
        originals: plus(a.originals, b.originals)?,
        dirty: a.dirty || b.dirty,
    })
}
fn full(win: Window) -> bool {
    win.lo == Bound::Minus && win.hi == Bound::Plus
}
fn stable(win: Window, q: u64) -> bool {
    win.originals == 1 && win.physical <= 5 * q && (win.live >= q || full(win))
}

fn plan<I: OwnerKeyIo + ?Sized>(
    w: &mut Work<'_, I>,
    root: u64,
    previous: u64,
    h: u8,
) -> Result<()> {
    let q = w.config.q(h) as u64;
    while let Some((key, raw)) = w.dir.raw_io()?.batch_seek(&[b'T', h], None)? {
        w.dir.raw_io()?.batch_remove(&key)?;
        let mut win = unpack_window(&raw)?;
        if !stable(win, q) {
            while win.live < 2 * q - 1 && !full(win) {
                if win.hi != Bound::Plus {
                    let other = if let Some(task) = take_window(w, b'T', h, win.hi)? {
                        task
                    } else {
                        let n = locate(w, root, previous, h, win.hi, false)?;
                        import(w, &n)?
                    };
                    win = join(w, win, other)?;
                } else {
                    let end_key = at(w, b'P', h, win.lo)?;
                    let other = if let Some(raw) = w.dir.raw_io()?.batch_get(&end_key)? {
                        let earlier = unpack_window(&raw)?;
                        w.dir.raw_io()?.batch_remove(&end_key)?;
                        take_window(w, b'F', h, earlier.lo)?
                            .ok_or_else(|| fail("batch planned window missing"))?
                    } else {
                        let n = locate(w, root, previous, h, win.lo, true)?;
                        import(w, &n)?
                    };
                    win = join(w, other, win)?;
                }
            }
        }
        store_window(w, b'F', h, win)?;
        let end_key = at(w, b'P', h, win.hi)?;
        w.dir.raw_io()?.batch_put(&end_key, &pack_window(win))?;
    }
    Ok(())
}

fn body(entries: Vec<Entry>, height: u8) -> Result<Body> {
    if height == 0 {
        let mut rows = Vec::with_capacity(entries.len());
        for e in entries {
            let Entry::Leaf(r) = e else {
                return Err(fail("batch leaf shape"));
            };
            rows.push(r);
        }
        Ok(Body::Leaf(rows))
    } else {
        let mut rows = Vec::with_capacity(entries.len());
        for e in entries {
            let Entry::Router(r) = e else {
                return Err(fail("batch branch shape"));
            };
            rows.push(r);
        }
        Ok(Body::Branch(rows))
    }
}
fn record_output<I: OwnerKeyIo + ?Sized>(w: &mut Work<'_, I>, n: &Node) -> Result<()> {
    // Only validated current root facts are needed for contraction, so neither
    // a new page read nor a second body encoding is necessary at finalization.
    let mut state_key = vec![b'V'];
    state_key.extend_from_slice(&n.id.to_be_bytes());
    let mut state = vec![n.height];
    put_bound(&mut state, n.lo);
    put_bound(&mut state, n.hi);
    let only_child = match &n.body {
        Body::Branch(rows) if rows.len() == 1 => rows[0].child,
        _ => 0,
    };
    put64(&mut state, only_child);
    w.dir.raw_io()?.batch_put(&state_key, &state)?;
    let key = at(w, b'U', n.height, n.lo)?;
    let row = Router {
        lo: n.lo,
        hi: n.hi,
        born: w.cut,
        end: INF,
        child: n.id,
    };
    w.dir
        .raw_io()?
        .batch_put(&key, &pack_entry(&Entry::Router(row)))
}

/// Repartition an arbitrary live cardinality, with only one <=4q group in RAM.
fn partition<I: OwnerKeyIo + ?Sized>(
    w: &mut Work<'_, I>,
    h: u8,
    win: Window,
) -> Result<(u64, u64)> {
    let max = 4 * w.config.q(h) as u64;
    let groups = win.live.div_ceil(max).max(1);
    let base = win.live / groups;
    let extra = win.live % groups;
    if !full(win) && base < 2 * w.config.q(h) as u64 - 1 {
        return Err(fail("batch strong density partition"));
    }
    let mut cursor = Entries::new(w, h, win.lo, win.hi)?;
    let mut next = cursor.next(w, true)?;
    let mut lo = win.lo;
    let mut last_id = 0;
    for group in 0..groups {
        let size = base + u64::from(group < extra);
        let mut entries = Vec::with_capacity(size as usize);
        let mut branch_next = lo;
        for _ in 0..size {
            let mut entry = next.take().ok_or_else(|| fail("batch live stream short"))?;
            if let Entry::Router(r) = &entry {
                if w.bounds(branch_next, r.lo)? != Ordering::Equal {
                    return Err(fail("batch live routing gap or overlap"));
                }
                branch_next = r.hi;
            }
            entry.renew(w.cut);
            entries.push(entry);
            next = cursor.next(w, true)?;
        }
        let hi = if group + 1 == groups {
            win.hi
        } else {
            next.as_ref()
                .ok_or_else(|| fail("batch split fence absent"))?
                .lo()
        };
        if h > 0 && w.bounds(branch_next, hi)? != Ordering::Equal {
            return Err(fail("batch live routing tail gap"));
        }
        let n = Node {
            id: w.fresh()?,
            height: h,
            lo,
            hi,
            born: w.cut,
            end: INF,
            body: body(entries, h)?,
        };
        count(w, "temporal_batch_same_cut_allocations", 1)?;
        count(w, "temporal_batch_copied_records", size)?;
        w.save(&n)?;
        record_output(w, &n)?;
        last_id = n.id;
        lo = hi;
    }
    if next.is_some() {
        return Err(fail("batch live stream long"));
    }
    Ok((groups, last_id))
}

fn close_originals<I: OwnerKeyIo + ?Sized>(w: &mut Work<'_, I>, h: u8, win: Window) -> Result<()> {
    let prefix = [b'A', h];
    // A keys have no version suffix, so include the lower endpoint explicitly.
    let first = at(w, b'A', h, win.lo)?;
    let end = at(w, b'A', h, win.hi)?;
    let mut item = w
        .dir
        .raw_io()?
        .batch_get(&first)?
        .map(|v| (first.clone(), v));
    let mut closed = 0;
    while let Some((key, raw)) = item {
        if key >= end {
            break;
        }
        let id = u64::from_be_bytes(
            raw.as_slice()
                .try_into()
                .map_err(|_| fail("batch original ID shape"))?,
        );
        let n = original(w, id)?;
        w.close_or_retire((*n).clone())?;
        count(w, "temporal_batch_closed_original_pages", 1)?;
        closed += 1;
        item = w.dir.raw_io()?.batch_seek(&prefix, Some(&key))?;
    }
    if closed != win.originals {
        return Err(fail("batch original closure count"));
    }
    Ok(())
}

fn finish_selected_root<I: OwnerKeyIo + ?Sized>(w: &mut Work<'_, I>, mut id: u64) -> Result<u64> {
    let mut parent_height = None;
    loop {
        let mut key = vec![b'V'];
        key.extend_from_slice(&id.to_be_bytes());
        let raw = w
            .dir
            .raw_io()?
            .batch_get(&key)?
            .ok_or_else(|| fail("batch final root facts absent"))?;
        let mut d = Decoder { raw: &raw, at: 0 };
        let height = d.byte()?;
        let lo = d.bound()?;
        let hi = d.bound()?;
        let child = d.u64()?;
        if d.at != raw.len() || parent_height.is_some_and(|p| height.checked_add(1) != Some(p)) {
            return Err(fail("batch final root facts differ"));
        }
        if lo != Bound::Minus || hi != Bound::Plus {
            return Err(fail("batch root keyspace"));
        }
        if child == 0 {
            return Ok(id);
        }
        count(w, "temporal_batch_same_cut_retirements", 1)?;
        pages::PageIo::retire(&mut w.dir, id)?;
        parent_height = Some(height);
        id = child;
    }
}

fn publish_level<I: OwnerKeyIo + ?Sized>(
    w: &mut Work<'_, I>,
    h: u8,
    original_root: u64,
) -> Result<Option<(u64, u64)>> {
    let mut after = None;
    let mut root_output = None;
    while let Some((key, raw)) = w.dir.raw_io()?.batch_seek(&[b'F', h], after.as_deref())? {
        after = Some(key);
        let win = unpack_window(&raw)?;
        if stable(win, w.config.q(h) as u64) {
            let id_key = at(w, b'A', h, win.lo)?;
            let raw = w
                .dir
                .raw_io()?
                .batch_get(&id_key)?
                .ok_or_else(|| fail("batch stable original absent"))?;
            let id = u64::from_be_bytes(
                raw.as_slice()
                    .try_into()
                    .map_err(|_| fail("batch stable ID shape"))?,
            );
            let original = original(w, id)?;
            let candidate = if h == 0 {
                take_leaf_candidate(w, &original)?
            } else {
                None
            };
            let candidate_used = candidate.is_some();
            let n = if let Some(candidate) = candidate {
                candidate
            } else {
                let mut cursor = Entries::new(w, h, win.lo, win.hi)?;
                let mut entries = Vec::with_capacity(win.physical as usize);
                while let Some(entry) = cursor.next(w, false)? {
                    entries.push(entry);
                }
                Node { id: original.id, height: original.height, lo: original.lo,
                    hi: original.hi, born: original.born, end: original.end,
                    body: body(entries, h)? }
            };
            if n.len() as u64 != win.physical || n.live(w.cut) as u64 != win.live {
                return Err(fail("batch stable physical count"));
            }
            if id == original_root && h > 0 && win.live == 1 {
                let Body::Branch(rows) = &n.body else {
                    unreachable!()
                };
                let child = rows
                    .iter()
                    .find(|r| r.born <= w.cut && w.cut < r.end)
                    .unwrap()
                    .child;
                close_originals(w, h, win)?;
                root_output = Some((1, child));
            } else {
                if win.dirty {
                    w.save(&n)?;
                    count(w, "temporal_batch_stable_pages", 1)?;
                    if candidate_used {
                        count(w, "temporal_batch_leaf_candidate_fast_saves", 1)?;
                    }
                }
                if id == original_root {
                    root_output = Some((1, id));
                }
            }
        } else {
            if h == 0 {
                materialize_leaf_window(w, win)?;
            }
            close_originals(w, h, win)?;
            let output = partition(w, h, win)?;
            store_window(w, b'S', h, win)?;
            if full(win) {
                root_output = Some(output);
            }
        }
    }
    Ok(root_output)
}

/// Select from an original leaf whose complete (canonical key, born) ordering
/// and nonoverlapping lifetimes were already authenticated by original().
/// Upper-bound the pair (key, cut), then examine its predecessor: this preserves
/// multiple historical versions, gaps, and the exact born <= cut < end rule.
fn selected_leaf_index<I: OwnerKeyIo + ?Sized>(
    w: &mut Work<'_, I>,
    rows: &[Leaf],
    key: Key,
) -> Result<Option<usize>> {
    let (mut begin, mut end) = (0, rows.len());
    while begin < end {
        let middle = begin + (end - begin) / 2;
        let row = &rows[middle];
        let order = w.cmp(row.key, key)?;
        if order == Ordering::Less || (order == Ordering::Equal && row.born <= w.cut) {
            begin = middle + 1;
        } else {
            end = middle;
        }
    }
    let Some(index) = begin.checked_sub(1) else { return Ok(None); };
    let row = &rows[index];
    Ok((row.born <= w.cut && w.cut < row.end
        && w.cmp(row.key, key)? == Ordering::Equal).then_some(index))
}

fn stage_leaves<I: OwnerKeyIo + ?Sized>(
    w: &mut Work<'_, I>,
    root: u64,
    previous: u64,
    next: &mut impl FnMut(&mut I) -> Result<Option<Change>>,
) -> Result<bool> {
    let mut pending = next(w.dir.raw_io()?)?;
    let had_input = pending.is_some();
    while let Some(first) = pending.as_ref() {
        let first_owner = w.dir.raw_io()?.owner_id(&key_hash(&first.owner))?;
        let n = locate(
            w,
            root,
            previous,
            0,
            Bound::Key(Key {
                term: first.term,
                owner: first_owner,
            }),
            false,
        )?;
        let mut win = register_original(w, &n)?;
        let Body::Leaf(rows) = &n.body else {
            unreachable!()
        };
        let capacity = 5 * w.config.q(0);
        let mut edited = Vec::with_capacity(capacity);
        edited.extend(rows.iter().cloned());
        let mut deferred = Some(edited);
        while let Some(change) = pending.as_ref() {
            if w.compare_lookup(n.hi, change.term, &change.owner)? != Ordering::Greater {
                break;
            }
            let change = pending.take().unwrap();
            let key = Key {
                term: change.term,
                owner: w.dir.raw_io()?.owner_id(&key_hash(&change.owner))?,
            };
            let selected = selected_leaf_index(w, rows, key)?.map(|index| &rows[index]);
            let expected = change
                .expected
                .map(|hash| w.dir.raw_io()?.value_id(change.term, &hash))
                .transpose()?;
            if selected.map(|r| r.value) != expected {
                return Err(fail("exact membership preimage/absence mismatch"));
            }
            if change.expected != change.new {
                win.dirty = true;
                count(w, "temporal_batch_changed_memberships", 1)?;
                if let Some(old) = selected {
                    if let Some(edited) = deferred.as_mut() {
                        let prior = edited
                            .iter_mut()
                            .find(|row| row.key == old.key && row.born == old.born)
                            .ok_or_else(|| fail("batch leaf candidate predecessor absent"))?;
                        if prior.end != old.end || prior.value != old.value {
                            return Err(fail("batch leaf candidate predecessor differs"));
                        }
                        prior.end = w.cut;
                    } else {
                        remove_entry(w, 0, &Entry::Leaf(old.clone()))?;
                        let mut closed = old.clone();
                        closed.end = w.cut;
                        put_entry(w, 0, &Entry::Leaf(closed))?;
                    }
                    win.live -= 1;
                }
                if let Some(value) = change.new {
                    let value = w.dir.raw_io()?.value_id(change.term, &value)?;
                    // Spill BEFORE adding the (5q+1)th row. The rest of an
                    // arbitrarily large same-leaf stream uses the old path.
                    if deferred.as_ref().is_some_and(|rows| rows.len() == capacity) {
                        spill_leaf_entries(w, deferred.take().unwrap())?;
                        count(w, "temporal_batch_leaf_candidate_overflows", 1)?;
                    }
                    let new = Leaf { key, born: w.cut, end: INF, value };
                    if let Some(edited) = deferred.as_mut() {
                        let (mut position, mut end) = (0, edited.len());
                        while position < end {
                            let middle = position + (end - position) / 2;
                            if w.cmp(edited[middle].key, key)? == Ordering::Greater {
                                end = middle;
                            } else {
                                position = middle + 1;
                            }
                        }
                        // Canonical owner bytes, not numeric owner IDs, own
                        // ordering. New versions follow that key's old versions.
                        edited.insert(position, new);
                    } else {
                        put_entry(w, 0, &Entry::Leaf(new))?;
                    }
                    win.physical = plus(win.physical, 1)?;
                    win.live = plus(win.live, 1)?;
                }
            }
            pending = next(w.dir.raw_io()?)?;
        }
        if let Some(edited) = deferred {
            let candidate = Node {
                id: n.id,
                height: n.height,
                lo: n.lo,
                hi: n.hi,
                born: n.born,
                end: n.end,
                body: Body::Leaf(edited),
            };
            if candidate.len() as u64 != win.physical
                || candidate.live(w.cut) as u64 != win.live
            {
                return Err(fail("batch leaf candidate counts differ"));
            }
            let key = leaf_candidate_key(n.id);
            let raw = encode(&candidate, &w.config)?;
            w.dir.raw_io()?.batch_put(&key, &raw)?;
            count(w, "temporal_batch_leaf_candidates_staged", 1)?;
        }
        store_window(w, b'T', 0, win)?;
    }
    Ok(had_input)
}

fn stage_parent_window<I: OwnerKeyIo + ?Sized>(
    w: &mut Work<'_, I>,
    root: u64,
    previous: u64,
    h: u8,
    lo: Bound,
    hi: Bound,
) -> Result<()> {
    let mut edge = lo;
    let mut win = Window {
        lo,
        hi: lo,
        physical: 0,
        live: 0,
        originals: 0,
        dirty: true,
    };
    while w.bounds(edge, hi)? == Ordering::Less {
        let n = locate(w, root, previous, h, edge, false)?;
        let part = import(w, &n)?;
        edge = n.hi;
        win = join(w, win, part)?;
    }
    if edge != hi {
        return Err(fail("batch parent closure overshot"));
    }
    let start = at(w, b'S', h - 1, lo)?;
    let mut spans = if let Some(raw) = w.dir.raw_io()?.batch_get(&start)? {
        Some((start, raw))
    } else {
        w.dir.raw_io()?.batch_seek(&[b'S', h - 1], Some(&start))?
    };
    while let Some((key, raw)) = spans {
        spans = w.dir.raw_io()?.batch_seek(&[b'S', h - 1], Some(&key))?;
        let child = unpack_window(&raw)?;
        if w.bounds(child.hi, lo)? != Ordering::Greater {
            continue;
        }
        if w.bounds(child.lo, hi)? != Ordering::Less {
            break;
        }
        if w.bounds(child.lo, lo)? == Ordering::Less || w.bounds(child.hi, hi)? == Ordering::Greater
        {
            return Err(fail("batch child window escaped parent closure"));
        }
        let mut entries = Entries::new(w, h, child.lo, child.hi)?;
        let mut edge = child.lo;
        while let Some(entry) = entries.next(w, true)? {
            let Entry::Router(mut router) = entry else {
                unreachable!()
            };
            if w.bounds(edge, router.lo)? != Ordering::Equal
                || w.bounds(router.hi, child.hi)? == Ordering::Greater
            {
                return Err(fail("batch replaced child coverage"));
            }
            edge = router.hi;
            router.end = w.cut;
            put_entry(w, h, &Entry::Router(router))?;
            win.live -= 1;
        }
        if edge != child.hi {
            return Err(fail("batch replaced child tail"));
        }
        let first_key = at(w, b'U', h - 1, child.lo)?;
        let end_key = at(w, b'U', h - 1, child.hi)?;
        let mut output = w
            .dir
            .raw_io()?
            .batch_get(&first_key)?
            .map(|v| (first_key.clone(), v));
        let mut edge = child.lo;
        while let Some((key, raw)) = output {
            if key >= end_key {
                break;
            }
            let Entry::Router(router) = unpack_entry(1, &raw)? else {
                unreachable!()
            };
            if router.lo != edge {
                return Err(fail("batch child output gap"));
            }
            edge = router.hi;
            put_entry(w, h, &Entry::Router(router))?;
            win.physical = plus(win.physical, 1)?;
            win.live = plus(win.live, 1)?;
            output = w.dir.raw_io()?.batch_seek(&[b'U', h - 1], Some(&key))?;
        }
        if edge != child.hi {
            return Err(fail("batch child output tail"));
        }
    }
    store_window(w, b'T', h, win)
}

fn stage_parents<I: OwnerKeyIo + ?Sized>(
    w: &mut Work<'_, I>,
    root: u64,
    previous: u64,
    h: u8,
) -> Result<bool> {
    let mut after = None;
    let mut pending: Option<(Bound, Bound)> = None;
    while let Some((key, raw)) = w
        .dir
        .raw_io()?
        .batch_seek(&[b'S', h - 1], after.as_deref())?
    {
        after = Some(key);
        let child = unpack_window(&raw)?;
        let first = locate(w, root, previous, h, child.lo, false)?;
        let last = locate(w, root, previous, h, child.hi, true)?;
        if let Some((lo, hi)) = pending {
            if w.bounds(first.lo, hi)? == Ordering::Less {
                pending = Some((
                    lo,
                    if w.bounds(last.hi, hi)? == Ordering::Greater {
                        last.hi
                    } else {
                        hi
                    },
                ));
            } else {
                stage_parent_window(w, root, previous, h, lo, hi)?;
                pending = Some((first.lo, last.hi));
            }
        } else {
            pending = Some((first.lo, last.hi));
        }
    }
    if let Some((lo, hi)) = pending {
        stage_parent_window(w, root, previous, h, lo, hi)?;
        return Ok(true);
    }
    Ok(false)
}

fn grow_root<I: OwnerKeyIo + ?Sized>(
    w: &mut Work<'_, I>,
    mut h: u8,
    mut groups: u64,
    mut id: u64,
) -> Result<u64> {
    while groups > 1 {
        let next_height = h
            .checked_add(1)
            .filter(|h| *h <= MAX_HEIGHT)
            .ok_or_else(|| fail("height overflow"))?;
        let mut after = None;
        let mut count = 0;
        while let Some((key, raw)) = w.dir.raw_io()?.batch_seek(&[b'U', h], after.as_deref())? {
            after = Some(key);
            put_entry(w, next_height, &unpack_entry(1, &raw)?)?;
            count += 1;
        }
        if count != groups {
            return Err(fail("batch root output count"));
        }
        let win = Window {
            lo: Bound::Minus,
            hi: Bound::Plus,
            physical: groups,
            live: groups,
            originals: 0,
            dirty: true,
        };
        (groups, id) = partition(w, next_height, win)?;
        h = next_height;
    }
    finish_selected_root(w, id)
}

pub(super) fn genesis<I: OwnerKeyIo + ?Sized>(
    w: &mut Work<'_, I>,
    next: &mut impl FnMut(&mut I) -> Result<Option<Row>>,
) -> Result<u64> {
    let mut count = 0;
    while let Some(row) = next(w.dir.raw_io()?)? {
        let owner = w.dir.raw_io()?.owner_id(&key_hash(&row.owner))?;
        let value = w.dir.raw_io()?.value_id(row.term, &row.value)?;
        put_entry(
            w,
            0,
            &Entry::Leaf(Leaf {
                key: Key {
                    term: row.term,
                    owner,
                },
                born: w.cut,
                end: INF,
                value,
            }),
        )?;
        count = plus(count, 1)?;
    }
    let win = Window {
        lo: Bound::Minus,
        hi: Bound::Plus,
        physical: count,
        live: count,
        originals: 0,
        dirty: true,
    };
    let (groups, id) = partition(w, 0, win)?;
    grow_root(w, 0, groups, id)
}

pub(super) fn apply<I: OwnerKeyIo + ?Sized>(
    w: &mut Work<'_, I>,
    root: u64,
    previous: u64,
    next: &mut impl FnMut(&mut I) -> Result<Option<Change>>,
) -> Result<u64> {
    if w.originals.is_some() || w.read_nodes.is_some() {
        return Err(fail("batch original residency requires a fresh writer scope"));
    }
    w.originals = Some(Originals::new(w.config.clone(), previous, w.cut, root));
    let result = apply_inner(w, root, previous, next);
    // No proof survives success, an error, directory publication or rollback.
    let cache = w.originals.take().expect("installed original residency");
    let metrics = [
        ("temporal_batch_original_cache_samples", 1),
        ("temporal_batch_original_cache_charged_peak_bytes_sum", cache.peak_bytes as u64),
        ("temporal_batch_original_cache_peak_entries_sum", cache.peak_entries as u64),
        ("temporal_batch_original_cache_byte_limit_sum", cache.max_bytes as u64),
        ("temporal_batch_original_cache_entry_limit_sum", cache.max_entries as u64),
    ];
    drop(cache);
    // The transport exposes additive counters. Emit each batch's limits and
    // charged resident peaks once, with explicit sample/sum names: sums across
    // batches are not simultaneous peaks, process RSS, or configured maxima.
    // A poisoned/closed directory may not expose metrics; preserve the original
    // result and still drop all proof custody rather than hide the first error.
    if let Ok(io) = w.dir.raw_io() {
        for (key, value) in metrics { io.count(key, value); }
    }
    result
}

fn apply_inner<I: OwnerKeyIo + ?Sized>(
    w: &mut Work<'_, I>, root: u64, previous: u64,
    next: &mut impl FnMut(&mut I) -> Result<Option<Change>>,
) -> Result<u64> {
    let n = original(w, root)?;
    if n.lo != Bound::Minus || n.hi != Bound::Plus {
        return Err(fail("batch original root keyspace"));
    }
    eligible(w, &n, previous, true)?;
    let height = n.height;
    if !stage_leaves(w, root, previous, next)? {
        return Ok(root);
    }
    for h in 0..=height {
        plan(w, root, previous, h)?;
        let output = publish_level(w, h, root)?;
        if h == height {
            let (groups, id) = output.ok_or_else(|| fail("batch root result absent"))?;
            if id == root {
                return Ok(root);
            }
            return grow_root(w, h, groups, id);
        }
        if !stage_parents(w, root, previous, h + 1)? {
            return Ok(root);
        }
    }
    Err(fail("batch root not reached"))
}

#[cfg(test)]
mod leaf_candidate_tests {
    use super::*;

    fn batch_work<'a>(io: &'a mut Memory, tree: &Tree) -> Work<'a, Memory> {
        io.batch_clear().unwrap();
        Work { dir: Directory::new_batch(io, tree.directory.clone()).unwrap(),
            config: tree.config.clone(), keys: Keys::default(), cut: tree.latest_cut + 1,
            loaded: 0, read_nodes: None, originals: None }
    }

    fn install_originals(w: &mut Work<'_, Memory>, tree: &Tree) {
        w.originals = Some(Originals::new(
            w.config.clone(), tree.latest_cut, w.cut, tree.current_root));
    }

    fn assert_original_clock(cache: &Originals, wanted: &[u64]) {
        let mut forward = Vec::new();
        let mut next = cache.first;
        let mut before = None;
        while let Some(id) = next {
            assert!(forward.len() < cache.values.len(), "clock cycle");
            let entry = &cache.values[&id];
            assert_eq!(entry.before, before);
            before = Some(id);
            next = entry.after;
            forward.push(id);
        }
        assert_eq!(before, cache.last);
        assert_eq!(forward, wanted);
        assert_eq!(forward.len(), cache.values.len());
        let mut backward = Vec::new();
        let mut next = cache.last;
        let mut after = None;
        while let Some(id) = next {
            assert!(backward.len() < cache.values.len(), "reverse clock cycle");
            let entry = &cache.values[&id];
            assert_eq!(entry.after, after);
            after = Some(id);
            next = entry.before;
            backward.push(id);
        }
        assert_eq!(after, cache.first);
        assert_eq!(backward, wanted.iter().rev().copied().collect::<Vec<_>>());
        assert_eq!(cache.bytes, cache.values.values().map(|entry| entry.charge).sum::<usize>());
        assert!(cache.bytes <= cache.peak_bytes && cache.peak_bytes <= cache.max_bytes);
        assert!(cache.values.len() <= cache.peak_entries && cache.peak_entries <= cache.max_entries);
    }

    fn fixture() -> (Memory, Tree, Vec<Row>, [u64; 2]) {
        let rows: Vec<_> = (0..16)
            .map(|i| Row {
                term: 1,
                owner: format!("owner-{i:02}").into_bytes(),
                value: [1; 32],
            })
            .collect();
        let mut io = Memory::default();
        let tree = create_with_genesis(
            &mut io, Config { leaf_q: 2, branch_q: 2 }, &rows,
        ).unwrap();
        let root = decode(tree.current_root, &io.pages[&tree.current_root], &tree.config).unwrap();
        let Body::Branch(children) = root.body else { panic!("fixture must have two leaves") };
        assert_eq!(root.height, 1);
        assert_eq!(children.len(), 2);
        let middle = Bound::Key(Key {
            term: 1, owner: io.owner_ids[&key_hash(&rows[8].owner)],
        });
        assert_eq!((children[0].lo, children[0].hi), (Bound::Minus, middle));
        assert_eq!((children[1].lo, children[1].hi), (middle, Bound::Plus));
        let ids = [children[0].child, children[1].child];
        for id in ids {
            assert_eq!(decode(id, &io.pages[&id], &tree.config).unwrap().len(), 8);
        }
        io.metrics.clear();
        io.temporal_reads.clear();
        io.temporal_writes.clear();
        (io, tree, rows, ids)
    }

    fn changes(rows: &[Row], removed: &[usize], replaced: &[usize]) -> Vec<Change> {
        let mut changes: Vec<_> = removed.iter().map(|&i| Change {
            term: 1, owner: rows[i].owner.clone(), expected: Some([1; 32]), new: None,
        }).chain(replaced.iter().map(|&i| Change {
            term: 1, owner: rows[i].owner.clone(), expected: Some([1; 32]), new: Some([2; 32]),
        })).collect();
        changes.sort_by(|a, b| a.owner.cmp(&b.owner));
        changes
    }

    fn history(io: &mut Memory, tree: &Tree, rows: &[Row], changes: &[Change]) {
        assert_eq!(scan_at(io, tree, 0, 1, None, 100).unwrap().0.as_slice(), rows);
        let mut wanted: BTreeMap<_, _> = rows.iter()
            .map(|row| (row.owner.clone(), row.value)).collect();
        for change in changes {
            match change.new {
                Some(value) => { wanted.insert(change.owner.clone(), value); },
                None => { wanted.remove(&change.owner); },
            }
        }
        let wanted: Vec<_> = wanted.into_iter().map(|(owner, value)| Row { term: 1, owner, value }).collect();
        assert_eq!(scan_at(io, tree, 1, 1, None, 100).unwrap().0, wanted);
        assert!(io.batch.is_empty());
        assert!(io.temporal_writes.values().all(|&count| count == 1));
    }

    #[test]
    fn temporal_batch_ordered_navigation_preserves_canonical_fences_and_infinities() {
        let rows: Vec<_> = (0..64).map(|i| Row {
            term: 1, owner: format!("owner-{i:02}").into_bytes(), value: [1; 32],
        }).collect();
        let mut io = Memory::default();
        // Deliberately give canonical neighbors reverse numerical IDs.
        for row in rows.iter().rev() {
            io.retain_owner_key(key_hash(&row.owner), &row.owner).unwrap();
        }
        let tree = create_with_genesis(
            &mut io, Config { leaf_q: 2, branch_q: 2 }, &rows,
        ).unwrap();
        let root = decode(tree.current_root, &io.pages[&tree.current_root], &tree.config).unwrap();
        let Body::Branch(routers) = &root.body else { panic!("fixture needs routing"); };
        assert_eq!(root.height, 1);
        assert!(routers.len() > 2);
        let mut w = batch_work(&mut io, &tree);
        install_originals(&mut w, &tree);
        assert_eq!(locate(&mut w, tree.current_root, 0, 0, Bound::Minus, false).unwrap().id,
                   routers[0].child);
        assert!(locate(&mut w, tree.current_root, 0, 0, Bound::Minus, true).is_err());
        assert_eq!(locate(&mut w, tree.current_root, 0, 0, Bound::Plus, true).unwrap().id,
                   routers.last().unwrap().child);
        assert!(locate(&mut w, tree.current_root, 0, 0, Bound::Plus, false).is_err());
        for index in 1..routers.len() {
            let fence = routers[index].lo;
            assert_eq!(locate(&mut w, tree.current_root, 0, 0, fence, false).unwrap().id,
                       routers[index].child);
            assert_eq!(locate(&mut w, tree.current_root, 0, 0, fence, true).unwrap().id,
                       routers[index - 1].child);
        }
        for row in rows {
            let key = Key { term: row.term,
                owner: w.dir.raw_io().unwrap().owner_id(&key_hash(&row.owner)).unwrap() };
            let leaf = locate(&mut w, tree.current_root, 0, 0, Bound::Key(key), false).unwrap();
            assert!(w.bounds(leaf.lo, Bound::Key(key)).unwrap() != Ordering::Greater);
            assert_eq!(w.bounds(Bound::Key(key), leaf.hi).unwrap(), Ordering::Less);
        }
    }

    #[test]
    fn temporal_batch_ordered_leaf_lookup_preserves_versions_gaps_and_absence() {
        let (mut io, tree, _, _) = fixture();
        let mut ids = BTreeMap::new();
        for raw in [b"z".as_slice(), b"m", b"a", b"b", b"0"] {
            io.retain_owner_key(key_hash(raw), raw).unwrap();
            ids.insert(raw.to_vec(), io.owner_id(&key_hash(raw)).unwrap());
        }
        let key = |name: &[u8]| Key { term: 1, owner: ids[name] };
        let value = io.value_id(1, &[3; 32]).unwrap();
        let rows = vec![
            Leaf { key: key(b"a"), born: 0, end: 2, value },
            Leaf { key: key(b"a"), born: 2, end: 4, value },
            Leaf { key: key(b"a"), born: 6, end: INF, value },
            Leaf { key: key(b"m"), born: 3, end: 5, value },
        ];
        let node = Node { id: 99999, height: 0, lo: Bound::Minus, hi: Bound::Plus,
            born: 0, end: INF, body: Body::Leaf(rows.clone()) };
        let mut w = batch_work(&mut io, &tree);
        w.validate(&node).unwrap();
        for (cut, wanted) in [
            (0, Some(0)), (1, Some(0)), (2, Some(1)), (3, Some(1)),
            (4, None), (5, None), (6, Some(2)), (7, Some(2)),
        ] {
            w.cut = cut;
            assert_eq!(selected_leaf_index(&mut w, &rows, key(b"a")).unwrap(), wanted);
            let m = if (3..5).contains(&cut) { Some(3) } else { None };
            assert_eq!(selected_leaf_index(&mut w, &rows, key(b"m")).unwrap(), m);
            for name in [b"0".as_slice(), b"b", b"z"] {
                assert_eq!(selected_leaf_index(&mut w, &rows, key(name)).unwrap(), None);
            }
            assert_eq!(selected_leaf_index(&mut w, &rows,
                Key { term: 2, owner: key(b"a").owner }).unwrap(), None);
            assert_eq!(selected_leaf_index(&mut w, &[], key(b"a")).unwrap(), None);
        }
    }

    #[test]
    fn temporal_batch_ordered_navigation_still_validates_unselected_routing() {
        let (mut io, mut tree, rows, _) = fixture();
        let mut root = decode(tree.current_root, &io.pages[&tree.current_root], &tree.config).unwrap();
        let Body::Branch(routers) = &mut root.body else { unreachable!() };
        // Keep an authentic encoded body and directory binding, but introduce a
        // gap in the OTHER branch. Selecting the right branch must still fail.
        routers[0].hi = Bound::Key(Key {
            term: 1, owner: io.owner_ids[&key_hash(&rows[1].owner)],
        });
        let raw = encode(&root, &tree.config).unwrap();
        {
            let mut directory = Directory::new(&mut io, tree.directory.clone()).unwrap();
            pages::PageIo::put(&mut directory, root.id, raw).unwrap();
            tree.directory = directory.finish().unwrap();
        }
        let query = Bound::Key(Key {
            term: 1, owner: io.owner_ids[&key_hash(&rows[15].owner)],
        });
        let mut w = batch_work(&mut io, &tree);
        install_originals(&mut w, &tree);
        assert!(locate(&mut w, tree.current_root, 0, 0, query, false).unwrap_err()
            .contains("routing gap or overlap"));
    }

    #[test]
    fn temporal_batch_original_proof_reuses_shared_fixed_scope_only() {
        let (mut io, tree, _, ids) = fixture();
        let mut w = batch_work(&mut io, &tree);
        install_originals(&mut w, &tree);
        let root = original(&mut w, tree.current_root).unwrap();
        let routers = eligible(&mut w, &root, 0, true).unwrap();
        for _ in 0..8 {
            let reused = original(&mut w, tree.current_root).unwrap();
            assert!(Rc::ptr_eq(&root, &reused));
            let selected = eligible(&mut w, &reused, 0, true).unwrap();
            assert!(Rc::ptr_eq(&routers, &selected));
        }
        assert_eq!(w.dir.raw_io().unwrap().metrics["temporal_batch_original_decodes"], 1);
        assert_eq!(w.dir.raw_io().unwrap().metrics["temporal_batch_eligibility_validations"], 1);
        assert_eq!(w.dir.raw_io().unwrap().metrics["temporal_batch_original_cache_hits"], 8);
        assert_eq!(w.dir.raw_io().unwrap().metrics["temporal_batch_eligibility_cache_hits"], 8);
        assert!(eligible(&mut w, &root, 0, false).is_err());
        assert!(eligible(&mut w, &root, 1, true).is_err());
        assert!(eligible(&mut w, &Rc::new((*root).clone()), 0, true).is_err());
        assert!(locate(&mut w, ids[0], 0, 0, Bound::Minus, false).is_err());
        w.cut += 1;
        assert!(original(&mut w, tree.current_root).is_err());
        w.cut -= 1;
        w.config.leaf_q += 1;
        assert!(original(&mut w, tree.current_root).is_err());
    }

    #[test]
    fn temporal_batch_original_eviction_falls_back_to_precut_scratch() {
        let (mut io, tree, _, ids) = fixture();
        let mut w = batch_work(&mut io, &tree);
        install_originals(&mut w, &tree);
        w.originals.as_mut().unwrap().max_entries = 1;
        let root = original(&mut w, tree.current_root).unwrap();
        let leaf = original(&mut w, ids[0]).unwrap();
        let mut edited = (*leaf).clone();
        let Body::Leaf(rows) = &mut edited.body else { unreachable!() };
        rows[0].end = w.cut;
        w.save(&edited).unwrap();
        let root_again = original(&mut w, tree.current_root).unwrap();
        assert!(!Rc::ptr_eq(&root, &root_again));
        assert_eq!(*root, *root_again);
        let leaf_again = original(&mut w, ids[0]).unwrap();
        assert_eq!(*leaf, *leaf_again);
        assert_ne!(*leaf_again, w.load(ids[0]).unwrap());
        let cache = w.originals.as_ref().unwrap();
        assert!(cache.values.len() <= cache.max_entries && cache.bytes <= cache.max_bytes);
        assert_eq!(w.dir.raw_io().unwrap().metrics["temporal_batch_unique_original_nodes"], 2);
        assert_eq!(w.dir.raw_io().unwrap().metrics["temporal_batch_original_decodes"], 4);
        assert_eq!(w.dir.raw_io().unwrap().metrics["temporal_batch_original_cache_evictions"], 3);
        // An individually oversized entry is not retained; O remains readable.
        install_originals(&mut w, &tree);
        w.originals.as_mut().unwrap().max_bytes = 1;
        original(&mut w, tree.current_root).unwrap();
        assert!(w.originals.as_ref().unwrap().values.is_empty());
        assert_eq!(w.originals.as_ref().unwrap().bytes, 0);
    }

    #[test]
    fn temporal_batch_original_clock_keeps_reused_navigation() {
        let (mut io, tree, _, ids) = fixture();
        let mut w = batch_work(&mut io, &tree);
        install_originals(&mut w, &tree);
        w.originals.as_mut().unwrap().max_entries = 2;
        let root = original(&mut w, tree.current_root).unwrap();
        original(&mut w, ids[0]).unwrap();
        original(&mut w, tree.current_root).unwrap();
        original(&mut w, ids[1]).unwrap();
        let cache = w.originals.as_ref().unwrap();
        assert!(cache.values.contains_key(&tree.current_root));
        assert!(!cache.values.contains_key(&ids[0]));
        assert!(cache.bytes <= cache.max_bytes && cache.values.len() <= 2);
        assert!(Rc::ptr_eq(&root, &original(&mut w, tree.current_root).unwrap()));
    }

    #[test]
    fn temporal_batch_original_clock_replacement_and_all_used_cycle_stay_bounded() {
        let (io, tree, _, ids) = fixture();
        let nodes: Vec<_> = [tree.current_root, ids[0], ids[1]].into_iter()
            .map(|id| Rc::new(decode(id, &io.pages[&id], &tree.config).unwrap())).collect();
        let mut cache = Originals::new(tree.config.clone(), 0, 1, tree.current_root);
        cache.max_entries = 3;
        for node in &nodes { assert_eq!(cache.insert(Rc::clone(node), None), 0); }
        assert_original_clock(&cache, &[tree.current_root, ids[0], ids[1]]);
        let selected = Rc::new(Vec::new());
        // Eligibility attaches to the same immutable node; middle, tail and
        // head replacement must remove exactly one old set of links/charges.
        for (index, wanted) in [
            (1, vec![tree.current_root, ids[1], ids[0]]),
            (1, vec![tree.current_root, ids[1], ids[0]]),
            (0, vec![ids[1], ids[0], tree.current_root]),
        ] {
            assert_eq!(cache.insert(Rc::clone(&nodes[index]), Some(Rc::clone(&selected))), 0);
            assert!(Rc::ptr_eq(cache.selected(&nodes[index]).unwrap().as_ref().unwrap(), &selected));
            assert_original_clock(&cache, &wanted);
        }
        for node in &nodes { cache.node(node.id).unwrap(); }
        let mut extra = (*nodes[1]).clone();
        extra.id = 9999;
        assert_eq!(cache.insert(Rc::new(extra), None), 1);
        // All three got one second chance, then the original head is evicted.
        assert_original_clock(&cache, &[ids[0], tree.current_root, 9999]);
        let peak = cache.peak_bytes;
        cache.remove(tree.current_root);
        assert_original_clock(&cache, &[ids[0], 9999]);
        cache.remove(ids[0]);
        assert_original_clock(&cache, &[9999]);
        cache.node(9999).unwrap();
        let singleton = cache.node(9999).unwrap();
        cache.insert(Rc::clone(&singleton), None);
        assert_original_clock(&cache, &[9999]);
        cache.remove(9999);
        assert_original_clock(&cache, &[]);
        assert_eq!(cache.peak_bytes, peak);
        assert_eq!(cache.peak_entries, 3);
    }

    #[test]
    fn temporal_batch_original_byte_limit_and_oversized_upgrade_release_links() {
        let (io, tree, _, ids) = fixture();
        let nodes: Vec<_> = ids.into_iter()
            .map(|id| Rc::new(decode(id, &io.pages[&id], &tree.config).unwrap())).collect();
        let mut cache = Originals::new(tree.config.clone(), 0, 1, tree.current_root);
        cache.insert(Rc::clone(&nodes[0]), None);
        let one_entry = cache.bytes;
        cache.max_bytes = one_entry;
        cache.max_entries = 2;
        cache.node(ids[0]).unwrap();
        // Byte pressure must turn even a singleton clock, then evict it.
        assert_eq!(cache.insert(Rc::clone(&nodes[1]), None), 1);
        assert_original_clock(&cache, &[ids[1]]);
        assert_eq!(cache.bytes, one_entry);
        let selected = Rc::new(Vec::with_capacity(64));
        assert_eq!(cache.insert(Rc::clone(&nodes[1]), Some(selected)), 0);
        assert_original_clock(&cache, &[]);
        assert_eq!(cache.peak_bytes, one_entry);
        // Oversized admission did not leave a dangling link or disable later
        // caching. Limits are charged capacity, not allocator/RSS claims.
        cache.insert(Rc::clone(&nodes[0]), None);
        assert_original_clock(&cache, &[ids[0]]);
    }

    #[test]
    fn temporal_batch_original_charge_includes_spare_node_and_router_capacity() {
        let (io, tree, _, ids) = fixture();
        let mut node = decode(ids[0], &io.pages[&ids[0]], &tree.config).unwrap();
        let mut cache = Originals::new(tree.config.clone(), 0, 1, tree.current_root);
        cache.insert(Rc::new(node.clone()), None);
        let initial = cache.bytes;
        let Body::Leaf(cached_rows) = &cache.values[&ids[0]].node.body else { unreachable!() };
        let prior_capacity = cached_rows.capacity();
        let Body::Leaf(rows) = &mut node.body else { unreachable!() };
        // Spare allocation is retained memory even though neither the original
        // rows nor published bytes change. Compare actual capacities, not a
        // presumed allocator capacity or length-only estimate.
        rows.reserve_exact(64);
        let extra = (rows.capacity() - prior_capacity) * std::mem::size_of::<Leaf>();
        let node = Rc::new(node);
        cache.insert(Rc::clone(&node), None);
        assert_eq!(cache.bytes, initial + extra);
        let selected = Rc::new(Vec::<Router>::with_capacity(17));
        let router_charge = selected.capacity() * std::mem::size_of::<Router>()
            + std::mem::size_of::<Vec<Router>>() + 2 * std::mem::size_of::<usize>();
        cache.insert(node, Some(selected));
        assert_eq!(cache.bytes, initial + extra + router_charge);
        assert_original_clock(&cache, &[ids[0]]);
    }

    #[test]
    fn temporal_batch_original_evicted_scratch_corruption_is_not_cached_proof() {
        let (mut io, tree, _, ids) = fixture();
        let mut w = batch_work(&mut io, &tree);
        install_originals(&mut w, &tree);
        w.originals.as_mut().unwrap().max_entries = 1;
        let first = original(&mut w, ids[0]).unwrap();
        original(&mut w, ids[1]).unwrap();
        assert!(!w.originals.as_ref().unwrap().values.contains_key(&first.id));
        let key = id_key(first.id);
        let mut raw = w.dir.raw_io().unwrap().batch_get(&key).unwrap().unwrap();
        raw[0] ^= 1;
        w.dir.raw_io().unwrap().batch_put(&key, &raw).unwrap();
        assert!(original(&mut w, first.id).is_err());
        assert!(!w.originals.as_ref().unwrap().values.contains_key(&first.id));
        // A caller retaining the old Rc does not confer trust on reloaded O.
        assert_original_clock(w.originals.as_ref().unwrap(), &[ids[1]]);
    }

    #[test]
    fn temporal_batch_original_proof_never_validates_an_edited_candidate() {
        let (mut io, tree, _, ids) = fixture();
        let mut w = batch_work(&mut io, &tree);
        install_originals(&mut w, &tree);
        let leaf = original(&mut w, ids[0]).unwrap();
        eligible(&mut w, &leaf, 0, false).unwrap();
        let win = register_original(&mut w, &leaf).unwrap();
        let mut candidate = (*leaf).clone();
        let Body::Leaf(rows) = &mut candidate.body else { unreachable!() };
        rows[0].key.owner = OwnerId(9999);
        let raw = encode(&candidate, &w.config).unwrap();
        w.dir.raw_io().unwrap().batch_put(&leaf_candidate_key(leaf.id), &raw).unwrap();
        assert!(materialize_leaf_window(&mut w, win).is_err());
        assert!(w.save(&candidate).is_err());
    }

    #[test]
    fn temporal_batch_original_residency_drops_on_return_error_and_new_view() {
        let (mut io, tree, _, _) = fixture();
        {
            let mut w = batch_work(&mut io, &tree);
            assert_eq!(super::apply(&mut w, tree.current_root, 0,
                &mut |_| Ok(None)).unwrap(), tree.current_root);
            assert!(w.originals.is_none());
        }
        {
            let mut w = batch_work(&mut io, &tree);
            let result = super::apply(&mut w, tree.current_root, 0,
                &mut |_| Err(fail("injected input failure")));
            assert!(result.unwrap_err().contains("injected input failure"));
            assert!(w.originals.is_none());
        }
        // Neither the successful nor failed batch grants trust to a fresh view.
        io.pages.get_mut(&tree.current_root).unwrap()[0] ^= 1;
        let mut w = batch_work(&mut io, &tree);
        assert!(super::apply(&mut w, tree.current_root, 0, &mut |_| Ok(None)).is_err());
        assert!(w.originals.is_none());
    }

    #[test]
    fn temporal_batch_original_residency_metrics_are_terminal_batch_samples() {
        let (mut io, tree, _, _) = fixture();
        {
            let mut w = batch_work(&mut io, &tree);
            super::apply(&mut w, tree.current_root, 0, &mut |_| Ok(None)).unwrap();
            assert!(w.originals.is_none());
        }
        let first_peak = io.metrics["temporal_batch_original_cache_charged_peak_bytes_sum"];
        assert!(first_peak > 0 && first_peak <= ORIGINAL_CACHE_BYTES as u64);
        assert_eq!(io.metrics["temporal_batch_original_cache_samples"], 1);
        assert_eq!(io.metrics["temporal_batch_original_cache_peak_entries_sum"], 1);
        {
            let mut w = batch_work(&mut io, &tree);
            let error = super::apply(&mut w, tree.current_root, 0,
                &mut |_| Err(fail("terminal metrics preserve failure"))).unwrap_err();
            assert!(error.contains("terminal metrics preserve failure"));
            assert!(w.originals.is_none());
        }
        assert_eq!(io.metrics["temporal_batch_original_cache_samples"], 2);
        assert_eq!(io.metrics["temporal_batch_original_cache_charged_peak_bytes_sum"], 2 * first_peak);
        assert_eq!(io.metrics["temporal_batch_original_cache_peak_entries_sum"], 2);
        assert_eq!(io.metrics["temporal_batch_original_cache_byte_limit_sum"], 2 * ORIGINAL_CACHE_BYTES as u64);
        assert_eq!(io.metrics["temporal_batch_original_cache_entry_limit_sum"], 2 * ORIGINAL_CACHE_ENTRIES as u64);
    }

    #[test]
    fn temporal_batch_leaf_candidate_stable_boundary_history_and_noop() {
        let (mut io, tree, rows, ids) = fixture();
        // Eight originals plus two replacement versions equals exactly 5q.
        let changes = changes(&rows, &[], &[0, 1]);
        let next = crate::temporal::apply(&mut io, &tree, 1, &changes).unwrap();
        assert_eq!(next.current_root, tree.current_root);
        assert_eq!(next.roots_at_cut, tree.roots_at_cut);
        assert_eq!(decode(ids[0], &io.pages[&ids[0]], &tree.config).unwrap().len(), 10);
        assert_eq!(io.metrics.get("temporal_batch_leaf_candidate_fast_saves"), Some(&1));
        assert!(!io.metrics.contains_key("temporal_batch_leaf_entries_materialized"));
        assert!(!io.metrics.contains_key("temporal_batch_leaf_candidate_overflows"));
        history(&mut io, &next, &rows, &changes);
        let before = io.pages.clone();
        io.temporal_writes.clear();
        io.metrics.clear();
        let noop = Change { expected: Some([2; 32]), ..changes[0].clone() };
        let unchanged = crate::temporal::apply(&mut io, &next, 2, &[noop]).unwrap();
        assert_eq!(unchanged.latest_cut, 2);
        assert_eq!(io.pages, before);
        assert!(io.temporal_writes.is_empty());
        assert!(io.batch.is_empty());
    }

    #[test]
    fn temporal_batch_leaf_candidate_survives_both_neighbor_absorptions() {
        // Left underflow absorbs a pending-right candidate; right-edge
        // underflow absorbs an already-planned-left candidate via F/P.
        for (removed, replaced) in [
            ((1..8).collect::<Vec<_>>(), vec![9]),
            ((9..16).collect::<Vec<_>>(), vec![1]),
        ] {
            let (mut io, tree, rows, _) = fixture();
            let changes = changes(&rows, &removed, &replaced);
            let next = crate::temporal::apply(&mut io, &tree, 1, &changes).unwrap();
            assert_eq!(io.metrics.get("temporal_batch_leaf_candidates_staged"), Some(&2));
            assert_eq!(io.metrics.get("temporal_batch_leaf_candidates_materialized"), Some(&2));
            assert!(!io.metrics.contains_key("temporal_batch_leaf_candidate_fast_saves"));
            assert_eq!(io.metrics.get("temporal_batch_closed_original_pages"), Some(&2));
            history(&mut io, &next, &rows, &changes);
        }
    }

    #[test]
    fn temporal_batch_leaf_candidate_overflow_preserves_trigger_and_trailing_change() {
        let (mut io, tree, rows, ids) = fixture();
        // The third replacement crosses 5q. The fourth proves that switching
        // transport did not lose either the triggering or subsequent input.
        let changes = changes(&rows, &[], &[0, 1, 2, 3]);
        let next = crate::temporal::apply(&mut io, &tree, 1, &changes).unwrap();
        assert_eq!(io.metrics.get("temporal_batch_leaf_candidate_overflows"), Some(&1));
        assert_eq!(io.metrics.get("temporal_batch_leaf_entries_materialized"), Some(&10));
        assert!(!io.metrics.contains_key("temporal_batch_leaf_candidate_fast_saves"));
        assert_eq!(decode(ids[0], &io.pages[&ids[0]], &tree.config).unwrap().end, 1);
        history(&mut io, &next, &rows, &changes);
    }
}
