//! Model tests for the whole-stream editor. Run only in the RH staging lane.
//! Storage is a caller-owned overlay: failures discard it, not roll it back.

use super::*;
use super::super as pages;
use std::collections::{BTreeMap, BTreeSet};

#[derive(Clone, Default)]
struct MemoryPageIo {
    compact: bool,
    next: u64,
    pages: BTreeMap<u64, Vec<u8>>,
    writes: BTreeMap<u64, usize>,
    reads: BTreeMap<u64, usize>,
    write_ptrs: BTreeMap<u64, usize>,
    retires: BTreeMap<u64, usize>,
    max_record: usize,
}

impl MemoryPageIo {
    fn reset_counts(&mut self) {
        self.writes.clear();
        self.reads.clear();
        self.write_ptrs.clear();
        self.retires.clear();
        self.max_record = 0;
    }

    fn assert_final_writes(&self) {
        assert!(self.writes.values().all(|count| *count == 1),
            "an edit must seal each written page ID only once: {:?}", self.writes);
        assert!(self.retires.values().all(|count| *count == 1));
        assert!(self.max_record <= pages::MAX_PAGE_BYTES);
    }
}

impl PageIo for MemoryPageIo {
    fn page_format(&self) -> PageFormat {
        if self.compact { PageFormat::CompactV3 } else { PageFormat::LegacyV2 }
    }
    fn get(&mut self, id: u64) -> PageResult<Vec<u8>> {
        *self.reads.entry(id).or_default() += 1;
        self.pages.get(&id).cloned().ok_or_else(|| format!("missing page {id}"))
    }

    fn allocate(&mut self) -> PageResult<u64> {
        self.next = self.next.checked_add(1).ok_or("page ID overflow")?;
        Ok(self.next)
    }

    fn put(&mut self, id: u64, raw: Vec<u8>) -> PageResult<()> {
        if id == 0 || id > self.next || raw.len() > pages::MAX_PAGE_BYTES {
            return Err("invalid final page write".into());
        }
        self.max_record = self.max_record.max(raw.len());
        *self.writes.entry(id).or_default() += 1;
        self.write_ptrs.insert(id, raw.as_ptr() as usize);
        self.pages.insert(id, raw);
        Ok(())
    }

    fn retire(&mut self, id: u64) -> PageResult<()> {
        self.pages.remove(&id).ok_or_else(|| format!("retire absent page {id}"))?;
        *self.retires.entry(id).or_default() += 1;
        Ok(())
    }
}

#[derive(Default)]
struct MemoryScratch {
    records: BTreeMap<Vec<u8>, Vec<u8>>,
    max_record: usize,
    puts: usize,
    put_kinds: BTreeMap<u8, usize>,
    bytes_written: usize,
    full_leaf_puts: usize,
    fail_on: Option<&'static str>,
    fault_seen: bool,
}

impl MemoryScratch {
    fn check(&mut self, operation: &'static str) -> PageResult<()> {
        if self.fail_on == Some(operation) {
            self.fail_on = None;
            self.fault_seen = true;
            return Err(format!("injected scratch {operation} failure"));
        }
        Ok(())
    }

    fn key(key: &[u8]) -> PageResult<()> {
        if key.len() != 8 { return Err("scratch key must be a fixed eight-byte ID".into()); }
        Ok(())
    }
}

impl<I: PageIo + ?Sized> EditScratch<I> for MemoryScratch {
    fn get(&mut self, _io: &mut I, key: &[u8]) -> PageResult<Option<Vec<u8>>> {
        self.check("get")?;
        Self::key(key)?;
        Ok(self.records.get(key).cloned())
    }

    fn put(&mut self, _io: &mut I, key: &[u8], value: &[u8]) -> PageResult<()> {
        self.check("put")?;
        Self::key(key)?;
        if value.len() > RECORD_MAX {
            return Err("scratch record exceeds bounded page wrapper".into());
        }
        self.max_record = self.max_record.max(value.len());
        self.puts += 1;
        self.bytes_written += value.len();
        if matches!(decode_record(value), Ok(Record::Node(Node { body: Body::Leaf(_), .. }))) {
            self.full_leaf_puts += 1;
        }
        if let Some(kind) = value.first() {
            *self.put_kinds.entry(*kind).or_default() += 1;
        }
        self.records.insert(key.to_vec(), value.to_vec());
        Ok(())
    }

    fn clear(&mut self, _io: &mut I) -> PageResult<()> {
        self.check("clear")?;
        self.records.clear();
        Ok(())
    }

    fn is_empty(&mut self, _io: &mut I) -> PageResult<bool> {
        self.check("is_empty")?;
        Ok(self.records.is_empty())
    }
}

fn key(n: u32) -> Vec<u8> { n.to_be_bytes().to_vec() }

fn insert(n: u32, value: Vec<u8>) -> Change {
    Change { key: key(n), expected: None, new: Some(value) }
}

fn run_stream(
    io: &mut MemoryPageIo, scratch: &mut MemoryScratch,
    root: Option<&Root>, changes: Vec<Change>,
) -> PageResult<Option<Root>> {
    let mut changes = changes.into_iter();
    edit_stream(io, scratch, root, |_| Ok(changes.next()))
}

fn rows(io: &mut MemoryPageIo, root: Option<&Root>) -> Vec<pages::Entry> {
    let mut output = Vec::new();
    let mut after: Option<Vec<u8>> = None;
    loop {
        // Even thirteen maximum-size values fit the independent scan byte bound.
        let page = pages::scan(io, root, None, None, after.as_deref(), 13).unwrap();
        if page.is_empty() { break; }
        assert!(after.as_ref().is_none_or(|last| last < &page[0].0));
        after = Some(page.last().unwrap().0.clone());
        output.extend(page);
    }
    output
}

fn assert_contents(
    io: &mut MemoryPageIo, root: Option<&Root>, expected: &BTreeMap<Vec<u8>, Vec<u8>>,
) {
    let expected_rows: Vec<_> = expected.iter().map(|(k, v)| (k.clone(), v.clone())).collect();
    assert_eq!(rows(io, root), expected_rows);
    let mut visited = BTreeSet::new();
    let mut audited = Vec::new();
    let count = pages::audit(io, root, &mut visited, 100_000, &mut |k, v| {
        audited.push((k.to_vec(), v.to_vec()));
        Ok(())
    }).unwrap();
    assert_eq!(count, expected.len() as u64);
    assert_eq!(audited, expected_rows);
    assert_eq!(visited.len(), io.pages.len(), "no unreachable final page remains");
    let stride = (expected.len() / 32).max(1);
    for (k, v) in expected.iter().step_by(stride) {
        assert_eq!(pages::get(io, root, k).unwrap().as_ref(), Some(v));
    }
    for k in [key(0), key(u32::MAX), vec![255; pages::MAX_KEY_BYTES]] {
        assert_eq!(pages::get(io, root, &k).unwrap().as_ref(), expected.get(&k));
    }
}

