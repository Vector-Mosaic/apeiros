//! Close a stale v3 gap without putting an audit in a save. Only a direct
//! child selected by the original preloader can issue a supplement. It must
//! traverse the complete gap itself. No caller supplies owner or proof bytes.
//!
//! Every physical row of D+1 came from D or was accounted for by Coverage.
//! The predecessor checksum authenticates this induction through each cut,
//! including a merge that changes every physical root. The event flags below
//! are advisory. No flag, PID, cut number or equality of page IDs is a proof.
use super::{FLAGS, Root, STATE, Segments, WORDS, add, bank, checksum, restore, run_hints};
use sha2::{Digest, Sha256};
use std::sync::OnceLock;
use std::sync::atomic::{
    AtomicU64,
    Ordering::{AcqRel, Acquire, Relaxed, Release},
};

type Stamp = [u64; 4];
// Covered by the existing role candidate checksum. The immediate parent is
// unconditional so registration may race the first already running save.
const PARENT: usize = WORDS + FLAGS;
const SOURCE: usize = PARENT + 4;
const VIA: usize = SOURCE + 4;
pub(super) const TRACK: usize = 9;

// One private, two-role publication. AUTH is a fresh (generation, PID) pair.
// Its high bit publishes both payloads with one release operation.
const AUTH: usize = 0;
const REQUEST: usize = 1;
const CUT: usize = 2;
const HEADER: usize = 3;
const PUBLISHED: u64 = 1 << 63;
const PID: u64 = 0xffff_ffff;
const GEN: u64 = !(PID | PUBLISHED);
// Each role: [advisory ack, source seal, conservative identities, data seal].
const RECORD: usize = 1 + 4 + WORDS + 4;
pub(crate) const BANK: usize = HEADER + 2 * RECORD;
const DIRECT: u64 = 1;
const LATE: u64 = 2;
const STALE: u64 = 3;
const OBSERVED: u64 = 4;

static PRELOADER: OnceLock<u32> = OnceLock::new();
static GRANT: OnceLock<u64> = OnceLock::new();

pub(crate) fn remember_parent() {
    PRELOADER.get_or_init(std::process::id);
}

pub(crate) fn parent() -> bool {
    PRELOADER.get().copied() == Some(std::process::id())
}

#[cfg(target_os = "linux")]
fn direct_child() -> bool {
    unsafe extern "C" {
        fn getppid() -> std::ffi::c_int;
    }
    // SAFETY: no arguments, pointers or resources cross this call.
    let ppid = unsafe { getppid() };
    ppid > 1 && PRELOADER.get().copied() == Some(ppid as u32) && !parent()
}

#[cfg(not(target_os = "linux"))]
fn direct_child() -> bool {
    false
}

fn authorize(shared: &[AtomicU64], pid: i32, owner: bool) -> bool {
    if !owner || pid < 0 || pid == 1 || pid as u32 == std::process::id() {
        return false;
    }
    shared[AUTH]
        .fetch_update(AcqRel, Acquire, |old| {
            if pid == 0 {
                // Either revoke an unpublished attempt, or retain both sealed
                // payloads. Once published, no further issuer operation is legal.
                return Some(if old & PUBLISHED != 0 { old } else { old & GEN });
            }
            let generation = (old & GEN).checked_add(1u64 << 32)?;
            (generation < PUBLISHED).then_some(generation | pid as u64)
        })
        .is_ok()
}

/// Parent grants the one known child before releasing it over its pipe.
/// On reap use 0. A new positive grant supersedes any abandoned attempt.
#[unsafe(no_mangle)]
pub extern "C" fn rhx_authorize_lineage_audit(pid: std::ffi::c_int) -> std::ffi::c_int {
    i32::from(run_hints::lineage_bank().is_some_and(|s| authorize(s, pid, parent())))
}

fn accepts(grant: u64, pid: u32, direct: bool) -> bool {
    direct && grant & PUBLISHED == 0 && grant & GEN != 0 && pid > 1 && grant & PID == pid as u64
}

