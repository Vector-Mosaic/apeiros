//! Closed loaded-extension checks for complete-cut batching. Fixture counters
//! describe page work, not save timings, SQLite spill bounds or Store recovery.
use super::*;

type State = BTreeMap<(u64, Vec<u8>), Hash>;
type History = BTreeMap<(u64, Vec<u8>, Hash), Vec<(u64, u64)>>;

#[derive(Default)]
struct Counts {
    assertions: u64,
    changed: usize,
    reads: usize,
    new_body_reads: usize,
    writes: usize,
    max_reads: u64,
    max_writes: u64,
    scratch_peak: usize,
    metrics: BTreeMap<String, u64>,
}

fn reset_counts(io: &mut Memory) {
    io.loads = 0;
    io.writes = 0;
    io.temporal_reads.clear();
    io.temporal_writes.clear();
    io.metrics.clear();
    io.batch_peak_bytes = 0;
    io.batch_peak_rows = 0;
}

fn measure(io: &Memory, original: &BTreeSet<u64>, counts: &mut Counts) -> Result<()> {
    for (id, loads) in &io.temporal_reads {
        if *loads != 1 {
            return Err(fail(&format!(
                "batch guard temporal page {id} loaded {loads} times in one cut"
            )));
        }
        if original.contains(id) {
            counts.max_reads = counts.max_reads.max(*loads);
        } else {
            counts.new_body_reads += 1;
        }
    }
    for (id, writes) in &io.temporal_writes {
        if *writes != 1 {
            return Err(fail(&format!(
                "batch guard temporal page {id} written {writes} times in one cut"
            )));
        }
        counts.max_writes = counts.max_writes.max(*writes);
    }
    if !io.batch.is_empty() || io.batch_bytes != 0 {
        return Err(fail(
            "batch guard committed operation retained workspace rows",
        ));
    }
    let originals_loaded = io
        .temporal_reads
        .keys()
        .filter(|id| original.contains(*id))
        .count() as u64;
    if io
        .metrics
        .get("temporal_batch_unique_original_nodes")
        .copied()
        .unwrap_or(0)
        != originals_loaded
        || io
            .metrics
            .get("temporal_body_encodes")
            .copied()
            .unwrap_or(0)
            != io.temporal_writes.len() as u64
    {
        return Err(fail(
            "batch guard unique-load/final-encode counters differ from page IO",
        ));
    }
    counts.reads += io.temporal_reads.len();
    counts.writes += io.temporal_writes.len();
    counts.scratch_peak = counts.scratch_peak.max(io.batch_peak_bytes);
    for (name, value) in &io.metrics {
        *counts.metrics.entry(name.clone()).or_default() += value;
    }
    counts.assertions += 4;
    Ok(())
}

fn temporal_ids(io: &Memory) -> BTreeSet<u64> {
    io.pages
        .iter()
        .filter(|(_, raw)| raw.starts_with(MAGIC))
        .map(|(id, _)| *id)
        .collect()
}

fn rows(state: &State, term: u64) -> Vec<Row> {
    state
        .iter()
        .filter(|((t, _), _)| *t == term)
        .map(|((t, owner), value)| Row {
            term: *t,
            owner: owner.clone(),
            value: *value,
        })
        .collect()
}

fn record(history: &mut History, cut: u64, changes: &[Change]) -> Result<()> {
    for change in changes {
        if change.expected == change.new {
            continue;
        }
        if let Some(prior) = change.expected {
            let intervals = history
                .get_mut(&(change.term, change.owner.clone(), prior))
                .ok_or_else(|| fail("batch guard oracle predecessor absent"))?;
            let last = intervals
                .last_mut()
                .ok_or_else(|| fail("batch guard oracle interval absent"))?;
            if last.1 != INF || last.0 >= cut {
                return Err(fail("batch guard oracle predecessor is not open"));
            }
            last.1 = cut;
        }
        if let Some(value) = change.new {
            history
                .entry((change.term, change.owner.clone(), value))
                .or_default()
                .push((cut, INF));
        }
    }
    Ok(())
}

