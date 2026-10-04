//! Test-only typed model for the native index experiment, not a scientific
//! authority or a claim that this physical representation is the old profile.
use serde::{Deserialize, Serialize};
use serde_json::{Map, Number, Value, json};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};
use std::str::FromStr;
use std::sync::Arc;

const MAX_INTEGER_DIGITS: usize = 4096;
const SOURCE_KEYS: &[&str] = &[
    "project_id",
    "mission_id",
    "kind",
    "identity",
    "revision",
    "payload_digest",
    "origin_commit",
    "document",
    "fields",
    "source_origin_commit",
    "selected_at_commit",
    "retired_at_commit",
    "inventory_metadata",
];
const SEARCH_FIELDS: &[&str] = &["id", "title", "content", "relationships"];
const ROOT_KINDS: &[&str] = &[
    "mission",
    "strategy",
    "branch",
    "candidate",
    "context",
    "evidence",
    "session",
    "capture",
    "capture-annotation",
];
const DELEGATED_KINDS: &[&str] = &[
    "branch",
    "candidate",
    "strategy",
    "context",
    "evidence",
    "capture-annotation",
    "capture",
    "capture-artifact",
];

fn object<'a>(value: &'a Value, label: &str) -> Result<&'a Map<String, Value>, String> {
    value
        .as_object()
        .ok_or_else(|| format!("{label} must be an object"))
}
fn exact(map: &Map<String, Value>, keys: &[&str], label: &str) -> Result<(), String> {
    if map.len() != keys.len() || keys.iter().any(|key| !map.contains_key(*key)) {
        return Err(format!("{label} has a different closed shape"));
    }
    Ok(())
}
fn text<'a>(value: &'a Value, label: &str) -> Result<&'a str, String> {
    value
        .as_str()
        .filter(|value| !value.is_empty())
        .ok_or_else(|| format!("{label} must be nonempty text"))
}
fn digits(value: &Value) -> Result<String, String> {
    let Value::Number(number) = value else {
        return Err("expected a nonnegative integer, not a boolean or another type".into());
    };
    let value = number.to_string();
    if value.is_empty()
        || value.len() > MAX_INTEGER_DIGITS
        || (value.len() > 1 && value.starts_with('0'))
        || !value.bytes().all(|byte| byte.is_ascii_digit())
    {
        return Err("nonnegative integer token is outside the exact fixture codec".into());
    }
    Ok(value)
}
fn integer_le(left: &str, right: &str) -> bool {
    left.len() < right.len() || (left.len() == right.len() && left <= right)
}
fn digest_shape(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

/// Exact sortable tuple codec: string UTF-8 scalar order and arbitrary-size
/// natural integer order; no SQLite int64 narrowing or boolean coercion.
pub fn encode_key(parts: &[Value]) -> Result<Vec<u8>, String> {
    let mut result = Vec::new();
    for part in parts {
        if let Value::String(value) = part {
            result.push(b's');
            for byte in value.bytes() {
                result.push(byte);
                if byte == 0 {
                    result.push(0xff);
                }
            }
            result.extend_from_slice(&[0, 0]);
        } else {
            let value = digits(part)?;
            result.push(b'i');
            result.extend(std::iter::repeat_n(1, value.len()));
            result.push(0);
            result.extend_from_slice(value.as_bytes());
        }
    }
    Ok(result)
}

/// Query-only fence over the stored string/natural-integer domain. A negative
/// integer sorts before every stored integer at that component; no stored key
/// can equal it. Do not use this encoder to admit records or stored revisions.
pub fn encode_search_bound(parts: &[Value]) -> Result<Vec<u8>, String> {
    let mut first_negative = None;
    for (offset, part) in parts.iter().enumerate() {
        if part.is_string() { continue; }
        if let Value::Number(number) = part {
            let token = number.to_string();
            if let Some(magnitude) = token.strip_prefix('-') {
                if magnitude.is_empty() || magnitude.len() > MAX_INTEGER_DIGITS
                    || magnitude.starts_with('0')
                    || !magnitude.bytes().all(|byte| byte.is_ascii_digit())
                {
                    return Err("negative search bound is outside the exact fixture codec".into());
                }
                first_negative.get_or_insert(offset);
                continue;
            }
        }
        // Validate every suffix component, even after a negative fence.
        digits(part)?;
    }
    if let Some(offset) = first_negative {
        let mut bound = encode_key(&parts[..offset])?;
        // 'h' cannot occur as a stored component tag and precedes 'i'.
        bound.push(b'h');
        Ok(bound)
    } else {
        encode_key(parts)
    }
}

pub fn decode_key(bytes: &[u8]) -> Result<Vec<Value>, String> {
    let mut result = Vec::new();
    let mut offset = 0;
    while offset < bytes.len() {
        let tag = bytes[offset];
        offset += 1;
        match tag {
            b's' => {
                let mut value = Vec::new();
                loop {
                    let byte = *bytes.get(offset).ok_or("unterminated string key")?;
                    offset += 1;
                    if byte != 0 {
                        value.push(byte);
                        continue;
                    }
                    let escaped = *bytes.get(offset).ok_or("truncated string-key escape")?;
                    offset += 1;
                    match escaped {
                        0 => break,
                        0xff => value.push(0),
                        _ => return Err("invalid string-key escape".into()),
                    }
                }
                result.push(Value::String(
                    String::from_utf8(value).map_err(|_| "string key is not strict UTF-8")?,
                ));
            }
            b'i' => {
                let mut width = 0;
                while bytes.get(offset) == Some(&1) {
                    width += 1;
                    offset += 1;
                    if width > MAX_INTEGER_DIGITS {
                        return Err("integer key exceeds digit envelope".into());
                    }
                }
                if width == 0 || bytes.get(offset) != Some(&0) {
                    return Err("integer key has an invalid length prefix".into());
                }
                offset += 1;
                let end = offset
                    .checked_add(width)
                    .ok_or("integer key length overflow")?;
                let raw = bytes.get(offset..end).ok_or("truncated integer key")?;
                if !raw.iter().all(u8::is_ascii_digit) || (width > 1 && raw[0] == b'0') {
                    return Err("integer key is not canonical decimal".into());
                }
                let raw = std::str::from_utf8(raw).map_err(|_| "integer key is not ASCII")?;
                result.push(Value::Number(
                    Number::from_str(raw)
                        .map_err(|_| "integer key cannot be represented exactly")?,
                ));
                offset = end;
            }
            _ => return Err("unknown sortable-key component tag".into()),
        }
    }
    Ok(result)
}

pub fn digest(bytes: &[u8]) -> String {
    let bytes = Sha256::digest(bytes);
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut result = String::with_capacity(64);
    for byte in bytes {
        result.push(HEX[(byte >> 4) as usize] as char);
        result.push(HEX[(byte & 15) as usize] as char);
    }
    result
}

#[derive(Clone, Debug)]
pub struct Folder {
    pub mappings: BTreeMap<char, String>,
    pub version: String,
    pub digest: String,
}

impl Folder {
    /// Admit the Python runtime's fixed scalar mapping. Shape, scalar validity,
    /// ordering and digest are checked here; completeness is the caller's proof.
    pub fn from_config(value: Value) -> Result<Self, String> {
        let config = object(&value, "casefold config")?;
        exact(config, &["unicode_version", "mappings"], "casefold config")?;
        let version = text(&config["unicode_version"], "Unicode version")?.to_owned();
        let rows = config["mappings"]
            .as_array()
            .ok_or("casefold mappings must be an array")?;
        let mut mappings = BTreeMap::new();
        let mut previous: Option<u32> = None;
        for row in rows {
            let parts = row
                .as_array()
                .filter(|parts| parts.len() == 2)
                .ok_or("casefold mapping must contain scalar and text")?;
            let code = digits(&parts[0])?
                .parse::<u32>()
                .map_err(|_| "casefold scalar is out of range")?;
            let scalar = char::from_u32(code).ok_or("casefold mapping is not a Unicode scalar")?;
            if previous.is_some_and(|prior| prior >= code) {
                return Err("casefold mappings must be strictly scalar-ordered".into());
            }
            let folded = parts[1]
                .as_str()
                .ok_or("casefold replacement must be text")?;
            if folded == scalar.to_string() {
                return Err("casefold mapping must be nonidentity".into());
            }
            mappings.insert(scalar, folded.to_owned());
            previous = Some(code);
        }
        let encoded =
            serde_json::to_vec(&value).map_err(|_| "casefold config cannot be encoded")?;
        Ok(Self {
            mappings,
            version,
            digest: digest(&encoded),
        })
    }

    pub fn fold(&self, text: &str) -> String {
        let mut result = String::with_capacity(text.len());
        for scalar in text.chars() {
            if let Some(folded) = self.mappings.get(&scalar) {
                result.push_str(folded);
            } else {
                result.push(scalar);
            }
        }
        result
    }
}

pub type OrdinaryEntry = (Vec<Value>, Vec<Value>, Value);

/// Immutable facts shared only for equal original text in one preparation.
/// Trigram membership is the key set of `positions`; short grams carry presence.
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct FieldFacts {
    pub r#type: String,
    pub text: String,
    pub short_grams: Vec<String>,
    pub positions: BTreeMap<String, Vec<u64>>,
}

/// Borrow the request's original strings and its exact casefold profile. This
/// cache cannot outlive either input and never reuses mutable index state.
pub struct FieldPreparation<'source, 'folder> {
    folder: &'folder Folder,
    by_original: BTreeMap<&'source str, Arc<FieldFacts>>,
}

impl<'source, 'folder> FieldPreparation<'source, 'folder> {
    pub fn new(folder: &'folder Folder) -> Self {
        Self {
            folder,
            by_original: BTreeMap::new(),
        }
    }

    fn prepare(&mut self, original: &'source str) -> Result<Arc<FieldFacts>, String> {
        if let Some(facts) = self.by_original.get(original) {
            return Ok(Arc::clone(facts));
        }
        let text = self.folder.fold(original);
        let scalars: Vec<char> = text.chars().collect();
        let mut short_grams = BTreeSet::new();
        for width in 1..=2 {
            for span in scalars.windows(width) {
                short_grams.insert(span.iter().collect::<String>());
            }
        }
        let mut positions: BTreeMap<String, Vec<u64>> = BTreeMap::new();
        for (offset, span) in scalars.windows(3).enumerate() {
            positions
                .entry(span.iter().collect())
                .or_default()
                .push(u64::try_from(offset).map_err(|_| "field offset exceeds fixture width")?);
        }
        let facts = Arc::new(FieldFacts {
            r#type: "field".into(),
            text,
            short_grams: short_grams.into_iter().collect(),
            positions,
        });
        self.by_original.insert(original, Arc::clone(&facts));
        Ok(facts)
    }
}

#[derive(Clone, Debug)]
pub struct SourceGroup {
    pub owner: Vec<Value>,
    pub revision: Value,
    /// Immutable qualification metadata only; text/positions are field blocks.
    pub source: Value,
    pub fields: BTreeMap<String, Arc<FieldFacts>>,
    pub ordinary_retained: Vec<OrdinaryEntry>,
    pub ordinary_current: Vec<OrdinaryEntry>,
}

fn string_parts(parts: &[&str]) -> Vec<Value> {
    parts
        .iter()
        .map(|part| Value::String((*part).to_owned()))
        .collect()
}

fn finite_json(value: &Value) -> bool {
    match value {
        Value::Array(values) => values.iter().all(finite_json),
        Value::Object(values) => values.values().all(finite_json),
        Value::Number(number) => {
            let token = number.to_string();
            if token.contains(['.', 'e', 'E']) {
                token.parse::<f64>().is_ok_and(f64::is_finite)
            } else {
                true
            }
        }
        _ => true,
    }
}

/// Python JSON-value truthiness, not text nonemptiness or a scientific status.
fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(value) => *value,
        Value::String(value) => !value.is_empty(),
        Value::Array(value) => !value.is_empty(),
        Value::Object(value) => !value.is_empty(),
        Value::Number(value) => {
            let token = value.to_string();
            if token.contains(['.', 'e', 'E']) {
                // Match Python's parsed binary float, including underflow to 0.
                token.parse::<f64>().is_ok_and(|value| value != 0.0)
            } else {
                token
                    .trim_start_matches('-')
                    .bytes()
                    .any(|byte| byte != b'0')
            }
        }
    }
}

