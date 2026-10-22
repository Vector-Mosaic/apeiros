//! Connection-owned preparation and bounded binary transport. Durable cursor,
//! source authentication and aggregate host admission remain with the Core job.
use super::State;
use crate::{bulk_frame, bulk_prepare, sql::Result};
use serde::Deserialize;
use serde_json::{Value, json};
use std::sync::Arc;
use std::time::Duration;

const TRANSPORT_BYTES: usize = 64 * 1024 * 1024;

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "snake_case", deny_unknown_fields)]
enum Control {
    Configure {
        #[serde(default)]
        format_id: Option<String>,
        build_digest: String,
        workers: usize,
        max_inflight: usize,
        memory_bytes: usize,
        max_chunk_bytes: usize,
        max_frame_payload: usize,
        max_batch_input: usize,
        max_batch_frames: usize,
        max_response_bytes: usize,
        max_call_ms: u64,
    },
    Status,
    Cancel,
    AcknowledgeSorted {
        unit: u64,
        request_sha256: String,
        response_sha256: String,
    },
    ConfigureAssembly {
        memory_bytes: usize,
        cache_bytes: usize,
        packed_target_bytes: usize,
        max_batch_bytes: usize,
    },
    DiscardAssembly,
    AssemblyStatus,
}

fn digest_bytes(text: &str) -> Result<[u8; 32]> {
    if text.len() != 64 {
        return Err("bulk binding is not a canonical SHA256 digest".into());
    }
    let mut result = [0; 32];
    let hex = |byte| match byte {
        b'0'..=b'9' => Ok(byte - b'0'),
        b'a'..=b'f' => Ok(byte - b'a' + 10),
        _ => Err("bulk binding is not a canonical SHA256 digest"),
    };
    for (out, pair) in result.iter_mut().zip(text.as_bytes().chunks_exact(2)) {
        *out = (hex(pair[0])? << 4) | hex(pair[1])?;
    }
    Ok(result)
}

impl State {
    pub(super) fn bulk_control(&mut self, request: &Value) -> Result<Value> {
        if request.get("action").and_then(Value::as_str) == Some("configure") {
            // Missing means fresh/current; explicit null is not a format.
            self.construction_format(request.get("format_id"))?;
        }
        let control: Control = serde_json::from_value(request.clone())
            .map_err(|_| "bulk control has a different closed shape")?;
        match control {
            Control::Configure {
                format_id,
                build_digest,
                workers,
                max_inflight,
                memory_bytes,
                max_chunk_bytes,
                max_frame_payload,
                max_batch_input,
                max_batch_frames,
                max_response_bytes,
                max_call_ms,
            } => {
                if self.bulk_driver.is_some()
                    || self.stage.is_some()
                    || self.bulk_assembly.is_some()
                {
                    return Err(
                        "bulk preparation is configured once before use on a fresh connection"
                            .into(),
                    );
                }
                let format_selector = format_id.map(Value::String);
                let (profile, _, format_id) = self.construction_format(format_selector.as_ref())?;
                let profile = profile.to_owned();
                let folder = self
                    .folder
                    .as_ref()
                    .ok_or("native index is not configured")?;
                // These are transport/scheduling envelopes, never field-size or
                // corpus limits. Core may use arbitrarily many bounded units.
                let cpus = std::thread::available_parallelism()
                    .map_err(|_| "cannot establish native CPU admission")?
                    .get();
                if workers == 0
                    || workers > cpus
                    || max_call_ms == 0
                    || max_call_ms > 1000
                    || max_chunk_bytes > TRANSPORT_BYTES
                    || max_frame_payload > TRANSPORT_BYTES
                    || max_batch_input > TRANSPORT_BYTES
                    || max_response_bytes > TRANSPORT_BYTES
                {
                    return Err("bulk preparation resource/transport envelope is invalid".into());
                }
                let binding = bulk_frame::Binding {
                    build: digest_bytes(&build_digest)?,
                    casefold: digest_bytes(&folder.digest)?,
                };
                let driver = bulk_prepare::Driver::new(
                    Arc::new(folder.clone()),
                    binding,
                    bulk_prepare::DriverLimits {
                        pool: bulk_prepare::PoolLimits {
                            workers,
                            max_inflight,
                            memory_bytes,
                            max_chunk_bytes,
                        },
                        max_frame_payload,
                        max_batch_input,
                        max_batch_frames,
                        max_response_bytes,
                        max_call_time: Duration::from_millis(max_call_ms),
                    },
                )?;
                let max_expansion = driver.max_expansion();
                self.bulk_driver = Some(driver);
                Ok(json!({"configured":true,"format_id":format_id,
                    "projection_profile_digest":profile,"build_digest":build_digest,
                    "casefold_digest":folder.digest,"max_expansion":max_expansion}))
            }
            Control::Status => {
                let usage = self.bulk_driver.as_ref().map(bulk_prepare::Driver::usage);
                Ok(json!({"configured":usage.is_some(),
                    "reserved_bytes":usage.map(|value| value.0),
                    "inflight_units":usage.map(|value| value.1),
                    "assembly":self.bulk_assembly.as_ref().map(|a|a.lock().map(|s|s.status()).map_err(|_|"assembly state poisoned")).transpose()?}))
            }
            Control::AcknowledgeSorted {
                unit,
                request_sha256,
                response_sha256,
            } => {
                self.bulk_driver
                    .as_mut()
                    .ok_or("bulk preparation not configured")?
                    .acknowledge(
                        unit,
                        digest_bytes(&request_sha256)?,
                        digest_bytes(&response_sha256)?,
                    )?;
                Ok(json!({"acknowledged":true,"unit":unit}))
            }
            Control::ConfigureAssembly {
                memory_bytes,
                cache_bytes,
                packed_target_bytes,
                max_batch_bytes,
            } => {
                if self.stage.is_some()
                    || self.bulk_assembly.is_some()
                    || self.bulk_driver.as_ref().is_some_and(|d| !d.is_drained())
                {
                    return Err("assembly configuration overlaps active preparation/save or prior configuration".into());
                }
                let assembly = crate::bulk_packed::Assembly::new(
                    memory_bytes,
                    cache_bytes,
                    packed_target_bytes,
                    max_batch_bytes,
                )?;
                self.bulk_driver = None;
                let status = assembly.status();
                self.bulk_assembly = Some(Arc::new(std::sync::Mutex::new(assembly)));
                Ok(json!({"configured":true,"assembly":status}))
            }
            Control::DiscardAssembly => {
                if let Some(assembly) = &self.bulk_assembly {
                    assembly
                        .lock()
                        .map_err(|_| "assembly state poisoned")?
                        .discard();
                }
                Ok(json!({"discarded":true,"durable_state_unchanged":true}))
            }
            Control::AssemblyStatus => Ok(json!({"configured":self.bulk_assembly.is_some(),
                "assembly":self.bulk_assembly.as_ref().map(|a|a.lock().map(|s|s.status()).map_err(|_|"assembly state poisoned")).transpose()?})),
            Control::Cancel => {
                let pending = self
                    .bulk_driver
                    .as_mut()
                    .map(bulk_prepare::Driver::cancel)
                    .unwrap_or_default();
                Ok(json!({"cancelled":true,"not_emitted_units":pending,
                    "resume_from_durable_cursor":true}))
            }
        }
    }

