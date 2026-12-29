use super::*;
use std::collections::{BTreeMap, BTreeSet};
#[path = "posting_segments_scale.rs"]
mod scale;
#[path = "posting_segments_hint_tests.rs"]
mod hints;

#[derive(Default)]
struct Mem {
    pages: BTreeMap<u64, Vec<u8>>,
    next: u64,
    retired: u64,
    cache: pages::WriteCache,
}
impl Mem {
    fn snapshot(&self) -> Self {
        Self {
            pages: self.pages.clone(),
            next: self.next,
            retired: self.retired,
            cache: Default::default(),
        }
    }
}
impl PageIo for Mem {
    fn get(&mut self, id: u64) -> Result<Vec<u8>> {
        self.pages
            .get(&id)
            .cloned()
            .ok_or_else(|| error("missing fixture page"))
    }
    fn allocate(&mut self) -> Result<u64> {
        self.next += 1;
        Ok(self.next)
    }
    fn put(&mut self, id: u64, raw: Vec<u8>) -> Result<()> {
        assert!(self.pages.insert(id, raw).is_none());
        self.cache.invalidate(id);
        Ok(())
    }
    fn retire(&mut self, id: u64) -> Result<()> {
        self.pages
            .remove(&id)
            .ok_or_else(|| error("double retirement"))?;
        self.cache.invalidate(id);
        self.retired += 1;
        Ok(())
    }
    fn page_format(&self) -> pages::PageFormat {
        pages::PageFormat::CompactV3
    }
    fn write_cache(&mut self) -> Option<&mut pages::WriteCache> {
        Some(&mut self.cache)
    }
}
fn coverage(s: &Segments, io: &mut Mem) {
    let mut reachable = BTreeSet::new();
    for root in s.audit_roots().unwrap() {
        pages::audit(
            io,
            Some(root),
            &mut reachable,
            1_000_000,
            &mut |_, _| Ok(()),
        )
        .unwrap();
    }
    assert_eq!(
        reachable,
        io.pages.keys().copied().collect(),
        "retired/reachable pages differ"
    );
}
fn apply(s: &mut Segments, io: &mut Mem, cut: u64, values: Vec<Posting>) {
    let mut it = values.into_iter();
    s.apply_sorted(io, cut, |_, _| Ok(it.next())).unwrap();
}
fn ordered_base<'a>(
    base: &'a BTreeMap<Vec<u8>, Vec<u8>>,
) -> impl FnMut(&mut Mem, Option<&[u8]>, bool, bool) -> Result<Option<Entry>> + 'a {
    move |_, k, rev, strict| {
        let eligible = |row: &&Vec<u8>| {
            k.is_none_or(|key| {
                if rev {
                    row.as_slice() < key || (!strict && row.as_slice() == key)
                } else {
                    row.as_slice() > key || (!strict && row.as_slice() == key)
                }
            })
        };
        let b = if rev {
            base.keys().rev().find(eligible)
        } else {
            base.keys().find(eligible)
        };
        Ok(b.map(|key| (key.clone(), base[key].clone())))
    }
}
fn key(n: usize) -> Vec<u8> {
    let mut k = b"common-key-".to_vec();
    k.extend((n as u64).to_be_bytes());
    k
}
fn assert_batch_matches(s: &Segments, io: &mut Mem, keys: &[Vec<u8>], cut: u64) {
    let probes = keys.iter().map(Vec::as_slice).collect::<Vec<_>>();
    let mut expected = probes
        .iter()
        .map(|k| (*k, s.selection(io, k, cut).unwrap()))
        .collect::<Vec<_>>()
        .into_iter();
    io.cache.clear();
    s.selections(io, &probes, cut, |k, selected| {
        assert_eq!(Some((k, selected)), expected.next(), "cut {cut}");
        Ok(())
    })
    .unwrap();
    assert_eq!(expected.next(), None);
}
#[test]
fn streamed_merge_matches_scalar_bytes_retirements_and_cold_frontiers() {
    for mixed_width in [false, true] {
        let mut seed = Mem::default();
        let mut prepare = |cut: u64, size: u32| {
            let mut run = Run::default();
            // Split across uneven floors, leaves, roots and repeated keys.
            for start in (0..size).step_by(73) {
                let rows = (start..(start + 73).min(size))
                    .map(|i| {
                        let mut key = (i / 3).to_be_bytes().to_vec();
                        if mixed_width && cut == 5 && (i / 3) % 127 == 0 {
                            key.resize(pages::MAX_KEY_BYTES, 0);
                        }
                        Row {
                            point: Point { key, cut: cut + u64::from(i % 3) * 2 },
                            value: match i % 4 {
                                0 => None,
                                1 => Some(Vec::new()),
                                _ => Some(vec![i as u8; 37]),
                            },
                        }
                    })
                    .collect();
                run.append(&mut seed, rows).unwrap();
            }
            run
        };
        let mut model = Merge {
            left: prepare(5, 1901),
            right: prepare(6, 3799),
            output: Run::default(),
        };
        assert_eq!(model.left.wide.end != 0, mixed_width);
        let mut candidate = model.clone();
        let (mut scalar, mut streamed) = (seed.snapshot(), seed.snapshot());
        let mut steps = 0;
        loop {
            let finished = model.step_scalar(&mut scalar).unwrap();
            assert_eq!(candidate.step(&mut streamed).unwrap(), finished);
            assert_eq!(streamed.next, scalar.next);
            assert_eq!(streamed.retired, scalar.retired);
            assert_eq!(streamed.pages, scalar.pages);
            let state = serde_json::to_vec(&candidate).unwrap();
            assert_eq!(state, serde_json::to_vec(&model).unwrap());
            steps += 1;
            if finished {
                break;
            }
            candidate = serde_json::from_slice(&state).unwrap();
            streamed.cache.clear();
            scalar.cache.clear();
        }
        assert!(steps >= 6);
        if !mixed_width {
            assert!(streamed.cache.metrics()[0].1 < scalar.cache.metrics()[0].1);
        }
    }
}

