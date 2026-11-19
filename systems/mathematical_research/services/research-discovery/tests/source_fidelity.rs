use rh_research_discovery::{Engine, sha256, sqlite::Db};
use serde_json::{Value, json};
use std::fs;
use std::os::unix::fs::DirBuilderExt;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};

static SERIAL: AtomicU64 = AtomicU64::new(0);
struct Directory(PathBuf);
impl Directory {
    fn new() -> Self {
        let path = std::env::temp_dir().join(format!(
            "rh-fidelity-{}-{}",
            std::process::id(),
            SERIAL.fetch_add(1, Ordering::Relaxed)
        ));
        fs::DirBuilder::new().mode(0o700).create(&path).unwrap();
        Self(path)
    }
    fn index(&self) -> PathBuf {
        self.0.join("index.sqlite")
    }
}
impl Drop for Directory {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}
fn source(id: &str, description: &str) -> Value {
    json!({"source_id":id,"work_id":id,"version":"fixture-v1","title":"Exact source fidelity fixture","corpus":"external",
        "original":{"kind":"dataset","sha256":sha256(b"unchanged original dataset"),"media_type":"text/plain","locator":"fixture"},
        "availability":"available","qualifications":[],"relations":[],"metadata":{},
        "passages":[
            {"passage_id":"statement-1","ordinal":0,"text":"bounded integral hypothesis","representation":"theorem_statement","location":{"theorem_id":"1"},"extraction_recipe":"fixture","qualifications":[]},
            {"passage_id":"slogan-1","ordinal":1,"text":description,"representation":"generated_description","location":{"theorem_id":"1"},"extraction_recipe":"fixture","qualifications":[]}]})
}
fn put(engine: &mut Engine, source: Value) -> Value {
    engine
        .execute(json!({"operation":"ingest_source","source":source}))
        .unwrap()
}
fn notice(record: &Value) -> Value {
    json!({"kind":"derived_representation_defect","schema":"rh.source_fidelity_notice.v1",
        "record_id":record["record_id"],"passage_id":"slogan-1","text_sha256":sha256(b"bounded ordinates hypothesis"),
        "effect":"exclude_discovery","reason":"Description changes the bounded quantity from the integral to zero ordinates; unsuitable for reliance.",
        "evidence":[format!("rd1:{}:statement-1",record["record_id"].as_str().unwrap())],"checked_by":"fixture","checked_at":"2026-11-17"})
}
fn state(engine: &mut Engine, id: &str, notices: Value) -> Value {
    engine.execute(json!({"operation":"set_source_state","source_id":id,"availability":"available","notices":notices})).unwrap()
}
fn search(engine: &mut Engine, matching: &str, snapshot: Option<i64>) -> Value {
    let mut request = json!({"operation":"search","matching":matching,"corpora":["external"],"query":"hypothesis","limit":20});
    if matching == "description" {
        request["recipe_id"] = "fixture".into();
        request["query_vector"] = json!([1.0, 0.0]);
    }
    if let Some(snapshot) = snapshot {
        request["snapshot"] = snapshot.into();
    }
    engine.execute(request).unwrap()
}

#[test]
fn exact_defect_suppresses_discovery_not_siblings_or_historical_reads() {
    let dir = Directory::new();
    let mut engine = Engine::open(&dir.index(), true).unwrap();
    let original = put(&mut engine, source("paper", "bounded ordinates hypothesis"));
    engine
        .execute(
            json!({"operation":"put_embeddings","recipe_id":"fixture","dimensions":2,"items":[
        {"text_sha256":sha256(b"bounded ordinates hypothesis"),"vector":[1.0,0.0]},
        {"text_sha256":sha256(b"bounded integral hypothesis"),"vector":[0.8,0.6]}]}),
        )
        .unwrap();
    let before = search(&mut engine, "literal", None);
    assert_eq!(before["items"].as_array().unwrap().len(), 2);
    let n = notice(&original);
    let updated = state(&mut engine, "paper", json!([n]));
    let replay = state(&mut engine, "paper", json!([notice(&original)]));
    assert_eq!(replay["unchanged"], true);
    assert_eq!(replay["generation"], updated["generation"]);
    for method in ["literal", "text", "description"] {
        for snapshot in [None, before["snapshot"].as_i64()] {
            let result = search(&mut engine, method, snapshot);
            assert_eq!(
                result["items"].as_array().unwrap().len(),
                1,
                "{method}: {result}"
            );
            assert_eq!(result["items"][0]["passage"]["passage_id"], "statement-1");
            if method != "text" {
                // Current notices constrain delivery even when the pinned
                // generation still counted both representations as eligible.
                let expected = if snapshot.is_some() { 2 } else { 1 };
                assert_eq!(
                    result["coverage"]["indexed_passages_in_selected_scope"],
                    expected
                );
            }
        }
    }
    let handle = format!("rd1:{}:slogan-1", original["record_id"].as_str().unwrap());
    let read = engine
        .execute(json!({"operation":"read","handle":handle,"snapshot":before["snapshot"]}))
        .unwrap();
    assert_eq!(read["passage"]["text"], "bounded ordinates hypothesis");
    assert_eq!(
        read["known_notices"][0]["reason"],
        notice(&original)["reason"]
    );
    assert!(read["notices_generation"].as_i64().unwrap() > before["snapshot"].as_i64().unwrap());
    // Same source/passage identity with corrected bytes is not blanket banned.
    put(
        &mut engine,
        source("paper", "bounded integral corrected hypothesis"),
    );
    let result = search(&mut engine, "text", None);
    assert!(
        result["items"]
            .as_array()
            .unwrap()
            .iter()
            .any(|v| v["passage"]["text"] == "bounded integral corrected hypothesis")
    );
    assert!(
        !result["items"]
            .as_array()
            .unwrap()
            .iter()
            .any(|v| v["passage"]["text"] == "bounded ordinates hypothesis")
    );
}

