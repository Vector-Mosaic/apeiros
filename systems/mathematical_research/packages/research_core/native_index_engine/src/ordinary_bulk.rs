//! Bounded, restartable bottom-up construction of the ordinary authenticated maps.
//!
//! Input is a monotonically filled, immutable strictly ordered queue: each key is `input_prefix`
//! followed by the actual map key, and its JSON value encodes an `Entry`. An
//! empty map key is valid and occupies the namespace prefix itself. The caller
//! binds and freezes the input and commits each batch of steps, page bodies,
//! allocation and this cursor in the SAME transaction. On error discard both
//! the transaction and the in-memory cursor; resume from the committed cursor.
//! No output here is a scientific publication or independently qualified result.
//! Queue absence is not EOF: Core closes each input only after its last refill.
//! Completed summary streams are drained into immutable runs and refilled under
//! distinct input names for the following level; no full summary stream remains
//! resident in the target database. The admitted caller owns output freshness.

use crate::{
    bulk_assembly::{self, BulkIo, Result},
    pages::{self, Entry, Root},
};
use serde::{Deserialize, Serialize};

const MAX_ENTRY_JSON_BYTES: usize = 4 * (pages::MAX_KEY_BYTES + pages::MAX_VALUE_BYTES) + 32;
// Keep enough children to split even when every fence is near the derived
// compatibility envelope. This remains a fixed <=161 KiB physical buffer, not
// an entire level, and normal child groups still use the 16 KiB target.
const BRANCH_BUFFER_BYTES: usize = 2 * pages::PAGE_TARGET_BYTES
    + 4 * pages::MAX_BRANCH_CHILD_BYTES + pages::PAGE_HEADER_BYTES;

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
enum Phase {
    Leaves,
    Branches,
    Done,
}

/// Pending state is at most one legal leaf or the fixed wide-fence branch buffer,
/// never a vector of all roots. Completed summaries live in ordered work rows.
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct OrdinaryCursor {
    input_prefix: Vec<u8>,
    output_prefix: Vec<u8>,
    phase: Phase,
    initialized: bool,
    level: u8,
    after: Option<Vec<u8>>,
    last_key: Option<Vec<u8>>,
    exhausted: bool,
    level_read: u64,
    level_expected: Option<u64>,
    level_written: u64,
    only_root: Option<Root>,
    pending_rows: Vec<Entry>,
    pending_children: Vec<Root>,
    pending_bytes: usize,
    pub rows_read: u64,
    pub pages_written: u64,
    /// The coordinator should commit and refill the requested input rather than
    /// busy-loop steps when this is true. No missing row is interpreted as EOF.
    pub waiting: bool,
    /// Available only when `step` returns true. Empty input has no root.
    pub root: Option<Root>,
}

impl OrdinaryCursor {
    pub fn progress(&self) -> serde_json::Value {
        serde_json::json!({
            "phase":self.phase,"complete":self.phase == Phase::Done,
            "level":self.level,"level_rows":self.level_read,
            "level_expected":self.level_expected,"level_pages":self.level_written,
            "rows":self.rows_read,"pages":self.pages_written,"waiting":self.waiting,
            "input_stream":self.input_stream(),"output_stream":self.output_stream(),
            "root":self.root
        })
    }

    pub fn new(input_prefix: Vec<u8>, output_prefix: Vec<u8>) -> Self {
        Self {
            input_prefix,
            output_prefix,
            phase: Phase::Leaves,
            initialized: false,
            level: 0,
            after: None,
            last_key: None,
            exhausted: false,
            level_read: 0,
            level_expected: None,
            level_written: 0,
            only_root: None,
            pending_rows: Vec::new(),
            pending_children: Vec::new(),
            pending_bytes: pages::PAGE_HEADER_BYTES,
            rows_read: 0,
            pages_written: 0,
            waiting: false,
            root: None,
        }
    }

    pub fn summary_output_prefix(&self, level: u8) -> Vec<u8> {
        let mut key = self.output_prefix.clone();
        key.extend_from_slice(b"/ordinary/out/");
        key.push(level);
        key
    }

