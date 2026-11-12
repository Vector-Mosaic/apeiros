use rh_research_discovery::{Engine, sha256};
use serde_json::{Value, json};
use std::fs;
use std::os::unix::fs::{DirBuilderExt, PermissionsExt};
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};

static SEQUENCE: AtomicU64 = AtomicU64::new(0);
struct Fixture {
    root: PathBuf,
    engine: Engine,
}
impl Fixture {
    fn new() -> Self {
        let root = std::env::temp_dir().join(format!(
            "rh-discovery-test-{}-{}",
            std::process::id(),
            SEQUENCE.fetch_add(1, Ordering::Relaxed)
        ));
        fs::DirBuilder::new().mode(0o700).create(&root).unwrap();
        let engine = Engine::open(&root.join("index.sqlite"), true).unwrap();
        Self { root, engine }
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.root);
    }
}
fn source(id: &str, body: &str) -> Value {
    json!({"source_id":id,"work_id":id,"version":"v1","title":"Fixture exact source","corpus":"external",
        "original":{"sha256":sha256(body.as_bytes()),"media_type":"text/plain","locator":"fixture"},
        "availability":"available","qualifications":[],"relations":[],"metadata":{},
        "passages":[{"passage_id":"p1","ordinal":1,"text":body,"representation":"source_text","location":{"line_start":1},"extraction_recipe":"fixture.v1","qualifications":[]}]})
}
fn ingest(engine: &mut Engine, source: Value) -> Value {
    engine
        .execute(json!({"operation":"ingest_source","source":source}))
        .unwrap()
}

#[test]
fn notices_offer_exact_current_followups_without_substituting_ambiguous_originals() {
    let mut f = Fixture::new();
    ingest(&mut f.engine, source("book", "Original argument"));
    let first = literal(&mut f.engine, "Original argument");
    ingest(&mut f.engine, source("errata", "Exact correction document"));
    f.engine.execute(json!({"operation":"set_source_state","source_id":"book","availability":"available","notices":[{"kind":"has_correction","target_source_id":"errata"},{"kind":"has_correction","target_source_id":"not-acquired"}]})).unwrap();
    let read = f.engine.execute(json!({"operation":"read","handle":first["items"][0]["handle"],"snapshot":first["snapshot"]})).unwrap();
    let resolution = &read["known_notices"][0]["target_resolution"];
    assert_eq!(resolution["state"], "indexed");
    assert!(
        resolution["observed_generation"].as_i64().unwrap() > first["snapshot"].as_i64().unwrap()
    );
    assert!(!resolution.to_string().contains("Exact correction document"));
    assert_eq!(
        read["known_notices"][1]["target_resolution"]["state"],
        "not_indexed"
    );
    let target = f.engine.execute(resolution["read"].clone()).unwrap();
    assert_eq!(target["passage"]["text"], "Exact correction document");
    f.engine.execute(json!({"operation":"set_source_state","source_id":"errata","availability":"quarantined","notices":[]})).unwrap();
    let held = literal(&mut f.engine, "Original argument");
    assert_eq!(
        held["items"][0]["known_notices"][0]["target_resolution"]["state"],
        "unavailable"
    );
    ingest(&mut f.engine, source("errata", "Different original bytes"));
    let ambiguous = literal(&mut f.engine, "Original argument");
    assert_eq!(
        ambiguous["items"][0]["known_notices"][0]["target_resolution"]["state"],
        "ambiguous_original"
    );
    assert!(
        ambiguous["items"][0]["known_notices"][0]["target_resolution"]
            .get("read")
            .is_none()
    );
}