/// Process-local, one-shot acceptance. No SQL operation can give a read
/// fork permission to publish. A further fork does not inherit permission.
#[unsafe(no_mangle)]
pub extern "C" fn rhx_prepare_lineage_audit() -> std::ffi::c_int {
    let Some(shared) = run_hints::lineage_bank() else {
        return 0;
    };
    let grant = shared[AUTH].load(Acquire);
    i32::from(accepts(grant, std::process::id(), direct_child()) && GRANT.set(grant).is_ok())
}

pub(crate) fn authorized() -> Option<u64> {
    let grant = *GRANT.get()?;
    let active = run_hints::lineage_bank()?[AUTH].load(Acquire);
    (grant == active && accepts(grant, std::process::id(), direct_child())).then_some(grant)
}

fn record<'a>(shared: &'a [AtomicU64], role: &str) -> Option<&'a [AtomicU64]> {
    let start = match role {
        "current" => HEADER,
        "events" => HEADER + RECORD,
        _ => return None,
    };
    shared.get(start..start + RECORD)
}

fn write(words: &[AtomicU64], values: &[u64]) {
    for (dst, word) in words.iter().zip(values) {
        dst.store(*word, Relaxed);
    }
}

fn stamp(words: &[AtomicU64]) -> Stamp {
    std::array::from_fn(|i| words[i].load(Relaxed))
}

fn seal(grant: u64, role: &str, source: Stamp, data: &[u64]) -> Stamp {
    let mut h = Sha256::new();
    h.update(b"rhx.normal-complete-audit.v1\0");
    h.update(grant.to_le_bytes());
    h.update(role.as_bytes());
    for word in source.iter().chain(data) {
        h.update(word.to_le_bytes());
    }
    let bytes = h.finalize();
    std::array::from_fn(|i| u64::from_le_bytes(bytes[i * 8..i * 8 + 8].try_into().unwrap()))
}

fn request(shared: &[AtomicU64]) -> Option<u64> {
    let auth = shared[AUTH].load(Acquire);
    (auth & PID != 0 && shared[REQUEST].load(Acquire) == (auth & !PUBLISHED)).then_some(auth)
}

fn acknowledgment(shared: &[AtomicU64], grant: u64, role: &str) -> u64 {
    let Some(slot) = record(shared, role) else {
        return STALE;
    };
    let value = slot[0].load(Acquire);
    if value & !PID == grant & GEN {
        value & PID
    } else {
        STALE
    }
}

fn status(shared: &[AtomicU64]) -> i32 {
    let Some(auth) = request(shared) else {
        return 0;
    };
    let values = ["current", "events"].map(|name| acknowledgment(shared, auth, name));
    if values.iter().any(|v| v & 3 == STALE) {
        return 3;
    }
    if values.iter().any(|v| v & 3 == 0) {
        return 1;
    }
    if auth & PUBLISHED != 0 && values.iter().all(|v| v & OBSERVED != 0) {
        return 4;
    }
    2
}

#[unsafe(no_mangle)]
pub extern "C" fn rhx_lineage_audit_status() -> std::ffi::c_int {
    if !parent() {
        return 0;
    }
    run_hints::lineage_bank().map_or(0, status)
}

fn note(slot: &[AtomicU64], grant: u64, kind: u64) {
    let _ = slot[0].fetch_update(AcqRel, Acquire, |value| {
        ((value & !PID) == (grant & GEN)).then_some((grant & GEN) | kind)
    });
}