fn model_after(
    before: &BTreeMap<Vec<u8>, Vec<u8>>, changes: &[Change],
) -> BTreeMap<Vec<u8>, Vec<u8>> {
    let mut after = before.clone();
    for change in changes {
        assert_eq!(after.get(&change.key), change.expected.as_ref());
        if let Some(value) = &change.new { after.insert(change.key.clone(), value.clone()); }
        else { after.remove(&change.key); }
    }
    after
}

fn fixture(changes: &[Change]) -> (MemoryPageIo, Option<Root>, BTreeMap<Vec<u8>, Vec<u8>>) {
    let mut io = MemoryPageIo::default();
    let root = pages::edit(&mut io, None, changes).unwrap();
    let model = model_after(&BTreeMap::new(), changes);
    io.reset_counts();
    (io, root, model)
}

fn compare_edit(
    io: &mut MemoryPageIo, root: Option<Root>,
    model: &mut BTreeMap<Vec<u8>, Vec<u8>>, changes: Vec<Change>,
) -> Option<Root> {
    let mut predecessor = io.clone();
    let before_pages = predecessor.pages.clone();
    let mut oracle = io.clone();
    let oracle_root = pages::edit(&mut oracle, root.as_ref(), &changes).unwrap();
    let expected = model_after(model, &changes);
    io.reset_counts();
    let mut scratch = MemoryScratch::default();
    let next = run_stream(io, &mut scratch, root.as_ref(), changes).unwrap();
    io.assert_final_writes();
    assert!(scratch.max_record <= RECORD_MAX);
    assert!(scratch.records.is_empty(), "successful edit must release private scratch");
    assert_contents(io, next.as_ref(), &expected);
    assert_contents(&mut oracle, oracle_root.as_ref(), &expected);
    assert_contents(&mut predecessor, root.as_ref(), model);
    assert_eq!(predecessor.pages, before_pages);
    *model = expected;
    next
}

fn no_unary_branches(io: &mut MemoryPageIo, root: &Root) {
    if let pages::Page::Branch { children, .. } = pages::load(io, root).unwrap() {
        assert!(children.len() >= 2, "unary debt survives final root {:?}", root);
        for child in children { no_unary_branches(io, &child); }
    }
}

fn observed_json(raw: &[u8]) -> PageResult<Vec<u8>> {
    serde_json::to_vec(&crate::strict_json::value(raw)?).map_err(|error| error.to_string())
}

#[test]
fn stream_observed_assignments_match_indexed_preimages_without_point_reads() {
    let initial = (1..=512).map(|n| {
        let value = match n {
            1 | 3 => serde_json::Value::Null,
            2 => serde_json::Value::Bool(false),
            _ => serde_json::Value::String(format!("{n}:{}", "x".repeat(80))),
        };
        insert(n * 2, serde_json::to_vec(&value).unwrap())
    }).collect::<Vec<_>>();
    let (before, root, model) = fixture(&initial);
    assert!(root.as_ref().unwrap().height > 0);
    let mut wanted = BTreeMap::new();
    for n in 1..=256 {
        let k = key(n * 2);
        let new = match n % 4 {
            0 => model.get(&k).cloned(), // equal-value validation is not skipped
            1 => Some(b"null".to_vec()),
            2 => Some(b"true".to_vec()), // actual false is accepted and repaired
            _ => None,
        };
        wanted.insert(k, new);
    }
    wanted.insert(key(1), Some(b"null".to_vec())); // absent -> present JSON null
    wanted.insert(key(3), None); // absent remains absent
    wanted.insert(key(5), Some(b"false".to_vec()));

    // Reproduce the old route: actual indexed values, strict JSON read,
    // canonical expected bytes, then the unchanged explicit-preimage editor.
    let mut oracle = before.clone();
    let changes = wanted.iter().map(|(k, new)| {
        let actual = pages::get(&mut oracle, root.as_ref(), k).unwrap();
        Change { key: k.clone(), expected: actual.as_deref().map(observed_json).transpose().unwrap(), new: new.clone() }
    }).collect::<Vec<_>>();
    let expected = model_after(&model, &changes);
    let oracle_root = run_stream(&mut oracle, &mut MemoryScratch::default(), root.as_ref(), changes).unwrap();
    let oracle_reads: usize = oracle.reads.values().sum();

    let mut candidate = before.clone();
    let mut scratch = MemoryScratch::default();
    let mut assignments = wanted.into_iter();
    let candidate_root = edit_observed_stream(&mut candidate, &mut scratch, root.as_ref(),
        |_| Ok(assignments.next().map(|(key, new)| Assignment { key, new })), observed_json).unwrap();
    let candidate_reads: usize = candidate.reads.values().sum();
    assert!(candidate_reads < oracle_reads, "fused visit must eliminate the separate point-read pass");
    assert_eq!(candidate_root, oracle_root);
    assert_eq!(candidate.pages, oracle.pages, "final authenticated page bytes must remain identical");
    assert_eq!(candidate.writes, oracle.writes);
    assert_eq!(candidate.retires, oracle.retires);
    candidate.assert_final_writes();
    assert!(scratch.records.is_empty());
    assert_contents(&mut candidate, candidate_root.as_ref(), &expected);
    assert_contents(&mut before.clone(), root.as_ref(), &model);
    assert_eq!(expected.get(&key(1)), Some(&b"null".to_vec()));
    assert!(!expected.contains_key(&key(3)));
    assert_eq!(expected.get(&key(4)), Some(&b"true".to_vec()));
    assert!(!expected.contains_key(&key(6)));
}

