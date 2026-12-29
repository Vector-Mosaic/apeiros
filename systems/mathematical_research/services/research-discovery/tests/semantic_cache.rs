use rh_research_discovery::{Engine, sha256};
use serde_json::{Value, json};
use std::fs;
use std::io::{BufRead, BufReader, Write};
use std::os::unix::fs::DirBuilderExt;
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::thread;
use std::time::{Duration, Instant};

static SEQUENCE: AtomicU64 = AtomicU64::new(0);
const RECIPE: &str = "semantic-cache-fixture";

struct Fixture {
    root: PathBuf,
    engine: Engine,
}
impl Fixture {
    fn new() -> Self {
        let root = std::env::temp_dir().join(format!(
            "rh-semantic-cache-test-{}-{}",
            std::process::id(),
            SEQUENCE.fetch_add(1, Ordering::Relaxed)
        ));
        fs::DirBuilder::new().mode(0o700).create(&root).unwrap();
        let engine = Engine::open(&root.join("index.sqlite"), true).unwrap();
        Self { root, engine }
    }
    fn reader(&self) -> Engine {
        let mut reader = Engine::open(&self.root.join("index.sqlite"), false).unwrap();
        reader.use_shared_search_cache(self.engine.shared_search_cache());
        reader
    }
    fn ingest(&mut self, source: Value) {
        self.engine
            .execute(json!({"operation":"ingest_source","source":source}))
            .unwrap();
    }
    fn vectors(&mut self, recipe: &str, entries: &[(&str, [f32; 2])]) {
        self.engine
            .execute(json!({
                "operation":"put_embeddings","recipe_id":recipe,"dimensions":2,
                "items":entries.iter().map(|(body, vector)| json!({
                    "text_sha256":sha256(body.as_bytes()),"vector":vector
                })).collect::<Vec<_>>()
            }))
            .unwrap();
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.root);
    }
}
fn source(id: &str, body: &str) -> Value {
    json!({"source_id":id,"work_id":id,"version":"v1","title":"Semantic cache fixture","corpus":"external",
        "original":{"sha256":sha256(body.as_bytes()),"media_type":"text/plain","locator":"fixture"},
        "availability":"available","qualifications":[],"relations":[],"metadata":{},
        "passages":[{"passage_id":"p1","ordinal":1,"text":body,"representation":"source_text","location":{"line_start":1},"extraction_recipe":"fixture.v1","qualifications":[]}]})
}
fn internal(id: &str, body: &str, commit: i64, root: &str) -> Value {
    let mut value = source(id, body);
    value["corpus"] = json!("internal");
    value["mission_id"] = json!("mission6");
    value["source_commit"] = json!(commit);
    value["metadata"] = json!({"project_id":"project","root_identity":root,"source_handle":format!("capture:{id}@1")});
    value
}
fn query() -> Value {
    json!({"operation":"search","matching":"description","corpora":["external"],
        "query":"synthetic mathematical question","recipe_id":RECIPE,"query_vector":[1.0,0.0],
        "candidate_limit":64,"limit":64})
}
fn ids(result: &Value) -> Vec<&str> {
    result["items"]
        .as_array()
        .unwrap()
        .iter()
        .map(|item| item["source_id"].as_str().unwrap())
        .collect()
}
fn without_timings(mut result: Value) -> Value {
    result.as_object_mut().unwrap().remove("timings");
    result
}
fn cache_hit(result: &Value) -> bool {
    result["timings"]["semantic_candidates"]["signature_cache_hit"]
        .as_bool()
        .unwrap()
}