    pub fn summary_input_prefix(&self, level: u8) -> Vec<u8> {
        let mut key = self.output_prefix.clone();
        key.extend_from_slice(b"/ordinary/in/");
        key.push(level);
        key
    }

    pub fn input_stream(&self) -> Vec<u8> {
        if self.level == 0 {
            self.input_prefix.clone()
        } else {
            self.summary_input_prefix(self.level - 1)
        }
    }

    pub fn output_stream(&self) -> Vec<u8> {
        self.summary_output_prefix(self.level)
    }

    fn summary_input_key(&self, level: u8, index: u64) -> Vec<u8> {
        let mut key = self.summary_input_prefix(level);
        key.extend_from_slice(&index.to_be_bytes());
        key
    }
}

fn fail(message: &str) -> String {
    format!("rhx ordinary bulk: {message}")
}

fn advance(value: u64) -> Result<u64> {
    value
        .checked_add(1)
        .ok_or_else(|| fail("progress counter overflow"))
}

fn emit<I: BulkIo + ?Sized>(io: &mut I, cursor: &mut OrdinaryCursor, root: Root) -> Result<()> {
    if root.height != cursor.level {
        return Err(fail("emitted root height differs from level"));
    }
    io.emit_stream(
        &cursor.output_stream(),
        &cursor.level_written.to_be_bytes(),
        &bulk_assembly::encode(&root)?,
    )?;
    cursor.only_root = if cursor.level_written == 0 {
        Some(root)
    } else {
        None
    };
    cursor.level_written = advance(cursor.level_written)?;
    cursor.pages_written = advance(cursor.pages_written)?;
    Ok(())
}

fn emit_leaf<I: BulkIo + ?Sized>(io: &mut I, cursor: &mut OrdinaryCursor) -> Result<()> {
    let root = pages::bulk_leaf(io, std::mem::take(&mut cursor.pending_rows))?;
    emit(io, cursor, root)?;
    cursor.pending_bytes = pages::PAGE_HEADER_BYTES;
    Ok(())
}

fn emit_branch<I: BulkIo + ?Sized>(
    io: &mut I,
    cursor: &mut OrdinaryCursor,
    count: usize,
) -> Result<()> {
    let children: Vec<_> = cursor.pending_children.drain(..count).collect();
    let bytes = children.iter().try_fold(0usize, |sum, child| {
        sum.checked_add(pages::bulk_child_bytes(child)?)
            .ok_or_else(|| fail("branch size overflow"))
    })?;
    let root = pages::bulk_branch(io, children)?;
    emit(io, cursor, root)?;
    cursor.pending_bytes = cursor
        .pending_bytes
        .checked_sub(bytes)
        .ok_or_else(|| fail("pending branch byte count underflow"))?;
    Ok(())
}

/// Emit one target-sized prefix, or the first two indivisible wide children,
/// and keep >=2 children for the tail. Never emit an oversized four-child page
/// or a unary page merely because a canonical fence is long.
fn branch_prefix(children: &[Root]) -> Result<usize> {
    if children.len() < 4 {
        return Err(fail("cannot split branch into non-unary pages"));
    }
    let mut bytes = pages::PAGE_HEADER_BYTES;
    let mut count = 0;
    for child in children.iter().take(children.len() - 2) {
        let next = bytes
            .checked_add(pages::bulk_child_bytes(child)?)
            .ok_or_else(|| fail("branch size overflow"))?;
        if next > pages::PAGE_TARGET_BYTES && count >= 2 {
            break;
        }
        bytes = next;
        count += 1;
    }
    if !pages::bulk_branch_size_allowed(bytes, count) {
        return Err(fail("branch fences do not fit non-unary page"));
    }
    Ok(count)
}