#[test]
fn stream_observed_assignments_preserve_validation_and_atomic_failure() {
    for bad in [b"{".as_slice(), br#"{"a":1,"a":1}"#, b"true ", b"null "] {
        let mut initial = (1..=512).map(|n| insert(n,
            serde_json::to_vec(&"x".repeat(80)).unwrap())).collect::<Vec<_>>();
        initial.push(insert(4096, bad.to_vec()));
        let (before, root, model) = fixture(&initial);
        assert!(root.as_ref().unwrap().height > 0);
        let canonical = observed_json(bad);
        if let Ok(expected) = &canonical {
            let mut oracle = before.clone();
            assert!(run_stream(&mut oracle, &mut MemoryScratch::default(), root.as_ref(), vec![
                Change { key: key(4096), expected: Some(expected.clone()), new: Some(expected.clone()) },
            ]).is_err(), "the former no-op route must reject noncanonical actual bytes");
        }
        let mut candidate = before.clone();
        let mut scratch = MemoryScratch::default();
        let mut assignments = vec![
            Assignment { key: key(1), new: Some(b"false".to_vec()) },
            Assignment { key: key(4096), new: Some(canonical.unwrap_or_else(|_| b"null".to_vec())) },
        ].into_iter();
        assert!(edit_observed_stream(&mut candidate, &mut scratch, root.as_ref(),
            |_| Ok(assignments.next()), observed_json).is_err());
        assert!(candidate.writes.is_empty(), "late actual-value rejection occurs before final seal");
        assert!(candidate.retires.is_empty());
        assert_eq!(candidate.pages, before.pages);
        assert!(scratch.records.is_empty());
        assert_contents(&mut before.clone(), root.as_ref(), &model);
    }
    let (before, root, _) = fixture(&[insert(1, b"null".to_vec())]);
    let mut candidate = before.clone();
    let mut scratch = MemoryScratch::default();
    let mut duplicate = vec![
        Assignment { key: key(1), new: Some(b"null".to_vec()) },
        Assignment { key: key(1), new: None },
    ].into_iter();
    assert!(edit_observed_stream(&mut candidate, &mut scratch, root.as_ref(),
        |_| Ok(duplicate.next()), observed_json).unwrap_err().contains("strictly ordered"));
    assert_eq!(candidate.pages, before.pages);
    assert!(candidate.writes.is_empty());
    assert!(scratch.records.is_empty());
}

#[test]
fn stream_dense_empty_insertion_matches_batch_editor_and_seals_once() {
    let mut io = MemoryPageIo::default();
    let mut model = BTreeMap::new();
    let changes = (1..=8192).map(|n| insert(n, vec![(n % 251) as u8; 96])).collect();
    let root = compare_edit(&mut io, None, &mut model, changes).unwrap();
    assert!(root.height > 0);
    assert!(io.pages.len() > 2);
    no_unary_branches(&mut io, &root);
}

#[test]
fn stream_insertion_run_larger_than_an_old_leaf_preserves_both_fences() {
    let initial = vec![insert(0, b"left".to_vec()), insert(12001, b"right".to_vec())];
    let (mut io, root, mut model) = fixture(&initial);
    assert_eq!(root.as_ref().unwrap().height, 0);
    let changes = (1..=12000).map(|n| insert(n, vec![(n % 239) as u8; 96])).collect();
    let root = compare_edit(&mut io, root, &mut model, changes).unwrap();
    assert!(root.height > 0);
    assert_eq!(root.count, 12002);
    no_unary_branches(&mut io, &root);
}

fn random(state: &mut u64) -> u64 {
    *state = state.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
    *state
}

#[test]
fn stream_random_mixed_edits_match_batch_editor_and_ordered_model() {
    for seed in [1, 0x5eed, 0xdead_beef] {
        let mut state = seed;
        let initial: Vec<_> = (1..=256).map(|n| insert(n, vec![n as u8; 128])).collect();
        let (mut io, mut root, mut model) = fixture(&initial);
        for round in 0..24 {
            let mut selected = BTreeMap::new();
            for _ in 0..48 {
                let k = key((random(&mut state) % 512) as u32 + 1);
                let expected = model.get(&k).cloned();
                let new = match random(&mut state) % 5 {
                    0 => None,
                    1 => expected.clone(),
                    2 => Some(Vec::new()),
                    _ => Some(vec![(round + 1) as u8; (random(&mut state) % 1024) as usize]),
                };
                selected.insert(k.clone(), Change { key: k, expected, new });
            }
            root = compare_edit(&mut io, root, &mut model, selected.into_values().collect());
        }
    }
}

#[test]
fn stream_dense_deletion_collapses_to_leaf_and_then_empty() {
    let initial: Vec<_> = (1..=4096).map(|n| insert(n, vec![n as u8; 256])).collect();
    let (mut io, root, mut model) = fixture(&initial);
    let changes = initial[..4095].iter().map(|row| Change {
        key: row.key.clone(), expected: row.new.clone(), new: None,
    }).collect();
    let root = compare_edit(&mut io, root, &mut model, changes).unwrap();
    assert_eq!((root.height, root.count), (0, 1));
    assert_eq!(io.pages.len(), 1);
    let changes = vec![Change { key: key(4096), expected: Some(vec![0; 256]), new: None }];
    let root = compare_edit(&mut io, Some(root), &mut model, changes);
    assert!(root.is_none());
    assert!(io.pages.is_empty());
}

#[test]
fn stream_unary_underflow_crosses_parent_boundary_without_losing_untouched_rows() {
    let mut io = MemoryPageIo::default();
    let leaves: Vec<_> = (1..=8).map(|n| {
        pages::bulk_leaf(&mut io, vec![(key(n), vec![n as u8])]).unwrap()
    }).collect();
    let branches: Vec<_> = leaves.chunks(2).map(|pair| {
        pages::bulk_branch(&mut io, pair.to_vec()).unwrap()
    }).collect();
    let left = pages::bulk_branch(&mut io, branches[..2].to_vec()).unwrap();
    let right = pages::bulk_branch(&mut io, branches[2..].to_vec()).unwrap();
    let root = pages::bulk_branch(&mut io, vec![left, right]).unwrap();
    let mut model = (1..=8).map(|n| (key(n), vec![n as u8])).collect();
    let changes = (2..5).map(|n| Change {
        key: key(n), expected: Some(vec![n as u8]), new: None,
    }).collect();
    let root = compare_edit(&mut io, Some(root), &mut model, changes).unwrap();
    assert_eq!(root.count, 5);
    no_unary_branches(&mut io, &root);
}

#[test]
fn stream_local_deletion_preserves_distant_untouched_sibling_pages() {
    let mut io = MemoryPageIo::default();
    let mut leaves = Vec::new();
    let mut model = BTreeMap::new();
    for start in [1, 51, 101, 151] {
        let entries: Vec<_> = (start..start + 50).map(|n| {
            let row = (key(n), vec![n as u8; 256]);
            model.insert(row.0.clone(), row.1.clone());
            row
        }).collect();
        leaves.push(pages::bulk_leaf(&mut io, entries).unwrap());
    }
    let root = pages::bulk_branch(&mut io, leaves.clone()).unwrap();
    let distant: Vec<_> = leaves[2..].iter().map(|r| {
        (r.clone(), io.pages.get(&r.id).unwrap().clone())
    }).collect();
    let changes = (1..46).map(|n| Change {
        key: key(n), expected: Some(vec![n as u8; 256]), new: None,
    }).collect();
    let next = compare_edit(&mut io, Some(root), &mut model, changes).unwrap();
    assert_eq!(next.count, 155);
    for (authority, bytes) in distant {
        assert_eq!(io.pages.get(&authority.id), Some(&bytes));
        assert!(!io.writes.contains_key(&authority.id));
        assert_eq!(pages::load(&mut io, &authority).unwrap(),
            pages::decode(authority.id, &bytes).unwrap().0);
    }
    no_unary_branches(&mut io, &next);
}

