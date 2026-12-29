//! Optional, process-family-local negatives for ordinary writer probes.
//!
//! One preloader owns the lifetime of the anonymous mapping. Only its admitted
//! children see the data. Only the two parity candidates per identity role
//! can cross an orderly supervisor restart. Run filters and audit grants
//! stay local. No slot establishes that another child reached COMMIT.
use super::{Run, Segments};
use sha2::{Digest, Sha256};
use std::sync::OnceLock;
use std::sync::atomic::{AtomicU64, Ordering};

const WORDS: usize = (1 << 16) / u64::BITS as usize;
const SLOT: usize = WORDS + 4;
// At most four ready runs and one merging triple at each of 64 levels.
const BANK: usize = SLOT * 7 * 64;
const LINEAGE: usize = BANK * 2 + super::identity::BANK * 2;
const LENGTH: usize = LINEAGE + super::identity::lineage::BANK;
static SHARED: OnceLock<Option<&'static [AtomicU64]>> = OnceLock::new();

#[cfg(all(target_os = "linux", target_pointer_width = "64"))]
fn allocate() -> Option<&'static [AtomicU64]> {
    use std::ffi::{c_int, c_void};
    unsafe extern "C" {
        fn mmap(
            addr: *mut c_void,
            len: usize,
            prot: c_int,
            flags: c_int,
            fd: c_int,
            offset: i64,
        ) -> *mut c_void;
    }
    // Linux x86-64 and arm64 PROT_READ|WRITE, MAP_SHARED|MAP_ANONYMOUS.
    if !cfg!(any(target_arch = "x86_64", target_arch = "aarch64")) {
        return None;
    }
    // SAFETY: anonymous, page-aligned, zero-initialized read/write mapping of
    // exactly LENGTH words, retained until process exit. Every shared access
    // (including after fork) is an aligned, lock-free 64-bit atomic operation.
    unsafe {
        let p = mmap(
            std::ptr::null_mut(),
            LENGTH * size_of::<AtomicU64>(),
            3,
            0x21,
            -1,
            0,
        );
        if p.is_null() || p as isize == -1 {
            return None;
        }
        Some(std::slice::from_raw_parts(p.cast::<AtomicU64>(), LENGTH))
    }
}

#[cfg(not(all(target_os = "linux", target_pointer_width = "64")))]
fn allocate() -> Option<&'static [AtomicU64]> {
    None
}

/// Pre-fork opt-in. No database context or request authority is accepted.
#[unsafe(no_mangle)]
pub extern "C" fn rhx_prepare_run_hints() -> std::ffi::c_int {
    std::panic::catch_unwind(|| {
        if SHARED.get_or_init(allocate).is_none() { return 0; }
        super::identity::lineage::remember_parent();
        1
    }).unwrap_or(0)
}

#[derive(Clone, Debug)]
pub(super) struct Bits(Box<[u64; WORDS]>);

impl Bits {
    pub(super) fn empty() -> Self {
        Self(Box::new([0; WORDS]))
    }

    pub(super) fn add(&mut self, signature: [u16; 3]) {
        for bit in signature {
            self.0[bit as usize / 64] |= 1u64 << (bit % 64);
        }
    }

    pub(super) fn possible(&self, signature: [u16; 3]) -> bool {
        signature
            .into_iter()
            .all(|bit| self.0[bit as usize / 64] & (1u64 << (bit % 64)) != 0)
    }

    fn checksum(&self, run: &Run, name: &str, base: u64) -> Option<[u64; 4]> {
        // Run includes every root identity, page digest, bounds, consumed
        // prefix, cut range and persisted filter. The extra bits themselves
        // never enter a serialized Run. Exclude neither deletion nor old cuts.
        let mut h = Sha256::new();
        h.update(b"rhx.ordinary.run-negatives.1\0");
        h.update(name.as_bytes());
        h.update(base.to_le_bytes());
        h.update(serde_json::to_vec(run).ok()?);
        for &word in self.0.iter() {
            h.update(word.to_le_bytes());
        }
        let tag = h.finalize();
        Some(std::array::from_fn(|i| {
            u64::from_le_bytes(tag[8 * i..8 * i + 8].try_into().unwrap())
        }))
    }
}

pub(super) fn bank(name: &str) -> Option<&'static [AtomicU64]> {
    let words = (*SHARED.get()?)?;
    match name {
        "current" => Some(&words[..BANK]),
        "events" => Some(&words[BANK..2 * BANK]),
        _ => None,
    }
}

pub(super) fn lineage_bank() -> Option<&'static [AtomicU64]> {
    (*SHARED.get()?)?.get(LINEAGE..)
}

pub(super) fn identity_bank(name: &str) -> Option<&'static [AtomicU64]> {
    let words = (*SHARED.get()?)?.get(2 * BANK..)?;
    match name {
        "current" => words.get(..super::identity::BANK),
        "events" => words.get(super::identity::BANK..2 * super::identity::BANK),
        _ => None,
    }
}

