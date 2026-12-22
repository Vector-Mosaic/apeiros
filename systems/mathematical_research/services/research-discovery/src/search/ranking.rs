//! Source-bound semantic candidates and joint ranking. Grouping follows exact
//! recorded identities; it never infers theorem equivalence or applicability.
use super::Selection;
use crate::{Engine, Error, Result, sha256};
use serde_json::{Value, json};
use std::collections::{HashMap, HashSet};
use std::time::Instant;

pub(super) const LEGACY: &str = "legacy_cosine_v1";
pub(super) const POOL_NAMES: [&str; 5] = [
    "internal_research",
    "acquired_publications",
    "dataset_records",
    "other_external",
    "canonical_records",
];
const INPUT_POLICY: &str = "source-bound-linked-units-canonical-pool-work-groups-fidelity-v4";

pub(super) fn pool(corpus: &str, kind: Option<&str>, canonical: bool) -> usize {
    if corpus == "internal" {
        if canonical { 4 } else { 0 }
    } else if kind == Some("acquired_publication") {
        1
    } else if kind == Some("dataset") {
        2
    } else {
        3
    }
}

pub(super) struct Profile {
    pub id: String,
    pub recipe: String,
    pub candidates_per_pool: usize,
}

/// Select before inference. Explicit legacy selection supports old cursors and
/// direct comparisons; an unknown or stale strong profile never downgrades.
pub(super) fn select(
    engine: &Engine,
    request: &Value,
    selection: &Selection,
) -> Result<Option<Profile>> {
    if request
        .get("ranking_profile")
        .is_some_and(|v| !v.is_null() && v.as_str().is_none_or(str::is_empty))
    {
        return Err(Error::new(
            "invalid_request",
            "ranking_profile must be a nonempty identity or explicit legacy null",
        ));
    }
    if matches!(selection.matching.as_str(), "text" | "literal") {
        if request.get("ranking_profile").is_some_and(|v| !v.is_null()) {
            return Err(Error::new(
                "invalid_request",
                "ranking_profile applies only to semantic matching",
            ));
        }
        return Ok(None);
    }
    if request
        .get("ranking_profile")
        .is_some_and(|v| v.is_null() || v.as_str() == Some(LEGACY))
    {
        return Ok(None);
    }
    // Validated selection is immutable for this Engine/daemon binding. Reading
    // it must not queue an already-computed page behind unrelated GPU inference.
    let profile = if let Some(identity) = &engine.embedding_identity {
        identity
            .get("reranker_recipe_id")
            .and_then(Value::as_str)
            .map(|recipe| {
                let candidates_per_pool = identity
                    .get("rerank_candidates_per_pool")
                    .and_then(Value::as_u64)
                    .unwrap_or(128) as usize;
                let identity = json!({
                    "procedure":"provenance_pools_linked_units_work_groups_joint_ranking_v4",
                    "reranker_recipe_id":recipe,"input_policy":INPUT_POLICY,
                    "signature_candidates_per_pool":selection.candidates,
                    "joint_ranked_items_per_pool":candidates_per_pool,
                    "pools":POOL_NAMES,
                });
                Profile {
                    id: sha256(identity.to_string().as_bytes()),
                    recipe: recipe.to_owned(),
                    candidates_per_pool,
                }
            })
    } else {
        None
    };
    if let Some(expected) = request.get("ranking_profile") {
        if expected.as_str() != profile.as_ref().map(|p| p.id.as_str()) {
            return Err(Error::new(
                "ranking_profile_mismatch",
                "The pinned semantic ranking profile is not selected; no ranking substitute was used",
            ));
        }
    }
    Ok(profile)
}

#[derive(Clone)]
struct Candidate {
    id: i64,
    record: String,
    passage: String,
    group_kind: &'static str,
    group: String,
    pool: usize,
    cosine: f64,
    rank: usize,
}

struct Group {
    seed: Candidate,
    matches: Vec<Candidate>,
}

pub(super) struct Ranked {
    pub items: Vec<(i64, f64, Vec<Value>)>,
    pub diagnostics: Value,
}