#[test]
fn streamed_merge_rejects_duplicate_cuts_and_authenticates_the_next_leaf() {
    let mut io = Mem::default();
    let mut left = Run::default();
    for i in 0..2_u32 {
        let rows = (0..512)
            .map(|j| Row {
                point: Point { key: (512 * i + j).to_be_bytes().to_vec(), cut: 3 },
                value: None,
            })
            .collect();
        left.append(&mut io, rows).unwrap();
    }
    let mut duplicate = Merge {
        left: left.clone(), right: left.clone(), output: Run::default(),
    };
    assert!(duplicate.step(&mut io).unwrap_err().contains("duplicate posting cut"));
    let root = &left.normal.roots[0];
    let AuditProbe::Branch { children, .. } = pages::audit_probe(&mut io, root).unwrap() else {
        panic!("fixture must cross sibling leaves")
    };
    *io.pages.get_mut(&children[1].id).unwrap().last_mut().unwrap() ^= 1;
    io.cache.clear();
    let mut damaged = Merge { left, right: Run::default(), output: Run::default() };
    let prior = serde_json::to_vec(&damaged).unwrap();
    let mut oracle = damaged.clone();
    let expected = oracle.step_scalar(&mut io.snapshot()).unwrap_err();
    assert_eq!(damaged.step(&mut io).unwrap_err(), expected);
    assert_eq!(serde_json::to_vec(&damaged).unwrap(), prior);
    assert_eq!(io.retired, 0);
}