#[test]
fn stream_empty_and_exact_noop_do_not_rewrite_scientific_pages() {
    let initial = vec![insert(1, Vec::new()), insert(3, b"present".to_vec())];
    let (mut io, root, mut model) = fixture(&initial);
    let root = compare_edit(&mut io, root, &mut model, Vec::new());
    assert!(io.writes.is_empty() && io.retires.is_empty());
    let before = root.clone();
    let changes = vec![
        Change { key: key(1), expected: Some(Vec::new()), new: Some(Vec::new()) },
        Change { key: key(2), expected: None, new: None },
        Change { key: key(3), expected: Some(b"present".to_vec()), new: Some(b"present".to_vec()) },
    ];
    let root = compare_edit(&mut io, root, &mut model, changes);
    assert_eq!(root, before);
    assert!(io.writes.is_empty() && io.retires.is_empty());
    let mut empty = MemoryPageIo::default();
    let mut scratch = MemoryScratch::default();
    assert!(run_stream(&mut empty, &mut scratch, None, Vec::new()).unwrap().is_none());
    assert!(empty.pages.is_empty());
}

#[test]
fn stream_maximum_key_and_value_roundtrip_and_noop() {
    let k = vec![42; pages::MAX_KEY_BYTES];
    let value = vec![73; pages::MAX_VALUE_BYTES];
    let mut io = MemoryPageIo::default();
    let mut model = BTreeMap::new();
    let root = compare_edit(&mut io, None, &mut model, vec![
        Change { key: k.clone(), expected: None, new: Some(value.clone()) },
    ]);
    let root = compare_edit(&mut io, root, &mut model, vec![
        Change { key: k, expected: Some(value.clone()), new: Some(value) },
    ]);
    assert_eq!(root.unwrap().count, 1);
    assert!(io.writes.is_empty());
}

#[test]
fn stream_wide_fences_split_then_collapse_without_unary_debt() {
    let initial: Vec<_> = (0..37u32).map(|n| {
        let mut k = vec![b'p'; pages::MAX_KEY_BYTES];
        k[pages::MAX_KEY_BYTES - 4..].copy_from_slice(&n.to_be_bytes());
        Change { key: k, expected: None, new: Some(vec![n as u8; 31]) }
    }).collect();
    let mut io = MemoryPageIo::default();
    let mut model = BTreeMap::new();
    let root = compare_edit(&mut io, None, &mut model, initial.clone()).unwrap();
    assert!(root.height > 1);
    no_unary_branches(&mut io, &root);
    let changes = initial[..36].iter().map(|row| Change {
        key: row.key.clone(), expected: row.new.clone(), new: None,
    }).collect();
    let root = compare_edit(&mut io, Some(root), &mut model, changes).unwrap();
    assert_eq!((root.height, root.count), (0, 1));
    assert_eq!(io.pages.len(), 1);
}

fn failed_overlay_is_discardable(changes: Vec<Change>) {
    let initial: Vec<_> = (1..=256).map(|n| insert(n, vec![n as u8; 256])).collect();
    let (mut committed, root, model) = fixture(&initial);
    let snapshot = committed.pages.clone();
    let mut overlay = committed.clone();
    let mut scratch = MemoryScratch::default();
    assert!(run_stream(&mut overlay, &mut scratch, root.as_ref(), changes).is_err());
    // The tree API permits staged writes on error. The transaction owner drops
    // that overlay; predecessor safety is not in-place rollback.
    drop(overlay);
    drop(scratch);
    assert_eq!(committed.pages, snapshot);
    assert_contents(&mut committed, root.as_ref(), &model);
}

#[test]
fn stream_rejects_late_wrong_preimage_false_noop_duplicate_and_unsorted_keys() {
    let valid = Change { key: key(1), expected: Some(vec![1; 256]), new: Some(vec![9; 256]) };
    let wrong = Change { key: key(256), expected: Some(vec![99; 256]), new: None };
    failed_overlay_is_discardable(vec![valid.clone(), wrong]);
    failed_overlay_is_discardable(vec![valid.clone(), Change {
        key: key(256), expected: Some(vec![99; 256]), new: Some(vec![99; 256]),
    }]);
    failed_overlay_is_discardable(vec![valid.clone(), valid.clone()]);
    failed_overlay_is_discardable(vec![Change {
        key: key(256), expected: Some(vec![0; 256]), new: None,
    }, valid]);
}

#[test]
fn stream_none_expected_does_not_match_present_empty_value() {
    let initial = vec![insert(1, Vec::new())];
    let (mut committed, root, model) = fixture(&initial);
    let mut overlay = committed.clone();
    let mut scratch = MemoryScratch::default();
    assert!(run_stream(&mut overlay, &mut scratch, root.as_ref(), vec![
        Change { key: key(1), expected: None, new: Some(b"replacement".to_vec()) },
    ]).is_err());
    assert_contents(&mut committed, root.as_ref(), &model);
}

#[test]
fn stream_rejects_oversize_key_expected_and_new_value() {
    for invalid in [
        Change { key: vec![1; pages::MAX_KEY_BYTES + 1], expected: None, new: Some(Vec::new()) },
        Change { key: key(2), expected: Some(vec![1; pages::MAX_VALUE_BYTES + 1]), new: None },
        Change { key: key(2), expected: None, new: Some(vec![1; pages::MAX_VALUE_BYTES + 1]) },
    ] {
        let mut io = MemoryPageIo::default();
        let mut scratch = MemoryScratch::default();
        assert!(run_stream(&mut io, &mut scratch, None, vec![invalid]).is_err());
    }
}

#[test]
fn stream_callback_error_after_valid_prefix_discards_only_overlay() {
    let initial: Vec<_> = (1..=1024).map(|n| insert(n, vec![n as u8; 128])).collect();
    let (mut committed, root, model) = fixture(&initial);
    let mut overlay = committed.clone();
    let mut scratch = MemoryScratch::default();
    let mut n = 0u32;
    let result = edit_stream(&mut overlay, &mut scratch, root.as_ref(), |_| {
        n += 1;
        if n == 513 { return Err("injected change stream failure".into()); }
        Ok(Some(Change {
            key: key(n), expected: Some(vec![n as u8; 128]), new: Some(vec![7; 128]),
        }))
    });
    assert!(result.is_err());
    assert_eq!(n, 513);
    assert_contents(&mut committed, root.as_ref(), &model);
}

