//! Derived views of complete, authenticated, same-capture transports. Raw
//! sources remain immutable. Every member is a live input to read authority.
mod decode;
mod shape;
#[cfg(test)]
mod tests;

use crate::sqlite::{Cell, Db};
use crate::{Engine, Error, Result, json_cell, sha256, source_available, source_fidelity, text};
use base64::Engine as _;
use base64::engine::general_purpose::STANDARD;
use decode::Body;
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::sync::atomic::Ordering;

pub(super) const SOURCE_PREFIX: &str = "internal-capture-transport-";
const RECIPE: &str = "capture-transport-structure-v1";
const MAX_ENCODED: usize = 48 * 1024 * 1024;
const MAX_PARTS: usize = 128;
const MAX_MANIFEST: usize = 64 * 1024;

// Apply only inside frozen Mission vector selection. This is an occurrence
// policy: identical text in any ordinary mathematical source stays eligible.
// The generation argument preserves all earlier populations and resumptions.
pub(crate) const VECTOR_INPUT: &str = "NOT EXISTS (
    SELECT 1 FROM capture_projection_members cm JOIN capture_projections cp ON cp.source_id=cm.projection_id
    WHERE cm.record_id=p.record_id AND cm.carrier=1 AND cp.generation<=?)";

struct Member {
    record: String,
    source: Value,
    active: bool,
}

impl Member {
    fn title(&self) -> &str {
        self.source["title"].as_str().unwrap_or("")
    }
    fn id(&self) -> &str {
        self.source["source_id"].as_str().unwrap_or("")
    }
    fn reference(&self, carrier: bool) -> Value {
        json!({"record_id":self.record,"source_id":self.id(),
            "role": if carrier {"encoded_part"} else {"manifest"},
            "handle":self.source["metadata"]["source_handle"],
            "sha256":self.source["original"]["sha256"]})
    }
    // No CAS, paths or shells. Reassemble lossless declared UTF-8 passages,
    // with bounded reads, and check their original digest before decoding.
    fn original(&self, db: &Db, limit: usize) -> Result<Option<(Vec<u8>, i64)>> {
        let original = &self.source["original"];
        if !self.active
            || original["media_type"] != "application/octet-stream"
            || !matches!(original["encoding"].as_str(), None | Some("utf-8"))
        {
            return Ok(None);
        }
        let mut query = db.prepare(
            "SELECT ordinal,representation,text_sha256,length(CAST(text AS BLOB)),\
             CASE WHEN length(CAST(text AS BLOB))<=16384 THEN text ELSE '' END,\
             json_extract(descriptor,'$.location.utf8_start'),json_extract(descriptor,'$.location.utf8_end')
             FROM passages WHERE record_id=? ORDER BY ordinal",
            &[self.record.as_str().into()])?;
        let mut result = Vec::new();
        let mut count = 0;
        while let Some(row) = query.next()? {
            let body = row[4].text()?.as_bytes();
            if row[0].integer()? != count
                || row[1].text()? != "captured_text"
                || body.is_empty()
                || row[3].integer()? != body.len() as i64
                || result.len() + body.len() > limit
                || sha256(body) != row[2].text()?
                || row[5].integer().ok() != Some(result.len() as i64)
                || row[6].integer().ok() != Some((result.len() + body.len()) as i64)
            {
                return Ok(None);
            }
            result.extend_from_slice(body);
            count += 1;
        }
        if result.is_empty() || original["sha256"] != sha256(&result) {
            return Ok(None);
        }
        Ok(Some((result, count)))
    }
}

#[derive(Default)]
struct Capture {
    parts: BTreeMap<(String, bool), Vec<(usize, Member)>>,
    manifests: Vec<Member>,
}

fn split_name(name: &str) -> Option<((String, bool), usize)> {
    let stem = name.strip_suffix(".b64")?;
    let base = stem.trim_end_matches(|c: char| c.is_ascii_digit());
    if base.is_empty() {
        return None;
    }
    let numbered = base != stem;
    let number = if numbered {
        stem[base.len()..].parse().ok()?
    } else {
        0
    };
    Some(((base.into(), numbered), number))
}

pub(super) struct Projection {
    members: Vec<Value>,
    encoded_bytes: i64,
    encoded_passages: i64,
    profile: &'static str,
}

