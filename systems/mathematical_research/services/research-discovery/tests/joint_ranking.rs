//! Structural ranking/custody tests. The scripted scorer establishes no model
//! quality or GPU performance; those require the full staging qualification.
use rh_research_discovery::embeddings::{EmbeddingConfig, EmbeddingProcess, VectorEncoding};
use rh_research_discovery::{Engine, SearchCache, sha256};
use serde_json::{Value, json};
use std::fs;
use std::os::unix::fs::DirBuilderExt;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, mpsc};
use std::thread;
use std::time::{Duration, Instant};

static SEQUENCE: AtomicU64 = AtomicU64::new(0);
const RECIPE: &str = "joint-ranking-fixture";
struct Fixture {
    root: PathBuf,
    engine: Engine,
}
impl Fixture {
    fn new() -> Self {
        let root = std::env::temp_dir().join(format!(
            "rh-joint-ranking-{}-{}",
            std::process::id(),
            SEQUENCE.fetch_add(1, Ordering::Relaxed)
        ));
        fs::DirBuilder::new().mode(0o700).create(&root).unwrap();
        fs::write(root.join("runtime.py"),r#"import json,sys,time
from pathlib import Path
for line in sys.stdin:
 q=json.loads(line)
 r={'id':q['id'],'status':'ok','recipe_id':'joint-ranking-fixture','dimensions':2,'reranker_recipe_id':'f'*64}
 if q['operation'] in ('embed','rerank'):
  with open('operations.jsonl','a') as log: log.write(json.dumps({'operation':q['operation']})+'\n')
 if q['operation']=='embed':
  r.update(vectors=[[1.,0.] for t in q['texts']],token_counts=[len(t) for t in q['texts']],truncated=[False]*len(q['texts']),metrics={})
 if q['operation']=='rerank':
  with open('requests.jsonl','a') as log: log.write(json.dumps(q)+'\n')
  if Path('hold-rerank').exists():
   Path('rerank-entered').touch()
   deadline=time.monotonic()+15
   while Path('hold-rerank').exists():
    if time.monotonic()>deadline: raise RuntimeError('fixture latch expired')
    time.sleep(.005)
  if q.get('query')=='Long investigation': time.sleep(.015)
  if Path('fail-rerank').exists():
   r.update(status='error',error={'code':'embedding_pressure_deferred','message':'fixture capacity unavailable'})
   print(json.dumps(r),flush=True)
   continue
  r.update(scores=[0.95 if 'decisive' in t else 0.2 for t in q['texts']], token_counts=[len(t) for t in q['texts']],truncated=[False]*len(q['texts']),metrics={})
 print(json.dumps(r),flush=True)
"#).unwrap();
        let engine = Engine::open(&root.join("index.sqlite"), true).unwrap();
        let mut f = Self { root, engine };
        f.configure(1);
        f
    }
    fn configure(&mut self, n: usize) {
        self.engine
            .set_embedding_process(EmbeddingConfig {
                argv: vec![
                    "/usr/bin/python3".into(),
                    self.root.join("runtime.py").to_str().unwrap().into(),
                ],
                cwd: self.root.to_str().unwrap().into(),
                recipe_id: RECIPE.into(),
                dimensions: 2,
                vector_encoding: VectorEncoding::Json,
                reranker_recipe_id: Some("f".repeat(64)),
                rerank_candidates_per_pool: Some(n),
            })
            .unwrap();
    }
    fn ingest(&mut self, value: Value, vector: [f32; 2]) {
        let entries=value["passages"].as_array().unwrap().iter().map(|p|json!({"text_sha256":sha256(p["text"].as_str().unwrap().as_bytes()),"vector":vector})).collect::<Vec<_>>();
        self.engine
            .execute(json!({"operation":"ingest_source","source":value}))
            .unwrap();
        self.engine.execute(json!({"operation":"put_embeddings","recipe_id":RECIPE,"dimensions":2,"items":entries})).unwrap();
    }
    fn requests(&self) -> Vec<Value> {
        fs::read_to_string(self.root.join("requests.jsonl"))
            .unwrap_or_default()
            .lines()
            .map(|l| serde_json::from_str(l).unwrap())
            .collect()
    }
    fn calls(&self, operation: &str) -> usize {
        fs::read_to_string(self.root.join("operations.jsonl"))
            .unwrap_or_default()
            .lines()
            .filter(|line| serde_json::from_str::<Value>(line).unwrap()["operation"] == operation)
            .count()
    }
    fn collection(&mut self) {
        self.configure(8);
        for number in 0..4 {
            let id = format!("original-{number}");
            self.ingest(
                source(
                    &id,
                    "acquired_publication",
                    vec![passage(
                        "p",
                        0,
                        &format!("decisive result {number}"),
                        "source_text",
                        json!({}),
                    )],
                ),
                [1.0, 0.0],
            );
        }
    }
    fn reader(&self) -> Reader {
        Reader {
            database: self.root.join("index.sqlite"),
            cache: self.engine.shared_search_cache(),
            runtime: self.engine.shared_embedding_process(),
            identity: self.engine.embedding_identity(),
        }
    }
    fn hold_reranker(&self) -> RerankHold {
        let marker = self.root.join("hold-rerank");
        let _ = fs::remove_file(self.root.join("rerank-entered"));
        fs::write(&marker, b"fixture synchronization").unwrap();
        RerankHold(marker)
    }
    fn wait_for_reranker(&self) {
        let deadline = Instant::now() + Duration::from_secs(10);
        while !self.root.join("rerank-entered").exists() {
            assert!(
                Instant::now() < deadline,
                "scripted reranker did not reach its latch"
            );
            thread::sleep(Duration::from_millis(5));
        }
    }
}

#[derive(Clone)]
struct Reader {
    database: PathBuf,
    cache: Arc<SearchCache>,
    runtime: Option<Arc<Mutex<EmbeddingProcess>>>,
    identity: Option<Value>,
}
impl Reader {
    fn open(&self) -> rh_research_discovery::Result<Engine> {
        // Each thread owns its SQLite connection, as the real daemon does.
        let mut engine = Engine::open(&self.database, false)?;
        engine.use_shared_search_cache(self.cache.clone());
        engine.use_shared_embedding_process(self.runtime.clone(), self.identity.clone());
        Ok(engine)
    }
    fn execute(&self, request: Value) -> rh_research_discovery::Result<Value> {
        self.open()?.execute(request)
    }
}
struct RerankHold(PathBuf);
impl Drop for RerankHold {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.0);
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.root);
    }
}
fn passage(id: &str, ordinal: i64, body: &str, representation: &str, location: Value) -> Value {
    json!({"passage_id":id,"ordinal":ordinal,"text":body,"representation":representation,"location":location,"extraction_recipe":"test","qualifications":[]})
}
fn source(id: &str, kind: &str, passages: Vec<Value>) -> Value {
    json!({"source_id":id,"work_id":id,"version":"v1","title":id,"corpus":"external","original":{"kind":kind,"sha256":sha256(id.as_bytes()),"media_type":"text/plain","locator":"fixture"},"availability":"available","qualifications":[],"relations":[],"metadata":{},"passages":passages})
}
fn query() -> Value {
    json!({"operation":"search","matching":"description","corpora":["external"],"query":"Find the mathematical mechanism","recipe_id":RECIPE,"query_vector":[1.0,0.0],"candidate_limit":2,"limit":20})
}
fn runtime_query() -> Value {
    let mut request = query();
    request.as_object_mut().unwrap().remove("query_vector");
    request["candidate_limit"] = json!(8);
    request
}
fn pinned(mut request: Value, response: &Value) -> Value {
    for key in ["index_id", "snapshot", "recipe_id", "ranking_profile"] {
        request[key] = response[key].clone();
    }
    request
}
fn hit_handles(response: &Value) -> Vec<Value> {
    response["items"]
        .as_array()
        .unwrap()
        .iter()
        .map(|item| item["handle"].clone())
        .collect()
}

