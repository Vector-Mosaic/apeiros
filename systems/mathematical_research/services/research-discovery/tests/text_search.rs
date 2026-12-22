use rh_research_discovery::{Engine, sha256};
use serde_json::{Value, json};
use std::fs;
use std::os::unix::fs::DirBuilderExt;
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
            "rh-text-test-{}-{}",
            std::process::id(),
            SEQUENCE.fetch_add(1, Ordering::Relaxed)
        ));
        fs::DirBuilder::new().mode(0o700).create(&root).unwrap();
        let engine = Engine::open(&root.join("index.sqlite"), true).unwrap();
        Self { root, engine }
    }
    fn ingest(&mut self, value: Value) -> Value {
        self.engine
            .execute(json!({"operation":"ingest_source","source":value}))
            .unwrap()
    }
    fn search(&mut self, query: &str) -> Value {
        self.engine
            .execute(json!({"operation":"search","corpora":["external"],"query":query}))
            .unwrap()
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
fn ids(value: &Value) -> Vec<&str> {
    value["items"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v["source_id"].as_str().unwrap())
        .collect()
}

#[test]
fn repeated_lookups_keep_project_cut_and_rank_the_first_folded_occurrence() {
    let mut f = Fixture::new();
    for (id, root, commit, body) in [
        ("first", "a", 1, "π Straße Straße"),
        ("other", "b", 2, "STRASSE"),
        ("excluded", "a", 3, "Straße skip"),
        ("last", "a", 4, "Straße"),
        ("future", "a", 5, "STRASSE"),
    ] {
        let mut item = source(id, body);
        item["corpus"] = json!("internal");
        item["mission_id"] = json!("m");
        item["source_commit"] = json!(commit);
        item["metadata"] = json!({
            "project_id":"p","root_identity":root,"source_handle":format!("evidence:{id}@1")
        });
        f.ingest(item);
    }
    for (query, span, start) in [("Straße STRASSE", 7, 3), ("ß ss", 2, 7)] {
        let request = json!({
            "operation":"search","query":query,"corpora":["internal"],
            "project_id":"p","mission_id":"m","root_identity":"a","project_commit_cut":4,
            "source_ids":["first","other","excluded","last","future"],"exclude":["skip"],
            "revision_scope":"current","limit":1
        });
        let page = f.engine.execute(request.clone()).unwrap();
        assert_eq!(ids(&page), vec!["last"]);
        assert_eq!(page["coverage"]["matched_passages_in_selected_scope"], 2);
        assert_eq!(page["next_offset"], 1);
        let mut next = request;
        for field in ["snapshot", "index_id"] {
            next[field] = page[field].clone();
        }
        next["offset"] = page["next_offset"].clone();
        let page = f.engine.execute(next).unwrap();
        assert_eq!(ids(&page), vec!["first"]);
        let basis = &page["items"][0]["match_basis"][0];
        assert_eq!(basis["matched_clauses"], 1);
        assert_eq!(basis["minimum_covering_span_folded_utf8_bytes"], span);
        assert_eq!(basis["first_covering_span_folded_utf8_offset"], start);
        assert!(page["next_offset"].is_null());
    }
}

#[test]
fn default_text_needs_no_embedding_and_matches_all_terms_in_any_order() {
    let mut f = Fixture::new();
    f.ingest(source("reversed", "a measure is uniquely positive"));
    f.ingest(source("one", "a positive function"));
    let result = f.search("positive measure");
    assert_eq!(ids(&result), vec!["reversed"]);
    assert!(result["recipe_id"].is_null());
    assert_eq!(result["coverage"]["description_coverage"], "not_requested");
    assert!(result["coverage"]["indexed_passages_in_selected_scope"].is_null());
    assert_eq!(
        result["coverage"]["indexed_scope_count"],
        "not_counted_for_text_query"
    );
    assert_eq!(result["coverage"]["matched_passages_in_selected_scope"], 1);
    assert!(result["candidate_scope"]["candidate_limit"].is_null());
    let literal = f.engine.execute(json!({"operation":"search","corpora":["external"],"query":"positive measure","matching":"literal"})).unwrap();
    assert!(ids(&literal).is_empty());
    assert_eq!(literal["coverage"]["indexed_passages_in_selected_scope"], 2);
}

#[test]
fn lexical_ranking_uses_coverage_then_span_then_position_then_stable_id() {
    let mut f = Fixture::new();
    f.ingest(source("late", "prefix alpha beta"));
    f.ingest(source("wide", "alpha unrelated intervening words beta"));
    f.ingest(source("compact-first", "alpha beta"));
    f.ingest(source("partial", "alpha"));
    f.ingest(source("compact-second", "alpha beta"));
    let result = f.engine.execute(json!({"operation":"search","corpora":["external"],"query":"alpha beta alpha","text_mode":"any"})).unwrap();
    assert_eq!(
        ids(&result),
        vec!["compact-first", "compact-second", "late", "wide", "partial"]
    );
    assert_eq!(result["items"][0]["match_basis"][0]["total_clauses"], 2);
    assert_eq!(result["items"][4]["match_basis"][0]["matched_clauses"], 1);
}

#[test]
fn phrases_exclusions_and_casefolding_have_explicit_literal_meaning() {
    let mut f = Fixture::new();
    f.ingest(source("good", "Straße has a unique measure \\alpha"));
    f.ingest(source(
        "reordered",
        "unique positive measure STRASSE \\alpha",
    ));
    f.ingest(source(
        "excluded",
        "STRASSE has a unique measure counterexample \\alpha",
    ));
    let result = f.engine.execute(json!({"operation":"search","corpora":["external"],"query":"STRASSE \"unique measure\" \\alpha","exclude":["COUNTEREXAMPLE"]})).unwrap();
    assert_eq!(ids(&result), vec!["good"]);
    f.ingest(source("symbols", "a_b%[c] literal OR symbols \"quoted\""));
    assert_eq!(ids(&f.search(r#"a_b%[c] "\"quoted\"""#)), vec!["symbols"]);
}

#[test]
fn short_clauses_do_not_disappear_from_all_or_any_matching() {
    let mut f = Fixture::new();
    f.ingest(source("short", "x α"));
    f.ingest(source("long", "positive"));
    f.ingest(source("both", "positive x α"));
    assert_eq!(ids(&f.search("positive x")), vec!["both"]);
    let any = f.engine.execute(json!({"operation":"search","corpora":["external"],"query":"positive α","text_mode":"any"})).unwrap();
    let found = ids(&any);
    assert_eq!(found[0], "both");
    assert!(found.contains(&"short") && found.contains(&"long"));
    assert_eq!(
        any["candidate_scope"]["index"],
        "selected_text_scan_required_by_short_clauses"
    );
}

#[test]
fn bibliography_filters_use_explicit_metadata_and_never_infer_years() {
    let mut f = Fixture::new();
    let mut book = source("book", "positive measure representation");
    book["title"] = json!("Bernstein Functions: Theory and Applications");
    book["metadata"] = json!({"authors":["René L. Schilling","Zoran Vondraček"],"publication_year":2012,"doi":"10.1515/9783110269338","pdf_isbn":"9783110269338"});
    f.ingest(book);
    let mut paper = source("arxiv:2012.12345v2", "positive measure representation");
    paper["metadata"] = json!({"publication":{"authors":"['René L. Schilling']","paper_id":"2012.12345v2","last_updated":"2024-01-01"}});
    f.ingest(paper);
    let query = json!({"operation":"search","corpora":["external"],"query":"positive measure","bibliography":{"title":"BERNSTEIN","author":"VONDRAČEK","year_from":2010,"year_to":2015,"identifier":"9783110269338"}});
    assert_eq!(ids(&f.engine.execute(query).unwrap()), vec!["book"]);
    let query = json!({"operation":"search","corpora":["external"],"query":"positive measure","bibliography":{"author":"SCHILLING"}});
    assert_eq!(
        ids(&f.engine.execute(query).unwrap()),
        vec!["book", "arxiv:2012.12345v2"]
    );
    let query = json!({"operation":"search","corpora":["external"],"query":"positive measure","bibliography":{"year_from":1900,"year_to":2099}});
    assert_eq!(ids(&f.engine.execute(query).unwrap()), vec!["book"]);
    let query = json!({"operation":"search","corpora":["external"],"query":"positive measure","bibliography":{"identifier":"2012.12345"}});
    assert_eq!(
        ids(&f.engine.execute(query).unwrap()),
        vec!["arxiv:2012.12345v2"]
    );
}

#[test]
fn pinned_pagination_survives_append_and_new_source_revision_without_reordering() {
    let mut f = Fixture::new();
    for i in 0..5 {
        f.ingest(source(&format!("s{i}"), "positive measure"));
    }
    let query = json!({"operation":"search","corpora":["external"],"query":"positive measure","revision_scope":"current","limit":2});
    let first = f.engine.execute(query.clone()).unwrap();
    assert_eq!(ids(&first), vec!["s0", "s1"]);
    f.ingest(source("new", "positive measure"));
    let mut replacement = source("s2", "unrelated new revision");
    replacement["version"] = json!("v2");
    f.ingest(replacement);
    let mut next = query.clone();
    next["snapshot"] = first["snapshot"].clone();
    next["index_id"] = first["index_id"].clone();
    next["offset"] = first["next_offset"].clone();
    let second = f.engine.execute(next.clone()).unwrap();
    assert_eq!(ids(&second), vec!["s2", "s3"]);
    next["offset"] = second["next_offset"].clone();
    let third = f.engine.execute(next).unwrap();
    assert_eq!(ids(&third), vec!["s4"]);
    assert!(third["next_offset"].is_null());
    let mut current_query = query;
    current_query["limit"] = json!(20);
    let current = f.engine.execute(current_query).unwrap();
    assert_eq!(ids(&current), vec!["s0", "s1", "s3", "s4", "new"]);
}

#[test]
fn availability_rechecked_on_delivery_preserves_pinned_order_and_notices() {
    let mut f = Fixture::new();
    for i in 0..3 {
        f.ingest(source(&format!("s{i}"), "positive measure"));
    }
    let first = f.engine.execute(json!({"operation":"search","corpora":["external"],"query":"positive measure","limit":1})).unwrap();
    f.engine.execute(json!({"operation":"set_source_state","source_id":"s1","availability":"quarantined","notices":[]})).unwrap();
    let second = f.engine.execute(json!({"operation":"search","corpora":["external"],"query":"positive measure","limit":1,"snapshot":first["snapshot"],"index_id":first["index_id"],"offset":first["next_offset"]})).unwrap();
    assert!(ids(&second).is_empty());
    assert_eq!(second["next_offset"], 2);
    let third = f.engine.execute(json!({"operation":"search","corpora":["external"],"query":"positive measure","limit":1,"snapshot":first["snapshot"],"index_id":first["index_id"],"offset":second["next_offset"]})).unwrap();
    assert_eq!(ids(&third), vec!["s2"]);
}

#[test]
fn text_request_validation_rejects_ignored_or_ambiguous_controls() {
    let mut f = Fixture::new();
    for patch in [
        json!({"text_mode":"some"}),
        json!({"exclude":"word"}),
        json!({"exclude":[""]}),
        json!({"bibliography":{"unknown":"x"}}),
        json!({"bibliography":{"year_from":2020,"year_to":2010}}),
        json!({"bibliography":{"year_from":"2010"}}),
        json!({"matching":"literal","text_mode":"all"}),
    ] {
        let mut query = json!({"operation":"search","corpora":["external"],"query":"positive"});
        query
            .as_object_mut()
            .unwrap()
            .extend(patch.as_object().unwrap().clone());
        assert_eq!(f.engine.execute(query).unwrap_err().code, "invalid_request");
    }
    for query in ["\"open", "\"\"", "a\"b", "\"a\"b"] {
        assert_eq!(
            f.engine
                .execute(json!({"operation":"search","corpora":["external"],"query":query}))
                .unwrap_err()
                .code,
            "invalid_request"
        );
    }
}
