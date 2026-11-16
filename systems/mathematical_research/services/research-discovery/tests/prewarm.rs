//! Real discovery/runtime protocol with synthetic numerical output. CUDA and
//! pressure-owner installation require their separate actual-host qualification.
use rh_research_discovery::embeddings::{EmbeddingConfig, EmbeddingProcess, VectorEncoding};
use rh_research_discovery::{Engine, sha256};
use serde_json::json;
use std::fs;
use std::io::{BufRead, BufReader, Write};
use std::os::unix::fs::DirBuilderExt;
use std::os::unix::net::UnixStream;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};
static SEQUENCE: AtomicU64 = AtomicU64::new(0);
struct Fixture(PathBuf);
impl Fixture {
    fn new() -> Self {
        let p = std::env::temp_dir().join(format!(
            "rh-prewarm-{}-{}",
            std::process::id(),
            SEQUENCE.fetch_add(1, Ordering::Relaxed)
        ));
        fs::DirBuilder::new().mode(0o700).create(&p).unwrap();
        Self(p)
    }
    fn config(&self, mode: &str) -> EmbeddingConfig {
        let script = r#"import json,sys,os,time
from pathlib import Path
mode=sys.argv[1]
with Path('calls').open('a') as f:f.write('start\n')
count=0
for line in sys.stdin:
 r=json.loads(line);op=r['operation']
 with Path('calls').open('a') as f:f.write(op+'\n')
 v={'status':'ok','id':r['id'],'recipe_id':'fixture','dimensions':2}
 if op=='describe':v['model_loaded']=False
 elif op=='prewarm':
  if mode=='slow':
   Path('warming').write_text('entered');time.sleep(2);Path('warm').write_text('ready')
  v.update(model_loaded=mode!='deferred',prewarm_state='deferred' if mode=='deferred' else 'warm')
  if mode=='mismatch':v['recipe_id']='wrong'
  if mode=='inconsistent':v['model_loaded']=False
 elif op=='embed':
  count+=1
  if count==1:v={'status':'error','id':r['id'],'error':{'code':'embedding_pressure_deferred'}}
  else:v.update(vectors=[[1.,0.]],token_counts=[2],truncated=[False])
 print(json.dumps(v),flush=True)
"#;
        EmbeddingConfig {
            argv: vec![
                "/usr/bin/python3".into(),
                "-u".into(),
                "-c".into(),
                script.into(),
                mode.into(),
            ],
            cwd: self.0.to_string_lossy().into(),
            recipe_id: "fixture".into(),
            dimensions: 2,
            vector_encoding: VectorEncoding::Json,
            reranker_recipe_id: None,
            rerank_candidates_per_pool: None,
        }
    }
}

struct Process(Child);
impl Drop for Process {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}
#[test]
fn startup_prewarm_does_not_block_the_reader_socket() {
    let f = Fixture::new();
    let db = f.0.join("index.sqlite");
    drop(Engine::open(&db, true).unwrap());
    let config = f.0.join("embedding.json");
    fs::write(&config, serde_json::to_vec(&f.config("slow")).unwrap()).unwrap();
    let socket = f.0.join("reader.sock");
    let mut child = Process(
        Command::new(env!("CARGO_BIN_EXE_rh-research-discovery"))
            .args(["serve", "--database"])
            .arg(&db)
            .arg("--socket")
            .arg(&socket)
            .arg("--embedding-config")
            .arg(&config)
            .arg("--prewarm")
            .stdout(Stdio::null())
            .stderr(Stdio::inherit())
            .spawn()
            .unwrap(),
    );
    let until = Instant::now() + Duration::from_secs(5);
    while !f.0.join("warming").exists() {
        assert!(Instant::now() < until);
        assert!(child.0.try_wait().unwrap().is_none());
        std::thread::sleep(Duration::from_millis(10));
    }
    let mut stream = UnixStream::connect(&socket).unwrap();
    stream
        .set_read_timeout(Some(Duration::from_secs(5)))
        .unwrap();
    stream.write_all(b"{\"operation\":\"status\"}\n").unwrap();
    let mut line = String::new();
    BufReader::new(stream).read_line(&mut line).unwrap();
    let response: serde_json::Value = serde_json::from_str(&line).unwrap();
    assert_eq!(response["status"], "ok");
    assert!(
        !f.0.join("warm").exists(),
        "reader waited for optional model preparation"
    );
    unsafe {
        libc::kill(child.0.id() as i32, libc::SIGTERM);
    }
    assert!(child.0.wait().unwrap().success());
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn prewarm_distinguishes_warm_deferred_and_invalid_receipts() {
    for (mode, expected) in [("warm", "warm"), ("deferred", "deferred")] {
        let f = Fixture::new();
        let mut p = EmbeddingProcess::new(f.config(mode)).unwrap();
        let v = p.prewarm().unwrap();
        assert_eq!(v["prewarm_state"], expected);
        assert_eq!(v["model_loaded"], mode == "warm");
        assert!(
            !fs::read_to_string(f.0.join("calls"))
                .unwrap()
                .contains("embed\n")
        );
    }
    for (mode, expected) in [
        ("mismatch", "embedding_recipe_mismatch"),
        ("inconsistent", "embedding_protocol_error"),
    ] {
        let f = Fixture::new();
        let mut p = EmbeddingProcess::new(f.config(mode)).unwrap();
        assert_eq!(p.prewarm().unwrap_err().code, expected);
    }
}

#[test]
fn preparation_preserves_index_cache_and_connection_across_pressure_deferral() {
    let f = Fixture::new();
    let db = f.0.join("index.sqlite");
    let mut e = Engine::open(&db, true).unwrap();
    e.execute(json!({"operation":"ingest_source","source":{"source_id":"one","corpus":"external",
        "original":{"sha256":sha256(b"mathematics"),"media_type":"text/plain"},"metadata":{},
        "passages":[{"passage_id":"one","ordinal":0,"text":"mathematics","representation":"source_text","location":{}}]}})).unwrap();
    e.execute(json!({"operation":"put_embeddings","recipe_id":"fixture","dimensions":2,"items":[{"text_sha256":sha256(b"mathematics"),"vector":[1.,0.]}]})).unwrap();
    let before = e.execute(json!({"operation":"status"})).unwrap();
    e.set_embedding_process(f.config("warm")).unwrap();
    let prep = e.execute(json!({"operation":"prewarm"})).unwrap();
    assert_eq!(prep["prewarm_state"], "warm");
    assert_eq!(prep["index_generation"], before["snapshot"]);
    let request = json!({"operation":"search","matching":"description","query":"mathematics","corpora":["external"]});
    assert_eq!(
        e.execute(request.clone()).unwrap_err().code,
        "embedding_pressure_deferred"
    );
    let text = e
        .execute(json!({"operation":"search","query":"mathematics","corpora":["external"]}))
        .unwrap();
    assert_eq!(text["items"].as_array().unwrap().len(), 1);
    let result = e.execute(request).unwrap();
    assert_eq!(
        result["timings"]["semantic_candidates"]["signature_cache_hit"],
        true
    );
    assert_eq!(result["snapshot"], before["snapshot"]);
    assert_eq!(
        fs::read_to_string(f.0.join("calls"))
            .unwrap()
            .lines()
            .filter(|v| *v == "start")
            .count(),
        1
    );
    let mut readonly = Engine::open(&db, false).unwrap();
    assert_eq!(
        readonly
            .execute(json!({"operation":"prewarm"}))
            .unwrap_err()
            .code,
        "read_only"
    );
}
