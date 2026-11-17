//! Read-only paired semantic retrieval evidence. This records returned leads;
//! it does not decide mathematical applicability or establish complete recall.
//! SIGTERM/SIGINT finish the current request and its durable result, then stop.
use rh_research_discovery::sha256;
use serde::Deserialize;
use serde_json::{Value, json};
use std::collections::{BTreeMap, HashSet};
use std::fs::{self, File, OpenOptions};
use std::io::{BufRead, BufReader, Write};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt, PermissionsExt};
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::time::{Instant, SystemTime, UNIX_EPOCH};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
static STOP: AtomicBool = AtomicBool::new(false);
static TEMP_ID: AtomicU64 = AtomicU64::new(0);
const SCHEMA: &str = "rh-paired-vector-qualification-v1";
extern "C" fn stop(_: libc::c_int) {
    STOP.store(true, Ordering::Relaxed);
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Profile {
    id: String,
    #[serde(default)]
    ranking_profile: Option<String>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Plan {
    socket: PathBuf,
    index_id: String,
    snapshot: u64,
    binding: BTreeMap<String, Value>,
    needs_path: PathBuf,
    profiles: Vec<Profile>,
    limit: u64,
    #[serde(default)]
    recipe_id: Option<String>,
    #[serde(default = "development")]
    partitions: Vec<String>,
    /// Attribution to the exact admitted source; the running binary is also hashed.
    source_ref: String,
}
fn development() -> Vec<String> {
    vec!["development".into()]
}
fn identifier(value: &str) -> bool {
    !value.is_empty()
        && value
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
}
fn absolute(path: &Path) -> Result<()> {
    if !path.is_absolute() {
        return Err(format!("Absolute path required: {}", path.display()).into());
    }
    Ok(())
}
fn timestamp() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis()
}
fn read_json(path: &Path) -> Result<Value> {
    if fs::symlink_metadata(path)?.file_type().is_symlink() {
        return Err(format!("Refusing symlink: {}", path.display()).into());
    }
    Ok(serde_json::from_slice(&fs::read(path)?)?)
}
fn save(path: &Path, value: &Value, replace: bool) -> Result<()> {
    if path.exists() && !replace {
        if read_json(path)? == *value {
            return Ok(());
        }
        return Err(format!(
            "Refusing to overwrite retained evidence: {}",
            path.display()
        )
        .into());
    }
    if path
        .symlink_metadata()
        .is_ok_and(|m| m.file_type().is_symlink())
    {
        return Err("Refusing a symlink evidence destination".into());
    }
    let temporary = path.with_extension(format!(
        "json.{}.{}.pending",
        std::process::id(),
        TEMP_ID.fetch_add(1, Ordering::Relaxed)
    ));
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&temporary)?;
    serde_json::to_writer_pretty(&mut file, value)?;
    file.write_all(b"\n")?;
    file.sync_all()?;
    fs::rename(&temporary, path)?;
    File::open(path.parent().ok_or("Evidence parent missing")?)?.sync_all()?;
    Ok(())
}
struct Output {
    root: PathBuf,
    _lock: File,
    progress: File,
}
impl Output {
    fn open(root: &Path, manifest: &Value) -> Result<Self> {
        absolute(root)?;
        if !root.exists() {
            fs::DirBuilder::new().mode(0o700).create(root)?;
        }
        let metadata = fs::symlink_metadata(root)?;
        if !metadata.is_dir()
            || metadata.permissions().mode() & 0o077 != 0
            || metadata.uid() != unsafe { libc::geteuid() }
            || root.canonicalize()? != root
        {
            return Err("Output must be an exact private directory owned by this principal".into());
        }
        let lock = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .mode(0o600)
            .custom_flags(libc::O_NOFOLLOW)
            .open(root.join("run.lock"))?;
        if unsafe { libc::flock(lock.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } != 0 {
            return Err("Another qualification process owns this output".into());
        }
        let manifest_path = root.join("manifest.json");
        if !manifest_path.exists()
            && fs::read_dir(root)?
                .any(|entry| entry.is_ok_and(|entry| entry.file_name() != "run.lock"))
        {
            return Err("Unbound existing output; no evidence was replaced".into());
        }
        save(&manifest_path, manifest, false)?;
        let progress = OpenOptions::new()
            .append(true)
            .create(true)
            .mode(0o600)
            .custom_flags(libc::O_NOFOLLOW)
            .open(root.join("progress.jsonl"))?;
        Ok(Self {
            root: root.to_owned(),
            _lock: lock,
            progress,
        })
    }
    fn emit(&mut self, mut value: Value) -> Result<()> {
        value["unix_ms"] = json!(timestamp());
        writeln!(self.progress, "{value}")?;
        self.progress.sync_all()?;
        println!("{value}");
        Ok(())
    }
}
fn exchange(socket: &Path, request: &Value) -> Result<Value> {
    let mut stream = UnixStream::connect(socket)?;
    serde_json::to_writer(&mut stream, request)?;
    stream.write_all(b"\n")?;
    stream.flush()?;
    let mut response = String::new();
    if BufReader::new(stream).read_line(&mut response)? == 0 || !response.ends_with('\n') {
        return Err("Reader closed without a complete response; no retry was attempted".into());
    }
    Ok(serde_json::from_str(&response)?)
}
fn returned_profile(response: &Value) -> Option<&str> {
    response
        .get("ranking_profile")
        .and_then(Value::as_str)
        .or_else(|| {
            response
                .pointer("/candidate_scope/ranking_profile")
                .and_then(Value::as_str)
        })
}
fn validate_response(
    response: &Value,
    request: &Value,
    profile: &Profile,
    bound: &BTreeMap<String, String>,
    plan: &Plan,
) -> Result<String> {
    if response["status"] != "ok" {
        return Err("Discovery request failed; inspect its retained error before recovery".into());
    }
    if response["id"] != request["id"]
        || response["index_id"] != plan.index_id
        || response["snapshot"] != plan.snapshot
        || !response["items"].is_array()
        || plan
            .recipe_id
            .as_ref()
            .is_some_and(|id| response["recipe_id"] != *id)
    {
        return Err("Discovery response identity or shape differs from the frozen request".into());
    }
    let observed = returned_profile(response)
        .filter(|value| !value.is_empty())
        .ok_or("Discovery response omitted its ranking identity")?;
    let expected = profile
        .ranking_profile
        .as_ref()
        .or_else(|| bound.get(&profile.id));
    if expected.is_some_and(|expected| expected != observed) {
        return Err("Selected ranking profile changed; results were not silently combined".into());
    }
    Ok(observed.into())
}
fn run(plan_path: &Path, output: &Path) -> Result<bool> {
    absolute(plan_path)?;
    let plan_bytes = fs::read(plan_path)?;
    let plan: Plan = serde_json::from_slice(&plan_bytes)?;
    absolute(&plan.socket)?;
    absolute(&plan.needs_path)?;
    if plan.index_id.is_empty()
        || plan.source_ref.is_empty()
        || plan.limit == 0
        || plan.profiles.is_empty()
    {
        return Err("Plan needs an index, source reference, positive result limit and at least one profile".into());
    }
    let binding_keys = [
        "project_id",
        "mission_id",
        "root_identity",
        "project_commit_cut",
    ];
    if plan
        .binding
        .keys()
        .any(|key| !binding_keys.contains(&key.as_str()))
    {
        return Err(
            "Binding may contain only project_id, mission_id, root_identity and project_commit_cut"
                .into(),
        );
    }
    let mut identifiers = HashSet::new();
    for profile in &plan.profiles {
        if !identifier(&profile.id) || !identifiers.insert(profile.id.clone()) {
            return Err("Profile IDs must be distinct filename-safe identifiers".into());
        }
        if profile
            .ranking_profile
            .as_ref()
            .is_some_and(|s| s.is_empty())
        {
            return Err("An explicit ranking profile cannot be empty".into());
        }
    }
    let needs_bytes = fs::read(&plan.needs_path)?;
    let needs_document: Value = serde_json::from_slice(&needs_bytes)?;
    let all_needs = needs_document["needs"]
        .as_array()
        .ok_or("Needs document requires a needs array")?;
    let needs: Vec<&Value> = all_needs
        .iter()
        .filter(|need| {
            need["partition"]
                .as_str()
                .is_some_and(|p| plan.partitions.iter().any(|chosen| chosen == p))
        })
        .collect();
    if needs.is_empty() || plan.partitions.is_empty() {
        return Err("Selected partitions contain no needs".into());
    }
    identifiers.clear();
    for need in &needs {
        let id = need["id"]
            .as_str()
            .filter(|s| identifier(s))
            .ok_or("Need ID is invalid")?;
        if !identifiers.insert(id.to_owned())
            || need["query"].as_str().is_none_or(|s| s.trim().is_empty())
        {
            return Err("Need IDs must be unique and queries nonempty".into());
        }
        let corpora = need["corpora"]
            .as_array()
            .filter(|v| !v.is_empty())
            .ok_or("Need requires corpora")?;
        if corpora
            .iter()
            .any(|c| !matches!(c.as_str(), Some("internal" | "external")))
            || !matches!(
                need["revision_scope"].as_str(),
                Some("current" | "retained")
            )
        {
            return Err("Need corpus or revision scope is invalid".into());
        }
        if corpora.iter().any(|c| c == "internal")
            && binding_keys.iter().any(|k| !plan.binding.contains_key(*k))
        {
            return Err("Internal need requires the complete exact scientific binding".into());
        }
    }
    let manifest = json!({
        "schema":SCHEMA,"plan_sha256":sha256(&plan_bytes),"plan":serde_json::from_slice::<Value>(&plan_bytes)?,
        "needs_sha256":sha256(&needs_bytes),"runner_sha256":sha256(&fs::read(std::env::current_exe()?)?),
        "selected_needs":needs.iter().map(|n| &n["id"]).collect::<Vec<_>>(),
        "meaning":"Read-only paired vector retrieval evidence; mathematical usefulness requires source-backed assessment."
    });
    let mut out = Output::open(output, &manifest)?;
    let profile_path = output.join("profiles.json");
    let mut bound: BTreeMap<String, String> = if profile_path.exists() {
        serde_json::from_value(read_json(&profile_path)?)?
    } else {
        BTreeMap::new()
    };
    if bound
        .keys()
        .any(|id| !plan.profiles.iter().any(|p| &p.id == id))
    {
        return Err("Retained profile bindings do not belong to the frozen plan".into());
    }
    let total = needs.len() * plan.profiles.len();
    let mut completed = 0usize;
    let started = Instant::now();
    out.emit(
        json!({"event":"started","total":total,"completed":completed,"partitions":plan.partitions}),
    )?;
    for (need_index, need) in needs.iter().enumerate() {
        let mut order: Vec<usize> = (0..plan.profiles.len()).collect();
        order.rotate_left(need_index % plan.profiles.len());
        for profile_index in order {
            let profile = &plan.profiles[profile_index];
            let need_id = need["id"].as_str().unwrap();
            let result_path = out.root.join(format!("{need_id}--{}.json", profile.id));
            let mut request = json!({"operation":"search","id":format!("{need_id}--{}",profile.id),
                "index_id":plan.index_id,"snapshot":plan.snapshot,"query":need["query"],
                "matching":"description","corpora":need["corpora"],"revision_scope":need["revision_scope"],"limit":plan.limit});
            for (key, value) in &plan.binding {
                request[key] = value.clone();
            }
            if let Some(recipe) = &plan.recipe_id {
                request["recipe_id"] = json!(recipe);
            }
            if let Some(ranking) = profile
                .ranking_profile
                .as_ref()
                .or_else(|| bound.get(&profile.id))
            {
                request["ranking_profile"] = json!(ranking);
            }
            if result_path.exists() {
                let saved = read_json(&result_path)?;
                let mut expected = request.clone();
                // The first default-profile request precedes discovery of its
                // exact identity. Its returned identity is checked below.
                if profile.ranking_profile.is_none()
                    && saved["request"].get("ranking_profile").is_none()
                {
                    expected.as_object_mut().unwrap().remove("ranking_profile");
                }
                if saved["manifest_sha256"] != sha256(&serde_json::to_vec(&manifest)?)
                    || saved["request"] != expected
                    || saved["request_sha256"] != sha256(&serde_json::to_vec(&saved["request"])?)
                    || saved["outcome"] != "complete"
                {
                    return Err(format!(
                        "Retained result differs or failed: {}; no replay performed",
                        result_path.display()
                    )
                    .into());
                }
                let observed =
                    validate_response(&saved["response"], &expected, profile, &bound, &plan)?;
                if bound.insert(profile.id.clone(), observed).is_none() {
                    save(&profile_path, &json!(bound), true)?;
                }
                completed += 1;
                out.emit(json!({"event":"reused","need":need_id,"profile":profile.id,"completed":completed,"total":total}))?;
                continue;
            }
            if STOP.load(Ordering::Relaxed) {
                out.emit(json!({"event":"stopped","completed":completed,"total":total,"elapsed_seconds":started.elapsed().as_secs_f64(),"resume":"Run the same plan and output; committed results are reused."}))?;
                return Ok(false);
            }
            out.emit(json!({"event":"request_started","need":need_id,"profile":profile.id,"completed":completed,"total":total}))?;
            let request_started = Instant::now();
            let response_result = exchange(&plan.socket, &request);
            let elapsed = request_started.elapsed().as_secs_f64();
            let (response, transport_error) = match response_result {
                Ok(response) => (response, None),
                Err(error) => (Value::Null, Some(error.to_string())),
            };
            let validation = if let Some(error) = &transport_error {
                Err(error.clone().into())
            } else {
                validate_response(&response, &request, profile, &bound, &plan)
            };
            let error = validation.as_ref().err().map(ToString::to_string);
            let saved = json!({"schema":SCHEMA,"manifest_sha256":sha256(&serde_json::to_vec(&manifest)?),
                "request_sha256":sha256(&serde_json::to_vec(&request)?),"request":request,"response":response,
                "wall_seconds":elapsed,"outcome":if error.is_none(){"complete"}else{"failed"},"error":error});
            save(&result_path, &saved, false)?;
            match validation {
                Ok(observed) => {
                    if bound.insert(profile.id.clone(), observed).is_none() {
                        save(&profile_path, &json!(bound), true)?;
                    }
                    completed += 1;
                    out.emit(json!({"event":"request_completed","need":need_id,"profile":profile.id,"completed":completed,"total":total,"wall_seconds":elapsed,"elapsed_seconds":started.elapsed().as_secs_f64()}))?;
                }
                Err(error) => {
                    out.emit(json!({"event":"failed","need":need_id,"profile":profile.id,"completed":completed,"total":total,"wall_seconds":elapsed,"result_file":result_path.file_name()}))?;
                    return Err(error);
                }
            }
        }
    }
    out.emit(json!({"event":"complete","completed":completed,"total":total,"elapsed_seconds":started.elapsed().as_secs_f64(),"mathematical_assessment":"required; not supplied by this runner"}))?;
    Ok(true)
}
fn usage() -> Value {
    json!({"tool":"rh-discovery-qualify-retrieval","schema":SCHEMA,
        "syntax":"rh-discovery-qualify-retrieval --plan ABS --output ABS",
        "effects":"Read-only discovery socket calls; private qualification evidence only. No index, source, model or Mission writes.",
        "signals":"SIGTERM/SIGINT finish and save the in-flight request, then stop. Resume with the identical plan, needs, executable and output. A forced loss can repeat only the uncommitted read; recorded failures require diagnosis, not automatic replay.",
        "output":"Private directory: frozen manifest, profile bindings, exact paired request/response files, progress.jsonl. Existing changed/failed results refuse reuse.",
        "example_plan":{"source_ref":"exact-admitted-source","socket":"/private/reader.sock","index_id":"exact-index","snapshot":1,
            "binding":{"project_id":"project.riemann_hypothesis","mission_id":"mission.example.rh.fixture6","root_identity":"exact-root","project_commit_cut":15208},
            "needs_path":"/private/strong_vector_needs.json","partitions":["development"],"limit":10,
            "profiles":[{"id":"baseline","ranking_profile":"legacy_cosine_v1"},{"id":"strong"}]},
        "qualification":"No rankings or numerical scores establish theorem truth, applicability, absence, complete recall or Mission-level improvement."})
}
fn main() {
    unsafe {
        libc::signal(libc::SIGTERM, stop as *const () as libc::sighandler_t);
        libc::signal(libc::SIGINT, stop as *const () as libc::sighandler_t);
    }
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.is_empty()
        || matches!(
            args.first().map(String::as_str),
            Some("usage" | "--help" | "-h")
        )
    {
        println!("{}", usage());
        return;
    }
    let result = (|| -> Result<bool> {
        if args.len() != 4 || args[0] != "--plan" || args[2] != "--output" {
            return Err("Use --plan ABS --output ABS; see usage".into());
        }
        run(Path::new(&args[1]), Path::new(&args[3]))
    })();
    match result {
        Ok(true) => {}
        Ok(false) => std::process::exit(130),
        Err(error) => {
            eprintln!("{error}");
            std::process::exit(1);
        }
    }
}
