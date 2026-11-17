use rh_research_discovery::{
    Engine,
    fork::{ForkOptions, fork_index},
    sha256,
    sqlite::Db,
};
use serde_json::{Value, json};
use std::fs;
use std::io::{BufRead, BufReader};
use std::os::unix::fs::{DirBuilderExt, PermissionsExt};
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};

static SERIAL: AtomicU64 = AtomicU64::new(0);
struct Directory(PathBuf);
impl Directory {
    fn new() -> Self {
        let p = std::env::temp_dir().join(format!(
            "rh-fork-{}-{}",
            std::process::id(),
            SERIAL.fetch_add(1, Ordering::Relaxed)
        ));
        fs::DirBuilder::new().mode(0o700).create(&p).unwrap();
        Self(p)
    }
    fn source(&self) -> PathBuf {
        self.0.join("source.sqlite")
    }
    fn options(&self, status: &Value) -> ForkOptions {
        ForkOptions {
            source: self.source(),
            destination: self.0.join("fork.sqlite"),
            progress_log: self.0.join("fork.jsonl"),
            expected_index_id: status["index_id"].as_str().unwrap().into(),
            expected_generation: status["generation"].as_i64().unwrap(),
            pages_per_step: 1,
        }
    }
}
impl Drop for Directory {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}
fn source(id: &str, text: &str) -> Value {
    json!({"source_id":id,"work_id":id,"version":"v1","title":id,"corpus":"external",
        "original":{"sha256":sha256(b"unaltered original"),"media_type":"text/plain","relative_path":"original.txt"},
        "availability":"available","qualifications":["hypothesis retained"],"relations":[],"metadata":{},
        "passages":[{"passage_id":"p","ordinal":0,"text":text,"representation":"theorem_statement",
            "location":{"theorem_id":"1"},"extraction_recipe":"fixture","qualifications":["conditional"]}]})
}
fn seed(dir: &Directory) -> (Engine, Value, String) {
    let mut e = Engine::open(&dir.source(), true).unwrap();
    let s=e.execute(json!({"operation":"ingest_source","source":source("original","positive integral hypothesis")})).unwrap();
    e.execute(
        json!({"operation":"put_embeddings","recipe_id":"fixture","dimensions":2,
        "items":[{"text_sha256":sha256(b"positive integral hypothesis"),"vector":[0.8,0.6]}]}),
    )
    .unwrap();
    e.execute(json!({"operation":"set_source_state","source_id":"original","availability":"available",
        "notices":[{"kind":"fixture_correction","meaning":"Exact source qualifications survive the fork"}]})).unwrap();
    let status = e.execute(json!({"operation":"status"})).unwrap();
    let handle = format!("rd1:{}:p", s["record_id"].as_str().unwrap());
    (e, status, handle)
}

#[test]
fn fork_preserves_exact_data_vectors_and_notices_with_independent_identity() {
    let dir = Directory::new();
    let (mut source, status, handle) = seed(&dir);
    let options = dir.options(&status);
    let before = source
        .execute(json!({"operation":"read","handle":handle}))
        .unwrap();
    let mut events = Vec::new();
    let result = fork_index(
        &options,
        || false,
        |v| {
            events.push(v.clone());
            Ok(())
        },
    )
    .unwrap();
    assert_ne!(result["index_id"], status["index_id"]);
    assert_eq!(result["generation"], status["generation"]);
    assert_eq!(events.last().unwrap()["state"], "complete");
    for e in events.iter().filter(|e| e["state"] == "copying") {
        assert_eq!(
            e["copied_pages"].as_i64().unwrap() + e["remaining_pages"].as_i64().unwrap(),
            e["total_pages"]
        );
    }
    let mut target = Engine::open(&options.destination, false).unwrap();
    let after = target
        .execute(json!({"operation":"read","handle":handle}))
        .unwrap();
    for key in ["source", "passage", "passages", "known_notices", "snapshot"] {
        assert_eq!(after[key], before[key], "{key}");
    }
    assert_eq!(
        target
            .execute(json!({"operation":"status","index_id":status["index_id"]}))
            .unwrap_err()
            .code,
        "index_identity_mismatch"
    );
    for p in [&options.source, &options.destination] {
        let db = Db::open(p, false).unwrap();
        let vectors=db.rows("SELECT recipe_id,text_sha256,dimensions,generation,hex(signature),hex(vector) FROM vectors",&[]).unwrap();
        assert_eq!(format!("{vectors:?}"),format!("{:?}",Db::open(&options.source,false).unwrap().rows("SELECT recipe_id,text_sha256,dimensions,generation,hex(signature),hex(vector) FROM vectors",&[]).unwrap()));
    }
    assert_eq!(
        source.execute(json!({"operation":"status"})).unwrap()["index_id"],
        status["index_id"]
    );
    assert_eq!(
        fs::metadata(&options.destination)
            .unwrap()
            .permissions()
            .mode()
            & 0o777,
        0o600
    );
    assert!(!dir.0.join("fork.sqlite.fork-partial").exists());
    let db = Db::open(&options.destination, false).unwrap();
    let p = db
        .rows(
            "SELECT value FROM meta WHERE key=?",
            &[format!("fork_provenance:{}", result["index_id"].as_str().unwrap()).into()],
        )
        .unwrap();
    assert_eq!(
        serde_json::from_str::<Value>(p[0][0].text().unwrap()).unwrap(),
        result["provenance"]
    );
}