#[test]
fn separate_connections_share_signatures_and_preserve_candidate_ties_and_scores() {
    let mut f = Fixture::new();
    for (id, body) in [("first", "aaa"), ("second", "bbb"), ("third", "ccc")] {
        f.ingest(source(id, body));
    }
    // All signs tie. Candidate admission must use passage identity, after
    // which exact cosine scoring places the second passage before the first.
    f.vectors(
        RECIPE,
        &[
            ("ccc", [1.0, 0.0]),
            ("bbb", [0.8, 0.6]),
            ("aaa", [0.6, 0.8]),
        ],
    );
    let mut request = query();
    request["candidate_limit"] = json!(2);
    request["limit"] = json!(2);
    let cold = f.reader().execute(request.clone()).unwrap();
    assert_eq!(ids(&cold), vec!["second", "first"]);
    assert!(!cache_hit(&cold));
    let warm = f.reader().execute(request.clone()).unwrap();
    assert!(cache_hit(&warm));
    assert_eq!(
        warm["timings"]["semantic_candidates"]["source_selection_cache_hit"],
        true
    );
    assert_eq!(without_timings(cold), without_timings(warm));

    // The shared state contains neither a ranking nor a query vector.
    request["query_vector"] = json!([0.0, 1.0]);
    let changed_query = f.reader().execute(request).unwrap();
    assert!(cache_hit(&changed_query));
    assert_eq!(ids(&changed_query), vec!["first", "second"]);
    let mut wrong_dimensions = query();
    wrong_dimensions["query_vector"] = json!([1.0, 0.0, 0.0]);
    assert_eq!(
        f.reader().execute(wrong_dimensions).unwrap_err().code,
        "embedding_recipe_mismatch"
    );
}

#[test]
fn source_and_vector_appends_keep_pinned_partial_coverage_and_exact_revisions() {
    let mut f = Fixture::new();
    f.ingest(source("paper", "old representation"));
    f.ingest(source("pending", "later vector"));
    f.vectors(RECIPE, &[("old representation", [0.6, 0.8])]);
    let mut request = query();
    request["revision_scope"] = json!("current");
    let original = f.reader().execute(request.clone()).unwrap();
    assert_eq!(ids(&original), vec!["paper"]);
    assert_eq!(
        original["coverage"]["indexed_passages_in_selected_scope"],
        2
    );
    assert_eq!(
        original["coverage"]["embedded_passages_in_selected_scope"],
        1
    );
    assert_eq!(original["coverage"]["description_coverage"], "partial");
    let mut pinned = request.clone();
    pinned["snapshot"] = original["snapshot"].clone();
    pinned["index_id"] = original["index_id"].clone();

    f.vectors(RECIPE, &[("later vector", [1.0, 0.0])]);
    let after_vector = f.reader().execute(request.clone()).unwrap();
    assert_eq!(ids(&after_vector), vec!["pending", "paper"]);
    assert_eq!(
        after_vector["coverage"]["description_coverage"],
        "all_indexed_passages"
    );
    assert_eq!(
        without_timings(f.reader().execute(pinned.clone()).unwrap()),
        without_timings(original.clone())
    );

    let mut revised = source("paper", "new representation");
    revised["version"] = json!("v2");
    f.ingest(revised);
    f.vectors(RECIPE, &[("new representation", [0.8, 0.6])]);
    let current = f.reader().execute(request.clone()).unwrap();
    assert_eq!(ids(&current), vec!["pending", "paper"]);
    assert_eq!(current["items"][1]["source"]["version"], "v2");
    assert_eq!(current["coverage"]["indexed_passages_in_selected_scope"], 2);
    request["revision_scope"] = json!("retained");
    let retained = f.reader().execute(request).unwrap();
    assert_eq!(ids(&retained), vec!["pending", "paper", "paper"]);
    assert_eq!(retained["items"][2]["source"]["version"], "v1");
    assert_eq!(
        retained["coverage"]["embedded_passages_in_selected_scope"],
        3
    );
    assert_eq!(
        without_timings(f.reader().execute(pinned).unwrap()),
        without_timings(original)
    );
}

