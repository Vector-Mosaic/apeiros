//! A proof here is only about the normal overlay, never the frozen map.
//! The pinned inventory is immutable. An additional bitset over-approximates
//! every typed identity added by subsequent covered writes, including deletes.
//! Copy candidates across forks, admit only on the next authenticated source.
use super::{Segments, run_hints};
use crate::pages::Root;
use sha2::{Digest, Sha256};
use std::sync::atomic::{AtomicU64, Ordering};

const FLAGS: usize = 7; // 64 levels, at most seven visible runs per level.
const WORDS: usize = 1 << 14;
#[path = "posting_segments_lineage.rs"]
pub(crate) mod lineage;
const STATE: usize = WORDS + FLAGS + lineage::TRACK;
const SLOT: usize = STATE + 4;
// Keep the source slot during a tentative successor. A denied SQL commit
// cannot evict the slot required to retry the last committed cut.
pub(crate) const BANK: usize = 2 * SLOT;

pub(crate) fn bank(role: &str) -> Option<&'static [AtomicU64]> {
    run_hints::identity_bank(role)
}

fn slot(bank: &[AtomicU64], cut: u64) -> Option<&[AtomicU64]> {
    let start = (cut as usize & 1) * SLOT;
    bank.get(start..start + SLOT)
}

fn offsets(id: &[u8; 32]) -> [usize; 3] {
    std::array::from_fn(|i| {
        let start = i * 4;
        let word = u32::from_le_bytes(id[start..start + 4].try_into().unwrap());
        word as usize & (WORDS * 64 - 1)
    })
}

fn add(v: &mut [u64], id: &[u8; 32]) {
    for bit in offsets(id) {
        v[bit / 64] |= 1u64 << (bit % 64);
    }
}

fn absent(v: &[u64], id: &[u8; 32]) -> bool {
    offsets(id)
        .into_iter()
        .any(|bit| v[bit / 64] & (1u64 << (bit % 64)) == 0)
}

// A writer may start after the census snapshot. A new merge output can
// be covered even if one source is not. Account for every physical row
// contributed by such a source, including tombstones. The untouched tail
// of the source remains unproven. Never promote an unproven output prefix.
#[derive(Clone, Debug)]
pub(super) struct Recovery {
    identify: fn(&[u8]) -> Option<[u8; 32]>,
    bits: Vec<u64>,
}

impl Recovery {
    pub(super) fn account(&mut self, raw: &[u8]) -> bool {
        let Ok(point) = super::normal_point(raw) else {
            return false;
        };
        let Some(id) = (self.identify)(&point.key) else {
            return false;
        };
        add(&mut self.bits, &id);
        true
    }
}

impl Segments {
    pub(crate) fn recovered_may_contain(&self, id: &[u8; 32]) -> bool {
        self.recovery.as_ref().is_some_and(|r| !absent(&r.bits, id))
    }
}

fn checksum(segments: &Segments, role: &str, pin: &[u8; 32], data: &[u64]) -> Option<[u64; 4]> {
    // The exact inventory pin binds the profile, both base roots, original
    // owner sets and anchor snapshots. The current role includes every cut,
    // level, run, authenticated child summary, filter and consumed prefix.
    let mut hash = Sha256::new();
    hash.update(b"rhx.normal-identity-successor.v1\0");
    hash.update(pin);
    hash.update(role.as_bytes());
    hash.update(serde_json::to_vec(segments).ok()?);
    for &word in data {
        hash.update(word.to_le_bytes());
    }
    let tag = hash.finalize();
    Some(std::array::from_fn(|i| {
        u64::from_le_bytes(tag[8 * i..8 * i + 8].try_into().unwrap())
    }))
}

fn restore(
    bank: &[AtomicU64],
    segments: &Segments,
    role: &str,
    pin: &[u8; 32],
) -> Option<Vec<u64>> {
    let (raw, stamp) = slot(bank, segments.latest_cut)?.split_at(STATE);
    let tag = std::array::from_fn(|i| stamp[i].load(Ordering::Acquire));
    if tag == [0; 4] {
        return None;
    }
    let data: Vec<_> = raw.iter().map(|w| w.load(Ordering::Relaxed)).collect();
    (checksum(segments, role, pin, &data)? == tag).then_some(data)
}

pub(crate) struct Coverage<'a> {
    bank: Option<&'a [AtomicU64]>,
    pin: [u8; 32],
    source_cut: u64,
    original: Option<Vec<u64>>,
    next: Option<Vec<u64>>,
    pub(crate) complete: bool,
    pub(crate) restored_runs: u64,
    pub(crate) covered_runs: u64,
}