#[test]
fn mismatched_notice_cannot_change_state_or_exclude_other_sources() {
    let dir = Directory::new();
    let mut engine = Engine::open(&dir.index(), true).unwrap();
    let original = put(&mut engine, source("paper", "bounded ordinates hypothesis"));
    put(&mut engine, source("other", "bounded ordinates hypothesis"));
    for (id, n) in [
        ("other", notice(&original)),
        ("paper", {
            let mut n = notice(&original);
            n["text_sha256"] = sha256(b"different").into();
            n
        }),
    ] {
        let err=engine.execute(json!({"operation":"set_source_state","source_id":id,"availability":"available","notices":[n]})).unwrap_err();
        assert_eq!(err.code, "invalid_source_fidelity_notice");
    }
    let db = Db::open(&dir.index(), false).unwrap();
    assert_eq!(
        db.scalar("SELECT COUNT(*) FROM source_passage_fidelity", &[])
            .unwrap(),
        0
    );
    state(&mut engine, "paper", json!([notice(&original)]));
    for (source_id, expected) in [("other", 2), ("paper", 1), ("absent", 0)] {
        let page = engine
            .execute(json!({
                "operation":"search","matching":"literal","query":"no such passage",
                "corpora":["external"],"source_ids":[source_id]
            }))
            .unwrap();
        assert!(page["items"].as_array().unwrap().is_empty());
        assert_eq!(
            page["coverage"]["indexed_passages_in_selected_scope"],
            expected
        );
    }
    let result = search(&mut engine, "text", None);
    assert!(
        result["items"]
            .as_array()
            .unwrap()
            .iter()
            .any(|v| v["source_id"] == "other" && v["passage"]["passage_id"] == "slogan-1")
    );
}

#[test]
fn additive_projection_recovery_preserves_notices_and_source_generations() {
    let dir = Directory::new();
    let mut engine = Engine::open(&dir.index(), true).unwrap();
    let original = put(&mut engine, source("paper", "bounded ordinates hypothesis"));
    state(&mut engine, "paper", json!([notice(&original)]));
    drop(engine);
    let db = Db::open(&dir.index(), true).unwrap();
    let generation = db
        .scalar(
            "SELECT CAST(value AS INTEGER) FROM meta WHERE key='generation'",
            &[],
        )
        .unwrap();
    db.exec("DROP TABLE source_passage_fidelity; DELETE FROM meta WHERE key='source_fidelity_projection_v1';").unwrap();
    drop(db);
    let mut engine = Engine::open(&dir.index(), true).unwrap();
    let db = Db::open(&dir.index(), false).unwrap();
    assert_eq!(
        db.scalar(
            "SELECT CAST(value AS INTEGER) FROM meta WHERE key='generation'",
            &[]
        )
        .unwrap(),
        generation
    );
    assert_eq!(db.scalar("SELECT COUNT(*) FROM passages", &[]).unwrap(), 2);
    assert_eq!(
        db.scalar("SELECT COUNT(*) FROM source_passage_fidelity", &[])
            .unwrap(),
        1
    );
    assert_eq!(
        search(&mut engine, "text", None)["items"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    // Explicit notice removal makes fresh discovery eligible; the historical
    // state/projection are still present for pinned candidate selection.
    state(&mut engine, "paper", json!([]));
    assert_eq!(
        search(&mut engine, "text", None)["items"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
    assert_eq!(
        db.scalar("SELECT COUNT(*) FROM source_passage_fidelity", &[])
            .unwrap(),
        1
    );
}
