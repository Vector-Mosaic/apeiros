//! Resumable, fixed-population embedding driver. The index owns durable work;
//! this small sidecar only remembers scheduling measurements between invocations.
use rh_research_discovery::embeddings::EmbeddingConfig;
use rh_research_discovery::population::{
    EXTERNAL_SCOPE, INTERNAL_SCOPE, MISSION_SCOPE, MissionCut, MissionRoot, PopulationPlan,
    TokenWindow,
};
use rh_research_discovery::{Engine, Error, Result, STOP_REQUESTED, request_error, sha256};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::fs::{self, File, OpenOptions};
use std::io::{self, BufRead, BufReader, Read, Write};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::sync::atomic::Ordering;
use std::time::{Instant, SystemTime, UNIX_EPOCH};

// Includes amortized tokenizer preflight and token-ordered inference throughput.
const THROUGHPUT_BASIS_VERSION: u32 = 5;
extern "C" fn stop(_: i32) {
    STOP_REQUESTED.store(true, Ordering::Relaxed);
}
fn number(value: &Value, key: &str) -> u64 {
    value.get(key).and_then(Value::as_u64).unwrap_or(0)
}
fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs()
}
fn invalid(message: &str) -> Error {
    Error::new("invalid_arguments", message)
}

#[derive(Clone, Deserialize, Serialize, PartialEq, Debug)]
struct Identity {
    index_id: String,
    population_id: String,
    recipe_id: String,
    dimensions: usize,
    snapshot: u64,
    scope: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    mission: Option<MissionCut>,
}
impl Identity {
    fn request(&self, operation: &str) -> Value {
        let mut request = json!({"operation":operation,"index_id":self.index_id,"population_id":self.population_id,
            "recipe_id":self.recipe_id,"dimensions":self.dimensions,"snapshot":self.snapshot,"scope":self.scope});
        if let Some(mission) = &self.mission {
            mission.fields(&mut request);
        }
        request
    }
    fn check(&self, response: &Value) -> Result<()> {
        for (key, expected) in [
            ("index_id", json!(self.index_id)),
            ("population_id", json!(self.population_id)),
            ("recipe_id", json!(self.recipe_id)),
            ("dimensions", json!(self.dimensions)),
            ("snapshot", json!(self.snapshot)),
            ("scope", json!(self.scope)),
        ] {
            if response.get(key) != Some(&expected) {
                return Err(Error::new(
                    "population_identity_mismatch",
                    "Population response differs from the exact requested identity",
                ));
            }
        }
        if let Some(mission) = &self.mission {
            if serde_json::from_value::<MissionCut>(response.clone())
                .ok()
                .as_ref()
                != Some(mission)
            {
                return Err(Error::new(
                    "population_identity_mismatch",
                    "Population response differs from its selected Mission, physical root or scientific cut",
                ));
            }
        }
        Ok(())
    }
}

#[derive(Clone, Deserialize, Serialize, Debug)]
struct FrameLimit {
    maximum_batch_size: u64,
    frame: String,
    max_frame_bytes: u64,
}
#[derive(Clone, Deserialize, Serialize, Debug)]
struct FailedShape {
    padded_tokens: u64,
    maximum_tokens: u64,
    available: u64,
}

#[derive(Debug, PartialEq)]
struct BatchChoice {
    requested: u64,
    // A shorter last group in a window is not a deliberate throughput probe.
    target: u64,
}

#[derive(Clone, Copy)]
struct TurnRate {
    rows: u64,
    mean_tokens: f64,
    useful_tokens_per_second: f64,
}

// A long population and live readers use the same non-preemptive adapter.
// Calibrate again on resume: a persisted throughput winner from yesterday
// says nothing about who is waiting today. Never trim an individual input
// or convert a partial performance sample to a whole-batch observation.
#[derive(Default)]
struct SharedTurns {
    sample: Option<(u64, f64)>,
    quiet: u32,
    last_size: u64,
    reference: Option<TurnRate>,
    probe: Option<TurnRate>,
    plateau: bool,
}

impl SharedTurns {
    // One ordinary foreground ranking turn on this adapter. This is a
    // batching preference, not a timeout. Work continues between requests.
    const RANKER_SECONDS: f64 = 1.0;

    fn request(&self, choice: &BatchChoice, lengths: &[u64]) -> u64 {
        if lengths.is_empty() {
            return choice.requested;
        }
        let Some((tokens, seconds)) = self.sample else {
            // Even a cold singleton carries the real tokenizer, frame, and
            // population costs. The first observation can grow immediately.
            return if self.last_size == 0 {
                1
            } else {
                choice.requested
            };
        };
        // Padded tokens predict occupancy, but only useful tokens count as
        // delivered work. Even one whole row can occupy more than a turn.
        let goal = Self::RANKER_SECONDS * tokens as f64 / seconds;
        let mut count = 0u64;
        for &longest in lengths.iter().take(choice.requested as usize) {
            if count > 0 && (count as f64 + 0.5) * longest as f64 > goal {
                break;
            }
            count += 1;
        }
        let ordinary = count.max(1);
        let Some(base) = self.reference else {
            return ordinary;
        };
        if self.quiet < 2 || !comparable_lengths(lengths[0] as f64, base.mean_tokens) {
            return ordinary;
        }
        // A quiet exchange says we did not have to queue. A reader may
        // still have waited the entire frame behind us. Only spend more
        // than an ordinary turn on a probe or a demonstrated improvement.
        let next = if self.plateau {
            base.rows
        } else if let Some(probe) = self.probe {
            probe.rows
        } else {
            base.rows.saturating_mul(2)
        };
        ordinary.max(
            next.min(choice.requested)
                .min(self.last_size.saturating_mul(2)),
        )
    }

    fn learn(&mut self, current: TurnRate, service: f64) {
        let Some(base) = self
            .reference
            .filter(|base| comparable_lengths(current.mean_tokens, base.mean_tokens))
        else {
            self.reference = Some(current);
            self.probe = None;
            self.plateau = false;
            self.quiet = 1;
            return;
        };
        if current.rows == base.rows {
            // Recalibrate if the same work is now running in a different
            // speed regime. A window tail at a smaller size is no such proof.
            if !comparable_lengths(
                current.useful_tokens_per_second,
                base.useful_tokens_per_second,
            ) {
                self.plateau = false;
                self.quiet = 1;
            }
            self.reference = Some(current);
            self.probe = None;
            return;
        }
        if current.rows < base.rows {
            return;
        }
        // Keep efficient short batches on the ordinary Scheduler path. For
        // longer turns require an improvement above small timing variations
        // on TWO completed batches of this width. Never credit padded tokens
        // or compare GPU time alone against a full durable completion.
        if service > Self::RANKER_SECONDS {
            if current.useful_tokens_per_second < 1.05 * base.useful_tokens_per_second {
                self.plateau = true;
                self.probe = None;
                return;
            }
            if !self.probe.is_some_and(|prior| {
                prior.rows == current.rows
                    && comparable_lengths(prior.mean_tokens, current.mean_tokens)
            }) {
                self.probe = Some(current);
                self.plateau = false;
                return;
            }
        }
        self.reference = Some(current);
        self.probe = None;
        self.plateau = false;
    }

    fn observe(&mut self, response: &Value, requested: u64) -> Option<f64> {
        self.sample = None;
        self.last_size = number(response, "completed");
        let quiet = std::mem::take(&mut self.quiet);
        let run = &response["metrics"];
        let exchange = response["engine_metrics"]["embedding_exchange_seconds"].as_f64()?;
        let service = run["total_seconds"].as_f64()?;
        let seconds = run["inference_seconds"].as_f64()?;
        let padded = number(run, "padded_tokens");
        let completed = self.last_size;
        if !(seconds > 0.0 && seconds <= service && exchange > 0.0) || padded == 0 || completed == 0
        {
            return None;
        }
        let excess = (exchange - service).max(0.0);
        self.sample = Some((padded, service));
        let useful = number(run, "input_tokens");
        let comparison = response["engine_metrics"]["comparison_seconds"].as_f64();
        // Transport normally costs milliseconds. A queued reader, cold
        // model load or short completion is not a fair performance trial.
        if excess < 0.1
            && run["model_load_seconds"].as_f64().unwrap_or_default() < 0.1
            && completed == requested
            && useful > 0
            && useful <= padded
            && let Some(wall) = comparison.filter(|t| t.is_finite() && *t >= service)
        {
            self.quiet = quiet.saturating_add(1);
            self.learn(
                TurnRate {
                    rows: completed,
                    mean_tokens: useful as f64 / completed as f64,
                    useful_tokens_per_second: useful as f64 / wall,
                },
                service,
            );
        } else {
            self.probe = None;
        }
        Some(excess)
    }
}

fn comparable_lengths(a: f64, b: f64) -> bool {
    a >= b * 0.8 && a <= b * 1.25
}

