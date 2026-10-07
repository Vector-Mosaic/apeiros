//! Byte-bounded, SQLite-free lexical preparation for the retained bulk builder.
//!
//! A field is a stream, not a `FieldFacts` allocation. The caller commits each
//! result and its successor cursor together, retains folded text blocks, and
//! publishes its native-sorted/deduplicated membership run. It must not collect all chunks
//! of a field (or all positions of a hot gram) back into an unbounded structure.
//! Distinct fields can run concurrently; the next chunk of one field depends on
//! its preceding committed cursor. Physical ordinals do not replace scientific
//! identities, which remain in the authenticated Core source catalog.
use crate::model::Folder;
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::mem::size_of;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex, mpsc};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

/// Constant-size resume state. `raw_bytes` includes bytes held in `pending`;
/// the next input starts at that offset, NOT at raw_bytes - pending_len.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct FoldCursor {
    pub raw_bytes: u64,
    pub folded_scalars: u64,
    pub tail: Vec<char>,
    pub pending: Vec<u8>,
    pub finished: bool,
}

impl FoldCursor {
    pub fn validate(&self) -> Result<(), String> {
        if self.tail.len() != self.folded_scalars.min(2) as usize {
            return Err("bulk cursor folded suffix length is inconsistent".into());
        }
        if self.pending.len() > 3 || self.raw_bytes < self.pending.len() as u64 {
            return Err("bulk cursor UTF-8 suffix is inconsistent".into());
        }
        if !self.pending.is_empty() {
            let error = std::str::from_utf8(&self.pending)
                .err()
                .ok_or("bulk cursor has a complete pending scalar")?;
            if error.valid_up_to() != 0 || error.error_len().is_some() || self.finished {
                return Err("bulk cursor pending bytes are not an incomplete UTF-8 prefix".into());
            }
        }
        Ok(())
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PrepareJob {
    pub unit: u64,
    pub source: u64,
    pub field: u32,
    pub segment: u64,
    pub request_digest: [u8; 32],
    pub cursor: FoldCursor,
    pub final_chunk: bool,
    pub bytes: Vec<u8>,
}

/// Fixed-size occurrence row; unused scalar slots are zero. Short grams are
/// occurrences here, not a whole-field in-memory set. External merge dedupes
/// their membership. Trigram positions preserve folded-scalar start offsets.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Gram {
    pub width: u8,
    pub scalars: [char; 3],
    pub start: u64,
}

impl Gram {
    pub fn text(&self) -> String {
        self.scalars[..self.width as usize].iter().collect()
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PreparedChunk {
    pub unit: u64,
    pub source: u64,
    pub field: u32,
    pub segment: u64,
    pub request_digest: [u8; 32],
    pub next: FoldCursor,
    pub folded_utf8: String,
    pub grams: Vec<Gram>,
}

/// Durable text half of a sorted-v2 preparation result. The descriptor binds the
/// exact native-ordered gram bytes; it is not a claim that a hash proves their
/// correspondence to text. That correspondence is established by preparation.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PreparedText {
    pub unit: u64,
    pub source: u64,
    pub field: u32,
    pub segment: u64,
    pub request_digest: [u8; 32],
    pub next: FoldCursor,
    pub generated_occurrences: u64,
    pub sorted_records: u64,
    pub gram_bytes: u64,
    pub gram_digest: [u8; 32],
    pub first_key: Vec<u8>,
    pub last_key: Vec<u8>,
    pub folded_utf8: String,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PreparedSorted {
    pub text: PreparedText,
    pub gram_run: Vec<u8>,
}

/// Sort native keys in the worker that derived the occurrences. Only a bounded
/// chunk is resident; arbitrary fields continue through committed FoldCursors.
/// Fixed-width keys avoid a heap allocation per occurrence and make sort scratch
/// a known part of the pool reservation. UTF8/NUL encoding is owned by gram_key.
pub fn sort_prepared(chunk: PreparedChunk, cancel: &AtomicBool) -> Result<PreparedSorted, String> {
    #[derive(Clone, Eq, PartialEq)]
    struct Key {
        bytes: [u8; 24],
        length: u8,
    }
    impl Ord for Key {
        fn cmp(&self, other: &Self) -> std::cmp::Ordering {
            self.bytes[..self.length as usize].cmp(&other.bytes[..other.length as usize])
        }
    }
    impl PartialOrd for Key {
        fn partial_cmp(&self, other: &Self) -> Option<std::cmp::Ordering> {
            Some(self.cmp(other))
        }
    }
    stopped(cancel)?;
    let generated_occurrences = chunk.grams.len() as u64;
    let mut keys = Vec::new();
    keys.try_reserve_exact(chunk.grams.len())
        .map_err(|_| "cannot reserve bounded sort keys")?;
    for gram in &chunk.grams {
        stopped(cancel)?;
        let key = crate::native_blocks::gram_key(
            &gram.text(),
            if gram.width < 3 { 0 } else { gram.start },
        )?;
        if key.len() > 24 {
            return Err("native gram key exceeds scalar envelope".into());
        }
        let mut bytes = [0; 24];
        bytes[..key.len()].copy_from_slice(&key);
        keys.push(Key {
            bytes,
            length: key.len() as u8,
        });
    }
    // This sort is bounded by admitted max_chunk_bytes and its conservative
    // expansion reservation. Qualification owns its worst-unit stop latency.
    keys.sort_unstable();
    stopped(cancel)?;
    keys.dedup();
    let bytes = keys
        .iter()
        .try_fold(0usize, |n, key| n.checked_add(16 + key.length as usize))
        .ok_or("sorted run extent overflow")?;
    let mut gram_run = Vec::new();
    gram_run
        .try_reserve_exact(bytes)
        .map_err(|_| "cannot reserve bounded sorted run")?;
    for key in &keys {
        stopped(cancel)?;
        gram_run.extend_from_slice(&(key.length as u64).to_le_bytes());
        gram_run.extend_from_slice(&0u64.to_le_bytes());
        gram_run.extend_from_slice(&key.bytes[..key.length as usize]);
    }
    let text = PreparedText {
        unit: chunk.unit,
        source: chunk.source,
        field: chunk.field,
        segment: chunk.segment,
        request_digest: chunk.request_digest,
        next: chunk.next,
        generated_occurrences,
        sorted_records: keys.len() as u64,
        gram_bytes: gram_run.len() as u64,
        gram_digest: Sha256::digest(&gram_run).into(),
        first_key: keys
            .first()
            .map(|k| k.bytes[..k.length as usize].to_vec())
            .unwrap_or_default(),
        last_key: keys
            .last()
            .map(|k| k.bytes[..k.length as usize].to_vec())
            .unwrap_or_default(),
        folded_utf8: chunk.folded_utf8,
    };
    Ok(PreparedSorted { text, gram_run })
}

fn stopped(cancel: &AtomicBool) -> Result<(), String> {
    if cancel.load(Ordering::Acquire) {
        Err("bulk preparation cancelled".into())
    } else {
        Ok(())
    }
}

/// Maximum output scalars per input byte, deliberately conservative. The exact
/// admitted Folder may expand or erase mappings; there is no guessed Unicode
/// expansion constant and no new limit on total field length.
fn expansion(folder: &Folder) -> usize {
    folder
        .mappings
        .values()
        .map(|value| value.chars().count())
        .max()
        .unwrap_or(1)
        .max(1)
}

fn output_bound(job: &PrepareJob, expand: usize) -> Result<usize, String> {
    job.bytes
        .len()
        .checked_add(job.cursor.pending.len())
        .and_then(|bytes| bytes.checked_mul(expand))
        .ok_or_else(|| "bulk preparation working envelope overflows".into())
}

/// Pure bounded unit. Only the caller makes a returned cursor durable. Errors,
/// malformed UTF-8 and cancellation publish no successor or partial result.
pub fn prepare_chunk(
    folder: &Folder,
    job: &PrepareJob,
    cancel: &AtomicBool,
) -> Result<PreparedChunk, String> {
    prepare_bounded(folder, job, cancel, expansion(folder))
}

fn prepare_bounded(
    folder: &Folder,
    job: &PrepareJob,
    cancel: &AtomicBool,
    expand: usize,
) -> Result<PreparedChunk, String> {
    stopped(cancel)?;
    job.cursor.validate()?;
    if job.cursor.finished {
        return Err("bulk field already finished".into());
    }
    let raw_bytes = job
        .cursor
        .raw_bytes
        .checked_add(job.bytes.len() as u64)
        .ok_or("bulk field byte offset overflow")?;
    let max_scalars = output_bound(job, expand)?;
    let mut folded_utf8 = String::new();
    folded_utf8
        .try_reserve_exact(
            max_scalars
                .checked_mul(4)
                .ok_or("bulk text envelope overflow")?,
        )
        .map_err(|_| "cannot reserve bounded bulk text buffer")?;
    let mut grams = Vec::new();
    grams
        .try_reserve_exact(
            max_scalars
                .checked_mul(3)
                .ok_or("bulk gram envelope overflow")?,
        )
        .map_err(|_| "cannot reserve bounded bulk gram buffer")?;
    let mut next = job.cursor.clone();
    next.raw_bytes = raw_bytes;
    next.pending.clear();
    let mut emit = |scalar: char| -> Result<(), String> {
        stopped(cancel)?;
        let position = next.folded_scalars;
        next.folded_scalars = position
            .checked_add(1)
            .ok_or("bulk folded position overflow")?;
        folded_utf8.push(scalar);
        grams.push(Gram {
            width: 1,
            scalars: [scalar, '\0', '\0'],
            start: position,
        });
        if let Some(previous) = next.tail.last() {
            grams.push(Gram {
                width: 2,
                scalars: [*previous, scalar, '\0'],
                start: position - 1,
            });
        }
        if next.tail.len() == 2 {
            grams.push(Gram {
                width: 3,
                scalars: [next.tail[0], next.tail[1], scalar],
                start: position - 2,
            });
            next.tail.remove(0);
        }
        next.tail.push(scalar);
        Ok(())
    };
    let mut consume = |text: &str| -> Result<(), String> {
        for original in text.chars() {
            // Check even when a mapping deletes every scalar in this input.
            stopped(cancel)?;
            folder.try_fold_scalar(original, &mut emit)?;
        }
        Ok(())
    };
    // Decode a saved partial scalar without concatenating/copying the full input.
    let mut offset = 0;
    if !job.cursor.pending.is_empty() {
        let mut prefix = [0u8; 4];
        let mut length = job.cursor.pending.len();
        prefix[..length].copy_from_slice(&job.cursor.pending);
        loop {
            match std::str::from_utf8(&prefix[..length]) {
                Ok(text) => {
                    consume(text)?;
                    break;
                }
                Err(error) if error.error_len().is_some() => {
                    return Err("bulk field contains invalid UTF-8".into());
                }
                Err(_) if offset == job.bytes.len() => {
                    if job.final_chunk {
                        return Err("bulk field ends in truncated UTF-8".into());
                    }
                    next.pending.extend_from_slice(&prefix[..length]);
                    next.finished = false;
                    return Ok(PreparedChunk {
                        unit: job.unit,
                        source: job.source,
                        field: job.field,
                        segment: job.segment,
                        request_digest: job.request_digest,
                        next,
                        folded_utf8,
                        grams,
                    });
                }
                Err(_) => {
                    if length == prefix.len() {
                        return Err("bulk UTF-8 prefix exceeds one scalar".into());
                    }
                    prefix[length] = job.bytes[offset];
                    length += 1;
                    offset += 1;
                }
            }
        }
    }
    let suffix = &job.bytes[offset..];
    let pending = match std::str::from_utf8(suffix) {
        Ok(text) => {
            consume(text)?;
            &[][..]
        }
        Err(error) => {
            if error.error_len().is_some() {
                return Err("bulk field contains invalid UTF-8".into());
            }
            if job.final_chunk {
                return Err("bulk field ends in truncated UTF-8".into());
            }
            let (valid, pending) = suffix.split_at(error.valid_up_to());
            consume(std::str::from_utf8(valid).map_err(|_| "invalid bulk UTF-8 prefix")?)?;
            pending
        }
    };
    next.pending.extend_from_slice(pending);
    next.finished = job.final_chunk;
    next.validate()?;
    stopped(cancel)?;
    Ok(PreparedChunk {
        unit: job.unit,
        source: job.source,
        field: job.field,
        segment: job.segment,
        request_digest: job.request_digest,
        next,
        folded_utf8,
        grams,
    })
}

#[derive(Clone, Debug)]
pub struct PoolLimits {
    pub workers: usize,
    pub max_inflight: usize,
    /// Caller-assigned share of the ONE aggregate build budget. Includes input,
    /// worst-case output, one encoded result and queue/scratch overhead until the
    /// consumer drops Completion. Folder/OS/SQLite/controller budgets are owned
    /// by the aggregate coordinator, not silently borrowed here.
    pub memory_bytes: usize,
    pub max_chunk_bytes: usize,
}

struct QueueState {
    jobs: VecDeque<QueuedJob>,
    reserved: usize,
    inflight: usize,
    closed: bool,
}
struct Shared {
    state: Mutex<QueueState>,
    ready: Condvar,
    cancel: AtomicBool,
}
struct Credit {
    shared: Arc<Shared>,
    bytes: usize,
}
impl Drop for Credit {
    fn drop(&mut self) {
        let mut state = self
            .shared
            .state
            .lock()
            .unwrap_or_else(|error| error.into_inner());
        state.reserved -= self.bytes;
        state.inflight -= 1;
    }
}
struct QueuedJob {
    job: PrepareJob,
    credit: Credit,
}

/// The credit remains held while the consumer encodes/commits the result. Do not
/// clone its vectors into an unbudgeted reorder map. Drain completions whenever
/// try_submit reports Busy: submission NEVER waits for result-held credits.
pub struct Completion {
    pub unit: u64,
    pub result: Result<PreparedSorted, String>,
    _credit: Credit,
}

#[derive(Debug, PartialEq, Eq)]
pub enum AdmissionError {
    Busy,
    Closed,
    Invalid(String),
}
#[derive(Debug)]
pub struct RejectedJob {
    pub reason: AdmissionError,
    pub job: PrepareJob,
}

pub struct PreparePool {
    shared: Arc<Shared>,
    receiver: mpsc::Receiver<Completion>,
    handles: Vec<JoinHandle<()>>,
    limits: PoolLimits,
    expand: usize,
}

impl PreparePool {
    pub fn new(folder: Arc<Folder>, limits: PoolLimits) -> Result<Self, String> {
        if limits.workers == 0
            || limits.max_inflight == 0
            || limits.memory_bytes == 0
            || limits.max_chunk_bytes == 0
        {
            return Err("bulk pool limits must be positive".into());
        }
        let expand = expansion(&folder);
        let shared = Arc::new(Shared {
            state: Mutex::new(QueueState {
                jobs: VecDeque::new(),
                reserved: 0,
                inflight: 0,
                closed: false,
            }),
            ready: Condvar::new(),
            cancel: AtomicBool::new(false),
        });
        let (sender, receiver) = mpsc::channel();
        let mut handles = Vec::new();
        for index in 0..limits.workers {
            let shared_worker = Arc::clone(&shared);
            let folder = Arc::clone(&folder);
            let sender = sender.clone();
            match thread::Builder::new()
                .name(format!("rh-bulk-prepare-{index}"))
                .spawn(move || {
                    loop {
                        let queued = {
                            let mut state = shared_worker
                                .state
                                .lock()
                                .unwrap_or_else(|error| error.into_inner());
                            loop {
                                if state.closed {
                                    return;
                                }
                                if let Some(job) = state.jobs.pop_front() {
                                    break job;
                                }
                                state = shared_worker
                                    .ready
                                    .wait(state)
                                    .unwrap_or_else(|error| error.into_inner());
                            }
                        };
                        let result = catch_unwind(AssertUnwindSafe(|| {
                            prepare_bounded(&folder, &queued.job, &shared_worker.cancel, expand)
                                .and_then(|chunk| sort_prepared(chunk, &shared_worker.cancel))
                        }))
                        .unwrap_or_else(|_| {
                            Err("bulk preparation worker panic; unit not committed".into())
                        });
                        let unit = queued.job.unit;
                        drop(queued.job);
                        let complete = Completion {
                            unit,
                            result,
                            _credit: queued.credit,
                        };
                        // Unbounded channel, bounded by credits + max_inflight. Sends
                        // never block cancellation or create a submit/drain cycle.
                        if sender.send(complete).is_err() {
                            return;
                        }
                    }
                }) {
                Ok(handle) => handles.push(handle),
                Err(error) => {
                    shared
                        .state
                        .lock()
                        .unwrap_or_else(|error| error.into_inner())
                        .closed = true;
                    shared.cancel.store(true, Ordering::Release);
                    shared.ready.notify_all();
                    for handle in handles {
                        let _ = handle.join();
                    }
                    return Err(format!("cannot start bulk preparation worker: {error}"));
                }
            }
        }
        drop(sender);
        Ok(Self {
            shared,
            receiver,
            handles,
            limits,
            expand,
        })
    }

    pub fn validate_job(&self, job: &PrepareJob) -> Result<usize, String> {
        job.cursor.validate()?;
        if job.cursor.finished {
            return Err("bulk field already finished".into());
        }
        if job.bytes.len() > self.limits.max_chunk_bytes {
            return Err("bulk chunk exceeds configured unit size; split the field".into());
        }
        let scalars = output_bound(&job, self.expand)?;
        // Vec<Gram> + folded UTF8 + simultaneously encoded frame. Capacity
        // of caller-owned Vec is charged, not only its logical length.
        let bytes = scalars
            // Occurrences + fixed sort keys + encoded run + nested/outer wire
            // buffers and their simultaneous result copies. No uncharged Vec
            // growth: every large allocation uses exact reservation.
            .checked_mul(3 * size_of::<Gram>() + 3 * 32 + 3 * 40 * 3 + 4 * 4)
            .and_then(|output| output.checked_add(job.bytes.capacity()))
            .and_then(|total| {
                job.cursor
                    .tail
                    .capacity()
                    .checked_mul(size_of::<char>())
                    .and_then(|tail| total.checked_add(tail))
            })
            .and_then(|total| total.checked_add(job.cursor.pending.capacity()))
            .and_then(|total| total.checked_add(2048))
            .ok_or("bulk working envelope overflow")?;
        if bytes > self.limits.memory_bytes {
            return Err("bulk unit cannot fit assigned memory; reduce chunk size".into());
        }
        Ok(bytes)
    }

    /// Wire upper bound used to reject a unit before admission if no response
    /// call can contain it. Caller splits units, never truncates a result.
    pub fn encoded_result_bound(&self, job: &PrepareJob) -> Result<usize, String> {
        output_bound(job, self.expand)?
            .checked_mul(4 + 3 * 40)
            .and_then(|bytes| bytes.checked_add(1024))
            .ok_or_else(|| "bulk wire envelope overflow".into())
    }

    pub fn try_submit(&self, job: PrepareJob) -> Result<(), RejectedJob> {
        let envelope = self.validate_job(&job);
        let bytes = match envelope {
            Ok(bytes) => bytes,
            Err(error) => {
                return Err(RejectedJob {
                    reason: AdmissionError::Invalid(error),
                    job,
                });
            }
        };
        let mut state = self
            .shared
            .state
            .lock()
            .unwrap_or_else(|error| error.into_inner());
        if state.closed || self.shared.cancel.load(Ordering::Acquire) {
            return Err(RejectedJob {
                reason: AdmissionError::Closed,
                job,
            });
        }
        if state.inflight >= self.limits.max_inflight
            || bytes > self.limits.memory_bytes - state.reserved
        {
            return Err(RejectedJob {
                reason: AdmissionError::Busy,
                job,
            });
        }
        state.reserved += bytes;
        state.inflight += 1;
        state.jobs.push_back(QueuedJob {
            job,
            credit: Credit {
                shared: Arc::clone(&self.shared),
                bytes,
            },
        });
        drop(state);
        self.shared.ready.notify_one();
        Ok(())
    }

    pub fn try_receive(&self) -> Result<Completion, mpsc::TryRecvError> {
        self.receiver.try_recv()
    }
    pub fn receive_timeout(&self, timeout: Duration) -> Result<Completion, mpsc::RecvTimeoutError> {
        self.receiver.recv_timeout(timeout)
    }
    pub fn usage(&self) -> (usize, usize) {
        let state = self
            .shared
            .state
            .lock()
            .unwrap_or_else(|error| error.into_inner());
        (state.reserved, state.inflight)
    }

    /// Terminal cancellation of this pool. Unstarted units are discarded, not
    /// acknowledged; manifest cursors do not advance. Running units see cancel
    /// inside UTF8/folding loops. Resume opens a new pool from durable cursors.
    pub fn cancel(&self) {
        self.shared.cancel.store(true, Ordering::Release);
        let queued = {
            let mut state = self
                .shared
                .state
                .lock()
                .unwrap_or_else(|error| error.into_inner());
            state.closed = true;
            std::mem::take(&mut state.jobs)
        };
        self.shared.ready.notify_all();
        // Credit::drop takes the mutex: never drop queued credits under it.
        drop(queued);
    }
}

impl Drop for PreparePool {
    fn drop(&mut self) {
        self.cancel();
        for handle in self.handles.drain(..) {
            let _ = handle.join();
        }
    }
}

/// The caller separately budgets these aggregate transport buffers alongside
/// PoolLimits.memory_bytes, original Core extraction, Folder and SQLite. A batch
/// is bounded for transport; it is not a maximum scientific document/field size.
#[derive(Clone, Debug)]
pub struct DriverLimits {
    pub pool: PoolLimits,
    pub max_frame_payload: usize,
    pub max_batch_input: usize,
    pub max_batch_frames: usize,
    pub max_response_bytes: usize,
    /// Scheduling deadline checked between bounded units/frames. Unit encode /
    /// decode time must itself be qualified; this is not a preemptive timeout.
    pub max_call_time: Duration,
}

struct ActiveBatch {
    digest: [u8; 32],
    total: u64,
    emitted: u64,
    failed: u64,
    waiting: VecDeque<PrepareJob>,
    outstanding: BTreeMap<u64, [u8; 32]>,
    ready: VecDeque<Completion>,
}

/// Closed binary batch/poll driver for one connection's persistent worker pool.
/// New input is completely checked before acceptance. No new batch is accepted
/// until the preceding batch has emitted every result/error. Empty input polls.
/// Results can arrive out of order; their exact unit/request identities bind them.
///
/// Returning a result is NOT a durable checkpoint. Core commits output and its
/// cursor together. Lost transport/process state resumes from Core's last durable
/// cursor; input and unacknowledged bounded units are not deleted by this driver.
pub struct Driver {
    pool: PreparePool,
    binding: crate::bulk_frame::Binding,
    limits: DriverLimits,
    active: Option<ActiveBatch>,
    cancelled: bool,
    issued: BTreeMap<u64, Issued>,
    acknowledged: Option<(u64, Issued)>,
}

#[derive(Clone, PartialEq, Eq)]
struct Issued {
    request: [u8; 32],
    response: [u8; 32],
}

impl Driver {
    pub fn new(
        folder: Arc<Folder>,
        binding: crate::bulk_frame::Binding,
        limits: DriverLimits,
    ) -> Result<Self, String> {
        let mut profile = [0u8; 32];
        if folder.digest.len() != 64 {
            return Err("bulk Folder digest is invalid".into());
        }
        for (slot, pair) in profile
            .iter_mut()
            .zip(folder.digest.as_bytes().chunks_exact(2))
        {
            let hex = |byte: u8| -> Result<u8, String> {
                match byte {
                    b'0'..=b'9' => Ok(byte - b'0'),
                    b'a'..=b'f' => Ok(byte - b'a' + 10),
                    _ => Err("bulk Folder digest is not canonical SHA256".into()),
                }
            };
            *slot = (hex(pair[0])? << 4) | hex(pair[1])?;
        }
        if profile != binding.casefold {
            return Err("bulk Folder differs from bound casefold identity".into());
        }
        if limits.max_frame_payload < 512
            || limits.max_batch_input < crate::bulk_frame::HEADER_BYTES
            || limits.max_batch_frames == 0
            || limits.max_response_bytes < 1024
            || limits.max_call_time.is_zero()
        {
            return Err("bulk driver transport limits are invalid".into());
        }
        let pool = PreparePool::new(folder, limits.pool.clone())?;
        Ok(Self {
            pool,
            binding,
            limits,
            active: None,
            cancelled: false,
            issued: BTreeMap::new(),
            acknowledged: None,
        })
    }

    pub fn usage(&self) -> (usize, usize) {
        self.pool.usage()
    }

    pub fn max_expansion(&self) -> usize {
        self.pool.expand
    }

    pub fn is_drained(&self) -> bool {
        self.issued.is_empty()
            && self.pool.usage().1 == 0
            && self
                .active
                .as_ref()
                .is_none_or(|batch| batch.outstanding.is_empty())
    }

    pub fn acknowledge(
        &mut self,
        unit: u64,
        request: [u8; 32],
        response: [u8; 32],
    ) -> Result<(), String> {
        let ticket = Issued { request, response };
        if self.acknowledged.as_ref() == Some(&(unit, ticket.clone())) {
            return Ok(());
        }
        if self.issued.get(&unit) != Some(&ticket) {
            return Err("prepared acknowledgment does not match issued result".into());
        }
        self.issued.remove(&unit);
        self.acknowledged = Some((unit, ticket));
        Ok(())
    }

    pub fn inspect_sorted(&self, bytes: &[u8]) -> Result<serde_json::Value, String> {
        use crate::bulk_frame as frame;
        let view = frame::decode_frame(bytes, &self.binding, self.limits.max_frame_payload)?;
        let response: [u8; 32] = Sha256::digest(bytes).into();
        let ticket = self
            .issued
            .get(&view.unit)
            .ok_or("prepared result was not issued by this driver")?;
        if ticket.response != response {
            return Err("prepared result differs from native-issued bytes".into());
        }
        let sorted = frame::decode_sorted(&view, &self.binding, self.limits.max_frame_payload)?;
        let text = &sorted.text;
        if text.request_digest != ticket.request {
            return Err("prepared result request differs from issued unit".into());
        }
        let hex = |bytes: &[u8]| bytes.iter().map(|b| format!("{b:02x}")).collect::<String>();
        Ok(
            serde_json::json!({"unit":text.unit,"source":text.source,"field":text.field,"segment":text.segment,
            "request_sha256":hex(&text.request_digest),"response_sha256":hex(&response),
            "text_sha256":crate::model::digest(sorted.text_bytes),"gram_sha256":hex(&text.gram_digest),
            "text_offset":sorted.text_offset,"text_bytes":sorted.text_bytes.len(),
            "gram_offset":sorted.gram_offset,"gram_bytes":sorted.gram_bytes.len(),
            "generated_occurrences":text.generated_occurrences,"sorted_records":text.sorted_records,
            "first_key":text.first_key,"last_key":text.last_key,
            "cursor":{"raw_bytes":text.next.raw_bytes,"folded_scalars":text.next.folded_scalars,
                "tail":text.next.tail.iter().map(|c|*c as u32).collect::<Vec<_>>(),
                "pending":text.next.pending,"finished":text.next.finished}}),
        )
    }

    pub fn batch(&mut self, input: &[u8]) -> Result<Vec<u8>, String> {
        use crate::bulk_frame as frame;
        if self.cancelled {
            return Err("bulk driver cancelled; reopen from durable Core cursor".into());
        }
        let start = Instant::now();
        let mut accepted = 0u64;
        // Header + 73-byte BatchState payload, always the final response frame.
        const STATE_BYTES: usize = 201;
        if !input.is_empty() {
            if !self.issued.is_empty() {
                return Err("prepared result awaits durable Core acknowledgment".into());
            }
            if self
                .active
                .as_ref()
                .is_some_and(|batch| !batch.outstanding.is_empty())
            {
                return Err("bulk batch still pending; poll with empty input".into());
            }
            if input.len() > self.limits.max_batch_input {
                return Err("bulk batch exceeds transport budget".into());
            }
            let mut offset = 0;
            let mut waiting = VecDeque::new();
            let mut outstanding = BTreeMap::new();
            let mut fields = BTreeSet::new();
            // This temporary accepted-input copy is bounded by max_batch_input
            // and max_batch_frames, reserved in the aggregate transport budget.
            while offset < input.len() {
                if start.elapsed() >= self.limits.max_call_time {
                    return Err("bulk batch admission exceeded call budget; split batch".into());
                }
                if waiting.len() >= self.limits.max_batch_frames {
                    return Err("bulk batch has too many units; split batch".into());
                }
                let (view, consumed) = frame::decode_prefix(
                    &input[offset..],
                    &self.binding,
                    self.limits.max_frame_payload,
                )?;
                let job = frame::decode_job(&view)?;
                self.pool.validate_job(&job)?;
                let output_bound = self.pool.encoded_result_bound(&job)?;
                if output_bound > self.limits.max_response_bytes - STATE_BYTES
                    || output_bound - frame::HEADER_BYTES > self.limits.max_frame_payload
                {
                    return Err(
                        "bulk unit output cannot fit transport budget; reduce chunk size".into(),
                    );
                }
                if outstanding.insert(job.unit, job.request_digest).is_some() {
                    return Err("duplicate bulk unit in batch".into());
                }
                if !fields.insert((job.source, job.field)) {
                    return Err("dependent chunks of one field cannot share a bulk batch".into());
                }
                waiting.push_back(job);
                offset += consumed;
            }
            accepted = waiting.len() as u64;
            let digest: [u8; 32] = Sha256::digest(input).into();
            let mut ready = VecDeque::new();
            ready
                .try_reserve_exact(waiting.len())
                .map_err(|_| "cannot reserve bounded completion queue")?;
            self.active = Some(ActiveBatch {
                digest,
                total: accepted,
                emitted: 0,
                failed: 0,
                waiting,
                outstanding,
                ready,
            });
        }

        let mut output = Vec::new();
        let mut staged = 0usize;
        let mut staged_errors = 0u64;
        let mut tickets = Vec::new();
        if let Some(batch) = self.active.as_mut() {
            loop {
                if start.elapsed() >= self.limits.max_call_time {
                    break;
                }
                while let Some(job) = batch.waiting.pop_front() {
                    match self.pool.try_submit(job) {
                        Ok(()) => {}
                        Err(RejectedJob {
                            reason: AdmissionError::Busy,
                            job,
                        }) => {
                            batch.waiting.push_front(job);
                            break;
                        }
                        // Whole-batch validation already admitted shape/envelope.
                        // Closed after cancellation is terminal, not a silent loss.
                        Err(_) => {
                            return Err(
                                "bulk pool closed after batch acceptance; resume durable cursor"
                                    .into(),
                            );
                        }
                    }
                    if start.elapsed() >= self.limits.max_call_time {
                        break;
                    }
                }
                if start.elapsed() >= self.limits.max_call_time {
                    break;
                }
                if staged == batch.ready.len() {
                    match self.pool.try_receive() {
                        Ok(result) => batch.ready.push_back(result),
                        Err(mpsc::TryRecvError::Empty) => break,
                        Err(mpsc::TryRecvError::Disconnected) if batch.outstanding.is_empty() => {
                            break;
                        }
                        Err(mpsc::TryRecvError::Disconnected) => {
                            return Err("bulk pool disconnected with uncommitted units".into());
                        }
                    }
                }
                let result = batch.ready.get(staged).ok_or("bulk completion missing")?;
                let request_digest = *batch
                    .outstanding
                    .get(&result.unit)
                    .ok_or("unexpected bulk completion identity")?;
                let needed = match &result.result {
                    Ok(chunk) => frame::sorted_frame_bytes(chunk)?,
                    Err(message) if message.len() <= 256 => {
                        frame::HEADER_BYTES + 42 + message.len()
                    }
                    Err(_) => return Err("bulk diagnostic exceeds closed error envelope".into()),
                };
                if needed > self.limits.max_response_bytes - STATE_BYTES - output.len() {
                    break;
                }
                let encoded = match &result.result {
                    Ok(chunk) => {
                        frame::encode_sorted(&self.binding, chunk, self.limits.max_frame_payload)?
                    }
                    Err(message) => frame::encode_unit_error(
                        &self.binding,
                        &frame::UnitError {
                            unit: result.unit,
                            request_digest,
                            code: 1,
                            message: message.clone(),
                        },
                        self.limits.max_frame_payload,
                    )?,
                };
                let required = output
                    .len()
                    .checked_add(encoded.len())
                    .ok_or("bulk batch response overflow")?;
                if required > output.capacity() {
                    let capacity = required
                        .max(output.capacity().saturating_mul(2))
                        .min(self.limits.max_response_bytes);
                    output
                        .try_reserve_exact(capacity - output.len())
                        .map_err(|_| "cannot reserve bounded batch response")?;
                }
                output.extend_from_slice(&encoded);
                if result.result.is_ok() {
                    tickets.push((
                        result.unit,
                        Issued {
                            request: request_digest,
                            response: Sha256::digest(&encoded).into(),
                        },
                    ));
                }
                staged += 1;
                if result.result.is_err() {
                    staged_errors += 1;
                }
                // Keep all completions and their credits until the entire
                // response (including its final state) has encoded successfully.
                // A later allocation/encode error cannot consume earlier rows.
                if staged == batch.outstanding.len() {
                    break;
                }
            }
        }
        let state = match &self.active {
            Some(batch) => frame::BatchState {
                batch_digest: batch.digest,
                accepted_this_call: accepted,
                accepted_total: batch.total,
                emitted_total: batch.emitted + staged as u64,
                pending: (batch.outstanding.len() - staged) as u64,
                failed_total: batch.failed + staged_errors,
                state: if batch.outstanding.len() == staged {
                    2
                } else {
                    1
                },
            },
            None => frame::BatchState::default(),
        };
        let encoded_state =
            frame::encode_batch_state(&self.binding, &state, self.limits.max_frame_payload)?;
        let required = output
            .len()
            .checked_add(encoded_state.len())
            .ok_or("bulk batch response overflow")?;
        if required > self.limits.max_response_bytes {
            return Err("bulk batch state exceeds response budget".into());
        }
        if required > output.capacity() {
            output
                .try_reserve_exact(required - output.len())
                .map_err(|_| "cannot reserve bounded batch state")?;
        }
        output.extend_from_slice(&encoded_state);
        for (unit, ticket) in tickets {
            self.issued.insert(unit, ticket);
        }
        if let Some(batch) = self.active.as_mut() {
            for _ in 0..staged {
                // Existence was checked above; this final transition allocates
                // nothing and is reached only with a complete valid response.
                let result = batch
                    .ready
                    .pop_front()
                    .expect("staged bulk completion missing");
                batch.outstanding.remove(&result.unit);
                drop(result);
            }
            batch.emitted += staged as u64;
            batch.failed += staged_errors;
        }
        Ok(output)
    }

    /// Terminal cancellation returns exact not-emitted unit IDs, including work
    /// already computed but not returned. Core resumes those from its durable
    /// cursors; it must NOT wait for a completion for every cancelled queued job.
    /// Already returned-but-uncommitted units are Core's responsibility as above.
    pub fn cancel(&mut self) -> Vec<u64> {
        self.cancelled = true;
        self.issued.clear();
        self.pool.cancel();
        match self.active.as_mut() {
            Some(batch) => {
                batch.waiting.clear();
                batch.ready.clear();
                batch.outstanding.keys().copied().collect()
            }
            None => Vec::new(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn folder() -> Folder {
        Folder::from_config(
            json!({"unicode_version":"test", "mappings":[[65,"a"],[88,""],[223,"ss"]]}),
        )
        .unwrap()
    }
    fn job(bytes: &[u8], cursor: FoldCursor, final_chunk: bool) -> PrepareJob {
        PrepareJob {
            unit: 0,
            source: 1,
            field: 2,
            segment: 0,
            request_digest: [3; 32],
            cursor,
            final_chunk,
            bytes: bytes.to_vec(),
        }
    }
    fn oracle(folder: &Folder, original: &str) -> (String, Vec<Gram>) {
        let text = folder.fold(original);
        let chars: Vec<char> = text.chars().collect();
        let mut grams = Vec::new();
        for end in 0..chars.len() {
            for width in 1..=3.min(end + 1) {
                let mut scalars = ['\0'; 3];
                scalars[..width].copy_from_slice(&chars[end + 1 - width..=end]);
                grams.push(Gram {
                    width: width as u8,
                    scalars,
                    start: (end + 1 - width) as u64,
                });
            }
        }
        (text, grams)
    }
    #[test]
    fn every_utf8_split_matches_whole_mapping_and_cross_chunk_grams() {
        let folder = folder();
        let source = "AXßxé🦀\0e\u{301}X";
        let expected = oracle(&folder, source);
        for split in 0..=source.len() {
            let first = prepare_chunk(
                &folder,
                &job(&source.as_bytes()[..split], FoldCursor::default(), false),
                &AtomicBool::new(false),
            )
            .unwrap();
            let second = prepare_chunk(
                &folder,
                &job(&source.as_bytes()[split..], first.next.clone(), true),
                &AtomicBool::new(false),
            )
            .unwrap();
            assert_eq!(
                format!("{}{}", first.folded_utf8, second.folded_utf8),
                expected.0
            );
            assert_eq!([first.grams, second.grams].concat(), expected.1);
            assert_eq!(second.next.raw_bytes, source.len() as u64);
            assert!(second.next.finished);
        }
    }
    #[test]
    fn single_bytes_resume_and_empty_deleted_chunks() {
        let folder = folder();
        let source = "AXXß🦀Xz";
        let mut cursor = FoldCursor::default();
        let mut text = String::new();
        let mut grams = Vec::new();
        for byte in source.as_bytes() {
            let result = prepare_chunk(
                &folder,
                &job(&[*byte], cursor, false),
                &AtomicBool::new(false),
            )
            .unwrap();
            cursor = result.next;
            text.push_str(&result.folded_utf8);
            grams.extend(result.grams);
            cursor.validate().unwrap();
        }
        let end = prepare_chunk(&folder, &job(&[], cursor, true), &AtomicBool::new(false)).unwrap();
        assert_eq!((text, grams), oracle(&folder, source));
        assert!(end.next.finished);
    }
    #[test]
    fn malformed_truncated_finished_and_cancelled_units_have_no_result() {
        let folder = folder();
        for bytes in [&[0xff][..], &[0xc0, 0xaf][..], &[0xe2, 0x82][..]] {
            assert!(
                prepare_chunk(
                    &folder,
                    &job(bytes, FoldCursor::default(), true),
                    &AtomicBool::new(false)
                )
                .is_err()
            );
        }
        let mut cursor = FoldCursor::default();
        cursor.finished = true;
        assert!(prepare_chunk(&folder, &job(b"a", cursor, true), &AtomicBool::new(false)).is_err());
        assert!(
            prepare_chunk(
                &folder,
                &job(b"XXX", FoldCursor::default(), true),
                &AtomicBool::new(true)
            )
            .is_err()
        );
    }
    #[test]
    fn credits_include_undrained_results_and_submission_never_waits() {
        let pool = PreparePool::new(
            Arc::new(folder()),
            PoolLimits {
                workers: 2,
                max_inflight: 1,
                memory_bytes: 100_000,
                max_chunk_bytes: 100,
            },
        )
        .unwrap();
        pool.try_submit(job(b"abc", FoldCursor::default(), true))
            .unwrap();
        let completion = pool.receive_timeout(Duration::from_secs(5)).unwrap();
        assert!(completion.result.is_ok());
        let rejected = pool
            .try_submit(job(b"d", FoldCursor::default(), true))
            .unwrap_err();
        assert_eq!(rejected.reason, AdmissionError::Busy);
        assert!(pool.usage().0 > 0);
        drop(completion);
        pool.try_submit(rejected.job).unwrap();
        drop(pool.receive_timeout(Duration::from_secs(5)).unwrap());
        assert_eq!(pool.usage(), (0, 0));
        pool.cancel();
        assert_eq!(
            pool.try_submit(job(b"e", FoldCursor::default(), true))
                .unwrap_err()
                .reason,
            AdmissionError::Closed
        );
    }
    #[test]
    fn small_budget_splits_units_not_scientific_field_length() {
        let pool = PreparePool::new(
            Arc::new(folder()),
            PoolLimits {
                workers: 1,
                max_inflight: 2,
                memory_bytes: 8192,
                max_chunk_bytes: 2,
            },
        )
        .unwrap();
        assert!(matches!(
            pool.try_submit(job(b"abc", FoldCursor::default(), false))
                .unwrap_err()
                .reason,
            AdmissionError::Invalid(_)
        ));
        let mut cursor = FoldCursor::default();
        for _ in 0..100 {
            pool.try_submit(job(b"aa", cursor, false)).unwrap();
            let completion = pool.receive_timeout(Duration::from_secs(5)).unwrap();
            cursor = completion.result.as_ref().unwrap().text.next.clone();
        }
        assert_eq!(cursor.folded_scalars, 200);
    }

    #[test]
    fn oversized_cursor_capacity_is_charged() {
        let pool = PreparePool::new(
            Arc::new(folder()),
            PoolLimits {
                workers: 1,
                max_inflight: 1,
                memory_bytes: 4096,
                max_chunk_bytes: 2,
            },
        )
        .unwrap();
        let mut request = job(b"a", FoldCursor::default(), true);
        request.cursor.pending = Vec::with_capacity(100_000);
        assert!(matches!(
            pool.try_submit(request).unwrap_err().reason,
            AdmissionError::Invalid(_)
        ));
    }

    fn driver() -> (Driver, crate::bulk_frame::Binding) {
        let folder = Arc::new(folder());
        let mut casefold = [0u8; 32];
        for (index, byte) in casefold.iter_mut().enumerate() {
            *byte = u8::from_str_radix(&folder.digest[index * 2..index * 2 + 2], 16).unwrap();
        }
        let binding = crate::bulk_frame::Binding {
            build: [7; 32],
            casefold,
        };
        let driver = Driver::new(
            folder,
            binding,
            DriverLimits {
                pool: PoolLimits {
                    workers: 2,
                    max_inflight: 3,
                    memory_bytes: 65_536,
                    max_chunk_bytes: 64,
                },
                max_frame_payload: 4096,
                max_batch_input: 16_384,
                max_batch_frames: 16,
                max_response_bytes: 4096,
                max_call_time: Duration::from_millis(100),
            },
        )
        .unwrap();
        (driver, binding)
    }

    fn response(
        bytes: &[u8],
        binding: &crate::bulk_frame::Binding,
    ) -> (crate::bulk_frame::BatchState, Vec<u64>, usize) {
        use crate::bulk_frame as frame;
        let mut offset = 0;
        let mut units = Vec::new();
        let mut errors = 0;
        let mut state = None;
        while offset < bytes.len() {
            let (view, used) = frame::decode_prefix(&bytes[offset..], binding, 4096).unwrap();
            assert!(state.is_none(), "state must be final response frame");
            match view.kind {
                frame::PREPARED_CHUNK => units.push(
                    frame::decode_sorted(&view, binding, 4096)
                        .unwrap()
                        .text
                        .unit,
                ),
                frame::UNIT_ERROR => {
                    units.push(frame::decode_unit_error(&view).unwrap().unit);
                    errors += 1;
                }
                frame::BATCH_STATE => state = Some(frame::decode_batch_state(&view).unwrap()),
                _ => panic!("unexpected result record"),
            }
            offset += used;
        }
        (state.unwrap(), units, errors)
    }

    #[test]
    fn batch_poll_keeps_results_across_response_caps() {
        let (mut driver, binding) = driver();
        let mut input = Vec::new();
        for id in 0..7 {
            let mut request = job(b"abcdefgh", FoldCursor::default(), true);
            request.unit = id;
            request.field = id as u32;
            input.extend(crate::bulk_frame::encode_job(&binding, &request, 4096).unwrap());
        }
        let first = driver.batch(&input).unwrap();
        assert!(first.len() <= 4096);
        assert!(first.capacity() <= 4096);
        let (mut state, units, errors) = response(&first, &binding);
        assert_eq!(state.accepted_this_call, 7);
        assert_eq!(errors, 0);
        let mut seen: BTreeSet<_> = units.into_iter().collect();
        let deadline = Instant::now() + Duration::from_secs(5);
        while state.pending != 0 {
            assert!(
                Instant::now() < deadline,
                "driver failed to drain bounded batch"
            );
            let next = driver.batch(&[]).unwrap();
            assert!(next.len() <= 4096);
            assert!(next.capacity() <= 4096);
            let (next_state, units, errors) = response(&next, &binding);
            assert_eq!(next_state.accepted_this_call, 0);
            assert_eq!(errors, 0);
            for unit in units {
                assert!(seen.insert(unit), "duplicate completion");
            }
            state = next_state;
            thread::yield_now();
        }
        assert_eq!(seen, (0..7).collect());
        assert_eq!(state.state, 2);
        assert_eq!(state.emitted_total, 7);
        assert_eq!(driver.usage(), (0, 0));
    }

    #[test]
    fn whole_batch_admission_is_atomic_and_worker_errors_are_explicit() {
        let (mut driver, binding) = driver();
        let mut request = job(b"abc", FoldCursor::default(), true);
        let encoded = crate::bulk_frame::encode_job(&binding, &request, 4096).unwrap();
        assert!(driver.batch(&[encoded.clone(), encoded].concat()).is_err());
        assert_eq!(driver.usage(), (0, 0));
        let (idle, _, _) = response(&driver.batch(&[]).unwrap(), &binding);
        assert_eq!(idle.state, 0);
        request.bytes = vec![0xff];
        let input = crate::bulk_frame::encode_job(&binding, &request, 4096).unwrap();
        let (mut state, _, mut errors) = response(&driver.batch(&input).unwrap(), &binding);
        let deadline = Instant::now() + Duration::from_secs(5);
        while state.pending != 0 {
            assert!(Instant::now() < deadline);
            let (next, _, count) = response(&driver.batch(&[]).unwrap(), &binding);
            errors += count;
            state = next;
            thread::yield_now();
        }
        assert_eq!(errors, 1);
        assert_eq!(state.failed_total, 1);
    }

    #[test]
    fn driver_cancel_reports_not_emitted_units_without_waiting_for_discarded_jobs() {
        let (mut driver, binding) = driver();
        let mut input = Vec::new();
        for id in 0..16 {
            let mut request = job(b"abcdefgh", FoldCursor::default(), true);
            request.unit = id;
            request.field = id as u32;
            input.extend(crate::bulk_frame::encode_job(&binding, &request, 4096).unwrap());
        }
        let (state, units, _) = response(&driver.batch(&input).unwrap(), &binding);
        let cancelled = driver.cancel();
        assert_eq!(cancelled.len() as u64, state.pending);
        assert_eq!(units.len() + cancelled.len(), 16);
        assert!(driver.batch(&[]).is_err());
        drop(driver);
    }

    #[test]
    fn late_response_failure_retains_every_staged_completion() {
        let (mut driver, binding) = driver();
        let mut outstanding = BTreeMap::new();
        for id in 1..=2 {
            let mut request = job(b"abcdefgh", FoldCursor::default(), true);
            request.unit = id;
            request.field = id as u32;
            outstanding.insert(id, request.request_digest);
            driver.pool.try_submit(request).unwrap();
        }
        let mut results = vec![
            driver.pool.receive_timeout(Duration::from_secs(5)).unwrap(),
            driver.pool.receive_timeout(Duration::from_secs(5)).unwrap(),
        ];
        results.sort_by_key(|result| result.unit);
        let original_bytes = results[1].result.as_ref().unwrap().text.gram_bytes;
        results[1].result.as_mut().unwrap().text.gram_bytes = u64::MAX;
        driver.active = Some(ActiveBatch {
            digest: [9; 32],
            total: 2,
            emitted: 0,
            failed: 0,
            waiting: VecDeque::new(),
            outstanding,
            ready: results.into(),
        });
        assert!(driver.batch(&[]).is_err());
        let active = driver.active.as_mut().unwrap();
        assert_eq!(active.emitted, 0);
        assert_eq!(active.outstanding.len(), 2);
        assert_eq!(active.ready.len(), 2);
        active.ready[1].result.as_mut().unwrap().text.gram_bytes = original_bytes;
        let (state, units, _) = response(&driver.batch(&[]).unwrap(), &binding);
        assert_eq!(units, vec![1, 2]);
        assert_eq!(state.emitted_total, 2);
        assert_eq!(state.pending, 0);
    }

    #[test]
    fn issued_result_rejects_recomputed_checksum_and_ack_is_bounded() {
        use crate::bulk_frame as frame;
        let (mut driver, binding) = driver();
        let mut request = job(b"aaaa", FoldCursor::default(), true);
        request.unit = 17;
        let input = frame::encode_job(&binding, &request, 4096).unwrap();
        let mut response = driver.batch(&input).unwrap();
        let deadline = Instant::now() + Duration::from_secs(5);
        let result = loop {
            let (view, used) = frame::decode_prefix(&response, &binding, 4096).unwrap();
            if view.kind == frame::PREPARED_CHUNK {
                break response[..used].to_vec();
            }
            assert!(Instant::now() < deadline);
            thread::yield_now();
            response = driver.batch(&[]).unwrap();
        };
        let info = driver.inspect_sorted(&result).unwrap();
        assert_eq!(info["generated_occurrences"], 9);
        assert_eq!(info["sorted_records"], 4);
        assert!(!driver.is_drained());
        assert!(driver.batch(&input).is_err());
        let mut forged = result.clone();
        let last = forged.len() - 1;
        forged[last] ^= 1;
        let mut sha = Sha256::new();
        sha.update(&forged[..96]);
        sha.update(&forged[128..]);
        forged[96..128].copy_from_slice(&sha.finalize());
        assert!(frame::decode_frame(&forged, &binding, 4096).is_ok());
        assert!(driver.inspect_sorted(&forged).is_err());
        let ticket = driver.issued.get(&17).unwrap().clone();
        assert!(driver.acknowledge(17, [0; 32], ticket.response).is_err());
        driver
            .acknowledge(17, ticket.request, ticket.response)
            .unwrap();
        driver
            .acknowledge(17, ticket.request, ticket.response)
            .unwrap();
        assert!(driver.is_drained());
        assert!(driver.inspect_sorted(&result).is_err());
    }

    #[test]
    fn native_sorted_run_matches_occurrences_across_every_utf8_split() {
        let folder = folder();
        let raw = "AAß🦀\0AAA";
        let (_, all) = oracle(&folder, raw);
        let expected: BTreeSet<_> = all
            .iter()
            .map(|g| {
                crate::native_blocks::gram_key(&g.text(), if g.width < 3 { 0 } else { g.start })
                    .unwrap()
            })
            .collect();
        for split in 0..=raw.len() {
            let first = prepare_chunk(
                &folder,
                &job(&raw.as_bytes()[..split], FoldCursor::default(), false),
                &AtomicBool::new(false),
            )
            .unwrap();
            let second = prepare_chunk(
                &folder,
                &job(&raw.as_bytes()[split..], first.next.clone(), true),
                &AtomicBool::new(false),
            )
            .unwrap();
            let mut actual = BTreeSet::new();
            let mut generated = 0;
            for chunk in [first, second] {
                let sorted = sort_prepared(chunk, &AtomicBool::new(false)).unwrap();
                generated += sorted.text.generated_occurrences;
                let mut offset = 0;
                let mut last: Option<Vec<u8>> = None;
                let mut count = 0;
                while offset < sorted.gram_run.len() {
                    let (key, value, end) =
                        crate::bulk_packed::record(&sorted.gram_run, offset).unwrap();
                    assert!(value.is_empty());
                    assert!(last.as_ref().is_none_or(|v| v.as_slice() < key));
                    actual.insert(key.to_vec());
                    last = Some(key.to_vec());
                    offset = end;
                    count += 1;
                }
                assert_eq!(count, sorted.text.sorted_records);
            }
            assert_eq!(generated, all.len() as u64);
            assert_eq!(actual, expected);
        }
    }
}