#[test]
fn pending_length_metadata_survives_additive_upgrade_and_new_ingestion() {
    use rh_research_discovery::sqlite::Db;
    let mut f = Fixture::new();
    ingest(&mut f.engine, source("long", &"x".repeat(900)));
    ingest(&mut f.engine, source("unicode", "αβ"));
    f.engine.execute(json!({"operation":"put_embeddings","recipe_id":"fixture-length","dimensions":2,"items":[]})).unwrap();
    let path = f.root.join("index.sqlite");
    let db = Db::open(&path, true).unwrap();
    db.exec("DROP INDEX embedding_pending_lengths; ALTER TABLE embedding_pending RENAME TO pending_old; CREATE TABLE embedding_pending(recipe_id TEXT NOT NULL,text_sha256 TEXT NOT NULL,passage_id INTEGER NOT NULL,PRIMARY KEY(recipe_id,text_sha256)); INSERT INTO embedding_pending SELECT recipe_id,text_sha256,passage_id FROM pending_old; DROP TABLE pending_old;").unwrap();
    drop(db);
    let mut upgraded = Engine::open(&path, true).unwrap();
    ingest(&mut upgraded, source("short", "x"));
    let db = Db::open(&path, false).unwrap();
    let rows = db.rows("SELECT text_bytes FROM embedding_pending WHERE recipe_id='fixture-length' ORDER BY text_bytes,text_sha256", &[]).unwrap();
    assert_eq!(
        rows.iter()
            .map(|r| r[0].integer().unwrap())
            .collect::<Vec<_>>(),
        vec![1, 4, 900]
    );
    let plan = db.rows("EXPLAIN QUERY PLAN SELECT text_sha256 FROM embedding_pending WHERE recipe_id='fixture-length' ORDER BY text_bytes,text_sha256 LIMIT 8", &[]).unwrap();
    assert!(
        plan.iter()
            .any(|r| r[3].text().unwrap().contains("embedding_pending_lengths"))
    );
    assert!(
        !plan
            .iter()
            .any(|r| r[3].text().unwrap().contains("TEMP B-TREE"))
    );
}

#[test]
fn signature_ties_keep_candidate_identity_independent_of_vector_scan_order() {
    let mut f = Fixture::new();
    for (id, body) in [("first", "aaa"), ("second", "bbb"), ("third", "ccc")] {
        ingest(&mut f.engine, source(id, body));
    }
    f.engine
        .execute(
            json!({"operation":"put_embeddings","recipe_id":"tie-fixture","dimensions":2,"items":[
                {"text_sha256":sha256(b"ccc"),"vector":[1.0,0.0]},
                {"text_sha256":sha256(b"bbb"),"vector":[0.8,0.6]},
                {"text_sha256":sha256(b"aaa"),"vector":[0.6,0.8]}
            ]}),
        )
        .unwrap();
    let result = f.engine.execute(json!({"operation":"search","matching":"description","corpora":["external"],"query":"synthetic tie","recipe_id":"tie-fixture","query_vector":[1.0,0.0],"candidate_limit":2,"limit":2})).unwrap();
    assert_eq!(
        result["items"]
            .as_array()
            .unwrap()
            .iter()
            .map(|v| v["source_id"].as_str().unwrap())
            .collect::<Vec<_>>(),
        vec!["second", "first"]
    );
}

#[test]
fn narrow_description_scope_probes_only_selected_sources_and_counts_exact_coverage() {
    let mut f = Fixture::new();
    let mut vectors = Vec::new();
    for index in 0..16 {
        let body = format!("description point probe {index}");
        ingest(&mut f.engine, source(&format!("probe-{index}"), &body));
        vectors.push(json!({"text_sha256":sha256(body.as_bytes()),"vector":[1.0,0.0]}));
    }
    f.engine.execute(json!({"operation":"put_embeddings","recipe_id":"point-probe","dimensions":2,"items":vectors})).unwrap();
    let result = f.engine.execute(json!({"operation":"search","matching":"description","corpora":["external"],"query":"narrow query","recipe_id":"point-probe","query_vector":[1.0,0.0],"source_ids":["probe-9"]})).unwrap();
    assert_eq!(result["items"].as_array().unwrap().len(), 1);
    assert_eq!(result["items"][0]["source_id"], "probe-9");
    assert_eq!(result["coverage"]["indexed_passages_in_selected_scope"], 1);
    assert_eq!(result["coverage"]["embedded_passages_in_selected_scope"], 1);
}
fn literal(engine: &mut Engine, query: &str) -> Value {
    engine
        .execute(
            json!({"operation":"search","matching":"literal","corpora":["external"],"query":query}),
        )
        .unwrap()
}