// The fast step must publish exactly the scalar pages and perform the same
// writes and retirements in order. Keep tracing out of timed Mem fixtures.
struct Traced(Mem, Vec<(bool, u64)>);
impl PageIo for Traced {
    fn get(&mut self, id: u64) -> Result<Vec<u8>> { self.0.get(id) }
    fn allocate(&mut self) -> Result<u64> { self.0.allocate() }
    fn put(&mut self, id: u64, raw: Vec<u8>) -> Result<()> {
        self.1.push((true, id));
        self.0.put(id, raw)
    }
    fn retire(&mut self, id: u64) -> Result<()> {
        self.1.push((false, id));
        self.0.retire(id)
    }
    fn page_format(&self) -> pages::PageFormat { self.0.page_format() }
    fn write_cache(&mut self) -> Option<&mut pages::WriteCache> { self.0.write_cache() }
}

fn compare_normal_step(seed: &Mem, mut fast: Merge) -> (Merge, Result<bool>) {
    let mut oracle = fast.clone();
    let mut control = Traced(seed.snapshot(), Vec::new());
    let mut trial = Traced(seed.snapshot(), Vec::new());
    let expected = oracle.step_scalar(&mut control);
    let result = fast.step(&mut trial);
    assert_eq!(result, expected);
    assert_eq!(trial.1, control.1);
    assert_eq!(trial.0.next, control.0.next);
    assert!(trial.0.pages == control.0.pages);
    assert_eq!(serde_json::to_vec(&fast).unwrap(), serde_json::to_vec(&oracle).unwrap());
    (fast, result)
}

#[test]
fn normal_merge_preserves_binary_order_and_exact_stamp_suffixes() {
    let mut keys = BTreeSet::new();
    for len in [0, 1, 2, 30, 31, 32, 33, 34, 63, 64, 65] {
        for fill in [0, 1, 255] {
            let plain = vec![fill; len];
            keys.insert(plain.clone());
            for prefix in [&[0, 255][..], &[255, 0], &[0, 0], &[255, 255]] {
                keys.insert([prefix, plain.as_slice()].concat());
            }
        }
    }
    let mut seed = Mem::default();
    let mut left = Run::default();
    let mut right = Run::default();
    for (run, cut) in [(&mut left, 255), (&mut right, 256)] {
        let rows = keys.iter().enumerate().map(|(i, key)| Row {
            point: Point { key: key.clone(), cut },
            value: match i % 3 {
                0 => None,
                1 => Some(Vec::new()),
                _ => Some(vec![0, 255, 0]),
            },
        }).collect();
        run.append(&mut seed, rows).unwrap();
    }
    let mut inputs = Merge { left, right, output: Run::default() };
    assert!(compare_normal_step(&seed, inputs.clone()).1.unwrap());
    // The first key fills all outstanding bits. All later keys must still
    // have validated coordinates, values, cut bounds and physical output.
    inputs.output = Run::fresh(true);
    inputs.output.filter.fill(255);
    let bit = stamp(&[])[0];
    inputs.output.filter[bit / 8] &= !(1 << (bit % 8));
    let (done, result) = compare_normal_step(&seed, inputs);
    assert!(result.unwrap());
    assert!(done.output.filter.iter().all(|&b| b == 255));
    let bits = done.output.hint.as_ref().unwrap();
    assert!(keys.iter().all(|k| bits.possible(full_stamp(k))));
}

#[test]
fn normal_merge_charges_logical_bytes_at_the_step_limit() {
    for short in [0, 1] {
        // Five normal values weigh exactly the limit, or one byte less.
        // Counting escapes or value tags instead changes the next frontier.
        let mut seed = Mem::default();
        let mut left = Run::default();
        let payload = 4 * MAX_ENTRY_WEIGHT - short - 5 * (64 + 65);
        let mut rows = Vec::new();
        for i in 0..7 {
            let mut key = vec![0; 64];
            key.push(i as u8);
            let size = if i < 5 { payload / 5 + usize::from(i < payload % 5) } else { 1 };
            rows.push(Row {
                point: Point { key, cut: 1 },
                value: Some(vec![i as u8; size]),
            });
        }
        left.append(&mut seed, rows).unwrap();
        assert_eq!(left.wide.end, 0);
        let merge = Merge { left, right: Run::default(), output: Run::default() };
        let (next, done) = compare_normal_step(&seed, merge);
        assert!(!done.unwrap());
        let emitted = next.output.normal.roots.iter().map(|r| r.count).sum::<u64>();
        assert_eq!(emitted, 5 + short as u64);
    }
}