#[test]
fn appended_passages_reusing_committed_vectors_become_candidates_without_new_embeddings() {
    let mut f = Fixture::new();
    f.ingest(source("original", "same exact text"));
    f.vectors(RECIPE, &[("same exact text", [1.0, 0.0])]);
    let original = f.reader().execute(query()).unwrap();
    assert_eq!(ids(&original), vec!["original"]);
    f.ingest(source("independent-source", "same exact text"));
    let appended = f.reader().execute(query()).unwrap();
    assert_eq!(ids(&appended), vec!["original", "independent-source"]);
    assert_eq!(
        appended["coverage"]["embedded_passages_in_selected_scope"],
        2
    );
    assert_ne!(
        appended["items"][0]["handle"],
        appended["items"][1]["handle"]
    );
    let mut pinned = query();
    pinned["snapshot"] = original["snapshot"].clone();
    assert_eq!(
        without_timings(f.reader().execute(pinned).unwrap()),
        without_timings(original)
    );
}

#[test]
fn mixed_append_extends_only_the_new_join_rows_and_matches_a_cold_reader() {
    let mut f = Fixture::new();
    f.ingest(source("old", "old text"));
    f.ingest(source("pending", "previously unavailable"));
    f.vectors(RECIPE, &[("old text", [0.8, 0.6])]);
    let initial = f.reader().execute(query()).unwrap();
    let mut pinned = query();
    pinned["snapshot"] = initial["snapshot"].clone();
    pinned["index_id"] = initial["index_id"].clone();
    assert_eq!(ids(&initial), vec!["old"]);

    // Old passage × new vector, new passage × old vector and new passage
    // × new vector must all occur exactly once, including shared digests.
    f.ingest(source("reuse", "old text"));
    f.ingest(source("new", "new text"));
    f.ingest(source("duplicate", "previously unavailable"));
    f.vectors(
        RECIPE,
        &[
            ("new text", [0.6, 0.8]),
            ("previously unavailable", [1.0, 0.0]),
        ],
    );
    let appended = f.reader().execute(query()).unwrap();
    assert_eq!(
        ids(&appended),
        vec!["pending", "duplicate", "old", "reuse", "new"]
    );
    let metrics = &appended["timings"]["semantic_candidates"];
    assert_eq!(metrics["signature_cache_reused_rows"], 1);
    assert_eq!(metrics["signature_cache_loaded_rows"], 4);
    assert_eq!(metrics["scanned_rows"], 5);
    assert_eq!(metrics["fetched_unique_vectors"], 3);
    let mut independent = Engine::open(&f.root.join("index.sqlite"), false).unwrap();
    let cold = independent.execute(query()).unwrap();
    assert_eq!(
        cold["timings"]["semantic_candidates"]["signature_cache_loaded_rows"],
        5
    );
    assert_eq!(without_timings(appended), without_timings(cold));
    assert_eq!(
        without_timings(f.reader().execute(pinned).unwrap()),
        without_timings(initial)
    );

    // A global watermark advance for a different recipe leaves no missing
    // rows here. The next unchanged query should reuse the whole cache.
    f.vectors("unrelated", &[("old text", [0.0, 1.0])]);
    let unchanged = f.reader().execute(query()).unwrap();
    let metrics = &unchanged["timings"]["semantic_candidates"];
    assert_eq!(metrics["signature_cache_reused_rows"], 5);
    assert_eq!(metrics["signature_cache_loaded_rows"], 0);
    assert!(cache_hit(&f.reader().execute(query()).unwrap()));

    // The incremental block order differs from a full index scan. All signs
    // tie, so an exact shortlist of two still chooses the first two rowids.
    let mut tight = query();
    tight["candidate_limit"] = json!(2);
    tight["limit"] = json!(2);
    let filtered = f.reader().execute(tight.clone()).unwrap();
    assert_eq!(ids(&filtered), vec!["pending", "old"]);
    assert_eq!(
        without_timings(filtered),
        without_timings(independent.execute(tight).unwrap())
    );
}