fn difference(before: &State, after: &State) -> Vec<Change> {
    let keys: BTreeSet<_> = before.keys().chain(after.keys()).cloned().collect();
    keys.into_iter()
        .filter_map(|(term, owner)| {
            let expected = before.get(&(term, owner.clone())).copied();
            let new = after.get(&(term, owner.clone())).copied();
            (expected != new).then_some(Change {
                term,
                owner,
                expected,
                new,
            })
        })
        .collect()
}

fn check_history(
    io: &mut Memory,
    tree: &Tree,
    wanted: &History,
    counts: &mut Counts,
) -> Result<()> {
    let mut actual = History::new();
    audit(io, tree, 100_000, |fragment| {
        actual
            .entry((fragment.term, fragment.owner, fragment.value))
            .or_default()
            .push((fragment.born, fragment.end));
        Ok(())
    })?;
    for intervals in actual.values_mut() {
        intervals.sort_unstable();
        let mut joined: Vec<(u64, u64)> = Vec::new();
        for &(born, end) in intervals.iter() {
            if let Some(previous) = joined.last_mut() {
                if previous.1 > born {
                    return Err(fail("batch guard exported overlapping membership history"));
                }
                if previous.1 == born {
                    previous.1 = end;
                    continue;
                }
            }
            joined.push((born, end));
        }
        *intervals = joined;
    }
    if &actual != wanted {
        return Err(fail(
            "batch guard complete physical intervals differ from source history",
        ));
    }
    counts.assertions += 1;
    Ok(())
}

fn check_cuts(
    io: &mut Memory,
    tree: &Tree,
    snapshots: &BTreeMap<u64, State>,
    counts: &mut Counts,
) -> Result<()> {
    for cut in 0..=tree.latest_cut {
        let wanted = snapshots
            .range(..=cut)
            .next_back()
            .ok_or_else(|| fail("batch guard missing genesis"))?
            .1;
        for term in 1..=5 {
            let expected = rows(wanted, term);
            if scan_at(io, tree, cut, term, None, 4096)?.0 != expected {
                return Err(fail(&format!(
                    "batch guard selected history differs at cut {cut}, term {term}"
                )));
            }
            let probes = [
                Vec::new(),
                b"owner-0000".to_vec(),
                b"owner-0257".to_vec(),
                b"owner-9999".to_vec(),
            ];
            for owner in &probes {
                let point = expected.iter().find(|row| &row.owner == owner).cloned();
                if get_at(io, tree, cut, term, owner)?.0 != point {
                    return Err(fail("batch guard selected point/absence mismatch"));
                }
                for strict in [false, true] {
                    let next = expected
                        .iter()
                        .find(|row| row.owner > *owner || (!strict && row.owner == *owner))
                        .cloned();
                    if seek_at(io, tree, cut, term, Some(owner), strict)?.0 != next {
                        return Err(fail(
                            "batch guard selected inclusive/exclusive range mismatch",
                        ));
                    }
                    counts.assertions += 1;
                }
                counts.assertions += 1;
            }
            counts.assertions += 1;
        }
    }
    Ok(())
}

fn reject(
    io: &Memory,
    tree: &Tree,
    cut: u64,
    changes: &[Change],
    counts: &mut Counts,
) -> Result<()> {
    // A failed core call belongs to the caller's aborted transaction. Each case
    // starts from the same committed fixture; this is not a disk rollback test.
    let mut transaction = io.clone();
    if apply(&mut transaction, tree, cut, changes).is_ok() {
        return Err(fail("batch guard accepted a rejected cut/preimage/order"));
    }
    counts.assertions += 1;
    Ok(())
}

