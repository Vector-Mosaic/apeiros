//! Exact repeated internal passages are occurrences, not independent candidates.
//! This is source-bound byte identity, never a mathematical equivalence claim.
use super::cache::{SourceSelection, cache_error};
use crate::{Engine, Error, Result, sha256};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::collections::{HashMap, HashSet};
use std::sync::{Arc, Mutex, RwLock};
use std::time::Instant;

// Ingest commits each complete source and its passages together. record_id
// binds the full immutable payload, but passage ids and generation are local
// to one physical index. Never transfer them between copies of that index.
type Origin = (String, (u64, u64));
type OrderingKey = (i64, i64, i64); // scientific commit, extraction generation, passage id

#[derive(Default)]
struct Record {
    count: i64,
    groups: Vec<([u8; 32], OrderingKey)>,
    units: Vec<Vec<i64>>,
    // A defect may be corrected or the next reader may be pinned before it.
    // Reload just that record if an unparsed row becomes eligible.
    skipped: Vec<i64>,
}

#[derive(Default)]
struct Records {
    origin: Option<Origin>,
    by_id: HashMap<String, Record>,
}

struct Prepared {
    origin: Origin,
    selection: Arc<SourceSelection>,
    index: Arc<OccurrenceIndex>,
}

#[derive(Default)]
pub(super) struct OccurrenceCache {
    // One producer extends the immutable metadata. Other readers of the
    // completed selection never wait for a different selection's load.
    records: Mutex<Records>,
    prepared: RwLock<Option<Prepared>>,
}

impl OccurrenceCache {
    fn lookup(
        &self,
        origin: &Origin,
        sources: &Arc<SourceSelection>,
    ) -> Result<Option<Arc<OccurrenceIndex>>> {
        // Both selections have already passed their own complete SQL
        // predicate (root, Mission, project, cut, snapshot, scope, current
        // state, supersession and filters). Occurrences depend only on the
        // selected internal records and exact passage exclusions. Even a
        // vector-only append still gets fresh vector eligibility and ranking.
        let ready = self.prepared.read().map_err(|_| cache_error())?;
        Ok(ready
            .as_ref()
            .filter(|r| {
                &r.origin == origin
                    && (Arc::ptr_eq(&r.selection, sources)
                        || (r.selection.internal == sources.internal
                            && r.selection.excluded == sources.excluded))
            })
            .map(|r| r.index.clone()))
    }

    pub(super) fn get(
        &self,
        engine: &Engine,
        sources: &Arc<SourceSelection>,
    ) -> Result<(Arc<OccurrenceIndex>, Value)> {
        let origin = (engine.index_id.clone(), engine.index_file_identity);
        let mut wait = 0.0;
        let mut load = 0.0;
        let mut group = 0.0;
        let mut loaded = 0usize;
        let mut passages = 0i64;
        let mut hit = true;
        let index = if let Some(index) = self.lookup(&origin, sources)? {
            index
        } else {
            let start = Instant::now();
            let mut records = self.records.lock().map_err(|_| cache_error())?;
            wait = start.elapsed().as_secs_f64();
            if let Some(index) = self.lookup(&origin, sources)? {
                index
            } else {
                hit = false;
                let start = Instant::now();
                if records.origin.as_ref() != Some(&origin) {
                    records.by_id.clear();
                    records.origin = Some(origin.clone());
                }
                let missing: Vec<_> = sources
                    .internal
                    .iter()
                    .filter(|(id, count)| {
                        !records.by_id.get(id).is_some_and(|record| {
                            record.count == *count
                                && record.skipped.iter().all(|i| sources.excluded.contains(i))
                        })
                    })
                    .collect();
                loaded = missing.len();
                // Keep the ordered source walk and bound transient SQL/
                // JSON allocations. Every selected record is still visited.
                for batch in missing.chunks(256) {
                    passages += records.load(engine, batch, &sources.excluded)?;
                }
                load = start.elapsed().as_secs_f64();
                let start = Instant::now();
                let index = Arc::new(records.group(sources)?);
                group = start.elapsed().as_secs_f64();
                *self.prepared.write().map_err(|_| cache_error())? = Some(Prepared {
                    origin,
                    selection: sources.clone(),
                    index: index.clone(),
                });
                index
            }
        };
        Ok((
            index,
            json!({
                "hit":hit,"wait_seconds":wait,"load_seconds":load,"group_seconds":group,
                "selected_records":sources.internal.len(),"loaded_records":loaded,
                "reused_records":sources.internal.len()-loaded,"loaded_passages":passages
            }),
        ))
    }
}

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
}

