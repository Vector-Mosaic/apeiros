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
fn external_headers_pin_passages_observe_current_security_and_project_only_identity() {
    let mut f = Fixture::new();
    let metadata = json!({
        "edition":"example", "untrusted":true, "scientific_authority":false,
        "archive_schema":"apeiros.scientific_edition.v1","project":"project.example",
        "mission":"mission.example","cut":200,"root":"0".repeat(64),
        "citation":"Published edition","projection":"test-projection","passage_count":1
    });
    let original = json!({"kind":"dataset","dataset_revision":"1".repeat(64),"archive":"data.zip"});
    let mut article = source("archive:example:1", "Never deliver this body as a header");
    article["metadata"] = metadata.clone();
    article["metadata"]["other"] = json!({"unrelated":"omitted"});
    article["original"] = original.clone();
    article["original"]["sha256"] = json!(sha256(b"original"));
    article["original"]["path"] = json!("unused/private/path");
    article["relations"] = json!([{"kind":"citation","target_source_id":"other"}]);
    let saved = ingest(&mut f.engine, article);
    let mut internal = source("private", "Private text");
    internal["corpus"] = json!("internal");
    internal["mission_id"] = json!("mission.example");
    internal["source_commit"] = json!(1);
    internal["metadata"] = json!({"source_handle":"private:1","project_id":"project.example"});
    let private = ingest(&mut f.engine, internal);
    let mut partial = source("partial", "Only one chapter");
    partial["availability"] = json!("partial");
    partial["metadata"]["citation"] = json!({"nested":"never part of the header"});
    let selected = ingest(&mut f.engine, partial);
    let later = ingest(&mut f.engine, source("newer", "Too late for this snapshot"));
    let handle = |r: &Value| format!("rd1:{}:p1", r["record_id"].as_str().unwrap());
    let first = handle(&saved);
    let handles = json!([
        first,
        handle(&private),
        handle(&later),
        format!("{first}-missing"),
        handle(&selected),
        format!("rd1:{}:p1", "a".repeat(64)),
        first
    ]);
    let query = json!({"operation":"external_source_headers","index_id":selected["index_id"],
                       "snapshot":selected["generation"],"handles":handles});
    let mut reader = Engine::open(&f.root.join("index.sqlite"), false).unwrap();
    let response = reader.execute(query.clone()).unwrap();
    assert_eq!(response["snapshot"], selected["generation"]);
    assert_eq!(response["index_id"], selected["index_id"]);
    let items = response["items"].as_array().unwrap();
    assert_eq!(items.len(), handles.as_array().unwrap().len());
    for (i, item) in items.iter().enumerate() {
        let expected = match i {
            0 | 6 => json!({"source_id":"archive:example:1","corpus":"external",
                             "metadata":metadata,"original":original}),
            4 => json!({"source_id":"partial","corpus":"external","metadata":{},"original":{}}),
            _ => Value::Null,
        };
        assert_eq!(item, &json!({"handle":handles[i],"source":expected}));
    }
    for state in ["quarantined", "unavailable", "disposed"] {
        f.engine
            .execute(
                json!({"operation":"set_source_state","source_id":"archive:example:1",
                                "availability":state,"notices":[]}),
            )
            .unwrap();
        let result = reader.execute(query.clone()).unwrap();
        assert_eq!(result["items"][0], json!({"handle":first,"source":null}));
        assert_eq!(result["items"][6], result["items"][0]);
        assert_eq!(result["items"][4], items[4]);
    }
}

#[test]
fn external_headers_require_the_exact_index_generation_and_handle_shape() {
    let mut f = Fixture::new();
    let reply = ingest(&mut f.engine, source("item", "One passage"));
    let base = json!({"operation":"external_source_headers","index_id":reply["index_id"],
                      "snapshot":reply["generation"],"handles":[]});
    assert_eq!(f.engine.execute(base.clone()).unwrap()["items"], json!([]));
    for key in ["index_id", "snapshot", "handles"] {
        let mut request = base.clone();
        request.as_object_mut().unwrap().remove(key);
        assert_eq!(
            f.engine.execute(request).unwrap_err().code,
            "invalid_request"
        );
    }
    for (key, value, code) in [
        ("index_id", json!("wrong"), "index_identity_mismatch"),
        ("snapshot", json!(20), "snapshot_unavailable"),
        ("snapshot", json!(-1), "snapshot_unavailable"),
        ("handles", json!(["rd1:r:p:extra"]), "invalid_handle"),
        ("handles", json!([42]), "invalid_handle"),
        ("handles", json!({}), "invalid_request"),
    ] {
        let mut request = base.clone();
        request[key] = value;
        assert_eq!(f.engine.execute(request).unwrap_err().code, code);
    }
}