#[test]
fn stream_scratch_read_write_and_clear_failures_preserve_committed_view() {
    let initial: Vec<_> = (1..=512).map(|n| insert(n, vec![n as u8; 128])).collect();
    let (mut committed, root, model) = fixture(&initial);
    for operation in ["get", "put", "clear"] {
        let mut overlay = committed.clone();
        let mut scratch = MemoryScratch { fail_on: Some(operation), ..Default::default() };
        let changes: Vec<_> = (1..=4096).map(|n| Change {
            key: key(n), expected: model.get(&key(n)).cloned(), new: Some(vec![19; 256]),
        }).collect();
        // Exercise the actual spill owner; default residency may legitimately
        // keep this entire fixture out of SQL scratch.
        let mut changes = changes.into_iter();
        let result = edit_stream_limits(&mut overlay, &mut scratch, root.as_ref(),
            |_| Ok(changes.next()), 0, 0);
        assert!(scratch.fault_seen, "fixture never exercised scratch {operation}");
        assert!(result.is_err(), "scratch {operation} failure was swallowed");
        drop(overlay);
        assert_contents(&mut committed, root.as_ref(), &model);
    }
}

#[test]
fn stream_scratch_records_have_fixed_ids_and_bounded_payloads() {
    let mut io = MemoryPageIo::default();
    let mut scratch = MemoryScratch::default();
    let mut n = 0u32;
    let root = edit_stream_limits(&mut io, &mut scratch, None, |_| {
        n += 1;
        Ok((n <= 4096).then(|| insert(n, vec![n as u8; 768])))
    }, 0, 0).unwrap().unwrap();
    assert!(scratch.puts > 0, "fixture must exercise the spill owner");
    assert!(scratch.max_record <= RECORD_MAX);
    assert!(scratch.records.is_empty());
    io.assert_final_writes();
    assert_eq!(root.count, 4096);
    let expected = (1..=4096).map(|n| (key(n), vec![n as u8; 768])).collect();
    assert_contents(&mut io, Some(&root), &expected);
}

#[test]
fn stream_even_empty_or_noop_input_authenticates_existing_root() {
    let initial = vec![insert(1, b"present".to_vec())];
    let (committed, root, _) = fixture(&initial);
    let root = root.unwrap();
    for changes in [
        Vec::new(),
        vec![Change { key: key(1), expected: Some(b"present".to_vec()), new: Some(b"present".to_vec()) }],
    ] {
        let mut overlay = committed.clone();
        *overlay.pages.get_mut(&root.id).unwrap().last_mut().unwrap() ^= 1;
        let mut scratch = MemoryScratch::default();
        assert!(run_stream(&mut overlay, &mut scratch, Some(&root), changes).is_err());
    }
}

#[test]
fn stream_retires_discarded_new_drafts_without_retiring_absent_storage_pages() {
    // Balanced partition initially isolates both tiny middle leaves. Normalizing
    // their shared boundary merges them before either is sealed to PageIo.
    let mut io = MemoryPageIo::default();
    let mut model = BTreeMap::new();
    let changes = [30_000, 1, 1, 30_000].into_iter().enumerate()
        .map(|(i, size)| insert(i as u32 + 1, vec![i as u8; size])).collect();
    let root = compare_edit(&mut io, None, &mut model, changes).unwrap();
    assert_eq!(root.count, 4);
    no_unary_branches(&mut io, &root);
}

#[test]
fn stream_rejects_foreign_or_unreadable_scratch_without_clearing_it() {
    for fail_admission in [false, true] {
        let mut io = MemoryPageIo::default();
        let mut scratch = MemoryScratch::default();
        let foreign = (19u64.to_be_bytes().to_vec(), b"another owner".to_vec());
        scratch.records.insert(foreign.0.clone(), foreign.1.clone());
        if fail_admission { scratch.fail_on = Some("is_empty"); }
        let result = edit_stream(&mut io, &mut scratch, None, |_| {
            panic!("failed scratch admission must not pull a change");
        });
        assert!(result.is_err());
        assert_eq!(scratch.records.get(&foreign.0), Some(&foreign.1));
        assert_eq!(scratch.records.len(), 1);
        assert!(io.pages.is_empty() && io.writes.is_empty() && io.retires.is_empty());
        assert_eq!(scratch.fault_seen, fail_admission);
    }
}

#[test]
fn stream_bounded_leaf_noop_avoids_scratch_and_update_only_seals_one_node() {
    let initial: Vec<_> = (1..=32).map(|n| insert(n, vec![n as u8; 64])).collect();
    let (mut io, root, model) = fixture(&initial);
    let root = root.unwrap();
    assert_eq!(root.height, 0);
    let mut scratch = MemoryScratch::default();
    let unchanged = run_stream(&mut io, &mut scratch, Some(&root), vec![Change {
        key: key(16), expected: Some(vec![16; 64]), new: Some(vec![16; 64]),
    }]).unwrap();
    assert_eq!(unchanged, Some(root.clone()));
    assert_eq!(scratch.puts, 0);
    assert!(scratch.put_kinds.is_empty() && scratch.records.is_empty());
    assert!(io.writes.is_empty() && io.retires.is_empty());
    assert_contents(&mut io, Some(&root), &model);

    let mut scratch = MemoryScratch::default();
    let change = Change {
        key: key(16), expected: Some(vec![16; 64]), new: Some(vec![91; 96]),
    };
    let expected = model_after(&model, &[change.clone()]);
    let next = run_stream(&mut io, &mut scratch, Some(&root), vec![change]).unwrap();
    // A bounded resident leaf never takes the old compulsory Node -> SQL ->
    // Sealed round trip. Private work is discarded, not flushed at cleanup.
    assert!(scratch.put_kinds.is_empty());
    assert_eq!(scratch.puts, 0);
    assert!(scratch.max_record <= RECORD_MAX && scratch.records.is_empty());
    io.assert_final_writes();
    assert_eq!(io.writes.len(), 1);
    assert!(io.retires.is_empty());
    assert_contents(&mut io, next.as_ref(), &expected);
}

#[test]
fn stream_sparse_leaf_edits_preserve_model_without_draft_spill() {
    let initial: Vec<_> = (1..=1024).map(|n| insert(n * 2, vec![n as u8; 128])).collect();
    let (mut io, root, model) = fixture(&initial);
    let mut changes = BTreeMap::new();
    for n in (1..1000).step_by(64) {
        for change in [
            Change { key: key(n * 2), expected: Some(vec![n as u8; 128]), new: Some(vec![29; 132]) },
            Change { key: key(n * 2 + 1), expected: None, new: Some(vec![31; 64]) },
            Change { key: key(n * 2 + 2), expected: Some(vec![(n + 1) as u8; 128]), new: None },
        ] { changes.insert(change.key.clone(), change); }
    }
    let changes: Vec<_> = changes.into_values().collect();
    let expected = model_after(&model, &changes);
    let mut original = io.clone();
    let mut spilled = io.clone();
    let mut scratch = MemoryScratch::default();
    let next = run_stream(&mut io, &mut scratch, root.as_ref(), changes.clone()).unwrap();
    assert_eq!(scratch.puts, 0, "this changed-role working set fits useful bounded residency");
    assert!(scratch.records.is_empty());
    io.assert_final_writes();
    assert_contents(&mut io, next.as_ref(), &expected);
    assert_contents(&mut original, root.as_ref(), &model);

    // Forced cold scratch must authenticate self-contained final leaf bytes,
    // not reload old pages or change partition/normalization decisions.
    let mut scratch = MemoryScratch::default();
    let mut changes = changes.into_iter();
    let spilled_root = edit_stream_limits(&mut spilled, &mut scratch, root.as_ref(),
        |_| Ok(changes.next()), 0, 0).unwrap();
    assert!(scratch.put_kinds.get(&7).copied().unwrap_or(0) > 1);
    assert_eq!(scratch.full_leaf_puts, 0);
    assert_eq!(spilled_root, next);
    assert_eq!(spilled.pages, io.pages);
    assert!(scratch.records.is_empty());
    spilled.assert_final_writes();
    assert_contents(&mut spilled, spilled_root.as_ref(), &expected);
}

