//! Test-only typed model for the native index experiment, not a scientific
//! authority or a claim that this physical representation is the old profile.
use serde::{Deserialize, Serialize};
use serde_json::{Map, Number, Value, json};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};
use std::str::FromStr;
use std::sync::Arc;

// A standalone natural key consumes 2*digits+2 bytes. Tie token defense to the
// actual finite key envelope, not the old 4096-digit prototype guard, which
// rejected query-only fences still admitted by CPython's default 4300-digit
// strict JSON parser. Store counters retain their owning Store constraints.
const MAX_INTEGER_DIGITS: usize = crate::pages::MAX_KEY_BYTES / 2 - 1;

#[cfg(test)]
mod key_envelope_tests {
    use super::*;

    #[test]
    fn prior_page_tuples_and_flattening_fit_the_derived_envelope() {
        let integer: Value = serde_json::from_str(&"9".repeat(4000)).unwrap();
        let tuples = [vec![json!("p".repeat(4000))], vec![integer],
            vec![json!("a\0𐐀".repeat(250)), json!(19)]];
        for tuple in &tuples {
            let bytes = serde_json::to_vec(tuple).unwrap();
            assert!(bytes.len() <= 4096);
            let encoded = encode_key(tuple).unwrap();
            assert!(encoded.len() <= 2 * (bytes.len() - 1));
            assert_eq!(decode_key(&encoded).unwrap(), *tuple);
        }
        let flattened = [tuples[0].clone(), tuples[1].clone()].concat();
        assert!(encode_key(&flattened).unwrap().len() <= crate::pages::MAX_KEY_BYTES);
    }

