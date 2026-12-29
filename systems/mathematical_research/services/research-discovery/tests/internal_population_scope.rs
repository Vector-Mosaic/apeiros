use rh_research_discovery::embeddings::EmbeddingConfig;
use rh_research_discovery::population::{INTERNAL_SCOPE, PopulationPlan};
use rh_research_discovery::sqlite::Db;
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
            "rh-internal-population-{}-{}",
            std::process::id(),
            SEQUENCE.fetch_add(1, Ordering::Relaxed)
        ));
        fs::DirBuilder::new().mode(0o700).create(&root).unwrap();
        let engine = Engine::open(&root.join("index.sqlite"), true).unwrap();
        Self { root, engine }
    }
    fn ingest(&mut self, source: Value) -> Value {
        self.engine
            .execute(json!({"operation":"ingest_source","source":source}))
            .unwrap()
    }
    fn prepare(&mut self, id: &str, recipe: &str, scan_batch: i64) -> Value {
        let status = self.engine.execute(json!({"operation":"status"})).unwrap();
        json!({"operation":"population_prepare","population_id":id,
            "recipe_id":recipe,"dimensions":2,"index_id":status["index_id"],
            "snapshot":status["snapshot"],"scope":INTERNAL_SCOPE,
            "scan_batch_size":scan_batch})
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.root);
    }
}

fn internal(revision: i64, body: &str, complete: bool) -> Value {
    let original = sha256(format!("immutable scientific revision {revision}").as_bytes());
    json!({"source_id":format!("internal-revision-{revision}"),"work_id":"context:mathematics",
        "version":revision.to_string(),"title":"Scientific context","corpus":"internal",
        "mission_id":"mission","source_commit":revision,"availability":"available",
        "original":{"sha256":original,"media_type":"application/json","locator":"authorized projection"},
        "qualifications":[],"relations":[],
        "metadata":{"project_id":"project","root_identity":"root",
            "source_handle":format!("context:mathematics@{revision}"),
            "discovery_extraction":{"recipe":"core-authorized-semantic-units-v2",
                "complete":complete,"source_projection_sha256":original}},
        "passages":[{"passage_id":"p1","ordinal":1,"text":body,"representation":"source_text",
            "location":{"semantic_unit":"argument"},"extraction_recipe":"core-authorized-semantic-units-v2",
            "qualifications":[]}]})
}

fn target_texts(root: &std::path::Path, id: &str) -> Vec<String> {
    Db::open(&root.join("index.sqlite"), false).unwrap()
        .rows("SELECT p.text FROM embedding_population_items i JOIN passages p ON p.id=i.passage_id WHERE i.population_id=? ORDER BY p.text", &[id.into()])
        .unwrap().iter().map(|r| r[0].text().unwrap().to_owned()).collect()
}

#[test]
fn internal_population_resumes_exact_complete_extractions_and_preserves_scientific_revisions() {
    let mut f = Fixture::new();
    let mut legacy = internal(1, "obsolete JSON chunk", false);
    legacy["metadata"]
        .as_object_mut()
        .unwrap()
        .remove("discovery_extraction");
    let old = f.ingest(legacy);
    let old_handle = format!("rd1:{}:p1", old["record_id"].as_str().unwrap());
    f.ingest(internal(1, "first coherent extraction", true));
    f.ingest(internal(1, "corrected coherent extraction", true));
    // A later partial extraction cannot hide the complete retained unit.
    f.ingest(internal(1, "incomplete new projection", false));
    f.ingest(internal(2, "distinct scientific revision", true));
    let mut external = internal(3, "external source must remain out", true);
    external["corpus"] = json!("external");
    external["original"]["kind"] = json!("acquired_publication");
    f.ingest(external);
    let request = f.prepare("internal-fixed", "recipe", 2);
    let first = f.engine.execute(request.clone()).unwrap();
    assert_eq!(first["phase"], "preparing");
    assert_eq!(first["scanned_passages"], 2);
    // A newly ingested extraction after the selected snapshot cannot alter the run.
    f.ingest(internal(1, "future complete extraction", true));
    let mut resumed = Engine::open(&f.root.join("index.sqlite"), true).unwrap();
    let result = loop {
        let result = resumed.execute(request.clone()).unwrap();
        if result["phase"] != "preparing" {
            break result;
        }
    };
    assert_eq!(result["eligible_passages"], 2);
    assert_eq!(result["target_texts"], 2);
    assert_eq!(
        target_texts(&f.root, "internal-fixed"),
        vec![
            "corrected coherent extraction",
            "distinct scientific revision"
        ]
    );
    let original = resumed
        .execute(json!({"operation":"read","handle":old_handle}))
        .unwrap();
    assert_eq!(original["passage"]["text"], "obsolete JSON chunk");
    let db = Db::open(&f.root.join("index.sqlite"), false).unwrap();
    assert_eq!(db.scalar("SELECT COUNT(*) FROM passages", &[]).unwrap(), 7);
    let mut wrong_scope = request;
    wrong_scope["scope"] = json!("external_latest_representations");
    assert_eq!(
        resumed.execute(wrong_scope).unwrap_err().code,
        "population_binding_mismatch"
    );
}