fn reconcile(
    shared: &[AtomicU64],
    role: &str,
    request_at: u64,
    source: &Stamp,
    cut: u64,
    runs: usize,
    original: &mut Option<Vec<u64>>,
    next: &mut [u64],
) {
    let Some(slot) = record(shared, role) else {
        return;
    };
    let origin = stamp(&slot[1..]);
    let grant = request_at & !PUBLISHED;
    let start = shared[CUT].load(Relaxed);
    if request(shared) != Some(request_at) {
        return;
    }
    if start > cut {
        note(slot, grant, STALE);
        return;
    }
    let via = if start == cut && origin == *source {
        DIRECT
    } else if let Some(previous) = original {
        if cut > start && origin == previous[SOURCE..VIA] && matches!(previous[VIA], DIRECT | LATE)
        {
            previous[VIA]
        } else if start.checked_add(1) == Some(cut) && origin == previous[PARENT..SOURCE] {
            LATE
        } else {
            STALE
        }
    } else {
        STALE
    };
    if via == STALE || origin == [0; 4] {
        note(slot, grant, STALE);
        return;
    }
    next[SOURCE..VIA].copy_from_slice(&origin);
    next[VIA] = via;
    if request_at & PUBLISHED == 0 {
        note(slot, grant, via);
        return;
    }
    // Already authenticated complete state from a successor needs neither
    // an audit lookup nor a new checksum pass over the supplement.
    let covered = original
        .as_ref()
        .is_some_and(|data| (0..runs).all(|i| data[WORDS + i / 64] & (1u64 << (i % 64)) != 0));
    if !covered {
        let data: Vec<_> = slot[5..5 + WORDS]
            .iter()
            .map(|word| word.load(Relaxed))
            .collect();
        if stamp(&slot[5 + WORDS..]) != seal(grant, role, origin, &data)
            || request(shared) != Some(request_at)
        {
            note(slot, grant, STALE);
            return;
        }
        let selected = original.get_or_insert_with(|| vec![0; STATE]);
        for (out, learned) in selected[..WORDS].iter_mut().zip(data) {
            *out |= learned;
        }
        // Every run present at C and every changed row since C is covered.
        // finish() always recomputes the actual run flags from the successor.
        selected[WORDS..PARENT].fill(u64::MAX);
        next[..WORDS].copy_from_slice(&selected[..WORDS]);
    }
    note(slot, grant, via | OBSERVED);
}

pub(super) fn inherit(
    shared: &[AtomicU64],
    segments: &Segments,
    role: &str,
    pin: &[u8; 32],
    original: &mut Option<Vec<u64>>,
    next: &mut [u64],
) {
    next[PARENT..].fill(0);
    let Some(source) = checksum(segments, role, pin, &[]) else {
        return;
    };
    next[PARENT..SOURCE].copy_from_slice(&source);
    if let Some(auth) = request(shared) {
        reconcile(
            shared,
            role,
            auth,
            &source,
            segments.latest_cut,
            segments.visible().count(),
            original,
            next,
        );
    }
}

pub(crate) struct Plan {
    pub(crate) name: &'static str,
    pub(crate) base: u64,
    pub(crate) cut: u64,
    pub(crate) total: u64,
    pub(crate) covered: u64,
    pub(crate) scanned: u64,
    pub(crate) roots: Vec<Root>,
    source: Stamp,
    bits: Vec<u64>,
}

impl Plan {
    pub(crate) fn from_segments(
        name: &'static str,
        segments: &Segments,
        pin: &[u8; 32],
        certified: impl Fn(&Root) -> bool,
    ) -> Option<Self> {
        Self::build(name, segments, pin, bank(name)?, certified)
    }

    fn build(
        name: &'static str,
        segments: &Segments,
        pin: &[u8; 32],
        slots: &[AtomicU64],
        certified: impl Fn(&Root) -> bool,
    ) -> Option<Self> {
        segments.check().ok()?;
        let source = checksum(segments, name, pin, &[])?;
        if source == [0; 4] {
            return None;
        }
        let original = restore(slots, segments, name, pin);
        let mut plan = Self {
            name,
            base: segments.base_cut,
            cut: segments.latest_cut,
            total: 0,
            covered: 0,
            scanned: 0,
            roots: vec![],
            source,
            bits: original
                .as_ref()
                .map_or_else(|| vec![0; WORDS], |v| v[..WORDS].to_vec()),
        };
        for (i, run) in segments.visible().enumerate() {
            if i >= FLAGS * 64 || run.wide.start != run.wide.end {
                return None;
            }
            let known = original
                .as_ref()
                .is_some_and(|data| data[WORDS + i / 64] & (1u64 << (i % 64)) != 0);
            for root in &run.normal.roots {
                plan.total = plan.total.checked_add(root.count)?;
                if known || certified(root) {
                    plan.covered = plan.covered.checked_add(root.count)?;
                } else {
                    plan.roots.push(root.clone());
                }
            }
        }
        plan.roots.reverse();
        Some(plan)
    }

    pub(crate) fn include(&mut self, digest: &[u8; 32]) {
        add(&mut self.bits, digest)
    }

    pub(crate) fn done(&self) -> bool {
        self.roots.is_empty() && self.covered.checked_add(self.scanned) == Some(self.total)
    }