#[test]
fn normal_merge_checks_malformed_lookahead_before_any_mutation() {
    // The malformed coordinate or value has a valid physical page digest.
    // It is the first row beyond this step's row budget on either input.
    let mut seed = Mem::default();
    let mut common = Run::default();
    let rows = (0..4 * BLOCK_ROWS).map(|i| Row {
        point: Point { key: key(i), cut: 5 },
        value: Some(vec![1]),
    }).collect();
    common.append(&mut seed, rows).unwrap();
    let mut bad_escape = vec![255, 0, 1, 0, 0];
    bad_escape.extend(5_u64.to_be_bytes());
    let mut trailing_zero = vec![255, 0, 0, 0];
    trailing_zero.extend(5_u64.to_be_bytes());
    for (raw, value) in [
        (bad_escape, vec![0]),
        (trailing_zero, vec![0]),
        (vec![255], vec![0]),
        (coordinate(&[255], 5).unwrap(), vec![0, 1]),
        (coordinate(&[255], 5).unwrap(), vec![]),
    ] {
        let mut io = seed.snapshot();
        let mut run = common.clone();
        run.normal.add(&mut io, vec![(raw, value)]).unwrap();
        let mut inputs = Merge { left: run, right: Run::default(), output: Run::default() };
        for _ in 0..2 {
            let prior = serde_json::to_vec(&inputs).unwrap();
            let (actual, result) = compare_normal_step(&io, inputs.clone());
            assert!(result.is_err());
            assert_eq!(serde_json::to_vec(&actual).unwrap(), prior);
            std::mem::swap(&mut inputs.left, &mut inputs.right);
        }
    }
}