fn stable_and_rejected(counts: &mut Counts) -> Result<()> {
    let genesis: Vec<_> = (0..4)
        .map(|i| Row {
            term: 1,
            owner: format!("stable-{i}").into_bytes(),
            value: [i; 32],
        })
        .collect();
    let mut io = Memory::default();
    let tree = create_with_genesis(
        &mut io,
        Config {
            leaf_q: 4,
            branch_q: 4,
        },
        &genesis,
    )?;
    let original = temporal_ids(&io);
    reset_counts(&mut io);
    let changed = Change {
        term: 1,
        owner: genesis[1].owner.clone(),
        expected: Some(genesis[1].value),
        new: Some([99; 32]),
    };
    let stable = apply(&mut io, &tree, 1, &[changed.clone()])?;
    measure(&io, &original, counts)?;
    if stable.current_root != tree.current_root
        || stable.roots_at_cut != tree.roots_at_cut
        || temporal_ids(&io) != original
        || io.temporal_writes.len() != 1
    {
        return Err(fail(
            "batch guard valid same-fence page lost stable identity",
        ));
    }
    counts.assertions += 1;
    let before = io.clone();
    reset_counts(&mut io);
    let absent = Change {
        term: 1,
        owner: b"stable-absent".to_vec(),
        expected: None,
        new: None,
    };
    let equal = Change {
        expected: changed.new,
        ..changed.clone()
    };
    let unchanged = apply(&mut io, &stable, 4, &[equal.clone(), absent.clone()])?;
    measure(&io, &original, counts)?;
    if unchanged.current_root != stable.current_root
        || unchanged.directory != stable.directory
        || unchanged.roots_at_cut != stable.roots_at_cut
        || io.pages != before.pages
        || io.next != before.next
        || !io.temporal_writes.is_empty()
    {
        return Err(fail(
            "batch guard authenticated equal/absence no-op rewrote pages",
        ));
    }
    counts.assertions += 1;
    reject(&io, &unchanged, 4, &[], counts)?;
    reject(&io, &unchanged, INF, &[], counts)?;
    reject(&io, &unchanged, 5, &[equal.clone(), equal.clone()], counts)?;
    reject(&io, &unchanged, 5, &[absent.clone(), equal.clone()], counts)?;
    reject(
        &io,
        &unchanged,
        5,
        &[Change {
            expected: Some([42; 32]),
            ..equal.clone()
        }],
        counts,
    )?;
    reject(
        &io,
        &unchanged,
        5,
        &[Change {
            expected: None,
            new: None,
            ..equal.clone()
        }],
        counts,
    )?;
    reject(
        &io,
        &unchanged,
        5,
        &[Change {
            expected: Some([42; 32]),
            new: Some([42; 32]),
            ..absent.clone()
        }],
        counts,
    )?;
    reject(
        &io,
        &unchanged,
        5,
        &[
            Change {
                term: 0,
                owner: b"valid-earlier-edit".to_vec(),
                expected: None,
                new: Some([9; 32]),
            },
            Change {
                expected: Some([42; 32]),
                ..absent.clone()
            },
        ],
        counts,
    )?;
    for missing in [false, true] {
        let mut damaged = io.clone();
        if missing {
            damaged.pages.remove(&unchanged.current_root);
        } else {
            damaged
                .pages
                .get_mut(&unchanged.current_root)
                .ok_or_else(|| fail("batch guard root missing"))?[0] ^= 1;
        }
        reject(&damaged, &unchanged, 5, &[equal.clone()], counts)?;
        reject(&damaged, &unchanged, 5, &[absent.clone()], counts)?;
    }
    // Authentication of a selected page includes its other canonical keys;
    // only checking the supplied key would miss corrupted neighbour custody.
    for missing in [false, true] {
        let mut damaged = io.clone();
        let digest = key_hash(&genesis[0].owner);
        if missing {
            damaged.keys.remove(&digest);
        } else {
            damaged
                .keys
                .get_mut(&digest)
                .ok_or_else(|| fail("batch guard owner missing"))?
                .push(0xff);
        }
        reject(&damaged, &unchanged, 5, &[equal.clone()], counts)?;
    }
    let mut malformed = io.clone();
    let mut bad_tree = unchanged.clone();
    let mut node = decode(
        bad_tree.current_root,
        &malformed.pages[&bad_tree.current_root],
        &bad_tree.config,
    )?;
    if let Body::Leaf(records) = &mut node.body {
        records[0].end = records[0].born;
    }
    let raw = encode(&node, &bad_tree.config)?;
    let mut directory = Directory::new(&mut malformed, bad_tree.directory.clone())?;
    pages::PageIo::put(&mut directory, node.id, raw)?;
    bad_tree.directory = directory.finish()?;
    reject(&malformed, &bad_tree, 5, &[absent], counts)?;
    Ok(())
}