#[test]
fn concurrent_wal_writes_do_not_enter_the_held_fork_snapshot() {
    let dir = Directory::new();
    let (mut writer, status, _) = seed(&dir);
    let options = dir.options(&status);
    let result=fork_index(&options,||false,|v|{
        if v["state"]=="started" {
            writer.execute(json!({"operation":"ingest_source","source":source("later","a later independent theorem")}))?;
        } Ok(())
    }).unwrap();
    assert_eq!(result["generation"], status["generation"]);
    let mut target = Engine::open(&options.destination, false).unwrap();
    let query =
        json!({"operation":"search","matching":"text","query":"later","corpora":["external"]});
    assert_eq!(
        writer.execute(query.clone()).unwrap()["items"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    assert!(
        target.execute(query).unwrap()["items"]
            .as_array()
            .unwrap()
            .is_empty()
    );
}

#[test]
fn interruption_is_unpublished_and_refuses_silent_partial_adoption() {
    let dir = Directory::new();
    let (_source, status, _) = seed(&dir);
    let options = dir.options(&status);
    let stop = AtomicBool::new(false);
    let error = fork_index(
        &options,
        || stop.load(Ordering::Relaxed),
        |v| {
            if v["state"] == "copying" {
                stop.store(true, Ordering::Relaxed);
            }
            Ok(())
        },
    )
    .unwrap_err();
    assert_eq!(error.code, "index_fork_stopped");
    assert!(!options.destination.exists());
    assert!(dir.0.join("fork.sqlite.fork-partial").exists());
    let events: Vec<Value> = fs::read_to_string(&options.progress_log)
        .unwrap()
        .lines()
        .map(|l| serde_json::from_str(l).unwrap())
        .collect();
    assert_eq!(events.last().unwrap()["published"], false);
    assert_eq!(events.last().unwrap()["restartable_partial"], false);
    assert_eq!(
        fork_index(&options, || false, |_| Ok(())).unwrap_err().code,
        "index_fork_target_exists"
    );
}

#[test]
fn changed_input_and_existing_or_late_output_are_never_overwritten() {
    let dir = Directory::new();
    let (_source, status, _) = seed(&dir);
    let mut options = dir.options(&status);
    options.expected_generation += 1;
    assert_eq!(
        fork_index(&options, || false, |_| Ok(())).unwrap_err().code,
        "index_fork_source_changed"
    );
    assert!(!options.progress_log.exists());
    options.expected_generation -= 1;
    fs::write(&options.destination, b"another owner").unwrap();
    assert_eq!(
        fork_index(&options, || false, |_| Ok(())).unwrap_err().code,
        "index_fork_target_exists"
    );
    assert_eq!(fs::read(&options.destination).unwrap(), b"another owner");
    fs::remove_file(&options.destination).unwrap();
    let result = fork_index(
        &options,
        || false,
        |v| {
            if v["state"] == "started" {
                fs::write(&options.destination, b"intervening owner")?;
            }
            Ok(())
        },
    );
    assert!(result.is_err());
    assert_eq!(
        fs::read(&options.destination).unwrap(),
        b"intervening owner"
    );
    let final_line = fs::read_to_string(&options.progress_log)
        .unwrap()
        .lines()
        .last()
        .unwrap()
        .to_owned();
    assert_eq!(
        serde_json::from_str::<Value>(&final_line).unwrap()["published"],
        false
    );
}

#[test]
fn native_sigterm_preserves_source_and_reports_an_unpublished_stop() {
    let dir = Directory::new();
    let (mut source, status, _) = seed(&dir);
    let options = dir.options(&status);
    // A finite fixture gives the controller time to deliver an actual OS signal.
    Db::open(&options.source,true).unwrap().exec("CREATE TABLE fixture_copy_payload(bytes BLOB); INSERT INTO fixture_copy_payload VALUES(zeroblob(67108864))").unwrap();
    let mut child = Command::new(env!("CARGO_BIN_EXE_rh-research-discovery"))
        .args(["fork-index", "--source"])
        .arg(&options.source)
        .arg("--destination")
        .arg(&options.destination)
        .arg("--progress-log")
        .arg(&options.progress_log)
        .arg("--expected-index-id")
        .arg(&options.expected_index_id)
        .arg("--expected-generation")
        .arg(options.expected_generation.to_string())
        .args(["--pages-per-step", "1", "--format", "json"])
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let mut output = BufReader::new(child.stdout.take().unwrap());
    let mut line = String::new();
    output.read_line(&mut line).unwrap();
    assert_eq!(
        serde_json::from_str::<Value>(&line).unwrap()["state"],
        "started"
    );
    assert_eq!(unsafe { libc::kill(child.id() as i32, libc::SIGTERM) }, 0);
    // Drain progress so the child cannot block on its ordinary stdout pipe.
    for line in output.lines() {
        line.unwrap();
    }
    assert!(!child.wait().unwrap().success());
    assert!(!options.destination.exists());
    let log = fs::read_to_string(&options.progress_log).unwrap();
    let last: Value = serde_json::from_str(log.lines().last().unwrap()).unwrap();
    assert_eq!(last["state"], "stopped");
    assert_eq!(last["published"], false);
    assert_eq!(
        source.execute(json!({"operation":"status"})).unwrap()["index_id"],
        status["index_id"]
    );
}
