//! Native runner tests use only a private scripted Unix reader. They do not
//! qualify mathematical retrieval, model quality or a production endpoint.
use serde_json::{Value, json};
use std::fs;
use std::io::{BufRead, BufReader, Write};
use std::os::unix::fs::DirBuilderExt;
use std::os::unix::net::UnixListener;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, Instant};

static NEXT: AtomicU64 = AtomicU64::new(0);
struct Fixture {
    root: PathBuf,
}
impl Fixture {
    fn new() -> Self {
        let root = std::env::temp_dir().join(format!(
            "rh-vector-qualification-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::DirBuilder::new().mode(0o700).create(&root).unwrap();
        let needs = json!({"needs":[
            {"id":"need-a","query":"independent mathematical need A","corpora":["external"],"revision_scope":"current","partition":"development"},
            {"id":"need-b","query":"independent mathematical need B","corpora":["external"],"revision_scope":"current","partition":"development"},
            {"id":"held","query":"held out need must not run by default","corpora":["external"],"revision_scope":"current","partition":"holdout"}
        ]});
        fs::write(root.join("needs.json"), needs.to_string()).unwrap();
        let plan = json!({"source_ref":"scripted-test-source","socket":root.join("reader.sock"),"index_id":"test-index","snapshot":7,"binding":{},"needs_path":root.join("needs.json"),"limit":10,
            "profiles":[{"id":"baseline","ranking_profile":"legacy_cosine_v1"},{"id":"strong"}]});
        fs::write(root.join("plan.json"), plan.to_string()).unwrap();
        Self { root }
    }
    fn path(&self, name: &str) -> PathBuf {
        self.root.join(name)
    }
    fn command(&self) -> Command {
        let mut command = Command::new(env!("CARGO_BIN_EXE_rh-discovery-qualify-retrieval"));
        command
            .arg("--plan")
            .arg(self.path("plan.json"))
            .arg("--output")
            .arg(self.path("results"));
        command.stdout(Stdio::null()).stderr(Stdio::piped());
        command
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.root);
    }
}
fn answer(request: &Value, profile: &str) -> Value {
    json!({"id":request["id"],"status":"ok","index_id":"test-index","snapshot":7,
        "recipe_id":"test-embedding","ranking_profile":profile,"candidate_scope":{"ranking_profile":profile},
        "items":[{"source":{"source_id":"test-source"},"passage":{"text":"scripted candidate"}}]})
}
fn serve<F: FnMut(usize, &Value) -> Value + Send + 'static>(
    socket: &Path,
    count: usize,
    mut handler: F,
) -> thread::JoinHandle<Vec<Value>> {
    let listener = UnixListener::bind(socket).unwrap();
    listener.set_nonblocking(true).unwrap();
    let socket = socket.to_owned();
    thread::spawn(move || {
        let deadline = Instant::now() + Duration::from_secs(15);
        let mut requests = Vec::new();
        while requests.len() < count {
            let (mut stream, _) = match listener.accept() {
                Ok(value) => value,
                Err(error) if error.kind() == std::io::ErrorKind::WouldBlock => {
                    assert!(
                        Instant::now() < deadline,
                        "Expected reader requests did not arrive"
                    );
                    thread::sleep(Duration::from_millis(10));
                    continue;
                }
                Err(error) => panic!("{error}"),
            };
            let mut line = String::new();
            BufReader::new(stream.try_clone().unwrap())
                .read_line(&mut line)
                .unwrap();
            let request: Value = serde_json::from_str(&line).unwrap();
            let response = handler(requests.len(), &request);
            serde_json::to_writer(&mut stream, &response).unwrap();
            stream.write_all(b"\n").unwrap();
            requests.push(request);
        }
        drop(listener);
        fs::remove_file(socket).unwrap();
        requests
    })
}
fn wait(child: &mut Child) -> std::process::ExitStatus {
    let deadline = Instant::now() + Duration::from_secs(15);
    loop {
        if let Some(status) = child.try_wait().unwrap() {
            return status;
        }
        if Instant::now() >= deadline {
            child.kill().unwrap();
            let _ = child.wait();
            panic!("Qualification child did not exit");
        }
        thread::sleep(Duration::from_millis(10));
    }
}