    pub fn dispatch_binary(
        &mut self,
        db: crate::sql::Db,
        op: i32,
        args: &[&[u8]],
    ) -> Result<Vec<u8>> {
        if op == 14 {
            let result = (|| {
                if args.len() != 3 {
                    return Err("native operation=save_content reason=invalid_format; mixed argument arity differs".into());
                }
                let previous = crate::strict_json::value(args[0])?;
                let control = crate::strict_json::value(args[1])?;
                serde_json::to_vec(&self.save_content(db, &previous, &control, args[2])?)
                    .map_err(|_| "native operation=save_content reason=internal_error; result encoding failed".into())
            })();
            if result.is_err() {
                if let Some(stage) = self.stage.as_mut() {
                    stage.poisoned = true;
                }
            }
            return result;
        }
        match op {
            16 if args.len() == 1 => serde_json::to_vec(
                &self
                    .bulk_driver
                    .as_ref()
                    .ok_or("bulk preparation not configured")?
                    .inspect_sorted(args[0])?,
            )
            .map_err(|_| "cannot encode sorted inspection".into()),
            17 if args.len() == 2 => {
                let assembly = self
                    .bulk_assembly
                    .as_ref()
                    .ok_or("bulk assembly memory not configured")?;
                serde_json::to_vec(&crate::bulk_packed::dispatch_bytes(
                    db, assembly, args[0], args[1],
                )?)
                .map_err(|_| "cannot encode packed response".into())
            }
            9 if args.len() == 1 => self
                .bulk_driver
                .as_mut()
                .ok_or("bulk preparation is not configured")?
                .batch(args[0]),
            12 if args.len() == 4
                && args[2].len() == 1
                && args[2][0] <= 1
                && args[3].len() == 1
                && args[3][0] <= 1 =>
            {
                let state = if args[3][0] == 0 { None } else { Some(args[0]) };
                let result = crate::resumable_hash::step(state, args[1], args[2][0] == 1).map_err(
                    |error| {
                        use crate::native_error::{Reason, failure};
                        use crate::resumable_hash::Error;
                        let reason = match error {
                            Error::InvalidState | Error::AlreadyFinalized => Reason::InvalidCursor,
                            Error::UnsupportedCodec => Reason::InvalidFormat,
                            Error::LengthOverflow => Reason::InvalidSource,
                            Error::ChunkTooLarge => Reason::ResourceBudget,
                        };
                        failure(12, reason, &error.to_string())
                    },
                )?;
                Ok(result.state)
            }
            _ => Err("unknown closed native binary operation/arity".into()),
        }
    }
}
