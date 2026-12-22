use super::*;
use crate::population::MISSION_SCOPE;
use flate2::Compression;
use flate2::write::ZlibEncoder;
use std::io::Write;

fn fixture(run: impl FnOnce(&mut Engine)) {
    let root = std::env::temp_dir().join(format!(
        "transport-{}-{:?}",
        std::process::id(),
        std::thread::current().id()
    ));
    std::fs::create_dir(&root).unwrap();
    let mut engine = Engine::open(&root.join("discovery.sqlite"), true).unwrap();
    run(&mut engine);
    drop(engine);
    std::fs::remove_dir_all(root).unwrap();
}

fn zlib(txt: &str) -> Vec<u8> {
    let mut compressor = ZlibEncoder::new(Vec::new(), Compression::default());
    compressor.write_all(txt.as_bytes()).unwrap();
    compressor.finish().unwrap()
}

fn add(engine: &mut Engine, commit: i64, seq: usize, name: &str, content: &str) -> String {
    let handle = format!("capture-artifact:scientific-{commit}#{seq}");
    let source = json!({"source_id":format!("input-{commit}-{seq}"),"work_id":handle,
        "corpus":"internal","mission_id":"m","source_commit":commit,"title":name,
        "availability":"available","relations":[],
        "metadata":{"source_family":"capture_artifacts","source_handle":handle,"capture_handle":handle,
           "project_id":"p","root_identity":"r"},
        "original":{"media_type":"application/octet-stream","encoding":null,"sha256":sha256(content.as_bytes()),"locator":handle},
        "passages":[{"ordinal":0,"passage_id":"text-0","text":content,"representation":"captured_text",
            "location":{"utf8_start":0,"utf8_end":content.len()}}]});
    let saved = engine
        .execute(json!({"operation":"ingest_source","source":source}))
        .unwrap();
    format!("rd1:{}:text-0", saved["record_id"].as_str().unwrap())
}

fn declare(engine: &mut Engine, cut: i64, legacy: bool) -> Value {
    let root = json!({"mission_id":"m","project_id":"p","root_identity":"r"});
    let scope = format!("internal:{}", sha256(&serde_json::to_vec(&root).unwrap()));
    let mut body = root;
    body["corpus"] = json!("internal");
    body["indexed_project_commit"] = json!(cut);
    if !legacy {
        body["recipe"] = json!("core-authorized-linked-semantic-units-v3");
        body["included_source_families"] = json!(["capture_artifacts"]);
    }
    engine
        .execute(json!({"operation":"set_coverage","scope":scope,"coverage":body}))
        .unwrap()
}

fn view(engine: &Engine) -> (String, String) {
    let rows = engine
        .db
        .rows("SELECT source_id,record_id FROM capture_projections", &[])
        .unwrap();
    assert_eq!(rows.len(), 1);
    (
        rows[0][0].text().unwrap().into(),
        format!("rd1:{}:transport-0", rows[0][1].text().unwrap()),
    )
}

fn state(engine: &mut Engine, id: &str, availability: &str, notices: Value) {
    engine.execute(json!({"operation":"set_source_state","source_id":id,"availability":availability,"notices":notices})).unwrap();
}

fn prepare_vectors(engine: &mut Engine, id: &str, generation: &Value, cut: i64) -> Value {
    for _ in 0..50 {
        let status=engine.execute(json!({"operation":"population_prepare","index_id":engine.index_id,
            "scope":MISSION_SCOPE,"snapshot":generation,"population_id":id,"recipe_id":"test","dimensions":2,
            "project_id":"p","mission_id":"m","root_identity":"r","project_commit_cut":cut,"scan_batch_size":1})).unwrap();
        if status["phase"] != "preparing" {
            return status;
        }
    }
    panic!("transport population cursor did not advance");
}

