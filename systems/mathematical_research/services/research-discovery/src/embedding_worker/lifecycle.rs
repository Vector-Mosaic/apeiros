//! Optional, protected instance lifecycle. The existing capacity owner chooses
//! pressure transitions; this owner preserves the exact operation boundary.
use super::*;
use crate::embedding_capacity;
use serde::Serialize;
use std::sync::Condvar;

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LifecycleConfig {
    pub control_socket_path: PathBuf,
    pub state_path: PathBuf,
    pub capacity_config_path: PathBuf,
    pub qualification_ref: String,
}

impl LifecycleConfig {
    pub(super) fn validate(&self) -> Result<()> {
        if [
            &self.control_socket_path,
            &self.state_path,
            &self.capacity_config_path,
        ]
        .iter()
        .any(|p| !p.is_absolute())
            || self.qualification_ref.trim().is_empty()
        {
            return Err(Error::new(
                "lifecycle_config_invalid",
                "Lifecycle requires explicit protected paths and its actual qualification reference",
            ));
        }
        Ok(())
    }
}

#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Resume {
    request_id: String,
    pressure_request_id: String,
    expected_revision: u64,
    state: String,
    successor: Option<Value>,
}

#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Workflow {
    binding: Value,
    request_id: String,
    expected_revision: u64,
    state: String,
    effect_started: bool,
    processes_stopped: bool,
    resources_released: bool,
    continuation_ref: Option<String>,
    resume: Option<Resume>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    independent_successor: Option<Value>,
}