#[test]
fn stream_prepared_leaf_cold_records_check_full_root_and_preimages() {
    let initial = vec![insert(2, Vec::new()), insert(4, vec![4; 512])];
    let (committed, root, model) = fixture(&initial);
    let root = root.unwrap();
    for fault in ["body", "digest", "count", "first", "last", "id", "height", "expanded"] {
        let mut authority = root.clone();
        let mut raw = committed.pages[&root.id].clone();
        let mut expanded_len = raw.len();
        match fault {
            "body" => *raw.last_mut().unwrap() ^= 1,
            "digest" => authority.digest[0] ^= 1,
            "count" => authority.count += 1,
            "first" => authority.first = key(1),
            "last" => authority.last = key(5),
            "id" => authority.id += 1,
            "height" => authority.height = 1,
            "expanded" => expanded_len += 1,
            _ => unreachable!(),
        }
        let record = Record::PreparedLeaf { root: authority, raw: Arc::new(raw), expanded_len, published: true };
        let encoded = encode_record(&record).unwrap();
        assert_eq!(record.encoded_bytes(), encoded.len());
        assert!(decode_record(&encoded).is_err(), "cold prepared leaf accepted {fault}");
    }
    for fault in ["summary", "underfull", "published"] {
        let mut io = committed.clone();
        let mut scratch = MemoryScratch::default();
        let mut editor = Editor { io: &mut io, scratch: &mut scratch,
            next: |_: &mut MemoryPageIo| Ok(None), pending: None, previous_key: None,
            serial: 1, retired: None, observe_preimage: None,
            resident: BTreeMap::new(), resident_bytes: 0,
            resident_limit: 0, resident_entries: 0 };
        let raw = editor.io.pages[&root.id].clone();
        let mut reference = Ref { summary: Summary::of(&root), backing: Backing::Draft(1),
            underfull: raw.len() < UNDERFULL_BYTES, published: true };
        match fault {
            "summary" => reference.summary.count += 1,
            "underfull" => reference.underfull = !reference.underfull,
            "published" => reference.published = false,
            _ => unreachable!(),
        }
        let expanded_len = raw.len();
        editor.put(1, Record::PreparedLeaf { root: root.clone(), raw: Arc::new(raw), expanded_len, published: true }).unwrap();
        assert!(editor.seal(reference).is_err(), "prepared seal accepted {fault}");
        assert!(editor.io.writes.is_empty());
    }
    for change in [
        Change { key: key(2), expected: None, new: Some(vec![1]) },
        Change { key: key(4), expected: Some(vec![9; 512]), new: Some(vec![7; 512]) },
    ] {
        let mut overlay = committed.clone();
        let mut scratch = MemoryScratch::default();
        assert!(run_stream(&mut overlay, &mut scratch, Some(&root), vec![change]).is_err());
        assert!(overlay.writes.is_empty());
        assert!(scratch.records.is_empty());
    }
    let mut predecessor = committed;
    assert_contents(&mut predecessor, Some(&root), &model);
}

#[test]
fn stream_typed_residency_and_prepared_seal_survive_eviction() {
    let initial: Vec<_> = (1..=32).map(|n| insert(n, vec![n as u8; 64])).collect();
    let (mut io, root, _) = fixture(&initial);
    let root = root.unwrap();
    let mut scratch = MemoryScratch::default();
    {
        let mut editor = Editor { io: &mut io, scratch: &mut scratch,
            next: |_: &mut MemoryPageIo| Ok(None), pending: None, previous_key: None,
            serial: 1, retired: None, observe_preimage: None,
            resident: BTreeMap::new(), resident_bytes: 0,
            resident_limit: RESIDENT_BYTES, resident_entries: RESIDENT_ENTRIES };
        let rows = (1..=32).map(|n| (key(n), vec![91; 64])).collect();
        let reference = editor.draft(Node { id: root.id, published: true, body: Body::Leaf(rows) }).unwrap();
        let Backing::Draft(key) = &reference.backing else { panic!("expected private draft") };
        let first = editor.get(*key).unwrap();
        let second = editor.get(*key).unwrap();
        let pointer = match (&first, &second) {
            (Record::PreparedLeaf { raw: a, .. }, Record::PreparedLeaf { raw: b, .. }) => {
                assert!(Arc::ptr_eq(a, b), "warm typed reads must reuse immutable canonical bytes");
                a.as_ptr() as usize
            }
            _ => panic!("bounded leaf should be prepared"),
        };
        assert_eq!(first.encoded_bytes(), encode_record(&first).unwrap().len());
        drop(first);
        drop(second);
        let before_reads = editor.io.reads.clone();
        let sealed = editor.seal(reference.clone()).unwrap();
        assert_eq!(editor.io.reads, before_reads, "seal must not authenticate the predecessor again");
        assert_eq!(editor.io.write_ptrs[&sealed.id], pointer, "unique prepared bytes move into final PageIo");
        assert_eq!(editor.scratch.puts, 0);
        assert_eq!(editor.seal(reference.clone()).unwrap(), sealed);
        assert_eq!(editor.seal(reference).unwrap(), sealed);
        assert_eq!(editor.io.writes[&sealed.id], 1);
    }
    scratch.clear(&mut io).unwrap();

    // Spill the original prepared record, then repeatedly evict/read its Sealed
    // shadow. A third seal may neither lose the marker nor replay the old draft.
    let (mut io, root, _) = fixture(&initial);
    let root = root.unwrap();
    let mut scratch = MemoryScratch::default();
    {
        let mut editor = Editor { io: &mut io, scratch: &mut scratch,
            next: |_: &mut MemoryPageIo| Ok(None), pending: None, previous_key: None,
            serial: 1, retired: None, observe_preimage: None,
            resident: BTreeMap::new(), resident_bytes: 0,
            resident_limit: 16 * 1024, resident_entries: 1 };
        let reference = editor.draft(Node { id: root.id, published: true,
            body: Body::Leaf((1..=32).map(|n| (key(n), vec![91; 64])).collect()) }).unwrap();
        editor.put(9000, Record::Retired { id: 999, next: None }).unwrap();
        assert_eq!(editor.scratch.put_kinds.get(&7), Some(&1));
        let sealed = editor.seal(reference.clone()).unwrap();
        for sentinel in [9001, 9002] {
            editor.put(sentinel, Record::Retired { id: 998, next: None }).unwrap();
            assert_eq!(editor.seal(reference.clone()).unwrap(), sealed);
        }
        assert_eq!(editor.io.writes.get(&sealed.id), Some(&1));
        assert!(editor.io.reads.is_empty(), "cold prepared bodies must not reload overwritten source IDs");
        assert_eq!(editor.resident_bytes, editor.resident.values().map(Resident::charge).sum::<usize>());
        assert!(editor.resident_bytes <= editor.resident_limit);
        assert!(editor.resident.len() <= editor.resident_entries);
        let writes = editor.scratch.puts;
        editor.put(1, Record::Sealed(sealed)).unwrap();
        assert_eq!(editor.scratch.puts, writes, "resident replacement does not flush stale bytes");
    }
    scratch.clear(&mut io).unwrap();
    io.assert_final_writes();

    // Capacity, not short logical length, governs byte pressure. Use a high
    // entry allowance so the second record can evict only for the byte budget.
    for inject_failure in [false, true] {
        let mut io = MemoryPageIo::default();
        let mut scratch = MemoryScratch::default();
        let mut editor = Editor { io: &mut io, scratch: &mut scratch,
            next: |_: &mut MemoryPageIo| Ok(None), pending: None, previous_key: None,
            serial: 1, retired: None, observe_preimage: None,
            resident: BTreeMap::new(), resident_bytes: 0,
            resident_limit: 6000, resident_entries: 100 };
        for n in [1, 2] {
            let mut value = Vec::with_capacity(4096);
            value.push(n);
            let record = Record::Dense { end: 1, expanded_end: 1, reset: 0, item: Item::Row((vec![n], value)) };
            assert!(record.owned_bytes() >= 4096);
            assert_eq!(record.encoded_bytes(), encode_record(&record).unwrap().len());
            if n == 2 && inject_failure { editor.scratch.fail_on = Some("put"); }
            let result = editor.put(n as u64, record);
            if n == 2 && inject_failure {
                assert!(result.is_err() && editor.scratch.fault_seen);
            } else { result.unwrap(); }
        }
        if !inject_failure {
            assert_eq!(editor.scratch.puts, 1);
            assert_eq!(editor.resident.len(), 1);
            assert_eq!(editor.resident_bytes, editor.resident.values().map(Resident::charge).sum::<usize>());
            assert!(editor.resident_bytes <= editor.resident_limit);
        }
        assert!(editor.io.writes.is_empty());
    }
}