    #[test]
    fn query_only_integer_fences_cover_existing_default_json_parser() {
        for digits in [4097, 4300] {
            let number: Value = serde_json::from_str(&"9".repeat(digits)).unwrap();
            let encoded = encode_search_bound(&[json!("context"), json!("id"), number.clone()]).unwrap();
            assert!(encoded.len() < crate::pages::MAX_KEY_BYTES);
            assert_eq!(decode_key(&encoded).unwrap()[2], number);
            let negative: Value = serde_json::from_str(&format!("-{}", "9".repeat(digits))).unwrap();
            let fence = encode_search_bound(&[json!("context"), json!("id"), negative.clone()]).unwrap();
            assert!(fence < encode_key(&[json!("context"), json!("id"), json!(0)]).unwrap());
            assert!(encode_key(&[negative]).is_err());
        }
    }
}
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
const QUALIFICATION_KEYS: &[&str] = &[
    "project_id",
    "mission_id",
    "kind",
    "identity",
    "revision",
    "payload_digest",
    "origin_commit",
    "source_origin_commit",
    "selected_at_commit",
    "retired_at_commit",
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
        if part.is_string() {
            continue;
        }
        if let Value::Number(number) = part {
            let token = number.to_string();
            if let Some(magnitude) = token.strip_prefix('-') {
                if magnitude.is_empty()
                    || magnitude.len() > MAX_INTEGER_DIGITS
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
            self.fold_scalar(scalar, |folded| result.push(folded));
        }
        result
    }

    /// The same scalar-local mapping for whole-field and streaming preparation.
    /// A mapping may expand or delete a scalar; offsets count emitted scalars.
    pub fn fold_scalar(&self, scalar: char, mut emit: impl FnMut(char)) {
        if let Some(folded) = self.mappings.get(&scalar) {
            folded.chars().for_each(emit);
        } else {
            emit(scalar);
        }
    }

    /// Fallible streaming consumer so cancellation interrupts even one unusually
    /// large admitted replacement rather than walking its remaining scalars.
    pub fn try_fold_scalar<E>(
        &self,
        scalar: char,
        mut emit: impl FnMut(char) -> Result<(), E>,
    ) -> Result<(), E> {
        if let Some(folded) = self.mappings.get(&scalar) {
            for folded in folded.chars() {
                emit(folded)?;
            }
        } else {
            emit(scalar)?;
        }
        Ok(())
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

/// Qualified selectors and ordinary postings only. Field content is prepared
/// through bounded binary chunks; no empty placeholder fields stand in for it.
#[derive(Clone, Debug, PartialEq)]
pub struct SourceGroupHeader {
    pub owner: Vec<Value>,
    pub revision: Value,
    pub source: Value,
    pub ordinary_retained: Vec<OrdinaryEntry>,
    pub ordinary_current: Vec<OrdinaryEntry>,
}

impl SourceGroupHeader {
    fn with_fields(self, fields: BTreeMap<String, Arc<FieldFacts>>) -> SourceGroup {
        SourceGroup {
            owner: self.owner,
            revision: self.revision,
            source: self.source,
            fields,
            ordinary_retained: self.ordinary_retained,
            ordinary_current: self.ordinary_current,
        }
    }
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

/// Metadata-only transport from the authenticated Core source owner. The closed
/// selectors describe previously authenticated source bytes; accepting them here
/// does NOT confer scientific authority or authenticate their truthfulness.
///
/// `qualification` carries exactly the ten original qualification fields;
/// `variants` is a sorted unique root/delegated array; `presence` contains exactly
/// the kind's existing known-presence booleans, derived using Python JSON
/// truthiness. `capture` is null except a sole root Capture, for which it carries
/// id/epoch/kind selectors and an authenticated descriptor reference. Descriptor
/// bytes MUST be authenticated before admission and hydrated before public output.
/// The four field names are fixed by the projection contract and travel separately
/// as bounded chunks. No fields or document placeholders are synthesized here.
pub fn source_group_headers(value: &Value) -> Result<Vec<SourceGroupHeader>, String> {
    source_group_headers_inner(value, false)
}

/// Validate the ordinary streaming input before preparing any field. The only
/// incomplete physical value allowed here is a root Capture descriptor, which
/// MUST be null: its real authenticated reference is produced later from owned
/// raw content. This returns no prepared record or admission receipt.
pub fn validate_source_header_input(value: &Value) -> Result<(), String> {
    source_group_headers_inner(value, true).map(|_| ())
}

fn source_group_headers_inner(
    value: &Value,
    pending_descriptor: bool,
) -> Result<Vec<SourceGroupHeader>, String> {
    let header = object(value, "source group header")?;
    exact(
        header,
        &["qualification", "variants", "presence", "capture"],
        "source group header",
    )?;
    let source = object(&header["qualification"], "source qualification")?;
    exact(source, QUALIFICATION_KEYS, "source qualification")?;
    validate_qualification(source)?;
    let kind = text(&source["kind"], "source kind")?;
    let variants = header["variants"]
        .as_array()
        .ok_or("source variants must be an array")?
        .iter()
        .map(|value| text(value, "source variant"))
        .collect::<Result<Vec<_>, _>>()?;
    validate_variants(kind, &variants)?;
    let raw_presence = object(&header["presence"], "source presence selectors")?;
    exact(
        raw_presence,
        presence_names(kind),
        "source presence selectors",
    )?;
    let presence = presence_names(kind)
        .iter()
        .map(|name| {
            Ok((
                *name,
                raw_presence[*name]
                    .as_bool()
                    .ok_or("source presence selector must be boolean")?,
            ))
        })
        .collect::<Result<BTreeMap<_, _>, String>>()?;
    let mut inventory_metadata = Map::new();
    let capture = if kind == "capture" && variants.contains(&"root") {
        if variants != ["root"] {
            return Err("root Capture requires its sole projection".into());
        }
        let capture = object(&header["capture"], "Capture selectors")?;
        exact(
            capture,
            &["id", "origin_epoch_id", "capture_kind", "descriptor"],
            "Capture selectors",
        )?;
        let handle = format!("capture:{}", text(&source["identity"], "source identity")?);
        if text(&capture["id"], "Capture id")? != handle {
            return Err("Capture selector identity differs from its source".into());
        }
        let epoch = &capture["origin_epoch_id"];
        validate_capture_epoch(epoch)?;
        let capture_kind = capture["capture_kind"]
            .as_str()
            .filter(|kind| matches!(*kind, "assignment" | "output"))
            .ok_or("Capture kind selector is invalid")?;
        if pending_descriptor {
            if !capture["descriptor"].is_null() {
                return Err("input Capture descriptor must come from owned content bytes".into());
            }
        } else {
            validate_descriptor_reference(&capture["descriptor"])?;
        }
        inventory_metadata.insert("capture_descriptor".into(), capture["descriptor"].clone());
        Some((epoch, capture_kind))
    } else {
        if !header["capture"].is_null() {
            return Err("Capture selectors are outside the source projection".into());
        }
        None
    };
    derive_source_headers(source, &variants, &presence, capture, &inventory_metadata)
}

pub fn source_groups_prepared<'source>(
    value: &'source Value,
    prepared: &mut FieldPreparation<'source, '_>,
) -> Result<Vec<SourceGroup>, String> {
    let source = object(value, "SourceProjection")?;
    exact(source, SOURCE_KEYS, "SourceProjection")?;
    validate_qualification(source)?;
    let kind = text(&source["kind"], "source kind")?;
    let document = object(&source["document"], "source document")?;
    let projections = object(&source["fields"], "source fields")?;
    let variants: Vec<&str> = projections.keys().map(String::as_str).collect();
    validate_variants(kind, &variants)?;
    for fields in projections.values() {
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
    let presence = presence_names(kind)
        .iter()
        .map(|name| (*name, document.get(*name).is_some_and(truthy)))
        .collect::<BTreeMap<_, _>>();
    let capture = if kind == "capture" && variants.contains(&"root") {
        let descriptor = inventory_metadata
            .get("capture_descriptor")
            .and_then(Value::as_object)
            .ok_or("root Capture requires its exact descriptor")?;
        let identity = text(&source["identity"], "source identity")?;
        let handle = format!("capture:{identity}");
        let epoch = document
            .get("executive_epoch_id")
            .ok_or("Capture epoch selector is absent")?;
        let capture_kind = document
            .get("capture_kind")
            .and_then(Value::as_str)
            .filter(|kind| matches!(*kind, "assignment" | "output"))
            .ok_or("Capture kind selector is invalid")?;
        validate_capture_epoch(epoch)?;
        if descriptor.get("id").and_then(Value::as_str) != Some(handle.as_str())
            || descriptor.get("origin_epoch_id") != Some(epoch)
            || descriptor.get("capture_kind").and_then(Value::as_str) != Some(capture_kind)
        {
            return Err("Capture selectors differ from its committed descriptor".into());
        }
        Some((epoch, capture_kind))
    } else {
        None
    };
    let headers = derive_source_headers(source, &variants, &presence, capture, inventory_metadata)?;
    let mut groups = Vec::new();
    for (header, (_, projected)) in headers.into_iter().zip(projections.iter()) {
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
        groups.push(header.with_fields(fields));
    }
    Ok(groups)
}

fn validate_qualification(source: &Map<String, Value>) -> Result<(), String> {
    // Full-source and metadata-only callers check their own closed outer shape.
    // This is the ONE qualification validator used by both representations.
    if QUALIFICATION_KEYS
        .iter()
        .any(|key| !source.contains_key(*key))
    {
        return Err("source qualification is incomplete".into());
    }
    for (key, label) in [
        ("project_id", "project"),
        ("mission_id", "Mission"),
        ("kind", "source kind"),
        ("identity", "source identity"),
    ] {
        text(&source[key], label)?;
    }
    digits(&source["revision"])?;
    let origin = digits(&source["origin_commit"])?;
    if !digest_shape(text(&source["payload_digest"], "payload digest")?) {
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
    Ok(())
}

fn validate_variants(kind: &str, variants: &[&str]) -> Result<(), String> {
    if variants.is_empty() {
        return Err("source must have an authorized projection".into());
    }
    for (index, variant) in variants.iter().enumerate() {
        if index > 0 && variants[index - 1] >= *variant {
            return Err("source variants must be strictly ordered and unique".into());
        }
        let kinds = match *variant {
            "root" => ROOT_KINDS,
            "delegated" => DELEGATED_KINDS,
            _ => return Err("unknown source projection variant".into()),
        };
        if !kinds.contains(&kind) {
            return Err("source kind is outside projection variant".into());
        }
    }
    Ok(())
}

fn presence_names(kind: &str) -> &'static [&'static str] {
    match kind {
        "candidate" => &["obligations", "gaps", "objections", "circularity_risks"],
        "context" => &["known_omissions"],
        _ => &[],
    }
}

fn validate_capture_epoch(epoch: &Value) -> Result<(), String> {
    if !epoch.is_null() {
        text(epoch, "Capture epoch")?;
    }
    Ok(())
}

/// Shape validation only for the native_blocks JsonValueRef physical codec.
/// The block owner must authenticate the tree and canonical descriptor bytes,
/// including their selector agreement, before using the resulting header.
fn validate_descriptor_reference(value: &Value) -> Result<(), String> {
    let reference = object(value, "Capture descriptor reference")?;
    exact(
        reference,
        &["type", "utf8_bytes", "sha256", "tree"],
        "Capture descriptor reference",
    )?;
    if reference["type"].as_str() != Some("json-value-v2") {
        return Err("Capture descriptor reference has an unknown codec".into());
    }
    let bytes = reference["utf8_bytes"]
        .as_u64()
        .filter(|value| *value > 0)
        .ok_or("Capture descriptor byte length must be a positive physical u64")?;
    if !reference["sha256"].as_str().is_some_and(digest_shape) {
        return Err("Capture descriptor digest is not lowercase SHA-256".into());
    }
    let tree = object(&reference["tree"], "Capture descriptor tree")?;
    exact(
        tree,
        &["digest", "height", "count", "first", "last"],
        "Capture descriptor tree",
    )?;
    if !tree["digest"].as_str().is_some_and(digest_shape) {
        return Err("Capture descriptor tree digest is not lowercase SHA-256".into());
    }
    tree["height"]
        .as_u64()
        .filter(|value| *value <= 32)
        .ok_or("Capture descriptor tree height exceeds its physical codec")?;
    let count = tree["count"]
        .as_u64()
        .filter(|value| *value > 0 && *value <= bytes)
        .ok_or("Capture descriptor tree count is inconsistent with its bytes")?;
    let offset = |name: &str| -> Result<u64, String> {
        let values = tree[name]
            .as_array()
            .filter(|values| values.len() == 8)
            .ok_or("Capture descriptor tree key must contain eight bytes")?;
        let mut key = [0u8; 8];
        for (byte, value) in key.iter_mut().zip(values) {
            *byte = value
                .as_u64()
                .and_then(|value| u8::try_from(value).ok())
                .ok_or("Capture descriptor tree key contains a non-byte")?;
        }
        Ok(u64::from_be_bytes(key))
    };
    let first = offset("first")?;
    let last = offset("last")?;
    if first != 0 || last >= bytes || (count == 1) != (last == 0) {
        return Err("Capture descriptor tree offset bounds are inconsistent".into());
    }
    Ok(())
}

/// Shared ordinary-posting derivation after representation-specific checks.
/// This function never prepares field content or interprets descriptor bytes.
fn derive_source_headers(
    source: &Map<String, Value>,
    variants: &[&str],
    presence: &BTreeMap<&str, bool>,
    capture: Option<(&Value, &str)>,
    inventory_metadata: &Map<String, Value>,
) -> Result<Vec<SourceGroupHeader>, String> {
    let project = text(&source["project_id"], "project")?;
    let mission = text(&source["mission_id"], "Mission")?;
    let kind = text(&source["kind"], "source kind")?;
    let identity = text(&source["identity"], "source identity")?;
    let revision = digits(&source["revision"])?;
    let payload_digest = text(&source["payload_digest"], "payload digest")?;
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
    let presence_variant = if variants.contains(&"root") {
        "root"
    } else {
        *variants.first().ok_or("missing projection")?
    };
    let mut groups = Vec::new();
    for &variant in variants {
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
            let (epoch, capture_kind) = capture.ok_or("root Capture selectors are absent")?;
            let (epoch_tag, epoch_text) = if epoch.is_null() {
                ("none", "")
            } else {
                ("epoch", text(epoch, "Capture epoch")?)
            };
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
            for name in presence_names(kind) {
                if presence.get(name).copied().unwrap_or(false) {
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
            .filter(|(name, _)| QUALIFICATION_KEYS.contains(&name.as_str()))
            .map(|(name, value)| (name.clone(), value.clone()))
            .collect();
        immutable.insert(
            "inventory_metadata".into(),
            Value::Object(inventory_metadata.clone()),
        );
        immutable.insert("variant".into(), Value::String(variant.into()));
        groups.push(SourceGroupHeader {
            owner: string_parts(&[project, mission, variant, kind, identity]),
            revision: source["revision"].clone(),
            source: Value::Object(immutable),
            ordinary_retained: retained,
            ordinary_current: current,
        });
    }
    Ok(groups)
}

#[cfg(test)]
mod header_tests {
    use super::*;

    fn folder() -> Folder {
        Folder::from_config(json!({"unicode_version":"fixture", "mappings":[[65,"a"],[223,"ss"]]}))
            .unwrap()
    }

    fn source(kind: &str, variants: &[&str], document: Value) -> Value {
        let fields: Map<String, Value> = variants
            .iter()
            .map(|variant| {
                (
                    (*variant).into(),
                    json!({"id":"Identity", "title":"Aß", "content":"Body", "relationships":""}),
                )
            })
            .collect();
        json!({
            "project_id":"p", "mission_id":"m", "kind":kind, "identity":"i",
            "revision":4, "payload_digest":"a".repeat(64), "origin_commit":10,
            "source_origin_commit":8, "selected_at_commit":12, "retired_at_commit":null,
            "document":document, "fields":fields, "inventory_metadata":{}
        })
    }

    fn input(source: &Value) -> Value {
        let qualification: Map<String, Value> = QUALIFICATION_KEYS
            .iter()
            .map(|name| ((*name).into(), source[*name].clone()))
            .collect();
        let kind = source["kind"].as_str().unwrap();
        let presence: Map<String, Value> = presence_names(kind)
            .iter()
            .map(|name| {
                (
                    (*name).into(),
                    Value::Bool(source["document"].get(*name).is_some_and(truthy)),
                )
            })
            .collect();
        let variants: Vec<&str> = source["fields"]
            .as_object()
            .unwrap()
            .keys()
            .map(String::as_str)
            .collect();
        json!({"qualification":qualification,"variants":variants,"presence":presence,"capture":null})
    }

    fn header(group: SourceGroup) -> SourceGroupHeader {
        SourceGroupHeader {
            owner: group.owner,
            revision: group.revision,
            source: group.source,
            ordinary_retained: group.ordinary_retained,
            ordinary_current: group.ordinary_current,
        }
    }

    fn descriptor_reference() -> Value {
        json!({"type":"json-value-v2", "utf8_bytes":64, "sha256":"b".repeat(64),
            "tree":{"digest":"c".repeat(64),"height":0,"count":2,
                "first":[0,0,0,0,0,0,0,0],"last":[0,0,0,0,0,0,0,32]}})
    }

    #[test]
    fn metadata_headers_match_full_source_for_every_noncapture_projection() {
        let folder = folder();
        for kind in ROOT_KINDS
            .iter()
            .chain(DELEGATED_KINDS)
            .copied()
            .collect::<BTreeSet<_>>()
        {
            let mut variants = Vec::new();
            if DELEGATED_KINDS.contains(&kind) {
                variants.push("delegated");
            }
            if ROOT_KINDS.contains(&kind) && kind != "capture" {
                variants.push("root");
            }
            let source = source(
                kind,
                &variants,
                json!({
                    "obligations":["proof"], "gaps":[], "objections":{}, "circularity_risks":true,
                    "known_omissions":["source"], "unrelated":"not a selector"
                }),
            );
            let expected: Vec<_> = source_groups(&source, &folder)
                .unwrap()
                .into_iter()
                .map(header)
                .collect();
            let actual = source_group_headers(&input(&source)).unwrap();
            assert_eq!(actual, expected, "{kind}");
            assert!(
                actual
                    .iter()
                    .all(|group| group.source.get("document").is_none()
                        && group.source.get("fields").is_none())
            );
        }
    }

    #[test]
    fn presence_uses_python_truthiness_and_root_preference_without_field_work() {
        let folder = folder();
        let values = vec![
            Value::Null,
            json!(false),
            json!(true),
            json!(0),
            json!(-2),
            json!(""),
            json!("0"),
            json!([]),
            json!([false]),
            json!({}),
            json!({"x":null}),
            serde_json::from_str("1e-999").unwrap(),
        ];
        for value in values {
            let source = source(
                "candidate",
                &["delegated", "root"],
                json!({"obligations":value}),
            );
            let expected: Vec<_> = source_groups(&source, &folder)
                .unwrap()
                .into_iter()
                .map(header)
                .collect();
            let actual = source_group_headers(&input(&source)).unwrap();
            assert_eq!(actual, expected);
            assert_eq!(actual[0].ordinary_current.len(), 1);
            assert_eq!(
                actual[1].ordinary_current.len(),
                1 + usize::from(truthy(&source["document"]["obligations"]))
            );
        }
    }

    #[test]
    fn exact_scientific_integer_tokens_are_not_narrowed_to_physical_ids() {
        let mut source = source(
            "context",
            &["delegated", "root"],
            json!({"known_omissions":true}),
        );
        let large: Value =
            serde_json::from_str("12345678901234567890123456789012345678901234567890").unwrap();
        for name in [
            "revision",
            "origin_commit",
            "source_origin_commit",
            "selected_at_commit",
            "retired_at_commit",
        ] {
            source[name] = large.clone();
        }
        let actual = source_group_headers(&input(&source)).unwrap();
        let expected: Vec<_> = source_groups(&source, &folder())
            .unwrap()
            .into_iter()
            .map(header)
            .collect();
        assert_eq!(actual, expected);
        assert_eq!(actual[0].revision, large);
        for invalid in [json!(true), json!(-1), json!(1.5), json!("4")] {
            let mut bad = source.clone();
            bad["revision"] = invalid;
            assert!(source_groups(&bad, &folder()).is_err());
            assert!(source_group_headers(&input(&bad)).is_err());
        }
    }

    #[test]
    fn metadata_header_shapes_and_variant_scope_are_closed() {
        let good = input(&source("candidate", &["delegated", "root"], json!({})));
        let mut invalid = Vec::new();
        let mut changed = good.clone();
        changed["extra"] = json!(1);
        invalid.push(changed);
        let mut changed = good.clone();
        changed["qualification"]["document"] = json!({});
        invalid.push(changed);
        let mut changed = good.clone();
        changed["qualification"]
            .as_object_mut()
            .unwrap()
            .remove("revision");
        invalid.push(changed);
        let mut changed = good.clone();
        changed["presence"]["obligations"] = json!([]);
        invalid.push(changed);
        let mut changed = good.clone();
        changed["presence"]["unknown"] = json!(false);
        invalid.push(changed);
        let mut changed = good.clone();
        changed["presence"].as_object_mut().unwrap().remove("gaps");
        invalid.push(changed);
        let mut changed = good.clone();
        changed["capture"] = json!({});
        invalid.push(changed);
        for variants in [
            json!([]),
            json!(["root", "delegated"]),
            json!(["root", "root"]),
            json!(["other"]),
            json!([1]),
        ] {
            let mut changed = good.clone();
            changed["variants"] = variants;
            invalid.push(changed);
        }
        for changed in invalid {
            assert!(source_group_headers(&changed).is_err(), "{changed}");
        }
        let wrong_scope = input(&source("mission", &["delegated"], json!({})));
        assert!(source_group_headers(&wrong_scope).is_err());
        let mut backwards = good.clone();
        backwards["qualification"]["source_origin_commit"] = json!(11);
        assert!(source_group_headers(&backwards).is_err());
        let mut backwards = good.clone();
        backwards["qualification"]["selected_at_commit"] = json!(9);
        assert!(source_group_headers(&backwards).is_err());
    }

    #[test]
    fn capture_header_preserves_reference_until_authenticated_public_hydration() {
        for epoch in [Value::Null, json!("epoch")] {
            for capture_kind in ["assignment", "output"] {
                let descriptor = json!({"id":"capture:i","origin_epoch_id":epoch,"capture_kind":capture_kind,
                    "nested":{"body":"Exact Unfolded ß"}});
                let mut source = source(
                    "capture",
                    &["root"],
                    json!({"executive_epoch_id":epoch,"capture_kind":capture_kind}),
                );
                source["inventory_metadata"] = json!({"capture_descriptor":descriptor});
                let expected: Vec<_> = source_groups(&source, &folder())
                    .unwrap()
                    .into_iter()
                    .map(header)
                    .collect();
                let reference = descriptor_reference();
                let mut request = input(&source);
                request["capture"] = json!({"id":"capture:i","origin_epoch_id":epoch,"capture_kind":capture_kind,"descriptor":reference});
                let mut actual = source_group_headers(&request).unwrap();
                assert_eq!(
                    actual[0].source["inventory_metadata"]["capture_descriptor"],
                    reference
                );
                assert_eq!(
                    actual[0].ordinary_retained[0].2["metadata"]["reference"]["revision"],
                    json!(0)
                );
                assert_eq!(actual[0].revision, json!(4));
                // The adapter's public hydration substitutes the authenticated
                // value at these exact typed locations, not arbitrary JSON keys.
                for group in &mut actual {
                    group.source["inventory_metadata"]["capture_descriptor"] = descriptor.clone();
                    for (_, _, posting) in group
                        .ordinary_retained
                        .iter_mut()
                        .chain(&mut group.ordinary_current)
                    {
                        if posting["metadata"].get("capture_descriptor").is_some() {
                            posting["metadata"]["capture_descriptor"] = descriptor.clone();
                        }
                    }
                }
                assert_eq!(actual, expected);
                let mut bad = request.clone();
                bad["capture"]["descriptor"] = descriptor;
                assert!(source_group_headers(&bad).is_err());
                let mut bad = request.clone();
                bad["capture"]["id"] = json!("capture:other");
                assert!(source_group_headers(&bad).is_err());
                let mut bad = request.clone();
                bad["capture"]["origin_epoch_id"] = json!(false);
                assert!(source_group_headers(&bad).is_err());
                let mut bad = request.clone();
                bad["capture"]["capture_kind"] = json!("other");
                assert!(source_group_headers(&bad).is_err());
                let mut bad = request.clone();
                bad["variants"] = json!(["delegated", "root"]);
                assert!(source_group_headers(&bad).is_err());
                let mut bad = request.clone();
                bad["capture"] = Value::Null;
                assert!(source_group_headers(&bad).is_err());
            }
        }
    }

    #[test]
    fn descriptor_references_are_closed_bounded_physical_metadata() {
        let good = descriptor_reference();
        validate_descriptor_reference(&good).unwrap();
        let mut single = good.clone();
        single["tree"]["count"] = json!(1);
        single["tree"]["last"] = json!([0, 0, 0, 0, 0, 0, 0, 0]);
        validate_descriptor_reference(&single).unwrap();
        for (path, value) in [
            (vec!["type"], json!("other")),
            (vec!["extra"], json!(0)),
            (vec!["tree"], Value::Null),
            (vec!["utf8_bytes"], json!(0)),
            (vec!["utf8_bytes"], json!(-1)),
            (vec!["utf8_bytes"], json!(true)),
            (vec!["sha256"], json!("B".repeat(64))),
            (vec!["tree", "digest"], json!("not-a-digest")),
            (vec!["tree", "height"], json!(33)),
            (vec!["tree", "height"], json!(1.5)),
            (vec!["tree", "count"], json!(0)),
            (vec!["tree", "count"], json!(65)),
            (vec!["tree", "count"], json!(1)),
            (vec!["tree", "first"], json!([0, 0, 0, 0, 0, 0, 0, 1])),
            (vec!["tree", "last"], json!([0, 0, 0, 0, 0, 0, 0, 64])),
            (vec!["tree", "last"], json!([0, 0, 0, 0, 0, 0, 0, 0])),
            (vec!["tree", "last"], json!([0, 0, 0, 0, 0, 0, 0, 256])),
            (vec!["tree", "last"], json!([0, 0, 0, 0, 0, 0, 0, true])),
            (vec!["tree", "last"], json!([0, 0, 0, 0, 0, 0, 0])),
            (vec!["tree", "unexpected"], json!(0)),
        ] {
            let mut bad = good.clone();
            let mut selected = &mut bad;
            for name in path {
                selected = &mut selected[name];
            }
            *selected = value;
            assert!(validate_descriptor_reference(&bad).is_err(), "{bad}");
        }
    }
}