#[test]
fn partial_merges_history_order_and_physical_reclamation() {
    let mut s = Segments::new(15);
    let mut io = Mem::default();
    let mut history = BTreeMap::new();
    let mut snapshots = BTreeMap::new();
    let mut source = BTreeMap::new();
    let mut partial = false;
    let probes = (0..1100).map(key).collect::<Vec<_>>();
    for cut in 16..46 {
        let entries = (0..200)
            .map(|j| {
                let i = (j * 47 + cut as usize * 3) % 1087;
                (
                    key(i),
                    if (cut + i as u64) % 7 == 0 {
                        None
                    } else {
                        Some(vec![(cut % 255) as u8, (i % 255) as u8])
                    },
                )
            })
            .collect::<BTreeMap<_, _>>();
        for (k, v) in &entries {
            history.insert((k.clone(), cut), v.clone());
            if let Some(v) = v {
                source.insert(k.clone(), v.clone());
            } else {
                source.remove(k);
            }
        }
        apply(&mut s, &mut io, cut, entries.into_iter().collect());
        partial |= s.levels.iter().any(|l| l.merging.is_some());
        s.check().unwrap();
        coverage(&s, &mut io);
        snapshots.insert(cut, source.clone());
        let raw = serde_json::to_vec(&s).unwrap();
        s = serde_json::from_slice(&raw).unwrap();
        io.cache.clear();
        if s.visible().any(|r| r.normal.after.is_some()) {
            assert_batch_matches(&s, &mut io, &probes, cut);
        }
    }
    assert!(partial && io.retired > 0);
    assert_eq!(s.audit_role(&mut io).unwrap(), history.len() as u64);
    let mut cursor = None;
    let mut seen = Vec::new();
    loop {
        let p = s
            .history_page(
                &mut io,
                cursor
                    .as_ref()
                    .map(|(k, c): &(Vec<u8>, u64)| (k.as_slice(), *c)),
                cursor.is_some(),
                73,
                32 * 1024,
            )
            .unwrap();
        if p.is_empty() {
            break;
        }
        let last = p.last().unwrap();
        cursor = Some((last.0.clone(), last.1));
        seen.extend(p);
    }
    assert_eq!(
        seen,
        history
            .into_iter()
            .map(|((k, c), v)| (k, c, v))
            .collect::<Vec<_>>()
    );
    for (&cut, truth) in snapshots.iter().step_by(4) {
        assert_batch_matches(&s, &mut io, &probes, cut);
        for i in (0..1087).step_by(19) {
            let k = key(i);
            assert_eq!(
                s.selection(&mut io, &k, cut).unwrap().flatten(),
                truth.get(&k).cloned()
            );
            for reverse in [false, true] {
                for strict in [false, true] {
                    let selected = s
                        .merged_seek(&mut io, Some(&k), reverse, strict, cut, |_, _, _, _| {
                            Ok(None)
                        })
                        .unwrap();
                    assert_eq!(
                        selected,
                        ordered_base(truth)(&mut io, Some(&k), reverse, strict).unwrap()
                    );
                }
            }
        }
    }
}
#[test]
fn wide_key_prefixes_full_values_binary_order_and_base_tombstones() {
    let mut s = Segments::new(31);
    let mut io = Mem::default();
    let mut base = BTreeMap::new();
    base.insert(b"base".to_vec(), b"old".to_vec());
    base.insert(b"keep".to_vec(), Vec::new());
    let mut long = vec![0; MAX_LOGICAL_KEY];
    let mut near = long.clone();
    near[MAX_LOGICAL_KEY - 1] = 1;
    let max = vec![7; pages::MAX_VALUE_BYTES];
    let mut first = BTreeMap::new();
    first.insert(Vec::new(), Some(Vec::new()));
    first.insert(long.clone(), Some(max.clone()));
    first.insert(near.clone(), None);
    first.insert(vec![0; pages::MAX_KEY_BYTES / 2 - 5], Some(vec![0]));
    first.insert(vec![0; pages::MAX_KEY_BYTES / 2 - 4], Some(vec![1]));
    first.insert(b"base".to_vec(), None);
    first.insert(b"inline-then-wide".to_vec(), Some(vec![9]));
    apply(&mut s, &mut io, 32, first.clone().into_iter().collect());
    coverage(&s, &mut io);
    let mut second = BTreeMap::new();
    second.insert(b"inline-then-wide".to_vec(), Some(max.clone()));
    second.insert(long.clone(), None);
    second.insert(near.clone(), Some(Vec::new()));
    apply(&mut s, &mut io, 33, second.clone().into_iter().collect());
    coverage(&s, &mut io);
    apply(&mut s, &mut io, 34, vec![]);
    assert_eq!(
        s.audit_role(&mut io).unwrap() as usize,
        first.len() + second.len()
    );
    let mut truth = base.clone();
    let probes = first.keys().cloned().collect::<Vec<_>>();
    for (cut, m) in [
        (31, BTreeMap::new()),
        (32, first),
        (33, second),
        (34, BTreeMap::new()),
    ] {
        assert_batch_matches(&s, &mut io, &probes, cut);
        for (k, v) in m {
            if let Some(v) = v {
                truth.insert(k, v);
            } else {
                truth.remove(&k);
            }
        }
        for rev in [false, true] {
            let mut cursor = None;
            let mut got = BTreeMap::new();
            while let Some((k, v)) = s
                .merged_seek(
                    &mut io,
                    cursor.as_deref(),
                    rev,
                    cursor.is_some(),
                    cut,
                    ordered_base(&base),
                )
                .unwrap()
            {
                assert!(got.insert(k.clone(), v).is_none());
                cursor = Some(k);
            }
            assert_eq!(got, truth);
        }
    }
    assert_eq!(s.selection(&mut io, &long, 32).unwrap(), Some(Some(max)));
    long[0] = 9;
    assert_eq!(s.selection(&mut io, &long, 33).unwrap(), None);
}
#[test]
fn original_view_survives_failed_outer_stage_and_corruption_fails() {
    let mut io = Mem::default();
    let mut state = Segments::new(51);
    apply(
        &mut state,
        &mut io,
        52,
        (0..600).map(|i| (key(i), Some(vec![i as u8]))).collect(),
    );
    let initial = serde_json::to_vec(&state).unwrap();
    let mut staged = io.snapshot();
    let mut next = state.clone();
    let mut n = 0;
    let result = next.apply_sorted(&mut staged, 53, |io, segments| {
        if n == 500 {
            return Err(error("injected after change block"));
        }
        let k = key(n);
        assert_eq!(segments.selection(io, &k, 52)?, Some(Some(vec![n as u8])));
        n += 1;
        Ok(Some((k, Some(vec![0]))))
    });
    assert!(result.unwrap_err().contains("injected"));
    assert_ne!(staged.pages, io.pages);
    assert_eq!(serde_json::to_vec(&state).unwrap(), initial);
    coverage(&state, &mut io);
    assert!(state.apply_sorted(&mut io, 52, |_, _| Ok(None)).is_err());
    let r = state.audit_roots().unwrap()[0].clone();
    *io.pages.get_mut(&r.id).unwrap().last_mut().unwrap() ^= 1;
    io.cache.clear();
    assert!(state.audit_role(&mut io).is_err());
}