#[test]
fn sigterm_saves_inflight_result_and_resume_reuses_it_without_running_holdout() {
    let fixture = Fixture::new();
    let (seen_tx, seen_rx) = mpsc::channel();
    let (release_tx, release_rx) = mpsc::channel();
    let server = serve(&fixture.path("reader.sock"), 1, move |_, request| {
        seen_tx.send(()).unwrap();
        release_rx.recv_timeout(Duration::from_secs(10)).unwrap();
        answer(request, "legacy_cosine_v1")
    });
    let mut child = fixture.command().spawn().unwrap();
    seen_rx.recv_timeout(Duration::from_secs(10)).unwrap();
    assert_eq!(unsafe { libc::kill(child.id() as i32, libc::SIGTERM) }, 0);
    release_tx.send(()).unwrap();
    assert_eq!(wait(&mut child).code(), Some(130));
    assert_eq!(server.join().unwrap().len(), 1);
    let first = fixture.path("results/need-a--baseline.json");
    let original = fs::read(&first).unwrap();
    let saved: Value = serde_json::from_slice(&original).unwrap();
    assert_eq!(saved["outcome"], "complete");
    let server = serve(&fixture.path("reader.sock"), 3, |_, request| {
        let selected = request["ranking_profile"]
            .as_str()
            .unwrap_or("strong-profile-v1");
        answer(request, selected)
    });
    let result = fixture.command().output().unwrap();
    assert!(
        result.status.success(),
        "{}",
        String::from_utf8_lossy(&result.stderr)
    );
    let requests = server.join().unwrap();
    assert_eq!(requests[0]["id"], "need-a--strong");
    assert_eq!(requests[1]["id"], "need-b--strong");
    assert_eq!(requests[1]["ranking_profile"], "strong-profile-v1");
    assert_eq!(requests[2]["id"], "need-b--baseline");
    assert_eq!(fs::read(&first).unwrap(), original);
    let progress = fs::read_to_string(fixture.path("results/progress.jsonl")).unwrap();
    let events: Vec<Value> = progress
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    assert!(events.iter().any(|event| event["event"] == "stopped"));
    assert!(events.iter().any(|event| event["event"] == "reused"));
    assert_eq!(events.last().unwrap()["event"], "complete");
    assert_eq!(events.last().unwrap()["total"], 4);
    // An already complete invocation makes no new socket calls.
    assert!(fixture.command().output().unwrap().status.success());
}

#[test]
fn changed_plan_refuses_before_any_request_and_preserves_existing_results() {
    let fixture = Fixture::new();
    let server = serve(&fixture.path("reader.sock"), 4, |_, request| {
        answer(
            request,
            request["ranking_profile"]
                .as_str()
                .unwrap_or("strong-profile-v1"),
        )
    });
    assert!(fixture.command().output().unwrap().status.success());
    server.join().unwrap();
    let evidence = fs::read(fixture.path("results/need-a--baseline.json")).unwrap();
    let mut plan: Value =
        serde_json::from_slice(&fs::read(fixture.path("plan.json")).unwrap()).unwrap();
    plan["snapshot"] = json!(8);
    fs::write(fixture.path("plan.json"), plan.to_string()).unwrap();
    let result = fixture.command().output().unwrap();
    assert!(!result.status.success());
    assert!(
        String::from_utf8_lossy(&result.stderr).contains("Refusing to overwrite retained evidence")
    );
    assert_eq!(
        fs::read(fixture.path("results/need-a--baseline.json")).unwrap(),
        evidence
    );
}

#[test]
fn a_changed_observed_profile_is_retained_as_error_and_not_replayed() {
    let fixture = Fixture::new();
    let server = serve(&fixture.path("reader.sock"), 3, |index, request| {
        answer(
            request,
            match index {
                0 => "legacy_cosine_v1",
                1 => "strong-profile-v1",
                _ => "changed-profile",
            },
        )
    });
    let result = fixture.command().output().unwrap();
    assert!(!result.status.success());
    assert!(String::from_utf8_lossy(&result.stderr).contains("Selected ranking profile changed"));
    server.join().unwrap();
    let path = fixture.path("results/need-b--strong.json");
    let saved: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    assert_eq!(saved["outcome"], "failed");
    assert_eq!(saved["request"]["ranking_profile"], "strong-profile-v1");
    assert_eq!(saved["response"]["ranking_profile"], "changed-profile");
    let result = fixture.command().output().unwrap();
    assert!(!result.status.success());
    assert!(String::from_utf8_lossy(&result.stderr).contains("no replay performed"));
}