fn complete_level<I: BulkIo + ?Sized>(io: &mut I, cursor: &mut OrdinaryCursor) -> Result<bool> {
    io.finish_stream(&cursor.output_stream())?;
    if cursor.level_written <= 1 {
        cursor.root = cursor.only_root.take();
        if cursor.root.as_ref().map_or(0, |root| root.count) != cursor.rows_read {
            return Err(fail("completed root count differs from input coverage"));
        }
        cursor.phase = Phase::Done;
        return Ok(true);
    }
    cursor.level_expected = Some(cursor.level_written);
    cursor.level = cursor
        .level
        .checked_add(1)
        .ok_or_else(|| fail("height overflow"))?;
    if cursor.level > pages::MAX_HEIGHT {
        return Err(fail("map height exceeds format envelope"));
    }
    cursor.phase = Phase::Branches;
    cursor.after = None;
    cursor.last_key = None;
    cursor.exhausted = false;
    cursor.level_read = 0;
    cursor.level_written = 0;
    cursor.only_root = None;
    cursor.pending_bytes = pages::PAGE_HEADER_BYTES;
    Ok(false)
}

fn leaf_step<I: BulkIo + ?Sized>(io: &mut I, cursor: &mut OrdinaryCursor) -> Result<bool> {
    // An exact/full or oversized singleton cannot accept another entry. Publish
    // it without decoding the next (possibly large) row merely to rediscover that.
    if !cursor.pending_rows.is_empty() && cursor.pending_bytes >= pages::PAGE_TARGET_BYTES {
        emit_leaf(io, cursor)?;
        return Ok(false);
    }
    if cursor.exhausted {
        if !cursor.pending_rows.is_empty() {
            emit_leaf(io, cursor)?;
            return Ok(false);
        }
        return complete_level(io, cursor);
    }
    let Some((work_key, raw)) = io.next_work(&cursor.input_prefix, None)? else {
        cursor.exhausted = io.stream_finished(&cursor.input_prefix)?;
        cursor.waiting = !cursor.exhausted;
        if cursor.waiting {
            io.request_input(&cursor.input_prefix);
        }
        return Ok(false);
    };
    if !work_key.starts_with(&cursor.input_prefix)
        || cursor
            .after
            .as_ref()
            .is_some_and(|after| work_key <= *after)
    {
        return Err(fail("input iterator escaped namespace or did not advance"));
    }
    if raw.len() > MAX_ENTRY_JSON_BYTES {
        return Err(fail("encoded input entry exceeds bounded codec envelope"));
    }
    let row: Entry = bulk_assembly::decode(&raw)?;
    if work_key[cursor.input_prefix.len()..] != row.0 {
        return Err(fail("input work key differs from decoded map key"));
    }
    if cursor.last_key.as_ref().is_some_and(|last| *last >= row.0) {
        return Err(fail("input map keys must be unique and strictly ordered"));
    }
    let row_bytes = pages::bulk_leaf_entry_bytes(&row)?;
    let next_bytes = cursor
        .pending_bytes
        .checked_add(row_bytes)
        .ok_or_else(|| fail("leaf size overflow"))?;
    if !cursor.pending_rows.is_empty() && next_bytes > pages::PAGE_TARGET_BYTES {
        emit_leaf(io, cursor)?;
        // This input row is deliberately not consumed until the next unit.
        return Ok(false);
    }
    if next_bytes > pages::MAX_PAGE_BYTES {
        return Err(fail("input row exceeds legal singleton leaf"));
    }
    cursor.last_key = Some(row.0.clone());
    cursor.after = Some(work_key.clone());
    cursor.pending_rows.push(row);
    cursor.pending_bytes = next_bytes;
    cursor.rows_read = advance(cursor.rows_read)?;
    cursor.level_read = advance(cursor.level_read)?;
    io.remove_work(&work_key)?;
    Ok(false)
}