fn posting(source: &Map<String, Value>, reference: &str, metadata: Value) -> Value {
    json!({
        "reference": reference,
        "payload_digest": source["payload_digest"],
        "origin_commit": source["origin_commit"],
        "source_origin_commit": if source["source_origin_commit"].is_null() {
            &source["origin_commit"]
        } else { &source["source_origin_commit"] },
        "positions": [], "field_length": null, "metadata": metadata,
    })
}

pub fn source_groups(value: &Value, folder: &Folder) -> Result<Vec<SourceGroup>, String> {
    source_groups_prepared(value, &mut FieldPreparation::new(folder))
}

pub fn source_groups_prepared<'source>(
    value: &'source Value,
    prepared: &mut FieldPreparation<'source, '_>,
) -> Result<Vec<SourceGroup>, String> {
    let source = object(value, "SourceProjection")?;
    exact(source, SOURCE_KEYS, "SourceProjection")?;
    let project = text(&source["project_id"], "project")?;
    let mission = text(&source["mission_id"], "Mission")?;
    let kind = text(&source["kind"], "source kind")?;
    let identity = text(&source["identity"], "source identity")?;
    let revision = digits(&source["revision"])?;
    let origin = digits(&source["origin_commit"])?;
    let payload_digest = text(&source["payload_digest"], "payload digest")?;
    if !digest_shape(payload_digest) {
        return Err("source digest is not lowercase SHA-256".into());
    }
    if !source["source_origin_commit"].is_null()
        && !integer_le(&digits(&source["source_origin_commit"])?, &origin)
    {
        return Err("source origin follows its projection occurrence".into());
    }
    for name in ["selected_at_commit", "retired_at_commit"] {
        if !source[name].is_null() && !integer_le(&origin, &digits(&source[name])?) {
            return Err("selection or retirement precedes source origin".into());
        }
    }
    let document = object(&source["document"], "source document")?;
    let projections = object(&source["fields"], "source fields")?;
    if projections.is_empty() {
        return Err("source must have an authorized projection".into());
    }
    for (variant, fields) in projections {
        let kinds = match variant.as_str() {
            "root" => ROOT_KINDS,
            "delegated" => DELEGATED_KINDS,
            _ => return Err("unknown source projection variant".into()),
        };
        if !kinds.contains(&kind) {
            return Err("source kind is outside projection variant".into());
        }
        let fields = object(fields, "projection fields")?;
        exact(fields, SEARCH_FIELDS, "projection fields")?;
        if fields.values().any(|field| !field.is_string()) {
            return Err("all source projection fields must be strings".into());
        }
    }
    let inventory_metadata = object(&source["inventory_metadata"], "inventory metadata")?;
    if inventory_metadata
        .keys()
        .any(|key| key != "capture_descriptor")
        || (!inventory_metadata.is_empty()
            && (kind != "capture" || projections.len() != 1 || !projections.contains_key("root")))
        || !finite_json(&source["inventory_metadata"])
        || !finite_json(&source["document"])
    {
        return Err(
            "source inventory metadata or document is outside its closed JSON projection".into(),
        );
    }
    let is_capture = matches!(kind, "capture" | "capture-artifact");
    let handle = if is_capture {
        format!("{kind}:{identity}")
    } else {
        format!("{kind}:{identity}@{revision}")
    };
    let metadata = json!({
        "reference": {"kind":kind, "identity":identity,
            "revision": if is_capture { Value::from(0) } else { source["revision"].clone() },
            "payload_sha256": payload_digest},
        "selected_at_commit": source["selected_at_commit"],
        "retired_at_commit": source["retired_at_commit"],
    });
    let mut inventory_qualifications = metadata
        .as_object()
        .ok_or("invalid source metadata")?
        .clone();
    inventory_qualifications.extend(inventory_metadata.clone());
    let inventory_value = posting(source, &handle, Value::Object(inventory_qualifications));
    let common_value = posting(source, &handle, metadata);
    let posting_key = vec![
        Value::String(kind.into()),
        Value::String(identity.into()),
        source["revision"].clone(),
    ];
    let presence_variant = if projections.contains_key("root") {
        "root"
    } else {
        projections
            .keys()
            .next()
            .ok_or("missing projection")?
            .as_str()
    };
    let presence_names: &[&str] = match kind {
        "candidate" => &["obligations", "gaps", "objections", "circularity_risks"],
        "context" => &["known_omissions"],
        _ => &[],
    };
    let mut groups = Vec::new();
    for (variant, projected) in projections {
        let fields: BTreeMap<String, Arc<FieldFacts>> = projected
            .as_object()
            .ok_or("invalid projection")?
            .iter()
            .map(|(name, value)| {
                Ok((
                    name.clone(),
                    prepared.prepare(value.as_str().ok_or("invalid field string")?)?,
                ))
            })
            .collect::<Result<_, String>>()?;
        let retained = vec![(
            string_parts(&[
                "owner_inventory",
                project,
                mission,
                "retained_history",
                variant,
                kind,
            ]),
            posting_key.clone(),
            inventory_value.clone(),
        )];
        let mut current = vec![(
            string_parts(&[
                "owner_inventory",
                project,
                mission,
                "current_at_cut",
                variant,
                kind,
            ]),
            posting_key.clone(),
            inventory_value.clone(),
        )];
        if variant == "root" && kind == "capture" {
            let descriptor = inventory_metadata
                .get("capture_descriptor")
                .and_then(Value::as_object)
                .ok_or("root Capture requires its exact descriptor")?;
            let epoch = document
                .get("executive_epoch_id")
                .ok_or("Capture epoch selector is absent")?;
            let capture_kind = document
                .get("capture_kind")
                .and_then(Value::as_str)
                .filter(|kind| matches!(*kind, "assignment" | "output"))
                .ok_or("Capture kind selector is invalid")?;
            let (epoch_tag, epoch_text) = if epoch.is_null() {
                ("none", "")
            } else {
                ("epoch", text(epoch, "Capture epoch")?)
            };
            if descriptor.get("id").and_then(Value::as_str) != Some(handle.as_str())
                || descriptor.get("origin_epoch_id") != Some(epoch)
                || descriptor.get("capture_kind").and_then(Value::as_str) != Some(capture_kind)
            {
                return Err("Capture selectors differ from its committed descriptor".into());
            }
            current.push((
                string_parts(&[
                    "capture_epoch_kind",
                    project,
                    mission,
                    "current_at_cut",
                    "root",
                    "capture",
                    epoch_tag,
                    epoch_text,
                    capture_kind,
                ]),
                posting_key.clone(),
                common_value.clone(),
            ));
        }
        if variant == presence_variant {
            for name in presence_names {
                if document.get(*name).is_some_and(truthy) {
                    current.push((
                        string_parts(&["current_field_presence", project, mission, kind, name]),
                        string_parts(&[kind, identity]),
                        common_value.clone(),
                    ));
                }
            }
        }
        let mut immutable: Map<String, Value> = source
            .iter()
            .filter(|(name, _)| !matches!(name.as_str(), "document" | "fields"))
            .map(|(name, value)| (name.clone(), value.clone()))
            .collect();
        immutable.insert("variant".into(), Value::String(variant.clone()));
        groups.push(SourceGroup {
            owner: string_parts(&[project, mission, variant, kind, identity]),
            revision: source["revision"].clone(),
            source: Value::Object(immutable),
            fields,
            ordinary_retained: retained,
            ordinary_current: current,
        });
    }
    Ok(groups)
}