    pub(crate) fn attachment(&self, grant: u64) -> &'static str {
        let Some(s) = run_hints::lineage_bank() else {
            return "stale";
        };
        if request(s).is_none_or(|n| n & !PUBLISHED != grant) {
            return "stale";
        }
        match acknowledgment(s, grant, self.name) & 3 {
            0 => "pending",
            DIRECT => "direct",
            LATE => "late",
            _ => "stale",
        }
    }
}

fn arm(shared: &[AtomicU64], grant: u64, plans: &[Plan; 2]) -> bool {
    if shared[AUTH].load(Acquire) != grant
        || grant & PID == 0
        || grant & PUBLISHED != 0
        || plans[0].name != "current"
        || plans[1].name != "events"
        || plans[0].cut != plans[1].cut
    {
        return false;
    }
    let previous = shared[REQUEST].load(Acquire);
    if previous == grant {
        return false;
    }
    shared[CUT].store(plans[0].cut, Relaxed);
    for plan in plans {
        let Some(slot) = record(shared, plan.name) else {
            return false;
        };
        slot[0].store(grant & GEN, Relaxed);
        write(&slot[1..5], &plan.source);
    }
    shared[AUTH].load(Acquire) == grant
        && shared[REQUEST]
            .compare_exchange(previous, grant, Release, Relaxed)
            .is_ok()
}

fn publish(shared: &[AtomicU64], grant: u64, plans: &[Plan; 2]) -> bool {
    if request(shared) != Some(grant)
        || grant & PUBLISHED != 0
        || status(shared) == 3
        || plans[0].name != "current"
        || plans[1].name != "events"
    {
        return false;
    }
    for plan in plans {
        let Some(slot) = record(shared, plan.name) else {
            return false;
        };
        if plan.bits.len() != WORDS
            || !plan.done()
            || plan.source != stamp(&slot[1..5])
            || plan.cut != shared[CUT].load(Relaxed)
        {
            return false;
        }
        write(&slot[5..5 + WORDS], &plan.bits);
        write(
            &slot[5 + WORDS..],
            &seal(grant, plan.name, plan.source, &plan.bits),
        );
    }
    // The preloader can revoke a hung attempt even while writing the last
    // bytes. Only the single successful CAS makes either half consumable.
    status(shared) != 3
        && shared[AUTH]
            .compare_exchange(grant, grant | PUBLISHED, AcqRel, Acquire)
            .is_ok()
}

pub(crate) fn start(grant: u64, plans: &[Plan; 2]) -> bool {
    authorized() == Some(grant) && run_hints::lineage_bank().is_some_and(|s| arm(s, grant, plans))
}

pub(crate) fn finish(grant: u64, plans: &[Plan; 2]) -> bool {
    authorized() == Some(grant)
        && run_hints::lineage_bank().is_some_and(|s| publish(s, grant, plans))
}