#[test]
fn provenance_pools_preserve_originals_and_group_exact_theorem_representations() {
    let mut f = Fixture::new();
    f.ingest(
        source(
            "dataset",
            "dataset",
            vec![
                passage(
                    "statement-1",
                    0,
                    "A conditional statement",
                    "theorem_statement",
                    json!({"theorem_id":"one"}),
                ),
                passage(
                    "slogan-1",
                    1,
                    "A broad generated description",
                    "generated_description",
                    json!({"theorem_id":"one"}),
                ),
            ],
        ),
        [1.0, 0.0],
    );
    f.ingest(
        source(
            "original",
            "acquired_publication",
            vec![passage(
                "p",
                0,
                "The decisive mechanism",
                "pdf_text",
                json!({"page":2}),
            )],
        ),
        [0.6, 0.8],
    );
    f.ingest(
        source(
            "other-external",
            "other",
            vec![passage(
                "p",
                0,
                "Independent source",
                "source_text",
                json!({}),
            )],
        ),
        [0.8, 0.6],
    );
    let mut old = query();
    old["ranking_profile"] = json!("legacy_cosine_v1");
    let baseline = f.engine.execute(old).unwrap();
    assert_eq!(baseline["items"].as_array().unwrap().len(), 2);
    assert!(
        baseline["items"]
            .as_array()
            .unwrap()
            .iter()
            .all(|h| h["source_id"] == "dataset")
    );
    assert!(f.requests().is_empty());
    let strong = f.engine.execute(query()).unwrap();
    assert_eq!(strong["items"].as_array().unwrap().len(), 3);
    assert_eq!(strong["items"][0]["source_id"], "original");
    let dataset = strong["items"]
        .as_array()
        .unwrap()
        .iter()
        .find(|h| h["source_id"] == "dataset")
        .unwrap();
    assert_eq!(dataset["passage"]["representation"], "theorem_statement");
    assert_eq!(
        dataset["match_basis"][1]["representations"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
    let documents = f.requests()[0]["texts"].as_array().unwrap().clone();
    assert_eq!(documents.len(), 3);
    assert!(documents.iter().any(|v| {
        v.as_str().unwrap().contains("A conditional statement")
            && v.as_str()
                .unwrap()
                .contains("A broad generated description")
    }));
    assert_eq!(
        strong["ranking_profile"],
        strong["candidate_scope"]["ranking_profile"]
    );
    assert_eq!(
        strong["timings"]["joint_ranking"]["pools"][1]["joint_ranked_items"],
        1
    );
}

#[test]
fn profile_changes_reject_before_inference_and_text_stays_independent() {
    let mut f = Fixture::new();
    f.ingest(
        source(
            "original",
            "acquired_publication",
            vec![passage("p", 0, "decisive proof", "source_text", json!({}))],
        ),
        [1.0, 0.0],
    );
    let before = f.engine.execute(query()).unwrap();
    let mut pinned = query();
    pinned["ranking_profile"] = before["ranking_profile"].clone();
    pinned["snapshot"] = before["snapshot"].clone();
    f.configure(2);
    assert_eq!(
        f.engine.execute(pinned).unwrap_err().code,
        "ranking_profile_mismatch"
    );
    assert_eq!(f.requests().len(), 1);
    let mut old = query();
    old["ranking_profile"] = Value::Null;
    assert_eq!(
        f.engine.execute(old).unwrap()["ranking_profile"],
        "legacy_cosine_v1"
    );
    let text=f.engine.execute(json!({"operation":"search","matching":"text","corpora":["external"],"query":"decisive"})).unwrap();
    assert_eq!(text["items"].as_array().unwrap().len(), 1);
    assert!(text["ranking_profile"].is_null());
    assert_eq!(f.requests().len(), 1);
}

#[test]
fn fragments_remain_exact_and_grouped_source_revisions_remain_individually_readable() {
    let mut f = Fixture::new();
    f.configure(8);
    let pieces = vec![
        passage(
            "statement-fragment-1",
            0,
            "First half",
            "theorem_statement",
            json!({"theorem_id":"same","record_passage_id":"statement","fragment_count":2,"fragment_index":0}),
        ),
        passage(
            "statement-fragment-2",
            1,
            "decisive second half",
            "theorem_statement",
            json!({"theorem_id":"same","record_passage_id":"statement","fragment_count":2,"fragment_index":1}),
        ),
    ];
    f.ingest(source("paper", "dataset", pieces.clone()), [1.0, 0.0]);
    let mut newer = source("paper", "dataset", pieces);
    newer["version"] = json!("v2");
    f.ingest(newer, [1.0, 0.0]);
    let mut request = query();
    request["candidate_limit"] = json!(8);
    let result = f.engine.execute(request).unwrap();
    assert_eq!(result["items"].as_array().unwrap().len(), 1);
    let leader = &result["items"][0];
    assert_eq!(leader["source_work_group"]["matched_units"], 2);
    let mut members = vec![leader.clone()];
    members.extend(leader["work_matches"].as_array().unwrap().iter().cloned());
    assert_ne!(members[0]["record_id"], members[1]["record_id"]);
    // Exact revisions share a presentation group, not a mathematical identity.
    // Identical complete model inputs need scoring once for each fragment.
    assert_eq!(f.requests()[0]["texts"].as_array().unwrap().len(), 2);
    for hit in &members {
        let exact = f.engine.execute(hit["read"].clone()).unwrap();
        assert_eq!(exact["passage"]["text"], "decisive second half");
        assert_eq!(
            hit["match_basis"][1]["scored_representations"]
                .as_array()
                .unwrap()
                .len(),
            1
        );
        assert_eq!(
            hit["match_basis"][1]["scored_representations"][0]["handle"],
            hit["handle"]
        );
        assert_eq!(
            hit["match_basis"][1]["fragment_scoring"],
            "maximum_of_all_recorded_fragments"
        );
        assert_eq!(hit["match_basis"][1]["score"], 0.95);
        for r in hit["match_basis"][1]["representations"].as_array().unwrap() {
            let read = f
                .engine
                .execute(
                    json!({"operation":"read","handle":r["handle"],"snapshot":result["snapshot"]}),
                )
                .unwrap();
            assert_eq!(read["record_id"], hit["record_id"]);
        }
    }
}

fn internal_source(work: &str, revision: u64, body: &str) -> Value {
    let mut value = source(
        &format!("{work}-{revision}"),
        "semantic_owner",
        vec![passage(
            "p",
            0,
            body,
            "semantic_projection",
            json!({"field_path":"/treatments/0"}),
        )],
    );
    value["work_id"] = json!(work);
    value["title"] = json!(work);
    value["version"] = json!(revision.to_string());
    value["corpus"] = json!("internal");
    value["mission_id"] = json!("mission6");
    value["source_commit"] = json!(revision);
    value["metadata"] = json!({"project_id":"project","root_identity":"root1",
        "source_family":"contexts","source_handle":format!("context:{work}@{revision}")});
    value
}

fn internal_query() -> Value {
    let mut request = query();
    request["corpora"] = json!(["internal"]);
    request["mission_id"] = json!("mission6");
    request["project_id"] = json!("project");
    request["root_identity"] = json!("root1");
    request["project_commit_cut"] = json!(100);
    request
}

#[test]
fn occurrence_cache_reuses_only_grouping_across_vector_updates_and_reselects_cuts() {
    let mut f = Fixture::new();
    f.configure(8);
    let body = "decisive repeated statement";
    f.ingest(internal_source("shared", 1, body), [1.0, 0.0]);
    f.ingest(internal_source("shared", 2, body), [1.0, 0.0]);
    let pending = internal_source("other", 3, "independent work");
    f.engine
        .execute(json!({"operation":"ingest_source","source":pending}))
        .unwrap();
    let reader = f.reader();
    let first = reader.execute(internal_query()).unwrap();
    assert_eq!(first["timings"]["occurrence_cache"]["loaded_records"], 3);
    assert_eq!(first["items"].as_array().unwrap().len(), 1);
    assert_eq!(
        first["items"][0]["occurrences"].as_array().unwrap().len(),
        2
    );
    f.engine
        .execute(
            json!({"operation":"put_embeddings","recipe_id":RECIPE,"dimensions":2,
        "items":[{"text_sha256":sha256(b"independent work"),"vector":[0.6,0.8]}]}),
        )
        .unwrap();
    let later = reader.execute(internal_query()).unwrap();
    assert_ne!(first["snapshot"], later["snapshot"]);
    assert_eq!(later["timings"]["semantic_result_cache"]["hit"], false);
    assert_eq!(
        later["timings"]["semantic_candidates"]["source_selection_reused_internal_records"],
        3
    );
    assert_eq!(later["timings"]["occurrence_cache"]["hit"], true);
    assert_eq!(later["timings"]["occurrence_cache"]["loaded_passages"], 0);
    assert_eq!(later["items"].as_array().unwrap().len(), 2);
    assert_eq!(later["coverage"]["embedded_passages_in_selected_scope"], 3);

    f.ingest(internal_source("shared", 4, body), [1.0, 0.0]);
    let extended = reader.execute(internal_query()).unwrap();
    assert_eq!(extended["timings"]["occurrence_cache"]["loaded_records"], 1);
    assert_eq!(extended["timings"]["occurrence_cache"]["reused_records"], 3);
    assert_eq!(extended["items"][0]["source_id"], "shared-4");
    assert_eq!(
        extended["items"][0]["occurrences"]
            .as_array()
            .unwrap()
            .len(),
        3
    );
    // A different question at the old snapshot cannot hit the result cache.
    let mut old = pinned(internal_query(), &first);
    old["query"] = json!("Revisit the old proof");
    let historical = reader.execute(old).unwrap();
    assert_eq!(
        historical["timings"]["occurrence_cache"]["loaded_records"],
        0
    );
    assert_eq!(historical["items"], first["items"]);
    let mut early = internal_query();
    early["project_commit_cut"] = json!(1);
    let one = reader.execute(early).unwrap();
    assert_eq!(one["items"][0]["source_id"], "shared-1");
    assert!(one["items"][0].get("occurrences").is_none());

    f.engine
        .execute(
            json!({"operation":"set_source_current","source_id":"shared-4",
        "project_commit":5,"current":false}),
        )
        .unwrap();
    let mut current = internal_query();
    current["revision_scope"] = json!("current");
    let corrected = reader.execute(current).unwrap();
    assert_eq!(corrected["items"][0]["source_id"], "shared-2");
    assert_eq!(
        corrected["items"][0]["occurrences"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
    assert_eq!(
        corrected["timings"]["occurrence_cache"]["loaded_records"],
        0
    );
    let retained = reader.execute(internal_query()).unwrap();
    assert_eq!(retained["items"][0]["source_id"], "shared-4");
}

#[test]
fn occurrence_cache_rechecks_exact_defects_and_recovers_skipped_passages() {
    let mut f = Fixture::new();
    let body = "decisive statement with a qualification";
    f.ingest(internal_source("shared", 1, body), [1.0, 0.0]);
    let other = internal_source("shared", 2, body);
    let record = sha256(&serde_json::to_vec(&other).unwrap());
    f.ingest(other, [1.0, 0.0]);
    let defect = json!({"kind":"derived_representation_defect","schema":"rh.source_fidelity_notice.v1",
        "record_id":record,"passage_id":"p","text_sha256":sha256(body.as_bytes()),
        "effect":"exclude_discovery","reason":"The second representation omits an assumption.",
        "evidence":["fixture"],"checked_by":"fixture","checked_at":"2026-12-29"});
    let state = |notices: Value| {
        json!({"operation":"set_source_state","source_id":"shared-2",
        "availability":"available","notices":notices})
    };
    f.engine.execute(state(json!([defect]))).unwrap();
    let first = f.reader().execute(internal_query()).unwrap();
    assert_eq!(first["items"][0]["source_id"], "shared-1");
    assert!(first["items"][0].get("occurrences").is_none());
    f.engine.execute(state(json!([]))).unwrap();
    let restored = f.reader().execute(internal_query()).unwrap();
    assert_eq!(
        restored["timings"]["semantic_candidates"]["source_selection_reused_internal_records"],
        1
    );
    assert_eq!(restored["timings"]["occurrence_cache"]["loaded_records"], 1);
    assert_eq!(restored["items"][0]["source_id"], "shared-2");
    assert_eq!(
        restored["items"][0]["occurrences"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
    f.engine.execute(state(json!([defect]))).unwrap();
    let hidden_again = f.reader().execute(internal_query()).unwrap();
    assert_eq!(
        hidden_again["timings"]["occurrence_cache"]["loaded_records"],
        0
    );
    assert_eq!(hidden_again["items"][0]["source_id"], "shared-1");
    assert!(hidden_again["items"][0].get("occurrences").is_none());
}

#[test]
fn distinct_concurrent_questions_share_one_cold_occurrence_load() {
    let mut f = Fixture::new();
    for revision in 1..=4 {
        f.ingest(five_fragment_unit(revision), [1.0, 0.0]);
    }
    let gate = Arc::new(std::sync::Barrier::new(6));
    let readers: Vec<_> = (0..6)
        .map(|index| {
            let reader = f.reader();
            let gate = gate.clone();
            thread::spawn(move || {
                gate.wait();
                let mut request = internal_query();
                request["query"] = json!(format!("Independent question {index}"));
                reader.execute(request).unwrap()
            })
        })
        .collect();
    let mut loaded = 0;
    for t in readers {
        let result = t.join().unwrap();
        assert_eq!(result["timings"]["semantic_result_cache"]["hit"], false);
        assert_eq!(
            result["items"][0]["occurrences"].as_array().unwrap().len(),
            4
        );
        loaded += result["timings"]["occurrence_cache"]["loaded_passages"]
            .as_u64()
            .unwrap();
    }
    assert_eq!(loaded, 20);
}

#[test]
fn occurrence_cache_keeps_physical_passage_ids_local_to_each_copy() {
    let mut a = Fixture::new();
    let mut b = Fixture::new();
    for n in [1, 2] {
        a.ingest(internal_source("shared", n, "decisive proof"), [1.0, 0.0]);
    }
    // Insert a foreign record first. The two selected records and even the
    // logical index id are identical, but their local row ids now differ.
    let mut foreign = internal_source("other", 1, "unrelated");
    foreign["metadata"]["root_identity"] = json!("different");
    b.ingest(foreign, [1.0, 0.0]);
    for n in [1, 2] {
        b.ingest(internal_source("shared", n, "decisive proof"), [1.0, 0.0]);
    }
    let first = a.reader().execute(internal_query()).unwrap();
    let db = rh_research_discovery::sqlite::Db::open(&b.root.join("index.sqlite"), true).unwrap();
    db.run(
        "UPDATE meta SET value=? WHERE key='index_id'",
        &[first["index_id"].as_str().unwrap().into()],
    )
    .unwrap();
    drop(db);
    let mut reader = b.reader();
    reader.cache = a.engine.shared_search_cache();
    let second = reader.execute(internal_query()).unwrap();
    assert_eq!(first["index_id"], second["index_id"]);
    assert_eq!(
        second["timings"]["semantic_candidates"]["source_selection_reused_internal_records"],
        0
    );
    assert_eq!(second["timings"]["occurrence_cache"]["loaded_records"], 2);
    assert_eq!(second["items"][0]["source_id"], "shared-2");
    assert_eq!(
        second["items"][0]["occurrences"].as_array().unwrap().len(),
        2
    );
    assert!(!second["items"].to_string().contains("unrelated"));
}

#[test]
fn repeated_internal_occurrences_leave_candidate_slots_for_distinct_mathematics() {
    let mut f = Fixture::new();
    f.configure(2);
    for revision in 1..=7 {
        f.ingest(
            internal_source("context", revision, "Repeated mathematical passage"),
            [1.0, 0.0],
        );
    }
    f.ingest(
        internal_source("other", 8, "A decisive different mechanism"),
        [0.6, 0.8],
    );
    let mut old = internal_query();
    old["ranking_profile"] = json!("legacy_cosine_v1");
    let baseline = f.engine.execute(old).unwrap();
    assert_eq!(baseline["items"].as_array().unwrap().len(), 2);
    assert!(
        baseline["items"]
            .as_array()
            .unwrap()
            .iter()
            .all(|item| item["source"]["work_id"] == "context")
    );

    let result = f.engine.execute(internal_query()).unwrap();
    assert_eq!(result["items"].as_array().unwrap().len(), 2);
    assert_eq!(result["items"][0]["source"]["work_id"], "other");
    let group = &result["items"][1];
    assert_eq!(group["source"]["version"], "7");
    assert_eq!(group["occurrences"].as_array().unwrap().len(), 7);
    assert_eq!(group["occurrence_group"]["visible_occurrences"], 7);
    for occurrence in group["occurrences"].as_array().unwrap() {
        assert!(occurrence["passage"].get("text").is_none());
        assert_eq!(
            occurrence["passage"]["text_sha256"],
            group["passage"]["text_sha256"]
        );
        let read = f.engine.execute(json!({"operation":"read","handle":occurrence["handle"],"snapshot":result["snapshot"]})).unwrap();
        assert_eq!(read["passage"]["text"], group["passage"]["text"]);
    }
    assert_eq!(f.requests()[0]["texts"].as_array().unwrap().len(), 2);
    assert_eq!(result["coverage"]["embedded_passages_in_selected_scope"], 8);
    let mut combined = internal_query();
    combined["matching"] = json!("combined");
    combined["query"] = json!("mathematical");
    let combined = f.engine.execute(combined).unwrap();
    assert_eq!(combined["items"].as_array().unwrap().len(), 2);
}

#[test]
fn cached_occurrences_recheck_each_source_and_keep_remaining_exact_versions() {
    let mut f = Fixture::new();
    f.configure(4);
    f.ingest(
        internal_source("context", 1, "decisive shared proof"),
        [1.0, 0.0],
    );
    f.ingest(
        internal_source("context", 2, "decisive shared proof"),
        [1.0, 0.0],
    );
    let first = f.engine.execute(internal_query()).unwrap();
    let hidden = first["items"][0]["handle"].as_str().unwrap().to_owned();
    f.engine.execute(json!({"operation":"set_source_state","source_id":"context-2","availability":"quarantined","notices":[]})).unwrap();
    f.engine.execute(json!({"operation":"set_source_state","source_id":"context-1","availability":"available","notices":[{"kind":"has_correction","target_source_id":"correction"}]})).unwrap();
    let next = f.engine.execute(pinned(internal_query(), &first)).unwrap();
    assert_eq!(f.calls("rerank"), 1);
    let hit = &next["items"][0];
    assert_eq!(hit["source"]["version"], "1");
    assert_eq!(hit["occurrences"].as_array().unwrap().len(), 1);
    assert_eq!(hit["known_notices"][0]["target_source_id"], "correction");
    assert!(!hit.to_string().contains(&hidden));
    assert_eq!(hit["occurrences"][0]["handle"], hit["handle"]);
}

#[test]
fn changed_qualifications_independent_works_and_cut_boundaries_remain_distinct() {
    let mut f = Fixture::new();
    f.configure(16);
    let body = "decisive result with a source qualification";
    f.ingest(internal_source("context", 1, body), [1.0, 0.0]);
    f.ingest(internal_source("context", 2, body), [1.0, 0.0]);
    let mut qualified = internal_source("context", 3, body);
    qualified["passages"][0]["qualifications"] = json!(["conditional on the stated bound"]);
    f.ingest(qualified, [1.0, 0.0]);
    f.ingest(internal_source("independent", 4, body), [1.0, 0.0]);
    f.ingest(
        internal_source("context", 5, "decisive changed hypothesis"),
        [1.0, 0.0],
    );
    f.ingest(internal_source("context", 20, body), [1.0, 0.0]);
    let mut foreign = internal_source("context", 6, body);
    foreign["metadata"]["root_identity"] = json!("other-root");
    f.ingest(foreign, [1.0, 0.0]);
    let mut request = internal_query();
    request["candidate_limit"] = json!(16);
    request["project_commit_cut"] = json!(6);
    let result = f.engine.execute(request.clone()).unwrap();
    assert_eq!(result["items"].as_array().unwrap().len(), 4);
    let grouped = result["items"]
        .as_array()
        .unwrap()
        .iter()
        .find(|item| item.get("occurrences").is_some())
        .unwrap();
    assert_eq!(grouped["occurrences"].as_array().unwrap().len(), 2);
    assert!(!result["items"].to_string().contains("other-root"));
    assert!(!result["items"].to_string().contains("context-20"));
    request["source_ids"] = json!(["context-1"]);
    let narrow = f.engine.execute(request).unwrap();
    assert_eq!(narrow["items"].as_array().unwrap().len(), 1);
    assert!(narrow["items"][0].get("occurrences").is_none());
}

#[test]
fn shared_fragments_do_not_hide_changed_complete_unit_hypotheses() {
    let mut f = Fixture::new();
    f.configure(8);
    for (revision, hypothesis) in [(1, "finite positive measure"), (2, "signed distribution")] {
        let mut source = internal_source("context", revision, "unused");
        let unit_digest = sha256(format!("{hypothesis}\ndecisive common implication").as_bytes());
        source["passages"] = json!([
            passage(
                "a",
                0,
                hypothesis,
                "semantic_projection",
                json!({"semantic_unit":0,"fragment_count":2,"fragment_index":0,"semantic_unit_sha256":unit_digest})
            ),
            passage(
                "b",
                1,
                "decisive common implication",
                "semantic_projection",
                json!({"semantic_unit":0,"fragment_count":2,"fragment_index":1,"semantic_unit_sha256":unit_digest})
            )
        ]);
        for passage in source["passages"].as_array_mut().unwrap() {
            passage["extraction_recipe"] = json!("core-authorized-semantic-units-v2");
        }
        f.ingest(source, [1.0, 0.0]);
    }
    let mut request = internal_query();
    request["candidate_limit"] = json!(8);
    let result = f.engine.execute(request).unwrap();
    assert_eq!(result["items"].as_array().unwrap().len(), 2);
    for hit in result["items"].as_array().unwrap() {
        assert_eq!(hit["passage"]["text"], "decisive common implication");
        assert!(hit.get("occurrences").is_none());
        assert_eq!(
            hit["match_basis"][1]["representations"]
                .as_array()
                .unwrap()
                .len(),
            2
        );
    }
    // Byte-identical scorer input can share computation even when its distinct
    // source-bound unit/hypotheses must remain separate scientific candidates.
    assert_eq!(f.requests()[0]["texts"].as_array().unwrap().len(), 3);
}

fn five_fragment_unit(revision: u64) -> Value {
    let mut source = internal_source("complete-unit", revision, "unused");
    let bodies = [
        "common statement",
        "common assumptions",
        "common construction",
        "common estimates",
        "common decisive conclusion",
    ];
    let digest = sha256(bodies.join("\n").as_bytes());
    source["passages"] = json!(
        bodies
            .iter()
            .enumerate()
            .map(|(index, body)| {
                let mut value = passage(
                    &format!("unit-0-part-{index}"),
                    index as i64,
                    body,
                    "canonical_record_projection",
                    json!({"semantic_unit":0,"semantic_unit_sha256":digest,
                "fragment_count":5,"fragment_index":index}),
                );
                value["extraction_recipe"] = json!("core-authorized-semantic-units-v2");
                value["qualifications"] =
                    json!(["fragment_of_complete_authored_unit_read_full_record_before_reliance"]);
                value
            })
            .collect::<Vec<_>>()
    );
    source
}

#[test]
fn complete_semantic_units_fill_shortlist_and_joint_slots_once_and_expand_all_fragments() {
    let mut f = Fixture::new();
    f.configure(2);
    f.ingest(five_fragment_unit(1), [1.0, 0.0]);
    f.ingest(
        internal_source("separate", 2, "another decisive mechanism"),
        [0.6, 0.8],
    );
    let mut legacy = internal_query();
    legacy["ranking_profile"] = json!("legacy_cosine_v1");
    let legacy = f.engine.execute(legacy).unwrap();
    assert_eq!(legacy["items"].as_array().unwrap().len(), 2);
    assert!(
        legacy["items"]
            .as_array()
            .unwrap()
            .iter()
            .all(|hit| hit["source"]["work_id"] == "complete-unit")
    );

    let request = internal_query();
    let result = f.engine.execute(request.clone()).unwrap();
    assert_eq!(result["items"].as_array().unwrap().len(), 2);
    let hit = &result["items"][0];
    assert_eq!(hit["passage"]["passage_id"], "unit-0-part-4");
    assert!(hit.get("occurrences").is_none());
    assert_eq!(result["items"][1]["source"]["work_id"], "separate");
    assert_eq!(
        hit["match_basis"][1]["representation_grouping"],
        "semantic_unit"
    );
    let representations = hit["match_basis"][1]["representations"].as_array().unwrap();
    assert_eq!(representations.len(), 5);
    for representation in representations {
        let read = f
            .engine
            .execute(json!({"operation":"read","handle":representation["handle"]}))
            .unwrap();
        assert_eq!(read["record_id"], hit["record_id"]);
        assert_eq!(
            representation["qualifications"],
            read["passage"]["qualifications"]
        );
    }
    assert_eq!(f.requests()[0]["texts"].as_array().unwrap().len(), 6);
    let mut combined = request;
    combined["matching"] = json!("combined");
    combined["query"] = json!("common");
    let combined = f.engine.execute(combined).unwrap();
    assert_eq!(combined["items"].as_array().unwrap().len(), 2);
    let literal = combined["items"][0]["match_basis"]
        .as_array()
        .unwrap()
        .iter()
        .find(|basis| basis["channel"] == "literal")
        .unwrap();
    let matched = f
        .engine
        .execute(json!({"operation":"read","handle":literal["matched_passage"]}))
        .unwrap();
    assert_eq!(matched["passage"]["passage_id"], "unit-0-part-0");
}

#[test]
fn exact_revision_occurrences_keep_their_own_complete_unit_fragment_handles() {
    let mut f = Fixture::new();
    f.configure(2);
    f.ingest(five_fragment_unit(1), [1.0, 0.0]);
    f.ingest(five_fragment_unit(2), [1.0, 0.0]);
    let result = f.engine.execute(internal_query()).unwrap();
    assert_eq!(result["items"].as_array().unwrap().len(), 1);
    let hit = &result["items"][0];
    assert_eq!(hit["passage"]["passage_id"], "unit-0-part-4");
    let occurrences = hit["occurrences"].as_array().unwrap();
    assert_eq!(occurrences.len(), 2);
    for occurrence in occurrences {
        let representations = occurrence["match_basis"][1]["representations"]
            .as_array()
            .unwrap();
        assert_eq!(representations.len(), 5);
        assert!(representations.iter().all(|item| {
            item["handle"]
                .as_str()
                .unwrap()
                .contains(occurrence["record_id"].as_str().unwrap())
        }));
        assert_eq!(
            occurrence["match_basis"][1]["scored_representations"][0]["handle"],
            occurrence["handle"]
        );
    }
    assert_eq!(f.requests()[0]["texts"].as_array().unwrap().len(), 5);
}

#[test]
fn complete_internal_extraction_supersedes_only_same_original_and_keeps_exact_old_reads() {
    let mut f = Fixture::new();
    let old = internal_source("context", 1, "decisive old serialized projection");
    f.ingest(old.clone(), [1.0, 0.0]);
    let first = f.engine.execute(internal_query()).unwrap();
    let old_handle = first["items"][0]["handle"].clone();
    let mut complete = old.clone();
    complete["metadata"]["discovery_extraction"] = json!({"recipe":"core-authorized-semantic-units-v2","complete":true,"source_projection_sha256":old["original"]["sha256"]});
    complete["passages"][0]["text"] = json!("decisive complete authored treatment");
    f.ingest(complete, [1.0, 0.0]);
    let mut partial = old.clone();
    partial["metadata"]["discovery_extraction"] = json!({"recipe":"core-authorized-semantic-units-v2","complete":false,"source_projection_sha256":old["original"]["sha256"]});
    partial["passages"][0]["text"] = json!("partial useful extraction");
    f.ingest(partial, [0.6, 0.8]);
    for scope in ["retained", "current"] {
        let mut request = internal_query();
        request["revision_scope"] = json!(scope);
        request["candidate_limit"] = json!(16);
        let result = f.engine.execute(request).unwrap();
        assert_eq!(result["coverage"]["indexed_passages_in_selected_scope"], 2);
        assert!(
            result["items"]
                .as_array()
                .unwrap()
                .iter()
                .any(|item| item["passage"]["text"] == "decisive complete authored treatment")
        );
        assert!(
            !result["items"]
                .as_array()
                .unwrap()
                .iter()
                .any(|item| item["handle"] == old_handle)
        );
    }
    let retained = f
        .engine
        .execute(json!({"operation":"read","handle":old_handle}))
        .unwrap();
    assert_eq!(retained["passage"]["text"], old["passages"][0]["text"]);
    let pinned = f.engine.execute(pinned(internal_query(), &first)).unwrap();
    assert_eq!(pinned["items"][0]["handle"], old_handle);
    // A claim of completeness cannot supersede a different exact original.
    let mut different = old.clone();
    different["original"]["sha256"] = json!(sha256(b"different original"));
    different["metadata"]["discovery_extraction"] = json!({"recipe":"core-authorized-semantic-units-v2","complete":true,"source_projection_sha256":different["original"]["sha256"]});
    different["passages"][0]["text"] = json!("different original projection");
    f.ingest(different, [0.8, 0.6]);
    let result = f.engine.execute(internal_query()).unwrap();
    assert_eq!(result["coverage"]["indexed_passages_in_selected_scope"], 3);
}

#[test]
fn pinned_candidates_do_not_disclose_a_newly_quarantined_source() {
    let mut f = Fixture::new();
    f.ingest(
        source(
            "original",
            "acquired_publication",
            vec![passage("p", 0, "decisive proof", "source_text", json!({}))],
        ),
        [1.0, 0.0],
    );
    let first = f.engine.execute(query()).unwrap();
    f.engine.execute(json!({"operation":"set_source_state","source_id":"original","availability":"quarantined","notices":[]})).unwrap();
    let mut pinned = query();
    pinned["snapshot"] = first["snapshot"].clone();
    pinned["ranking_profile"] = first["ranking_profile"].clone();
    let result = f.engine.execute(pinned).unwrap();
    assert!(result["items"].as_array().unwrap().is_empty());
    assert_eq!(f.requests().len(), 1);
}

#[test]
fn bound_continuation_reuses_embedding_and_ranking_with_changed_page_sizes() {
    let mut f = Fixture::new();
    f.collection();
    let mut request = runtime_query();
    request["limit"] = json!(1);
    let first = f.engine.execute(request.clone()).unwrap();
    assert_eq!(first["timings"]["semantic_result_cache"]["hit"], false);
    let mut continuation = pinned(request, &first);
    continuation["offset"] = first["next_offset"].clone();
    continuation["limit"] = json!(2);
    let second = f.engine.execute(continuation.clone()).unwrap();
    continuation["offset"] = second["next_offset"].clone();
    continuation["limit"] = json!(1);
    let third = f.engine.execute(continuation).unwrap();
    assert_eq!(first["items"][0]["source_id"], "original-0");
    assert_eq!(second["items"][0]["source_id"], "original-1");
    assert_eq!(second["items"][1]["source_id"], "original-2");
    assert_eq!(third["items"][0]["source_id"], "original-3");
    assert!(third["next_offset"].is_null());
    assert_eq!(f.calls("embed"), 1);
    assert_eq!(f.calls("rerank"), 1);
    for result in [&second, &third] {
        assert_eq!(result["snapshot"], first["snapshot"]);
        assert_eq!(result["ranking_profile"], first["ranking_profile"]);
        assert!(result["timings"]["productive_work_release_seconds"].is_null());
        let cache = &result["timings"]["semantic_result_cache"];
        assert_eq!(cache["hit"], true);
        assert!(cache["entry_payload_bytes"].as_u64().unwrap() > 0);
        assert!(cache["retained_payload_bytes"].as_u64().unwrap() > 0);
    }
    let t = &first["timings"];
    assert!(t["productive_work_release_seconds"].as_f64().unwrap() >= 0.0);
    let rank = &t["joint_ranking"];
    assert!(
        rank["runtime_mutex_wait_seconds"].as_f64().unwrap()
            <= rank["exchange_seconds"].as_f64().unwrap()
    );
}

#[test]
fn semantic_reuse_separates_queries_vectors_scopes_and_new_snapshots() {
    let mut f = Fixture::new();
    f.collection();
    let request = runtime_query();
    let first = f.engine.execute(request.clone()).unwrap();
    let pinned = pinned(request.clone(), &first);
    let mut changed_query = pinned.clone();
    changed_query["query"] = json!("A distinct mathematical mechanism");
    f.engine.execute(changed_query).unwrap();
    let mut changed_scope = pinned.clone();
    changed_scope["source_ids"] = json!(["original-0"]);
    assert_eq!(
        f.engine.execute(changed_scope).unwrap()["items"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    let mut supplied = pinned.clone();
    supplied["query_vector"] = json!([1.0, 0.0]);
    f.engine.execute(supplied.clone()).unwrap();
    supplied["query_vector"] = json!([0.0, 1.0]);
    f.engine.execute(supplied).unwrap();
    assert_eq!(f.calls("rerank"), 5);
    assert_eq!(f.calls("embed"), 3);
    f.ingest(
        source(
            "later",
            "acquired_publication",
            vec![passage(
                "p",
                0,
                "decisive later result",
                "source_text",
                json!({}),
            )],
        ),
        [1.0, 0.0],
    );
    let retained = f.engine.execute(pinned).unwrap();
    assert_eq!(retained["timings"]["semantic_result_cache"]["hit"], true);
    assert_eq!(hit_handles(&retained), hit_handles(&first));
    assert_eq!(f.calls("rerank"), 5);
    let newest = f.engine.execute(request).unwrap();
    assert_ne!(newest["snapshot"], first["snapshot"]);
    assert_eq!(newest["items"].as_array().unwrap().len(), 5);
    assert_eq!(f.calls("rerank"), 6);
}

#[test]
fn cached_order_keeps_offsets_but_rereads_security_and_correction_targets() {
    let mut f = Fixture::new();
    f.collection();
    let request = runtime_query();
    let first = f.engine.execute(request.clone()).unwrap();
    f.ingest(
        source(
            "later-correction",
            "acquired_publication",
            vec![passage(
                "correction",
                0,
                "Correction with exact conditions",
                "source_text",
                json!({}),
            )],
        ),
        [1.0, 0.0],
    );
    f.engine.execute(json!({"operation":"set_source_state","source_id":"original-1","availability":"available","notices":[{"kind":"correction","target_source_id":"later-correction","qualification":"Inspect its actual hypotheses"}]})).unwrap();
    f.engine.execute(json!({"operation":"set_source_state","source_id":"original-0","availability":"quarantined","notices":[]})).unwrap();
    let mut continued = pinned(request, &first);
    continued["limit"] = json!(1);
    let withheld = f.engine.execute(continued.clone()).unwrap();
    assert!(withheld["items"].as_array().unwrap().is_empty());
    assert_eq!(withheld["next_offset"], 1);
    continued["offset"] = withheld["next_offset"].clone();
    let next = f.engine.execute(continued).unwrap();
    assert_eq!(next["items"][0]["source_id"], "original-1");
    assert_eq!(next["next_offset"], 2);
    let notice = &next["items"][0]["known_notices"][0];
    assert_eq!(notice["target_source_id"], "later-correction");
    assert_eq!(notice["target_resolution"]["state"], "indexed");
    assert!(
        notice["target_resolution"]["read"]["snapshot"]
            .as_i64()
            .unwrap()
            > first["snapshot"].as_i64().unwrap()
    );
    assert_eq!(next["timings"]["semantic_result_cache"]["hit"], true);
    assert_eq!(f.calls("embed"), 1);
    assert_eq!(f.calls("rerank"), 1);
}

#[test]
fn shared_connections_reuse_one_computation_for_identical_searches() {
    let mut f = Fixture::new();
    f.collection();
    let hold = f.hold_reranker();
    let reader = f.reader();
    let first_reader = reader.clone();
    let (tx, rx) = mpsc::channel();
    let first = thread::spawn(move || {
        let mut unbound = runtime_query();
        unbound.as_object_mut().unwrap().remove("recipe_id");
        first_reader.open()?.execute_with_search_binding(
            unbound,
            Some(&mut |binding| {
                tx.send(binding).unwrap();
                Ok(())
            }),
        )
    });
    f.wait_for_reranker();
    // An adapter must be able to give a caller this binding while ranking
    // remains paused. Its independent resume must join the same computation.
    let binding = rx.try_recv().expect("binding must precede ranking");
    assert_eq!(binding["status"], "search_bound");
    assert_eq!(binding["recipe_id"], RECIPE);
    assert!(binding["ranking_profile"].is_string());
    let resume = pinned(runtime_query(), &binding);
    let (started_tx, started_rx) = mpsc::channel();
    let second = thread::spawn(move || {
        started_tx.send(()).unwrap();
        reader.execute(resume)
    });
    started_rx.recv_timeout(Duration::from_secs(5)).unwrap();
    drop(hold);
    let first = first.join().unwrap().unwrap();
    let second = second.join().unwrap().unwrap();
    assert!(rx.try_recv().is_err());
    for key in ["index_id", "snapshot", "recipe_id", "ranking_profile"] {
        assert_eq!(binding.get(key), first.get(key));
    }
    assert_eq!(hit_handles(&first), hit_handles(&second));
    assert_eq!(first["snapshot"], second["snapshot"]);
    assert_eq!(f.calls("embed"), 1);
    assert_eq!(f.calls("rerank"), 1);
    assert_eq!(second["timings"]["semantic_result_cache"]["hit"], true);
}

#[test]
fn cached_page_and_uncached_cpu_only_query_do_not_wait_for_unrelated_inference() {
    let mut f = Fixture::new();
    f.collection();
    let request = runtime_query();
    let cached = f.engine.execute(request.clone()).unwrap();
    let cached_request = pinned(request.clone(), &cached);
    let hold = f.hold_reranker();
    let reader = f.reader();
    let other_reader = reader.clone();
    let mut different = request;
    different["query"] = json!("Independent query holding the numerical process");
    let other = thread::spawn(move || other_reader.execute(different));
    f.wait_for_reranker();
    let (tx, rx) = mpsc::channel();
    let worker = thread::spawn(move || {
        let mut cpu_only = query();
        cpu_only["ranking_profile"] = Value::Null;
        tx.send((reader.execute(cached_request), reader.execute(cpu_only)))
            .unwrap()
    });
    // This is a liveness assertion while the other computation is deliberately
    // blocked, not a machine-speed benchmark. Always release it before asserting.
    let observed = rx.recv_timeout(Duration::from_secs(5));
    drop(hold);
    let unrelated = other.join().unwrap().unwrap();
    worker.join().unwrap();
    let (cached_result, cpu_result) =
        observed.expect("GPU-independent search waited for inference");
    let observed = cached_result.unwrap();
    let cpu_result = cpu_result.unwrap();
    assert!(!hit_handles(&cpu_result).is_empty());
    assert!(cpu_result["timings"]["semantic_result_cache"].is_null());
    assert!(cpu_result["timings"]["embedding"].is_null());
    assert!(cpu_result["timings"]["joint_ranking"].is_null());
    assert_eq!(hit_handles(&observed), hit_handles(&cached));
    assert_eq!(observed["timings"]["semantic_result_cache"]["hit"], true);
    assert_eq!(unrelated["timings"]["semantic_result_cache"]["hit"], false);
    assert_eq!(f.calls("embed"), 2);
    assert_eq!(f.calls("rerank"), 2);
}

#[test]
fn deep_rank_yields_to_a_preview_and_keeps_every_score_and_exact_continuation() {
    let mut f = Fixture::new();
    f.configure(16);
    let deep_ids: Vec<_> = (0..12).map(|i| format!("long-{i}")).collect();
    for id in deep_ids.iter().chain(std::iter::once(&"short".to_owned())) {
        let text = if id == "short" {
            "decisive short lemma".to_owned()
        } else {
            format!("{id} {} end-of-{id}!", "long proof ".repeat(5_000))
        };
        f.ingest(
            source(
                id,
                "acquired_publication",
                vec![passage("p", 0, &text, "source_text", json!({}))],
            ),
            [1.0, 0.0],
        );
    }
    let mut deep = query();
    deep["source_ids"] = json!(deep_ids);
    deep["candidate_limit"] = json!(16);
    deep["limit"] = json!(4);
    deep["query"] = json!("Long investigation");
    let mut short = query();
    short["source_ids"] = json!(["short"]);
    short["query"] = json!("Quick preview");
    let hold = f.hold_reranker();
    let reader = f.reader();
    let request = deep.clone();
    let long = thread::spawn(move || reader.execute(request));
    f.wait_for_reranker();
    let reader = f.reader();
    let (started, ready) = mpsc::channel();
    let small = thread::spawn(move || {
        let mut engine = reader.open().unwrap();
        started.send(()).unwrap();
        engine.execute(short)
    });
    ready.recv_timeout(Duration::from_secs(5)).unwrap();
    drop(hold);
    let preview = small.join().unwrap().unwrap();
    let result = long.join().unwrap().unwrap();
    let requests = f.requests();
    assert_eq!(requests.len(), deep_ids.len() + 1);
    let at = requests
        .iter()
        .position(|r| r["query"] == "Quick preview")
        .unwrap();
    assert!(at > 0 && at < deep_ids.len(), "preview served at {at}");
    assert_eq!(hit_handles(&preview).len(), 1);
    assert_eq!(
        result["timings"]["joint_ranking"]["scoring_turns"],
        deep_ids.len()
    );
    for id in &deep_ids {
        let end = format!("end-of-{id}!");
        let count = requests
            .iter()
            .filter(|r| {
                r["query"] == "Long investigation"
                    && r["texts"].as_array().unwrap().len() == 1
                    && r["texts"][0].as_str().unwrap().contains(&end)
            })
            .count();
        assert_eq!(count, 1, "coverage of {id}");
    }
    let mut next = pinned(deep, &result);
    next["offset"] = result["next_offset"].clone();
    let page = f.engine.execute(next).unwrap();
    assert_eq!(hit_handles(&page).len(), 4);
    assert!(
        hit_handles(&page)
            .iter()
            .all(|h| !hit_handles(&result).contains(h))
    );
    assert_eq!(page["timings"]["semantic_result_cache"]["hit"], true);
    assert_eq!(f.requests().len(), requests.len());
}

#[test]
fn failed_ranking_is_not_retained_as_success_or_a_permanent_failure() {
    let mut f = Fixture::new();
    f.collection();
    fs::write(f.root.join("fail-rerank"), b"fixture failure").unwrap();
    let error = f.engine.execute(runtime_query()).unwrap_err();
    assert_eq!(error.code, "embedding_pressure_deferred");
    fs::remove_file(f.root.join("fail-rerank")).unwrap();
    let recovered = f.engine.execute(runtime_query()).unwrap();
    assert_eq!(recovered["items"].as_array().unwrap().len(), 4);
    assert_eq!(recovered["timings"]["semantic_result_cache"]["hit"], false);
    assert_eq!(f.calls("rerank"), 2);
    let again = f
        .engine
        .execute(pinned(runtime_query(), &recovered))
        .unwrap();
    assert_eq!(again["timings"]["semantic_result_cache"]["hit"], true);
    assert_eq!(f.calls("rerank"), 2);
}

#[test]
fn zero_retention_recomputes_without_invalidating_the_bound_continuation() {
    let mut f = Fixture::new();
    f.collection();
    f.engine
        .use_shared_search_cache(Arc::new(SearchCache::with_semantic_retention_bytes(0)));
    let mut request = runtime_query();
    request["limit"] = json!(1);
    let first = f.engine.execute(request.clone()).unwrap();
    let mut next = pinned(request, &first);
    next["offset"] = first["next_offset"].clone();
    let second = f.engine.execute(next).unwrap();
    assert_eq!(second["items"][0]["source_id"], "original-1");
    assert_eq!(second["snapshot"], first["snapshot"]);
    assert_eq!(f.calls("rerank"), 2);
    let cache = &second["timings"]["semantic_result_cache"];
    assert_eq!(cache["hit"], false);
    assert_eq!(cache["retained_payload_bytes"], 0);
    assert_eq!(cache["retention_limit_bytes"], 0);
}

#[test]
fn canonical_records_keep_admission_when_history_fills_both_candidate_limits() {
    let mut f = Fixture::new(); // One joint-ranked item per provenance pool.
    for revision in 1..=3 {
        f.ingest(
            internal_source(
                "history",
                revision,
                &format!("Related history result {revision}"),
            ),
            [1.0, 0.0],
        );
    }
    let mut canonical = internal_source(
        "canonical-lemma",
        1,
        "decisive canonical mathematical conditions",
    );
    canonical["original"]["meaning"] =
        json!("exact_authenticated_canonical_record_not_mission_authored_state");
    canonical["metadata"]["source_family"] = json!("canonical.claims");
    canonical["metadata"]["canonical_record"] = json!({"family":"claims","identity":"lemma",
        "json_pointer":"/claims/0","authority_digest":"a".repeat(64)});
    f.ingest(canonical, [0.6, 0.8]);
    let mut request = internal_query();
    request["candidate_limit"] = json!(1);
    let mut legacy = request.clone();
    legacy["ranking_profile"] = json!("legacy_cosine_v1");
    let old = f.engine.execute(legacy).unwrap();
    assert_eq!(old["items"].as_array().unwrap().len(), 1);
    assert_eq!(old["items"][0]["source"]["work_id"], "history");

    let result = f.engine.execute(request.clone()).unwrap();
    assert_eq!(result["items"].as_array().unwrap().len(), 2);
    assert_eq!(result["items"][0]["source"]["work_id"], "canonical-lemma");
    assert_eq!(
        result["items"][0]["match_basis"][0]["pool"],
        "canonical_records"
    );
    assert_eq!(result["items"][1]["source"]["work_id"], "history");
    let pools = result["timings"]["joint_ranking"]["pools"]
        .as_array()
        .unwrap();
    for name in ["internal_research", "canonical_records"] {
        let pool = pools.iter().find(|p| p["pool"] == name).unwrap();
        assert_eq!(pool["joint_ranked_items"], 1);
    }
    assert_eq!(f.requests()[0]["texts"].as_array().unwrap().len(), 2);
    // Provenance admission does not bypass the caller's exact source narrowing.
    request["source_ids"] = json!(["history-1"]);
    let narrowed = f.engine.execute(request).unwrap();
    assert_eq!(narrowed["items"].as_array().unwrap().len(), 1);
    assert_eq!(narrowed["items"][0]["source_id"], "history-1");
}

const LINKED_RECIPE: &str = "core-authorized-linked-semantic-units-v3";

fn linked_internal_source(work: &str, revision: u64, condition: &str, split: bool) -> Value {
    let mut value = internal_source(work, revision, "unused");
    let context = json!({"owner_context":{"restrictions":[condition]}}).to_string();
    let entry =
        json!({"authored_entry":{"treatments":{"bridge":{"account":"A decisive local bound"}}}})
            .to_string();
    let context_digest = sha256(context.as_bytes());
    let mut passages = Vec::new();
    for (unit, role, body) in [(0, "owner_context", context), (1, "authored_entry", entry)] {
        let digest = sha256(body.as_bytes());
        // These ASCII fixture bodies permit a split through a JSON token. A
        // correct complete-unit read must join exact fragments, not parse each.
        let parts = if split {
            vec![&body[..body.len() / 2], &body[body.len() / 2..]]
        } else {
            vec![body.as_str()]
        };
        let mut offset = 0;
        for (fragment, text) in parts.iter().enumerate() {
            let mut location = json!({"json_pointer":if unit==0 {""} else {"/treatments/bridge"},
                "semantic_unit":unit,"semantic_unit_sha256":digest,"unit_role":role,
                "fragment_index":fragment,"fragment_count":parts.len(),
                "unit_utf8_start":offset,"unit_utf8_end":offset+text.len()});
            let mut qualifications = Vec::new();
            if split {
                qualifications
                    .push("fragment_of_complete_authored_unit_read_full_record_before_reliance");
            }
            if unit == 1 {
                location["owner_context_ref"] =
                    json!({"semantic_unit":0,"semantic_unit_sha256":context_digest});
                qualifications.push("linked_owner_context_required_before_mathematical_reliance");
            } else {
                qualifications.push("shared_owner_context_not_a_standalone_authored_result");
            }
            let mut p = passage(
                &format!("unit-{unit}-part-{fragment}"),
                passages.len() as i64,
                text,
                "semantic_owner_projection",
                location,
            );
            p["extraction_recipe"] = json!(LINKED_RECIPE);
            p["qualifications"] = json!(qualifications);
            passages.push(p);
            offset += text.len();
        }
    }
    value["metadata"]["discovery_extraction"] = json!({"recipe":LINKED_RECIPE,"complete":true,
        "source_projection_sha256":value["original"]["sha256"]});
    value["passages"] = json!(passages);
    value
}

#[test]
fn linked_entries_expose_all_exact_context_fragments_without_repeating_them_in_model_inputs() {
    let mut f = Fixture::new();
    f.configure(8);
    let original = linked_internal_source(
        "linked-context",
        1,
        "Only fixed degree; absolute integrability is required.",
        true,
    );
    f.ingest(original.clone(), [1.0, 0.0]);
    let mut request = internal_query();
    request["candidate_limit"] = json!(8);
    let result = f.engine.execute(request).unwrap();
    assert_eq!(result["items"].as_array().unwrap().len(), 2);
    let hit = result["items"]
        .as_array()
        .unwrap()
        .iter()
        .find(|item| item["passage"]["location"]["unit_role"] == "authored_entry")
        .unwrap();
    let contexts = hit["owner_context_reads"].as_array().unwrap();
    assert_eq!(contexts.len(), 2);
    let mut context = String::new();
    for (fragment, navigation) in contexts.iter().enumerate() {
        assert_eq!(navigation["location"]["fragment_index"], fragment);
        assert!(navigation.get("text").is_none());
        let read = f.engine.execute(navigation["read"].clone()).unwrap();
        assert_eq!(read["record_id"], hit["record_id"]);
        assert_eq!(read["source"]["original"], original["original"]);
        context.push_str(read["passage"]["text"].as_str().unwrap());
    }
    assert_eq!(
        sha256(context.as_bytes()),
        hit["passage"]["location"]["owner_context_ref"]["semantic_unit_sha256"]
    );
    assert_eq!(
        serde_json::from_str::<Value>(&context).unwrap()["owner_context"]["restrictions"][0],
        "Only fixed degree; absolute integrability is required."
    );
    let representations = hit["match_basis"][1]["representations"].as_array().unwrap();
    assert_eq!(representations.len(), 2);
    let mut entry = String::new();
    for representation in representations {
        let read = f
            .engine
            .execute(json!({"operation":"read","handle":representation["handle"]}))
            .unwrap();
        assert_eq!(read["owner_context_reads"], hit["owner_context_reads"]);
        entry.push_str(read["passage"]["text"].as_str().unwrap());
    }
    assert_eq!(
        serde_json::from_str::<Value>(&entry).unwrap()["authored_entry"]["treatments"]["bridge"]["account"],
        "A decisive local bound"
    );
    let documents = f.requests()[0]["texts"].as_array().unwrap().clone();
    assert_eq!(documents.len(), 4);
    for part in original["passages"].as_array().unwrap() {
        assert_eq!(
            documents
                .iter()
                .filter(|text| text
                    .as_str()
                    .unwrap()
                    .ends_with(part["text"].as_str().unwrap()))
                .count(),
            1
        );
    }
}

#[test]
fn linked_entries_fail_explicitly_when_enclosing_context_is_missing_or_incomplete() {
    for defect in [
        "missing_reference",
        "missing_context",
        "wrong_digest",
        "incomplete_fragments",
    ] {
        let mut f = Fixture::new();
        f.configure(8);
        let mut source =
            linked_internal_source("broken-context", 1, "Do not infer uniformity.", false);
        match defect {
            "missing_reference" => {
                source["passages"][1]["location"]
                    .as_object_mut()
                    .unwrap()
                    .remove("owner_context_ref");
            }
            "missing_context" => {
                source["passages"].as_array_mut().unwrap().remove(0);
            }
            "wrong_digest" => {
                source["passages"][1]["location"]["owner_context_ref"]["semantic_unit_sha256"] =
                    json!(sha256(b"another context"));
            }
            "incomplete_fragments" => {
                source["passages"][0]["location"]["fragment_count"] = json!(2);
            }
            _ => unreachable!(),
        }
        f.ingest(source, [1.0, 0.0]);
        let mut request = internal_query();
        request["candidate_limit"] = json!(8);
        assert_eq!(
            f.engine.execute(request).unwrap_err().code,
            "index_corrupt",
            "{defect}"
        );
    }
}

#[test]
fn equal_entries_reuse_computation_but_different_enclosing_conditions_keep_distinct_scope() {
    let mut f = Fixture::new();
    f.configure(8);
    for (revision, condition) in [
        (1, "Fixed degree only"),
        (2, "Uniform in degree"),
        (3, "Fixed degree only"),
    ] {
        f.ingest(
            linked_internal_source("context", revision, condition, false),
            [1.0, 0.0],
        );
    }
    let mut request = internal_query();
    request["candidate_limit"] = json!(8);
    let result = f.engine.execute(request).unwrap();
    let entries: Vec<_> = result["items"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|item| item["passage"]["location"]["unit_role"] == "authored_entry")
        .collect();
    assert_eq!(entries.len(), 2);
    assert_eq!(entries[0]["passage"]["text"], entries[1]["passage"]["text"]);
    assert_ne!(
        entries[0]["passage"]["location"]["owner_context_ref"],
        entries[1]["passage"]["location"]["owner_context_ref"]
    );
    let repeated = entries
        .iter()
        .find(|item| item.get("occurrences").is_some())
        .unwrap();
    assert_eq!(repeated["occurrences"].as_array().unwrap().len(), 2);
    for occurrence in repeated["occurrences"].as_array().unwrap() {
        let exact = f.engine.execute(occurrence["read"].clone()).unwrap();
        let owner = f
            .engine
            .execute(exact["owner_context_reads"][0]["read"].clone())
            .unwrap();
        assert_eq!(owner["record_id"], occurrence["record_id"]);
        assert!(
            owner["passage"]["text"]
                .as_str()
                .unwrap()
                .contains("Fixed degree only")
        );
    }
    // Two context texts plus one repeated entry text; this shares numerical
    // work without sharing the independent conditions needed for reliance.
    assert_eq!(f.requests()[0]["texts"].as_array().unwrap().len(), 3);
}

#[test]
fn external_work_paging_retains_distinct_members_and_never_infers_shared_work_identity() {
    let mut f = Fixture::new();
    f.configure(16);
    for (id, work, bodies) in [
        (
            "paper-primary",
            Some("recorded-work"),
            vec![
                "decisive first theorem",
                "A different theorem with a stronger hypothesis",
            ],
        ),
        (
            "paper-version",
            Some("recorded-work"),
            vec!["A corrected theorem with a restricted domain"],
        ),
        (
            "independent",
            Some("independent-work"),
            vec!["decisive first theorem"],
        ),
        (
            "case-distinct",
            Some("Recorded-Work"),
            vec!["decisive first theorem"],
        ),
        ("unidentified-a", None, vec!["decisive first theorem"]),
        ("unidentified-b", None, vec!["decisive first theorem"]),
    ] {
        let mut value = source(
            id,
            "acquired_publication",
            bodies
                .iter()
                .enumerate()
                .map(|(n, body)| {
                    passage(
                        &format!("theorem-{n}"),
                        n as i64,
                        body,
                        "source_text",
                        json!({"page":n+1}),
                    )
                })
                .collect(),
        );
        value["title"] = json!("The same bibliographic title");
        if let Some(work) = work {
            value["work_id"] = json!(work);
        } else {
            value.as_object_mut().unwrap().remove("work_id");
        }
        f.ingest(value, [1.0, 0.0]);
    }
    let mut request = query();
    request["candidate_limit"] = json!(16);
    request["limit"] = json!(1);
    let first = f.engine.execute(request.clone()).unwrap();
    assert_eq!(first["items"].as_array().unwrap().len(), 1);
    let group = &first["items"][0];
    assert_eq!(group["source_work_group"]["work_id"], "recorded-work");
    assert_eq!(group["source_work_group"]["matched_units"], 3);
    assert_eq!(group["work_matches"].as_array().unwrap().len(), 2);
    assert_eq!(first["next_offset"], 1);
    let mut members = vec![group.clone()];
    members.extend(group["work_matches"].as_array().unwrap().iter().cloned());
    let mut read_bodies = Vec::new();
    for (index, member) in members.iter().enumerate() {
        assert_eq!(member["read"]["snapshot"], first["snapshot"]);
        assert_eq!(member["read"]["index_id"], first["index_id"]);
        if index > 0 {
            assert!(member["passage"].get("text").is_none());
            assert_eq!(member["passage"]["text_omitted"], "read_exact_passage");
        }
        let read = f.engine.execute(member["read"].clone()).unwrap();
        assert_eq!(read["record_id"], member["record_id"]);
        assert_eq!(read["source"]["work_id"], "recorded-work");
        read_bodies.push(read["passage"]["text"].as_str().unwrap().to_owned());
    }
    read_bodies.sort();
    assert_eq!(
        read_bodies,
        vec![
            "A corrected theorem with a restricted domain",
            "A different theorem with a stronger hypothesis",
            "decisive first theorem"
        ]
    );
    let mut next = pinned(request, &first);
    next["offset"] = first["next_offset"].clone();
    next["limit"] = json!(20);
    let next = f.engine.execute(next).unwrap();
    assert_eq!(next["items"].as_array().unwrap().len(), 4);
    assert!(
        next["items"]
            .as_array()
            .unwrap()
            .iter()
            .all(|item| item.get("source_work_group").is_none())
    );
    assert!(next["next_offset"].is_null());
    assert_eq!(f.calls("rerank"), 1);
    assert_eq!(next["timings"]["semantic_result_cache"]["hit"], true);
}

#[test]
fn cached_work_group_promotes_a_visible_member_after_distinct_security_and_fidelity_changes() {
    let mut f = Fixture::new();
    f.configure(8);
    for (id, body) in [
        ("withheld", "decisive first result"),
        ("defective", "An extracted theorem with a lost hypothesis"),
        ("remaining", "A separately valid conditional result"),
    ] {
        let mut value = source(
            id,
            "acquired_publication",
            vec![passage("p", 0, body, "source_text", json!({}))],
        );
        value["work_id"] = json!("one-recorded-work");
        f.ingest(value, [1.0, 0.0]);
    }
    let mut request = query();
    request["candidate_limit"] = json!(8);
    let before = f.engine.execute(request.clone()).unwrap();
    let group = &before["items"][0];
    assert_eq!(group["source_id"], "withheld");
    assert_eq!(group["source_work_group"]["matched_units"], 3);
    let defective = group["work_matches"]
        .as_array()
        .unwrap()
        .iter()
        .find(|item| item["source_id"] == "defective")
        .unwrap();
    let defective_handle = defective["handle"].clone();
    let defect = json!({"kind":"derived_representation_defect","schema":"rh.source_fidelity_notice.v1",
        "record_id":defective["record_id"],"passage_id":"p",
        "text_sha256":sha256(b"An extracted theorem with a lost hypothesis"),"effect":"exclude_discovery",
        "reason":"An explicit source hypothesis is missing from the derived passage.",
        "evidence":["fixture exact original comparison"],"checked_by":"fixture","checked_at":"2026-11-17"});
    f.engine.execute(json!({"operation":"set_source_state","source_id":"withheld","availability":"quarantined","notices":[]})).unwrap();
    f.engine.execute(json!({"operation":"set_source_state","source_id":"defective","availability":"available","notices":[defect]})).unwrap();
    let after = f.engine.execute(pinned(request, &before)).unwrap();
    assert_eq!(after["timings"]["semantic_result_cache"]["hit"], true);
    assert_eq!(f.calls("rerank"), 1);
    assert_eq!(after["items"].as_array().unwrap().len(), 1);
    let remaining = &after["items"][0];
    assert_eq!(remaining["source_id"], "remaining");
    assert_eq!(remaining["source_work_group"]["matched_units"], 1);
    assert!(remaining["work_matches"].as_array().unwrap().is_empty());
    assert!(
        !remaining
            .to_string()
            .contains(group["handle"].as_str().unwrap())
    );
    assert!(
        !remaining
            .to_string()
            .contains(defective_handle.as_str().unwrap())
    );
    let selected = f.engine.execute(remaining["read"].clone()).unwrap();
    assert_eq!(
        selected["passage"]["text"],
        "A separately valid conditional result"
    );
    // The defect removes a discovery lead, not the exact retained evidence.
    let historical = f
        .engine
        .execute(
            json!({"operation":"read","handle":defective_handle,"snapshot":before["snapshot"]}),
        )
        .unwrap();
    assert_eq!(
        historical["passage"]["text"],
        "An extracted theorem with a lost hypothesis"
    );
    assert_eq!(
        historical["known_notices"][0]["kind"],
        "derived_representation_defect"
    );
}
