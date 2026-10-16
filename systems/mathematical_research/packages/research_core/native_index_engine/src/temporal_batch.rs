//! Whole-cut, bottom-up range editing. Scratch rows are operation-local transport;
//! authenticated original pages and published temporal pages retain their usual
//! codecs. Only a page, one output group and bounded navigation frames are held
//! in memory. Complete touched parent ranges are closed before the next level.
use super::*;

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
fn original<I: OwnerKeyIo + ?Sized>(w: &mut Work<'_, I>, id: u64) -> Result<Node> {
    count(w, "temporal_batch_original_decodes", 1)?;
    let key = id_key(id);
    if let Some(raw) = w.dir.raw_io()?.batch_get(&key)? {
        return decode(id, &raw, &w.config);
    }
    let (n, raw) = w.load_with_bytes(id)?;
    w.dir.raw_io()?.batch_put(&key, &raw)?;
    count(w, "temporal_batch_unique_original_nodes", 1)?;
    Ok(n)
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
            for byte in w.keys.get(w.dir.raw_io()?, k.owner)? {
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
    n: &Node,
    previous: u64,
    root: bool,
) -> Result<Vec<Router>> {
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
) -> Result<Node> {
    let mut n = original(w, root)?;
    loop {
        let selected = eligible(w, &n, previous, n.id == root)?;
        if n.height == height {
            return Ok(n);
        }
        if n.height < height {
            return Err(fail("batch navigation height"));
        }
        let mut chosen = None;
        for r in selected {
            let low = w.bounds(r.lo, bound)?;
            let high = w.bounds(bound, r.hi)?;
            let owns = if left {
                low == Ordering::Less && high != Ordering::Greater
            } else {
                low != Ordering::Greater && high == Ordering::Less
            };
            if owns {
                chosen = Some(r);
                break;
            }
        }
        let r = chosen.ok_or_else(|| fail("batch navigation lost fence"))?;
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
        w.close_or_retire(n)?;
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
            let mut n = original(w, id)?;
            let candidate = if h == 0 {
                take_leaf_candidate(w, &n)?
            } else {
                None
            };
            let candidate_used = candidate.is_some();
            if let Some(candidate) = candidate {
                n = candidate;
            } else {
                let mut cursor = Entries::new(w, h, win.lo, win.hi)?;
                let mut entries = Vec::with_capacity(win.physical as usize);
                while let Some(entry) = cursor.next(w, false)? {
                    entries.push(entry);
                }
                n.body = body(entries, h)?;
            }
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
            let mut selected = None;
            for r in rows {
                if r.born <= w.cut && w.cut < r.end && w.cmp(r.key, key)? == Ordering::Equal {
                    selected = Some(r);
                    break;
                }
            }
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
