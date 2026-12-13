//! Release-mode synthetic comparison of the v4 writer. Time the ordinary
//! preimage batch, then the identical stream of physical appends and resumed
//! merges. A fresh writer cache starts each trial. Exclude fixture copying,
//! data generation and final byte comparisons from the intervals.
//!
//! Models measured geometry, not a replay of private postings, SQLite or
//! host queueing. The deepest tree has real binary branches to height 20.
//! Only the foreground is queried. Disjoint padding is hashed by the same
//! page codec but its bodies are not retained. Selecting one fails the test.
use super::*;
use crate::model;
use serde_json::json;
use std::collections::VecDeque;
use std::time::{Duration, Instant};

const CUT: u64 = 67_276;
const DOMAIN: usize = 16_384;
const PROBES: usize = 2_764;

fn event(gram: usize, owner: usize) -> Vec<u8> {
    let letters = [gram / 676, gram / 26 % 26, gram % 26]
        .map(|n| char::from(b'a' + n as u8))
        .into_iter()
        .collect::<String>();
    model::encode_key(&[
        json!("project"),
        json!("mission"),
        json!("delegated"),
        json!("capture"),
        json!("content"),
        json!(letters),
        json!(format!("synthetic-{owner:032x}")),
        json!(3),
    ])
    .unwrap()
}

// No IDs are shared or fabricated. The unused subtrees contain one valid
// normal coordinate per leaf and are outside all checked windows and merges.
struct Padding<'a>(&'a mut Mem);
impl PageIo for Padding<'_> {
    fn get(&mut self, _: u64) -> Result<Vec<u8>> {
        panic!("padding read")
    }
    fn allocate(&mut self) -> Result<u64> {
        self.0.allocate()
    }
    fn put(&mut self, _: u64, _: Vec<u8>) -> Result<()> {
        Ok(())
    }
    fn retire(&mut self, _: u64) -> Result<()> {
        panic!("padding retired")
    }
    fn page_format(&self) -> pages::PageFormat {
        self.0.page_format()
    }
}
impl Padding<'_> {
    fn subtree(&mut self, height: u8, cut: u64) -> Root {
        if height == 0 {
            let mut k = vec![255];
            k.extend(self.0.next.to_be_bytes());
            k.extend([b'z'; 32]);
            return pages::bulk_leaf(self, vec![(coordinate(&k, cut).unwrap(), vec![0])]).unwrap();
        }
        let a = self.subtree(height - 1, cut);
        let b = self.subtree(height - 1, cut);
        pages::bulk_branch(self, vec![a, b]).unwrap()
    }
}

fn run(io: &mut Mem, level: usize, cut: u64, owners: usize) -> Run {
    let mut run = Run::default();
    let size = DOMAIN.min(BLOCK_ROWS << level);
    for start in (0..size).step_by(64) {
        let rows = (start..start + 64)
            .map(|i| {
                let gram = i * DOMAIN / size;
                let owner = if level == 19 && gram % 2 == 0 {
                    2
                } else {
                    10 + i % owners
                };
                let key = event(gram, owner);
                let value = (gram % 4 != 0).then(|| b"true".to_vec());
                Row {
                    point: Point { key, cut },
                    value,
                }
            })
            .collect();
        run.append(io, rows).unwrap();
    }
    if level == 19 {
        assert_eq!(run.normal.roots.len(), 1);
        for i in stamp(&[b'z'; 32]) {
            run.filter[i / 8] |= 1 << (i % 8);
        }
        while run.normal.roots[0].height < 20 {
            let right = Padding(io).subtree(run.normal.roots[0].height, cut);
            run.normal.push(io, right).unwrap();
        }
    }
    run
}

fn fixture() -> (Segments, Mem) {
    let mut io = Mem::default();
    let mut s = Segments::new(12_801);
    s.latest_cut = CUT;
    s.levels.resize_with(20, Level::default);
    for level in [0usize, 2, 4, 5, 6, 7, 8, 9, 10, 11, 19] {
        let owners = if level == 19 {
            DOMAIN
        } else {
            17 * (level + 1)
        };
        let source = run(&mut io, level, CUT - 2 * level as u64, owners);
        s.levels[level].ready.push(source);
    }
    for level in [13usize, 16, 18] {
        let cut = CUT - 2 * level as u64;
        let owners = if level == 13 { 440 } else { DOMAIN };
        let mut merge = Merge {
            left: run(&mut io, level, cut - 1, owners),
            right: run(&mut io, level, cut, owners),
            output: Run::default(),
        };
        assert!(!merge.step(&mut io).unwrap());
        s.levels[level].merging = Some(merge);
    }
    s.check().unwrap();
    assert_eq!(s.visible().count(), 20);
    assert!(
        s.visible()
            .all(|r| !r.empty() && r.wide.start == r.wide.end)
    );
    (s, io)
}