impl Projection {
    pub(super) fn bind(&self, db: &Db, id: &str, record: &str, generation: i64) -> Result<()> {
        db.run(
            "INSERT INTO capture_projections VALUES(?,?,?,'available','[]',?,?,?)",
            &[
                id.into(),
                record.into(),
                generation.into(),
                self.profile.into(),
                self.encoded_bytes.into(),
                self.encoded_passages.into(),
            ],
        )?;
        for item in &self.members {
            let member = text(item, "source_id")?;
            if !member_allowed(db, member)? {
                return Err(Error::new(
                    "source_unavailable",
                    "A capture input changed during extraction",
                ));
            }
            db.run(
                "INSERT INTO capture_projection_members VALUES(?,?,?,?)",
                &[
                    id.into(),
                    member.into(),
                    text(item, "record_id")?.into(),
                    i64::from(item["role"] == "encoded_part").into(),
                ],
            )?;
        }
        Ok(())
    }
}

fn member_allowed(db: &Db, id: &str) -> Result<bool> {
    Ok(db.scalar("SELECT COALESCE((SELECT availability='available' AND json_array_length(notices)=0 FROM source_state
        WHERE source_id=? ORDER BY generation DESC LIMIT 1),0)", &[id.into()])? != 0)
}

// Only a same-capture JSON declaration naming every part, in order, and
// giving the exact Zstandard byte digest can stand in for a nested archive.
// Do not copy script contents, host paths or unrecognized manifest values.
fn archive_manifest(
    db: &Db,
    members: &[(usize, Member)],
    candidates: &[Member],
    digest: &str,
) -> Result<Option<(Value, String)>> {
    let mut matched = None;
    for candidate in candidates {
        let Some((bytes, _)) = candidate.original(db, MAX_MANIFEST)? else {
            continue;
        };
        let Some(data) = shape::manifest(&bytes) else {
            continue;
        };
        let Some(parts) = data["parts"].as_array() else {
            continue;
        };
        if parts.len() != members.len()
            || !parts
                .iter()
                .zip(members)
                .all(|(name, (_, m))| name == m.title())
        {
            continue;
        }
        let fields = data.as_object().expect("parts requires a manifest object");
        let mut hashes = fields.iter().filter(|(key, _)| {
            let key = key.to_ascii_lowercase();
            key.contains("zstd") && key.contains("sha")
        });
        if hashes.next().is_none_or(|(_, hash)| hash != digest) || hashes.next().is_some() {
            continue;
        }
        if matched.is_some() {
            return Ok(None);
        }
        let mut details = String::new();
        for name in [
            "label",
            "title",
            "description",
            "meaning",
            "summary",
            "columns",
            "units",
            "purpose",
        ] {
            if let Some(value) = data[name].as_str().filter(|s| {
                s.len() <= 512
                    && !s.chars().any(char::is_control)
                    && !s.contains('/')
                    && !s.contains('\\')
            }) {
                details.push_str(&format!("\nManifest {name}: {value}"));
            }
        }
        if let Some(bytes) = data["file"]["size"].as_u64() {
            details.push_str(&format!("\nManifest file size (reported): {bytes} bytes"));
        }
        matched = Some((candidate.reference(false), details));
    }
    Ok(matched)
}