#[test]
fn stream_prepared_leaf_split_merge_envelope_and_late_failure() {
    let initial: Vec<_> = (1..=32).map(|n| insert(n, vec![n as u8; 64])).collect();
    let (mut io, root, model) = fixture(&initial);
    let changes = vec![Change { key: key(16), expected: Some(vec![16; 64]), new: Some(vec![9; 30_000]) }];
    let expected = model_after(&model, &changes);
    let mut scratch = MemoryScratch::default();
    let mut changes = changes.into_iter();
    let next = edit_stream_limits(&mut io, &mut scratch, root.as_ref(),
        |_| Ok(changes.next()), 0, 0).unwrap();
    assert!(scratch.put_kinds.get(&7).copied().unwrap_or(0) > 0);
    assert_eq!(scratch.full_leaf_puts, 0, "normal split outputs also use canonical prepared leaves");
    io.assert_final_writes();
    assert_contents(&mut io, next.as_ref(), &expected);

    let mut merging = MemoryPageIo::default();
    let left = pages::bulk_leaf(&mut merging, (1..=40).map(|n| (key(n), vec![n as u8; 128])).collect()).unwrap();
    let right = pages::bulk_leaf(&mut merging, (41..=80).map(|n| (key(n), vec![n as u8; 128])).collect()).unwrap();
    let merge_root = pages::bulk_branch(&mut merging, vec![left, right]).unwrap();
    merging.reset_counts();
    let mut scratch = MemoryScratch::default();
    let mut changes = (1..=2).map(|n| Change {
        key: key(n), expected: Some(vec![n as u8; 128]), new: None,
    });
    let next = edit_stream_limits(&mut merging, &mut scratch, Some(&merge_root),
        |_| Ok(changes.next()), 0, 0).unwrap();
    assert!(scratch.put_kinds.get(&7).copied().unwrap_or(0) > 0);
    assert_eq!(scratch.full_leaf_puts, 0);
    let expected = (3..=80).map(|n| (key(n), vec![n as u8; 128])).collect();
    merging.assert_final_writes();
    assert_contents(&mut merging, next.as_ref(), &expected);

    // The complete Root plus payload wrapper can exceed the private envelope
    // for an otherwise valid maximum singleton. Preserve the old Node fallback.
    let mut io = MemoryPageIo::default();
    let mut scratch = MemoryScratch::default();
    let maximum = Change { key: vec![42; MAX_KEY_BYTES], expected: None, new: Some(vec![73; MAX_VALUE_BYTES]) };
    let expected = model_after(&BTreeMap::new(), &[maximum.clone()]);
    let mut changes = vec![maximum].into_iter();
    let next = edit_stream_limits(&mut io, &mut scratch, None,
        |_| Ok(changes.next()), 0, 0).unwrap();
    assert!(scratch.full_leaf_puts > 0);
    assert_eq!(scratch.put_kinds.get(&7), None);
    io.assert_final_writes();
    assert_contents(&mut io, next.as_ref(), &expected);

    let initial: Vec<_> = (1..=256).map(|n| insert(n, vec![n as u8; 128])).collect();
    let (committed, root, model) = fixture(&initial);
    let mut overlay = committed.clone();
    let mut scratch = MemoryScratch::default();
    let mut selected = [1u32, 65, 129].into_iter();
    let result = edit_stream_limits(&mut overlay, &mut scratch, root.as_ref(), |_| {
        let Some(n) = selected.next() else { return Err("late prepared stream failure".into()); };
        Ok(Some(Change { key: key(n), expected: Some(vec![n as u8; 128]), new: Some(vec![7; 128]) }))
    }, 0, 0);
    assert!(result.is_err());
    assert!(scratch.put_kinds.get(&7).copied().unwrap_or(0) > 0);
    assert!(scratch.records.is_empty());
    assert!(overlay.writes.is_empty(), "no speculative publication before normalization completes");
    drop(overlay);
    let mut predecessor = committed;
    assert_contents(&mut predecessor, root.as_ref(), &model);
}