/// The preloader alone may offer the identity candidates, once while the
/// mapping is fresh. No lineage assignment, cut, owner or proof can be set
/// via a request. Each consumer still has to match the authenticated source
/// in identity::restore. Keep this copy strictly outside SQLite and the API.
const IMAGE_BYTES: usize = 2 * super::identity::BANK * size_of::<u64>();
static ADOPTED: OnceLock<()> = OnceLock::new();

fn identity_image() -> Option<&'static [AtomicU64]> {
    if !super::identity::lineage::parent() {
        return None;
    }
    (*SHARED.get()?)?.get(2 * BANK..LINEAGE)
}

/// # Safety
/// The supervisor owns a readable buffer of exactly `size` bytes for this
/// call. It must finish before forking any reader or writer.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn rhx_adopt_ordinary_slots(data: *const u8, size: usize) -> i32 {
    if size != IMAGE_BYTES || data.is_null() {
        return 0;
    }
    let Some(words) = identity_image() else { return 0 };
    if !lineage_bank().is_some_and(|b| b.iter().all(|v| v.load(Ordering::Acquire) == 0))
        || words.iter().any(|v| v.load(Ordering::Acquire) != 0)
        || ADOPTED.set(()).is_err()
    {
        return 0;
    }
    // SAFETY: exact size, no retained pointer. No alignment requirement.
    let image = unsafe { std::slice::from_raw_parts(data, size) };
    for (cell, bytes) in words.iter().zip(image.chunks_exact(8)) {
        let mut raw = [0u8; 8];
        raw.copy_from_slice(bytes);
        cell.store(u64::from_le_bytes(raw), Ordering::Release);
    }
    1
}

/// # Safety
/// The supervisor owns an exclusive writable buffer of exactly `size`
/// bytes until this call returns, after every child has been reaped.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn rhx_copy_ordinary_slots(data: *mut u8, size: usize) -> i32 {
    if size != IMAGE_BYTES || data.is_null() {
        return 0;
    }
    let Some(words) = identity_image() else { return 0 };
    // SAFETY: exclusive, length checked, no retained pointer.
    let image = unsafe { std::slice::from_raw_parts_mut(data, size) };
    let mut any = 0;
    for (cell, bytes) in words.iter().zip(image.chunks_exact_mut(8)) {
        let word = cell.load(Ordering::Acquire);
        any |= word;
        bytes.copy_from_slice(&word.to_le_bytes());
    }
    i32::from(any != 0)
}

fn slot(bank: &[AtomicU64], index: usize) -> Option<&[AtomicU64]> {
    let start = index.checked_mul(SLOT)?;
    bank.get(start..start.checked_add(SLOT)?)
}

fn restore(slot: &[AtomicU64], run: &Run, name: &str, base: u64) -> Option<Bits> {
    let tag = std::array::from_fn(|i| slot[WORDS + i].load(Ordering::Acquire));
    if tag == [0; 4] {
        return None;
    }
    let mut bits = Bits::empty();
    for (target, word) in bits.0.iter_mut().zip(slot) {
        *target = word.load(Ordering::Relaxed);
    }
    // A crash, lost race, shorter/longer run list or aborted transaction
    // can only turn this into a miss. Always verify the private copy.
    (bits.checksum(run, name, base)? == tag).then_some(bits)
}

fn publish(slot: &[AtomicU64], bits: Bits, run: &Run, name: &str, base: u64) {
    let Some(tag) = bits.checksum(run, name, base) else {
        return;
    };
    for (target, word) in slot.iter().zip(bits.0.iter()) {
        target.store(*word, Ordering::Relaxed);
    }
    for (target, word) in slot[WORDS..].iter().zip(tag) {
        target.store(word, Ordering::Release);
    }
}

impl Segments {
    pub(super) fn visible_mut(&mut self) -> impl Iterator<Item = &mut Run> {
        self.levels.iter_mut().flat_map(|l| {
            l.ready.iter_mut().chain(
                l.merging
                    .iter_mut()
                    .flat_map(|m| [&mut m.left, &mut m.right, &mut m.output]),
            )
        })
    }

    pub(super) fn load_hints(&mut self, bank: &[AtomicU64], name: &str) -> u64 {
        self.track_new_runs = true;
        let mut restored = 0;
        let base = self.base_cut;
        for (i, run) in self.visible_mut().enumerate() {
            run.hint = slot(bank, i).and_then(|s| restore(s, run, name, base));
            restored += u64::from(run.hint.is_some());
        }
        restored
    }

    pub(super) fn finish_hints(&mut self, bank: &[AtomicU64], name: &str, success: bool) {
        self.track_new_runs = false;
        let base = self.base_cut;
        for (i, run) in self.visible_mut().enumerate() {
            if let Some(bits) = run.hint.take() {
                if success && let Some(s) = slot(bank, i) {
                    publish(s, bits, run, name, base);
                }
            }
        }
    }
}