impl Engine {
    pub(super) fn joint_rank(
        &self,
        selection: &Selection,
        profile: &Profile,
        query: &str,
        candidates: &[(i64, f64)],
    ) -> Result<Ranked> {
        let started = Instant::now();
        let (selected_sources, _) = self.search_cache.sources(self, selection)?;
        let mut metadata = HashMap::new();
        // Read only candidate metadata, not thousands of full text bodies. The
        // bound here is SQLite parameter batching, not retrieval truncation.
        for chunk in candidates.chunks(256) {
            let marks = vec!["?"; chunk.len()].join(",");
            let sql = format!(
                "SELECT p.id,p.record_id,p.passage_id,p.representation,json_extract(p.descriptor,'$.location.theorem_id'),json_extract(p.descriptor,'$.location.record_passage_id'),s.corpus,json_extract(s.manifest,'$.original.kind'),json_extract(p.descriptor,'$.location.semantic_unit'),json_extract(p.descriptor,'$.location.semantic_unit_sha256'),json_extract(p.descriptor,'$.extraction_recipe'),json_extract(s.manifest,'$.metadata.canonical_record.authority_digest') FROM passages p JOIN sources s ON s.record_id=p.record_id WHERE p.id IN ({marks})"
            );
            let args = chunk.iter().map(|(id, _)| (*id).into()).collect::<Vec<_>>();
            for row in self.db.rows(&sql, &args)? {
                let id = row[0].integer()?;
                let record = row[1].text()?.to_owned();
                let passage = row[2].text()?.to_owned();
                let representation = row[3].text()?;
                let pool = pool(
                    row[6].text()?,
                    row[7].text().ok(),
                    row[11].text().is_ok_and(|v| !v.is_empty()),
                );
                let (group_kind, group) = if pool == 2
                    && matches!(
                        representation,
                        "theorem_statement" | "generated_description"
                    )
                    && row[4].text().is_ok_and(|v| !v.is_empty())
                {
                    ("dataset_theorem", row[4].text()?.to_owned())
                } else if matches!(pool, 0 | 4)
                    && super::units::recognized(row[10].text().ok())
                    && row[8].integer().is_ok_and(|unit| unit >= 0)
                    && row[9].text().is_ok_and(|digest| !digest.is_empty())
                {
                    (
                        "semantic_unit",
                        json!([row[8].integer()?, row[9].text()?, representation]).to_string(),
                    )
                } else if row[5].text().is_ok_and(|v| !v.is_empty()) {
                    ("record_fragments", row[5].text()?.to_owned())
                } else {
                    ("passage", passage.clone())
                };
                metadata.insert(
                    id,
                    Candidate {
                        id,
                        record,
                        passage,
                        group_kind,
                        group,
                        pool,
                        cosine: 0.0,
                        rank: 0,
                    },
                );
            }
        }
        let mut groups: Vec<Group> = Vec::new();
        let mut group_indices: HashMap<(String, &'static str, String), usize> = HashMap::new();
        let mut counts = [0usize; POOL_NAMES.len()];
        let mut seen = HashSet::new();
        let mut eligible_groups = [0usize; POOL_NAMES.len()];
        for (rank, (id, cosine)) in candidates.iter().enumerate() {
            let mut candidate = metadata.remove(id).ok_or_else(|| {
                Error::new("index_corrupt", "Selected semantic candidate disappeared")
            })?;
            candidate.cosine = *cosine;
            candidate.rank = rank + 1;
            let key = (
                candidate.record.clone(),
                candidate.group_kind,
                candidate.group.clone(),
            );
            if seen.insert(key.clone()) {
                eligible_groups[candidate.pool] += 1;
            }
            if let Some(index) = group_indices.get(&key).copied() {
                groups[index].matches.push(candidate);
            } else if counts[candidate.pool] < profile.candidates_per_pool {
                counts[candidate.pool] += 1;
                group_indices.insert(key, groups.len());
                groups.push(Group {
                    seed: candidate.clone(),
                    matches: vec![candidate],
                });
            }
        }

        let mut documents = Vec::new();
        let mut document_groups = Vec::new();
        let mut document_representatives = Vec::new();
        let mut document_scopes = Vec::new();
        let mut prepared = Vec::new();
        for (group_index, group) in groups.iter().enumerate() {
            let seed = &group.seed;
            let (predicate, args) = match seed.group_kind {
                "dataset_theorem" => (
                    "json_extract(p.descriptor,'$.location.theorem_id')=? AND p.representation IN ('theorem_statement','generated_description')",
                    vec![seed.record.clone().into(), seed.group.clone().into()],
                ),
                "record_fragments" => (
                    "json_extract(p.descriptor,'$.location.record_passage_id')=?",
                    vec![seed.record.clone().into(), seed.group.clone().into()],
                ),
                "semantic_unit" => {
                    let unit: Value = serde_json::from_str(&seed.group)?;
                    (
                        "json_extract(p.descriptor,'$.extraction_recipe') IN ('core-authorized-semantic-units-v2','core-authorized-linked-semantic-units-v3') AND json_extract(p.descriptor,'$.location.semantic_unit')=? AND json_extract(p.descriptor,'$.location.semantic_unit_sha256')=? AND p.representation=?",
                        vec![
                            seed.record.clone().into(),
                            unit[0].as_i64().unwrap().into(),
                            unit[1].as_str().unwrap().into(),
                            unit[2].as_str().unwrap().into(),
                        ],
                    )
                }
                _ => ("p.id=?", vec![seed.record.clone().into(), seed.id.into()]),
            };
            let sql = format!(
                "SELECT p.id,p.descriptor,json_extract(s.manifest,'$.title') FROM passages p JOIN sources s ON s.record_id=p.record_id WHERE p.record_id=? AND {predicate} ORDER BY CASE p.representation WHEN 'theorem_statement' THEN 0 WHEN 'generated_description' THEN 1 ELSE 2 END,p.ordinal,p.id"
            );
            let rows = self.db.rows(&sql, &args)?;
            let mut representations = Vec::new();
            let mut bodies = Vec::new();
            let mut body_ids = Vec::new();
            let mut representative = seed.id;
            let mut has_statement = false;
            let mut fragmented = false;
            let mut title = String::new();
            for row in rows {
                let id = row[0].integer()?;
                if selected_sources.excluded.contains(&id) {
                    continue;
                }
                let descriptor: Value = serde_json::from_str(row[1].text()?)?;
                let passage_id = crate::text(&descriptor, "passage_id")?;
                let kind = crate::text(&descriptor, "representation")?;
                let text = crate::text(&descriptor, "text")?;
                if kind == "theorem_statement" && !has_statement {
                    representative = id;
                    has_statement = true;
                }
                fragmented |= descriptor["location"]["fragment_count"]
                    .as_u64()
                    .is_some_and(|n| n > 1);
                title = row[2].text().unwrap_or("").to_owned();
                representations.push(json!({"handle":format!("rd1:{}:{}",seed.record,passage_id),"representation":kind,"location":descriptor["location"],"qualifications":descriptor["qualifications"]}));
                bodies.push(format!("Representation: {kind}\n{text}"));
                body_ids.push(id);
            }
            if bodies.is_empty() {
                return Err(Error::new(
                    "index_corrupt",
                    "Semantic item has no source representations",
                ));
            }
            // Do not rebuild arbitrarily long fragmented records into one model
            // context. Score every retained fragment, then take the item's best
            // score. Exact fragment identity and full-record reads remain visible.
            let inputs = if fragmented {
                bodies
            } else {
                vec![bodies.join("\n\n")]
            };
            for (input_index, body) in inputs.into_iter().enumerate() {
                documents.push(format!("Source title: {title}\n\n{body}"));
                document_groups.push(group_index);
                document_representatives.push(if fragmented {
                    body_ids[input_index]
                } else {
                    representative
                });
                document_scopes.push(if fragmented {
                    vec![representations[input_index].clone()]
                } else {
                    representations.clone()
                });
            }
            let retrieved = group.matches.iter().map(|c| json!({"handle":format!("rd1:{}:{}",c.record,c.passage),"rank":c.rank,"cosine_similarity":c.cosine})).collect::<Vec<_>>();
            prepared.push((representative,json!({"channel":"description","rank":seed.rank,"cosine_similarity":seed.cosine,"pool":POOL_NAMES[seed.pool],"retrieved_passages":retrieved,"meaning":"Candidate mathematical relevance; exact recorded grouping does not establish equivalence or applicability"}),representations,fragmented));
        }
        if documents.is_empty() {
            return Ok(Ranked {
                items: Vec::new(),
                diagnostics: json!({"preparation_seconds":started.elapsed().as_secs_f64(),"documents":0,"items":0}),
            });
        }
        // Equal model input may share computation without merging independent
        // source results. Titles and representation labels are already in the
        // strings; equal embeddings alone never establish equal ranker input.
        let mut unique_inputs = Vec::new();
        let mut input_indices = HashMap::new();
        let mut document_inputs = Vec::with_capacity(documents.len());
        for document in &documents {
            let index = if let Some(index) = input_indices.get(document.as_str()) {
                *index
            } else {
                let index = unique_inputs.len();
                unique_inputs.push(document.clone());
                input_indices.insert(document.as_str(), index);
                index
            };
            document_inputs.push(index);
        }
        let preparation_seconds = started.elapsed().as_secs_f64();
        let runtime = self.embeddings.as_ref().ok_or_else(|| {
            Error::new(
                "reranking_unavailable",
                "Selected semantic ranker is unavailable",
            )
        })?;
        let exchange_started = Instant::now();
        let mut runtime = runtime.lock().map_err(|_| {
            Error::new(
                "reranking_unavailable",
                "Selected semantic ranker is unavailable",
            )
        })?;
        let runtime_mutex_wait_seconds = exchange_started.elapsed().as_secs_f64();
        if runtime.reranker_recipe_id() != Some(profile.recipe.as_str()) {
            return Err(Error::new(
                "ranking_profile_mismatch",
                "Selected semantic ranker changed before scoring",
            ));
        }
        let scores = runtime.rerank(query, &unique_inputs)?;
        drop(runtime);
        if scores.scores.len() != unique_inputs.len()
            || scores.scores.iter().any(|v| !v.is_finite())
        {
            return Err(Error::new(
                "reranking_protocol_error",
                "Joint ranking returned invalid or incomplete scores",
            ));
        }
        let mut best = vec![f64::NEG_INFINITY; groups.len()];
        let mut winners = vec![0usize; groups.len()];
        let document_scores = document_inputs
            .into_iter()
            .map(|input| scores.scores[input]);
        for (document, (group, score)) in
            document_groups.into_iter().zip(document_scores).enumerate()
        {
            if score > best[group] {
                best[group] = score;
                winners[group] = document;
            }
        }
        let mut items = Vec::new();
        for (index, (_, basis, representations, fragmented)) in prepared.into_iter().enumerate() {
            let winner = winners[index];
            items.push((document_representatives[winner],best[index],vec![basis,json!({"channel":"joint_ranking","score":best[index],"recipe_id":profile.recipe,"ranking_profile":profile.id,"representations":representations,"scored_representations":document_scopes[winner],"representation_grouping":groups[index].seed.group_kind,"fragment_scoring":if fragmented{"maximum_of_all_recorded_fragments"}else{"complete_selected_representations"},"meaning":"Model relevance ordering, not a probability of truth, logical applicability or proof"})]));
        }
        items.sort_by(|a, b| b.1.total_cmp(&a.1).then(a.0.cmp(&b.0)));
        Ok(Ranked {
            items,
            diagnostics: json!({
                "preparation_seconds":preparation_seconds,"exchange_seconds":exchange_started.elapsed().as_secs_f64(),
                "runtime_mutex_wait_seconds":runtime_mutex_wait_seconds,
                "documents":documents.len(),"unique_model_inputs":unique_inputs.len(),
                "reused_model_inputs":documents.len()-unique_inputs.len(),
                "items":groups.len(),"token_counts":scores.token_counts,"runtime_metrics":scores.metrics,
                "pools":POOL_NAMES.iter().enumerate().map(|(i,name)|json!({"pool":name,"candidate_items":eligible_groups[i],"joint_ranked_items":counts[i],"joint_ranked_item_limit":profile.candidates_per_pool})).collect::<Vec<_>>(),
                "source_context":"Exact same-record theorem representations; other passages retain their own scope. No inferred cross-publication equivalence or missing definitions supplied.",
                "input_policy":INPUT_POLICY,"snapshot":selection.snapshot,
            }),
        })
    }
}
