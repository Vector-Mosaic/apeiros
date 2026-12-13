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
