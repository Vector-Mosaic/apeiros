//! Offline, level-wise lifetime sweep. No ordinary Store saves or temporal::apply.
//!
//! The active epoch relation, same-cut rows, repair windows and carry stream all
//! live in the durable ordered workspace. A step handles one row/epoch/page;
//! there is no whole-cut or whole-frontier Vec. Intermediate same-cut state is
//! construction-only and must never be returned as a readable Tree.
use crate::temporal_codec::{
    self as codec, Body, Bound, Config, Key, Leaf, Node, OPEN_END, OwnerId, Router, ValueId,
};
use crate::{
    bulk_assembly::{self as work, BulkIo, Result},
    ordinary_bulk, pages,
};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

pub trait TemporalIo: BulkIo {
    fn owner_bytes(&mut self, id: OwnerId) -> Result<Vec<u8>>;
    fn validate_term(&mut self, term: u64) -> Result<()>;
    fn validate_value(&mut self, term: u64, value: ValueId) -> Result<()>;
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub enum Entry {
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
    fn hi(&self) -> Option<Bound> {
        match self {
            Self::Leaf(_) => None,
            Self::Router(r) => Some(r.hi),
        }
    }
    fn born(&self) -> u64 {
        match self {
            Self::Leaf(r) => r.born,
            Self::Router(r) => r.born,
        }
    }
    fn end(&self) -> u64 {
        match self {
            Self::Leaf(r) => r.end,
            Self::Router(r) => r.end,
        }
    }
    fn live(&self, cut: u64) -> bool {
        self.born() <= cut && cut < self.end()
    }
    fn clip(&mut self, born: u64, end: u64) {
        match self {
            Self::Leaf(r) => {
                r.born = r.born.max(born);
                r.end = r.end.min(end);
            }
            Self::Router(r) => {
                r.born = r.born.max(born);
                r.end = r.end.min(end);
            }
        }
    }
    fn same_target(&self, other: &Self) -> bool {
        match (self, other) {
            (Self::Leaf(a), Self::Leaf(b)) => {
                a.key == b.key && a.value == b.value && a.end == b.end
            }
            (Self::Router(a), Self::Router(b)) => {
                a.lo == b.lo && a.hi == b.hi && a.child == b.child && a.end == b.end
            }
            _ => false,
        }
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Event {
    cut: u64,
    start: bool,
    entry: Entry,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Epoch {
    id: u64,
    height: u8,
    lo: Bound,
    hi: Bound,
    born: u64,
    physical: u64,
    live: u64,
    required_hi: Bound,
}
impl Epoch {
    fn full(&self) -> bool {
        self.lo == Bound::Minus && self.hi == Bound::Plus
    }
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Window {
    lo: Bound,
    hi: Bound,
    required_hi: Bound,
    live: u64,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Closing {
    epoch: Epoch,
    after: Option<Vec<u8>>,
    old: Vec<Entry>,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Packing {
    groups: u64,
    group: u64,
    total: u64,
    consumed: u64,
    after: Option<Vec<u8>>,
    pending: Vec<Entry>,
    lo: Bound,
    next: Option<Entry>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum Phase {
    Begin,
    Events,
    Repair,
    Expand,
    Close,
    Pack,
    SealLevel,
    Directory,
    Roots,
    Done,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Cursor {
    pub config: Config,
    pub latest_cut: u64,
    pub height: u8,
    pub phase: Phase,
    cut: u64,
    input_after: Option<Vec<u8>>,
    exhausted: bool,
    window: Option<Window>,
    closing: Option<Closing>,
    packing: Option<Packing>,
    sealing: bool,
    pub events: u64,
    pub rows: u64,
    // Diagnostic work counters share the authoritative cursor transaction but
    // never drive construction. An older compatible payload has unknown prior
    // work, not a fabricated zero; overflow likewise leaves the count unknown.
    #[serde(default)]
    repair_epochs_checked: Option<u64>,
    #[serde(default)]
    expanded_epochs: Option<u64>,
    pub emitted_pages: u64,
    pub root_runs: u64,
    pub parent_intervals: u64,
    root_check_after: Option<Vec<u8>>,
    root_check_end: u64,
    root_runs_checked: u64,
    current_root: u64,
    directory: Option<ordinary_bulk::OrdinaryCursor>,
    roots: Option<ordinary_bulk::OrdinaryCursor>,
    pub tree: Option<crate::temporal::Tree>,
}
impl Cursor {
    pub fn new(config: Config, latest_cut: u64) -> Result<Self> {
        config.check()?;
        if latest_cut == OPEN_END {
            return Err("bulk horizon equals open end".into());
        }
        Ok(Self {
            config,
            latest_cut,
            height: 0,
            phase: Phase::Begin,
            cut: 0,
            input_after: None,
            exhausted: false,
            window: None,
            closing: None,
            packing: None,
            sealing: false,
            events: 0,
            rows: 0,
            repair_epochs_checked: Some(0),
            expanded_epochs: Some(0),
            emitted_pages: 0,
            root_runs: 0,
            parent_intervals: 0,
            root_check_after: None,
            root_check_end: 0,
            root_runs_checked: 0,
            current_root: 0,
            directory: None,
            roots: None,
            tree: None,
        })
    }

    /// Packing and finalization belong to the enclosing operation too: carry
    /// consumption and directory/root assembly advance without emitting pages.
    pub fn progress(&self) -> serde_json::Value {
        serde_json::json!({
            "phase":self.phase,"complete":self.phase == Phase::Done,
            "height":self.height,"cut":self.cut,
            "events":self.events,"rows":self.rows,"pages":self.emitted_pages,
            "repair_epochs_checked":self.repair_epochs_checked,
            "expanded_epochs":self.expanded_epochs,
            "sealing":self.sealing,"event_input_exhausted":self.exhausted,
            // These are current local extents/occupancy, not remaining work.
            // Closing.old excludes same-cut carry rows and is NOT consumed.
            "closing":self.closing.as_ref().map(|c| serde_json::json!({
                "physical_rows":c.epoch.physical,"live_rows":c.epoch.live
            })),
            "window":self.window.as_ref().map(|w| serde_json::json!({"live_rows":w.live})),
            "root_runs":self.root_runs,"root_runs_checked":self.root_runs_checked,
            "parent_intervals":self.parent_intervals,
            "packing":self.packing.as_ref().map(|p| serde_json::json!({
                "consumed":p.consumed,"total":p.total,
                "groups_completed":p.group,"groups_total":p.groups
            })),
            "directory":self.directory.as_ref().map(|c| c.progress()),
            "roots":self.roots.as_ref().map(|c| c.progress()),"tree":self.tree
        })
    }
}

fn prefix(tag: u8, height: u8) -> Vec<u8> {
    vec![tag, height]
}

fn event_key<I: TemporalIo + ?Sized>(io: &mut I, height: u8, event: &Event) -> Result<Vec<u8>> {
    let mut key = prefix(b'E', height);
    key.extend(event.cut.to_be_bytes());
    key.push(u8::from(event.start));
    key.extend(order(io, event.entry.lo())?);
    Ok(key)
}

/// A refill is a continuation, not a new sorted run. Inspect the queue minimum
/// rather than seeking past the cursor, so malformed/replayed earlier keys
/// cannot become invisible and allow a premature EOF/seal.
fn next_event<I: TemporalIo + ?Sized>(io: &mut I, c: &Cursor) -> Result<Option<(Vec<u8>, Event)>> {
    let Some((key, raw)) = io.next_work(&prefix(b'E', c.height), None)? else {
        return Ok(None);
    };
    if c.input_after.as_ref().is_some_and(|prior| &key <= prior) {
        return Err("bulk event refill regressed or repeated a consumed key".into());
    }
    let event: Event = work::decode(&raw)?;
    if key != event_key(io, c.height, &event)?
        || event.cut
            != if event.start {
                event.entry.born()
            } else {
                event.entry.end()
            }
        || event.entry.born() >= event.entry.end()
        || event.entry.born() > c.latest_cut
        || (event.entry.end() != OPEN_END && event.entry.end() > c.latest_cut)
        || event.cut < c.cut
        || event.cut > c.latest_cut
    {
        return Err("bulk event key/payload/lifetime mismatch".into());
    }
    match &event.entry {
        Entry::Leaf(row) if c.height == 0 => io.validate_value(row.key.term, row.value)?,
        Entry::Router(row)
            if c.height > 0 && row.child != 0 && compare(io, row.lo, row.hi)?.is_lt() => {}
        _ => return Err("bulk event role/rectangle mismatch".into()),
    }
    Ok(Some((key, event)))
}
fn id_prefix(tag: u8, id: u64) -> Vec<u8> {
    let mut k = vec![tag];
    k.extend(id.to_be_bytes());
    k
}
/// Prefix-free canonical byte ordering, independent of physical ID allocation.
fn order<I: TemporalIo + ?Sized>(io: &mut I, b: Bound) -> Result<Vec<u8>> {
    let mut out = Vec::new();
    match b {
        Bound::Minus => out.push(0),
        Bound::Plus => out.push(2),
        Bound::Key(k) => {
            io.validate_term(k.term)?;
            let raw = io.owner_bytes(k.owner)?;
            if raw.len() > codec::MAX_OWNER_BYTES {
                return Err("bulk owner exceeds shared codec envelope".into());
            }
            out.push(1);
            out.extend(k.term.to_be_bytes());
            for b in raw {
                out.push((b >> 4) + 1);
                out.push((b & 15) + 1);
            }
            out.push(0);
        }
    }
    Ok(out)
}
fn compare<I: TemporalIo + ?Sized>(io: &mut I, a: Bound, b: Bound) -> Result<std::cmp::Ordering> {
    Ok(order(io, a)?.cmp(&order(io, b)?))
}
fn located<I: TemporalIo + ?Sized>(io: &mut I, height: u8, b: Bound) -> Result<Vec<u8>> {
    let mut k = prefix(b'F', height);
    k.extend(order(io, b)?);
    Ok(k)
}
fn dirty<I: TemporalIo + ?Sized>(io: &mut I, height: u8, b: Bound) -> Result<Vec<u8>> {
    let mut k = prefix(b'D', height);
    k.extend(order(io, b)?);
    Ok(k)
}
fn row_prefix<I: TemporalIo + ?Sized>(io: &mut I, id: u64, b: Bound) -> Result<Vec<u8>> {
    let mut k = id_prefix(b'R', id);
    k.extend(order(io, b)?);
    Ok(k)
}
fn row_key<I: TemporalIo + ?Sized>(io: &mut I, id: u64, r: &Entry) -> Result<Vec<u8>> {
    let mut k = row_prefix(io, id, r.lo())?;
    k.extend(r.born().to_be_bytes());
    Ok(k)
}
fn spool_key<I: TemporalIo + ?Sized>(io: &mut I, r: &Entry) -> Result<Vec<u8>> {
    let mut k = vec![b'W'];
    k.extend(order(io, r.lo())?);
    Ok(k)
}
fn find<I: TemporalIo + ?Sized>(io: &mut I, height: u8, b: Bound) -> Result<Option<Epoch>> {
    let key = located(io, height, b)?;
    if let Some(raw) = io.get_work(&key)? {
        return Ok(Some(work::decode(&raw)?));
    }
    io.prev_work(&prefix(b'F', height), Some(&key))?
        .map(|(_, raw)| work::decode(&raw))
        .transpose()
}
fn save_epoch<I: TemporalIo + ?Sized>(io: &mut I, n: &Epoch) -> Result<()> {
    let k = located(io, n.height, n.lo)?;
    work::store(io, &k, n)
}
fn mark<I: TemporalIo + ?Sized>(io: &mut I, n: &Epoch) -> Result<()> {
    let k = dirty(io, n.height, n.lo)?;
    work::store(io, &k, &n.lo)
}
fn new_epoch<I: TemporalIo + ?Sized>(
    io: &mut I,
    c: &Cursor,
    lo: Bound,
    hi: Bound,
) -> Result<Epoch> {
    Ok(Epoch {
        id: io.allocate()?,
        height: c.height,
        lo,
        hi,
        born: c.cut,
        physical: 0,
        live: 0,
        required_hi: hi,
    })
}

/// Ingest an already authenticated maximal interval. Inputs are immutable;
/// duplicate identities are errors, not last-writer-wins. Open intervals do not
/// manufacture an end event at the frozen horizon.
fn ingest<I: TemporalIo + ?Sized>(
    io: &mut I,
    height: u8,
    entry: Entry,
    horizon: u64,
) -> Result<()> {
    if height > codec::MAX_HEIGHT
        || entry.born() >= entry.end()
        || entry.born() > horizon
        || (entry.end() != OPEN_END && entry.end() > horizon)
    {
        return Err("bulk interval lifetime/horizon mismatch".into());
    }
    match &entry {
        Entry::Leaf(r) if height == 0 => {
            io.validate_value(r.key.term, r.value)?;
        }
        Entry::Router(r) if height > 0 && r.child != 0 && compare(io, r.lo, r.hi)?.is_lt() => {}
        _ => return Err("bulk interval role/rectangle mismatch".into()),
    }
    for (cut, start) in [(entry.born(), true), (entry.end(), false)] {
        if cut == OPEN_END {
            continue;
        }
        let event = Event {
            cut,
            start,
            entry: entry.clone(),
        };
        let k = event_key(io, height, &event)?;
        io.emit_stream(&prefix(b'E', height), &k[2..], &work::encode(&event)?)?;
    }
    Ok(())
}

pub fn ingest_leaf<I: TemporalIo + ?Sized>(io: &mut I, leaf: Leaf, horizon: u64) -> Result<()> {
    ingest(io, 0, Entry::Leaf(leaf), horizon)
}

fn apply_event<I: TemporalIo + ?Sized>(io: &mut I, c: &mut Cursor, e: Event) -> Result<()> {
    let mut n = match find(io, c.height, e.entry.lo())? {
        Some(n) => n,
        None => {
            let n = new_epoch(io, c, Bound::Minus, Bound::Plus)?;
            save_epoch(io, &n)?;
            n
        }
    };
    if !compare(io, e.entry.lo(), n.hi)?.is_lt() {
        return Err("bulk event escaped frontier coverage".into());
    }
    let kp = row_prefix(io, n.id, e.entry.lo())?;
    let previous = io
        .prev_work(&kp, None)?
        .map(|(_, raw)| work::decode::<Entry>(&raw))
        .transpose()?;
    if e.start {
        if previous.as_ref().is_some_and(|p| p.end() > e.cut) {
            return Err("overlapping bulk source intervals".into());
        }
        let k = row_key(io, n.id, &e.entry)?;
        work::insert(io, &k, &e.entry)?;
        n.physical = n.physical.checked_add(1).ok_or("bulk physical overflow")?;
        n.live = n.live.checked_add(1).ok_or("bulk live overflow")?;
        if let Some(hi) = e.entry.hi() {
            if compare(io, hi, n.required_hi)?.is_gt() {
                n.required_hi = hi;
            }
        }
    } else {
        let p = previous.ok_or("bulk ending interval absent")?;
        if p.end() != e.cut || !p.same_target(&e.entry) {
            return Err("bulk end preimage mismatch".into());
        }
        n.live = n.live.checked_sub(1).ok_or("bulk live underflow")?;
    }
    save_epoch(io, &n)?;
    mark(io, &n)?;
    c.events = c.events.checked_add(1).ok_or("bulk event count overflow")?;
    Ok(())
}

fn valid<I: TemporalIo + ?Sized>(io: &mut I, c: &Cursor, n: &Epoch) -> Result<bool> {
    let q = c.config.q(c.height) as u64;
    Ok(n.physical <= 5 * q
        && (n.live >= q || n.full())
        && !compare(io, n.required_hi, n.hi)?.is_gt()
        && !(c.height > 0 && n.full() && n.live < 2))
}
fn expand<I: TemporalIo + ?Sized>(io: &mut I, c: &mut Cursor) -> Result<()> {
    let mut w = c.window.take().ok_or("bulk repair window absent")?;
    let q = c.config.q(c.height) as u64;
    let need_right = compare(io, w.required_hi, w.hi)?.is_gt();
    if !need_right && (w.live >= 2 * q - 1 || (w.lo == Bound::Minus && w.hi == Bound::Plus)) {
        if c.height > 0 && w.live == 1 {
            return Err("bulk branch would become unary root".into());
        }
        c.window = Some(w);
        c.phase = Phase::Close;
        return Ok(());
    }
    let n = if w.hi != Bound::Plus {
        let k = located(io, c.height, w.hi)?;
        work::load::<Epoch, _>(io, &k)?
    } else {
        let k = located(io, c.height, w.lo)?;
        let (_, raw) = io
            .prev_work(&prefix(b'F', c.height), Some(&k))?
            .ok_or("bulk repair predecessor absent")?;
        work::decode(&raw)?
    };
    if n.lo == w.hi {
        w.hi = n.hi;
    } else if n.hi == w.lo {
        w.lo = n.lo;
    } else {
        return Err("bulk neighbor gap/overlap".into());
    }
    w.live = w
        .live
        .checked_add(n.live)
        .ok_or("bulk repair count overflow")?;
    if compare(io, n.required_hi, w.required_hi)?.is_gt() {
        w.required_hi = n.required_hi;
    }
    c.window = Some(w);
    // One adjacent epoch was actually included, not merely a phase transition.
    c.expanded_epochs = c.expanded_epochs.and_then(|n| n.checked_add(1));
    Ok(())
}

fn body(height: u8, entries: Vec<Entry>) -> Result<Body> {
    if height == 0 {
        Ok(Body::Leaf(
            entries
                .into_iter()
                .map(|e| match e {
                    Entry::Leaf(r) => Ok(r),
                    _ => Err("bulk leaf role mismatch".into()),
                })
                .collect::<Result<_>>()?,
        ))
    } else {
        Ok(Body::Branch(
            entries
                .into_iter()
                .map(|e| match e {
                    Entry::Router(r) => Ok(r),
                    _ => Err("bulk branch role mismatch".into()),
                })
                .collect::<Result<_>>()?,
        ))
    }
}

/// Validate with bounded authenticated dictionaries before sharing the codec.
/// The closures borrow separate bounded maps because three simultaneous mutable
/// borrows of the SQLite-backed IO would otherwise be unsound.
fn encode_node<I: TemporalIo + ?Sized>(io: &mut I, n: &Node, config: &Config) -> Result<Vec<u8>> {
    let mut owners = std::collections::BTreeMap::new();
    let mut terms = std::collections::BTreeSet::new();
    let mut values = std::collections::BTreeSet::new();
    let mut bounds = vec![n.lo, n.hi];
    match &n.body {
        Body::Leaf(rows) => {
            for r in rows {
                bounds.push(Bound::Key(r.key));
                io.validate_value(r.key.term, r.value)?;
                values.insert((r.key.term, r.value));
            }
        }
        Body::Branch(rows) => {
            for r in rows {
                bounds.push(r.lo);
                bounds.push(r.hi);
            }
        }
    }
    for b in bounds {
        if let Bound::Key(k) = b {
            io.validate_term(k.term)?;
            terms.insert(k.term);
            if !owners.contains_key(&k.owner) {
                let raw = io.owner_bytes(k.owner)?;
                if raw.len() > codec::MAX_OWNER_BYTES {
                    return Err("bulk owner exceeds shared codec envelope".into());
                }
                owners.insert(k.owner, raw);
            }
        }
    }
    codec::validate_node(
        n,
        config,
        &mut |id| {
            owners
                .get(&id)
                .cloned()
                .ok_or("bulk authenticated owner absent".into())
        },
        &mut |term| {
            if terms.contains(&term) {
                Ok(())
            } else {
                Err("bulk authenticated term absent".into())
            }
        },
        &mut |term, id| {
            if values.contains(&(term, id)) {
                Ok(())
            } else {
                Err("bulk authenticated value absent".into())
            }
        },
    )?;
    codec::encode(n, config)
}
fn emit<I: TemporalIo + ?Sized>(io: &mut I, c: &mut Cursor, n: Node) -> Result<()> {
    if n.born == n.end {
        return Ok(());
    }
    let raw = encode_node(io, &n, &c.config)?;
    let mut h = Sha256::new();
    h.update(b"rhx.temporal-stable-page-directory.v1\0");
    h.update(n.id.to_be_bytes());
    h.update(&raw);
    let digest: Vec<u8> = h.finalize().to_vec();
    io.put(n.id, raw)?;
    let key = n.id.to_be_bytes().to_vec();
    let mut stored = vec![b'P'];
    stored.extend(&key);
    io.emit_stream(b"P", &stored[1..], &work::encode(&(key, digest))?)?;
    if n.lo == Bound::Minus && n.hi == Bound::Plus {
        let mut key = vec![b'T'];
        key.extend(n.born.to_be_bytes());
        io.emit_stream(b"T", &key[1..], &work::encode(&(n.born, n.end, n.id))?)?;
        c.root_runs += 1;
    } else {
        let next = c
            .height
            .checked_add(1)
            .filter(|h| *h <= codec::MAX_HEIGHT)
            .ok_or("bulk temporal height exceeded")?;
        ingest(
            io,
            next,
            Entry::Router(Router {
                lo: n.lo,
                hi: n.hi,
                born: n.born,
                end: n.end,
                child: n.id,
            }),
            c.latest_cut,
        )?;
        c.parent_intervals += 1;
    }
    c.emitted_pages += 1;
    Ok(())
}

fn close_step<I: TemporalIo + ?Sized>(io: &mut I, c: &mut Cursor) -> Result<()> {
    let w = c.window.clone().ok_or("bulk close window absent")?;
    if c.closing.is_none() {
        let k = located(io, c.height, w.lo)?;
        let next = if let Some(raw) = io.get_work(&k)? {
            Some((k, raw))
        } else {
            io.next_work(&prefix(b'F', c.height), Some(&k))?
        };
        match next {
            Some((_, raw)) => {
                let epoch: Epoch = work::decode(&raw)?;
                if compare(io, epoch.lo, w.hi)?.is_lt() {
                    c.closing = Some(Closing {
                        epoch,
                        after: None,
                        old: Vec::new(),
                    });
                    return Ok(());
                }
            }
            None => {}
        }
        if c.sealing {
            c.window = None;
            c.phase = Phase::SealLevel;
            return Ok(());
        }
        let groups = if w.live == 0 {
            0
        } else {
            w.live.div_ceil(4 * c.config.q(c.height) as u64)
        };
        c.packing = Some(Packing {
            groups,
            group: 0,
            total: w.live,
            consumed: 0,
            after: None,
            pending: Vec::new(),
            lo: w.lo,
            next: None,
        });
        c.phase = Phase::Pack;
        return Ok(());
    }
    let mut state = c.closing.take().ok_or("bulk closing state absent")?;
    let p = id_prefix(b'R', state.epoch.id);
    if let Some((key, raw)) = io.next_work(&p, state.after.as_deref())? {
        let row: Entry = work::decode(&raw)?;
        if c.sealing || row.born() < c.cut {
            let mut old = row.clone();
            if !c.sealing {
                old.clip(state.epoch.born, c.cut);
            }
            if old.born() < old.end() {
                state.old.push(old);
            }
            if state.old.len() > 5 * c.config.q(c.height) {
                return Err("bulk closed epoch exceeded validated prior capacity".into());
            }
        }
        if !c.sealing && row.live(c.cut) {
            let mut carry = row.clone();
            carry.clip(c.cut, OPEN_END);
            let k = spool_key(io, &carry)?;
            work::insert(io, &k, &carry)?;
        }
        // Removal is safe only with the copied old/carry row and updated cursor
        // in this very transaction; no completed page/result is removed.
        io.remove_work(&key)?;
        state.after = Some(key);
        c.rows += 1;
        c.closing = Some(state);
        return Ok(());
    }
    let end = if c.sealing { OPEN_END } else { c.cut };
    if state.epoch.born < end {
        let n = Node {
            id: state.epoch.id,
            height: c.height,
            lo: state.epoch.lo,
            hi: state.epoch.hi,
            born: state.epoch.born,
            end,
            body: body(c.height, state.old)?,
        };
        emit(io, c, n)?;
    }
    let k = located(io, c.height, state.epoch.lo)?;
    io.remove_work(&k)?;
    let k = dirty(io, c.height, state.epoch.lo)?;
    io.remove_work(&k)?;
    Ok(())
}

fn pack_step<I: TemporalIo + ?Sized>(io: &mut I, c: &mut Cursor) -> Result<()> {
    let w = c.window.clone().ok_or("bulk pack window absent")?;
    let mut p = c.packing.take().ok_or("bulk packing state absent")?;
    if p.groups == 0 {
        if c.height == 0 {
            if w.lo != Bound::Minus || w.hi != Bound::Plus {
                return Err("empty non-root leaf window".into());
            }
            let n = new_epoch(io, c, w.lo, w.hi)?;
            save_epoch(io, &n)?;
        }
        if io.next_work(b"W", None)?.is_some() {
            return Err("zero-count carry stream nonempty".into());
        }
        c.window = None;
        c.phase = Phase::Repair;
        return Ok(());
    }
    let wanted = p.total / p.groups + u64::from(p.group < p.total % p.groups);
    if p.pending.len() < (wanted as usize) {
        let row = if let Some(row) = p.next.take() {
            row
        } else {
            let (key, raw) = io
                .next_work(b"W", p.after.as_deref())?
                .ok_or("bulk carry stream ended early")?;
            let row = work::decode(&raw)?;
            io.remove_work(&key)?;
            p.after = Some(key);
            row
        };
        p.pending.push(row);
        p.consumed += 1;
        c.packing = Some(p);
        return Ok(());
    }
    let hi = if p.group + 1 == p.groups {
        w.hi
    } else {
        let (key, raw) = io
            .next_work(b"W", p.after.as_deref())?
            .ok_or("bulk carry fence absent")?;
        let row: Entry = work::decode(&raw)?;
        io.remove_work(&key)?;
        p.after = Some(key);
        let lo = row.lo();
        p.next = Some(row);
        lo
    };
    let mut n = new_epoch(io, c, p.lo, hi)?;
    n.physical = p.pending.len() as u64;
    n.live = n.physical;
    if !n.full() && n.live < c.config.q(c.height) as u64 {
        return Err("bulk partition live density".into());
    }
    let mut edge = p.lo;
    for row in &p.pending {
        if !row.live(c.cut) {
            return Err("bulk carry is not live".into());
        }
        if let Entry::Router(r) = row {
            if r.lo != edge {
                return Err("bulk child coverage gap/overlap".into());
            }
            edge = r.hi;
        }
        let k = row_key(io, n.id, row)?;
        work::insert(io, &k, row)?;
    }
    if c.height > 0 && edge != hi {
        return Err("bulk child coverage tail gap".into());
    }
    save_epoch(io, &n)?;
    p.pending.clear();
    p.lo = hi;
    p.group += 1;
    if p.group == p.groups {
        if p.consumed != p.total || p.next.is_some() || io.next_work(b"W", None)?.is_some() {
            return Err("bulk carry count differs from frontier".into());
        }
        c.window = None;
        c.phase = Phase::Repair;
    } else {
        c.packing = Some(p);
    }
    Ok(())
}

/// One bounded unit. Persist the successor cursor with every write before the
/// caller commits. Resume must use the identical bound config/code/input.
pub fn step<I: TemporalIo + ?Sized>(io: &mut I, c: &mut Cursor) -> Result<bool> {
    if io.canceled() {
        return Ok(c.phase == Phase::Done);
    }
    match c.phase {
        Phase::Begin => {
            if io.next_work(&prefix(b'F', c.height), None)?.is_some() {
                return Err("bulk frontier already exists at initialization".into());
            }
            if c.height == 0 {
                let n = new_epoch(io, c, Bound::Minus, Bound::Plus)?;
                save_epoch(io, &n)?;
            }
            c.phase = Phase::Events;
        }
        Phase::Events => {
            if let Some((key, event)) = next_event(io, c)? {
                if event.cut != c.cut {
                    c.phase = Phase::Repair;
                } else {
                    apply_event(io, c, event)?;
                    io.remove_work(&key)?;
                    c.input_after = Some(key);
                }
            } else if io.stream_finished(&prefix(b'E', c.height))? {
                c.exhausted = true;
                c.phase = Phase::Repair;
            } else {
                io.request_input(&prefix(b'E', c.height));
            }
        }
        Phase::Repair => {
            if let Some((key, raw)) = io.next_work(&prefix(b'D', c.height), None)? {
                let lo: Bound = work::decode(&raw)?;
                let fk = located(io, c.height, lo)?;
                if let Some(raw) = io.get_work(&fk)? {
                    let n: Epoch = work::decode(&raw)?;
                    if valid(io, c, &n)? {
                        io.remove_work(&key)?;
                    } else {
                        c.window = Some(Window {
                            lo: n.lo,
                            hi: n.hi,
                            required_hi: n.required_hi,
                            live: n.live,
                        });
                        c.phase = Phase::Expand;
                    }
                } else {
                    return Err("bulk dirty frontier missing".into());
                }
                // One dirty epoch was assessed. The invalid-epoch branch has
                // saved its repair window; a valid epoch has been unmarked.
                c.repair_epochs_checked = c.repair_epochs_checked.and_then(|n| n.checked_add(1));
            } else if c.exhausted {
                c.sealing = true;
                c.phase = Phase::SealLevel;
            } else {
                let (_, event) = next_event(io, c)?.ok_or("bulk pending boundary absent")?;
                c.cut = event.cut;
                c.phase = Phase::Events;
            }
        }
        Phase::Expand => expand(io, c)?,
        Phase::Close => close_step(io, c)?,
        Phase::Pack => pack_step(io, c)?,
        Phase::SealLevel => {
            if let Some((_, raw)) = io.next_work(&prefix(b'F', c.height), None)? {
                let n: Epoch = work::decode(&raw)?;
                c.window = Some(Window {
                    lo: n.lo,
                    hi: n.hi,
                    required_hi: n.hi,
                    live: n.live,
                });
                c.phase = Phase::Close;
            } else if c.parent_intervals > 0 {
                io.finish_stream(&prefix(b'E', c.height + 1))?;
                c.height += 1;
                c.cut = 0;
                c.input_after = None;
                c.exhausted = false;
                c.sealing = false;
                c.parent_intervals = 0;
                c.phase = Phase::Begin;
            } else {
                io.finish_stream(b"P")?;
                io.finish_stream(b"T")?;
                c.directory = Some(ordinary_bulk::OrdinaryCursor::new(vec![b'P'], vec![b'X']));
                c.phase = Phase::Directory;
            }
        }
        Phase::Directory => {
            let state = c.directory.as_mut().ok_or("bulk directory state absent")?;
            if ordinary_bulk::step(io, state)? {
                c.phase = Phase::Roots;
            }
        }
        Phase::Roots => {
            if c.roots.is_none() {
                if let Some((key, raw)) = io.next_work(b"T", None)? {
                    if c.root_check_after
                        .as_ref()
                        .is_some_and(|prior| &key <= prior)
                    {
                        return Err(
                            "bulk root-run refill regressed or repeated a consumed key".into()
                        );
                    }
                    let (born, end, id): (u64, u64, u64) = work::decode(&raw)?;
                    let mut expected_key = vec![b'T'];
                    expected_key.extend(born.to_be_bytes());
                    if key != expected_key {
                        return Err("bulk root-run key/payload mismatch".into());
                    }
                    if born != c.root_check_end || born >= end || id == 0 {
                        return Err("bulk root lifetimes have a gap/overlap".into());
                    }
                    c.root_check_end = end;
                    c.current_root = id;
                    c.root_runs_checked += 1;
                    io.remove_work(&key)?;
                    c.root_check_after = Some(key);
                    let row = (born.to_be_bytes().to_vec(), id.to_be_bytes().to_vec());
                    io.emit_stream(b"Q", &row.0, &work::encode(&row)?)?;
                } else if io.stream_finished(b"T")? {
                    if c.root_check_end != OPEN_END || c.current_root == 0 {
                        return Err("bulk roots do not cover complete history".into());
                    }
                    io.finish_stream(b"Q")?;
                    c.roots = Some(ordinary_bulk::OrdinaryCursor::new(vec![b'Q'], vec![b'Y']));
                } else {
                    io.request_input(b"T");
                }
            } else if ordinary_bulk::step(io, c.roots.as_mut().unwrap())? {
                c.tree = Some(crate::temporal::Tree {
                    config: c.config.clone(),
                    latest_cut: c.latest_cut,
                    current_root: c.current_root,
                    directory: c.directory.as_ref().unwrap().root.clone(),
                    roots_at_cut: c.roots.as_ref().unwrap().root.clone(),
                });
                c.phase = Phase::Done;
            }
        }
        Phase::Done => return Ok(true),
    }
    Ok(c.phase == Phase::Done)
}

#[cfg(test)]
mod tests {
    use super::*;
    use pages::PageIo;
    use std::collections::{BTreeMap, BTreeSet};

    #[derive(Default)]
    struct Memory {
        pages: BTreeMap<u64, Vec<u8>>,
        work: BTreeMap<Vec<u8>, Vec<u8>>,
        outputs: BTreeMap<Vec<u8>, BTreeMap<Vec<u8>, Vec<u8>>>,
        closed: BTreeSet<Vec<u8>>,
        delivered: BTreeSet<Vec<u8>>,
        next: u64,
        canceled: bool,
    }
    impl PageIo for Memory {
        fn get(&mut self, id: u64) -> Result<Vec<u8>> {
            self.pages.get(&id).cloned().ok_or("missing page".into())
        }
        fn allocate(&mut self) -> Result<u64> {
            self.next += 1;
            Ok(self.next)
        }
        fn put(&mut self, id: u64, raw: Vec<u8>) -> Result<()> {
            if self.pages.insert(id, raw).is_some() {
                return Err("page overwritten".into());
            }
            Ok(())
        }
        fn retire(&mut self, _id: u64) -> Result<()> {
            Err("unexpected retirement".into())
        }
    }
    impl BulkIo for Memory {
        fn get_work(&mut self, k: &[u8]) -> Result<Option<Vec<u8>>> {
            Ok(self.work.get(k).cloned())
        }
        fn put_work(&mut self, k: &[u8], v: &[u8]) -> Result<()> {
            self.work.insert(k.to_vec(), v.to_vec());
            Ok(())
        }
        fn remove_work(&mut self, k: &[u8]) -> Result<()> {
            self.work.remove(k);
            Ok(())
        }
        fn next_work(&mut self, p: &[u8], a: Option<&[u8]>) -> Result<Option<work::WorkRow>> {
            Ok(self
                .work
                .iter()
                .find(|(k, _)| k.starts_with(p) && a.is_none_or(|a| k.as_slice() > a))
                .map(|(k, v)| (k.clone(), v.clone())))
        }
        fn prev_work(&mut self, p: &[u8], b: Option<&[u8]>) -> Result<Option<work::WorkRow>> {
            Ok(self
                .work
                .iter()
                .rev()
                .find(|(k, _)| k.starts_with(p) && b.is_none_or(|b| k.as_slice() < b))
                .map(|(k, v)| (k.clone(), v.clone())))
        }
        fn canceled(&self) -> bool {
            self.canceled
        }
        fn emit_stream(&mut self, p: &[u8], k: &[u8], v: &[u8]) -> Result<()> {
            if self.closed.contains(p) {
                return Err("closed output stream".into());
            }
            if self
                .outputs
                .entry(p.to_vec())
                .or_default()
                .insert(k.to_vec(), v.to_vec())
                .is_some()
            {
                return Err("duplicate output key".into());
            }
            Ok(())
        }
        fn finish_stream(&mut self, p: &[u8]) -> Result<()> {
            self.closed.insert(p.to_vec());
            Ok(())
        }
        fn stream_finished(&mut self, p: &[u8]) -> Result<bool> {
            Ok(self.delivered.contains(p))
        }
    }
    impl TemporalIo for Memory {
        fn owner_bytes(&mut self, id: OwnerId) -> Result<Vec<u8>> {
            if id.0 == 0 || id.0 > 500 {
                return Err("unknown owner".into());
            }
            // Deliberately opposite to physical allocation order.
            Ok(format!("owner-{:04}", 501 - id.0).into_bytes())
        }
        fn validate_term(&mut self, term: u64) -> Result<()> {
            if term == 1 {
                Ok(())
            } else {
                Err("unknown term".into())
            }
        }
        fn validate_value(&mut self, term: u64, value: ValueId) -> Result<()> {
            self.validate_term(term)?;
            if value == ValueId::PRESENCE {
                Ok(())
            } else {
                Err("wrong term/value kind".into())
            }
        }
    }
    impl Memory {
        fn pump(&mut self) {
            // Small fixture-only run owner: completed outputs are sorted and
            // delivered as immutable input. Production Core uses bounded files.
            for p in self.closed.clone() {
                if !self.outputs.contains_key(&p) && self.delivered.contains(&p) {
                    continue;
                }
                let mut input = p.clone();
                if let Some(at) = input.windows(14).position(|w| w == b"/ordinary/out/") {
                    input.splice(at..at + 14, b"/ordinary/in/".iter().copied());
                }
                if self.delivered.contains(&input) {
                    continue;
                }
                for (k, v) in self.outputs.remove(&p).unwrap_or_default() {
                    let mut full = input.clone();
                    full.extend(k);
                    assert!(self.work.insert(full, v).is_none());
                }
                self.delivered.insert(input);
            }
        }
    }
    fn input() -> Vec<Leaf> {
        let mut rows = Vec::new();
        for id in 1..=160 {
            rows.push(Leaf {
                key: Key {
                    term: 1,
                    owner: OwnerId(id),
                },
                born: 0,
                end: if id % 5 == 0 { OPEN_END } else { 4 },
                value: ValueId::PRESENCE,
            });
            if id % 5 != 0 {
                rows.push(Leaf {
                    key: Key {
                        term: 1,
                        owner: OwnerId(id),
                    },
                    born: 7,
                    end: 10,
                    value: ValueId::PRESENCE,
                });
            }
        }
        for id in 161..=220 {
            rows.push(Leaf {
                key: Key {
                    term: 1,
                    owner: OwnerId(id),
                },
                born: 4,
                end: 7,
                value: ValueId::PRESENCE,
            });
            rows.push(Leaf {
                key: Key {
                    term: 1,
                    owner: OwnerId(id),
                },
                born: 11,
                end: OPEN_END,
                value: ValueId::PRESENCE,
            });
        }
        rows
    }
    fn build(rows: &[Leaf], horizon: u64) -> (Memory, Cursor) {
        let mut io = Memory::default();
        let mut c = Cursor::new(
            Config {
                leaf_q: 2,
                branch_q: 2,
            },
            horizon,
        )
        .unwrap();
        for row in rows {
            ingest_leaf(&mut io, row.clone(), horizon).unwrap();
        }
        io.finish_stream(&[b'E', 0]).unwrap();
        for _ in 0..200_000 {
            io.pump();
            let done = step(&mut io, &mut c).unwrap();
            // Destroy all in-memory cursor state after every unit. No TEMP or
            // connection-local frontier is allowed to carry correctness.
            c = work::decode(&work::encode(&c).unwrap()).unwrap();
            if done {
                return (io, c);
            }
        }
        panic!("fixture exceeded finite work bound: {:?}", c.phase);
    }
    fn query(io: &mut Memory, tree: &crate::temporal::Tree, cut: u64) -> BTreeMap<u64, ValueId> {
        let root = pages::seek(
            io,
            tree.roots_at_cut.as_ref(),
            Some(&cut.to_be_bytes()),
            true,
            false,
        )
        .unwrap()
        .unwrap();
        let root = u64::from_be_bytes(root.1.try_into().unwrap());
        let mut stack = vec![(root, true)];
        let mut found = BTreeMap::new();
        let mut visited = BTreeSet::new();
        while let Some((id, is_root)) = stack.pop() {
            assert!(visited.insert(id));
            let raw = io.get(id).unwrap();
            let digest = pages::get(io, tree.directory.as_ref(), &id.to_be_bytes())
                .unwrap()
                .unwrap();
            let mut hash = Sha256::new();
            hash.update(b"rhx.temporal-stable-page-directory.v1\0");
            hash.update(id.to_be_bytes());
            hash.update(&raw);
            assert_eq!(digest, hash.finalize().to_vec());
            let n = codec::decode(id, &raw, &tree.config).unwrap();
            assert!(n.born <= cut && cut < n.end);
            if !is_root {
                assert!(n.live(cut) >= tree.config.q(n.height));
            }
            match n.body {
                Body::Leaf(rows) => {
                    for r in rows {
                        if r.born <= cut && cut < r.end {
                            assert!(found.insert(r.key.owner.0, r.value).is_none());
                        }
                    }
                }
                Body::Branch(rows) => {
                    let selected: Vec<_> = rows
                        .into_iter()
                        .filter(|r| r.born <= cut && cut < r.end)
                        .collect();
                    assert!(!selected.is_empty());
                    if is_root {
                        assert!(selected.len() > 1);
                    }
                    let mut edge = n.lo;
                    for r in selected {
                        assert_eq!(edge, r.lo);
                        edge = r.hi;
                        let child = codec::decode(r.child, &io.get(r.child).unwrap(), &tree.config)
                            .unwrap();
                        assert_eq!(child.lo, r.lo);
                        assert_eq!(child.hi, r.hi);
                        assert_eq!(child.height + 1, n.height);
                        stack.push((r.child, false));
                    }
                    assert_eq!(edge, n.hi);
                }
            }
        }
        let active: BTreeSet<_> = io
            .pages
            .iter()
            .filter_map(|(id, raw)| {
                if !raw.starts_with(codec::MAGIC) {
                    return None;
                }
                let n = codec::decode(*id, raw, &tree.config).unwrap();
                (n.born <= cut && cut < n.end).then_some(*id)
            })
            .collect();
        assert_eq!(visited, active, "orphan/overlapping physical lifetime");
        found
    }
    #[test]
    fn offline_sweep_resumes_every_unit_and_preserves_all_cuts() {
        let rows = input();
        let (mut io, c) = build(&rows, 12);
        let tree = c.tree.unwrap();
        assert!(
            c.height >= 2,
            "fixture must exercise multi-parent window closure"
        );
        for cut in 0..=12 {
            let expected: BTreeMap<_, _> = rows
                .iter()
                .filter(|r| r.born <= cut && cut < r.end)
                .map(|r| (r.key.owner.0, r.value))
                .collect();
            assert_eq!(query(&mut io, &tree, cut), expected, "held cut {cut}");
        }
    }
    #[test]
    fn empty_and_withdrawn_periods_have_direct_roots() {
        let rows = (1..=40)
            .map(|id| Leaf {
                key: Key {
                    term: 1,
                    owner: OwnerId(id),
                },
                born: 2,
                end: 4,
                value: ValueId::PRESENCE,
            })
            .collect::<Vec<_>>();
        let (mut io, c) = build(&rows, 5);
        let tree = c.tree.unwrap();
        for cut in 0..=5 {
            assert_eq!(
                query(&mut io, &tree, cut).len(),
                if (2..4).contains(&cut) { 40 } else { 0 }
            );
        }
        let (mut io, c) = build(&[], 0);
        assert!(query(&mut io, &c.tree.unwrap(), 0).is_empty());
    }
    #[test]
    fn duplicate_intervals_bad_kinds_and_cancellation_are_rejected_or_preserved() {
        let mut io = Memory::default();
        let mut row = input()[0].clone();
        row.value = ValueId(999);
        assert!(ingest_leaf(&mut io, row, 12).is_err());
        let row = input()[0].clone();
        ingest_leaf(&mut io, row.clone(), 12).unwrap();
        assert!(ingest_leaf(&mut io, row, 12).is_err());
        let mut c = Cursor::new(
            Config {
                leaf_q: 2,
                branch_q: 2,
            },
            12,
        )
        .unwrap();
        io.canceled = true;
        let before = work::encode(&c).unwrap();
        assert!(!step(&mut io, &mut c).unwrap());
        assert_eq!(before, work::encode(&c).unwrap());
        assert!(io.pages.is_empty());
    }

    #[test]
    fn refill_cannot_hide_repeated_events_or_mismatched_payload_keys() {
        let event = Event {
            cut: 0,
            start: true,
            entry: Entry::Leaf(input()[0].clone()),
        };
        for phase in [Phase::Events, Phase::Repair] {
            let mut io = Memory::default();
            let mut c = Cursor::new(
                Config {
                    leaf_q: 2,
                    branch_q: 2,
                },
                12,
            )
            .unwrap();
            c.phase = phase;
            let key = event_key(&mut io, 0, &event).unwrap();
            c.input_after = Some(key.clone());
            io.work.insert(key, work::encode(&event).unwrap());
            io.delivered.insert(vec![b'E', 0]);
            assert!(
                step(&mut io, &mut c)
                    .unwrap_err()
                    .contains("refill regressed")
            );
        }
        let mut io = Memory::default();
        let mut c = Cursor::new(
            Config {
                leaf_q: 2,
                branch_q: 2,
            },
            12,
        )
        .unwrap();
        c.phase = Phase::Events;
        let mut key = event_key(&mut io, 0, &event).unwrap();
        key.push(1);
        io.work.insert(key, work::encode(&event).unwrap());
        assert!(step(&mut io, &mut c).unwrap_err().contains("key/payload"));
    }

    #[test]
    fn root_run_refill_rejects_consumed_keys_and_incorrect_ordering_keys() {
        for replay in [false, true] {
            let mut io = Memory::default();
            let mut c = Cursor::new(
                Config {
                    leaf_q: 2,
                    branch_q: 2,
                },
                0,
            )
            .unwrap();
            c.phase = Phase::Roots;
            let mut key = vec![b'T'];
            key.extend(0u64.to_be_bytes());
            if replay {
                c.root_check_after = Some(key.clone());
            } else {
                key.push(0);
            }
            io.work
                .insert(key, work::encode(&(0u64, OPEN_END, 1u64)).unwrap());
            io.delivered.insert(vec![b'T']);
            assert!(step(&mut io, &mut c).is_err());
            assert!(c.tree.is_none());
        }
    }

    #[test]
    fn repair_expansion_progress_counts_completed_epochs_and_preserves_unknown_legacy_work() {
        let mut io = Memory::default();
        let mut c = Cursor::new(
            Config {
                leaf_q: 2,
                branch_q: 2,
            },
            1,
        )
        .unwrap();
        let edge = Bound::Key(Key {
            term: 1,
            owner: OwnerId(3),
        });
        let left = new_epoch(&mut io, &c, Bound::Minus, edge).unwrap();
        let mut right = new_epoch(&mut io, &c, edge, Bound::Plus).unwrap();
        right.live = 3;
        right.physical = 3;
        save_epoch(&mut io, &left).unwrap();
        save_epoch(&mut io, &right).unwrap();
        mark(&mut io, &left).unwrap();
        c.phase = Phase::Repair;
        assert!(!step(&mut io, &mut c).unwrap());
        assert_eq!(c.phase, Phase::Expand);
        assert_eq!(c.progress()["repair_epochs_checked"], 1);
        assert_eq!(c.progress()["expanded_epochs"], 0);
        assert_eq!(c.progress()["window"], serde_json::json!({"live_rows":0}));
        let checkpoint = work::encode(&c).unwrap();
        c = work::decode(&checkpoint).unwrap();
        io.canceled = true;
        assert!(!step(&mut io, &mut c).unwrap());
        assert_eq!(work::encode(&c).unwrap(), checkpoint);
        io.canceled = false;
        let right_key = located(&mut io, c.height, edge).unwrap();
        let body = io.work.remove(&right_key).unwrap();
        assert!(step(&mut io, &mut c).is_err());
        assert_eq!(c.expanded_epochs, Some(0));
        // The caller discards a failed in-memory continuation and restores the
        // saved cursor with its transaction, rather than adopting partial work.
        c = work::decode(&checkpoint).unwrap();
        io.work.insert(right_key, body);
        assert!(!step(&mut io, &mut c).unwrap());
        assert_eq!(c.progress()["expanded_epochs"], 1);
        assert_eq!(c.progress()["window"], serde_json::json!({"live_rows":3}));
        let checkpoint = work::encode(&c).unwrap();
        c = work::decode(&checkpoint).unwrap();
        assert!(!step(&mut io, &mut c).unwrap());
        assert_eq!(c.phase, Phase::Close);
        assert_eq!(c.progress()["expanded_epochs"], 1); // transition is not work
        assert_eq!(c.progress()["repair_epochs_checked"], 1);
        let mut legacy = serde_json::to_value(&c).unwrap();
        legacy
            .as_object_mut()
            .unwrap()
            .remove("repair_epochs_checked");
        legacy.as_object_mut().unwrap().remove("expanded_epochs");
        let restored: Cursor = work::decode(&work::encode(&legacy).unwrap()).unwrap();
        assert!(restored.progress()["repair_epochs_checked"].is_null());
        assert!(restored.progress()["expanded_epochs"].is_null());
    }

    #[test]
    fn packing_progress_advances_with_durable_carry_rows() {
        let mut io = Memory::default();
        let mut c = Cursor::new(
            Config {
                leaf_q: 2,
                branch_q: 2,
            },
            0,
        )
        .unwrap();
        for id in 1..=16 {
            ingest_leaf(
                &mut io,
                Leaf {
                    key: Key {
                        term: 1,
                        owner: OwnerId(id),
                    },
                    born: 0,
                    end: OPEN_END,
                    value: ValueId::PRESENCE,
                },
                0,
            )
            .unwrap();
        }
        io.finish_stream(&[b'E', 0]).unwrap();
        let mut close_rows = 0;
        for _ in 0..256 {
            io.pump();
            let before = c.progress();
            step(&mut io, &mut c).unwrap();
            if c.rows > close_rows {
                assert_eq!(c.rows, close_rows + 1);
                close_rows = c.rows;
                let progress = c.progress();
                assert_eq!(progress["phase"], "Close");
                assert_eq!(
                    progress["closing"],
                    serde_json::json!({"physical_rows":16,"live_rows":16})
                );
                assert_eq!(progress["window"], serde_json::json!({"live_rows":16}));
                assert_eq!(progress["sealing"], false);
                assert_eq!(progress["event_input_exhausted"], true);
                assert_eq!(progress["pages"], before["pages"]);
                // Same-cut entries become carry, not old rows. The public
                // consumed count must therefore be rows, never old.len().
                assert!(c.closing.as_ref().unwrap().old.is_empty());
                c = work::decode(&work::encode(&c).unwrap()).unwrap();
                assert_eq!(c.progress(), progress);
            }
            if c.phase == Phase::Pack {
                break;
            }
        }
        assert_eq!(c.phase, Phase::Pack);
        assert_eq!(close_rows, 16);
        let initial = c.progress();
        assert_eq!(initial["repair_epochs_checked"], 1);
        assert!(initial["closing"].is_null());
        assert_eq!(initial["packing"]["consumed"], 0);
        assert_eq!(initial["packing"]["total"], 16);
        assert_eq!(initial["packing"]["groups_completed"], 0);
        assert_eq!(initial["packing"]["groups_total"], 2);
        let mut consumed = 0;
        let mut saw_completed_group = false;
        for _ in 0..64 {
            step(&mut io, &mut c).unwrap();
            // Reopen the actual native continuation at every durable boundary.
            let before_reopen = c.progress();
            c = work::decode(&work::encode(&c).unwrap()).unwrap();
            assert_eq!(c.progress(), before_reopen);
            assert_eq!(c.progress()["pages"], initial["pages"]);
            assert_eq!(c.progress()["events"], initial["events"]);
            if c.phase != Phase::Pack {
                assert_eq!(c.phase, Phase::Repair);
                assert_eq!(consumed, 16);
                assert!(saw_completed_group);
                assert!(c.progress()["packing"].is_null());
                return;
            }
            let packing = &before_reopen["packing"];
            let next = packing["consumed"].as_u64().unwrap();
            assert!(next == consumed || next == consumed + 1);
            assert_eq!(packing["total"], 16);
            assert_eq!(packing["groups_total"], 2);
            assert!(next <= 16);
            saw_completed_group |= packing["groups_completed"] == 1;
            consumed = next;
        }
        panic!("bounded carry fixture did not finish packing");
    }

    #[test]
    fn finalization_reports_nested_progress_and_empty_map_completion() {
        let mut c = Cursor::new(
            Config {
                leaf_q: 2,
                branch_q: 2,
            },
            0,
        )
        .unwrap();
        c.phase = Phase::Directory;
        let mut nested = ordinary_bulk::OrdinaryCursor::new(vec![b'P'], vec![b'X']);
        nested.rows_read = 71;
        nested.pages_written = 9;
        nested.waiting = true;
        c.directory = Some(nested);
        c.root_runs_checked = 13;
        let progress = c.progress();
        assert_eq!(progress["directory"]["rows"], 71);
        assert_eq!(progress["directory"]["pages"], 9);
        assert_eq!(progress["directory"]["waiting"], true);
        assert_eq!(progress["root_runs_checked"], 13);
        let mut io = Memory::default();
        io.delivered.insert(vec![b'Q']);
        let mut empty = ordinary_bulk::OrdinaryCursor::new(vec![b'Q'], vec![b'Y']);
        assert_eq!(empty.progress()["complete"], false);
        for _ in 0..8 {
            if ordinary_bulk::step(&mut io, &mut empty).unwrap() {
                break;
            }
        }
        assert_eq!(empty.progress()["complete"], true);
        assert_eq!(empty.progress()["root"], serde_json::Value::Null);
    }
}