fn branch_step<I: BulkIo + ?Sized>(io: &mut I, cursor: &mut OrdinaryCursor) -> Result<bool> {
    if cursor.exhausted {
        if cursor.pending_children.is_empty() {
            return complete_level(io, cursor);
        }
        if cursor.pending_children.len() == 1 {
            // Normally complete_level already detects a one-page predecessor
            // level. Do not hide a malformed level by constructing a unary page.
            return Err(fail("unexpected singleton branch tail"));
        }
        let count = if pages::bulk_branch_size_allowed(cursor.pending_bytes, cursor.pending_children.len()) {
            cursor.pending_children.len()
        } else {
            branch_prefix(&cursor.pending_children)?
        };
        emit_branch(io, cursor, count)?;
        return Ok(false);
    }
    let prefix = cursor.summary_input_prefix(cursor.level - 1);
    let Some((key, raw)) = io.next_work(&prefix, None)? else {
        cursor.exhausted = io.stream_finished(&prefix)?;
        cursor.waiting = !cursor.exhausted;
        if cursor.waiting {
            io.request_input(&prefix);
        }
        if cursor.exhausted && cursor.level_expected != Some(cursor.level_read) {
            return Err(fail(
                "closed child stream differs from completed predecessor level",
            ));
        }
        return Ok(false);
    };
    if key != cursor.summary_input_key(cursor.level - 1, cursor.level_read) {
        return Err(fail(
            "child summary stream has a missing, repeated or foreign ordinal",
        ));
    }
    if raw.len() > 4 * (2 * pages::MAX_KEY_BYTES + 32) + 1024 {
        return Err(fail("child summary exceeds bounded codec envelope"));
    }
    let child: Root = bulk_assembly::decode(&raw)?;
    let child_bytes = pages::bulk_child_bytes(&child)?;
    if child.height + 1 != cursor.level
        || cursor
            .last_key
            .as_ref()
            .is_some_and(|last| *last >= child.first)
    {
        return Err(fail(
            "child height or canonical key ordering differs from level",
        ));
    }
    let next_bytes = cursor
        .pending_bytes
        .checked_add(child_bytes)
        .ok_or_else(|| fail("branch size overflow"))?;
    if next_bytes > BRANCH_BUFFER_BYTES {
        let count = branch_prefix(&cursor.pending_children)?;
        emit_branch(io, cursor, count)?;
        return Ok(false);
    }
    cursor.last_key = Some(child.last.clone());
    cursor.after = Some(key.clone());
    cursor.pending_children.push(child);
    cursor.pending_bytes = next_bytes;
    cursor.level_read = advance(cursor.level_read)?;
    io.remove_work(&key)?;
    Ok(false)
}

