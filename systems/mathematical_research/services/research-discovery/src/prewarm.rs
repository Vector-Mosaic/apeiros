//! Administrative preparation of the existing shared readers; no Store/index write.
use crate::{Engine, Error, Result};
use serde_json::{Value, json};
use std::time::Instant;

impl Engine {
    pub fn prewarm(&self) -> Result<Value> {
        let started = Instant::now();
        let process = self.embeddings.as_ref().ok_or_else(|| {
            Error::new(
                "embedding_unavailable",
                "Prewarming requires the selected embedding runtime",
            )
        })?;
        // The configured identity is available without loading the model or
        // blocking ordinary text requests on the runtime mutex.
        let identity = self.embedding_identity().ok_or_else(|| {
            Error::new(
                "embedding_unavailable",
                "Selected embedding identity is absent",
            )
        })?;
        let recipe = identity["recipe_id"].as_str().ok_or_else(|| {
            Error::new(
                "embedding_config_invalid",
                "Selected embedding recipe is absent",
            )
        })?;
        let dimensions = identity["dimensions"].as_u64().ok_or_else(|| {
            Error::new(
                "embedding_config_invalid",
                "Selected embedding dimensions are absent",
            )
        })? as usize;
        let cache_started = Instant::now();
        let cache = self.prewarm_signature_cache(recipe, dimensions)?;
        let cache_seconds = cache_started.elapsed().as_secs_f64();
        let mut runtime = process.lock().map_err(|_| {
            Error::new(
                "embedding_unavailable",
                "Selected embedding owner is unavailable",
            )
        })?;
        let model = runtime.prewarm()?;
        Ok(json!({"prewarm_state":model["prewarm_state"],"model":model,
            "signature_cache":cache,"signature_cache_seconds":cache_seconds,
            "elapsed_seconds":started.elapsed().as_secs_f64(),
            "index_generation":self.generation()?,"index_mutation":false}))
    }
}