#[derive(Clone, Deserialize, Serialize, Debug)]
struct Scheduler {
    next_batch: u64,
    length_bucket: u32,
    best_batch: u64,
    best_tokens_per_second: f64,
    best_mean_tokens: f64,
    slower_probes: u32,
    #[serde(default)]
    slower_probe_size: u64,
    slower_batch: Option<u64>,
    memory_available: u64,
    oom_batch: Option<u64>,
    #[serde(default)]
    token_order: bool,
    #[serde(default)]
    fitting_tokens: Option<u64>,
    #[serde(default)]
    failed_shape: Option<FailedShape>,
    completed_batches: u64,
    measured_bytes: u64,
    measured_seconds: f64,
    minimum_bytes_per_second: Option<f64>,
    maximum_bytes_per_second: Option<f64>,
    #[serde(default)]
    whole_batch_rate: bool,
    #[serde(default)]
    frame_limit: Option<FrameLimit>,
    #[serde(default)]
    throughput_basis_version: u32,
}
impl Default for Scheduler {
    fn default() -> Self {
        Self {
            next_batch: 1,
            length_bucket: 0,
            best_batch: 1,
            best_tokens_per_second: 0.0,
            best_mean_tokens: 0.0,
            slower_probes: 0,
            slower_probe_size: 0,
            slower_batch: None,
            memory_available: 0,
            oom_batch: None,
            token_order: false,
            fitting_tokens: None,
            failed_shape: None,
            completed_batches: 0,
            measured_bytes: 0,
            measured_seconds: 0.0,
            minimum_bytes_per_second: None,
            maximum_bytes_per_second: None,
            whole_batch_rate: true,
            frame_limit: None,
            throughput_basis_version: THROUGHPUT_BASIS_VERSION,
        }
    }
}
impl Scheduler {
    fn update_rate_basis(&mut self) {
        if !self.whole_batch_rate || self.throughput_basis_version != THROUGHPUT_BASIS_VERSION {
            // Preserve completed work and actual capacity evidence. Inference-only
            // rates and rates from the old transport path do not predict the new
            // completion path; begin a fresh singleton baseline in this regime.
            self.next_batch = 1;
            self.best_tokens_per_second = 0.0;
            self.best_mean_tokens = 0.0;
            self.best_batch = 1;
            self.slower_probes = 0;
            self.slower_probe_size = 0;
            self.slower_batch = None;
            self.fitting_tokens = None;
            self.failed_shape = None;
            self.measured_bytes = 0;
            self.measured_seconds = 0.0;
            self.minimum_bytes_per_second = None;
            self.maximum_bytes_per_second = None;
            self.whole_batch_rate = true;
            self.throughput_basis_version = THROUGHPUT_BASIS_VERSION;
        }
    }
    fn constrain_frame(&mut self) {
        if let Some(limit) = &self.frame_limit {
            self.next_batch = self.next_batch.min(limit.maximum_batch_size);
        }
    }
    fn lookahead(&self, remaining: u64) -> u64 {
        // A geometric mean balances the number of neighboring batches that
        // can exchange outliers against upfront work before the first commit.
        // The selected queue range and actual transport frame bound this further.
        let width = self.next_batch.max(self.best_batch).min(remaining);
        let product = remaining as u128 * width as u128;
        let root = product.isqrt();
        (root + u128::from(root * root < product)) as u64
    }
    fn choose(&mut self, next_bytes: u64, lengths: &[u64]) -> BatchChoice {
        if self.token_order != !lengths.is_empty() {
            // A change of measurement units invalidates the old rate bucket.
            self.token_order = !lengths.is_empty();
            self.length_bucket = u32::MAX;
        }
        let Some(&first) = lengths.first() else {
            let target = self.batch(next_bytes);
            return BatchChoice {
                requested: target,
                target,
            };
        };
        let mut target = self.batch(first);
        let mut requested = 1;
        for (i, &longest) in lengths.iter().take(target as usize).enumerate().skip(1) {
            if !comparable_lengths(longest as f64, first as f64) {
                // Never turn a discontinuity into a low-throughput example for
                // the short group. The outlier leads the next ordered batch.
                break;
            }
            let padded = longest as u128 * (i + 1) as u128;
            if self.fitting_tokens.is_some_and(|n| padded > n as u128)
                || self.failed_shape.as_ref().is_some_and(|s| {
                    comparable_lengths(longest as f64, s.maximum_tokens as f64)
                        && padded >= s.padded_tokens as u128
                })
            {
                // This is a deliberate measurement of the largest predicted
                // fitting prefix. A smaller prefix will be tried only after
                // an actual failure or a measured throughput regression.
                target = requested;
                break;
            }
            requested = (i + 1) as u64;
        }
        BatchChoice { requested, target }
    }
    fn batch(&mut self, next_length: u64) -> u64 {
        let bucket = 64 - next_length.max(1).leading_zeros();
        if self.length_bucket != 0 && bucket != self.length_bucket {
            // Measure a singleton when the actual length regime changes;
            // long-input completion can favor it even when larger batches fit.
            // Then grow using whole-batch measurements, not an inherited size.
            self.next_batch = 1;
            self.best_batch = 1;
            self.best_tokens_per_second = 0.0;
            self.best_mean_tokens = 0.0;
            self.slower_probes = 0;
            self.slower_batch = None;
            self.oom_batch = None;
            self.frame_limit = None;
        }
        self.length_bucket = bucket;
        self.constrain_frame();
        self.next_batch.max(1)
    }
    fn frame_limit(&mut self, error: &Error, requested: u64) -> Result<()> {
        let details = error.details.as_ref().unwrap_or(&Value::Null);
        let maximum = number(details, "maximum_batch_size");
        let observed_request = number(details, "requested_batch_size");
        let frame = details["frame"].as_str().unwrap_or("");
        let bytes = number(details, "max_frame_bytes");
        if error.code != "embedding_frame_limit"
            || maximum == 0
            || maximum >= requested
            || observed_request > requested
            || maximum >= observed_request
            || bytes == 0
            || !matches!(frame, "request" | "response")
        {
            return Err(Error {
                code: error.code.clone(),
                message: error.message.clone(),
                details: error.details.clone(),
            });
        }
        self.frame_limit = Some(FrameLimit {
            maximum_batch_size: maximum,
            frame: frame.into(),
            max_frame_bytes: bytes,
        });
        self.next_batch = maximum;
        Ok(())
    }
    fn oom(&mut self, error: &Error, requested: u64) -> Result<()> {
        let detail = error.details.as_ref().unwrap_or(&Value::Null);
        let actual = detail["token_counts"]
            .as_array()
            .map(|v| v.len() as u64)
            .unwrap_or(0);
        if error.code != "cuda_out_of_memory"
            || detail["phase"] != "inference"
            || detail["retryable"] != true
            || actual > requested
            || actual <= 1
        {
            return Err(Error {
                code: error.code.clone(),
                message: error.message.clone(),
                details: error.details.clone(),
            });
        }
        let padded = number(detail, "padded_tokens");
        if padded == 0 || padded % actual != 0 {
            return Err(Error::new(
                "embedding_protocol_error",
                "Missing GPU failure extent",
            ));
        }
        self.oom_batch = Some(self.oom_batch.map_or(actual, |old| old.min(actual)));
        self.next_batch = if self.best_tokens_per_second > 0.0 && self.best_batch < actual {
            self.best_batch
        } else {
            (actual / 2).max(1)
        };
        let memory = &detail["cuda_memory"];
        let available = number(memory, "free_bytes").saturating_add(
            number(memory, "reserved_bytes").saturating_sub(number(memory, "allocated_bytes")),
        );
        if available > 0 {
            self.memory_available = available;
        }
        self.failed_shape = Some(FailedShape {
            padded_tokens: padded,
            maximum_tokens: padded / actual,
            available,
        });
        self.slower_probes = 0;
        self.constrain_frame();
        Ok(())
    }
    fn succeeded(&mut self, response: &Value, elapsed: f64, requested: u64, bytes: u64) {
        let completed = number(response, "completed");
        if completed == 0 {
            return;
        }
        self.completed_batches += 1;
        self.measured_bytes = self.measured_bytes.saturating_add(bytes);
        self.measured_seconds += elapsed;
        if elapsed > 0.0 && bytes > 0 {
            let rate = bytes as f64 / elapsed;
            self.minimum_bytes_per_second =
                Some(self.minimum_bytes_per_second.map_or(rate, |v| v.min(rate)));
            self.maximum_bytes_per_second =
                Some(self.maximum_bytes_per_second.map_or(rate, |v| v.max(rate)));
        }
        let metrics = &response["metrics"];
        let tokens = number(metrics, "input_tokens");
        let mean = tokens as f64 / completed as f64;
        // The optimization target is durably completed work, including local
        // selection, transport, parsing and commit, not just GPU forward time.
        let comparison_seconds = response["engine_metrics"]["comparison_seconds"]
            .as_f64()
            .unwrap_or(elapsed);
        let rate = if comparison_seconds.is_finite() && comparison_seconds > 0.0 {
            tokens as f64 / comparison_seconds
        } else {
            0.0
        };
        let memory = &metrics["cuda_memory"];
        let allocated = number(memory, "allocated_bytes");
        let peak = number(memory, "peak_allocated_bytes");
        let reserved = number(memory, "reserved_bytes");
        let available =
            number(memory, "free_bytes").saturating_add(reserved.saturating_sub(allocated));
        let transient = peak.saturating_sub(allocated);
        let padded = number(metrics, "padded_tokens");
        if transient > 0 && padded > 0 && memory["free_bytes"].as_u64().is_some() {
            let capacity = (padded as u128 * available as u128 / transient as u128)
                .min(u64::MAX as u128) as u64;
            self.fitting_tokens = Some(capacity);
            if self.failed_shape.as_ref().is_some_and(|failed| {
                // Extra space for one token or a shorter row is insufficient
                // evidence to repeat a failed long batch.
                let one_row =
                    (transient as u128 * failed.maximum_tokens as u128).div_ceil(padded as u128);
                (failed.available > 0
                    && available.saturating_sub(failed.available) as u128 >= one_row
                    && capacity >= failed.padded_tokens)
                    || (padded >= failed.padded_tokens
                        && comparable_lengths(
                            (padded / completed) as f64,
                            failed.maximum_tokens as f64,
                        ))
            }) {
                self.failed_shape = None;
                self.oom_batch = None;
            }
        }
        if completed < requested {
            // A window or eligibility boundary is useful memory evidence but
            // not a performance trial at the requested size.
            return;
        }
        let comparable =
            self.best_mean_tokens == 0.0 || comparable_lengths(mean, self.best_mean_tokens);
        // Extra device-wide headroom can invalidate an OOM observation, but
        // cannot invalidate measured completion throughput or its confirmation.
        // Changed work shape remains the reason to reset both kinds of evidence.
        let more_headroom = transient > 0
            && self.memory_available > 0
            && available.saturating_sub(self.memory_available) >= (transient / completed).max(1);
        if !comparable {
            self.oom_batch = None;
            self.slower_batch = None;
            self.slower_probes = 0;
        } else if more_headroom && self.failed_shape.is_none() {
            self.oom_batch = None;
        }
        if self.oom_batch.is_none() && self.slower_batch.is_none() {
            self.memory_available = available;
        }
        if rate > 0.0
            && (self.best_tokens_per_second == 0.0
                || !comparable
                || rate >= self.best_tokens_per_second)
        {
            self.best_tokens_per_second = rate;
            self.best_mean_tokens = mean;
            self.best_batch = completed;
            self.slower_probes = 0;
        } else if rate > 0.0
            && comparable
            && completed > self.best_batch
            && rate < self.best_tokens_per_second * 0.9
        {
            if self.slower_probe_size != completed {
                self.slower_probes = 0;
                self.slower_probe_size = completed;
            }
            self.slower_probes += 1;
            if self.slower_probes >= 2 {
                self.next_batch = self.best_batch;
                self.slower_batch = Some(
                    self.slower_batch
                        .map_or(completed, |old| old.min(completed)),
                );
                self.memory_available = available;
                self.slower_probes = 0;
                return;
            }
            // Confirm the observed regression at this size before treating it
            // as a bottleneck; do not grow through the slower observation.
            self.next_batch = completed;
            return;
        } else {
            self.slower_probes = 0;
        }
        let mut proposed = completed.saturating_mul(2).min(i64::MAX as u64);
        // Use device-wide headroom plus this worker's reusable cache. No
        // invented reserve or fixed per-job VRAM partition is introduced.
        if !self.token_order && transient > 0 && memory["free_bytes"].as_u64().is_some() {
            let memory_fit = (completed as u128 * available as u128 / transient as u128)
                .min(i64::MAX as u128) as u64;
            proposed = proposed.min(memory_fit.max(1));
        }
        let count_limit = self
            .oom_batch
            .filter(|_| !self.token_order || self.failed_shape.is_none());
        if let Some(failed) = count_limit.into_iter().chain(self.slower_batch).min() {
            if proposed >= failed {
                // Search unexplored fitting sizes below the measured bound.
                // Once adjacent, reuse the successful size until observations
                // change; there is no periodic retry of a known bad batch.
                proposed = if completed < failed {
                    completed + (failed - completed) / 2
                } else {
                    failed.saturating_sub(1)
                };
            }
        }
        self.next_batch = proposed.max(1);
        self.constrain_frame();
    }
    fn estimate(&self, remaining_bytes: u64) -> Value {
        if self.measured_bytes == 0 || self.measured_seconds <= 0.0 {
            return json!({"basis":"No completed inference measurement yet; no completion estimate claimed"});
        }
        let rate = self.measured_bytes as f64 / self.measured_seconds;
        let range = match (self.minimum_bytes_per_second, self.maximum_bytes_per_second) {
            (Some(slow), Some(fast)) if slow > 0.0 && fast > 0.0 => {
                json!([remaining_bytes as f64 / fast, remaining_bytes as f64 / slow])
            }
            _ => Value::Null,
        };
        json!({"remaining_seconds_at_observed_mean":remaining_bytes as f64/rate,
            "remaining_seconds_at_observed_rate_range":range,"measured_bytes":self.measured_bytes,
            "measured_seconds":self.measured_seconds,"basis":"Observed bytes per wall second; conditional extrapolation, not a bound. Unseen longer-token work and shared GPU pressure can change it."})
    }
}

