//! Bounded two-way binary-lexical merge for retained bulk construction.
//!
//! Input work keys are their stream prefix followed by the complete logical key;
//! values are opaque bytes. Each producer appends in strict logical-key order,
//! never replaces an admitted row, and explicitly closes its input stream. A
//! temporarily empty, open input is NOT EOF and blocks output from the other side.
//!
//! The caller admits a fresh, exclusively owned output stream and binds this
//! cursor to its input/software identities. It commits output, consumed-input
//! removal and the updated cursor in the SAME transaction. On error discard the
//! transaction AND in-memory cursor. This module neither commits nor publishes a
//! scientific result. Output may be drained independently after that commit.

use crate::bulk_assembly::{BulkIo, MAX_WORK_KEY, MAX_WORK_VALUE, Result, WorkRow};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::cmp::Ordering;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum DuplicatePolicy {
    Reject,
    /// Collapse an equal key only when its complete opaque values are identical.
    RequireIdentical,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum WaitingFor {
    Neither,
    Left,
    Right,
    Both,
}

/// Input bytes remain in their queue until consumed. Persisting only their
/// binding avoids expanding two maximum-size opaque byte arrays into cursor JSON.
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Head {
    key: Vec<u8>,
    value_digest: [u8; 32],
    value_bytes: usize,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    prefix: Vec<u8>,
    /// Complete work key of the last consumed row, not merely an iterator hint.
    last_consumed: Option<Vec<u8>>,
    head: Option<Head>,
    closed_and_empty: bool,
    consumed: u64,
}

impl Input {
    fn new(prefix: Vec<u8>) -> Self {
        Self {
            prefix,
            last_consumed: None,
            head: None,
            closed_and_empty: false,
            consumed: 0,
        }
    }
    fn waiting(&self) -> bool {
        self.head.is_none() && !self.closed_and_empty
    }
}

/// At most one bounded head binding per input; no vector of a complete run or
/// duplicated opaque values. Ordinal counts and the last output key survive
/// draining of the output queue.
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct MergeCursor {
    left: Input,
    right: Input,
    output_prefix: Vec<u8>,
    policy: DuplicatePolicy,
    initialized: bool,
    last_output_key: Option<Vec<u8>>,
    pub complete: bool,
    pub rows_written: u64,
    pub duplicates_collapsed: u64,
    pub waiting: WaitingFor,
}

impl MergeCursor {
    pub fn new(
        left_prefix: Vec<u8>,
        right_prefix: Vec<u8>,
        output_prefix: Vec<u8>,
        policy: DuplicatePolicy,
    ) -> Self {
        Self {
            left: Input::new(left_prefix),
            right: Input::new(right_prefix),
            output_prefix,
            policy,
            initialized: false,
            last_output_key: None,
            complete: false,
            rows_written: 0,
            duplicates_collapsed: 0,
            waiting: WaitingFor::Neither,
        }
    }
    pub fn left_consumed(&self) -> u64 {
        self.left.consumed
    }
    pub fn right_consumed(&self) -> u64 {
        self.right.consumed
    }
}

fn fail(message: &str) -> String {
    format!("rhx bulk merge: {message}")
}
fn advance(value: u64) -> Result<u64> {
    value
        .checked_add(1)
        .ok_or_else(|| fail("progress ordinal overflow"))
}

fn check_namespaces(cursor: &MergeCursor) -> Result<()> {
    let prefixes = [
        &cursor.left.prefix,
        &cursor.right.prefix,
        &cursor.output_prefix,
    ];
    for (i, prefix) in prefixes.iter().enumerate() {
        if prefix.is_empty()
            || prefix.len() > MAX_WORK_KEY
            || crate::bulk_assembly::prefix_end(prefix).is_none()
        {
            return Err(fail(
                "stream namespace is empty, too large or has no finite upper bound",
            ));
        }
        for other in prefixes.iter().skip(i + 1) {
            if prefix.starts_with(other) || other.starts_with(prefix) {
                return Err(fail(
                    "input and output stream namespaces must be pairwise disjoint",
                ));
            }
        }
    }
    Ok(())
}

/// Read the queue minimum, deliberately NOT `after=last_consumed`: an illegally
/// refilled earlier key must be rejected, not silently hidden behind a cursor.
fn poll<I: BulkIo + ?Sized>(io: &mut I, input: &mut Input) -> Result<Option<WorkRow>> {
    let next = io.next_work(&input.prefix, None)?;
    match next {
        Some((key, value)) => {
            if input.closed_and_empty {
                return Err(fail("input received a row after closed EOF"));
            }
            if !key.starts_with(&input.prefix)
                || key.len() > MAX_WORK_KEY
                || value.len() > MAX_WORK_VALUE
            {
                return Err(fail("input row escaped its namespace or bounded envelope"));
            }
            if input
                .last_consumed
                .as_ref()
                .is_some_and(|last| key <= *last)
            {
                return Err(fail("input ordering regressed or repeated a consumed key"));
            }
            let mut hasher = Sha256::new();
            hasher.update(b"rhx.bulk-merge-head.v1\0");
            hasher.update(&value);
            let value_digest: [u8; 32] = hasher.finalize().into();
            if let Some(held) = &input.head {
                if held.key != key
                    || held.value_bytes != value.len()
                    || held.value_digest != value_digest
                {
                    return Err(fail(
                        "unconsumed input head changed or was preceded by a new row",
                    ));
                }
            } else {
                input.head = Some(Head {
                    key: key.clone(),
                    value_digest,
                    value_bytes: value.len(),
                });
            }
            Ok(Some((key, value)))
        }
        None => {
            if input.head.is_some() {
                return Err(fail("unconsumed input head disappeared"));
            }
            let closed = io.stream_finished(&input.prefix)?;
            if input.closed_and_empty && !closed {
                return Err(fail("closed input stream was reopened"));
            }
            input.closed_and_empty = closed;
            if !closed {
                io.request_input(&input.prefix);
            }
            Ok(None)
        }
    }
}

fn consume<I: BulkIo + ?Sized>(io: &mut I, input: &mut Input) -> Result<()> {
    let head = input
        .head
        .take()
        .ok_or_else(|| fail("cannot consume an absent head"))?;
    let ordinal = advance(input.consumed)?;
    io.remove_work(&head.key)?;
    input.last_consumed = Some(head.key);
    input.consumed = ordinal;
    Ok(())
}

/// Poll at most one head from each input and emit at most one output row. False
/// means either resumable progress or an open-input wait (`cursor.waiting`); it
/// does not mean a completed unit of scientific work. A waiting coordinator must
/// yield to the producer instead of spinning. Cancellation is checked before the
/// unit; the owning coordinator checkpoints or rolls back the bounded callback.
pub fn step<I: BulkIo + ?Sized>(io: &mut I, cursor: &mut MergeCursor) -> Result<bool> {
    if cursor.complete {
        return Ok(true);
    }
    if io.canceled() {
        return Err(fail("canceled before work unit"));
    }
    if !cursor.initialized {
        check_namespaces(cursor)?;
        // Input-side work cannot occupy the output namespace. SQL's separate
        // output queue freshness is enforced by its admitted stream owner, not
        // inferred from this input-side lookup or an input EOF marker.
        if io.next_work(&cursor.output_prefix, None)?.is_some() {
            return Err(fail("output namespace is occupied by input work"));
        }
        cursor.initialized = true;
    }
    let left = poll(io, &mut cursor.left)?;
    let right = poll(io, &mut cursor.right)?;
    cursor.waiting = match (cursor.left.waiting(), cursor.right.waiting()) {
        (true, true) => WaitingFor::Both,
        (true, false) => WaitingFor::Left,
        (false, true) => WaitingFor::Right,
        (false, false) => WaitingFor::Neither,
    };
    if cursor.waiting != WaitingFor::Neither {
        return Ok(false);
    }
    let left_key = left
        .as_ref()
        .map(|(key, _)| &key[cursor.left.prefix.len()..]);
    let right_key = right
        .as_ref()
        .map(|(key, _)| &key[cursor.right.prefix.len()..]);
    let ordering = match (left_key, right_key) {
        (None, None) => {
            io.finish_stream(&cursor.output_prefix)?;
            cursor.complete = true;
            return Ok(true);
        }
        (Some(_), None) => Ordering::Less,
        (None, Some(_)) => Ordering::Greater,
        (Some(left), Some(right)) => left.cmp(right),
    };
    if ordering == Ordering::Equal {
        if cursor.policy == DuplicatePolicy::Reject {
            return Err(fail("duplicate logical key across merge inputs"));
        }
        if left.as_ref().unwrap().1 != right.as_ref().unwrap().1 {
            return Err(fail("duplicate logical key has differing opaque values"));
        }
    }
    let (input, row) = if ordering == Ordering::Greater {
        (&cursor.right, &right)
    } else {
        (&cursor.left, &left)
    };
    let (work_key, value) = row
        .as_ref()
        .ok_or_else(|| fail("selected input head absent"))?;
    let key = &work_key[input.prefix.len()..];
    if cursor
        .output_prefix
        .len()
        .checked_add(key.len())
        .is_none_or(|length| length > MAX_WORK_KEY)
    {
        return Err(fail("output key exceeds bounded envelope"));
    }
    if cursor
        .last_output_key
        .as_ref()
        .is_some_and(|last| last.as_slice() >= key)
    {
        return Err(fail("output ordering regressed or repeated a key"));
    }
    let rows_written = advance(cursor.rows_written)?;
    let duplicates = if ordering == Ordering::Equal {
        advance(cursor.duplicates_collapsed)?
    } else {
        cursor.duplicates_collapsed
    };
    io.emit_stream(&cursor.output_prefix, key, value)?;
    cursor.last_output_key = Some(key.to_vec());
    if ordering != Ordering::Greater {
        consume(io, &mut cursor.left)?;
    }
    if ordering != Ordering::Less {
        consume(io, &mut cursor.right)?;
    }
    cursor.rows_written = rows_written;
    cursor.duplicates_collapsed = duplicates;
    Ok(false)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{bulk_assembly, pages};
    use std::collections::{BTreeMap, BTreeSet};

    #[derive(Clone, Default)]
    struct Memory {
        work: BTreeMap<Vec<u8>, Vec<u8>>,
        input_closed: BTreeSet<Vec<u8>>,
        output_closed: BTreeSet<Vec<u8>>,
        output: Vec<(Vec<u8>, Vec<u8>, Vec<u8>)>,
        requested: BTreeSet<Vec<u8>>,
        canceled: bool,
    }
    impl pages::PageIo for Memory {
        fn get(&mut self, _: u64) -> Result<Vec<u8>> {
            Err("unexpected page read".into())
        }
        fn allocate(&mut self) -> Result<u64> {
            Err("unexpected page allocation".into())
        }
        fn put(&mut self, _: u64, _: Vec<u8>) -> Result<()> {
            Err("unexpected page write".into())
        }
        fn retire(&mut self, _: u64) -> Result<()> {
            Err("unexpected page retirement".into())
        }
    }
    impl BulkIo for Memory {
        fn get_work(&mut self, key: &[u8]) -> Result<Option<Vec<u8>>> {
            Ok(self.work.get(key).cloned())
        }
        fn put_work(&mut self, key: &[u8], value: &[u8]) -> Result<()> {
            self.work.insert(key.to_vec(), value.to_vec());
            Ok(())
        }
        fn remove_work(&mut self, key: &[u8]) -> Result<()> {
            self.work.remove(key).ok_or("consumed input absent")?;
            Ok(())
        }
        fn next_work(&mut self, prefix: &[u8], after: Option<&[u8]>) -> Result<Option<WorkRow>> {
            Ok(self
                .work
                .iter()
                .find(|(key, _)| {
                    key.starts_with(prefix) && after.is_none_or(|after| key.as_slice() > after)
                })
                .map(|(key, value)| (key.clone(), value.clone())))
        }
        fn prev_work(&mut self, prefix: &[u8], before: Option<&[u8]>) -> Result<Option<WorkRow>> {
            Ok(self
                .work
                .iter()
                .rev()
                .find(|(key, _)| {
                    key.starts_with(prefix) && before.is_none_or(|before| key.as_slice() < before)
                })
                .map(|(key, value)| (key.clone(), value.clone())))
        }
        fn stream_finished(&mut self, prefix: &[u8]) -> Result<bool> {
            Ok(self.input_closed.contains(prefix))
        }
        fn finish_stream(&mut self, prefix: &[u8]) -> Result<()> {
            if !self.output_closed.insert(prefix.to_vec()) {
                return Err("output already closed".into());
            }
            Ok(())
        }
        fn emit_stream(&mut self, prefix: &[u8], key: &[u8], value: &[u8]) -> Result<()> {
            if self.output_closed.contains(prefix) {
                return Err("output stream closed".into());
            }
            self.output
                .push((prefix.to_vec(), key.to_vec(), value.to_vec()));
            Ok(())
        }
        fn request_input(&mut self, prefix: &[u8]) {
            self.requested.insert(prefix.to_vec());
        }
        fn canceled(&self) -> bool {
            self.canceled
        }
    }
    fn cursor(policy: DuplicatePolicy) -> MergeCursor {
        MergeCursor::new(
            b"left/".to_vec(),
            b"right/".to_vec(),
            b"out/".to_vec(),
            policy,
        )
    }
    fn put(io: &mut Memory, prefix: &[u8], key: &[u8], value: &[u8]) {
        let mut full = prefix.to_vec();
        full.extend_from_slice(key);
        assert!(io.work.insert(full, value.to_vec()).is_none());
    }
    fn reopen(cursor: &mut MergeCursor) {
        *cursor = bulk_assembly::decode(&bulk_assembly::encode(cursor).unwrap()).unwrap();
    }
    fn finish(io: &mut Memory, cursor: &mut MergeCursor) {
        for _ in 0..100 {
            let done = step(io, cursor).unwrap();
            reopen(cursor);
            if done {
                return;
            }
        }
        panic!("fixture did not complete");
    }
    fn close(io: &mut Memory, prefix: &[u8]) {
        io.input_closed.insert(prefix.to_vec());
    }

    #[test]
    fn merges_binary_keys_empty_key_and_reopens_after_each_unit() {
        let mut io = Memory::default();
        put(&mut io, b"left/", b"", b"empty");
        put(&mut io, b"left/", &[0, 255], b"left");
        put(&mut io, b"right/", &[0], b"right");
        put(&mut io, b"right/", &[255], b"last");
        close(&mut io, b"left/");
        close(&mut io, b"right/");
        let mut cursor = cursor(DuplicatePolicy::Reject);
        finish(&mut io, &mut cursor);
        assert_eq!(
            io.output
                .iter()
                .map(|(_, key, _)| key.clone())
                .collect::<Vec<_>>(),
            vec![vec![], vec![0], vec![0, 255], vec![255]]
        );
        assert!(io.work.is_empty());
        assert_eq!(
            (
                cursor.left_consumed(),
                cursor.right_consumed(),
                cursor.rows_written
            ),
            (2, 2, 4)
        );
        assert!(io.output_closed.contains(b"out/".as_slice()));
        assert!(step(&mut io, &mut cursor).unwrap());
        assert_eq!(io.output.len(), 4);
    }

    #[test]
    fn empty_open_input_stalls_then_refills_and_output_can_be_drained() {
        let mut io = Memory::default();
        put(&mut io, b"right/", b"b", b"B");
        let mut cursor = cursor(DuplicatePolicy::Reject);
        assert!(!step(&mut io, &mut cursor).unwrap());
        reopen(&mut cursor);
        assert_eq!(cursor.waiting, WaitingFor::Left);
        assert!(io.requested.contains(b"left/".as_slice()));
        assert!(io.output.is_empty());
        put(&mut io, b"left/", b"a", b"A");
        assert!(!step(&mut io, &mut cursor).unwrap());
        reopen(&mut cursor);
        assert_eq!(io.output.pop().unwrap().1, b"a");
        assert!(!step(&mut io, &mut cursor).unwrap());
        assert_eq!(cursor.waiting, WaitingFor::Left);
        close(&mut io, b"left/");
        assert!(!step(&mut io, &mut cursor).unwrap());
        reopen(&mut cursor);
        assert_eq!(io.output.pop().unwrap().1, b"b");
        assert!(!step(&mut io, &mut cursor).unwrap());
        assert_eq!(cursor.waiting, WaitingFor::Right);
        put(&mut io, b"right/", b"c", b"C");
        close(&mut io, b"right/");
        finish(&mut io, &mut cursor);
        assert_eq!(cursor.rows_written, 3);
        assert_eq!(io.output.pop().unwrap().1, b"c");
    }

    #[test]
    fn retained_large_opaque_head_has_a_small_reopenable_cursor() {
        let mut io = Memory::default();
        put(&mut io, b"left/", b"large", &vec![255; MAX_WORK_VALUE]);
        let mut current = cursor(DuplicatePolicy::Reject);
        assert!(!step(&mut io, &mut current).unwrap());
        assert_eq!(current.waiting, WaitingFor::Right);
        let saved = bulk_assembly::encode(&current).unwrap();
        assert!(saved.len() < 2048);
        current = bulk_assembly::decode(&saved).unwrap();
        close(&mut io, b"left/");
        close(&mut io, b"right/");
        finish(&mut io, &mut current);
        assert_eq!(current.rows_written, 1);
        assert_eq!(io.output[0].2.len(), MAX_WORK_VALUE);
        assert!(io.output[0].2.iter().all(|&byte| byte == 255));
    }

    #[test]
    fn duplicate_policy_rejects_or_requires_complete_identical_values() {
        for (policy, right, success) in [
            (DuplicatePolicy::Reject, b"value".as_slice(), false),
            (DuplicatePolicy::RequireIdentical, b"value".as_slice(), true),
            (
                DuplicatePolicy::RequireIdentical,
                b"different".as_slice(),
                false,
            ),
        ] {
            let mut io = Memory::default();
            put(&mut io, b"left/", b"same", b"value");
            put(&mut io, b"right/", b"same", right);
            close(&mut io, b"left/");
            close(&mut io, b"right/");
            let mut cursor = cursor(policy);
            if success {
                finish(&mut io, &mut cursor);
                assert_eq!((cursor.rows_written, cursor.duplicates_collapsed), (1, 1));
                assert_eq!((cursor.left_consumed(), cursor.right_consumed()), (1, 1));
            } else {
                assert!(step(&mut io, &mut cursor).is_err());
                assert!(io.output.is_empty());
                assert_eq!(io.work.len(), 2);
            }
        }
    }

    #[test]
    fn refilled_regression_and_changed_held_head_are_rejected() {
        let mut io = Memory::default();
        close(&mut io, b"right/");
        put(&mut io, b"left/", b"m", b"M");
        let mut current = cursor(DuplicatePolicy::Reject);
        assert!(!step(&mut io, &mut current).unwrap());
        reopen(&mut current);
        put(&mut io, b"left/", b"a", b"A");
        assert!(
            step(&mut io, &mut current)
                .unwrap_err()
                .contains("ordering regressed")
        );
        let mut io = Memory::default();
        put(&mut io, b"left/", b"m", b"M");
        let mut current = cursor(DuplicatePolicy::Reject);
        assert!(!step(&mut io, &mut current).unwrap());
        reopen(&mut current);
        io.work.insert(b"left/m".to_vec(), b"changed".to_vec());
        assert!(
            step(&mut io, &mut current)
                .unwrap_err()
                .contains("head changed")
        );
    }

    #[test]
    fn namespace_collision_cancellation_and_error_rollback_are_explicit() {
        let mut io = Memory::default();
        let mut invalid = MergeCursor::new(
            b"a".to_vec(),
            b"ab".to_vec(),
            b"out".to_vec(),
            DuplicatePolicy::Reject,
        );
        assert!(step(&mut io, &mut invalid).is_err());
        let mut current = cursor(DuplicatePolicy::Reject);
        io.canceled = true;
        let before = bulk_assembly::encode(&current).unwrap();
        assert!(step(&mut io, &mut current).is_err());
        assert_eq!(bulk_assembly::encode(&current).unwrap(), before);
        io.canceled = false;
        put(&mut io, b"left/", b"a", b"A");
        put(&mut io, b"right/", b"a", b"B");
        let before_io = io.clone();
        let before_cursor = current.clone();
        assert!(step(&mut io, &mut current).is_err());
        // Model the caller discarding the entire callback transaction and cursor.
        io = before_io;
        current = before_cursor;
        assert_eq!(io.work.len(), 2);
        assert_eq!(current.rows_written, 0);
        assert!(current.left.head.is_none());
        assert!(io.output.is_empty());
    }
}