impl Workflow {
    fn needs_release_observation(&self) -> bool {
        matches!(self.state.as_str(), "awaiting_native_release" | "failed")
            && self.effect_started
            && !self.processes_stopped
            && !self.resources_released
            && self.resume.is_none()
            && self.independent_successor.is_none()
    }
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct State {
    schema: String,
    owner_ref: String,
    revision: u64,
    warm_intent: bool,
    // Like the current runtime mutex state, productive activity is sampled by
    // Capacity. A disconnected worker retains no client activity after restart.
    #[serde(skip)]
    productive_sessions: usize,
    limitation: Option<String>,
    workflows: BTreeMap<String, Workflow>,
}
impl Default for State {
    fn default() -> Self {
        Self {
            schema: "rh.embedding_lifecycle.v1".into(),
            owner_ref: String::new(),
            revision: 1,
            warm_intent: false,
            productive_sessions: 0,
            limitation: None,
            workflows: BTreeMap::new(),
        }
    }
}
impl State {
    fn fenced(&self) -> bool {
        self.workflows.values().any(|w| {
            w.independent_successor.is_none() && !matches!(w.state.as_str(), "resumed" | "rejected")
        })
    }
}

pub(super) struct Lifecycle {
    config: LifecycleConfig,
    capacity: embedding_capacity::Config,
    state: Mutex<State>,
    wake: Condvar,
    fenced: AtomicBool,
    warm: AtomicBool,
}
pub(super) struct ConnectedWork<'a>(&'a Lifecycle);
impl Drop for ConnectedWork<'_> {
    fn drop(&mut self) {
        let mut state = self.0.state.lock().unwrap_or_else(|e| e.into_inner());
        state.productive_sessions -= 1;
        self.0.wake.notify_all();
    }
}
fn failure(message: &str) -> Error {
    Error::new("embedding_lifecycle_unavailable", message)
}
fn private(path: &Path, directory: bool) -> Result<()> {
    let m = fs::symlink_metadata(path)?;
    if m.uid() != 0
        || m.mode() & 0o077 != 0
        || m.file_type().is_symlink()
        || if directory { !m.is_dir() } else { !m.is_file() }
    {
        return Err(failure(
            "Lifecycle state and controls require private root custody",
        ));
    }
    Ok(())
}
impl Lifecycle {
    pub(super) fn open(config: &LifecycleConfig) -> Result<Self> {
        config.validate()?;
        private(
            config
                .state_path
                .parent()
                .ok_or_else(|| failure("State parent missing"))?,
            true,
        )?;
        let existed = config.state_path.exists();
        let mut state = if existed {
            private(&config.state_path, false)?;
            serde_json::from_slice::<State>(&fs::read(&config.state_path)?)?
        } else {
            State::default()
        };
        if state.schema != "rh.embedding_lifecycle.v1" || state.revision == 0 {
            return Err(failure("Lifecycle state identity is invalid"));
        }
        let capacity = embedding_capacity::lifecycle_config(&config.capacity_config_path)
            .map_err(|_| failure("Configured capacity custody is unavailable"))?;
        if existed && state.owner_ref != capacity.owner_ref {
            return Err(failure("Lifecycle state belongs to another instance owner"));
        }
        state.owner_ref = capacity.owner_ref.clone();
        Ok(Self {
            config: config.clone(),
            capacity,
            fenced: AtomicBool::new(state.fenced()),
            state: Mutex::new(state),
            wake: Condvar::new(),
            warm: AtomicBool::new(false),
        })
    }
    fn save(&self, state: &mut State) -> Result<()> {
        state.revision = state
            .revision
            .checked_add(1)
            .ok_or_else(|| failure("Lifecycle revision exhausted"))?;
        let temporary = self
            .config
            .state_path
            .with_extension(format!("{}.tmp", std::process::id()));
        let mut f = OpenOptions::new()
            .create_new(true)
            .write(true)
            .mode(0o600)
            .open(&temporary)?;
        serde_json::to_writer_pretty(&mut f, state)?;
        f.write_all(b"\n")?;
        f.sync_all()?;
        fs::rename(&temporary, &self.config.state_path)?;
        fs::File::open(self.config.state_path.parent().unwrap())?.sync_all()?;
        self.fenced.store(state.fenced(), Ordering::SeqCst);
        self.wake.notify_all();
        Ok(())
    }
    pub(super) fn begin_work(&self) -> Result<ConnectedWork<'_>> {
        let mut state = self.state.lock().map_err(|_| unavailable())?;
        state.productive_sessions += 1;
        Ok(ConnectedWork(self))
    }
    pub(super) fn held(&self) -> bool {
        self.fenced.load(Ordering::SeqCst)
    }
    pub(super) fn wanted(&self) -> bool {
        self.state.lock().map(|s| s.warm_intent).unwrap_or(true)
    }
    pub(super) fn request_warm(&self) -> Result<()> {
        let mut state = self.state.lock().map_err(|_| unavailable())?;
        if !state.warm_intent || (state.limitation.is_some() && !state.fenced()) {
            state.warm_intent = true;
            state.limitation = None;
            self.save(&mut state)?;
        }
        self.wake.notify_all();
        Ok(())
    }
    pub(super) fn set_warm(&self, warm: bool) {
        self.warm.store(warm, Ordering::SeqCst);
        self.wake.notify_all();
    }
    fn lifetime(&self, id: Option<&str>) -> Result<Option<Value>> {
        embedding_capacity::lifetime(&self.capacity, id)
            .map_err(|_| failure("Exact capacity lifetime could not be read"))
    }
    // The caller holds the numerical mutex from selection through recording its
    // successor. A concurrently selected automatic resume has first ownership.
    pub(super) fn productive_predecessor(&self) -> Result<Option<String>> {
        let state = self.state.lock().map_err(|_| unavailable())?;
        let mut held = state.workflows.iter().filter(|(_, w)| {
            w.independent_successor.is_none() && !matches!(w.state.as_str(), "resumed" | "rejected")
        });
        let Some((id, workflow)) = held.next() else {
            return Ok(None);
        };
        if held.next().is_some()
            || workflow.state != "released"
            || workflow.resume.is_some()
            || !workflow.resources_released
            || !workflow.processes_stopped
            || !self
                .lifetime(Some(id))?
                .is_some_and(|v| v["phase"] == "released")
            || !self
                .lifetime(None)?
                .is_some_and(|v| matches!(v["phase"].as_str(), Some("released" | "not_admitted")))
        {
            return Ok(None);
        }
        Ok(Some(id.clone()))
    }
    pub(super) fn observe_productive_successor(
        &self,
        id: &str,
        successful_request: bool,
    ) -> Result<()> {
        let Some(next) = self.lifetime(None)?.filter(|v| {
            v["productive_successor_of"] == id && v["allocation_id"] != id && v["phase"] == "active"
        }) else {
            return if successful_request {
                Err(failure(
                    "Productive request lacks its exact admitted native successor",
                ))
            } else {
                Ok(())
            };
        };
        let mut state = self.state.lock().map_err(|_| unavailable())?;
        let w = state
            .workflows
            .get_mut(id)
            .ok_or_else(|| failure("Original release missing"))?;
        if w.state != "released" || w.resume.is_some() || w.independent_successor.is_some() {
            return Err(failure(
                "Original release ownership changed during productive demand",
            ));
        }
        w.independent_successor = Some(
            json!({"origin":"productive_request","attempt_id":next["attempt_id"],
            "allocation_id":next["allocation_id"],"owner_ref":next["owner_ref"],"state":"started"}),
        );
        self.save(&mut state)
    }
    fn inspect(&self, shared: &Shared, request: &Value, state: &State) -> Result<Value> {
        let id = request["allocation_id"]
            .as_str()
            .ok_or_else(|| failure("Exact allocation is required"))?;
        let binding = self
            .lifetime(Some(id))?
            .ok_or_else(|| failure("Exact allocation is unavailable"))?;
        if request["owner_ref"] != binding["owner_ref"] {
            return Err(failure("Pressure owner differs"));
        }
        let current = self.lifetime(None)?;
        let original_is_current = current.as_ref().is_some_and(|c| c["allocation_id"] == id);
        let workflow = state.workflows.get(id);
        let release_eligible = original_is_current
            && binding["phase"] == "active"
            && !state.fenced()
            && workflow.is_none();
        let idle = shared.runtime.try_lock().is_ok();
        let resume_eligible = idle
            && state.warm_intent
            && current
                .as_ref()
                .is_some_and(|v| v["phase"] == "released" || v["phase"] == "not_admitted")
            && workflow.is_some_and(|w| {
                w.state == "released"
                    && w.resume.is_none()
                    && w.resources_released
                    && w.independent_successor.is_none()
            });
        let pressure = workflow.map(|w| {
            let phase = if w.state == "awaiting_native_release" {
                "saving"
            } else {
                &w.state
            };
            json!({"request_id":w.request_id,"origin":"capacity_pressure",
            "state":phase,"effect_started":w.effect_started,"retry_eligible":false,
            "processes_stopped":w.processes_stopped,"resources_released":w.resources_released,
            "fresh_checkpoint":null,"continuation_preserved":w.resources_released,
            "continuation_ref":w.continuation_ref,
            "resume":w.resume.as_ref().map(|r| json!({"request_id":r.request_id,
                "pressure_request_id":r.pressure_request_id,"state":r.state,
                "retry_eligible":false,"successor":r.successor}))})
        });
        Ok(json!({"allocation_id":id,"owner_ref":binding["owner_ref"],
            "operation_id":binding["operation_id"],"attempt_id":binding["attempt_id"],
            "control_revision":state.revision,"release_eligible":release_eligible,
            "resume_eligible":resume_eligible,"reclaimable_idle":release_eligible && idle && state.productive_sessions == 0 && self.warm.load(Ordering::SeqCst),
            "productive_sessions":state.productive_sessions,
            "qualification_refs":[self.config.qualification_ref],"limitation":state.limitation,
            "pressure_request":pressure,"original_attempt_state":if binding["phase"] == "released" {if workflow.is_some() {"paused"} else {"completed"}} else {"running"},
            "independent_successor":workflow.and_then(|w| w.independent_successor.as_ref())}))
    }
    fn control(&self, shared: &Shared, request: Value) -> Result<Value> {
        let action = request["action"].as_str().unwrap_or("");
        let allowed = [
            "action",
            "allocation_id",
            "owner_ref",
            "request_id",
            "expected_attempt",
            "expected_control_revision",
            "pressure_request_id",
        ];
        if !matches!(action, "inspect" | "request_release" | "request_resume")
            || request
                .as_object()
                .is_none_or(|o| o.keys().any(|k| !allowed.contains(&k.as_str())))
        {
            return Err(failure(
                "Only exact pressure inspection, release and resume are accepted",
            ));
        }
        let mut state = self.state.lock().map_err(|_| unavailable())?;
        let observation = self.inspect(shared, &request, &state)?;
        if action == "inspect" {
            return Ok(observation);
        }
        let id = request["allocation_id"].as_str().unwrap().to_owned();
        let request_id = request["request_id"]
            .as_str()
            .filter(|v| v.len() == 32 && v.bytes().all(|b| b.is_ascii_hexdigit()))
            .ok_or_else(|| failure("Pressure request identity is invalid"))?
            .to_owned();
        let expected = request["expected_control_revision"]
            .as_u64()
            .ok_or_else(|| failure("Original control revision is required"))?;
        let attempt = request["expected_attempt"]
            .as_str()
            .map(str::to_owned)
            .or_else(|| request["expected_attempt"].as_u64().map(|v| v.to_string()));
        if attempt.as_deref() != observation["attempt_id"].as_str() {
            return Err(failure("Original attempt differs"));
        }
        if let Some(workflow) = state.workflows.get(&id) {
            let identical = if action == "request_release" {
                workflow.request_id == request_id && workflow.expected_revision == expected
            } else {
                workflow.resume.as_ref().is_some_and(|r| {
                    r.request_id == request_id
                        && r.expected_revision == expected
                        && request["pressure_request_id"] == r.pressure_request_id
                })
            };
            if identical {
                return self.inspect(shared, &request, &state);
            }
        }
        let eligible = if action == "request_release" {
            "release_eligible"
        } else {
            "resume_eligible"
        };
        if state.revision != expected || observation[eligible] != true {
            return Err(failure(
                "Pressure intent is stale or no longer eligible; no effect was started",
            ));
        }
        if action == "request_release" {
            let binding = self.lifetime(Some(&id))?.unwrap();
            state.workflows.insert(
                id,
                Workflow {
                    binding,
                    request_id,
                    expected_revision: expected,
                    state: "accepted".into(),
                    effect_started: false,
                    processes_stopped: false,
                    resources_released: false,
                    continuation_ref: None,
                    resume: None,
                    independent_successor: None,
                },
            );
        } else {
            let workflow = state.workflows.get_mut(&id).unwrap();
            if request["pressure_request_id"] != workflow.request_id {
                return Err(failure("Resume refers to another pressure release"));
            }
            workflow.resume = Some(Resume {
                request_id,
                pressure_request_id: workflow.request_id.clone(),
                expected_revision: expected,
                state: "accepted".into(),
                successor: None,
            });
        }
        self.save(&mut state)?;
        self.inspect(shared, &request, &state)
    }
    fn capacity_cursor(&self) -> Result<Value> {
        // Any owner revision can change fit. The bounded holds projection gives
        // an exact source/cursor without copying historical allocation bodies.
        let observed = embedding_capacity::lifecycle_capacity(
            &self.capacity,
            json!({"action":"inspect","view":"holds","limit":1}),
        )
        .map_err(|_| failure("Capacity observation unavailable; warm intent remains deferred"))?;
        let cursor = observed
            .get("cursor")
            .cloned()
            .ok_or_else(|| failure("Capacity cursor absent"))?;
        if observed["source"]["host_id"] != self.capacity.host_id {
            return Err(failure("Capacity host changed"));
        }
        Ok(cursor)
    }
    fn capacity_changed(&self, shared: &Shared, mut cursor: Value) -> Result<()> {
        while !STOP.load(Ordering::Relaxed) && !self.warm.load(Ordering::SeqCst) {
            let response = embedding_capacity::lifecycle_capacity(
                &self.capacity,
                json!({"action":"observation","operation":"follow","host_id":self.capacity.host_id,
                    "limit":1,"timeout_ms":1000,"parameters":{"view":"holds","cursor":cursor}}),
            )
            .map_err(|_| failure("Capacity follow unavailable; warm intent remains deferred"))?;
            if response["source_changed"] == true {
                return Err(failure(
                    "Capacity source changed; warm intent requires deliberate recovery",
                ));
            }
            if response["changed"] == true {
                return Ok(());
            }
            if let Some(v) = response.get("cursor") {
                cursor = v.clone();
            }
            // A newly accepted release takes precedence over optional warming.
            if self.held()
                && self
                    .state
                    .lock()
                    .map_err(|_| unavailable())?
                    .workflows
                    .values()
                    .any(|w| matches!(w.state.as_str(), "accepted" | "saving"))
            {
                return Ok(());
            }
            if shared.cleanup_uncertain.load(Ordering::Relaxed) {
                return Err(unavailable());
            }
        }
        Ok(())
    }
    fn release(&self, shared: &Shared, id: &str, observe_only: bool) -> Result<()> {
        let mut runtime = shared.runtime.lock().map_err(|_| unavailable())?;
        if STOP.load(Ordering::Relaxed) {
            return Err(interrupted());
        }
        let accepted = self
            .state
            .lock()
            .map_err(|_| unavailable())?
            .workflows
            .get(id)
            .ok_or_else(|| failure("Accepted pressure release missing"))?
            .binding
            .clone();
        let original = self
            .lifetime(Some(id))?
            .ok_or_else(|| failure("Original lifetime missing before release"))?;
        if !embedding_capacity::same_lifetime(&accepted, &original) {
            return Err(failure(
                "Original lifetime differs from the accepted pressure request",
            ));
        }
        if original["phase"] != "released" {
            let current = self.lifetime(None)?;
            if current.as_ref().is_none_or(|v| v["allocation_id"] != id) {
                return Err(failure(
                    "Original lifetime is not current; no successor was touched",
                ));
            }
            if observe_only {
                embedding_capacity::finish_exited_pressure_lifetime(
                    &self.config.capacity_config_path,
                    &accepted,
                )
                .map_err(|message| {
                    Error::new("embedding_release_reconciliation_unavailable", &message)
                })?;
            } else {
                shared.unload(&mut runtime)?;
            }
        }
        let binding = self
            .lifetime(Some(id))?
            .ok_or_else(|| failure("Original lifetime missing after release"))?;
        if binding["phase"] != "released" {
            return Err(Error::new(
                "embedding_release_pending",
                "Original native/capacity release is unconfirmed; pressure fence retained",
            ));
        }
        if !embedding_capacity::same_lifetime(&accepted, &binding) {
            return Err(failure(
                "Published release differs from the accepted pressure request",
            ));
        }
        embedding_capacity::pressure_release_evidence(&self.capacity, &binding).map_err(
            |message| Error::new("embedding_release_reconciliation_unavailable", &message),
        )?;
        let mut state = self.state.lock().map_err(|_| unavailable())?;
        let workflow = state.workflows.get_mut(id).unwrap();
        workflow.state = "released".into();
        workflow.processes_stopped = true;
        workflow.resources_released = true;
        workflow.continuation_ref = Some(format!(
            "{}#original_runtime; successful operations finished before unload; {}",
            binding["release_ref"].as_str().unwrap_or(""),
            self.capacity.continuation_ref
        ));
        state.limitation = None;
        self.save(&mut state)
    }
    fn prewarm(&self, shared: &Shared, resume: Option<&str>) -> Result<bool> {
        let mut runtime = shared.runtime.lock().map_err(|_| unavailable())?;
        if STOP.load(Ordering::Relaxed) || (self.held() && resume.is_none()) {
            return Ok(false);
        }
        if self.warm.load(Ordering::SeqCst) && resume.is_none() {
            return Ok(true);
        }
        // An owned pair remains connected for the asynchronous prewarm. The
        // short pressure callback may return without cancelling this operation.
        let (stream, _keep_open) = UnixStream::pair()?;
        let mut request = json!({"id":"lifecycle-prewarm","operation":"prewarm",
            "recipe_id":shared.config.recipe_id,"dimensions":shared.config.dimensions});
        if let Some(id) = &shared.config.reranker_recipe_id {
            request["reranker_recipe_id"] = json!(id);
        }
        let response = shared.execute_locked(request, &stream, &mut runtime)?;
        if response["status"] != "ok" {
            return Err(failure(
                "Selected prewarm failed; no fallback or automatic retry was used",
            ));
        }
        if response["prewarm_state"] == "deferred" && response["model_loaded"] == false {
            return Ok(false);
        }
        if response["prewarm_state"] != "warm" || response["model_loaded"] != true {
            return Err(failure("Prewarm did not establish its actual model state"));
        }
        if shared
            .config
            .reranker_recipe_id
            .as_deref()
            .is_some_and(|id| {
                response["reranker_recipe_id"].as_str() != Some(id)
                    || response["reranker_model_loaded"].as_bool() != Some(true)
            })
        {
            return Err(failure(
                "Selected prewarm did not establish the pinned loaded reranker",
            ));
        }
        if let Some(id) = resume {
            let successor = self
                .lifetime(None)?
                .ok_or_else(|| failure("Prewarm successor lifetime missing"))?;
            if successor["allocation_id"] == id || successor["phase"] != "active" {
                return Err(failure("Pressure successor identity was not established"));
            }
            let mut state = self.state.lock().map_err(|_| unavailable())?;
            let workflow = state.workflows.get_mut(id).unwrap();
            let resume = workflow.resume.as_mut().unwrap();
            resume.successor = Some(
                json!({"allocation_id":successor["allocation_id"],"attempt_id":successor["attempt_id"],
                "owner_ref":successor["owner_ref"],"state":"running"}),
            );
            workflow.state = "resumed".into();
            self.save(&mut state)?;
        }
        Ok(true)
    }
    pub(super) fn run(&self, shared: &Shared) {
        let mut next_release_observation = Instant::now();
        while !STOP.load(Ordering::Relaxed) {
            let action = {
                let Ok(mut state) = self.state.lock() else {
                    break;
                };
                if let Some((id, workflow)) = state
                    .workflows
                    .iter_mut()
                    .find(|(_, w)| matches!(w.state.as_str(), "accepted" | "saving"))
                {
                    let id = id.clone();
                    workflow.state = "saving".into();
                    workflow.effect_started = true;
                    if self.save(&mut state).is_err() {
                        STOP.store(true, Ordering::Relaxed);
                        break;
                    }
                    Some(("release", Some(id)))
                } else if let Some((id, _)) = state.workflows.iter().find(|(_, w)| {
                    Instant::now() >= next_release_observation && w.needs_release_observation()
                }) {
                    Some(("observe_release", Some(id.clone())))
                } else if let Some((id, _)) = state.workflows.iter().find(|(_, w)| {
                    w.state == "released"
                        && w.resume
                            .as_ref()
                            .is_some_and(|r| r.state == "accepted" && r.successor.is_none())
                }) {
                    Some(("prewarm", Some(id.clone())))
                } else if state.warm_intent
                    && !state.fenced()
                    && !self.warm.load(Ordering::SeqCst)
                    && state.limitation.is_none()
                {
                    Some(("prewarm", None))
                } else {
                    let _ = self.wake.wait_timeout(state, Duration::from_millis(100));
                    None
                }
            };
            let Some((action, id)) = action else {
                continue;
            };
            let result = if matches!(action, "release" | "observe_release") {
                let result =
                    self.release(shared, id.as_deref().unwrap(), action == "observe_release");
                next_release_observation = Instant::now() + Duration::from_secs(2);
                result
            } else {
                // Capture before admission so resource changes between refusal
                // and follow cannot be missed by taking a newer cursor.
                self.capacity_cursor().and_then(|cursor| {
                    self.prewarm(shared, id.as_deref()).and_then(|ready| {
                        if ready {
                            Ok(())
                        } else {
                            self.capacity_changed(shared, cursor)
                        }
                    })
                })
            };
            if let Err(error) = result {
                if STOP.load(Ordering::Relaxed) {
                    break;
                }
                if let Ok(mut state) = self.state.lock() {
                    if action == "observe_release"
                        && state.limitation.as_deref() == Some(&error.message)
                    {
                        continue;
                    }
                    state.limitation = Some(error.message);
                    if let Some(id) = id {
                        if let Some(workflow) = state.workflows.get_mut(&id) {
                            if action == "release" {
                                workflow.state = if error.code == "embedding_release_pending" {
                                    "awaiting_native_release"
                                } else {
                                    "failed"
                                }
                                .into();
                            } else if let Some(resume) = &mut workflow.resume {
                                resume.state = "failed".into();
                            }
                        }
                    }
                    if self.save(&mut state).is_err() {
                        STOP.store(true, Ordering::Relaxed);
                    }
                }
            }
        }
    }
}