#[test]
fn cached_pinned_ranking_keeps_quarantined_slots_and_delivers_current_notices() {
    let mut f = Fixture::new();
    for (id, body) in [
        ("alpha", "alpha proof"),
        ("beta", "beta proof"),
        ("gamma", "gamma proof"),
    ] {
        f.ingest(source(id, body));
    }
    f.vectors(
        RECIPE,
        &[
            ("alpha proof", [1.0, 0.0]),
            ("beta proof", [0.8, 0.6]),
            ("gamma proof", [0.6, 0.8]),
        ],
    );
    let mut request = query();
    request["limit"] = json!(1);
    let first = f.reader().execute(request.clone()).unwrap();
    assert_eq!(ids(&first), vec!["alpha"]);
    request["snapshot"] = first["snapshot"].clone();
    request["index_id"] = first["index_id"].clone();
    f.engine.execute(json!({"operation":"set_source_state","source_id":"beta","availability":"quarantined","notices":[]})).unwrap();
    f.engine.execute(json!({"operation":"set_source_state","source_id":"alpha","availability":"available","notices":[{"kind":"has_correction","target_source_id":"unacquired-correction"}]})).unwrap();
    let repeated_first = f.reader().execute(request.clone()).unwrap();
    assert!(cache_hit(&repeated_first));
    assert_eq!(
        repeated_first["items"][0]["known_notices"][0]["target_source_id"],
        "unacquired-correction"
    );
    request["offset"] = first["next_offset"].clone();
    let held_slot = f.reader().execute(request.clone()).unwrap();
    assert!(cache_hit(&held_slot));
    assert!(ids(&held_slot).is_empty());
    assert_eq!(held_slot["next_offset"], 2);
    assert_eq!(
        held_slot["coverage"]["embedded_passages_in_selected_scope"],
        3
    );
    request["offset"] = held_slot["next_offset"].clone();
    let third = f.reader().execute(request).unwrap();
    assert_eq!(ids(&third), vec!["gamma"]);
    assert!(third["next_offset"].is_null());
    let fresh = f.reader().execute(query()).unwrap();
    assert_eq!(ids(&fresh), vec!["alpha", "gamma"]);
    assert_eq!(fresh["coverage"]["embedded_passages_in_selected_scope"], 2);
}

#[test]
fn eligibility_cache_keeps_internal_scope_history_and_current_membership_distinct() {
    let mut f = Fixture::new();
    f.ingest(internal("anchor", "continuing source", 1, "root1"));
    f.ingest(internal("target", "retirable source", 3, "root1"));
    f.ingest(internal("other-root", "other root source", 1, "root2"));
    let mut other_mission = internal("other-mission", "other mission source", 1, "root1");
    other_mission["mission_id"] = json!("mission7");
    f.ingest(other_mission);
    f.vectors(
        RECIPE,
        &[
            ("continuing source", [0.6, 0.8]),
            ("retirable source", [1.0, 0.0]),
            ("other root source", [1.0, 0.0]),
            ("other mission source", [1.0, 0.0]),
        ],
    );
    let mut request = query();
    request["corpora"] = json!(["internal"]);
    request["mission_id"] = json!("mission6");
    request["project_id"] = json!("project");
    request["root_identity"] = json!("root1");
    request["project_commit_cut"] = json!(7);
    request["revision_scope"] = json!("current");
    let before = f.reader().execute(request.clone()).unwrap();
    assert_eq!(ids(&before), vec!["target", "anchor"]);
    let mut pinned = request.clone();
    pinned["snapshot"] = before["snapshot"].clone();
    f.engine.execute(json!({"operation":"set_source_current","source_id":"target","project_commit":8,"current":false})).unwrap();
    request["project_commit_cut"] = json!(8);
    let retired = f.reader().execute(request.clone()).unwrap();
    assert_eq!(ids(&retired), vec!["anchor"]);
    assert_eq!(retired["coverage"]["indexed_passages_in_selected_scope"], 1);
    assert_eq!(
        ids(&f.reader().execute(pinned).unwrap()),
        vec!["target", "anchor"]
    );
    request["revision_scope"] = json!("retained");
    assert_eq!(
        ids(&f.reader().execute(request.clone()).unwrap()),
        vec!["target", "anchor"]
    );
    request["project_commit_cut"] = json!(2);
    assert_eq!(
        ids(&f.reader().execute(request.clone()).unwrap()),
        vec!["anchor"]
    );
    request["root_identity"] = json!("root2");
    assert_eq!(
        ids(&f.reader().execute(request.clone()).unwrap()),
        vec!["other-root"]
    );
    request["root_identity"] = json!("root1");
    request["mission_id"] = json!("mission7");
    assert_eq!(
        ids(&f.reader().execute(request).unwrap()),
        vec!["other-mission"]
    );
}