fn project_group(engine: &Engine, parts: &[(usize, Member)], manifests: &[Member]) -> Result<bool> {
    if parts.is_empty()
        || parts.len() > MAX_PARTS
        || parts
            .iter()
            .enumerate()
            .any(|(i, (n, m))| *n != i || !m.active)
    {
        return Ok(false);
    }
    let anchor = &parts[0].1;
    if engine.db.scalar(
        "SELECT EXISTS(SELECT 1 FROM capture_projection_members WHERE record_id=? AND carrier=1)",
        &[anchor.record.as_str().into()],
    )? != 0
    {
        return Ok(false);
    }
    let mut packed = Vec::new();
    let mut encoded_bytes = 0;
    let mut encoded_passages = 0;
    let mut members = Vec::new();
    for (i, member) in parts {
        let Some((body, n)) = member.original(&engine.db, MAX_ENCODED - encoded_bytes)? else {
            return Ok(false);
        };
        if body.len() % 4 != 0
            || (*i + 1 != parts.len() && body.ends_with(b"="))
            || STANDARD.decode_vec(&body, &mut packed).is_err()
        {
            return Ok(false);
        }
        encoded_bytes += body.len();
        encoded_passages += n;
        members.push(member.reference(true));
    }
    let Some(decoded) = decode::decode(&packed) else {
        return Ok(false);
    };
    let digest = sha256(&packed);
    let (profile, content, details, qualification) = match decoded.body {
        Body::Json {
            view,
            bytes,
            digest,
        } => (
            "structured_json",
            view.text,
            json!({"decoded_bytes":bytes,"decoded_sha256":digest,"documents":view.documents}),
            "sampled_json_structure_not_complete_rows",
        ),
        Body::Container(kind) => {
            if decoded.compression != "zstd" {
                return Ok(false);
            }
            let Some((reference, description)) =
                archive_manifest(&engine.db, parts, manifests, &digest)?
            else {
                return Ok(false);
            };
            members.push(reference);
            (
                "manifest_only",
                format!(
                    "The ordered parts and compressed SHA-256 match a declaration in the same research capture. A bounded prefix has a {kind} signature. Archive members were not opened, indexed or verified.{description}"
                ),
                json!({"inner_signature":kind}),
                "archive_signature_only_members_not_extracted",
            )
        }
    };
    let id = format!(
        "{SOURCE_PREFIX}{}",
        sha256(&serde_json::to_vec(&(RECIPE, &members))?)
    );
    let mut source = anchor.source.clone();
    source["source_id"] = json!(id);
    // The exact anchor stays independently readable. A derived descriptor
    // names every contributing source and never stands for the original.
    source["metadata"]["source_family"] = json!("capture_transport");
    source["metadata"]["capture_transport"] = json!({
        "recipe":RECIPE,"profile":profile,"members":members,
        "compression":decoded.compression,"compressed_sha256":digest,"compressed_bytes":packed.len(),
        "encoded_bytes":encoded_bytes,"encoded_passages":encoded_passages,
        "observation":details,"original_scope":"first_encoded_part_only"
    });
    source["metadata"]["qualifications"] =
        json!([qualification, "unverified_derived_capture_description"]);
    let title = anchor.title().rsplit('/').next().unwrap_or("capture");
    source["title"] = json!(format!("Research capture description · {title}"));
    let description = format!(
        "Research capture {title} ({} Base64 part(s), {}). Unverified derived description.\n{content}",
        parts.len(),
        decoded.compression
    );
    if description.len() > 16384 {
        return Ok(false);
    }
    source["passages"] = json!([{"passage_id":"transport-0","ordinal":0,
        "text":description,"representation":"capture_transport_description",
        "location":{"profile":profile,"source_parts":parts.len()},
        "extraction_recipe":RECIPE,"qualifications":source["metadata"]["qualifications"]}]);
    let projection = Projection {
        members,
        encoded_bytes: encoded_bytes as i64,
        encoded_passages,
        profile,
    };
    engine.insert_source(&source, Some(&projection))?;
    Ok(true)
}

// Remember an administrator's independent disposition of a derived view.
// Restoring a member can never undo a disposition of that view itself.
pub(super) fn own_state(engine: &Engine, id: &str) -> Result<(String, Value, i64)> {
    if id.starts_with(SOURCE_PREFIX) {
        let rows=engine.db.rows("SELECT own_availability,own_notices,generation FROM capture_projections WHERE source_id=?", &[id.into()])?;
        if let Some(row) = rows.first() {
            return Ok((
                row[0].text()?.into(),
                serde_json::from_str(row[1].text()?)?,
                row[2].integer()?,
            ));
        }
    }
    engine.state(id)
}

fn record_state(
    db: &Db,
    id: &str,
    generation: i64,
    availability: &str,
    notices: &Value,
) -> Result<()> {
    db.run(
        "INSERT INTO source_state VALUES(?,?,?,?)",
        &[
            id.into(),
            generation.into(),
            availability.into(),
            json_cell(notices)?,
        ],
    )?;
    source_fidelity::project(db, id, generation, notices)
}

fn refresh_view(engine: &Engine, id: &str, generation: i64) -> Result<()> {
    let (desired, notices, _) = own_state(engine, id)?;
    let mut effective = desired.as_str();
    // A member notice may qualify even a different part of the payload.
    // Never detach it or copy its possibly restricted targets into a summary.
    if source_available(effective) {
        for row in engine.db.rows(
            "SELECT source_id FROM capture_projection_members WHERE projection_id=?",
            &[id.into()],
        )? {
            if !member_allowed(&engine.db, row[0].text()?)? {
                effective = "unavailable";
                break;
            }
        }
    }
    let current = engine.state(id)?;
    if current.0 != effective || current.1 != notices {
        record_state(&engine.db, id, generation, effective, &notices)?;
    }
    Ok(())
}

