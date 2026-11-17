//! Exact repeated internal passages are occurrences, not independent candidates.
//! This is source-bound byte identity, never a mathematical equivalence claim.
use super::Selection;
use crate::{Engine, Error, Result, sha256};
use serde_json::{Value, json};
use std::collections::HashMap;

#[derive(Default)]
pub(super) struct OccurrenceIndex {
    pub representative: HashMap<i64, i64>,
    pub members: HashMap<i64, Vec<i64>>,
    // Distinct fragments of one complete authored unit are representations,
    // never same-text occurrences. Keep their candidate identity separately.
    pub units: HashMap<i64, i64>,
}

impl OccurrenceIndex {
    pub fn item(&self, id: i64) -> i64 {
        let id = self.representative.get(&id).copied().unwrap_or(id);
        self.units.get(&id).copied().unwrap_or(id)
    }

    pub fn load(engine: &Engine, selection: &Selection) -> Result<Self> {
        // Only internal revision occurrences use this projection. Independent
        // external works and their existing statement/description grouping keep
        // their separate identities. Read metadata/digests, never whole bodies.
        let (selected_sources, _) = engine.search_cache.sources(engine, selection)?;
        let sql = format!(
            "SELECT p.id,p.text_sha256,p.representation,json_extract(p.descriptor,'$.qualifications'),json_extract(p.descriptor,'$.location'),s.record_id,s.manifest,s.source_commit,s.generation,json_extract(p.descriptor,'$.extraction_recipe') FROM passages p JOIN sources s ON s.record_id=p.record_id WHERE ({}) AND s.corpus='internal'",
            selection.predicate
        );
        let mut rows = engine.db.prepare(&sql, &selection.args)?;
        let mut scopes: HashMap<String, Option<String>> = HashMap::new();
        let mut groups: HashMap<String, Vec<(i64, i64, i64)>> = HashMap::new();
        let mut units: HashMap<String, Vec<i64>> = HashMap::new();
        while let Some(row) = rows.next()? {
            if selected_sources.excluded.contains(&row[0].integer()?) {
                continue;
            }
            if crate::STOP_REQUESTED.load(std::sync::atomic::Ordering::Relaxed) {
                return Err(Error::new(
                    "operation_interrupted",
                    "Internal occurrence preparation stopped; committed index is unchanged",
                ));
            }
            let record = row[5].text()?;
            if !scopes.contains_key(record) {
                let source: Value = serde_json::from_str(row[6].text()?)?;
                let scope = source["work_id"]
                    .as_str()
                    .filter(|work| !work.is_empty())
                    .map(|work| {
                        // Title is model input. Qualifications and custody
                        // boundaries must not disappear through equal wording.
                        sha256(
                            json!([
                                work,
                                source["corpus"],
                                source["mission_id"],
                                source["metadata"]["project_id"],
                                source["metadata"]["root_identity"],
                                source["metadata"]["source_family"],
                                source["title"],
                                source["original"]["kind"],
                                source["original"]["meaning"],
                                source["qualifications"],
                                source["metadata"]["qualifications"]
                            ])
                            .to_string()
                            .as_bytes(),
                        )
                    });
                scopes.insert(record.to_owned(), scope);
            }
            let location: Value = serde_json::from_str(row[4].text()?)?;
            let fragmented = location["fragment_count"].as_u64().is_some_and(|n| n > 1);
            let unit_digest = location["semantic_unit_sha256"].as_str();
            if fragmented
                && super::units::recognized(row[9].text().ok())
                && let Some(unit) = location["semantic_unit"].as_u64()
                && let Some(digest) = unit_digest.filter(|digest| !digest.is_empty())
            {
                let key = json!([record, row[2].text()?, unit, digest]).to_string();
                units.entry(key).or_default().push(row[0].integer()?);
            }
            let Some(scope) = scopes[record].as_ref() else {
                continue;
            };
            if fragmented && unit_digest.is_none() {
                // A shared fragment must not hide a changed hypothesis/proof
                // elsewhere in a source-bound multi-fragment unit.
                continue;
            }
            let qualifications: Value = row[3]
                .text()
                .ok()
                .map(serde_json::from_str)
                .transpose()?
                .unwrap_or(Value::Null);
            let key = sha256(
                json!([
                    scope,
                    row[1].text()?,
                    row[2].text()?,
                    qualifications,
                    if fragmented { unit_digest } else { None },
                    location.get("owner_context_ref")
                ])
                .to_string()
                .as_bytes(),
            );
            groups.entry(key).or_default().push((
                row[7].integer()?,
                row[8].integer()?,
                row[0].integer()?,
            ));
        }
        let mut result = Self::default();
        for members in units.into_values().filter(|members| members.len() > 1) {
            let anchor = *members.iter().min().unwrap();
            for id in members {
                result.units.insert(id, anchor);
            }
        }
        for mut group in groups.into_values().filter(|members| members.len() > 1) {
            // Prefer the newest eligible scientific occurrence/extraction at
            // the fixed query cut; older exact occurrences remain expandable.
            group.sort_by(|a, b| b.0.cmp(&a.0).then(b.1.cmp(&a.1)).then(a.2.cmp(&b.2)));
            let representative = group[0].2;
            let members: Vec<_> = group.into_iter().map(|(_, _, id)| id).collect();
            for id in &members {
                result.representative.insert(*id, representative);
            }
            result.members.insert(representative, members);
        }
        Ok(result)
    }
}