fn retained_query(cut: i64, mixed: bool) -> Value {
    let mut q = query();
    q["mission_id"] = json!("mission6");
    q["project_id"] = json!("project");
    q["root_identity"] = json!("root1");
    q["corpora"] = if mixed {
        json!(["internal", "external"])
    } else {
        json!(["internal"])
    };
    q["project_commit_cut"] = json!(cut);
    q
}

fn check_history(f: &Fixture, q: Value, reused: usize) -> Value {
    let actual = f.reader().execute(q.clone()).unwrap();
    let mut independent = Engine::open(&f.root.join("index.sqlite"), false).unwrap();
    let exact = independent.execute(q).unwrap();
    assert_eq!(
        actual["timings"]["semantic_candidates"]["source_selection_reused_internal_records"],
        reused
    );
    assert_eq!(without_timings(actual.clone()), without_timings(exact));
    actual
}

#[test]
fn retained_eligibility_rechecks_changed_sources_and_reuses_only_untouched_history() {
    let mut f = Fixture::new();
    let earlier = internal("target", "old original", 3, "root1");
    f.ingest(internal("anchor", "reference", 1, "root1"));
    f.ingest(earlier.clone());
    f.ingest(internal("other-root", "outside", 1, "root2"));
    f.ingest(source("external", "library"));
    f.vectors(
        RECIPE,
        &[
            ("reference", [0.8, 0.6]),
            ("old original", [1.0, 0.0]),
            ("outside", [1.0, 0.0]),
            ("library", [0.6, 0.8]),
        ],
    );
    let first = check_history(&f, retained_query(1, true), 0);
    assert_eq!(ids(&first), vec!["anchor", "external"]);
    // Same generation. Only the cut changed; no availability event reports this admission.
    let second = check_history(&f, retained_query(4, false), 1);
    assert_eq!(ids(&second), vec!["target", "anchor"]);
    let mut pinned = retained_query(4, false);
    pinned["snapshot"] = second["snapshot"].clone();
    // An earlier commit arrives late. Replacing an extraction need not produce
    // another source-state row. A partial successor must not hide the complete one.
    for (body, complete) in [
        ("complete representation", true),
        ("partial representation", false),
    ] {
        let mut next = earlier.clone();
        next["metadata"]["discovery_extraction"] = json!({"recipe":"core-authorized-semantic-units-v2","complete":complete,"source_projection_sha256":earlier["original"]["sha256"]});
        next["passages"][0]["text"] = json!(body);
        f.ingest(next);
    }
    f.ingest(internal("late", "additional", 2, "root1"));
    f.ingest(source("external", "new edition"));
    f.vectors(
        RECIPE,
        &[
            ("complete representation", [1.0, 0.0]),
            ("partial representation", [1.0, 0.0]),
            ("additional", [0.6, 0.8]),
            ("new edition", [0.6, 0.8]),
        ],
    );
    let mixed = check_history(&f, retained_query(4, true), 1);
    assert_eq!(mixed["coverage"]["indexed_passages_in_selected_scope"], 6);
    assert!(!mixed["items"].to_string().contains("old original"));
    f.engine.execute(json!({"operation":"set_source_state","source_id":"target","availability":"quarantined","notices":[]})).unwrap();
    let removed = check_history(&f, retained_query(5, false), 2);
    assert_eq!(ids(&removed), vec!["anchor", "late"]);
    f.engine.execute(json!({"operation":"set_source_state","source_id":"target","availability":"available","notices":[]})).unwrap();
    let restored = check_history(&f, retained_query(6, true), 2);
    assert_eq!(ids(&mixed), ids(&restored));
    // The same reader can return to an older pinned generation. Delivery
    // re-evaluates present-day state, so compare with a cold historical reader.
    let past = check_history(&f, pinned, 0);
    assert_eq!(ids(&past), ids(&second));
    check_history(&f, retained_query(1, true), 0);
    let mut changed = retained_query(10, true);
    changed["root_identity"] = json!("root2");
    check_history(&f, changed, 0);
    check_history(&f, retained_query(10, true), 0);
    let mut filtered = retained_query(12, true);
    filtered["source_ids"] = json!(["target"]);
    check_history(&f, filtered, 0);
    check_history(&f, retained_query(13, true), 0);
    let mut current = retained_query(14, true);
    current["revision_scope"] = json!("current");
    check_history(&f, current, 0);
    check_history(&f, retained_query(14, false), 0);
    // Read-only installations created before the incremental indexes still work.
    let db = rh_research_discovery::sqlite::Db::open(&f.root.join("index.sqlite"), true).unwrap();
    db.exec("DROP INDEX internal_source_generation").unwrap();
    drop(db);
    check_history(&f, retained_query(15, false), 0);
}