#[test]
fn literal_is_full_unicode_casefolded_substring_and_metacharacters_are_literal() {
    let mut f = Fixture::new();
    ingest(
        &mut f.engine,
        source("source1", "Straße ẞ and x≤y; a_b%[c] and quoted \"term\""),
    );
    assert_eq!(
        literal(&mut f.engine, "STRASSE")["items"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    assert_eq!(
        literal(&mut f.engine, "ss")["items"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    assert_eq!(
        literal(&mut f.engine, "a_b%[c]")["items"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    assert_eq!(
        literal(&mut f.engine, "\"term\"")["items"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    assert_eq!(
        literal(&mut f.engine, "x≤y")["items"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    assert!(
        literal(&mut f.engine, "not present")["items"]
            .as_array()
            .unwrap()
            .is_empty()
    );
}

#[test]
fn snapshots_retain_old_records_and_live_security_overrides_them() {
    let mut f = Fixture::new();
    let original = source("paper", "positive under exact hypothesis");
    let first = ingest(&mut f.engine, original.clone());
    let repeated = ingest(&mut f.engine, original);
    assert_eq!(first["generation"], repeated["generation"]);
    assert_eq!(repeated["unchanged"], true);
    let query = literal(&mut f.engine, "positive");
    let handle = query["items"][0]["handle"].clone();
    let snapshot = query["snapshot"].clone();
    let mut revised = source("paper", "positive with revised conditions");
    revised["version"] = json!("v2");
    ingest(&mut f.engine, revised);
    let old = f
        .engine
        .execute(json!({"operation":"read","handle":handle,"snapshot":snapshot}))
        .unwrap();
    assert_eq!(old["source"]["version"], "v1");
    assert!(
        old["passages"][0]["text"]
            .as_str()
            .unwrap()
            .contains("exact hypothesis")
    );
    let retained = literal(&mut f.engine, "positive");
    assert_eq!(retained["items"].as_array().unwrap().len(), 2);
    let current=f.engine.execute(json!({"operation":"search","matching":"literal","corpora":["external"],"query":"positive","revision_scope":"current"})).unwrap();
    assert_eq!(current["items"].as_array().unwrap().len(), 1);
    assert_eq!(current["items"][0]["source"]["version"], "v2");
    f.engine.execute(json!({"operation":"set_source_state","source_id":"paper","availability":"quarantined","notices":[]})).unwrap();
    assert_eq!(
        f.engine
            .execute(json!({"operation":"read","handle":handle,"snapshot":snapshot}))
            .unwrap_err()
            .code,
        "source_unavailable"
    );
    let oldquery=f.engine.execute(json!({"operation":"search","matching":"literal","corpora":["external"],"query":"positive","snapshot":snapshot})).unwrap();
    assert!(oldquery["items"].as_array().unwrap().is_empty());
}

#[test]
fn exact_read_expands_context_and_discloses_known_correction_without_substitution() {
    let mut f = Fixture::new();
    let mut original = source("book2e", "Assume absolute integrability.");
    original["passages"].as_array_mut().unwrap().push(json!({"passage_id":"p2","ordinal":2,"text":"Then the stated implication follows.","representation":"pdf_text","location":{"pdf_page":7}}));
    original["relations"] =
        json!([{"kind":"correction","target_source_id":"book2e-errata","impact":"not_assessed"}]);
    ingest(&mut f.engine, original);
    let query = literal(&mut f.engine, "implication");
    let result = f
        .engine
        .execute(json!({"operation":"read","handle":query["items"][0]["handle"],"before":1}))
        .unwrap();
    assert_eq!(result["passages"].as_array().unwrap().len(), 2);
    assert_eq!(
        result["known_notices"][0]["target_source_id"],
        "book2e-errata"
    );
    assert_eq!(result["source"]["version"], "v1");
    assert_eq!(result["completeness"], "selected_source_passages");
}

#[test]
fn internal_cut_and_current_membership_are_distinct_from_index_generation() {
    let mut f = Fixture::new();
    let mut internal = source("internal1", "an old useful obstruction");
    internal["corpus"] = json!("internal");
    internal["mission_id"] = json!("mission6");
    internal["source_commit"] = json!(3);
    internal["metadata"] =
        json!({"project_id":"project","root_identity":"root1","source_handle":"evidence:old@1"});
    ingest(&mut f.engine, internal);
    f.engine.execute(json!({"operation":"set_source_current","source_id":"internal1","project_commit":8,"current":false})).unwrap();
    let mut query = json!({"operation":"search","matching":"literal","corpora":["internal"],"mission_id":"mission6","project_id":"project","root_identity":"root1","project_commit_cut":7,"revision_scope":"current","query":"obstruction"});
    assert_eq!(
        f.engine.execute(query.clone()).unwrap()["items"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    query["project_commit_cut"] = json!(8);
    assert!(
        f.engine.execute(query.clone()).unwrap()["items"]
            .as_array()
            .unwrap()
            .is_empty()
    );
    query["revision_scope"] = json!("retained");
    assert_eq!(
        f.engine.execute(query.clone()).unwrap()["items"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    query["project_commit_cut"] = json!(2);
    assert!(
        f.engine.execute(query).unwrap()["items"]
            .as_array()
            .unwrap()
            .is_empty()
    );
}

#[test]
fn description_pipeline_reranks_vectors_and_exposes_partial_coverage() {
    let mut f = Fixture::new();
    let first = "A useful positivity mechanism";
    let second = "A finite numerical check";
    ingest(&mut f.engine, source("first", first));
    ingest(&mut f.engine, source("second", second));
    f.engine.execute(json!({"operation":"put_embeddings","recipe_id":"test-only-explicit-vectors","dimensions":4,"items":[{"text_sha256":sha256(first.as_bytes()),"vector":[0.9,0.1,-0.1,0.0]}]})).unwrap();
    let request = json!({"operation":"search","query":"a positive kernel argument","matching":"description","corpora":["external"],"recipe_id":"test-only-explicit-vectors","query_vector":[0.9,0.1,-0.1,0.0]});
    let result = f.engine.execute(request.clone()).unwrap();
    assert_eq!(result["items"][0]["source_id"], "first");
    assert_eq!(result["coverage"]["description_coverage"], "partial");
    assert_eq!(
        result["candidate_scope"]["procedure"],
        "binary_sign_candidates_exact_cosine_rerank"
    );
    let snapshot = result["snapshot"].clone();
    f.engine.execute(json!({"operation":"put_embeddings","recipe_id":"test-only-explicit-vectors","dimensions":4,"items":[{"text_sha256":sha256(second.as_bytes()),"vector":[-0.9,0.1,0.1,0.0]}]})).unwrap();
    let mut pinned = request.clone();
    pinned["snapshot"] = snapshot;
    assert_eq!(
        f.engine.execute(pinned).unwrap()["coverage"]["description_coverage"],
        "partial"
    );
    assert_eq!(
        f.engine.execute(request).unwrap()["coverage"]["description_coverage"],
        "all_indexed_passages"
    );
    let missing=f.engine.execute(json!({"operation":"search","query":"positive","matching":"combined","corpora":["external"],"recipe_id":"absent","query_vector":[1.0,0.0]})).unwrap_err();
    assert_eq!(missing.code, "semantic_index_unavailable");
}

#[test]
fn pagination_pins_source_snapshot_and_rejects_replaced_index_identity() {
    let mut f = Fixture::new();
    for n in 0..4 {
        ingest(
            &mut f.engine,
            source(&format!("s{n}"), "same mathematical phrase"),
        );
    }
    let first=f.engine.execute(json!({"operation":"search","query":"mathematical","matching":"literal","corpora":["external"],"limit":2})).unwrap();
    ingest(&mut f.engine, source("late", "same mathematical phrase"));
    let second=f.engine.execute(json!({"operation":"search","query":"mathematical","matching":"literal","corpora":["external"],"limit":2,"snapshot":first["snapshot"],"index_id":first["index_id"],"offset":first["next_offset"]})).unwrap();
    assert!(second["next_offset"].is_null());
    assert_eq!(second["items"].as_array().unwrap().len(), 2);
    assert_ne!(first["items"][0]["handle"], second["items"][0]["handle"]);
    assert_eq!(
        f.engine
            .execute(json!({"operation":"status","index_id":"different"}))
            .unwrap_err()
            .code,
        "index_identity_mismatch"
    );
    assert_eq!(f.engine.execute(json!({"operation":"search","query":"mathematical","matching":"literal","corpora":["external"],"index_id":"different"})).unwrap_err().code,"index_identity_mismatch");
}

#[test]
fn read_only_owner_refuses_mutation_and_permissions_are_private() {
    let mut f = Fixture::new();
    ingest(&mut f.engine, source("source", "readable source"));
    let db = f.root.join("index.sqlite");
    assert_eq!(fs::metadata(&db).unwrap().permissions().mode() & 0o077, 0);
    let mut reader = Engine::open(&db, false).unwrap();
    assert_eq!(
        literal(&mut reader, "readable")["items"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    assert_eq!(reader.execute(json!({"operation":"set_source_state","source_id":"source","availability":"disposed","notices":[]})).unwrap_err().code,"read_only");
}

#[test]
fn coverage_and_internal_candidates_are_bound_to_project_mission_and_physical_root() {
    let mut f = Fixture::new();
    for (scope, project, root) in [
        ("ours", "p", "r1"),
        ("other-project", "other", "r1"),
        ("other-root", "p", "r2"),
    ] {
        f.engine.execute(json!({"operation":"set_coverage","scope":scope,"coverage":{"corpus":"internal","project_id":project,"mission_id":"m","root_identity":root,"indexed_project_commit":5}})).unwrap();
        let mut source = source(scope, "same mathematical phrase");
        source["corpus"] = json!("internal");
        source["mission_id"] = json!("m");
        source["source_commit"] = json!(1);
        source["metadata"] =
            json!({"project_id":project,"root_identity":root,"source_handle":"evidence:exact@1"});
        ingest(&mut f.engine, source);
    }
    f.engine.execute(json!({"operation":"set_coverage","scope":"library","coverage":{"corpus":"external","original_sources_completed":7}})).unwrap();
    let status = f
        .engine
        .execute(
            json!({"operation":"status","project_id":"p","mission_id":"m","root_identity":"r1"}),
        )
        .unwrap();
    assert_eq!(status["coverage"].as_array().unwrap().len(), 2);
    assert!(status["coverage"].as_array().unwrap().iter().all(
        |v| v["corpus"] == "external" || (v["project_id"] == "p" && v["root_identity"] == "r1")
    ));
    let unbound = f.engine.execute(json!({"operation":"status"})).unwrap();
    assert_eq!(unbound["coverage"].as_array().unwrap().len(), 1);
    let result=f.engine.execute(json!({"operation":"search","matching":"literal","query":"mathematical","corpora":["internal"],"project_id":"p","mission_id":"m","root_identity":"r1","project_commit_cut":5})).unwrap();
    assert_eq!(result["items"].as_array().unwrap().len(), 1);
    assert_eq!(result["items"][0]["source_id"], "ours");
    assert_eq!(
        result["coverage"]["declared_inputs"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    assert_eq!(
        result["coverage"]["declared_inputs"][0]["indexed_project_commit"],
        5
    );
    assert_eq!(result["coverage"]["indexed_passages_in_selected_scope"], 1);
}

#[test]
fn later_quarantine_does_not_shift_continuation_past_unrelated_sources() {
    let mut f = Fixture::new();
    for n in 0..3 {
        ingest(
            &mut f.engine,
            source(&format!("source-{n}"), "shared phrase"),
        );
    }
    let first=f.engine.execute(json!({"operation":"search","matching":"literal","query":"shared","corpora":["external"],"limit":1})).unwrap();
    f.engine.execute(json!({"operation":"set_source_state","source_id":"source-0","availability":"quarantined","notices":[]})).unwrap();
    let second=f.engine.execute(json!({"operation":"search","matching":"literal","query":"shared","corpora":["external"],"limit":1,"snapshot":first["snapshot"],"index_id":first["index_id"],"offset":first["next_offset"]})).unwrap();
    assert_eq!(second["items"][0]["source_id"], "source-1");
    assert_eq!(second["next_offset"], 2);
}