/// One bounded row/page/level-transition unit. `true` means construction of this
/// map is complete; false is resumable unfinished work. Cancellation is checked
/// before the unit; the caller's coordinator decides checkpoint versus rollback.
pub fn step<I: BulkIo + ?Sized>(io: &mut I, cursor: &mut OrdinaryCursor) -> Result<bool> {
    if cursor.phase == Phase::Done {
        return Ok(true);
    }
    if io.canceled() {
        return Err(fail("canceled before work unit"));
    }
    cursor.waiting = false;
    if !cursor.initialized {
        if cursor.input_prefix.is_empty()
            || cursor.output_prefix.is_empty()
            || cursor.input_prefix.starts_with(&cursor.output_prefix)
            || cursor.output_prefix.starts_with(&cursor.input_prefix)
        {
            return Err(fail(
                "input/output namespaces must be nonempty and disjoint",
            ));
        }
        if io.next_work(&cursor.output_prefix, None)?.is_some() {
            return Err(fail(
                "output namespace is not fresh; resume its existing cursor",
            ));
        }
        cursor.initialized = true;
        return Ok(false);
    }
    match cursor.phase {
        Phase::Leaves => leaf_step(io, cursor),
        Phase::Branches => branch_step(io, cursor),
        Phase::Done => Ok(true),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::{BTreeMap, BTreeSet};

    #[derive(Clone, Default)]
    struct Memory {
        work: BTreeMap<Vec<u8>, Vec<u8>>,
        output: BTreeMap<(Vec<u8>, Vec<u8>), Vec<u8>>,
        runs: BTreeMap<(Vec<u8>, Vec<u8>), Vec<u8>>,
        input_closed: BTreeSet<Vec<u8>>,
        output_closed: BTreeSet<Vec<u8>>,
        pages: BTreeMap<u64, Vec<u8>>,
        next: u64,
        canceled: bool,
    }
    impl pages::PageIo for Memory {
        fn get(&mut self, id: u64) -> Result<Vec<u8>> {
            self.pages
                .get(&id)
                .cloned()
                .ok_or_else(|| fail("missing page"))
        }
        fn allocate(&mut self) -> Result<u64> {
            self.next += 1;
            Ok(self.next)
        }
        fn put(&mut self, id: u64, raw: Vec<u8>) -> Result<()> {
            self.pages.insert(id, raw);
            Ok(())
        }
        fn retire(&mut self, id: u64) -> Result<()> {
            self.pages
                .remove(&id)
                .ok_or_else(|| fail("missing retired page"))?;
            Ok(())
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
            self.work.remove(key);
            Ok(())
        }
        fn next_work(
            &mut self,
            prefix: &[u8],
            after: Option<&[u8]>,
        ) -> Result<Option<(Vec<u8>, Vec<u8>)>> {
            Ok(self
                .work
                .iter()
                .find(|(key, _)| {
                    key.starts_with(prefix) && after.is_none_or(|after| key.as_slice() > after)
                })
                .map(|(key, value)| (key.clone(), value.clone())))
        }
        fn prev_work(
            &mut self,
            prefix: &[u8],
            before: Option<&[u8]>,
        ) -> Result<Option<(Vec<u8>, Vec<u8>)>> {
            Ok(self
                .work
                .iter()
                .rev()
                .find(|(key, _)| {
                    key.starts_with(prefix) && before.is_none_or(|before| key.as_slice() < before)
                })
                .map(|(key, value)| (key.clone(), value.clone())))
        }
        fn canceled(&self) -> bool {
            self.canceled
        }
        fn stream_finished(&mut self, prefix: &[u8]) -> Result<bool> {
            Ok(self.input_closed.contains(prefix))
        }
        fn finish_stream(&mut self, prefix: &[u8]) -> Result<()> {
            if !self.output_closed.insert(prefix.to_vec()) {
                return Err(fail("output closed twice"));
            }
            Ok(())
        }
        fn emit_stream(&mut self, prefix: &[u8], suffix: &[u8], value: &[u8]) -> Result<()> {
            if self.output_closed.contains(prefix) {
                return Err(fail("emission after output closed"));
            }
            if self
                .output
                .insert((prefix.to_vec(), suffix.to_vec()), value.to_vec())
                .is_some()
            {
                return Err(fail("duplicate output queue key"));
            }
            Ok(())
        }
    }
    fn key(i: u32) -> Vec<u8> {
        i.to_be_bytes().to_vec()
    }
    fn input(io: &mut Memory, rows: &[Entry]) {
        for row in rows {
            let mut at = b"input/".to_vec();
            at.extend_from_slice(&row.0);
            assert!(
                io.work
                    .insert(at, bulk_assembly::encode(row).unwrap())
                    .is_none()
            );
        }
        io.input_closed.insert(b"input/".to_vec());
    }
    // Model Core's external immutable run custody. Drain at most one emitted
    // summary to a run, and refill at most one consumed-level input row. The
    // builder cannot read its own output table as if it were sealed input.
    fn pump(io: &mut Memory, cursor: &OrdinaryCursor) {
        if let Some((key, value)) = io.output.pop_first() {
            assert!(io.runs.insert(key, value).is_none());
        }
        if cursor.phase != Phase::Branches {
            return;
        }
        let output = cursor.summary_output_prefix(cursor.level - 1);
        let input = cursor.input_stream();
        if !io.work.keys().any(|key| key.starts_with(&input)) {
            let next = io
                .runs
                .keys()
                .find(|(prefix, _)| prefix == &output)
                .cloned();
            if let Some(key) = next {
                let value = io.runs.remove(&key).unwrap();
                let mut input_key = input.clone();
                input_key.extend_from_slice(&key.1);
                io.work.insert(input_key, value);
            }
        }
        if io.output_closed.contains(&output)
            && !io.output.keys().any(|(prefix, _)| prefix == &output)
            && !io.runs.keys().any(|(prefix, _)| prefix == &output)
        {
            io.input_closed.insert(input);
        }
    }
    fn finish(io: &mut Memory, cursor: &mut OrdinaryCursor) {
        for _ in 0..100_000 {
            pump(io, cursor);
            let done = step(io, cursor).unwrap();
            let saved = bulk_assembly::encode(cursor).unwrap();
            // JSON's byte arrays can expand by 4x; this bound is independent of
            // input cardinality and includes the largest legal singleton leaf.
            assert!(saved.len() <= 4 * pages::MAX_PAGE_BYTES + 128 * 1024);
            *cursor = bulk_assembly::decode(&saved).unwrap();
            if done {
                return;
            }
        }
        panic!("fixture exceeded bounded unit envelope");
    }

    #[test]
    fn queue_exhaustion_waits_for_refill_and_explicit_input_close() {
        let mut io = Memory::default();
        let mut cursor = OrdinaryCursor::new(b"input/".to_vec(), b"output/".to_vec());
        assert!(!step(&mut io, &mut cursor).unwrap());
        assert!(!step(&mut io, &mut cursor).unwrap());
        assert!(cursor.waiting);
        assert!(io.output_closed.is_empty());
        for i in 1..=2 {
            let row = (key(i), vec![i as u8]);
            let mut work_key = b"input/".to_vec();
            work_key.extend_from_slice(&row.0);
            io.work
                .insert(work_key, bulk_assembly::encode(&row).unwrap());
            assert!(!step(&mut io, &mut cursor).unwrap());
            assert!(!cursor.waiting);
            assert!(io.work.is_empty());
            cursor = bulk_assembly::decode(&bulk_assembly::encode(&cursor).unwrap()).unwrap();
            assert!(!step(&mut io, &mut cursor).unwrap());
            assert!(cursor.waiting);
        }
        io.input_closed.insert(b"input/".to_vec());
        finish(&mut io, &mut cursor);
        assert_eq!(cursor.root.as_ref().unwrap().count, 2);
        assert!(io.output_closed.contains(&cursor.output_stream()));
    }

    #[test]
    fn sorted_bulk_reopens_after_every_unit_and_accepts_ordinary_edits() {
        let mut io = Memory::default();
        let rows: Vec<Entry> = (0..4096)
            .map(|i| (key(i), vec![(i % 251) as u8; 128]))
            .collect();
        input(&mut io, &rows);
        let mut cursor = OrdinaryCursor::new(b"input/".to_vec(), b"output/".to_vec());
        finish(&mut io, &mut cursor);
        let root = cursor.root.as_ref().unwrap();
        assert!(root.height > 0);
        assert_eq!(root.count, rows.len() as u64);
        assert_eq!(
            pages::get(&mut io, Some(root), &key(333)).unwrap(),
            Some(rows[333].1.clone())
        );
        let mut audited = Vec::new();
        assert_eq!(
            pages::audit(
                &mut io,
                Some(root),
                &mut BTreeSet::new(),
                10000,
                &mut |key, value| {
                    audited.push((key.to_vec(), value.to_vec()));
                    Ok(())
                }
            )
            .unwrap(),
            rows.len() as u64
        );
        assert_eq!(audited, rows);
        let successor = pages::edit(
            &mut io,
            Some(root),
            &[
                pages::Change {
                    key: key(333),
                    expected: Some(rows[333].1.clone()),
                    new: None,
                },
                pages::Change {
                    key: key(5000),
                    expected: None,
                    new: Some(b"new".to_vec()),
                },
            ],
        )
        .unwrap()
        .unwrap();
        assert_eq!(successor.count, root.count);
        assert_eq!(
            pages::get(&mut io, Some(&successor), &key(333)).unwrap(),
            None
        );
        assert_eq!(
            pages::get(&mut io, Some(&successor), &key(5000)).unwrap(),
            Some(b"new".to_vec())
        );
    }

    #[test]
    fn empty_map_empty_key_and_maximum_value() {
        let mut empty = Memory::default();
        input(&mut empty, &[]);
        let mut cursor = OrdinaryCursor::new(b"input/".to_vec(), b"output/".to_vec());
        finish(&mut empty, &mut cursor);
        assert!(cursor.root.is_none());
        let rows = vec![
            (Vec::new(), Vec::new()),
            (key(1), vec![255; pages::MAX_VALUE_BYTES]),
        ];
        let mut io = Memory::default();
        input(&mut io, &rows);
        let mut cursor = OrdinaryCursor::new(b"input/".to_vec(), b"output/".to_vec());
        finish(&mut io, &mut cursor);
        assert_eq!(
            pages::get(&mut io, cursor.root.as_ref(), &[]).unwrap(),
            Some(Vec::new())
        );
        assert_eq!(
            pages::get(&mut io, cursor.root.as_ref(), &key(1)).unwrap(),
            Some(rows[1].1.clone())
        );
    }

    #[test]
    fn wide_branch_fences_allow_three_page_tail_not_unary_nodes() {
        let children: Vec<Root> = (0..7u8)
            .map(|i| {
                let mut fence = vec![0; pages::MAX_KEY_BYTES];
                fence[0] = i;
                Root {
                    id: i as u64 + 1,
                    digest: [i; 32],
                    count: 1,
                    first: fence.clone(),
                    last: fence,
                    height: 0,
                }
            })
            .collect();
        let first = branch_prefix(&children).unwrap();
        assert_eq!(first, 2);
        let second = branch_prefix(&children[first..]).unwrap();
        assert_eq!(second, 2);
        assert_eq!(children.len() - first - second, 3);
        let mut io = Memory::default();
        assert!(pages::bulk_branch(&mut io, children[..1].to_vec()).is_err());
        assert!(pages::bulk_branch(&mut io, children[..4].to_vec()).is_err());
        assert!(pages::bulk_branch_size_allowed(
            pages::PAGE_HEADER_BYTES + 3 * pages::MAX_BRANCH_CHILD_BYTES, 3));
        let rows: Vec<Entry> = children
            .iter()
            .map(|child| (child.first.clone(), vec![7; pages::PAGE_TARGET_BYTES]))
            .collect();
        input(&mut io, &rows);
        let mut cursor = OrdinaryCursor::new(b"input/".to_vec(), b"output/".to_vec());
        finish(&mut io, &mut cursor);
        assert_eq!(cursor.root.as_ref().unwrap().height, 2);
        let mut audited = Vec::new();
        pages::audit(
            &mut io,
            cursor.root.as_ref(),
            &mut BTreeSet::new(),
            32,
            &mut |key, value| {
                audited.push((key.to_vec(), value.to_vec()));
                Ok(())
            },
        )
        .unwrap();
        assert_eq!(audited, rows);
    }

    #[test]
    fn duplicate_decoded_key_namespace_collision_and_cancellation_are_rejected() {
        let mut io = Memory::default();
        input(&mut io, &[(key(1), vec![1])]);
        let mut wrong_key = b"input/".to_vec();
        wrong_key.extend_from_slice(&key(2));
        io.work.insert(
            wrong_key,
            bulk_assembly::encode(&(key(1), vec![2u8])).unwrap(),
        );
        let mut cursor = OrdinaryCursor::new(b"input/".to_vec(), b"output/".to_vec());
        assert!(!step(&mut io, &mut cursor).unwrap());
        assert!(!step(&mut io, &mut cursor).unwrap());
        assert!(
            step(&mut io, &mut cursor)
                .unwrap_err()
                .contains("differs from decoded")
        );
        let mut colliding = OrdinaryCursor::new(b"input/".to_vec(), b"input/output/".to_vec());
        assert!(step(&mut io, &mut colliding).is_err());
        io.canceled = true;
        let mut fresh = OrdinaryCursor::new(b"input/".to_vec(), b"output/".to_vec());
        let saved = bulk_assembly::encode(&fresh).unwrap();
        assert!(step(&mut io, &mut fresh).is_err());
        assert_eq!(saved, bulk_assembly::encode(&fresh).unwrap());
    }
}