#[test]
fn independent_pinned_and_current_selections_share_no_mutable_membership() {
    let mut f = Fixture::new();
    for i in 1..=16 {
        f.ingest(internal(&format!("a{i}"), "common", i, "root1"));
    }
    f.vectors(RECIPE, &[("common", [1.0, 0.0])]);
    let generation = check_history(&f, retained_query(1, false), 0)["snapshot"].clone();
    f.ingest(internal("late", "common", 1, "root1"));
    let start = std::sync::Arc::new(std::sync::Barrier::new(6));
    let readers = (1..=6)
        .map(|i| {
            let mut q = retained_query(i * 2, i % 3 == 0);
            if i % 2 == 0 {
                q["snapshot"] = generation.clone();
            }
            let path = f.root.join("index.sqlite");
            let expected = Engine::open(&path, false)
                .unwrap()
                .execute(q.clone())
                .unwrap();
            let cache = f.engine.shared_search_cache();
            let start = start.clone();
            thread::spawn(move || {
                start.wait();
                let mut reader = Engine::open(&path, false).unwrap();
                reader.use_shared_search_cache(cache);
                let actual = reader.execute(q).unwrap();
                assert_eq!(without_timings(actual), without_timings(expected));
            })
        })
        .collect::<Vec<_>>();
    for reader in readers {
        reader.join().unwrap();
    }
}