#[test]
fn batched_queries_reuse_a_filtered_suffix_without_changing_scope() {
    let mut s = Segments::new(0);
    let mut io = Mem::default();
    let k = |n: u8| {
        let mut k = vec![n];
        k.extend_from_slice(b"this suffix exceeds thirty two bytes and is identical");
        k
    };
    apply(&mut s, &mut io, 1, vec![(k(1), Some(vec![])), (k(3), None)]);
    let keys = (0..5).map(k).collect::<Vec<_>>();
    let refs = keys.iter().map(Vec::as_slice).collect::<Vec<_>>();
    let mut got = Vec::new();
    s.selections(&mut io, &refs, 1, |_, v| {
        got.push(v);
        Ok(())
    })
    .unwrap();
    assert_eq!(got, vec![None, Some(Some(vec![])), None, Some(None), None]);
    let mut called = false;
    assert!(
        s.selections(&mut io, &[refs[3], refs[1]], 1, |_, _| {
            called = true;
            Ok(())
        })
        .is_err()
    );
    assert!(!called);
}

#[test]
fn exact_windows_across_roots_leaves_cut_floors_and_binary_prefixes() {
    let mut io = Mem::default();
    let mut run = Run::default();
    // One key spans several leaves and roots. Its consumed frontier lies
    // inside the first leaf. A neighboring prefix must never supply a hit.
    for start in (21..86).step_by(5) {
        let rows = (start..start + 5)
            .map(|cut| Row {
                point: Point { key: vec![0], cut },
                value: match cut % 4 {
                    0 => None,
                    1 => Some(vec![]),
                    2 => Some(vec![cut as u8; 33]),
                    _ => Some(vec![cut as u8; 32]),
                },
            })
            .collect();
        run.append(&mut io, rows).unwrap();
    }
    run.discard(
        &mut io,
        &Point {
            key: vec![0],
            cut: 23,
        },
    )
    .unwrap();
    assert!(run.normal.after.is_some() && run.normal.roots.len() > 1);
    let mut s = Segments::new(20);
    s.latest_cut = 85;
    s.levels.push(Level {
        ready: vec![run],
        merging: None,
    });
    let keys = vec![
        vec![],
        vec![0],
        vec![0, 0],
        vec![0, 1],
        vec![0, 255],
        vec![1],
        vec![255],
    ];
    // A second ready run gives each adjacent key a real selected value.
    let mut neighbors = Run::default();
    neighbors
        .append(
            &mut io,
            keys.iter()
                .enumerate()
                .filter(|(i, _)| *i != 1)
                .map(|(i, key)| Row {
                    point: Point {
                        key: key.clone(),
                        cut: 24,
                    },
                    value: Some(vec![i as u8]),
                })
                .collect(),
        )
        .unwrap();
    s.levels[0].ready.push(neighbors);
    s.check().unwrap();
    coverage(&s, &mut io);
    for cut in 20..=85 {
        assert_batch_matches(&s, &mut io, &keys, cut);
    }
    let mut oversized = keys;
    oversized.push(vec![255; MAX_LOGICAL_KEY]);
    assert_batch_matches(&s, &mut io, &oversized, 85);
}

