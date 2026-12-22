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
        // The SQLite connection stays on its owning thread. Model residency
        // can proceed independently, releasing its mutex as soon as it is ready.
        let (model, model_seconds, external, external_seconds) =
            std::thread::scope(|scope| -> Result<_> {
                let loading =
                    std::thread::Builder::new().spawn_scoped(scope, move || -> Result<_> {
                        let model_started = Instant::now();
                        let mut runtime = process.lock().map_err(|_| {
                            Error::new(
                                "embedding_unavailable",
                                "Selected embedding owner is unavailable",
                            )
                        })?;
                        let model = runtime.prewarm()?;
                        Ok((model, model_started.elapsed().as_secs_f64()))
                    })?;
                let selection_started = Instant::now();
                let external = self.prewarm_external_selection();
                let external_seconds = selection_started.elapsed().as_secs_f64();
                let (model, model_seconds) = loading.join().map_err(|_| {
                    Error::new("embedding_unavailable", "Model preparation was interrupted")
                })??;
                Ok((model, model_seconds, external?, external_seconds))
            })?;
        Ok(json!({"prewarm_state":model["prewarm_state"],"model":model,
            "signature_cache":cache,"signature_cache_seconds":cache_seconds,
            "external_selection":external,"external_selection_seconds":external_seconds,
            "model_prewarm_seconds":model_seconds,
            "elapsed_seconds":started.elapsed().as_secs_f64(),
            "index_generation":self.generation()?,"index_mutation":false}))
    }
}
