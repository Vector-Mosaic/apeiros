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
    fn execute(&self, request: Value) -> rh_research_discovery::Result<Value> {
        // Each thread owns its SQLite connection, as the real daemon does.
        let mut engine = Engine::open(&self.database, false)?;
        engine.use_shared_search_cache(self.cache.clone());
        engine.use_shared_embedding_process(self.runtime.clone(), self.identity.clone());
        engine.execute(request)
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
fn fragments_remain_exact_and_separate_source_revisions_do_not_collapse() {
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
    assert_eq!(result["items"].as_array().unwrap().len(), 2);
    assert_ne!(
        result["items"][0]["record_id"],
        result["items"][1]["record_id"]
    );
    assert_eq!(f.requests()[0]["texts"].as_array().unwrap().len(), 4);
    for hit in result["items"].as_array().unwrap() {
        assert_eq!(hit["passage"]["text"], "decisive second half");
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
        let cache = &result["timings"]["semantic_result_cache"];
        assert_eq!(cache["hit"], true);
        assert!(cache["entry_payload_bytes"].as_u64().unwrap() > 0);
        assert!(cache["retained_payload_bytes"].as_u64().unwrap() > 0);
    }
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
    let first = thread::spawn(move || first_reader.execute(runtime_query()));
    f.wait_for_reranker();
    let (started_tx, started_rx) = mpsc::channel();
    let second = thread::spawn(move || {
        started_tx.send(()).unwrap();
        reader.execute(runtime_query())
    });
    started_rx.recv_timeout(Duration::from_secs(5)).unwrap();
    drop(hold);
    let first = first.join().unwrap().unwrap();
    let second = second.join().unwrap().unwrap();
    assert_eq!(hit_handles(&first), hit_handles(&second));
    assert_eq!(first["snapshot"], second["snapshot"]);
    assert_eq!(f.calls("embed"), 1);
    assert_eq!(f.calls("rerank"), 1);
    assert_eq!(second["timings"]["semantic_result_cache"]["hit"], true);
}

#[test]
fn cached_page_does_not_wait_for_an_unrelated_numerical_request() {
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
    let cached_worker = thread::spawn(move || tx.send(reader.execute(cached_request)).unwrap());
    // This is a liveness assertion while the other computation is deliberately
    // blocked, not a machine-speed benchmark. Always release it before asserting.
    let observed = rx.recv_timeout(Duration::from_secs(5));
    drop(hold);
    let unrelated = other.join().unwrap().unwrap();
    cached_worker.join().unwrap();
    let observed = observed
        .expect("cached page waited for unrelated inference")
        .unwrap();
    assert_eq!(hit_handles(&observed), hit_handles(&cached));
    assert_eq!(observed["timings"]["semantic_result_cache"]["hit"], true);
    assert_eq!(unrelated["timings"]["semantic_result_cache"]["hit"], false);
    assert_eq!(f.calls("embed"), 2);
    assert_eq!(f.calls("rerank"), 2);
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