#[test]
fn exact_windows_reject_invalid_probes_damaged_hits_and_duplicate_cuts() {
    let mut io = Mem::default();
    let mut s = Segments::new(1);
    apply(&mut s, &mut io, 2, vec![(b"x".to_vec(), None)]);
    let probes: &[&[u8]] = &[b"w", b"x", b"y"];
    for (bad, cut) in [(probes, 0), (probes, 3), (&[b"x".as_slice(), b"x"][..], 2)] {
        assert!(s.selections(&mut io, bad, cut, |_, _| panic!()).is_err());
    }
    let oversized = vec![0; MAX_LOGICAL_KEY + 1];
    assert!(
        s.selections(&mut io, &[b"w", &oversized], 2, |_, _| panic!())
            .is_err()
    );
    let mut called = 0;
    let stop = s.selections(&mut io, probes, 2, |_, _| {
        called += 1;
        Err(error("intentional delivery failure"))
    });
    assert_eq!(called, 1);
    assert_eq!(stop.unwrap_err(), error("intentional delivery failure"));

    let reject = |s: &Segments, io: &mut Mem| {
        let scalar = s.selection(io, b"x", 2).unwrap_err();
        io.cache.clear();
        let batched = s.selections(io, probes, 2, |_, _| Ok(())).unwrap_err();
        assert_eq!(batched, scalar);
    };
    let run = s.levels[0].ready[0].clone();
    s.levels[0].ready.push(run.clone());
    reject(&s, &mut io);
    s.levels[0].ready.pop();
    let root = &run.normal.roots[0];
    *io.pages.get_mut(&root.id).unwrap().last_mut().unwrap() ^= 1;
    io.cache.clear();
    reject(&s, &mut io);
    // Page hashes are valid while the selected coordinate or value is not.
    let coord = coordinate(b"x", 2).unwrap();
    for row in [
        (coord[..coord.len() - 1].to_vec(), vec![0]),
        (coord, vec![0, 1]),
    ] {
        s.levels[0].ready[0].normal.roots[0] = pages::bulk_leaf(&mut io, vec![row]).unwrap();
        reject(&s, &mut io);
    }
}

#[test]
fn gap_proofs_use_authenticated_fences_and_fail_on_selected_damage() {
    let mut io = Mem::default();
    let mut run = Run::default();
    let key = |n| {
        let mut raw = vec![n];
        raw.extend([b'z'; 32]); // every query passes the same run filter
        raw
    };
    let rows = |a, b| {
        [a, b]
            .into_iter()
            .map(|n| Row {
                point: Point {
                    key: key(n),
                    cut: 2,
                },
                value: None,
            })
            .collect()
    };
    run.append(&mut io, rows(1, 3)).unwrap();
    let left = run.normal.roots[0].id;
    run.append(&mut io, rows(9, 11)).unwrap();
    let parent = run.normal.roots[0].id;
    let mut s = Segments::new(1);
    s.latest_cut = 2;
    s.levels.push(Level {
        ready: vec![run],
        merging: None,
    });
    s.check().unwrap();
    let absent = |io: &mut Mem, n| {
        let mut count = 0;
        s.selections(io, &[&key(n), &key(5)], 2, |_, result| {
            assert_eq!(result, None);
            count += 1;
            Ok(())
        })?;
        assert_eq!(count, 2);
        Ok::<_, String>(())
    };
    let removed = io.pages.remove(&left).unwrap();
    io.cache.clear();
    // The scalar predecessor touches the damaged sibling. The authenticated
    // branch proves the gap (3, 9) without consuming that sibling's body.
    assert!(s.selection(&mut io, &key(4), 2).is_err());
    absent(&mut io, 4).unwrap();
    assert!(absent(&mut io, 2).is_err()); // within [1, 3], body required
    assert!(s.audit_role(&mut io).is_err());
    io.pages.insert(left, removed);
    io.cache.clear();
    absent(&mut io, 2).unwrap();
    *io.pages.get_mut(&parent).unwrap().last_mut().unwrap() ^= 1;
    io.cache.clear();
    assert!(absent(&mut io, 4).is_err());
}

