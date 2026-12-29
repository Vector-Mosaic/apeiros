//! Bounded immutable content consumers shared by ordinary saves and bulk import.
//! The outer Store transaction owns visibility; this module never commits.
use super::*;
use crate::{native_blocks as blocks, native_fields as fields};
use std::collections::VecDeque;
use std::io::Write;

const READ_CONTENT_BYTES: usize = 8 * 1024 * 1024;
const READ_CONTENT_ITEMS: usize = 1024;

/// ONE immutable View's verified content, never a connection-wide authority.
/// native_blocks::load still compares the complete requested TreeRef on hits.
#[derive(Default)]
pub(super) struct ReadCache {
    blocks: BTreeMap<String, (blocks::VerifiedBlock, usize, bool)>,
    order: VecDeque<String>,
    bytes: usize,
    hits: u64,
    misses: u64,
    evictions: u64,
    peak_bytes: usize,
    authenticated_bytes: u64,
}
impl ReadCache {
    fn clear(&mut self) {
        self.blocks.clear();
        self.order = VecDeque::new();
        self.bytes = 0;
    }
    pub(super) fn metrics(&self) -> (u64, u64, u64, u64) {
        (self.hits, self.misses, self.evictions, self.peak_bytes as u64)
    }
    fn retain(&mut self, block: blocks::VerifiedBlock) {
        let digest = block.digest().to_owned();
        // Charge decoded capacities/Arc storage, both owned digest keys and
        // tree bookkeeping. The retained queue allocation is charged separately.
        // This is charged residency, not allocator overhead or process RSS.
        let overhead = 2 * digest.capacity()
            + std::mem::size_of::<(String, (blocks::VerifiedBlock, usize, bool))>()
            + 128;
        let Some(charge) = block.resident_bytes().checked_add(overhead) else { return; };
        if charge > READ_CONTENT_BYTES || self.blocks.contains_key(&digest) { return; }
        if self.order.capacity() == 0 {
            // Reserve only on the first retained block, then never grow the
            // queue. Capacity survives eviction, so live-entry count is not
            // an adequate charge for this allocation.
            let order = VecDeque::with_capacity(READ_CONTENT_ITEMS);
            let queue_bytes = order.capacity() * std::mem::size_of::<String>();
            if charge > READ_CONTENT_BYTES.saturating_sub(queue_bytes) { return; }
            self.order = order;
            self.bytes = queue_bytes;
        }
        let queue_bytes = self.order.capacity() * std::mem::size_of::<String>();
        if charge > READ_CONTENT_BYTES.saturating_sub(queue_bytes) { return; }
        // Second chance: hits update one flag; they neither scan nor grow order.
        while self.bytes + charge > READ_CONTENT_BYTES || self.blocks.len() >= READ_CONTENT_ITEMS {
            let oldest = self.order.pop_front().expect("content read cache accounting");
            let entry = self.blocks.get_mut(&oldest).expect("content read cache entry");
            if entry.2 {
                entry.2 = false;
                self.order.push_back(oldest);
                continue;
            }
            let (_, size, _) = self.blocks.remove(&oldest).unwrap();
            self.bytes -= size;
            self.evictions += 1;
        }
        self.bytes += charge;
        self.peak_bytes = self.peak_bytes.max(self.bytes);
        self.order.push_back(digest.clone());
        self.blocks.insert(digest, (block, charge, false));
    }
    fn read(&mut self, digest: &str, fetch: impl FnOnce() -> Result<Vec<u8>>) -> Result<blocks::VerifiedBlock> {
        if let Some((block, _, used)) = self.blocks.get_mut(digest) {
            *used = true;
            self.hits += 1;
            return Ok(block.clone());
        }
        self.misses += 1;
        let checked = fetch().and_then(|raw| {
            let len = raw.len();
            let block = blocks::verified_tree_block(digest, raw)?;
            self.authenticated_bytes += len as u64;
            Ok(block)
        });
        match checked {
            Ok(block) => { self.retain(block.clone()); Ok(block) }
            Err(error) => { self.clear(); Err(error) }
        }
    }
}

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
    fn verified_block(&mut self, digest: &str) -> Result<blocks::VerifiedBlock> {
        let Some(mut cache) = self.read_content.take() else {
            // Writers and complete audits retain their independent read path.
            return blocks::verified_tree_block(digest, self.read_block(digest)?);
        };
        let before = cache.authenticated_bytes;
        let result = cache.read(digest, || {
            self.blob_body_limited(digest, blocks::BLOCK_BYTES).map(|(raw, _)| raw)
        });
        self.count("blob_bytes_authenticated", cache.authenticated_bytes - before);
        self.read_content = Some(cache);
        result
    }
}

