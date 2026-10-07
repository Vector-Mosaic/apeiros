//! Bounded immutable content consumers shared by ordinary saves and bulk import.
//! The outer Store transaction owns visibility; this module never commits.
use super::*;
use crate::{native_blocks as blocks, native_fields as fields};
use std::io::Write;

impl blocks::BlockIo for View<'_> {
    fn read_block(&mut self, digest: &str) -> Result<Vec<u8>> {
        let (raw, _) = self.blob_limited(digest, blocks::BLOCK_BYTES)?;
        if raw.len() > blocks::BLOCK_BYTES {
            return Err("content block exceeds physical envelope".into());
        }
        Ok(raw)
    }
    fn write_block(&mut self, raw: &[u8]) -> Result<String> {
        if raw.len() > blocks::BLOCK_BYTES {
            return Err("content block exceeds physical envelope".into());
        }
        self.prepare_blob(raw)
    }
}

struct JsonSink<'a, 'b> {
    view: &'a mut View<'b>,
    builder: blocks::JsonBuilder,
    pending: Vec<u8>,
    offset: u64,
    failure: Option<String>,
}
impl Write for JsonSink<'_, '_> {
    fn write(&mut self, mut bytes: &[u8]) -> std::io::Result<usize> {
        let length = bytes.len();
        while !bytes.is_empty() {
            let take = bytes.len().min(blocks::CHUNK_BYTES - self.pending.len());
            self.pending.extend_from_slice(&bytes[..take]);
            bytes = &bytes[take..];
            if self.pending.len() == blocks::CHUNK_BYTES {
                if let Err(error) = self.builder.append(self.view, self.offset, &self.pending) {
                    self.failure = Some(error.clone());
                    return Err(std::io::Error::other(error));
                }
                self.offset += self.pending.len() as u64;
                self.pending.clear();
            }
        }
        Ok(length)
    }
    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}