#[test]
fn history_literals_and_unknown_occurrences_survive_prospective_vector_selection() {
    fixture(|engine| {
        let bytes =
            zlib(r#"{"free/key":[123456789012345678901234567890,42,3,4],"columns":["a","b"]}"#);
        let a = STANDARD.encode(&bytes[..9]);
        let b = STANDARD.encode(&bytes[9..]);
        let exact = add(engine, 10, 1, "data/run00.b64", &a);
        add(engine, 10, 2, "data/run01.b64", &b);
        let old = declare(engine, 10, true);
        let new = declare(engine, 10, false);
        assert_eq!(declare(engine, 10, false)["unchanged"], true);
        let (source, derived) = view(engine);
        let request = json!({"operation":"read","handle":derived});
        let hit = engine.execute(request.clone()).unwrap();
        let text = hit["passage"]["text"].as_str().unwrap();
        assert!(text.contains("free~1key") && text.contains("4 array entries"));
        assert!(text.contains("123456789012345678901234567890"));
        assert_eq!(
            hit["source"]["metadata"]["capture_transport"]["members"]
                .as_array()
                .unwrap()
                .len(),
            2
        );
        assert_eq!(
            engine
                .execute(json!({"operation":"read","handle":exact}))
                .unwrap()["passage"]["text"],
            a
        );
        assert_eq!(
            engine
                .execute(json!({"operation":"read","handle":derived,"snapshot":old["generation"]}))
                .unwrap_err()
                .code,
            "source_not_found"
        );
        let historical = prepare_vectors(engine, "legacy", &old["generation"], 10);
        assert_eq!(historical["target_texts"], 2);
        assert!(historical.get("capture_transport").is_none());
        let current = prepare_vectors(engine, "structural", &new["generation"], 10);
        assert_eq!(current["target_texts"], 1);
        assert_eq!(current["capture_transport"]["encoded_parts"], 2);
        assert_eq!(current["capture_transport"]["structured_json"], 1);
        // Another exact same text in ordinary prose stays vector eligible.
        add(engine, 11, 0, "ordinary.md", &a);
        let later = declare(engine, 11, false);
        let next = prepare_vectors(engine, "another", &later["generation"], 11);
        assert_eq!(next["target_texts"], 2);
        let coverage = engine
            .scoped_coverage(
                &json!({"project_id":"p","mission_id":"m","root_identity":"r"}),
                engine.generation().unwrap(),
            )
            .unwrap();
        assert_eq!(
            coverage[0]["capture_transport"]["candidate_commits_checked"],
            0
        );
        state(engine, "input-10-2", "quarantined", json!([]));
        assert_eq!(
            engine.execute(request.clone()).unwrap_err().code,
            "source_unavailable"
        );
        state(engine, &source, "disposed", json!([]));
        state(engine, "input-10-2", "available", json!([]));
        assert_eq!(
            engine.execute(request.clone()).unwrap_err().code,
            "source_unavailable"
        );
        state(engine, &source, "available", json!([]));
        engine.execute(request.clone()).unwrap();
        state(
            engine,
            "input-10-1",
            "available",
            json!([{"kind":"correction"}]),
        );
        assert_eq!(
            engine.execute(request).unwrap_err().code,
            "source_unavailable"
        );
    })
}

#[test]
fn invalid_or_ambiguous_encodings_and_broken_continuations_keep_raw_behavior() {
    fixture(|engine| {
        let bytes = zlib(r#"{"witness":[1,2,3]}"#);
        add(
            engine,
            4,
            1,
            "a.b64",
            &STANDARD.encode(&bytes[..bytes.len() - 1]),
        );
        add(engine, 4, 2, "b00.b64", &STANDARD.encode(&bytes[..6]));
        add(engine, 4, 3, "b02.b64", &STANDARD.encode(&bytes[6..]));
        let mut padded = bytes.clone();
        padded.push(0);
        add(engine, 4, 4, "c.b64", &STANDARD.encode(padded));
        add(engine, 4, 5, "d.b64", "12345678");
        add(
            engine,
            4,
            6,
            "e.b64",
            &STANDARD.encode(zlib("[1,2] invalid")),
        );
        add(engine, 4, 7, "f.b64", &STANDARD.encode(zlib("not JSON")));
        add(engine, 4, 8, "g.bin", &STANDARD.encode(&bytes));
        add(engine, 4, 9, "h.b64", &STANDARD.encode(&bytes));
        state(engine, "input-4-9", "disposed", json!([]));
        let saved = declare(engine, 4, false);
        let result = prepare_vectors(engine, "unknown", &saved["generation"], 4);
        assert_eq!(result["target_texts"], 8);
        assert_eq!(
            engine
                .db
                .scalar("SELECT COUNT(*) FROM capture_projections", &[])
                .unwrap(),
            0
        );
    })
}

#[test]
fn conflicting_manifests_and_ambiguous_json_pointers_keep_raw_vectors() {
    fixture(|engine| {
        for (commit, conflict) in [
            (1, r#""parts":["wrong.b64"]"#),
            (2, r#""zstd\u005fsha256":"wrong""#),
            (3, r#""file":{"size":15,"size":28}"#),
        ] {
            let mut inner = vec![b'P', b'K', 3, 4, commit as u8];
            inner.resize(1024, 0);
            let packed = zstd::stream::encode_all(inner.as_slice(), 1).unwrap();
            let digest = sha256(&packed);
            let manifest =
                format!(r#"{{{conflict},"parts":["data00.b64"],"zstd_sha256":"{digest}"}}"#);
            add(engine, commit, 0, "data00.b64", &STANDARD.encode(packed));
            add(engine, commit, 1, "manifest.json", &manifest);
        }
        let rest = (0..70)
            .map(|n| format!(r#""other{n}":{n}"#))
            .collect::<Vec<_>>()
            .join(",");
        let tail = format!(r#"{{"a/b":0,{rest},"a\u002fb":1}}"#);
        for (seq, data) in [r#"{"rows":[{"value":1,"value":2}]}"#, tail.as_str()]
            .iter()
            .enumerate()
        {
            add(
                engine,
                4,
                seq,
                &format!("table-{seq}x.b64"),
                &STANDARD.encode(zlib(data)),
            );
        }
        let current = declare(engine, 4, false);
        let jobs = prepare_vectors(engine, "ambiguous", &current["generation"], 4);
        assert_eq!(jobs["target_texts"], 8);
        assert_eq!(
            engine
                .db
                .scalar("SELECT COUNT(*) FROM capture_projections", &[])
                .unwrap(),
            0
        );
    })
}

#[test]
fn bounded_signature_never_opens_archives_and_requires_same_capture_manifest() {
    fixture(|engine| {
        let mut nested = b"PK\x03\x04".to_vec();
        nested.extend_from_slice(b"NEVER_REPUBLISH_MEMBER_TEXT");
        nested.resize(4096, 0);
        let bytes = zstd::stream::encode_all(nested.as_slice(), 1).unwrap();
        let manifest = json!({"parts":["proof-00.b64","proof-01.b64"],"zstd_sha256":sha256(&bytes),
            "label":"recurrence","file":{"path":"sensitive-path","size":1024}})
        .to_string();
        for cut in 1..=3 {
            add(
                engine,
                cut,
                0,
                "proof-00.b64",
                &STANDARD.encode(&bytes[..9]),
            );
            add(
                engine,
                cut,
                1,
                "proof-01.b64",
                &STANDARD.encode(&bytes[9..]),
            );
        }
        add(
            engine,
            2,
            2,
            "info.json",
            &manifest.replace(&sha256(&bytes), &sha256(b"different")),
        );
        add(engine, 3, 2, "info.json", &manifest);
        let saved = declare(engine, 3, false);
        let (_, handle) = view(engine);
        let hit = engine
            .execute(json!({"operation":"read","handle":handle}))
            .unwrap();
        assert_eq!(hit["source"]["source_commit"], 3);
        let text = hit["passage"]["text"].as_str().unwrap();
        assert!(text.contains("ZIP") && text.contains("recurrence"));
        assert!(!text.contains("NEVER_REPUBLISH") && !text.contains("sensitive-path"));
        let result = prepare_vectors(engine, "archive", &saved["generation"], 3);
        assert_eq!(result["capture_transport"]["manifest_only"], 1);
        assert_eq!(result["capture_transport"]["encoded_parts"], 2);
        assert_eq!(result["target_texts"], 5);
        state(engine, "input-3-2", "quarantined", json!([]));
        assert_eq!(
            engine
                .execute(json!({"operation":"read","handle":handle}))
                .unwrap_err()
                .code,
            "source_unavailable"
        );
    })
}