#[test]
fn unenrolled_capture_identity_is_retrievable_and_can_later_be_enriched() {
    use flate2::{Compression, write::GzEncoder};
    use rh_research_discovery::{InternalRoot, SourceConfig};
    use std::io::Write;

    let mut f = Fixture::new();
    let mut compressed = GzEncoder::new(Vec::new(), Compression::default());
    compressed
        .write_all(b"An explicit identity for Mobius sums.\n")
        .unwrap();
    let bytes = compressed.finish().unwrap();
    let digest = sha256(&bytes);
    let capture = "capture-artifact:original#0";
    let original = json!({"sha256":digest,"relative_path":"body.tex.gz",
        "media_type":"application/gzip","container":"single_tex","locator":capture});
    let candidate = json!({"source_id":"capture-source","work_id":"capture-work","version":digest,
        "title":"Recorded source name","corpus":"internal","mission_id":"mission.1","source_commit":3,
        "availability":"partial","metadata":{"source_family":"capture_artifacts","project_id":"project.rh",
        "root_identity":"scientific-root","source_handle":capture,"capture_handle":capture},
        "original":original,"relations":[],"passages":[]});
    let config = SourceConfig {
        external_library_root: f.root.clone(),
        output_root: f.root.join("rendered"),
        internal_roots: vec![],
    };
    f.engine.set_source_config(config.clone()).unwrap();

    let response = f
        .engine
        .execute(json!({"operation":"prepare_original","source":candidate}))
        .unwrap();
    assert_eq!(response["preparation"], "identity_only_unenrolled_original");
    let partial = response["source"].clone();
    assert_eq!(partial["availability"], "partial");
    assert_eq!(partial["original"], original);
    assert_eq!(
        partial["passages"][0]["representation"],
        "bibliographic_metadata"
    );
    assert_eq!(partial["passages"][0]["text"], "Recorded source name");
    assert_eq!(
        partial["passages"][0]["location"]["capture_handle"],
        capture
    );
    let partial_record = ingest(&mut f.engine, partial.clone())["record_id"].clone();
    let find = |query| {
        json!({"operation":"search","matching":"literal","corpora":["internal"],
        "mission_id":"mission.1","project_id":"project.rh","root_identity":"scientific-root",
        "project_commit_cut":3,"revision_scope":"retained","query":query})
    };
    assert!(
        f.engine.execute(find("Mobius sums")).unwrap()["items"]
            .as_array()
            .unwrap()
            .is_empty()
    );
    let identity_hit = f.engine.execute(find("Recorded source name")).unwrap()["items"][0].clone();
    assert_eq!(
        identity_hit["source"]["metadata"]["capture_handle"],
        capture
    );
    assert_eq!(identity_hit["source"]["availability"], "partial");

    let manifest = json!({"operation":"prepare_original","source":partial,"ocr":false});
    f.engine
        .set_source_config(SourceConfig {
            internal_roots: vec![InternalRoot {
                project_id: "project.rh".into(),
                mission_id: "mission.1".into(),
                root_identity: "scientific-root".into(),
                root: f.root.clone(),
            }],
            ..config
        })
        .unwrap();
    // A bound original that fails verification is an error, never identity-only success.
    fs::write(f.root.join("body.tex.gz"), b"unverified").unwrap();
    assert_eq!(
        f.engine.execute(manifest.clone()).unwrap_err().code,
        "source_extraction_unavailable"
    );
    fs::write(f.root.join("body.tex.gz"), bytes).unwrap();
    let mut transferred = manifest.clone();
    transferred["source"]["metadata"]["source_binding"] = json!({"root_identity":"another-physical-store"});
    assert_eq!(
        f.engine.execute(transferred).unwrap_err().code,
        "source_root_unavailable"
    );
    let enriched = f.engine.execute(manifest).unwrap()["source"].clone();
    assert_eq!(enriched["original"], original);
    assert_eq!(enriched["metadata"]["source_handle"], capture);
    assert!(
        enriched["passages"]
            .as_array()
            .unwrap()
            .iter()
            .any(|p| p["text"].as_str().unwrap().contains("Mobius sums"))
    );
    assert_ne!(ingest(&mut f.engine, enriched)["record_id"], partial_record);
    assert_eq!(
        f.engine.execute(find("Mobius sums")).unwrap()["items"][0]["source"]["original"],
        original
    );
    assert_eq!(
        f.engine
            .execute(json!({"operation":"has_source","record_id":partial_record}))
            .unwrap()["present"],
        true
    );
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
    let timings = &result["timings"];
    assert!(timings["embedding"].is_null());
    assert_eq!(
        timings["semantic_candidates"]["strategy"],
        "packed_signature_scan"
    );
    assert_eq!(timings["semantic_candidates"]["scanned_rows"], 3);
    assert_eq!(timings["semantic_candidates"]["reranked_passages"], 2);
    for phase in [
        "source_eligibility_and_passage_count_seconds",
        "scan_strategy_estimate_seconds",
        "signature_scan_and_selection_seconds",
        "exact_vector_fetch_decode_seconds",
        "exact_cosine_scoring_seconds",
        "exact_order_seconds",
        "semantic_candidates_seconds",
    ] {
        let seconds = timings["semantic_candidates"][phase].as_f64().unwrap();
        assert!(seconds.is_finite() && seconds >= 0.0);
        assert!(seconds <= timings["engine_search_seconds"].as_f64().unwrap());
    }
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
    assert_eq!(
        result["timings"]["semantic_candidates"]["strategy"],
        "selected_source_point_probe"
    );
    assert_eq!(result["timings"]["semantic_candidates"]["scanned_rows"], 1);
}
fn literal(engine: &mut Engine, query: &str) -> Value {
    engine
        .execute(
            json!({"operation":"search","matching":"literal","corpora":["external"],"query":query}),
        )
        .unwrap()
}