#[cfg(test)]
mod read_cache_tests {
    use super::*;

    #[derive(Default)]
    struct Memory {
        bodies: BTreeMap<String, Vec<u8>>,
    }
    impl blocks::BlockIo for Memory {
        fn read_block(&mut self, digest: &str) -> Result<Vec<u8>> {
            self.bodies.get(digest).cloned().ok_or_else(|| "fixture block absent".into())
        }
        fn write_block(&mut self, raw: &[u8]) -> Result<String> {
            let digest = model::digest(raw);
            self.bodies.insert(digest.clone(), raw.to_vec());
            Ok(digest)
        }
    }
    fn fixture(identity: u64, payload_bytes: usize) -> (blocks::TreeRef, Vec<u8>) {
        let mut memory = Memory::default();
        let mut builder = blocks::Builder::default();
        builder.push(&mut memory, identity.to_be_bytes().to_vec(), vec![7; payload_bytes]).unwrap();
        let root = builder.finish(&mut memory).unwrap().unwrap();
        let raw = memory.bodies.remove(&root.digest).unwrap();
        (root, raw)
    }

    #[test]
    fn content_cache_authenticates_first_touch_and_clears_after_error() {
        let (root, raw) = fixture(1, 32);
        let mut cache = ReadCache::default();
        assert_eq!(cache.read(&root.digest, || Ok(raw.clone())).unwrap().digest(), root.digest);
        assert_eq!(cache.authenticated_bytes, raw.len() as u64);
        cache.read(&root.digest, || panic!("a verified hit must not fetch or decode again")).unwrap();
        assert_eq!(cache.authenticated_bytes, raw.len() as u64);
        assert_eq!(cache.hits, 1);

        let (other, mut corrupt) = fixture(2, 32);
        corrupt[0] ^= 1;
        assert!(cache.read(&other.digest, || Ok(corrupt)).is_err());
        assert!(cache.blocks.is_empty());
        assert!(cache.order.is_empty());
        assert_eq!(cache.order.capacity(), 0);
        assert_eq!(cache.bytes, 0);
        assert!(cache.read(&root.digest, || Err("active reference is absent".into())).is_err());
        assert!(cache.blocks.is_empty());
        cache.read(&root.digest, || Ok(raw.clone())).unwrap();

        let mut next_callback = ReadCache::default();
        assert!(next_callback.read(&root.digest, || Err("new callback must reauthenticate".into())).is_err());
        let malformed = b"not a content tree".to_vec();
        assert!(cache.read(&model::digest(&malformed), || Ok(malformed)).is_err());
        assert!(cache.blocks.is_empty());
    }

    #[test]
    fn content_cache_bounds_entries_and_decoded_bytes_and_reauthenticates_evictions() {
        let mut cache = ReadCache::default();
        for identity in 0..(READ_CONTENT_ITEMS as u64 + 8) {
            let (root, raw) = fixture(identity, 1);
            cache.read(&root.digest, || Ok(raw)).unwrap();
            assert!(cache.blocks.len() <= READ_CONTENT_ITEMS);
            assert!(cache.bytes <= READ_CONTENT_BYTES);
            assert_eq!(cache.order.len(), cache.blocks.len());
        }
        let (evicted, raw) = fixture(0, 1);
        assert!(!cache.blocks.contains_key(&evicted.digest));
        let misses = cache.misses;
        cache.read(&evicted.digest, || Ok(raw)).unwrap();
        assert_eq!(cache.misses, misses + 1);

        for identity in 10_000..10_080 {
            let (root, raw) = fixture(identity, blocks::CHUNK_BYTES);
            cache.read(&root.digest, || Ok(raw)).unwrap();
            assert!(cache.blocks.len() <= READ_CONTENT_ITEMS);
            assert!(cache.bytes <= READ_CONTENT_BYTES);
            assert_eq!(cache.order.len(), cache.blocks.len());
            assert_eq!(cache.bytes, cache.blocks.values().map(|(_, size, _)| size).sum::<usize>()
                + cache.order.capacity() * std::mem::size_of::<String>());
        }
        assert!(cache.evictions > 0);
        assert!(cache.peak_bytes <= READ_CONTENT_BYTES);
    }

