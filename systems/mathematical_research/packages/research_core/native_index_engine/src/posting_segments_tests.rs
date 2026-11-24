use super::*;
use std::collections::{BTreeMap, BTreeSet};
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
#[test]
fn partial_merges_history_order_and_physical_reclamation() {
    let mut s = Segments::new(15);
    let mut io = Mem::default();
    let mut history = BTreeMap::new();
    let mut snapshots = BTreeMap::new();
    let mut source = BTreeMap::new();
    let mut partial = false;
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
    for (cut, m) in [
        (31, BTreeMap::new()),
        (32, first),
        (33, second),
        (34, BTreeMap::new()),
    ] {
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