#[cfg(test)]
impl Plan {
    pub(crate) fn fixture(role: &'static str, segments: &Segments, pin: &[u8; 32]) -> Self {
        let slots: Vec<_> = (0..super::BANK).map(|_| AtomicU64::new(0)).collect();
        Self::build(role, segments, pin, &slots, |_| false).unwrap()
    }
    pub(crate) fn excludes(&self, id: &[u8; 32]) -> bool {
        super::absent(&self.bits, id)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::posting_segments::{Level, Run, identity::Coverage};
    const PIN: [u8; 32] = [37; 32];
    const ROLES: [&str; 2] = ["current", "events"];

    fn arena(words: usize) -> Vec<AtomicU64> {
        (0..words).map(|_| AtomicU64::new(0)).collect()
    }
    fn grant(shared: &[AtomicU64]) -> u64 {
        let child = std::process::id() as i32 + 37;
        assert!(authorize(shared, child, true));
        shared[AUTH].load(Acquire)
    }
    fn source() -> Segments {
        let mut seg = Segments::new(5);
        seg.latest_cut = 8;
        let mut run = Run::default();
        run.min_cut = 6;
        run.max_cut = 8;
        run.normal.roots.push(Root {
            id: 1,
            first: vec![1],
            last: vec![8],
            count: 2,
            height: 0,
            digest: [3; 32],
        });
        run.normal.after = Some(vec![3]);
        seg.levels.push(Level {
            ready: vec![run],
            merging: None,
        });
        seg
    }
    fn plans(source: &Segments) -> [Plan; 2] {
        ROLES.map(|role| {
            let mut p = Plan::fixture(role, source, &PIN);
            assert_eq!((p.covered, p.total, p.roots.len()), (0, 2, 1));
            p.include(&[12; 32]);
            p.include(&[13; 32]);
            p.scanned = p.total;
            p.roots.clear();
            p
        })
    }
    fn load<'a>(
        shared: &[AtomicU64],
        slots: &'a [AtomicU64],
        seg: &mut Segments,
        role: &str,
        pin: [u8; 32],
    ) -> Coverage<'a> {
        Coverage::begin_using(
            seg,
            role,
            pin,
            Some(slots),
            |_| false,
            |_| None,
            Some(shared),
        )
        .unwrap()
    }
    fn advance(
        shared: &[AtomicU64],
        slots: &[AtomicU64],
        seg: &mut Segments,
        role: &str,
        account: Option<[u8; 32]>,
    ) {
        let mut proof = load(shared, slots, seg, role, PIN);
        proof.account(account.as_ref());
        let run = &mut seg.levels[0].ready[0];
        seg.latest_cut += 1;
        run.max_cut += 1;
        run.normal.roots[0].digest[0] += 1;
        proof.finish(seg, role, true);
    }
    #[test]
    fn only_named_direct_child_can_prepare_and_revocation_defeats_partial_publish() {
        let shared = arena(BANK);
        let pid = std::process::id() as i32;
        for invalid in [pid, 1, -1] {
            assert!(!authorize(&shared, invalid, true));
        }
        assert!(!authorize(&shared, pid + 1, false));
        let ticket = grant(&shared);
        assert!(!accepts(ticket, pid as u32, true));
        assert!(!accepts(ticket, pid as u32 + 37, false));
        assert!(accepts(ticket, pid as u32 + 37, true));
        let mut seed = plans(&source());
        assert!(arm(&shared, ticket, &seed));
        assert!(!arm(&shared, ticket, &seed));
        seed[1].scanned -= 1;
        assert!(!publish(&shared, ticket, &seed));
        assert_eq!(status(&shared), 1);
        let slots = arena(super::super::BANK);
        // The first role's bytes reached memory. Neither half is published.
        assert!(!load(&shared, &slots, &mut source(), "current", PIN).complete);
        assert!(authorize(&shared, 0, true));
        seed[1].scanned += 1;
        assert!(!publish(&shared, ticket, &seed));
        assert_eq!(status(&shared), 0);
        let replacement = grant(&shared);
        assert_ne!(replacement, ticket);
        assert!(!publish(&shared, ticket, &seed));
        assert!(arm(&shared, replacement, &seed));
        assert!(publish(&shared, replacement, &seed));
        assert!(!accepts(shared[AUTH].load(Acquire), pid as u32 + 37, true));
        assert!(!publish(&shared, replacement, &seed));
        assert!(authorize(&shared, 0, true));
        assert!(load(&shared, &slots, &mut source(), "current", PIN).complete);
    }
    #[test]
    fn running_write_may_overlap_registration_but_each_successor_must_restore_its_exact_slot() {
        for late in [false, true] {
            let shared = arena(BANK);
            let slots = ROLES.map(|_| arena(super::super::BANK));
            let ticket = grant(&shared);
            let old = source();
            let seed = plans(&old);
            let mut tips = [old.clone(), old.clone()];
            if !late {
                assert!(arm(&shared, ticket, &seed));
            }
            for i in 0..2 {
                advance(&shared, &slots[i], &mut tips[i], ROLES[i], Some([20; 32]));
            }
            if late {
                assert!(arm(&shared, ticket, &seed));
            }
            for i in 0..2 {
                for id in [21, 22, 23, 24] {
                    advance(&shared, &slots[i], &mut tips[i], ROLES[i], Some([id; 32]));
                }
                assert_eq!(
                    acknowledgment(&shared, ticket, ROLES[i]),
                    if late { LATE } else { DIRECT }
                );
                assert!(!load(&shared, &slots[i], &mut tips[i], ROLES[i], PIN).complete);
            }
            assert_eq!(status(&shared), 2);
            assert!(publish(&shared, ticket, &seed));
            for i in 0..2 {
                let proof = load(&shared, &slots[i], &mut tips[i], ROLES[i], PIN);
                assert!(proof.complete);
                for id in [12, 13, 20, 21, 22, 23, 24] {
                    assert!(!proof.absent(&[id; 32]));
                }
                assert!(proof.absent(&[43; 32]));
                proof.finish(&mut tips[i], ROLES[i], false);
                advance(&shared, &slots[i], &mut tips[i], ROLES[i], Some([25; 32]));
            }
            assert_eq!(status(&shared), 4);
            // Starting a different audit cannot erase the proof already
            // bound to the exact successor state, even across many writes.
            grant(&shared);
            let proof = load(&shared, &slots[0], &mut tips[0], "current", PIN);
            assert!(proof.complete);
            for id in [12, 13, 20, 21, 22, 23, 24, 25] {
                assert!(!proof.absent(&[id; 32]));
            }
        }
    }
    #[test]
    fn stale_registration_missing_mutation_unrelated_pin_and_forged_state_do_not_confer_authority()
    {
        for case in 0..10 {
            let shared = arena(BANK);
            let slots = arena(super::super::BANK);
            let ticket = grant(&shared);
            let mut tip = source();
            let seed = plans(&tip);
            if case == 0 {
                for _ in 0..2 {
                    advance(&shared, &slots, &mut tip, "current", Some([7; 32]));
                }
            }
            assert!(arm(&shared, ticket, &seed));
            if case == 1 {
                advance(&shared, &slots, &mut tip, "current", None);
            }
            if case == 2 {
                advance(&shared, &slots, &mut tip, "current", Some([7; 32]));
                // A different branch at the same generation.
                tip.levels[0].ready[0].normal.roots[0].digest[1] ^= 1;
            }
            if case == 3 {
                tip.levels[0].ready[0].normal.after = Some(vec![2]);
            }
            if case == 4 {
                advance(&shared, &slots, &mut tip, "current", Some([7; 32]));
                super::super::slot(&slots, tip.latest_cut).unwrap()[0].fetch_xor(1, Relaxed);
            }
            if case == 5 {
                tip.levels[0].ready[0].normal.roots[0].count += 1;
            }
            if case == 6 {
                tip.levels[0].ready[0].normal.roots[0].id += 1;
            }
            assert!(publish(&shared, ticket, &seed));
            if case == 7 {
                record(&shared, "current").unwrap()[5].fetch_xor(1, Relaxed);
            }
            if case == 9 {
                tip.latest_cut -= 1;
                tip.levels[0].ready[0].max_cut -= 1;
            }
            let pin = if case == 8 { [88; 32] } else { PIN };
            let proof = load(&shared, &slots, &mut tip, "current", pin);
            assert!(!proof.complete, "case {case}");
            assert_eq!(status(&shared), 3, "case {case}");
        }
    }
    #[test]
    fn exact_covered_run_carries_its_existing_ids_and_wide_or_changed_runs_are_not_inferred() {
        let slots = arena(super::super::BANK);
        let mut view = source();
        let mut active = Coverage::begin_using(
            &mut view,
            "current",
            PIN,
            Some(&slots),
            |_| true,
            |_| None,
            None,
        )
        .unwrap();
        active.account(Some(&[25; 32]));
        view.latest_cut += 1;
        active.finish(&mut view, "current", true);
        let p = Plan::build("current", &view, &PIN, &slots, |_| false).unwrap();
        assert!(p.done() && !p.excludes(&[25; 32]));
        assert!(
            !Plan::build("events", &view, &PIN, &slots, |_| false)
                .unwrap()
                .done()
        );
        view.levels[0].ready[0].normal.roots[0].digest[0] ^= 1;
        assert!(
            !Plan::build("current", &view, &PIN, &slots, |_| false)
                .unwrap()
                .done()
        );
        let first = view.levels[0].ready[0].normal.roots[0].clone();
        let wide = &mut view.levels[0].ready[0].wide;
        wide.end = 1;
        wide.keys.roots.push(first.clone());
        wide.values.roots.push(first);
        assert!(view.check().is_ok());
        assert!(Plan::build("current", &view, &PIN, &slots, |_| true).is_none());
    }
}