    #[test]
    fn actual_view_reuses_content_and_rechecks_every_requested_summary() {
        let (root, raw) = fixture(1, 32);
        let mut cache = ReadCache::default();
        cache.read(&root.digest, || Ok(raw)).unwrap();
        let mut next_page = 1;
        let mut metrics = BTreeMap::new();
        {
            // All calls below are guaranteed warm: no SQLite API is invoked.
            // Loaded-native tests own cold SQL/ref checks and callback lifetime.
            let mut view = View {
                db: Db(std::ptr::null_mut()), overlay: false, next_page: &mut next_page,
                page_format: pages::PageFormat::CompactV3,
                metrics: &mut metrics, work: None, pages: page_cache::Cache::default(),
                page_sql: page_sql::Pool::new(Db(std::ptr::null_mut()), false),
                read_pages: None, read_content: Some(cache), write_pages: None,
                inventory: None,
                temporal_scratch: temporal_index::scratch::Pool::default(),
            };
            for _ in 0..2 {
                let row = blocks::seek(&mut view, Some(&root), None, false).unwrap().unwrap();
                assert_eq!(row.key, 1u64.to_be_bytes().to_vec());
                assert_eq!(row.value, vec![7; 32]);
            }
            let mut wrong_count = root.clone(); wrong_count.count += 1;
            let mut wrong_height = root.clone(); wrong_height.height += 1;
            let mut wrong_first = root.clone(); wrong_first.first = 0u64.to_be_bytes().to_vec();
            let mut wrong_last = root.clone(); wrong_last.last = 2u64.to_be_bytes().to_vec();
            for wrong in [wrong_count, wrong_height, wrong_first, wrong_last] {
                assert!(blocks::seek(&mut view, Some(&wrong), None, false)
                    .unwrap_err().contains("content summary differs"));
            }
            // Even an incorrectly keyed cache value cannot authorize another digest.
            let (other, raw) = fixture(2, 32);
            view.read_content.as_mut().unwrap().blocks.get_mut(&root.digest).unwrap().0 =
                blocks::verified_tree_block(&other.digest, raw).unwrap();
            assert!(blocks::seek(&mut view, Some(&root), None, false)
                .unwrap_err().contains("content summary differs"));
            let cache = view.read_content.as_ref().unwrap();
            assert_eq!(cache.misses, 1);
            assert_eq!(cache.hits, 7);
        }
        assert_eq!(metrics["ordinary_read_content_cache_hits"], 7);
        assert_eq!(metrics["ordinary_read_content_cache_misses"], 1);
        assert_eq!(metrics.get("blob_bytes_authenticated").copied().unwrap_or(0), 0);
    }

    fn json_fixtures(values: &[Value]) -> (Vec<blocks::JsonValueRef>, Vec<Vec<u8>>, ReadCache) {
        let mut memory = Memory::default();
        let mut references = Vec::new();
        let mut bodies = Vec::new();
        for value in values {
            let raw = encode(value).unwrap();
            let mut builder = blocks::JsonBuilder::default();
            for (ordinal, chunk) in raw.chunks(blocks::CHUNK_BYTES).enumerate() {
                builder.append(&mut memory, (ordinal * blocks::CHUNK_BYTES) as u64, chunk).unwrap();
            }
            references.push(builder.finish(&mut memory).unwrap());
            bodies.push(raw);
        }
        let mut cache = ReadCache::default();
        for (digest, body) in memory.bodies {
            cache.read(&digest, || Ok(body)).unwrap();
        }
        (references, bodies, cache)
    }