pub(super) fn publish_state(
    engine: &Engine,
    id: &str,
    generation: i64,
    availability: &str,
    notices: &Value,
) -> Result<()> {
    let db = &engine.db;
    if id.starts_with(SOURCE_PREFIX)
        && db.scalar(
            "SELECT EXISTS(SELECT 1 FROM capture_projections WHERE source_id=?)",
            &[id.into()],
        )? != 0
    {
        db.run(
            "UPDATE capture_projections SET own_availability=?,own_notices=? WHERE source_id=?",
            &[availability.into(), json_cell(notices)?, id.into()],
        )?;
        return refresh_view(engine, id, generation);
    }
    record_state(db, id, generation, availability, notices)?;
    for item in db.rows(
        "SELECT projection_id FROM capture_projection_members WHERE source_id=?",
        &[id.into()],
    )? {
        refresh_view(engine, item[0].text()?, generation)?;
    }
    Ok(())
}

// Select scientific commits touched by this increment. The first pass
// examines capture headers once. No historical bodies are read on routine
// upkeep unless a member of their capture has changed.
fn changed(db: &Db, value: &Value, base_generation: i64, base_cut: i64) -> Result<Vec<Vec<Cell>>> {
    db.rows("WITH changed AS (
        SELECT record_id FROM sources INDEXED BY internal_source_generation WHERE corpus='internal' AND mission_id=?1 AND generation>?2
        UNION SELECT record_id FROM sources INDEXED BY source_cut WHERE corpus='internal' AND mission_id=?1 AND source_commit>?3 AND source_commit<=?4
        UNION SELECT s.record_id FROM source_state st INDEXED BY source_state_changes
            CROSS JOIN sources s INDEXED BY source_identity ON s.source_id=st.source_id
            WHERE st.generation>?2 AND s.corpus='internal' AND s.mission_id=?1)
        SELECT DISTINCT s.source_commit FROM changed ch CROSS JOIN sources s ON s.record_id=ch.record_id
        WHERE s.source_commit<=?4 AND json_extract(s.manifest,'$.metadata.project_id')=?5
        AND json_extract(s.manifest,'$.metadata.root_identity')=?6
        AND json_extract(s.manifest,'$.metadata.source_family')='capture_artifacts'
        AND (json_extract(s.manifest,'$.title') GLOB '*.b64' OR json_extract(s.manifest,'$.title') GLOB '*.json')
        ORDER BY s.source_commit",
        &[text(value,"mission_id")?.into(),base_generation.into(),base_cut.into(),
          value["indexed_project_commit"].as_i64().unwrap().into(),
          text(value,"project_id")?.into(),text(value,"root_identity")?.into()])
}

fn project_commit(engine: &Engine, value: &Value, commit: i64) -> Result<(usize, usize)> {
    let db = &engine.db;
    let mut captures = BTreeMap::<String, Capture>::new();
    for row in db.rows("SELECT s.record_id,s.manifest FROM sources s INDEXED BY source_cut
        WHERE s.corpus='internal' AND s.mission_id=? AND s.source_commit=?
        AND json_extract(s.manifest,'$.metadata.project_id')=? AND json_extract(s.manifest,'$.metadata.root_identity')=?
        AND json_extract(s.manifest,'$.metadata.source_family')='capture_artifacts'
        AND (json_extract(s.manifest,'$.title') GLOB '*.b64' OR json_extract(s.manifest,'$.title') GLOB '*.json')
        AND NOT EXISTS(SELECT 1 FROM sources sx WHERE sx.source_id=s.source_id AND sx.generation>s.generation)
        ORDER BY s.record_id",
        &[text(value,"mission_id")?.into(),commit.into(),text(value,"project_id")?.into(),text(value,"root_identity")?.into()])? {
        let source:Value=serde_json::from_str(row[1].text()?)?;
        let metadata=&source["metadata"];
        let Some(handle)=metadata["source_handle"].as_str() else {continue};
        let Some((capture,ordinal))=handle.strip_prefix("capture-artifact:").and_then(|s|s.rsplit_once('#')) else {continue};
        if capture.is_empty() || ordinal.parse::<u64>().is_err()
            || metadata["capture_handle"]!=handle || source["original"]["locator"]!=handle { continue; }
        let target=captures.entry(capture.into()).or_default();
        let active=source["availability"]=="available" && member_allowed(db,text(&source,"source_id")?)?;
        let member=Member{record:row[0].text()?.into(),source,active};
        if member.title().ends_with(".json") {
            if active { target.manifests.push(member); }
        } else if let Some((key,part))=split_name(member.title()) {
            target.parts.entry(key).or_default().push((part,member));
        }
    }
    let mut seen = 0;
    let mut created = 0;
    for mut capture in captures.into_values() {
        for group in capture.parts.values_mut() {
            if crate::STOP_REQUESTED.load(Ordering::Relaxed) {
                return Err(Error::new(
                    "interrupted",
                    "Stopped before the next capture. Reissue the same feed declaration.",
                ));
            }
            group.sort_by_key(|item| item.0);
            seen += 1;
            created += usize::from(project_group(engine, group, &capture.manifests)?);
        }
    }
    Ok((seen, created))
}