fn long_owners(counts: &mut Counts) -> Result<usize> {
    let prefix = vec![b'p'; 32_760];
    let mut owners = vec![
        Vec::new(),
        vec![0],
        vec![0, 0xff],
        prefix.clone(),
        vec![0xff],
        vec![0xff; MAX_OWNER_BYTES],
    ];
    for i in 0..70u64 {
        let mut owner = prefix.clone();
        owner.extend_from_slice(&i.to_be_bytes());
        owners.push(owner);
    }
    owners.sort();
    let genesis: Vec<_> = owners
        .iter()
        .enumerate()
        .map(|(i, owner)| Row {
            term: 1,
            owner: owner.clone(),
            value: [i as u8; 32],
        })
        .collect();
    let mut io = Memory::default();
    let tree = create_with_genesis(
        &mut io,
        Config {
            leaf_q: 2,
            branch_q: 2,
        },
        &genesis,
    )?;
    let original = temporal_ids(&io);
    let changes: Vec<_> = genesis
        .iter()
        .enumerate()
        .map(|(i, row)| Change {
            term: row.term,
            owner: row.owner.clone(),
            expected: Some(row.value),
            new: (i % 3 == 0).then_some([199; 32]),
        })
        .collect();
    reset_counts(&mut io);
    let tree = apply(&mut io, &tree, 1, &changes)?;
    measure(&io, &original, counts)?;
    for cut in 0..=1 {
        let expected: Vec<_> = genesis
            .iter()
            .enumerate()
            .filter(|(i, _)| cut == 0 || i % 3 == 0)
            .map(|(_, row)| Row {
                value: if cut == 0 { row.value } else { [199; 32] },
                ..row.clone()
            })
            .collect();
        let mut got = Vec::new();
        loop {
            let after = got.last().map(|row: &Row| row.owner.as_slice());
            let page = scan_at(&mut io, &tree, cut, 1, after, 3)?.0;
            if page.is_empty() {
                break;
            }
            got.extend(page);
        }
        if got != expected {
            return Err(fail(
                "batch guard long/binary canonical ordering or continuation differs",
            ));
        }
        for row in &genesis {
            let expected_point = expected
                .iter()
                .find(|other| other.owner == row.owner)
                .cloned();
            if get_at(&mut io, &tree, cut, 1, &row.owner)?.0 != expected_point {
                return Err(fail("batch guard long/binary point differs"));
            }
            counts.assertions += 1;
        }
        counts.assertions += 1;
    }
    audit(&mut io, &tree, 100_000, |_| Ok(()))?;
    counts.assertions += 1;
    Ok(owners.iter().map(Vec::len).sum())
}