#[test]
fn physical_graph_emits_each_live_mutation_once_across_columns_and_consumed_prefixes() {
    let mut io = Mem::default();
    let mut state = Segments::new(300);
    let mut oracle = BTreeMap::new();
    let mut held_prefix = false;
    let mut checked_bad_join = false;
    for cut in 301u64..=328 {
        let mut input = BTreeMap::new();
        for i in 0..209 {
            let k = key((i * 43 + cut as usize * 17) % 1021);
            let v = if i % 8 == 0 {
                None
            } else {
                Some(vec![cut as u8, i as u8])
            };
            input.insert(k, v);
        }
        let mut wide = vec![b'w'; pages::MAX_KEY_BYTES + 5];
        wide.extend((cut % 3).to_be_bytes());
        input.insert(
            wide,
            if cut % 3 == 0 {
                None
            } else {
                Some(vec![cut as u8])
            },
        );
        for (k, v) in &input {
            oracle.insert((k.clone(), cut), v.clone());
        }
        apply(&mut state, &mut io, cut, input.into_iter().collect());
        let listed = state.physical_roots().unwrap();
        if !listed.iter().any(|r| r.after.is_some()) && cut < 328 {
            continue;
        }
        let roots = state.audit_roots().unwrap();
        assert_eq!(roots.len(), listed.len());
        let mut seen = BTreeMap::new();
        let mut auxiliary = 0;
        let mut skipped = 0;
        for (index, root) in listed.iter().enumerate() {
            assert_eq!(roots[index], root.root);
            let mut rows = Vec::new();
            pages::visit_after(&mut io, Some(root.root), None, &mut |k, v| {
                rows.push((k.to_vec(), v.to_vec()));
                Ok(true)
            })
            .unwrap();
            for (k, v) in rows {
                let found = state.graph_member(&mut io, index, &k, &v).unwrap();
                if root.after.is_some_and(|a| k.as_slice() <= a) {
                    assert!(found.is_none());
                    skipped += 1;
                    continue;
                }
                if root.column == PhysicalColumn::WideValues {
                    assert!(found.is_none());
                    auxiliary += 1;
                    continue;
                }
                let (logical, time, value) = found.unwrap();
                assert!(seen.insert((logical, time), value).is_none());
                if !checked_bad_join && root.column == PhysicalColumn::WideCoordinates && v[8] == 1
                {
                    let mut wrong = v;
                    wrong[8] = 0;
                    assert!(
                        state
                            .graph_member(&mut io, index, &k, &wrong)
                            .unwrap_err()
                            .contains("disagrees with value")
                    );
                    checked_bad_join = true;
                }
            }
        }
        assert!(auxiliary > 0);
        assert_eq!(seen, oracle);
        if skipped > 0 {
            held_prefix = true;
            break;
        }
    }
    assert!(held_prefix && checked_bad_join);
    assert!(state.graph_member(&mut io, usize::MAX, b"x", b"y").is_err());
}