#[test]
fn internal_population_reuses_only_matching_recipe_vectors_and_validates_projection_binding() {
    let mut f = Fixture::new();
    f.ingest(internal(1, "retained exact text", true));
    f.engine
        .execute(
            json!({"operation":"put_embeddings","recipe_id":"known","dimensions":2,
        "items":[{"text_sha256":sha256(b"retained exact text"),"vector":[1.0,0.0]}]}),
        )
        .unwrap();
    let request = f.prepare("cached-internal", "known", 10);
    let done = f.engine.execute(request).unwrap();
    assert_eq!(done["phase"], "complete");
    assert_eq!(done["completed_texts"], 1);
    let request = f.prepare("different-recipe", "new-recipe", 10);
    let pending = f.engine.execute(request).unwrap();
    assert_eq!(pending["completed_texts"], 0);
    assert_eq!(pending["remaining_texts"], 1);

    let mut invalid = internal(2, "mismatched projection", true);
    invalid["metadata"]["discovery_extraction"]["source_projection_sha256"] =
        json!(sha256(b"wrong original"));
    f.ingest(invalid);
    let request = f.prepare("invalid-internal", "known", 10);
    assert_eq!(
        f.engine.execute(request).unwrap_err().code,
        "population_source_identity"
    );
}

#[test]
fn internal_population_commits_bounded_batches_and_resumes_without_repeating_vectors() {
    let mut f = Fixture::new();
    f.ingest(internal(1, "first mathematical unit", true));
    f.ingest(internal(2, "second mathematical unit", true));
    let script = f.root.join("runtime.py");
    fs::write(&script, r#"import json,sys
for line in sys.stdin:
 r=json.loads(line); n=len(r.get('texts',[])); o={'id':r['id'],'status':'ok','recipe_id':'internal-test','dimensions':2}
 if r['operation']=='embed': o.update(vectors=[[1.,0.] for _ in range(n)],truncated=[False]*n,token_counts=[3]*n,metrics={'input_tokens':3*n,'padded_tokens':3*n,'inference_seconds':0.01})
 print(json.dumps(o),flush=True)
"#).unwrap();
    let config = EmbeddingConfig {
        argv: vec!["/usr/bin/python3".into(), script.to_str().unwrap().into()],
        cwd: f.root.to_str().unwrap().into(),
        recipe_id: "internal-test".into(),
        dimensions: 2,
        vector_encoding: Default::default(),
        reranker_recipe_id: None,
        rerank_candidates_per_pool: None,
    };
    f.engine.set_embedding_process(config.clone()).unwrap();
    let prepare = f.prepare("internal-batches", "internal-test", 10);
    assert_eq!(
        f.engine.execute(prepare.clone()).unwrap()["target_texts"],
        2
    );
    let embed =
        json!({"operation":"population_embed","population_id":"internal-batches","batch_size":1});
    let first = f.engine.execute(embed.clone()).unwrap();
    assert_eq!(first["completed_texts"], 1);
    assert_eq!(first["remaining_texts"], 1);
    let mut resumed = Engine::open(&f.root.join("index.sqlite"), true).unwrap();
    resumed.set_embedding_process(config).unwrap();
    assert_eq!(resumed.execute(prepare).unwrap()["completed_texts"], 1);
    assert_eq!(resumed.execute(embed.clone()).unwrap()["phase"], "complete");
    assert_eq!(resumed.execute(embed).unwrap()["completed"], 0);
    let db = Db::open(&f.root.join("index.sqlite"), false).unwrap();
    assert_eq!(
        db.scalar(
            "SELECT COUNT(*) FROM vectors WHERE recipe_id='internal-test'",
            &[]
        )
        .unwrap(),
        2
    );
}

fn mission_root() -> rh_research_discovery::population::MissionRoot {
    rh_research_discovery::population::MissionRoot {
        project_id: "project".into(),
        mission_id: "mission".into(),
        root_identity: "root".into(),
    }
}

fn declare(f: &mut Fixture, cut: i64) -> Value {
    let root = mission_root();
    let key = sha256(br#"{"mission_id":"mission","project_id":"project","root_identity":"root"}"#);
    let result=f.engine.execute(json!({"operation":"set_coverage","scope":format!("internal:{key}"),
        "coverage":{"corpus":"internal","project_id":root.project_id,"mission_id":root.mission_id,"root_identity":root.root_identity,"indexed_project_commit":cut}})).unwrap();
    let selection = f
        .engine
        .mission_vector_selection(
            result["index_id"].as_str().unwrap(),
            &root,
            "mission-recipe",
            2,
        )
        .unwrap();
    assert_eq!(selection["state"], "ready");
    selection
}

fn mission_request(selection: &Value, op: &str) -> Value {
    let mut request = selection.clone();
    request["operation"] = json!(op);
    request["snapshot"] = request["snapshot_generation"].clone();
    request["scan_batch_size"] = json!(1);
    request["batch_size"] = json!(10);
    request
}

fn vector(f: &mut Fixture, body: &str) {
    f.engine
        .execute(
            json!({"operation":"put_embeddings","recipe_id":"mission-recipe","dimensions":2,
        "items":[{"text_sha256":sha256(body.as_bytes()),"vector":[1.,0.]}]}),
        )
        .unwrap();
}

#[test]
fn mission_population_freezes_one_declared_root_including_raw_and_published_text() {
    let mut f = Fixture::new();
    let mut raw = internal(1, "first raw argument", false);
    raw["metadata"]
        .as_object_mut()
        .unwrap()
        .remove("discovery_extraction");
    raw["metadata"]["source_handle"] = json!("capture-artifact:document#1");
    raw["passages"][0]["representation"] = json!("captured_text");
    f.ingest(raw);
    let mut published = internal(2, "published mathematical statement", true);
    published["metadata"]["source_handle"] = json!("published-claim:intermediate@2");
    f.ingest(published);
    f.ingest(internal(3, "already known", true));
    vector(&mut f, "already known");
    let mut foreign = internal(4, "foreign root", true);
    foreign["metadata"]["root_identity"] = json!("other");
    f.ingest(foreign);
    let mut external = internal(5, "unrelated external", true);
    external["corpus"] = json!("external");
    f.ingest(external);
    f.ingest(internal(20, "future scientific cut", true));
    let selected = declare(&mut f, 10);
    let id = selected["population_id"].as_str().unwrap().to_owned();
    let mut prepare = mission_request(&selected, "population_prepare");
    prepare["source_ids"] = json!(["caller-cannot-narrow-the-declared-population"]);
    assert_eq!(
        f.engine.execute(prepare.clone()).unwrap()["phase"],
        "preparing"
    );
    f.ingest(internal(11, "new incoming argument", true));
    let prior = declare(&mut f, 12);
    assert_eq!(prior["resume"], true);
    assert_eq!(prior["population_id"], id);
    let mut wrong = prepare.clone();
    wrong["root_identity"] = json!("other");
    assert_eq!(
        f.engine.execute(wrong).unwrap_err().code,
        "population_binding_mismatch"
    );
    let mut future = prepare.clone();
    future["project_commit_cut"] = json!(12);
    assert_eq!(
        f.engine.execute(future).unwrap_err().code,
        "population_binding_mismatch"
    );
    let mut engine = Engine::open(&f.root.join("index.sqlite"), true).unwrap();
    while engine.execute(prepare.clone()).unwrap()["phase"] == "preparing" {}
    assert_eq!(
        target_texts(&f.root, &id),
        vec!["first raw argument", "published mathematical statement"]
    );
    let mut bad = mission_request(&selected, "population_status");
    bad["project_id"] = json!("unrelated");
    assert_eq!(
        engine.execute(bad).unwrap_err().code,
        "population_binding_mismatch"
    );
    // A concurrent exact vector avoids inference. Other roots and future inputs
    // remain pending even after this cohort completes.
    vector(&mut f, "first raw argument");
    vector(&mut f, "published mathematical statement");
    let embed = mission_request(&selected, "population_embed");
    let result = engine.execute(embed).unwrap();
    assert_eq!(result["phase"], "complete");
    assert_eq!(result["scope_reconciled"]["reused"], 2);
    let later = engine
        .mission_vector_selection(
            selected["index_id"].as_str().unwrap(),
            &mission_root(),
            "mission-recipe",
            2,
        )
        .unwrap();
    assert_eq!(later["project_commit_cut"], 12);
    assert_eq!(later["resume"], false);
    let db = Db::open(&f.root.join("index.sqlite"), false).unwrap();
    for body in [
        "unrelated external",
        "foreign root",
        "future scientific cut",
        "new incoming argument",
    ] {
        assert_eq!(db.scalar("SELECT COUNT(*) FROM embedding_pending WHERE recipe_id='mission-recipe' AND text_sha256=?",&[sha256(body.as_bytes()).into()]).unwrap(),1);
    }
}

#[test]
fn mission_population_withdraws_newly_restricted_text_without_blocking_other_work() {
    let mut f = Fixture::new();
    f.ingest(internal(1, "same", true));
    f.ingest(internal(2, "same", true));
    f.ingest(internal(3, "revoked", true));
    let selected = declare(&mut f, 4);
    let mut prepare = mission_request(&selected, "population_prepare");
    prepare["scan_batch_size"] = json!(100);
    assert_eq!(f.engine.execute(prepare).unwrap()["target_texts"], 2);
    for source in ["internal-revision-1", "internal-revision-3"] {
        f.engine.execute(json!({"operation":"set_source_state","source_id":source,"availability":"quarantined","notices":[]})).unwrap();
    }
    let mut embed = mission_request(&selected, "population_embed");
    embed["batch_size"] = json!(10);
    let reassigned = f.engine.execute(embed.clone()).unwrap();
    assert_eq!(reassigned["scope_reconciled"]["replaced_occurrences"], 1);
    assert_eq!(reassigned["withdrawn_texts"], 1);
    assert_eq!(reassigned["remaining_texts"], 1);
    vector(&mut f, "same");
    let result = f.engine.execute(embed).unwrap();
    assert_eq!(result["phase"], "complete");
    let db = Db::open(&f.root.join("index.sqlite"), false).unwrap();
    assert_eq!(
        db.scalar(
            "SELECT COUNT(*) FROM vectors WHERE text_sha256=?",
            &[sha256(b"revoked").into()]
        )
        .unwrap(),
        0
    );
}

fn planning_fixture() -> (Fixture, Value) {
    let mut f = Fixture::new();
    for (i, length) in [950, 102, 901, 100, 800, 103].iter().enumerate() {
        f.ingest(internal(
            i as i64 + 1,
            &format!("{length} independent source"),
            true,
        ));
    }
    let script = f.root.join("pinned.py");
    fs::write(&script, r#"import json,pathlib,sys
for line in sys.stdin:
 r=json.loads(line)
 op=r['operation']
 c=[int(t[:3]) for t in r.get('texts',[])]
 out={'status':'ok','id':r['id'],'recipe_id':'mission-recipe','dimensions':2}
 if op=='describe':
  out['recipe']={'schema':'rh-mathematical-embedding-v1','device':'cuda'}
 else:
  with open('requests','a') as log: print(op,sorted(c),file=log)
  out.update(token_counts=c,truncated=[False]*len(c))
  if op=='embed':
   mode=pathlib.Path('fail').read_text() if pathlib.Path('fail').exists() else ''
   if mode=='hold':
    import time
    pathlib.Path('model-entered').touch()
    until=time.monotonic()+15
    while not pathlib.Path('continue').exists():
     if time.monotonic()>until: raise TimeoutError()
     time.sleep(.005)
   if mode=='different': c[0]+=1
   if mode.startswith('oom'):
    bad=c[:1] if mode=='oom-short' else [n+1 for n in c] if mode=='oom-changed' else c
    out.update(status='error',error={'code':'cuda_out_of_memory','phase':'inference','retryable':True,'token_counts':bad,'padded_tokens':len(bad)*max(bad)})
   else:
    out.update(vectors=[[1.,0.] if n<500 else [0.,1.] for n in c],
      metrics={'input_tokens':sum(c),'padded_tokens':len(c)*max(c)})
 print(json.dumps(out),flush=True)
"#).unwrap();
    f.engine
        .set_embedding_process(EmbeddingConfig {
            argv: vec!["/usr/bin/python3".into(), script.to_str().unwrap().into()],
            cwd: f.root.to_str().unwrap().into(),
            recipe_id: "mission-recipe".into(),
            dimensions: 2,
            vector_encoding: Default::default(),
            reranker_recipe_id: None,
            rerank_candidates_per_pool: None,
        })
        .unwrap();
    let selected = declare(&mut f, 10);
    let mut prepare = mission_request(&selected, "population_prepare");
    prepare["scan_batch_size"] = json!(100);
    assert_eq!(f.engine.execute(prepare).unwrap()["remaining_texts"], 6);
    let mut embed = mission_request(&selected, "population_embed");
    embed["batch_size"] = json!(3);
    (f, embed)
}

#[test]
fn ordered_window_reuses_one_preflight_preserves_digests_and_rechecks_current_custody() {
    let (mut f, request) = planning_fixture();
    let PopulationPlan::Ordered(mut w) = f.engine.plan_population(&request, 6, 20).unwrap() else {
        panic!()
    };
    assert_eq!(w.counts(), &[100, 102, 103, 800, 901, 950]);
    let mut foreign = request.clone();
    foreign["population_id"] = json!("wrong");
    assert_eq!(
        f.engine
            .embed_population_window(&foreign, &mut w)
            .unwrap_err()
            .code,
        "population_binding_mismatch"
    );
    let first = f.engine.embed_population_window(&request, &mut w).unwrap();
    assert_eq!(first["token_counts"], json!([100, 102, 103]));
    assert_eq!(first["metrics"]["padded_tokens"], 309);
    assert_eq!(w.counts(), &[800, 901, 950]);
    f.engine
        .execute(
            json!({"operation":"set_source_state","source_id":"internal-revision-1",
        "availability":"quarantined","notices":[]}),
        )
        .unwrap();
    let status = f.engine.embed_population_window(&request, &mut w).unwrap();
    assert_eq!(status["scope_reconciled"]["withdrawn"], 1);
    assert!(w.counts().is_empty());
    let log = fs::read_to_string(f.root.join("requests")).unwrap();
    assert_eq!(log.lines().count(), 2);
    assert!(log.ends_with("embed [100, 102, 103]\n"));
    let PopulationPlan::Ordered(mut tail) = f.engine.plan_population(&request, 6, 20).unwrap()
    else {
        panic!()
    };
    assert_eq!(tail.counts(), &[800, 901]);
    let mut final_request = request;
    final_request["batch_size"] = json!(2);
    let status = f
        .engine
        .embed_population_window(&final_request, &mut tail)
        .unwrap();
    assert_eq!(status["phase"], "complete");
    let db = Db::open(&f.root.join("index.sqlite"), false).unwrap();
    for length in [100, 102, 103, 800, 901, 950] {
        let digest = sha256(format!("{length} independent source").as_bytes());
        let rows = db
            .rows(
                "SELECT vector FROM vectors WHERE text_sha256=?",
                &[digest.into()],
            )
            .unwrap();
        if length == 950 {
            assert!(rows.is_empty());
        } else {
            let vector =
                rh_research_discovery::embeddings::decode(rows[0][0].blob().unwrap()).unwrap();
            assert_eq!(
                vector,
                if length < 500 {
                    vec![1., 0.]
                } else {
                    vec![0., 1.]
                }
            );
        }
    }
}

#[test]
fn ordered_window_retries_only_valid_failures_and_never_advances_before_commit() {
    let (f, request) = planning_fixture();
    let PopulationPlan::Ordered(mut w) = f.engine.plan_population(&request, 6, 20).unwrap() else {
        panic!()
    };
    for (mode, code) in [
        ("oom-short", "embedding_protocol_error"),
        ("oom-changed", "embedding_protocol_error"),
        ("different", "embedding_protocol_error"),
        ("oom", "cuda_out_of_memory"),
    ] {
        fs::write(f.root.join("fail"), mode).unwrap();
        assert_eq!(
            f.engine
                .embed_population_window(&request, &mut w)
                .unwrap_err()
                .code,
            code
        );
        assert_eq!(w.counts().len(), 6);
    }
    fs::remove_file(f.root.join("fail")).unwrap();
    let first = f.engine.embed_population_window(&request, &mut w).unwrap();
    assert_eq!(first["completed_texts"], 3);
    let last = f.engine.embed_population_window(&request, &mut w).unwrap();
    assert_eq!(last["phase"], "complete");
    assert!(w.counts().is_empty());
    assert_eq!(
        fs::read_to_string(f.root.join("requests"))
            .unwrap()
            .matches("tokenize")
            .count(),
        1
    );
}

#[test]
fn recent_vectors_obey_completed_feed_and_live_access_without_advancing_coverage() {
    let (mut f, request) = planning_fixture();
    let status = mission_request(&request, "population_status");
    let fixed = f.engine.execute(status.clone()).unwrap();
    let mut refresh = f.engine.mission_refresh(&request).unwrap();
    let mut wrong = request.clone();
    wrong["project_id"] = json!("wrong");
    assert!(f.engine.mission_refresh(&wrong).is_err());
    let other = Fixture::new();
    assert_eq!(
        refresh.plan(&other.engine).unwrap_err().code,
        "population_binding_mismatch"
    );

    // Keep a known vector for a real semantic search on the previous cut.
    vector(&mut f, "100 independent source");
    f.ingest(internal(11, "101 newly visible", true));
    f.ingest(internal(12, "101 newly visible", true));
    let mut foreign = internal(13, "104 wrong root", true);
    foreign["metadata"]["root_identity"] = json!("another");
    f.ingest(foreign);
    f.ingest(internal(14, "105 to be quarantined", true));
    f.ingest(internal(15, "950 independent source", true));
    f.ingest(internal(30, "107 higher scientific cut", true));
    refresh.plan(&f.engine).unwrap();
    assert!(refresh.counts().is_empty());
    assert_eq!(refresh.examined, 0);
    let sel = declare(&mut f, 16);
    assert_eq!(sel["population_id"], request["population_id"]);
    assert_eq!(sel["supports_refresh_on_upkeep"], true);
    let mut reader = Engine::open(&f.root.join("index.sqlite"), false).unwrap();
    let query = json!({"operation":"search", "query":"independent", "matching":"description",
        "query_vector":[1.0,0.0],"recipe_id":"mission-recipe","corpora":["internal"],
        "revision_scope":"retained","mission_id":"mission","project_id":"project",
        "root_identity":"root","project_commit_cut":16});
    let before = reader.execute(query.clone()).unwrap();
    refresh.plan(&f.engine).unwrap();
    assert_eq!(refresh.counts(), &[101, 105]);
    assert_eq!(refresh.embed(&f.engine, 1).unwrap()["inserted"], 1);
    f.engine
        .execute(
            json!({"operation":"set_source_state","source_id":"internal-revision-14",
        "availability":"quarantined","notices":[]}),
        )
        .unwrap();
    assert_eq!(refresh.embed(&f.engine, 1).unwrap()["inserted"], 0);
    assert!(refresh.counts().is_empty());
    assert_eq!(f.engine.execute(status).unwrap(), fixed);
    let log = fs::read_to_string(f.root.join("requests")).unwrap();
    assert_eq!(log.lines().count(), 2);
    assert!(log.ends_with("embed [101]\n"));
    let current = reader.execute(query.clone()).unwrap();
    let has_new = |r: &Value| {
        r["items"]
            .as_array()
            .unwrap()
            .iter()
            .any(|v| v["passage"]["text"] == "101 newly visible")
    };
    assert!(!has_new(&before));
    assert!(has_new(&current));
    assert_eq!(current["coverage"]["description_coverage"], "partial");
    let mut pinned = query;
    pinned["snapshot"] = before["snapshot"].clone();
    assert!(!has_new(&reader.execute(pinned).unwrap()));

    // A restart can skip already durable work; the original cut and the
    // subsequent truthful coverage readback are still the only promotion path.
    let mut reopened = f.engine.mission_refresh(&request).unwrap();
    reopened.plan(&f.engine).unwrap();
    assert!(reopened.counts().is_empty());
    for _ in 0..4 {
        if f.engine.execute(request.clone()).unwrap()["phase"] == "complete" {
            break;
        }
    }
    let next = f
        .engine
        .mission_vector_selection(
            request["index_id"].as_str().unwrap(),
            &mission_root(),
            "mission-recipe",
            2,
        )
        .unwrap();
    assert_eq!(next["project_commit_cut"], 16);
    assert_eq!(next["state"], "ready");
    let mut prepare = mission_request(&next, "population_prepare");
    prepare["scan_batch_size"] = json!(128);
    let final_cut = f.engine.execute(prepare).unwrap();
    assert_eq!(final_cut["phase"], "complete");
    assert_eq!(final_cut["target_texts"], 0);
}

#[test]
fn recent_cli_serves_short_records_beside_large_capture_and_resumes_fixed_work_first() {
    use std::process::Command;
    let (mut f, request) = planning_fixture();
    f.ingest(internal(11, "100 short witness", true));
    let mut raw = internal(12, "900 large capture", false);
    raw["title"] = json!("ordinary research");
    raw["metadata"]
        .as_object_mut()
        .unwrap()
        .remove("discovery_extraction");
    raw["metadata"]["source_handle"] = json!("capture-artifact:document#1");
    raw["passages"] = Value::Array(
        (0..96)
            .map(|i| {
                json!({"passage_id":format!("p{i}"),
        "ordinal":i*3,"text":format!("900 large capture {i}"),"representation":"captured_text",
        "location":{},"extraction_recipe":"test","qualifications":[]})
            })
            .collect(),
    );
    f.ingest(raw);
    declare(&mut f, 12);
    let config = f.root.join("config.json");
    let log = f.root.join("upkeep.jsonl");
    let db = f.root.join("index.sqlite");
    fs::write(
        &config,
        serde_json::to_vec(
            &json!({"argv":["/usr/bin/python3",f.root.join("pinned.py")],
        "cwd":f.root,"recipe_id":"mission-recipe","dimensions":2}),
        )
        .unwrap(),
    )
    .unwrap();
    let exe = env!("CARGO_BIN_EXE_rh-discovery-embed");
    let generation = request["snapshot"].to_string();
    let args = [
        "--database",
        db.to_str().unwrap(),
        "--embedding-config",
        config.to_str().unwrap(),
        "--expected-recipe-id",
        "mission-recipe",
        "--expected-dimensions",
        "2",
        "--index-id",
        request["index_id"].as_str().unwrap(),
        "--scope",
        "internal_mission_retained",
        "--project-id",
        "project",
        "--mission-id",
        "mission",
        "--root-identity",
        "root",
        "--project-commit-cut",
        "10",
        "--snapshot",
        &generation,
        "--population-id",
        request["population_id"].as_str().unwrap(),
        "--log",
        log.to_str().unwrap(),
        "--format",
        "json",
        "--refresh-on-upkeep",
    ];
    for mode in ["--status", "--prepare-only", "--upkeep-selection"] {
        assert!(
            !Command::new(exe)
                .args(args)
                .arg(mode)
                .output()
                .unwrap()
                .status
                .success()
        );
    }
    assert!(!log.exists());
    let run = |max: &str| {
        let output = Command::new(exe)
            .args(args)
            .args(["--max-batches", max])
            .output()
            .unwrap();
        assert!(
            output.status.success(),
            "{}",
            String::from_utf8_lossy(&output.stderr)
        );
        String::from_utf8(output.stdout)
            .unwrap()
            .lines()
            .map(|l| serde_json::from_str::<Value>(l).unwrap())
            .collect::<Vec<_>>()
    };
    let first = run("2");
    let events = first
        .iter()
        .filter_map(|d| d["event"].as_str())
        .filter(|v| matches!(*v, "embedding_progress" | "refresh_progress"))
        .collect::<Vec<_>>();
    assert_eq!(events, vec!["embedding_progress", "refresh_progress"]);
    let recent = first
        .iter()
        .find(|r| r["event"] == "refresh_progress")
        .unwrap();
    assert_eq!(recent["recent"]["token_counts"], json!([100]));
    assert_eq!(recent["recent"]["project_commit_cut"], 12);
    assert_eq!(recent["recent"]["coverage_advanced"], false);
    assert_eq!(recent["population"]["project_commit_cut"], 10);
    assert_eq!(recent["population"]["remaining_texts"], 5);
    assert_eq!(
        first.last().unwrap()["event"],
        "qualification_batch_boundary"
    );
    let log_before = fs::read_to_string(f.root.join("requests")).unwrap();
    assert!(log_before.contains("tokenize [100, 900]"));
    let second = run("2");
    let recent = second
        .iter()
        .find(|r| r["event"] == "refresh_progress")
        .unwrap();
    assert_eq!(recent["recent"]["token_counts"], json!([900]));
    assert_eq!(recent["recent"]["inserted"], 1);
    assert!(recent["population"]["remaining_texts"].as_u64().unwrap() < 5);
    let mut reopened = f.engine.mission_refresh(&request).unwrap();
    reopened.plan(&f.engine).unwrap();
    assert!(reopened.counts().is_empty());
    reopened.plan(&f.engine).unwrap();
    assert_eq!(reopened.counts(), &[900]);
}

#[test]
fn recent_refresh_preserves_pending_work_on_failed_inference() {
    let (mut f, request) = planning_fixture();
    f.ingest(internal(11, "110 pending example", true));
    declare(&mut f, 11);
    let mut refresh = f.engine.mission_refresh(&request).unwrap();
    refresh.plan(&f.engine).unwrap();
    assert_eq!(refresh.counts(), &[110]);
    fs::write(f.root.join("fail"), "oom").unwrap();
    assert_eq!(
        refresh.embed(&f.engine, 1).unwrap_err().code,
        "cuda_out_of_memory"
    );
    assert_eq!(refresh.counts(), &[110]);
    fs::remove_file(f.root.join("fail")).unwrap();
    assert_eq!(refresh.embed(&f.engine, 1).unwrap()["inserted"], 1);
    f.ingest(internal(12, "114 second arrival", true));
    declare(&mut f, 12);
    refresh.plan(&f.engine).unwrap();
    assert_eq!(refresh.counts(), &[114]);
    vector(&mut f, "114 second arrival");
    assert_eq!(refresh.embed(&f.engine, 1).unwrap()["inserted"], 0);
    assert_eq!(
        f.engine
            .execute(mission_request(&request, "population_status"))
            .unwrap()["remaining_texts"],
        6
    );
}

#[test]
fn recent_inference_rechecks_custody_before_commit_without_holding_a_write_lock() {
    use std::time::{Duration, Instant};
    let (mut f, request) = planning_fixture();
    f.ingest(internal(11, "112 changed while computing", true));
    declare(&mut f, 11);
    let mut refresh = f.engine.mission_refresh(&request).unwrap();
    refresh.plan(&f.engine).unwrap();
    fs::write(f.root.join("fail"), "hold").unwrap();
    let root = f.root.clone();
    let restriction = std::thread::spawn(move || {
        let deadline = Instant::now() + Duration::from_secs(12);
        while !root.join("model-entered").exists() {
            assert!(Instant::now() < deadline);
            std::thread::sleep(Duration::from_millis(5));
        }
        let mut writer = Engine::open(&root.join("index.sqlite"), true).unwrap();
        writer
            .execute(
                json!({"operation":"set_source_state","source_id":"internal-revision-11",
            "availability":"quarantined","notices":[]}),
            )
            .unwrap();
        fs::write(root.join("continue"), "").unwrap();
    });
    let receipt = refresh.embed(&f.engine, 1).unwrap();
    restriction.join().unwrap();
    assert_eq!(receipt["inserted"], 0);
    assert_eq!(receipt["completed"], 0);
    let db = Db::open(&f.root.join("index.sqlite"), false).unwrap();
    assert_eq!(
        db.scalar(
            "SELECT COUNT(*) FROM vectors WHERE recipe_id='mission-recipe'",
            &[]
        )
        .unwrap(),
        0
    );
}

#[test]
fn mission_native_cli_keeps_cut_across_signal_then_selects_incremental_sources() {
    use std::process::{Command, Stdio};
    use std::time::{Duration, Instant};
    let mut f = Fixture::new();
    f.ingest(internal(1, "first known root argument", true));
    f.ingest(internal(2, "second longer root argument", true));
    f.ingest(internal(3, "reinstated earlier witness", true));
    f.engine.execute(json!({"operation":"set_source_state","source_id":"internal-revision-3","availability":"quarantined","notices":[]})).unwrap();
    f.ingest(internal(
        20,
        "source already indexed but initially beyond scientific cut",
        true,
    ));
    let declared = declare(&mut f, 10);
    let runtime = f.root.join("runtime.py");
    fs::write(&runtime,r#"import json,sys,time,pathlib
for line in sys.stdin:
 r=json.loads(line);n=len(r.get('texts',[]));out={'id':r['id'],'status':'ok','recipe_id':'mission-recipe','dimensions':2}
 if r['operation']=='embed':
  if not pathlib.Path('first-dispatch').exists():
   pathlib.Path('first-dispatch').touch();time.sleep(0.3)
  out.update(vectors=[[1.,0.] for _ in range(n)],truncated=[False]*n,token_counts=[3]*n,metrics={'input_tokens':3*n,'padded_tokens':3*n,'inference_seconds':0.01})
 print(json.dumps(out),flush=True)
"#).unwrap();
    let config = f.root.join("runtime.json");
    let db = f.root.join("index.sqlite");
    let log = f.root.join("vector-log.jsonl");
    fs::write(&config,serde_json::to_vec(&json!({"argv":["/usr/bin/python3",runtime],"cwd":f.root,"recipe_id":"mission-recipe","dimensions":2})).unwrap()).unwrap();
    let common = [
        "--database",
        db.to_str().unwrap(),
        "--embedding-config",
        config.to_str().unwrap(),
        "--expected-recipe-id",
        "mission-recipe",
        "--expected-dimensions",
        "2",
        "--index-id",
        declared["index_id"].as_str().unwrap(),
        "--scope",
        "internal_mission_retained",
        "--project-id",
        "project",
        "--mission-id",
        "mission",
        "--root-identity",
        "root",
        "--format",
        "json",
    ];
    let exe = env!("CARGO_BIN_EXE_rh-discovery-embed");
    let invoke = |extra: &[&str]| -> Value {
        let out = Command::new(exe).args(common).args(extra).output().unwrap();
        assert!(
            out.status.success(),
            "{}",
            String::from_utf8_lossy(&out.stderr)
        );
        serde_json::from_slice(
            out.stdout
                .split(|b| *b == b'\n')
                .filter(|line| !line.is_empty())
                .last()
                .unwrap(),
        )
        .unwrap()
    };
    let sel = invoke(&["--upkeep-selection"]);
    assert_eq!(sel, declared);
    let pop = sel["population_id"].as_str().unwrap();
    let generation = sel["snapshot_generation"].to_string();
    let fixed = [
        "--population-id",
        pop,
        "--snapshot",
        &generation,
        "--project-commit-cut",
        "10",
        "--log",
        log.to_str().unwrap(),
    ];
    // These mismatches must fail before a fixed invocation can open its
    // sidecar, create a population, or start a numerical process.
    for (flag, bad_value) in [
        ("--expected-recipe-id", "other-recipe"),
        ("--expected-dimensions", "3"),
    ] {
        let mut bad = common;
        let position = bad.iter().position(|v| *v == flag).unwrap();
        bad[position + 1] = bad_value;
        for mode in [vec!["--upkeep-selection"], fixed.to_vec()] {
            let out = Command::new(exe).args(bad).args(mode).output().unwrap();
            assert!(!out.status.success());
            assert_eq!(
                serde_json::from_slice::<Value>(&out.stderr).unwrap()["error"]["code"],
                "embedding_recipe_mismatch"
            );
            assert!(!log.exists());
        }
    }
    let mut prepare = fixed.to_vec();
    prepare.push("--prepare-only");
    assert_eq!(invoke(&prepare)["population"]["target_texts"], 2);
    let mut child = Command::new(exe)
        .args(common)
        .args(fixed)
        .stdout(Stdio::null())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let started = Instant::now();
    while !f.root.join("first-dispatch").exists() {
        if let Some(code) = child.try_wait().unwrap() {
            panic!(
                "Premature driver exit {code}: {:?}",
                child.wait_with_output().unwrap().stderr
            );
        }
        assert!(
            started.elapsed() < Duration::from_secs(15),
            "Timed out waiting for the fixture's first inference"
        );
        std::thread::sleep(Duration::from_millis(10));
    }
    unsafe {
        assert_eq!(libc::kill(child.id() as i32, libc::SIGTERM), 0);
    }
    assert_eq!(child.wait().unwrap().code(), Some(130));
    f.engine.execute(json!({"operation":"set_source_state","source_id":"internal-revision-3","availability":"available","notices":[]})).unwrap();
    f.ingest(internal(21, "genuinely newer argument", true));
    assert_eq!(declare(&mut f, 21)["population_id"], pop);
    let mut status = fixed.to_vec();
    status.push("--status");
    assert!(invoke(&status)["remaining_texts"].as_i64().unwrap() > 0);
    assert_eq!(invoke(&fixed)["population"]["phase"], "complete");
    let next = invoke(&["--upkeep-selection"]);
    assert_eq!(next["project_commit_cut"], 21);
    let n = next["snapshot_generation"].to_string();
    let next_id = next["population_id"].as_str().unwrap();
    let second_log = f.root.join("second-log.jsonl");
    let fixed = [
        "--population-id",
        next_id,
        "--snapshot",
        &n,
        "--project-commit-cut",
        "21",
        "--log",
        second_log.to_str().unwrap(),
    ];
    let mut prepare = fixed.to_vec();
    prepare.push("--prepare-only");
    assert_eq!(invoke(&prepare)["population"]["target_texts"], 3);
    assert_eq!(
        target_texts(&f.root, next_id),
        vec![
            "genuinely newer argument",
            "reinstated earlier witness",
            "source already indexed but initially beyond scientific cut"
        ]
    );
    assert_eq!(invoke(&fixed)["population"]["phase"], "complete");
    assert_eq!(invoke(&["--upkeep-selection"])["state"], "up_to_date");
    // A changed protected config must be refused even after the population
    // is complete and the passive selector would otherwise report idle.
    let mut changed: Value = serde_json::from_slice(&fs::read(&config).unwrap()).unwrap();
    changed["recipe_id"] = json!("unexpected-after-selection");
    fs::write(&config, serde_json::to_vec(&changed).unwrap()).unwrap();
    for mode in [vec!["--upkeep-selection"], status] {
        let out = Command::new(exe).args(common).args(mode).output().unwrap();
        assert!(!out.status.success());
        assert_eq!(
            serde_json::from_slice::<Value>(&out.stderr).unwrap()["error"]["code"],
            "embedding_recipe_mismatch"
        );
    }
    let db = Db::open(&db, false).unwrap();
    assert_eq!(
        db.scalar(
            "SELECT base_generation FROM embedding_mission_populations WHERE population_id=?",
            &[next_id.into()]
        )
        .unwrap(),
        sel["snapshot_generation"].as_i64().unwrap()
    );
}