struct Work {
    keys: Vec<Vec<u8>>,
    expected: Vec<Option<Selected>>,
    changes: usize,
}

fn work(owner: usize, spread: bool, changes: usize) -> Work {
    let mut keys = Vec::new();
    let mut expected = Vec::new();
    for i in 0..PROBES {
        let gram = if spread { i * DOMAIN / PROBES } else { i };
        keys.push(event(gram, owner));
        expected
            .push((owner == 2 && gram % 2 == 0).then(|| (gram % 4 != 0).then(|| b"true".to_vec())));
    }
    Work {
        keys,
        expected,
        changes,
    }
}

#[derive(Clone, Copy, PartialEq, Debug)]
enum Lookup {
    Point,
    Batch,
    Prevalidated,
}

// The prevalidated control receives the exact same changed rows without
// performing a lookup. Recheck the entire resulting root manifest against
// the scalar oracle, including allocation order, compactions and frontiers.
fn sample(
    base: &Segments,
    original: &Mem,
    work: &Work,
    method: Lookup,
) -> (Vec<u8>, serde_json::Value) {
    let mut s = base.clone();
    let mut io = original.snapshot();
    let keys = work.keys.iter().map(Vec::as_slice).collect::<Vec<_>>();
    let mut inputs = keys.chunks(LOOKUP_BATCH_KEYS);
    let mut pending = VecDeque::new();
    let mut lookup = Duration::ZERO;
    let mut checked = 0;
    let start = Instant::now();
    s.apply_sorted(&mut io, CUT + 1, |io, view| {
        loop {
            if let Some(row) = pending.pop_front() {
                return Ok(Some(row));
            }
            let Some(chunk) = inputs.next() else {
                return Ok(None);
            };
            if method != Lookup::Prevalidated {
                let mut got = Vec::with_capacity(chunk.len());
                let t = Instant::now();
                match method {
                    Lookup::Point => {
                        for key in chunk {
                            got.push(view.selection(io, key, CUT)?);
                        }
                    }
                    Lookup::Batch => view.selections(io, chunk, CUT, |k, v| {
                        assert_eq!(k, chunk[got.len()]);
                        got.push(v);
                        Ok(())
                    })?,
                    Lookup::Prevalidated => unreachable!(),
                }
                lookup += t.elapsed();
                assert_eq!(got, work.expected[checked..checked + chunk.len()]);
            }
            for &key in chunk {
                if (checked + 1) * work.changes / PROBES != checked * work.changes / PROBES {
                    pending.push_back((key.to_vec(), Some(b"true".to_vec())));
                }
                checked += 1;
            }
        }
    })
    .unwrap();
    let elapsed = start.elapsed();
    assert_eq!(checked, PROBES);
    s.check().unwrap();
    let counters = io.cache.metrics();
    let stats = json!({
        "path": format!("{method:?}"), "elapsed_us": elapsed.as_micros(),
        "lookup_us": lookup.as_micros(), "cache_hits": counters[0].1,
        "page_decodes": counters[4].1, "expanded_bytes": counters[6].1,
        "peak_cache_bytes": counters[7].1, "created": io.next - original.next,
        "retired": io.retired - original.retired,
    });
    (serde_json::to_vec(&s).unwrap(), stats)
}

// Measure the three resumed merges independently, excluding all lookup,
// input ordering and new low-level work. Each arriving 256-row block
// advances each already-active merge once. The sources remain unfinished.
fn resumed_merges(base: &Segments, original: &Mem, changes: usize) -> u128 {
    let mut io = original.snapshot();
    let mut merges = base
        .levels
        .iter()
        .filter_map(|l| l.merging.clone())
        .collect::<Vec<_>>();
    assert_eq!(merges.len(), 3);
    let start = Instant::now();
    for _ in 0..changes.div_ceil(BLOCK_ROWS) {
        for merge in &mut merges {
            assert!(!merge.step(&mut io).unwrap());
        }
    }
    start.elapsed().as_micros()
}

