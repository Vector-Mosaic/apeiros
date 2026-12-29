use super::*;

#[derive(Default)]
struct Pages {
    next: u64,
    data: BTreeMap<u64, Vec<u8>>,
    cache: pages::ReadCache,
    work: BTreeMap<&'static str, usize>,
}

impl pages::PageIo for Pages {
    fn get(&mut self, id: u64) -> Result<Vec<u8>> {
        self.data.get(&id).cloned().ok_or_else(|| "missing test page".into())
    }
    fn put(&mut self, id: u64, bytes: Vec<u8>) -> Result<()> {
        self.cache.clear();
        self.data.insert(id, bytes);
        Ok(())
    }
    fn allocate(&mut self) -> Result<u64> {
        self.next += 1;
        Ok(self.next)
    }
    fn retire(&mut self, id: u64) -> Result<()> {
        self.cache.clear();
        self.data.remove(&id).ok_or("missing test page")?;
        Ok(())
    }
    fn page_format(&self) -> pages::PageFormat { pages::PageFormat::CompactV3 }
    fn read_cache(&mut self) -> Option<&mut pages::ReadCache> { Some(&mut self.cache) }
}
impl IntersectionRead for Pages {
    fn count_probe(&mut self, key: &'static str) { *self.work.entry(key).or_default() += 1; }
}

fn prefix(gram: &str) -> Vec<u8> {
    model::encode_key(&[json!("project"), json!("mission"), json!("root"), json!("candidate"),
        json!("content"), json!(gram)]).unwrap()
}

fn key(term: &[u8], suffix: &[Value]) -> Vec<u8> {
    [term, model::encode_key(suffix).unwrap().as_slice()].concat()
}

fn base(io: &mut Pages, role: &str, mut rows: Vec<(Vec<u8>, bool)>) -> Manifest {
    let mut m = Manifest::empty("intersection-test".into());
    rows.sort();
    let changes: Vec<_> = rows.into_iter().map(|(key, value)| pages::Change {
        key, expected: None, new: Some(encode(&value).unwrap()),
    }).collect();
    m.roots.insert(role.into(), pages::edit(io, None, &changes).unwrap());
    m
}

fn overlay(io: &mut Pages, m: &mut Manifest, role: &str, mut edits: Vec<(Vec<u8>, Option<bool>)>) {
    edits.sort();
    let mut changes = edits.into_iter().map(|(key, value)| (key, value.map(|v| encode(&v).unwrap())));
    let mut segments = engine_posting_segments::OrdinarySegments {
        current: posting_segments::Segments::new(1),
        events: posting_segments::Segments::new(1),
    };
    let selected = if role == "current" { &mut segments.current } else { &mut segments.events };
    selected.apply_sorted(io, 2, |_, _| Ok(changes.next())).unwrap();
    m.ordinary_posting_segments = Some(segments);
}

#[test]
fn sparse_postings_lead_after_advances_and_skip_disjoint_intervals() {
    // The last two grams are disjoint. A fixed alphabetical restart would
    // revisit all sixteen common postings after every alternating advance.
    for role in ["current", "events"] {
        let mut io = Pages::default();
        let terms: Vec<_> = (0..18).map(|n| prefix(&format!("{n:03}"))).collect();
        let mut rows = Vec::new();
        for n in 0..64 {
            let mut suffix = vec![json!(format!("owner-{n:03}"))];
            if role == "events" { suffix.push(json!(1)); }
            for (i, term) in terms.iter().enumerate() {
                if i < 16 || i % 2 == n % 2 { rows.push((key(term, &suffix), true)); }
            }
        }
        let mut m = base(&mut io, role, rows);
        overlay(&mut io, &mut m, role, Vec::new());
        // The even and odd postings each have to cause an advance before
        // both are in front. The 16 common terms can be probed on each
        // of these first two passes, then only the alternating pair moves.
        let max_probes = 64 + 2 * (terms.len() - 2);
        let mut terms = SearchGram::terms(terms);
        if role == "current" {
            assert_eq!(io.current_intersection(&m, &mut terms, None, false).unwrap(), None);
            assert!(io.work["current_gram_membership_seeks"] <= max_probes, "{:?}", io.work);
            assert!(io.work["current_gram_point_hits"] >= 16);
        } else {
            assert_eq!(io.retained_intersection(&m, &mut terms, RunBound::First).unwrap(), None);
            assert!(io.work["retained_gram_run_seeks"] <= max_probes, "{:?}", io.work);
            assert!(io.work["retained_gram_point_hits"] >= 16);
            assert!(!io.work.contains_key("retained_gram_end_seeks"));
        }
    }
}

#[test]
fn current_skips_overlay_deletions_and_respects_inclusive_and_exclusive_cursors() {
    let mut io = Pages::default();
    let terms = vec![prefix("ä\0x"), prefix("ab")];
    let mut rows = Vec::new();
    for term in &terms {
        for name in ["a", "b", "d"] { rows.push((key(term, &[json!(name)]), true)); }
    }
    let mut m = base(&mut io, "current", rows);
    overlay(&mut io, &mut m, "current", vec![
        (key(&terms[1], &[json!("b")]), None),
        (key(&terms[0], &[json!("c")]), Some(true)),
        (key(&terms[1], &[json!("c")]), Some(true)),
    ]);
    let mut terms = SearchGram::terms(terms);
    for (lower, strict, expected) in [
        (None, false, Some("a")), (Some("a"), true, Some("c")),
        (Some("b"), false, Some("c")), (Some("c"), false, Some("c")),
        (Some("c"), true, Some("d")), (Some("d"), true, None),
    ] {
        let result = io.current_intersection(&m, &mut terms, lower.map(Value::from), strict).unwrap();
        assert_eq!(result, expected.map(Value::from));
    }
}

fn run(owner: &str, start: u64, end: Option<u64>) -> Option<PresenceRun> {
    Some(PresenceRun { owner: json!(owner), start: json!(start), end: end.map(Value::from) })
}

#[test]
fn retained_half_open_runs_clip_at_cursor_and_do_not_cross_owner_boundaries() {
    let mut io = Pages::default();
    let terms = vec![prefix("a"), prefix("β"), prefix("\0x")];
    let mut rows = Vec::new();
    for (term, events) in terms.iter().zip([
        &[1, 4, 7, 10, 12][..], &[2, 4, 6, 8, 11][..], &[1, 3, 4, 6, 8, 9, 10][..],
    ]) {
        for (i, rev) in events.iter().enumerate() {
            rows.push((key(term, &[json!("x\0"), json!(rev)]), i % 2 == 0));
        }
        rows.push((key(term, &[json!("y"), json!(1)]), true));
    }
    let mut m = base(&mut io, "events", rows);
    let at = |revision| RunBound::Point(vec![json!("x\0"), json!(revision)]);
    for segmented in [false, true] {
        if segmented {
            // Overwrite the last false at 8 with a later end at 9. This
            // introduces exactly one extra overlap [8,9).
            overlay(&mut io, &mut m, "events", vec![
                (key(&prefix("β"), &[json!("x\0"), json!(8)]), None),
                (key(&prefix("β"), &[json!("x\0"), json!(9)]), Some(false)),
            ]);
        }
        let mut terms = SearchGram::terms(terms.clone());
        for (bound, expected) in [
            (RunBound::First, run("x\0", 2, Some(3))),
            (at(2), run("x\0", 2, Some(3))),
            (at(3), if segmented { run("x\0", 8, Some(9)) } else { run("x\0", 12, None) }),
            (at(9), run("x\0", 12, None)),
            (at(15), run("x\0", 15, None)),
            (RunBound::AfterOwner(json!("x\0")), run("y", 1, None)),
            (RunBound::AfterOwner(json!("y")), None),
        ] {
            assert_eq!(io.retained_intersection(&m, &mut terms, bound).unwrap(), expected);
        }
    }
}

#[test]
fn repeated_true_transition_and_nonprogress_are_rejected() {
    let mut io = Pages::default();
    let terms = vec![prefix("bad")];
    let m = base(&mut io, "events", vec![
        (key(&terms[0], &[json!("x"), json!(1)]), true),
        (key(&terms[0], &[json!("x"), json!(3)]), true),
    ]);
    let mut terms = SearchGram::terms(terms);
    assert!(io.retained_intersection(&m, &mut terms, RunBound::First)
        .unwrap_err().contains("canonical transitions"));
    assert!(intersect_grams(&mut terms, vec![json!("b")], true,
        |_, _, _, _| Ok(GramHit::Present)).is_err());
    assert!(intersect_grams(&mut terms, vec![json!("b")], false,
        |_, _, _, _| Ok(GramHit::Advance(vec![json!("a")]))).is_err());
}

#[test]
fn advancing_windows_match_frozen_rows_deletions_reinsertions_and_retained_floors() {
    for role in ["current", "events"] {
        let mut io = Pages::default();
        let prefixes = vec![prefix("abc"), prefix("bc\0"), prefix("c\0λ")];
        let mut rows = vec![];
        let mut removed = vec![];
        let mut restored = vec![];
        let mut expected = vec![];
        for n in 0..521 {
            let owner = json!(format!("id-\0{n:04}"));
            if n % 6 != 3 { expected.push(owner.clone()); }
            for (i, term) in prefixes.iter().enumerate() {
                let mut insert = |suffix: &[Value], value| {
                    let k = key(term, suffix);
                    if i == 1 && n % 3 == 0 {
                        removed.push((k.clone(), None));
                        if n % 6 == 0 {
                            restored.push((k.clone(), Some(encode(&value).unwrap())));
                        }
                    }
                    rows.push((k, value));
                };
                if role == "current" {
                    insert(std::slice::from_ref(&owner), true);
                } else {
                    insert(&[owner.clone(), json!(1 + i)], true);
                    insert(&[owner.clone(), json!(4 + i)], false);
                }
            }
        }
        let mut m = base(&mut io, role, rows);
        overlay(&mut io, &mut m, role, removed);
        let ordinary = m.ordinary_posting_segments.as_mut().unwrap();
        let segments = if role == "current" { &mut ordinary.current } else { &mut ordinary.events };
        restored.sort();
        let mut edits = restored.into_iter();
        segments.apply_sorted(&mut io, 3, |_, _| Ok(edits.next())).unwrap();
        let mut terms = SearchGram::terms(prefixes);
        let mut current = None;
        let mut retained = RunBound::First;
        for owner in expected {
            if role == "current" {
                let strict = current.is_some();
                current = io.current_intersection(&m, &mut terms, current, strict).unwrap();
                assert_eq!(current.as_ref(), Some(&owner));
            } else {
                let actual = io.retained_intersection(&m, &mut terms, retained).unwrap();
                assert_eq!(actual, run(owner.as_str().unwrap(), 3, Some(4)));
                retained = RunBound::Point(vec![owner, json!(4)]);
            }
        }
        if role == "current" {
            assert_eq!(io.current_intersection(&m, &mut terms, current, true).unwrap(), None);
            assert!(io.work["current_gram_window_fills"] > 3);
            assert!(io.work["current_gram_window_points"] > 500);
            assert!(io.work["current_gram_window_seeks"] > 300);
        } else {
            assert_eq!(io.retained_intersection(&m, &mut terms, retained).unwrap(), None);
            assert!(io.work["retained_gram_window_fills"] > 3);
            assert!(io.work["retained_gram_window_points"] > 500);
            assert!(io.work["retained_gram_window_seeks"] > 500);
        }
    }
}

#[test]
fn wide_postings_use_scalar_selection_and_invalid_membership_still_fails() {
    let mut io = Pages::default();
    let term = prefix("abc");
    let owners: Vec<_> = (0..12).map(|n| json!(format!("a{n:02}"))).collect();
    let mut m = base(&mut io, "current", owners.iter().map(|id| {
        (key(&term, std::slice::from_ref(id)), true)
    }).collect());
    let wide = json!(format!("b{}", "\0".repeat(6000)));
    overlay(&mut io, &mut m, "current", vec![
        (key(&term, std::slice::from_ref(&wide)), Some(true)),
    ]);
    let mut terms = SearchGram::terms(vec![term.clone()]);
    terms[0].probes = 3;
    let last = owners.last().cloned();
    assert_eq!(io.current_intersection(&m, &mut terms, last, true).unwrap(), Some(wide));
    assert!(terms[0].window.is_none());

    let mut io = Pages::default();
    let mut m = base(&mut io, "current", owners.iter().map(|id| {
        (key(&term, std::slice::from_ref(id)), true)
    }).collect());
    overlay(&mut io, &mut m, "current", vec![
        (key(&term, &[owners[6].clone()]), Some(false)),
    ]);
    let mut terms = SearchGram::terms(vec![term]);
    terms[0].probes = 3;
    assert!(io.current_intersection(&m, &mut terms, Some(owners[6].clone()), false)
        .unwrap_err().contains("membership is not present"));
    assert_eq!(io.work["current_gram_window_points"], 1);
}
