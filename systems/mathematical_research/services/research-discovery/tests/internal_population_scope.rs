use rh_research_discovery::embeddings::EmbeddingConfig;
use rh_research_discovery::population::INTERNAL_SCOPE;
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