impl Records {
    fn load(
        &mut self,
        engine: &Engine,
        batch: &[&(String, i64)],
        excluded: &HashSet<i64>,
    ) -> Result<i64> {
        // The bound record ids come exclusively from the resolved predicate.
        // Drive exact index probes from the missing IDs, never a passage
        // scan per batch. No body, manifest or permission is cached.
        let ids: Vec<_> = batch.iter().map(|(id, _)| id.as_str()).collect();
        let mut rows = engine.db.prepare(
            "SELECT p.id,p.text_sha256,p.representation,json_extract(p.descriptor,'$.qualifications'),json_extract(p.descriptor,'$.location'),s.record_id,s.manifest,s.source_commit,s.generation,json_extract(p.descriptor,'$.extraction_recipe')
             FROM json_each(?) AS wanted
             CROSS JOIN sources s ON s.record_id=wanted.value
             CROSS JOIN passages p ON p.record_id=s.record_id
             WHERE s.corpus='internal'",
            &[serde_json::to_string(&ids)?.into()],
        )?;
        let mut pending: HashMap<&str, Record> =
            ids.into_iter().map(|id| (id, Record::default())).collect();
        let mut scopes: HashMap<String, Option<String>> = HashMap::new();
        let mut units: HashMap<(String, String), Vec<i64>> = HashMap::new();
        let mut loaded = 0;
        while let Some(row) = rows.next()? {
            if crate::STOP_REQUESTED.load(std::sync::atomic::Ordering::Relaxed) {
                return Err(Error::new(
                    "operation_interrupted",
                    "Internal occurrence preparation stopped; committed index is unchanged",
                ));
            }
            let record = row[5].text()?;
            let facts = pending.get_mut(record).ok_or_else(inconsistent)?;
            facts.count += 1;
            loaded += 1;
            let id = row[0].integer()?;
            if excluded.contains(&id) {
                facts.skipped.push(id);
                continue;
            }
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
                let key = json!([row[2].text()?, unit, digest]).to_string();
                units.entry((record.to_owned(), key)).or_default().push(id);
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
            let key = Sha256::digest(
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
            facts
                .groups
                .push((key.into(), (row[7].integer()?, row[8].integer()?, id)));
        }
        for ((record, _), members) in units {
            if members.len() > 1 {
                pending
                    .get_mut(record.as_str())
                    .ok_or_else(inconsistent)?
                    .units
                    .push(members);
            }
        }
        for (id, count) in batch {
            if pending.get(id.as_str()).is_none_or(|r| r.count != *count) {
                return Err(inconsistent());
            }
        }
        self.by_id.extend(
            pending
                .into_iter()
                .map(|(id, facts)| (id.to_owned(), facts)),
        );
        Ok(loaded)
    }

    fn group(&self, sources: &SourceSelection) -> Result<OccurrenceIndex> {
        let mut result = OccurrenceIndex::default();
        let mut groups: HashMap<[u8; 32], Vec<OrderingKey>> = HashMap::new();
        for (record, _) in &sources.internal {
            if crate::STOP_REQUESTED.load(std::sync::atomic::Ordering::Relaxed) {
                return Err(Error::new(
                    "operation_interrupted",
                    "Internal occurrence preparation stopped; committed index is unchanged",
                ));
            }
            let facts = self.by_id.get(record).ok_or_else(inconsistent)?;
            for &(key, member) in &facts.groups {
                if !sources.excluded.contains(&member.2) {
                    groups.entry(key).or_default().push(member);
                }
            }
            for ids in &facts.units {
                let members = ids
                    .iter()
                    .copied()
                    .filter(|id| !sources.excluded.contains(id));
                if let Some(anchor) = members.clone().min()
                    && members.clone().nth(1).is_some()
                {
                    for id in members {
                        result.units.insert(id, anchor);
                    }
                }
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

fn inconsistent() -> Error {
    Error::new(
        "index_corrupt",
        "Internal records changed during occurrence preparation",
    )
}