#[test]
#[ignore = "release-mode staged synthetic posting geometry"]
fn posting_scale_comparison() {
    let started = Instant::now();
    let (s, io) = fixture();
    let occupancy = s
        .visible()
        .map(|r| r.filter.iter().map(|b| b.count_ones()).sum::<u32>())
        .collect::<Vec<_>>();
    println!(
        "{}",
        json!({
            "levels": s.levels.len(), "visible": s.visible().count(),
            "max_height": s.audit_roots().unwrap().iter().map(|r| r.height).max().unwrap(),
            "retained_pages": io.pages.len(), "filter_bits_set": occupancy,
            "setup_ms": started.elapsed().as_millis(),
        })
    );
    for (name, work) in [
        ("mixed", work(2, true, 0)),
        ("clustered", work(1, false, 22)),
        ("sparse", work(1, true, 22)),
        ("dense", work(1, true, PROBES)),
    ] {
        let stamp = stamp(&work.keys[0]);
        let eligible = s
            .visible()
            .filter(|run| run.may_contain(&stamp).unwrap())
            .count();
        let mut oracle = None;
        for pair in 0..5 {
            let mut order = [Lookup::Point, Lookup::Batch, Lookup::Prevalidated];
            if pair % 2 == 1 {
                order.swap(0, 1);
            }
            let mut samples = Vec::new();
            for method in order {
                if work.changes == 0 && method == Lookup::Prevalidated {
                    continue;
                }
                let (bytes, stats) = sample(&s, &io, &work, method);
                assert!(oracle.get_or_insert_with(|| bytes.clone()) == &bytes);
                samples.push(stats);
            }
            let merge_us = if work.changes == 0 {
                0
            } else {
                resumed_merges(&s, &io, work.changes)
            };
            println!(
                "{}",
                json!({
                    "case": name, "pair": pair, "probes": PROBES, "eligible": eligible,
                    "changes": work.changes, "active_merges_us": merge_us, "samples": samples,
                })
            );
        }
    }
}

// A separate calibration for expanded, dispersed paths in a large history.
// The prior fixture clusters 16,384 foreground rows in each large run,
// independent of its padded height. Here an identical probe count touches
// 68 or 3,250 real leaves in each saturated run, or the same branches with
// leaf reads excluded by authenticated gaps. No private corpus or guesses
// about hits, distribution, storage latency or applied queueing are used.
const ROLE_ROWS: usize = 3250;
const OWNER: usize = 65_536;
const SPREAD: usize = 4_096;
const LETTERS: usize = 58;
const SPARSE_BASE: usize = 8_192;

fn lexical(gram: usize, owner: usize) -> Vec<u8> {
    assert!(gram < LETTERS.pow(3));
    let letter = |n: usize| char::from(b'A' + (n % LETTERS) as u8);
    let text: String = [
        letter(gram / LETTERS.pow(2)),
        letter(gram / LETTERS),
        letter(gram),
    ]
    .into_iter()
    .collect();
    model::encode_key(&[
        json!("project"),
        json!("mission"),
        json!("delegated"),
        json!("capture"),
        json!("content"),
        json!(text),
        json!(format!("synthetic-{owner:032x}")),
        json!(3),
    ])
    .unwrap()
}

// Interleave disjoint subtrees to force real height and fanout along the
// measured paths without storing unqueried bodies. Every sibling has unique
// IDs, a canonical framed row per padding leaf and genuine recursive hashes.
// A padding body read fails through Mem::get. Only construction uses Padding.
fn padding(p: &mut Padding<'_>, height: u8, cut: u64, prefix: &[u8]) -> Root {
    if height == 0 {
        let mut key = prefix.to_vec();
        key.extend(p.0.next.to_be_bytes());
        let raw = coordinate(&key, cut).unwrap();
        return pages::bulk_leaf(p, vec![(raw, vec![0])]).unwrap();
    }
    let left = padding(p, height - 1, cut, prefix);
    let right = padding(p, height - 1, cut, prefix);
    pages::bulk_branch(p, vec![left, right]).unwrap()
}

fn dispersed(io: &mut Mem, height: u8, cut: u64) -> Run {
    const CLUSTER: usize = ROLE_ROWS.div_ceil(48);
    let mut run = Run::default();
    for slot in 0..SPREAD {
        let low = if slot < CLUSTER {
            slot * 50
        } else {
            SPARSE_BASE + (slot - CLUSTER) * 3
        };
        let pad = if slot < CLUSTER { low + 49 } else { low + 2 };
        let width = if slot < CLUSTER { 48 } else { 64 };
        let mut rows = Vec::with_capacity(width);
        for j in 0..width {
            let gram = if slot < CLUSTER { low + j } else { low };
            let owner = if j < width / 2 {
                slot * 13 + j
            } else {
                OWNER + 1 + slot * 13 + j
            };
            // Within a leaf for one gram, both halves are independently
            // ordered and the missing owner always lies between them.
            rows.push(Row {
                point: Point {
                    key: lexical(gram, owner),
                    cut,
                },
                value: Some(b"true".to_vec()),
            });
        }
        run.append(io, rows).unwrap();
        let prefix = lexical(pad, 0);
        for depth in 0..height - 12 {
            let right = padding(&mut Padding(io), depth, cut, &prefix);
            run.normal.push(io, right).unwrap();
        }
    }
    assert_eq!(run.normal.roots.len(), 1);
    assert_eq!(run.normal.roots[0].height, height);
    assert!(run.filter.iter().all(|b| *b == 255));
    run
}