pub(super) fn prepare_json(view: &mut View<'_>, value: &Value) -> Result<blocks::JsonValueRef> {
    let mut sink = JsonSink {
        view,
        builder: blocks::JsonBuilder::default(),
        pending: Vec::with_capacity(blocks::CHUNK_BYTES),
        offset: 0,
        failure: None,
    };
    if let Err(error) = serde_json::to_writer(&mut sink, value) {
        return Err(sink.failure.unwrap_or_else(|| error.to_string()));
    }
    if !sink.pending.is_empty() {
        sink.builder.append(sink.view, sink.offset, &sink.pending)?;
    }
    sink.builder.finish(sink.view)
}
pub(super) fn prepare_field(view: &mut View<'_>, facts: &model::FieldFacts) -> Result<FieldBlock> {
    // Small legacy fixture input may already own FieldFacts. Its on-disk form is
    // nevertheless exactly the same chunk/directory representation as bulk.
    let mut text = fields::TextBuilder::default();
    let mut byte = 0usize;
    let mut scalar = 0u64;
    while byte < facts.text.len() {
        let mut end = (byte + blocks::CHUNK_BYTES).min(facts.text.len());
        while !facts.text.is_char_boundary(end) {
            end -= 1;
        }
        let part = &facts.text[byte..end];
        text.append(view, scalar, byte as u64, part)?;
        scalar += part.chars().count() as u64;
        byte = end;
    }
    let mut grams = fields::GramBuilder::default();
    // BTreeMap scalar order matches the escaped UTF-8 key order. Merge short
    // presence and trigram keys rather than emitting the two lanes out of order.
    let mut short = facts.short_grams.iter().peekable();
    let mut positions = facts.positions.iter().peekable();
    while short.peek().is_some() || positions.peek().is_some() {
        if short.peek().is_some_and(|s| {
            positions
                .peek()
                .is_none_or(|(g, _)| s.as_str() <= g.as_str())
        }) {
            grams.push(view, short.next().unwrap(), 0)?;
        } else {
            let (gram, offsets) = positions.next().unwrap();
            for offset in offsets {
                grams.push(view, gram, *offset)?;
            }
        }
    }
    fields::assemble(text.finish(view)?, grams.finish(view)?)
}
fn descriptor(value: &Value, posting: bool) -> Result<Option<blocks::JsonValueRef>> {
    let path = if posting {
        "/metadata/capture_descriptor"
    } else {
        "/inventory_metadata/capture_descriptor"
    };
    value.pointer(path).map(|v| decode(&encode(v)?)).transpose()
}
pub(super) fn source_edges(source: &SourceBlock) -> Result<Vec<String>> {
    let mut edges = source.fields.values().cloned().collect::<Vec<_>>();
    if let Some(reference) = descriptor(&source.metadata, false)? {
        reference.check()?;
        edges.push(reference.tree.digest);
    }
    Ok(edges)
}
pub(super) fn edges(raw: &[u8]) -> Result<Vec<String>> {
    if let Some(edges) = blocks::child_digests(raw)? {
        return Ok(edges);
    }
    let value = crate::strict_json::value(raw)?;
    match value.get("type").and_then(Value::as_str) {
        Some("source-v2") => source_edges(&SourceBlock::from_bytes(raw)?),
        Some("field-v2") => {
            let field: FieldBlock = decode(raw)?;
            field.check()?;
            Ok([field.text, field.grams]
                .into_iter()
                .flatten()
                .map(|r| r.digest)
                .collect())
        }
        _ => Err("unknown immutable content block kind".into()),
    }
}
pub(super) fn physical_source(view: &mut View<'_>, mut source: SourceBlock) -> Result<SourceBlock> {
    if let Some(value) = source
        .metadata
        .pointer("/inventory_metadata/capture_descriptor")
        .cloned()
    {
        let reference =
            serde_json::to_value(prepare_json(view, &value)?).map_err(|e| e.to_string())?;
        source.metadata["inventory_metadata"]["capture_descriptor"] = reference.clone();
        for (_, _, posting) in source
            .ordinary_current
            .iter_mut()
            .chain(&mut source.ordinary_retained)
        {
            if posting.pointer("/metadata/capture_descriptor").is_some() {
                posting["metadata"]["capture_descriptor"] = reference.clone();
            }
        }
    }
    Ok(source)
}
impl View<'_> {
    /// Receipt provenance is the caller's protected runtime custody, never a
    /// JSON request claim. This method checks its exact descriptor/selector reuse
    /// binding and admits the bounded immutable source without rescanning it.
    pub(super) fn prepare_source_headers_checked(
        &mut self,
        header: &Value,
        fields_by_variant: BTreeMap<String, BTreeMap<String, String>>,
        receipt: Option<&crate::native_json::CaptureReceipt>,
    ) -> Result<Vec<(Vec<Value>, Arc<Prepared>)>> {
        let groups = model::source_group_headers(header)?;
        if fields_by_variant
            .keys()
            .map(String::as_str)
            .collect::<BTreeSet<_>>()
            != groups
                .iter()
                .map(|g| g.owner[2].as_str().unwrap())
                .collect()
        {
            return Err("prepared source variants differ".into());
        }
        for fields in fields_by_variant.values() {
            if fields.keys().map(String::as_str).collect::<BTreeSet<_>>()
                != ["id", "title", "content", "relationships"]
                    .into_iter()
                    .collect()
            {
                return Err("prepared source field selectors differ".into());
            }
            for digest in fields.values() {
                let (raw, _) = self.blob(digest)?;
                let field: FieldBlock = decode(&raw)?;
                field.check()?;
            }
        }
        if !header["capture"].is_null() {
            let reference: blocks::JsonValueRef =
                decode(&encode(&header["capture"]["descriptor"])?)?;
            let expected = json!({"id":header["capture"]["id"],"origin_epoch_id":header["capture"]["origin_epoch_id"],"capture_kind":header["capture"]["capture_kind"]});
            receipt.ok_or("Capture admission has no owned validation receipt")?.check(&reference, &expected)?;
        } else if receipt.is_some() {
            return Err("non-Capture admission has an unexpected validation receipt".into());
        }
        let mut result = Vec::new();
        for group in groups {
            let fields = fields_by_variant
                .get(group.owner[2].as_str().unwrap())
                .unwrap()
                .clone();
            let source = Arc::new(SourceBlock {
                r#type: "source-v2".into(),
                metadata: group.source,
                fields,
                ordinary_retained: group.ordinary_retained,
                ordinary_current: group.ordinary_current,
            });
            let digest = self.prepare_blob(&encode(source.as_ref())?)?;
            let mut identity = group.owner;
            identity.push(group.revision);
            result.push((identity, Arc::new(Prepared { digest, source })));
        }
        Ok(result)
    }
}