    fn with_warm_json_view<T>(cache: ReadCache, check: impl FnOnce(&mut View<'_>) -> T) -> T {
        let mut next_page = 1;
        let mut metrics = BTreeMap::new();
        // Fixtures preload every tree block. These are actual-View warm-path
        // tests; cold SQLite/custody and callback isolation remain loaded tests.
        let mut view = View {
            db: Db(std::ptr::null_mut()), overlay: false, next_page: &mut next_page,
            page_format: pages::PageFormat::CompactV3,
            metrics: &mut metrics, work: None, pages: page_cache::Cache::default(),
            page_sql: page_sql::Pool::new(Db(std::ptr::null_mut()), false),
            read_pages: None, read_content: Some(cache), write_pages: None,
            inventory: None,
            temporal_scratch: temporal_index::scratch::Pool::default(),
        };
        check(&mut view)
    }

    fn fragment_bytes(value: &Value) -> Vec<u8> {
        value["body_hex"].as_str().unwrap().as_bytes().chunks_exact(2)
            .map(|pair| u8::from_str_radix(std::str::from_utf8(pair).unwrap(), 16).unwrap())
            .collect()
    }

    #[test]
    fn actual_view_json_batch_preserves_order_and_single_value_results() {
        let values = [json!({"text":"one"}), json!({"text":"二"}), json!({"text":"one"})];
        let (references, bodies, cache) = json_fixtures(&values);
        with_warm_json_view(cache, |view| {
            let misses = view.read_content.as_ref().unwrap().misses;
            let requests = references.iter().map(|reference| json!({"reference":reference,"offset":0})).collect::<Vec<_>>();
            let result = json_values(view, &json!({
                "op":"json_values","requests":requests,"max_output_bytes":JSON_VALUES_MAX_OUTPUT_BYTES,
            })).unwrap();
            assert!(result["next"].is_null());
            assert_eq!(result["items"].as_array().unwrap().len(), values.len());
            assert!(encode(&result).unwrap().len() <= JSON_VALUES_MAX_OUTPUT_BYTES);
            for (ordinal, item) in result["items"].as_array().unwrap().iter().enumerate() {
                assert_eq!(item["request_index"], json!(ordinal));
                assert_eq!(fragment_bytes(item), bodies[ordinal]);
                let single = json_value(view, &json!({
                    "op":"json_value","reference":references[ordinal],"offset":0,"limit_bytes":65536,
                })).unwrap();
                let mut batched = item.clone();
                batched.as_object_mut().unwrap().remove("request_index");
                assert_eq!(batched, single);
            }
            assert_eq!(view.read_content.as_ref().unwrap().misses, misses);
            assert!(view.read_content.as_ref().unwrap().hits >= values.len() as u64);
        });
    }

    #[test]
    fn actual_view_json_batch_rechecks_warm_full_tree_reference() {
        let (references, _, cache) = json_fixtures(&[json!({"text":"same digest"})]);
        let mut wrong = references[0].clone();
        wrong.tree.height += 1;
        // The JSON reference shape remains valid; the authenticated tree
        // summary, not merely its digest, must reject the second request.
        wrong.check().unwrap();
        with_warm_json_view(cache, |view| {
            let before = view.read_content.as_ref().unwrap().hits;
            let error = json_values(view, &json!({
                "op":"json_values",
                "requests":[{"reference":references[0],"offset":0},{"reference":wrong,"offset":0}],
                "max_output_bytes":JSON_VALUES_MAX_OUTPUT_BYTES,
            })).unwrap_err();
            assert!(error.contains("content summary differs"), "{error}");
            assert!(view.read_content.as_ref().unwrap().hits >= before + 2);
        });
    }

    #[test]
    fn actual_view_json_batch_bounds_output_and_continues_large_values() {
        let (references, bodies, cache) = json_fixtures(&[
            json!({"text":"λ".repeat(600_000)}), json!({"after":"large value"}),
        ]);
        assert!(bodies[0].len() > JSON_VALUES_MAX_OUTPUT_BYTES);
        with_warm_json_view(cache, |view| {
            let first = json_values(view, &json!({
                "op":"json_values",
                "requests":[{"reference":references[0],"offset":0},{"reference":references[1],"offset":0}],
                "max_output_bytes":JSON_VALUES_MIN_OUTPUT_BYTES,
            })).unwrap();
            assert!(encode(&first).unwrap().len() <= JSON_VALUES_MIN_OUTPUT_BYTES);
            assert_eq!(first["items"].as_array().unwrap().len(), 1);
            assert_eq!(first["next"]["request_index"], json!(0));
            assert!(first["next"]["offset"].as_u64().unwrap() > 0);

            let mut output = vec![Vec::new(), Vec::new()];
            let mut offset = 0u64;
            let mut calls = 0;
            loop {
                let result = json_values(view, &json!({
                    "op":"json_values",
                    "requests":[{"reference":references[0],"offset":offset},{"reference":references[1],"offset":0}],
                    "max_output_bytes":JSON_VALUES_MAX_OUTPUT_BYTES,
                })).unwrap();
                calls += 1;
                assert!(calls < 100);
                assert!(encode(&result).unwrap().len() <= JSON_VALUES_MAX_OUTPUT_BYTES);
                for item in result["items"].as_array().unwrap() {
                    let ordinal = item["request_index"].as_u64().unwrap() as usize;
                    let raw = fragment_bytes(item);
                    assert!(!raw.is_empty() && raw.len() <= 65536);
                    assert_eq!(item["offset"].as_u64().unwrap(), output[ordinal].len() as u64);
                    output[ordinal].extend(raw);
                }
                if result["next"].is_null() {
                    break;
                }
                assert_eq!(result["next"]["request_index"], json!(0));
                let next = result["next"]["offset"].as_u64().unwrap();
                assert!(next > offset);
                offset = next;
                assert!(output[1].is_empty());
            }
            assert!(calls > 1);
            assert_eq!(output, bodies);
        });
    }

    #[test]
    fn actual_view_json_batch_resumes_at_first_unstarted_request() {
        let (references, _, cache) = json_fixtures(&[json!("x".repeat(300)), json!("later")]);
        with_warm_json_view(cache, |view| {
            let result = json_values(view, &json!({
                "op":"json_values",
                "requests":[{"reference":references[0],"offset":0},{"reference":references[1],"offset":1}],
                "max_output_bytes":JSON_VALUES_MIN_OUTPUT_BYTES,
            })).unwrap();
            assert!(encode(&result).unwrap().len() <= JSON_VALUES_MIN_OUTPUT_BYTES);
            assert_eq!(result["items"].as_array().unwrap().len(), 1);
            assert_eq!(result["items"][0]["has_more"], json!(false));
            assert_eq!(result["next"], json!({"request_index":1,"offset":1}));
            let resumed = json_values(view, &json!({
                "op":"json_values","requests":[{"reference":references[1],"offset":1}],
                "max_output_bytes":JSON_VALUES_MIN_OUTPUT_BYTES,
            })).unwrap();
            assert!(resumed["next"].is_null());
            assert_eq!(resumed["items"][0]["request_index"], json!(0));
            assert_eq!(resumed["items"][0]["offset"], json!(1));
        });
    }

    #[test]
    fn actual_view_json_batch_request_bounds_reject_before_read() {
        let (references, _, cache) = json_fixtures(&[json!({"text":"bounded request"})]);
        let item = json!({"reference":references[0],"offset":0});
        let valid = json!({"op":"json_values","requests":[item],"max_output_bytes":1024});
        let mut cases = Vec::new();
        for requests in [json!([]), json!(vec![item.clone(); 129]), json!({})] {
            let mut request = valid.clone(); request["requests"] = requests; cases.push(request);
        }
        for budget in [json!(1023), json!(JSON_VALUES_MAX_OUTPUT_BYTES + 1), json!(true)] {
            let mut request = valid.clone(); request["max_output_bytes"] = budget; cases.push(request);
        }
        for offset in [json!(-1), json!(references[0].utf8_bytes), json!(true)] {
            let mut request = valid.clone(); request["requests"][0]["offset"] = offset; cases.push(request);
        }
        let mut extra = valid.clone(); extra["extra"] = json!(1); cases.push(extra);
        let mut extra_item = valid.clone(); extra_item["requests"][0]["extra"] = json!(1); cases.push(extra_item);
        let mut missing = valid.clone(); missing["requests"][0].as_object_mut().unwrap().remove("reference"); cases.push(missing);
        let mut zero = valid.clone(); zero["requests"][0]["reference"]["utf8_bytes"] = json!(0); cases.push(zero);
        with_warm_json_view(cache, |view| {
            let before = view.read_content.as_ref().unwrap().hits;
            for request in cases {
                assert!(json_values(view, &request).is_err(), "{request}");
            }
            assert_eq!(view.read_content.as_ref().unwrap().hits, before);
        });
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
    json_value_fragment(view, &reference, offset, limit)
}

fn json_value_fragment(
    view: &mut View<'_>, reference: &blocks::JsonValueRef, offset: u64, limit: usize,
) -> Result<Value> {
    let raw = reference.read(view, offset, limit)?;
    let next = offset.checked_add(raw.len() as u64).ok_or("JSON value offset overflow")?;
    Ok(
        json!({"offset":offset,"body_hex":hex(&raw),"total_bytes":reference.utf8_bytes,"sha256":reference.sha256,"has_more":next<reference.utf8_bytes,"next_offset":if next<reference.utf8_bytes{json!(next)}else{Value::Null}}),
    )
}

const JSON_VALUES_MIN_OUTPUT_BYTES: usize = 1024;
const JSON_VALUES_MAX_OUTPUT_BYTES: usize = 1024 * 1024;
const JSON_VALUES_MAX_REQUESTS: usize = 128;

/// Ordered, bounded transport of already-selected immutable JSON values. This
/// knows no Capture/pending/count semantics; Python keeps full-value SHA/UTF-8/
/// strict-JSON validation and its existing exact source/cut/custody checks.
pub(super) fn json_values(view: &mut View<'_>, request: &Value) -> Result<Value> {
    if request.as_object().ok_or("JSON values request must be object")?
        .keys().map(String::as_str).collect::<BTreeSet<_>>()
        != ["op", "requests", "max_output_bytes"].into_iter().collect()
        || request["op"] != "json_values"
    {
        return Err("JSON values request keys or operation differ".into());
    }
    let budget = request["max_output_bytes"].as_u64()
        .filter(|n| (JSON_VALUES_MIN_OUTPUT_BYTES as u64..=JSON_VALUES_MAX_OUTPUT_BYTES as u64).contains(n))
        .ok_or("JSON values output budget differs")? as usize;
    let requests = request["requests"].as_array()
        .filter(|items| (1..=JSON_VALUES_MAX_REQUESTS).contains(&items.len()))
        .ok_or("JSON values request count differs")?;
    let requests = requests.iter().map(|item| {
        if item.as_object().ok_or("JSON values item must be object")?
            .keys().map(String::as_str).collect::<BTreeSet<_>>()
            != ["reference", "offset"].into_iter().collect()
        {
            return Err("JSON values item keys differ".into());
        }
        let reference: blocks::JsonValueRef = decode(&encode(&item["reference"])?)?;
        reference.check()?;
        let offset = item["offset"].as_u64().filter(|offset| *offset < reference.utf8_bytes)
            .ok_or("JSON values item offset differs")?;
        Ok((reference, offset))
    }).collect::<Result<Vec<_>>>()?;

    // Reserve the largest possible response continuation and item numeric
    // controls. Hex contains only unescaped ASCII: each raw byte adds exactly
    // two output bytes. Charging these small empty-body envelopes avoids
    // repeatedly serializing an expanding response merely to count its size.
    let mut charged = encode(&json!({
        "items":[], "next":{"request_index":requests.len() - 1,"offset":u64::MAX},
    }))?.len();
    let mut items = Vec::new();
    let mut next = Value::Null;
    for (ordinal, (reference, offset)) in requests.iter().enumerate() {
        let envelope = encode(&json!({
            "request_index":ordinal, "offset":offset, "body_hex":"",
            "total_bytes":reference.utf8_bytes, "sha256":reference.sha256,
            "has_more":false, "next_offset":u64::MAX,
        }))?.len() + usize::from(!items.is_empty());
        let available = budget.saturating_sub(charged + envelope) / 2;
        if available == 0 {
            next = json!({"request_index":ordinal,"offset":offset});
            break;
        }
        let mut item = json_value_fragment(view, reference, *offset, available.min(65536))?;
        let hex_length = item["body_hex"].as_str().ok_or("JSON values fragment body differs")?.len();
        if hex_length == 0 {
            return Err("JSON values fragment did not advance".into());
        }
        item["request_index"] = json!(ordinal);
        charged += envelope + hex_length;
        let partial = item["has_more"] == true;
        let next_offset = item["next_offset"].clone();
        items.push(item);
        // A batch never starts a later value while this one is unfinished.
        // Large values retain the existing chunk continuation, not a new cap.
        if partial {
            next = json!({"request_index":ordinal,"offset":next_offset});
            break;
        }
    }
    if items.is_empty() {
        return Err("JSON values output envelope cannot make progress".into());
    }
    Ok(json!({"items":items,"next":next}))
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