fn spread_fixture() -> (Segments, Mem) {
    let mut io = Mem::default();
    let mut s = Segments::new(12_801);
    s.latest_cut = CUT;
    s.levels.resize_with(20, Level::default);
    for level in 0..10 {
        // Small, unsaturated histories. Keep their suffix disjoint from
        // OWNER, and verify the actual filter decision below.
        let source = run(&mut io, 0, CUT - level as u64, 1);
        s.levels[level].ready.push(source);
    }
    for level in 13..20 {
        let source = dispersed(&mut io, (level + 1) as u8, CUT - level as u64);
        s.levels[level].ready.push(source);
    }
    s.check().unwrap();
    assert_eq!(s.visible().count(), 17);
    assert_eq!(
        s.visible()
            .filter(|r| r.may_contain(&stamp(&lexical(0, OWNER))).unwrap())
            .count(),
        7
    );
    (s, io)
}

fn foreground_trial(s: &Segments, io: &mut Mem, keys: &[Vec<u8>], pair: usize, name: &str) {
    let keys = keys.iter().map(Vec::as_slice).collect::<Vec<_>>();
    let mut checked = 0;
    io.cache = pages::WriteCache::default();
    let start = Instant::now();
    s.selections(io, &keys, CUT, |k, value| {
        assert_eq!(k, keys[checked]);
        assert_eq!(value, None);
        checked += 1;
        Ok(())
    })
    .unwrap();
    let us = start.elapsed().as_micros();
    assert_eq!(checked, ROLE_ROWS);
    let counters = io.cache.metrics();
    println!(
        "{}",
        json!({
            "case":name,"pair":pair,"lookup_us":us,"probes":checked,
            "cache_hits":counters[0].1,"evicted":counters[2].1,
            "page_decodes":counters[4].1,"decoded_bytes":counters[5].1,
            "expanded_bytes":counters[6].1,"peak_cache_bytes":counters[7].1
        })
    );
}

#[test]
#[ignore = "release-mode production-scale foreground fanout calibration"]
fn posting_foreground_fanout() {
    let started = Instant::now();
    let (s, mut io) = spread_fixture();
    let clustered = (0..ROLE_ROWS)
        .map(|i| lexical(i / 48 * 50 + i % 48, OWNER))
        .collect::<Vec<_>>();
    let sparse = (0..ROLE_ROWS)
        .map(|i| lexical(SPARSE_BASE + i * 3, OWNER))
        .collect::<Vec<_>>();
    let gaps = (0..ROLE_ROWS)
        .map(|i| lexical(SPARSE_BASE + i * 3 + 1, OWNER))
        .collect::<Vec<_>>();
    let mut order = [("clustered", clustered), ("sparse", sparse), ("gaps", gaps)];
    println!(
        "{}",
        json!({
            "case":"foreground_setup","setup_ms":started.elapsed().as_millis(),
            "visible":s.visible().count(),"eligible":7,"height_range":[14,20],
            "retained_pages":io.pages.len(),
            "retained_bytes":io.pages.values().map(Vec::len).sum::<usize>()
        })
    );
    for pair in 0..3 {
        for (name, keys) in &order {
            foreground_trial(&s, &mut io, keys, pair, name);
        }
        order.rotate_left(1);
    }
}

// Independent calibration of the three resumed merges and the complete
// prevalidated posting write (low-level cascades included). Foreground
// lookups, TEMP SQL, upper-layer preparation and new-key checks are out
// of scope. Reusing this exact fixture at each pin compares the surviving
// manifest digests, allocator, retirements and physical work as well as time.
fn merge_source(io: &mut Mem, cut: u64, insertion: bool) -> Run {
    let mut source = Run::default();
    for start in (0..65_536).step_by(64) {
        let rows = (start..start + 64)
            .map(|i| Row {
                point: Point {
                    key: lexical(i, OWNER + 1),
                    cut,
                },
                value: insertion.then(|| b"true".to_vec()),
            })
            .collect();
        source.append(io, rows).unwrap();
    }
    source
}