#[derive(Deserialize, Serialize)]
struct Checkpoint {
    identity: Identity,
    scheduler: Scheduler,
}
struct Files {
    _lock: File,
    state: PathBuf,
    log: File,
    json_output: bool,
}
fn private_open(path: &Path, append: bool, create_new: bool) -> Result<File> {
    let mut options = OpenOptions::new();
    options
        .read(true)
        .write(true)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW | libc::O_CLOEXEC);
    if append {
        options.append(true).create(true);
    }
    if create_new {
        options.create_new(true);
    }
    let file = options.open(path)?;
    if !file.metadata()?.is_file() || file.metadata()?.permissions().mode() & 0o077 != 0 {
        return Err(Error::new(
            "population_file_permissions",
            "Population log and state files must be private regular files",
        ));
    }
    Ok(file)
}
impl Files {
    fn open(database: &Path, identity: &Identity, log: &Path, json_output: bool) -> Result<Self> {
        let parent = database
            .parent()
            .ok_or_else(|| invalid("Database parent is absent"))?;
        let key = sha256(format!("{}\n{}", database.display(), identity.population_id).as_bytes());
        let base = parent.join(format!(".embedding-population-{key}"));
        let lock_path = PathBuf::from(format!("{}.embedding-population.lock", database.display()));
        let lock = private_open(&lock_path, true, false)?;
        if unsafe { libc::flock(lock.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } != 0 {
            return Err(Error::new(
                "population_busy",
                "Another embedding driver owns this exact index",
            ));
        }
        let mut logfile = private_open(log, true, false)?;
        if logfile.metadata()?.len() > 0 {
            // A selected append destination must already be this exact run's
            // log. Never append JSON to another private file (including a DB).
            let mut first = String::new();
            BufReader::new((&mut logfile).take(1_048_576)).read_line(&mut first)?;
            let previous: Value = serde_json::from_str(&first)?;
            identity.check(&previous["population"])?;
        }
        Ok(Self {
            _lock: lock,
            state: base.with_extension("json"),
            log: logfile,
            json_output,
        })
    }
    fn load(&self, identity: &Identity) -> Result<Scheduler> {
        match private_open(&self.state, false, false) {
            Ok(file) => {
                let mut state: Checkpoint = serde_json::from_reader(file)?;
                if state.identity != *identity || state.scheduler.next_batch == 0 {
                    return Err(Error::new(
                        "population_identity_mismatch",
                        "Saved scheduler belongs to a different exact population",
                    ));
                }
                state.scheduler.update_rate_basis();
                // Item counts depend on the current encoding and worker byte
                // limits. Fresh preflight re-establishes them before inference.
                state.scheduler.frame_limit = None;
                Ok(state.scheduler)
            }
            Err(_)
                if self
                    .state
                    .symlink_metadata()
                    .is_err_and(|e| e.kind() == io::ErrorKind::NotFound) =>
            {
                Ok(Scheduler::default())
            }
            Err(error) => Err(error),
        }
    }
    fn save(&self, identity: &Identity, scheduler: &Scheduler) -> Result<()> {
        let temporary = self
            .state
            .with_extension(format!("tmp-{}", std::process::id()));
        let result = (|| {
            let mut file = private_open(&temporary, false, true)?;
            serde_json::to_writer(
                &mut file,
                &Checkpoint {
                    identity: identity.clone(),
                    scheduler: scheduler.clone(),
                },
            )?;
            file.write_all(b"\n")?;
            file.sync_all()?;
            fs::rename(&temporary, &self.state)?;
            File::open(self.state.parent().unwrap())?.sync_all()?;
            Ok(())
        })();
        if result.is_err() {
            let _ = fs::remove_file(&temporary);
        }
        result
    }
    fn event(&mut self, mut event: Value) -> Result<()> {
        event["unix_seconds"] = json!(now());
        writeln!(self.log, "{event}")?;
        self.log.flush()?;
        self.log.sync_data()?;
        display(&event, self.json_output)
    }
}
fn display(value: &Value, json_output: bool) -> Result<()> {
    let mut output = io::stdout().lock();
    if json_output {
        writeln!(output, "{value}")?;
    } else {
        let phase = value
            .get("event")
            .or_else(|| value.get("phase"))
            .and_then(Value::as_str)
            .unwrap_or("status");
        let population = value.get("population").unwrap_or(value);
        write!(
            output,
            "{phase}: {} / {} unique texts complete; {} remain",
            number(population, "completed_texts"),
            number(population, "target_texts"),
            number(population, "remaining_texts")
        )?;
        if population["phase"] == "preparing" {
            write!(
                output,
                "; inspected {} / {} retained passages",
                number(population, "scanned_passages"),
                number(population, "total_scan_passages")
            )?;
        }
        if let Some(code) = value["error"]["code"].as_str() {
            write!(output, "; {code}")?;
        }
        if let Some(estimate) = value["estimate"]["remaining_seconds_at_observed_mean"].as_f64() {
            write!(
                output,
                "; conditional ETA {:.1} hours at observed byte rate",
                estimate / 3600.0
            )?;
        }
        writeln!(output)?;
    }
    output.flush()?;
    Ok(())
}

struct RecipePin {
    id: String,
    dimensions: usize,
}
struct Options {
    expected_recipe: Option<RecipePin>,
    database: PathBuf,
    config: Option<PathBuf>,
    log: Option<PathBuf>,
    population: String,
    index: String,
    snapshot: u64,
    scope: String,
    mission_root: Option<MissionRoot>,
    mission_cut: Option<i64>,
    selection: bool,
    refresh_on_upkeep: bool,
    prepare_only: bool,
    status: bool,
    scan_batch: u64,
    max_batches: Option<u64>,
    json_output: bool,
}
fn options(args: &[String]) -> Result<Options> {
    let mut values = BTreeMap::new();
    let mut i = 0;
    while i < args.len() {
        let key = args[i].as_str();
        let flag = matches!(
            key,
            "--prepare-only" | "--status" | "--upkeep-selection" | "--refresh-on-upkeep"
        );
        if !matches!(
            key,
            "--database"
                | "--embedding-config"
                | "--population-id"
                | "--index-id"
                | "--snapshot"
                | "--scope"
                | "--log"
                | "--scan-batch-size"
                | "--max-batches"
                | "--format"
                | "--prepare-only"
                | "--status"
                | "--upkeep-selection"
                | "--refresh-on-upkeep"
                | "--project-id"
                | "--mission-id"
                | "--root-identity"
                | "--project-commit-cut"
                | "--expected-recipe-id"
                | "--expected-dimensions"
        ) {
            return Err(invalid("Unknown option; use --help"));
        }
        let value = if flag {
            "true".to_owned()
        } else {
            i += 1;
            args.get(i)
                .filter(|s| !s.starts_with("--"))
                .cloned()
                .ok_or_else(|| invalid("Option requires a value"))?
        };
        if values.insert(key.to_owned(), value).is_some() {
            return Err(invalid("Duplicate option"));
        }
        i += 1;
    }
    let required = |key: &str| {
        values
            .get(key)
            .filter(|v| !v.is_empty())
            .cloned()
            .ok_or_else(|| invalid(&format!("{key} is required")))
    };
    let positive = |value: &str| {
        value
            .parse::<u64>()
            .ok()
            .filter(|n| *n > 0 && *n <= i64::MAX as u64)
            .ok_or_else(|| invalid("Batch sizes require a positive integer"))
    };
    let path = |key: &str| -> Result<PathBuf> {
        let path = PathBuf::from(required(key)?);
        if !path.is_absolute() {
            return Err(invalid("Paths must be absolute"));
        }
        Ok(path)
    };
    let status = values.contains_key("--status");
    let format = values.get("--format").map(String::as_str).unwrap_or("text");
    if !matches!(format, "text" | "json") {
        return Err(invalid("--format is text or json"));
    }
    if status && (values.contains_key("--prepare-only") || values.contains_key("--max-batches")) {
        return Err(invalid("--status cannot request work"));
    }
    let scope = values
        .get("--scope")
        .map(String::as_str)
        .unwrap_or(EXTERNAL_SCOPE);
    if !matches!(scope, EXTERNAL_SCOPE | INTERNAL_SCOPE | MISSION_SCOPE) {
        return Err(invalid("Unsupported --scope"));
    }
    let selection = values.contains_key("--upkeep-selection");
    let refresh_on_upkeep = values.contains_key("--refresh-on-upkeep");
    if refresh_on_upkeep
        && (selection
            || status
            || values.contains_key("--prepare-only")
            || scope != MISSION_SCOPE
            || !values.contains_key("--expected-recipe-id")
            || !values.contains_key("--expected-dimensions"))
    {
        return Err(invalid(
            "Recent work requires an active Mission population and an explicit recipe and dimension pin",
        ));
    }
    let root_keys = [
        "--project-id",
        "--mission-id",
        "--root-identity",
        "--project-commit-cut",
    ];
    if scope != MISSION_SCOPE
        && (selection || root_keys.iter().any(|key| values.contains_key(*key)))
    {
        return Err(invalid(
            "Mission root and cut options require --scope internal_mission_retained",
        ));
    }
    if selection
        && [
            "--population-id",
            "--snapshot",
            "--project-commit-cut",
            "--log",
            "--prepare-only",
            "--status",
            "--max-batches",
            "--scan-batch-size",
        ]
        .iter()
        .any(|k| values.contains_key(*k))
    {
        return Err(invalid(
            "--upkeep-selection reads the next declared cut; it cannot select a fixed population or start work",
        ));
    }
    let mission_root = if scope == MISSION_SCOPE {
        Some(MissionRoot {
            project_id: required("--project-id")?,
            mission_id: required("--mission-id")?,
            root_identity: required("--root-identity")?,
        })
    } else {
        None
    };
    let mission_cut = if scope == MISSION_SCOPE && !selection {
        Some(
            required("--project-commit-cut")?
                .parse::<i64>()
                .ok()
                .filter(|n| *n >= 0)
                .ok_or_else(|| invalid("--project-commit-cut must be a nonnegative integer"))?,
        )
    } else {
        None
    };
    let expected_recipe = match (
        values.get("--expected-recipe-id"),
        values.get("--expected-dimensions"),
    ) {
        (None, None) => None,
        (Some(id), Some(dimensions)) if !id.trim().is_empty() => {
            let dimensions = dimensions
                .parse::<usize>()
                .ok()
                .filter(|n| *n > 0 && i64::try_from(*n).is_ok())
                .ok_or_else(|| invalid("--expected-dimensions must be a positive integer"))?;
            Some(RecipePin {
                id: id.clone(),
                dimensions,
            })
        }
        _ => {
            return Err(invalid(
                "--expected-recipe-id and --expected-dimensions must be supplied together",
            ));
        }
    };
    Ok(Options {
        expected_recipe,
        refresh_on_upkeep,
        database: path("--database")?,
        config: if status && !values.contains_key("--embedding-config") {
            None
        } else {
            Some(path("--embedding-config")?)
        },
        log: if selection || (status && !values.contains_key("--log")) {
            None
        } else {
            Some(path("--log")?)
        },
        population: if selection {
            String::new()
        } else {
            required("--population-id")?
        },
        index: required("--index-id")?,
        snapshot: if selection {
            0
        } else {
            required("--snapshot")?
                .parse::<u64>()
                .ok()
                .filter(|n| *n <= i64::MAX as u64)
                .ok_or_else(|| invalid("--snapshot must be a nonnegative integer"))?
        },
        mission_root,
        mission_cut,
        selection,
        scope: scope.into(),
        prepare_only: values.contains_key("--prepare-only"),
        status,
        scan_batch: values
            .get("--scan-batch-size")
            .map(|v| positive(v))
            .transpose()?
            .unwrap_or(10_000),
        max_batches: values
            .get("--max-batches")
            .map(|v| positive(v))
            .transpose()?,
        json_output: format == "json",
    })
}
fn usage() -> Value {
    json!({"purpose":"Durably populate one explicitly scoped fixed discovery generation using the exact configured embedding recipe.",
        "refresh_on_upkeep":"Optional --refresh-on-upkeep for an active internal_mission_retained job with both recipe preconditions. After durable batches, offer newer completed declarations of the same root one bounded numerical turn. These vectors never advance a population receipt. --max-batches counts both kinds.",
        "syntax":"rh-discovery-embed --database ABS --embedding-config ABS --population-id ID --index-id ID --snapshot N --log ABS [--scope external_latest_representations|internal_latest_complete_representations|internal_mission_retained] [--project-id ID --mission-id ID --root-identity ID --project-commit-cut N] [--prepare-only | --status] [--scan-batch-size N] [--max-batches N] [--format text|json]",
        "upkeep_selection":"rh-discovery-embed --upkeep-selection --database ABS --embedding-config ABS --index-id ID --scope internal_mission_retained --project-id ID --mission-id ID --root-identity ID --format json. Read-only. Resume an existing finite cohort first, otherwise return the latest completed feed declaration and deterministic population ID.",
        "recipe_precondition":"Optional pair for every mode: --expected-recipe-id ID --expected-dimensions N. With a configuration, both must match the loaded numerical configuration before any sidecar, index write or model process. Status also checks the stored population. Omit both for the existing invocation behavior.",
        "default_scope":EXTERNAL_SCOPE,"scopes":{
            MISSION_SCOPE:"Usable retained mathematical source texts of one completed scientific feed, including captures and published revisions. Confirmed encoded capture occurrences use qualified descriptions. Raw passages remain available under their original access rules. Only missing vectors require work. Exact project, Mission, physical root, cut and declaration generation are mandatory.",
            EXTERNAL_SCOPE:"Latest extraction of each exact acquired external original/version at the pinned index generation.",
            INTERNAL_SCOPE:"All admitted complete internal v2/v3 projections, latest usable extraction per immutable scientific revision at the pinned index generation. Retained revisions remain distinct; not a per-caller read authorization or current-head-only selection."
        },"progress":"Every completed preparation or inference batch is committed by the index, then appended to the protected JSONL log.",
        "scheduling":"For the pinned CUDA recipe, order eligible queue windows by exact document token count. Size each group by measured padded-token capacity, observed failures and useful tokens per durable completion second including apportioned preflight. Legacy clients retain length-aware byte grouping. The log reports actual wall time and measured planning cost.",
        "recovery":"SIGTERM/SIGINT stops the owned client; at most the in-flight batch repeats. Restart with identical identity. Exact committed vectors and enumeration progress remain in the index; scheduler sidecar is nonauthoritative.",
        "qualification":"--max-batches explicitly bounds this invocation's inference batches; it is absent for an unrestricted full run. --prepare-only performs no inference. --status opens the index read-only and does not create a runtime, log or scheduler; --embedding-config and --log are optional for status.",
        "limitations":"ETA extrapolates measured work and is conditional, especially before longer-token regimes are measured. Full-run admission must separately establish practical completion and safe interruption.",
        "effects":"Writes only selected derived index, private computation checkpoint/lock and requested log; never Mission state or scientific admission."})
}
// The fixed population goes first on every restart. Its advancement, clock,
// and checkpoint do not count a recent vector as a completed frozen input.
// Separate measurements prevent short new material from obscuring measured
// long-row behavior or forcing a fresh accelerator probe for each old frame.
struct Refresh {
    queue: rh_research_discovery::population::MissionRefresh,
    scheduler: Scheduler,
    turns: SharedTurns,
    planning_per_token: f64,
}

impl Refresh {
    fn serve(&mut self, engine: &Engine, files: &mut Files, population: &Value) -> Result<()> {
        let start = Instant::now();
        let preflight = self.queue.counts().is_empty();
        self.queue.plan(engine)?;
        let planning = start.elapsed().as_secs_f64();
        let lengths = self.queue.counts();
        if lengths.is_empty() && self.queue.examined == 0 {
            return Ok(());
        }
        // Keep the original cut visible without counting the preceding
        // frame's token, timing or insertion metrics a second time.
        let population = json!({"population_id":population["population_id"],
            "snapshot":population["snapshot"],"project_commit_cut":population["project_commit_cut"],
            "completed_texts":population["completed_texts"],"remaining_texts":population["remaining_texts"],
            "target_texts":population["target_texts"],"phase":population["phase"]});
        if lengths.is_empty() {
            return files.event(json!({"event":"refresh_scan","population":population,
                "sources_examined":self.queue.examined,"wall_seconds":planning}));
        }
        if preflight {
            self.planning_per_token = planning / lengths.iter().map(|n| *n as f64).sum::<f64>();
        }
        let choice = self.scheduler.choose(0, lengths);
        let batch = self.turns.request(&choice, lengths);
        let result = self.queue.embed(engine, batch as usize);
        let elapsed = start.elapsed().as_secs_f64();
        let mut recent = match result {
            Ok(v) => v,
            Err(e) if e.code == "cuda_out_of_memory" || e.code == "embedding_frame_limit" => {
                if e.code == "cuda_out_of_memory" {
                    self.scheduler.oom(&e, batch)?;
                } else {
                    self.scheduler.frame_limit(&e, batch)?;
                }
                return files.event(
                    json!({"event":"refresh_reduced_batch","population":population,
                  "code":e.code,"requested_batch_size":batch,"wall_seconds":elapsed}),
                );
            }
            // In particular, propagate the original typed pressure result.
            Err(e) => return Err(e),
        };
        if number(&recent, "completed") > 0 {
            let share = self.planning_per_token * number(&recent["metrics"], "input_tokens") as f64;
            recent["engine_metrics"]["comparison_seconds"] = json!(elapsed - planning + share);
            let overhead = self.turns.observe(&recent, batch);
            recent["engine_metrics"]["exchange_overhead_seconds"] = json!(overhead);
            self.scheduler.succeeded(
                &recent,
                elapsed,
                choice.target,
                number(&recent, "batch_text_bytes"),
            );
        }
        files.event(
            json!({"event":"refresh_progress","population":population,"recent":recent,
          "planning_seconds":planning,"sources_examined":self.queue.examined,
          "requested_batch_size":batch,"wall_seconds":elapsed}),
        )
    }
}

fn work(options: Options) -> Result<i32> {
    let config: Option<EmbeddingConfig> = options
        .config
        .as_ref()
        .map(|path| -> Result<EmbeddingConfig> { Ok(serde_json::from_reader(File::open(path)?)?) })
        .transpose()?;
    if let (Some(pin), Some(config)) = (&options.expected_recipe, &config) {
        if config.recipe_id != pin.id || config.dimensions != pin.dimensions {
            return Err(Error::new(
                "embedding_recipe_mismatch",
                "Loaded embedding configuration differs from the required recipe or dimensions",
            ));
        }
    }
    let database = fs::canonicalize(&options.database)?;
    if options.selection {
        let config = config.as_ref().unwrap();
        let engine = Engine::open(&database, false)?;
        let result = engine.mission_vector_selection(
            &options.index,
            options.mission_root.as_ref().unwrap(),
            &config.recipe_id,
            config.dimensions,
        )?;
        if options.json_output {
            println!("{}", result);
        } else {
            println!(
                "{} at scientific cut {} (index generation {})",
                result["state"], result["project_commit_cut"], result["snapshot_generation"]
            );
        }
        return Ok(0);
    }
    let mission =
        options
            .mission_cut
            .zip(options.mission_root)
            .map(|(project_commit_cut, root)| MissionCut {
                root,
                project_commit_cut,
            });
    if options.status {
        let mut engine = Engine::open(&database, false)?;
        let mut request = json!({"operation":"population_status","index_id":options.index,"population_id":options.population,"snapshot":options.snapshot,"scope":options.scope});
        if let Some(cut) = &mission {
            cut.fields(&mut request);
        }
        let status = engine.execute(request)?;
        if status["index_id"] != options.index
            || status["population_id"] != options.population
            || status["snapshot"] != options.snapshot
            || status["scope"] != options.scope
        {
            return Err(Error::new(
                "population_identity_mismatch",
                "Population differs from the requested index, snapshot or scope",
            ));
        }
        if let Some(pin) = &options.expected_recipe {
            if status["recipe_id"] != pin.id || status["dimensions"] != pin.dimensions {
                return Err(Error::new(
                    "embedding_recipe_mismatch",
                    "Stored population differs from the required recipe or dimensions",
                ));
            }
        }
        if let Some(config) = &config {
            if status["recipe_id"] != config.recipe_id || status["dimensions"] != config.dimensions
            {
                return Err(Error::new(
                    "population_identity_mismatch",
                    "Population differs from the selected embedding configuration",
                ));
            }
        }
        display(&status, options.json_output)?;
        return Ok(0);
    }
    let config = config.unwrap();
    let identity = Identity {
        index_id: options.index,
        population_id: options.population,
        recipe_id: config.recipe_id.clone(),
        dimensions: config.dimensions,
        snapshot: options.snapshot,
        scope: options.scope,
        mission,
    };
    let mut files = Files::open(
        &database,
        &identity,
        options.log.as_ref().unwrap(),
        options.json_output,
    )?;
    let mut scheduler = files.load(&identity)?;
    let mut engine = Engine::open(&database, true)?;
    let mut sharing = config
        .reranker_recipe_id
        .is_some()
        .then(SharedTurns::default);
    engine.set_embedding_process(config)?;
    unsafe {
        libc::signal(libc::SIGTERM, stop as *const () as libc::sighandler_t);
        libc::signal(libc::SIGINT, stop as *const () as libc::sighandler_t);
    }
    files.event(json!({"event":"started","population":identity.request("population_status"),"scheduling":"Resume exact committed index work; scheduling state is not source authority"}))?;
    let result = (|| -> Result<i32> {
        let mut prepare = identity.request("population_prepare");
        prepare["scan_batch_size"] = json!(options.scan_batch);
        let mut population;
        let mut previous_cursor = None;
        loop {
            if STOP_REQUESTED.load(Ordering::Relaxed) {
                return Ok(130);
            }
            let started = Instant::now();
            population = engine.execute(prepare.clone())?;
            identity.check(&population)?;
            let elapsed = started.elapsed().as_secs_f64();
            let cursor = number(&population, "scanned_passages");
            let remaining = number(&population, "total_scan_passages").saturating_sub(cursor);
            let estimate = previous_cursor.and_then(|before: u64| {
                let delta = cursor.saturating_sub(before);
                (delta > 0).then_some(remaining as f64 * elapsed / delta as f64)
            });
            files.event(json!({"event":"preparation_progress","population":population,"wall_seconds":elapsed,
                "estimated_remaining_seconds":estimate,"estimate_basis":"Most recent bounded scan batch; conditional on remaining source and text costs"}))?;
            previous_cursor = Some(cursor);
            if population["phase"] != "preparing" {
                break;
            }
        }
        files.save(&identity, &scheduler)?;
        if options.prepare_only {
            files.event(json!({"event":"prepared","population":population}))?;
            return Ok(0);
        }
        if population["phase"] == "complete" {
            files.event(json!({"event":"complete","population":population}))?;
            return Ok(0);
        }
        let _work = rh_research_discovery::embeddings::ProductiveOperation::begin(
            engine.shared_embedding_process(),
        )?;
        let initial_batches = scheduler.completed_batches;
        let mut refresh = if options.refresh_on_upkeep {
            Some(Refresh {
                queue: engine.mission_refresh(&prepare)?,
                scheduler: Scheduler::default(),
                turns: SharedTurns::default(),
                planning_per_token: 0.0,
            })
        } else {
            None
        };
        let mut recent_batches = 0;
        let mut window: Option<TokenWindow> = None;
        let mut planning_cost_per_token = 0.0;
        while population["phase"] != "complete" {
            if STOP_REQUESTED.load(Ordering::Relaxed) {
                return Ok(130);
            }
            if options.max_batches.is_some_and(|max| {
                scheduler.completed_batches - initial_batches + recent_batches >= max
            }) {
                files.event(
                    json!({"event":"qualification_batch_boundary","population":population}),
                )?;
                return Ok(0);
            }
            let started = Instant::now();
            let next_bytes = number(&population, "next_text_bytes");
            let mut request = identity.request("population_embed");
            let mut planning_seconds = 0.0;
            let mut planned_texts = 0usize;
            if window.as_ref().is_none_or(|w| w.counts().is_empty()) {
                let lookahead = scheduler.lookahead(number(&population, "remaining_texts"));
                window = match engine.plan_population(&request, lookahead, next_bytes)? {
                    PopulationPlan::Ordered(ordered) => {
                        planning_seconds = started.elapsed().as_secs_f64();
                        planned_texts = ordered.counts().len();
                        let tokens = ordered.counts().iter().map(|&n| n as u128).sum::<u128>();
                        planning_cost_per_token = planning_seconds / tokens as f64;
                        Some(ordered)
                    }
                    PopulationPlan::Reconciled(status) => {
                        identity.check(&status)?;
                        if status.get("scope_reconciled").is_none() && status["phase"] != "complete"
                        {
                            return Err(Error::new(
                                "population_no_progress",
                                "Pending token window is empty",
                            ));
                        }
                        files
                            .event(json!({"event":"population_reconciled","population":status}))?;
                        population = status;
                        continue;
                    }
                    PopulationPlan::Direct => None,
                };
            }
            let lengths = window.as_ref().map_or(&[][..], TokenWindow::counts);
            let choice = scheduler.choose(next_bytes, lengths);
            let batch = sharing
                .as_ref()
                .map_or(choice.requested, |turns| turns.request(&choice, lengths));
            let ordered_turn = !lengths.is_empty();
            request["batch_size"] = json!(batch);
            let before_bytes = number(&population, "completed_bytes");
            let outcome = match window.as_mut() {
                Some(ordered) => engine.embed_population_window(&request, ordered),
                None => engine.execute(request),
            };
            match outcome {
                Ok(mut response) => {
                    identity.check(&response)?;
                    if response.get("scope_reconciled").is_some() {
                        files.event(
                            json!({"event":"population_reconciled","population":response}),
                        )?;
                        population = response;
                        continue;
                    }
                    let elapsed = started.elapsed().as_secs_f64();
                    let completed = number(&response, "completed");
                    if completed == 0 && response["phase"] != "complete" {
                        return Err(Error::new(
                            "population_no_progress",
                            "Population made no durable progress; stopped instead of looping",
                        ));
                    }
                    let bytes = response
                        .get("batch_text_bytes")
                        .and_then(Value::as_u64)
                        .unwrap_or_else(|| {
                            number(&response, "completed_bytes").saturating_sub(before_bytes)
                        });
                    if window.is_some() && completed > 0 {
                        // Charge each comparison its share of the real preflight,
                        // rather than penalizing the first (often singleton)
                        // batch and giving every subsequent batch a free pass.
                        // Progress and ETA retain the actual elapsed wall time.
                        let apportioned = number(&response["metrics"], "input_tokens") as f64
                            * planning_cost_per_token;
                        let timings = &mut response["engine_metrics"];
                        timings["planned_texts"] = json!(planned_texts);
                        timings["token_planning_seconds"] = json!(planning_seconds);
                        timings["apportioned_planning_seconds"] = json!(apportioned);
                        timings["comparison_seconds"] =
                            json!(elapsed - planning_seconds + apportioned);
                    }
                    if let Some(turns) = sharing.as_mut().filter(|_| ordered_turn) {
                        let transport_and_queue = turns.observe(&response, batch);
                        if let Some(timing) = response["engine_metrics"].as_object_mut() {
                            timing.insert(
                                "exchange_overhead_seconds".into(),
                                json!(transport_and_queue),
                            );
                            timing.insert(
                                "population_before_interleaving".into(),
                                json!(choice.requested),
                            );
                            timing.insert("shared_turn".into(), json!({
                                "quiet_exchanges": turns.quiet,
                                "reference_rows": turns.reference.map(|r| r.rows),
                                "reference_input_tokens_per_second": turns.reference.map(|r| r.useful_tokens_per_second),
                                "probe_rows": turns.probe.map(|r| r.rows),
                                "plateau": turns.plateau
                            }));
                        }
                    }
                    scheduler.succeeded(&response, elapsed, choice.target, bytes);
                    files.save(&identity, &scheduler)?;
                    let remaining = number(&response, "target_bytes")
                        .saturating_sub(number(&response, "completed_bytes"));
                    files.event(json!({"event":"embedding_progress","population":response,"requested_batch_size":batch,
                        "wall_seconds":elapsed,"next_batch_size":scheduler.next_batch,"estimated_fitting_padded_tokens":scheduler.fitting_tokens,
                        "estimate":scheduler.estimate(remaining)}))?;
                    population = response;
                    if let Some(extra) = refresh.as_mut()
                        && completed > 0
                        && population["phase"] == "embedding"
                        && !STOP_REQUESTED.load(Ordering::Relaxed)
                        && options.max_batches.is_none_or(|bound| {
                            scheduler.completed_batches - initial_batches + recent_batches < bound
                        })
                    {
                        let interleaved = Instant::now();
                        extra.serve(&engine, &mut files, &population)?;
                        // Include elapsed work in the next old-cut forecast,
                        // but never credit it with retiring old bytes.
                        scheduler.measured_seconds += interleaved.elapsed().as_secs_f64();
                        recent_batches = extra.scheduler.completed_batches;
                    }
                }
                Err(error) if error.code == "cuda_out_of_memory" => {
                    scheduler.oom(&error, batch)?;
                    files.save(&identity, &scheduler)?;
                    files.event(json!({"event":"inference_oom_reduced_batch","population":population,
                        "failed_batch_size":batch,"next_batch_size":scheduler.next_batch,"wall_seconds":started.elapsed().as_secs_f64(),
                        "token_planning_seconds":planning_seconds,"error":request_error(None,&error)["error"]}))?;
                }
                Err(error) if error.code == "embedding_frame_limit" => {
                    scheduler.frame_limit(&error, batch)?;
                    files.save(&identity, &scheduler)?;
                    files.event(
                        json!({"event":"transport_frame_reduced_batch","population":population,
                        "requested_batch_size":batch,"next_batch_size":scheduler.next_batch,
                        "inference_performed":false,"error":request_error(None,&error)["error"]}),
                    )?;
                }
                Err(error) => return Err(error),
            }
        }
        files.event(json!({"event":"complete","population":population}))?;
        Ok(0)
    })();
    match result {
        Ok(130) => {
            let population = engine.execute(identity.request("population_status")).ok();
            files.save(&identity, &scheduler)?;
            files.event(json!({"event":"stopped","population":population,"recovery":"Restart with the same exact population identity; committed index batches are preserved"}))?;
            Ok(130)
        }
        Err(error) => {
            let interrupted = error.code == "interrupted" || STOP_REQUESTED.load(Ordering::Relaxed);
            let population = engine.execute(identity.request("population_status")).ok();
            files.save(&identity, &scheduler)?;
            files.event(json!({"event":if interrupted{"stopped"}else{"error"},"population":population,"error":request_error(None,&error)["error"]}))?;
            if interrupted { Ok(130) } else { Err(error) }
        }
        other => other,
    }
}
fn main() {
    let args = std::env::args().skip(1).collect::<Vec<_>>();
    if args.is_empty() || matches!(args[0].as_str(), "usage" | "--help" | "-h") {
        let value = usage();
        if args.windows(2).any(|v| v == ["--format", "json"]) {
            println!("{value}");
        } else {
            println!(
                "{}\n{}\n\n{}\n{}\n{}",
                value["purpose"].as_str().unwrap(),
                value["syntax"].as_str().unwrap(),
                value["scheduling"].as_str().unwrap(),
                value["recovery"].as_str().unwrap(),
                value["qualification"].as_str().unwrap()
            );
        }
        return;
    }
    match options(&args).and_then(work) {
        Ok(code) => {
            if code != 0 {
                std::process::exit(code);
            }
        }
        Err(error) => {
            eprintln!("{}", request_error(None, &error));
            std::process::exit(1);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    struct Directory(PathBuf);
    impl Directory {
        fn new() -> Self {
            let path = std::env::temp_dir().join(format!(
                "rh-population-driver-{}-{}",
                std::process::id(),
                SystemTime::now()
                    .duration_since(UNIX_EPOCH)
                    .unwrap()
                    .as_nanos()
            ));
            fs::create_dir(&path).unwrap();
            fs::set_permissions(&path, fs::Permissions::from_mode(0o700)).unwrap();
            Self(path)
        }
    }
    impl Drop for Directory {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }
    fn identity() -> Identity {
        Identity {
            index_id: "index-a".into(),
            population_id: "population-a".into(),
            recipe_id: "recipe-a".into(),
            dimensions: 4,
            snapshot: 7,
            scope: EXTERNAL_SCOPE.into(),
            mission: None,
        }
    }
    fn oom(n: usize, longest: u64, free: u64) -> Error {
        Error::new("cuda_out_of_memory", "bounded").with_details(json!({
            "phase":"inference","retryable":true,"token_counts":vec![longest;n],
            "padded_tokens":longest*n as u64,"cuda_memory":{"free_bytes":free}
        }))
    }
    fn completed(n: u64, longest: u64, available: u64) -> Value {
        json!({"completed":n,"metrics":{"input_tokens":n*longest,"padded_tokens":n*longest,
            "cuda_memory":{"allocated_bytes":1000,"reserved_bytes":1000,
                "peak_allocated_bytes":1000+n*longest,"free_bytes":available}}})
    }
    fn shared_report(n: u64, length: u64, service: f64, excess: f64) -> Value {
        json!({"completed":n,"metrics":{"total_seconds":service,
            "inference_seconds":service*0.98,"input_tokens":length*n,"padded_tokens":length*n},
            "engine_metrics":{"embedding_exchange_seconds":service+excess,
                "comparison_seconds":service+excess+0.002}})
    }
    #[test]
    fn shared_population_rejects_quiet_long_frames_with_no_useful_gain() {
        // A resumed throughput target can be much wider than one shared turn.
        // Exercise the real observed 32- and 40-row service costs as well as
        // the first two-row probe on the same nearly linear service curve.
        let choice = BatchChoice {
            requested: 40,
            target: 40,
        };
        let rows = [10575; 40];
        for (width, service) in [(2, 52.21 / 20.), (32, 41.52), (40, 52.21)] {
            let mut turns = SharedTurns::default();
            for _ in 0..2 {
                assert_eq!(turns.request(&choice, &rows), 1);
                turns.observe(&shared_report(1, 10575, 1.28, 0.005), 1);
            }
            assert_eq!(turns.request(&choice, &rows), 2);
            turns.observe(&shared_report(width, 10575, service, 0.005), width);
            for _ in 0..20 {
                assert_eq!(turns.request(&choice, &rows), 1);
                turns.observe(&shared_report(1, 10575, 1.28, 0.005), 1);
            }
            assert!(turns.plateau);
            // A different sustained service rate permits a new probe.
            for _ in 0..2 {
                assert_eq!(turns.request(&choice, &rows), 1);
                turns.observe(&shared_report(1, 10575, 2.05, 0.005), 1);
            }
            assert_eq!(turns.request(&choice, &rows), 2);
        }
    }
    #[test]
    fn shared_turn_gain_needs_useful_tokens_and_durable_time() {
        let choice = BatchChoice {
            requested: 32,
            target: 32,
        };
        for adjustment in ["padding", "commit", "partial", "load"] {
            let mut turns = SharedTurns::default();
            for _ in 0..2 {
                turns.observe(&shared_report(1, 10000, 1.28, 0.005), 1);
            }
            let mut candidate = shared_report(2, 10000, 2.30, 0.005);
            let mut requested = 2;
            match adjustment {
                "padding" => candidate["metrics"]["input_tokens"] = json!(18000),
                "commit" => candidate["engine_metrics"]["comparison_seconds"] = json!(2.60),
                "partial" => requested = 4,
                "load" => candidate["metrics"]["model_load_seconds"] = json!(0.7),
                _ => unreachable!(),
            };
            turns.observe(&candidate, requested);
            assert_eq!(turns.request(&choice, &[10000; 32]), 1, "{adjustment}");
            assert!(turns.probe.is_none());
            assert_eq!(turns.reference.unwrap().rows, 1);
        }
    }
    #[test]
    fn shared_population_grows_after_confirmed_gains_and_yields_to_readers() {
        let mut turns = SharedTurns::default();
        let choice = BatchChoice {
            requested: 62,
            target: 62,
        };
        let rows = [10575; 62];
        assert_eq!(turns.request(&choice, &[]), 62);
        assert_eq!(turns.request(&choice, &rows), 1);
        for &size in &[62, 1, 1] {
            assert!(
                turns
                    .observe(&shared_report(size, 10575, size as f64 * 0.8, 0.93), size)
                    .is_some()
            );
            assert_eq!(turns.request(&choice, &rows), 1);
            assert!(turns.request(&choice, &[1024; 62]) > 10);
        }
        turns.observe(&shared_report(1, 10575, 0.8, 0.004), 1);
        assert_eq!(turns.request(&choice, &rows), 1);
        turns.observe(&shared_report(1, 10575, 0.8, 0.004), 1);
        for (n, service) in [(2, 1.4), (4, 2.4), (8, 4.), (16, 7.), (32, 12.)] {
            assert_eq!(turns.request(&choice, &rows), n);
            turns.observe(&shared_report(n, 10575, service, 0.005), n);
            // No doubling through a single fast measurement.
            assert_eq!(turns.request(&choice, &rows), n);
            turns.observe(&shared_report(n, 10575, service, 0.005), n);
            assert_eq!(turns.request(&choice, &rows), (2 * n).min(62));
        }
        turns.observe(&shared_report(62, 10575, 49.6, 0.9), 62);
        assert_eq!(turns.request(&choice, &rows), 1);
        // A new, shorter shape takes the ordinary batching path even after
        // contention and is not pinned to the last long-row measurement.
        turns.observe(&shared_report(1, 100, 0.01, 0.93), 1);
        assert_eq!(turns.request(&choice, &[100; 62]), 62);
        // Do not disable efficient batching for other adapter generations.
        assert!(turns.observe(&completed(1, 100, 10000), 1).is_none());
        assert_eq!(turns.request(&choice, &rows), 62);
    }

    #[test]
    fn interrupted_multirow_probe_preserves_real_performance_and_memory_evidence() {
        let mut s = Scheduler::default();
        assert_eq!(s.choose(500, &[100; 8]).requested, 1);
        s.succeeded(&completed(4, 100, 800), 1.0, 4, 400);
        let choice = s.choose(500, &[100; 8]);
        let turns = SharedTurns::default();
        assert_eq!(turns.request(&choice, &[100; 8]), 1);
        let best = s.best_tokens_per_second;
        s.succeeded(&completed(1, 100, 300), 0.1, choice.target, 100);
        assert_eq!(s.best_tokens_per_second, best);
        assert_eq!(s.best_batch, 4);
        assert_eq!(s.fitting_tokens, Some(300));
        assert_eq!(s.choose(500, &[100; 8]).requested, 3);
        assert_eq!(s.completed_batches, 2);
    }
    #[test]
    fn ordered_windows_follow_next_maximum_and_do_not_pad_the_short_group_to_a_long_tail() {
        let mut s = Scheduler::default();
        assert_eq!(s.lookahead(10000), 100);
        assert_eq!(s.choose(777, &[100; 8]).requested, 1);
        s.succeeded(&completed(4, 100, 800), 1.0, 4, 400);
        assert_eq!(s.fitting_tokens, Some(800));
        assert_eq!(s.lookahead(8), 8);
        assert_eq!(s.choose(777, &[100; 8]).requested, 8);
        assert_eq!(s.choose(777, &[110; 8]).requested, 7);
        assert_eq!(
            s.choose(777, &[100, 100, 100, 100, 120, 120, 120, 120])
                .requested,
            6
        );
        let tail = s.choose(777, &[100, 101, 102, 7000, 7001]);
        assert_eq!(
            tail,
            BatchChoice {
                requested: 3,
                target: 8
            }
        );
        s.succeeded(&completed(3, 102, 800), 0.1, tail.target, 300);
        assert_eq!(s.best_batch, 4);
        assert_eq!(s.next_batch, 8);
        assert_eq!(s.choose(777, &[7000, 7001]).requested, 1);
        s.succeeded(&completed(1, 7000, 14002), 1.0, 1, 7000);
        assert_eq!(s.choose(777, &[7001, 7001]).requested, 2);
    }
    #[test]
    fn token_failure_is_remembered_for_the_right_shape_across_resume_and_pressure_changes() {
        let mut s = Scheduler::default();
        s.choose(500, &[100; 6]);
        s.oom(&oom(6, 100, 500), 6).unwrap();
        s.succeeded(&completed(3, 100, 580), 1.0, 3, 300);
        let mut s: Scheduler = serde_json::from_value(serde_json::to_value(s).unwrap()).unwrap();
        assert_eq!(s.choose(500, &[100; 6]).requested, 5);
        // Six smaller, comparable texts can fit below the failed extent.
        assert_eq!(s.choose(500, &[90; 6]).requested, 6);
        s.succeeded(&completed(5, 100, 599), 1.0, 5, 500);
        assert!(s.failed_shape.is_some());
        s.succeeded(&completed(5, 100, 700), 1.0, 5, 500);
        assert!(s.failed_shape.is_none());
        assert_eq!(s.choose(500, &[100; 8]).requested, 7);
        s.succeeded(&completed(2, 100, 0), 1.0, 2, 200);
        assert_eq!(s.choose(500, &[100; 4]).requested, 1);
    }
    #[test]
    fn account_for_preflight_and_only_confirm_regression_at_the_same_size() {
        let mut s = Scheduler::default();
        let mut first = completed(1, 100, 1000);
        first["engine_metrics"] = json!({"comparison_seconds":1.5});
        s.succeeded(&first, 9.0, 1, 100);
        assert_eq!(s.measured_seconds, 9.0);
        assert_eq!(s.best_tokens_per_second, 100.0 / 1.5);
        let mut second = completed(2, 100, 1000);
        second["engine_metrics"] = json!({"comparison_seconds":5.0});
        s.succeeded(&second, 1.0, 2, 200);
        assert_eq!(s.slower_probes, 1);
        s.succeeded(&completed(3, 100, 1000), 8.0, 3, 300);
        assert_eq!(s.slower_probes, 1);
        assert_eq!(s.slower_batch, None);
        s.succeeded(&completed(3, 100, 1000), 8.0, 3, 300);
        assert_eq!(s.slower_batch, Some(3));
    }
    #[test]
    fn oom_requires_same_recipe_inference_retry_and_single_item_failure_stops() {
        let mut scheduler = Scheduler::default();
        let error = oom(16, 100, 500);
        scheduler.oom(&error, 16).unwrap();
        assert_eq!(scheduler.next_batch, 8);
        assert!(scheduler.oom(&error, 1).is_err());
        assert!(scheduler.oom(&oom(1, 100, 500), 16).is_err());
        assert!(scheduler.oom(&oom(0, 100, 500), 16).is_err());
        let loading = Error::new("cuda_out_of_memory", "bounded")
            .with_details(json!({"phase":"model_load","retryable":false}));
        assert!(scheduler.oom(&loading, 16).is_err());
    }
    #[test]
    fn scheduler_survives_serialization_and_does_not_treat_length_boundary_as_capacity() {
        let mut scheduler = Scheduler::default();
        scheduler.next_batch = 64;
        scheduler.succeeded(
            &json!({"completed":3,"metrics":{"input_tokens":240,"inference_seconds":1.0}}),
            1.2,
            64,
            500,
        );
        assert_eq!(scheduler.next_batch, 64);
        let saved = serde_json::to_vec(&scheduler).unwrap();
        let resumed: Scheduler = serde_json::from_slice(&saved).unwrap();
        assert_eq!(resumed.next_batch, 64);
        assert_eq!(resumed.measured_bytes, 500);
        assert_eq!(resumed.completed_batches, 1);
    }
    #[test]
    fn known_oom_bound_is_not_retried_without_changed_observations() {
        let mut scheduler = Scheduler::default();
        scheduler.batch(100);
        let error = oom(16, 100, 500);
        scheduler.oom(&error, 16).unwrap();
        for _ in 0..100 {
            let batch = scheduler.batch(100);
            assert!(batch < 16);
            scheduler.succeeded(&json!({"completed":batch,"metrics":{"input_tokens":batch*100,"inference_seconds":1.0}}),1.0,batch,batch*100);
        }
        assert_eq!(scheduler.next_batch, 15);
        assert_eq!(scheduler.oom_batch, Some(16));
        scheduler.batch(1000);
        assert_eq!(scheduler.oom_batch, None);
    }
    #[test]
    fn measured_slower_batch_stays_excluded_while_lower_sizes_are_explored() {
        let mut scheduler = Scheduler::default();
        scheduler.batch(100);
        scheduler.succeeded(
            &json!({"completed":8,"metrics":{"input_tokens":800,"inference_seconds":1.0}}),
            1.0,
            8,
            800,
        );
        for _ in 0..2 {
            scheduler.succeeded(
                &json!({"completed":16,"metrics":{"input_tokens":1600,"inference_seconds":4.0}}),
                4.0,
                16,
                1600,
            );
        }
        assert_eq!(scheduler.slower_batch, Some(16));
        assert_eq!(scheduler.next_batch, 8);
        for _ in 0..100 {
            let batch = scheduler.batch(100);
            assert!(batch < 16);
            scheduler.succeeded(&json!({"completed":batch,"metrics":{"input_tokens":batch*100,"inference_seconds":1.0}}),1.0,batch,batch*100);
        }
        assert_eq!(scheduler.slower_batch, Some(16));
        assert_eq!(scheduler.next_batch, 15);
    }
    #[test]
    fn batch_choice_uses_durable_completion_time_even_when_gpu_time_improves() {
        let mut scheduler = Scheduler::default();
        scheduler.batch(100);
        scheduler.succeeded(
            &json!({"completed":8,"metrics":{"input_tokens":800,"inference_seconds":2.0}}),
            3.0,
            8,
            800,
        );
        for _ in 0..2 {
            // Twice the work in half the numerical inference time is still
            // slower overall after transport, parsing and database completion.
            scheduler.succeeded(
                &json!({"completed":16,"metrics":{"input_tokens":1600,"inference_seconds":1.0}}),
                10.0,
                16,
                1600,
            );
        }
        assert_eq!(scheduler.best_batch, 8);
        assert_eq!(scheduler.next_batch, 8);
        assert_eq!(scheduler.slower_batch, Some(16));
    }
    #[test]
    fn headroom_growth_preserves_confirmation_of_slower_whole_batch_completion() {
        let mut scheduler = Scheduler::default();
        scheduler.batch(100);
        let response = |count: u64, free: u64| {
            json!({"completed":count,"metrics":{"input_tokens":count*100,"inference_seconds":0.105,
            "cuda_memory":{"allocated_bytes":1000,"reserved_bytes":1000,"peak_allocated_bytes":1640,"free_bytes":free}}})
        };
        scheduler.succeeded(&response(32, 10000), 0.528, 32, 3200);
        scheduler.oom_batch = Some(128);
        scheduler.succeeded(&response(64, 10022), 1.78, 64, 6400);
        assert_eq!(scheduler.oom_batch, None);
        assert_eq!(scheduler.slower_probes, 1);
        scheduler.succeeded(&response(64, 10044), 2.12, 64, 6400);
        assert_eq!(scheduler.best_batch, 32);
        assert_eq!(scheduler.next_batch, 32);
        assert_eq!(scheduler.slower_batch, Some(64));
    }
    #[test]
    fn newly_available_memory_clears_oom_only_not_a_confirmed_throughput_bound() {
        let mut scheduler = Scheduler::default();
        scheduler.batch(100);
        scheduler.best_batch = 32;
        scheduler.best_tokens_per_second = 6400.0;
        scheduler.best_mean_tokens = 100.0;
        scheduler.slower_batch = Some(64);
        scheduler.oom_batch = Some(128);
        scheduler.memory_available = 10000;
        scheduler.succeeded(&json!({"completed":32,"metrics":{"input_tokens":3200,"cuda_memory":{
            "allocated_bytes":1000,"reserved_bytes":1000,"peak_allocated_bytes":1640,"free_bytes":10044}}}),0.5,32,3200);
        assert_eq!(scheduler.oom_batch, None);
        assert_eq!(scheduler.slower_batch, Some(64));
        assert_eq!(scheduler.best_batch, 32);
        assert!(scheduler.next_batch < 64);
    }
    #[test]
    fn changed_length_regime_measures_singleton_and_keeps_it_when_larger_is_slower() {
        let mut scheduler = Scheduler::default();
        scheduler.batch(100);
        scheduler.next_batch = 64;
        scheduler.best_batch = 64;
        scheduler.best_mean_tokens = 30.0;
        scheduler.best_tokens_per_second = 10000.0;
        assert_eq!(scheduler.batch(1000), 1);
        scheduler.succeeded(
            &json!({"completed":1,"metrics":{"input_tokens":1000,"inference_seconds":0.4}}),
            0.478,
            1,
            1000,
        );
        assert_eq!(scheduler.next_batch, 2);
        for _ in 0..2 {
            scheduler.succeeded(
                &json!({"completed":2,"metrics":{"input_tokens":2000,"inference_seconds":0.5}}),
                1.466,
                2,
                2000,
            );
        }
        assert_eq!(scheduler.best_batch, 1);
        assert_eq!(scheduler.next_batch, 1);
        assert_eq!(scheduler.slower_batch, Some(2));
        for _ in 0..20 {
            assert_eq!(scheduler.batch(1000), 1);
            scheduler.succeeded(
                &json!({"completed":1,"metrics":{"input_tokens":1000,"inference_seconds":0.4}}),
                0.478,
                1,
                1000,
            );
        }
        assert_eq!(scheduler.next_batch, 1);
    }
    #[test]
    fn frame_limit_is_stable_within_invocation_and_separate_from_inference_constraints() {
        let mut scheduler = Scheduler::default();
        scheduler.batch(100);
        let error=Error::new("embedding_frame_limit","preflight").with_details(json!({"maximum_batch_size":12,"requested_batch_size":16,"frame":"response","max_frame_bytes":65536}));
        scheduler.frame_limit(&error, 16).unwrap();
        assert_eq!(scheduler.next_batch, 12);
        assert_eq!(scheduler.oom_batch, None);
        assert_eq!(scheduler.slower_batch, None);
        let mut resumed: Scheduler =
            serde_json::from_slice(&serde_json::to_vec(&scheduler).unwrap()).unwrap();
        for _ in 0..100 {
            let batch = resumed.batch(100);
            assert_eq!(batch, 12);
            resumed.succeeded(
                &json!({"completed":batch,"metrics":{"input_tokens":batch*100}}),
                1.0,
                batch,
                batch * 100,
            );
        }
        resumed.batch(1000);
        assert!(resumed.frame_limit.is_none());
        let malformed=Error::new("embedding_frame_limit","preflight").with_details(json!({"maximum_batch_size":0,"requested_batch_size":16,"frame":"request","max_frame_bytes":65536}));
        assert!(resumed.frame_limit(&malformed, 16).is_err());
        assert!(resumed.frame_limit(&error, 12).is_err());
    }
    #[test]
    fn old_checkpoints_keep_work_and_oom_evidence_while_resetting_gpu_only_rates() {
        let mut old = Scheduler::default();
        old.next_batch = 8;
        old.best_tokens_per_second = 10000.0;
        old.slower_batch = Some(12);
        old.oom_batch = Some(16);
        old.measured_bytes = 123;
        let mut value = serde_json::to_value(&old).unwrap();
        value.as_object_mut().unwrap().remove("whole_batch_rate");
        value.as_object_mut().unwrap().remove("frame_limit");
        value
            .as_object_mut()
            .unwrap()
            .remove("throughput_basis_version");
        let mut resumed: Scheduler = serde_json::from_value(value).unwrap();
        resumed.update_rate_basis();
        assert_eq!(resumed.best_tokens_per_second, 0.0);
        assert_eq!(resumed.slower_batch, None);
        assert_eq!(resumed.oom_batch, Some(16));
        assert_eq!(resumed.next_batch, 1);
        assert_eq!(resumed.measured_bytes, 0);
        assert!(resumed.whole_batch_rate);
    }
    #[test]
    fn loading_pre_compact_wall_rate_checkpoint_preserves_work_and_capacity_only() {
        let directory = Directory::new();
        let binding = identity();
        let files = Files::open(
            &directory.0.join("index.sqlite"),
            &binding,
            &directory.0.join("run.jsonl"),
            true,
        )
        .unwrap();
        let mut scheduler = Scheduler::default();
        scheduler.next_batch = 64;
        scheduler.best_batch = 32;
        scheduler.best_tokens_per_second = 12345.0;
        scheduler.slower_batch = Some(128);
        scheduler.oom_batch = Some(256);
        scheduler.completed_batches = 12;
        scheduler.measured_bytes = 10000;
        scheduler.measured_seconds = 20.0;
        scheduler.minimum_bytes_per_second = Some(400.0);
        scheduler.maximum_bytes_per_second = Some(600.0);
        scheduler.frame_limit = Some(FrameLimit {
            maximum_batch_size: 128,
            frame: "response".into(),
            max_frame_bytes: 16777216,
        });
        let mut old = serde_json::to_value(Checkpoint {
            identity: binding.clone(),
            scheduler,
        })
        .unwrap();
        old["scheduler"]["throughput_basis_version"] = json!(4);
        for field in [
            "token_order",
            "fitting_tokens",
            "failed_shape",
            "slower_probe_size",
        ] {
            old["scheduler"].as_object_mut().unwrap().remove(field);
        }
        let mut file = private_open(&files.state, false, true).unwrap();
        serde_json::to_writer(&mut file, &old).unwrap();
        drop(file);
        let resumed = files.load(&binding).unwrap();
        assert_eq!(resumed.completed_batches, 12);
        assert_eq!(resumed.oom_batch, Some(256));
        assert!(resumed.frame_limit.is_none());
        assert_eq!(resumed.next_batch, 1);
        assert_eq!(resumed.best_batch, 1);
        assert_eq!(resumed.best_tokens_per_second, 0.0);
        assert_eq!(resumed.slower_batch, None);
        assert_eq!(resumed.measured_bytes, 0);
        assert_eq!(resumed.measured_seconds, 0.0);
        assert_eq!(resumed.minimum_bytes_per_second, None);
        assert_eq!(resumed.maximum_bytes_per_second, None);
        assert_eq!(resumed.throughput_basis_version, THROUGHPUT_BASIS_VERSION);

        // A worker limit can change without changing the performance basis.
        let mut same_basis = resumed;
        same_basis.next_batch = 64;
        same_basis.frame_limit = Some(FrameLimit {
            maximum_batch_size: 12,
            frame: "response".into(),
            max_frame_bytes: 65536,
        });
        files.save(&binding, &same_basis).unwrap();
        let resumed = files.load(&binding).unwrap();
        assert!(resumed.frame_limit.is_none());
        assert_eq!(resumed.next_batch, 64);
        assert_eq!(resumed.completed_batches, 12);
        assert_eq!(resumed.oom_batch, Some(256));
    }
    #[test]
    fn status_rejects_work_flags_and_unknown_options() {
        let args = [
            "--database",
            "/tmp/index",
            "--embedding-config",
            "/tmp/config",
            "--population-id",
            "p",
            "--index-id",
            "i",
            "--snapshot",
            "3",
            "--status",
        ]
        .map(str::to_owned)
        .to_vec();
        assert!(options(&args).unwrap().status);
        let mut bad = args.clone();
        bad.push("--prepare-only".into());
        assert!(options(&bad).is_err());
        let mut bad = args;
        bad.push("--surprise".into());
        assert!(options(&bad).is_err());
    }
    #[test]
    fn internal_population_scope_is_explicit_and_part_of_resume_identity() {
        let mut args = [
            "--database",
            "/tmp/index",
            "--population-id",
            "p",
            "--index-id",
            "i",
            "--snapshot",
            "3",
            "--status",
        ]
        .map(str::to_owned)
        .to_vec();
        assert_eq!(options(&args).unwrap().scope, EXTERNAL_SCOPE);
        args.extend(["--scope".into(), INTERNAL_SCOPE.into()]);
        assert_eq!(options(&args).unwrap().scope, INTERNAL_SCOPE);
        args.pop();
        args.push("internal".into());
        assert!(options(&args).is_err());

        let mut internal = identity();
        internal.scope = INTERNAL_SCOPE.into();
        let mut response = internal.request("population_status");
        assert!(internal.check(&response).is_ok());
        response["scope"] = json!(EXTERNAL_SCOPE);
        assert_eq!(
            internal.check(&response).unwrap_err().code,
            "population_identity_mismatch"
        );
    }
    #[test]
    fn index_lock_excludes_other_populations_and_checkpoint_rejects_recipe_change() {
        let directory = Directory::new();
        let database = directory.0.join("index.sqlite");
        let binding = identity();
        let files =
            Files::open(&database, &binding, &directory.0.join("first.jsonl"), true).unwrap();
        let mut other = binding.clone();
        other.population_id = "different-population".into();
        assert_eq!(
            Files::open(&database, &other, &directory.0.join("other.jsonl"), true)
                .err()
                .unwrap()
                .code,
            "population_busy"
        );
        let mut scheduler = Scheduler::default();
        scheduler.next_batch = 23;
        files.save(&binding, &scheduler).unwrap();
        drop(files);
        let files =
            Files::open(&database, &binding, &directory.0.join("first.jsonl"), true).unwrap();
        assert_eq!(files.load(&binding).unwrap().next_batch, 23);
        let mut changed = binding;
        changed.recipe_id = "different-recipe".into();
        assert_eq!(
            files.load(&changed).err().unwrap().code,
            "population_identity_mismatch"
        );
    }
    #[test]
    fn unrelated_private_file_is_not_appended_as_a_log() {
        let directory = Directory::new();
        let path = directory.0.join("unrelated");
        let mut original = private_open(&path, false, true).unwrap();
        original.write_all(b"unrelated retained bytes\n").unwrap();
        drop(original);
        assert!(Files::open(&directory.0.join("index.sqlite"), &identity(), &path, true).is_err());
        assert_eq!(fs::read(path).unwrap(), b"unrelated retained bytes\n");
    }
}
