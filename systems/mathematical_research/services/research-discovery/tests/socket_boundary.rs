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
fn request(path: &std::path::Path, value: Value) -> Value {
    let mut socket = UnixStream::connect(path).unwrap();
    socket
        .set_read_timeout(Some(Duration::from_secs(5)))
        .unwrap();
    serde_json::to_writer(&mut socket, &value).unwrap();
    socket.write_all(b"\n").unwrap();
    socket.flush().unwrap();
    let mut line = String::new();
    BufReader::new(socket).read_line(&mut line).unwrap();
    serde_json::from_str(&line).unwrap()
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
    assert_eq!(
        request(
            &reader,
            json!({"operation":"prepare_original","source":source})
        )["error"]["code"],
        "operation_not_allowed"
    );
    unsafe {
        libc::kill(process.0.id() as i32, libc::SIGTERM);
    }
    let until = Instant::now() + Duration::from_secs(5);
    loop {
        if process.0.try_wait().unwrap().is_some() {
            break;
        }
        assert!(Instant::now() < until, "idle daemon did not stop");
        thread::sleep(Duration::from_millis(20));
    }
    assert!(!reader.exists());
    assert!(!admin.exists());
    assert!(database.exists());
    fs::remove_dir_all(root).unwrap();
}