pub(super) fn bind(config: &LifecycleConfig) -> Result<(UnixListener, SocketGuard)> {
    let parent = config
        .control_socket_path
        .parent()
        .ok_or_else(|| failure("Control parent missing"))?;
    private(parent, true)?;
    let listener = UnixListener::bind(&config.control_socket_path)?;
    fs::set_permissions(
        &config.control_socket_path,
        fs::Permissions::from_mode(0o600),
    )?;
    listener.set_nonblocking(true)?;
    Ok((
        listener,
        SocketGuard {
            path: config.control_socket_path.clone(),
            inode: fs::symlink_metadata(&config.control_socket_path)?.ino(),
        },
    ))
}

pub(super) fn connection(mut stream: UnixStream, shared: Arc<Shared>) -> Result<()> {
    stream.set_read_timeout(Some(Duration::from_secs(2)))?;
    stream.set_write_timeout(Some(Duration::from_secs(2)))?;
    let mut reader = std::io::BufReader::new(stream.try_clone()?);
    let mut bytes = Vec::new();
    use std::io::BufRead;
    reader.by_ref().take(65537).read_until(b'\n', &mut bytes)?;
    if bytes.len() > 65536 || bytes.last() != Some(&b'\n') {
        return Err(failure("Control request is incomplete or oversized"));
    }
    let result = shared
        .lifecycle
        .as_ref()
        .unwrap()
        .control(&shared, serde_json::from_slice(&bytes)?);
    let response = match result {
        Ok(data) => json!({"status":"ok","data":data}),
        Err(e) => json!({"status":"error","error":{"code":e.code,"message":e.message}}),
    };
    serde_json::to_writer(&mut stream, &response)?;
    stream.write_all(b"\n")?;
    stream.flush()?;
    Ok(())
}