#[test]
fn recipe_and_index_identities_cannot_reuse_another_corpus_or_vector_recipe() {
    let mut first = Fixture::new();
    first.ingest(source("first-a", "first a body"));
    first.ingest(source("first-b", "first b body"));
    first.vectors(
        RECIPE,
        &[("first a body", [1.0, 0.0]), ("first b body", [0.6, 0.8])],
    );
    first.vectors(
        "other-recipe",
        &[("first a body", [0.6, 0.8]), ("first b body", [1.0, 0.0])],
    );
    let request = query();
    let first_result = first.reader().execute(request.clone()).unwrap();
    assert_eq!(ids(&first_result), vec!["first-a", "first-b"]);
    let mut changed_recipe = request.clone();
    changed_recipe["recipe_id"] = json!("other-recipe");
    assert_eq!(
        ids(&first.reader().execute(changed_recipe).unwrap()),
        vec!["first-b", "first-a"]
    );
    assert_eq!(
        without_timings(first.reader().execute(request.clone()).unwrap()),
        without_timings(first_result.clone())
    );

    let mut second = Fixture::new();
    second.ingest(source("second-a", "second a body"));
    second.ingest(source("second-b", "second b body"));
    second.vectors(
        RECIPE,
        &[("second a body", [0.6, 0.8]), ("second b body", [1.0, 0.0])],
    );
    second.vectors(
        "other-recipe",
        &[("second a body", [1.0, 0.0]), ("second b body", [0.6, 0.8])],
    );
    second
        .engine
        .use_shared_search_cache(first.engine.shared_search_cache());
    let second_result = second.reader().execute(request.clone()).unwrap();
    assert_eq!(ids(&second_result), vec!["second-b", "second-a"]);
    assert_ne!(second_result["index_id"], first_result["index_id"]);
    assert_eq!(
        ids(&first.reader().execute(request.clone()).unwrap()),
        vec!["first-a", "first-b"]
    );
    let mut wrong_index = request.clone();
    wrong_index["index_id"] = first_result["index_id"].clone();
    assert_eq!(
        second.reader().execute(wrong_index).unwrap_err().code,
        "index_identity_mismatch"
    );

    // Independent copies can retain the same logical identity. Their physical
    // files and actual source/vector contents must still isolate shared caches.
    let database = second.root.join("index.sqlite");
    let db = rh_research_discovery::sqlite::Db::open(&database, true).unwrap();
    db.run(
        "UPDATE meta SET value=? WHERE key='index_id'",
        &[first_result["index_id"].as_str().unwrap().into()],
    )
    .unwrap();
    drop(db);
    second.engine = Engine::open(&database, true).unwrap();
    second
        .engine
        .use_shared_search_cache(first.engine.shared_search_cache());
    let same_logical_id = second.reader().execute(request.clone()).unwrap();
    assert_eq!(same_logical_id["index_id"], first_result["index_id"]);
    assert_eq!(ids(&same_logical_id), vec!["second-b", "second-a"]);
    assert!(!cache_hit(&same_logical_id));
    assert_eq!(
        ids(&first.reader().execute(request).unwrap()),
        vec!["first-a", "first-b"]
    );
}

#[test]
fn explicit_source_probes_leave_the_broad_signature_cache_uninitialized() {
    let mut f = Fixture::new();
    for (id, body) in [("book", "book mechanism"), ("paper", "paper mechanism")] {
        f.ingest(source(id, body));
    }
    f.vectors(
        RECIPE,
        &[
            ("book mechanism", [1.0, 0.0]),
            ("paper mechanism", [0.6, 0.8]),
        ],
    );
    let mut narrow = query();
    narrow["source_ids"] = json!(["book"]);
    let book = f.reader().execute(narrow).unwrap();
    assert_eq!(ids(&book), vec!["book"]);
    assert_eq!(
        book["timings"]["semantic_candidates"]["strategy"],
        "selected_source_point_probe"
    );
    assert_eq!(book["coverage"]["embedded_passages_in_selected_scope"], 1);
    let broad = f.reader().execute(query()).unwrap();
    assert!(!cache_hit(&broad));
    assert_eq!(ids(&broad), vec!["book", "paper"]);
    assert!(cache_hit(&f.reader().execute(query()).unwrap()));
}

struct Process(Child);
impl Drop for Process {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}
fn socket_request(path: &Path, value: &Value) -> Value {
    let mut socket = UnixStream::connect(path).unwrap();
    socket
        .set_read_timeout(Some(Duration::from_secs(5)))
        .unwrap();
    serde_json::to_writer(&mut socket, value).unwrap();
    socket.write_all(b"\n").unwrap();
    socket.flush().unwrap();
    let mut line = String::new();
    BufReader::new(socket).read_line(&mut line).unwrap();
    serde_json::from_str(&line).unwrap()
}