impl<'a> Coverage<'a> {
    pub(crate) fn begin(
        segments: &mut Segments,
        role: &str,
        pin: [u8; 32],
        bank: Option<&'a [AtomicU64]>,
        certified: impl Fn(&Root) -> bool,
        identify: fn(&[u8]) -> Option<[u8; 32]>,
    ) -> Option<Self> {
        Self::begin_using(segments, role, pin, bank, certified, identify, run_hints::lineage_bank())
    }

    fn begin_using(
        segments: &mut Segments,
        role: &str,
        pin: [u8; 32],
        bank: Option<&'a [AtomicU64]>,
        certified: impl Fn(&Root) -> bool,
        identify: fn(&[u8]) -> Option<[u8; 32]>,
        shared: Option<&[AtomicU64]>,
    ) -> Option<Self> {
        if segments.check().is_err() || segments.visible().any(|run| run.wide.start != run.wide.end)
        {
            return None;
        }
        let mut original = bank.and_then(|b| restore(b, segments, role, &pin));
        let mut next = bank.map(|_| original.clone().unwrap_or_else(|| vec![0; STATE]));
        if let (Some(target), Some(shared)) = (next.as_mut(), shared) {
            lineage::inherit(shared, segments, role, &pin, &mut original, target);
        }
        let mut covered_runs = 0;
        let mut restored_runs = 0;
        let mut complete = true;
        for (i, run) in segments.visible_mut().enumerate() {
            let restored = original
                .as_ref()
                .is_some_and(|v| v[WORDS + i / 64] & (1u64 << (i % 64)) != 0);
            restored_runs += u64::from(restored);
            // Even an inventory made at this very cut confers no authority
            // for an unlisted or changed root. Exact survivors remain useful.
            run.covered = restored || run.normal.roots.iter().all(&certified);
            covered_runs += u64::from(run.covered);
            complete &= run.covered;
        }
        segments.track_identities = true;
        segments.recovery = (!complete && bank.is_some()).then(|| Recovery {
            identify,
            bits: vec![0; WORDS],
        });
        Some(Self {
            bank,
            pin,
            source_cut: segments.latest_cut,
            original,
            next,
            complete,
            restored_runs,
            covered_runs,
        })
    }

    /// Absence from this set is useful only together with absence from
    /// the static inventory and proof of coverage for the relevant run.
    pub(crate) fn absent(&self, id: &[u8; 32]) -> bool {
        self.original.as_ref().is_none_or(|v| absent(v, id))
    }

    pub(crate) fn account(&mut self, id: Option<&[u8; 32]>) {
        // Never learn a partial set after an unrecognized insertion.
        let Some(id) = id else {
            self.next = None;
            return;
        };
        if let Some(v) = self.next.as_mut() {
            add(v, id);
        }
    }

    pub(crate) fn finish(mut self, segments: &mut Segments, role: &str, success: bool) {
        if let (Some(recovery), Some(data)) = (segments.recovery.take(), self.next.as_mut()) {
            for (word, learned) in data.iter_mut().zip(recovery.bits) {
                *word |= learned;
            }
        }
        if success {
            self.stage(segments, role);
        }
        segments.track_identities = false;
        for run in segments.visible_mut() {
            run.covered = false;
        }
    }

    fn stage(&mut self, segments: &Segments, role: &str) {
        let Some(bank) = self.bank else { return };
        let Some(data) = self.next.as_mut() else {
            return;
        };
        if self.source_cut.checked_add(1) != Some(segments.latest_cut)
            || segments.check().is_err()
            || segments.visible().any(|run| run.wide.start != run.wide.end)
        {
            return;
        }
        data[WORDS..WORDS + FLAGS].fill(0);
        for (i, run) in segments.visible().enumerate() {
            if run.covered {
                data[WORDS + i / 64] |= 1u64 << (i % 64);
            }
        }
        let Some(target) = slot(bank, segments.latest_cut) else {
            return;
        };
        let Some(tag) = checksum(segments, role, &self.pin, data) else {
            return;
        };
        // No admission happens here. A subsequent writer authenticates the
        // *committed* incoming role and validates a private copy against it.
        // A torn candidate, rollback or different successor is a cache miss.
        let (raw, stamp) = target.split_at(STATE);
        for (out, &word) in raw.iter().zip(data.iter()) {
            out.store(word, Ordering::Relaxed);
        }
        for (out, word) in stamp.iter().zip(tag) {
            out.store(word, Ordering::Release);
        }
    }
}
