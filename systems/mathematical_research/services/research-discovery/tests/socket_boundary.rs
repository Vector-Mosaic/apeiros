use rh_research_discovery::{Engine, sha256};
use serde_json::{Value, json};
use std::fs;
use std::io::{BufRead, BufReader, Write};
use std::os::unix::fs::DirBuilderExt;
use std::os::unix::net::UnixStream;
use std::process::{Child, Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

struct Process(Child);
impl Drop for Process {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}
fn start(path: &std::path::Path, value: Value) -> BufReader<UnixStream> {
    let mut socket = UnixStream::connect(path).unwrap();
    socket
        .set_read_timeout(Some(Duration::from_secs(5)))
        .unwrap();
    serde_json::to_writer(&mut socket, &value).unwrap();
    socket.write_all(b"\n").unwrap();
    socket.flush().unwrap();
    BufReader::new(socket)
}
fn response(stream: &mut BufReader<UnixStream>) -> Value {
    let mut line = String::new();
    stream.read_line(&mut line).unwrap();
    serde_json::from_str(&line).unwrap()
}
fn request(path: &std::path::Path, value: Value) -> Value {
    response(&mut start(path, value))
}

fn check_reader_binding(reader: &std::path::Path, reference: &Value) {
    let mut query = json!({"operation":"search","query":"mathematics","corpora":["external"],
                             "announce_selection":true,"id":"try"});
    for matching in ["text", "literal"] {
        query["matching"] = json!(matching);
        let mut stream = start(reader, query.clone());
        let bound = response(&mut stream);
        assert_eq!(
            bound,
            json!({"status":"search_bound","index_id":reference["index_id"],
            "snapshot":reference["snapshot"],"recipe_id":null,"ranking_profile":null})
        );
        let terminal = response(&mut stream);
        assert_eq!(terminal["id"], "try");
        assert_eq!(terminal["status"], "ok");
        for key in ["index_id", "snapshot", "recipe_id", "ranking_profile"] {
            assert_eq!(terminal.get(key), bound.get(key));
        }
        assert_eq!(
            terminal["items"][0]["handle"],
            reference["items"][0]["handle"]
        );
        // A non-opting request on the same connection still gets one line.
        stream
            .get_mut()
            .write_all(b"{\"operation\":\"status\"}\n")
            .unwrap();
        assert_eq!(response(&mut stream)["operation"], "status");
    }
    // Binding failures return only an error, never a usable cursor position.
    for (key, value, code) in [
        ("query", json!("\"unterminated"), "invalid_request"),
        ("index_id", json!("wrong"), "index_identity_mismatch"),
        ("matching", json!("description"), "embedding_unavailable"),
        ("operation", json!("ingest_source"), "operation_not_allowed"),
    ] {
        let mut invalid = query.clone();
        invalid["matching"] = json!("text");
        invalid[key] = value;
        let rejected = request(reader, invalid);
        assert_eq!(rejected["id"], "try");
        assert_eq!(rejected["error"]["code"], code);
    }
}
#[test]
fn private_reader_refuses_all_administrative_effects_and_shutdown_removes_only_owned_sockets() {
    let root =
        std::env::temp_dir().join(format!("rh-discovery-socket-test-{}", std::process::id()));
    fs::DirBuilder::new().mode(0o700).create(&root).unwrap();
    let database = root.join("index.sqlite");
    drop(Engine::open(&database, true).unwrap());
    let reader = root.join("reader.sock");
    let admin = root.join("admin.sock");
    let mut process = Process(
        Command::new(env!("CARGO_BIN_EXE_rh-research-discovery"))
            .args(["serve", "--database"])
            .arg(&database)
            .arg("--socket")
            .arg(&reader)
            .args(["--writable", "--admin-socket"])
            .arg(&admin)
            .stdout(Stdio::null())
            .stderr(Stdio::inherit())
            .spawn()
            .unwrap(),
    );
    let until = Instant::now() + Duration::from_secs(5);
    while !reader.exists() || !admin.exists() {
        assert!(Instant::now() < until, "daemon did not bind endpoints");
        assert!(process.0.try_wait().unwrap().is_none(), "daemon ended");
        thread::sleep(Duration::from_millis(20));
    }
    let source = json!({"source_id":"one","corpus":"external","original":{"sha256":sha256(b"exact mathematics"),"media_type":"text/plain"},"metadata":{},"passages":[{"passage_id":"one","ordinal":0,"text":"exact mathematics","representation":"source_text","location":{}}]});
    let write = json!({"id":"write1","operation":"ingest_source","source":source});
    let denied = request(&reader, write.clone());
    assert_eq!(denied["error"]["code"], "operation_not_allowed");
    assert_eq!(denied["id"], "write1");
    assert_eq!(
        request(&reader, json!({"operation":"prewarm"}))["error"]["code"],
        "operation_not_allowed"
    );
    assert_eq!(request(&admin, write)["status"], "ok");
    let result = request(
        &reader,
        json!({"operation":"search","query":"mathematics","matching":"literal","corpora":["external"]}),
    );
    assert_eq!(result["items"].as_array().unwrap().len(), 1);
    check_reader_binding(&reader, &result);
    let handle = &result["items"][0]["handle"];
    let headers = json!({"operation":"external_source_headers","index_id":result["index_id"],
        "snapshot":result["snapshot"],"handles":vec![handle;1024]});
    let reply = request(&reader, headers.clone());
    assert_eq!(reply["status"], "ok");
    let items = reply["items"].as_array().unwrap();
    assert_eq!(items.len(), 1024);
    let expected = json!({"handle":handle,"source":{"source_id":"one","corpus":"external",
                                                     "metadata":{},"original":{}}});
    assert!(items.iter().all(|item| item == &expected));
    assert_eq!(
        request(&admin, headers)["error"]["code"],
        "operation_not_allowed"
    );
    assert_eq!(
        request(
            &reader,
            json!({"operation":"prepare_original","source":source})
        )["error"]["code"],
        "operation_not_allowed"
    );
    // Hold an in-progress response larger than a normal socket buffer.
    // Another reader and the administrative endpoint must remain responsive,
    // and a graceful stop must drain this already admitted response intact.
    let text = "held passage ".repeat(100_000);
    let digest = sha256(text.as_bytes());
    let large = json!({"source_id":"held","corpus":"external","metadata":{},
        "original":{"sha256":digest,"media_type":"text/plain"},
        "passages":[{"passage_id":"p","ordinal":0,"text":text,
                     "representation":"source_text","location":{}}]});
    assert_eq!(
        request(&admin, json!({"operation":"ingest_source","source":large}))["status"],
        "ok"
    );
    let mut held = start(
        &reader,
        json!({"operation":"search","query":"held","corpora":["external"],
            "matching":"literal","announce_selection":true}),
    );
    let selected = response(&mut held);
    assert_eq!(selected["status"], "search_bound");
    assert!(!held.fill_buf().unwrap().is_empty());
    for endpoint in [&reader, &admin] {
        let status = request(endpoint, json!({"operation":"status"}));
        assert_eq!(status["snapshot"], selected["snapshot"]);
    }
    unsafe {
        libc::kill(process.0.id() as i32, libc::SIGTERM);
    }
    let until = Instant::now() + Duration::from_secs(5);
    while reader.exists() || admin.exists() {
        assert!(Instant::now() < until, "daemon kept admitting requests");
        thread::sleep(Duration::from_millis(5));
    }
    let terminal = response(&mut held);
    assert_eq!(terminal["snapshot"], selected["snapshot"]);
    let received = terminal["items"][0]["passage"]["text"].as_str().unwrap();
    assert_eq!(sha256(received.as_bytes()), digest);
    drop(held);
    loop {
        if process.0.try_wait().unwrap().is_some() {
            break;
        }
        assert!(Instant::now() < until, "drained daemon did not stop");
        thread::sleep(Duration::from_millis(20));
    }
    assert!(!reader.exists());
    assert!(!admin.exists());
    assert!(database.exists());
    fs::remove_dir_all(root).unwrap();
}
