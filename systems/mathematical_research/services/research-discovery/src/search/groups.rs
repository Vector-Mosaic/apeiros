//! Source-work presentation of external semantic leads. Distinct theorems are
//! retained as members, never equated or discarded by a per-publication cap.
use crate::{Engine, Error, Result};
use serde_json::{Value, json};
use std::collections::HashMap;

pub(super) type RankedItems = Vec<(i64, Value)>;
pub(super) type WorkGroups = HashMap<i64, RankedItems>;

impl Engine {
    pub(super) fn group_external_works(
        &self,
        ranked: RankedItems,
    ) -> Result<(RankedItems, WorkGroups)> {
        let mut work_ids = HashMap::new();
        for chunk in ranked.chunks(256) {
            let marks = vec!["?"; chunk.len()].join(",");
            // Start at the ranked rowids. Starting at the corpus index here
            // visits every external passage again for each page of candidates.
            let sql = format!(
                "SELECT p.id,json_extract(s.manifest,'$.work_id') FROM passages p CROSS JOIN sources s ON s.record_id=p.record_id WHERE s.corpus='external' AND p.id IN ({marks})"
            );
            let args = chunk.iter().map(|(id, _)| (*id).into()).collect::<Vec<_>>();
            for row in self.db.rows(&sql, &args)? {
                if let Ok(work) = row[1].text() {
                    if !work.is_empty() {
                        work_ids.insert(row[0].integer()?, work.to_owned());
                    }
                }
            }
        }
        let mut first = HashMap::new();
        let mut groups: WorkGroups = HashMap::new();
        let mut ordered = Vec::new();
        for item in ranked {
            if let Some(work) = work_ids.get(&item.0) {
                let leader = *first.entry(work.clone()).or_insert(item.0);
                if leader == item.0 {
                    ordered.push(item.clone());
                }
                groups.entry(leader).or_default().push(item);
            } else {
                ordered.push(item);
            }
        }
        groups.retain(|_, members| members.len() > 1);
        Ok((ordered, groups))
    }

    pub(super) fn work_group_hit(
        &self,
        members: &[(i64, Value)],
        snapshot: i64,
    ) -> Result<Option<Value>> {
        let mut visible = Vec::new();
        let mut work_id: Option<String> = None;
        for (id, basis) in members {
            let mut hit = match self.passage(*id) {
                Ok(hit) => hit,
                Err(error) if error.code == "source_unavailable" => continue,
                Err(error) => return Err(error),
            };
            if !crate::source_fidelity::discovery_allowed(&hit["known_notices"], &hit["passage"])? {
                continue;
            }
            let work = crate::text(&hit["source"], "work_id")?;
            if hit["source"]["corpus"] != "external"
                || work.is_empty()
                || work_id.as_ref().is_some_and(|expected| expected != work)
            {
                return Err(Error::new(
                    "index_corrupt",
                    "Source-work group changed its exact provenance",
                ));
            }
            work_id = Some(work.to_owned());
            hit["match_basis"] = basis.clone();
            hit["read"]["snapshot"] = json!(snapshot);
            hit["read"]["index_id"] = json!(self.index_id);
            visible.push(hit);
        }
        if visible.is_empty() {
            return Ok(None);
        }
        let mut leader = visible.remove(0);
        leader["source_work_group"] = json!({"kind":"recorded_external_work","work_id":work_id,
            "matched_units":visible.len()+1,
            "meaning":"Distinct mathematical results from this recorded work; not identical statements or a mathematical equivalence"});
        for member in &mut visible {
            let passage = member["passage"]
                .as_object_mut()
                .ok_or_else(|| Error::new("index_corrupt", "Invalid grouped passage"))?;
            passage.remove("text");
            passage.insert("text_omitted".into(), json!("read_exact_passage"));
        }
        leader["work_matches"] = json!(visible);
        Ok(Some(leader))
    }
}