pub fn control_client(path: &Path) -> Result<()> {
    control_clients(&[path])
}

// The installed domain callback may cover several independently owned RH
// instances. Routes come only from protected operator-selected configurations;
// the request cannot supply a path, endpoint or command. The selected worker
// still validates its exact allocation, attempt and control revision.
fn select_control_route(routes: Vec<(String, PathBuf)>, owner: &str) -> Result<PathBuf> {
    let mut owners = std::collections::BTreeSet::new();
    let mut selected = None;
    for (configured_owner, socket) in routes {
        if !owners.insert(configured_owner.clone()) {
            return Err(failure("Lifecycle control has duplicate configured owners"));
        }
        if configured_owner == owner {
            selected = Some(socket);
        }
    }
    selected.ok_or_else(|| failure("Pressure owner has no selected lifecycle route"))
}

pub fn control_clients(paths: &[&Path]) -> Result<()> {
    if unsafe { libc::geteuid() } != 0 {
        return Err(failure(
            "Lifecycle control is reserved for its installed root owner",
        ));
    }
    let mut input = Vec::new();
    std::io::stdin().take(65537).read_to_end(&mut input)?;
    if input.len() > 65536 {
        return Err(failure("Control input exceeds its closed request extent"));
    }
    let request: Value = serde_json::from_slice(&input)?;
    let owner = request["owner_ref"]
        .as_str()
        .filter(|s| !s.is_empty())
        .ok_or_else(|| failure("Exact pressure owner is required"))?;
    let mut routes = Vec::new();
    for path in paths {
        let config = read_config(path)?;
        let lifecycle = config
            .lifecycle
            .ok_or_else(|| failure("This instance has no lifecycle control selection"))?;
        let capacity = embedding_capacity::lifecycle_config(&lifecycle.capacity_config_path)
            .map_err(|_| failure("Protected lifecycle capacity configuration is unavailable"))?;
        routes.push((capacity.owner_ref, lifecycle.control_socket_path));
    }
    let socket = select_control_route(routes, owner)?;
    let mut stream = UnixStream::connect(socket)?;
    stream.set_read_timeout(Some(Duration::from_secs(4)))?;
    stream.set_write_timeout(Some(Duration::from_secs(4)))?;
    serde_json::to_writer(&mut stream, &request)?;
    stream.write_all(b"\n")?;
    let mut response = Vec::new();
    stream.take(65537).read_to_end(&mut response)?;
    if response.len() > 65536 {
        return Err(failure("Control response exceeds its bound"));
    }
    let value: Value = serde_json::from_slice(&response)?;
    println!("{value}");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn control_routes_exact_owner_without_first_route_fallback() {
        let routes = || {
            vec![
                ("rh/stage".into(), "/private/stage.sock".into()),
                ("rh/candidate".into(), "/private/candidate.sock".into()),
            ]
        };
        assert_eq!(
            select_control_route(routes(), "rh/stage").unwrap(),
            Path::new("/private/stage.sock")
        );
        assert_eq!(
            select_control_route(routes(), "rh/candidate").unwrap(),
            Path::new("/private/candidate.sock")
        );
        assert!(select_control_route(routes(), "rh/unknown").is_err());
        assert!(select_control_route(Vec::new(), "rh/stage").is_err());
    }

    #[test]
    fn control_rejects_duplicate_owner_even_when_another_route_matches() {
        let routes = vec![
            ("rh/stage".into(), "/private/stage.sock".into()),
            ("rh/stage".into(), "/private/other.sock".into()),
            ("rh/candidate".into(), "/private/candidate.sock".into()),
        ];
        assert!(select_control_route(routes, "rh/candidate").is_err());
    }

    fn wait_for(mut condition: impl FnMut() -> bool) {
        let deadline = Instant::now() + Duration::from_secs(5);
        while !condition() {
            assert!(
                Instant::now() < deadline,
                "bounded lifecycle fixture did not settle"
            );
            pause();
        }
    }

    #[test]
    fn saved_pressure_fence_survives_release_resume_wait_and_failure() {
        let mut state = State {
            warm_intent: true,
            owner_ref: "stage-owner".into(),
            ..State::default()
        };
        state.workflows.insert(
            "original".into(),
            Workflow {
                binding: json!({"allocation_id":"original"}),
                request_id: "a".repeat(32),
                expected_revision: 1,
                state: "accepted".into(),
                effect_started: false,
                processes_stopped: false,
                resources_released: false,
                continuation_ref: None,
                resume: None,
                independent_successor: None,
            },
        );
        for phase in ["accepted", "saving", "released", "failed"] {
            state.workflows.get_mut("original").unwrap().state = phase.into();
            let recovered: State =
                serde_json::from_slice(&serde_json::to_vec(&state).unwrap()).unwrap();
            assert!(
                recovered.fenced(),
                "{phase} cannot allow reconnection to resume inference"
            );
        }
        let workflow = state.workflows.get_mut("original").unwrap();
        workflow.state = "released".into();
        workflow.resume = Some(Resume {
            request_id: "b".repeat(32),
            pressure_request_id: "a".repeat(32),
            expected_revision: 3,
            state: "accepted".into(),
            successor: None,
        });
        assert!(
            state.fenced(),
            "accepted resume is not an actual loaded successor"
        );
        state.workflows.get_mut("original").unwrap().state = "resumed".into();
        assert!(!state.fenced());
    }

    #[test]
    fn lifecycle_config_requires_explicit_protected_boundaries() {
        let mut config = LifecycleConfig {
            control_socket_path: "/private/control.sock".into(),
            state_path: "/private/state.json".into(),
            capacity_config_path: "/private/capacity.json".into(),
            qualification_ref: "exact-native-qualification".into(),
        };
        assert!(config.validate().is_ok());
        config.control_socket_path = "relative.sock".into();
        assert!(config.validate().is_err());
        config.control_socket_path = "/private/control.sock".into();
        config.qualification_ref.clear();
        assert!(config.validate().is_err());
    }

    #[test]
    #[ignore = "Run on staging as root: exercises real root-private lifecycle custody with a confined fake numerical process, never CUDA/systemd/capacity effects"]
    fn root_private_pressure_waits_for_request_and_preserves_connected_peer() {
        assert_eq!(unsafe { libc::geteuid() }, 0);
        STOP.store(false, Ordering::Relaxed);
        let root = std::env::temp_dir().join(format!(
            "rh-lifecycle-boundary-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir(&root).unwrap();
        fs::set_permissions(&root, fs::Permissions::from_mode(0o700)).unwrap();
        let script = root.join("runtime.py");
        fs::write(&script, r#"import json,os,signal,sys,time
from pathlib import Path
root=Path(os.environ['FIXTURE_ROOT']); current=None
def save(path,value):
 t=path.with_suffix('.tmp'); t.write_text(json.dumps(value)); t.chmod(0o600); t.replace(path)
def finish(*args):
 if current:
  value=json.loads((root/(current+'.json')).read_text()); value['phase']='released'; save(root/(current+'.json'),value)
  save(root/(current+'.release.json'),{'schema':'rh-embedding-release-v1','allocation_id':current,'unit':current+'.service','observed_unit':{'LoadState':'not-found'},'continuation_ref':'fixture guest keeps exact committed index'})
 sys.exit(0)
signal.signal(signal.SIGTERM,finish)
for line in sys.stdin:
 r=json.loads(line); op=r['operation']
 value={'status':'ok','id':r['id'],'recipe_id':'1'*64,'dimensions':2,'model_loaded':current is not None}
 if op=='describe': value['supported_vector_encodings']=['json','f32-le-base64']
 if op=='prewarm' or 'productive_successor_of' in r:
  if not current:
   n=int((root/'generation').read_text())+1 if (root/'generation').exists() else 1; (root/'generation').write_text(str(n)); suffix=str(n)*32
   current='rh-fixture-'+suffix
   request={'allocation_id':current,'owner_ref':'fixture/stage','operation_id':'fixture-embedding','attempt_id':suffix}
   save(root/(current+'.json'),{'schema':'rh-embedding-capacity-v1','allocation_id':current,'unit':current+'.service','step_id':'inference-'+suffix,'boot_id':'fixture','configuration_ref':'fixture','capacity_instance':'fixture','request':request,'phase':'active','launch_attempted':True,'productive_successor_of':r.get('productive_successor_of')})
   save(root/'current.json',{'allocation_id':current})
  value.update(model_loaded=True,prewarm_state='warm')
 if op=='embed':
  assert current
  if r['texts']==['blocking']:
   (root/'entered').write_text('yes')
   while not (root/'complete').exists(): time.sleep(.01)
  value.update(model_loaded=True,vectors=[[1.0,0.0]],token_counts=[2],truncated=[False])
 print(json.dumps(value),flush=True)
finish()
"#).unwrap();
        let capacity_reader = root.join("capacity-reader");
        fs::write(&capacity_reader, r#"#!/usr/bin/python3
import json,sys
r=json.load(sys.stdin)
assert r['action']=='inspect' and r['view']=='holds'
source={'instance_id':'fixture','host_id':'fixture'}
print(json.dumps({'ok':True,'data':{'source':source,'cursor':{'source':source,'revision':1,'scheduling_revision':0,'view':'holds','allocation_id':None}}}))
"#).unwrap();
        fs::set_permissions(&capacity_reader, fs::Permissions::from_mode(0o700)).unwrap();
        let capacity = embedding_capacity::Config {
            runtime_argv: vec!["/usr/bin/python3".into(), script.to_str().unwrap().into()],
            runtime_cwd: root.clone(),
            runtime_env: BTreeMap::new(),
            runtime_uid: 1,
            runtime_gid: 1,
            capacity_executable: capacity_reader,
            capacity_state_root: root.clone(),
            systemd_run_executable: "/must-not-execute-systemd".into(),
            systemctl_executable: "/must-not-execute-systemctl".into(),
            setpriv_executable: "/must-not-execute-setpriv".into(),
            state_dir: root.clone(),
            unit_prefix: "rh-fixture".into(),
            host_id: "fixture".into(),
            owner_ref: "fixture/stage".into(),
            operation_id: "fixture-embedding".into(),
            source_ref: "fixture-source".into(),
            eligibility_ref: "fixture-fit".into(),
            continuation_ref: "fixture guest keeps exact committed index".into(),
            demand: BTreeMap::from([("gpu_memory".into(), 1)]),
            recipe_id: "1".repeat(64),
            dimensions: 2,
            stop_timeout_ms: 1000,
        };
        let capacity_path = root.join("capacity.json");
        fs::write(&capacity_path, serde_json::to_vec(&capacity).unwrap()).unwrap();
        fs::set_permissions(&capacity_path, fs::Permissions::from_mode(0o600)).unwrap();
        let lifecycle_config = LifecycleConfig {
            control_socket_path: root.join("control.sock"),
            state_path: root.join("lifecycle.json"),
            capacity_config_path: capacity_path,
            qualification_ref: "root-private bounded fixture".into(),
        };
        let shared = Arc::new(Shared {
            config: WorkerConfig {
                schema_version: "rh.embedding_worker.v1".into(),
                instance_id: "fixture".into(),
                socket_path: root.join("peer.sock"),
                peer_uid: 0,
                runtime_argv: vec![
                    "/usr/bin/python3".into(),
                    "-u".into(),
                    script.to_str().unwrap().into(),
                ],
                runtime_cwd: root.clone(),
                runtime_env: BTreeMap::from([(
                    "FIXTURE_ROOT".into(),
                    root.to_str().unwrap().into(),
                )]),
                recipe_id: "1".repeat(64),
                dimensions: 2,
                reranker_recipe_id: None,
                max_request_bytes: 4096,
                max_response_bytes: 65536,
                stop_grace_ms: 2000,
                lifecycle: Some(lifecycle_config.clone()),
            },
            runtime: Mutex::new(None),
            clients: AtomicUsize::new(2),
            generation: AtomicU64::new(0),
            cleanup_uncertain: AtomicBool::new(false),
            lifecycle: Some(Lifecycle::open(&lifecycle_config).unwrap()),
        });
        let (mut peer, server) = UnixStream::pair().unwrap();
        peer.set_read_timeout(Some(Duration::from_secs(5))).unwrap();
        let owner = shared.clone();
        let serving = thread::spawn(move || super::super::connection(server, owner));
        let call = |peer: &mut UnixStream, request: Value| -> Value {
            use std::io::BufRead;
            serde_json::to_writer(&mut *peer, &request).unwrap();
            peer.write_all(b"\n").unwrap();
            let mut line = String::new();
            std::io::BufReader::new(peer).read_line(&mut line).unwrap();
            serde_json::from_str(&line).unwrap()
        };
        let warm = call(
            &mut peer,
            json!({"id":"warm","operation":"prewarm","recipe_id":"1".repeat(64),"dimensions":2}),
        );
        assert_eq!(warm["prewarm_state"], "warm");
        let owner = shared.clone();
        let actor = thread::spawn(move || owner.lifecycle.as_ref().unwrap().run(&owner));
        let life = shared.lifecycle.as_ref().unwrap();
        let original = life.lifetime(None).unwrap().unwrap();
        let id = original["allocation_id"].as_str().unwrap();
        let inspect = json!({"action":"inspect","allocation_id":id,"owner_ref":"fixture/stage","request_id":"a".repeat(32)});
        let observed = life.control(&shared, inspect.clone()).unwrap();
        assert_eq!(observed["reclaimable_idle"], true);
        let ongoing = json!({"id":"batch","operation":"embed","kind":"document","texts":["first"],"recipe_id":"1".repeat(64),"dimensions":2,"productive_operation":true});
        assert_eq!(call(&mut peer, ongoing.clone())["status"], "ok");
        let between_batches = life.control(&shared, inspect.clone()).unwrap();
        assert_eq!(between_batches["productive_sessions"], 1);
        assert_eq!(between_batches["reclaimable_idle"], false);
        assert_eq!(
            between_batches["release_eligible"], true,
            "Capacity can still select a real pressure release"
        );
        assert_eq!(
            call(
                &mut peer,
                json!({"id":"end","operation":"finish_productive_work"})
            )["productive_work"],
            false
        );
        assert_eq!(
            life.control(&shared, inspect.clone()).unwrap()["reclaimable_idle"],
            true
        );
        let (mut cancelled_peer, serving_peer) = UnixStream::pair().unwrap();
        shared.clients.fetch_add(1, Ordering::SeqCst);
        let conn = shared.clone();
        let serving_cancelled = thread::spawn(move || super::super::connection(serving_peer, conn));
        assert_eq!(call(&mut cancelled_peer, ongoing.clone())["status"], "ok");
        assert_eq!(
            life.control(&shared, inspect.clone()).unwrap()["reclaimable_idle"],
            false
        );
        drop(cancelled_peer);
        serving_cancelled.join().unwrap().unwrap();
        assert_eq!(
            life.control(&shared, inspect.clone()).unwrap()["reclaimable_idle"],
            true
        );
        let request = json!({"id":"in-flight","operation":"embed","kind":"query","texts":["blocking"],"recipe_id":"1".repeat(64),"dimensions":2});
        serde_json::to_writer(&mut peer, &request).unwrap();
        peer.write_all(b"\n").unwrap();
        wait_for(|| root.join("entered").exists());
        let release = json!({"action":"request_release","allocation_id":id,"owner_ref":"fixture/stage","request_id":"a".repeat(32),
            "expected_attempt":original["attempt_id"],"expected_control_revision":observed["control_revision"]});
        let ack = life.control(&shared, release.clone()).unwrap();
        assert_eq!(ack["pressure_request"]["state"], "accepted");
        assert!(life.held());
        assert_eq!(life.lifetime(Some(id)).unwrap().unwrap()["phase"], "active");
        let (mut second, server) = UnixStream::pair().unwrap();
        second
            .set_read_timeout(Some(Duration::from_secs(5)))
            .unwrap();
        let owner = shared.clone();
        let serving_second = thread::spawn(move || super::super::connection(server, owner));
        let query = json!({"id":"next","operation":"embed","kind":"query","texts":["next"],"recipe_id":"1".repeat(64),"dimensions":2});
        assert_eq!(
            call(&mut second, query.clone())["error"]["code"],
            "embedding_pressure_deferred"
        );
        assert_eq!(
            life.control(&shared, release).unwrap()["pressure_request"]["request_id"],
            "a".repeat(32)
        );
        fs::write(root.join("complete"), b"yes").unwrap();
        use std::io::BufRead;
        let mut line = String::new();
        std::io::BufReader::new(&mut peer)
            .read_line(&mut line)
            .unwrap();
        assert_eq!(
            serde_json::from_str::<Value>(&line).unwrap()["vectors"],
            json!([[1.0, 0.0]])
        );
        wait_for(|| life.state.lock().unwrap().workflows[id].state == "released");
        assert_eq!(
            call(
                &mut peer,
                json!({"id":"still-idle","operation":"prewarm","recipe_id":"1".repeat(64),"dimensions":2})
            )["error"]["code"],
            "embedding_pressure_deferred"
        );
        let observed = life.control(&shared, inspect.clone()).unwrap();
        assert_eq!(observed["resume_eligible"], true);
        assert_eq!(observed["pressure_request"]["continuation_preserved"], true);
        // A previous worker may have saved failure just before the original
        // adapter confirmed release. Reopen its durable callback unchanged.
        let mut legacy: Value =
            serde_json::from_slice(&fs::read(&lifecycle_config.state_path).unwrap()).unwrap();
        let old = &mut legacy["workflows"][id];
        old["state"] = json!("failed");
        old["processes_stopped"] = json!(false);
        old["resources_released"] = json!(false);
        old["continuation_ref"] = Value::Null;
        old["binding"]
            .as_object_mut()
            .unwrap()
            .remove("configuration_ref");
        legacy["limitation"] =
            json!("Original native/capacity release is unconfirmed; pressure fence retained");
        let mut previous = lifecycle_config.clone();
        previous.state_path = root.join("prior-failed.json");
        fs::write(&previous.state_path, serde_json::to_vec(&legacy).unwrap()).unwrap();
        fs::set_permissions(&previous.state_path, fs::Permissions::from_mode(0o600)).unwrap();
        let recovered = Lifecycle::open(&previous).unwrap();
        assert!(recovered.state.lock().unwrap().workflows[id].needs_release_observation());
        recovered.release(&shared, id, true).unwrap();
        let receipt = recovered.control(&shared, inspect.clone()).unwrap();
        assert_eq!(receipt["pressure_request"], observed["pressure_request"]);
        assert!(receipt["limitation"].is_null());
        assert!(receipt["independent_successor"].is_null());
        assert!(recovered.held());
        let resume = json!({"action":"request_resume","allocation_id":id,"owner_ref":"fixture/stage","request_id":"b".repeat(32),
            "pressure_request_id":"a".repeat(32),"expected_attempt":original["attempt_id"],"expected_control_revision":observed["control_revision"]});
        life.control(&shared, resume).unwrap();
        wait_for(|| !life.held());
        assert_eq!(
            call(&mut peer, query.clone())["vectors"],
            json!([[1.0, 0.0]])
        );
        let observed = life.control(&shared, inspect).unwrap();
        assert_eq!(observed["pressure_request"]["state"], "resumed");
        assert_ne!(
            observed["pressure_request"]["resume"]["successor"]["allocation_id"],
            id
        );
        let next = life.lifetime(None).unwrap().unwrap();
        let next_id = next["allocation_id"].as_str().unwrap();
        let inspect_next =
            json!({"action":"inspect","allocation_id":next_id,"owner_ref":"fixture/stage"});
        let obs = life.control(&shared, inspect_next.clone()).unwrap();
        life.control(&shared,json!({"action":"request_release","allocation_id":next_id,"owner_ref":"fixture/stage",
            "request_id":"c".repeat(32),"expected_attempt":next["attempt_id"],"expected_control_revision":obs["control_revision"]})).unwrap();
        wait_for(|| life.state.lock().unwrap().workflows[next_id].state == "released");
        let before_demand = life.control(&shared, inspect_next.clone()).unwrap();
        assert_eq!(before_demand["resume_eligible"], true);
        let mut forged = query.clone();
        forged["productive_successor_of"] = json!(next_id);
        assert_eq!(call(&mut peer, forged)["error"]["code"], "invalid_request");
        assert_eq!(call(&mut peer, query)["vectors"], json!([[1.0, 0.0]]));
        let obs = life.control(&shared, inspect_next.clone()).unwrap();
        assert_eq!(obs["pressure_request"]["state"], "released");
        assert!(obs["pressure_request"]["resume"].is_null());
        assert_eq!(obs["resume_eligible"], false);
        assert_eq!(obs["independent_successor"]["origin"], "productive_request");
        assert_eq!(
            obs["independent_successor"]["allocation_id"],
            life.lifetime(None).unwrap().unwrap()["allocation_id"]
        );
        assert_ne!(obs["independent_successor"]["allocation_id"], next_id);
        assert!(!life.held());
        assert!(!Lifecycle::open(&lifecycle_config).unwrap().held());
        assert!(life.control(&shared,json!({"action":"request_resume","allocation_id":next_id,"owner_ref":"fixture/stage",
            "request_id":"d".repeat(32),"pressure_request_id":"c".repeat(32),"expected_attempt":next["attempt_id"],
            "expected_control_revision":before_demand["control_revision"]})).is_err());
        STOP.store(true, Ordering::Relaxed);
        drop(peer);
        drop(second);
        serving.join().unwrap().unwrap();
        serving_second.join().unwrap().unwrap();
        actor.join().unwrap();
        shared.unload(&mut shared.runtime.lock().unwrap()).unwrap();
        drop(shared);
        fs::remove_dir_all(root).unwrap();
        STOP.store(false, Ordering::Relaxed);
    }
}
