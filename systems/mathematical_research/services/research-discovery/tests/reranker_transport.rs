//! Actual owned JSONL transport with a deterministic numerical fixture.
//! The installed CUDA model has separate staging/host qualification.
use rh_research_discovery::embeddings::{
    EmbeddingConfig, EmbeddingProcess, ProductiveOperation, VectorEncoding,
};
use std::fs;
use std::os::unix::fs::DirBuilderExt;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, mpsc};
use std::time::Duration;

static SEQUENCE: AtomicU64 = AtomicU64::new(0);
struct Fixture(PathBuf);
impl Fixture {
    fn new() -> Self {
        let root = std::env::temp_dir().join(format!(
            "rh-reranker-{}-{}",
            std::process::id(),
            SEQUENCE.fetch_add(1, Ordering::Relaxed)
        ));
        fs::DirBuilder::new().mode(0o700).create(&root).unwrap();
        Self(root)
    }
    fn process(&self, mode: &str) -> EmbeddingProcess {
        let script = r#"import json,sys
from pathlib import Path
mode=sys.argv[1]
for line in sys.stdin:
 r=json.loads(line);op=r['operation'];pin='2'*64
 with Path('calls').open('a') as f:f.write(op+'\n')
 v={'status':'ok','id':r['id'],'recipe_id':'embedding','dimensions':2,'reranker_recipe_id':pin}
 if op=='describe':
  if mode=='wrong-handshake':v['reranker_recipe_id']='3'*64
  if mode in ('lifetime','lost-finish'):
   v['worker']=dict(productive_work_lifetime=True,max_request_bytes=65536,max_response_bytes=65536)
 elif op=='finish_productive_work':
  assert mode in ('lifetime','lost-finish')
  if mode=='lost-finish':break
  v['productive_work']=False
 elif op=='prewarm':
  assert r['reranker_recipe_id']==pin
  v.update(model_loaded=True,prewarm_state='warm',reranker_model_loaded=mode!='cold-reranker')
 elif op=='rerank':
  if mode in ('lifetime','lost-finish') and r.get('productive_operation'):
   with Path('starts').open('a') as f:f.write('start\n')
  assert r['reranker_recipe_id']==pin
  assert r['query']=='positive measure'
  assert r['texts']==['f(x)=∫ exp(-xt) μ(dt)','signed measure']
  v.update(scores=[.8,.2],token_counts=[19,14],truncated=[False,False],metrics={'batches':1,'memory_retries':0,'inference_seconds':.25})
  if mode=='wrong-response':v['reranker_recipe_id']='3'*64
  if mode=='partial':v['scores']=[.8]
  if mode=='range':v['scores']=[1.1,.2]
  if mode=='truncated':v['truncated']=[False,True]
  if mode=='zero-count':v['token_counts']=[0,14]
  if mode=='pressure':v={'status':'error','id':r['id'],'error':{'code':'embedding_pressure_deferred'}}
 print(json.dumps(v),flush=True)
"#;
        EmbeddingProcess::new(EmbeddingConfig {
            argv: vec![
                "/usr/bin/python3".into(),
                "-u".into(),
                "-c".into(),
                script.into(),
                mode.into(),
            ],
            cwd: self.0.to_string_lossy().into(),
            recipe_id: "embedding".into(),
            dimensions: 2,
            vector_encoding: VectorEncoding::Json,
            reranker_recipe_id: Some("2".repeat(64)),
            rerank_candidates_per_pool: Some(128),
        })
        .unwrap()
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn documents() -> Vec<String> {
    vec!["f(x)=∫ exp(-xt) μ(dt)".into(), "signed measure".into()]
}

#[test]
fn overlapping_operations_return_before_another_inference_releases_the_process() {
    let f = Fixture::new();
    let p = Arc::new(Mutex::new(f.process("lifetime")));
    let start = || {
        ProductiveOperation::begin(Some(p.clone()))
            .unwrap()
            .unwrap()
    };
    let first = start();
    let last = start();
    let mut runtime = p.lock().unwrap();
    runtime.rerank("positive measure", &documents()).unwrap();
    // Hold the actual process lock as the second query would during scoring.
    // A nonfinal release must not wait for a response to that query.
    let (tx, rx) = mpsc::channel();
    let thread = std::thread::spawn(move || {
        drop(first);
        tx.send(()).unwrap();
    });
    let finished = rx.recv_timeout(Duration::from_secs(3));
    runtime.rerank("positive measure", &documents()).unwrap();
    drop(runtime);
    thread.join().unwrap();
    finished.expect("a completed query blocked behind another query");
    assert_eq!(fs::read_to_string(f.0.join("starts")).unwrap(), "start\n");
    assert_eq!(
        fs::read_to_string(f.0.join("calls")).unwrap(),
        "describe\nrerank\nrerank\n"
    );
    drop(last);
    drop(start()); // No numerical request, so no extra worker notification.
    assert_eq!(
        fs::read_to_string(f.0.join("calls")).unwrap(),
        "describe\nrerank\nrerank\nfinish_productive_work\n"
    );
}

#[test]
fn lost_final_acknowledgement_closes_the_connection_before_next_work() {
    let f = Fixture::new();
    let p = Arc::new(Mutex::new(f.process("lost-finish")));
    for _ in 0..2 {
        let _work = ProductiveOperation::begin(Some(p.clone()))
            .unwrap()
            .unwrap();
        p.lock()
            .unwrap()
            .rerank("positive measure", &documents())
            .unwrap();
    }
    assert_eq!(
        fs::read_to_string(f.0.join("calls")).unwrap(),
        "describe\nrerank\nfinish_productive_work\n".repeat(2)
    );
    assert_eq!(
        fs::read_to_string(f.0.join("starts")).unwrap(),
        "start\nstart\n"
    );
}

#[test]
fn reranker_binds_exact_identity_complete_scores_and_warm_model() {
    let f = Fixture::new();
    let mut p = f.process("valid");
    assert_eq!(p.rerank_candidates_per_pool(), Some(128));
    assert_eq!(p.prewarm().unwrap()["reranker_model_loaded"], true);
    let result = p.rerank("positive measure", &documents()).unwrap();
    assert_eq!(result.scores, vec![0.8, 0.2]);
    assert_eq!(result.recipe_id, "2".repeat(64));
    assert_eq!(result.token_counts, serde_json::json!([19, 14]));
    assert_eq!(result.metrics["batches"], 1);
    assert_eq!(
        fs::read_to_string(f.0.join("calls")).unwrap(),
        "describe\nprewarm\nrerank\n"
    );
}

#[test]
fn reranker_rejects_mismatch_partial_truncation_and_pressure_without_fallback() {
    for (mode, code) in [
        ("wrong-handshake", "reranker_recipe_mismatch"),
        ("wrong-response", "reranker_recipe_mismatch"),
        ("partial", "embedding_protocol_error"),
        ("range", "embedding_protocol_error"),
        ("truncated", "embedding_protocol_error"),
        ("zero-count", "embedding_protocol_error"),
        ("pressure", "embedding_pressure_deferred"),
    ] {
        let f = Fixture::new();
        let mut p = f.process(mode);
        assert_eq!(
            p.rerank("positive measure", &documents())
                .err()
                .unwrap()
                .code,
            code,
            "{mode}"
        );
        let calls = fs::read_to_string(f.0.join("calls")).unwrap();
        assert!(!calls.contains("embed"));
        assert!(calls.matches("rerank").count() <= 1);
    }
    let f = Fixture::new();
    let mut p = f.process("cold-reranker");
    assert_eq!(p.prewarm().unwrap_err().code, "reranker_recipe_mismatch");
}