#[test]
fn daemon_binding_reuses_the_cache_across_separate_socket_connections() {
    let mut f = Fixture::new();
    f.ingest(source("socket-source", "socket source mathematics"));
    f.vectors(RECIPE, &[("socket source mathematics", [1.0, 0.0])]);
    let reader = f.root.join("reader.sock");
    let mut process = Process(
        Command::new(env!("CARGO_BIN_EXE_rh-research-discovery"))
            .args(["serve", "--database"])
            .arg(f.root.join("index.sqlite"))
            .arg("--socket")
            .arg(&reader)
            .stdout(Stdio::null())
            .stderr(Stdio::inherit())
            .spawn()
            .unwrap(),
    );
    let until = Instant::now() + Duration::from_secs(5);
    while !reader.exists() {
        assert!(
            Instant::now() < until,
            "daemon did not bind the read socket"
        );
        assert!(process.0.try_wait().unwrap().is_none(), "daemon ended");
        thread::sleep(Duration::from_millis(20));
    }
    let cold = socket_request(&reader, &query());
    assert_eq!(cold["status"], "ok");
    assert!(!cache_hit(&cold));
    let warm = socket_request(&reader, &query());
    assert_eq!(warm["status"], "ok");
    assert!(cache_hit(&warm));
    assert_eq!(without_timings(cold), without_timings(warm));
    assert_eq!(
        unsafe { libc::kill(process.0.id() as i32, libc::SIGTERM) },
        0
    );
    let until = Instant::now() + Duration::from_secs(5);
    loop {
        if let Some(status) = process.0.try_wait().unwrap() {
            assert!(status.success());
            break;
        }
        assert!(Instant::now() < until, "daemon did not finish shutdown");
        thread::sleep(Duration::from_millis(20));
    }
}

// A timed staging exercise. Reopen the same committed index twice for
// every observation, alternating the order. Only one reader inherits
// eligibility results. Neither the SQLite pager nor the OS cache is cold
// by construction. The comparison covers source eligibility and the
// end-to-end response with a supplied vector, not GPU execution.
#[test]
#[ignore = "explicit retained-source growth qualification on isolated staging"]
fn retained_source_growth_matches_full_selection() {
    let mut f = Fixture::new();
    let body = "internal eligibility scale reference";
    f.ingest(source("library-scale", "independent source"));
    f.ingest(internal("scale-seed", body, 1, "root1"));
    f.vectors(
        RECIPE,
        &[(body, [1.0, 0.0]), ("independent source", [0.6, 0.8])],
    );
    let mut next = 2_i64;
    for boundary in [1_024_i64, 8_192, 32_768] {
        while next <= boundary {
            f.ingest(internal(&format!("scale-{next}"), body, next, "root1"));
            if next % 2048 == 0 {
                eprintln!("scale_ingest committed={next} target=32768");
            }
            next += 1;
        }
        // Seed the inherited scope at the new size. The measured path
        // then advances both the scientific cut and the index generation.
        let mut seed = f.reader();
        seed.execute(retained_query(boundary - 64, false)).unwrap();
        drop(seed);
        for pair in 0_i64..16 {
            let cut = boundary - 60 + 4 * pair;
            if pair % 3 == 0 {
                f.ingest(internal(
                    &format!("scale-late-{boundary}-{pair}"),
                    body,
                    cut - 8,
                    "root1",
                ));
            }
            let request = retained_query(cut, pair % 4 < 2);
            let execute = |mut reader: Engine| {
                let request = request.clone();
                let start = Instant::now();
                let answer = reader.execute(request).unwrap();
                let wall = start.elapsed().as_secs_f64();
                let m = &answer["timings"]["semantic_candidates"];
                let source = m["source_eligibility_and_passage_count_seconds"]
                    .as_f64()
                    .unwrap();
                let reused = m["source_selection_reused_internal_records"]
                    .as_i64()
                    .unwrap();
                (without_timings(answer), source, wall, reused)
            };
            let independent = || Engine::open(&f.root.join("index.sqlite"), false).unwrap();
            let (baseline, candidate) = if pair % 2 == 0 {
                (execute(independent()), execute(f.reader()))
            } else {
                let cached = execute(f.reader());
                (execute(independent()), cached)
            };
            assert_eq!(baseline.0, candidate.0);
            assert_eq!(baseline.3, 0);
            assert!(candidate.3 >= boundary - 64);
            eprintln!(
                "scale_pair rows={boundary} index={pair} old_selection={} new_selection={} old_total={} new_total={} reused={}",
                baseline.1, candidate.1, baseline.2, candidate.2, candidate.3
            );
        }
    }
}
