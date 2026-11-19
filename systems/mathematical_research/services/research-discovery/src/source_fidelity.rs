//! Factual defects in exact derived representations, owned by source notices.
//! The projection accelerates discovery selection; originals and exact reads
//! retain their bytes and expose current notices through the existing reader.
use crate::sqlite::Db;
use crate::{Error, Result, sha256};
use serde::Deserialize;
use serde_json::Value;
use std::collections::HashSet;

const KIND: &str = "derived_representation_defect";
const SCHEMA: &str = "rh.source_fidelity_notice.v1";

/// Aliases `s` (sources) and `p` (passages); append ONE snapshot argument.
/// The latest source-state generation at that cut owns the complete notice set.
/// Removing a notice later does not change the earlier candidate selection.
pub(crate) const ELIGIBLE_AT_SNAPSHOT: &str = "NOT EXISTS (SELECT 1 FROM source_passage_fidelity sf WHERE sf.source_id=s.source_id AND sf.passage_id=p.passage_id AND sf.text_sha256=p.text_sha256 AND sf.generation=(SELECT MAX(st.generation) FROM source_state st WHERE st.source_id=s.source_id AND st.generation<=?))";

/// Iterate the sparse factual-defect projection, never every indexed vector.
/// Matching copies of an exact defective representation are excluded, while a
/// corrected body and valid sibling passages retain independent eligibility.
pub(crate) fn excluded_passage_ids(db: &Db, snapshot: i64) -> Result<HashSet<i64>> {
    // SQLite preserves CROSS JOIN order. Start with the sparse notices and
    // point-read matching representations, even on indexes without ANALYZE.
    db.rows(
        "SELECT p.id FROM source_passage_fidelity sf CROSS JOIN sources s ON s.source_id=sf.source_id CROSS JOIN passages p ON p.record_id=s.record_id AND p.passage_id=sf.passage_id AND p.text_sha256=sf.text_sha256 WHERE sf.generation=(SELECT MAX(st.generation) FROM source_state st WHERE st.source_id=sf.source_id AND st.generation<=?) AND s.generation<=?",
        &[snapshot.into(), snapshot.into()],
    )?.iter().map(|row| row[0].integer()).collect()
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Defect {
    kind: String,
    schema: String,
    record_id: String,
    passage_id: String,
    text_sha256: String,
    effect: String,
    reason: String,
    evidence: Vec<String>,
    checked_by: String,
    checked_at: String,
}

fn invalid(message: &str) -> Error {
    Error::new("invalid_source_fidelity_notice", message)
}

fn digest(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
}

fn defect(notice: &Value) -> Result<Option<Defect>> {
    if notice.get("kind").and_then(Value::as_str) != Some(KIND) {
        return Ok(None);
    }
    let d: Defect = serde_json::from_value(notice.clone())
        .map_err(|_| invalid("Malformed derived-representation defect notice"))?;
    if d.kind != KIND
        || d.schema != SCHEMA
        || d.effect != "exclude_discovery"
        || !digest(&d.record_id)
        || !digest(&d.text_sha256)
        || d.passage_id.trim().is_empty()
        || d.reason.trim().is_empty()
        || d.evidence.is_empty()
        || d.evidence.iter().any(|v| v.trim().is_empty())
        || d.checked_by.trim().is_empty()
        || d.checked_at.trim().is_empty()
    {
        return Err(invalid(
            "Defect notice requires an exact passage/digest, factual reason and attributed evidence",
        ));
    }
    Ok(Some(d))
}

pub(crate) fn validate_notices(db: &Db, source_id: &str, notices: &Value) -> Result<()> {
    for notice in notices
        .as_array()
        .ok_or_else(|| invalid("Source notices must be an array"))?
    {
        let Some(d) = defect(notice)? else { continue };
        if db.scalar(
            "SELECT COUNT(*) FROM sources s JOIN passages p ON p.record_id=s.record_id WHERE s.source_id=? AND s.record_id=? AND p.passage_id=? AND p.text_sha256=?",
            &[source_id.into(), d.record_id.into(), d.passage_id.into(), d.text_sha256.into()],
        )? != 1 {
            return Err(invalid("Defect notice does not bind an existing exact passage of this source"));
        }
    }
    Ok(())
}

/// Called inside the same transaction that appends its owning source state.
pub(crate) fn project(db: &Db, source_id: &str, generation: i64, notices: &Value) -> Result<()> {
    validate_notices(db, source_id, notices)?;
    for notice in notices.as_array().unwrap() {
        let Some(d) = defect(notice)? else { continue };
        db.run(
            "INSERT OR IGNORE INTO source_passage_fidelity(source_id,generation,passage_id,text_sha256) VALUES(?,?,?,?)",
            &[source_id.into(), generation.into(), d.passage_id.into(), d.text_sha256.into()],
        )?;
    }
    Ok(())
}

/// Additive projection initialization; writable administrative open only.
/// Existing notice generations and all passages/vectors remain unchanged.
pub(crate) fn migrate(db: &Db) -> Result<()> {
    if db.scalar(
        "SELECT COUNT(*) FROM meta WHERE key='source_fidelity_projection_v1'",
        &[],
    )? != 0
    {
        return Ok(());
    }
    db.exec("BEGIN IMMEDIATE")?;
    let result = (|| {
        for row in db.rows(
            "SELECT source_id,generation,notices FROM source_state WHERE notices LIKE '%derived_representation_defect%'",
            &[],
        )? {
            project(db, row[0].text()?, row[1].integer()?, &serde_json::from_str(row[2].text()?)?)?;
        }
        db.exec("INSERT INTO meta(key,value) VALUES('source_fidelity_projection_v1','1'); COMMIT")
    })();
    if result.is_err() {
        let _ = db.exec("ROLLBACK");
    }
    result
}

/// Current notice check for delivery, including cached/pinned results. This is
/// NOT an exact-read access check: those reads retain the defective original.
pub(crate) fn discovery_allowed(notices: &Value, passage: &Value) -> Result<bool> {
    let id = passage.get("passage_id").and_then(Value::as_str);
    let body = passage.get("text").and_then(Value::as_str);
    let Some((id, body)) = id.zip(body) else {
        return Err(invalid(
            "Fidelity selection requires the exact passage descriptor",
        ));
    };
    let mut body_digest = None;
    for notice in notices
        .as_array()
        .ok_or_else(|| invalid("Source notices must be an array"))?
    {
        let Some(d) = defect(notice)? else { continue };
        if d.passage_id == id
            && d.text_sha256 == *body_digest.get_or_insert_with(|| sha256(body.as_bytes()))
        {
            return Ok(false);
        }
    }
    Ok(true)
}
