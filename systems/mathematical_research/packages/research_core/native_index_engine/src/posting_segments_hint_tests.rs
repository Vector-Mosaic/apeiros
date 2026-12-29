use super::*;
use std::sync::atomic::{AtomicU64, Ordering};

fn fixture() -> Vec<AtomicU64> {
    // Separate scratch per test. No process-wide acceleration for other tests.
    (0..65536).map(|_| AtomicU64::new(0)).collect()
}

fn probe(s: &Segments, io: &mut Mem, keys: &[Vec<u8>], cut: u64) -> ProbeWork {
    let refs: Vec<_> = keys.iter().map(Vec::as_slice).collect();
    let expected: Vec<_> = keys
        .iter()
        .map(|k| s.selection(io, k, cut).unwrap())
        .collect();
    let mut observed = Vec::new();
    let mut work = ProbeWork::default();
    s.selections_with_gaps(
        io,
        &refs,
        cut,
        &mut work,
        false,
        |_, _, _, _| pages::WindowGap::None,
        |_, value| {
            observed.push(value);
            Ok(())
        },
    )
    .unwrap();
    assert_eq!(observed, expected);
    work
}

#[test]
fn new_run_summaries_survive_merges_without_changing_history_or_pages() {
    let bank = fixture();
    let mut warm = Segments::new(0);
    let mut cold = warm.clone();
    let mut io = Mem::default();
    let mut control = Mem::default();
    let keys: Vec<_> = (0..1200)
        .map(|i| {
            let mut k = vec![0xff, 0, 0, 0xff, b'a'];
            k.extend(key(i));
            k
        })
        .collect();
    let mut negatives = 0;
    let mut partial = false;
    for cut in 1..=19 {
        let delta: Vec<_> = keys
            .iter()
            .enumerate()
            .filter(|(i, _)| i % 3 == (cut % 3) as usize)
            .map(|(i, k)| {
                (
                    k.clone(),
                    ((cut + i as u64) % 5 != 0).then(|| cut.to_be_bytes().to_vec()),
                )
            })
            .collect();
        let restored = warm.load_hints(&bank, "current");
        assert_eq!(restored as usize, warm.visible().count());
        apply(&mut warm, &mut io, cut, delta.clone());
        apply(&mut cold, &mut control, cut, delta);
        partial |= warm.visible().any(|r| r.normal.after.is_some());
        let bytes = serde_json::to_vec(&cold).unwrap();
        assert_eq!(serde_json::to_vec(&warm).unwrap(), bytes);
        assert!(io.pages == control.pages);
        assert_eq!((io.retired, io.next), (control.retired, control.next));
        let query: Vec<_> = keys
            .iter()
            .step_by(11)
            .cloned()
            .chain((2000..2137).map(key))
            .collect::<BTreeSet<_>>()
            .into_iter()
            .collect();
        negatives += probe(&warm, &mut io, &query, cut).hint_rejections;
        if cut > 1 {
            probe(&warm, &mut io, &query, cut - 1);
        }
        warm.finish_hints(&bank, "current", true);
        assert!(warm.visible().all(|r| r.hint.is_none()));
        warm = serde_json::from_slice(&bytes).unwrap();
    }
    assert!(partial && negatives > 0);
    coverage(&warm, &mut io);
}

#[test]
fn torn_evicted_and_uncommitted_slots_never_suppress_a_probe() {
    let bank = fixture();
    let mut io = Mem::default();
    let mut source = Segments::new(40);
    assert_eq!(source.load_hints(&bank, "events"), 0);
    apply(
        &mut source,
        &mut io,
        41,
        vec![(key(1), Some(vec![7])), (key(3), None)],
    );
    source.finish_hints(&bank, "events", true);
    let keys = vec![key(1), key(2), key(3)];
    let mut test = source.clone();
    assert_eq!(test.load_hints(&bank, "current"), 0);
    test.base_cut -= 1;
    assert_eq!(test.load_hints(&bank, "events"), 0);
    let mut wrong = source.clone();
    wrong.levels[0].ready[0].normal.roots[0].digest[0] ^= 1;
    assert_eq!(wrong.load_hints(&bank, "events"), 0);
    assert_eq!(source.load_hints(&bank, "events"), 1);
    let mut failed = source.clone();
    let mut saved = io.snapshot();
    apply(&mut failed, &mut saved, 42, vec![(key(7), None)]);
    failed.finish_hints(&bank, "events", false);
    assert_eq!(source.load_hints(&bank, "events"), 1);
    assert!(probe(&source, &mut io, &keys, 41).hint_probes > 0);
    // Native apply returned, but its enclosing transaction rolled back.
    failed.load_hints(&bank, "events");
    apply(
        &mut failed,
        &mut saved,
        43,
        vec![(key(8), None), (key(9), None)],
    );
    failed.finish_hints(&bank, "events", true);
    probe(&source, &mut io, &keys, 41);
    // Restore a known slot. Even a one-bit tear in an exclusion is a miss.
    source.finish_hints(&bank, "events", true);
    let bit = full_stamp(&keys[0])[0];
    bank[bit as usize / 64].fetch_xor(1 << (bit % 64), Ordering::Relaxed);
    assert_eq!(source.load_hints(&bank, "events"), 0);
    assert_eq!(probe(&source, &mut io, &keys, 41).hint_probes, 0);
    assert_eq!(source.load_hints(&[], "events"), 0);
}

#[test]
fn missing_old_filter_is_never_reconstructed_from_just_the_appended_tail() {
    let bank = fixture();
    let mut io = Mem::default();
    let mut segments = Segments::new(0);
    let keys: Vec<_> = (0..4096).map(key).collect();
    apply(
        &mut segments,
        &mut io,
        1,
        keys.iter().cloned().map(|k| (k, None)).collect(),
    );
    assert!(segments.visible().any(|r| !r.empty()));
    assert_eq!(segments.load_hints(&bank, "events"), 0);
    let more = vec![(key(4096), Some(vec![1]))];
    apply(&mut segments, &mut io, 2, more);
    segments.finish_hints(&bank, "events", true);
    segments.load_hints(&bank, "events");
    probe(&segments, &mut io, &keys, 2);
}

#[test]
fn wide_values_always_retain_the_two_lane_check() {
    let bank = fixture();
    let mut io = Mem::default();
    let mut segments = Segments::new(0);
    let keys = vec![vec![0], vec![1; pages::MAX_KEY_BYTES + 1]];
    segments.load_hints(&bank, "current");
    apply(
        &mut segments,
        &mut io,
        1,
        keys.iter().cloned().map(|k| (k, None)).collect(),
    );
    segments.finish_hints(&bank, "current", true);
    segments.load_hints(&bank, "current");
    let work = probe(&segments, &mut io, &keys, 1);
    assert_eq!((work.hint_probes, work.wide_fallback_keys), (0, 2));
}