pub(super) fn run() -> Result<Value> {
    let genesis: Vec<_> = (0..2048u64)
        .map(|i| Row {
            term: 1 + i / 512,
            owner: format!("owner-{:04}", i % 512).into_bytes(),
            value: [1; 32],
        })
        .collect();
    let mut io = Memory::default();
    let mut tree = create_with_genesis(
        &mut io,
        Config {
            leaf_q: 2,
            branch_q: 2,
        },
        &genesis,
    )?;
    let height = decode(
        tree.current_root,
        &io.pages[&tree.current_root],
        &tree.config,
    )?
    .height;
    if height < 3 {
        return Err(fail("batch guard fixture does not cross parent levels"));
    }
    let mut state: State = genesis
        .iter()
        .map(|row| ((row.term, row.owner.clone()), row.value))
        .collect();
    let mut history: History = genesis
        .iter()
        .map(|row| ((row.term, row.owner.clone(), row.value), vec![(0, INF)]))
        .collect();
    let mut snapshots = BTreeMap::from([(0, state.clone())]);
    let mut counts = Counts::default();
    let held = scan_at(&mut io, &tree, 0, 2, None, 7)?.0;
    for cut in 1..=8 {
        let next: State = genesis
            .iter()
            .enumerate()
            .filter(|(i, _)| match cut {
                1 | 3 | 5 | 7 | 8 => true,
                2 => i % 197 == 0 || *i >= 1985,
                4 => false,
                6 => i % 512 == 257,
                _ => unreachable!(),
            })
            .map(|(_, row)| {
                (
                    (row.term, row.owner.clone()),
                    [if cut == 8 { 7 } else { cut as u8 + 1 }; 32],
                )
            })
            .collect();
        let mut changes = difference(&state, &next);
        if cut == 8 {
            // Authenticate the complete equal preimage, plus a missing term,
            // without promoting equality into a bypass of selected pages.
            changes = state
                .iter()
                .map(|((term, owner), value)| Change {
                    term: *term,
                    owner: owner.clone(),
                    expected: Some(*value),
                    new: Some(*value),
                })
                .collect();
            changes.push(Change {
                term: 5,
                owner: b"absent".to_vec(),
                expected: None,
                new: None,
            });
        }
        let old_pages = io.pages.clone();
        let original = temporal_ids(&io);
        reset_counts(&mut io);
        tree = apply(&mut io, &tree, cut, &changes)?;
        measure(&io, &original, &mut counts)?;
        if cut == 8 && (io.pages != old_pages || !io.temporal_writes.is_empty()) {
            return Err(fail("batch guard equal complete-cut rewrite"));
        }
        counts.changed += changes
            .iter()
            .filter(|change| change.expected != change.new)
            .count();
        record(&mut history, cut, &changes)?;
        if cut != 8 {
            state = next;
        }
        snapshots.insert(cut, state.clone());
        check_cuts(&mut io, &tree, &snapshots, &mut counts)?;
        check_history(&mut io, &tree, &history, &mut counts)?;
    }
    let original = temporal_ids(&io);
    let before = io.pages.clone();
    reset_counts(&mut io);
    tree = apply(&mut io, &tree, 11, &[])?;
    measure(&io, &original, &mut counts)?;
    if io.pages != before {
        return Err(fail("batch guard eventless horizon rewrote pages"));
    }
    check_cuts(&mut io, &tree, &snapshots, &mut counts)?;
    check_history(&mut io, &tree, &history, &mut counts)?;
    let mut continued = held;
    loop {
        let after = continued.last().map(|row| row.owner.as_slice());
        let page = scan_at(&mut io, &tree, 0, 2, after, 17)?.0;
        if page.is_empty() {
            break;
        }
        continued.extend(page);
    }
    if continued != rows(&snapshots[&0], 2) {
        return Err(fail(
            "batch guard held continuation changed after mass deletion/reinsertion",
        ));
    }
    counts.assertions += 1;
    stable_and_rejected(&mut counts)?;
    let owner_bytes = long_owners(&mut counts)?;
    if counts.reads >= counts.changed || counts.max_reads != 1 || counts.max_writes != 1 {
        return Err(fail(
            "batch guard physical work did not group changed memberships",
        ));
    }
    Ok(json!({
        "passed": true, "case": "temporal_batch_v1", "assertions": counts.assertions,
        "genesis_rows": genesis.len(), "initial_height": height, "final_cut": tree.latest_cut,
        "changed_memberships": counts.changed, "temporal_body_reads": counts.reads,
        "new_body_reads": counts.new_body_reads,
        "temporal_body_writes": counts.writes, "maximum_reads_per_original_body_per_cut": counts.max_reads,
        "maximum_writes_per_body_per_cut": counts.max_writes, "workspace_peak_fixture_bytes": counts.scratch_peak,
        "long_owner_custody_bytes": owner_bytes, "counters": counts.metrics,
        "complete_interval_history": true, "same_fence_identity": true, "cross_parent_mass_deletion": true,
        "includes_store_integration": false, "includes_disk_recovery": false, "performance_claim": false
    }))
}