/// A small ordinary/qualified metadata envelope with one potentially large
/// Capture value. Only its exact typed location is recognized as a reference.
struct Rendered {
    prefix: Vec<u8>,
    reference: Option<blocks::JsonValueRef>,
    suffix: Vec<u8>,
}
impl Rendered {
    fn new(value: &Value, posting: bool) -> Result<Self> {
        let reference = descriptor(value, posting)?;
        if reference.is_none() {
            return Ok(Self {
                prefix: encode(value)?,
                reference: None,
                suffix: Vec::new(),
            });
        }
        fn put(before: &mut Vec<u8>, after: &mut Vec<u8>, found: bool, raw: &[u8]) {
            if found {
                after.extend_from_slice(raw);
            } else {
                before.extend_from_slice(raw);
            }
        }
        fn split(
            value: &Value,
            path: &[&str],
            before: &mut Vec<u8>,
            after: &mut Vec<u8>,
            found: &mut bool,
        ) -> Result<()> {
            if path.is_empty() {
                if *found {
                    return Err("JSON typed reference repeated".into());
                }
                *found = true;
                return Ok(());
            }
            let object = value
                .as_object()
                .ok_or("JSON typed reference parent is not an object")?;
            if !object.contains_key(path[0]) {
                return Err("JSON typed reference path absent".into());
            }
            put(before, after, *found, b"{");
            for (index, (key, child)) in object.iter().enumerate() {
                if index != 0 {
                    put(before, after, *found, b",");
                }
                put(before, after, *found, &encode(key)?);
                put(before, after, *found, b":");
                if key == path[0] {
                    split(child, &path[1..], before, after, found)?;
                } else {
                    put(before, after, *found, &encode(child)?);
                }
            }
            put(before, after, *found, b"}");
            Ok(())
        }
        let mut prefix = Vec::new();
        let mut suffix = Vec::new();
        let mut found = false;
        let parent = if posting {
            "metadata"
        } else {
            "inventory_metadata"
        };
        split(
            value,
            &[parent, "capture_descriptor"],
            &mut prefix,
            &mut suffix,
            &mut found,
        )?;
        Ok(Self {
            prefix,
            reference,
            suffix,
        })
    }
    fn total(&self) -> Result<u64> {
        (self.prefix.len() as u64)
            .checked_add(self.reference.as_ref().map_or(0, |r| r.utf8_bytes))
            .and_then(|n| n.checked_add(self.suffix.len() as u64))
            .ok_or("rendered metadata byte count overflow".into())
    }
    fn read(&self, view: &mut View<'_>, offset: u64, limit: usize) -> Result<Vec<u8>> {
        let total = self.total()?;
        if offset > total {
            return Err("metadata cursor outside value".into());
        }
        let mut result = Vec::with_capacity(limit);
        let mut cursor = offset;
        let p = self.prefix.len() as u64;
        let middle = self.reference.as_ref().map_or(0, |r| r.utf8_bytes);
        if cursor < p {
            let end = p.min(cursor + limit as u64);
            result.extend_from_slice(&self.prefix[cursor as usize..end as usize]);
            cursor = end;
        }
        if cursor >= p && cursor < p + middle && result.len() < limit {
            let raw =
                self.reference
                    .as_ref()
                    .unwrap()
                    .read(view, cursor - p, limit - result.len())?;
            cursor += raw.len() as u64;
            result.extend(raw);
        }
        if cursor >= p + middle && cursor < total && result.len() < limit {
            let start = (cursor - p - middle) as usize;
            let end = self.suffix.len().min(start + limit - result.len());
            result.extend_from_slice(&self.suffix[start..end]);
        }
        Ok(result)
    }
}
fn hex(raw: &[u8]) -> String {
    const H: &[u8; 16] = b"0123456789abcdef";
    let mut text = String::with_capacity(raw.len() * 2);
    for b in raw {
        text.push(H[(b >> 4) as usize] as char);
        text.push(H[(b & 15) as usize] as char);
    }
    text
}
pub(super) fn json_value(view: &mut View<'_>, request: &Value) -> Result<Value> {
    if request
        .as_object()
        .ok_or("JSON value request must be object")?
        .keys()
        .map(String::as_str)
        .collect::<BTreeSet<_>>()
        != ["op", "reference", "offset", "limit_bytes"]
            .into_iter()
            .collect()
    {
        return Err("JSON value request keys differ".into());
    }
    let reference: blocks::JsonValueRef = decode(&encode(&request["reference"])?)?;
    reference.check()?;
    let offset = request["offset"]
        .as_u64()
        .ok_or("JSON value offset differs")?;
    let limit = request["limit_bytes"]
        .as_u64()
        .filter(|n| (1..=65536).contains(n))
        .ok_or("JSON value budget differs")? as usize;
    let raw = reference.read(view, offset, limit)?;
    let next = offset + raw.len() as u64;
    Ok(
        json!({"offset":offset,"body_hex":hex(&raw),"total_bytes":reference.utf8_bytes,"sha256":reference.sha256,"has_more":next<reference.utf8_bytes,"next_offset":if next<reference.utf8_bytes{json!(next)}else{Value::Null}}),
    )
}
#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Cursor {
    source: String,
    kind: String,
    field: Option<String>,
    row: u64,
    offset: u64,
    key: Option<Vec<u8>>,
}
pub(super) fn audit_content(view: &mut View<'_>, request: &Value) -> Result<Value> {
    if request
        .as_object()
        .ok_or("content request must be object")?
        .keys()
        .map(String::as_str)
        .collect::<BTreeSet<_>>()
        != ["op", "source", "kind", "field", "after", "limit_bytes"]
            .into_iter()
            .collect()
    {
        return Err("content request keys differ".into());
    }
    let digest = request["source"]
        .as_str()
        .filter(|s| is_digest(s))
        .ok_or("content source digest differs")?;
    let kind = request["kind"].as_str().ok_or("content kind missing")?;
    let field = match &request["field"] {
        Value::Null => None,
        Value::String(s) => Some(s.clone()),
        _ => return Err("content field differs".into()),
    };
    let limit = request["limit_bytes"]
        .as_u64()
        .filter(|n| (4..=65536).contains(n))
        .ok_or("content byte budget must be 4..65536")? as usize;
    let mut cursor = if request["after"].is_null() {
        Cursor {
            source: digest.into(),
            kind: kind.into(),
            field: field.clone(),
            row: 0,
            offset: 0,
            key: None,
        }
    } else {
        decode::<Cursor>(&encode(&request["after"])?)?
    };
    if cursor.source != digest || cursor.kind != kind || cursor.field != field {
        return Err("content cursor is bound to another source/kind/field".into());
    }
    let source = view.source(&Binding {
        source: digest.into(),
        current: false,
        retained: true,
    })?;
    let mut items = Vec::new();
    let more;
    let mut scanned_records = 0usize;
    match kind {
        "metadata" => {
            if field.is_some() {
                return Err("metadata does not select a field".into());
            }
            let rendered = Rendered::new(&source.metadata, false)?;
            let raw = rendered.read(view, cursor.offset, limit)?;
            if !raw.is_empty() {
                items.push(json!({"offset":cursor.offset,"body_hex":hex(&raw)}));
                cursor.offset += raw.len() as u64;
            }
            more = cursor.offset < rendered.total()?;
        }
        "fields" => {
            if field.is_some() {
                return Err("field inventory does not select a field".into());
            }
            let rows = source.fields.iter().collect::<Vec<_>>();
            if cursor.row > rows.len() as u64 {
                return Err("field row cursor differs".into());
            }
            // Four bounded digest bindings; one row is the minimum useful unit.
            if let Some((name, digest)) = rows.get(cursor.row as usize) {
                items.push(json!({"name":name,"digest":digest}));
                cursor.row += 1;
            }
            more = cursor.row < rows.len() as u64;
        }
        "ordinary_current" | "ordinary_retained" => {
            if field.is_some() {
                return Err("ordinary content does not select a field".into());
            }
            let entries = if kind == "ordinary_current" {
                &source.ordinary_current
            } else {
                &source.ordinary_retained
            };
            let mut ordered = entries
                .iter()
                .map(|r| {
                    Ok((
                        model::encode_key(&[r.0.as_slice(), r.1.as_slice()].concat())?,
                        r,
                    ))
                })
                .collect::<Result<Vec<_>>>()?;
            ordered.sort_by(|a, b| a.0.cmp(&b.0));
            if cursor.row > ordered.len() as u64 {
                return Err("ordinary row cursor differs".into());
            }
            if let Some((_, (directory, key, value))) = ordered.get(cursor.row as usize) {
                let rendered = Rendered::new(value, true)?;
                let raw = rendered.read(view, cursor.offset, limit)?;
                if raw.is_empty() {
                    return Err("ordinary cursor skips a complete row".into());
                }
                items.push(json!({"directory":directory,"key":key,"offset":cursor.offset,"body_hex":hex(&raw)}));
                cursor.offset += raw.len() as u64;
                if cursor.offset == rendered.total()? {
                    cursor.row += 1;
                    cursor.offset = 0;
                }
            }
            more = cursor.row < ordered.len() as u64;
        }
        "text" => {
            let field = view.field(&source, field.as_deref().ok_or("text field missing")?)?;
            if cursor.offset > field.utf8_bytes || cursor.row > field.characters {
                return Err("text cursor outside field".into());
            }
            if cursor.offset < field.utf8_bytes {
                let chunk = fields::verified_text_at(view, &field, cursor.row, cursor.offset)?;
                let scalar = chunk.scalar_offset;
                let offset = chunk.offset;
                let text = chunk.body.as_str();
                let start = usize::try_from(
                    cursor
                        .offset
                        .checked_sub(offset)
                        .ok_or("text offset precedes chunk")?,
                )
                .map_err(|_| "text offset overflow")?;
                if start > text.len()
                    || !text.is_char_boundary(start)
                    || scalar + text[..start].chars().count() as u64 != cursor.row
                {
                    return Err("text byte/scalar cursor differs".into());
                }
                let mut end = (start + limit).min(text.len());
                while !text.is_char_boundary(end) {
                    end -= 1;
                }
                if end == start {
                    return Err("text cursor failed to advance".into());
                }
                items.push(json!({"offset":cursor.offset,"scalar_offset":cursor.row,"body_hex":hex(&text.as_bytes()[start..end])}));
                cursor.offset += (end - start) as u64;
                cursor.row += text[start..end].chars().count() as u64;
            }
            more = cursor.offset < field.utf8_bytes;
            if !more && cursor.row != field.characters {
                return Err("text final scalar count differs".into());
            }
        }
        "short_grams" | "positions" => {
            let field = view.field(&source, field.as_deref().ok_or("gram field missing")?)?;
            let mut used = 0usize;
            let mut exhausted = false;
            'scan: loop {
                let rows = blocks::range(
                    view,
                    field.grams.as_ref(),
                    cursor.key.as_deref(),
                    cursor.key.is_some(),
                    1024,
                    blocks::BLOCK_BYTES,
                )?;
                if rows.is_empty() {
                    exhausted = true;
                    break;
                }
                let mut full = false;
                for row in rows {
                    let (gram, position) = blocks::decode_gram(&row.key)?;
                    let selected = (gram.chars().count() < 3) == (kind == "short_grams");
                    if selected {
                        let item = if kind == "short_grams" {
                            json!({"gram":gram})
                        } else {
                            json!({"gram":gram,"position":position})
                        };
                        let cost = gram.len() + 8;
                        if !items.is_empty() && used + cost > limit {
                            full = true;
                            break;
                        }
                        used += cost;
                        items.push(item);
                    }
                    cursor.key = Some(row.key);
                    scanned_records += 1;
                    if scanned_records >= 1024 {
                        break 'scan;
                    }
                }
                if full {
                    break;
                }
            }
            more = !exhausted;
        }
        _ => return Err("unknown content export kind".into()),
    }
    if more && items.is_empty() && scanned_records == 0 {
        return Err("content page failed to advance".into());
    }
    Ok(
        json!({"items":items,"has_more":more,"scanned_records":scanned_records,"next_after":if more{serde_json::to_value(cursor).map_err(|e|e.to_string())?}else{Value::Null}}),
    )
}