#[test]
fn search_timings_distinguish_text_literal_and_runtime_embedding_without_query_text() {
    use rh_research_discovery::embeddings::EmbeddingConfig;
    let mut f = Fixture::new();
    let body = "private query body";
    ingest(&mut f.engine, source("timing-source", body));
    f.engine.execute(json!({"operation":"put_embeddings","recipe_id":"fixture-timings","dimensions":2,"items":[{"text_sha256":sha256(body.as_bytes()),"vector":[1.0,0.0]}]})).unwrap();
    let script = f.root.join("timings.py");
    fs::write(&script, r#"import json,sys
for line in sys.stdin:
 r=json.loads(line); n=len(r.get('texts',[])); o={'id':r['id'],'status':'ok','recipe_id':'fixture-timings','dimensions':2}
 if r['operation']=='embed': o.update(vectors=[[1.,0.] for _ in range(n)],truncated=[False]*n,token_counts=[3]*n,metrics={'input_tokens':3*n,'inference_seconds':0.01,'untrusted_text':'not a metric'})
 print(json.dumps(o),flush=True)
"#).unwrap();
    f.engine
        .set_embedding_process(EmbeddingConfig {
            argv: vec!["/usr/bin/python3".into(), script.to_str().unwrap().into()],
            cwd: f.root.to_str().unwrap().into(),
            recipe_id: "fixture-timings".into(),
            dimensions: 2,
            vector_encoding: Default::default(),
            reranker_recipe_id: None,
            rerank_candidates_per_pool: None,
        })
        .unwrap();
    for matching in ["text", "literal", "description", "combined"] {
        let result = f.engine.execute(json!({"operation":"search","matching":matching,"corpora":["external"],"query":body})).unwrap();
        assert_eq!(result["items"][0]["source_id"], "timing-source");
        let timings = &result["timings"];
        for phase in [
            "selection_seconds",
            "result_delivery_seconds",
            "coverage_seconds",
            "response_construction_seconds",
            "engine_search_seconds",
        ] {
            assert!(
                timings[phase]
                    .as_f64()
                    .is_some_and(|n| n.is_finite() && n >= 0.0)
            );
        }
        if matches!(matching, "description" | "combined") {
            assert_eq!(
                timings["embedding"]["runtime_metrics"]["inference_seconds"],
                0.01
            );
            assert_eq!(timings["embedding"]["token_counts"], json!([3]));
            assert!(
                timings["embedding"]["runtime_metrics"]
                    .get("untrusted_text")
                    .is_none()
            );
            assert!(
                timings["embedding"]["exchange_and_decode_seconds"]
                    .as_f64()
                    .unwrap()
                    <= timings["query_vector_preparation_seconds"]
                        .as_f64()
                        .unwrap()
            );
        } else {
            assert!(timings["embedding"].is_null());
            assert!(timings["semantic_candidates"].is_null());
            assert!(timings["query_vector_preparation_seconds"].is_null());
        }
        assert!(!timings.to_string().contains(body));
    }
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

#[test]
fn population_preserves_original_versions_but_skips_obsolete_extraction_and_internal_records() {
    use rh_research_discovery::sqlite::Db;
    let mut f = Fixture::new();
    let mut original = source("fixed-original", "old extraction");
    original["original"]["kind"] = json!("acquired_publication");
    original["original"]["sha256"] = json!(sha256(b"immutable original"));
    ingest(&mut f.engine, original.clone());
    original["passages"][0]["text"] = json!("corrected extraction");
    ingest(&mut f.engine, original.clone());
    original["original"]["sha256"] = json!(sha256(b"genuinely changed original"));
    original["passages"][0]["text"] = json!("different original contents");
    ingest(&mut f.engine, original);
    let mut dataset = source("dataset:revision:paper", "old table extraction");
    dataset["original"]["kind"] = json!("dataset");
    dataset["original"]["dataset_revision"] = json!("dataset-revision");
    ingest(&mut f.engine, dataset.clone());
    dataset["original"]["sha256"] = json!(sha256(b"other table same dataset revision"));
    dataset["passages"][0]["text"] = json!("current table extraction");
    ingest(&mut f.engine, dataset);
    let mut internal = source("capture-exact-version", "retained internal mathematics");
    internal["corpus"] = json!("internal");
    internal["mission_id"] = json!("mission");
    internal["source_commit"] = json!(1);
    internal["metadata"]["project_id"] = json!("project");
    internal["metadata"]["source_handle"] = json!("capture-artifact:fixture#0");
    ingest(&mut f.engine, internal);
    let state = f.engine.execute(json!({"operation":"status"})).unwrap();
    let prepare = json!({"operation":"population_prepare","population_id":"finite","recipe_id":"recipe","dimensions":2,"index_id":state["index_id"],"snapshot":state["snapshot"],"scope":"external_latest_representations","scan_batch_size":2});
    let first = f.engine.execute(prepare.clone()).unwrap();
    assert_eq!(first["phase"], "preparing");
    assert_eq!(first["scanned_passages"], 2);
    let mut engine = Engine::open(&f.root.join("index.sqlite"), true).unwrap();
    let complete = loop {
        let s = engine.execute(prepare.clone()).unwrap();
        if s["phase"] != "preparing" {
            break s;
        }
    };
    assert_eq!(complete["target_texts"], 3);
    assert_eq!(complete["eligible_passages"], 3);
    let db = Db::open(&f.root.join("index.sqlite"), false).unwrap();
    assert_eq!(db.scalar("SELECT COUNT(*) FROM passages", &[]).unwrap(), 6);
    assert_eq!(
        db.scalar("SELECT COUNT(*) FROM embedding_pending", &[])
            .unwrap(),
        0
    );
    assert_eq!(
        db.scalar(
            "SELECT COUNT(*) FROM embedding_population_items WHERE text_sha256=?",
            &[sha256(b"old extraction").into()]
        )
        .unwrap(),
        0
    );
    assert_eq!(
        db.scalar(
            "SELECT COUNT(*) FROM embedding_population_items WHERE text_sha256=?",
            &[sha256(b"corrected extraction").into()]
        )
        .unwrap(),
        1
    );
    let mut future = source("future", "new source after population cut");
    future["original"]["kind"] = json!("acquired_publication");
    ingest(&mut engine, future);
    assert_eq!(engine.execute(prepare.clone()).unwrap()["target_texts"], 3);
    let mut mismatch = prepare;
    mismatch["recipe_id"] = json!("other");
    assert_eq!(
        engine.execute(mismatch).unwrap_err().code,
        "population_binding_mismatch"
    );
    assert_eq!(
        db.scalar(
            "SELECT COUNT(*) FROM embedding_recipes WHERE recipe_id='other'",
            &[]
        )
        .unwrap(),
        0
    );
}

#[test]
fn population_reuses_exact_recipe_vectors_without_claiming_retained_coverage() {
    let mut f = Fixture::new();
    let mut s = source("one", "known text");
    s["original"]["kind"] = json!("acquired_publication");
    ingest(&mut f.engine, s);
    f.engine.execute(json!({"operation":"put_embeddings","recipe_id":"known","dimensions":2,"items":[{"text_sha256":sha256(b"known text"),"vector":[1.0,0.0]}]})).unwrap();
    let status = f.engine.execute(json!({"operation":"status"})).unwrap();
    let result=f.engine.execute(json!({"operation":"population_prepare","population_id":"cached","recipe_id":"known","dimensions":2,"snapshot":status["snapshot"],"scope":"external_latest_representations","scan_batch_size":10})).unwrap();
    assert_eq!(result["phase"], "complete");
    assert_eq!(result["completed_texts"], 1);
    let readonly = Engine::open(&f.root.join("index.sqlite"), false).unwrap();
    drop(readonly);
}

#[test]
fn population_batch_commits_vectors_and_counters_together_then_resumes() {
    use rh_research_discovery::embeddings::EmbeddingConfig;
    let mut f = Fixture::new();
    for (id, body) in [
        ("one", "first text"),
        ("two", "second text"),
        ("three", "third text"),
    ] {
        let mut s = source(id, body);
        s["original"]["kind"] = json!("acquired_publication");
        ingest(&mut f.engine, s);
    }
    let script = f.root.join("runtime.py");
    fs::write(&script,r#"import json,sys
for line in sys.stdin:
 r=json.loads(line); n=len(r.get('texts',[])); o={'id':r['id'],'status':'ok','recipe_id':'fixture-population','dimensions':2}
 if r['operation']=='embed': o.update(vectors=[[1.,0.] for _ in range(n)],truncated=[False]*n,token_counts=[3]*n,metrics={'input_tokens':3*n,'padded_tokens':3*n,'inference_seconds':0.01})
 print(json.dumps(o),flush=True)
"#).unwrap();
    let config = EmbeddingConfig {
        argv: vec!["/usr/bin/python3".into(), script.to_str().unwrap().into()],
        cwd: f.root.to_str().unwrap().into(),
        recipe_id: "fixture-population".into(),
        dimensions: 2,
        vector_encoding: Default::default(),
        reranker_recipe_id: None,
        rerank_candidates_per_pool: None,
    };
    f.engine.set_embedding_process(config.clone()).unwrap();
    let status = f.engine.execute(json!({"operation":"status"})).unwrap();
    let p=f.engine.execute(json!({"operation":"population_prepare","population_id":"batched","recipe_id":"fixture-population","dimensions":2,"snapshot":status["snapshot"],"scope":"external_latest_representations","scan_batch_size":10})).unwrap();
    assert_eq!(p["target_texts"], 3);
    let first = f
        .engine
        .execute(json!({"operation":"population_embed","population_id":"batched","batch_size":1}))
        .unwrap();
    assert_eq!(first["completed_texts"], 1);
    assert_eq!(first["remaining_texts"], 2);
    assert_eq!(first["metrics"]["padded_tokens"], 3);
    for phase in [
        "batch_selection_seconds",
        "embedding_exchange_seconds",
        "vector_preparation_seconds",
        "transaction_seconds",
    ] {
        assert!(
            first["engine_metrics"][phase]
                .as_f64()
                .is_some_and(|n| n.is_finite() && n >= 0.0)
        );
    }
    let mut resumed = Engine::open(&f.root.join("index.sqlite"), true).unwrap();
    resumed.set_embedding_process(config).unwrap();
    let second = resumed
        .execute(json!({"operation":"population_embed","population_id":"batched","batch_size":2}))
        .unwrap();
    assert_eq!(second["phase"], "complete");
    assert_eq!(second["completed_texts"], 3);
    let reader =
        rh_research_discovery::sqlite::Db::open(&f.root.join("index.sqlite"), false).unwrap();
    assert_eq!(
        reader
            .scalar(
                "SELECT COUNT(*) FROM vectors WHERE recipe_id='fixture-population'",
                &[]
            )
            .unwrap(),
        3
    );
    assert_eq!(reader.scalar("SELECT COUNT(*) FROM embedding_population_items WHERE population_id='batched' AND done=1",&[]).unwrap(),3);
    let again = resumed
        .execute(json!({"operation":"population_embed","population_id":"batched","batch_size":2}))
        .unwrap();
    assert_eq!(again["completed"], 0);
}