fn merge_fixture() -> (Segments, Mem) {
    let mut s = Segments::new(12_801);
    let mut io = Mem::default();
    s.latest_cut = CUT;
    s.levels.resize_with(20, Level::default);
    for level in [13usize, 16, 18] {
        let cut = CUT - 2 * level as u64;
        let mut merge = Merge {
            left: merge_source(&mut io, cut - 1, true),
            right: merge_source(&mut io, cut, false),
            output: Run::default(),
        };
        assert!(!merge.step(&mut io).unwrap());
        s.levels[level].merging = Some(merge);
    }
    s.check().unwrap();
    (s, io)
}

// The weighted count gains one per promoted row. An active merge's
// output is one level higher than its two inputs even before completion.
// Physical counts include at most count-1 consumed rows in each held
// first leaf. Use the same conservative interval as the live projection.
fn merge_bounds(s: &Segments) -> (u64, u64, u64) {
    let (mut min, mut max, mut blocks) = (0, 0, 0);
    let mut add = |r: &Run, h: u64| {
        assert_eq!(r.wide.start, r.wide.end);
        let count = r.normal.roots.iter().map(|p| p.count).sum::<u64>();
        let stale = if r.normal.after.is_some() {
            r.normal.roots[0].count - 1
        } else {
            0
        };
        min += h * (count - stale);
        max += h * count;
    };
    for (i, l) in s.levels.iter().enumerate() {
        blocks += (l.ready.len() as u64 + 2 * u64::from(l.merging.is_some())) << i;
        for r in &l.ready {
            add(r, i as u64);
        }
        if let Some(m) = &l.merging {
            add(&m.left, i as u64);
            add(&m.right, i as u64);
            add(&m.output, i as u64 + 1);
        }
    }
    (min, max, blocks)
}

fn merge_trial(
    base: &Segments,
    original: &Mem,
    pair: usize,
    rows: usize,
    active_only: bool,
) -> String {
    let mut s = base.clone();
    let mut io = original.snapshot();
    let before = merge_bounds(&s);
    let blocks = rows.div_ceil(BLOCK_ROWS);
    let mut input = (0..rows)
        .map(|i| (lexical(i, OWNER), Some(b"true".to_vec())))
        .collect::<Vec<_>>()
        .into_iter();
    let start = Instant::now();
    if active_only {
        for _ in 0..blocks {
            for level in &mut s.levels {
                if let Some(m) = level.merging.as_mut() {
                    assert!(!m.step(&mut io).unwrap());
                }
            }
        }
    } else {
        s.apply_sorted(&mut io, CUT + 1, |_, _| Ok(input.next()))
            .unwrap();
    }
    let us = start.elapsed().as_micros();
    s.check().unwrap();
    let after = merge_bounds(&s);
    assert_eq!(
        after.2 - before.2,
        if active_only { 0 } else { blocks as u64 }
    );
    let lower = after.0 - before.1;
    let upper = after.1 - before.0;
    let promoted = 3 * 4 * BLOCK_ROWS as u64 * blocks as u64;
    assert!(upper >= promoted);
    if active_only {
        assert_eq!((lower, upper), (promoted, promoted));
    }
    let digest = model::digest(&serde_json::to_vec(&s).unwrap());
    let counters = io.cache.metrics();
    println!(
        "{}",
        json!({
            "case":if active_only {"resumed"} else {"append"},
            "pair":pair,"blocks":blocks,"elapsed_us":us,
            "merged_min":lower,"merged_max":upper,
            "cache_hits":counters[0].1,"evicted":counters[2].1,
            "page_decodes":counters[4].1,"decoded_bytes":counters[5].1,
            "expanded_bytes":counters[6].1,"peak_cache_bytes":counters[7].1,
            "created":io.next-original.next,"retired":io.retired-original.retired,
            "manifest_digest":digest,
        })
    );
    digest
}

#[test]
#[ignore = "release-mode production-scale merge calibration"]
fn posting_foreground_merges() {
    let started = Instant::now();
    let (s, io) = merge_fixture();
    println!(
        "{}",
        json!({
            "case":"merge_setup","setup_ms":started.elapsed().as_millis(),
            "active_merges":3,"retained_pages":io.pages.len(),
            "retained_bytes":io.pages.values().map(Vec::len).sum::<usize>()
        })
    );
    for rows in [ROLE_ROWS, 70 * BLOCK_ROWS] {
        let mut oracle: [Option<String>; 2] = [None, None];
        for pair in 0..3 {
            for active in [pair % 2 == 0, pair % 2 != 0] {
                let digest = merge_trial(&s, &io, pair, rows, active);
                assert_eq!(
                    oracle[usize::from(active)].get_or_insert_with(|| digest.clone()),
                    &digest
                );
            }
        }
    }
}