#[test]
fn compact_prepared_leaf_preserves_expanded_edit_granularity_after_cold_spill() {
    for resident_limit in [0, RESIDENT_BYTES] {
        let mut io = MemoryPageIo { compact: true, ..Default::default() };
        let mut scratch = MemoryScratch::default();
        let mut editor = Editor { io: &mut io, scratch: &mut scratch,
            next: |_: &mut MemoryPageIo| Ok(None), pending: None, previous_key: None,
            serial: 1, retired: None, observe_preimage: None,
            resident: BTreeMap::new(), resident_bytes: 0,
            resident_limit, resident_entries: RESIDENT_ENTRIES };
        let rows = (0u32..32).map(|n| {
            let mut key = vec![b'p'; 192]; key.extend_from_slice(&n.to_be_bytes());
            (key, vec![n as u8; 64])
        }).collect::<Vec<_>>();
        let expanded_len = expanded_page_bytes(&Page::Leaf(rows.clone())).unwrap();
        assert!(expanded_len >= UNDERFULL_BYTES && expanded_len <= PAGE_TARGET_BYTES);
        let id = editor.io.allocate().unwrap();
        let reference = editor.draft(Node { id, published: false, body: Body::Leaf(rows.clone()) }).unwrap();
        assert!(!reference.underfull, "compressed bytes must not shrink logical leaf granularity");
        let Backing::Draft(record_id) = &reference.backing else { panic!("expected draft") };
        let Record::PreparedLeaf { raw, expanded_len: stored, .. } = editor.get(*record_id).unwrap() else {
            panic!("expected prepared leaf");
        };
        assert!(raw.len() < UNDERFULL_BYTES);
        assert_eq!(stored, expanded_len);
        let root = editor.seal(reference).unwrap();
        assert_eq!(pages::load(editor.io, &root).unwrap(), Page::Leaf(rows));
        assert_eq!(editor.io.writes[&id], 1);
        if resident_limit == 0 { assert!(editor.scratch.puts > 0); }
    }
}

fn compact_branch_pack_groups(prefix_len: usize, count: u32, disk: bool, pair: bool) -> Vec<Vec<Root>> {
    let mut io = MemoryPageIo { compact: true, next: count as u64, ..Default::default() };
    let mut scratch = MemoryScratch::default();
    let mut editor = Editor { io: &mut io, scratch: &mut scratch,
        next: |_: &mut MemoryPageIo| Ok(None), pending: None, previous_key: None,
        serial: 1, retired: None, observe_preimage: None,
        resident: BTreeMap::new(), resident_bytes: 0,
        resident_limit: 0, resident_entries: 0 };
    let mut run = Run::empty();
    for n in 0..count {
        let mut first = vec![b'p'; prefix_len]; first.extend_from_slice(&(n * 2).to_be_bytes());
        let mut last = vec![b'p'; prefix_len]; last.extend_from_slice(&(n * 2 + 1).to_be_bytes());
        let root = Root { id: n as u64 + 1, digest: [n as u8; 32], count: 2, height: 0, first, last };
        editor.push(&mut run, Item::Child(Ref::old(root))).unwrap();
    }
    assert!(matches!(run, Run::Memory { .. }), "test must explicitly compare the same bounded frontier");
    if disk { run = Run::Disk(editor.into_disk(run).unwrap()); }
    let packed = editor.pack(run, 1, &[], pair).unwrap();
    let Run::Memory { items, .. } = packed else { panic!("small output frontier") };
    let mut groups = Vec::new();
    for item in items {
        let Item::Child(reference) = item else { panic!("branch reference") };
        let Node { body: Body::Branch { height: 1, children }, .. } = editor.node(&reference).unwrap() else {
            panic!("branch draft");
        };
        let roots = children.into_iter().map(|child| match child.backing {
            Backing::Old(root) => root, _ => panic!("unchanged child"),
        }).collect::<Vec<_>>();
        let page = Page::Branch { height: 1, children: roots.clone() };
        let (raw, _) = encode_for(PageFormat::CompactV3, reference.summary.id, &page).unwrap();
        assert!(page_size_allowed(raw.len(), roots.len(), false));
        assert!(expanded_page_bytes(&page).unwrap() <= MAX_PAGE_BYTES);
        groups.push(roots);
    }
    groups
}

#[test]
fn compact_stream_branch_splits_reset_first_key_and_bound_expansion_identically_on_disk() {
    // The whole compact body can fit the physical target while its expanded
    // fences exceed one MiB; an expansion-only split must still occur.
    for (prefix_len, count) in [(8192, 100), (12000, 80)] {
        for pair in [false, true] {
            let resident = compact_branch_pack_groups(prefix_len, count, false, pair);
            let spilled = compact_branch_pack_groups(prefix_len, count, true, pair);
            assert_eq!(resident, spilled, "spilling must preserve exact packing boundaries");
            assert_eq!(resident.len(), 2, "independent first fences must not force tiny two-child branches");
            assert_eq!(resident[0].len(), count as usize / 2);
            assert_eq!(resident[1].len(), count as usize / 2);
            let flat = resident.into_iter().flatten().collect::<Vec<_>>();
            assert_eq!(flat.len(), count as usize);
            assert!(flat.windows(2).all(|pair| pair[0].last < pair[1].first));
        }
    }
}

#[test]
fn compact_stream_leaf_update_and_delete_preserve_mixed_legacy_paths() {
    let initial = (1..=1024).map(|n| insert(n * 2, vec![n as u8; 128])).collect::<Vec<_>>();
    let (legacy, root, model) = fixture(&initial);
    let changes = (1..=128).map(|n| Change {
        key: key(n * 2), expected: model.get(&key(n * 2)).cloned(),
        new: (n % 3 != 0).then(|| vec![71; 132]),
    }).collect::<Vec<_>>();
    let expected = model_after(&model, &changes);
    let mut resident = legacy.clone(); resident.compact = true;
    let mut spilled = resident.clone();
    let next = run_stream(&mut resident, &mut MemoryScratch::default(), root.as_ref(), changes.clone()).unwrap();
    let mut changes = changes.into_iter();
    let spilled_next = edit_stream_limits(&mut spilled, &mut MemoryScratch::default(), root.as_ref(),
        |_| Ok(changes.next()), 0, 0).unwrap();
    assert_eq!(next, spilled_next);
    assert_eq!(resident.pages, spilled.pages);
    resident.assert_final_writes();
    assert_contents(&mut resident, next.as_ref(), &expected);
    assert_contents(&mut legacy.clone(), root.as_ref(), &model);
    assert!(resident.pages.values().any(|raw| raw.starts_with(b"RHXMAP02")), "cold legacy pages remain unchanged");
    assert!(resident.pages.values().any(|raw| raw.starts_with(b"RHXMAP03")), "changed pages use the admitted successor");
}