// Owned by the feed acknowledgement. Projections and their member bindings
// commit together before the coverage marker. A lost reply or interrupted
// page is replayable without a second operator or a second source scan.
pub(super) fn prepare(
    engine: &Engine,
    value: &mut Value,
    previous: Option<&[Cell]>,
) -> Result<bool> {
    if value.get("capture_transport").is_some() {
        return Err(Error::new(
            "invalid_coverage",
            "Capture extraction is an index-owned observation",
        ));
    }
    let mut prior = if let Some(row) = previous {
        serde_json::from_str::<Value>(row[0].text()?)?
    } else {
        Value::Null
    };
    if value["corpus"] != "internal"
        || value["recipe"] != "core-authorized-linked-semantic-units-v3"
        || !value["included_source_families"]
            .as_array()
            .is_some_and(|v| v.iter().any(|n| n == "capture_artifacts"))
        || value["indexed_project_commit"]
            .as_i64()
            .is_none_or(|n| n < 0)
    {
        return Ok(prior != *value);
    }
    let cut = value["indexed_project_commit"].as_i64().unwrap();
    let prior_cut = prior["indexed_project_commit"].as_i64().unwrap_or(-1);
    let same = prior["capture_transport"]["recipe"] == RECIPE
        && prior_cut <= cut
        && ["project_id", "mission_id", "root_identity"]
            .iter()
            .all(|k| prior[*k] == value[*k]);
    if same {
        prior.as_object_mut().unwrap().remove("capture_transport");
        if prior == *value {
            return Ok(false);
        }
    }
    let (base, from) = if same {
        (previous.unwrap()[1].integer()?, prior_cut)
    } else {
        (-1, -1)
    };
    let changes = changed(&engine.db, value, base, from)?;
    let mut considered = 0;
    let mut created = 0;
    for row in &changes {
        let (seen, new) = project_commit(engine, value, row[0].integer()?)?;
        considered += seen;
        created += new;
    }
    let mut summary = counts(&engine.db, value, engine.generation()?, cut)?;
    summary["candidate_commits_checked"] = json!(changes.len());
    summary["groups_considered"] = json!(considered);
    summary["groups_added_this_attempt"] = json!(created);
    value["capture_transport"] = summary;
    Ok(true)
}

pub(crate) fn counts(db: &Db, root: &Value, snapshot: i64, cut: i64) -> Result<Value> {
    let rows=db.rows("SELECT COUNT(*),COALESCE(SUM(cp.profile='structured_json'),0),
         COALESCE(SUM(cp.profile='manifest_only'),0),COALESCE(SUM(cp.encoded_bytes),0),
         COALESCE(SUM(cp.encoded_passages),0),COALESCE(SUM(
             (SELECT COUNT(*) FROM capture_projection_members m WHERE m.projection_id=cp.source_id AND m.carrier=1)),0)
         FROM capture_projections cp CROSS JOIN sources s ON s.record_id=cp.record_id
         WHERE cp.generation<=? AND s.source_commit<=? AND s.mission_id=?
         AND json_extract(s.manifest,'$.metadata.project_id')=? AND json_extract(s.manifest,'$.metadata.root_identity')=?",
        &[snapshot.into(),cut.into(),text(root,"mission_id")?.into(),text(root,"project_id")?.into(),text(root,"root_identity")?.into()])?;
    let row = &rows[0];
    Ok(
        json!({"recipe":RECIPE,"descriptions":row[0].integer()?,"structured_json":row[1].integer()?,
        "manifest_only":row[2].integer()?,"encoded_bytes":row[3].integer()?,"encoded_passages":row[4].integer()?,
        "encoded_parts":row[5].integer()?,
        "meaning":"Retained transport occurrences at this cut, not distinct missing vectors. Raw passages remain literal-searchable subject to current custody. Mission vector work selects qualified descriptions instead. Existing vectors remain. Coverage is not verification or full extraction."}),
    )
}
